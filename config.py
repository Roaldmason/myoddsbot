# ============================================================
#  config.py  -  settings, API keys (from .env) and competitions
# ============================================================
import os
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(_env(name, str(default))))
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    value = _env(name).lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def offline_enabled() -> bool:
    """Disable prediction-provider requests while retaining local data/commands.

    Read the environment at call time so `python main.py ... --offline` can enable
    the mode for one process without requiring a restart.
    """
    return _env_bool("OFFLINE_MODE", False)


# ── Telegram ──────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHANNEL_ID = _env("TELEGRAM_CHANNEL_ID")

# ── API keys ──────────────────────────────────────────────────
# football-data.org (free: 12 competitions, 10 calls/min)
FOOTBALL_DATA_KEY = _env("FOOTBALL_DATA_KEY") or _env("API_FOOTBALL_KEY")
FOOTBALL_DATA_BASE = _env("FOOTBALL_DATA_BASE") or _env("API_FOOTBALL_BASE") \
    or "https://api.football-data.org/v4"
if "rapidapi" in FOOTBALL_DATA_BASE.lower() or "api-sports" in FOOTBALL_DATA_BASE.lower():
    # The old default pointed at the wrong provider and caused the 404s.
    FOOTBALL_DATA_BASE = "https://api.football-data.org/v4"

# OpenFootball: keyless public JSON season files for a personal bot.
# The files are cached locally so offline mode can use them without HTTP.
OPENFOOTBALL_BASE = _env("OPENFOOTBALL_BASE",
                         "https://raw.githubusercontent.com/openfootball/football.json/master")
OPENFOOTBALL_CACHE_HOURS = _env_float("OPENFOOTBALL_CACHE_HOURS", 6)
OPENFOOTBALL_STALE_DAYS = _env_int("OPENFOOTBALL_STALE_DAYS", 3)
OPENFOOTBALL_LEAGUES = {
    "PL": {"file": "en.1", "timezone": "Europe/London"},
    "PD": {"file": "es.1", "timezone": "Europe/Madrid"},
    "BL1": {"file": "de.1", "timezone": "Europe/Berlin"},
    "SA": {"file": "it.1", "timezone": "Europe/Rome"},
    "FL1": {"file": "fr.1", "timezone": "Europe/Paris"},
    "DED": {"file": "nl.1", "timezone": "Europe/Amsterdam"},
    "PPL": {"file": "pt.1", "timezone": "Europe/Lisbon"},
}

# API-Football (api-sports.io): Nations League, Europa, Conference, AFCON
APISPORTS_KEY = _env("APISPORTS_KEY")
APISPORTS_FOOTBALL_BASE = "https://v3.football.api-sports.io"
APISPORTS_DAILY_LIMIT = _env_int("APISPORTS_DAILY_LIMIT", 100)

# balldontlie (NBA games + results; free = 5 requests/min)
BALLDONTLIE_KEY = _env("BALLDONTLIE_KEY")
BALLDONTLIE_BASE = "https://api.balldontlie.io/v1"

# The Odds API (bookmaker prices; free = 500 credits / month)
ODDS_API_KEY = _env("ODDS_API_KEY")
ODDS_API_BASE = "https://api.the-odds-api.com/v4"
ODDS_REGIONS = _env("ODDS_REGIONS", "uk")
ODDS_MARKETS = _env("ODDS_MARKETS", "h2h,totals,btts")
ODDS_MONTHLY_BUDGET = _env_int("ODDS_MONTHLY_BUDGET", 450)
ODDS_CACHE_HOURS = _env_float("ODDS_CACHE_HOURS", 24)
# bookmaker keys in order of preference, e.g. "bet365,williamhill".
PREFERRED_BOOKMAKERS = [b.strip().lower() for b in _env("PREFERRED_BOOKMAKERS").split(",") if b.strip()]

# ESPN public scoreboard (tennis; no key, unofficial)
ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports"

# ── Back-compat names used by older modules ───────────────────
API_FOOTBALL_KEY = FOOTBALL_DATA_KEY
API_FOOTBALL_BASE = FOOTBALL_DATA_BASE


