#!/usr/bin/env python3
"""
Tweet Küratörü ve Yapay Zeka Editör Ajanı (TweetCuratorAgent)
Agency Agents prensipleriyle (agency-trend-researcher, agency-narrative-designer, agency-content-creator):
1. Tweet Havuzu Analizi: Tweetleri virallik, mizah ve Instagram kaydırmalı post uyumuna göre puanlar.
2. Akıllı Yorum Seçimi: Beğeni sayısı yerine en komik, en zeki veya ters köşe yorumları seçer.
3. Instagram Başlık Üretimi: Paylaşılmaya hazır caption ve algoritma dostu hashtag üretir.
"""

import re
import json
import requests
from video_curator_agent import get_ai_config, GEMINI_MODELS_CASCADE, detect_ad_or_spam, calculate_ad_penalty
from history_store import history_store

def evaluate_tweet_for_instagram(tweet_dict: dict) -> dict:
    """
    Tweetin Instagram kitlesine uygunluğunu, mizah/hikaye potansiyelini,
    Türkçe olup olmadığını ve reklam durumunu Gemini ile puanlar.
    Dönüş: {"approved": bool, "score": 1-10, "reason": str, "model": str}
    """
    text = tweet_dict.get("text", "").strip()
    author = tweet_dict.get("author", "")
    likes = tweet_dict.get("likes", 0)
    views = tweet_dict.get("views", 0)
    replies = tweet_dict.get("replies", 0)
    retweets = tweet_dict.get("retweets", 0)
    quotes = tweet_dict.get("quotes", 0)
    bookmarks = tweet_dict.get("bookmarks", 0)
    lang = (tweet_dict.get("lang") or "").strip().lower()

    # 1. Aşama: Sponsorlu / Promoted Reklam Kontrolü
    if tweet_dict.get("is_promoted"):
        return {"approved": False, "score": 0, "reason": "Sponsorlu reklam (Twitter Promoted) içeriği elendi.", "model": "rule_filter"}

    # 2. Aşama: Dil Kontrolü (legacy.lang == "tr" şartı)
    if lang and lang != "tr":
        return {"approved": False, "score": 0, "reason": f"Yabancı dil içeriği ({lang}) elendi.", "model": "rule_filter"}

    # 3. Aşama: Hızlı Anti-Spam / Kesin Ret Kontrolü
    is_spam, spam_reason = detect_ad_or_spam(text, tweet_dict)
    if is_spam:
        return {"approved": False, "score": 0, "reason": f"Reklam/Spam: {spam_reason}", "model": "rule_filter"}

    penalty = calculate_ad_penalty(text)
    cfg = get_ai_config()

    # Oranları hesapla
    followers = int(tweet_dict.get("author_followers") or 0)
    likes_per_view = f"{(likes / views * 100):.2f}%" if views > 0 else "Bilinmiyor"
    bookmarks_per_view = f"{(bookmarks / views * 100):.2f}%" if views > 0 else "Bilinmiyor"
    bookmarks_per_like = f"{(bookmarks / likes * 100):.2f}%" if likes > 0 else "Bilinmiyor"
    replies_per_like = f"{(replies / likes * 100):.2f}%" if likes > 0 else "Bilinmiyor"
    outlier_str = f"{(views / max(followers, 500)):.1f}x" if (followers > 0 and views > 0) else "Bilinmiyor"

    metrics_str = (
        f"- Beğeni: {likes:,}\n"
        f"- Görüntülenme: {views:,}\n"
        f"- Yorum Sayısı: {replies:,}\n"
        f"- Retweet: {retweets:,}\n"
        f"- Alıntı: {quotes:,}\n"
        f"- Kaydetme (Bookmark): {bookmarks:,}\n"
        f"- Yazar Takipçi / Outlier Çarpanı: {followers:,} ({outlier_str})\n"
        f"- Beğeni/İzlenme Oranı: {likes_per_view}\n"
        f"- Kaydetme/İzlenme Oranı: {bookmarks_per_view}\n"
        f"- Kaydetme/Beğeni Oranı: {bookmarks_per_like}\n"
        f"- Yorum/Beğeni Oranı: {replies_per_like}"
    )

    # Aşama 3: Altın kütüphaneden Few-Shot öğrenme örneklerini çek
    few_shot_section = history_store.format_few_shot_prompt_section(source_type="tweet")

    prompt = (
        f"Sen bir Instagram içerik stratejistisin (Agency Agents - Trend Researcher).\n"
        f"Aşağıdaki tweeti @neysegordum (Gündelik Hayat & İlişki/Flört Gözlemleri) hesabında 1080x1350 kaydırmalı post olarak paylaşmak üzere değerlendir:\n"
        f"Yazar: @{author}\n"
        f"Tweet Metni: \"{text[:400]}\"\n\n"
        f"Performans ve Etkileşim Metrikleri:\n{metrics_str}\n"
        f"{few_shot_section}\n\n"
        f"Kriterler:\n"
        f"1. TÜRKÇE KONTROLÜ (is_turkish): Tweet Türkçe veya Türkiye odaklı kültürel mizah/durum tespiti mi? Yabancı ise kesinlikle false yap.\n"
        f"2. REKLAM KONTROLÜ (is_ad): Gizli reklam, link satışı, ürün veya sinyal pazarlaması var mı? Varsa is_ad: true yap.\n"
        f"3. SİYASET / HABER / LİNÇ KONTROLÜ (is_politics): Siyasetçi açıklaması, parti/seçim/meclis tartışması, resmi zam/ekonomi kavgası veya cinsiyet düşmanlığı/ucuz rage-bait mi? Öyleyse kesinlikle is_politics: true ve approved: false yap.\n"
        f"4. VİRALLİK & YÜKSEK NİYETLİ SİNYAL (score 1-10): Gündelik hayat veya ilişki/flört gözlemlerine uyan, ilk 2 saniyede tek başına anlaşılabilen, arkadaşa DM ile atma ('aynı biz / bu sensin'), kaydetme (yüksek bookmark oranı) veya yorum yazma isteği uyandıran ve özellikle küçük hesaptan yüksek outlier çarpanıyla patlamış metinlere öncelik ver. Adayın sayıları X verisidir. Instagram örneklerindeki beğeni, kaydetme, paylaşım ve yorumları ayrı değerlendir, eksik sayıları tahmin etme.\n"
        f"5. REFERANS ÖĞRENİMİ: Yukarıda verilen 'BU HESAPTA TUTAN VE TUTMAYAN GERÇEK POSTLAR' referanslarını incele. Yeni aday bu hesapta TUTAN postların tarzına/mizahına/dinamiğine benziyorsa puanını artır, TUTMAYAN postların hatalarını taşıyorsa puanını kır.\n"
        f"6. Yalnızca is_turkish: true, is_ad: false, is_politics: false ve score >= 7 olanları approved: true olarak onayla.\n\n"
        f"Yalnızca şu JSON formatında cevap ver:\n"
        f'{{"approved": true, "score": 8, "is_turkish": true, "is_ad": false, "is_politics": false, "reason": "kısa açıklama"}}'
    )

    if cfg["gemini_key"]:
        for model_name in GEMINI_MODELS_CASCADE:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={cfg['gemini_key']}"
                resp = requests.post(
                    url,
                    headers={"Content-Type": "application/json"},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "temperature": 0.2
                        }
                    },
                    timeout=10
                )
                if resp.status_code == 200:
                    raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                    parsed = json.loads(raw_text)
                    is_tr = bool(parsed.get("is_turkish", True))
                    is_ad_found = bool(parsed.get("is_ad", False))
                    is_pol_found = bool(parsed.get("is_politics", False))
                    raw_score = int(parsed.get("score", 7)) - penalty
                    final_score = max(1, min(10, raw_score))
                    approved = bool(parsed.get("approved", True)) and is_tr and not is_ad_found and not is_pol_found and final_score >= 7

                    return {
                        "approved": approved,
                        "score": final_score,
                        "reason": parsed.get("reason", f"Gemini AI ({model_name}) onayı"),
                        "model": model_name
                    }
                else:
                    print(f"⚠️ Gemini API [{model_name}] hata: HTTP {resp.status_code} - {resp.text[:120]}")
                    continue
            except Exception as ex:
                print(f"⚠️ Gemini API [{model_name}] bağlantı hatası: {ex}")
                continue

    # Sert filtre kuralı: Tüm AI modelleri çökerse otomatik onay verme
    return {
        "approved": False,
        "score": 0,
        "reason": "AI çalışmadı (Modeller yanıt vermedi). Kural tabanlı otomatik onay devre dışı bırakıldı.",
        "model": "none"
    }

