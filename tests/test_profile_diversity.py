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
    def test_six_topics_each_get_first_turn_even_when_search_times_out(self):
        first = [radar._topic_lanes({"profile_lane_cursor": i}, False)[0][0] for i in range(6)]
        self.assertEqual(set(first), set(radar.TOPIC_LABELS))
        self.assertEqual(len(first), len(set(first)))
        self.assertEqual(first[:3], ["daily_life", "viral_humor", "dating"])

    def test_underrepresented_topics_precede_repeated_deliveries(self):
        cfg = {"profile_lane_cursor": 1, "recent_profile_topics": ["viral_humor", "dating", "dating"]}
        ordered = radar._topic_priority(cfg)
        self.assertLess(ordered.index("daily_life"), ordered.index("dating"))
        self.assertLess(ordered.index("participation"), ordered.index("viral_humor"))

    def test_search_budget_still_gets_rotated_first_topic(self):
        with patch.object(radar, "search_viral_tweets", return_value={"success": True, "tweets": []}) as search, \
             patch.object(radar.time, "monotonic", side_effect=[0, 0, 119]):
            radar.collect_profile_candidates({"profile_lane_cursor": 4})
        self.assertEqual(search.call_count, 1)
        self.assertIn("kaç dakika", search.call_args.kwargs["query_terms"])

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

    def test_ordinary_dating_meme_passes_and_recent_topic_is_deprioritized(self):
        answers = [main_result("dating"), replies_result(), main_result("daily_life"), replies_result()]
        with patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1), make_tweet(2)]), \
                patch.object(radar, "decide", side_effect=answers):
            packages, _ = radar.find_profile_packages({"recent_profile_topics": ["dating", "dating"]},
                Mock(return_value=make_replies()), Mock(return_value=b"image"))
        self.assertEqual([p["topic"] for p in packages], ["daily_life", "dating"])

    def test_rejected_reply_cards_never_sent(self):
        with patch.object(radar, "decide", return_value=replies_result([0.05, 0.95, 0.95, 0.95, 0.95, 0.95])):
            package = radar._score_reply_package("fake", make_tweet(1), b"cover", {"topic": "dating"},
                make_replies(), 5, Mock(return_value=b"image"), time.monotonic()+90, Counter(), None, "1/1")
        self.assertIsNotNone(package)
        self.assertEqual(len(package["replies"]), 5)
        self.assertNotIn("0", [r["id"] for r, _ in package["replies"]])

    def test_too_few_approved_cards_rejects_package(self):
        with patch.object(radar, "decide", return_value=replies_result([0.05]*3+[0.95]*3)):
            package = radar._score_reply_package("fake", make_tweet(1), b"cover", {"topic": "daily_life"},
                make_replies(), 5, Mock(return_value=b"image"), time.monotonic()+90, Counter(), None, "1/1")
        self.assertIsNone(package)

    def test_fallback_still_accepts_four_quality_replies(self):
        with patch.dict(os.environ, {"SUBQ_API_KEY": "fake"}), \
                patch.object(radar, "collect_profile_candidates", return_value=[make_tweet(1)]), \
                patch.object(radar, "decide", side_effect=[main_result("viral_humor"), replies_result([0.95]*4)]):
            fetch = Mock(side_effect=[[], make_replies(4, 20)])
            packages, _ = radar.find_profile_packages({}, fetch, Mock(return_value=b"image"))
        self.assertEqual(len(packages), 1)
        self.assertEqual(packages[0]["topic"], "viral_humor")
        self.assertEqual(packages[0]["tier"], 3)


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
