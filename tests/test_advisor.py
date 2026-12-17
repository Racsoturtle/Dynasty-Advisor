from datetime import date

import pytest

from advisor import consensus, main, render
from advisor.consensus import _rank_of
from advisor.sources import ktc
from advisor.sources.common import SourceResult, parse_pick
from tests.sample_league import build

TODAY = date(2026, 10, 6)


@pytest.mark.parametrize("name, expected", [
    ("2027 1st (Early)", (2027, 1, "early")),
    ("2027 Mid 1st", (2027, 1, "mid")),
    ("2028 2nd", (2028, 2, "any")),
    ("2027 Round 3", (2027, 3, "any")),
    ("2026 Pick 1.11", (2026, 1, "late")),
    ("George Pickens", None),
])
def test_parse_pick(name, expected):
    assert parse_pick(name) == expected


def test_rank_of():
    curve = [100, 80, 60, 40]
    assert _rank_of(curve, 100) == 0
    assert _rank_of(curve, 120) == 0
    assert _rank_of(curve, 40) == 3
    assert _rank_of(curve, 70) == pytest.approx(1.5)


def _source(name, values, as_of=TODAY):
    s = SourceResult(name, as_of)
    for i, v in enumerate(values):
        s.players[str(i)] = v
        s.curve.append(v)
    return s.finish()


def test_scale_of_a_source_does_not_matter():
    a = _source("A", [100, 50, 20, 10])
    b = _source("B", [9000, 4000, 3000, 100])
    b_big = _source("B", [v * 7 for v in [9000, 4000, 3000, 100]])
    one = consensus.build([a, b], today=TODAY)
    two = consensus.build([a, b_big], today=TODAY)
    for pid in one.players:
        assert one.player(pid) == pytest.approx(two.player(pid))


def test_sources_with_equal_weight_count_equally():
    a = _source("A", [100, 50, 20, 10])
    b = _source("B", [100, 50, 20, 10])
    b.players["0"], b.players["3"] = b.players["3"], b.players["0"]  # B flips best and worst
    c = consensus.build([a, b], today=TODAY)
    assert c.player("0") == pytest.approx(c.player("3"))


def test_sources_count_by_their_weight(monkeypatch):
    from advisor import config
    monkeypatch.setattr(config, "SOURCE_WEIGHTS", {"A": 0.75, "B": 0.25})
    a = _source("A", [100, 50, 20, 10])
    b = _source("B", [100, 50, 20, 10])
    b.players["0"], b.players["3"] = b.players["3"], b.players["0"]
    c = consensus.build([a, b], today=TODAY)
    v = c.players["0"]
    assert v.consensus == pytest.approx(0.75 * v.by_source["A"] + 0.25 * v.by_source["B"])
    assert c.player("0") > c.player("3")
    assert dict(consensus.shares(c.used)) == {"A": 75, "B": 25}


def test_a_source_without_a_player_leaves_the_others_to_fill_in(monkeypatch):
    from advisor import config
    monkeypatch.setattr(config, "SOURCE_WEIGHTS", {"A": 0.5, "B": 0.5})
    a = _source("A", [100, 50, 20, 10])
    b = _source("B", [100, 50, 20])
    c = consensus.build([a, b], today=TODAY)
    assert c.players["3"].consensus == pytest.approx(c.players["3"].by_source["A"])


def test_stale_source_is_left_out():
    fresh = _source("Fresh", [100, 50])
    stale = _source("Stale", [100, 50], as_of=date(2026, 9, 1))
    c = consensus.build([fresh, stale], today=TODAY)
    assert [s.name for s in c.used] == ["Fresh"]
    assert c.dropped[0][0] == "Stale"


def test_ktc_reads_json_tag():
    html = ('<script type="application/json" id="ktc-players">[{"playerName": "A", "playerID": 1}]</script>'
            "<script>var playersArray = JSON.parse(document.getElementById('ktc-players').textContent);</script>")
    assert ktc.extract(html) == [{"playerName": "A", "playerID": 1}]


def test_ktc_reads_old_players_array():
    html = '<script>var playersArray = [{"playerName": "A", "playerID": 1}];\nvar x = 1;</script>'
    assert ktc.extract(html) == [{"playerName": "A", "playerID": 1}]


def test_ktc_empty_players_array_is_an_error():
    html = "<script>var playersArray = [];\nvar ktcPoolReady = ktcFetchPlayerPool('dynasty', 'v');</script>"
    with pytest.raises(ValueError, match="no longer includes its player list"):
        ktc.extract(html)


def test_missing_source_warns_on_every_page(tmp_path):
    raw = build()
    raw["ktc"] = raw["ktc_dd"] = None  # KTC's page and Dynasty Daddy's copy both missing
    raw.setdefault("errors", {})["ktc"] = "ValueError: blocked"
    rep = main.analyze(raw, today=TODAY)
    assert [n for n, _ in rep["consensus"].dropped] == ["KeepTradeCut"]
    render.write_site(rep, tmp_path)
    for page in ("index.html", "league.html", "trades.html"):
        html = (tmp_path / page).read_text()
        assert "Values are missing a source today" in html
        assert "KeepTradeCut was left out (ValueError: blocked)" in html


@pytest.fixture(scope="module")
def report():
    return main.analyze(build(), today=TODAY)


def test_all_four_sources_used(report):
    assert {s.name for s in report["consensus"].used} == {
        "FantasyCalc", "KeepTradeCut", "FantasyPros (via DynastyProcess)", "RosterAudit"}
    assert not report["consensus"].dropped
    ktc_src = next(s for s in report["consensus"].used if s.name == "KeepTradeCut")
    assert ktc_src.via == ""  # KTC's own page worked, so Dynasty Daddy wasn't needed


