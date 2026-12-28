#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetcher.py: Instagram ve X (Twitter) bağlantılarından
medyayı (video/fotoğraf) indiren ve en çok beğeni alan (10.000+) yorumları toplayan modül.
"""

import os
import re
import json
import shutil
import requests
import subprocess
import tempfile

YT_DLP_BIN = shutil.which("yt-dlp") or ("/Users/qwerty/.local/bin/yt-dlp" if os.path.exists("/Users/qwerty/.local/bin/yt-dlp") else "yt-dlp")

def is_valid_comment(text: str) -> bool:
    """Yorumun okunabilir, geçerli ve seslendirmeye uygun olup olmadığını denetler."""
    if not text:
        return False
    t = text.strip()
    # Çok kısa (< 4 karakter) veya aşırı uzun (> 220 karakter) yorumları ele
    if len(t) < 4 or len(t) > 220:
        return False

    # URL veya reklam linki içeriyorsa ele
    if "http://" in t or "https://" in t or ".com" in t or ".net" in t:
        return False

    # Herhangi bir kelime 20 karakterden uzunsa (klavye randomu / harf spam) ele
    for word in t.split():
        if not word.startswith("@") and len(word) > 20:
            return False

    # 6 veya daha fazla ardışık sessiz harf (Türkçe klavye spam: SÇDÇWĞ, asdfghj, zxcvbn vb.)
    if re.search(r"[bcçdfgğhjklmnprsştvyzxwqBCÇDFGĞHJKLMNPRSŞTVYZXWQ]{6,}", t):
        return False

    # Yorum sadece @etiketlerden veya sadece emojilerden ibaretse ele
    t_clean = re.sub(r"@[A-Za-z0-9_.\-]+", "", t)
    t_clean = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe00-\ufe0f\u200d\u200c]", "", t_clean).strip()
    if len(t_clean) < 3:
        return False

    return True

def extract_platform_and_id(url: str):
    """Verilen URL'den platformu ve içerik ID'sini tespit eder."""
    u = (url or "").strip()
    
    # Twitter / X
    tw_match = re.search(r"(?:twitter\.com|x\.com|fixupx\.com|fxtwitter\.com|vxtwitter\.com)/([a-zA-Z0-9_]+)/status/(\d+)", u)
    if tw_match:
        return "twitter", tw_match.group(2)
        
    # Instagram Reel / Post
    ig_match = re.search(r"instagram\.com/(?:reel|p|reels)/([a-zA-Z0-9_-]+)", u)
    if ig_match:
        return "instagram", ig_match.group(1)
        
    return None, None

def download_media(url: str, output_dir: str) -> tuple:
    """
    yt-dlp kullanarak gönderideki videoyu veya görseli en yüksek kalitede indirir.
    Dönüş: (dosya_yolu, is_video: bool)
    """
    os.makedirs(output_dir, exist_ok=True)
    out_tmpl = os.path.join(output_dir, "media_bg.%(ext)s")
    
    cmd = [
        YT_DLP_BIN,
        "--no-playlist",
        "-o", out_tmpl,
        url
    ]
    try:
        subprocess.check_call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        for fname in os.listdir(output_dir):
            if fname.startswith("media_bg."):
                full_path = os.path.join(output_dir, fname)
                ext = fname.split(".")[-1].lower()
                is_vid = ext in ("mp4", "mov", "mkv", "webm")
                return full_path, is_vid
    except Exception as e:
        print(f"[Fetcher] yt-dlp indirme hatası: {e}")
        
    return None, False

def fetch_twitter_comments(tweet_id: str, min_likes: int = 10000) -> list:
    """En fazla üç sayfadan beğeniye göre sıralı, benzersiz yanıtları al."""
    api_url = f"https://api.fxtwitter.com/2/conversation/{tweet_id}"
    comments = []
    params = {"ranking_mode": "likes"}
    seen = set()
    cursors = set()
    for _ in range(3):
        try:
            resp = requests.get(api_url, params=dict(params), timeout=(5, 12))
            resp.raise_for_status()
            data = resp.json()
            raw_replies = data.get("replies")
            if not isinstance(raw_replies, list):
                raise ValueError("replies")
            for r in raw_replies:
                if not isinstance(r, dict):
                    continue
                key = str(r.get("id") or (r.get("author"), r.get("text")))
                if key in seen:
                    continue
                seen.add(key)
                likes = int(r.get("likes") or 0)
                author = r.get("author") or {}
                text = (r.get("text") or "").strip()
                
                # Temizleme ve spam kontrolü
                if not is_valid_comment(text):
                    continue
                    
                comments.append({
                    "id": r.get("id"),
                    "author_name": author.get("name") or author.get("screen_name") or "Kullanıcı",
                    "author_handle": author.get("screen_name") or "user",
                    "avatar_url": author.get("avatar_url") or "",
                    "text": text,
                    "likes": likes,
                    "platform": "twitter"
                })
            cursor = (data.get("cursor") or {}).get("bottom")
            if not cursor or cursor in cursors or not raw_replies:
                break
            cursors.add(cursor)
            params["cursor"] = cursor
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            if any(c["likes"] >= min_likes for c in comments):
                break
            raise RuntimeError("X yorumları okunamadı. Biraz sonra tekrar deneyin.") from exc

    # Beğeniye göre azalan sırala
    comments.sort(key=lambda x: x["likes"], reverse=True)
    
    # min_likes ve üzeri olanları filtrele (yukarıdan aşağı sıralı, maksimum 8 adet)
    high_likes = [c for c in comments if c["likes"] >= min_likes]
    return high_likes[:8]

def _run_ytdlp_json(url: str, cookie_header: list = None) -> dict:
    """yt-dlp ile JSON verisini çeker. Çerez hatası olursa otomatik çerezsiz dener."""
    cmd = [
        YT_DLP_BIN,
        *(cookie_header or []),
        "--write-comments",
        "--dump-json",
        url
    ]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=60)
        return json.loads(out)
    except Exception as e:
        if cookie_header:
            print(f"[Fetcher] Çerezli istek başarısız oldu ({type(e).__name__}), çerezsiz deneniyor...")
            try:
                clean_cmd = [
                    YT_DLP_BIN,
                    "--write-comments",
                    "--dump-json",
                    url
                ]
                out = subprocess.check_output(clean_cmd, stderr=subprocess.DEVNULL, timeout=60)
                return json.loads(out)
            except Exception as e2:
                print(f"[Fetcher] Çerezsiz istek de başarısız: {e2}")
        else:
            print(f"[Fetcher] yt-dlp çalıştırma hatası: {e}")
    return {}

def shortcode_to_media_id(shortcode: str) -> str:
    """Instagram shortcode (Örn: DcWvIayM23B) değerini sayısal media_id değerine çevirir."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    media_id = 0
    for char in shortcode:
        if char in alphabet:
            media_id = (media_id * 64) + alphabet.index(char)
    return str(media_id)

