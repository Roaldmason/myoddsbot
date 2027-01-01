# Running MyOddsBot automatically for free (no laptop, no credit card)

This repo includes a **GitHub Actions** workflow, `.github/workflows/daily-picks.yml`,
that runs the daily prediction job on GitHub's servers at **08:00 UTC (08:00 Accra)**
every day. Public repositories get unlimited free GitHub Actions minutes on standard
runners and no credit card is required.

Every run does the same work as `python main.py daily`, once, then exits:

1. `engine.refresh()` — imports the latest scores, backfills previous + current season
   history for all football leagues (including SAPL, SCO, ECH), rebuilds predictions.
2. `settle.settle()` — grades previously published picks against new results.
3. Sends **today's strongest picks + a 10-odds ticket** to your Telegram channel and/or
   chat IDs.
4. Commits the updated `data/` files back to the repository, so history accumulates and
   the daily commit keeps the repository active (GitHub disables scheduled workflows in
   public repositories after 60 days of no activity).

> **What this does NOT do:** interactive Telegram commands (`/football`, `/match`,
> `/odds`, `/refresh`, `/status`). Those require an always-on polling process, e.g. a
> VM (Oracle Cloud) or a Raspberry Pi / always-on computer at home.

## 1. Get your Telegram IDs

**Bot token**
1. In Telegram, message [@BotFather](https://t.me/BotFather) with `/newbot` (or
   `/token` if you already have a bot).
2. Copy the token, e.g. `123456789:AAH...`.

**Your own chat ID (optional, for direct messages)**
1. Message [@userinfobot](https://t.me/userinfobot) — it replies with your numeric `Id`.
2. Send `/start` to your bot first so the bot is allowed to message you.

**A channel ID (recommended)**
1. Create a Telegram channel and add your bot as an administrator with **Post Messages**
   permission.
2. Forward any message from that channel to [@getmyid_bot](https://t.me/getmyid_bot)
   (or [@RawDataBot](https://t.me/RawDataBot)) and copy the **Forwarded from chat ID**,
   which looks like `-1001234567890`. Include the `-100` prefix.

## 2. Add GitHub Actions secrets

In your GitHub repository:

**Settings → Secrets and variables → Actions → New repository secret**

| Secret | Required? | Value |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | **Yes** | Bot token from BotFather |
| `TELEGRAM_CHANNEL_ID` | Recommended | Channel ID, e.g. `-1001234567890` |
| `TELEGRAM_SUBSCRIBERS` | Optional | Comma-separated chat IDs to receive the daily push, e.g. `123456789,987654321` |
| `ADMIN_CHAT_IDS` | Optional | Comma-separated admin chat IDs |
| `ODDS_API_KEY` | Optional | The Odds API key for bookmaker prices |
| `APISPORTS_KEY` | Optional | API-Football key (corners, extra leagues) |
| `FOOTBALL_DATA_KEY` | Optional | football-data.org key |
| `BALLDONTLIE_KEY` | Optional | balldontlie key (NBA) |

Only `TELEGRAM_BOT_TOKEN` plus at least one target (`TELEGRAM_CHANNEL_ID` or
`TELEGRAM_SUBSCRIBERS`) are needed. Football fixtures, results and two-season history
work with **no API keys** via OpenFootball and ESPN.

**Never paste secrets into the workflow file or commit them.** GitHub masks secret
values in logs automatically.

## 3. Enable and test

1. Open the **Actions** tab in the repo → click **I understand my workflows, go ahead
   and enable them** (first time only).
2. Select the **Daily picks** workflow → **Run workflow** → **Run workflow** (manual
   trigger `workflow_dispatch`). This lets you test immediately without waiting for 08:00.
3. Wait a few minutes (first run is slower because it backfills two seasons of ESPN data),
   then check:
   - the run log under **Actions → Daily picks** for errors,
   - your Telegram channel/chat for the picks message and ticket,
   - a new commit `chore: daily data refresh [skip ci]` on `main` with updated `data/`.

From then on it runs automatically every day at 08:00 UTC with your laptop closed.

## 4. Change the time or turn it off

Edit `.github/workflows/daily-picks.yml`:

- Time: change `cron: '0 8 * * *'` (UTC). Examples: `'0 6 * * *'` = 06:00 UTC/Accra;
  `'0 20 * * *'` = 20:00 UTC (23:00 Accra, if your local time is UTC+3).
- Pause: **Actions → Daily picks → Disable workflow**, or delete the `schedule:` block.
- Manual one-off run on your own machine: `python main.py daily-once` (with the same
  variables in `.env`).

## 5. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `TELEGRAM_BOT_TOKEN is not set` | Add the secret (exact name, uppercase) and re-run. |
| `No Telegram target configured` | Add `TELEGRAM_CHANNEL_ID` or `TELEGRAM_SUBSCRIBERS`. |
| `Could not send to ...` in the log | Bot is not an admin of the channel, wrong channel ID, or you have not sent `/start` to the bot. |
| `failed to push some refs` | Another commit landed while the job ran; re-run the workflow (it rebases first). |
| No scheduled run at 08:00 | GitHub cron can be delayed ~5–30 minutes under load; also check **Actions → Daily picks** has not been disabled after 60 days of inactivity. The daily data commit normally prevents this. |
| Workflow fails to install packages | Check `requirements.txt`; the runner uses Python 3.11. |

## 6. If you still want interactive bot commands 24/7

- **Oracle Cloud Always Free** (ARM A1, 1–2 OCPU, 6–12 GB RAM): best full VM, but
  identity verification requires an international-capable Visa/Mastercard with 3-D
  Secure. If your Ghanaian debit card is declined, ask your bank to enable
  international online payments and 3-D Secure, or try a card with no foreign-currency
  block. Repeated failed attempts can trigger a fraud hold — wait before retrying.
- **Raspberry Pi / old always-on PC or phone (Termux)**: runs `python main.py bot` and
  `python main.py daily` at home, free, no card, no vendor verification.
- Most other "free" PaaS tiers (Koyeb, Northflank, Fly.io, Railway paid) also require a
  card; Render's free tier sleeps, has no persistent disk and no cron jobs.
