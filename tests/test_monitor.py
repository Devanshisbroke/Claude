import unittest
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


class SocialPostTests(unittest.TestCase):
    def test_finds_weekly_reddit_guest_pass_thread(self):
        markdown = (
            "Current thread: "
            "https://www.reddit.com/r/claude/comments/1yxcanx/"
            "weekly_guest_pass_thread_give_and_request_passes/"
        )
        self.assertIn("1yxcanx", monitor.find_reddit_thread(markdown))

    @patch("monitor.http_get")
    def test_bluesky_retries_searchposts_compatibility_route(self, get):
        import json
        from urllib.error import HTTPError
        get.side_effect = [
            HTTPError("https://public.api.bsky.app/example", 403, "Forbidden", None, None),
            json.dumps({"posts": []}).encode("utf-8"),
        ]
        result = monitor.fetch_bluesky_query("claude.ai/referral")
        self.assertTrue(result.ok)
        self.assertEqual(get.call_count, 2)
        self.assertIn("SEARCHPOSTS", get.call_args_list[1].args[0])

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

    def test_finds_weekly_reddit_guest_pass_thread(self):
        markdown = (
            "Current thread: "
            "https://www.reddit.com/r/claude/comments/1yxcanx/"
            "weekly_guest_pass_thread_give_and_request_passes/"
        )
        self.assertIn("1yxcanx", monitor.find_reddit_thread(markdown))


if __name__ == "__main__":
    unittest.main()