def _ig_count(row):
    for key in ("comment_like_count", "like_count", "likes", "edge_liked_by"):
        value = row.get(key)
        if isinstance(value, dict):
            value = value.get("count")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        if isinstance(value, str) and value.isdecimal():
            return int(value)
    return None


def _ig_merge(pool, rows):
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = (row.get("text") or "").strip()
        # Klavye spam filtresi, kullanıcı adlarını ve gülme eklerini de eliyordu.
        spoken = re.sub(r"@[\w.]+", "", text).strip()
        if not (0 < len(text) <= 220 and re.search(r"\w", spoken) and
                not re.search(r"https?://|\.(com|net)\b", text, re.I)):
            continue
        user = row.get("user") or row.get("owner") or {}
        handle = user.get("username") or row.get("author") or "kullanici"
        cid = str(row.get("pk") or row.get("id") or (handle, text))
        count = _ig_count(row)
        if cid in pool and (count is None or pool[cid]["likes"] >= count and pool[cid]["known"]):
            continue
        pool[cid] = dict(id=cid, author_name=user.get("full_name") or handle,
                         author_handle=handle, avatar_url=user.get("profile_pic_url") or row.get("author_thumbnail") or "",
                         text=text, likes=count or 0, known=count is not None, platform="instagram")


def _fetch_instagram_comments_api(media_id: str, session_id: str) -> list:
    """
    Instagram Mobile Private API kullanarak gönderinin gerçek popüler yorumlarını çeker.
    Top comments, gerçek comment_like_count değerleri ve sayfalama içerir.
    """
    uid = ""
    try:
        import urllib.parse
        decoded = urllib.parse.unquote(session_id)
        parts = decoded.split(":")
        if parts and parts[0].isdigit():
            uid = parts[0]
    except Exception:
        pass

    cookie_str = f"sessionid={session_id};"
    if uid:
        cookie_str += f" ds_user_id={uid};"

    url = f"https://i.instagram.com/api/v1/media/{media_id}/comments/?can_support_threading=true"
    headers = {
        "User-Agent": "Instagram 300.0.0.18.110 (iPhone14,3; iOS 16_6; en_US; en-US; scale=3.00; 1170x2532; 513072223) AppleWebKit/420+",
        "Cookie": cookie_str,
        "Accept-Language": "tr-TR,en-US;q=0.9",
        "X-IG-App-ID": "936619743392459"
    }

    pool = {}
    params = {}
    visited = set()
    for page in range(8):
        try:
            resp = requests.get(url, headers=headers, params=dict(params), timeout=(4, 8))
            if resp.status_code != 200:
                print(f"[IG] HTTP {resp.status_code}, sayfa {page+1}")
                break
            data = resp.json()
            for field in ("ranked_comments", "pinned_comments", "comments", "preview_comments"):
                rows = data.get(field) or []
                _ig_merge(pool, rows)
                for row in rows:
                    if isinstance(row, dict):
                        _ig_merge(pool, row.get("preview_child_comments") or [])
            cursor = data.get("next_max_id") or data.get("next_min_id")
            if not cursor or str(cursor) in visited:
                break
            visited.add(str(cursor))
            params = {"max_id" if data.get("next_max_id") else "min_id": str(cursor)}
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            print(f"[IG] sayfa {page+1}: {type(exc).__name__}")
            break
    return list(pool.values())


