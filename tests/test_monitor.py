import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from unittest.mock import patch

import monitor


class ReferralExtractionTests(unittest.TestCase):
    def test_extracts_and_canonicalizes_referral_url(self):
        text = "Try this https://claude.ai/referral/AbC_123-xYz?s=claude_ai&utm_source=x"
        self.assertEqual(
            monitor.extract_referrals(text),
            ["https://claude.ai/referral/AbC_123-xYz"],
        )

    def test_extracts_html_and_percent_encoded_links(self):
        html = '<a href="https://claude.ai/referral/AbC123xyz?source=post">guest pass</a>'
        encoded = "https%3A%2F%2Fclaude.ai%2Freferral%2FDef456uvw%3Fx%3D1"
        self.assertEqual(
            monitor.extract_referrals(html, encoded),
            [
                "https://claude.ai/referral/AbC123xyz",
                "https://claude.ai/referral/Def456uvw",
            ],
        )

    def test_rejects_non_referral_claude_urls_and_lookalikes(self):
        text = (
            "https://claude.ai/pricing "
            "https://claude.ai/referrals/AbC123xyz "
            "https://notclaude.ai/referral/AbC123xyz "
            "https://claude.ai/referral/"
        )
        self.assertEqual(monitor.extract_referrals(text), [])

    def test_deduplicates_repeated_link(self):
        link = "https://claude.ai/referral/AbC123xyz"
        self.assertEqual(monitor.extract_referrals(link, link + "?source=x"), [link])


class FeedParsingTests(unittest.TestCase):
    def test_parses_rss_description_and_post_metadata(self):
        feed = b"""<?xml version="1.0"?>
        <rss><channel><item>
          <title>Claude guest pass</title>
          <link>https://x.com/example/status/123</link>
          <description><![CDATA[Try https://claude.ai/referral/AbC123xyz?s=abc]]></description>
          <pubDate>Wed, 30 Dec 2026 12:00:00 +0000</pubDate>
        </item></channel></rss>"""
        hits, count, items = monitor.parse_feed(feed, "X test")
        self.assertEqual(count, 1)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].url, "https://claude.ai/referral/AbC123xyz")
        self.assertEqual(hits[0].post_url, "https://x.com/example/status/123")
        self.assertEqual(hits[0].source, "X test")

    def test_ignores_feed_without_referral(self):
        feed = b"""<rss><channel><item><title>Claude plans</title>
        <link>https://claude.ai/pricing</link></item></channel></rss>"""
        hits, count, _ = monitor.parse_feed(feed, "test")
        self.assertEqual(count, 1)
        self.assertEqual(hits, [])


