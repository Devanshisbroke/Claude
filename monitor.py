#!/usr/bin/env python3
"""Claude Pass Radar: free public-source search and Telegram notifications."""

from __future__ import annotations

import email.utils
import html
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "seen.json"
USER_AGENT = "ClaudePassRadar/1.0 (public feed monitor)"
TIMEOUT = 20
MAX_BYTES = 4 * 1024 * 1024
MAX_SEEN = 5000
REFERRAL_RE = re.compile(r"(?i)(?:https?://)?(?:www\.)?claude\.ai/referral/([A-Za-z0-9_-]{5,})")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("claude-pass-radar")


@dataclass
class Hit:
    url: str
    source: str
    post_url: str
    title: str
    excerpt: str
    published: str = ""


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        if data:
            self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key.lower() in {"href", "content"} and value:
                self.parts.append(value)


def clean_text(value):
    parser = TextExtractor()
    try:
        parser.feed(value or "")
        parser.close()
        result = " ".join(parser.parts)
    except Exception:
        result = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(result)).strip()


def extract_referrals(*values):
    found = []
    for value in values:
        for match in REFERRAL_RE.finditer(html.unescape(value or "")):
            url = f"https://claude.ai/referral/{match.group(1)}"
            if url not in found:
                found.append(url)
    return found


