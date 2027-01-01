# ============================================================
#  sources.py - every outside API in one place. Each function
#  returns plain pandas / dicts and NEVER raises on API errors:
#  problems come back as messages so the bot can report them.
# ============================================================
import logging
import re
from datetime import date, timedelta

import pandas as pd

import openfootball as of
from config import (APISPORTS_DAILY_LIMIT, APISPORTS_FOOTBALL_BASE, APISPORTS_KEY,
                    BALLDONTLIE_BASE, BALLDONTLIE_KEY, COMP_BY_KEY, ESPN_BACKFILL_MONTHS,
                    ESPN_BACKFILL_PREV_SEASON_MONTHS, ESPN_BASE, ESPN_RESULTS_DAYS,
                    ESPN_SOCCER_LEAGUES, FOOTBALL_DATA_BASE, FOOTBALL_DATA_KEY, ODDS_API_BASE, ODDS_API_KEY,
                    ODDS_CACHE_HOURS, ODDS_MARKETS, ODDS_MONTHLY_BUDGET, ODDS_REGIONS, OPENFOOTBALL_LEAGUES,
                    PREFERRED_BOOKMAKERS, SEASON)
from models import devig, norm_text
from store import Budget, http_get, now_utc, read_json, write_json

logger = logging.getLogger(__name__)

FD_PACE = 6.5          # football-data.org free: 10 calls / minute
APIS_PACE = 6.5        # API-Football free: 10 calls / minute
BDL_PACE = 12.5        # balldontlie free: 5 calls / minute
RESULT_COLS = ["fixture_id", "date", "home_team", "away_team", "home_goals", "away_goals", "league", "league_key"]
FIX_COLS = ["fixture_id", "league", "league_key", "home_team", "away_team", "kickoff"]

apis_budget = Budget("apisports", APISPORTS_DAILY_LIMIT, "day")
odds_budget = Budget("oddsapi", ODDS_MONTHLY_BUDGET, "month")


# ══════════════════════════════════════════════════════════════
#  football-data.org
# ══════════════════════════════════════════════════════════════
def _fd_get(endpoint: str, params: dict):
    if not FOOTBALL_DATA_KEY:
        return None, "FOOTBALL_DATA_KEY not set"
    r = http_get(f"{FOOTBALL_DATA_BASE}/{endpoint}", headers={"X-Auth-Token": FOOTBALL_DATA_KEY},
                 params=params, provider="fd", min_interval=FD_PACE)
    return (r.data, "") if r.ok else (None, r.error)


def fd_fixtures(comp: dict, days_ahead: int):
    today = now_utc().date()
    data, err = _fd_get(f"competitions/{comp['code']}/matches",
                        {"dateFrom": str(today), "dateTo": str(today + timedelta(days=days_ahead)),
                         "status": "SCHEDULED,TIMED"})
    if data is None:
        return pd.DataFrame(columns=FIX_COLS), err
    rows = [{"fixture_id": f"fd{m['id']}", "league": comp["name"], "league_key": comp["key"],
             "home_team": m["homeTeam"].get("name"), "away_team": m["awayTeam"].get("name"),
             "kickoff": m.get("utcDate")} for m in data.get("matches", [])
            if m.get("homeTeam", {}).get("name") and m.get("awayTeam", {}).get("name")]
    return pd.DataFrame(rows, columns=FIX_COLS), ""


def fd_results(comp: dict, season: int):
    data, err = _fd_get(f"competitions/{comp['code']}/matches", {"season": season, "status": "FINISHED"})
    if data is None:
        return pd.DataFrame(columns=RESULT_COLS), err
    rows = []
    for m in data.get("matches", []):
        ft = (m.get("score") or {}).get("fullTime") or {}
        if ft.get("home") is None or ft.get("away") is None:
            continue
        rows.append({"fixture_id": f"fd{m['id']}", "date": (m.get("utcDate") or "")[:10],
                     "home_team": m["homeTeam"]["name"], "away_team": m["awayTeam"]["name"],
                     "home_goals": ft["home"], "away_goals": ft["away"],
                     "league": comp["name"], "league_key": comp["key"]})
    return pd.DataFrame(rows, columns=RESULT_COLS), ""


