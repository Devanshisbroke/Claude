import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor


class ReferralParsingTests(unittest.TestCase):
    def test_extracts_and_normalises_referral(self):
        values = monitor.extract_referrals(
            'Try this: https://claude.ai/referral/Abc_12345?s=share, thanks!'
        )
        self.assertEqual(values, ['https://claude.ai/referral/Abc_12345'])

    def test_ignores_non_referral_claude_urls(self):
        self.assertEqual(monitor.extract_referrals('https://claude.ai/login https://example.com'), [])

    def test_deduplicates_same_referral(self):
        values = monitor.extract_referrals(
            'https://claude.ai/referral/Abc_12345',
            'claude.ai/referral/Abc_12345.'
        )
        self.assertEqual(values, ['https://claude.ai/referral/Abc_12345'])

    def test_parses_rss_result(self):
        xml = b'''<?xml version="1.0"?><rss version="2.0"><channel><item>
          <title>Free Claude Pro pass</title>
          <link>https://x.com/person/status/123</link>
          <description><![CDATA[Here is https://claude.ai/referral/Abc_12345 for a week.]]></description>
          <pubDate>Wed, 30 Dec 2026 12:00:00 GMT</pubDate>
        </item></channel></rss>'''
        hits = monitor.parse_rss_items(xml, 'X test')
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].referral_url, 'https://claude.ai/referral/Abc_12345')
        self.assertEqual(hits[0].source_url, 'https://x.com/person/status/123')


if __name__ == '__main__':
    unittest.main()
