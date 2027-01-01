"""Network-free regression tests for the keyless ESPN-backed leagues.

Saudi Pro League (SAPL -> ksa.1), Scottish Premiership (SCO -> sco.1) and
EFL Championship (ECH -> eng.2) provide both fixtures and season results from
ESPN's public scoreboard, using previous and current season statistics.
Run from the project folder: python tests/test_espn_leagues.py
"""
import os
import shutil
import sys
import tempfile
from datetime import timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
shutil.copytree(HERE, os.path.join(TMP, "p"),
                ignore=shutil.ignore_patterns(".git", "__pycache__", "tests", ".env", "*.log"))
os.chdir(os.path.join(TMP, "p"))
sys.path.insert(0, os.getcwd())
shutil.rmtree("data", ignore_errors=True)
os.makedirs("data", exist_ok=True)
os.environ["ODDS_API_KEY"] = "fake-odds-key"
for k in ("TELEGRAM_BOT_TOKEN", "FOOTBALL_DATA_KEY", "APISPORTS_KEY", "BALLDONTLIE_KEY", "OFFLINE_MODE"):
    os.environ.pop(k, None)

import pandas as pd
import engine
import openfootball as of
import sources
from config import COMP_BY_KEY, ESPN_SOCCER_LEAGUES, SEASON
from store import Resp, now_utc, read_json

