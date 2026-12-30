# Offline mode

Offline mode disables **prediction-provider HTTP requests** and uses only files already in `data/`.
It does not download new fixtures, results, or bookmaker prices.

## Use it

Linux/macOS:

```bash
python main.py offline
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
- Local history, backtest, settlement, and stored-results commands can use files already present.
- With no `picks.json` or history, offline mode reports that no data-backed predictions are available. It deliberately does not invent picks.

## Important limits

- Telegram polling and message delivery still require internet. “Offline” here means the prediction providers are offline, not that Telegram itself works without a connection.
- Cached 3/10/20/100-odds tickets use the same heuristic ticket builder as online mode. Their probabilities are model estimates, and estimated odds are not evidence of betting value or ROI.
- A later online refresh is unaffected: offline mode does not write an empty `picks.json` or change the cached generation time.