def current_season(now: datetime | None = None) -> int:
    """European/NBA season start year (Aug-Dec 2026 -> 2026, Jan-Jul 2027 -> 2026)."""
    now = now or datetime.now(timezone.utc)
    return now.year if now.month >= 7 else now.year - 1


SEASON = _env_int("SEASON", current_season())
API_FOOTBALL_SEASON = str(SEASON)

# ── Competitions ──────────────────────────────────────────────
# src: of = OpenFootball JSON | fd = football-data.org (CL fallback) |
#      apisports = API-Football | bdl = balldontlie | oddsonly = prices only |
#      espn = ESPN tennis
# group: teams in the same group are rated together ("club" or "intl")
# expect: text that must appear in the league name returned by the API
#         (protects against a wrong league id).
COMPETITIONS = [
    # ---- football: OpenFootball public JSON (keyless, cached locally) ----
    dict(key="PL",  name="Premier League",    sport="football", src="of", code="PL", apis_code=39,  group="club", odds=["soccer_epl"]),
    dict(key="PD",  name="La Liga",           sport="football", src="of", code="PD", apis_code=140,  group="club", odds=["soccer_spain_la_liga"]),
    dict(key="BL1", name="Bundesliga",        sport="football", src="of", code="BL1", apis_code=78, group="club", odds=["soccer_germany_bundesliga"]),
    dict(key="SA",  name="Serie A",           sport="football", src="of", code="SA", apis_code=135,  group="club", odds=["soccer_italy_serie_a"]),
    dict(key="FL1", name="Ligue 1",           sport="football", src="of", code="FL1", apis_code=61, group="club", odds=["soccer_france_ligue_one"]),
    dict(key="DED", name="Eredivisie",        sport="football", src="of", code="DED", apis_code=88, group="club", odds=["soccer_netherlands_eredivisie"]),
    dict(key="PPL", name="Liga Portugal",     sport="football", src="of", code="PPL", apis_code=94, group="club", odds=["soccer_portugal_primeira_liga"]),
    # Champions League is not in the current football.json season directory;
    # retain football-data.org/ESPN as its fallback rather than dropping it.
    dict(key="CL",  name="Champions League",  sport="football", src="fd", code="CL", apis_code=2,  group="club", odds=["soccer_uefa_champs_league"]),
    # ---- football: ESPN public scoreboard (keyless; fixtures + results) ----
    dict(key="SAPL", name="Saudi Pro League",   sport="football", src="espn", code="ksa.1", apis_code=307, group="club",
         expect="saudi", expect_country="saudi arabia", odds=["soccer_saudi_arabia_pro_league"], odds_hint="saudi"),
    dict(key="SCO",  name="Scottish Premiership", sport="football", src="espn", code="sco.1", apis_code=301, group="club",
         expect="premier", expect_country="scotland", odds=["soccer_spl"], odds_hint="soccer_spl"),
    dict(key="ECH",  name="EFL Championship",    sport="football", src="espn", code="eng.2", apis_code=40, group="club",
         expect="championship", expect_country="england", odds=["soccer_efl_champ"], odds_hint="soccer_efl_champ"),
    # ---- football: API-Football (needs APISPORTS_KEY) ----
    dict(key="EL",   name="Europa League",     sport="football", src="apisports", code=3,   group="club", expect="europa",      odds=["soccer_uefa_europa_league"]),
    dict(key="UECL", name="Conference League", sport="football", src="apisports", code=848, group="club", expect="conference",  odds=["soccer_uefa_europa_conference_league"]),
    dict(key="UNL",  name="UEFA Nations League", sport="football", src="apisports", code=5, group="intl", expect="nations",     odds=[], odds_hint="nations"),
    dict(key="AFCON", name="Africa Cup of Nations", sport="football", src="apisports", code=6, group="intl", expect="africa",   odds=[], odds_hint="africa"),
    dict(key="AFCONQ", name="AFCON Qualification", sport="football", src="apisports", code=36, group="intl", expect="africa",  odds=[], odds_hint="africa"),
    # ---- basketball ----
    dict(key="NBA", name="NBA",        sport="basketball", src="bdl",      code="nba",       odds=["basketball_nba"]),
    dict(key="EUROLEAGUE", name="EuroLeague", sport="basketball", src="oddsonly", code="euroleague", odds=["basketball_euroleague"]),
    # ---- tennis (ESPN scoreboards; odds keys are tournament-specific and found dynamically) ----
    dict(key="ATP", name="ATP Tour", sport="tennis", src="espn", code="atp", odds=[], odds_hint="tennis_atp"),
    dict(key="WTA", name="WTA Tour", sport="tennis", src="espn", code="wta", odds=[], odds_hint="tennis_wta"),
]