NOW = now_utc()
iso = lambda d: (NOW + timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")

# ---- config wiring
assert COMP_BY_KEY["SAPL"]["name"] == "Saudi Pro League"
assert COMP_BY_KEY["SCO"]["name"] == "Scottish Premiership"
assert COMP_BY_KEY["ECH"]["name"] == "EFL Championship"
assert all(COMP_BY_KEY[k]["src"] == "espn" for k in ("SAPL", "SCO", "ECH"))
assert ESPN_SOCCER_LEAGUES["SAPL"] == "ksa.1"
assert ESPN_SOCCER_LEAGUES["SCO"] == "sco.1"
assert ESPN_SOCCER_LEAGUES["ECH"] == "eng.2"
assert COMP_BY_KEY["SAPL"]["apis_code"] == 307
assert COMP_BY_KEY["SCO"]["apis_code"] == 301
assert COMP_BY_KEY["ECH"]["apis_code"] == 40
assert "soccer_saudi_arabia_pro_league" in COMP_BY_KEY["SAPL"]["odds"]
assert "soccer_spl" in COMP_BY_KEY["SCO"]["odds"]
assert "soccer_efl_champ" in COMP_BY_KEY["ECH"]["odds"]
ESPN_KEYS = ("SAPL", "SCO", "ECH")

LEAGUES = {
    "ksa.1": ("SAPL", "Saudi Pro League", ["Al Hilal", "Al Nassr", "Al Ittihad", "Al Ahli", "Al Shabab", "Al Ettifaq"]),
    "sco.1": ("SCO", "Scottish Premiership", ["Celtic", "Rangers", "Aberdeen", "Hibernian", "Dundee", "Motherwell"]),
    "eng.2": ("ECH", "EFL Championship", ["Millwall", "Wolves", "Norwich", "Bristol City", "Watford", "Cardiff"]),
}
ODDS_SPORT = {"ksa.1": "soccer_saudi_arabia_pro_league", "sco.1": "soccer_spl", "eng.2": "soccer_efl_champ"}


def event(eid, home, away, kickoff, state, hg=None, ag=None):
    return {
        "id": eid, "name": f"{home} at {away}", "date": kickoff,
        "competitions": [{
            "id": eid, "date": kickoff,
            "status": {"type": {"state": state, "completed": state == "post"}},
            "competitors": [
                {"homeAway": "home", "score": str(hg) if hg is not None else "",
                 "team": {"displayName": home}},
                {"homeAway": "away", "score": str(ag) if ag is not None else "",
                 "team": {"displayName": away}},
            ],
        }],
    }


events = {slug: [] for slug in LEAGUES}
for slug, (key, name, teams) in LEAGUES.items():
    # Previous season (2025-26): 3 finished months x 6 matches = 18 rows/league.
    for month in (10, 11, 12):
        for i in range(6):
            home, away = teams[i % len(teams)], teams[(i + 2) % len(teams)]
            events[slug].append(event(f"{slug}-prev-{month}-{i}", home, away,
                                      f"{SEASON - 1}-{month:02d}-15T15:00:00Z", "post",
                                      (i + month) % 4, (i + 1) % 3))
    # Current season (2026-27): 5 finished months x 6 matches = 30 rows/league.
    for month_back in range(5, 0, -1):
        day = (NOW - timedelta(days=month_back * 28)).strftime("%Y-%m-%d")
        for i in range(6):
            home, away = teams[i % len(teams)], teams[(i + 2) % len(teams)]
            events[slug].append(event(f"{slug}-cur-{month_back}-{i}", home, away,
                                      f"{day}T15:00:00Z", "post", (i + month_back) % 4, (i + 1) % 3))
    # One scheduled fixture per league in the fixture window.
    events[slug].append(event(f"{slug}-next", teams[0], teams[1], iso(1), "pre"))
    # An unscored "post" event must never enter training history.
    events[slug].append(event(f"{slug}-unfinished", teams[2], teams[3],
                              (NOW - timedelta(days=2)).strftime("%Y-%m-%dT15:00:00Z"), "post"))

upcoming = {slug: next(ev for ev in events[slug] if ev["id"].endswith("-next")) for slug in LEAGUES}


def fake_get(url, *, headers=None, params=None, provider="", **kw):
    params = params or {}
    # ---- ESPN soccer scoreboard
    if "/soccer/" in url and url.endswith("/scoreboard"):
        slug = url.split("/soccer/")[1].split("/")[0]
        wanted = params.get("dates", "")
        out = []
        for ev in events.get(slug, []):
            date_str = ev["date"][:10].replace("-", "")
            if len(wanted) == 6 and date_str.startswith(wanted):
                out.append(ev)
            elif len(wanted) == 8 and date_str == wanted:
                out.append(ev)
        return Resp(True, 200, {"events": out})
    # ---- OpenFootball (not used in this test)
    if "raw.githubusercontent.com/openfootball" in url:
        return Resp(True, 200, {"name": "Empty", "matches": []})
    # ---- The Odds API
    if url.endswith("/v4/sports"):
        return Resp(True, 200, [
            {"key": key, "active": True, "title": COMP_BY_KEY[LEAGUES[k][0]]["name"]}
            for k, key in ODDS_SPORT.items()
        ], headers={"x-requests-remaining": "400"})
    if "/odds" in url:
        slug = next((s for s, k in ODDS_SPORT.items() if k in url), None)
        if slug is None:
            return Resp(True, 200, [])
        ev = upcoming[slug]
        c = ev["competitions"][0]
        home = c["competitors"][0]["team"]["displayName"]
        away = c["competitors"][1]["team"]["displayName"]
        books = [{"key": "bookA", "title": "BookA", "markets": [
            {"key": "h2h", "outcomes": [{"name": home, "price": 1.80}, {"name": "Draw", "price": 3.60},
                                        {"name": away, "price": 4.40}]},
            {"key": "totals", "outcomes": [{"name": "Over", "point": 2.5, "price": 1.90},
                                           {"name": "Under", "point": 2.5, "price": 1.95}]},
            {"key": "btts", "outcomes": [{"name": "Yes", "price": 1.85}, {"name": "No", "price": 1.95}]}]}]
        return Resp(True, 200, [{"id": f"odds-{slug}", "home_team": home, "away_team": away,
                                 "commence_time": ev["date"], "bookmakers": books}],
                    headers={"x-requests-remaining": "397"})
    return Resp(False, 404, error="unmocked " + url)


sources.http_get = fake_get
of.http_get = fake_get

# ---- source-level parsing
sapl, sco, ech = (COMP_BY_KEY[k] for k in ESPN_KEYS)
fx, err = sources.espn_fixtures(sapl, 3)
assert not err, err
assert len(fx) == 1 and fx.iloc[0]["league_key"] == "SAPL" and fx.iloc[0]["league"] == "Saudi Pro League"
assert fx.iloc[0]["home_team"] == "Al Hilal" and fx.iloc[0]["away_team"] == "Al Nassr"
assert fx.iloc[0]["kickoff"].endswith("Z")

res, err = sources.espn_season_results(sco, SEASON)
assert not err, err
assert len(res) == 30, len(res)                      # 5 current-season months x 6 finished
assert res["league_key"].eq("SCO").all() and res["league"].eq("Scottish Premiership").all()
assert res["home_goals"].notna().all() and res["away_goals"].notna().all()

prev, err = sources.espn_season_results(ech, SEASON - 1, full_season=True)
assert not err, err
assert len(prev) == 18, len(prev)                    # 3 previous-season months x 6 finished
assert prev["league_key"].eq("ECH").all() and prev["league"].eq("EFL Championship").all()
assert prev["date"].str.startswith(str(SEASON - 1)).all()
print("ESPN fixture and two-season result parsing OK")

# ---- API-Football league-id guard (country check for Scotland's 'Premier League')
assert sources._league_name_ok(sapl, [{"league": {"name": "Saudi Pro League", "country": {"name": "Saudi Arabia"}}}])
assert not sources._league_name_ok(sapl, [{"league": {"name": "Premier League", "country": {"name": "England"}}}])
assert sources._league_name_ok(sco, [{"league": {"name": "Premier League", "country": {"name": "Scotland"}}}])
assert not sources._league_name_ok(sco, [{"league": {"name": "Premier League", "country": {"name": "England"}}}])
assert sources._league_name_ok(ech, [{"league": {"name": "Championship", "country": {"name": "England"}}}])
assert not sources._league_name_ok(ech, [{"league": {"name": "Championship", "country": {"name": "Scotland"}}}])
print("ESPN-league API-Football id guards OK")

# ---- full refresh -> predictions for all three leagues
result = engine.refresh(progress=lambda m: None)
d = engine.load_picks()
by = {}
for m in d["matches"]:
    by.setdefault(m["league_key"], []).append(m)
assert all(k in by for k in ESPN_KEYS), (result["notes"], list(by))
for key in ESPN_KEYS:
    name = COMP_BY_KEY[key]["name"]
    assert len(by[key]) == 1, by[key]
    m = by[key][0]
    assert m["league"] == name and m["source"] == "model+market", m
    markets = {s["market"] for s in m["selections"]}
    for need in ("1X2", "Total Goals", "GG / NG"):
        assert need in markets, (key, need)
    assert any(s["odds_src"] == "live" for s in m["selections"]), key
    print(key, "prediction:", m["home"], "vs", m["away"], "-", len(m["selections"]), "selections")

hist = pd.read_csv("data/football_history.csv")
for key in ESPN_KEYS:
    sub = hist[hist["league_key"] == key]
    assert (sub["date"].str.startswith(str(SEASON - 1))).sum() == 18, key
    assert (sub["date"].str.startswith(str(SEASON))).sum() == 30, key
    assert read_json("meta.json", {}).get(f"espnbackfill:{key}:{SEASON - 1}")
    assert read_json("meta.json", {}).get(f"espnbackfill:{key}:{SEASON}")
print("Previous + current season history backfill and cached predictions OK")

# ---- model-only predictions work without an Odds API key
sources.ODDS_API_KEY = ""
engine.ODDS_API_KEY = ""
model_only = engine.predict_football(progress=lambda m: None, notes=[], sports_active=[])
by_model = {m["league_key"]: m for m in model_only if m["league_key"] in ESPN_KEYS}
assert set(by_model) == set(ESPN_KEYS), list(by_model)
assert all(m["source"] == "model" for m in by_model.values())
assert all(any(s["odds_src"] == "est" for s in m["selections"]) for m in by_model.values())
print("Keyless model-only predictions OK")

# ---- Odds API market-only fallback when ESPN has no upcoming fixtures
sources.ODDS_API_KEY = "fake-odds-key"
engine.ODDS_API_KEY = "fake-odds-key"
orig_fixtures = sources.espn_fixtures
sources.espn_fixtures = lambda comp, days: (pd.DataFrame(columns=sources.FIX_COLS), "")
try:
    notes = []
    fallback = engine.predict_football(progress=lambda m: None, notes=notes, sports_active=sources.odds_sports()[0])
    by_fb = {m["league_key"]: m for m in fallback if m["league_key"] in ESPN_KEYS}
    assert set(by_fb) == set(ESPN_KEYS), (list(by_fb), notes)
    assert all(m["source"] == "market" for m in by_fb.values())
finally:
    sources.espn_fixtures = orig_fixtures
print("Odds API market-only fallback OK")

# ---- health checks report all keyless leagues
import checks
report = dict((name, (ok, msg)) for name, ok, msg in checks.run_checks())
for key in ESPN_KEYS:
    assert f"ESPN soccer results ({COMP_BY_KEY[key]['name']}, no key)" in report
print("Health checks OK")

print("ALL ESPN LEAGUE TESTS PASSED")