# ══════════════════════════════════════════════════════════════
#  OpenFootball public JSON (keyless; cached locally)
# ══════════════════════════════════════════════════════════════
def _of_frame(rows: list[dict], columns: list[str], info: dict) -> pd.DataFrame:
    """Keep provider diagnostics on the DataFrame for the engine/checks."""
    df = pd.DataFrame(rows, columns=columns)
    df.attrs["openfootball"] = info
    warnings = [info["warning"]] if info.get("warning") else []
    df.attrs["warnings"] = warnings
    return df


def of_results(comp: dict, season: int, offline: bool | None = None):
    rows, info = of.results(comp, season, offline=offline)
    return _of_frame(rows, RESULT_COLS, info), info.get("error", "")


def of_fixtures(comp: dict, days_ahead: int, offline: bool | None = None):
    rows, info = of.fixtures(comp, days_ahead, offline=offline)
    return _of_frame(rows, FIX_COLS, info), info.get("error", "")


def of_is_stale(comp: dict, season: int, info: dict | None = None) -> bool:
    return of.is_stale(comp, season, info)


def of_freshness_note(comp: dict, season: int, info: dict | None = None) -> str:
    return of.freshness_note(comp, season, info)


def of_check() -> list[tuple[str, bool, str]]:
    """Check every mapped OpenFootball league without requiring an API key."""
    output = []
    for key in OPENFOOTBALL_LEAGUES:
        comp = COMP_BY_KEY[key]
        rows, info = of.results(comp, SEASON)
        if info.get("error"):
            output.append((f"OpenFootball {key}", False, info["error"]))
            continue
        stale = of.is_stale(comp, SEASON, info)
        message = f"{len(rows)} finished results; {info.get('cache', 'unknown')} cache"
        if not rows:
            message += "; no finished results available"
        if info.get("warning"):
            message += "; " + info["warning"]
        if stale:
            message += "; recent results may be stale"
        output.append((f"OpenFootball {key}", bool(rows) and not stale, message))
    return output


# ══════════════════════════════════════════════════════════════
#  API-Football (api-sports.io)
# ══════════════════════════════════════════════════════════════
def _apis_get(base: str, endpoint: str, params: dict):
    if not APISPORTS_KEY:
        return None, "APISPORTS_KEY not set"
    if apis_budget.remaining() <= 2:
        return None, "API-Football daily request budget used up"
    r = http_get(f"{base}/{endpoint}", headers={"x-apisports-key": APISPORTS_KEY}, params=params,
                 provider="apisports", min_interval=APIS_PACE)
    apis_budget.spend(1)
    if not r.ok:
        return None, r.error
    errors = (r.data or {}).get("errors")
    if errors:   # the API answers 200 even when the plan forbids the request
        msg = "; ".join(f"{k}: {v}" for k, v in errors.items()) if isinstance(errors, dict) else str(errors)
        return None, msg[:200]
    return r.data, ""


def _league_name_ok(comp: dict, items: list) -> bool:
    expect = comp.get("expect")
    if not expect or not items:
        return True
    league = items[0].get("league", {})
    name = norm_text(league.get("name", ""))
    country = norm_text((league.get("country") or {}).get("name", ""))
    expect_country = comp.get("expect_country")
    return expect in name and (not expect_country or expect_country in country)


def apis_fixtures(comp: dict, days_ahead: int, season: int):
    today = now_utc().date()
    data, err = _apis_get(APISPORTS_FOOTBALL_BASE, "fixtures",
                          {"league": comp["code"], "season": season, "from": str(today),
                           "to": str(today + timedelta(days=days_ahead))})
    if data is None:
        return pd.DataFrame(columns=FIX_COLS), err
    items = data.get("response", [])
    if not _league_name_ok(comp, items):
        return pd.DataFrame(columns=FIX_COLS), f"league id {comp['code']} is not '{comp['name']}' - check the id"
    rows = [{"fixture_id": f"as{i['fixture']['id']}", "league": comp["name"], "league_key": comp["key"],
             "home_team": i["teams"]["home"]["name"], "away_team": i["teams"]["away"]["name"],
             "kickoff": i["fixture"]["date"]} for i in items
            if i["fixture"]["status"]["short"] in ("NS", "TBD", "PST") and i["teams"]["home"]["name"]]
    return pd.DataFrame(rows, columns=FIX_COLS), ""