class FreshnessTests(unittest.TestCase):
    def test_posts_under_one_hour_are_kept(self):
        recent = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat()
        self.assertTrue(monitor.is_recent_post(recent))

    def test_posts_older_than_one_hour_are_rejected(self):
        old = (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()
        self.assertFalse(monitor.is_recent_post(old))

    def test_missing_timestamp_is_rejected(self):
        self.assertFalse(monitor.is_recent_post(""))

    def test_posts_many_days_old_are_rejected(self):
        old = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
        self.assertFalse(monitor.is_recent_post(old))




    @patch("monitor.http_get")
    def test_threads_api_falls_back_to_alternate_graph_host(self, get):
        from urllib.error import HTTPError
        get.side_effect = [
            HTTPError("https://graph.threads.com/test", 404, "Not Found", None, None),
            json.dumps({"data": [{
                "text": "A Claude guest pass: https://claude.ai/referral/AbC123xyz",
                "permalink": "https://www.threads.com/@user/post/123",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "username": "user",
            }]}).encode("utf-8"),
        ]
        with patch.dict("monitor.os.environ", {"THREADS_ACCESS_TOKEN": "test-token"}):
            result = monitor.fetch_threads_api("Claude guest pass")
        self.assertTrue(result.ok)
        self.assertEqual(len(result.hits), 1)
        self.assertIn("graph.threads.net", get.call_args_list[1].args[0])

    def test_threads_api_reports_missing_user_token(self):
        with patch.dict("monitor.os.environ", {}, clear=True):
            result = monitor.fetch_threads_api("Claude guest pass")
        self.assertFalse(result.ok)
        self.assertIn("Threads User Access Token", result.detail)

class ValidationTests(unittest.TestCase):
    class FakeResponse:
        def __init__(self, body, url="https://claude.ai/referral/AbC123xyz", status=200):
            self.body = body
            self.url = url
            self.status = status
            self.closed = False

        def getcode(self):
            return self.status

        def geturl(self):
            return self.url

        def read(self, size=-1):
            return self.body[:size] if size >= 0 else self.body

        def close(self):
            self.closed = True

    @patch("monitor.urllib.request.build_opener")
    def test_accepts_explicit_guest_pass_signup_page_and_opens_once(self, build_opener):
        response = self.FakeResponse(
            b"<html><p>Guest pass applied. Create an account to start your 7-day free trial.</p></html>"
        )
        opener = build_opener.return_value
        opener.open.return_value = response

        status, reason = monitor.validate_referral_url("https://claude.ai/referral/AbC123xyz")

        self.assertEqual(status, "valid")
        self.assertIn("guest-pass/signup", reason)
        self.assertEqual(opener.open.call_count, 1)
        self.assertTrue(response.closed)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertNotIn("Cookie", request.headers)

    @patch("monitor.urllib.request.build_opener")
    def test_rejects_explicitly_invalid_or_expired_pass(self, build_opener):
        response = self.FakeResponse(
            b"<html>This referral link is no longer valid.</html>"
        )
        build_opener.return_value.open.return_value = response

        status, _ = monitor.validate_referral_url("https://claude.ai/referral/AbC123xyz")

        self.assertEqual(status, "invalid")

    @patch("monitor.urllib.request.build_opener")
    def test_fails_closed_on_generic_page_without_guest_pass_signal(self, build_opener):
        response = self.FakeResponse(b"<html>Welcome to Claude. Log in to continue.</html>")
        build_opener.return_value.open.return_value = response

        status, reason = monitor.validate_referral_url("https://claude.ai/referral/AbC123xyz")

        self.assertEqual(status, "unknown")
        self.assertIn("no clear guest-pass confirmation", reason)

    @patch("monitor.urllib.request.build_opener")
    def test_rejects_redirect_outside_claude_domain(self, build_opener):
        response = self.FakeResponse(
            b"<html>Guest pass applied</html>",
            url="https://example.com/collect",
        )
        build_opener.return_value.open.return_value = response

        status, _ = monitor.validate_referral_url("https://claude.ai/referral/AbC123xyz")

        self.assertEqual(status, "unknown")

    def test_rejects_noncanonical_referral_input_without_opening(self):
        with patch("monitor.urllib.request.build_opener") as build_opener:
            status, _ = monitor.validate_referral_url("https://notclaude.ai/referral/AbC123xyz")
            self.assertEqual(status, "invalid")
            build_opener.assert_not_called()


class SocialPostTests(unittest.TestCase):
    def test_finds_weekly_reddit_guest_pass_thread(self):
        markdown = (
            "Current thread: "
            "https://www.reddit.com/r/claude/comments/1yxcanx/"
            "weekly_guest_pass_thread_give_and_request_passes/"
        )
        self.assertIn("1yxcanx", monitor.find_reddit_thread(markdown))


    @patch("monitor.http_get")
    def test_fxtwitter_expands_post_entities_for_claude_referral(self, get):
        payload = {
            "code": 200,
            "status": {
                "type": "status",
                "url": "https://x.com/example/status/123456789",
                "text": "I have a Claude guest pass. Link in the post.",
                "created_at": "Wed, 31 Dec 2026 10:00:00 +0000",
                "author": {"screen_name": "example"},
                "entities": {
                    "urls": [{
                        "url": "https://t.co/abc123",
                        "expanded_url": "https://claude.ai/referral/AbC123xyz?source=x",
                    }]
                },
            },
        }
        get.return_value = json.dumps(payload).encode("utf-8")
        hits = monitor.fetch_fxtwitter_post(
            "https://x.com/example/status/123456789",
            "X test",
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].url, "https://claude.ai/referral/AbC123xyz")
        self.assertEqual(hits[0].source, "X test")
        self.assertEqual(
            get.call_args.args[0],
            "https://api.fxtwitter.com/2/status/123456789",
        )

    @patch("monitor.http_get")
    def test_bluesky_retries_searchposts_compatibility_route(self, get):
        get.side_effect = [
            HTTPError("https://public.api.bsky.app/example", 403, "Forbidden", None, None),
            json.dumps({"posts": []}).encode("utf-8"),
        ]
        result = monitor.fetch_bluesky_query("claude.ai/referral")
        self.assertTrue(result.ok)
        self.assertEqual(get.call_count, 2)
        self.assertIn("SEARCHPOSTS", get.call_args_list[1].args[0])


    @patch("monitor.http_get")
    def test_reader_marks_reddit_network_block_as_unavailable(self, get):
        get.return_value = (
            b"You've been blocked by network security. To continue, log in to your Reddit account."
        )
        result = monitor.fetch_reader("https://www.reddit.com/r/claude/comments/example", "Reddit test")
        self.assertFalse(result.ok)
        self.assertIn("login/challenge", result.detail)

    @patch("monitor.http_get")
    def test_reader_marks_threads_login_wall_as_unavailable(self, get):
        get.return_value = (
            b'Log in or sign up for Threads. See what people are talking about and join the conversation.'
        )
        result = monitor.fetch_reader("https://www.threads.com/search/", "Threads test")
        self.assertFalse(result.ok)

    def test_expands_short_x_link_even_if_another_direct_link_exists(self):
        markup = (
            b'<html><body>'
            b'<a href="https://claude.ai/referral/Direct123">direct pass</a>'
            b'<a href="https://t.co/AbCd123">short pass</a>'
            b'</body></html>'
        )
        with patch("monitor.expand_tco", return_value="https://claude.ai/referral/Short456?x=1"):
            hits = monitor.parse_nitter_page(markup, "claude pass")
        self.assertEqual(
            [hit.url for hit in hits],
            [
                "https://claude.ai/referral/Direct123",
                "https://claude.ai/referral/Short456",
            ],
        )

    @patch("monitor.http_get")
    def test_reader_preserves_page_text_for_weekly_thread_discovery(self, get):
        page = (
            "Weekly Guest Pass Thread\\n"
            "https://www.reddit.com/r/claude/comments/1yxcanx/weekly_guest_pass_thread/\\n"
            "https://claude.ai/referral/AbC123xyz"
        ).encode("utf-8")
        get.return_value = page
        result = monitor.fetch_reader("https://www.reddit.com/r/claude/search/", "Reddit test")
        self.assertEqual(result.raw_text, page.decode("utf-8"))
        self.assertIn("1yxcanx", monitor.find_reddit_thread(result.raw_text))


