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
import time
from urllib.parse import unquote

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

def _run_ytdlp_json(url: str) -> dict:
    """Public preview only. Never pass a session or the full command to logs."""
    cmd = [YT_DLP_BIN, "--ignore-config", "--no-playlist", "--write-comments",
           "--dump-json", "--socket-timeout", "6", "--retries", "0", url]
    try:
        data = json.loads(subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=18))
        return data if isinstance(data, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"[IG] Önizleme alınamadı ({type(exc).__name__})")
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
    # A zero placeholder must not mask a positive count in another comment field.
    zero = None
    for key in ("comment_like_count", "like_count", "likes", "edge_liked_by"):
        value = row.get(key)
        if isinstance(value, dict):
            value = value.get("count")
        if isinstance(value, str) and value.strip().isdecimal() and len(value) <= 20:
            value = int(value)
        if type(value) is int and value >= 0:
            if value:
                return value
            zero = 0
    return zero


def _ig_rows(data):
    """Only comment collections. Never use the Reel's own like or view count."""
    for field in ("ranked_comments", "pinned_comments", "comments", "preview_comments",
                  "comments_connection", "edge_media_to_parent_comment"):
        rows = data.get(field)
        if isinstance(rows, dict):
            rows = rows.get("edges")
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict):
                continue
            row = item.get("node", item)
            if not isinstance(row, dict):
                continue
            yield row
            children = row.get("preview_child_comments")
            if isinstance(children, list):
                yield from (c for c in children if isinstance(c, dict))


def _ig_merge(pool, rows):
    for row in rows:
        text = row.get("text")
        if not isinstance(text, str):
            continue
        text = text.strip()
        spoken = re.sub(r"@[\w.]+", "", text).strip()
        if not (0 < len(text) <= 220 and re.search(r"\w", spoken) and
                not re.search(r"https?://|\.(com|net)\b", text, re.I)):
            continue
        user = row.get("user") or row.get("owner") or {}
        if not isinstance(user, dict):
            user = {}
        handle = str(user.get("username") or row.get("author") or "kullanici")
        cid = str(row.get("pk") or row.get("id") or (handle, text))
        count = _ig_count(row)
        old = pool.get(cid)
        if old and (count is None or old["known"] and old["likes"] >= count):
            continue
        pool[cid] = dict(id=cid, author_name=user.get("full_name") or handle,
                         author_handle=handle, avatar_url=user.get("profile_pic_url") or row.get("author_thumbnail") or "",
                         text=text, likes=count or 0, known=count is not None, platform="instagram")


def _ig_session():
    try:
        from session_manager import session_manager
    except ModuleNotFoundError as exc:
        # Running comment_video/cli_test.py directly leaves the project root off sys.path.
        if exc.name != "session_manager" or __package__:
            raise
        raw = os.getenv("INSTAGRAM_SESSION_ID", "")
    else:
        raw = session_manager.get_instagram_session_id()
    raw = raw.strip().strip("'\"")
    # Environment variables may contain the cookie name or a copied cookie list.
    match = re.search(r"(?:^|;\s*)sessionid=([^;]*)", raw)
    sid = (match.group(1) if match else raw).strip().strip("'\";")
    if raw and (not sid or not sid.isascii() or not sid.isprintable() or re.search(r"[;\s]", sid)):
        raise RuntimeError("Instagram oturumu hatalı biçimde kaydedilmiş. Sunucu ayarını kontrol edin.")
    return sid


def _ig_cursor(data, visited):
    for key, more in (("min_id", "has_more_headload_comments"), ("max_id", "has_more_comments")):
        token = data.get("next_" + key)
        if not token and data.get(more):
            token = data.get(key)
        if token and (key, str(token)) not in visited:
            visited.add((key, str(token)))
            return {key: str(token)}
    return None


