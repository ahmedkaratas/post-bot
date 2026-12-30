"""Offline regression tests for profile radar diversity; no X/SubQ/Telegram calls."""
import importlib.util
import os
import sys
import tempfile
import time
import types
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def load_isolated(name, modules=None):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules or {}):
        spec.loader.exec_module(module)
    return module


def load_radar():
    # These network/image adapters are replaced only in the isolated module under test.
    twitter = types.ModuleType("twitter_radar")
    twitter._filter_valid_unseen_tweets = lambda tweets, **kw: (tweets, [], None)
    twitter.parse_tweet_created_at = lambda _: None
    twitter.search_viral_tweets = Mock()
    pil = types.ModuleType("PIL")
    pil.Image = Mock()
    return load_isolated("profile_tweet_radar", {
        "twitter_radar": twitter, "requests": types.ModuleType("requests"), "PIL": pil,
    })


radar = load_radar()


def make_tweet(i):
    return {"id": str(i), "url": "https://x.com/test/status/" + str(i),
            "text": "Test", "replies": 60, "likes": 2000}


def make_replies(n=6, likes=180):
    return [{"id": str(i), "text": "Özgün yanıt", "likes": likes} for i in range(n)]


def main_result(topic, non_hostile=0.95):
    return {"suitable": {"noul": 0.95}, "non_hostile": {"noul": non_hostile},
            "topic": {"choice": topic}}


def replies_result(scores=None):
    values = scores if scores is not None else [0.95] * 6
    return {"quality": {"score": 3.5}, "angle": {"choice": "humor"},
            **{f"reply_{i}": {"noul": score} for i, score in enumerate(values)}}


