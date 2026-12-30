# Offline mode

Offline mode disables **prediction-provider HTTP requests** and uses only files already in `data/`.
It does not download new fixtures, results, or bookmaker prices.

git add .
git commit -m.
 git pull
Linux/macOS:

```bash
python main.py offline
python main.py football --offline
python main.py football PL --offline
python main.py refresh --offline
python main.py odds 10 --offline
python main.py results PL --offline
```

Or set the environment variable for a whole process:

```bash
OFFLINE_MODE=1 python main.py bot
```

Windows PowerShell:

```powershell
$env:OFFLINE_MODE="1"
python main.py offline
```

The Telegram app also has `/offline` and an **Offline** button for local cache/status information.

## What works without data

- The local CLI starts and reports status without contacting providers.
- `data/picks.json`, when present, remains readable as a cached prediction set. Cached picks are labelled as potentially stale.
- `python main.py offline` prints up to 10 cached prediction briefs as well as status. Use `python main.py football --offline` for football-only picks or `python main.py odds 10 --offline` for tickets.
- Offline viewers print the selections stored in `picks.json`, even if they would be hidden by normal online display thresholds. Telegram's offline `/offline` view also includes up to five cached briefs; use `/football` for football-only picks.
- Local history, backtest, settlement, and stored-results commands can use files already present.
- With no `picks.json` or history, offline mode reports that no data-backed predictions are available. It deliberately does not invent picks.

## OpenFootball cache

OpenFootball is used for PL, PD, BL1, SA, FL1, DED, and PPL. It is a keyless
public JSON source, not a drop-in football-data.org API. The importer stores
season files under `data/openfootball/` and records fetch/freshness metadata in
`data/openfootball_meta.json`; these generated files are ignored by Git.

Online refreshes download a season file when its cache is older than
`OPENFOOTBALL_CACHE_HOURS` (default 6). Offline refreshes use any nonempty local
cache without making an HTTP request. If no cache exists, offline mode reports
that data is unavailable rather than inventing predictions. Empty or failed
downloads never replace a good cache.

Only valid full-time scores enter `football_history.csv`. Fixtures without a
known kickoff time are skipped and reported. Empty current-season feeds or results
older than `OPENFOOTBALL_STALE_DAYS` (default 3) trigger a warning and the ESPN
recent-results fallback. Champions League remains on its existing fallback because it is not in
the current OpenFootball `football.json` season directory.

## Important limits

- Telegram polling and message delivery still require internet. “Offline” here means the prediction providers are offline, not that Telegram itself works without a connection.
- Cached 3/10/20/100-odds tickets use the same heuristic ticket builder as online mode. Their probabilities are model estimates, and estimated odds are not evidence of betting value or ROI.
- A later online refresh is unaffected: offline mode does not write an empty `picks.json` or change the cached generation time.
