import os, time, unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import daily_digest as d


class DigestTests(unittest.TestCase):
    def test_clean_title_strips_html_and_outlet(self):
        self.assertEqual(d.clean_title("<b>SET ปิดบวก</b> - Bangkok Post", True), "SET ปิดบวก")
        self.assertEqual(d.clean_title("Fed holds rates - steady", False), "Fed holds rates - steady")

    def test_dedupe_key_ignores_case_and_punctuation(self):
        self.assertEqual(d.dedupe_key("Fed Holds Rates!"), d.dedupe_key("fed holds rates"))

    def test_is_fresh(self):
        old = time.gmtime(time.time() - 48 * 3600)
        new = time.gmtime(time.time() - 3600)
        self.assertFalse(d.is_fresh({"published_parsed": old}))
        self.assertTrue(d.is_fresh({"published_parsed": new}))
        self.assertTrue(d.is_fresh({}))

    def test_strip_links(self):
        self.assertNotIn("http", d.strip_links("ข่าว https://example.com/a เด่น"))

    def test_split_chunks_respects_limit(self):
        text = "\n".join(["บรรทัด" * 50] * 30)
        chunks = d.split_chunks(text, 500)
        self.assertTrue(all(len(c) <= 500 for c in chunks))
        self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", ""))

    def test_prompt_has_no_urls_and_picks_mode(self):
        morning = datetime(2026, 12, 21, 7, 30, tzinfo=ZoneInfo("Asia/Bangkok"))
        evening = datetime(2026, 12, 21, 16, 30, tzinfo=ZoneInfo("Asia/Bangkok"))
        p1 = d.build_prompt(morning, [("หุ้นสหรัฐ", "Stocks rise")], ["S&P 500: 1.00 (+1.00%)"])
        p2 = d.build_prompt(evening, [], [])
        self.assertIn("สรุปเช้า", p1)
        self.assertIn("สรุปบ่าย", p2)
        self.assertNotIn("http", p1)

    def test_main_sends_summary_without_links(self):
        env = {"ANTHROPIC_API_KEY": "k", "DISCORD_WEBHOOK_URL": "https://discord.test/hook"}
        sent = []

        def fake_post(url, **kw):
            r = mock.Mock()
            r.status_code = 200
            if "anthropic" in url:
                r.json.return_value = {"content": [{"type": "text", "text": "**📌 สรุป**\n- ข่าว https://x.com/a"}]}
            else:
                sent.append(kw["json"]["content"])
                r.status_code = 204
            return r

        with mock.patch.dict(os.environ, env), \
             mock.patch.object(d, "collect_headlines", return_value=([("หุ้นสหรัฐ", "Stocks rise")], 0)), \
             mock.patch.object(d, "collect_markets", return_value=["SET: 1.00 (+0.10%)"]), \
             mock.patch.object(d.requests, "post", side_effect=fake_post):
            self.assertEqual(d.main(), 0)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("http", sent[0])
        self.assertIn("สรุปตลาด", sent[0])

    def test_digest_webhook_preferred_and_falls_back(self):
        both = {"DISCORD_DIGEST_WEBHOOK_URL": "https://d.test/digest", "DISCORD_WEBHOOK_URL": "https://d.test/alert"}
        with mock.patch.dict(os.environ, both, clear=True):
            self.assertEqual(d.webhook_url(), "https://d.test/digest")
        empty_digest = {"DISCORD_DIGEST_WEBHOOK_URL": "", "DISCORD_WEBHOOK_URL": "https://d.test/alert"}
        with mock.patch.dict(os.environ, empty_digest, clear=True):
            self.assertEqual(d.webhook_url(), "https://d.test/alert")

    def test_main_fails_without_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(d.main(), 1)


if __name__ == "__main__":
    unittest.main()