class DiversityTest(unittest.TestCase):
    def test_focused_topics_each_get_first_turn_even_when_search_times_out(self):
        lane_count = len(radar.TOPIC_LANES)
        first = [radar._topic_lanes({"profile_lane_cursor": i}, False)[0][0] for i in range(lane_count)]
        self.assertEqual(set(first), set(radar.TOPIC_LABELS))
        self.assertEqual(len(first), len(set(first)))
        self.assertEqual(first, ["daily_life", "dating", "participation"])

    def test_underrepresented_topics_precede_repeated_deliveries(self):
        cfg = {"profile_lane_cursor": 0, "recent_profile_topics": ["participation", "dating", "dating"]}
        ordered = radar._topic_priority(cfg)
        self.assertEqual(ordered[0], "daily_life")
        self.assertNotIn("participation", ordered)
        self.assertEqual(ordered, ["daily_life", "dating"])

    def test_rotation_first_slot_is_not_overridden_by_delivery_history(self):
        cfg = {"profile_lane_cursor": 1, "recent_profile_topics": ["participation", "dating", "dating"]}
        self.assertEqual(radar._topic_priority(cfg)[0], "dating")
        lanes = radar._topic_lanes(cfg, False)
        self.assertNotIn("participation", [lane[0] for lane in lanes])
        self.assertEqual(len({lane[0] for lane in lanes}), len(lanes))

    def test_search_budget_still_gets_rotated_first_topic(self):
        with patch.object(radar, "search_viral_tweets", return_value={"success": True, "tweets": []}) as search, \
             patch.object(radar.time, "monotonic", side_effect=[0, 0, 119]):
            radar.collect_profile_candidates({"profile_lane_cursor": 2})
        self.assertEqual(search.call_count, 1)
        self.assertIn("sizce hangisi", search.call_args.kwargs["query_terms"])

    def test_repost_mode_retains_metric_lanes(self):
        lanes = radar._topic_lanes({"min_faves": 5000, "min_retweets": 300}, True)
        self.assertEqual(lanes[0][1], {"min_faves": 5000, "min_retweets": 300})
        self.assertEqual(len(lanes), 2)

    def test_gender_war_or_hostile_main_rejected_before_fetching_replies(self):
        for decision in (main_result("gender_conflict"), main_result("dating", 0.1)):
            with self.subTest(decision=decision), patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                    patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1)]), \
                    patch.object(radar, "decide", return_value=decision):
                fetch = Mock()
                packages, stats = radar.find_profile_packages({}, fetch, Mock(return_value=b"image"))
                self.assertEqual(packages, [])
                self.assertEqual(stats["topic_rejected"], 1)
                fetch.assert_not_called()

    def test_scheduled_ordinary_dating_meme_passes_over_other_eligible_topics(self):
        answers = [main_result("dating"), replies_result(), main_result("daily_life"), replies_result()]
        with patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1), make_tweet(2)]), \
                patch.object(radar, "decide", side_effect=answers):
            packages, _ = radar.find_profile_packages({"profile_lane_cursor": 1, "recent_profile_topics": ["participation"]},
                Mock(return_value=make_replies()), Mock(return_value=b"image"))
        self.assertEqual([p["topic"] for p in packages], ["dating", "daily_life"])

    def test_last_delivered_topic_is_rejected_even_if_from_a_different_search(self):
        answers = [main_result("dating"), main_result("daily_life"), replies_result()]
        with patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1), make_tweet(2)]), \
                patch.object(radar, "decide", side_effect=answers):
            fetch = Mock(return_value=make_replies())
            packages, stats = radar.find_profile_packages({"recent_profile_topics": ["dating"]},
                fetch, Mock(return_value=b"image"))
        self.assertEqual([p["topic"] for p in packages], ["daily_life"])
        self.assertEqual(stats["repeat_topic_rejected"], 1)
        self.assertEqual(fetch.call_count, 1)

    def test_only_repeated_topic_means_no_delivery(self):
        with patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1)]), \
                patch.object(radar, "decide", return_value=main_result("dating")):
            fetch = Mock()
            packages, stats = radar.find_profile_packages({"recent_profile_topics": ["dating"]},
                fetch, Mock(return_value=b"image"))
        self.assertFalse(packages)
        self.assertEqual(stats["repeat_topic_rejected"], 1)
        fetch.assert_not_called()

    def test_repost_radar_does_not_inherit_normal_topic_repeat_ban(self):
        with patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1)]), \
                patch.object(radar, "decide", side_effect=[main_result("dating"), replies_result()]):
            packages, _ = radar.find_profile_packages({"recent_profile_topics": ["dating"]},
                Mock(return_value=make_replies()), Mock(return_value=b"image"), repost_only=True)
        self.assertEqual([p["topic"] for p in packages], ["dating"])

    def test_rejected_reply_cards_never_sent(self):
        with patch.object(radar, "decide", return_value=replies_result([0.05, 0.95, 0.95, 0.95, 0.95, 0.95])):
            package = radar._score_reply_package("fake", make_tweet(1), b"cover", {"topic": "dating"},
                make_replies(), 5, Mock(return_value=b"image"), time.monotonic()+90, Counter(), None, "1/1")
        self.assertIsNotNone(package)
        self.assertEqual(len(package["replies"]), 5)
        self.assertNotIn("0", [r["id"] for r, _ in package["replies"]])

    def test_eight_slide_cap_selects_up_to_seven_replies(self):
        with patch.object(radar, "decide", return_value=replies_result([0.95] * 8)):
            package = radar._score_reply_package("fake", make_tweet(1), b"cover", {"topic": "daily_life"},
                make_replies(8), 5, Mock(return_value=b"image"), time.monotonic()+90, Counter(), None, "1/1")
        self.assertIsNotNone(package)
        self.assertEqual(len(package["replies"]), 7)

    def test_too_few_approved_cards_rejects_package(self):
        with patch.object(radar, "decide", return_value=replies_result([0.05]*3+[0.95]*3)):
            package = radar._score_reply_package("fake", make_tweet(1), b"cover", {"topic": "daily_life"},
                make_replies(), 5, Mock(return_value=b"image"), time.monotonic()+90, Counter(), None, "1/1")
        self.assertIsNone(package)

    def test_fallback_still_accepts_four_quality_replies(self):
        with patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1)]), \
                patch.object(radar, "decide", side_effect=[main_result("participation"), replies_result([0.95]*4)]):
            fetch = Mock(side_effect=[[], make_replies(4, 20)])
            packages, _ = radar.find_profile_packages({}, fetch, Mock(return_value=b"image"))
        self.assertEqual(len(packages), 1)
        self.assertEqual(packages[0]["topic"], "participation")
        self.assertEqual(packages[0]["tier"], 3)

    def test_viral_signals_reward_small_account_outlier_and_bookmarks(self):
        small_outlier = {
            "likes": 2000, "replies": 80, "retweets": 120, "quotes": 90,
            "bookmarks": 1800, "views": 120000, "author_followers": 3000,
        }
        big_passive = {
            "likes": 5000, "replies": 80, "retweets": 120, "quotes": 10,
            "bookmarks": 40, "views": 120000, "author_followers": 400000,
        }
        sig_small = radar.compute_viral_signals(small_outlier)
        sig_big = radar.compute_viral_signals(big_passive)
        self.assertEqual(sig_small["outlier_multiple"], 40.0)
        self.assertGreater(sig_small["viral_score"], sig_big["viral_score"] * 2)

    def test_viral_signals_reward_fresh_breakout_over_stale_tweet(self):
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        fresh = {"likes": 3000, "replies": 100, "bookmarks": 500, "views": 50000,
                 "createdAt": (now - timedelta(hours=6)).isoformat()}
        stale = {"likes": 3000, "replies": 100, "bookmarks": 500, "views": 50000,
                 "createdAt": (now - timedelta(hours=40)).isoformat()}
        with patch.object(radar, "parse_tweet_created_at", side_effect=lambda s: datetime.fromisoformat(s)):
            self.assertGreater(radar._engagement_score(fresh, now_utc=now),
                               radar._engagement_score(stale, now_utc=now))


class StoreTest(unittest.TestCase):
    def test_cursor_and_recent_topics_persist_and_legacy_entries_are_compatible(self):
        # Import without creating repo state through the global singleton.
        source = (ROOT / "radar_store.py").read_text(encoding="utf-8")
        source = source.rsplit("radar_store = RadarStore()", 1)[0]
        namespace = {"__file__": str(ROOT / "radar_store.py")}
        exec(compile(source, str(ROOT / "radar_store.py"), "exec"), namespace)
        with tempfile.TemporaryDirectory() as tmp:
            filename = str(Path(tmp) / "radar.json")
            cls = namespace["RadarStore"]
            store = cls(filename)
            self.assertEqual(store.take_profile_lane_cursor(), 0)
            store.mark_sent("old", likes=123)
            store.mark_sent("1", topic="daily_life")
            restored = cls(filename)
            self.assertEqual(restored.take_profile_lane_cursor(), 1)
            self.assertEqual(restored.get_config()["recent_profile_topics"], ["daily_life"])
            self.assertTrue(restored.is_sent("old"))


if __name__ == "__main__":
    unittest.main()
