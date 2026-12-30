# ============================================================
#  settle.py - record every prediction, settle it against the
#  real result, report hit-rate / ROI and learn how much the
#  model should be blended with the bookmaker consensus.
#  No network here: results come from the local history files
#  that engine.refresh() already keeps up to date.
# ============================================================
import logging
import math
import os

import pandas as pd

from config import BLEND_DEFAULTS, SETTLE_MIN_AGE_HOURS
from models import norm_team, same_player, same_team
from store import now_utc, path, read_json, write_json

logger = logging.getLogger(__name__)
PICK_LOG = "picks_log.json"
SETTLED = "settled.json"

_df_cache: dict = {}


def _read_df(name: str):
    p = path(name)
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        return None
    hit = _df_cache.get(name)
    if hit is None or hit[0] != mtime:
        try:
            _df_cache[name] = (mtime, pd.read_csv(p))
        except (OSError, ValueError):
            return None
    return _df_cache[name][1]


def _f(x, fallback=None):
    try:
        v = float(x)
        if 0.0 <= v <= 1.0:
            return v
    except (TypeError, ValueError):
        pass
    return fallback


# ══════════════════════════════════════════════════════════════
#  1. Remember the predictions
# ══════════════════════════════════════════════════════════════
def log_picks(data: dict) -> int:
    """Store the latest pre-kickoff snapshot of every predicted match.
    A snapshot taken after kickoff is ignored, so we always settle the
    prediction that was actually published before the game."""
    log = read_json(PICK_LOG, {}) or {}
    now = now_utc()
    n = 0
    for m in data.get("matches", []):
        mid = m.get("id")
        if not mid:
            continue
        kick = pd.to_datetime(m.get("kickoff"), utc=True, errors="coerce")
        if pd.isna(kick) or now >= kick:
            continue
        log[mid] = {"id": mid, "saved_at": now.isoformat(), "kickoff": str(m.get("kickoff")), "sport": m.get("sport"),
                    "league_key": m.get("league_key"), "home": m.get("home"), "away": m.get("away"),
                    "source": m.get("source"), "selections": m.get("selections", [])}
        n += 1
    if n:
        write_json(PICK_LOG, log)
    return n


# ══════════════════════════════════════════════════════════════
#  2. Find the results
# ══════════════════════════════════════════════════════════════
def _find_result(rec: dict):
    sport = rec.get("sport")
    if sport == "football":
        return _football_result(rec)
    if sport == "basketball":
        return _basketball_result(rec)
    if sport == "tennis":
        return _tennis_result(rec)
    return None


def _football_result(rec: dict):
    df = _read_df("football_history.csv")
    if df is None:
        return None
    d = df.dropna(subset=["home_goals", "away_goals"])
    fid = str(rec.get("id", "")).split(":", 1)[-1]
    hit = d[d["fixture_id"] == fid]
    if hit.empty:
        cand = d[d.apply(lambda r: same_team(r["home_team"], rec.get("home")) and
                      same_team(r["away_team"], rec.get("away")), axis=1)].copy()
        kick = pd.to_datetime(rec.get("kickoff"), utc=True, errors="coerce")
        if not cand.empty and not pd.isna(kick):
            dates = pd.to_datetime(cand["date"], utc=True, errors="coerce")
            same_day = cand[dates.dt.date == kick.date()]
            if not same_day.empty:
                cand = same_day
            else:
                # Do not settle a different season's meeting of the same teams.
                delta = (dates - kick).abs()
                cand = cand[delta <= pd.Timedelta(days=2)]
        hit = cand
    if hit.empty:
        return None
    r = hit.iloc[0]
    return {"home_goals": int(r["home_goals"]), "away_goals": int(r["away_goals"]), "date": str(r["date"])}


def _basketball_result(rec: dict):
    df = _read_df("nba_games.csv")
    if df is None:
        return None
    d = df[df["final"] == True]  # noqa: E712
    gid = str(rec.get("id", "")).split(":", 1)[-1]
    hit = d[d["game_id"] == gid]
    if hit.empty:
        hit = d[d.apply(lambda r: same_team(r["home_team"], rec.get("home")) and
                       same_team(r["away_team"], rec.get("away")), axis=1)]
    if hit.empty:
        return None
    r = hit.iloc[0]
    return {"home_goals": float(r["home_pts"]), "away_goals": float(r["away_pts"]), "date": str(r["date"])}


