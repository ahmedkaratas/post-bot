#!/usr/bin/env python3
"""
Twitter/X Viral Tweet Arama Motoru
Gelişmiş arama sözdizimi (min_faves:5000 lang:tr since:YYYY-MM-DD) ile
en popüler ve henüz gönderilmemiş viral Türkçe tweetleri tespit eder.
"""

import os
import re
import json
import time
import html
import math
import threading
import subprocess
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from radar_store import radar_store
from session_manager import session_manager
from dedup_engine import dedup_engine

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
SCRAPER_JS = os.path.join(PROJECT_DIR, "shots", "tweet-shot", "tools", "x-search.js")

_search_lock = threading.Lock()
_last_search_cache = {
    "timestamp": 0,
    "query": "",
    "data": None
}

def load_twitter_credentials():
    """Twitter oturum çerezlerini önce data/cookies.json'dan, yoksa ortam değişkenlerinden okur."""
    return session_manager.get_twitter_credentials()

def get_dynamic_since_date(days_back=3):
    """Bugünün tarihinden geriye dönük dinamik since:YYYY-MM-DD oluşturur."""
    dt = datetime.now(timezone.utc) - timedelta(days=days_back)
    return dt.strftime("%Y-%m-%d")

def search_viral_tweets(
    min_faves=5000,
    days_back=3,
    min_retweets=None,
    min_replies=None,
    exclude_replies=True,
    search_mode="both",
    query_terms=None,
):
    """
    X üzerinde popüler Türkçe tweetleri arar.
    Hesap algoritmasından etkilenmemek için varsayılan olarak hem kronolojik ('live')
    hem popüler ('top') sekmelerini '-filter:replies' ile birlikte tarar.
    Dönüş: {"success": bool, "tweets": list, "error": str}
    """
    auth_token, ct0 = load_twitter_credentials()
    if not auth_token or not ct0:
        return {
            "success": False,
            "error": "Twitter oturum çerezleri (TWITTER_AUTH_TOKEN ve TWITTER_CT0) tanımlanmamış. Lütfen Coolify Environment Variables bölümüne ekleyin.",
            "tweets": []
        }

    since_date = get_dynamic_since_date(days_back=days_back)
    clauses = [query_terms] if query_terms else []
    if min_faves is not None and int(min_faves) > 0:
        clauses.append(f"min_faves:{int(min_faves)}")
    if min_retweets is not None and int(min_retweets) > 0:
        clauses.append(f"min_retweets:{int(min_retweets)}")
    if min_replies is not None and int(min_replies) > 0:
        clauses.append(f"min_replies:{int(min_replies)}")
    clauses.append("lang:tr")
    clauses.append(f"since:{since_date}")
    if exclude_replies:
        clauses.append("-filter:replies")
    query = " ".join(clauses)
    cache_key = f"{query}|{search_mode}"

    # 120 saniyelik önbellek kontrolü (aynı tarama sorgusu için tekrar headless Chrome açmayı engeller)
    now = time.time()
    if _last_search_cache["data"] and (now - _last_search_cache["timestamp"] < 120) and _last_search_cache["query"] == cache_key:
        return _last_search_cache["data"]

    if not _search_lock.acquire(blocking=False):
        # Eğer kilit meşgulse ama önbellekte yakın tarihli veri varsa onu dön
        if _last_search_cache["query"] == cache_key and _last_search_cache["data"] and (now - _last_search_cache["timestamp"] < 300):
            return _last_search_cache["data"]
        return {
            "success": False,
            "error": "Şu anda devam eden başka bir tweet taraması var. Lütfen biraz bekleyin.",
            "tweets": []
        }

    try:
        res = subprocess.run(
            ["node", SCRAPER_JS, query, "", "", search_mode],
            env={**os.environ, "TWITTER_AUTH_TOKEN": auth_token, "TWITTER_CT0": ct0},
            capture_output=True,
            text=True,
            timeout=95
        )

        output = res.stdout.strip()
        if not output:
            err = res.stderr.strip() or "Node x-search çıktısı boş döndü."
            return {"success": False, "error": err, "tweets": []}

        data = json.loads(output)
        if data.get("success"):
            _last_search_cache["timestamp"] = time.time()
            _last_search_cache["query"] = cache_key
            _last_search_cache["data"] = data
        return data

    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Arama işlemi zaman aşımına uğradı (95s). X sunucuları yanıt vermedi.", "tweets": []}
    except Exception as e:
        return {"success": False, "error": str(e), "tweets": []}
    finally:
        _search_lock.release()

