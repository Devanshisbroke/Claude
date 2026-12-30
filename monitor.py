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
TRAILING = ".,;:!?)]}>\"'"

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
            code = match.group(1)
            url = f"https://claude.ai/referral/{code}"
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
                "✅ <b>Claude Pass Radar is connected.</b>\\n\\n"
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
    new_urls = [url for url in grouped if url not in set(seen)]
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
            log.exception("Could not send alert for %s: %s", url, exc)
            return 1
        sent.append(url)
        log.info("Alert delivered for %s", url)
        time.sleep(0.25)

    save_state([*seen, *sent])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
