# Claude Pass Radar 🔭

A free Telegram alert bot that looks for publicly shared Claude Pro guest-pass URLs (`https://claude.ai/referral/...`) and alerts you when it finds a new one.

## What it monitors

| Priority | Source | Method | Notes |
|---|---|---|---|
| 1 | X | Bing public search RSS | Best-effort: depends on search-engine indexing; not a complete live X firehose. |
| 1 | Threads | Bing public search RSS | Searches both `threads.com` and `threads.net`; indexing can lag. |
| 2 | Reddit | Public RSS search | No API key required. |
| 2 | Bluesky | Public AppView search endpoint | No account or API key required. |
| Optional | Threads | Official Meta keyword-search API | Requires a Meta app, an access token, and approval for `threads_keyword_search` to search public posts. |
| Optional | Any RSS/Atom feed | `EXTRA_RSS_URLS` secret | Add one or more feed URLs, separated by newlines or commas. |

The scheduled workflow runs every five minutes. GitHub may delay scheduled jobs, and search engines do not index every post immediately, so this is near-real-time best effort—not a guaranteed instant alert system.

## Cost

- Python standard library only; no package/API subscription required.
- GitHub Actions standard runners are free for public repositories.
- Telegram Bot API is free for this use.
- No paid X API is used. X's official API charges for reads.
- Do not turn on paid GitHub runners or add paid search providers if you want to keep it at ₹0.

**Privacy trade-off:** use a public GitHub repository to keep standard Actions runners free. The source code and deduplication list will be public; the Telegram token and chat ID must be stored only as GitHub Actions secrets. Never put tokens in source files or commit them.

## Setup (about 10 minutes)

### 1. Create your Telegram bot

1. Open Telegram and message [@BotFather](https://t.me/BotFather).
2. Send `/newbot`, choose a display name, then choose a username ending in `bot`.
3. BotFather gives you a token. Copy it privately. **Do not post it in this repository or send it to anyone.**
4. Open your new bot and press **Start** (or send `/start`).

### 2. Get your Telegram chat ID

Open this URL in your browser, replacing `YOUR_TOKEN` with the token from BotFather:

`https://api.telegram.org/botYOUR_TOKEN/getUpdates`

Find the latest update containing your `/start` message. The number at `message.chat.id` is your chat ID. For a personal chat it is usually a positive integer. Keep it private too.

If `result` is empty, send `/start` to your bot once more and refresh the URL.

### 3. Create a public GitHub repository

1. Open [GitHub → New repository](https://github.com/new).
2. Name it `claude-pass-radar`.
3. Choose **Public** (this is what makes standard GitHub-hosted Actions runners free).
4. Do not add a README, license, or `.gitignore` during creation; this ZIP already contains them.
5. Upload the contents of this ZIP to the repository's default branch (usually `main`). Keep the `.github/workflows/monitor.yml` path intact. On Windows, turn on **View → Show → Hidden items** before copying the extracted files, otherwise the `.github` folder may be missed. The workflow file is essential.

### 4. Add the two required GitHub secrets

In your repository, open **Settings → Secrets and variables → Actions → New repository secret**.

Create:

| Secret name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Token from BotFather |
| `TELEGRAM_CHAT_ID` | Your Telegram chat ID |

Optional secrets:

| Secret name | Use |
|---|---|
| `THREADS_ACCESS_TOKEN` | Official Threads API token after Meta approves `threads_keyword_search` for public search. This is optional; the bot works without it. |
| `EXTRA_RSS_URLS` | Additional RSS/Atom feed URLs, one per line or comma-separated. |

### 5. Enable and test the workflow

1. Open the repository's **Actions** tab and enable workflows if GitHub prompts you.
2. Select **Claude Pass Radar** → **Run workflow**.
3. For your first run, tick **Send a Telegram test message instead of scanning**, then click **Run workflow**. You should receive a connection test in Telegram.
4. Run it again with that box unticked to perform a real scan. A clean scan with no matches will say `No new referral URLs.`
5. When it finds a new `claude.ai/referral/...` URL, it sends a Telegram alert and records the URL in `data/seen.json` so it won't repeat it.

The first scheduled run may take a few minutes. The workflow runs every five minutes after that.

## Optional: official Threads search

Meta's current API docs describe `GET https://graph.threads.com/v1.0/keyword_search`. It requires `threads_basic` and `threads_keyword_search`. Without advanced approval for `threads_keyword_search`, the endpoint only searches posts owned by the authenticated account. If you get public-search approval, add the access token as the `THREADS_ACCESS_TOKEN` secret. This is an optional enhancement, not required for setup.

## Alerts and safety

- The bot only alerts on links matching the `claude.ai/referral/<code>` pattern.
- A detected link is **not** proof that the invite still has unused slots. The bot does not sign in, redeem, or test referrals.
- Use the link promptly, and check that Claude itself displays a seven-day Pro guest pass before entering payment details.
- Guest passes can be exhausted or revoked. Their conditions are controlled by Anthropic and may change.
- If the trial signup asks for a payment method, check the displayed renewal date and cancel before the trial ends if you do not want a paid subscription.

## Troubleshooting

- **No Telegram message:** make sure you pressed Start on your bot and the chat ID is correct. Check the workflow logs for Telegram API errors.
- **No search results:** search-engine indexing is imperfect. This does not mean there are no referral posts. Try adding other trusted public RSS feeds in `EXTRA_RSS_URLS`.
- **Workflow not running:** ensure the workflow file is on the repository's default branch, Actions are enabled, and the repository has not had scheduled workflows disabled due to inactivity.
- **Duplicate alert after a failed push:** the state file is committed back to the default branch after each run. Check whether the last workflow step completed successfully.

## Local test

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in your environment and run:

```bash
python monitor.py
```

No dependencies need to be installed.
