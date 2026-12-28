import unittest
from unittest.mock import Mock, patch

from comment_video.composer import plan_comment_schedule
from comment_video import telegram_handler as th


def _items(*times):
    return [{"id": i, "start_time": t} for i, t in enumerate(times)]


class TestPlanCommentSchedule(unittest.TestCase):
    def test_default_auto_even_spacing(self):
        sched = plan_comment_schedule(18.0, _items(None, None, None))
        times = [round(t, 2) for _, t in sched]
        self.assertEqual(times, [4.5, 9.0, 13.5])

    def test_bulk_start_after(self):
        sched = plan_comment_schedule(15.0, _items(None, None, None, None), start_after=5.0)
        times = [round(t, 2) for _, t in sched]
        self.assertEqual(times, [5.0, 7.5, 10.0, 12.5])

    def test_mixed_anchors_and_auto_interpolation(self):
        sched = plan_comment_schedule(15.0, _items(1.0, None, 5.0, None, None))
        ids = [c["id"] for c, _ in sched]
        times = [round(t, 2) for _, t in sched]
        self.assertEqual(ids, [0, 1, 2, 3, 4])
        self.assertEqual(times, [1.0, 3.0, 5.0, 8.33, 11.67])

    def test_leading_auto_before_anchor_with_start_after(self):
        sched = plan_comment_schedule(15.0, _items(None, 5.0, None), start_after=3.0)
        times = [round(t, 2) for _, t in sched]
        self.assertEqual(times, [4.0, 5.0, 10.0])

    def test_out_of_order_manual_times_sorted_chronologically(self):
        sched = plan_comment_schedule(15.0, _items(8.0, 2.0, None))
        ids = [c["id"] for c, _ in sched]
        times = [round(t, 2) for _, t in sched]
        self.assertEqual(ids, [1, 0, 2])
        self.assertEqual(times, [2.0, 8.0, 11.5])

    def test_same_second_and_clamping(self):
        sched = plan_comment_schedule(10.0, _items(5.0, 5.0, 25.0))
        times = [round(t, 2) for _, t in sched]
        self.assertEqual(times, [5.0, 5.0, 9.85])
        self.assertTrue(all(times[i] <= times[i + 1] for i in range(len(times) - 1)))


class TestTelegramTimingUX(unittest.TestCase):
    def test_parse_timing_command(self):
        self.assertEqual(th.parse_timing_command("5s", 5), {"action": "bulk", "start_after": 5.0})
        self.assertEqual(th.parse_timing_command("hepsi 5.5", 5), {"action": "bulk", "start_after": 5.5})
        self.assertEqual(th.parse_timing_command("1:1 2:5", 5), {"action": "items", "updates": {0: 1.0, 1: 5.0}})
        self.assertEqual(th.parse_timing_command("1=1.5s 3=oto", 5), {"action": "items", "updates": {0: 1.5, 2: None}})
        self.assertEqual(th.parse_timing_command("oto", 5), {"action": "reset"})
        self.assertEqual(th.parse_timing_command("3.5", 5, timing_target=2), {"action": "items", "updates": {2: 3.5}})
        self.assertIsNone(th.parse_timing_command("/video_status", 5))
        self.assertIsNone(th.parse_timing_command("https://www.instagram.com/reel/abc/", 5))
        self.assertEqual(th.parse_timing_command("9:5", 5)["action"], "error")

    def test_callback_and_text_shorthand_flow(self):
        comments = [
            {"id": str(i), "author_handle": f"u{i}", "text": f"Yorum {i}", "likes": 1000 * (6 - i)}
            for i in range(5)
        ]
        sid = "cv_testtiming"
        sess = {
            "url": "https://www.instagram.com/reel/DhbEDMzIDcX/",
            "fetch_res": {"platform": "instagram", "comments": comments},
            "comments": comments,
            "selected": [0, 1, 2],
            "start_after": None,
            "timings": {},
            "ui_mode": "main",
            "timing_target": None,
            "min_likes": 1000,
            "is_anonymous": False,
            "chat_id": -100,
            "thread_id": 7,
            "status_msg_id": 55,
        }
        edit, send, delete, answer = Mock(), Mock(), Mock(), Mock()
        with patch.dict(th.CV_SESSIONS, {sid: sess}, clear=True):
            # 1. Open timing menu
            cb = {"id": "cb1", "data": f"cv_tmenu:{sid}", "message": {"chat": {"id": -100}, "message_id": 55}}
            self.assertTrue(th.handle_comment_video_callback(cb, edit_msg_func=edit, answer_cb_func=answer))
            self.assertEqual(sess["ui_mode"], "timing")

            # 2. Bulk 5s+ via button
            cb2 = {"id": "cb2", "data": f"cv_tbulk:{sid}:5", "message": {"chat": {"id": -100}, "message_id": 55}}
            self.assertTrue(th.handle_comment_video_callback(cb2, edit_msg_func=edit, answer_cb_func=answer))
            self.assertEqual(sess["start_after"], 5.0)

            # 3. Per-comment shorthand via text message ("1:1 2:6.5")
            self.assertTrue(th.handle_comment_video_message(
                -100, 99, "1:1 2:6.5", message_thread_id=7,
                send_msg_func=send, edit_msg_func=edit, delete_msg_func=delete
            ))
            self.assertEqual(sess["timings"], {0: 1.0, 1: 6.5})
            delete.assert_called_once_with(-100, 99)

            # 4. Run build and verify start_after & comment_timings forwarded
            with patch.object(th.threading, "Thread", side_effect=lambda target, **kw: Mock(start=target)), \
                 patch.object(th, "_run_build_and_upload") as run_build:
                cb_run = {"id": "cb3", "data": f"cv_run:{sid}", "message": {"chat": {"id": -100}, "message_id": 55}}
                self.assertTrue(th.handle_comment_video_callback(cb_run, edit_msg_func=edit, answer_cb_func=answer))
                run_build.assert_called_once()
                self.assertEqual(run_build.call_args.kwargs["start_after"], 5.0)
                self.assertEqual(run_build.call_args.kwargs["comment_timings"], {0: 1.0, 1: 6.5})


if __name__ == "__main__":
    unittest.main()