class NotificationTests(unittest.TestCase):
    def test_batches_multiple_links_into_one_readable_message(self):
        hit_a = monitor.Hit(
            "https://claude.ai/referral/AbC123xyz",
            "Bluesky",
            "https://bsky.app/profile/example.com/post/1",
            "Guest pass shared",
            "",
            "2026-12-31T10:00:00Z",
        )
        hit_b = monitor.Hit(
            "https://claude.ai/referral/Def456uvw",
            "X (public index)",
            "https://x.com/example/status/123",
            "Claude Pro invite",
            "",
            "",
        )
        message = monitor.format_alert_batch([(hit_a, []), (hit_b, [])], queued_count=4)
        self.assertIn("AbC123xyz", message)
        self.assertIn("Def456uvw", message)
        self.assertIn("4 additional new link(s)", message)
        self.assertEqual(message.count("OPEN REFERRAL LINK"), 2)

    @patch("monitor.time.sleep")
    @patch("monitor.urllib.request.urlopen")
    def test_retries_temporary_telegram_network_failure(self, urlopen, _sleep):
        urlopen.side_effect = [
            URLError("connection reset by peer"),
            io.BytesIO(b'{"ok": true, "result": {}}'),
        ]
        monitor.telegram_send("private-token", "123456", "test")
        self.assertEqual(urlopen.call_count, 2)


if __name__ == "__main__":
    unittest.main()
