"""ชุดทดสอบออฟไลน์ ไม่ส่งข้อความจริงและไม่แก้ไฟล์ state.json ที่ใช้งานอยู่"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import requests

import fed_market_alert as bot


def history(*prices):
    return pd.DataFrame({"Close": prices}, index=pd.date_range("2026-01-01", periods=len(prices)))


class TestAlerts(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {
            "RUN_ONCE": "1", "DISCORD_WEBHOOK_URL": "https://example.invalid/private"
        }, clear=True))
        self.enterContext(patch.object(bot, "STATE_FILE", Path(temp) / "state.json"))
        self.enterContext(patch.object(bot, "FEEDS", {"Fed": ("https://example.invalid", False)}))
        self.enterContext(patch.object(bot, "WATCHLIST", {"^GSPC": 1.5}))
        self.get = self.enterContext(patch.object(bot.requests, "get"))
        self.get.return_value.content = b'<rss version="2.0"><channel/></rss>'
        self.post = self.enterContext(patch.object(bot.requests, "post", return_value=Mock(status_code=204)))
        self.ticker = self.enterContext(patch.object(bot.yf, "Ticker")).return_value
        self.ticker.history.return_value = history(100, 100)

    def news(self, title):
        self.get.return_value.content = (
            f'<rss version="2.0"><channel><item><title>{title}</title></item></channel></rss>'
        ).encode()

    def test_first_run_duplicate_and_new_article(self):
        self.news("first")
        self.assertEqual(bot.main(), 0)
        self.post.assert_not_called()
        self.news("second")
        self.assertEqual(bot.main(), 0)
        self.assertEqual(bot.main(), 0)
        self.post.assert_called_once()
        self.assertIn("second", self.post.call_args.kwargs["json"]["content"])

    def test_partial_channel_failure_retries_only_unsent_items(self):
        os.environ.update(TELEGRAM_BOT_TOKEN="token", TELEGRAM_CHAT_ID="123")
        bot.main()
        self.news("event")
        self.ticker.history.return_value = history(100, 103)
        self.post.side_effect = lambda url, **kw: Mock(status_code=503 if "telegram" in url else 204)
        self.assertEqual(bot.main(), 1)
        self.assertEqual(self.post.call_count, 4)
        self.post.reset_mock(side_effect=True)
        self.assertEqual(bot.main(), 0)
        self.assertEqual(self.post.call_count, 2)
        self.assertTrue(all("telegram" in call.args[0] for call in self.post.call_args_list))
        self.assertEqual(bot.main(), 0)
        self.assertEqual(self.post.call_count, 2)

    def test_no_channel(self):
        del os.environ["DISCORD_WEBHOOK_URL"]
        for mode in ["0", "1"]:
            os.environ["TEST_MESSAGE"] = mode
            self.assertEqual(bot.main(), 1)
        self.post.assert_not_called()
        self.assertFalse(bot.STATE_FILE.exists())

    def test_test_mode_propagates_errors_without_logging_secret(self):
        os.environ["TEST_MESSAGE"] = "1"
        self.post.side_effect = requests.Timeout("https://example.invalid/private")
        self.assertEqual(bot.main(), 1)
        self.assertNotIn("private", self.log.getvalue())
        self.post.side_effect = None
        self.assertEqual(bot.main(), 0)
        self.get.assert_not_called()
        self.ticker.history.assert_not_called()
        self.assertFalse(bot.STATE_FILE.exists())

    def test_exact_threshold_and_trading_date(self):
        self.ticker.history.return_value = history(100, 101.5)
        self.assertEqual(bot.main(), 0)
        self.assertEqual(bot.main(), 0)
        self.post.assert_called_once()
        self.assertIn("2026-01-02", self.post.call_args.kwargs["json"]["content"])
        self.ticker.history.return_value = history(100, 100, 98.5)
        self.assertEqual(bot.main(), 0)
        self.assertEqual(self.post.call_count, 2)

    def test_one_row_fallback(self):
        self.ticker.history.return_value = history(102)
        self.ticker.history_metadata = {"range": "1d", "chartPreviousClose": 100}
        self.assertEqual(bot.price_change("^SET.BK"), ("2026-01-01", 2.0))
        self.assertEqual(self.ticker.history.call_args.kwargs["period"], "1d")

    def test_unusable_prices_do_not_create_alert(self):
        self.ticker.history_metadata = {"range": "5d", "chartPreviousClose": 100}
        for frame in [history(105), history(), history(0, 102), history(100, float("nan"))]:
            self.ticker.history.return_value = frame
            self.assertEqual(bot.main(), 1)
        self.post.assert_not_called()

    def test_sources_baselined_individually(self):
        bot.FEEDS["US"] = ("other", True)
        self.get.side_effect = [self.get.return_value, requests.HTTPError("403")]
        self.assertEqual(bot.main(), 0)
        self.get.side_effect = None
        self.news("Fed news")
        bot.FEEDS = {"US": ("other", True)}
        self.assertEqual(bot.main(), 0)
        self.post.assert_not_called()
        self.news("Corporate downturn")
        self.assertEqual(bot.main(), 0)
        self.post.assert_not_called()
        self.news("Fed cuts rates")
        self.assertEqual(bot.main(), 0)
        self.post.assert_called_once()

    def test_empty_response_is_not_a_baseline(self):
        self.get.return_value.content = b""
        self.assertEqual(bot.main(), 1)
        self.news("old")
        self.assertEqual(bot.main(), 0)
        self.post.assert_not_called()

    def test_storage_retains_recent_items(self):
        with patch.object(bot, "MAX_SEEN", 2):
            for title in ["one", "two", "three", "three", "two"]:
                self.news(title)
                self.assertEqual(bot.main(), 0)
            self.assertEqual(self.post.call_count, 2)

    def test_cnbc_fallback_and_recovery_no_duplicate(self):
        bot.FEEDS = {bot.CNBC: ("direct", True)}
        google = {"title": "S&P 500 stocks rebound - CNBC", "id": "google",
                  "link": "https://news.google.com/rss/articles/abc"}
        direct = {"title": "S&amp;P 500 stocks rebound", "id": "direct",
                  "link": "https://www.cnbc.com/article"}
        with patch.object(bot, "read_feed", side_effect=[
            [{"title": "Fed meeting"}], requests.HTTPError("403"), [google], [direct]
        ]) as read:
            self.assertEqual(bot.main(), 0)
            self.assertEqual(bot.main(), 0)
            self.assertEqual(bot.main(), 0)
            self.assertEqual(read.call_args_list[2].args, (bot.CNBC_BACKUP,))
            self.assertEqual(read.call_count, 4)
        self.post.assert_called_once()
        text = self.post.call_args.kwargs["json"]["content"]
        self.assertIn("ผ่าน Google News", text)
        self.assertIn(google["link"], text)
        self.assertIn("bing.com/news/search?q=S%26P+500+stock+market", text)

    def test_cnbc_backup_baseline_and_filter(self):
        bot.FEEDS = {bot.CNBC: ("direct", True)}
        with patch.object(bot, "read_feed", side_effect=[
            [], [{"title": "Stocks climb - CNBC"}],
            requests.Timeout(), [{"title": "S&P stock price in real time - CNBC"},
                                 {"title": "New recipes"}]
        ]):
            self.assertEqual(bot.main(), 0)
            self.assertEqual(bot.main(), 0)
        self.post.assert_not_called()

    def test_cnbc_both_unavailable_does_not_stop_other_feeds(self):
        bot.FEEDS = {bot.CNBC: ("direct", True), "Fed": ("fed", False)}
        with patch.object(bot, "read_feed", side_effect=[
            requests.HTTPError("403"), requests.HTTPError("429"), [{"title": "Policy"}]
        ]):
            self.assertEqual(bot.main(), 0)
            self.assertEqual(bot.load_state(["discord"])["discord"]["feeds"], ["Fed"])

    def test_search_when_article_url_missing_or_too_long(self):
        for link in ["", "not a URL", "https://example.com/" + "a" * 2000]:
            text = bot.news_message("หุ้นไทย", "หุ้นไทย" * 100, link)
            self.assertLessEqual(len(text), 1900)
            self.assertIn("https://www.bing.com/news/search?q=", text)
            self.assertEqual(text.count("https://"), 1)

    def test_legacy_format(self):
        bot.STATE_FILE.write_text(json.dumps({"seen": ["old"], "alerted": ["^GSPC:2026-01-02"]}))
        self.ticker.history.return_value = history(100, 103)
        self.news("new")
        self.assertEqual(bot.main(), 0)
        self.post.assert_called_once()
        self.assertIn("new", self.post.call_args.kwargs["json"]["content"])

    def test_corrupt_state_is_preserved(self):
        bot.STATE_FILE.write_text("{")
        with self.assertRaises(json.JSONDecodeError):
            bot.main()
        self.assertEqual(bot.STATE_FILE.read_text(), "{")
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
