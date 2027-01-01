# ============================================================
#  checks.py - "python main.py check": tests every key and API
#  with one small request each and says exactly what is wrong.
# ============================================================
import sources as src
from config import (APISPORTS_FOOTBALL_BASE, APISPORTS_KEY, BALLDONTLIE_BASE, BALLDONTLIE_KEY, COMP_BY_KEY,
                    ESPN_BASE, FOOTBALL_DATA_BASE, FOOTBALL_DATA_KEY, ODDS_API_KEY, SEASON, TELEGRAM_BOT_TOKEN,
                    offline_enabled)
from store import http_get, read_json


def run_checks() -> list[tuple[str, bool, str]]:
    if offline_enabled():
        import engine
        status = engine.offline_status()
        age = status["cache_age_hours"]
        cache_text = f"{status['cached_matches']} matches" + (f", age {age:.1f}h" if age is not None else "")
        return [
            ("Offline mode", True, "prediction-provider network requests are blocked"),
            ("Cached predictions", status["cached"], cache_text),
            ("Local football history", status["football_history_rows"] > 0,
             f"{status['football_history_rows']} rows"),
            ("OpenFootball cache", status["openfootball_cache_files"] > 0,
             f"{status['openfootball_cache_files']} season files cached"),
            ("Telegram", False, "Telegram polling still requires internet; use the local CLI offline"),
        ]
    res = []

    # Telegram
    if not TELEGRAM_BOT_TOKEN:
        res.append(("Telegram token", False, "TELEGRAM_BOT_TOKEN is empty - check .env"))
    else:
        r = http_get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getMe", provider="tg", retries=1)
        who = ((r.data or {}).get("result") or {}).get("username") if r.ok else None
        res.append(("Telegram token", r.ok, f"bot @{who}" if r.ok else r.error))

    # OpenFootball: keyless public JSON for the mapped league feeds.
    res.extend(src.of_check())

    # Champions League is not in the current football.json season directory.
    # Keep its football-data.org fallback visible without requiring that key for
    # the OpenFootball leagues above.
    if COMP_BY_KEY["CL"]["src"] == "fd" and FOOTBALL_DATA_KEY:
        r = http_get(f"{FOOTBALL_DATA_BASE}/competitions/CL", headers={"X-Auth-Token": FOOTBALL_DATA_KEY},
                     provider="fd", retries=1)
        res.append(("football-data.org CL fallback", r.ok,
                    "key works (Champions League reachable)" if r.ok else r.error))
    elif COMP_BY_KEY["CL"]["src"] == "fd":
        res.append(("Champions League fallback", True,
                    "OpenFootball does not cover CL here; ESPN results fallback remains"))

    # API-Football
    if not APISPORTS_KEY:
        res.append(("API-Football (Europa, Nations League, AFCON)", False, "APISPORTS_KEY is empty - those leagues are skipped"))
    else:
        data, err = src._apis_get(APISPORTS_FOOTBALL_BASE, "status", {})
        if data is None:
            res.append(("API-Football key", False, err))
        else:
            acct = (data.get("response") or {})
            req = acct.get("requests", {}) if isinstance(acct, dict) else {}
            res.append(("API-Football key", True, f"requests today: {req.get('current', '?')}/{req.get('limit_day', '?')}"))
            for key in ("UNL", "EL", "AFCON"):
                comp = COMP_BY_KEY[key]
                d2, e2 = src._apis_get(APISPORTS_FOOTBALL_BASE, "leagues", {"id": comp["code"], "season": SEASON})
                if d2 is None:
                    res.append((f"  {comp['name']} season {SEASON}", False, e2))
                else:
                    n = len(d2.get("response", []))
                    res.append((f"  {comp['name']} season {SEASON}", n > 0, "available" if n else "no data for this season on your plan"))

    # balldontlie
    if not BALLDONTLIE_KEY:
        res.append(("balldontlie (NBA)", False, "BALLDONTLIE_KEY is empty - NBA is skipped"))
    else:
        r = http_get(f"{BALLDONTLIE_BASE}/teams", headers={"Authorization": BALLDONTLIE_KEY},
                     params={"per_page": 1}, provider="bdl", retries=1)
        res.append(("balldontlie (NBA)", r.ok, "key works" if r.ok else r.error))

    # Odds API
    if not ODDS_API_KEY:
        res.append(("The Odds API", False, "ODDS_API_KEY is empty - predictions will use estimated odds only"))
    else:
        sports, err = src.odds_sports()
        if err:
            res.append(("The Odds API", False, err))
        else:
            keys = {s["key"] for s in sports}
            meta = read_json("meta.json", {}) or {}
            wanted = [k for c in COMP_BY_KEY.values() for k in c.get("odds", [])]
            have = [k for k in wanted if k in keys]
            res.append(("The Odds API", True, f"{len(sports)} sports active, credits left: {meta.get('odds_credits_remaining', '?')}"))
            res.append(("  covered competitions with prices now", True, f"{len(have)}/{len(wanted)} fixed keys active"))

    # ESPN tennis
    up, fin, err = src.espn_tennis("atp")
    res.append(("ESPN tennis (ATP)", not err, f"{len(up)} upcoming, {len(fin)} finished singles matches on the scoreboard" if not err else err))

    # ESPN soccer is the no-key fallback for recent results, and the primary
    # keyless feed for Saudi Pro League, Scottish Premiership and EFL Championship.
    for key in ("PL", "SAPL", "SCO", "ECH"):
        comp = COMP_BY_KEY[key]
        soccer, soccer_err = src.espn_results_for(key, days=1)
        res.append((f"ESPN soccer results ({comp['name']}, no key)", not soccer_err,
                    f"{len(soccer)} fixtures/results returned" if not soccer_err else soccer_err))
    return res


def format_checks(results) -> str:
    return "\n".join(f"{'✅' if ok else '❌'} {name}: {msg}" for name, ok, msg in results)
