# ============================================================
#  scheduler.py - daily job: refresh predictions, then push the
#  best picks and a 10-odds ticket to subscribers / the channel.
# ============================================================
import asyncio
import logging
import os
import time

import schedule

import engine
from config import DAILY_RUN_TIME, TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL_ID, offline_enabled
from formatting import DISCLAIMER, chunks, fmt_match_brief, fmt_tickets
from ranges import build_tickets
from telegram_bot import _best_prob, load_subs

logger = logging.getLogger(__name__)


async def _push(texts: list[str]):
    from telegram import Bot
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set; add it as a GitHub Actions secret (or in .env)")
    bot = Bot(token=TELEGRAM_BOT_TOKEN)
    targets = {str(s) for s in load_subs()}
    # On a stateless runner subscribers.json does not exist, so allow a comma-separated
    # list of chat ids via TELEGRAM_SUBSCRIBERS (in addition to TELEGRAM_CHANNEL_ID
    # and ADMIN_CHAT_IDS which telegram_bot.py already reads).
    for chat in os.getenv("TELEGRAM_SUBSCRIBERS", "").split(","):
        if chat.strip():
            targets.add(chat.strip())
    if TELEGRAM_CHANNEL_ID:
        targets.add(TELEGRAM_CHANNEL_ID)
    if not targets:
        raise RuntimeError("No Telegram target configured; set TELEGRAM_CHANNEL_ID or TELEGRAM_SUBSCRIBERS")
    for chat in targets:
        for t in texts:
            for part in chunks(t):
                try:
                    await bot.send_message(chat_id=chat, text=part)
                except Exception as e:
                    logger.warning("Could not send to %s: %s", chat, type(e).__name__)
                    break
                await asyncio.sleep(0.05)


def daily_job():
    logger.info("Daily refresh starting ...")
    res = engine.refresh()
    # Settle earlier published picks only after the latest scores have been imported.
    # This is deliberately best-effort: a missing result must not stop the daily push.
    try:
        import settle
        settled = settle.settle()
        logger.info("Settlement: %s new, %s pending", settled["new"], settled["pending"])
    except Exception:
        logger.exception("settlement failed")
    if offline_enabled():
        logger.info("Offline mode: skipping Telegram push; use the local CLI to inspect cached picks.")
        return
    matches = sorted(engine.upcoming_matches(), key=lambda m: -_best_prob(m))[:6]
    if not matches:
        logger.warning("No matches to push. Notes: %s", res["notes"])
        return
    body = "🌅 Today's strongest picks\n\n" + "\n\n".join(fmt_match_brief(m, 3) for m in matches)
    ticket = fmt_tickets(build_tickets(10, top=1), 10)
    asyncio.run(_push([body, ticket + "\n\n" + DISCLAIMER]))
    logger.info("Daily picks sent.")


def run_scheduler():
    logger.info("Scheduler started. Daily job at %s (server time).", DAILY_RUN_TIME)
    schedule.every().day.at(DAILY_RUN_TIME).do(daily_job)
    while True:
        schedule.run_pending()
        time.sleep(30)
