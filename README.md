# Claude Pass Radar

A private-to-you Telegram alert workflow for discovering publicly shared Claude Pro guest-pass URLs. It searches X and Threads first, then public/community sources, extracts genuine `claude.ai/referral/<code>` URLs, removes tracking parameters, de-duplicates links, and sends alerts to your Telegram chat.

## What it monitors

| Source | Method | Important limitation |
|---|---|---|
| X | Free Nitter-compatible search instances, Bing public-index RSS, and Jina Reader of public search pages | Free Nitter search results may be cached or community-limited. X does not provide a free public-post search API; its official API is paid. |
| Threads | Bing public-index RSS and Jina Reader of public search pages | Search-engine indexing can lag. Official public keyword search requires Meta app permissions/approval. |
| Reddit | Finds the current r/Claude weekly Guest Pass Thread and reads the public thread through Jina Reader | Reddit discontinued its old RSS route; this monitors the weekly thread, not all Reddit. |
| Bluesky | Public AppView search API, with endpoint/route fallbacks | Public API availability and rate limits can vary. |
| Extra sources | Optional RSS/Atom feeds via `EXTRA_RSS_URLS` | Feed must be publicly accessible. |

**Honest coverage note:** no fully free method gives guaranteed, complete, real-time search across all public X and Threads posts. The official X post-read API is pay-per-use (currently priced per post read); Threads public keyword search is permission-gated. This project therefore combines free public-index/search-page routes and reports which sources actually responded. It does not claim that a successful GitHub run means every post on X or Threads was searched.

## How often it runs

- GitHub Actions tries to run every 5 minutes, at minutes 2, 7, 12, 17, and so on (UTC).
- The offset avoids starting exactly at the top of the hour, when GitHub documents higher schedule load.
- GitHub schedules can still be delayed or dropped; 5 minutes is the shortest supported interval, not a delivery guarantee.
- The first scan after 24 hours sends a Telegram health report showing per-source reachability and referral counts.
- If all the priority X/Threads routes fail, the bot sends a source-outage alert (rate-limited to once every 6 hours).

## Alert rules

The scanner alerts only when it sees a URL matching:

```text
https://claude.ai/referral/<referral-code>
```

It canonicalizes the link by dropping tracking query parameters, preserves the originating post/search URL where available, groups matches across sources, and sends each unique referral URL once. Previously sent links are saved in `data/seen.json`.

A URL match **does not prove that the invitation still has redemptions available**. Guest passes can expire or be exhausted; the bot does not log into Claude, redeem the invitation, or test a user's eligibility. Verify the offer on Claude before entering payment details.

## Setup

This repository is already wired for the Telegram bot and scheduled workflow.

1. Create a bot with [@BotFather](https://t.me/BotFather), then open the bot chat and press **Start**.
2. In this repository, open **Settings → Secrets and variables → Actions**.
3. Add these **Repository secrets**:
   - `TELEGRAM_BOT_TOKEN`: the current BotFather token. Keep it private and never commit it.
   - `TELEGRAM_CHAT_ID`: your numeric Telegram chat ID.
4. Optionally add:
   - `THREADS_ACCESS_TOKEN`: an approved Meta Threads access token with public `threads_keyword_search` permission. Without the permission, this source is not available for searching other people's public posts.
   - `EXTRA_RSS_URLS`: extra public RSS/Atom URLs separated by commas or newlines.
5. Open **Actions → Claude Pass Radar → Run workflow**. Leave **Send a Telegram test message instead of scanning** unchecked for a real scan. Check it only to test Telegram delivery.
6. Inspect the job logs for a source-by-source diagnostic summary.

No paid API keys or external hosting are required for the current configuration. Python uses only its standard library. GitHub Actions standard runners are free for public repositories, subject to GitHub's current usage policies. Jina Reader's keyless allowance is limited (currently 20 requests per minute), so the monitor intentionally makes only a small number of requests per scan.

## Security and terms

- Never commit your Telegram token, access tokens, or chat ID. Use GitHub Actions repository secrets.
- This is a passive private alert tool. It does not auto-repost referral codes, contact posters, mass-message people, or redeem passes.
- Anthropic's Guest Pass Terms govern who may send and redeem invitations. Read the current [Guest Pass Terms](https://www.anthropic.com/legal/guest-pass-terms) and [Guest Pass help page](https://support.claude.com/en/articles/13456702-claude-code-claude-cowork-and-claude-design-guest-passes) before redeeming. Eligibility and offer conditions may change.

## Troubleshooting

- **No test notification:** make sure you sent `/start` to your bot and that both Telegram secrets are exact and current.
- **No referral alert:** check the latest daily heartbeat and Actions logs. A scan can successfully find no links, or one or more source pages may be blocked or unavailable.
- **X has no hits:** free search instances can be cached/limited and Bing indexing can lag; this is not proof that X has no posts.
- **Threads API is unavailable:** Meta's public keyword-search permission is optional; the bot falls back to public-index/search-page routes.
- **Scheduled runs stop:** confirm the workflow remains on the default branch and that repository Actions are enabled. GitHub may disable scheduled workflows on inactive public repositories after a prolonged period without repository activity.

## Development checks

Every run first executes:

```bash
python -m py_compile monitor.py
python -m unittest discover -s tests -v
```