def test_dynasty_daddy_stands_in_when_ktc_fails():
    raw = build()
    raw["ktc"] = []
    rep = main.analyze(raw, today=TODAY)
    ktc_src = next(s for s in rep["consensus"].used if s.name == "KeepTradeCut")
    assert ktc_src.via == "Dynasty Daddy" and len(ktc_src.players) > 300
    assert ktc_src.picks[(2027, 1, "early")] == 6000
    assert not rep["consensus"].dropped


def test_rosteraudit_keeps_only_skill_players():
    from advisor.sources import rosteraudit
    db = {"1": {"position": "WR"}, "2": {"position": "K"}, "3": {"position": "QB"}}
    got = rosteraudit.slim({"1": {"sf": 10, "1qb": 12}, "2": {"sf": 5, "1qb": 5}, "3": {"sf": 9, "1qb": 0},
                            "attribution": "Values by RosterAudit.com"}, db)
    assert got == {"1": 12}


def test_finds_my_team(report):
    assert report["me"].owner == "Racsoturtle"


def test_traded_picks_move(report):
    me = report["me"]
    mine = {(p.year, p.round, p.original_roster_id) for p in me.picks}
    assert (2027, 1, 3) in mine  # got team 3's first
    assert (2027, 2, 7) not in mine  # traded own second away
    assert sum(len(t.picks) for t in report["teams"]) == 16 * 3 * 3


def test_allplay_adds_up(report):
    weeks = report["completed_weeks"]
    for t in report["teams"]:
        assert t.allplay_wins + t.allplay_losses <= 15 * weeks
    assert sum(t.allplay_wins for t in report["teams"]) == sum(t.allplay_losses for t in report["teams"])


def test_value_lineup_fills_skill_slots(report):
    for t in report["teams"]:
        assert sum(p.in_value_lineup for p in t.players) <= 8


def test_first_pick_is_worth_more_than_second(report):
    c = report["consensus"]
    assert c.pick(2027, 1, "early") > c.pick(2027, 1, "late") > c.pick(2027, 2, "mid")
    assert c.pick(2029, 1) == c.pick(2028, 1)  # no source prices 2029 yet


def test_site_builds(report, tmp_path):
    render.write_site(report, tmp_path)
    home = (tmp_path / "index.html").read_text()
    assert "Roster by consensus value" in home
    assert (tmp_path / "league.html").exists()
    assert "Values are missing a source today" not in home


def test_snapshot_round_trip(tmp_path):
    raw = build()
    main.save_snapshot(raw, tmp_path)
    again = main.analyze(main.load_snapshot(tmp_path), today=TODAY)
    first = main.analyze(raw, today=TODAY)
    assert again["me"].total_value == pytest.approx(first["me"].total_value)
    assert again["completed_weeks"] == 4


def test_missing_source_still_builds():
    raw = build()
    raw["ktc"] = raw["ktc_dd"] = None
    raw["errors"] = {"ktc": "HTTPError: 403"}
    rep = main.analyze(raw, today=TODAY)
    assert [n for n, _ in rep["consensus"].dropped] == ["KeepTradeCut"]
    assert "403" in rep["consensus"].dropped[0][1]


def test_values_cache_only_downloads_sources_older_than_three_hours():
    from datetime import datetime, timedelta, timezone
    from advisor import values
    now = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)
    calls = []

    def fetch(key, ok=True):
        def fn():
            calls.append(key)
            if not ok:
                raise RuntimeError("down")
            return [key]
        return fn

    cache = {"sources": {"fantasycalc": {"at": (now - timedelta(hours=1)).isoformat(), "data": ["old fc"]},
                         "ktc_dd": {"at": (now - timedelta(hours=4)).isoformat(), "data": ["old dd"]},
                         "rosteraudit": {"at": (now - timedelta(days=1)).isoformat(), "data": ["old ra"]}}}
    new, errors = values.refresh(cache, {}, now, {"fantasycalc": fetch("fantasycalc"), "ktc_dd": fetch("ktc_dd"),
                                                  "rosteraudit": fetch("rosteraudit", ok=False),
                                                  "dp_values": fetch("dp_values")})
    assert calls == ["ktc_dd", "rosteraudit", "dp_values"]  # FantasyCalc is under 3 hours old
    assert new["sources"]["fantasycalc"]["data"] == ["old fc"]
    assert new["sources"]["ktc_dd"] == {"at": now.isoformat(), "data": ["ktc_dd"]}
    assert new["sources"]["rosteraudit"]["data"] == ["old ra"] and "rosteraudit" in errors  # kept on failure
    raw = values.into_raw({"errors": {"ktc": "403"}}, new, errors)
    assert raw["ktc_dd"] == ["ktc_dd"] and raw["ktc"] is None and "ktc" not in raw["errors"]
    assert raw["values_at"]["ktc_dd"] == now.isoformat() and raw["values_updated"] == now.isoformat()


def test_lineup_fills_every_slot_and_skips_out_players(report):
    a = report["advice"]
    assert [s.slot for s in a.slots] == ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "FLEX", "K", "DEF"]
    db = report["players_db"]
    assert all(s.pid for s in a.slots)
    assert not any(db[s.pid].get("injury_status") == "Out" for s in a.slots)


def test_lineup_changes_swap_within_eligible_slots(report):
    db = report["players_db"]
    for start, sit, gain in report["advice"].changes:
        assert gain >= 0
        if sit:
            assert db[sit]["position"] in ("RB", "WR", "TE") or db[sit]["position"] == db[start]["position"]