def _tennis_result(rec: dict):
    store = read_json("tennis_elo.json", {}) or {}
    mid = str(rec.get("id", "")).split(":", 1)[-1]
    rows = store.get("results", [])

    def oriented(r):
        # ESPN does not guarantee the same player order before and after a match.
        # Keep the prediction's H/A orientation while retaining the actual winner.
        return {"winner": r.get("winner"), "a": rec.get("home"), "b": rec.get("away"),
                "home": rec.get("home"), "away": rec.get("away"), "date": r.get("date")}

    for r in rows:
        if str(r.get("match_id")) == mid:
            return oriented(r)
    for r in rows:
        if ((same_player(r.get("a"), rec.get("home")) and same_player(r.get("b"), rec.get("away"))) or
                (same_player(r.get("a"), rec.get("away")) and same_player(r.get("b"), rec.get("home")))):
            return oriented(r)
    return None


# ══════════════════════════════════════════════════════════════
#  3. Decide every selection
# ══════════════════════════════════════════════════════════════
def _result_of(s: dict, res: dict) -> str:
    """win / lose / push / void for one selection."""
    sport = s.get("_sport")
    code = s.get("code")
    if sport == "football":
        hg, ag = res.get("home_goals"), res.get("away_goals")
        if hg is None or ag is None:
            return "void"
        try:
            hg, ag = float(hg), float(ag)
        except (TypeError, ValueError):
            return "void"
        if code == "H":
            return "win" if hg > ag else "lose"
        if code == "D":
            return "win" if hg == ag else "lose"
        if code == "A":
            return "win" if hg < ag else "lose"
        if code == "DC_HD":
            return "win" if hg >= ag else "lose"
        if code == "DC_AD":
            return "win" if hg <= ag else "lose"
        if code == "DC_HA":
            return "win" if hg != ag else "lose"
        if code == "DNB_H":
            return "push" if hg == ag else ("win" if hg > ag else "lose")
        if code == "DNB_A":
            return "push" if hg == ag else ("win" if hg < ag else "lose")
        if code in ("BTTS_Y", "BTTS_N"):
            yes = hg > 0 and ag > 0
            return ("win" if yes else "lose") if code == "BTTS_Y" else ("lose" if yes else "win")
        if code == "O15_H":
            return "win" if hg > 1.5 else "lose"
        if code == "O15_A":
            return "win" if ag > 1.5 else "lose"
        if code and code[0] in ("O", "U"):
            try:
                line = float(code[1:])
            except ValueError:
                return "void"
            over = (hg + ag) > line
            won = over if code[0] == "O" else not over
            return "win" if won else "lose"
        return "void"          # halves, early draw, corners: no data to settle them
    if sport == "basketball":
        hg, ag = res.get("home_goals"), res.get("away_goals")
        if hg is None or ag is None:
            return "void"
        try:
            margin = float(hg) - float(ag)
        except (TypeError, ValueError):
            return "void"
        if code == "H":
            return "win" if margin > 0 else "lose"
        if code == "A":
            return "win" if margin < 0 else "lose"
        if code and code[0] in ("O", "U"):
            try:
                line = float(code[1:])
            except ValueError:
                return "void"
            total = float(hg) + float(ag)
            if total == line:
                return "push"
            over = total > line
            won = over if code[0] == "O" else not over
            return "win" if won else "lose"
        if code and code.startswith("AH_"):
            parts = code.split("_")
            try:
                line = float(parts[2])
            except (IndexError, ValueError):
                return "void"
            cov = margin + line if parts[1] == "home" else -margin + line
            if cov == 0:
                return "push"
            return "win" if cov > 0 else "lose"
        return "void"
    if sport == "tennis":
        winner = res.get("winner")
        if not winner:
            return "void"
        if code == "H":
            return "win" if same_player(winner, res.get("home") or res.get("a")) else "lose"
        if code == "A":
            return "win" if same_player(winner, res.get("away") or res.get("b")) else "lose"
        return "void"          # sets markets need set scores we do not store
    return "void"


def _profit(s: dict, outcome: str):
    """Profit of one unit at the bookmaker price. Estimated prices are excluded
    (they are derived from our own probability, so they cannot measure value)."""
    if outcome not in ("win", "lose", "push"):
        return None
    if s.get("odds_src") != "live" or not s.get("odds"):
        return None
    if outcome == "push":
        return 0.0
    o = float(s["odds"])
    return round(o - 1.0, 4) if outcome == "win" else -1.0


