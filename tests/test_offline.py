"""Offline test: fake API responses -> engine -> picks -> tickets -> Telegram handlers.
Run from the project folder:  python tests/test_offline.py
It never touches the internet and writes only to a temporary copy of data/."""
import asyncio, os, shutil, sys, tempfile, types
from datetime import timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
shutil.copytree(HERE, os.path.join(TMP, "p"), ignore=shutil.ignore_patterns("__pycache__", "tests"))
os.chdir(os.path.join(TMP, "p")); sys.path.insert(0, os.getcwd())
for f in ("football_history.csv", "picks.json", "offline_picks.json", "meta.json", "budget.json", "openfootball_meta.json"):
    p = os.path.join("data", f)
    if os.path.exists(p): os.remove(p)
shutil.rmtree("data/openfootball", ignore_errors=True)

for k, v in dict(TELEGRAM_BOT_TOKEN="123:fake", FOOTBALL_DATA_KEY="k", APISPORTS_KEY="k", BALLDONTLIE_KEY="k",
                 ODDS_API_KEY="k").items():
    os.environ[k] = v

import numpy as np, pandas as pd
import openfootball as of
import sources, engine, ranges, formatting
src = sources
from store import Resp, now_utc, read_json

NOW = now_utc()
iso = lambda d: (NOW + timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
hist = pd.read_csv("data/all_results.csv")
pl = hist[hist.league == "Premier League"]
teams = sorted(set(pl.home_team))[:6]
print("PL teams used:", teams[:4])
calls = []

def fake_get(url, *, headers=None, params=None, provider="", **kw):
    params = params or {}
    calls.append(url)
    # ---- OpenFootball public JSON (only PL needs data in this integration test)
    if "raw.githubusercontent.com/openfootball" in url:
        if "/en.1.json" not in url:
            return Resp(True, 200, {"name": "Empty test league", "matches": []})
        finished_date = (NOW - timedelta(days=1)).strftime("%Y-%m-%d")
        upcoming_date = (NOW + timedelta(days=1)).strftime("%Y-%m-%d")
        return Resp(True, 200, {"name": "Test OpenFootball", "matches": [
            {"round": "Matchday 1", "date": finished_date, "time": "15:00",
             "team1": teams[-1], "team2": teams[-2], "score": {"ft": [1, 0]}},
            {"round": "Matchday 2", "date": upcoming_date, "time": "15:00",
             "team1": teams[0], "team2": teams[1]},
            {"round": "Matchday 2", "date": upcoming_date, "time": "15:00",
             "team1": teams[2], "team2": teams[3]},
            {"round": "Matchday 2", "date": upcoming_date, "time": "15:00",
             "team1": "Brand New FC", "team2": teams[3]},
        ]})
    # ---- football-data.org
    if "football-data.org" in url or "/competitions/" in url and "api.football-data" in url:
        if "FINISHED" in str(params.get("status")):
            return Resp(True, 200, {"matches": []})
        if "/competitions/PL/matches" in url:
            ms = [{"id": 1, "utcDate": iso(1), "homeTeam": {"name": teams[0]}, "awayTeam": {"name": teams[1]}},
                  {"id": 2, "utcDate": iso(2), "homeTeam": {"name": teams[2]}, "awayTeam": {"name": teams[3]}},
                  {"id": 3, "utcDate": iso(1), "homeTeam": {"name": "Brand New FC"}, "awayTeam": {"name": teams[3]}}]
            return Resp(True, 200, {"matches": ms})
        return Resp(True, 200, {"matches": []})
    # ---- API-Football: plan restriction for the current season (HTTP 200 + errors)
    if "api-sports.io" in url:
        return Resp(True, 200, {"errors": {"plan": "Free plans do not have access to this season, try from 2021 to 2023."}, "response": []})
    # ---- The Odds API
    if url.endswith("/v4/sports"):
        return Resp(True, 200, [{"key": "soccer_epl", "active": True, "title": "EPL"},
                                {"key": "soccer_uefa_nations_league", "active": True, "title": "UEFA Nations League"},
                                {"key": "basketball_nba", "active": True, "title": "NBA"},
                                {"key": "basketball_euroleague", "active": True, "title": "Euroleague"},
                                {"key": "tennis_atp_test_open", "active": True, "title": "ATP Test Open"}],
                    headers={"x-requests-remaining": "480"})
    if "/odds" in url and "soccer_epl" in url:
        short = lambda t: t.replace(" FC", "")
        books = [{"key": "bookA", "title": "BookA", "markets": [
            {"key": "h2h", "outcomes": [{"name": short(teams[0]), "price": 1.80}, {"name": short(teams[1]), "price": 4.40}, {"name": "Draw", "price": 3.70}]},
            {"key": "totals", "outcomes": [{"name": "Over", "point": 2.5, "price": 1.85}, {"name": "Under", "point": 2.5, "price": 2.0}]},
            {"key": "btts", "outcomes": [{"name": "Yes", "price": 1.90}, {"name": "No", "price": 1.85}]}]},
            {"key": "bookB", "title": "BookB", "markets": [
            {"key": "h2h", "outcomes": [{"name": short(teams[0]), "price": 1.75}, {"name": short(teams[1]), "price": 4.60}, {"name": "Draw", "price": 3.60}]}]}]
        return Resp(True, 200, [{"id": "e1", "home_team": short(teams[0]), "away_team": short(teams[1]), "commence_time": iso(1), "bookmakers": books}],
                    headers={"x-requests-remaining": "476"})
    if "/odds" in url and "nations_league" in url:
        books = [{"key": "bookA", "title": "BookA", "markets": [
            {"key": "h2h", "outcomes": [{"name": "Ghana", "price": 2.10}, {"name": "Nigeria", "price": 3.40}, {"name": "Draw", "price": 3.10}]},
            {"key": "totals", "outcomes": [{"name": "Over", "point": 2.5, "price": 2.20}, {"name": "Under", "point": 2.5, "price": 1.68}]}]}]
        return Resp(True, 200, [{"id": "u1", "home_team": "Ghana", "away_team": "Nigeria", "commence_time": iso(2), "bookmakers": books}])
    if "/odds" in url and "basketball_euroleague" in url:
        books = [{"key": "bookA", "title": "BookA", "markets": [
            {"key": "h2h", "outcomes": [{"name": "Real Madrid", "price": 1.45}, {"name": "Olympiacos", "price": 2.85}]},
            {"key": "totals", "outcomes": [{"name": "Over", "point": 163.5, "price": 1.9}, {"name": "Under", "point": 163.5, "price": 1.9}]}]}]
        return Resp(True, 200, [{"id": "el1", "home_team": "Real Madrid", "away_team": "Olympiacos", "commence_time": iso(1), "bookmakers": books}])
    if "/odds" in url:
        return Resp(True, 200, [])
    # ---- balldontlie
    if "balldontlie" in url:
        rng = np.random.default_rng(1)
        names = [f"Team {i}" for i in range(12)]
        strength = {n: rng.normal(0, 5) for n in names}
        if params.get("start_date") == str(NOW.date()):           # upcoming games
            g = [{"id": 9001, "date": str(NOW.date()), "datetime": iso(1), "status": iso(1), "home_team": {"full_name": "Team 0"},
                  "visitor_team": {"full_name": "Team 1"}, "home_team_score": 0, "visitor_team_score": 0}]
            return Resp(True, 200, {"data": g, "meta": {}})
        games, gid = [], 1
        for d in range(120, 1, -1):
            for _ in range(5):
                h, a = rng.choice(names, 2, replace=False)
                m = 2.5 + strength[h] - strength[a] + rng.normal(0, 12); tot = 220 + rng.normal(0, 18)
                games.append({"id": gid, "date": (NOW - timedelta(days=d)).strftime("%Y-%m-%d"), "datetime": iso(-d), "status": "Final",
                              "home_team": {"full_name": h}, "visitor_team": {"full_name": a},
                              "home_team_score": int(round(tot / 2 + m / 2)), "visitor_team_score": int(round(tot / 2 - m / 2))}); gid += 1
        return Resp(True, 200, {"data": games, "meta": {}})
    # ---- ESPN tennis
    if "espn" in url and url.endswith("/rankings"):
        rows = [{"current": i + 1, "points": p, "athlete": {"displayName": n}} for i, (n, p) in enumerate(
            [("Jannik Sinner", 11000), ("Carlos Alcaraz", 9000), ("Lorenzo Musetti", 4000), ("Some Qualifier", 300)])]
        return Resp(True, 200, {"rankings": [{"ranks": rows}]})
    if "espn" in url:
        def comp(i, a, b, state, win=None):
            c = [{"athlete": {"displayName": a}, "winner": win == a}, {"athlete": {"displayName": b}, "winner": win == b}]
            return {"id": i, "startDate": iso(1), "status": {"type": {"state": state}}, "competitors": c}
        ev = {"id": "t1", "name": "Test Open", "date": iso(0), "groupings": [
            {"grouping": {"displayName": "Men's Singles"}, "competitions": [
                comp("m1", "Jannik Sinner", "Lorenzo Musetti", "pre"), comp("m2", "Carlos Alcaraz", "Some Qualifier", "post", "Carlos Alcaraz"),
                comp("m3", "Jannik Sinner", "Unknown Guy", "pre")]},
            {"grouping": {"displayName": "Men's Doubles"}, "competitions": [comp("d1", "A/B", "C/D", "pre")]}]}
        return Resp(True, 200, {"events": [ev]})
    return Resp(False, 404, error="unmocked " + url)

sources.http_get = fake_get
of.http_get = fake_get
res = engine.refresh(progress=lambda m: None)
d = engine.load_picks()
print("\nREFRESH:", res["matches"], "matches")
for n in res["notes"]: print("  note:", n)
by = {}
for m in d["matches"]: by.setdefault(m["league_key"], []).append(m)
print({k: len(v) for k, v in by.items()})

# ---- assertions
assert "PL" in by and len(by["PL"]) == 2, "unknown team must be skipped, 2 PL matches expected"
m0 = next(m for m in by["PL"] if m["home"] == teams[0])
assert m0["source"] == "model+market"
one = [s for s in m0["selections"] if s["market"] == "1X2"]
assert abs(sum(s["prob"] for s in one) - 1) < 0.01
live = [s for s in m0["selections"] if s["odds_src"] == "live"]
assert any(s["label"].endswith("Win") for s in live) and any(s["label"] == "Over 2.5" for s in live)
assert any(s["code"] == "BTTS_Y" and s["odds_src"] == "live" for s in m0["selections"])
assert any(s.get("model_prob") is not None and s.get("market_prob") is not None for s in m0["selections"])
markets = {s["market"] for s in m0["selections"]}
for need in ("1X2", "Double Chance", "Total Goals", "GG / NG", "Team Goals", "Win Either Half", "Draw at 5 min", "Draw at 10 min"):
    assert need in markets, need
assert "Corners" not in markets, "corners must stay off without corner data"
assert any("Corners" in n for n in res["notes"])
assert sum("Free plans" in n for n in res["notes"]) <= 3, "plan error must be reported once per kind, not per competition"
unl = by["UNL"][0]; assert unl["source"] == "market" and unl["home"] == "Ghana"
assert abs(sum(s["prob"] for s in unl["selections"] if s["market"] == "1X2") - 1) < 0.01
p_over = next(s["prob"] for s in unl["selections"] if s["label"] == "Over 2.5")
assert 0.38 < p_over < 0.50, p_over      # market implied 2.5 line is ~0.43 after removing the margin
print("UNL market-only:", [(s["label"], round(s["prob"], 2)) for s in unl["selections"] if s["market"] in ("1X2", "GG / NG")])
assert "NBA" in by and "EUROLEAGUE" in by
nba = by["NBA"][0]; assert {s["market"] for s in nba["selections"]} >= {"Moneyline", "Total Points"}
el = by["EUROLEAGUE"][0]; assert el["source"] == "market"
assert by["ATP"] and all("Doubles" not in x["league"] for x in by["ATP"])
atp = by["ATP"][0]; assert atp["home"] == "Jannik Sinner" and atp["away"] == "Lorenzo Musetti"
assert any("Unknown Guy" in n for n in res["notes"])
print("\n--- sample football brief ---\n" + formatting.fmt_match_brief(m0))
print("\n--- sample tennis brief ---\n" + formatting.fmt_match_brief(atp))
print("\n--- sample basketball brief ---\n" + formatting.fmt_match_brief(nba))

# ---- tickets (big pool of synthetic matches so every range can be built)
import random, json
from models import football_probabilities, football_selections
random.seed(3)
big = {"generated_at": now_utc().isoformat(), "notes": [], "matches": []}
for i in range(60):
    lh, la = random.uniform(0.8, 2.6), random.uniform(0.6, 2.0)
    sels = engine._records(football_selections(f"H{i}", f"A{i}", football_probabilities(lh, la)), None, None)
    big["matches"].append({"id": f"X:{i}", "sport": "football", "league_key": "PL", "league": "Test League", "home": f"H{i}", "away": f"A{i}",
                           "kickoff": iso(1), "source": "model", "info": {"xg_home": lh, "xg_away": la}, "selections": sels})
engine.write_json("picks.json", big)
import time
for t in (3, 10, 20, 100):
    t0 = time.time(); tk = ranges.build_tickets(t); dt = time.time() - t0
    assert dt < 5, f"ticket search too slow: {dt:.1f}s"
    assert tk, f"no ticket for {t}"
    print(f"\n[{t}] tickets built:", len(tk), [x['total_odds'] for x in tk], [f"{x['hit_prob']:.1%}" for x in tk])
    for x in tk:
        assert t * 0.75 <= x["total_odds"] <= t * 1.25, (t, x["total_odds"])
        assert len(x['legs']) <= ranges.MAX_LEGS[t]
        assert len({l["match"]["id"] for l in x["legs"]}) == len(x["legs"]), "one leg per match"
print("\n" + formatting.fmt_tickets(ranges.build_tickets(100, top=1), 100))
print("\nbacktest:", {k: round(v, 3) for k, v in engine.run_backtest().items() if isinstance(v, float)})

# ---- Telegram handlers with a stub of the telegram package
tg = types.ModuleType("telegram"); ext = types.ModuleType("telegram.ext")
class _B:
    def __init__(self, *a, **k): self.a, self.k = a, k
tg.InlineKeyboardButton = _B; tg.InlineKeyboardMarkup = _B; tg.BotCommand = _B; tg.Update = _B
ext.Application = ext.CallbackQueryHandler = ext.CommandHandler = _B; ext.ContextTypes = types.SimpleNamespace(DEFAULT_TYPE=object)
sys.modules["telegram"], sys.modules["telegram.ext"] = tg, ext
import telegram_bot as tb
sent = []
class Msg:
    async def reply_text(self, text, reply_markup=None): sent.append(text); assert len(text) <= 4096
class Q:
    def __init__(self, data): self.data = data
    async def answer(self): pass
class Upd:
    effective_message = Msg(); effective_chat = types.SimpleNamespace(id=42)
    def __init__(self, data=None): self.callback_query = Q(data) if data else None
class Ctx:
    def __init__(self, args=()): self.args = list(args); self.bot = None

async def run():
    for fn, args in ((tb.cmd_football, []), (tb.cmd_football, ["PL"]), (tb.cmd_nba, []), (tb.cmd_euroleague, []), (tb.cmd_tennis, []),
                     (tb.cmd_match, ["Sinner"]), (tb.cmd_match, [teams[0].split()[0]]), (tb.cmd_odds, []), (tb.cmd_odds, ["10", "football"]),
                     (tb.cmd_leagues, []), (tb.cmd_status, []), (tb.cmd_offline, []),
                     (tb.cmd_performance, []), (tb.cmd_results, []), (tb.cmd_start, [])):
        sent.clear(); await fn(Upd(), Ctx(args)); assert sent, fn.__name__
    for data in ("odds:20:all", "scope:tennis", "league:PL", "menu:odds", "menu:offline", "menu:performance", "menu:results"):
        sent.clear(); await tb.on_button(Upd(data), Ctx()); assert sent, data
asyncio.run(run())


async def check_offline_telegram_preview():
    previous = os.environ.get("OFFLINE_MODE")
    os.environ["OFFLINE_MODE"] = "1"
    try:
        sent.clear()
        await tb.cmd_offline(Upd(), Ctx())
        assert any("OFFLINE CACHE" in text for text in sent), sent
    finally:
        if previous is None:
            os.environ.pop("OFFLINE_MODE", None)
        else:
            os.environ["OFFLINE_MODE"] = previous


asyncio.run(check_offline_telegram_preview())

# Prove that the current OpenFootball result is part of the training data,
# not merely a fixture used to produce a cached display.
of_home, of_away = teams[-1], teams[-2]
of_date = (NOW - timedelta(days=1)).strftime("%Y-%m-%d")
online_history = pd.read_csv("data/football_history.csv")
assert ((online_history["league_key"] == "PL") &
        (online_history["home_team"] == of_home) &
        (online_history["away_team"] == of_away) &
        (online_history["date"].astype(str) == of_date)).any(), "online OpenFootball result missing from training history"
local_training = engine.update_football_results([], None, offline=True)
assert ((local_training["league_key"] == "PL") &
        (local_training["home_team"] == of_home) &
        (local_training["away_team"] == of_away) &
        (local_training["date"].astype(str) == of_date)).any(), "local OpenFootball result missing from offline training history"

# Offline refresh must refit football from the local OpenFootball cache, not
# replay the online picks or alter the online cache.
previous_offline = os.environ.get("OFFLINE_MODE")
os.environ["OFFLINE_MODE"] = "1"
try:
    online_before = read_json("picks.json", {})
    history_before = open("data/football_history.csv", "rb").read() if os.path.exists("data/football_history.csv") else None
    meta_before = read_json("meta.json", None)
    of_meta_before = read_json("openfootball_meta.json", None)
    calls_before = len(calls)
    offline_result = engine.refresh()
    assert offline_result.get("generated") is True, offline_result
    assert len(calls) == calls_before, "offline refresh made an HTTP request"
    offline_data = read_json("offline_picks.json", {})
    assert offline_data.get("offline_generated") is True
    assert offline_data.get("statistics_source") == "OpenFootball local cache"
    offline_football = [m for m in offline_data["matches"] if m.get("sport") == "football"]
    assert offline_football, offline_data
    assert all(m.get("info", {}).get("statistics_source") == "openfootball_local" for m in offline_football)
    assert all(m.get("source") == "model" for m in offline_football)
    assert read_json("picks.json", {}) == online_before, "offline refresh changed online picks"
    history_after = open("data/football_history.csv", "rb").read() if os.path.exists("data/football_history.csv") else None
    assert history_after == history_before, "offline refresh changed football history"
    assert read_json("meta.json", None) == meta_before, "offline refresh changed model metadata"
    assert read_json("openfootball_meta.json", None) == of_meta_before, "offline refresh changed OpenFootball metadata"
finally:
    if previous_offline is None:
        os.environ.pop("OFFLINE_MODE", None)
    else:
        os.environ["OFFLINE_MODE"] = previous_offline
print("Offline OpenFootball model regeneration OK")

# A missing prior season must not cause ESPN to override a good current
# OpenFootball season. Isolate the refresh loop with local provider doubles.
original_competitions = engine.COMPETITIONS
original_of_results = src.of_results
original_espn_results = src.espn_results_for
original_meta = engine._meta
try:
    comp = next(c for c in original_competitions if c["key"] == "PL")
    engine.COMPETITIONS = [comp]
    engine._meta = lambda: {}
    current_date = (NOW - timedelta(days=1)).strftime("%Y-%m-%d")
    current_row = {
        "fixture_id": "of-current-test", "date": current_date,
        "home_team": "Current OF Home", "away_team": "Current OF Away",
        "home_goals": 2, "away_goals": 1, "league": comp["name"], "league_key": "PL",
    }

    def fake_of_results(comp, season, offline=None):
        if season != engine.SEASON:
            empty = pd.DataFrame(columns=src.RESULT_COLS)
            empty.attrs["openfootball"] = {"error": "missing prior season"}
            return empty, "missing prior season"
        frame = pd.DataFrame([current_row], columns=src.RESULT_COLS)
        frame.attrs["openfootball"] = {"latest_result_date": current_date, "warning": ""}
        return frame, ""

    def unexpected_espn(*args, **kwargs):
        raise AssertionError("ESPN fallback replaced a good current OpenFootball season")

    src.of_results = fake_of_results
    src.espn_results_for = unexpected_espn
    trained = engine.update_football_results([], None, offline=False)
    assert ((trained["home_team"] == "Current OF Home") &
            (trained["away_team"] == "Current OF Away") &
            (trained["home_goals"] == 2)).any(), "current OpenFootball training row was not retained"
finally:
    engine.COMPETITIONS = original_competitions
    engine._meta = original_meta
    src.of_results = original_of_results
    src.espn_results_for = original_espn_results
print("Current OpenFootball training precedence OK")

print("\nTelegram handlers OK; subscribers:", tb.load_subs())
print("ALL OFFLINE TESTS PASSED")
