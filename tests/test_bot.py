"""Çevrimdışı regresyon testleri. Telegram, Instagram veya X'e veri gönderilmez."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import node_runner
import twitter_radar as radar
import profile_tweet_radar as profile_radar
import bot
from dedup_engine import DedupEngine
from history_store import HistoryStore


class Runner(unittest.TestCase):
    def test_resource_retry(self):
        fail = subprocess.CompletedProcess([], 1, "", "node[629280]: pthread_create: Resource temporarily unavailable")
        ok = subprocess.CompletedProcess([], 0, "ok", "")
        with patch.object(node_runner, "_execute", side_effect=[fail, ok]) as run, patch("time.sleep"):
            self.assertEqual(node_runner.run_node(["test"], timeout=2), ok)
            self.assertEqual(run.call_count, 2)
        with patch.object(node_runner, "_execute", return_value=fail) as run, patch("time.sleep"):
            with self.assertRaises(node_runner.NodeCapacityError):
                node_runner.run_node(["test"], timeout=2)
            self.assertEqual(run.call_count, 2)

    def test_other_failure_not_retried(self):
        fail = subprocess.CompletedProcess([], 1, "", "Tweet could not be loaded")
        with patch.object(node_runner, "_execute", return_value=fail) as run:
            self.assertEqual(node_runner.run_node(["test"], timeout=2), fail)
            run.assert_called_once()

    def test_serial(self):
        lock = threading.Lock()
        def worker(*args, **kwargs):
            self.assertTrue(lock.acquire(False))
            time.sleep(.025)
            lock.release()
            return subprocess.CompletedProcess([], 0, "", "")
        with patch.object(node_runner, "_execute", side_effect=worker), ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda i: node_runner.run_node([str(i)], timeout=1), range(12)))

    def test_real_node_timeout_and_large_output(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            node_runner.run_node(["-e", "setInterval(()=>{},1000)"], timeout=.25)
        result = node_runner.run_node(["-e", "console.log(JSON.stringify('ğ'.repeat(200000)))"], timeout=4)
        self.assertEqual(len(json.loads(result.stdout)), 200000)


class BotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.history = HistoryStore(os.path.join(self.tmp.name, "test.json"))
        self.engine = DedupEngine(data_dir=self.tmp.name, sync_on_init=False)
        for name in ("send_message", "send_chat_action", "edit_message", "delete_message"):
            self.enterContext(patch.object(bot, name, return_value=None))
        self.enterContext(patch.object(bot, "history_store", self.history))
        self.enterContext(patch.object(bot, "dedup_engine", self.engine))
        self.enterContext(patch.object(radar, "dedup_engine", self.engine))
        self.enterContext(patch.object(bot.topic_manager, "get_role_for_thread", return_value="test"))
        self.post = self.enterContext(patch("requests.post"))
        self.post.return_value.json.return_value = {"ok": True}
        self.get = self.enterContext(patch("requests.get"))
        self.get.return_value.json.return_value = {"tweet": {
            "id": "1234567890123456789", "lang": "tr", "text": "Bir şey söyleyecektim ama unuttum. Sizde de oluyor mu?",
            "author": {"screen_name": "deneme", "name": "Örnek & <Yazar>"}, "likes": 3412, "replies": 421}}
        self.tweet = {"id": "1234567890123456789", "author": "deneme", "text": "Örnek metin",
                      "url": "https://x.com/deneme/status/1234567890123456789", "likes": 8910,
                      "replies": 452, "retweets": 531, "createdAt": datetime.now(timezone.utc).isoformat()}
        radar._search_cache.clear()

    def update(self, text):
        bot.handle_update({"message": {"text": text, "chat": {"type": "supergroup", "id": -1},
                                      "message_id": 18, "message_thread_id": 42}})

    def test_url_pillow_png(self):
        with patch.object(bot, "run_node", side_effect=node_runner.NodeCapacityError("pthread_create")), \
             patch.object(bot, "fetch_qualifying_replies") as replies:
            self.update("/url " + self.tweet["url"])
            replies.assert_not_called()
        self.post.assert_called_once()
        args = self.post.call_args.kwargs
        self.assertEqual(args["data"]["message_thread_id"], 42)
        self.assertIn("Örnek &amp; &lt;Yazar&gt;", args["data"]["caption"])
        with Image.open(io.BytesIO(args["files"]["document"][1])) as img:
            self.assertEqual(img.size, (1080, 1350))
            self.assertTrue(img.getbbox())
        self.get.assert_called_once()

    def test_no_incomplete_card_for_media(self):
        self.get.return_value.json.return_value["tweet"]["media"] = {"photos": [{"url": "image"}]}
        with patch.object(bot, "run_node", side_effect=node_runner.NodeCapacityError("pthread_create")):
            self.update("/url " + self.tweet["url"])
        self.post.assert_not_called()

    def test_ig_with_reply(self):
        with patch.object(bot, "render_tweet_to_canvas", return_value=(io.BytesIO(b"png"), {"photoUrls":[]}, None)) as render, \
             patch.object(bot, "fetch_qualifying_replies", return_value=[{"id":"12", "likes":350}]):
            self.update("/ig " + self.tweet["url"])
        self.assertEqual(render.call_count, 2)
        self.assertTrue(self.post.call_args.args[0].endswith("/sendMediaGroup"))
        self.assertEqual(len(self.post.call_args.kwargs["files"]), 2)
        self.get.assert_not_called()

    def test_rejected_document(self):
        self.post.return_value.ok = False
        self.post.return_value.status_code = 400
        with patch.object(bot, "render_tweet_to_canvas", return_value=(io.BytesIO(b"png"), {"photoUrls":[]}, None)):
            self.assertFalse(bot.handle_ig_command(-1, 18, self.tweet["url"], False))
        self.assertFalse(self.history.get_recent_posts())

    def test_alias(self):
        for command in ("/viraltweet", "/radar_now"):
            self.assertEqual(bot.topic_manager.determine_command_role(command), "tweet")
            with patch.object(bot, "start_tweet_radar") as run:
                self.update(command)
                run.assert_called_once()
                self.assertEqual(run.call_args.args, (bot.trigger_radar_delivery, -1, 42, 18))
                self.assertTrue(run.call_args.kwargs.get("background"))

    def test_radar_overlap(self):
        with bot._tweet_radar_lock:
            fn = Mock()
            self.assertIsNone(bot.start_tweet_radar(fn, -1))
            fn.assert_not_called()
        self.assertTrue(bot.start_tweet_radar(lambda *_: True, -1))

    def test_cache_keys(self):
        with patch.object(radar, "load_twitter_credentials", return_value=("test", "test")), \
             patch.object(radar, "run_search", side_effect=lambda query,*a: {"success": True, "query":query, "tweets":[]}) as run:
            first = radar.search_viral_tweets()
            second = radar.search_viral_tweets(min_retweets=150)
            self.assertNotEqual(first["query"], second["query"])
            self.assertEqual(first, radar.search_viral_tweets())
            self.assertEqual(run.call_count, 2)

    def test_search_selection_and_release(self):
        tweets = [{**self.tweet, "id": str(i), "likes": 12000, **change} for i, change in enumerate(
            ({"has_video":True}, {"lang":"en"}, {"text":"çekiliş"}, {"is_promoted":True}), 91)]
        with patch.object(radar, "search_viral_tweets", return_value={"success":True, "tweets": tweets + [self.tweet]}):
            best, count, error = radar.find_top_new_viral_tweet()
            self.assertEqual((best, count, error), (self.tweet, 1, None))
            self.assertIsNone(radar.find_top_new_viral_tweet()[0])
            with patch.object(bot, "render_tweet_to_canvas", return_value=(None, None, "pthread_create")):
                self.assertFalse(bot.deliver_ai_curated_tweet(-1, best, {})[0])
            self.engine.reload()
            self.assertEqual(radar.find_high_reply_viral_tweet()[0], best)

    def test_cross_scheduler(self):
        with patch("radar_store.radar_store.mark_sent") as twitter, patch("reels_store.reels_store.mark_sent") as reels:
            self.engine.confirm("abcd123", url="https://www.instagram.com/reel/abcd123/")
            self.engine.confirm("12234566", url="https://x.com/demo/status/12234566")
            twitter.assert_not_called()
            reels.assert_not_called()
            self.engine.reload()
            self.assertTrue(self.engine.is_sent("12234566"))
            self.assertTrue(self.engine.is_sent("abcd123"))

    def test_actual_ig_metrics_only(self):
        for kind, text in [("tweet","örnek"), ("instagram_reel","REELS")]:
            pid = self.history.add_post(kind, "manual", "", "a", text, {"likes":9999})
            self.history.update_results(pid, likes=123, comments=0, tag="tuttu")
        prompt = self.history.format_few_shot_prompt_section("tweet")
        self.assertIn("IG beğeni 123 | IG yorum 0", prompt)
        self.assertNotIn("9,999", prompt)
        self.assertNotIn("REELS", prompt)

    def test_subq_delivers_one_album_with_five_qualified_replies(self):
        insufficient = {**self.tweet, "id": "61", "url": "https://x.com/a/status/61",
                        "text": "Another source post"}
        replies = [{"id": str(i), "likes": 101 + i, "text": f"Reply {i}"} for i in range(5)]
        self.enterContext(patch.dict(os.environ, {"SUBQ_API_KEY": "test"}))
        self.enterContext(patch.object(profile_radar, "collect_profile_candidates",
                                       return_value=[insufficient, self.tweet]))
        self.enterContext(patch.object(profile_radar, "decide", side_effect=[
            {"suitable": {"noul": 0.95}, "non_hostile": {"noul": 0.95}, "topic": {"choice": "daily_life"}},
            {"suitable": {"noul": 0.95}, "non_hostile": {"noul": 0.95}, "topic": {"choice": "dating"}},
            {"quality": {"score": 3.6}, "angle": {"choice": "debate"},
             **{f"reply_{i}": {"noul": 0.9} for i in range(5)}},
        ]))
        fetch = self.enterContext(patch.object(bot, "fetch_qualifying_replies",
                                             side_effect=[replies[:4], replies]))
        self.enterContext(patch.object(bot, "render_tweet_to_canvas",
                                       side_effect=lambda *a, **kw: (io.BytesIO(b"png"), {}, None)))
        self.enterContext(patch.object(bot.backup_manager, "notify_data_changed"))
        self.enterContext(patch.object(bot, "radar_store"))
        self.assertTrue(bot.start_tweet_radar(bot.trigger_radar_delivery, -1, 42, 18))
        self.assertEqual(fetch.call_args.kwargs["min_likes"], 101)
        posts = self.history.get_recent_posts()
        self.assertEqual([(p["link"], p["delivery_mode"]) for p in posts], [(self.tweet["url"], "subq")])
        self.assertEqual(len(posts[0]["selected_replies"]), 5)
        self.post.assert_called_once()
        self.assertTrue(self.post.call_args.args[0].endswith("/sendMediaGroup"))
        self.assertEqual(len(self.post.call_args.kwargs["files"]), 6)

    def test_subq_fallback_delivers_when_fewer_than_five_100_like_replies(self):
        strong3 = [{"id": str(i), "likes": 140 + i, "text": f"Strong {i}"} for i in range(3)]
        extra = strong3 + [{"id": "10", "likes": 65, "text": "Good 1"}, {"id": "11", "likes": 42, "text": "Good 2"}]
        self.enterContext(patch.dict(os.environ, {"SUBQ_API_KEY": "test"}))
        self.enterContext(patch.object(profile_radar, "collect_profile_candidates", return_value=[self.tweet]))
        self.enterContext(patch.object(profile_radar, "decide", side_effect=[
            {"suitable": {"noul": 0.92}, "non_hostile": {"noul": 0.95}, "topic": {"choice": "daily_life"}},
            {"quality": {"score": 3.1}, "angle": {"choice": "humor"},
             **{f"reply_{i}": {"noul": 0.88} for i in range(5)}},
        ]))
        fetch = self.enterContext(patch.object(bot, "fetch_qualifying_replies", side_effect=[strong3, extra]))
        self.enterContext(patch.object(bot, "render_tweet_to_canvas",
                                       side_effect=lambda *a, **kw: (io.BytesIO(b"png"), {}, None)))
        self.enterContext(patch.object(bot.backup_manager, "notify_data_changed"))
        self.enterContext(patch.object(bot, "radar_store"))
        self.assertTrue(bot.start_tweet_radar(bot.trigger_radar_delivery, -1, 42, 18))
        self.assertEqual([c.kwargs["min_likes"] for c in fetch.call_args_list], [101, 15])
        self.post.assert_called_once()
        media_json = json.loads(self.post.call_args.kwargs["data"]["media"])
        self.assertIn("3 tanesi 100+", media_json[0]["caption"])

    def test_history_viral_score_rewards_saves_and_shares_over_raw_views(self):
        high_save = {"views": 10000, "likes": 500, "saves": 400, "shares": 250, "comments": 80}
        passive_views = {"views": 15000, "likes": 300, "saves": 10, "shares": 5, "comments": 2}
        self.assertGreater(
            self.history._viral_result_score(high_save),
            self.history._viral_result_score(passive_views),
        )
        # Yalnızca views girilmiş eski kayıtlarla tam uyumluluk
        self.assertEqual(self.history._viral_result_score({"views": 12000}), 12000.0)


    def test_x_search_cli(self):
        fixture = Path(__file__).with_name("offline_search.cjs").resolve()
        for status in [200, 429]:
            with patch.dict(os.environ, NODE_OPTIONS=f"--require={fixture}", TEST_HTTP=str(status),
                            CHROME_PATH=sys.executable):
                data = radar.run_search("test", "fake", "fake")
            if status == 200:
                self.assertTrue(data["success"], data)
                self.assertEqual(len(data["tweets"]), 300)
                self.assertEqual(data["tweets"][0]["likes"], 299)
            else:
                self.assertFalse(data["success"])
                self.assertIn("429", data["error"])

    def test_x_search_detects_document_403(self):
        fixture = Path(__file__).with_name("offline_search.cjs").resolve()
        with patch.dict(os.environ, NODE_OPTIONS=f"--require={fixture}", TEST_DOCUMENT_HTTP="403",
                        CHROME_PATH=sys.executable):
            data = radar.run_search("test", "fake", "fake", timeout=5)
        self.assertFalse(data["success"])
        self.assertIn("HTTP 403", data["error"])

    def test_x_search_parses_relay_ssr_html(self):
        fixture = Path(__file__).with_name("offline_search.cjs").resolve()
        with patch.dict(os.environ, NODE_OPTIONS=f"--require={fixture}", TEST_SSR_HTML="1",
                        CHROME_PATH=sys.executable):
            data = radar.run_search("test", "fake", "fake", mode="top", timeout=5)
        self.assertTrue(data["success"], data)
        self.assertEqual(len(data["tweets"]), 1)
        tweet = data["tweets"][0]
        self.assertEqual(tweet["id"], "2134231192954388844")
        self.assertEqual(tweet["author"], "deneme_ssr")
        self.assertEqual(tweet["author_followers"], 1850)
        self.assertEqual(tweet["likes"], 2124)
        self.assertEqual(tweet["replies"], 270)
        self.assertEqual(tweet["views"], 26718)
        self.assertEqual(tweet["lang"], "tr")
        self.assertEqual(tweet["text"], "Yeni Relay SSR metni")
        self.assertTrue(tweet["createdAt"].endswith("Z"))

    def test_busy_radar_reports_stage_without_starting_another_scan(self):
        with bot._tweet_radar_lock, patch.object(bot, "_tweet_radar_stage", "X search 2/5"):
            target = Mock()
            self.assertIsNone(bot.start_tweet_radar(target, -1, 42, 18, background=True))
            target.assert_not_called()
        self.assertIn("X search 2/5", bot.send_message.call_args.args[1])

    def test_unknown_delivery_not_retried(self):
        self.post.side_effect = bot.requests.Timeout()
        with patch.object(bot, "render_tweet_to_canvas", return_value=(io.BytesIO(b"png"), {"photoUrls":[]}, None)), \
             patch.object(bot, "fetch_qualifying_replies", return_value=[{"id":"12", "likes":350}]):
            with self.assertRaises(bot.DeliveryUnknown):
                bot.handle_ig_command(-1, None, self.tweet["url"], is_radar=True)
        self.post.assert_called_once()
