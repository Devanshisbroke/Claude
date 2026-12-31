#!/usr/bin/env python3
"""Claude Pass Radar: free public-source guest-pass monitoring with Telegram alerts."""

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
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "seen.json"
USER_AGENT = "ClaudePassRadar/2.0 (public-link monitor; github.com/Devanshisbroke/Claude)"
TIMEOUT = 8
READER_TIMEOUT = 20
MAX_BYTES = 3 * 1024 * 1024
MAX_SEEN = 5000
MAX_ALERTS_PER_SCAN = 5
MAX_POST_AGE_MINUTES = 60
MAX_FUTURE_CLOCK_SKEW_MINUTES = 2
MAX_ALERTS_PER_SCAN = 5
MAX_VALIDATIONS_PER_SCAN = MAX_ALERTS_PER_SCAN
VALIDATION_TIMEOUT = 8
VALIDATION_MAX_BYTES = 2 * 1024 * 1024
HEARTBEAT_HOURS = 24
REDDIT_REFRESH_HOURS = 6

REFERRAL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9.-])(?:https?://)?(?:www\.)?claude\.ai/referral/([A-Za-z0-9_-]{6,64})(?![A-Za-z0-9_-])"
)
TCO_RE = re.compile(r"https?://t\.co/[A-Za-z0-9]+", re.I)
REDDIT_THREAD_RE = re.compile(
    r"https?://(?:www\.)?reddit\.com/r/claude/comments/[a-z0-9]+/[^\s\])>\"']*",
    re.I,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("claude-pass-radar")


@dataclass
class Hit:
    url: str
    source: str
    post_url: str = ""
    title: str = "Claude guest-pass mention"
    excerpt: str = ""
    published: str = ""


@dataclass
class SourceResult:
    name: str
    ok: bool
    detail: str
    hits: list[Hit] = field(default_factory=list)
    raw_text: str = ""


class PageParser(HTMLParser):
    """Extract visible page text and anchor URLs without executing page scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text_parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(html.unescape(href))

    def handle_data(self, data):
        if data:
            self.text_parts.append(data)

    @property
    def text(self):
        return re.sub(r"\s+", " ", " ".join(self.text_parts)).strip()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().isoformat()


def clean_text(value: str) -> str:
    parser = PageParser()
    try:
        parser.feed(value or "")
        parser.close()
        result = parser.text or value or ""
    except Exception:
        result = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(result)).strip()


def canonical_referral(code: str) -> str:
    return f"https://claude.ai/referral/{code}"


def extract_referrals(*values: str) -> list[str]:
    """Find only genuine Claude referral URL shapes, including HTML/encoded links."""
    found: list[str] = []
    for value in values:
        if not value:
            continue
        candidates = [html.unescape(str(value))]
        candidates.append(urllib.parse.unquote(candidates[0]))
        for candidate in candidates:
            for match in REFERRAL_RE.finditer(candidate):
                url = canonical_referral(match.group(1))
                if url not in found:
                    found.append(url)
    return found


def make_hits(
    values: list[str],
    source: str,
    post_url: str = "",
    title: str = "Claude guest-pass mention",
    excerpt: str = "",
    published: str = "",
) -> list[Hit]:
    output = []
    for url in extract_referrals(*values):
        output.append(Hit(url, source, post_url, title, excerpt[:700], published))
    return output


def http_get(url: str, headers: dict | None = None, max_bytes: int = MAX_BYTES, timeout: int = TIMEOUT) -> bytes:
    request_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/rss+xml,application/atom+xml,application/xml,application/json,text/plain,*/*",
    }
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Response exceeded {max_bytes} bytes")
    return data


def child_text(node, names: set[str]) -> str:
    for child in node.iter():
        name = child.tag.rsplit("}", 1)[-1].lower()
        if name in names and child.text:
            return child.text.strip()
    return ""


def parse_feed(xml_bytes: bytes, source: str) -> tuple[list[Hit], int, list[dict]]:
    """Parse RSS/Atom and return referral hits, item count, and normalized feed items."""
    root = ET.fromstring(xml_bytes)
    hits: list[Hit] = []
    items: list[dict] = []
    count = 0

    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1].lower()
        if tag not in {"item", "entry"}:
            continue
        count += 1
        title = child_text(item, {"title"})
        description = child_text(item, {"description", "summary", "content", "encoded"})
        link = child_text(item, {"link", "guid", "id"})
        if not link:
            for child in item:
                if child.tag.rsplit("}", 1)[-1].lower() == "link":
                    link = child.attrib.get("href", "")
                    break
        published = child_text(item, {"pubdate", "published", "updated", "date"})
        items.append({
            "title": clean_text(title),
            "description": clean_text(description),
            "raw_description": description,
            "link": link,
            "published": published,
        })
        hits.extend(make_hits(
            [title, description, link],
            source,
            link,
            clean_text(title)[:250] or "Claude guest-pass mention",
            clean_text(description),
            published,
        ))
    return hits, count, items


def bing_rss_url(query: str) -> str:
    params = urllib.parse.urlencode({
        "q": query,
        "format": "rss",
        "setmkt": "en-IN",
    })
    return "https://www.bing.com/search?" + params


def fetch_fxtwitter_post(post_url: str, source: str, published: str = "") -> list[Hit]:
    """Expand one X post found by public indexing into its full text and expanded URLs.

    FxTwitter exposes public, read-only per-post lookups. Its global search route is
    currently unavailable, so this only enriches X posts discovered by Bing/Nitter.
    """
    match = re.search(r"/(?:status|statuses)/(\d+)", urllib.parse.urlsplit(post_url).path)
    if not match:
        return []
    post_id = match.group(1)
    api_url = f"https://api.fxtwitter.com/2/status/{post_id}"
    try:
        payload = json.loads(http_get(
            api_url,
            headers={"Accept": "application/json"},
            max_bytes=1024 * 1024,
            timeout=TIMEOUT,
        ))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
        log.debug("FxTwitter could not expand %s: %s", post_id, str(exc)[:120])
        return []

    post = payload.get("status") or {}
    if not isinstance(post, dict) or payload.get("code", 200) != 200 or post.get("type") == "tombstone":
        return []

    texts = [post.get("text", "")]
    raw_text = post.get("raw_text")
    if isinstance(raw_text, dict):
        texts.append(raw_text.get("text", ""))
    elif isinstance(raw_text, str):
        texts.append(raw_text)

    expanded_urls = []
    entities = post.get("entities") or {}
    for link in entities.get("urls", []) if isinstance(entities, dict) else []:
        if isinstance(link, dict):
            expanded_urls.extend([
                link.get("expanded_url", ""),
                link.get("url", ""),
                link.get("display_url", ""),
            ])
    card = post.get("card") or {}
    if isinstance(card, dict):
        expanded_urls.extend([card.get("url", ""), card.get("expanded_url", "")])

    author = post.get("author") or {}
    username = author.get("screen_name") or author.get("username") or ""
    canonical_post_url = post.get("url") or post_url
    title = f"X post by @{username}" if username else "X indexed post"
    timestamp = post.get("created_at") or published

    return make_hits(
        [*texts, *expanded_urls],
        source,
        canonical_post_url,
        title,
        clean_text(" ".join(texts)),
        timestamp,
    )


def fetch_bing(query: str, source: str) -> SourceResult:
    try:
        body = http_get(bing_rss_url(query), max_bytes=2 * 1024 * 1024)
        hits, item_count, items = parse_feed(body, source)
        enriched = 0
        if source.startswith("X ("):
            # Enrich up to five fresh, indexed X status pages. Keep the fan-out low:
            # FxTwitter is a public community service, not a guaranteed official API.
            expanded_ids = set()
            for item in items:
                if not is_recent_post(item.get("published", "")):
                    continue
                post_url = item.get("link", "")
                match = re.search(r"/(?:status|statuses)/(\d+)", urllib.parse.urlsplit(post_url).path)
                if not match or match.group(1) in expanded_ids:
                    continue
                expanded_ids.add(match.group(1))
                hits.extend(fetch_fxtwitter_post(post_url, source + " (post expanded)", item.get("published", "")))
                enriched += 1
                if enriched >= 5:
                    break
                time.sleep(0.15)
        unique = {}
        for hit in hits:
            unique.setdefault(hit.url, hit)
        return SourceResult(
            source, True,
            f"{item_count} indexed results; {enriched} X posts expanded; {len(unique)} referral URLs",
            list(unique.values()),
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, ET.ParseError) as exc:
        log.warning("%s failed: %s", source, exc)
        return SourceResult(source, False, str(exc)[:180])


def fetch_reader(target_url: str, source: str) -> SourceResult:
    """Use Jina Reader's keyless public-reader allowance (20 requests/minute)."""
    reader_url = "https://r.jina.ai/" + target_url
    try:
        body = http_get(
            reader_url,
            headers={
                "Accept": "text/plain",
                "X-Engine": "browser",
                "X-Return-Format": "text",
                "X-With-Links-Summary": "true",
            },
            max_bytes=MAX_BYTES,
            timeout=READER_TIMEOUT,
        )
        text = body.decode("utf-8", errors="replace")
        # Treat login walls and anti-bot challenges as a failed source, not a successful empty search.
        preview = clean_text(text)[:170]
        blocked_markers = (
            "log in to continue", "sign in to continue", "verify you are human",
            "captcha", "enable javascript", "temporarily blocked", "rate limit exceeded",
            "something went wrong", "log in to x", "sign in to x",
            "log in to threads", "sign in to threads", "join threads",
            "log in or sign up for threads", "see what people are talking about and join the conversation",
            "log in to reddit", "log in to your reddit account", "sign in to reddit",
            "blocked by network security", "use your developer token",
            "access denied", "cloudflare turnstile", "this page is not available",
            "this content is not available",
        )
        lower_text = text.lower()
        if any(marker in lower_text for marker in blocked_markers):
            return SourceResult(source, False, f"public page returned a login/challenge screen: {preview}", [], text)
        if len(preview) < 35:
            return SourceResult(source, False, f"reader returned too little public content: {preview or 'empty response'}", [], text)
        hits = make_hits([text], source, target_url, source, preview)
        if not hits:
            hits = make_hits([urllib.parse.unquote(text)], source, target_url, source, preview)
        return SourceResult(source, True, f"{len(body)} bytes; {len(hits)} referral URLs; preview: {preview}", hits, text)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        log.warning("%s unavailable: %s", source, exc)
        return SourceResult(source, False, str(exc)[:180])


class ClaudeOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Allow t.co expansion only when the redirect chain stays on t.co/Claude domains."""

    allowed = {"t.co", "www.t.co", "claude.ai", "www.claude.ai"}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = (urllib.parse.urlsplit(newurl).hostname or "").lower()
        if host not in self.allowed or not newurl.startswith("https://"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def expand_tco(url: str) -> str:
    try:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"},
            method="GET",
        )
        opener = urllib.request.build_opener(ClaudeOnlyRedirect())
        with opener.open(request, timeout=6) as response:
            final = response.geturl()
            host = (urllib.parse.urlsplit(final).hostname or "").lower()
            if host in {"claude.ai", "www.claude.ai"}:
                return final
    except (urllib.error.URLError, TimeoutError, OSError):
        pass
    return ""


def find_tco_links(*values: str) -> list[str]:
    found = []
    for value in values:
        for link in TCO_RE.findall(html.unescape(value or "")):
            if link not in found:
                found.append(link)
    return found[:8]


def parse_nitter_page(page: bytes, query: str) -> list[Hit]:
    raw = page.decode("utf-8", errors="replace")
    parser = PageParser()
    parser.feed(raw)
    parser.close()
    hits = make_hits(
        [raw, parser.text, *parser.links],
        "X (public Nitter search)",
        "",
        f"X search: {query}",
        parser.text[:650],
    )
    # Expand t.co URLs even when another result already contains a direct referral.
    for short_url in find_tco_links(raw, parser.text, *parser.links):
        expanded = expand_tco(short_url)
        hits.extend(make_hits(
            [expanded], "X (expanded t.co link)", "",
            f"X search: {query}", parser.text[:650]
        ))
    # De-duplicate without discarding the first source/context.
    unique = {}
    for hit in hits:
        unique.setdefault(hit.url, hit)
    return list(unique.values())


def fetch_nitter_search() -> SourceResult:
    """Free, best-effort HTML search on an instance that currently permits scraping.
    Teapawt free search can be cached/community-limited; this is not full live X access.
    """
    queries = ["claude.ai/referral", '"Claude guest pass"', '"Claude Pro" "free week"']
    hosts = ["https://nitter.gq", "https://xitter.gq", "https://xitter.cf"]
    hits: list[Hit] = []
    successful = 0
    notes = []

    for query in queries:
        query_ok = False
        for host in hosts:
            url = host + "/search?" + urllib.parse.urlencode({"f": "tweets", "q": query})
            try:
                page = http_get(
                    url,
                    headers={"Accept": "text/html", "Referer": host + "/"},
                    max_bytes=2 * 1024 * 1024,
                )
                found = parse_nitter_page(page, query)
                hits.extend(found)
                successful += 1
                notes.append(f"{host.split('//')[-1]} query ok ({len(found)} links)")
                query_ok = True
                break
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                notes.append(f"{host.split('//')[-1]}: {str(exc)[:70]}")
        if not query_ok:
            log.warning("X Nitter query failed: %s", query)
        time.sleep(0.2)

    if successful:
        return SourceResult("X (Nitter search)", True, "; ".join(notes)[:450], hits)
    return SourceResult("X (Nitter search)", False, "; ".join(notes)[:450])


def fetch_bluesky_query(query: str) -> SourceResult:
    # The public AppView API is documented, but community reports show occasional 403
    # responses from particular hosts/routes. Try the documented host first, then
    # the uppercase lexicon path on alternate hosts as a compatibility fallback.
    params = urllib.parse.urlencode({"q": query, "sort": "latest", "limit": "100"})
    endpoints = [
        "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts?" + params,
        "https://public.api.bsky.app/xrpc/app.bsky.feed.SEARCHPOSTS?" + params,
        "https://api.bsky.app/xrpc/app.bsky.feed.SEARCHPOSTS?" + params,
        "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts?" + params,
    ]
    last_error = None
    payload = None
    for endpoint in endpoints:
        try:
            payload = json.loads(http_get(endpoint, {"Accept": "application/json"}, 2 * 1024 * 1024))
            break
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code} from {urllib.parse.urlsplit(endpoint).netloc}"
            continue
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            last_error = str(exc)[:150]
            continue

    if payload is None:
        log.warning("Bluesky query failed: %s", last_error or "all endpoint variants failed")
        return SourceResult(f"Bluesky ({query})", False, last_error or "all endpoint variants failed")

    posts = payload.get("posts", [])
    hits: list[Hit] = []
    for post in posts:
        record = post.get("record", {})
        body = record.get("text", "")
        embed = record.get("embed") or post.get("embed") or {}
        external = embed.get("external", {}) if isinstance(embed, dict) else {}
        urls = [body, external.get("uri", "")]
        for facet in record.get("facets", []) or []:
            for feature in facet.get("features", []) or []:
                if feature.get("$type", "").endswith("#link"):
                    urls.append(feature.get("uri", ""))
        author = post.get("author", {}).get("handle", "unknown")
        post_uri = post.get("uri", "")
        post_id = post_uri.rsplit("/", 1)[-1]
        post_url = f"https://bsky.app/profile/{author}/post/{post_id}" if post_id else "https://bsky.app"
        published = record.get("createdAt", "")
        hits.extend(make_hits(
            urls, "Bluesky", post_url, f"Post by @{author}", clean_text(body), published
        ))
    return SourceResult(f"Bluesky ({query})", True, f"{len(posts)} posts; {len(hits)} referral URLs", hits)


def fetch_threads_api(query: str) -> SourceResult:
    token = os.getenv("THREADS_ACCESS_TOKEN", "").strip()
    if not token:
        return SourceResult("Threads official API", False, "not configured (Threads User Access Token and permission required)")
    params = urllib.parse.urlencode({
        "q": query,
        "search_type": "RECENT",
        "limit": "100",
        "fields": "id,text,permalink,timestamp,username",
        "access_token": token,
    })
    # Meta examples currently surface both graph.threads.com and graph.threads.net.
    # Try the .com host first, then the established .net host if unavailable.
    last_error = None
    payload = None
    for host in ("graph.threads.com", "graph.threads.net"):
        url = f"https://{host}/v1.0/keyword_search?{params}"
        try:
            payload = json.loads(http_get(url, {"Accept": "application/json"}, 2 * 1024 * 1024))
            break
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read(32 * 1024)).get("error", {}).get("message", f"HTTP {exc.code}")
            except (ValueError, OSError, AttributeError):
                detail = f"HTTP {exc.code}"
            last_error = f"{host}: {detail}"
            # Try the other host only for host/routing errors. Permission errors
            # are returned as a clear diagnostic rather than duplicated requests.
            if exc.code not in {404, 421, 502, 503, 504}:
                return SourceResult("Threads official API", False, last_error[:220])
            continue
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            last_error = f"{host}: {str(exc)[:150]}"
            continue

    if payload is None:
        log.warning("Threads API unavailable: %s", last_error or "both Graph hosts failed")
        return SourceResult("Threads official API", False, (last_error or "both Graph hosts failed")[:220])

    posts = payload.get("data", [])
    hits = []
    for post in posts:
        body = post.get("text", "")
        hits.extend(make_hits(
            [body],
            "Threads (official API)",
            post.get("permalink", "https://www.threads.com"),
            f"Thread by @{post.get('username', 'unknown')}",
            clean_text(body),
            post.get("timestamp", ""),
        ))
    return SourceResult("Threads official API", True, f"{len(posts)} posts; {len(hits)} referral URLs", hits)


def find_reddit_thread(markdown: str) -> str:
    matches = REDDIT_THREAD_RE.findall(markdown or "")
    for value in matches:
        cleaned = value.rstrip(".,;:!?")
        if "weekly_guest_pass_thread" in cleaned.lower() or "weekly-guest-pass-thread" in cleaned.lower():
            return cleaned
    return matches[0].rstrip(".,;:!?") if matches else ""


def fetch_reddit(state: dict) -> SourceResult:
    """Read the current r/Claude weekly guest-pass thread through Jina Reader.
    Reddit RSS was discontinued; this does not use Reddit's removed RSS endpoint.
    """
    thread_url = state.get("reddit_thread_url", "")
    last_check = state.get("reddit_thread_checked_at", "")
    refresh = True
    try:
        if last_check:
            last_dt = datetime.fromisoformat(last_check)
            refresh = utc_now() - last_dt > timedelta(hours=REDDIT_REFRESH_HOURS)
    except (TypeError, ValueError):
        refresh = True

    if refresh or not thread_url:
        search_url = (
            "https://www.reddit.com/r/claude/search/?"
            + urllib.parse.urlencode({
                "q": '"Weekly Guest Pass Thread"',
                "restrict_sr": "1",
                "sort": "new",
            })
        )
        search_result = fetch_reader(search_url, "Reddit weekly thread discovery")
        if search_result.ok:
            found_thread = find_reddit_thread(search_result.raw_text)
            # If the current thread URL is not exposed in the search result, retain
            # the last known one and use the known active-thread fallback below.
            if found_thread:
                thread_url = found_thread
                state["reddit_thread_url"] = thread_url
        state["reddit_thread_checked_at"] = iso_now()

    if not thread_url:
        # Current public weekly thread found during the December 31, 2026 research pass.
        thread_url = (
            "https://www.reddit.com/r/claude/comments/1yxcanx/"
            "weekly_guest_pass_thread_give_and_request_passes/"
        )
        state["reddit_thread_url"] = thread_url

    result = fetch_reader(thread_url, "Reddit r/Claude weekly guest-pass thread")
    if result.ok:
        result.hits = make_hits(
            [hit.url for hit in result.hits],
            "Reddit r/Claude weekly guest-pass thread",
            thread_url,
            "Weekly Guest Pass Thread",
            result.detail,
        )
    return result


def reader_page_for_social(url: str, source: str) -> SourceResult:
    return fetch_reader(url, source)


def collect_sources(state: dict) -> list[SourceResult]:
    results: list[SourceResult] = []

    # X is the priority: direct free Nitter-compatible search plus search-index feeds.
    results.append(fetch_nitter_search())
    results.append(fetch_bing(
        '(site:x.com OR site:twitter.com) ("claude.ai/referral" OR "Claude guest pass" OR "Claude Pro free week")',
        "X (Bing public index)",
    ))
    # Threads: public index for no-approval use; official API if the user later obtains approval.
    results.append(fetch_bing(
        '(site:threads.com OR site:threads.net) ("claude.ai/referral" OR "Claude guest pass" OR "Claude Pro free week")',
        "Threads (Bing public index)",
    ))

    # Jina Reader attempts to render the public search pages without a paid social API.
    # If a platform serves a login/challenge page, the source is marked as low/no coverage.
    x_search_url = "https://x.com/search?" + urllib.parse.urlencode({
        "q": '"claude.ai/referral" OR "Claude guest pass"',
        "f": "live",
    })
    threads_search_url = "https://www.threads.com/search?" + urllib.parse.urlencode({
        "q": '"claude.ai/referral" OR "Claude guest pass"',
    })
    results.append(reader_page_for_social(x_search_url, "X (Jina public-page reader)"))
    results.append(reader_page_for_social(threads_search_url, "Threads (Jina public-page reader)"))

    # Reddit search RSS was shut down. Read the subreddit search page and weekly thread instead.
    results.append(fetch_reddit(state))

    # Public Telegram channels are a useful secondary source; only indexed public posts are visible.
    results.append(fetch_bing(
        '(site:t.me OR site:telegram.me) ("claude.ai/referral" OR "Claude guest pass" OR "Claude Pro free week")',
        "Telegram public-channel index",
    ))

    # Bluesky is a free public API and works as an additional discovery source.
    results.append(fetch_bluesky_query("claude.ai/referral"))
    results.append(fetch_bluesky_query('"Claude guest pass"'))

    # Use several recent keyword queries. Without Advanced Access, Meta restricts
    # results to the authenticated user's own posts.
    for threads_query in (
        "claude.ai/referral",
        "Claude guest pass",
        "Claude Pro guest pass",
        "Claude Code guest pass",
    ):
        results.append(fetch_threads_api(threads_query))
        time.sleep(0.15)

    extra = os.getenv("EXTRA_RSS_URLS", "")
    for index, feed_url in enumerate((x.strip() for x in re.split(r"[\n,]+", extra) if x.strip()), 1):
        try:
            body = http_get(feed_url)
            hits, item_count, _ = parse_feed(body, f"Extra RSS #{index}")
            results.append(SourceResult(f"Extra RSS #{index}", True, f"{item_count} items; {len(hits)} links", hits))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, ET.ParseError) as exc:
            results.append(SourceResult(f"Extra RSS #{index}", False, str(exc)[:180]))

    return results


def load_state() -> dict:
    default = {
        "updated_at": None,
        "seen_urls": [],
        "referral_checks": {},
        "reddit_thread_url": "",
        "reddit_thread_checked_at": "",
        "last_heartbeat_at": "",
        "last_source_warning_at": "",
    }
    try:
        saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            default.update(saved)
        if not isinstance(default.get("seen_urls"), list):
            default["seen_urls"] = []
        if not isinstance(default.get("referral_checks"), dict):
            default["referral_checks"] = {}
        return default
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Could not read saved state: %s", exc)
        return default


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = iso_now()
    state["seen_urls"] = list(dict.fromkeys(
        item for item in state.get("seen_urls", []) if isinstance(item, str)
    ))[-MAX_SEEN:]
    if not isinstance(state.get("referral_checks"), dict):
        state["referral_checks"] = {}
    state["referral_checks"] = dict(list(state["referral_checks"].items())[-MAX_SEEN:])
    temporary = STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temporary.replace(STATE_PATH)


def telegram_send(token: str, chat_id: str, message: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")

    for attempt in range(3):
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                result = json.loads(response.read(1024 * 1024))
            if result.get("ok"):
                return
            description = result.get("description", "unknown Telegram error")
            if result.get("error_code") == 429 and attempt < 2:
                retry_after = result.get("parameters", {}).get("retry_after", 2)
                time.sleep(min(max(int(retry_after), 1), 20))
                continue
            raise RuntimeError(f"Telegram rejected the message: {description}")
        except urllib.error.HTTPError as exc:
            # Never print the HTTPError itself: its URL contains the bot token.
            try:
                response_data = json.loads(exc.read(64 * 1024))
                detail = response_data.get("description", "Unknown Telegram error")
                retry_after = response_data.get("parameters", {}).get("retry_after", 2)
            except (ValueError, OSError, AttributeError):
                detail, retry_after = "Telegram rejected the request", 2
            if (exc.code == 429 or exc.code >= 500) and attempt < 2:
                time.sleep(min(max(int(retry_after), 1), 20) if exc.code == 429 else 2 ** attempt)
                continue
            raise RuntimeError(f"Telegram rejected the message (HTTP {exc.code}): {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError("Telegram network connection failed after three attempts") from None

    raise RuntimeError("Telegram send failed after three attempts")


def esc(value: str) -> str:
    return html.escape(value or "", quote=True)


def parse_published_datetime(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_recent_post(value: str, max_age_minutes: int = MAX_POST_AGE_MINUTES) -> bool:
    """Fail closed: a source timestamp is mandatory and must be within the last hour."""
    dt = parse_published_datetime(value)
    if dt is None:
        return False
    now = utc_now()
    return (
        now - timedelta(minutes=max_age_minutes) <= dt
        <= now + timedelta(minutes=MAX_FUTURE_CLOCK_SKEW_MINUTES)
    )


def display_date(value: str) -> str:
    if not value:
        return "Not provided by source"
    dt = parse_published_datetime(value)
    if dt is not None:
        return dt.strftime("%d %b %Y, %H:%M UTC")
    return value[:80]


def source_priority(source: str) -> int:
    value = source.lower()
    if "x (" in value:
        return 0
    if "threads" in value:
        return 1
    if "reddit" in value:
        return 2
    if "bluesky" in value:
        return 3
    if "telegram" in value:
        return 4
    return 5


class ClaudeReferralRedirect(urllib.request.HTTPRedirectHandler):
    """Never allow a referral preflight to leave Claude's own domain."""

    allowed_hosts = {"claude.ai", "www.claude.ai"}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in self.allowed_hosts:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validate_referral_url(url: str) -> tuple[str, str]:
    """Load a referral landing page once, anonymously, without signing in or submitting forms.

    Returns ('valid', reason), ('invalid', reason), or ('unknown', reason).
    Unknown results are rejected from alerts: a generic 200 page is not proof of a pass.
    This only checks the public landing page; it does not complete signup, login, or checkout.
    Anthropic does not document a public validity endpoint, so the check cannot guarantee
    the link will remain available after this first-come, first-served preflight.
    """
    canonical = extract_referrals(url)
    if len(canonical) != 1 or canonical[0] != url:
        return "invalid", "URL does not match the canonical Claude referral format"

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Cache-Control": "no-cache",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(ClaudeReferralRedirect())
    response = None
    try:
        response = opener.open(request, timeout=VALIDATION_TIMEOUT)
        status = response.getcode()
        final_url = response.geturl()
        parsed_final = urllib.parse.urlsplit(final_url)
        final_host = (parsed_final.hostname or "").lower()
        if parsed_final.scheme != "https" or final_host not in ClaudeReferralRedirect.allowed_hosts:
            return "unknown", "Claude redirected outside its own domain; not accepted"
        if status < 200 or status >= 300:
            return "unknown", f"Claude returned HTTP {status}"
        body = response.read(VALIDATION_MAX_BYTES + 1)
        if len(body) > VALIDATION_MAX_BYTES:
            return "unknown", "Claude landing page exceeded the validation size limit"
    except urllib.error.HTTPError as exc:
        if exc.code in {404, 410}:
            return "invalid", f"Claude returned HTTP {exc.code}"
        return "unknown", f"Claude returned HTTP {exc.code}; active status could not be confirmed"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        # Do not print the whole request object or any cookies/credentials.
        return "unknown", f"Claude preflight request failed: {str(exc)[:120]}"
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    text = clean_text(body.decode("utf-8", errors="replace")).lower()
    invalid_markers = (
        "this referral link is no longer valid",
        "referral link is no longer valid",
        "this link is no longer valid",
        "this guest pass is no longer valid",
        "guest pass has expired",
        "this guest pass has expired",
        "this link has expired",
        "this invitation has expired",
        "this offer is no longer available",
        "already been redeemed",
        "all guest passes have been redeemed",
        "no guest passes remaining",
        "referral link has expired",
        "invalid referral link",
    )
    if any(marker in text for marker in invalid_markers):
        return "invalid", "Claude's page explicitly says the referral is invalid, expired, or redeemed"

    valid_markers = (
        "guest pass applied",
        "guest pass",
        "seven-day trial",
        "7-day trial",
        "seven days of free access",
        "free trial",
    )
    if any(marker in text for marker in valid_markers):
        return "valid", "Claude returned its guest-pass/signup page with no invalid/expired marker"

    preview = text[:160] or "empty page"
    return "unknown", f"Claude returned HTTP 200 but no clear guest-pass confirmation ({preview})"


def format_alert_batch(entries: list[tuple[Hit, list[str]]], queued_count: int = 0) -> str:
    lines = ["🚨 <b>CLAUDE PRO GUEST PASS LINKS FOUND</b>", ""]
    for index, (hit, other_sources) in enumerate(entries, 1):
        sources = list(dict.fromkeys([hit.source, *other_sources]))
        lines.append(f'{index}. 🎟 <a href="{esc(hit.url)}">OPEN REFERRAL LINK</a>')
        lines.append(f"   🔎 {esc(', '.join(sources))}")
        lines.append(f"   🕒 {esc(display_date(hit.published))}")
        if hit.post_url.startswith(("https://", "http://")):
            lines.append(f'   🗨 <a href="{esc(hit.post_url)}">Original post</a>')
        if hit.title and hit.title != "Claude guest-pass mention":
            lines.append(f"   <i>{esc(hit.title[:150])}</i>")
        lines.append("")
    if queued_count:
        lines.append(f"📥 {queued_count} additional new link(s) are queued for later scans.")
    lines.extend([
        "",
        "✅ <b>Preflight:</b> Claude's guest-pass page was checked just before this alert. "
        "First-come, first-served still applies; another person may claim the last pass before you open it. "
        "Confirm checkout shows the 7-day Pro trial.",
    ])
    return "\n".join(lines)[:3900]


def status_summary(results: list[SourceResult]) -> str:
    lines = []
    for result in results:
        icon = "✅" if result.ok else "⚠️"
        lines.append(f"{icon} {result.name}: {result.detail}")
    return "\n".join(lines)


def send_daily_heartbeat(token: str, chat_id: str, state: dict, results: list[SourceResult], new_count: int) -> bool:
    last = state.get("last_heartbeat_at", "")
    try:
        last_dt = datetime.fromisoformat(last) if last else datetime.min.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        last_dt = datetime.min.replace(tzinfo=timezone.utc)
    if utc_now() - last_dt < timedelta(hours=HEARTBEAT_HOURS):
        return False

    ist = utc_now().astimezone(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")
    message = (
        "🛰 <b>Claude Pass Radar — daily health check</b>\n\n"
        f"Last completed scan: <b>{esc(ist)}</b>\n"
        f"New referral links in this scan: <b>{new_count}</b>\n\n"
        "<b>Source diagnostics</b>\n"
        f"{esc(status_summary(results))}\n\n"
        "No referral alert means no new referral URL was found in the sources that responded. "
        "Public indexing and platform access can be incomplete."
    )
    telegram_send(token, chat_id, message[:3900])
    state["last_heartbeat_at"] = iso_now()
    return True


def maybe_send_source_warning(token: str, chat_id: str, state: dict, results: list[SourceResult]) -> bool:
    # Warn only when every priority social/discovery route is down, and rate-limit the warning.
    priority_names = ("X (Nitter search)", "X (Bing public index)", "Threads (Bing public index)",
                      "X (Jina public-page reader)", "Threads (Jina public-page reader)")
    priority = [r for r in results if r.name in priority_names]
    if not priority or any(r.ok for r in priority):
        return False

    last = state.get("last_source_warning_at", "")
    try:
        last_dt = datetime.fromisoformat(last) if last else datetime.min.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        last_dt = datetime.min.replace(tzinfo=timezone.utc)
    if utc_now() - last_dt < timedelta(hours=6):
        return False

    message = (
        "⚠️ <b>Claude Pass Radar source outage</b>\n\n"
        "All X/Threads public discovery routes failed during this scan. "
        "The bot is alive, but this scan could not search its priority platforms.\n\n"
        f"{esc(status_summary(priority))}"
    )
    telegram_send(token, chat_id, message[:3900])
    state["last_source_warning_at"] = iso_now()
    return True


def main() -> int:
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
                "Telegram delivery test succeeded. Public-source monitoring is a separate check.",
            )
            log.info("Test notification sent.")
            return 0
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            log.error("%s", exc)
            return 1

    state = load_state()
    before = json.dumps(state, sort_keys=True)
    results = collect_sources(state)
    all_hits = [hit for result in results for hit in result.hits]
    fresh_hits = [hit for hit in all_hits if is_recent_post(hit.published)]
    undated_or_old_count = len(all_hits) - len(fresh_hits)
    grouped: dict[str, list[Hit]] = {}
    for hit in fresh_hits:
        grouped.setdefault(hit.url, []).append(hit)

    seen = set(state.get("seen_urls", []))
    candidate_urls = [url for url in grouped if url not in seen]
    validation_urls = candidate_urls[:MAX_VALIDATIONS_PER_SCAN]
    valid_groups: dict[str, list[Hit]] = {}
    rejected_invalid = 0
    rejected_unknown = 0
    validation_cache = state.get("referral_checks", {})

    # Each URL is preflighted once and the result is persisted. Valid results may
    # be reused for a short Telegram-delivery retry window; no repeat page opens.
    for url in validation_urls:
        cached = validation_cache.get(url)
        if isinstance(cached, dict):
            status = cached.get("status", "unknown")
            checked_at = parse_published_datetime(cached.get("checked_at", ""))
            cache_age = utc_now() - checked_at if checked_at else timedelta(days=999)
            if status == "valid" and cache_age <= timedelta(minutes=10):
                reason = "reused recent one-time preflight; link was not opened again"
            else:
                status = "unknown"
                reason = "this referral URL was already preflighted; it will not be opened again"
        else:
            status, reason = validate_referral_url(url)
            validation_cache[url] = {
                "checked_at": iso_now(),
                "status": status,
                "reason": reason[:220],
            }

        log.info("Referral preflight: %s — %s", status, reason)
        if status == "valid":
            valid_groups[url] = grouped[url]
        elif status == "invalid":
            rejected_invalid += 1
        else:
            rejected_unknown += 1

    state["referral_checks"] = validation_cache
    validated_urls = list(valid_groups)
    new_urls = validated_urls
    log.info("Source summary:\\n%s", status_summary(results))
    log.info(
        "Candidates posted within 60 minutes: %d; old/undated ignored: %d; "
        "preflight-passed: %d; invalid: %d; unknown/rejected: %d",
        len(grouped), undated_or_old_count, len(validated_urls),
        rejected_invalid, rejected_unknown,
    )
    if len(candidate_urls) > MAX_VALIDATIONS_PER_SCAN:
        log.info(
            "%d fresh unseen candidates deferred because the per-scan preflight limit is %d",
            len(candidate_urls) - MAX_VALIDATIONS_PER_SCAN, MAX_VALIDATIONS_PER_SCAN,
        )

    sent_urls = []
    if new_urls:
        batch_urls = new_urls[:MAX_ALERTS_PER_SCAN]
        entries = []
        for url in batch_urls:
            group = sorted(valid_groups[url], key=lambda item: source_priority(item.source))
            entries.append((group[0], [item.source for item in group[1:]]))
        try:
            telegram_send(
                token, chat_id,
                format_alert_batch(entries, max(0, len(new_urls) - len(batch_urls))),
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            log.error("Could not send referral batch: %s", exc)
            return 1
        sent_urls = batch_urls
        log.info("Telegram delivered one batch containing %d preflight-passed referral links", len(sent_urls))

    if sent_urls:
        state["seen_urls"] = list(state.get("seen_urls", [])) + sent_urls

    try:
        send_daily_heartbeat(token, chat_id, state, results, len(new_urls))
        maybe_send_source_warning(token, chat_id, state, results)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        log.error("Could not send status message: %s", exc)

    if json.dumps(state, sort_keys=True) != before:
        save_state(state)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