def test_odds_are_probabilities(report):
    o = report["odds"]
    assert sum(o.playoff.values()) == pytest.approx(6)
    assert all(0 <= p <= 1 for p in o.playoff.values())
    assert report["call"][0] in ("Contend", "Hold", "Retool")


def test_stronger_team_has_better_odds(report):
    o = report["odds"]
    best = max(o.weekly_mean, key=o.weekly_mean.get)
    worst = min(o.weekly_mean, key=o.weekly_mean.get)
    assert o.playoff[best] >= o.playoff[worst]


def test_projection_scoring_uses_league_rules():
    from advisor.projections import score
    assert score({"pass_yd": 250, "pass_td": 2, "pass_int": 1, "gp": 1}, {"pass_yd": 0.04, "pass_td": 4, "pass_int": -1}) == pytest.approx(17)


def test_waiver_flags_need_real_gain(report):
    from advisor import config
    for f in report["waivers"]:
        if f.kind == "this week":
            assert f.gain >= config.WAIVER_WEEKLY_GAIN
        else:
            assert f.gain >= config.WAIVER_VALUE_GAIN


def test_summary_mentions_call_and_link(report):
    assert "Playoff odds" in report["summary"]
    assert "racsoturtle.github.io" in report["summary"]


def test_offseason_skips_weekly_parts():
    raw = build()
    raw["sleeper"]["state"]["season_type"] = "off"
    rep = main.analyze(raw, today=TODAY)
    assert rep["week"] is None
    assert not rep["odds"].playoff


def test_trade_ideas_follow_the_rules(report):
    from advisor import config
    ideas = report["trade_ideas"]
    assert ideas
    for i in ideas:
        assert config.TRADE_MIN_EDGE <= i.edge <= config.TRADE_MAX_TRUE_EDGE
        assert i.league_edge <= config.TRADE_MAX_EDGE
        assert i.partner.roster_id != report["me"].roster_id
        assert i.kind in ("lineup", "picks", "upgrade")
        if i.kind == "lineup":
            assert i.their_lineup_change > 0
            if report["call"][0] == "Hold":
                assert i.my_points_change >= -config.HOLD_MAX_POINTS_LOSS


def test_trade_list_is_ranked_by_value_gained_and_spread_out(report):
    from collections import Counter
    from advisor import config
    offers = report["trade_offers"]
    gains = [round(i.gain) for i in offers]
    assert gains == sorted(gains, reverse=True)
    assert max(Counter(i.partner.roster_id for i in offers).values()) <= config.TRADE_IDEAS_PER_PARTNER
    assert len({i.key for i in offers}) == len(offers)
    uses = Counter(a.key for i in offers for a in i.give)
    assert max(uses.values()) <= config.TRADE_ASSET_REPEATS
    assert {"lineup", "picks", "upgrade"} >= {i.kind for i in offers}


def test_trades_are_still_listed_after_the_deadline():
    raw = build()
    raw["sleeper"]["league"]["settings"]["trade_deadline"] = 3  # sample league is in week 5
    rep = main.analyze(raw, today=TODAY)
    assert rep["call"][0] == "Past deadline"
    assert rep["trade_ideas"]


def test_package_value_discounts_depth():
    from advisor.trades import Asset, package_value
    star = [Asset("a", "Star", 6000)]
    two = [Asset("b", "Mid", 3000), Asset("c", "Mid", 3000)]
    assert package_value(two) < 6000 == package_value(star)


def test_trade_ideas_by_call_differ(report):
    from advisor import trades
    args = (report["teams"], report["me"])
    rp = report["league"]["roster_positions"]
    pg = report["week_proj"].per_game
    for i in trades.find(*args, "Contend", rp, pg):
        assert i.my_points_change >= 0


def test_checker_data_is_complete(report):
    d = report["checker"]
    assert d["me"] == report["me"].roster_id
    assert len(d["teams"]) == 16
    assert all(t["players"] for t in d["teams"])
    assert sum(len(t["picks"]) for t in d["teams"]) == 16 * 3 * 3


def test_implied_premium_balances_the_trade():
    from advisor.history import implied
    assert implied([(1000, True)], [1300]) == pytest.approx(1.3)
    # A player thrown in with the 1st counts at full value, the 1st carries the rest.
    from advisor import config
    w = config.PACKAGE_WEIGHTS
    m = implied([(3000, False), (2000, True)], [3000 + 0.85 * 2000 * 1.2])
    assert m == pytest.approx(1.2, abs=1e-6) and w[1] == 0.85


def test_only_clean_first_round_sales_measure_the_premium(report):
    from advisor import history
    trades = build()["league_trades"]
    assert [t["transaction_id"] for t in history.measurable(trades)] == ["t1", "t2"]
    three_way = dict(trades[0], roster_ids=[1, 2, 3])
    three_way["adds"] = {"a": 1, "b": 2, "c": 3}
    assert history.seller(three_way) is None


def test_premium_uses_each_source_as_a_vote_and_shrinks(report):
    from advisor import config
    pp = report["pick_premium"]
    t1 = next(t for t in pp.trades if t.seller == "Team 2")
    t2 = next(t for t in pp.trades if t.seller == "Team 4")
    assert len(t1.by_source) == 3
    assert list(t2.by_source) == ["FantasyCalc"]  # KTC was missing a reading
    assert pp.raw == pytest.approx(1.3, abs=0.01)
    # Two trades worth 1 + 1/3 votes, pulled toward 1.0 by the prior.
    assert pp.weight == pytest.approx(4 / 3)
    assert 1.0 < pp.multiplier < pp.raw
    assert config.PREMIUM_RANGE[0] <= pp.multiplier <= config.PREMIUM_RANGE[1]


