# ============================================================
#  main.py - command line entry point
#    python main.py check      test every key / API
#    python main.py refresh    fetch data + build all predictions
#    python main.py backtest   honest accuracy test of the football model
#    python main.py corners    collect corner statistics (uses API-Football requests)
#    python main.py find TEXT  search API-Football league ids, e.g. find "africa cup"
#    python main.py odds 10    print a ticket for 3 / 10 / 20 / 100 odds
#    python main.py bot        run the Telegram bot
#    python main.py daily      run the daily scheduler (refresh + push to subscribers)
# ============================================================
import logging
import sys

from config import LOG_FILE, ODDS_RANGES


def _setup_logging():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(LOG_FILE, encoding="utf-8")])
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)     # these log URLs that can contain keys


def cmd_check():
    from checks import format_checks, run_checks
    print(format_checks(run_checks()))


def cmd_refresh():
    import engine
    res = engine.refresh(progress=print)
    print(f"\n{res['matches']} matches analysed.")
    for n in res["notes"]:
        print(" -", n)


def cmd_backtest():
    import engine
    r = engine.run_backtest()
    if not r:
        print("Not enough history. Run: python main.py refresh")
        return
    print(f"Tested on {r['n_test']} unseen matches (trained on {r['n_train']}):")
    print(f"  Win/Draw/Loss accuracy : {r['acc_1x2']:.1%}   log-loss {r['logloss']:.3f}  (no-skill guess {r['logloss_baseline']:.3f})")
    print(f"  Over 2.5 accuracy      : {r['acc_over25']:.1%}   (always-pick-majority baseline {r['acc_over25_baseline']:.1%})")
    print(f"  GG/NG accuracy         : {r['acc_btts']:.1%}   (baseline {r['acc_btts_baseline']:.1%})")


def cmd_corners():
    import engine
    print(engine.collect_corners(max_calls=40, progress=print))


def cmd_find():
    import sources as src
    text = " ".join(sys.argv[2:])
    if not text:
        print('Usage: python main.py find "africa cup"')
        return
    rows, err = src.apis_search_leagues(text)
    print(err or "\n".join(f"{i}  {n}  ({c})" for i, n, c in rows))


def cmd_odds():
    import engine
    from formatting import fmt_tickets
    from ranges import build_tickets
    target = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 10
    if target not in ODDS_RANGES:
        print(f"Choose one of {ODDS_RANGES}")
        return
    if engine.load_picks() is None:
        print("No predictions yet. Run: python main.py refresh")
        return
    print(fmt_tickets(build_tickets(target), target))


def cmd_bot():
    from telegram_bot import run_bot
    run_bot()


def cmd_daily():
    from scheduler import run_scheduler
    run_scheduler()


COMMANDS = {"check": cmd_check, "refresh": cmd_refresh, "backtest": cmd_backtest, "corners": cmd_corners,
            "find": cmd_find, "odds": cmd_odds, "bot": cmd_bot, "daily": cmd_daily}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(1)
    _setup_logging()
    COMMANDS[sys.argv[1]]()
