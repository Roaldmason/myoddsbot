# ============================================================
#  engine.py - refresh data, fit models, build every pick
#  and save them to data/picks.json for the Telegram bot.
# ============================================================
import logging
import os
import threading
from datetime import datetime, timedelta, timezone

import pandas as pd

import openfootball as of
import sources as src
from config import (BALLDONTLIE_KEY, BLEND_DEFAULTS, COMPETITIONS, COMP_BY_KEY, ESPN_BACKFILL_MIN_RESULTS,
                    ESPN_RESULTS_DAYS, FIXTURE_DAYS_AHEAD, MODEL_WEIGHT, SEASON, TUNE_INTERVAL_HOURS, VALUE_EDGE,
                    APISPORTS_KEY, FOOTBALL_DATA_KEY, ODDS_API_KEY, OPENFOOTBALL_LEAGUES, offline_enabled)
from models import (market_implied_lambdas, BasketballModel, CornerModel, GoalModel, backtest_football, basketball_selections, elo_from_points,
                    elo_update, elo_win_prob, est_odds, football_probabilities, football_selections, norm_team,
                    same_player, same_team, tennis_selections, tune_goal_model)
from store import now_utc, path, read_json, write_json

logger = logging.getLogger(__name__)
_refresh_lock = threading.Lock()
NAME2KEY = {c["name"]: c["key"] for c in COMPETITIONS}
CORNER_LINES = (8.5, 9.5, 10.5)
MIN_CORNER_MATCHES = 200
OFFLINE_PICKS_FILE = "offline_picks.json"


def _say(progress, msg):
    logger.info(msg)
    if progress:
        try:
            progress(msg)
        except Exception:  # a failing progress callback must never stop a refresh
            pass


def _note_once(notes, seen, key, text):
    """Provider-wide problems (e.g. a plan restriction) are reported once, not once per competition."""
    if key not in seen:
        seen.add(key)
        notes.append(text)


def _meta():
    data = read_json("meta.json", {}) or {}
    return data if isinstance(data, dict) else {}


def _stale(meta, key, hours):
    ts = meta.get(key)
    return ts is None or (now_utc().timestamp() - ts) > hours * 3600


# ══════════════════════════════════════════════════════════════
#  Football history
# ══════════════════════════════════════════════════════════════
def load_football_history() -> pd.DataFrame:
    p = path("football_history.csv")
    if os.path.exists(p):
        df = pd.read_csv(p)
    else:
        seed = path("all_results.csv")      # the file the first version of the bot saved
        df = pd.read_csv(seed) if os.path.exists(seed) else pd.DataFrame(columns=src.RESULT_COLS)
        if not df.empty:
            df["league_key"] = df["league"].map(NAME2KEY).fillna("X")
            df["fixture_id"] = df["fixture_id"].astype(str)
    return df.reindex(columns=src.RESULT_COLS)