def test_no_history_means_no_premium():
    raw = build()
    raw["league_trades"] = []
    rep = main.analyze(raw, today=TODAY)
    assert rep["pick_premium"].multiplier == 1.0
    # Without a premium the two views differ only by who has to cut a player.
    from advisor import trades
    for i in rep["trade_ideas"]:
        nums = trades.evaluate(*_states(rep, i.partner), list(i.give), list(i.get), 1.0)
        if not nums["my_cut"] and not nums["their_cut"]:
            assert i.league_edge == pytest.approx(i.edge)


def test_trade_ideas_look_fair_at_league_prices(report):
    from advisor import config
    for i in report["trade_ideas"]:
        assert i.edge >= config.TRADE_MIN_EDGE
        assert i.edge <= config.TRADE_MAX_TRUE_EDGE
        assert i.league_edge <= config.TRADE_MAX_EDGE + 1e-9


def test_premium_lets_oscar_ask_more_for_a_first(report):
    from advisor import trades
    me = report["me"]
    rp = report["league"]["roster_positions"]
    pg = report["week_proj"].per_game
    ideas = trades.find(report["teams"], me, "Retool", rp, pg, premium=1.4)
    selling = [i for i in ideas if any(a.first for a in i.give) and not any(a.first for a in i.get)]
    for i in selling:
        assert i.league_edge < i.edge


def test_price_reuses_cache_and_retries_failures(monkeypatch):
    from advisor import history
    raw = build()
    calls = []

    def fc(self, key, day):
        calls.append(("fc", key))
        return 100.0

    def ktc(self, key, day):
        raise ConnectionError("network")

    monkeypatch.setattr(history.Pricer, "fc", fc)
    monkeypatch.setattr(history.Pricer, "ktc", ktc)
    monkeypatch.setattr(history.Pricer, "prime_dp", lambda self, earliest: None)
    cache = {"t1": raw["trade_prices"]["t1"]}
    out = history.price(raw["league_trades"], raw["sleeper"]["players"], raw["fantasycalc"], raw["ktc"],
                        raw["dp_ids"], cache)
    assert out["t1"] == cache["t1"]  # nothing fetched again
    assert "FantasyCalc" in out["t2"]
    assert "KeepTradeCut" not in out["t2"]  # network error: try again tomorrow
    assert all(k in raw["trade_prices"]["t2"]["FantasyCalc"] for _, k in calls)


def test_ktc_slug():
    from advisor.sources.ktc import slug_for
    assert slug_for("De'Von Achane", 1398) == "de-von-achane-1398"
    assert slug_for("Marvin Harrison Jr.", 1585) == "marvin-harrison-jr-1585"


def _day(raw, d, denied=None, log=None):
    raw = dict(raw, denied=denied, trade_log=log)
    return main.analyze(raw, today=d)


def test_trade_log_counts_days_and_revalues():
    from datetime import timedelta
    raw = build()
    one = _day(raw, TODAY)
    ideas = one["trade_ideas"]
    log = one["trade_log"]
    assert set(log["ideas"]) == {i.key for i in ideas}
    assert all(e["days_recommended"] == 1 for e in log["ideas"].values())
    again = _day(raw, TODAY, log=log)  # a second build the same day
    assert all(e["days_recommended"] == 1 for e in again["trade_log"]["ideas"].values())
    nxt = _day(raw, TODAY + timedelta(days=1), log=again["trade_log"])
    e = nxt["trade_log"]["ideas"][ideas[0].key]
    assert e["days_recommended"] == 2 and e["first_seen"] == TODAY.isoformat()
    assert [c[0] for c in e["checks"]] == [TODAY.isoformat(), (TODAY + timedelta(days=1)).isoformat()]
    top = next(r for r in nxt["log_rows"] if r.key == ideas[0].key)
    assert top.status == "recommended" and top.edge == pytest.approx(ideas[0].edge)


def test_denied_offer_is_kept_but_not_suggested():
    raw = build()
    one = _day(raw, TODAY)
    key = one["trade_ideas"][0].key
    two = _day(raw, TODAY, denied={key: "https://github.com/x/issues/5"}, log=one["trade_log"])
    assert key not in {i.key for i in two["trade_ideas"]}
    row = next(r for r in two["log_rows"] if r.key == key)
    assert row.status == "denied" and row.entry["issue"].endswith("/5")
    # GitHub unreachable: the mark in the log still holds.
    three = _day(raw, TODAY, denied=None, log=two["trade_log"])
    assert key not in {i.key for i in three["trade_ideas"]}
    # Issue closed: the offer can come back.
    four = _day(raw, TODAY, denied={}, log=three["trade_log"])
    assert key in {i.key for i in four["trade_ideas"]}


def test_offer_with_a_moved_player_is_marked_gone():
    raw = build()
    one = _day(raw, TODAY)
    log = one["trade_log"]
    old = dict(next(iter(log["ideas"].values())), get=[["nobody", "Long Gone"]])
    log["ideas"]["0000000000"] = old
    two = _day(raw, TODAY, log=log)
    row = next(r for r in two["log_rows"] if r.key == "0000000000")
    assert row.status == "gone" and "Long Gone" in row.note and row.edge is None


def test_deny_link_round_trips_through_issue_title(monkeypatch):
    from urllib.parse import parse_qs, urlparse
    from advisor import github
    url = github.deny_url("abc123def0", "Team 2", ["Puka Nacua"], ["James Cook", "2029 1st"])
    title = parse_qs(urlparse(url).query)["title"][0]
    assert github._KEY.match(title).group(1) == "abc123def0"

    class Resp:
        def json(self):
            return [{"title": title, "user": {"login": "Racsoturtle"}, "html_url": "u1"},
                    {"title": title.replace("abc123def0", "fff123def0"), "user": {"login": "someone"}, "html_url": "u2"},
                    {"title": "Thursday summary", "user": {"login": "Racsoturtle"}, "html_url": "u3"}]

    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(github.http, "get", lambda *a, **k: Resp())
    assert github.denied_issues() == {"abc123def0": "u1"}