def http_get(url, headers=None, max_bytes=MAX_BYTES):
    request_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, */*",
    }
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Response exceeded {max_bytes} bytes")
    return data


def child_text(node, names):
    for child in node.iter():
        name = child.tag.rsplit("}", 1)[-1].lower()
        if name in names and child.text:
            return child.text.strip()
    return ""


def parse_feed(xml_bytes, source):
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid feed XML: {exc}") from exc

    hits = []
    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1].lower()
        if tag not in {"item", "entry"}:
            continue
        title = child_text(item, {"title"})
        description = child_text(item, {"description", "summary", "content", "encoded"})
        post_url = child_text(item, {"link", "guid", "id"})
        if not post_url:
            for child in item:
                if child.tag.rsplit("}", 1)[-1].lower() == "link":
                    post_url = child.attrib.get("href", "")
                    break
        published = child_text(item, {"pubdate", "published", "updated", "date"})
        for referral in extract_referrals(title, description, post_url):
            hits.append(Hit(
                referral, source, post_url,
                clean_text(title)[:300] or "Claude guest-pass mention",
                clean_text(description)[:650], published,
            ))
    return hits


def fetch_feed(url, source):
    try:
        return parse_feed(http_get(url), source)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        log.warning("%s unavailable: %s", source, exc)
        return []


def bing_rss(query):
    params = urllib.parse.urlencode({"q": query, "format": "rss", "setmkt": "en-IN"})
    return "https://www.bing.com/search?" + params


def fetch_bluesky():
    query = urllib.parse.urlencode({"q": '"claude.ai/referral"', "sort": "latest", "limit": "100"})
    url = "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts?" + query
    try:
        payload = json.loads(http_get(url, {"Accept": "application/json"}, 2 * 1024 * 1024))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError) as exc:
        log.warning("Bluesky unavailable: %s", exc)
        return []
    hits = []
    for post in payload.get("posts", []):
        record = post.get("record", {})
        body = record.get("text", "")
        author = post.get("author", {}).get("handle", "unknown")
        uri = post.get("uri", "")
        post_id = uri.rsplit("/", 1)[-1]
        post_url = f"https://bsky.app/profile/{author}/post/{post_id}" if post_id else "https://bsky.app"
        for referral in extract_referrals(body):
            hits.append(Hit(referral, "Bluesky", post_url, f"Post by @{author}", clean_text(body)[:650], record.get("createdAt", "")))
    return hits


def fetch_threads_api():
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
    url = "https://graph.threads.net/v1.0/keyword_search?" + params
    try:
        payload = json.loads(http_get(url, {"Accept": "application/json"}, 3 * 1024 * 1024))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError) as exc:
        log.warning("Official Threads search unavailable: %s", exc)
        return []
    hits = []
    for post in payload.get("data", []):
        body = post.get("text", "")
        for referral in extract_referrals(body):
            hits.append(Hit(
                referral, "Threads (official API)",
                post.get("permalink", "https://www.threads.com"),
                f"Thread by @{post.get('username', 'unknown')}",
                clean_text(body)[:650], post.get("timestamp", ""),
            ))
    return hits


def collect_hits():
    # Public search-index coverage only; not a complete or guaranteed live X/Threads feed.
    x_query = '(site:x.com OR site:twitter.com) ("claude.ai/referral" OR "Claude guest pass" OR "Claude Pro free week")'
    threads_query = '(site:threads.com OR site:threads.net) ("claude.ai/referral" OR "Claude guest pass" OR "Claude Pro free week")'
    hits = []
    hits.extend(fetch_feed(bing_rss(x_query), "X (public search index)"))
    hits.extend(fetch_feed(bing_rss(threads_query), "Threads (public search index)"))

    reddit_query = urllib.parse.urlencode({
        "q": '"claude.ai/referral" OR "Claude guest pass"',
        "sort": "new",
        "t": "day",
    })
    hits.extend(fetch_feed("https://www.reddit.com/search.rss?" + reddit_query, "Reddit"))
    hits.extend(fetch_bluesky())
    hits.extend(fetch_threads_api())

    extra = os.getenv("EXTRA_RSS_URLS", "")
    for index, feed_url in enumerate((x.strip() for x in re.split(r"[\n,]+", extra) if x.strip()), 1):
        hits.extend(fetch_feed(feed_url, f"Extra RSS #{index}"))
    return hits


def load_state():
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        values = data.get("seen_urls", [])
        return [url for url in values if isinstance(url, str)] if isinstance(values, list) else []
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Could not read state: %s", exc)
        return []


def save_state(values):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "seen_urls": list(dict.fromkeys(values))[-MAX_SEEN:],
    }
    temporary = STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(STATE_PATH)


def telegram_send(token, chat_id, message):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    request = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            result = json.loads(response.read(1024 * 1024))
    except urllib.error.HTTPError as exc:
        # Do not print exc itself: its URL contains the bot token.
        try:
            detail = json.loads(exc.read(64 * 1024)).get("description", "Unknown Telegram API error")
        except (ValueError, OSError, AttributeError):
            detail = "Telegram rejected the request; response body could not be parsed"
        raise RuntimeError(f"Telegram API rejected the message (HTTP {exc.code}): {detail}") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API rejected the message: {result.get('description', 'unknown error')}")


def esc(value):
    return html.escape(value or "", quote=True)


def display_date(value):
    if not value:
        return "Not provided by source"
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    except (TypeError, ValueError, OverflowError):
        return value[:80]


def format_alert(hit, other_sources=None):
    sources = ", ".join(dict.fromkeys([hit.source, *(other_sources or [])]))
    lines = [
        "🚨 <b>CLAUDE PRO GUEST PASS FOUND</b>",
        "",
        f'🎟 <a href="{esc(hit.url)}">OPEN REFERRAL LINK</a>',
        f"🔎 <b>Found on:</b> {esc(sources)}",
        f"🕒 <b>Post date:</b> {esc(display_date(hit.published))}",
    ]
    if hit.post_url.startswith(("https://", "http://")):
        lines.append(f'🗨 <b>Original post:</b> <a href="{esc(hit.post_url)}">Open source</a>')
    if hit.title:
        lines.append(f"<b>Title:</b> {esc(hit.title[:220])}")
    if hit.excerpt:
        lines.extend(["", esc(hit.excerpt[:550])])
    lines.extend([
        "",
        "⚠️ <b>Not pre-validated.</b> Slots may be exhausted or revoked. Confirm the 7-day offer on Claude before entering payment details.",
    ])
    return "\n".join(lines)[:3900]


def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        log.error("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID GitHub secrets.")
        return 2

    if os.getenv("TEST_NOTIFICATION", "").strip().lower() in {"1", "true", "yes", "on"}:
        try:
            telegram_send(
                token, chat_id,
                "✅ <b>Claude Pass Radar is connected.</b>\n\n"
                "This is a test notification. Public sources will be checked on the scheduled workflow.",
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            log.error("%s", exc)
            return 1
        log.info("Test notification sent.")
        return 0

    hits = collect_hits()
    log.info("Found %d referral mentions across monitored sources", len(hits))
    grouped = {}
    for hit in hits:
        grouped.setdefault(hit.url, []).append(hit)

    seen = load_state()
    seen_set = set(seen)
    new_urls = [url for url in grouped if url not in seen_set]
    if not new_urls:
        log.info("No new referral URLs.")
        return 0

    sent = []
    for url in new_urls:
        group = grouped[url]
        extra_sources = [hit.source for hit in group[1:]]
        try:
            telegram_send(token, chat_id, format_alert(group[0], extra_sources))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            log.error("Could not send referral alert: %s", exc)
            return 1
        sent.append(url)
        log.info("Alert delivered for %s", url)
        time.sleep(0.25)

    save_state([*seen, *sent])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
