"""OpenFootball public JSON importer.

OpenFootball publishes season files rather than a football-data.org-style API.
This module downloads and caches those files, converts their match records to a
common internal shape, and never treats a missing score as a finished result.

The module is intentionally independent of pandas. sources.py turns the records
into the DataFrames used by the prediction engine.
"""
import hashlib
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import (OPENFOOTBALL_BASE, OPENFOOTBALL_CACHE_HOURS, OPENFOOTBALL_LEAGUES,
                    OPENFOOTBALL_STALE_DAYS, SEASON, offline_enabled)
from store import http_get, now_utc, path, read_json, write_json

_META_FILE = "openfootball_meta.json"


def season_label(season: int) -> str:
    """European season start year -> OpenFootball directory, e.g. 2026 -> 2026-27."""
    season = int(season)
    return f"{season}-{str(season + 1)[-2:]}"


def _file_for(comp: dict) -> str:
    return OPENFOOTBALL_LEAGUES[comp["key"]]["file"] + ".json"


def cache_name(comp: dict, season: int) -> str:
    return f"openfootball/{season_label(season)}/{_file_for(comp)}"


def has_cached_matches(comp: dict, season: int) -> bool:
    """Return whether a nonempty season file is already available locally."""
    payload = _read_cache(cache_name(comp, season))
    return bool(payload and payload.get("matches"))


def _read_cache(name: str):
    if not os.path.exists(path(name)):
        return None
    data = read_json(name, None)
    if not isinstance(data, dict) or not isinstance(data.get("matches"), list):
        return None
    return data


def _cache_age_hours(key: str):
    meta = read_json(_META_FILE, {}) or {}
    fetched = (meta.get(key) or {}).get("fetched_at")
    if not fetched:
        return None
    try:
        when = datetime.fromisoformat(str(fetched).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (now_utc() - when).total_seconds() / 3600)
    except (TypeError, ValueError):
        return None


def _write_cache(name: str, payload: dict, key: str, url: str):
    # write_json uses an atomic temporary-file replace. Create the nested cache
    # directory first; large downloaded datasets are ignored by Git.
    os.makedirs(os.path.dirname(path(name)), exist_ok=True)
    write_json(name, payload)
    meta = read_json(_META_FILE, {}) or {}
    meta[key] = {"fetched_at": now_utc().isoformat(), "url": url,
                 "matches": len(payload.get("matches") or [])}
    write_json(_META_FILE, meta)


def _score(match: dict):
    """Return (home_goals, away_goals, finished), never inferring FT from HT."""
    score = match.get("score")
    if isinstance(score, dict):
        full_time = score.get("ft")
    elif isinstance(score, (list, tuple)):
        full_time = score
    else:
        full_time = None
    if not isinstance(full_time, (list, tuple)) or len(full_time) < 2:
        return None, None, False
    try:
        home, away = float(full_time[0]), float(full_time[1])
    except (TypeError, ValueError):
        return None, None, False
    if not math.isfinite(home) or not math.isfinite(away):
        return None, None, False
    if home < 0 or away < 0 or home != int(home) or away != int(away):
        return None, None, False
    return int(home), int(away), True


def _kickoff(date_value, time_value, comp: dict):
    """Convert an OpenFootball local date/time to an ISO UTC kickoff.

    A date without a time returns None. We do not invent a kickoff time for a
    fixture; sources.py can report and skip those fixtures instead.
    """
    raw_date = str(date_value or "").strip()
    raw_time = str(time_value or "").strip()
    if not raw_date:
        return None
    if "T" in raw_date or " " in raw_date:
        candidate = raw_date
    elif raw_time:
        candidate = f"{raw_date[:10]}T{raw_time}"
    else:
        return None
    try:
        value = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        zone_name = OPENFOOTBALL_LEAGUES[comp["key"]]["timezone"]
        try:
            value = value.replace(tzinfo=ZoneInfo(zone_name))
        except ZoneInfoNotFoundError:
            return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _fixture_id(comp: dict, label: str, match: dict, index: int, seen: set) -> str:
    # OpenFootball has no match ID in these files. Date + round + teams is stable
    # across ordinary downloads and remains unique for home/away fixtures. Index
    # is only a last-resort disambiguator for genuinely duplicate records.
    identity = "|".join((comp["key"], label, str(match.get("date") or "")[:10],
                         str(match.get("round") or ""),
                         str(match.get("team1") or ""), str(match.get("team2") or "")))
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:20]
    fixture_id = "of" + digest
    if fixture_id in seen:
        identity += "|" + str(index)
        fixture_id = "of" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:20]
    seen.add(fixture_id)
    return fixture_id


