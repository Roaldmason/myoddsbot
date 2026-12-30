"""Network-free regression tests for the accuracy/results additions.
Run from the project folder: python tests/test_accuracy.py
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
shutil.copytree(HERE, os.path.join(TMP, "p"),
                ignore=shutil.ignore_patterns(".git", "__pycache__", "tests", ".env", "*.log"))
os.chdir(os.path.join(TMP, "p"))
sys.path.insert(0, os.getcwd())
for name in ("meta.json", "picks_log.json", "settled.json"):
    p = os.path.join("data", name)
    if os.path.exists(p):
        os.remove(p)

import pandas as pd
from store import Resp, now_utc
import engine
import sources
import settle


# ---- ESPN soccer response -> normal history schema -------------------------
def soccer_get(url, *, headers=None, params=None, provider="", **kw):
    if "/soccer/eng.1/scoreboard" not in url:
        return Resp(False, 404, error="unexpected " + url)
    kickoff = "2026-12-30T20:00:00Z"
    events = [
        {"id": "finished", "date": kickoff, "competitions": [{
            "date": kickoff, "status": {"type": {"state": "post", "completed": True}},
            "competitors": [
                {"homeAway": "home", "team": {"displayName": "Arsenal"}, "score": "2"},
                {"homeAway": "away", "team": {"displayName": "Chelsea"}, "score": {"value": "1"}},
            ]}]},
        {"id": "upcoming", "date": kickoff, "competitions": [{
            "date": kickoff, "status": {"type": {"state": "pre"}},
            "competitors": [
                {"homeAway": "home", "team": {"displayName": "Liverpool"}, "score": "0"},
                {"homeAway": "away", "team": {"displayName": "Everton"}, "score": "0"},
            ]}]},
    ]
    return Resp(True, 200, {"events": events})


sources.http_get = soccer_get
df, err = sources.espn_results_for("PL", days=1)
assert not err, err
assert len(df) == 2
assert {"date", "league", "league_key", "home_goals", "away_goals", "kickoff", "status"}.issubset(df.columns)
finished = df.dropna(subset=["home_goals", "away_goals"])
assert len(finished) == 1
row = finished.iloc[0]
assert row["date"] == "2026-12-30"
assert row["league_key"] == "PL" and row["league"] == "Premier League"
assert (row["home_goals"], row["away_goals"]) == (2, 1)
assert df[df["fixture_id"] == "esupcoming"]["home_goals"].isna().all()
print("ESPN schema and finished-only filtering OK")


# ---- BTTS consensus price/probability lookup -------------------------------
ev = {"home": "Arsenal", "away": "Chelsea"}
cons = {"best": {("btts", "Yes"): (1.90, "Book", "book", 999)},
        "h2h": {}, "totals": {}, "btts": {"Yes": 0.52, "No": 0.48}}
assert engine._price_for("BTTS_Y", ev, cons)[0] == 1.90
assert engine._market_prob_for("BTTS_N", ev, cons) == 0.48
print("BTTS odds lookup OK")


# ---- Settlement outcomes and live-only ROI --------------------------------
res = {"home_goals": 2, "away_goals": 2}
assert settle._result_of({"_sport": "football", "code": "D"}, res) == "win"
assert settle._result_of({"_sport": "football", "code": "BTTS_Y"}, res) == "win"
assert settle._result_of({"_sport": "football", "code": "O2.5"}, res) == "win"
assert settle._result_of({"_sport": "football", "code": "U2.5"}, res) == "lose"
assert settle._profit({"odds_src": "est", "odds": 2.0}, "push") is None
assert settle._profit({"odds_src": "live", "odds": 2.0}, "push") == 0.0

one = {"m1": {"selections": {
    "1X2|H": {"market": "1X2", "code": "H", "prob": 0.2, "outcome": "lose",
              "odds_src": "live", "odds": 2.0, "profit": -1.0},
    "1X2|D": {"market": "1X2", "code": "D", "prob": 0.5, "outcome": "win",
              "odds_src": "live", "odds": 2.0, "profit": 1.0},
    "1X2|A": {"market": "1X2", "code": "A", "prob": 0.3, "outcome": "lose",
              "odds_src": "live", "odds": 3.0, "profit": -1.0},
}}}
perf = settle.performance(one)["1X2"]
assert perf["n"] == 1 and perf["hit_rate"] == 1.0
assert abs(perf["logloss"] - 0.6931) < 0.001
assert perf["roi_live"] == 1.0
print("Settlement and categorical log-loss OK")


# ---- Only one side of a binary market is used for blend learning -----------
binary = {"m2": {"match_id": "m2", "selections": {
    "total|over": {"market": "Total Goals", "code": "O2.5", "model_prob": 0.6,
                   "market_prob": 0.5, "prob": 0.56, "outcome": "win"},
    "total|under": {"market": "Total Goals", "code": "U2.5", "model_prob": 0.4,
                    "market_prob": 0.5, "prob": 0.44, "outcome": "lose"},
    "btts|yes": {"market": "GG / NG", "code": "BTTS_Y", "model_prob": 0.6,
                 "market_prob": 0.5, "prob": 0.56, "outcome": "win"},
    "btts|no": {"market": "GG / NG", "code": "BTTS_N", "model_prob": 0.4,
                "market_prob": 0.5, "prob": 0.44, "outcome": "lose"},
}}}
settle.update_blend_weights(binary)
from store import read_json
samples = read_json("meta.json", {})["blend_samples"]
assert samples["over25"] == 1 and samples["btts"] == 1, samples
print("Canonical blend-learning samples OK")


# ---- Recent results use timezone-aware comparisons -------------------------
today = now_utc().date().isoformat()
pd.DataFrame([{"fixture_id": "fd1", "date": today, "home_team": "A", "away_team": "B",
               "home_goals": 1, "away_goals": 0, "league": "Premier League", "league_key": "PL"}]
             ).to_csv("data/football_history.csv", index=False)
rows = engine.latest_results(days=1)
assert len(rows) == 1 and rows[0]["home"] == "A"
print("Recent-results date handling OK")
print("ALL ACCURACY REGRESSION TESTS PASSED")
