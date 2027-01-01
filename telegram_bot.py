# ============================================================
#  telegram_bot.py - the Telegram interface
#  Football, NBA/EuroLeague, tennis, odds ranges (3/10/20/100)
# ============================================================
import asyncio
import json
import logging
import os

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

import engine
import sources as src
from config import (APISPORTS_KEY, BALLDONTLIE_KEY, COMPETITIONS, ESPN_RESULTS_DAYS, FOOTBALL_DATA_KEY,
                    ODDS_API_KEY, ODDS_RANGES, PICKS_MAX_AGE_HOURS, TELEGRAM_BOT_TOKEN, offline_enabled)
from formatting import (DISCLAIMER, chunks, fmt_match_brief, fmt_match_detail, fmt_tickets)
from models import norm_text
from ranges import build_tickets
from store import read_json

logger = logging.getLogger(__name__)
SUBS_FILE = "subscribers.json"
ADMINS = {a.strip() for a in os.getenv("ADMIN_CHAT_IDS", "").split(",") if a.strip()}
_tasks: set = set()
_refreshing = False


# ── subscribers ───────────────────────────────────────────────
def load_subs() -> list:
    if os.path.exists(SUBS_FILE):
        try:
            with open(SUBS_FILE) as f:
                return json.load(f)
        except ValueError:
            return []
    return []


def save_subs(subs):
    with open(SUBS_FILE, "w") as f:
        json.dump(subs, f)


# ── helpers ───────────────────────────────────────────────────
def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚽ Football", callback_data="menu:football"),
         InlineKeyboardButton("🏀 Basketball", callback_data="menu:basketball"),
         InlineKeyboardButton("🎾 Tennis", callback_data="menu:tennis")],
        [InlineKeyboardButton("🎯 Odds range tickets", callback_data="menu:odds")],
        [InlineKeyboardButton("📈 Performance", callback_data="menu:performance"),
         InlineKeyboardButton("📋 Results", callback_data="menu:results")],
        [InlineKeyboardButton("📴 Offline", callback_data="menu:offline"),
         InlineKeyboardButton("📊 Status", callback_data="menu:status"),
         InlineKeyboardButton("🔄 Refresh", callback_data="menu:refresh")],
    ])


def odds_menu(scope: str = "all") -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(f"{r} odds", callback_data=f"odds:{r}:{scope}") for r in ODDS_RANGES]]
    scopes = [("All", "all"), ("⚽", "football"), ("🏀", "basketball"), ("🎾", "tennis")]
    rows.append([InlineKeyboardButton(("• " if s == scope else "") + label, callback_data=f"scope:{s}") for label, s in scopes])
    return InlineKeyboardMarkup(rows)


async def reply(update: Update, text: str, markup=None):
    msg = update.effective_message
    parts = chunks(text)
    for i, part in enumerate(parts):
        await msg.reply_text(part, reply_markup=markup if i == len(parts) - 1 else None)


async def _refresh_and_notify(bot, chat_id):
    global _refreshing
    _refreshing = True
    try:
        res = await asyncio.to_thread(engine.refresh)
        if res.get("offline"):
            text = f"📴 Offline cache: {res['matches']} matches. No provider requests were made."
        else:
            text = f"✅ Refresh finished: {res['matches']} upcoming matches analysed."
        if res["notes"]:
            text += "\nNotes:\n- " + "\n- ".join(res["notes"][:6])
        await bot.send_message(chat_id, text, reply_markup=main_menu())
    except Exception:
        logger.exception("refresh failed")
        await bot.send_message(chat_id, "❌ Refresh failed. Check bot.log on the server.")
    finally:
        _refreshing = False


