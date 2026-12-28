from unittest import TestCase
from unittest.mock import Mock, patch
from comment_video import fetcher as f

URL = "https://www.instagram.com/reel/DhbEDMzIDcX/"
low = dict(pk=1, text="Örnek yorum", comment_like_count=10)
high = dict(pk=2, text="Tam da böyle", comment_like_count=15000)

@patch("session_manager.session_manager.get_instagram_session_id", return_value="dummy")
class Instagram(TestCase):
    def run_pages(self, pages, fallback=None):
        responses = [Mock(status_code=200, json=Mock(return_value=d)) for d in pages]
        with patch.object(f.requests,"get",side_effect=responses), patch.object(
                f,"_run_ytdlp_json",return_value=fallback or {}):
            return f.fetch_post_and_comments(URL)

    def test_ranked(self, _):
        result = self.run_pages([dict(comments=[low], ranked_comments=[high])])
        self.assertEqual(result["comments"][0]["likes"],15000)

    def test_cursor_and_duplicate(self, _):
        result = self.run_pages([dict(comments=[low],next_min_id="a"),
                                 dict(comments=[dict(high,pk=1)],next_min_id="a")])
        self.assertEqual(result["comments"][0]["likes"],15000)

    def test_preview_after_low(self, _):
        result = self.run_pages([dict(comments=[low]), dict(comments=[])],dict(comments=[high]))
        self.assertEqual(result["comments"][0]["likes"],15000)

    def test_hidden(self, _):
        result = self.run_pages([dict(comments=[dict(text="Örnek yorum")]), dict(comments=[])])
        self.assertIn("0 okunabilir sayaç",result["error"])

    def test_mobile_recovers_zero_web_preview(self, sid):
        sid.return_value = "sessionid=123%3Afake; other=discard"
        preview = [dict(pk=i, text=f"Yorum {i}", comment_like_count=0) for i in range(1, 11)]
        web = dict(comments=preview)
        mobile = dict(edge_media_to_parent_comment={"edges": [
            {"node": dict(id="2", text="Yorum 2", edge_liked_by={"count": 10000})},
            {"node": dict(id="3", text="Yorum 3", like_count=0, edge_liked_by={"count": 15200})},
            {"node": dict(id="4", text="Yorum 4", like_count=9999)},
        ]})
        responses = [Mock(status_code=200, json=Mock(return_value=d)) for d in (web, mobile)]
        with patch.object(f.requests, "get", side_effect=responses) as get, patch.object(
                f, "_run_ytdlp_json") as public:
            result = f.fetch_post_and_comments(URL+"?hvrq=sample")
        self.assertEqual([(c["id"], c["likes"]) for c in result["comments"]], [("3",15200),("2",10000)])
        self.assertFalse(result["is_anonymous"])
        self.assertEqual(get.call_count, 2)
        self.assertTrue(get.call_args_list[0].args[0].startswith("https://www.instagram.com/api/v1/media/4060857301091759895/"))
        self.assertEqual(get.call_args.kwargs["cookies"], {"sessionid":"123%3Afake","ds_user_id":"123"})
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        public.assert_not_called()

    def test_ten_zero_likes_are_not_verified(self, sid):
        sid.return_value = ""
        data = {"like_count":101000, "comments":[dict(id=i, text=f"Yorum {i}", like_count=0) for i in range(10)]}
        with patch.object(f.requests,"get") as get, patch.object(f,"_run_ytdlp_json",return_value=data) as preview:
            error = f.fetch_post_and_comments(URL)["error"]
        get.assert_not_called()
        preview.assert_called_once()
        self.assertIn("oturumu tanımlı değil",error)
        self.assertIn("10 metinli yorum",error)
        self.assertIn("tamamı sıfır",error)
        self.assertNotIn("en yüksek 0",error)
        self.assertNotIn("10 okunabilir",error)

    def test_rejected_session_is_not_silent(self, sid):
        sid.return_value = "hidden"
        for code in (302, 401, 403, 429):
            with self.subTest(code=code), patch.object(f.requests, "get",return_value=Mock(
                    status_code=code)) as get, patch.object(f, "_run_ytdlp_json") as public:
                error = f.fetch_post_and_comments(URL)["error"]
                self.assertTrue(get.call_args.args[0].startswith("https://www.instagram.com/"))
                self.assertIn("sınırı" if code == 429 else str(code), error)
                self.assertNotIn("hidden",error)
                get.assert_called_once()
                public.assert_not_called()

    def test_unranked_does_not_auto_build(self, sid):
        from comment_video import telegram_handler as h
        sid.return_value = ""
        data = {"comments":[dict(id=1, text="Güzel yorum", like_count=0)]}
        send = Mock()
        send.return_value.json.return_value = {"result":{"message_id":22}}
        edit = Mock()
        with patch.object(f, "_run_ytdlp_json",return_value=data), patch.object(
                h, "get_auto_generate",return_value=True), patch.object(
                h.threading, "Thread",side_effect=lambda target,**kw: Mock(start=target)), patch.object(
                h, "_run_build_and_upload") as build, patch.dict(h.CV_SESSIONS, {}, clear=True):
            h.handle_comment_video_message(1,2,URL+" -0",send_msg_func=send,edit_msg_func=edit)
            build.assert_not_called()
            self.assertIn("sıralanmadı",edit.call_args.args[2])
            self.assertEqual(next(iter(h.CV_SESSIONS.values()))["selected"], [])

    def test_telegram_selection_from_web_response(self, sid):
        """Exercise request preparation, web response, filtering and the Telegram keyboard offline."""
        import json
        from requests import Response
        from comment_video import telegram_handler as h
        sid.return_value = "123%3Afake"
        messages = []
        def respond(prepared, **kwargs):
            self.assertIn("sessionid=123%3Afake",prepared.headers.get("Cookie",""))
            self.assertNotIn("fake",prepared.url)
            self.assertEqual(prepared.headers.get("Referer"), URL)
            messages.append(prepared.url)
            response = Response()
            response.status_code = 200
            response.url = prepared.url
            rows = [dict(pk=i, text=f"Yorum {i}", comment_like_count=0) for i in range(10)]
            if prepared.url.startswith("https://www.instagram.com/"):
                rows = [dict(high, pk=3, text="Popüler yorum"), dict(low, text="Düşük yorum")]
            response._content = json.dumps({"comments": rows}).encode()
            return response

        send, edit = Mock(), Mock()
        send.return_value.json.return_value = {"result": {"message_id": 99}}
        with patch("requests.sessions.Session.send",side_effect=respond), patch.object(
                h, "get_auto_generate",return_value=False), patch.object(h, "get_min_likes",return_value=10000), patch.object(
                h.threading,"Thread",side_effect=lambda target,**kw: Mock(start=target)), patch.dict(
                h.CV_SESSIONS, {},clear=True), patch.object(f, "_run_ytdlp_json") as public:
            self.assertTrue(h.handle_comment_video_message(1, 2, URL+"?hvrq=sample", message_thread_id=11,
                                                          send_msg_func=send,edit_msg_func=edit))
            self.assertEqual(len(messages),1)
            self.assertIn("Popüler yorum",edit.call_args.args[2])
            self.assertNotIn("Düşük yorum",edit.call_args.args[2])
            self.assertEqual(next(iter(h.CV_SESSIONS.values()))["selected"],[0])
            self.assertIn("inline_keyboard",edit.call_args.kwargs["reply_markup"])
            public.assert_not_called()


class SessionDiagnostics(TestCase):
    def test_reels(self):
        from session_manager import session_manager
        for code, body, expected in [(200, {"status": "ok"}, True), (200, {"status": "fail"}, False),
                                     (302, None, False), (200, None, False)]:
            with patch("requests.get") as get:
                get.return_value.status_code = code
                get.return_value.json.return_value = body
                ok, message = session_manager.verify_instagram_session("dummy")
                self.assertEqual(ok, expected)
                self.assertFalse(get.call_args.kwargs["allow_redirects"])
                if code == 302:
                    self.assertIn("/set_ig", message)

    def test_denials(self):
        for code, reason, label in [(200,"login_required","yenileyin"),
                                    (403,"challenge_required","güvenlik"),
                                    (400,"feedback_required","sınırladı"),
                                    (200,"unknown","Nedeni doğrulanamadı")]:
            with patch.object(f.requests,"get") as get:
                get.return_value.status_code = code
                get.return_value.json.return_value = dict(status="fail",error_type=reason,message="secret")
                report = {}
                f._fetch_instagram_comments_api("123","dummy",report=report)
                self.assertIn(label,report["issue"])
                self.assertNotIn("secret",report["issue"])
                self.assertTrue(report["stop"])