def test_backup_offers_follow_the_top_ideas(report, tmp_path):
    from advisor import config
    offers, ideas = report["trade_offers"], report["trade_ideas"]
    assert offers[:len(ideas)] == ideas and len(ideas) <= config.TRADE_IDEAS
    assert len(offers) <= config.TRADE_IDEAS + config.TRADE_BACKUPS
    render.write_site(report, tmp_path)
    page = (tmp_path / "trades.html").read_text()
    assert page.count('class="btn deny"') == len(offers)


def test_live_data_covers_every_rostered_player(report, tmp_path):
    import json
    render.write_site(report, tmp_path)
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["me"] == report["me"].roster_id
    assert live["fetched_at"] > 0
    for t in report["teams"]:
        for p in t.players:
            assert p.pid in live["players"]
    assert 'id="refresh-btn"' in (tmp_path / "index.html").read_text()


def _refresh_raw(raw, morning):
    """What the Refresh button hands the analysis: this morning's trimmed data,
    flagged as a refresh."""
    import json
    from advisor import bundle
    slim = json.loads(json.dumps(bundle.slim(raw, morning)))
    slim["trade_log"] = morning["trade_log"]
    slim["refreshed"] = True
    slim["morning_fetched_at"] = slim["fetched_at"]
    return slim


def test_refresh_on_trimmed_data_matches_the_morning_pages(tmp_path):
    raw = build()
    morning = main.analyze(raw, today=TODAY)
    again = main.analyze(_refresh_raw(raw, morning), today=TODAY)
    assert again["is_refresh"]
    assert [i.key for i in again["trade_offers"]] == [i.key for i in morning["trade_offers"]]
    render.write_site(morning, tmp_path / "a")
    render.write_site(again, tmp_path / "b")
    import re

    def same(text):  # build times and the refreshed-page flag differ by design
        return re.sub(r"\d{13}|updated [^<·]*|true|false", "", text)

    for page in ("lineup.html", "waivers.html", "league.html", "index.html", "trades.html", "checker.json"):
        assert same((tmp_path / "a" / page).read_text()) == same((tmp_path / "b" / page).read_text()), page


def test_refresh_searches_again_on_new_values():
    """Newer values from the data branch change the blend, and the trade
    search runs again on them, so the list can change."""
    raw = build()
    morning = main.analyze(raw, today=TODAY)
    r = _refresh_raw(raw, morning)
    target = morning["trade_offers"][0].get[0].key
    for row in r["fantasycalc"]:  # FantasyCalc now prices that player far higher
        if row["player"].get("sleeperId") == target:
            row["value"] *= 3
    r["ktc"] = []  # and KTC's page is down, so Dynasty Daddy's KTC values step in
    after = main.analyze(r, today=TODAY)
    assert after["consensus"].player(target) > morning["consensus"].player(target)
    assert next(s for s in after["consensus"].used if s.name == "KeepTradeCut").via == "Dynasty Daddy"
    assert [i.key for i in after["trade_offers"]] != [i.key for i in morning["trade_offers"]]
    for i in after["trade_offers"]:
        assert i.league_edge <= 0.10 + 1e-9


def test_refresh_searches_again_when_my_roster_changed(tmp_path):
    raw = build()
    morning = main.analyze(raw, today=TODAY)
    me = morning["me"]
    r = _refresh_raw(raw, morning)
    roster = next(x for x in r["sleeper"]["rosters"] if x["roster_id"] == me.roster_id)
    gone = morning["trade_offers"][0].give[0].key
    if gone.startswith("pick:"):
        gone = next(p for p in roster["players"])
    roster["players"].remove(gone)
    after = main.analyze(r, today=TODAY)
    assert after["trade_offers"]
    assert all(gone not in {a.key for a in i.give} for i in after["trade_offers"])
    assert gone not in {p.pid for p in after["me"].players}
    assert all(f.drop != gone for f in after["waivers"])


def test_bundle_writes_the_engine_files(report, tmp_path):
    import json
    import zipfile
    from advisor import bundle
    raw = build()
    bundle.write(raw, main.analyze(raw, today=TODAY), tmp_path)
    names = zipfile.ZipFile(tmp_path / "engine" / "app.zip").namelist()
    assert "advisor/main.py" in names and "advisor/templates/base.html" in names
    slim = json.loads((tmp_path / "engine" / "raw.json").read_text())
    assert slim["ktc_dd"] and slim["rosteraudit"] and slim["values_url"].endswith("/data/values_browser.json")
    assert "fixed_offers" not in slim
    assert "FullRefresh" in (tmp_path / "engine" / "refresh.js").read_text()


def test_trades_that_cant_measure_the_price_are_listed_with_a_reason(report, tmp_path):
    left = report["trades_left_out"]
    assert len(left) == 1 and "both ways" in left[0][2] and left[0][1] == ["Team 1", "Team 8"]
    render.write_site(report, tmp_path)
    assert "Not counted:" in (tmp_path / "picks.html").read_text()


