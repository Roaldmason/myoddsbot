# ============================================================
#  ranges.py - build tickets for a chosen total-odds range
#  (3, 10, 20, 100). One leg per match; legs are picked to land
#  on the target odds with the highest combined probability.
# ============================================================
import math

from config import MIN_DISPLAY_ODDS
from engine import upcoming_matches

MAX_LEGS = {3: 4, 10: 6, 20: 8, 100: 12}
MIN_LEG_PROB = {3: 0.60, 10: 0.58, 20: 0.55, 100: 0.52}
BUCKET = 0.015               # log-odds resolution of the search


def _candidates(match, min_prob, per_match=4):
    """Selections of one match worth using as a leg: probable enough, with clearly different odds levels
    (so big targets such as 100 can be reached without needing 25 legs of 1.20)."""
    sels = [s for s in match["selections"] if s["prob"] >= min_prob and s["odds"] >= max(1.08, MIN_DISPLAY_ODDS)
            and s["market"] != "Draw No Bet"]
    sels.sort(key=lambda s: -s["prob"])
    kept = []
    for s in sels:
        if all(abs(math.log(s["odds"] / k["odds"])) > 0.12 for k in kept):
            kept.append(s)
        if len(kept) == per_match:
            break
    return kept


def build_tickets(target: int, sport: str | None = None, top: int = 3) -> list[dict]:
    """Up to `top` tickets whose combined odds land as close to the target as the available matches allow
    (first within +/-8%, then 15%, then 25%)."""
    matches = upcoming_matches(sport)
    for tol in (0.08, 0.15, 0.25):
        tickets = _search(matches, target, tol, top)
        if tickets:
            return tickets
    return []


def _search(matches, target: int, tol: float, top: int) -> list[dict]:
    max_legs = MAX_LEGS.get(target, 8)
    min_prob = MIN_LEG_PROB.get(target, 0.55)
    ln_t = math.log(target)
    ln_hi = math.log(target * (1 + tol))
    ln_lo = math.log(target * (1 - tol))

    # state: (bucket, n_legs) -> (log_prob, log_odds, legs)
    states = {(0, 0): (0.0, 0.0, [])}
    for m in matches:
        cands = _candidates(m, min_prob)
        if not cands:
            continue
        new = dict(states)
        for (_, n), (lp, lo, legs) in states.items():
            if n >= max_legs:
                continue
            for s in cands:
                lo2 = lo + math.log(s["odds"])
                if lo2 > ln_hi:
                    continue
                lp2 = lp + math.log(s["prob"])
                key = (int(lo2 / BUCKET), n + 1)
                if key not in new or new[key][0] < lp2:
                    new[key] = (lp2, lo2, legs + [(m, s)])
        states = new

    found = [(lp, lo, legs) for (b, n), (lp, lo, legs) in states.items() if n >= 1 and ln_lo <= lo <= ln_hi]
    found.sort(key=lambda x: -x[0])
    tickets, used = [], []
    for lp, lo, legs in found:
        ids = {m["id"] for m, _ in legs}
        if any(len(ids & u) / len(ids) > 0.6 for u in used):     # avoid near-identical tickets
            continue
        used.append(ids)
        tickets.append({
            "target": target, "total_odds": round(math.exp(lo), 2), "hit_prob": math.exp(lp),
            "legs": [{"match": m, "sel": s} for m, s in legs],
            "all_live": all(s["odds_src"] == "live" for _, s in legs),
            "any_est": any(s["odds_src"] == "est" for _, s in legs),
        })
        if len(tickets) >= top:
            break
    return tickets
