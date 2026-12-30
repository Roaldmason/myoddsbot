"""Network-free OpenFootball importer regression tests.
Run from the project folder: python tests/test_openfootball.py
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
os.environ["SEASON"] = "2026"
os.environ["OPENFOOTBALL_CACHE_HOURS"] = "0"       # force a fetch for this test
os.environ["OPENFOOTBALL_STALE_DAYS"] = "3"
os.environ.pop("OFFLINE_MODE", None)

import openfootball as of
import sources
from config import COMP_BY_KEY
from store import Resp, now_utc, read_json

comp = COMP_BY_KEY["PL"]
season = 2026
now = now_utc()
finished_date = (now - timedelta(days=1)).date().isoformat()
upcoming_date = (now + timedelta(days=1)).date().isoformat()
payload = {"name": "Test league", "matches": [
    # Dictionary form: only ft is a final score; ht alone is not enough.
    {"round": "Matchday 1", "date": finished_date, "time": "20:00",
     "team1": "Arsenal FC", "team2": "Chelsea FC", "score": {"ht": [1, 0], "ft": [2, 1]}},
    # List form is also used by OpenFootball.
    {"round": "Matchday 1", "date": finished_date, "time": "15:00",
     "team1": "Liverpool FC", "team2": "Everton FC", "score": [0, 0]},
    # Upcoming fixture with a known local kickoff.
    {"round": "Matchday 2", "date": upcoming_date, "time": "15:00",
     "team1": "Arsenal FC", "team2": "Liverpool FC"},
    # No time: must not get an invented kickoff.
    {"round": "Matchday 2", "date": upcoming_date,
     "team1": "Chelsea FC", "team2": "Everton FC"},
    # Explicitly postponed, even though it has a time.
    {"round": "Matchday 2", "date": upcoming_date, "time": "15:00", "status": "postponed",
     "team1": "Arsenal FC", "team2": "Chelsea FC"},
    # HT-only is not a final result.
    {"round": "Matchday 1", "date": finished_date, "time": "15:00",
     "team1": "Everton FC", "team2": "Chelsea FC", "score": {"ht": [1, 1]}},
]}
calls = []


def fake_get(url, **kwargs):
    calls.append(url)
    assert "/2026-27/en.1.json" in url, url
    return Resp(True, 200, payload)


of.http_get = fake_get
results, err = sources.of_results(comp, season)
assert not err, err
assert len(results) == 2, results
assert set(results["home_goals"]) == {0, 2}
assert set(results["away_goals"]) == {0, 1}
assert results["fixture_id"].str.startswith("of").all()
assert results["league_key"].eq("PL").all()
assert results.attrs["openfootball"]["latest_result_date"] == finished_date
# A kickoff-time correction must not change the match identity.
changed_time = {"matches": [dict(payload["matches"][0], time="21:00")]}
assert of.parse_matches(changed_time, comp, season)[0]["fixture_id"] == results.iloc[0]["fixture_id"]
# Reordering downloads must not change identities for unique matches.
reordered = of.parse_matches({"matches": list(reversed(payload["matches"]))}, comp, season)
reordered_ids = {(r["date"], r["home_team"], r["away_team"]): r["fixture_id"] for r in reordered}
for row in results.itertuples():
    assert reordered_ids[(row.date, row.home_team, row.away_team)] == row.fixture_id
print("OpenFootball result schema, deterministic IDs, and finished-only filtering OK")

fixtures, err = sources.of_fixtures(comp, 3)
assert not err, err
assert len(fixtures) == 1, fixtures
assert fixtures.iloc[0]["home_team"] == "Arsenal FC"
assert fixtures.iloc[0]["kickoff"].endswith("Z")
assert fixtures.attrs["openfootball"]["skipped_without_kickoff"] == 1
# London is UTC+1 in August: 20:00 local must become 19:00 UTC.
assert of._kickoff("2026-08-21", "20:00", comp) == "2026-08-21T19:00:00Z"
print("OpenFootball fixture filtering and timezone conversion OK")

assert os.path.exists("data/openfootball/2026-27/en.1.json")
assert read_json("openfootball_meta.json", {})["PL:2026-27"]["matches"] == len(payload["matches"])

# Offline mode must use the cache without calling HTTP, even with force=True.
# The explicit flag also protects direct prediction calls when the environment
# variable has not been set in the current process.
def forbidden_get(*args, **kwargs):
    raise AssertionError("HTTP called while offline")


of.http_get = forbidden_get
cached_rows, info = of.load(comp, season, force=True, offline=True)
assert cached_rows and info["from_cache"] and info["cache"] == "offline"
os.environ["OFFLINE_MODE"] = "1"
cached_rows, info = of.load(comp, season, force=True)
assert cached_rows and info["from_cache"] and info["cache"] == "offline"
assert "may be stale" in info["warning"]

# A different league has no cache: offline mode must fail explicitly, not call HTTP.
rows, info = of.load(COMP_BY_KEY["PD"], season)
assert not rows and "no cached OpenFootball data" in info["error"]
print("OpenFootball offline cache and no-data behavior OK")

# An empty online response must not overwrite the good cache.
os.environ.pop("OFFLINE_MODE", None)
of.http_get = lambda *args, **kwargs: Resp(True, 200, {"name": "empty", "matches": []})
rows, info = of.load(comp, season, force=True)
assert rows and info["from_cache"] and "kept the previous cache" in info["warning"]
assert read_json("openfootball/2026-27/en.1.json", {})["matches"]
print("OpenFootball empty-response cache protection OK")

# Freshness is checked for the current season, not for a completed prior season.
stale_info = {"latest_result_date": (now - timedelta(days=10)).date().isoformat()}
assert of.is_stale(comp, season, stale_info)
assert not of.is_stale(comp, season - 1, stale_info)
assert of.freshness_note(comp, season, stale_info)


def fake_check_get(url, **kwargs):
    return Resp(True, 200, payload)


of.http_get = fake_check_get
report = sources.of_check()
assert len(report) == 7 and all(ok for _, ok, _ in report), report
assert of.is_stale(comp, season, {"latest_result_date": None})
assert "no finished result" in of.freshness_note(comp, season, {"latest_result_date": None})
print("OpenFootball health checks and empty-feed warning OK")
assert {k for k, c in COMP_BY_KEY.items() if c["src"] == "of"} == {
    "PL", "PD", "BL1", "SA", "FL1", "DED", "PPL"}
assert COMP_BY_KEY["CL"]["src"] == "fd"
print("OpenFootball freshness and league mappings OK")
print("ALL OPENFOOTBALL TESTS PASSED")