def start_refresh(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if _refreshing:
        return False
    t = asyncio.create_task(_refresh_and_notify(ctx.bot, update.effective_chat.id))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return True


async def need_picks(update, ctx) -> bool:
    """True if picks exist. Otherwise starts a background refresh and explains."""
    if offline_enabled():
        # The first offline request can fit the model from the local
        # OpenFootball cache; later requests reuse the generated offline file.
        await asyncio.to_thread(engine.ensure_offline_predictions)
        status = engine.offline_status()
        if not status["cached_matches"]:
            await reply(update, "Offline mode: no data-backed predictions are available. Use /offline for local status, or connect once to refresh to populate OpenFootball.")
            return False
        return True
    age = engine.picks_age_hours()
    if age is None:
        started = start_refresh(update, ctx)
        await reply(update, "No predictions saved yet. " +
                    ("I started fetching data now - the first run can take a few minutes. I'll message you when it's ready."
                     if started else "A refresh is already running - I'll message you when it finishes."))
        return False
    if age > PICKS_MAX_AGE_HOURS and not _refreshing:
        start_refresh(update, ctx)
        await reply(update, f"(Showing predictions from {age:.0f}h ago; refreshing in the background.)")
    return True


def _best_prob(m) -> float:
    from formatting import top_picks
    p = top_picks(m, 1)
    return p[0]["prob"] if p else 0.0


async def _list_matches(update, ctx, matches, title, limit=8):
    if not matches:
        await reply(update, f"{title}\n\nNo upcoming matches found right now. Matches appear up to a few days before kickoff.")
        return
    ranked = sorted(matches, key=lambda m: -_best_prob(m))[:limit]
    ranked.sort(key=lambda m: str(m["kickoff"]))
    text = title + "\n\n" + "\n\n".join(fmt_match_brief(m) for m in ranked)
    text += f"\n\nUse /match <team> for every market of one game.\n{DISCLAIMER}"
    await reply(update, text)


# ── commands ──────────────────────────────────────────────────
async def cmd_start(update: Update, ctx):
    cid = str(update.effective_chat.id)
    subs = load_subs()
    if cid not in [str(s) for s in subs]:
        subs.append(cid); save_subs(subs)
    await reply(update,
                "Football, basketball & tennis prediction bot\n\n"
                "/football [league]  /basketball  /nba  /euroleague  /tennis\n"
                "/match <team or player>  - every market for one game\n"
                "/odds [3|10|20|100] [football|basketball|tennis]  - ticket for an odds range\n"
                "/leagues  /status  /offline  /performance  /results [LEAGUE]  /refresh  /unsubscribe\n\n"
                "You are subscribed to the daily picks.\n" + DISCLAIMER, main_menu())


async def cmd_football(update: Update, ctx):
    arg = ctx.args[0].upper() if getattr(ctx, "args", None) else None
    await _football(update, ctx, arg)


async def _football(update: Update, ctx, arg=None):
    if not await need_picks(update, ctx):
        return
    matches = engine.upcoming_matches("football", arg)
    if not matches and offline_enabled():
        await reply(update, "⚽ Football\n\nNo data-backed offline football predictions are available for this selection. Check the local OpenFootball cache or use /offline for details. Cached picks, when present, are stale fallback rather than new model output.")
        return
    if matches and offline_enabled() and engine.offline_status().get("offline_fallback"):
        await reply(update, "⚽ Football\n\nShowing stale cached picks only; no usable local OpenFootball results were available for regeneration.")
    if arg:
        await _list_matches(update, ctx, matches, f"⚽ {arg} - best picks", limit=10)
        return
    leagues = sorted({(m["league_key"], m["league"]) for m in matches}, key=lambda x: x[1])
    await _list_matches(update, ctx, matches, "⚽ Football - strongest picks (all leagues)")
    if leagues:
        rows = [[InlineKeyboardButton(n, callback_data=f"league:{k}")] for k, n in leagues[:12]]
        await update.effective_message.reply_text("Pick a competition:", reply_markup=InlineKeyboardMarkup(rows))


async def cmd_basketball(update: Update, ctx):
    if await need_picks(update, ctx):
        await _list_matches(update, ctx, engine.upcoming_matches("basketball"), "🏀 Basketball (NBA + EuroLeague)")


async def cmd_nba(update: Update, ctx):
    if await need_picks(update, ctx):
        await _list_matches(update, ctx, engine.upcoming_matches("basketball", "NBA"), "🏀 NBA")


async def cmd_euroleague(update: Update, ctx):
    if await need_picks(update, ctx):
        await _list_matches(update, ctx, engine.upcoming_matches("basketball", "EUROLEAGUE"), "🏀 EuroLeague")


async def cmd_tennis(update: Update, ctx):
    if await need_picks(update, ctx):
        await _list_matches(update, ctx, engine.upcoming_matches("tennis"), "🎾 Tennis (ATP + WTA)", limit=10)


async def cmd_match(update: Update, ctx):
    q = norm_text(" ".join(ctx.args)) if getattr(ctx, "args", None) else ""
    if not q:
        await reply(update, "Usage: /match Arsenal   or   /match Sinner")
        return
    if not await need_picks(update, ctx):
        return
    hits = [m for m in engine.upcoming_matches() if q in norm_text(m["home"]) or q in norm_text(m["away"])]
    if not hits:
        await reply(update, f"No upcoming match found for '{' '.join(ctx.args)}'.")
        return
    for m in hits[:3]:
        await reply(update, fmt_match_detail(m))


async def _send_tickets(update, target: int, scope: str):
    sport = None if scope == "all" else scope
    tickets = await asyncio.to_thread(build_tickets, target, sport)
    label = "all sports" if scope == "all" else scope
    await reply(update, f"🎯 {target}-odds tickets ({label})\n\n" + fmt_tickets(tickets, target), odds_menu(scope))


async def cmd_odds(update: Update, ctx):
    args = list(getattr(ctx, "args", []) or [])
    if not await need_picks(update, ctx):
        return
    target = int(args[0]) if args and args[0].isdigit() and int(args[0]) in ODDS_RANGES else None
    scope = args[1].lower() if len(args) > 1 and args[1].lower() in ("football", "basketball", "tennis") else "all"
    if target is None:
        await reply(update, "Choose the total odds you want:", odds_menu(scope))
        return
    await _send_tickets(update, target, scope)


async def cmd_leagues(update: Update, ctx):
    counts = {}
    for m in engine.upcoming_matches():
        counts[m["league_key"]] = counts.get(m["league_key"], 0) + 1
    # OpenFootball is keyless; its local cache is available without an API key.
    have = {"of": True, "fd": bool(FOOTBALL_DATA_KEY), "apisports": bool(APISPORTS_KEY),
            "bdl": bool(BALLDONTLIE_KEY), "oddsonly": bool(ODDS_API_KEY), "espn": True}
    lines = ["Competitions covered:\n"]
    for c in COMPETITIONS:
        n = counts.get(c["key"], 0)
        state = "✅" if have.get(c["src"]) else "⏸ needs API key"
        if c["src"] == "of":
            source = " · OpenFootball JSON"
        elif c["src"] == "espn" and c.get("sport") == "football":
            source = " · ESPN scoreboard"
        else:
            source = ""
        lines.append(f"{state} {c['name']} ({c['key']}) - {n} upcoming{source}")
    await reply(update, "\n".join(lines))


async def cmd_offline(update: Update, ctx):
    generation = await asyncio.to_thread(engine.ensure_offline_predictions) if offline_enabled() else None
    status = engine.offline_status()
    age = status["cache_age_hours"]
    lines = [
        "📴 Offline status",
        f"Mode: {'ON - provider requests blocked' if status['enabled'] else 'OFF'}",
        f"Cached predictions: {status['cached_matches']}" +
        (f" (age {age:.1f}h; may be stale)" if age is not None else ""),
        f"Local football history: {status['football_history_rows']} rows",
        f"OpenFootball cache files: {status['openfootball_cache_files']}",
    ]
    if generation:
        lines.append("Offline generation notes:\n- " + "\n- ".join(generation.get("notes", [])[:6]))
    if status.get("statistics_source"):
        lines.append(f"Prediction statistics: {status['statistics_source']}")
    if status.get("offline_fallback"):
        lines.append("Cached picks are only a stale fallback; no new football model output was generated without usable local OpenFootball results.")
    if status["enabled"] and status["cached_matches"]:
        cached = engine.upcoming_matches()
        if cached:
            lines.append("\nCached predictions (stored selections; may be stale):")
            lines.extend(fmt_match_brief(m) for m in cached[:5])
            if len(cached) > 5:
                lines.append(f"Showing 5 of {len(cached)} cached matches. Use /football for football picks.")
            lines.append(DISCLAIMER)
    if status["enabled"]:
        lines.append("Use football/odds commands to inspect the local cache. No data means no data-backed picks.")
    else:
        lines.append("Set OFFLINE_MODE=1 or use `python main.py offline` for local-only operation.")
    lines.append("Telegram itself still requires internet; the local CLI does not.")
    await reply(update, "\n".join(lines), main_menu())


async def cmd_status(update: Update, ctx):
    d = engine.load_picks()
    meta = read_json("meta.json", {}) or {}
    age = engine.picks_age_hours()
    lines = ["📊 Status\n", f"Mode: {'OFFLINE - local cache only' if offline_enabled() else 'ONLINE'}"]
    if d:
        by = {}
        for m in d["matches"]:
            by[m["sport"]] = by.get(m["sport"], 0) + 1
        lines.append(f"Last refresh: {age:.1f}h ago - " + ", ".join(f"{k}: {v}" for k, v in by.items()))
    else:
        lines.append("No cached predictions - use /refresh online or /offline for local status")
    of_cache = engine.offline_status()["openfootball_cache_files"]
    lines.append(f"OpenFootball: keyless JSON; {of_cache} season files cached "
                 "(PL, PD, BL1, SA, FL1, DED, PPL)")
    lines.append("ESPN: keyless scoreboard for Saudi Pro League (SAPL), Scottish Premiership (SCO) and EFL Championship (ECH)")
    lines.append("Keys set: " + ", ".join(f"{n} {'✅' if ok else '❌'}" for n, ok in (
        ("football-data CL fallback", FOOTBALL_DATA_KEY), ("API-Football", APISPORTS_KEY),
        ("NBA", BALLDONTLIE_KEY), ("Odds", ODDS_API_KEY))))
    if "odds_credits_remaining" in meta:
        lines.append(f"Odds API credits left this month: {meta['odds_credits_remaining']}")
    bt = meta.get("backtest")
    if bt:
        lines.append(f"\nFootball model test on {bt['n_test']} unseen matches:\n"
                     f"  Win/Draw/Loss accuracy {bt['acc_1x2']:.0%} (log-loss {bt['logloss']:.3f} vs {bt['logloss_baseline']:.3f} for a no-skill guess)\n"
                     f"  Over 2.5: {bt['acc_over25']:.0%} vs {bt['acc_over25_baseline']:.0%} baseline\n"
                     f"  GG/NG: {bt['acc_btts']:.0%} vs {bt['acc_btts_baseline']:.0%} baseline")
    if d and d.get("notes"):
        lines.append("\nNotes:\n- " + "\n- ".join(d["notes"][:8]))
    gp = meta.get("goal_model_params") or {}
    if gp.get("half_life") is not None:
        lines.append(f"Goals model: half-life {gp['half_life']} days, alpha {gp['alpha']}")
    bw = meta.get("blend_weights") or {}
    if bw:
        lines.append("Learned model/market weights: " + ", ".join(f"{k} {v:.0%}" for k, v in bw.items()))
    try:
        import settle
        lines.append(f"Prediction settlement: {settle.pending()} pending")
    except Exception:
        pass
    await reply(update, "\n".join(lines), main_menu())


async def cmd_performance(update: Update, ctx):
    try:
        import settle
        result = await asyncio.to_thread(settle.settle)
        perf = result["performance"]
    except Exception:
        logger.exception("performance failed")
        await reply(update, "Could not calculate performance right now.")
        return
    if not perf:
        await reply(update, "No settled predictions yet. Refresh after a match, then try /performance again.", main_menu())
        return
    lines = [f"📈 Settled performance ({result['settled']} matches; {result['pending']} pending)"]
    for market, s in perf.items():
        roi = f", live ROI {s['roi_live']:+.1%}" if s["roi_live"] is not None else ""
        lines.append(f"{market}: n={s['n']}, hit {s['hit_rate']:.1%}, log-loss {s['logloss']:.3f}{roi}")
    lines.append("ROI uses live bookmaker prices only; estimated prices are excluded.")
    await reply(update, "\n".join(lines), main_menu())


async def cmd_results(update: Update, ctx):
    args = list(getattr(ctx, "args", []) or [])
    league = args[0].upper() if args else None
    if league and not offline_enabled():
        try:
            df, err = await asyncio.to_thread(src.espn_results_for, league, days=ESPN_RESULTS_DAYS)
            rows = df.dropna(subset=["home_goals", "away_goals"]).sort_values("date", ascending=False).head(20)
            if not rows.empty:
                lines = [f"📋 Latest {league} results - ESPN (no key, unofficial)"]
                for r in rows.itertuples():
                    lines.append(f"{r.date}  {r.home_team} {int(r.home_goals)}-{int(r.away_goals)} {r.away_team}")
                await reply(update, "\n".join(lines), main_menu())
                return
            if err:
                await reply(update, f"Could not fetch {league} results: {err}", main_menu())
                return
        except Exception:
            logger.exception("ESPN results failed")
    rows = engine.latest_results(league, days=7, limit=30)
    if not rows:
        message = ("No stored results in offline mode. Connect once to refresh, or use /offline for local status."
                   if offline_enabled() else "No stored results found. Use /refresh, or /results PL for a live ESPN lookup.")
        await reply(update, message, main_menu())
        return
    lines = [f"📋 Latest stored results{f' for ' + league if league else ''}"]
    for r in rows:
        lines.append(f"{r['date']}  {r['home']} {r['home_goals']}-{r['away_goals']} {r['away']}  ({r['league']})")
    await reply(update, "\n".join(lines), main_menu())


async def cmd_refresh(update: Update, ctx):
    age = engine.picks_age_hours()
    if offline_enabled():
        started = start_refresh(update, ctx)
        await reply(update, "📴 Offline refresh started - using local files only; no provider requests will be made."
                    if started else "An offline refresh is already running.")
        return
    if age is not None and age < 0.5 and str(update.effective_chat.id) not in ADMINS:
        await reply(update, "Predictions were refreshed less than 30 minutes ago (free API limits). Try again later.")
        return
    started = start_refresh(update, ctx)
    await reply(update, "🔄 Refresh started - this can take a few minutes on free APIs. I'll message you when done."
                if started else "A refresh is already running.")


async def cmd_unsubscribe(update: Update, ctx):
    cid = str(update.effective_chat.id)
    save_subs([s for s in load_subs() if str(s) != cid])
    await reply(update, "Unsubscribed from daily picks.")


async def on_button(update: Update, ctx):
    q = update.callback_query
    await q.answer()
    kind, _, rest = q.data.partition(":")
    if kind == "menu":
        handler = {"football": cmd_football, "basketball": cmd_basketball, "tennis": cmd_tennis,
                   "status": cmd_status, "offline": cmd_offline, "performance": cmd_performance,
                   "results": cmd_results, "refresh": cmd_refresh}.get(rest)
        if rest == "odds":
            if await need_picks(update, ctx):
                await reply(update, "Choose the total odds you want:", odds_menu())
        elif handler:
            await handler(update, ctx)
    elif kind == "league":
        await _football(update, ctx, rest.upper())
    elif kind == "scope":
        await reply(update, f"Scope set to {rest}. Choose the total odds:", odds_menu(rest))
    elif kind == "odds":
        target, _, scope = rest.partition(":")
        if await need_picks(update, ctx):
            await _send_tickets(update, int(target), scope or "all")


async def on_error(update, ctx):
    logger.error("Unhandled error", exc_info=ctx.error)
    try:
        if update and getattr(update, "effective_message", None):
            await update.effective_message.reply_text("Something went wrong on my side. Please try again in a moment.")
    except Exception:
        pass


def build_app():
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    for name, fn in (("start", cmd_start), ("help", cmd_start), ("football", cmd_football), ("basketball", cmd_basketball),
                     ("nba", cmd_nba), ("euroleague", cmd_euroleague), ("tennis", cmd_tennis), ("match", cmd_match),
                     ("odds", cmd_odds), ("leagues", cmd_leagues), ("status", cmd_status), ("offline", cmd_offline),
                     ("performance", cmd_performance), ("results", cmd_results), ("refresh", cmd_refresh),
                     ("unsubscribe", cmd_unsubscribe)):
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)

    async def post_init(application):
        await application.bot.set_my_commands([
            BotCommand("football", "Football picks (add a league code, e.g. /football PL)"),
            BotCommand("basketball", "NBA + EuroLeague picks"), BotCommand("nba", "NBA picks"),
            BotCommand("euroleague", "EuroLeague picks"), BotCommand("tennis", "Tennis picks"),
            BotCommand("match", "All markets for one game"), BotCommand("odds", "Ticket for 3/10/20/100 odds"),
            BotCommand("leagues", "Competitions covered"), BotCommand("status", "Data status and model accuracy"),
            BotCommand("offline", "Local-only mode and cached-data status"),
            BotCommand("performance", "Settled hit-rate, log-loss and live ROI"),
            BotCommand("results", "Latest results (add a league code for live ESPN)"),
            BotCommand("refresh", "Update predictions"), BotCommand("unsubscribe", "Stop daily picks"),
        ])
    app.post_init = post_init
    return app


def run_bot():
    logging.getLogger("httpx").setLevel(logging.WARNING)      # httpx logs URLs that contain the bot token
    if offline_enabled():
        logger.info("Offline mode: prediction providers are blocked; Telegram polling still requires internet.")
    app = build_app()
    logger.info("Bot is running.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(name)s %(message)s")
    run_bot()