def _settle_record(rec: dict, res: dict, now) -> dict:
    out = {"match_id": rec.get("id"), "settled_at": now.isoformat(), "kickoff": rec.get("kickoff"), "sport": rec.get("sport"),
           "league_key": rec.get("league_key"), "home": rec.get("home"), "away": rec.get("away"),
           "home_goals": res.get("home_goals"), "away_goals": res.get("away_goals"),
           "winner": res.get("winner"), "result_date": res.get("date"), "selections": {}}
    for s in rec.get("selections", []):
        s = dict(s, _sport=rec.get("sport"))
        outcome = _result_of(s, res)
        key = f"{s.get('market')}|{s.get('label')}"
        out["selections"][key] = {
            "market": s.get("market"), "label": s.get("label"), "code": s.get("code"),
            "prob": s.get("prob"), "model_prob": s.get("model_prob"), "market_prob": s.get("market_prob"),
            "odds": s.get("odds"), "odds_src": s.get("odds_src"),
            "outcome": outcome, "profit": _profit(s, outcome)}
    return out


# ══════════════════════════════════════════════════════════════
#  4. Settle, report, learn
# ══════════════════════════════════════════════════════════════
def settle() -> dict:
    log = read_json(PICK_LOG, {}) or {}
    settled = read_json(SETTLED, {}) or {}
    now = now_utc()
    new = 0
    for mid, rec in log.items():
        if mid in settled:
            continue
        kick = pd.to_datetime(rec.get("kickoff"), utc=True, errors="coerce")
        if pd.isna(kick) or (now - kick).total_seconds() < SETTLE_MIN_AGE_HOURS * 3600:
            continue
        res = _find_result(rec)
        if not res:
            continue
        settled[mid] = _settle_record(rec, res, now)
        new += 1
    if new:
        write_json(SETTLED, settled)
    perf = performance(settled)
    try:
        update_blend_weights(settled)
    except Exception:
        logger.exception("blend-weight update failed")
    return {"new": new, "settled": len(settled), "pending": len(log) - len(settled), "performance": perf}


def performance(settled: dict | None = None) -> dict:
    """Hit-rate, log-loss and live-odds ROI per market.

    1X2 is scored once per match using categorical log-loss. Other markets are
    scored per settled selection; pushes and markets without result detail are
    excluded rather than being counted as wins or losses.
    """
    if settled is None:
        settled = read_json(SETTLED, {}) or {}
    by_market: dict = {}

    def metric(name):
        return by_market.setdefault(name, {"n": 0, "wins": 0, "live_n": 0, "live_profit": 0.0, "logloss": 0.0})

    for rec in settled.values():
        grouped = {}
        for s in (rec.get("selections") or {}).values():
            grouped.setdefault(s.get("market") or "?", []).append(s)
        for market, selections in grouped.items():
            r = metric(market)
            codes = {s.get("code") for s in selections}
            if market == "1X2" and {"H", "D", "A"}.issubset(codes):
                actual = next((s for s in selections if s.get("outcome") == "win"), None)
                if actual is None:
                    continue
                predicted = max(selections, key=lambda s: _f(s.get("prob"), 0.0))
                p = _f(actual.get("prob"), 0.5)
                r["n"] += 1
                r["wins"] += int(predicted is actual)
                r["logloss"] += -math.log(max(1e-9, p))
                if predicted.get("profit") is not None:
                    r["live_n"] += 1
                    r["live_profit"] += float(predicted["profit"])
                continue
            for s in selections:
                outcome = s.get("outcome")
                if outcome not in ("win", "lose"):
                    continue
                r["n"] += 1
                r["wins"] += int(outcome == "win")
                p = _f(s.get("prob"), 0.5)
                r["logloss"] += -math.log(max(1e-9, p if outcome == "win" else 1.0 - p))
                if s.get("profit") is not None:
                    r["live_n"] += 1
                    r["live_profit"] += float(s["profit"])
    out = {}
    for m, r in sorted(by_market.items()):
        if not r["n"]:
            continue
        out[m] = {"n": r["n"], "hit_rate": round(r["wins"] / r["n"], 4),
                  "logloss": round(r["logloss"] / r["n"], 4),
                  "live_n": r["live_n"],
                  "roi_live": round(r["live_profit"] / r["live_n"], 4) if r["live_n"] else None}
    return out