def curate_smart_replies_and_caption(main_tweet: dict, replies: list) -> dict:
    """
    Ana tweet ve gelen yorumları inceleyerek:
    1. En komik, en zeki veya ters köşe en iyi yorumları seçer (1 ana + 7 yorum = 8 slayt hedefli).
    2. Instagram için klişesiz kısa kanca caption, ilk 1 saatte sohbet başlatacak sabit yorum ve niş hashtag üretir.
    Dönüş: {"selected_replies": list, "instagram_caption": str, "first_comment": str}
    """
    if not replies:
        return {
            "selected_replies": [],
            "instagram_caption": "Bunu görünce aklına gelen o kişiye gönder.\n\n#gundelikhayat #iliskiler #neysegordum",
            "first_comment": "Sizce burada kim abartmış, dürüst olalım?"
        }

    cfg = get_ai_config()
    main_text = main_tweet.get("text", "")
    author = main_tweet.get("author", "")

    # Yorum özetini hazırla
    replies_summary = []
    for idx, r in enumerate(replies[:10], start=1):
        r_author = r.get("author", {}).get("screen_name", "user")
        r_text = r.get("text", "").replace("\n", " ")
        r_likes = r.get("likes", 0)
        replies_summary.append(f"[{idx}] @{r_author} (❤️ {r_likes}): \"{r_text}\"")

    summary_str = "\n".join(replies_summary)

    prompt = (
        f"Sen @neysegordum (Gündelik Hayat & İlişki/Flört Gözlemleri) hesabının viral Instagram editörüsün.\n"
        f"Ana Tweet (@{author}): \"{main_text}\"\n\n"
        f"Yorumlar:\n{summary_str}\n\n"
        f"Görevin:\n"
        f"1. Bu yorumlar arasından ana tweeti en iyi tamamlayan, kaydırma merakını artıran EN FAZLA 7 yorumun indeks numaralarını seç (örn: [1, 2, 3, 4, 5, 6, 7]).\n"
        f"2. Instagram için KISA (5-10 kelime), klişesiz (asla 'Sizce kim haklı?' veya '#kesfet' yazma), arkadaşa DM ile gönderme veya yorum yazma isteği uyandıran bir caption ve 3-4 niş Türkçe hashtag yaz.\n"
        f"3. Paylaştıktan sonraki ilk 1 saatte yoruma sabitleyip sohbet zinciri başlatacak tek cümlelik doğal bir ilk yorum sorusu (first_comment) yaz.\n\n"
        f"Yalnızca şu JSON formatında cevap ver:\n"
        f'{{"selected_indices": [1, 2, 3, 4, 5, 6, 7], "caption": "Kısa kanca metin\\n\\n#iliskiler #gundelikhayat #neysegordum", "first_comment": "Doğal sohbet başlatan tek cümlelik soru"}}'
    )

    if cfg["gemini_key"]:
        for model_name in GEMINI_MODELS_CASCADE:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={cfg['gemini_key']}"
                resp = requests.post(
                    url,
                    headers={"Content-Type": "application/json"},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "temperature": 0.3
                        }
                    },
                    timeout=12
                )
                if resp.status_code == 200:
                    raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                    parsed = json.loads(raw_text)
                    indices = parsed.get("selected_indices", list(range(1, min(8, len(replies) + 1))))
                    selected = []
                    for i in indices:
                        if isinstance(i, int) and 1 <= i <= len(replies):
                            selected.append(replies[i - 1])
                    if not selected:
                        selected = replies[:7]

                    return {
                        "selected_replies": selected[:7],
                        "instagram_caption": parsed.get("caption", "Bunu görünce aklına gelen o kişiye gönder.\n\n#gundelikhayat #iliskiler #neysegordum"),
                        "first_comment": parsed.get("first_comment", ""),
                        "model": model_name
                    }
                else:
                    print(f"⚠️ Gemini API [{model_name}] caption hata: HTTP {resp.status_code}")
                    continue
            except Exception as ex:
                print(f"⚠️ Gemini API [{model_name}] caption bağlantı hatası: {ex}")
                continue

    # Fallback: En çok beğenilen ilk 7 yorum
    return {
        "selected_replies": replies[:7],
        "instagram_caption": "Bunu görünce aklına gelen o kişiye gönder.\n\n#gundelikhayat #iliskiler #neysegordum",
        "first_comment": "",
        "model": "heuristic"
    }