COMP_BY_KEY = {c["key"]: c for c in COMPETITIONS}

# Legacy structure still read by old modules in legacy/
LEAGUES = {c["name"]: {"id": c["code"], "flag": c["key"]} for c in COMPETITIONS if c["src"] in ("fd", "of")}

# ── Prediction settings ───────────────────────────────────────
MIN_PICK_PROB = _env_float("MIN_PICK_PROB", 0.60)       # show picks at or above this probability
MIN_DISPLAY_ODDS = _env_float("MIN_DISPLAY_ODDS", 1.20)  # hide near-certain, tiny-odds picks
BOOK_MARGIN = 0.07                                       # used to turn probability into "estimated" odds
VALUE_EDGE = 0.04                                        # model prob minus book implied prob
FIRST_HALF_SHARE = 0.45                                  # share of goals in 1st half (league-average assumption)
DRAW_AT_MINUTES = (5, 10)
MODEL_WEIGHT = 0.60                                      # model vs bookmaker-consensus blend
PICKS_MAX_AGE_HOURS = _env_float("PICKS_MAX_AGE_HOURS", 6)
FIXTURE_DAYS_AHEAD = _env_int("FIXTURE_DAYS_AHEAD", 3)

# ── Accuracy machinery ────────────────────────────────────────
# Per-market blend weights (model vs bookmaker) are learned from settled
# predictions and stored in data/meta.json; these are the starting values.
BLEND_DEFAULTS = {"1x2": MODEL_WEIGHT, "over25": MODEL_WEIGHT, "btts": MODEL_WEIGHT}
TUNE_INTERVAL_HOURS = _env_float("TUNE_INTERVAL_HOURS", 168)   # re-tune the goals model weekly
SETTLE_MIN_AGE_HOURS = _env_float("SETTLE_MIN_AGE_HOURS", 3)    # wait this long after kickoff to settle

# ── Free results source: ESPN scoreboard (no key, unofficial) ─
# Latest 2026 results/fixtures for the competitions we cover. Used by
# `python main.py results --fetch` and as a no-key fallback.
ESPN_SOCCER_LEAGUES = {
    "PL": "eng.1", "PD": "esp.1", "BL1": "ger.1", "SA": "ita.1", "FL1": "fra.1",
    "DED": "ned.1", "PPL": "por.1", "CL": "uefa.champions", "EL": "uefa.europa",
    "UECL": "uefa.europa_conf", "UNL": "uefa.nations", "AFCON": "caf.nations",
    "SAPL": "ksa.1", "SCO": "sco.1", "ECH": "eng.2",
}
ESPN_RESULTS_DAYS = _env_int("ESPN_RESULTS_DAYS", 4)
# ESPN is keyless for Saudi Pro League, Scottish Premiership and EFL Championship.
# Month-sized scoreboard queries backfill the previous full season and the current
# season so the goals model trains on both (as it does for OpenFootball leagues).
ESPN_BACKFILL_MONTHS = _env_int("ESPN_BACKFILL_MONTHS", 6)
ESPN_BACKFILL_PREV_SEASON_MONTHS = _env_int("ESPN_BACKFILL_PREV_SEASON_MONTHS", 12)
ESPN_BACKFILL_MIN_RESULTS = _env_int("ESPN_BACKFILL_MIN_RESULTS", 25)

ODDS_RANGES = (3, 10, 20, 100)

DAILY_RUN_TIME = _env("DAILY_RUN_TIME", "08:00")
DATA_DIR = "data"
MODEL_DIR = "models"
LOG_FILE = "bot.log"
