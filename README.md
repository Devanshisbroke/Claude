# Claude Pass Radar

A free Telegram alert bot that searches public sources for Claude Pro guest-pass links and sends a message when it discovers a new referral URL.

## Sources

- **X:** Bing public search RSS for posts indexed from x.com and twitter.com.
- **Threads:** Bing public search RSS for threads.com and threads.net.
- **Reddit:** public search RSS.
- **Bluesky:** public search endpoint.
- **Optional:** official Threads keyword-search API, if Meta grants the required permission; arbitrary RSS feeds can also be added.

X and Threads coverage depends on search-engine indexing. This is not a complete live feed, and GitHub may delay scheduled jobs. Five-minute scans are best-effort, not guaranteed instant delivery.

## Free setup

1. Add the files in this repository to a **public** GitHub repository.
2. Create a Telegram bot with [@BotFather](https://t.me/BotFather), then open it and press **Start**.
3. Obtain your numeric Telegram chat ID. One way is to send /start to the bot and check `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in your browser. Keep the token private.
4. In GitHub, open **Settings → Secrets and variables → Actions** and add:
   - `TELEGRAM_BOT_TOKEN`: your BotFather token.
   - `TELEGRAM_CHAT_ID`: your numeric Telegram chat ID.
5. Open **Actions → Claude Pass Radar → Run workflow**. First select the test-notification option; after the test arrives, run it again with the option off to scan.
6. The workflow then runs every five minutes.

The project uses Python's standard library only. GitHub-hosted standard runners are free for public repositories. No paid X API is used.

## Optional configuration

- `THREADS_ACCESS_TOKEN`: access token for an approved Threads API app with public keyword-search permission. This is not required for the public-index search.
- `EXTRA_RSS_URLS`: extra RSS/Atom feed URLs, separated by newlines or commas.

## Alerts and limitations

The monitor only alerts on URLs matching `https://claude.ai/referral/<code>`. A detected URL is not proof that the guest pass still has unused slots. The script does not sign in, redeem, or validate invitations. Check the offer displayed by Claude before proceeding. Guest-pass eligibility and redemption conditions are controlled by Anthropic and may change.

The monitor records sent referral URLs in `data/seen.json` to avoid duplicate notifications. GitHub Actions needs permission to write repository contents so it can update this file.

## Security

Never commit Telegram tokens or chat IDs. Store them only as GitHub Actions repository secrets. Since this repository is public, its source code and deduplication state are visible to everyone.

## Troubleshooting

- **No test message:** check that you pressed Start on the bot and that both secrets are correct.
- **No referrals found:** public search indexing is incomplete and can lag; no match does not prove no invite exists.
- **Workflow missing:** confirm `.github/workflows/monitor.yml` is on the default branch and Actions are enabled.