def parse_matches(payload: dict, comp: dict, season: int) -> list[dict]:
    """Normalize OpenFootball matches while preserving unknown/missing scores."""
    label = season_label(season)
    rows, seen = [], set()
    for index, match in enumerate(payload.get("matches") or []):
        if not isinstance(match, dict):
            continue
        home, away = match.get("team1"), match.get("team2")
        date = str(match.get("date") or "")[:10]
        if not home or not away:
            continue
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            continue
        home_goals, away_goals, has_score = _score(match)
        raw_status = str(match.get("status") or "").strip().lower()
        if raw_status in {"postponed", "canceled", "cancelled"}:
            state = "postponed"
            has_score = False
        elif raw_status in {"live", "in_progress", "in-play"}:
            state = "live"
            has_score = False
        elif raw_status in {"scheduled", "timed", "upcoming"}:
            # An explicit upcoming status wins over a stray score field.
            state = "scheduled"
            has_score = False
        elif raw_status in {"post", "ft", "finished", "final", "closed"} and not has_score:
            # A status alone is not evidence of a score. Keep it out of both
            # results and upcoming fixtures rather than guessing.
            state = "unfinished"
        elif has_score:
            state = "finished"
        else:
            state = "scheduled"
        rows.append({
            "fixture_id": _fixture_id(comp, label, match, index, seen),
            "date": date,
            "kickoff": _kickoff(match.get("date"), match.get("time"), comp),
            "home_team": str(home),
            "away_team": str(away),
            "home_goals": home_goals if has_score else None,
            "away_goals": away_goals if has_score else None,
            "league": comp["name"],
            "league_key": comp["key"],
            "status": state,
            "round": match.get("round") or "",
        })
    return rows


def _finish(rows: list[dict], info: dict):
    info["match_count"] = len(rows)
    info["latest_result_date"] = max(
        (r["date"] for r in rows if r["status"] == "finished"), default=None)
    return rows, info


def load(comp: dict, season: int, force: bool = False, offline: bool | None = None):
    """Load one season file, using a valid local cache when appropriate.

    Returns (normalized_matches, info). info['error'] is fatal; warnings are
    non-fatal and are carried by sources.py into the refresh notes. Offline mode
    never calls HTTP and never rewrites the cache. The explicit ``offline``
    argument makes the guarantee hold for direct prediction calls too.
    """
    offline = offline_enabled() if offline is None else offline
    key = comp["key"]
    if key not in OPENFOOTBALL_LEAGUES:
        return [], {"error": f"OpenFootball has no mapping for {key}"}
    label = season_label(season)
    name = cache_name(comp, season)
    cached = _read_cache(name)
    has_cache = bool(cached and cached.get("matches"))
    age = _cache_age_hours(f"{key}:{label}")
    info = {"cache": "missing", "from_cache": False, "cache_age_hours": age,
            "warning": "", "error": ""}

    # A fresh cache avoids unnecessary downloads. In offline mode any nonempty
    # cache is usable, even if it is old; its warning makes that limitation clear.
    if has_cache and (offline or (not force and age is not None and age < OPENFOOTBALL_CACHE_HOURS)):
        info.update(cache="offline" if offline else "fresh", from_cache=True)
        if offline:
            info["warning"] = f"Using cached OpenFootball data for {key} {label}; it may be stale"
        return _finish(parse_matches(cached, comp, season), info)
    if offline:
        info["error"] = f"Offline mode: no cached OpenFootball data for {key} {label}"
        return [], info

    url = f"{OPENFOOTBALL_BASE.rstrip('/')}/{label}/{_file_for(comp)}"
    response = http_get(url, provider="of", min_interval=1.0, retries=2)
    if response.ok and isinstance(response.data, dict) and isinstance(response.data.get("matches"), list):
        incoming = response.data["matches"]
        if incoming:
            _write_cache(name, response.data, f"{key}:{label}", url)
            info.update(cache="network", from_cache=False)
            return _finish(parse_matches(response.data, comp, season), info)
        if has_cache:
            # Never replace a good cache with an empty/accidentally truncated feed.
            info.update(cache="stale-cache", from_cache=True)
            info["warning"] = "OpenFootball returned no matches; kept the previous cache"
            return _finish(parse_matches(cached, comp, season), info)
        info["cache"] = "empty"
        return [], info

    error = response.error or "invalid OpenFootball response"
    if has_cache:
        info.update(cache="stale-cache", from_cache=True)
        info["warning"] = f"OpenFootball fetch failed ({error}); using cached data"
        return _finish(parse_matches(cached, comp, season), info)
    info["error"] = f"OpenFootball {key} {label}: {error}"
    return [], info


