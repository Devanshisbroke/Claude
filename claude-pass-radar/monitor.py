#!/usr/bin/env python3
"""Claude Pass Radar: free, scheduled public-source monitor for Claude guest passes.

Uses only Python's standard library. Sources:
- X + Threads public search-engine RSS (best-effort indexing, not official APIs)
- Reddit public RSS search
- Bluesky public app-view search API
- Optional official Threads keyword search API (requires Meta app review)
- Optional arbitrary RSS feeds via EXTRA_RSS_URLS
"""

from __future__ import annotations

import email.utils
import html
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "seen.json"
USER_AGENT = "ClaudePassRadar/1.0 (+https://github.com; public-feed monitor)"
TIMEOUT_SECONDS = 20
MAX_FEED_BYTES = 4 * 1024 * 1024
MAX_STATE_ITEMS = 5000

# This matches the official Claude referral URL shape, not arbitrary Claude links.
REFERRAL_RE = re.compile(
    r"(?i)(?:https?://)?(?:www\.)?claude\.ai/referral/([A-Za-z0-9_-]{5,})"
)
URL_END_TRIM = ".,;:!?)]}>\"'"

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
log = logging.getLogger("claude-pass-radar")


@dataclass
class Hit:
    referral_url: str
    source_name: str
    source_url: str
    title: str
    excerpt: str
    published: str = ""


class TextExtractor(HTMLParser):
    """Extract readable text and hrefs from RSS descriptions/snippets."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if key.lower() in {"href", "content"} and value:
                self.parts.append(value)

    def handle_entityref(self, name: str) -> None:
        self.parts.append(html.unescape(f"&{name};"))


def clean_text(value: str) -> str:
    parser = TextExtractor()
    try:
        parser.feed(value or "")
        parser.close()
        text = " ".join(parser.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def normalise_referral(raw: str) -> str | None:
    value = html.unescape(raw.strip()).rstrip(URL_END_TRIM)
    match = REFERRAL_RE.search(value)
    if not match:
        return None
    # Keep only the canonical path. Tracking query strings are unnecessary for redemption.
    return f"https://claude.ai/referral/{match.group(1)}"


def extract_referrals(*values: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = html.unescape(value or "")
        for match in REFERRAL_RE.finditer(text):
            url = normalise_referral(match.group(0))
            if url and url not in seen:
                seen.add(url)
                found.append(url)
    return found


def http_get(url: str, *, headers: dict[str, str] | None = None, max_bytes: int = MAX_FEED_BYTES) -> bytes:
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, text/xml, */*"}
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
        data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f"Response exceeded {max_bytes} bytes")
        return data


def first_child_text(node: ET.Element, names: set[str]) -> str:
    for child in node.iter():
        tag = child.tag.rsplit("}", 1)[-1].lower()
        if tag in names and child.text:
            return child.text.strip()
    return ""


def parse_rss_items(xml_bytes: bytes, source_name: str) -> list[Hit]:
    """Parse RSS 2.0 and Atom feeds into candidate referral hits."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"Feed XML could not be parsed: {exc}") from exc

    hits: list[Hit] = []
    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1].lower()
        if tag not in {"item", "entry"}:
            continue

        title = first_child_text(item, {"title"})
        description = first_child_text(item, {"description", "summary", "content", "encoded"})
        source_url = first_child_text(item, {"link", "guid", "id"})
        # Atom uses href attributes instead of link text.
        if not source_url:
            for child in item:
                if child.tag.rsplit("}", 1)[-1].lower() == "link":
                    source_url = child.attrib.get("href", "")
                    if source_url:
                        break
        published = first_child_text(item, {"pubdate", "published", "updated", "date"})
        raw_text = " ".join([title, description, source_url])
        for referral in extract_referrals(raw_text):
            hits.append(Hit(
                referral_url=referral,
                source_name=source_name,
                source_url=source_url,
                title=clean_text(title)[:350] or "Claude guest-pass mention",
                excerpt=clean_text(description)[:700],
                published=published,
            ))
    return hits