def _merge_history(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    if new.empty:
        return old
    df = pd.concat([old, new], ignore_index=True)
    df["_k"] = df["date"].astype(str) + "|" + df["home_team"].map(norm_team) + "|" + df["away_team"].map(norm_team)
    df = df.drop_duplicates("_k", keep="last").drop(columns="_k").sort_values("date")
    return df.reset_index(drop=True)


def _espn_result_fallback(comp, hist, meta, notes, seen_err, progress):
    """Fill recent finished matches from ESPN when the keyed feed cannot provide them."""
    key = comp["key"]
    if key not in src.ESPN_SOCCER_LEAGUES:
        return hist
    _note_once(notes, seen_err, ("espnfallback", key),
               f"{comp['name']}: using ESPN scoreboard for recent results")
    cache_key = f"espn:{key}"
    if not _stale(meta, cache_key, 6):
        return hist
    _say(progress, f"ESPN results {comp['name']} ...")
    df, err = src.espn_results_for(key, days=ESPN_RESULTS_DAYS)
    meta[cache_key] = now_utc().timestamp()
    if err:
        _note_once(notes, seen_err, ("espn", key), f"{comp['name']} ESPN results: {err}")
    # ESPN also returns upcoming fixtures; only completed scores belong in history.
    df = df.dropna(subset=["home_goals", "away_goals"]).reindex(columns=src.RESULT_COLS)
    return _merge_history(hist, df)


def update_football_results(notes, progress, offline=False):
    hist = load_football_history()
    meta = _meta()
    seen_err, blocked = set(), set()
    for comp in COMPETITIONS:
        if comp["sport"] != "football":
            continue
        # Offline prediction generation uses only local OpenFootball files.
        # Other providers and ESPN fallbacks are deliberately not called.
        if offline and comp["src"] != "of":
            continue
        if comp["src"] == "espn":
            # Keyless ESPN leagues (Saudi Pro League, Scottish Premiership,
            # EFL Championship): backfill both the previous full season and the
            # current season so the goals model rates teams on the same two
            # seasons of statistics used for every other league. Recent scores
            # are then refreshed through the shared ESPN fallback below.
            for season in (SEASON - 1, SEASON):
                mkey = f"espnbackfill:{comp['key']}:{season}"
                season_start = f"{season}-07-01"
                season_end = min(now_utc().date().isoformat(), f"{season + 1}-06-30")
                have = (int(((hist["league_key"] == comp["key"]) &
                             (hist["date"].astype(str) >= season_start) &
                             (hist["date"].astype(str) <= season_end)).sum())
                        if not hist.empty else 0)
                if have < ESPN_BACKFILL_MIN_RESULTS or _stale(meta, mkey, 24 * 30):
                    _say(progress, f"ESPN season results {comp['name']} {season} ...")
                    df, err = src.espn_season_results(comp, season, full_season=(season < SEASON))
                    if err:
                        _note_once(notes, seen_err, ("espnseason", comp["key"], season),
                                   f"{comp['name']} {season} ESPN season results: {err}")
                    else:
                        hist = _merge_history(hist, df)
                        meta[mkey] = now_utc().timestamp()
            hist = _espn_result_fallback(comp, hist, meta, notes, seen_err, progress)
            continue
        # OpenFootball is keyless; fd and API-Football still require their keys.
        has_key = (comp["src"] == "of" or
                   (comp["src"] == "fd" and FOOTBALL_DATA_KEY) or
                   (comp["src"] == "apisports" and APISPORTS_KEY))
        needs_espn = not has_key and not offline
        if has_key:
            # Previous + current season statistics for every league: the goals
            # model trains on both, with recent matches weighted more heavily.
            for season in (SEASON - 1, SEASON):
                # Include the provider in the key: an old football-data.org
                # timestamp must not suppress the first OpenFootball import.
                mkey = f"res:{comp['src']}:{comp['key']}:{season}"
                fresh = not offline and not _stale(meta, mkey, 9999 if season < SEASON else 12)
                # Current OpenFootball data is checked on every online refresh
                # (its own cache TTL controls HTTP); prior seasons use meta cache.
                # Offline mode must inspect every local season file, regardless
                # of provider timestamps written by an earlier online run.
                if fresh and (comp["src"] != "of" or season < SEASON):
                    continue
                if (comp["src"], season) in blocked:
                    needs_espn = not offline and season == SEASON
                    continue
                _say(progress, f"Results {comp['name']} {season} ...")
                if comp["src"] == "of":
                    df, err = src.of_results(comp, season, offline=offline)
                    info = getattr(df, "attrs", {}).get("openfootball", {})
                    for warning in getattr(df, "attrs", {}).get("warnings", []):
                        _note_once(notes, seen_err, ("ofwarning", comp["key"], season), warning)
                    if not offline and season == SEASON and src.of_is_stale(comp, season, info):
                        needs_espn = True
                        _note_once(notes, seen_err, ("ofstale", comp["key"]),
                                   src.of_freshness_note(comp, season, info))
                elif comp["src"] == "fd":
                    df, err = src.fd_results(comp, season)
                else:
                    df, err = src.apis_results(comp, season)
                if err:
                    # A missing prior season must not override a good current
                    # season OpenFootball import with ESPN data.
                    needs_espn = not offline and season == SEASON
                    if offline:
                        _note_once(notes, seen_err, ("ofoffline", comp["key"], season),
                                   f"{comp['name']} {season} OpenFootball cache unavailable: {err}")
                    elif comp["src"] == "apisports" and ("plan" in err.lower() or "access" in err.lower()):
                        blocked.add((comp["src"], season))
                        _note_once(notes, seen_err, ("plan", season),
                                   f"API-Football season {season}: {err} (affects Europa/Conference/Nations League/AFCON results)")
                    else:
                        notes.append(f"{comp['name']} {season} results: {err}")
                    if "budget" in err:
                        break
                    continue
                hist = _merge_history(hist, df)
                if not offline:
                    meta[mkey] = now_utc().timestamp()
                if not offline and season == SEASON and df.empty:
                    needs_espn = True
        if needs_espn and not offline:
            hist = _espn_result_fallback(comp, hist, meta, notes, seen_err, progress)
    # Offline generation may enrich the in-memory training set from local
    # OpenFootball files, but it must not rewrite history or provider metadata.
    if not offline:
        hist.to_csv(path("football_history.csv"), index=False)
        write_json("meta.json", meta)
    return hist


def collect_corners(max_calls: int = 40, progress=None) -> str:
    """Slowly build a corner-stats table from API-Football (1 request per match)."""
    if not APISPORTS_KEY:
        return "APISPORTS_KEY not set - corners need API-Football"
    fin_p, cor_p = path("apis_finished.csv"), path("corner_stats.csv")
    meta = _meta()
    fin = pd.read_csv(fin_p) if os.path.exists(fin_p) else pd.DataFrame(columns=src.RESULT_COLS)
    if _stale(meta, "apis_finished_ts", 24):
        for comp in COMPETITIONS:
            code = comp.get("apis_code")
            if not code:
                continue
            c2 = dict(comp, code=code, expect=None)
            df, err = src.apis_results(c2, SEASON)
            if not err:
                fin = _merge_history(fin, df)
        fin.to_csv(fin_p, index=False)
        meta["apis_finished_ts"] = now_utc().timestamp()
        write_json("meta.json", meta)
    cor = pd.read_csv(cor_p) if os.path.exists(cor_p) else pd.DataFrame(
        columns=["fixture_id", "date", "home_team", "away_team", "home_corners", "away_corners", "league_key"])
    todo = fin[~fin["fixture_id"].isin(cor["fixture_id"])].sort_values("date", ascending=False)
    rows, calls = [], 0
    for r in todo.itertuples():
        if calls >= max_calls or src.apis_budget.remaining() <= 25:
            break
        vals, err = src.apis_corners(r.fixture_id)
        calls += 1
        if vals is None:
            if "budget" in err:
                break
            vals = [None, None]
        rows.append({"fixture_id": r.fixture_id, "date": r.date, "home_team": r.home_team, "away_team": r.away_team,
                     "home_corners": vals[0], "away_corners": vals[1], "league_key": r.league_key})
    if rows:
        cor = pd.concat([cor, pd.DataFrame(rows)], ignore_index=True)
        cor.to_csv(cor_p, index=False)
    have = int(cor[["home_corners", "away_corners"]].notna().all(axis=1).sum())
    return f"corner table: {have} matches with data (+{len(rows)} requested now). Needs {MIN_CORNER_MATCHES} to switch on."


def _canon(df: pd.DataFrame, cols=("home_team", "away_team")) -> pd.DataFrame:
    d = df.copy()
    for c in cols:
        d[c] = d[c].map(norm_team)
    return d


def _resolve(model, name: str):
    """Find a team in the fitted model even if the provider spells it differently."""
    c = norm_team(name)
    if c in model.teams:
        return c
    for t in model.teams:
        if same_team(t, c):
            return t
    return None


# ══════════════════════════════════════════════════════════════
#  Prices
# ══════════════════════════════════════════════════════════════
def _price_for(code, ev, cons):
    """(price, bookmaker title) for a selection code, or (None, None)."""
    if not code or not ev or not cons:
        return None, None
    best = cons["best"]
    if code in ("H", "A", "D"):
        name = {"H": ev["home"], "A": ev["away"], "D": "Draw"}[code]
        hit = best.get(("h2h", name))
        if hit is None and code in ("H", "A"):
            hit = next((value for (kind, outcome), value in best.items()
                        if kind == "h2h" and same_team(outcome, name)), None)
    elif code.startswith(("O", "U")):
        hit = best.get(("tot", code[1:], "Over" if code[0] == "O" else "Under"))
    elif code.startswith("BTTS"):
        hit = best.get(("btts", "Yes" if code.endswith("Y") else "No"))
    else:
        hit = None
    return (hit[0], hit[1]) if hit else (None, None)


def _market_prob_for(code, ev, cons):
    """De-vigged bookmaker-consensus probability for a selection code, or None."""
    if not code or not ev or not cons:
        return None
    if code in ("H", "A", "D"):
        name = {"H": ev["home"], "A": ev["away"], "D": "Draw"}[code]
        if code == "D":
            return cons["h2h"].get("Draw")
        return next((p for outcome, p in cons["h2h"].items() if same_team(outcome, name)), None)
    if code.startswith(("O", "U")):
        t = cons["totals"].get(code[1:])
        if t:
            return t["Over"] if code[0] == "O" else t["Under"]
        return None
    if code.startswith("BTTS"):
        b = cons.get("btts") or {}
        if b.get("Yes") is not None and b.get("No") is not None:
            return b["Yes"] if code.endswith("Y") else b["No"]
    return None


def _records(sels, ev, cons, model_probs=None):
    """Price every selection. model_probs keeps the pre-blend model probability so the
    settlement log can later learn how much weight the bookmaker should get."""
    out = []
    model_probs = model_probs or {}
    for market, label, prob, code in sels:
        price, book = _price_for(code, ev, cons)
        mkt = _market_prob_for(code, ev, cons)
        mp = model_probs.get((market, label)) if model_probs else None
        rec = {"market": market, "label": label, "prob": round(prob, 4),
               "model_prob": round(float(mp), 4) if mp is not None else None, "code": code}
        if mkt is not None:
            rec["market_prob"] = round(float(mkt), 4)
        if price:
            edge = prob - 1 / price
            rec.update(odds=round(price, 2), odds_src="live", book=book, edge=round(edge, 4),
                       value=bool(edge >= VALUE_EDGE and prob >= 0.5))
        else:
            rec.update(odds=est_odds(prob), odds_src="est", book=None, edge=None, value=False)
        out.append(rec)
    return out


def _weights() -> dict:
    """Blend weights learned from settled predictions (fallback: config defaults)."""
    w = _meta().get("blend_weights") or {}
    return {k: float(w.get(k, BLEND_DEFAULTS[k])) for k in BLEND_DEFAULTS}


def _blend(model_p, market_p, weight=None):
    w = MODEL_WEIGHT if weight is None else weight
    return w * model_p + (1 - w) * market_p


def _within(kickoff, days):
    t = pd.to_datetime(kickoff, utc=True, errors="coerce")
    if pd.isna(t):
        return False
    now = pd.Timestamp(now_utc())
    return now - pd.Timedelta(minutes=5) <= t <= now + pd.Timedelta(days=days)


# ══════════════════════════════════════════════════════════════
#  Football predictions
# ══════════════════════════════════════════════════════════════
def _stored_goal_params() -> dict | None:
    """Saved hyper-parameters, or None if missing / older than TUNE_INTERVAL_HOURS."""
    p = _meta().get("goal_model_params") or {}
    if "half_life" not in p or "alpha" not in p:
        return None
    ts = p.get("tuned_at")
    if ts:
        try:
            age = now_utc().timestamp() - pd.Timestamp(ts).timestamp()
            if age > TUNE_INTERVAL_HOURS * 3600:
                return None
        except (TypeError, ValueError):
            pass
    return {"half_life": float(p["half_life"]), "alpha": float(p["alpha"])}


def run_tune(progress=None) -> dict:
    """Rolling-origin hyper-parameter search for the goals model; saved to meta.json."""
    hist = load_football_history()
    club = hist[hist["league_key"].isin(
        [k for k, c in COMP_BY_KEY.items() if c.get("group", "club") == "club"])]
    if len(club) < 300:
        return {}
    _say(progress, f"Tuning goals model on {len(club)} matches ...")
    res = tune_goal_model(_canon(club))
    if res:
        res["tuned_at"] = now_utc().isoformat()
        meta = _meta()
        meta["goal_model_params"] = res
        write_json("meta.json", meta)
    return res


def _fit_goal_models(hist, notes, progress=None, allow_tune=True):
    models = {}
    groups = {c["key"]: c.get("group", "club") for c in COMPETITIONS}
    hist = hist.copy()
    hist["group"] = hist["league_key"].map(groups).fillna("club")
    params = _stored_goal_params()
    if params is None and allow_tune:
        club = hist[hist["group"] == "club"]
        if len(club) >= 300:
            _say(progress, "Tuning goals model (first run) ...")
            try:
                tuned = run_tune(progress)
                params = {"half_life": tuned["half_life"], "alpha": tuned["alpha"]} if tuned else None
            except Exception as e:      # tuning must never stop a refresh
                logger.exception("goals model tuning failed")
                notes.append(f"Model tuning failed: {type(e).__name__}")
    kw = {} if params is None else {"half_life_days": params["half_life"], "alpha": params["alpha"]}
    for g, sub in hist.groupby("group"):
        m = GoalModel(**kw).fit(_canon(sub))
        if m.fitted:
            models[g] = m
        else:
            notes.append(f"{g} goals model: not enough results ({len(sub)})")
    return models


def _fit_corner_model():
    p = path("corner_stats.csv")
    if not os.path.exists(p):
        return None, 0
    df = pd.read_csv(p).dropna(subset=["home_corners", "away_corners"])
    if len(df) < MIN_CORNER_MATCHES:
        return None, len(df)
    m = CornerModel().fit(_canon(df))
    return (m if m.fitted else None), len(df)


def _market_only_football(comp, events, notes_seen, matches):
    """No usable results data: derive goal rates from bookmaker consensus and price every market from them."""
    for ev in events:
        if not ev["home"] or not ev["away"] or not _within(ev["commence"], FIXTURE_DAYS_AHEAD):
            continue
        cons = src.consensus(ev)
        mk = {"H": None, "D": None, "A": None}
        for name, p in cons["h2h"].items():
            if name == "Draw":
                mk["D"] = p
            elif same_team(name, ev["home"]):
                mk["H"] = p
            elif same_team(name, ev["away"]):
                mk["A"] = p
        if any(v is None for v in mk.values()):
            continue
        t25 = cons["totals"].get("2.5")
        btts_yes = (cons.get("btts") or {}).get("Yes")
        lh, la = market_implied_lambdas(mk["H"], mk["D"], mk["A"], t25["Over"] if t25 else None, btts_yes)
        pr = football_probabilities(lh, la)
        # Where the market is quoted directly, keep its de-vigged probability rather
        # than losing it through an approximate Poisson fit.
        if t25:
            pr["over"][2.5] = t25["Over"]
        if btts_yes is not None:
            pr["btts"] = btts_yes
        sels = football_selections(ev["home"], ev["away"], pr)
        matches.append({
            "id": f"{comp['key']}:{ev['id']}", "sport": "football", "league_key": comp["key"], "league": comp["name"],
            "home": ev["home"], "away": ev["away"], "kickoff": str(ev["commence"]), "source": "market",
            "info": {"xg_home": round(lh, 2), "xg_away": round(la, 2)}, "selections": _records(sels, ev, cons)})


def _fallback_football(comp, sports_active, notes, seen, matches):
    """Bookmaker prices still give a full set of markets when free results data is unavailable."""
    if not ODDS_API_KEY:
        _note_once(notes, seen, ("noodds", comp["key"]),
                   f"{comp['name']}: no free data and no ODDS_API_KEY - skipped")
        return
    keys = src.odds_key_for(comp, sports_active)
    if not keys:
        _note_once(notes, seen, ("nokey", comp["key"]),
                   f"{comp['name']}: Odds API fallback has no active bookmaker feed right now (competition may be off-season)")
        return
    _note_once(notes, seen, ("oddsfallback", comp["key"]),
               f"{comp['name']}: using Odds API market-only fallback")
    for k in keys:
        ev, oerr = src.odds_events(k)
        if oerr and oerr != "cached":
            notes.append(f"Odds {k}: {oerr}")
        _market_only_football(comp, ev, seen, matches)


def predict_football(progress, notes, sports_active, offline=False):
    days = FIXTURE_DAYS_AHEAD
    seen_err = set()
    if offline and not _has_offline_openfootball_data():
        notes.append("Offline football: no usable local OpenFootball results; no predictions generated.")
        return []
    hist = update_football_results(notes, progress, offline=offline)
    # Offline fitting must not invoke run_tune: that helper reads/writes the
    # online history and meta.json. A saved tuning parameter is still reused.
    goal_models = _fit_goal_models(hist, notes, progress, allow_tune=not offline)
    w = _weights()
    corner_model, n_corner = _fit_corner_model()
    if corner_model is None:
        notes.append(f"Corners: not enough corner data yet ({n_corner}/{MIN_CORNER_MATCHES} matches) - corner picks are off")

    matches = []
    for comp in COMPETITIONS:
        if comp["sport"] != "football":
            continue
        if offline and comp["src"] != "of":
            continue
        fx, err = None, None
        usable = (comp["src"] in ("of", "espn") or
                  (comp["src"] == "fd" and FOOTBALL_DATA_KEY) or
                  (comp["src"] == "apisports" and APISPORTS_KEY))
        if usable:
            _say(progress, f"Fixtures {comp['name']} ...")
            if comp["src"] == "of":
                fx, err = src.of_fixtures(comp, days, offline=offline)
            elif comp["src"] == "fd":
                fx, err = src.fd_fixtures(comp, days)
            elif comp["src"] == "espn":
                fx, err = src.espn_fixtures(comp, days)
            else:
                fx, err = src.apis_fixtures(comp, days, SEASON)
            for warning in getattr(fx, "attrs", {}).get("warnings", []):
                _note_once(notes, seen_err, ("fxwarning", comp["key"]), warning)
        if err or not usable:
            if offline:
                continue
            if err:
                if comp["src"] == "apisports" and ("plan" in err.lower() or "access" in err.lower()):
                    _note_once(notes, seen_err, ("fxplan", err), f"API-Football fixtures: {err}")
                else:
                    notes.append(f"{comp['name']} fixtures: {err}")
            if comp["src"] in ("fd", "apisports", "of", "espn"):
                _fallback_football(comp, sports_active, notes, seen_err, matches)
            continue
        fx = fx[fx["kickoff"].map(lambda k: _within(k, days))]
        if fx.empty:
            if offline:
                _note_once(notes, seen_err, ("ofofflinefx", comp["key"]),
                           f"{comp['name']}: no upcoming fixtures in the local OpenFootball cache")
                continue
            if comp["src"] in ("of", "espn"):
                _note_once(notes, seen_err, ("ofemptyfx", comp["key"]),
                           f"{comp['name']}: no upcoming timed fixtures; trying Odds API fallback")
                _fallback_football(comp, sports_active, notes, seen_err, matches)
            continue
        model = goal_models.get(comp.get("group", "club"))
        if model is None and comp["src"] in ("apisports", "of", "espn"):
            if offline:
                notes.append(f"{comp['name']}: not enough local OpenFootball history for the goals model")
                continue
            _fallback_football(comp, sports_active, notes, seen_err, matches)
            continue
        events = []
        if not offline:
            keys = src.odds_key_for(comp, sports_active) if ODDS_API_KEY else []
            for k in keys:
                ev, oerr = src.odds_events(k)
                if oerr and oerr != "cached":
                    notes.append(f"Odds {k}: {oerr}")
                events += ev
        for r in fx.itertuples():
            if model is None:
                continue
            h, a = _resolve(model, r.home_team), _resolve(model, r.away_team)
            if h is None or a is None:
                notes.append(f"Skipped {r.home_team} v {r.away_team}: no history for "
                             f"{r.home_team if h is None else r.away_team}")
                continue
            lh, la = model.lambdas(h, a, comp["key"])
            pr_model = football_probabilities(lh, la)
            pr = {**pr_model, "over": dict(pr_model["over"])}
            ev = None if offline else src.match_odds_event(events, r.home_team, r.away_team, same_team)
            cons = src.consensus(ev) if ev else None
            source = "model"
            if cons:
                if cons["h2h"]:
                    mk = {"H": None, "D": None, "A": None}
                    for name, p in cons["h2h"].items():
                        if name == "Draw":
                            mk["D"] = p
                        elif same_team(name, r.home_team):
                            mk["H"] = p
                        elif same_team(name, r.away_team):
                            mk["A"] = p
                    if all(v is not None for v in mk.values()):
                        bl = {"H": _blend(pr_model["home"], mk["H"], w["1x2"]),
                              "D": _blend(pr_model["draw"], mk["D"], w["1x2"]),
                              "A": _blend(pr_model["away"], mk["A"], w["1x2"])}
                        s = sum(bl.values())
                        pr["home"], pr["draw"], pr["away"] = bl["H"] / s, bl["D"] / s, bl["A"] / s
                        source = "model+market"
                # Totals and BTTS are independent markets: use them even when the
                # bookmaker does not quote a complete 1X2 market.
                tl = cons["totals"].get("2.5")
                if tl:
                    pr["over"][2.5] = _blend(pr_model["over"][2.5], tl["Over"], w["over25"])
                    source = "model+market"
                if cons.get("btts") and cons["btts"].get("Yes") is not None:
                    pr["btts"] = _blend(pr_model["btts"], cons["btts"]["Yes"], w["btts"])
                    source = "model+market"
            corner_probs = None
            if corner_model:
                ch, ca = _resolve(corner_model, r.home_team), _resolve(corner_model, r.away_team)
                if ch and ca:
                    corner_probs = {ln: corner_model.over_prob(ch, ca, comp["key"], ln) for ln in CORNER_LINES}
            sels_model = football_selections(r.home_team, r.away_team, pr_model, corner_probs)
            sels = football_selections(r.home_team, r.away_team, pr, corner_probs)
            model_probs = {(m, l): p for m, l, p, _ in sels_model}
            matches.append({
                "id": f"{comp['key']}:{r.fixture_id}", "sport": "football", "league_key": comp["key"], "league": comp["name"],
                "home": r.home_team, "away": r.away_team, "kickoff": str(r.kickoff), "source": source,
                "info": {"xg_home": round(lh, 2), "xg_away": round(la, 2),
                         "statistics_source": "openfootball_local" if offline else
                         ("openfootball" if comp["src"] == "of" else comp["src"])},
                "selections": _records(sels, ev, cons, model_probs)})
    return matches


# ══════════════════════════════════════════════════════════════
#  Basketball
# ══════════════════════════════════════════════════════════════
def _update_nba(notes, progress, full):
    p = path("nba_games.csv")
    hist = pd.read_csv(p) if os.path.exists(p) else pd.DataFrame()
    today = now_utc().date()
    if hist.empty:
        start = datetime(SEASON - 1, 10, 1).date()
    else:
        done = hist[hist["final"] == True]  # noqa: E712
        start = (pd.to_datetime(done["date"]).max().date() - timedelta(days=1)) if not done.empty else datetime(SEASON - 1, 10, 1).date()
    _say(progress, f"NBA results from {start} ...")
    df, err, reached = src.bdl_games(str(start), str(today), max_pages=60 if full else 8)
    if err:
        notes.append(f"NBA results: {err}")
    if not df.empty:
        hist = pd.concat([hist, df], ignore_index=True).drop_duplicates("game_id", keep="last")
        hist.to_csv(p, index=False)
    if not reached and not err:
        notes.append("NBA history is still loading (free API = 5 requests/min); it will finish over the next refreshes")
    return hist


def predict_nba(progress, notes, sports_active):
    comp = COMP_BY_KEY["NBA"]
    if not BALLDONTLIE_KEY:
        notes.append("NBA: BALLDONTLIE_KEY not set")
        return []
    hist = _update_nba(notes, progress, full=False)
    done = hist[hist["final"] == True] if not hist.empty else hist  # noqa: E712
    model = BasketballModel().fit(done) if len(done) else BasketballModel()
    if not model.fitted:
        notes.append(f"NBA: not enough finished games yet ({len(done)})")
        return []
    today = now_utc().date()
    fx, err, _ = src.bdl_games(str(today), str(today + timedelta(days=FIXTURE_DAYS_AHEAD)), max_pages=2)
    if err:
        notes.append(f"NBA fixtures: {err}")
        return []
    fx = fx[fx["final"] == False]  # noqa: E712
    events = []
    for k in (src.odds_key_for(comp, sports_active) if ODDS_API_KEY else []):
        ev, oerr = src.odds_events(k)
        if oerr and oerr != "cached":
            notes.append(f"Odds {k}: {oerr}")
        events += ev
    out = []
    for r in fx.itertuples():
        if not _within(r.kickoff, FIXTURE_DAYS_AHEAD):
            continue
        pred = model.predict(r.home_team, r.away_team)
        if not pred:
            continue
        ev = src.match_odds_event(events, r.home_team, r.away_team, same_team)
        cons = src.consensus(ev) if ev else None
        line, source = None, "model"
        if cons and cons["h2h"]:
            line = src.main_total_line(cons)
            ph = next((p for n, p in cons["h2h"].items() if same_team(n, r.home_team)), None)
            if ph is not None:
                # nudge the expected margin so the model's win probability moves toward the market
                from scipy.stats import norm
                target = _blend(float(norm.cdf(pred["margin"] / pred["sd_margin"])), ph)
                pred["margin"] = float(norm.ppf(min(0.995, max(0.005, target))) * pred["sd_margin"])
                source = "model+market"
            if line:
                pred["total"] = _blend(pred["total"], float(line))     # market total line is its median forecast
        sels = basketball_selections(r.home_team, r.away_team, pred, line)
        out.append({"id": f"NBA:{r.game_id}", "sport": "basketball", "league_key": "NBA", "league": "NBA",
                    "home": r.home_team, "away": r.away_team, "kickoff": str(r.kickoff), "source": source,
                    "info": {"margin": round(pred["margin"], 1), "total": round(pred["total"], 1)},
                    "selections": _records(sels, ev, cons)})
    return out


def predict_euroleague(progress, notes, sports_active):
    """No free EuroLeague results feed was verified, so these picks come from bookmaker consensus only."""
    comp = COMP_BY_KEY["EUROLEAGUE"]
    if not ODDS_API_KEY:
        notes.append("EuroLeague: needs ODDS_API_KEY (prices are the only data source)")
        return []
    out = []
    for k in src.odds_key_for(comp, sports_active):
        events, err = src.odds_events(k)
        if err and err != "cached":
            notes.append(f"Odds {k}: {err}")
        for ev in events:
            if not _within(ev["commence"], FIXTURE_DAYS_AHEAD):
                continue
            cons = src.consensus(ev)
            sels = []
            for name, p in cons["h2h"].items():
                if same_team(name, ev["home"]):
                    sels.append(("Moneyline", f"{ev['home']} Win", p, "H"))
                elif same_team(name, ev["away"]):
                    sels.append(("Moneyline", f"{ev['away']} Win", p, "A"))
            line = src.main_total_line(cons)
            if line:
                t = cons["totals"][str(line)]
                sels += [("Total Points", f"Over {line}", t["Over"], f"O{line}"), ("Total Points", f"Under {line}", t["Under"], f"U{line}")]
            if sels:
                out.append({"id": f"EUROLEAGUE:{ev['id']}", "sport": "basketball", "league_key": "EUROLEAGUE", "league": "EuroLeague",
                            "home": ev["home"], "away": ev["away"], "kickoff": ev["commence"], "source": "market",
                            "info": {"total": line}, "selections": _records(sels, ev, cons)})
    return out


# ══════════════════════════════════════════════════════════════
#  Tennis
# ══════════════════════════════════════════════════════════════
def _best_of(tour, tournament):
    t = tournament.lower()
    slam = any(x in t for x in ("australian open", "roland garros", "french open", "wimbledon", "us open"))
    return 5 if (tour == "atp" and slam) else 3


def predict_tennis(progress, notes, sports_active):
    store = read_json("tennis_elo.json", {"players": {}, "seen": []}) or {"players": {}, "seen": []}
    players, seen = store["players"], set(store["seen"])
    results = store.get("results", [])
    out = []
    for comp in (COMP_BY_KEY["ATP"], COMP_BY_KEY["WTA"]):
        tour = comp["code"]
        _say(progress, f"Tennis {tour.upper()} ...")
        pts, rerr = src.espn_rankings(tour)
        if rerr:
            notes.append(f"{tour.upper()} rankings: {rerr}")
        for name, p in pts.items():
            players.setdefault(name, {"elo": elo_from_points(p), "n": 0, "prior": True})
        upcoming, finished, err = src.espn_tennis(tour)
        if err:
            notes.append(f"{tour.upper()} scoreboard: {err}")
            continue
        for m in finished:                       # learn from completed matches once
            if m["match_id"] in seen:
                continue
            a, b = players.get(m["a"]), players.get(m["b"])
            if a and b:
                a["elo"], b["elo"] = elo_update(a["elo"], a["n"], b["elo"], b["n"], m["winner"] == m["a"])
                a["n"] += 1; b["n"] += 1
            results.append({"match_id": m["match_id"], "a": m["a"], "b": m["b"],
                            "winner": m.get("winner"), "date": (m.get("kickoff") or "")[:10]})
            seen.add(m["match_id"])
        events = []
        if upcoming and ODDS_API_KEY:
            for k in src.odds_key_for(comp, sports_active):
                ev, oerr = src.odds_events(k)
                if oerr and oerr != "cached":
                    notes.append(f"Odds {k}: {oerr}")
                events += ev
        for m in upcoming:
            if not _within(m["kickoff"], FIXTURE_DAYS_AHEAD):
                continue
            a, b = players.get(m["a"]), players.get(m["b"])
            if not a or not b:
                notes.append(f"Skipped {m['a']} v {m['b']}: player not in rankings")
                continue
            p = elo_win_prob(a["elo"], b["elo"])
            ev = next((e for e in events if e["home"] and e["away"] and (
                (same_player(e["home"], m["a"]) and same_player(e["away"], m["b"])) or
                (same_player(e["home"], m["b"]) and same_player(e["away"], m["a"])))), None)
            cons, source = (src.consensus(ev) if ev else None), "model"
            if cons and cons["h2h"]:
                pa = next((q for n, q in cons["h2h"].items() if same_player(n, m["a"])), None)
                if pa is not None:
                    p, source = _blend(p, pa), "model+market"
            sels = tennis_selections(m["a"], m["b"], p, _best_of(tour, m["tournament"]))
            if ev and not same_player(ev["home"], m["a"]):
                ev = dict(ev, home=ev["away"], away=ev["home"])      # make "H" mean player A for pricing
            out.append({"id": f"{comp['key']}:{m['match_id']}", "sport": "tennis", "league_key": comp["key"],
                        "league": m["tournament"] or comp["name"], "home": m["a"], "away": m["b"],
                        "kickoff": m["kickoff"], "source": source,
                        "info": {"elo_a": round(a["elo"]), "elo_b": round(b["elo"]), "best_of": _best_of(tour, m["tournament"])},
                        "selections": _records(sels, ev, cons)})
    store["players"], store["seen"] = players, list(seen)[-6000:]
    store["results"] = results[-2000:]
    write_json("tennis_elo.json", store)
    return out


# ══════════════════════════════════════════════════════════════
#  Public API
# ══════════════════════════════════════════════════════════════
def _has_offline_openfootball_data() -> bool:
    """Whether local OpenFootball contains a usable finished result.

    A fixtures-only file is not enough to train the goal model. Existing local
    history may supplement the model, but it must not make a fixtures-only
    OpenFootball cache look like a complete statistical data set.
    """
    for key in OPENFOOTBALL_LEAGUES:
        comp = COMP_BY_KEY[key]
        for season in (SEASON - 1, SEASON):
            if not of.has_cached_matches(comp, season):
                continue
            rows, _ = of.results(comp, season, offline=True)
            if rows:
                return True
    return False


def _offline_refresh(progress=None) -> dict:
    """Refit football predictions from local OpenFootball data, without HTTP.

    A separate offline_picks.json keeps the online cache intact. If no usable
    local OpenFootball results exist, no new football is generated. Cached
    picks may remain visible only as explicitly labelled stale fallback; they
    are never presented as new model output.
    """
    cached = load_picks()
    if not isinstance(cached, dict):
        cached = {"generated_at": now_utc().isoformat(), "notes": [], "matches": []}
    cached_matches = cached.get("matches", [])
    if not isinstance(cached_matches, list):
        cached_matches = []
    notes = ["Offline mode: provider requests are disabled; using local files only."]
    if not _has_offline_openfootball_data():
        notes.append("No usable local OpenFootball results are available; no new football predictions were generated.")
        cached_football = [m for m in cached_matches
                           if isinstance(m, dict) and m.get("sport") == "football"]
        if cached_matches:
            notes.append("Cached picks are shown only as a stale fallback; they were not regenerated from OpenFootball statistics.")
        else:
            notes.append("No data-backed predictions are available. Connect once to refresh to create the OpenFootball cache.")
        _say(progress, notes[0])
        return {"ok": True, "notes": notes, "matches": len(cached_matches),
                "football_matches": 0, "cached_football_matches": len(cached_football),
                "offline": True, "generated": False,
                "offline_fallback": not bool(cached.get("offline_generated"))}

    notes.append("Refitting the online football model with local OpenFootball statistics.")
    try:
        generated = predict_football(progress, notes, [], offline=True)
    except Exception as e:
        logger.exception("offline football prediction failed")
        notes.append(f"Offline football prediction failed: {type(e).__name__}: {e}")
        generated = []
    if not generated:
        notes.append("No new offline football predictions could be generated; the existing cache was left unchanged. Any displayed picks are stale fallback, not new model output.")
        cached_football = [m for m in cached_matches
                           if isinstance(m, dict) and m.get("sport") == "football"]
        return {"ok": True, "notes": notes, "matches": len(cached_matches),
                "football_matches": 0, "cached_football_matches": len(cached_football),
                "offline": True, "generated": False,
                "offline_fallback": not bool(cached.get("offline_generated"))}

    # Keep cached non-football sports, but do not reuse online football picks:
    # football is regenerated from the local OpenFootball statistics above.
    if cached.get("offline_generated"):
        other_sports = [m for m in cached_matches
                        if isinstance(m, dict) and m.get("sport") != "football"]
    else:
        online = read_json("picks.json", None)
        if not isinstance(online, dict):
            online = {}
        online_matches = online.get("matches", [])
        if not isinstance(online_matches, list):
            online_matches = []
        other_sports = [m for m in online_matches
                        if isinstance(m, dict) and m.get("sport") != "football"]
    other_sports = [{**m, "offline_fallback": True} for m in other_sports]
    matches = generated + other_sports
    matches.sort(key=lambda m: str(m.get("kickoff", "")))
    data = {
        "generated_at": now_utc().isoformat(),
        "notes": list(dict.fromkeys(notes)),
        "matches": matches,
        "offline": True,
        "offline_generated": True,
        "offline_fallback": False,
        "statistics_source": "OpenFootball local cache",
    }
    write_json(OFFLINE_PICKS_FILE, data)
    _say(progress, f"Offline OpenFootball predictions: {len(generated)} football matches")
    return {"ok": True, "notes": data["notes"], "matches": len(matches),
            "football_matches": len(generated), "offline": True, "generated": True}


def refresh(progress=None) -> dict:
    """Fetch data, run every model, save picks. Safe to call from a thread; one run at a time."""
    if not _refresh_lock.acquire(blocking=False):
        return {"ok": False, "notes": ["A refresh is already running"], "matches": 0}
    try:
        if offline_enabled():
            return _offline_refresh(progress)
        notes, matches = [], []
        sports_active = []
        if ODDS_API_KEY:
            sports_active, err = src.odds_sports()
            if err:
                notes.append(f"Odds API: {err}")
        for fn in (predict_football, predict_nba, predict_euroleague, predict_tennis):
            try:
                matches += fn(progress, notes, sports_active)
            except Exception as e:      # one sport failing must not kill the others
                logger.exception("%s failed", fn.__name__)
                notes.append(f"{fn.__name__} crashed: {type(e).__name__}: {e}")
        matches.sort(key=lambda m: str(m["kickoff"]))
        notes = list(dict.fromkeys(notes))
        data = {"generated_at": now_utc().isoformat(), "notes": notes, "matches": matches}
        write_json("picks.json", data)
        # Keep offline_picks.json intact. ensure_offline_predictions compares
        # its generation time with this online cache and regenerates when the
        # online OpenFootball import has produced newer data.
        try:                                    # snapshot the picks so results can be settled later
            import settle
            settle.log_picks(data)
        except Exception:
            logger.exception("could not log picks for settlement")
        _say(progress, f"Done: {len(matches)} matches")
        return {"ok": True, "notes": notes, "matches": len(matches)}
    finally:
        _refresh_lock.release()


def load_picks() -> dict | None:
    # Offline-generated predictions are separate from the online cache. Online
    # mode always reads picks.json, so an offline refresh cannot contaminate it.
    if offline_enabled():
        offline_data = read_json(OFFLINE_PICKS_FILE, None)
        if isinstance(offline_data, dict):
            return offline_data
        online_data = read_json("picks.json", None)
        if isinstance(online_data, dict):
            # Keep the existing cached-preview behavior as an explicitly
            # labelled fallback. It is not new offline model output: a
            # successful OpenFootball refresh replaces football in the separate
            # offline_picks.json instead.
            matches = online_data.get("matches", [])
            if not isinstance(matches, list):
                matches = []
            matches = [{**m, "offline_fallback": True} for m in matches if isinstance(m, dict)]
            return {**online_data, "matches": matches, "offline_fallback": True}
    return read_json("picks.json", None)


def _json_time(value):
    if not value:
        return None
    try:
        return pd.Timestamp(value).timestamp()
    except (TypeError, ValueError):
        return None


def ensure_offline_predictions(progress=None):
    """Generate or refresh local model output when OpenFootball data exists.

    Explicit `refresh --offline` always regenerates. Automatic CLI/Telegram
    views generate when needed, or when an online refresh is newer than the
    offline model output, avoiding a model fit on every status call.
    """
    if not offline_enabled():
        return None
    status = offline_status()
    if not _has_offline_openfootball_data():
        return None
    if not status["offline_generated"]:
        return refresh(progress)
    offline_time = _json_time(status.get("offline_generated_at"))
    online_time = _json_time(status.get("online_generated_at"))
    if online_time is not None and (offline_time is None or online_time > offline_time):
        return refresh(progress)
    return None


def offline_status() -> dict:
    """Local-only status used by both CLI and Telegram; never calls a provider."""
    data = load_picks()
    matches = data.get("matches", []) if isinstance(data, dict) else []
    if not isinstance(matches, list):
        matches = []
    online_data = read_json("picks.json", None)
    online_matches = online_data.get("matches", []) if isinstance(online_data, dict) else []
    if not isinstance(online_matches, list):
        online_matches = []
    try:
        history_rows = len(load_football_history())
    except (OSError, ValueError):
        history_rows = 0
    try:
        age = picks_age_hours()
    except (TypeError, ValueError):
        age = None
    of_files = sum(
        os.path.exists(path(of.cache_name(COMP_BY_KEY[key], season)))
        for key in OPENFOOTBALL_LEAGUES for season in (SEASON - 1, SEASON)
    )
    offline_file = read_json(OFFLINE_PICKS_FILE, None) if offline_enabled() else None
    using_offline_file = isinstance(offline_file, dict)
    return {
        "enabled": offline_enabled(),
        "cached": isinstance(data, dict),
        "cached_matches": len(matches),
        "online_cached_matches": len(online_matches),
        "online_football_cached": sum(m.get("sport") == "football" for m in online_matches
                                      if isinstance(m, dict)),
        "cached_football_matches": sum(m.get("sport") == "football" for m in matches
                                       if isinstance(m, dict)),
        "cache_age_hours": age,
        "football_history_rows": history_rows,
        "openfootball_cache_files": of_files,
        "offline_flag_in_picks": bool(isinstance(data, dict) and data.get("offline")),
        "offline_generated": bool(using_offline_file and isinstance(data, dict) and data.get("offline_generated")),
        "offline_generated_at": offline_file.get("generated_at") if isinstance(offline_file, dict) else None,
        "online_generated_at": online_data.get("generated_at") if isinstance(online_data, dict) else None,
        "offline_fallback": bool(offline_enabled() and not using_offline_file and isinstance(data, dict)),
        "statistics_source": data.get("statistics_source") if using_offline_file and isinstance(data, dict) else None,
    }


def picks_age_hours() -> float | None:
    d = load_picks()
    if not isinstance(d, dict):
        return None
    try:
        t = pd.to_datetime(d.get("generated_at"), utc=True, errors="coerce")
        if pd.isna(t):
            return None
        return (pd.Timestamp(now_utc()) - t).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def upcoming_matches(sport: str | None = None, league_key: str | None = None) -> list:
    d = load_picks() or {"matches": []}
    matches = d.get("matches", []) if isinstance(d, dict) else []
    if not isinstance(matches, list):
        matches = []
    out = []
    # Offline mode deliberately shows cached picks even when their kickoff has
    # passed. The UI marks them as cached/stale; online mode keeps the normal
    # upcoming-match window.
    offline = offline_enabled()
    for m in matches:
        if not isinstance(m, dict):
            continue
        if sport and m.get("sport") != sport:
            continue
        if league_key and str(m.get("league_key", "")).upper() != league_key.upper():
            continue
        if offline or _within(m.get("kickoff"), 30):
            out.append(m)
    return out


def run_backtest() -> dict:
    hist = load_football_history()
    hist = hist[hist["league_key"].isin([k for k, c in COMP_BY_KEY.items() if c.get("group", "club") == "club"])]
    res = backtest_football(_canon(hist))
    meta = _meta()
    meta["backtest"] = res
    write_json("meta.json", meta)
    return res


def latest_results(league_key: str | None = None, days: int = 7, limit: int = 40) -> list:
    """Finished matches already stored locally (data/football_history.csv), newest first."""
    hist = load_football_history()
    if hist.empty:
        return []
    d = hist.dropna(subset=["home_goals", "away_goals"]).copy()
    d["_d"] = pd.to_datetime(d["date"], utc=True, errors="coerce")
    cutoff = pd.Timestamp(now_utc()) - pd.Timedelta(days=days)
    d = d[d["_d"] >= cutoff]
    if league_key:
        d = d[d["league_key"].str.upper() == league_key.upper()]
    d = d.sort_values("_d", ascending=False).head(limit)
    return [{"date": r.date, "league": r.league, "league_key": r.league_key, "home": r.home_team,
             "away": r.away_team, "home_goals": int(r.home_goals), "away_goals": int(r.away_goals)}
            for r in d.itertuples()]