def _grid_binary(items: list, default: float, min_n: int = 150, prior: int = 80) -> tuple[float, int]:
    """Best model-vs-market weight for a binary market, shrunk toward the default."""
    usable = [s for s in items if s.get("outcome") in ("win", "lose") and
              _f(s.get("model_prob")) is not None and _f(s.get("market_prob")) is not None]
    n = len(usable)
    if n < min_n:
        return default, n
    best_w, best_ll = default, None
    for i in range(21):
        w = i / 20.0
        ll = 0.0
        for s in usable:
            mp = _f(s.get("model_prob"))
            kp = _f(s.get("market_prob"))
            p = w * mp + (1 - w) * kp
            ll += -math.log(max(1e-9, p if s["outcome"] == "win" else 1.0 - p))
        if best_ll is None or ll < best_ll:
            best_ll, best_w = ll, w
    return (n * best_w + prior * default) / (n + prior), n


def _grid_1x2(groups: list, default: float, min_n: int = 120, prior: int = 80) -> tuple[float, int]:
    """Best model-vs-market weight for 1X2, using one categorical log-loss per match."""
    usable = []
    for tri in groups:
        if len(tri) != 3:
            continue
        if any(_f(s.get("model_prob")) is None or _f(s.get("market_prob")) is None
               for s in tri.values()):
            continue
        if not any(s.get("outcome") == "win" for s in tri.values()):
            continue
        usable.append(tri)
    n = len(usable)
    if n < min_n:
        return default, n
    best_w, best_ll = default, None
    for i in range(21):
        w = i / 20.0
        ll = 0.0
        for tri in usable:
            probs = {c: w * _f(s.get("model_prob")) + (1 - w) * _f(s.get("market_prob"))
                     for c, s in tri.items()}
            tot = sum(probs.values())
            res = next((c for c, s in tri.items() if s.get("outcome") == "win"), None)
            if res is None or tot <= 0:
                continue
            ll += -math.log(max(1e-9, probs[res] / tot))
        if best_ll is None or ll < best_ll:
            best_ll, best_w = ll, w
    return (n * best_w + prior * default) / (n + prior), n


def update_blend_weights(settled: dict | None = None) -> dict:
    """Learn per-market blend weights from settled picks and save them to meta.json.
    Needs a few hundred samples before it moves anything; until then the config
    defaults stay in force."""
    if settled is None:
        settled = read_json(SETTLED, {}) or {}
    groups: dict = {}
    binary = {"over25": [], "btts": []}
    for rec in settled.values():
        tri = {}
        for s in (rec.get("selections") or {}).values():
            code = s.get("code")
            if code in ("H", "D", "A"):
                tri[code] = s
            # Use one canonical side per match. Including both Over and Under
            # (or both BTTS sides) would double-count the same result.
            elif code == "O2.5":
                binary["over25"].append(s)
            elif code == "BTTS_Y":
                binary["btts"].append(s)
        if len(tri) == 3:
            key = rec.get("match_id") or f"{rec.get('sport')}|{rec.get('kickoff')}|{rec.get('home')}"
            groups[key] = tri
    meta = read_json("meta.json", {}) or {}
    old = meta.get("blend_weights") or {}
    w1, n1 = _grid_1x2(list(groups.values()), float(old.get("1x2", BLEND_DEFAULTS["1x2"])))
    wo, no = _grid_binary(binary["over25"], float(old.get("over25", BLEND_DEFAULTS["over25"])))
    wb, nb = _grid_binary(binary["btts"], float(old.get("btts", BLEND_DEFAULTS["btts"])))
    new = {k: round(max(0.0, min(1.0, v)), 3) for k, v in (("1x2", w1), ("over25", wo), ("btts", wb))}
    meta["blend_weights"] = new
    meta["blend_samples"] = {"1x2": n1, "over25": no, "btts": nb}
    meta["blend_weights_updated"] = now_utc().isoformat()
    write_json("meta.json", meta)
    return new


def pending() -> int:
    log = read_json(PICK_LOG, {}) or {}
    settled = read_json(SETTLED, {}) or {}
    return len(log) - len(settled)