def apis_results(comp: dict, season: int):
    data, err = _apis_get(APISPORTS_FOOTBALL_BASE, "fixtures",
                          {"league": comp["code"], "season": season, "status": "FT-AET-PEN"})
    if data is None:
        return pd.DataFrame(columns=RESULT_COLS), err
    items = data.get("response", [])
    if not _league_name_ok(comp, items):
        return pd.DataFrame(columns=RESULT_COLS), f"league id {comp['code']} is not '{comp['name']}'"
    rows = []
    for i in items:
        g = i.get("goals") or {}
        ft = ((i.get("score") or {}).get("fulltime")) or {}
        hg = ft.get("home") if ft.get("home") is not None else g.get("home")
        ag = ft.get("away") if ft.get("away") is not None else g.get("away")
        if hg is None or ag is None:
            continue
        rows.append({"fixture_id": f"as{i['fixture']['id']}", "date": i["fixture"]["date"][:10],
                     "home_team": i["teams"]["home"]["name"], "away_team": i["teams"]["away"]["name"],
                     "home_goals": hg, "away_goals": ag, "league": comp["name"], "league_key": comp["key"]})
    return pd.DataFrame(rows, columns=RESULT_COLS), ""


def apis_corners(fixture_id: str):
    """Corner counts of one finished match (costs 1 API-Football request)."""
    data, err = _apis_get(APISPORTS_FOOTBALL_BASE, "fixtures/statistics", {"fixture": fixture_id.replace("as", "")})
    if data is None:
        return None, err
    out = []
    for team in data.get("response", []):
        val = next((s.get("value") for s in team.get("statistics", []) if s.get("type") == "Corner Kicks"), None)
        out.append(val)
    if len(out) == 2 and all(isinstance(v, int) for v in out):
        return out, ""          # [home, away]
    return None, "no corner data for this match"


def apis_search_leagues(text: str):
    data, err = _apis_get(APISPORTS_FOOTBALL_BASE, "leagues", {"search": text})
    if data is None:
        return [], err
    return [(i["league"]["id"], i["league"]["name"], (i.get("country") or {}).get("name", "")) for i in data.get("response", [])], ""


# ══════════════════════════════════════════════════════════════
#  balldontlie (NBA)
# ══════════════════════════════════════════════════════════════
def bdl_games(start_date: str, end_date: str, max_pages: int = 8):
    """Games between two dates. Returns (DataFrame, message, reached_end)."""
    if not BALLDONTLIE_KEY:
        return pd.DataFrame(), "BALLDONTLIE_KEY not set", True
    rows, cursor, pages = [], None, 0
    while pages < max_pages:
        params = {"start_date": start_date, "end_date": end_date, "per_page": 100}
        if cursor:
            params["cursor"] = cursor
        r = http_get(f"{BALLDONTLIE_BASE}/games", headers={"Authorization": BALLDONTLIE_KEY},
                     params=params, provider="bdl", min_interval=BDL_PACE)
        pages += 1
        if not r.ok:
            return pd.DataFrame(rows), r.error, False
        for g in r.data.get("data", []):
            final = str(g.get("status", "")).lower().startswith("final")
            rows.append({"game_id": f"bdl{g['id']}", "date": (g.get("date") or "")[:10],
                         "kickoff": g.get("datetime") or g.get("date"),
                         "home_team": g["home_team"]["full_name"], "away_team": g["visitor_team"]["full_name"],
                         "home_pts": g.get("home_team_score") if final else None,
                         "away_pts": g.get("visitor_team_score") if final else None, "final": final})
        cursor = (r.data.get("meta") or {}).get("next_cursor")
        if not cursor:
            return pd.DataFrame(rows), "", True
    return pd.DataFrame(rows), "", False


