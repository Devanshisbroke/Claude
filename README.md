# Claude Pass Radar

A Telegram alert workflow for discovering publicly shared Claude Pro guest-pass URLs. It prioritizes X and Threads, then adds Reddit's weekly guest-pass thread, Bluesky, and publicly indexed Telegram channels. It extracts genuine `claude.ai/referral/<code>` URLs, removes tracking parameters, de-duplicates links, and sends a compact alert to your Telegram chat.

## Source coverage

| Priority | Source | Method | What to expect |
|---|---|---|---|
| 1 | X | Free Nitter-compatible search attempts, Bing public-index RSS, Jina Reader on public search pages, and FxTwitter per-post enrichment when an indexed X status ID is found | Best-effort only. Nitter can return 403; public X pages can require login; FxTwitter can expand a known post but its global search endpoint is currently unavailable. |
| 2 | Threads | Bing public-index RSS, Jina Reader on public search pages, optional official keyword-search API | Public indexing can lag. Official search of other people's posts requires Meta's advanced `threads_keyword_search` permission. |
| 3 | Reddit | Discover the current r/Claude weekly Guest Pass Thread and read its public page through Jina Reader | The old RSS method is no longer used. Access to Reddit pages can still be blocked or incomplete. |
| 4 | Bluesky | Public AppView search API with multiple host/route fallbacks | Currently the most consistent API-based fallback in our tests; public API availability can vary. |
| 5 | Telegram public channels | Bing public-index RSS for public `t.me` / `telegram.me` pages | Only channels/posts indexed by the search engine are discoverable. |
| — | Extra sources | Optional public RSS/Atom feeds using `EXTRA_RSS_URLS` | Feed must be publicly reachable. |

**Important coverage limit:** there is no fully free method that guarantees complete, real-time search across all public X and Threads posts. X's official post-read API is pay-per-use. Threads public keyword search is permission-gated. The bot combines public-index/search-page routes and reports source health instead of claiming that every post was searched.

## Scan frequency and notifications

- GitHub Actions attempts a scan every 5 minutes, at minutes 2, 7, 12, 17, and so on (UTC).
- The schedule is offset from the top of the hour to reduce the chance of GitHub's documented schedule delays.
- GitHub can still delay or drop scheduled events. Five minutes is the shortest supported interval, not a delivery guarantee.
- Up to **five new referral URLs** are bundled into a single Telegram message per scan. Additional newly found links remain queued for later scans, preventing a flood of individual Telegram messages.
- A post must have a parseable source timestamp no more than **60 minutes old**. Older posts and posts without a trustworthy timestamp are rejected; the scanner does not substitute the scan time for a missing post time.
- Each new canonical referral URL is opened once in an anonymous, no-cookie HTTP preflight. The bot does not log in, submit signup forms, or complete checkout. It rejects explicit expired/invalid messages and also rejects generic or inconclusive pages; only a clear guest-pass/signup page is eligible for an alert.
- One-time preflight results are saved with the deduplication state so the bot does not repeatedly open the same invitation. A valid result can be reused for up to 10 minutes if Telegram delivery needs a retry.
- A preflight cannot reserve a pass or guarantee that someone else will not redeem the last available pass before you tap it. There is no documented public Anthropic endpoint that reports remaining redemptions.
- The first scan after 24 hours sends a daily health report with per-source reachability, response details, and the number of new links found.
- If every priority X/Threads discovery route fails, the bot sends a source-outage alert, rate-limited to once every six hours.
- Telegram sends retry temporary network, HTTP 5xx, and rate-limit failures before the run is marked failed.

## Referral-link recognition

A referral link is expected to look like:

```text
https://claude.ai/referral/<referral-code>
```

The parser accepts direct URLs in text, HTML, RSS/Atom descriptions, percent-encoded text, and supported X `t.co` redirects. It rejects lookalike domains such as `notclaude.ai`, ignores tracking query parameters when constructing the canonical URL, and de-duplicates the same invitation if it appears on multiple sources.

The anonymous preflight uses a single GET to the Claude referral landing page, follows only HTTPS redirects that remain on `claude.ai`, and checks the returned page for explicit invalid/expired markers or positive guest-pass/signup language. It never supplies cookies, logs in, or submits a form. If Claude returns a login wall, challenge, generic page, HTTP error, or unclear content, the candidate is rejected rather than labelled valid. This confirms the landing page at check time only; it cannot guarantee future availability or remaining capacity.