def find_top_new_viral_tweet(min_faves=5000, exclude_ids=None):
    """
    Henüz kullanıcıya gönderilmemiş en popüler yeni tweeti bulur ve döner.
    Birincil eşikte aday bulunamazsa kademeli olarak daha geniş havuza iner.
    Dönüş: (tweet_dict, total_candidates, error_msg)
    """
    attempts = [
        (min_faves, 3, True),
        (max(2000, int(min_faves) // 2), 4, True),
        (1500, 5, False),
    ]

    last_err = None
    for faves_thr, days_b, excl_rep in attempts:
        res = search_viral_tweets(min_faves=faves_thr, days_back=days_b, exclude_replies=excl_rep)
        if not res.get("success"):
            last_err = res.get("error", "Bilinmeyen arama hatası")
            return None, 0, last_err

        raw_tweets = res.get("tweets", [])
        if not raw_tweets:
            dbg_url = res.get("currentUrl", "")
            detail = f" (URL: {html.escape(dbg_url)})" if dbg_url else ""
            last_err = f"Arama kriterlerine ({faves_thr:,}+ beğeni) uyan yeni tweet bulunamadı.{detail}"
            continue

        valid_unseen, _, filter_err = _filter_valid_unseen_tweets(
            raw_tweets, exclude_ids=exclude_ids, check_bait=True, filter_politics=True
        )
        if valid_unseen:
            valid_unseen.sort(key=lambda x: int(x.get("likes") or 0), reverse=True)
            top_tweet = valid_unseen[0]
            dedup_engine.claim(
                top_tweet.get("id"),
                url=top_tweet.get("url"),
                author=top_tweet.get("author", ""),
                text=top_tweet.get("text", "")
            )
            return top_tweet, len(valid_unseen), None

        last_err = filter_err

    return None, 0, last_err or "Sert filtrelere uyan yeni viral tweet bulunamadı."

from tweet_curator_agent import evaluate_tweet_for_instagram

def find_ai_curated_viral_tweet(min_faves=3000, exclude_id=None, exclude_ids=None):
    """
    X arama havuzundaki popüler tweetleri Gemini AI Ajanı ile inceler.
    Önce spam/reklam/siyaset ön filtresinden geçirip temiz adayların ilk 8'ini AI'ya yollar.
    Havuz darsa otomatik genişletilmiş eşikle tekrar tarar.
    Dönüş: (top_ai_tweet, total_candidates, ai_eval_dict, err_msg)
    """
    combined_exclude = list(exclude_ids or [])
    if exclude_id:
        combined_exclude.append(exclude_id)

    attempts = [
        (min_faves, 3),
        (max(1500, int(min_faves) // 2), 4),
    ]

    last_err = None
    for faves_thr, days_b in attempts:
        res = search_viral_tweets(min_faves=faves_thr, days_back=days_b)
        if not res.get("success"):
            return None, 0, None, res.get("error", "Bilinmeyen arama hatası")

        raw_tweets = res.get("tweets", [])
        if not raw_tweets:
            last_err = "Arama kriterlerine uyan tweet bulunamadı."
            continue

        valid_unseen, _, filter_err = _filter_valid_unseen_tweets(
            raw_tweets, exclude_ids=combined_exclude, check_bait=True, filter_politics=True
        )
        if not valid_unseen:
            last_err = filter_err
            continue

        evaluated = []
        for tw in valid_unseen[:8]:
            eval_res = evaluate_tweet_for_instagram(tw)
            if eval_res.get("approved"):
                tw["ai_eval"] = eval_res
                evaluated.append(tw)

        if evaluated:
            evaluated.sort(key=lambda x: x["ai_eval"].get("score", 0), reverse=True)
            best = evaluated[0]
            dedup_engine.claim(
                best.get("id"),
                url=best.get("url"),
                author=best.get("author", ""),
                text=best.get("text", "")
            )
            return best, len(valid_unseen), best["ai_eval"], None

        last_err = "Bu turda AI küratör onayını geçen (Türkçe, reklamsız, siyasetsiz ve kaliteli) yeni viral tweet bulunamadı."

    return None, 0, None, last_err or "Bu turda AI küratör onayını geçen yeni viral tweet bulunamadı."

BAIT_OR_SPAM_PATTERNS = [
    r"\b(?:rt|retweet)\b",
    r"çekiliş",
    r"takip et",
    r"kazan\b",
    r"hediye",
    r"beğen.+paylaş",
    r"bizi takip",
    r"rt eden"
]

def contains_bait_or_spam_terms(text: str) -> tuple[bool, str]:
    if not text:
        return False, ""
    t = text.lower()
    for p in BAIT_OR_SPAM_PATTERNS:
        m = re.search(p, t)
        if m:
            return True, m.group(0)
    return False, ""

POLITICS_OR_NEWS_PATTERNS = [
    r"\b(?:akp|ak parti|chp|mhp|iyi parti|dem parti|zafer partisi|yeniden refah|hdp)\b",
    r"\b(?:cumhurbaşkanı|başbakan|milletvekili|belediye başkanı|tbmm|anayasa mahkemesi)\b",
    r"\b(?:erdoğan|kılıçdaroğlu|imamoğlu|mansur yavaş|özgür özel|devlet bahçeli|ümit özdağ)\b",
    r"\b(?:kayyum|miting|seçim anketi|oy oranı|parti sözcüsü|bakanlığı|meclis genel kurul)\b",
    r"#(?:sondakika|siyaset|seçim)\b",
]
POLITICS_REGEX = re.compile("|".join(POLITICS_OR_NEWS_PATTERNS), re.IGNORECASE)

def is_political_or_news_tweet(text: str, author: str = "") -> tuple[bool, str]:
    """Siyasi parti, siyasetçi veya resmi siyaset haberlerini tespit eder."""
    combined = f"{author or ''} {text or ''}".strip()
    if not combined:
        return False, ""
    m = POLITICS_REGEX.search(combined)
    if m:
        return True, m.group(0)
    return False, ""

def find_high_repost_viral_tweet(min_faves=3000, min_rt=300, exclude_ids=None):
    """
    Havuzdaki tweetler arasından hem yüksek beğeni hem de yüksek retweet almış,
    organik yayılım gösteren en viral tweeti tespit eder (Sorun 3).
    Birincil eşikte aday çıkmazsa kademeli olarak daha geniş eşiğe iner.
    """
    attempts = [
        (int(min_faves), int(min_rt), 3),
        (max(1500, int(min_faves) // 2), max(120, int(min_rt) // 2), 4),
    ]

    last_err = None
    for faves_thr, rt_thr, days_b in attempts:
        res_targeted = search_viral_tweets(min_faves=faves_thr, days_back=days_b, min_retweets=rt_thr)
        tweets_targeted = res_targeted.get("tweets", []) if res_targeted.get("success") else []

        res_general = search_viral_tweets(min_faves=faves_thr, days_back=days_b)
        tweets_general = res_general.get("tweets", []) if res_general.get("success") else []

        combined_tweets = []
        seen_ids = set()
        for tw in tweets_targeted + tweets_general:
            tid = str(tw.get("id", "")).strip()
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                combined_tweets.append(tw)

        if not combined_tweets:
            last_err = f"Arama kriterlerine (min {faves_thr:,} beğeni) uyan tweet bulunamadı."
            continue

        valid_unseen, _, filter_err = _filter_valid_unseen_tweets(
            combined_tweets, exclude_ids=exclude_ids, check_bait=True, filter_politics=True
        )
        if not valid_unseen:
            last_err = filter_err
            continue

        candidates = []
        for t in valid_unseen:
            likes = int(t.get("likes") or 0)
            retweets = int(t.get("retweets") or 0)
            quotes = int(t.get("quotes") or 0)
            views = int(t.get("views") or 0)

            if likes >= faves_thr and retweets >= rt_thr:
                candidates.append({
                    "tweet": t,
                    "likes": likes,
                    "retweets": retweets,
                    "quotes": quotes,
                    "views": views
                })

        if not candidates:
            last_err = f"Bu turda şartları (min {faves_thr:,} beğeni, min {rt_thr:,} retweet) geçen tweet yok."
            continue

        N = len(candidates)
        scored = []
        for cand in candidates:
            c_likes = cand["likes"]
            c_rt = cand["retweets"]
            c_quotes = cand["quotes"]

            cnt_likes = sum(1 for c in candidates if c["likes"] <= c_likes)
            pct_likes = max(0.05, cnt_likes / N)

            cnt_rt = sum(1 for c in candidates if c["retweets"] <= c_rt)
            pct_rt = max(0.05, cnt_rt / N)

            geo_score = math.sqrt(pct_likes * pct_rt) * 100.0
            ratio = c_rt / max(c_likes, 1)

            if 0.03 <= ratio <= 0.35:
                ratio_mult = 1.15
                reason = f"Dengeli beğeni ve %{ratio * 100:.1f} organik yayılım"
            elif ratio > 0.35:
                ratio_mult = 0.40
                reason = f"Aşırı RT oranı (%{ratio * 100:.1f} > 0.35, ceza uygulandı)"
            else:
                ratio_mult = 0.85
                reason = f"Düşük retweet oranı (%{ratio * 100:.1f})"

            quote_bonus = min(8.0, (c_quotes / max(c_likes, 1)) * 50.0)
            final_score = round((geo_score * ratio_mult) + quote_bonus, 1)

            cand["geo_score"] = round(geo_score, 1)
            cand["final_score"] = final_score
            cand["ratio_pct"] = round(ratio * 100, 1)
            cand["reason"] = reason
            scored.append(cand)

        scored.sort(key=lambda x: x["final_score"], reverse=True)
        best_cand = scored[0]
        best_tweet = best_cand["tweet"]

        dedup_engine.claim(
            best_tweet.get("id"),
            url=best_tweet.get("url"),
            author=best_tweet.get("author", ""),
            text=best_tweet.get("text", "")
        )

        stats = {
            "score": best_cand["final_score"],
            "geo_score": best_cand["geo_score"],
            "likes": best_cand["likes"],
            "retweets": best_cand["retweets"],
            "quotes": best_cand["quotes"],
            "views": best_cand["views"],
            "ratio_pct": best_cand["ratio_pct"],
            "reason": best_cand["reason"]
        }

        return best_tweet, len(scored), stats, None

    return None, 0, None, last_err or "Yüksek repost şartlarını geçen tweet bulunamadı."


def parse_tweet_created_at(created_at_str: str):
    """Twitter created_at ('Tue Dec 02 12:34:56 +0000 2026') veya ISO-8601 tarihini UTC datetime'a çevirir."""
    if not created_at_str or not isinstance(created_at_str, str):
        return None
    raw = created_at_str.strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        iso_raw = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso_raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _filter_valid_unseen_tweets(raw_tweets: list, exclude_ids=None, check_bait: bool = True, filter_politics: bool = True):
    """Tekilleştirme + sert içerik filtrelerinden (reklam/yabancı dil/spam/yem/siyaset) geçirir."""
    exclude_set = {str(eid).strip() for eid in (exclude_ids or []) if eid}
    unseen = []
    for t in raw_tweets:
        t_id = str(t.get("id", "")).strip()
        if not t_id or t_id in exclude_set:
            continue
        if not dedup_engine.is_sent(
            t_id,
            url=t.get("url", ""),
            text=t.get("text", ""),
            author=t.get("author", "")
        ):
            unseen.append(t)

    if not unseen:
        return [], len(raw_tweets), "Bulunan tüm tweetler daha önce iletilmiş."

    from video_curator_agent import detect_ad_or_spam

    valid_unseen = []
    for t in unseen:
        if t.get("is_promoted"):
            continue
        lang = (t.get("lang") or "").strip().lower()
        if lang and lang != "tr":
            continue
        t_text = t.get("text", "")
        t_author = t.get("author", "")
        if detect_ad_or_spam(t_text)[0]:
            continue
        if check_bait and contains_bait_or_spam_terms(t_text)[0]:
            continue
        if filter_politics and is_political_or_news_tweet(t_text, t_author)[0]:
            continue
        valid_unseen.append(t)

    if not valid_unseen:
        return [], len(unseen), "Sert filtrelere (Türkçe, reklamsız, yemsiz, siyasetsiz) uyan tweet bulunamadı."

    return valid_unseen, len(unseen), None


def find_high_reply_viral_tweet(min_replies=200, max_replies=700, max_age_hours=24, min_faves=None, exclude_ids=None, now_utc=None):
    """
    Son N saat (varsayılan 24 saat) içinde min_replies..max_replies (varsayılan 200-700)
    aralığında yorum almış, henüz paylaşılmamış en viral Türkçe tweeti bulur.
    700 üstü genellikle siyasetçi postları olduğu için elenir.
    Dönüş: (tweet_dict, candidate_count, stats_dict, error_msg)
    """
    min_replies = max(1, int(min_replies))
    max_replies = int(max_replies) if max_replies is not None else None
    if max_replies is not None and max_replies < min_replies:
        max_replies = min_replies
    max_age_hours = max(1, int(max_age_hours))
    days_back = max(2, math.ceil(max_age_hours / 24) + 1)

    res = search_viral_tweets(
        min_faves=min_faves,
        days_back=days_back,
        min_replies=min_replies,
        exclude_replies=True,
        search_mode="both"
    )
    if not res.get("success"):
        return None, 0, None, res.get("error", "Bilinmeyen arama hatası")

    raw_tweets = res.get("tweets", [])
    if not raw_tweets:
        return None, 0, None, f"Son {max_age_hours} saatte {min_replies:,}-{max_replies or '∞'} yorum alan tweet bulunamadı."

    valid_unseen, seen_base_count, filter_err = _filter_valid_unseen_tweets(
        raw_tweets, exclude_ids=exclude_ids, check_bait=True, filter_politics=True
    )
    if not valid_unseen:
        return None, seen_base_count, None, filter_err

    ref_now = now_utc or datetime.now(timezone.utc)
    max_age_secs = max_age_hours * 3600

    candidates = []
    for t in valid_unseen:
        replies = int(t.get("replies") or 0)
        if replies < min_replies:
            continue
        if max_replies is not None and replies > max_replies:
            continue

        created_dt = parse_tweet_created_at(t.get("createdAt", ""))
        if not created_dt:
            continue

        age_secs = (ref_now - created_dt).total_seconds()
        if age_secs < -300 or age_secs > max_age_secs:
            continue

        candidates.append({
            "tweet": t,
            "replies": replies,
            "likes": int(t.get("likes") or 0),
            "retweets": int(t.get("retweets") or 0),
            "quotes": int(t.get("quotes") or 0),
            "views": int(t.get("views") or 0),
            "age_hours": round(max(0.0, age_secs) / 3600.0, 1),
            "created_at": t.get("createdAt", "")
        })

    if not candidates:
        range_txt = f"{min_replies:,}-{max_replies:,}" if max_replies else f"{min_replies:,}+"
        return None, len(valid_unseen), None, (
            f"Son {max_age_hours} saat içinde {range_txt} yorum aralığında yeni tweet bulunamadı."
        )

    # En yüksek yorum sayısına göre sırala (eşitlikte beğeni sayısına bak)
    candidates.sort(key=lambda c: (c["replies"], c["likes"]), reverse=True)
    best_cand = candidates[0]
    best_tweet = best_cand["tweet"]

    dedup_engine.claim(
        best_tweet.get("id"),
        url=best_tweet.get("url"),
        author=best_tweet.get("author", ""),
        text=best_tweet.get("text", "")
    )

    stats = {
        "replies": best_cand["replies"],
        "likes": best_cand["likes"],
        "retweets": best_cand["retweets"],
        "quotes": best_cand["quotes"],
        "views": best_cand["views"],
        "age_hours": best_cand["age_hours"],
        "created_at": best_cand["created_at"],
    }

    return best_tweet, len(candidates), stats, None

if __name__ == "__main__":
    print("Testing load_twitter_credentials:")
    tok, c = load_twitter_credentials()
    print("Found token:", bool(tok), "Found ct0:", bool(c))