def results(comp: dict, season: int, offline: bool | None = None):
    """Return only finished matches with two valid, non-future full-time scores."""
    rows, info = load(comp, season, offline=offline)
    today = now_utc().date().isoformat()
    finished = [r for r in rows if r["status"] == "finished"
                and r["home_goals"] is not None and r["away_goals"] is not None
                and r["date"] <= today]
    # Freshness must describe the results actually eligible for history, not a
    # suspicious future-dated record that was filtered out above.
    info["latest_result_date"] = max((r["date"] for r in finished), default=None)
    return finished, info


def fixtures(comp: dict, days_ahead: int, season: int | None = None, offline: bool | None = None):
    """Return upcoming, scheduled matches with a known timezone-aware kickoff."""
    season = SEASON if season is None else season
    rows, info = load(comp, season, offline=offline)
    now = now_utc()
    end = now + timedelta(days=days_ahead)
    outgoing, missing_time = [], 0
    for row in rows:
        if row["status"] != "scheduled":
            continue
        if not row["kickoff"]:
            missing_time += 1
            continue
        try:
            kickoff = datetime.fromisoformat(row["kickoff"].replace("Z", "+00:00"))
        except ValueError:
            missing_time += 1
            continue
        if now - timedelta(minutes=5) <= kickoff <= end:
            outgoing.append(row)
    info["skipped_without_kickoff"] = missing_time
    if missing_time:
        note = f"{missing_time} OpenFootball fixture(s) without a kickoff time were skipped"
        info["warning"] = "; ".join(x for x in (info.get("warning"), note) if x)
    return outgoing, info


def is_stale(comp: dict, season: int, info: dict | None = None) -> bool:
    """Check current-season result freshness; completed prior seasons are exempt."""
    if int(season) != int(SEASON):
        return False
    if info is None:
        _, info = load(comp, season)
    latest = info.get("latest_result_date")
    if not latest:
        # An empty current-season feed is not evidence of fresh coverage. Let
        # the caller warn and use its explicit fallback instead.
        return True
    try:
        age_days = (now_utc().date() - datetime.strptime(latest, "%Y-%m-%d").date()).days
    except ValueError:
        return True
    # Future-dated results are also suspicious and must not be trusted blindly.
    return age_days < 0 or age_days > OPENFOOTBALL_STALE_DAYS


def freshness_note(comp: dict, season: int, info: dict | None = None) -> str:
    if not is_stale(comp, season, info):
        return ""
    latest = (info or {}).get("latest_result_date") or "no finished result"
    return (f"OpenFootball {comp['name']} {season_label(season)} may be stale "
            f"(latest finished result: {latest}); using ESPN for recent results")


def cache_status(comp: dict, season: int) -> dict:
    rows, info = load(comp, season)
    return {"league": comp["key"], "season": season_label(season),
            "cache": info.get("cache", "unknown"), "from_cache": info.get("from_cache", False),
            "matches": len(rows), "latest_result_date": info.get("latest_result_date"),
            "stale": is_stale(comp, season, info), "error": info.get("error", ""),
            "warning": info.get("warning", "")}