A URL match **does not prove that a pass still has redemptions available**. Guest passes can be exhausted, withdrawn, or expire. The bot does not log into Claude, redeem the invitation, or validate anyone's eligibility. Check that Claude's checkout page explicitly shows the 7-day Pro trial before entering payment details.

## Setup

The repository already includes the Telegram bot workflow and monitor.

1. Create a bot with [@BotFather](https://t.me/BotFather), then open the bot chat and press **Start**.
2. In this repository, go to **Settings → Secrets and variables → Actions**.
3. Add these **Repository secrets**:
   - `TELEGRAM_BOT_TOKEN`: your current BotFather token. Keep it private; never commit it.
   - `TELEGRAM_CHAT_ID`: your numeric Telegram chat ID.
4. Optional:
   - `THREADS_ACCESS_TOKEN`: a Threads **User Access Token** obtained through OAuth with `threads_basic` and `threads_keyword_search`. An App ID/App Secret pair alone is not this token. Without Advanced Access approval for `threads_keyword_search`, Meta limits search to posts owned by the authenticated account.
   - `EXTRA_RSS_URLS`: extra public RSS/Atom URLs separated by commas or newlines.

### Official Threads integration checklist

1. Choose one Meta app that has the **Threads API** use case configured. Do not mix credentials from two different apps.
2. In that app's Threads use case, add `threads_basic` and `threads_keyword_search`. The first is required for account authorization; the second is required for keyword search.
3. Complete OAuth for your own Threads account and grant the requested scopes. The resulting Threads **User Access Token** is what belongs in the GitHub secret `THREADS_ACCESS_TOKEN`.
4. In Development mode, add your account as an app role / Threads Tester and accept the invitation in Threads' website permissions. This only enables testing with permitted app-role accounts.
5. To search public posts from arbitrary accounts, request and receive Advanced Access for `threads_keyword_search` through Meta App Review. Meta's published allowed-use language focuses on helping users manage their social-media presence, so approval for a standalone guest-pass discovery bot is not guaranteed.
6. Keep the App Secret private. It is not a substitute for the User Access Token. The access-token exchange is performed through the OAuth authorization-code flow; never paste the App Secret or access token into a chat or public repository.

The bot searches four phrases through the official Threads endpoint when the token is present: `claude.ai/referral`, `Claude guest pass`, `Claude Pro guest pass`, and `Claude Code guest pass`. It requests recent results and applies the one-hour source-timestamp gate before any referral URL preflight.
5. Open **Actions → Claude Pass Radar → Run workflow**. Leave **Send a Telegram test message instead of scanning** unchecked for a real scan. Check it only to test Telegram delivery.
6. Review each run's **Compile and test the monitor** step and the source-by-source diagnostic logs.

No paid API keys or external hosting are required for the current configuration. Python uses only its standard library. GitHub Actions standard runners are free for public repositories, subject to GitHub's current usage policies. Jina Reader's no-key allowance is currently limited to 20 requests per minute, so the monitor uses a small number of page reads per scan.

## Security and terms

- Never commit the Telegram token, Threads access token, or chat ID. Keep credentials in GitHub Actions repository secrets.
- The monitor passively alerts you in a private Telegram chat. It does not auto-repost codes, contact posters, mass-message people, or redeem passes.
- Anthropic's [Guest Pass Terms](https://www.anthropic.com/legal/guest-pass-terms) and [Guest Pass help page](https://support.claude.com/en/articles/13456702-claude-code-claude-cowork-and-claude-design-guest-passes) control eligibility and how invitations may be shared. Read the current terms before redeeming.

## Troubleshooting

- **No test message:** confirm you have pressed `/start` in your bot chat and both Telegram secrets are exact and current.
- **No referral alert:** a healthy scan can find no new referral links. Check the daily heartbeat and source diagnostics rather than relying on the absence of messages.
- **X has no hits:** free search instances may block automated requests; Bing indexing can lag. This is not proof that X has no relevant posts.
- **Threads reader shows a login page or tiny response:** the platform is gating public content. Apply for the official Threads keyword-search permission if you need more complete coverage.
- **Reddit reader shows a challenge page:** public Reddit reading may be blocked. The code retains the latest known weekly thread URL and attempts to rediscover the new weekly thread periodically.
- **Scheduled runs stop:** keep the workflow on the default branch and maintain repository activity. GitHub may disable scheduled workflows on inactive public repositories after a prolonged period.

## Automated checks

Every run first executes:

```bash
python -m py_compile monitor.py
python -m unittest discover -s tests -v
```