def test_refresh_counts_a_first_round_trade_made_since_the_morning():
    import copy
    raw = build()
    morning = main.analyze(raw, today=TODAY)
    r = _refresh_raw(raw, morning)
    t = copy.deepcopy(next(x for x in r["league_trades"] if x["transaction_id"] == "t1"))
    t["transaction_id"], t["status_updated"] = "new1", t["status_updated"] + 10 ** 9
    r["league_trades"].append(t)
    after = main.analyze(r, today=TODAY)
    assert "new1" in after["trade_prices"] and set(after["trade_prices"]["new1"]) == {
        "FantasyCalc", "KeepTradeCut", "FantasyPros (via DynastyProcess)"}
    assert len(after["pick_premium"].counted) == len(morning["pick_premium"].counted) + 1
    # The morning build never prices from today's values; it uses each source's history.
    assert "new1" not in morning["trade_prices"]


def _states(rep, partner):
    from advisor import trades
    rp = rep["league"].get("roster_positions", [])
    size = sum(1 for s in rp if s not in ("IR", "TAXI"))
    pg = rep["week_proj"].per_game
    return trades.TeamState(rep["me"], rp, size, pg), trades.TeamState(partner, rp, size, pg)


def test_a_partners_forced_cut_is_not_value_oscar_gets(report):
    """Their taxi player for Oscar's active player: they have to cut someone to
    make room. That costs them, but Oscar doesn't receive the cut player."""
    from advisor import trades
    me, them = _states(report, report["me"])[0], None
    for partner in report["teams"]:
        if partner.roster_id == report["me"].roster_id:
            continue
        st = _states(report, partner)[1]
        taxi = [a for a in trades.assets_for(partner, 0) if a.pos and
                next(p for p in partner.players if p.pid == a.key).status == "taxi"]
        mine = [a for a in trades.assets_for(report["me"], 0) if a.pos]
        for g in taxi:
            for m in mine:
                nums = trades.evaluate(me, st, [m], [g], 1.0)
                if nums["their_cut"]:
                    them = (st, m, g, nums)
                    break
            if them:
                break
        if them:
            break
    assert them, "sample league has no taxi swap that forces a cut"
    st, m, g, nums = them
    assert nums["get_value"] == pytest.approx(trades.package_value([g]))
    cut = sum(p.value for p in nums["their_cut"])
    assert nums["league_edge"] == pytest.approx((g.value + cut - m.value) / m.value)


def _search(report, fn):
    from advisor import trades
    return getattr(trades, fn)(report["teams"], report["me"], report["call"][0], report["league"]["roster_positions"],
                               report["week_proj"].per_game, report["pick_premium"].multiplier)


def test_spare_pick_deals_turn_several_picks_into_one_better_asset(monkeypatch):
    from advisor import config, trades
    # The sample league only has a spare-pick deal with the three original
    # sources weighted equally.
    monkeypatch.setattr(config, "SOURCE_WEIGHTS", {})
    raw = build()
    raw["rosteraudit"] = None
    report = main.analyze(raw, today=TODAY)
    deals = _search(report, "find_pick_deals")
    assert deals, "sample league should have at least one spare-pick deal"
    for i in deals:
        assert 2 <= len(i.give) <= 3 and len(i.get) == 1
        assert all(trades.pick_round(a) in config.PICK_DEAL_ROUNDS for a in i.give)
        assert i.get[0].value > max(a.value for a in i.give)
        assert config.TRADE_MIN_EDGE <= i.edge <= config.TRADE_MAX_TRUE_EDGE
        assert i.league_edge <= config.TRADE_MAX_EDGE and i.their_lineup_change >= 0
        assert "fewer rookie" in i.reason
    room = report["pick_room"]
    assert room["normal"] == 3 and room["drafts"] and room["taxi_slots"] == 5


def test_pick_upgrades_add_picks_to_a_player_for_a_better_player(report):
    from advisor import config, trades
    deals = _search(report, "find_pick_upgrades")
    assert deals, "sample league should have at least one pick-sweetened upgrade"
    for i in deals:
        players = [a for a in i.give if a.pos]
        picks = [a for a in i.give if a.pos is None]
        assert len(players) == 1 and 1 <= len(picks) <= config.PICK_UPGRADE_MAX_PICKS
        assert all(trades.pick_round(a) in config.PICK_DEAL_ROUNDS for a in picks)
        assert 1 <= len(i.get) <= 2 and all(a.pos in config.PICK_UPGRADE_TARGETS for a in i.get)
        assert max(a.value for a in i.get) >= players[0].value * (1 + config.PICK_UPGRADE_STEP)
        assert config.TRADE_MIN_EDGE <= i.edge <= config.TRADE_MAX_TRUE_EDGE
        assert i.league_edge <= config.TRADE_MAX_EDGE  # their lineup may get worse here
        assert "move up to" in i.reason
    mine = [a.key for i in deals for a in i.give + i.get if a.pos]
    assert len(mine) == len(set(mine))  # each player in one offer only


def test_trades_page_is_one_ranked_list(report, tmp_path):
    from advisor import config, trades
    render.write_site(report, tmp_path)
    page = (tmp_path / "trades.html").read_text()
    assert f"The {config.TRADE_IDEAS} best-value trades you can offer" in page
    assert page.count('class="card trade offer"') == len(report["trade_offers"])
    assert page.count(" hidden>") >= max(0, len(report["trade_offers"]) - config.TRADE_IDEAS)
    for i in report["trade_ideas"]:
        assert i.partner.team_name in page and trades.KINDS[i.kind] in page
    assert "Values as of" in page or report["values_updated"] is None
    assert '<a href="picks.html">1st picks</a> page' in page  # links to the 1st picks page
    footer = (tmp_path / "index.html").read_text()
    assert "weighted blend of" in footer and "RosterAudit.com" in footer