def _fetch_instagram_comments_api(media_id, session_id, *, web=False, report=None, deadline=None, shortcode=None):
    """Scan the configured account's comment pages without following login redirects."""
    report = {} if report is None else report
    host = "www.instagram.com" if web else "i.instagram.com"
    url = f"https://{host}/api/v1/media/{media_id}/comments/"
    headers = {"X-IG-App-ID": "936619743392459", "Accept": "application/json"}
    if web:
        headers["Origin"] = "https://www.instagram.com"
        if shortcode:
            headers["Referer"] = f"https://www.instagram.com/reel/{shortcode}/"
    else:
        headers["User-Agent"] = "Instagram 300.0.0.18.110 (iPhone14,3; iOS 16_6; en_US; en-US; scale=3.00; 1170x2532; 513072223) AppleWebKit/420+"
    cookies = {"sessionid": session_id}
    uid = unquote(session_id).partition(":")[0]
    if uid.isdecimal():
        cookies["ds_user_id"] = uid

    pool, visited, cursor = {}, set(), {}
    for _ in range(6 if web else 8):
        remaining = deadline - time.monotonic() if deadline is not None else 12
        if remaining < 1:
            report["issue"] = "Yorum okuma süresi doldu."
            break
        try:
            resp = requests.get(url, headers=headers, cookies=cookies, allow_redirects=False,
                                params={"can_support_threading": "true", "permalink_enabled": "false", **cursor},
                                timeout=(min(4, remaining / 3), min(8, remaining * 2 / 3)))
            code = resp.status_code
            if code == 429:
                report.update(stop=True, issue="Instagram istek sınırına ulaşıldı. Daha sonra tekrar deneyin.")
                break
            from session_manager import instagram_denial
            try:
                data = resp.json()
            except ValueError:
                data = None
            reason = instagram_denial(data)
            if reason or code in (401, 403) or 300 <= code < 400:
                if reason:
                    detail = reason
                elif 300 <= code < 400 or code in (401, 403):
                    detail = "Oturum geçersiz veya süresi dolmuş. /set_ig ile yenileyin."
                else:
                    detail = "Erişim doğrulanamadı."
                report.update(stop=True, issue=f"Instagram {host} yorum isteği (HTTP {code}) · {detail}")
                break
            if code != 200:
                report["issue"] = f"Instagram yorum isteği HTTP {code} döndürdü."
                break
            if not isinstance(data, dict):
                raise ValueError("Invalid response")
            report["pages"] = report.get("pages", 0) + 1
            _ig_merge(pool, _ig_rows(data))
            cursor = _ig_cursor(data, visited)
            if not cursor:
                break
        except (requests.RequestException, ValueError):
            report["issue"] = "Instagram yorum yanıtı okunamadı."
            break
    return list(pool.values())


def fetch_instagram_comments(shortcode: str, min_likes: int = 10000) -> tuple:
    """Keep a strict threshold. A preview with all zeros cannot establish popularity."""
    media_id = shortcode_to_media_id(shortcode)
    sid = _ig_session()
    pool, report = {}, {}
    deadline = time.monotonic() + 40

    def eligible():
        return sorted((c for c in pool.values() if c["likes"] >= min_likes),
                      key=lambda c: c["likes"], reverse=True)[:8]

    if sid:
        for web in (True, False):
            # Use the browser session on the web first. Never retry a denial.
            limit = deadline - 14 if web else deadline
            rows = _fetch_instagram_comments_api(media_id, sid, web=web, report=report, deadline=limit, shortcode=shortcode)
            for c in rows:
                old = pool.get(c["id"])
                if not old or c["likes"] > old["likes"]:
                    pool[c["id"]] = c
            if report.get("stop") or any(c["likes"] >= max(1, min_likes) for c in pool.values()):
                break

    preview = False
    if not eligible() and not report.get("stop"):
        preview = True
        data = _run_ytdlp_json(f"https://www.instagram.com/reel/{shortcode}/")
        _ig_merge(pool, _ig_rows(data))

    matches = eligible()
    counts = [c["likes"] for c in pool.values() if c["known"]]
    maximum = max(counts, default=0)
    pages = report.get("pages", 0)
    source = f"Oturumlu istekle {pages} sayfa okundu." if sid else "Instagram oturumu tanımlı değil."
    if preview:
        source += " Herkese açık önizleme denendi."
    summary = f"{len(pool)} metinli yorum"
    if maximum:
        summary += f", görülen en yüksek beğeni {maximum:,}"
    elif pool:
        summary += (". Dönen beğeni değerlerinin tamamı sıfır. Gerçek sıralama doğrulanamadı"
                    if counts else ", 0 okunabilir sayaç. Beğeni verisi eksik")
    print(f"[IG] {shortcode} {source} {summary}. {report.get('issue', '')} Eşleşen: {len(matches)}", flush=True)
    if not matches:
        issue = report.get("issue", "")
        hint = "" if sid else " Sunucuda INSTAGRAM_SESSION_ID ayarını kontrol edin."
        if sid and not maximum and not issue:
            hint = " /video_status ile oturum durumuna bakın."
        raise RuntimeError(
            f"{source} {issue}\n{summary}.\n{min_likes:,} beğeni eşiği için eşleşme doğrulanamadı.{hint}"
        )
    if not maximum:
        for c in matches:
            c["known"] = False
    return matches, preview


def fetch_post_and_comments(url: str, min_likes: int = 10000, working_dir: str = None) -> dict:
    """
    Uçtan uca ana fonksiyon:
    1. Yorumları toplar ve filtreler.
    2. Çalışma dizini verilmişse medyayı indirir.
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
