# Offline mode

Offline mode disables **prediction-provider HTTP requests** and uses only files already in `data/`.
It does not download new fixtures, results, bookmaker prices, or Telegram messages.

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
Telegram polling and message delivery still require internet; “offline” here means the prediction
providers are offline, not that Telegram itself works without a connection.

## OpenFootball training

Saudi Pro League (`SAPL`), Scottish Premiership (`SCO`) and EFL Championship
(`ECH`) are keyless ESPN scoreboard competitions: an online refresh backfills
both the previous full season (2025-26) and the current season (2026-27) of
finished results and fetches upcoming fixtures from ESPN (month-sized scoreboard
queries for the backfill), matching the two-season history used by the other
leagues. Their history is stored in `football_history.csv` like every other
league, so offline model fitting can reuse it, but offline refresh never calls
ESPN for new data. `ESPN_BACKFILL_MONTHS` (default 6) and
`ESPN_BACKFILL_PREV_SEASON_MONTHS` (default 12) control the backfill sizes.

OpenFootball is used for PL, PD, BL1, SA, FL1, DED, and PPL. It is a keyless
public JSON source, not a drop-in football-data.org API. The importer stores
season files under `data/openfootball/` and records fetch/freshness metadata in
`data/openfootball_meta.json`; these generated files are ignored by Git.

Online refreshes download a season file when its cache is older than
`OPENFOOTBALL_CACHE_HOURS` (default 6). Valid full-time OpenFootball results are
merged into the local football history, and the existing goal model trains from
that history. The existing algorithm and market/odds blending are retained.
Empty or failed downloads never replace a good OpenFootball cache. Empty current-season
feeds or results older than `OPENFOOTBALL_STALE_DAYS` (default 3) trigger a warning and
the existing ESPN recent-results fallback where available. Champions League remains on
its existing fallback because it is not in the current OpenFootball `football.json` season directory.

## What offline refresh generates

`python main.py refresh --offline` refits football with the existing online goal-model
algorithm, using the local OpenFootball result cache and fixtures. It writes the new
predictions to **`data/offline_picks.json`**, separately from the online **`data/picks.json`**.
Offline generation does not rewrite `football_history.csv`, `meta.json`,
`openfootball_meta.json`, or the online picks cache.

The first offline football/odds or `/offline` CLI/Telegram view also generates
`offline_picks.json` when a usable local OpenFootball cache exists but no offline model
output has been generated yet.
A later online refresh makes the offline output due for regeneration; a failed or empty
online refresh does not delete the existing offline output. Use `refresh --offline` to
force regeneration explicitly.

Offline football selections are model estimates with estimated prices; no live bookmaker
lookups are performed. Cached non-football sports may remain available as a fallback.
When no usable local OpenFootball results exist, cached online picks (including football)
remain readable only as an explicitly labelled **stale online fallback**; they are not
presented as newly regenerated offline predictions. A successful OpenFootball refresh
replaces football in `offline_picks.json` with newly fitted selections. A previously
generated `offline_picks.json` may also remain readable as a stale local cache.

## What works without data

- The local CLI starts and reports status without contacting providers.
- With no local OpenFootball cache, offline mode does not generate football predictions
  and reports that data is unavailable. It deliberately does not invent picks.
- If no usable local data exists at all, there are no data-backed predictions to display.
- Cached picks, when present, remain readable as a stale fallback and are labelled accordingly.
- `python main.py offline` prints status and up to 10 cached prediction briefs. Use
  `python main.py football --offline` for football-only picks or `python main.py odds 10 --offline`
  for tickets.
- Offline viewers print the selections stored in the applicable local cache, even if they
  would be hidden by normal online display thresholds. Telegram's offline `/offline` view
  also includes up to five cached briefs; use `/football` for football-only picks.
- Local history, backtest, settlement, and stored-results commands can use files already present.

## Important limits

- Only valid full-time scores enter online football history. Fixtures without a known
  kickoff time are skipped and reported. Offline result merging is in memory only.
- Cached 3/10/20/100-odds tickets use the same heuristic ticket builder as online mode.
  Their probabilities are model estimates, and estimated odds are not evidence of betting
  value or ROI. Predictions are statistical estimates, not guarantees.
- A later online refresh is unaffected: offline mode does not write an empty `picks.json`
  or change the online cached generation time.