def test_each_profile_sees_the_site_from_its_own_team(tmp_path, monkeypatch):
    import hashlib
    import json
    import sys
    from advisor import config
    monkeypatch.setitem(config.PROFILES["jawsh"], "username", "Manager2")
    main.save_snapshot(build(), tmp_path / "snap")
    log = tmp_path / "trade_log.json"
    monkeypatch.setattr(sys, "argv", ["advisor", "--offline", str(tmp_path / "snap"), "--out", str(tmp_path / "site"),
                                      "--log", str(log)])
    main.main()
    site = tmp_path / "site"
    login = (site / "index.html").read_text()
    assert "Oscar" in login and "Jawsh" in login and "Cywinski0" not in login
    assert "Your free trial has ended." in login
    for key, password in (("oscar", "Cywinski0"), ("jawsh", "Cywinski0")):
        digest = hashlib.sha256(f"dynasty-advisor:{key}:{password}".encode()).hexdigest()
        assert digest == config.PROFILES[key]["password_sha256"] and digest in login
    oscar = json.loads((site / "oscar" / "live.json").read_text())["me"]
    jawsh = json.loads((site / "jawsh" / "live.json").read_text())["me"]
    assert oscar != jawsh
    assert json.loads((site / "jawsh" / "engine" / "raw.json").read_text())["profile"] == "jawsh"
    page = (site / "jawsh" / "trades.html").read_text()
    assert '"jawsh"' in page and "dynasty-advisor-jawsh:denied" in page
    assert config.PROFILES["jawsh"]["password_sha256"] in page  # an old-password sign-in is sent back
    assert log.exists() and (tmp_path / "trade_log_jawsh.json").exists()
    assert "url=index.html" in (site / "trades.html").read_text()
    assert (site / "trade_prices.json").exists() and (site / "summary.md").exists()


def test_refresh_keeps_the_profile(tmp_path, monkeypatch):
    from advisor import config
    monkeypatch.setitem(config.PROFILES["jawsh"], "username", "Manager2")
    raw = build()
    morning = main.analyze(raw, today=TODAY, profile="jawsh")
    assert morning["me"].owner == "Manager2"
    again = main.analyze(_refresh_raw(raw, morning), today=TODAY)
    assert again["me"].roster_id == morning["me"].roster_id and again["profile"]["key"] == "jawsh"


def test_a_profile_missing_from_the_league_is_skipped(tmp_path, monkeypatch):
    import sys
    from advisor import config
    monkeypatch.setitem(config.PROFILES["jawsh"], "username", "nobody")
    main.save_snapshot(build(), tmp_path / "snap")
    monkeypatch.setattr(sys, "argv", ["advisor", "--offline", str(tmp_path / "snap"), "--out", str(tmp_path / "site")])
    main.main()
    assert (tmp_path / "site" / "oscar" / "index.html").exists() and not (tmp_path / "site" / "jawsh").exists()
    assert "Team not found" in (tmp_path / "site" / "index.html").read_text()


def test_picks_page_tracks_the_league_price(report, tmp_path):
    from advisor import picks
    pg = report["picks_page"]
    pp = report["pick_premium"]
    # Every trade that moved a 1st is listed, priced or not.
    assert len(pg.rows) == 3 and sum(r.firsts for r in pg.rows) == 4
    assert [r.reason for r in pg.rows if not r.multiplier] == ["1sts went both ways"]
    assert [r.picks_only for r in pg.rows].count(True) == 1 and len(pg.swaps) == 1
    # The running price ends at the price the trade search uses.
    assert len(pg.trend) == len(pp.counted)
    assert pg.trend[-1][2] == pytest.approx(pp.multiplier)
    # Sellers and buyers are credited; the buyer of team 2's 1st paid what it sold at.
    t2 = next(t for t in pg.teams if t.name == "Team 2")
    t9 = next(t for t in pg.teams if t.name == "Team 9")
    assert t2.sold == 1 and t9.bought == 1 and t2.sold_at == pytest.approx(t9.bought_at)
    # Today's prices are consensus value at the league price, next year split by tier.
    first = pg.prices[0]
    assert first.tier == "early" and first.league_value == pytest.approx(first.value * pp.multiplier)
    assert {r.tier for r in pg.prices[3:]} == {"any"}
    assert pg.mine and all(lv == pytest.approx(v * pp.multiplier) for _, v, lv in pg.mine)
    assert picks.chart(pg.trend)["dots"]
    render.write_site(report, tmp_path)
    page = (tmp_path / "picks.html").read_text()
    assert "What a 1st costs here today" in page and "<svg" in page
    assert 'href="picks.html"' in (tmp_path / "trades.html").read_text()


def test_picks_page_without_trades():
    from advisor import picks
    raw = build()
    raw["league_trades"] = []
    rep = main.analyze(raw, today=TODAY)
    assert rep["picks_page"].rows == [] and picks.chart(rep["picks_page"].trend) is None


def test_lineup_week_runs_through_the_playoffs():
    from advisor import sleeper
    league = {"season": "2026", "settings": {"playoff_week_start": 15, "playoff_teams": 8}}
    state = {"season": "2026", "season_type": "regular", "week": 15}
    assert sleeper.last_playoff_week(league) == 17
    assert sleeper.current_week(league, state) is None
    assert sleeper.lineup_week(league, state) == 15
    assert sleeper.lineup_week(league, dict(state, week=18)) is None
    assert sleeper.lineup_week(league, dict(state, season_type="off")) is None