# ══════════════════════════════════════════════════════════════
#  ESPN tennis (unofficial, no key)
# ══════════════════════════════════════════════════════════════
def _walk_matches(event: dict):
    """ESPN nests matches under groupings (singles/doubles); older shapes use competitions directly."""
    for c in event.get("competitions", []) or []:
        yield event, None, c
    for g in event.get("groupings", []) or []:
        for c in g.get("competitions", []) or []:
            yield event, g, c


def espn_tennis(tour: str):
    """Returns (upcoming, finished, message). Only singles matches."""
    r = http_get(f"{ESPN_BASE}/tennis/{tour}/scoreboard", provider="espn", min_interval=1.0)
    if not r.ok:
        return [], [], r.error
    upcoming, finished = [], []
    for ev in (r.data or {}).get("events", []):
        ev_name = ev.get("name") or ev.get("shortName") or ""
        for event, grp, c in _walk_matches(ev):
            gname = norm_text((grp or {}).get("grouping", {}).get("displayName", "") if grp else "")
            cname = norm_text(((c.get("type") or {}).get("text")) or "")
            if "double" in gname or "double" in cname:
                continue
            comps = c.get("competitors") or []
            if len(comps) != 2:
                continue
            names = [((x.get("athlete") or {}).get("displayName") or (x.get("team") or {}).get("displayName")) for x in comps]
            if not all(names) or any("/" in n for n in names):
                continue
            state = (((c.get("status") or {}).get("type")) or {}).get("state", "")
            rec = {"match_id": str(c.get("id") or f"{ev.get('id')}-{names[0]}-{names[1]}"), "tour": tour,
                   "tournament": ev_name, "a": names[0], "b": names[1],
                   "kickoff": c.get("startDate") or c.get("date") or ev.get("date")}
            if state == "pre":
                upcoming.append(rec)
            elif state == "post":
                winners = [bool(x.get("winner")) for x in comps]
                if sum(winners) == 1:
                    rec["winner"] = names[winners.index(True)]
                    finished.append(rec)
    return upcoming, finished, ""


