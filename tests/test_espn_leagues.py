"""Network-free regression tests for the keyless ESPN-backed leagues.

Saudi Pro League (SAPL -> ksa.1) and Scottish Premiership (SCO -> sco.1)
provide both fixtures and season results from ESPN's public scoreboard.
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
from config import COMP_BY_KEY, ESPN_SOCCER_LEAGUES
from store import Resp, now_utc, read_json

NOW = now_utc()
iso = lambda d: (NOW + timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")

# ---- config wiring
assert COMP_BY_KEY["SAPL"]["name"] == "Saudi Pro League"
assert COMP_BY_KEY["SCO"]["name"] == "Scottish Premiership"
assert COMP_BY_KEY["SAPL"]["src"] == COMP_BY_KEY["SCO"]["src"] == "espn"
assert ESPN_SOCCER_LEAGUES["SAPL"] == "ksa.1"
assert ESPN_SOCCER_LEAGUES["SCO"] == "sco.1"
assert COMP_BY_KEY["SAPL"]["apis_code"] == 307
assert COMP_BY_KEY["SCO"]["apis_code"] == 301
assert "soccer_saudi_arabia_pro_league" in COMP_BY_KEY["SAPL"]["odds"]
assert "soccer_spl" in COMP_BY_KEY["SCO"]["odds"]

LEAGUES = {
    "ksa.1": ("SAPL", "Saudi Pro League", ["Al Hilal", "Al Nassr", "Al Ittihad", "Al Ahli", "Al Shabab", "Al Ettifaq"]),
    "sco.1": ("SCO", "Scottish Premiership", ["Celtic", "Rangers", "Aberdeen", "Hibernian", "Dundee", "Motherwell"]),
}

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

events = {"ksa.1": [], "sco.1": []}
# Finished matches spread over the last five months (month-sized ESPN queries).
for slug, (key, name, teams) in LEAGUES.items():
    for month_back in range(5, 0, -1):
        day = (NOW - timedelta(days=month_back * 28)).strftime("%Y-%m-%d")
        for i in range(6):
            home, away = teams[i % len(teams)], teams[(i + 2) % len(teams)]
            events[slug].append(event(f"{slug}-h{month_back}-{i}", home, away,
                                      f"{day}T15:00:00Z", "post", (i + month_back) % 4, (i + 1) % 3))
    # One scheduled fixture per league in the fixture window.
    events[slug].append(event(f"{slug}-next", teams[0], teams[1], iso(1), "pre"))
    # An unscored "post" event must never enter training history.
    events[slug].append(event(f"{slug}-unfinished", teams[2], teams[3],
                              (NOW - timedelta(days=2)).strftime("%Y-%m-%dT15:00:00Z"), "post"))

upcoming = {slug: events[slug][-2] for slug in LEAGUES}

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
            {"key": "soccer_saudi_arabia_pro_league", "active": True, "title": "Saudi Pro League"},
            {"key": "soccer_spl", "active": True, "title": "Premiership - Scotland"},
        ], headers={"x-requests-remaining": "400"})
    if "/odds" in url:
        slug = "ksa.1" if "saudi" in url else "sco.1" if "soccer_spl" in url else None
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
sapl = COMP_BY_KEY["SAPL"]
fx, err = sources.espn_fixtures(sapl, 3)
assert not err, err
assert len(fx) == 1 and fx.iloc[0]["league_key"] == "SAPL" and fx.iloc[0]["league"] == "Saudi Pro League"
assert fx.iloc[0]["home_team"] == "Al Hilal" and fx.iloc[0]["away_team"] == "Al Nassr"
assert fx.iloc[0]["kickoff"].endswith("Z")

sco = COMP_BY_KEY["SCO"]
res, err = sources.espn_season_results(sco, engine.SEASON)
assert not err, err
assert len(res) == 30, len(res)                      # 5 months x 6 finished, unscored excluded
assert res["league_key"].eq("SCO").all() and res["league"].eq("Scottish Premiership").all()
assert res["home_goals"].notna().all() and res["away_goals"].notna().all()
print("ESPN fixture and season-result parsing OK")

# ---- API-Football league-id guard (country check for Scotland's 'Premier League')
assert sources._league_name_ok(sapl, [{"league": {"name": "Saudi Pro League", "country": {"name": "Saudi Arabia"}}}])
assert not sources._league_name_ok(sapl, [{"league": {"name": "Premier League", "country": {"name": "England"}}}])
assert sources._league_name_ok(sco, [{"league": {"name": "Premier League", "country": {"name": "Scotland"}}}])
assert not sources._league_name_ok(sco, [{"league": {"name": "Premier League", "country": {"name": "England"}}}])
print("ESPN-league API-Football id guards OK")

# ---- full refresh -> predictions for both leagues
result = engine.refresh(progress=lambda m: None)
d = engine.load_picks()
by = {}
for m in d["matches"]:
    by.setdefault(m["league_key"], []).append(m)
assert "SAPL" in by and "SCO" in by, (result["notes"], list(by))
for key, name in (("SAPL", "Saudi Pro League"), ("SCO", "Scottish Premiership")):
    assert len(by[key]) == 1, by[key]
    m = by[key][0]
    assert m["league"] == name and m["source"] == "model+market", m
    markets = {s["market"] for s in m["selections"]}
    for need in ("1X2", "Total Goals", "GG / NG"):
        assert need in markets, (key, need)
    assert any(s["odds_src"] == "live" for s in m["selections"]), key
    print(key, "prediction:", m["home"], "vs", m["away"], "-", len(m["selections"]), "selections")

hist = pd.read_csv("data/football_history.csv")
for key in ("SAPL", "SCO"):
    assert (hist["league_key"] == key).sum() == 30, key
assert read_json("meta.json", {}).get("espnbackfill:SAPL:" + str(engine.SEASON))
assert read_json("meta.json", {}).get("espnbackfill:SCO:" + str(engine.SEASON))
print("History backfill and cached predictions OK")

# ---- model-only predictions work without an Odds API key
sources.ODDS_API_KEY = ""
engine.ODDS_API_KEY = ""
model_only = engine.predict_football(progress=lambda m: None, notes=[], sports_active=[])
by_model = {m["league_key"]: m for m in model_only if m["league_key"] in ("SAPL", "SCO")}
assert set(by_model) == {"SAPL", "SCO"}, list(by_model)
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
    by_fb = {m["league_key"]: m for m in fallback if m["league_key"] in ("SAPL", "SCO")}
    assert set(by_fb) == {"SAPL", "SCO"}, (list(by_fb), notes)
    assert all(m["source"] == "market" for m in by_fb.values())
finally:
    sources.espn_fixtures = orig_fixtures
print("Odds API market-only fallback OK")

# ---- health checks report both keyless leagues
import checks
report = dict((name, (ok, msg)) for name, ok, msg in checks.run_checks())
assert "ESPN soccer results (Saudi Pro League, no key)" in report
assert "ESPN soccer results (Scottish Premiership, no key)" in report
print("Health checks OK")

print("ALL ESPN LEAGUE TESTS PASSED")