def bing_rss_url(query: str) -> str:
    params = urllib.parse.urlencode({"q": query, "format": "rss", "setmkt": "en-IN"})
    return f"https://www.bing.com/search?{params}"


def fetch_rss(url: str, source_name: str) -> list[Hit]:
    try:
        return parse_rss_items(http_get(url), source_name)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        log.warning("%s feed unavailable: %s", source_name, exc)
        return []


def fetch_bluesky() -> list[Hit]:
    """Search the public Bluesky AppView API; no account or API key required."""
    query = '"claude.ai/referral"'
    params = urllib.parse.urlencode({"q": query, "sort": "latest", "limit": "100"})
    url = f"https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts?{params}"
    try:
        payload = json.loads(http_get(url, headers={"Accept": "application/json"}, max_bytes=2 * 1024 * 1024))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError) as exc:
        log.warning("Bluesky search unavailable: %s", exc)
        return []

    hits: list[Hit] = []
    for post in payload.get("posts", []):
        record = post.get("record", {})
        text_value = record.get("text", "")
        urls = extract_referrals(text_value)
        if not urls:
            continue
        author = post.get("author", {})
        handle = author.get("handle", "unknown")
        uri = post.get("uri", "")
        post_id = uri.rsplit("/", 1)[-1]
        source_url = f"https://bsky.app/profile/{handle}/post/{post_id}" if post_id else "https://bsky.app"
        hits.extend(Hit(u, "Bluesky", source_url, f"Post by @{handle}", clean_text(text_value)[:700], record.get("createdAt", "")) for u in urls)
    return hits


def fetch_threads_api() -> list[Hit]:
    """Optional official Threads keyword search. Requires Meta-reviewed permission.

    Set THREADS_ACCESS_TOKEN only after granting threads_basic and the approved
    threads_keyword_search permission to your Meta app. Without advanced access,
    Meta limits public search to the authenticated account's own posts.
    """
    token = os.getenv("THREADS_ACCESS_TOKEN", "").strip()
    if not token:
        return []

    params = urllib.parse.urlencode({
        "q": "claude.ai/referral",
        "search_type": "RECENT",
        "limit": "100",
        "fields": "id,text,permalink,timestamp,username",
        "access_token": token,
    })
    url = f"https://graph.threads.com/v1.0/keyword_search?{params}"
    try:
        payload = json.loads(http_get(url, headers={"Accept": "application/json"}, max_bytes=3 * 1024 * 1024))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError) as exc:
        log.warning("Official Threads search unavailable: %s", exc)
        return []

    hits: list[Hit] = []
    for post in payload.get("data", []):
        text_value = post.get("text", "")
        hits.extend(Hit(
            referral_url=ref,
            source_name="Threads (official API)",
            source_url=post.get("permalink", "https://www.threads.com"),
            title=f"Thread by @{post.get('username', 'unknown')}",
            excerpt=clean_text(text_value)[:700],
            published=post.get("timestamp", ""),
        ) for ref in extract_referrals(text_value))
    return hits


def collect_hits() -> list[Hit]:
    # The two priority platform queries are separate so the search engine can rank each domain.
    x_query = '(site:x.com OR site:twitter.com) ("claude.ai/referral" OR "Claude guest pass" OR "Claude Pro free week")'
    threads_query = '(site:threads.com OR site:threads.net) ("claude.ai/referral" OR "Claude guest pass" OR "Claude Pro free week")'

    hits: list[Hit] = []
    hits.extend(fetch_rss(bing_rss_url(x_query), "X (public search index)"))
    hits.extend(fetch_rss(bing_rss_url(threads_query), "Threads (public search index)"))

    # Extra public discovery sources; all are free to query without credentials.
    reddit_url = "https://www.reddit.com/search.rss?" + urllib.parse.urlencode({
        "q": '"claude.ai/referral" OR "Claude guest pass"', "sort": "new", "t": "day"
    })
    hits.extend(fetch_rss(reddit_url, "Reddit"))
    hits.extend(fetch_bluesky())
    hits.extend(fetch_threads_api())

    # Any additional RSS/Atom feed URL can be supplied as a newline- or comma-separated secret.
    extra = os.getenv("EXTRA_RSS_URLS", "")
    for index, url in enumerate((x.strip() for x in re.split(r"[\n,]+", extra) if x.strip()), start=1):
        hits.extend(fetch_rss(url, f"Extra RSS #{index}"))

    return hits