def fetch_instagram_comments(shortcode: str, min_likes: int = 10000) -> tuple:
    """
    Instagram gönderisindeki yorumları çeker.
    1. Oturum çerezi (sessionid) varsa doğrudan Instagram Mobile API ile gerçek beğeni sayılarını ve popüler yorumları çeker.
    2. Oturum yoksa veya geçersizse yt-dlp anonim önizleme fallback'ini kullanır (is_anonymous=True).
    Dönüş: (comments: list, is_anonymous: bool)
    """
    media_id = shortcode_to_media_id(shortcode)

    # 1. Öncelik: Aktif oturum ile Instagram Mobile API üzerinden gerçek popüler yorumları çek
    sid = None
    try:
        from session_manager import session_manager
        sid = session_manager.get_instagram_session_id()
    except Exception:
        pass

    pool = {}
    if sid:
        pool = {c["id"]: c for c in _fetch_instagram_comments_api(media_id, sid)}

    def eligible():
        return sorted((c for c in pool.values() if c["likes"] >= min_likes),
                      key=lambda c: c["likes"], reverse=True)[:8]

    preview = not pool
    if not eligible():
        for kind in ("reel", "p"):
            data = _run_ytdlp_json(f"https://www.instagram.com/{kind}/{shortcode}/")
            _ig_merge(pool, data.get("comments") or [])
            if eligible():
                preview = True
                break

    matches = eligible()
    counts = [c["likes"] for c in pool.values() if c["known"]]
    summary = f"{len(pool)} metinli yorum, {len(counts)} okunabilir sayaç"
    if counts:
        summary += f", en yüksek {max(counts):,}"
    print(f"[IG] {shortcode} {summary}, eşleşen {len(matches)}", flush=True)
    if not matches:
        raise RuntimeError(
            f"Instagram taraması sınırlı kaldı. {summary}. "
            f"{min_likes:,} eşiğini geçen bir yorum doğrulanamadı. "
            "Bu sonuç gönderinin tüm yorumlarını kapsamıyor."
        )
    return matches, preview

def fetch_post_and_comments(url: str, min_likes: int = 10000, working_dir: str = None) -> dict:
    """
    Uçtan uca ana fonksiyon:
    1. Medyayı indirir.
    2. Yorumları toplar ve filtreler.
    Dönüş:
    {
       "platform": "twitter" | "instagram",
       "media_path": str,
       "is_video": bool,
       "comments": list,
       "is_anonymous": bool
    }
    """
    platform, post_id = extract_platform_and_id(url)
    if not platform:
        return {"error": "Desteklenmeyen URL formatı. Lütfen geçerli bir Instagram veya Twitter/X linki verin."}

    print(f"[Fetcher] Algılandı: {platform.upper()} ID: {post_id} | Min Beğeni: {min_likes}")

    is_anonymous = False
    try:
        if platform == "twitter":
            comments = fetch_twitter_comments(post_id, min_likes=min_likes)
        else:
            comments, is_anonymous = fetch_instagram_comments(post_id, min_likes=min_likes)
    except RuntimeError as exc:
        return {"error": str(exc)}

    # Telegram seçiminden önce medya indirme ve geçici dizin oluşturma.
    media_path, is_video = None, False
    if comments and working_dir:
        media_path, is_video = download_media(url, working_dir)
        if not media_path:
            return {"error": "Gönderideki video/görsel indirilemedi."}

    return {
        "platform": platform,
        "post_id": post_id,
        "media_path": media_path,
        "is_video": is_video,
        "comments": comments,
        "is_anonymous": is_anonymous
    }
