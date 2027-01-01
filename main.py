# ============================================================
#  main.py - command line entry point
#    python main.py check      test every key / API
#    python main.py refresh    fetch data + build all predictions
#    python main.py backtest   honest accuracy test of the football model
#    python main.py tune       pick the best goals-model hyper-parameters
#    python main.py settle     match saved predictions to results, report ROI
#    python main.py performance  hit-rate / log-loss / ROI per market
#    python main.py offline      show local-only status and cached predictions
#    python main.py football [LEAGUE] --offline  show cached football predictions
#    python main.py results [LEAGUE] [--fetch]   latest results (stored, or live from ESPN)
#    python main.py corners    collect corner statistics (uses API-Football requests)
#    python main.py find TEXT  search API-Football league ids, e.g. find "africa cup"
#    python main.py odds 10    print a ticket for 3 / 10 / 20 / 100 odds
#    python main.py bot        run the Telegram bot
#    python main.py daily      run the daily scheduler (refresh + push to subscribers)
#    python main.py daily-once run one daily refresh + Telegram push, then exit (for cron / GitHub Actions)
# ============================================================
import logging
import os
import sys

from config import ESPN_RESULTS_DAYS, LOG_FILE, ODDS_RANGES, offline_enabled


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
    print(f"Tested on {r['n_test']} unseen matches (trained on {r['n_train']}; coverage {r.get('coverage', 1):.1%}):")
    print(f"  Settings               : half-life {r.get('half_life', '?')} days, alpha {r.get('alpha', '?')}")
    print(f"  Win/Draw/Loss accuracy : {r['acc_1x2']:.1%}   log-loss {r['logloss']:.3f}  (no-skill guess {r['logloss_baseline']:.3f})")
    print(f"  Over 2.5 accuracy      : {r['acc_over25']:.1%}   log-loss {r.get('logloss_over25', 0):.3f}  "
          f"(majority baseline {r['acc_over25_baseline']:.1%})")
    print(f"  GG/NG accuracy         : {r['acc_btts']:.1%}   log-loss {r.get('logloss_btts', 0):.3f}  "
          f"(baseline {r['acc_btts_baseline']:.1%})")


def cmd_corners():
    import engine
    print(engine.collect_corners(max_calls=40, progress=print))


def cmd_tune():
    import engine
    r = engine.run_tune(progress=print)
    if not r:
        print("Not enough history to tune. Run: python main.py refresh")
        return
    print(f"Best goals-model settings: half-life {r['half_life']} days, alpha {r['alpha']} "
          f"(rolling-origin log-loss {r['logloss']})")
    for row in r.get("all", [])[:5]:
        print(f"  half-life {row['half_life']:>5}  alpha {row['alpha']:<7} log-loss {row['logloss']}")


def cmd_settle():
    import settle
    r = settle.settle()
    print(f"Settled {r['new']} new matches ({r['settled']} total, {r['pending']} pending).")
    if not r["performance"]:
        return
    for market, s in r["performance"].items():
        roi = f", live ROI {s['roi_live']:+.1%}" if s["roi_live"] is not None else ""
        print(f"  {market:<18} n={s['n']:<4} hit {s['hit_rate']:.1%}  log-loss {s['logloss']:.3f}{roi}")


def cmd_performance():
    import settle
    p = settle.performance()
    if not p:
        print("Nothing settled yet. Run: python main.py settle")
        return
    for market, s in p.items():
        roi = f"{s['roi_live']:+.1%}" if s["roi_live"] is not None else "n/a"
        print(f"{market:<18} n={s['n']:<4} hit={s['hit_rate']:.1%}  log-loss={s['logloss']:.3f}  "
              f"live ROI={roi} (n={s['live_n']})")


def _print_cached_matches(matches, limit=10):
    """Print local prediction briefs without contacting any provider."""
    from formatting import DISCLAIMER, fmt_match_brief
    for match in matches[:limit]:
        print("\n" + fmt_match_brief(match))
    if len(matches) > limit:
        print(f"\nShowing {limit} of {len(matches)} cached matches.")
    print("\n" + DISCLAIMER)


def cmd_offline():
    """Generate local model output when possible and show local-only predictions."""
    os.environ["OFFLINE_MODE"] = "1"
    import engine
    generation = engine.ensure_offline_predictions()
    status = engine.offline_status()
    if generation:
        for note in generation.get("notes", [])[:6]:
            print(" -", note)
    print("📴 Offline mode enabled for this process")
    print("Provider network requests: blocked")
    print(f"Cached predictions: {status['cached_matches']}" +
          (f" (age {status['cache_age_hours']:.1f}h; may be stale)" if status["cache_age_hours"] is not None else ""))
    print(f"Local football history: {status['football_history_rows']} rows")
    print(f"OpenFootball cache files: {status['openfootball_cache_files']}")
    if status.get("statistics_source"):
        print(f"Prediction statistics: {status['statistics_source']}")
    if status.get("offline_fallback"):
        print("Cached picks are shown only as a stale fallback; no new football model output was generated without usable local OpenFootball results.")
    if status["cached_matches"]:
        cached = engine.upcoming_matches()
        print(f"\nCached prediction briefs (showing up to 10 of {len(cached)}):")
        _print_cached_matches(cached)
        print("Football only: python main.py football --offline")
        print("Odds tickets: python main.py odds 10 --offline")
    else:
        print("No cached predictions. Without data, offline mode cannot make data-backed picks;")
        print("connect once to refresh, or use the local status/backtest commands.")
    print("Telegram itself still requires internet; this command does not.")


