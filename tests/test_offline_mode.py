"""Prove that offline mode uses local files and never calls the network.
Run from the project folder: python tests/test_offline_mode.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
shutil.copytree(HERE, os.path.join(TMP, "p"),
                ignore=shutil.ignore_patterns(".git", "__pycache__", "tests", ".env", "*.log"))
os.chdir(os.path.join(TMP, "p"))
sys.path.insert(0, os.getcwd())

# Start with genuinely empty local data, not the repository's sample history.
shutil.rmtree("data", ignore_errors=True)
os.makedirs("data", exist_ok=True)
os.environ["OFFLINE_MODE"] = "1"

import requests
import engine
import checks
import store
from config import offline_enabled

assert offline_enabled()
original_get = requests.get


def forbidden_get(*args, **kwargs):
    raise AssertionError(f"Network request attempted in offline mode: {args[0] if args else kwargs}")


requests.get = forbidden_get
try:
    # No picks and no history: refresh must remain a safe local operation.
    result = engine.refresh()
    assert result["ok"] and result["offline"] is True
    assert result["matches"] == 0
    assert engine.offline_status()["cached_matches"] == 0
    assert not os.path.exists("data/picks.json"), "offline no-data refresh must not block a later online refresh"

    # The central HTTP guard must return before requests.get is reached.
    response = store.http_get("https://example.invalid/should-not-be-called")
    assert not response.ok
    assert "offline mode" in response.error

    # Local API checks must not probe Telegram or any football provider.
    report = checks.run_checks()
    assert any(name == "Offline mode" and ok for name, ok, _ in report)

    # A fixtures-only OpenFootball file is not training data. It must not
    # unlock predictions from unrelated history or create an offline cache.
    future_date = (store.now_utc() + timedelta(days=1)).strftime("%Y-%m-%d")
    fixture_cache = engine.of.cache_name(engine.COMP_BY_KEY["PL"], engine.SEASON)
    os.makedirs(os.path.dirname(engine.path(fixture_cache)), exist_ok=True)
    engine.write_json(fixture_cache, {"matches": [{
        "date": future_date, "time": "20:00", "team1": "Future Home", "team2": "Future Away",
    }]})
    fixtures_only = engine.refresh()
    assert fixtures_only["generated"] is False
    assert fixtures_only["football_matches"] == 0
    assert not os.path.exists("data/offline_picks.json")
    assert not os.path.exists("data/picks.json")
    shutil.rmtree("data/openfootball", ignore_errors=True)

    # Empty/malformed local cache content is a safe no-data state.
    engine.write_json("picks.json", {})
    assert engine.picks_age_hours() is None
    assert engine.upcoming_matches() == []
    assert engine.offline_status()["cached_matches"] == 0

    # A cached pick remains visible even when its kickoff is in the past. With
    # no usable OpenFootball results it is explicitly a stale fallback, not a
    # newly generated offline prediction.
    cached = {
        "generated_at": "2020-01-01T00:00:00+00:00",
        "notes": [],
        "matches": [{
            "id": "cached:1", "sport": "football", "league_key": "PL", "league": "Cached League",
            "home": "Cached Home", "away": "Cached Away", "kickoff": "2020-01-02T00:00:00Z",
            "source": "model", "info": {}, "selections": [{
                # Below the normal online display thresholds: offline must
                # still show the selection stored in the cache.
                "market": "1X2", "label": "Cached Home Win", "prob": 0.55,
                "odds": 1.10, "odds_src": "est", "code": "H",
            }],
        }],
    }
    engine.write_json("picks.json", cached)
    assert len(engine.upcoming_matches()) == 1
    assert engine.upcoming_matches()[0]["sport"] == "football"
    assert engine.upcoming_matches()[0]["offline_fallback"] is True
    assert engine.offline_status()["cached_matches"] == 1
    assert engine.offline_status()["online_football_cached"] == 1
    result = engine.refresh()
    assert result["generated"] is False
    assert result["football_matches"] == 0
    assert result["cached_football_matches"] == 1
    assert store.read_json("picks.json", {}) == cached, "offline refresh must not rewrite cached picks"

    # Exercise the actual CLI entry point, not just the Python helper functions.
    env = dict(os.environ, OFFLINE_MODE="1")
    for args in (["offline"], ["football", "--offline"]):
        completed = subprocess.run(
            [sys.executable, "main.py", *args], capture_output=True, text=True,
            env=env, timeout=60, check=False,
        )
        assert completed.returncode == 0, (args, completed.stdout, completed.stderr)
        assert "Cached Home vs Cached Away" in completed.stdout, (args, completed.stdout)
        assert "Cached Home Win" in completed.stdout, completed.stdout
        assert "OFFLINE CACHE" in completed.stdout, completed.stdout
        assert "stale online fallback; not regenerated" in completed.stdout, completed.stdout
finally:
    requests.get = original_get

print("OFFLINE MODE TESTS PASSED: no data, no network, cached picks readable")
