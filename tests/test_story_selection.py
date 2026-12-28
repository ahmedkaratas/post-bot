import unittest
from unittest.mock import patch, Mock
import bot
from comment_video import fetcher as f, telegram_handler as h, pipeline as p

class Story(unittest.TestCase):
    def test_modes(self):
        with patch.object(bot, "send_chat_action"), patch.object(bot, "send_message", return_value=None), patch.object(
                bot, "render_tweet_to_canvas", return_value=(None, None, "stop")) as render:
            for mode in (1, 2, 3):
                with patch.object(bot, "get_design_mode", return_value=mode):
                    for cmd in ("/url", "/ig"):
                        bot.handle_ig_command(1, None, cmd+" https://x.com/u/status/123", cmd == "/ig")
                        self.assertEqual(render.call_args.kwargs["enable_metrics"], cmd == "/ig" and mode != 1)

    def test_page_ranking(self):
        response = Mock()
        a = dict(id="1", text="Örnek yorum", likes="500")
        response.json.side_effect = [dict(replies=[a], cursor=dict(bottom="next")),
                                     dict(replies=[a, dict(a, id="2", likes=900)])]
        with patch.object(f.requests, "get", return_value=response):
            self.assertEqual([c["id"] for c in f.fetch_twitter_comments("123", 500)], ["2", "1"])

    def test_service_error(self):
        with patch.object(f.requests, "get", side_effect=f.requests.Timeout):
            self.assertIn("error", f.fetch_post_and_comments("https://x.com/u/status/123"))

    def test_child(self):
        response = Mock(status_code=200)
        response.json.return_value = dict(comments=[dict(text="😂", preview_child_comments=[
            dict(pk=42, text="Güzel yorum", like_count=15500)])])
        with patch.object(f.requests, "get", return_value=response):
            self.assertEqual(f._fetch_instagram_comments_api("1","dummy")[0]["likes"], 15500)

    def test_invalid_selection(self):
        for selection in ([], [-1], [1]):
            result = p.create_funny_comments_video("url", selected_indices=selection,
                pre_fetched_data={"comments":[{}]})
            self.assertFalse(result["success"])

    def test_toggle_and_double_submit(self):
        comments = [dict(text="Örnek yorum", likes=550)] * 3
        session = dict(chat_id=1, status_msg_id=5, comments=comments, selected=[0,1],
                       url="url", min_likes=100, fetch_res=dict(comments=comments))
        with patch.dict(h.CV_SESSIONS, {"test":session}), patch.object(h, "_run_build_and_upload") as build, patch.object(
                h.threading, "Thread", side_effect=lambda target, **kw: Mock(start=target)):
            for data in ["cv_tog:test:0","cv_tog:test:2","cv_run:test","cv_run:test"]:
                h.handle_comment_video_callback(dict(data=data,message=dict(chat=dict(id=1),message_id=5)))
            build.assert_called_once()
            self.assertEqual(build.call_args.kwargs["selected_indices"], [1,2])