def cmd_football():
    """Show football picks from local files, fitting OpenFootball statistics when possible."""
    import engine
    generation = engine.ensure_offline_predictions() if offline_enabled() else None
    args = [a for a in sys.argv[2:] if not a.startswith("--")]
    league = args[0].upper() if args else None
    matches = engine.upcoming_matches("football", league)
    status = engine.offline_status() if offline_enabled() else {}
    if matches and status.get("offline_fallback"):
        print("Showing stale cached picks only; no new offline football model output was generated.")
    if not matches:
        if offline_enabled():
            print("No data-backed offline football predictions are available.")
            print("An online refresh is needed once to populate the OpenFootball cache; otherwise check that the local cache has usable results and timed fixtures.")
            if generation:
                for note in generation.get("notes", [])[:6]:
                    print(" -", note)
        else:
            print("No upcoming football predictions. Run: python main.py refresh")
        return
    label = f"⚽ Football predictions ({league})" if league else "⚽ Football predictions"
    if offline_enabled():
        label += " - OFFLINE CACHE"
    print(label)
    _print_cached_matches(matches)


def cmd_results():
    import engine
    import sources as src
    args = [a for a in sys.argv[2:] if not a.startswith("--")]
    fetch = "--fetch" in sys.argv[2:]
    league = args[0].upper() if args else None
    if fetch:
        if not league:
            print("Usage: python main.py results --fetch PL")
            return
        if offline_enabled():
            print("Offline mode: live fetch is disabled. Use: python main.py results PL --offline")
            return
        df, err = src.espn_results_for(league, days=ESPN_RESULTS_DAYS)
        rows = df.dropna(subset=["home_goals", "away_goals"]).sort_values("kickoff", ascending=False)
        if rows.empty:
            print(err or f"No finished ESPN matches for {league} in the last {ESPN_RESULTS_DAYS} days.")
            return
        if err:
            print(f"Warning: {err}")
        print(f"Latest {league} results (ESPN, last {ESPN_RESULTS_DAYS} days):")
        for r in rows.itertuples():
            print(f"  {str(r.kickoff)[:10]}  {r.home_team} {r.home_goals}-{r.away_goals} {r.away_team}")
        return
    rows = engine.latest_results(league, days=7, limit=40)
    if not rows:
        print("No results stored yet. Run: python main.py refresh")
        return
    print(f"Latest stored results{f' for {league}' if league else ''}:")
    for r in rows:
        print(f"  {r['date']}  {r['home']} {r['home_goals']}-{r['away_goals']} {r['away']}  ({r['league']})")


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
    generation = engine.ensure_offline_predictions() if offline_enabled() else None
    target = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 10
    if target not in ODDS_RANGES:
        print(f"Choose one of {ODDS_RANGES}")
        return
    if engine.load_picks() is None:
        if offline_enabled():
            print("No data-backed predictions are available offline. Populate the local OpenFootball cache with an online refresh or check the local data files.")
        else:
            print("No predictions yet. Run: python main.py refresh")
        return
    if offline_enabled():
        if generation and not generation.get("generated"):
            for note in generation.get("notes", [])[:6]:
                print(" -", note)
        elif engine.offline_status().get("offline_fallback"):
            print("Using stale cached picks only; no new offline football model output was generated.")
    print(fmt_tickets(build_tickets(target), target))


def cmd_bot():
    from telegram_bot import run_bot
    run_bot()


def cmd_daily():
    from scheduler import run_scheduler
    run_scheduler()


def cmd_daily_once():
    from scheduler import daily_job
    daily_job()


COMMANDS = {"check": cmd_check, "refresh": cmd_refresh, "backtest": cmd_backtest, "tune": cmd_tune,
            "settle": cmd_settle, "performance": cmd_performance, "offline": cmd_offline,
            "football": cmd_football, "results": cmd_results,
            "corners": cmd_corners, "find": cmd_find, "odds": cmd_odds, "bot": cmd_bot,
            "daily": cmd_daily, "daily-once": cmd_daily_once}

if __name__ == "__main__":
    if "--offline" in sys.argv[1:]:
        os.environ["OFFLINE_MODE"] = "1"
        sys.argv = [sys.argv[0]] + [arg for arg in sys.argv[1:] if arg != "--offline"]
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(1)
    _setup_logging()
    COMMANDS[sys.argv[1]]()