def _find_rank_rows(obj, out):
    if isinstance(obj, dict):
        if "athlete" in obj and ("points" in obj or "current" in obj):
            out.append(obj)
        for v in obj.values():
            _find_rank_rows(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _find_rank_rows(v, out)


def espn_rankings(tour: str):
    r = http_get(f"{ESPN_BASE}/tennis/{tour}/rankings", provider="espn", min_interval=1.0)
    if not r.ok:
        return {}, r.error
    rows = []
    _find_rank_rows(r.data, rows)
    pts = {}
    for row in rows:
        name = (row.get("athlete") or {}).get("displayName")
        p = row.get("points")
        if name and isinstance(p, (int, float)):
            pts[name] = float(p)
    return pts, "" if pts else "no ranking rows found"


# ══════════════════════════════════════════════════════════════
#  The Odds API
# ══════════════════════════════════════════════════════════════
def odds_sports():
    """Active sport keys (this endpoint does not use credits)."""
    if not ODDS_API_KEY:
        return [], "ODDS_API_KEY not set"
    r = http_get(f"{ODDS_API_BASE}/sports", params={"apiKey": ODDS_API_KEY}, provider="odds", min_interval=0.5)
    if not r.ok:
        return [], r.error
    _record_credits(r.headers)
    return [s for s in r.data if s.get("active")], ""


def _record_credits(headers):
    rem = headers.get("x-requests-remaining") if headers else None
    if rem is not None:
        meta = read_json("meta.json", {}) or {}
        meta["odds_credits_remaining"] = rem
        meta["odds_credits_checked"] = now_utc().isoformat()
        write_json("meta.json", meta)


def odds_events(sport_key: str, force: bool = False):
    """Normalised events with every bookmaker's prices. Cached to save the free credits."""
    cache = read_json("odds_cache.json", {}) or {}
    rec = cache.get(sport_key)
    if rec and not force:
        age_h = (now_utc().timestamp() - rec["ts"]) / 3600
        if age_h < ODDS_CACHE_HOURS:
            return rec["events"], "cached"
    if not ODDS_API_KEY:
        return [], "ODDS_API_KEY not set"
    markets = ODDS_MARKETS
    cost = len(markets.split(",")) * len(ODDS_REGIONS.split(","))
    if odds_budget.remaining() < cost:
        return (rec or {}).get("events", []), "Odds API monthly credit budget used up"
    r = http_get(f"{ODDS_API_BASE}/sports/{sport_key}/odds",
                 params={"apiKey": ODDS_API_KEY, "regions": ODDS_REGIONS, "markets": markets,
                         "oddsFormat": "decimal", "dateFormat": "iso"},
                 provider="odds", min_interval=0.5)
    if not r.ok:
        return (rec or {}).get("events", []), r.error
    odds_budget.spend(cost)
    _record_credits(r.headers)
    events = [_norm_odds_event(e) for e in r.data]
    cache[sport_key] = {"ts": now_utc().timestamp(), "events": events}
    write_json("odds_cache.json", cache)
    return events, ""


def _norm_odds_event(e: dict) -> dict:
    books = {}
    for b in e.get("bookmakers", []):
        rec = {"title": b.get("title", b.get("key")), "h2h": {}, "totals": {}, "btts": {}}
        for m in b.get("markets", []):
            if m["key"] == "h2h":
                rec["h2h"] = {o["name"]: o["price"] for o in m["outcomes"]}
            elif m["key"] == "totals":
                for o in m["outcomes"]:
                    rec["totals"].setdefault(str(o.get("point")), {})[o["name"]] = o["price"]
            elif m["key"] == "btts":
                rec["btts"] = {o["name"]: o["price"] for o in m["outcomes"]}
        books[b["key"]] = rec
    return {"id": e.get("id"), "home": e.get("home_team"), "away": e.get("away_team"),
            "commence": e.get("commence_time"), "books": books}


def consensus(event: dict) -> dict:
    """Average de-vigged probabilities across bookmakers, plus the best price per outcome.
    Returns {"h2h": {name: prob}, "totals": {line: {"Over": p, "Under": p}}, "best": {key: (price, book)}}."""
    h2h_acc, tot_acc, btts_acc, best = {}, {}, {}, {}
    pref = {b: i for i, b in enumerate(PREFERRED_BOOKMAKERS)}
    for bkey, b in event["books"].items():
        if len(b["h2h"]) >= 2:
            names = list(b["h2h"])
            probs = devig([b["h2h"][n] for n in names])
            for n, p in zip(names, probs):
                h2h_acc.setdefault(n, []).append(p)
            for n in names:
                _upd_best(best, ("h2h", n), b["h2h"][n], b["title"], bkey, pref)
        for line, sides in b["totals"].items():
            if "Over" in sides and "Under" in sides:
                po, pu = devig([sides["Over"], sides["Under"]])
                tot_acc.setdefault(line, {"Over": [], "Under": []})["Over"].append(po)
                tot_acc[line]["Under"].append(pu)
                _upd_best(best, ("tot", line, "Over"), sides["Over"], b["title"], bkey, pref)
                _upd_best(best, ("tot", line, "Under"), sides["Under"], b["title"], bkey, pref)
        if "Yes" in b["btts"] and "No" in b["btts"]:
            py, pn = devig([b["btts"]["Yes"], b["btts"]["No"]])
            btts_acc.setdefault("Yes", []).append(py)
            btts_acc.setdefault("No", []).append(pn)
            for n, price in b["btts"].items():
                _upd_best(best, ("btts", n), price, b["title"], bkey, pref)
    avg = lambda xs: sum(xs) / len(xs)
    # use the main total line = the one most bookmakers quote
    totals = {l: {"Over": avg(v["Over"]), "Under": avg(v["Under"]), "n": len(v["Over"])} for l, v in tot_acc.items()}
    btts = {n: avg(v) for n, v in btts_acc.items()}
    return {"h2h": {n: avg(v) for n, v in h2h_acc.items()}, "totals": totals, "btts": btts, "best": best}


def _upd_best(best, key, price, title, bkey, pref):
    """Preferred bookmaker wins if it quotes the outcome; otherwise the highest price."""
    cur = best.get(key)
    rank = pref.get(bkey, 999)
    if cur is None or rank < cur[3] or (rank == cur[3] and price > cur[0]):
        best[key] = (price, title, bkey, rank)


def main_total_line(cons: dict):
    if not cons["totals"]:
        return None
    return float(max(cons["totals"].items(), key=lambda kv: kv[1]["n"])[0])


def match_odds_event(events: list, home: str, away: str, same):
    for e in events:
        if e["home"] and e["away"] and same(e["home"], home) and same(e["away"], away):
            return e
    return None


def odds_key_for(comp: dict, sports: list) -> list:
    """Active Odds API keys for a competition. Uses the fixed keys, plus a text hint for
    competitions whose key we do not know (nations league, AFCON, tennis tournaments)."""
    active = {s["key"]: s for s in sports}
    keys = [k for k in comp.get("odds", []) if k in active]
    hint = comp.get("odds_hint")
    if hint:
        for k, s in active.items():
            text = norm_text(k + " " + s.get("title", ""))
            if hint.startswith("tennis"):
                if k.startswith(hint) and k not in keys:
                    keys.append(k)
            elif hint in text and k not in keys:
                keys.append(k)
    return keys


# ══════════════════════════════════════════════════════════════
#  ESPN soccer scoreboard (free, no key, unofficial)
#  The fastest way to get the latest 2026 results for the covered
#  leagues when no paid football API is reachable.
# ══════════════════════════════════════════════════════════════
# Same fields as RESULT_COLS, plus the original kickoff/status for diagnostics.
# Keeping `date` and the normal league key lets this feed be merged directly into
# football_history.csv instead of becoming a second, incompatible data format.
ESPN_RESULT_COLS = RESULT_COLS + ["kickoff", "status"]


def espn_soccer_leagues() -> tuple[list, str]:
    """Every soccer league slug ESPN knows (for discovering league codes)."""
    r = http_get(f"{ESPN_BASE}/soccer", provider="espn", min_interval=1.0)
    if not r.ok:
        return [], r.error
    out = [{"slug": lg.get("slug"), "name": lg.get("name")} for lg in (r.data or {}).get("leagues", [])
           if lg.get("slug")]
    return out, ""


def espn_soccer(slug: str, days: int = 4, dates: list[str] | None = None):
    """Fixtures/results for one ESPN soccer league over the last `days` days
    (or explicit 'YYYYMMDD' / 'YYYYMM' dates). Finished matches carry score columns."""
    if dates is None:
        today = now_utc().date()
        dates = [(today - timedelta(days=i)).strftime("%Y%m%d") for i in range(days)]
    rows, errs = [], []
    for d in dates:
        r = http_get(f"{ESPN_BASE}/soccer/{slug}/scoreboard", params={"dates": d, "limit": 500},
                     provider="espn", min_interval=1.0)
        if not r.ok:
            errs.append(f"{d}: {r.error}")
            continue
        for ev in (r.data or {}).get("events", []):
            for c in ev.get("competitions", []):
                comps = c.get("competitors") or []
                if len(comps) != 2:
                    continue
                home = next((x for x in comps if x.get("homeAway") == "home"), None)
                away = next((x for x in comps if x.get("homeAway") == "away"), None)
                if not home or not away:
                    continue
                st = ((c.get("status") or {}).get("type") or {})
                state = st.get("state", "")
                finished = state == "post" or st.get("completed") is True

                def _num(x):
                    if isinstance(x, dict):
                        x = x.get("value", x.get("displayValue"))
                    try:
                        return int(float(x))
                    except (TypeError, ValueError):
                        return None

                kickoff = c.get("date") or ev.get("date") or ""
                fallback_date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d
                rows.append({"fixture_id": f"es{ev.get('id')}", "date": kickoff[:10] or fallback_date,
                             "league": slug, "league_key": slug,
                             "home_team": (home.get("team") or {}).get("displayName"),
                             "away_team": (away.get("team") or {}).get("displayName"),
                             "kickoff": kickoff,
                             "home_goals": _num(home.get("score")) if finished else None,
                             "away_goals": _num(away.get("score")) if finished else None,
                             "status": state})
    # An empty scoreboard is a valid response (for example, an off-day), not an
    # HTTP failure. Callers can distinguish it from an actual request error.
    msg = "; ".join(errs) if errs else ""
    return pd.DataFrame(rows, columns=ESPN_RESULT_COLS), msg


def espn_results_for(comp_key: str, days: int = ESPN_RESULTS_DAYS):
    """Latest ESPN results for one of our competition keys (PL, PD, SAPL, ...)."""
    comp_key = str(comp_key).upper()
    slug = ESPN_SOCCER_LEAGUES.get(comp_key)
    if not slug:
        return pd.DataFrame(columns=ESPN_RESULT_COLS), f"no ESPN league mapped for {comp_key}"
    df, err = espn_soccer(slug, days=days)
    if not df.empty:
        df["league_key"] = comp_key
        df["league"] = COMP_BY_KEY.get(comp_key, {}).get("name", slug)
    return df, err


def espn_fixtures(comp: dict, days_ahead: int):
    """Upcoming fixtures for an ESPN-backed competition (Saudi Pro League, Scotland)."""
    slug = ESPN_SOCCER_LEAGUES.get(comp["key"])
    if not slug:
        return pd.DataFrame(columns=FIX_COLS), f"no ESPN league mapped for {comp['key']}"
    today = now_utc().date()
    dates = [(today + timedelta(days=i)).strftime("%Y%m%d") for i in range(days_ahead + 1)]
    df, err = espn_soccer(slug, dates=dates)
    if df.empty:
        return pd.DataFrame(columns=FIX_COLS), err
    upcoming = df[df["status"] == "pre"].copy()
    upcoming = upcoming[upcoming["kickoff"].astype(str).str.len() > 0]
    upcoming["league"] = comp["name"]
    upcoming["league_key"] = comp["key"]
    upcoming = upcoming.drop_duplicates("fixture_id").sort_values("kickoff").reindex(columns=FIX_COLS)
    return upcoming, err


def espn_season_results(comp: dict, season: int, months_back: int | None = None,
                        full_season: bool = False):
    """Finished results for one season of an ESPN-backed competition.

    ESPN's scoreboard accepts whole-month dates ('YYYYMM'), so a full season
    backfill costs only a handful of keyless requests instead of one per day.
    With ``full_season=True`` the whole July-June window is fetched (used for
    the previous season); otherwise the window stops at today.
    """
    slug = ESPN_SOCCER_LEAGUES.get(comp["key"])
    if not slug:
        return pd.DataFrame(columns=RESULT_COLS), f"no ESPN league mapped for {comp['key']}"
    today = now_utc().date()
    season = int(season)
    start = date(season, 7, 1)
    end = date(season + 1, 6, 30) if full_season else min(today, date(season + 1, 6, 30))
    if end < start:
        return pd.DataFrame(columns=RESULT_COLS), ""
    cap = (ESPN_BACKFILL_PREV_SEASON_MONTHS if full_season else ESPN_BACKFILL_MONTHS) \
        if months_back is None else months_back
    months, year, month = [], end.year, end.month
    while (year, month) >= (start.year, start.month) and len(months) < cap:
        months.append(f"{year:04d}{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    months.reverse()
    df, err = espn_soccer(slug, dates=months)
    if df.empty:
        return pd.DataFrame(columns=RESULT_COLS), err
    finished = df[df["status"] == "post"].dropna(subset=["home_goals", "away_goals"]).copy()
    finished = finished[finished["date"] <= today.isoformat()]
    finished["league"] = comp["name"]
    finished["league_key"] = comp["key"]
    finished = finished.drop_duplicates("fixture_id").reindex(columns=RESULT_COLS)
    return finished, err
