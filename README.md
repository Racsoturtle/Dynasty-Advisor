# Dynasty Advisor

A personal dashboard for Racsoturtle's team in the Skulls Super Dynasty League on Sleeper.
It rebuilds every day by 7 AM Eastern (6:45 AM run, adjusted for daylight saving) and publishes to
GitHub Pages. The Thursday and Sunday builds also post a short summary as a GitHub issue.

Profiles: the site opens on a sign-in page. Each profile in `PROFILES` (`advisor/config.py`), now Oscar
and Jawsh, has a password and gets every page below built from its own team under `<site>/<profile>/`,
with its own trade log (`trade_log.json` for Oscar, `trade_log_<profile>.json` for others). Passwords are
stored only as hashes, but this keeps casual visitors out rather than securing anything: the repo and
the site are public, so every page and data file can still be fetched directly. Changing a profile's
password signs it out on every device, and a profile's optional `notice` (Jawsh's: "Your free trial has
ended.") shows on the sign-in page when it is picked.

Pages: Home (contend, hold or retool call; record and luck; roster values; picks), Lineup (every week
through the playoffs: this week's opponent and your chance to win, best lineup by consensus projection,
changes, close calls, injuries, byes, game days, and how many points each opponent allows to that position), Trades (one list of the 10
best-value offers to send, ranked by the value you gain, from three searches: players and picks for
players that improve the partner's starting lineup and fit the call; spare 2nds and 3rds turned into one
better asset; and up to 4 of those picks added to one of your players for a better RB, WR or TE. Every
offer wins at least 3% by consensus value but looks no more than 10% in your favor at league prices, each
team appears at most twice, and after the trade deadline the list is kept for when trading reopens),
Trade checker (grade any offer in the browser and get a counter), Trade log (every suggested offer,
re-valued daily, saved on the `data` branch). "They said no" on an offer hides it in that browser and
a backup offer takes its place; Claude can also mark one for every device by opening a "Denied: ... [id]"
issue from Oscar's account, which the build skips), Waivers (free agents
that clearly beat what you have), League (every team's value, needs and playoff odds).

The Refresh from Sleeper button rebuilds every page in the browser. It loads Python there
([Pyodide](https://pyodide.org), added to the site by `tools/build_engine.py`), pulls fresh rosters,
picks and scores from Sleeper and the newest player values (`values_browser.json` on the `data` branch),
and reruns the same analysis, trade search included, so the trade list follows new values and rosters
(`site/engine/raw.json`, written by `advisor/bundle.py`, holds the morning's projections and history).
The rebuilt pages are kept in that browser until the next build. If the engine can't load, the button
falls back to listing the day's Sleeper moves.

Player values come only from outside sources, blended with these weights (`SOURCE_WEIGHTS` in
`advisor/config.py`), picked for reliability and how widely each is used:

- [KeepTradeCut](https://keeptradecut.com), 30%: crowdsourced, the most used. Its own page stopped
  serving its player list to scripts in late November 2026, so the same KTC values are read from
  [Dynasty Daddy](https://dynasty-daddy.com)'s public copy when the page fails.
- [FantasyCalc](https://www.fantasycalc.com), 30%: fitted to real trades in this league's format.
- FantasyPros expert rankings, via [DynastyProcess](https://github.com/dynastyprocess/data), 25%.
  DynastyProcess values are a formula on FantasyPros rankings, so the two count as one source.
- [RosterAudit](https://rosteraudit.com), 15%: an Elo engine on real Sleeper trades; newer, and has
  no pick values.

A source that is missing for a player, a pick or the whole day drops out and the others are scaled up.
Each source is turned into ranks and read off one shared 0 to 10,000 curve, so no source counts
for more because its numbers are bigger. A source with data older than 14 days is left out.
Sources checked and not used: DraftSharks, Dynasty League Football, Footballguys and Dynasty Nerds are
paywalled or block scripts; DynastyDealer publishes superflex values only; Dynasty Daddy's own value
is an average of the sources above.

The "Player values" workflow downloads every source every 3 hours into `values.json` on the `data`
branch (the morning build reads and updates the same file). A source is not downloaded again while its
copy is under 3 hours old, as FantasyCalc's API terms ask, and one that fails keeps its last good copy.

League prices: the league's own trades (this season and the last two) where one team sold 1st-round
picks are priced with each source's values on the trade date. The multiplier that makes both sides
equal is what the league paid for the 1sts; it's averaged over trades and pulled toward 1.0 while
there are few of them. Trade ideas count your 1sts at that price when judging how a deal looks to
the other team.

Weekly projections average Sleeper's projections (scored with the league's own settings) and
FantasyPros weekly expert ranks (turned into points at the same position rank). Playoff odds come
from 10,000 simulations of the remaining schedule.

## Run it

```
pip install -r requirements.txt
python -m advisor.main                 # live data, writes ./site
python -m advisor.main --snapshot DIR  # also saves every raw download
python -m advisor.main --offline DIR   # rebuild from a saved snapshot
python -m advisor.values --cache values.json  # refresh the value downloads only
python -m pytest                       # tests use tests/sample_league.py
```

League settings live in `advisor/config.py`.
