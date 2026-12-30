# ============================================================
#  formatting.py - turns picks into Telegram text (plain text,
#  no Markdown, so names with symbols can never break a message)
# ============================================================
import pandas as pd

from config import MIN_DISPLAY_ODDS, MIN_PICK_PROB, offline_enabled

DISCLAIMER = ("Predictions are statistical estimates, not guarantees. "
              "Only bet what you can afford to lose. 18+.")
SPORT_ICON = {"football": "⚽", "basketball": "🏀", "tennis": "🎾"}
SOURCE_TEXT = {"model": "our model", "model+market": "model blended with bookmaker consensus",
               "market": "bookmaker consensus only (no free results data)"}


def fmt_kickoff(iso) -> str:
    t = pd.to_datetime(iso, utc=True, errors="coerce")
    return "time TBC" if pd.isna(t) else t.strftime("%a %d %b %H:%M UTC")


def fmt_odds(sel: dict) -> str:
    if sel.get("odds_src") == "live":
        return f"@ {sel['odds']:.2f} ({sel['book']})"
    return f"@ ~{sel['odds']:.2f} est."


def top_picks(match: dict, n: int = 4, min_prob: float = MIN_PICK_PROB) -> list[dict]:
    """Best selections, at most one per market so the list is varied.

    Offline mode is a viewer for the existing cache, not a new prediction
    filter. Show the stored selections even when they would be hidden by the
    normal online probability/odds display thresholds.
    """
    sels = list(match["selections"])
    if not offline_enabled():
        sels = [s for s in sels if s["prob"] >= min_prob and s["odds"] >= MIN_DISPLAY_ODDS]
    sels.sort(key=lambda s: (-s["prob"]))
    seen, out = set(), []
    for s in sels:
        if s["market"] in seen:
            continue
        seen.add(s["market"])
        out.append(s)
        if len(out) == n:
            break
    return out


def fmt_pick_line(s: dict) -> str:
    star = " ⭐value" if s.get("value") else ""
    return f"  • {s['label']}  {s['prob']:.0%}  {fmt_odds(s)}{star}"


def fmt_match_brief(m: dict, n: int = 4) -> str:
    icon = SPORT_ICON.get(m["sport"], "")
    head = f"{icon} {m['home']} vs {m['away']}\n   {m['league']} · {fmt_kickoff(m['kickoff'])}"
    if offline_enabled():
        if m.get("offline_fallback"):
            head = "📴 OFFLINE CACHE - stale online fallback; not regenerated\n" + head
        else:
            head = "📴 OFFLINE CACHE - may be stale\n" + head
    picks = top_picks(m, n)
    if not picks:
        if offline_enabled():
            return head + "\n  (no selections stored for this cached match)"
        return head + f"\n  (no pick above {MIN_PICK_PROB:.0%} - skip this one)"
    return head + "\n" + "\n".join(fmt_pick_line(s) for s in picks)


def fmt_match_detail(m: dict) -> str:
    lines = [f"{SPORT_ICON.get(m['sport'], '')} {m['home']} vs {m['away']}",
             f"{m['league']} · {fmt_kickoff(m['kickoff'])}",
             f"Basis: {SOURCE_TEXT.get(m['source'], m['source'])}"]
    if offline_enabled():
        if m.get("offline_fallback"):
            lines.insert(0, "📴 OFFLINE CACHE - stale online fallback; not regenerated; no new prices fetched")
        else:
            lines.insert(0, "📴 OFFLINE CACHE - may be stale; no new prices fetched")
    info = m.get("info", {})
    if m["sport"] == "football":
        lines.append(f"Expected goals: {info.get('xg_home')} - {info.get('xg_away')}")
    elif m["sport"] == "basketball" and "margin" in info:
        lines.append(f"Model: {m['home']} by {info['margin']:+.1f}, total {info['total']}")
    elif m["sport"] == "tennis":
        lines.append(f"Elo: {info.get('elo_a')} vs {info.get('elo_b')} (best of {info.get('best_of')})")
    by_market: dict[str, list] = {}
    for s in m["selections"]:
        by_market.setdefault(s["market"], []).append(s)
    for market, sels in by_market.items():
        lines.append(f"\n{market}")
        for s in sorted(sels, key=lambda x: -x["prob"]):
            lines.append(fmt_pick_line(s))
    lines.append("\n'est.' = estimated bookmaker price from our probability; real prices are shown only when a bookmaker feed has them.")
    return "\n".join(lines)


def fmt_ticket(t: dict, idx: int = 1) -> str:
    lines = [f"🎫 Ticket {idx} - target {t['target']} odds",
             f"Total odds: {t['total_odds']:.2f}{' (partly estimated)' if t['any_est'] else ' (live prices)'}",
             f"Model-estimated chance (independence assumed): {t['hit_prob']:.1%}", ""]
    for i, leg in enumerate(t["legs"], 1):
        m, s = leg["match"], leg["sel"]
        lines.append(f"{i}. {m['home']} vs {m['away']}  ({m['league']}, {fmt_kickoff(m['kickoff'])})")
        lines.append(f"   {s['market']}: {s['label']}  {s['prob']:.0%}  {fmt_odds(s)}")
    return "\n".join(lines)


def fmt_tickets(tickets: list[dict], target: int) -> str:
    if not tickets:
        if offline_enabled():
            return (f"No {target}-odds ticket could be built from the local cache.\n"
                    "Offline mode cannot invent data-backed picks. Connect once to refresh or use /offline for status.")
        return (f"No {target}-odds ticket could be built from the current matches.\n"
                "Try /refresh, a different range, or check again closer to match day.")
    body = "\n\n".join(fmt_ticket(t, i) for i, t in enumerate(tickets, 1))
    warning = "\n\n⚠️ Offline cached picks: odds and probabilities may be stale; no new live bookmaker prices are fetched." \
        if offline_enabled() else ""
    return f"{body}{warning}\n\n{DISCLAIMER}"


def chunks(text: str, size: int = 3800) -> list[str]:
    """Split on blank lines so Telegram's 4096-character limit is never hit."""
    out, cur = [], ""
    for block in text.split("\n\n"):
        if len(cur) + len(block) + 2 > size and cur:
            out.append(cur); cur = ""
        cur += (("\n\n" if cur else "") + block)
    if cur:
        out.append(cur)
    return out or [""]
