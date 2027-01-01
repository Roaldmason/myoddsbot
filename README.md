# Football / Basketball / Tennis prediction bot (v2)

## Setup (Windows PowerShell)
```
pip install -r requirements.txt
copy .env.example .env        # then fill in your keys (never commit .env)
python main.py check          # tests every key and tells you what is wrong
python main.py refresh        # fetches data, builds all predictions (first run takes several minutes)
python main.py backtest       # honest accuracy test of the football model
python main.py bot            # starts the Telegram bot
```
Other commands: `python main.py football --offline` (cached football picks), `python main.py odds 10 --offline` (cached ticket), `python main.py corners` (collect corner stats),
`python main.py find "africa cup"` (look up API-Football league ids), `python main.py daily` (daily scheduler),
`python main.py daily-once` (one refresh + Telegram push, then exit).

## Free automatic hosting (no laptop, no credit card)
`.github/workflows/daily-picks.yml` runs `daily-once` every day at 08:00 UTC on GitHub Actions
and commits the refreshed `data/` back to the repo. Set `TELEGRAM_BOT_TOKEN` plus
`TELEGRAM_CHANNEL_ID` and/or `TELEGRAM_SUBSCRIBERS` as repository secrets and enable Actions.
Full step-by-step setup: **[DEPLOY.md](DEPLOY.md)**. (Interactive Telegram commands require an
always-on VM instead — see `DEPLOY.md`.)

## Telegram commands         
`/football [PL|PD|BL1|SA|FL1|DED|PPL|SAPL|SCO|ECH|CL|EL|UECL|UNL|AFCON]`, `/basketball`, `/nba`, `/euroleague`, `/tennis`,
`/match <team or player>` (every market for one game), `/odds [3|10|20|100] [football|basketball|tennis]`,                                                                                                                                                                                                                                        
`/leagues`, `/status`, `/refresh`, `/unsubscribe`.

## How predictions are made
* **Football**: Poisson goals model (attack/defence rating per team, recent matches weigh more) fitted on real results from both the previous and current season for every league.
  Every market is then calculated exactly from the two expected-goal values: 1X2, double chance, draw no bet,
  over/under 0.5-3.5, GG/NG, team over 1.5, win either half, 1st-half markets, and "level at 5 / 10 minutes".
  Where bookmaker prices exist the model is blended 60/40 with the de-vigged consensus.
* **Competitions without free results data** (Nations League, Europa, Conference, AFCON when the API plan blocks them):
  expected goals are derived from bookmaker consensus ("market" label). Accuracy = the bookmakers', not better.
* **Corners**: switched off until `corner_stats.csv` holds 200 matches (`python main.py corners` adds ~40/day from API-Football).
* **NBA**: ridge ratings for margin and total from balldontlie results, blended with market. **EuroLeague**: bookmaker consensus only.
* **Tennis**: Elo seeded from ranking points and updated from ESPN results; sets markets derived from the match probability.
* **Odds ranges**: a search picks one leg per match so the combined odds land on the target with the highest combined probability.
  Real bookmaker prices are used when available; otherwise prices are *estimated* from the probability and marked "est.".

## OpenFootball JSON (keyless, personal use)

PL, PD/La Liga, BL1, SA, FL1, DED, and PPL use OpenFootball's public season
JSON instead of requiring a football-data.org key. `SEASON=2026` selects the
`2026-27` directory. Saudi Pro League (`SAPL`, `ksa.1`), Scottish
Premiership (`SCO`, `sco.1`) and EFL Championship (`ECH`, `eng.2`) use ESPN's
keyless public scoreboard for both fixtures and season results, and can be blended
with `soccer_saudi_arabia_pro_league`, `soccer_spl` and `soccer_efl_champ` prices
from The Odds API. All competitions load previous-season (2025-26) and current-season
(2026-27) results for the goals model. Champions League and the other uncovered competitions keep
their existing football-data.org/API-Football/ESPN/Odds API fallbacks; OpenFootball
is not silently substituted for them.

The source is a JSON object whose `matches` list contains entries like:

```json
{
  "round": "Matchday 1",
  "date": "2026-08-15",
  "time": "20:00",
  "team1": "Example Home FC",
  "team2": "Example Away FC",
  "score": {"ht": [1, 0], "ft": [2, 1]}
}
```

* `team1` and `team2` are the home and away names. `date` is the match date;
  optional `time` is the league-local kickoff time.
* `score` may be an object with `ft`/`ht` arrays (for example `{"ft":[2,1],
  "ht":[1,0]}`) or a two-element full-time array such as `[2,1]`. Only a valid
  `ft`/array score is a completed result. `ht` alone, a missing/null score, and
  postponed matches are not added to result history.
* Fixtures need a known date and time. Local league times are converted to UTC;
  fixtures without a usable time are skipped and reported rather than assigned
  an invented kickoff.

**Data flow:** downloaded JSON → nonempty local cache in `data/openfootball/` →
normalization in `openfootball.py` → `sources.py` result/fixture rows →
`football_history.csv` for the goals model and `picks.json` for predictions.
Fixture identities are deterministic from competition, season, date, round, and teams.
Cache age and latest finished-result dates are checked; stale or empty feeds
produce warnings and the declared fallback. Generated cache files are ignored by
Git. See `OFFLINE.md` for offline behavior and `OPENFOOTBALL_CACHE_HOURS` /
`OPENFOOTBALL_STALE_DAYS` settings.

## Known limits
* The football model beats a no-skill guess on win/draw/loss but showed no edge on Over 2.5 or GG/NG in the last backtest (one season of data).
* Odds-range tickets use model estimates when live prices are unavailable; they are not guarantees of profit or success.
* Free APIs are slow and capped; the bot caches everything. Odds API: 500 credits/month, refreshed at most every 24h per sport.
* Sportybet prices are not available from these APIs unless the Odds API lists it for your region (`PREFERRED_BOOKMAKERS`).
* `tests/test_offline.py` checks the logic with fake API responses. Live API field names were written from the providers' docs and
  have not been run against the real services - `python main.py check` and `bot.log` will show any mismatch.