def _playoff_report():
    raw = build(weeks_played=14)
    me = next(u["user_id"] for u in raw["sleeper"]["users"] if u["display_name"] == "Racsoturtle")
    my_rid = next(r["roster_id"] for r in raw["sleeper"]["rosters"] if r["owner_id"] == me)
    rows = [dict(r, points=0.0) for r in raw["sleeper"]["matchups"][14]]
    raw["sleeper"]["matchups"][15] = rows
    opp = next(r["roster_id"] for r in rows if r["matchup_id"] == next(
        m["matchup_id"] for m in rows if m["roster_id"] == my_rid) and r["roster_id"] != my_rid)
    raw["sleeper"]["brackets"] = {"winners": [{"r": 1, "m": 1, "t1": my_rid, "t2": opp},
                                              {"r": 2, "m": 2}, {"r": 3, "m": 3, "p": 1}], "losers": []}
    return raw, my_rid, opp


def test_playoff_week_still_gets_lineup_advice(tmp_path):
    raw, my_rid, opp = _playoff_report()
    rep = main.analyze(raw, today=TODAY)
    assert rep["week"] is None and rep["lineup_week"] == 15
    assert all(s.pid for s in rep["advice"].slots)
    m = rep["matchup"]
    assert m and m.opponent_id == opp and m.stage == "Quarterfinals" and m.stakes == "winners"
    assert 0 < m.win_prob < 1 and m.my_projected > 0 and m.opp_projected > 0
    render.write_site(rep, tmp_path)
    page = (tmp_path / "lineup.html").read_text()
    assert "Quarterfinals" in page and "to beat" in page and "no games" not in page


def test_players_whose_game_started_are_locked():
    raw, my_rid, _ = _playoff_report()
    s = raw["sleeper"]
    roster = next(r for r in s["rosters"] if r["roster_id"] == my_rid)
    starter = roster["starters"][1]  # an RB
    bench = [p for p in roster["players"] if p not in roster["starters"] and p not in (roster.get("taxi") or [])]
    teams_ = {s["players"][starter]["team"]} | {s["players"][p]["team"] for p in bench}
    s["schedule"] = [{"week": 15, "date": "2026-12-17", "home": t, "away": f"X{i}", "status": "complete"}
                     for i, t in enumerate(sorted(t for t in teams_ if t))]
    for m in s["matchups"][15]:
        if m["roster_id"] == my_rid:
            m["players_points"] = {starter: 1.5}
    rep = main.analyze(raw, today=TODAY)
    a = rep["advice"]
    assert a.slots[1].pid == starter and a.slots[1].points == 1.5
    started_bench = {p for p in bench if s["players"][p]["team"] in teams_ and p != starter}
    assert not started_bench & {x.pid for x in a.slots}


def test_playoff_spots_split_by_division():
    from advisor.odds import qualifiers
    wins = {1: 10, 2: 9, 3: 8, 4: 7, 5: 3, 6: 2, 7: 1, 8: 0}
    pf = {rid: 100.0 for rid in wins}
    divisions = {1: 1, 2: 1, 3: 1, 4: 1, 5: 2, 6: 2, 7: 2, 8: 2}
    # The top 4 overall all play in division 1, but each division sends two.
    assert sorted(qualifiers(list(wins), wins, pf, 4, divisions)) == [1, 2, 5, 6]
    assert sorted(qualifiers(list(wins), wins, pf, 4, {})) == [1, 2, 3, 4]


def test_no_divisions_means_league_wide():
    from advisor.odds import division_of
    rosters = [{"roster_id": 1, "settings": {"division": 1}}, {"roster_id": 2, "settings": {"division": 2}}]
    assert division_of(rosters, {"settings": {"divisions": 2}}) == {1: 1, 2: 2}
    assert division_of(rosters, {"settings": {}}) == {}
    assert division_of([{"roster_id": 1, "settings": {}}] + rosters[1:], {"settings": {"divisions": 2}}) == {}


def test_division_odds_add_up():
    raw = build()
    raw["sleeper"]["league"]["settings"].update(divisions=2, playoff_teams=8)
    for r in raw["sleeper"]["rosters"]:
        r["settings"]["division"] = 1 if r["roster_id"] <= 8 else 2
    o = main.analyze(raw, today=TODAY)["odds"]
    assert sum(o.playoff.values()) == pytest.approx(8)
    for div in (1, 2):
        assert sum(p for rid, p in o.playoff.items() if o.divisions[rid] == div) == pytest.approx(4)


def test_points_already_scored_this_week_count():
    from advisor.odds import in_progress
    rows = [
        {"roster_id": 1, "matchup_id": 1, "points": 30.0, "starters": ["a", "b", "0"], "players_points": {"a": 30.0, "b": 0}},
        {"roster_id": 2, "matchup_id": 1, "points": 0.0, "starters": ["c", "d"], "players_points": {}},
    ]
    proj = {"a": 20.0, "b": 10.0, "c": 15.0, "d": 15.0}.get
    assert in_progress(rows, proj) == {1: (30.0, 10.0, 30.0), 2: (0.0, 30.0, 30.0)}
    assert in_progress([dict(r, points=0.0) for r in rows], proj) is None


def test_live_lead_raises_odds():
    raw = build()
    week = raw["sleeper"]["state"]["week"]
    rows = raw["sleeper"]["matchups"][week]
    base = main.analyze(build(), today=TODAY)["odds"]
    team = min(base.playoff, key=lambda rid: abs(base.playoff[rid] - 0.5))
    for m in rows:
        done = m["roster_id"] == team
        m["starters"] = ["p1"]
        m["points"] = 400.0 if done else 0.0
        m["players_points"] = {"p1": 400.0} if done else {}
    o = main.analyze(raw, today=TODAY)["odds"]
    assert o.banked[team] == 400.0
    assert o.this_week[team] >= 400.0
    assert o.playoff[team] > base.playoff[team]