def load_state() -> list[str]:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        values = data.get("seen_urls", [])
        return [x for x in values if isinstance(x, str)] if isinstance(values, list) else []
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Could not read state file; starting with empty state: %s", exc)
        return []


def save_state(seen: Iterable[str]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    ordered = list(dict.fromkeys(seen))[-MAX_STATE_ITEMS:]
    temp = STATE_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(), "seen_urls": ordered}, indent=2) + "\n", encoding="utf-8")
    temp.replace(STATE_PATH)


def telegram_send(token: str, chat_id: str, text: str) -> None:
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(api_url, data=body, headers={
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
        result = json.loads(response.read(1024 * 1024))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API returned an error: {result}")


def html_escape(value: str) -> str:
    return html.escape(value or "", quote=True)


def format_date(value: str) -> str:
    if not value:
        return "Not provided by source"
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    except (TypeError, ValueError, OverflowError):
        return value[:80]


def format_message(hit: Hit, other_sources: list[str] | None = None) -> str:
    source_label = ", ".join(dict.fromkeys([hit.source_name, *(other_sources or [])]))
    source_link = hit.source_url if hit.source_url.startswith(("https://", "http://")) else ""
    lines = [
        "🚨 <b>CLAUDE PRO GUEST PASS FOUND</b>",
        "",
        f'🎟 <a href="{html_escape(hit.referral_url)}">OPEN 7-DAY REFERRAL LINK</a>',
        f"🔎 <b>Found on:</b> {html_escape(source_label)}",
        f"🕒 <b>Post date:</b> {html_escape(format_date(hit.published))}",
    ]
    if source_link:
        lines.append(f'🗨 <b>Original post:</b> <a href="{html_escape(source_link)}">Open source</a>')
    if hit.title:
        lines.append(f"<b>Title:</b> {html_escape(hit.title[:240])}")
    if hit.excerpt:
        lines.extend(["", html_escape(hit.excerpt[:650])])
    lines.extend([
        "",
        "⚠️ <b>Not pre-validated.</b> Guest-pass slots can be used up or revoked. Check that Claude itself shows the 7-day Pro offer before adding a payment method.",
    ])
    return "\n".join(lines)[:3900]


def main() -> int:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        log.error("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID. Add both as GitHub Actions secrets.")
        return 2

    if os.getenv("TEST_NOTIFICATION", "").strip().lower() in {"1", "true", "yes", "on"}:
        telegram_send(
            token,
            chat_id,
            "✅ <b>Claude Pass Radar is connected.</b>\n\nThis is a test notification. The monitor will check for new public Claude Pro guest-pass links every five minutes.",
        )
        log.info("Test Telegram notification sent.")
        return 0

    hits = collect_hits()
    log.info("Found %d referral-link mentions across sources", len(hits))

    # Group matching posts by canonical referral URL so the same pass is only alerted once.
    grouped: dict[str, list[Hit]] = {}
    for hit in hits:
        grouped.setdefault(hit.referral_url, []).append(hit)

    seen = load_state()
    seen_set = set(seen)
    new_urls = [url for url in grouped if url not in seen_set]
    if not new_urls:
        log.info("No new referral URLs.")
        return 0

    sent_urls: list[str] = []
    for url in new_urls:
        group = grouped[url]
        first = group[0]
        all_sources = [h.source_name for h in group[1:]]
        message = format_message(first, all_sources)
        try:
            telegram_send(token, chat_id, message)
            sent_urls.append(url)
            log.info("Alert sent for %s", url)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            log.exception("Could not send Telegram alert for %s: %s", url, exc)
            # Do not mark a failed delivery as seen; it should be retried next run.
            return 1
        time.sleep(0.25)  # Be polite if multiple new links appear in one scan.

    save_state([*seen, *sent_urls])
    return 0


if __name__ == "__main__":
    sys.exit(main())
