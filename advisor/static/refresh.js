// The Refresh button's full rebuild. Loads Python in the browser (Pyodide),
// pulls fresh rosters, picks and scores from Sleeper and the newest player
// values (refreshed every 3 hours on the repo's data branch), and reruns the
// same analysis the morning build ran, trade search included, so the offers
// reflect today's values and rosters. Returns {filename: text} for every page
// and data file.
window.FullRefresh = async function (status) {
  const base = new URL("engine/", location.href).href;
  // Python itself is shared by every profile, one folder up.
  const shared = new URL("../engine/", location.href).href;
  const API = "https://api.sleeper.app/v1";
  const get = (url) => fetch(url).then((r) => { if (!r.ok) throw new Error(url + " " + r.status); return r; });
  const sleeper = (p) => get(API + p).then((r) => r.json());

  status("Loading this morning's data…");
  const raw = await get(base + "raw.json").then((r) => r.json());
  const LEAGUE = raw.sleeper.league.league_id;
  const s = raw.sleeper;

  status("Getting the newest player values…");
  try {
    // Values the 3-hourly job saved. Only replaces this morning's copy when newer.
    const v = await get(raw.values_url + "?t=" + Date.now()).then((r) => r.json());
    if (v && v.sources && (!raw.values_updated || v.updated > raw.values_updated)) {
      Object.entries(v.sources).forEach(([key, entry]) => {
        if (!entry || entry.data == null) return;
        raw[key] = entry.data;
        raw.values_at = { ...(raw.values_at || {}), [key]: entry.at };
        if (raw.errors) delete raw.errors[key];
      });
      if (raw.ktc_dd != null && raw.errors) delete raw.errors.ktc;
      raw.values_updated = v.updated;
    }
  } catch (e) {
    console.warn("Kept this morning's values:", e);
  }

  status("Checking Sleeper…");
  const [league, state, rosters, users, tradedPicks] = await Promise.all([
    sleeper("/league/" + LEAGUE), sleeper("/state/nfl"), sleeper("/league/" + LEAGUE + "/rosters"),
    sleeper("/league/" + LEAGUE + "/users"), sleeper("/league/" + LEAGUE + "/traded_picks")]);
  // Same weeks as sleeper.last_playoff_week: the regular season plus one week per playoff round.
  const set = league.settings || {};
  const playoffStart = Number(set.playoff_week_start || 15);
  const rounds = Math.max(1, Math.ceil(Math.log2(Math.max(2, Number(set.playoff_teams || 6)))));
  const lastWeek = Math.min(18, playoffStart - 1 + rounds + (Number(set.playoff_round_type || 0) === 1 ? 1 : 0));
  const weeks = Array.from({ length: lastWeek }, (_, i) => i + 1);
  const matchups = await Promise.all(weeks.map((w) => sleeper("/league/" + LEAGUE + "/matchups/" + w)));
  const [winners, losers, schedule] = await Promise.all([
    sleeper("/league/" + LEAGUE + "/winners_bracket").catch(() => []),
    sleeper("/league/" + LEAGUE + "/losers_bracket").catch(() => []),
    get("https://api.sleeper.app/schedule/nfl/regular/" + league.season).then((r) => r.json()).catch(() => s.schedule || [])]);
  // This week's Sleeper projections and injury news, so lineup advice is current.
  const week = Number(state.week || 0);
  const lineupWeek = String(state.season) === String(league.season) && ["regular", "post"].includes(state.season_type)
    && week >= 1 && week <= lastWeek ? week : null;
  if (lineupWeek && raw.sleeper_week_proj) {
    status("Getting this week's projections…");
    const scoring = new Set(Object.keys(league.scoring_settings || {}));
    const qs = "?season_type=regular" + ["QB", "RB", "WR", "TE", "K", "DEF"].map((p) => "&position[]=" + p).join("");
    try {
      const rows = await get("https://api.sleeper.app/projections/nfl/" + league.season + "/" + lineupWeek + qs).then((r) => r.json());
      raw.sleeper_week_proj = rows.filter((r) => r.player_id).map((r) => ({ player_id: r.player_id, team: r.team, opponent: r.opponent,
        stats: Object.fromEntries(Object.entries(r.stats || {}).filter(([k]) => scoring.has(k))) }));
    } catch (e) { /* keep the morning's projections */ }
  }
  // Trades made since the morning build, so the 1st-round price counts them.
  const leg = Number(state.leg || state.week || 0);
  const legs = [leg - 1, leg, leg + 1].filter((w) => w >= 0);
  const txns = (await Promise.all(legs.map((w) => sleeper("/league/" + LEAGUE + "/transactions/" + w).catch(() => [])))).flat();
  const teams = {};
  const userById = Object.fromEntries(users.map((u) => [u.user_id, u]));
  rosters.forEach((r) => {
    const u = userById[r.owner_id] || {};
    teams[String(r.roster_id)] = (u.metadata && u.metadata.team_name) || u.display_name || "Team " + r.roster_id;
  });
  const known = new Set((raw.league_trades || []).map((t) => t.transaction_id));
  const fresh = txns.filter((t) => t.type === "trade" && t.status === "complete" && !known.has(t.transaction_id))
    .map((t) => ({ ...t, season: league.season, teams }));
  raw.league_trades = (raw.league_trades || []).concat(fresh)
    .sort((a, b) => (a.status_updated || a.created || 0) - (b.status_updated || b.created || 0));
  const fetchedAt = new Date();

  raw.refreshed = true;
  raw.morning_fetched_at = raw.fetched_at;
  raw.fetched_at = fetchedAt.toISOString();
  raw.sleeper = { ...s, league, state, rosters, users, traded_picks: tradedPicks,
                  matchups: Object.fromEntries(weeks.map((w, i) => [w, matchups[i]])),
                  brackets: { winners, losers }, schedule };
  // Players picked up since the morning that the trimmed player list left out,
  // and, during the season, fresh injury reports for every rostered player.
  const missing = rosters.flatMap((r) => r.players || []).filter((pid) => !s.players[pid]);
  if (missing.length || lineupWeek) {
    status(missing.length ? "Looking up " + missing.length + " new player" + (missing.length === 1 ? "" : "s") + "…"
      : "Checking injury reports…");
    const fields = ["full_name", "first_name", "last_name", "position", "team", "age", "injury_status", "years_exp",
      "injury_body_part"];
    try {
      const all = await sleeper("/players/nfl");
      missing.forEach((pid) => {
        const p = all[pid];
        if (p) s.players[pid] = Object.fromEntries(fields.filter((k) => p[k] != null).map((k) => [k, p[k]]));
      });
      if (lineupWeek) rosters.flatMap((r) => r.players || []).forEach((pid) => {
        const p = all[pid], mine = s.players[pid];
        if (!p || !mine) return;
        ["injury_status", "injury_body_part", "team"].forEach((k) => { if (p[k] != null) mine[k] = p[k]; else delete mine[k]; });
      });
    } catch (e) {
      if (missing.length) throw e;
    }
  }

  status("Starting the analysis engine…");
  if (!window.loadPyodide) {
    await new Promise((ok, fail) => {
      const tag = document.createElement("script");
      tag.src = shared + "pyodide/pyodide.js";
      tag.onload = ok; tag.onerror = () => fail(new Error("couldn't load pyodide.js"));
      document.head.appendChild(tag);
    });
  }
  const [py, lib, app] = await Promise.all([
    loadPyodide({ indexURL: shared + "pyodide/" }),
    get(shared + "lib.zip").then((r) => r.arrayBuffer()),
    get(base + "app.zip").then((r) => r.arrayBuffer())]);
  py.unpackArchive(lib, "zip", { extractDir: "/lib" });
  py.unpackArchive(app, "zip", { extractDir: "/app" });

  status("Rebuilding every page and searching for trades…");
  await new Promise((ok) => setTimeout(ok, 30)); // let the status paint before Python takes over
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(fetchedAt);
  py.globals.set("RAW_JSON", JSON.stringify(raw));
  py.globals.set("TODAY", today);
  const files = py.runPython(`
import json, os, sys
sys.path[:0] = ["/app", "/lib"]
from datetime import date
from advisor import main, render
report = main.analyze(json.loads(RAW_JSON), today=date.fromisoformat(TODAY))
render.write_site(report, "/site")
json.dumps({n: open("/site/" + n).read() for n in os.listdir("/site") if n.endswith((".html", ".json"))})
`);
  return { at: fetchedAt.getTime(), files: JSON.parse(files) };
};
