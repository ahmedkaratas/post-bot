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
        result = self.run_pages([dict(comments=[low])],dict(comments=[high]))
        self.assertEqual(result["comments"][0]["likes"],15000)

    def test_hidden(self, _):
        result = self.run_pages([dict(comments=[dict(text="Örnek yorum")])])
        self.assertIn("0 okunabilir sayaç",result["error"])
