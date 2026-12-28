#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
telegram_handler.py: Telegram botu ile Yorum Videosu motorunu (pipeline) bağlayan modül.
- Link geldiğinde gönderiyi ve yorumları arka planda çeker.
- İnteraktif butonlar (Hemen Üret / Yorum Seç) sunar.
- Arka planda videoyu render edip Telegram'a yükler.
- /video_min, /video_status, /video_auto komutlarını yönetir.
"""

import os
import re
import time
import uuid
import threading
from html import escape

try:
    from .video_config import (
        get_min_likes, set_min_likes,
        get_auto_generate, set_auto_generate,
        load_config
    )
    from .fetcher import fetch_post_and_comments, _ig_session
    from .pipeline import create_funny_comments_video
    from .renderer import format_likes
except ImportError:
    from video_config import (
        get_min_likes, set_min_likes,
        get_auto_generate, set_auto_generate,
        load_config
    )
    from fetcher import fetch_post_and_comments, _ig_session
    from pipeline import create_funny_comments_video
    from renderer import format_likes

# Aktif seçim oturumları: {session_id: {...}}
CV_SESSIONS = {}
VIDEO_VERSION = "2.5"
_session_lock = threading.Lock()


def format_sec(val) -> str:
    """Saniye değerini kompakt biçimde gösterir (5.0 -> '5s', 1.5 -> '1.5s')."""
    if val is None:
        return "Oto"
    v = round(float(val), 2)
    return f"{int(v)}s" if v.is_integer() else f"{v:g}s"


def _timing_summary_label(start_after=None, timings=None) -> str:
    timings = timings or {}
    parts = []
    if start_after is not None:
        parts.append(f"Hepsi {format_sec(start_after)}+")
    if timings:
        parts.append(f"{len(timings)} özel")
    return " · ".join(parts) if parts else "Otomatik"


def parse_timing_command(text: str, max_comments: int, timing_target=None):
    """
    Aktif seçim oturumu varken kullanıcının odaya yazdığı hızlı zamanlama mesajlarını çözümler.
    Örnekler:
      - 'oto' / 'sıfırla' -> tüm zamanları otomatiğe çevir
      - '5' / '5s' / '5.5 sn' / 'hepsi 5' -> toplu başlangıç (start_after=5.0)
        (Eğer tekil yorum zamanlama ekranı açıksa 'timing_target' yorumuna atar!)
      - '1:1 2:5' / '1=1.5 3=6' / '1:2s 2:oto' -> yorum bazlı özel saniye ataması
    """
    raw = (text or "").strip().lower()
    if not raw or raw.startswith("/") or "http://" in raw or "https://" in raw:
        return None

    if raw in ("oto", "otomatik", "sıfırla", "sifirla", "reset"):
        if timing_target is not None:
            return {"action": "items", "updates": {int(timing_target): None}}
        return {"action": "reset"}

    # Tekil/çoklu eşleştirme: "1:1 2:5" veya "1=1.5s 3=oto"
    pair_tokens = raw.replace(",", " ").split()
    if pair_tokens and all(re.fullmatch(r"(\d+)\s*[:=]\s*(oto|otomatik|\d+(?:[.,]\d+)?\s*(?:sn|s)?)", tok) for tok in pair_tokens):
        updates = {}
        for tok in pair_tokens:
            m = re.fullmatch(r"(\d+)\s*[:=]\s*(oto|otomatik|\d+(?:[.,]\d+)?\s*(?:sn|s)?)", tok)
            idx = int(m.group(1)) - 1
            if not (0 <= idx < max_comments):
                return {"action": "error", "message": f"⚠️ Yorum numarası 1 ile {max_comments} arasında olmalıdır."}
            val_str = m.group(2).strip()
            if val_str in ("oto", "otomatik"):
                updates[idx] = None
            else:
                num_str = re.sub(r"(?:sn|s)$", "", val_str).strip().replace(",", ".")
                sec = float(num_str)
                if sec < 0 or sec > 600:
                    return {"action": "error", "message": "⚠️ Saniye değeri 0 ile 600 arasında olmalıdır."}
                updates[idx] = sec
        return {"action": "items", "updates": updates}

    # Tek sayı veya "hepsi 5s" / "5 sn"
    m_bulk = re.fullmatch(r"(?:(?:hepsi|tümü|tumu|sonra)\s+)?(\d+(?:[.,]\d+)?)\s*(?:sn|s|\+)?", raw)
    if m_bulk:
        sec = float(m_bulk.group(1).replace(",", "."))
        if sec < 0 or sec > 600:
            return {"action": "error", "message": "⚠️ Saniye değeri 0 ile 600 arasında olmalıdır."}
        is_explicit_bulk = any(raw.startswith(p) for p in ("hepsi", "tümü", "tumu", "sonra"))
        if timing_target is not None and not is_explicit_bulk:
            return {"action": "items", "updates": {int(timing_target): sec}}
        return {"action": "bulk", "start_after": sec}

    return None


def _find_latest_session(chat_id: int, thread_id):
    """Bu oda/sohbetteki en güncel aktif seçim oturumunu döner."""
    with _session_lock:
        for sid in reversed(list(CV_SESSIONS.keys())):
            sess = CV_SESSIONS[sid]
            if sess.get("chat_id") == chat_id and sess.get("thread_id") == thread_id:
                return sid, sess
    return None, None

def parse_stat_number(val_str):
    """'120k', '1.5m', '120.000', '120,000' veya '5000' gibi metinleri int sayıya çevirir."""
    if not val_str:
        return None
    val = str(val_str).strip().lower()
    multiplier = 1
    if val.endswith("k"):
        multiplier = 1_000
        val = val[:-1]
    elif val.endswith("m"):
        multiplier = 1_000_000
        val = val[:-1]
    elif val.endswith("b"):
        multiplier = 1_000
        val = val[:-1]
    else:
        val = val.replace(".", "").replace(",", "")
    try:
        return int(float(val) * multiplier)
    except (ValueError, TypeError):
        return None

def build_session_keyboard(
    session_id: str,
    comments: list,
    selected_indices: list,
    start_after=None,
    timings: dict = None,
    ui_mode: str = "main",
    timing_target=None
) -> dict:
    """Yorum seçim ve zamanlama inline butonlarını oluşturur."""
    timings = timings or {}
    buttons = []
    sel_count = len(selected_indices)
    run_btn_text = f"🎬 Videoyu Hemen Oluştur ({sel_count} Yorum)" if sel_count > 0 else "⚠️ En Az 1 Yorum Seçin"

    # Alt Menü 1: Tekil Yorum Zamanı Seçimi
    if ui_mode == "timing_item" and timing_target is not None:
        cur = timings.get(timing_target)
        presets = [
            ("Oto", "auto"), ("0s", "0"), ("1s", "1"), ("2s", "2"),
            ("3s", "3"), ("5s", "5"), ("7s", "7"), ("10s", "10"), ("15s", "15"),
        ]
        row = []
        for label, val in presets:
            is_active = (cur is None and val == "auto") or (cur is not None and val != "auto" and abs(float(cur) - float(val)) < 1e-6)
            txt = f"✅ {label}" if is_active else label
            row.append({"text": txt, "callback_data": f"cv_tset:{session_id}:{timing_target}:{val}"})
            if len(row) == 3:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)
        buttons.append([
            {"text": "⬅️ Zamanlama Menüsü", "callback_data": f"cv_tmenu:{session_id}"},
            {"text": "🎬 Oluştur", "callback_data": f"cv_run:{session_id}"}
        ])
        return {"inline_keyboard": buttons}

    # Alt Menü 2: Toplu & Yorum Bazlı Zamanlama Menüsü
    if ui_mode == "timing":
        buttons.append([{"text": run_btn_text, "callback_data": f"cv_run:{session_id}"}])
        bulk_presets = [("Oto", "auto"), ("2s+", "2"), ("3s+", "3"), ("5s+", "5"), ("7s+", "7"), ("10s+", "10")]
        row = []
        for label, val in bulk_presets:
            is_active = (start_after is None and val == "auto") or (
                start_after is not None and val != "auto" and abs(float(start_after) - float(val)) < 1e-6
            )
            txt = f"✅ Hepsi {label}" if is_active else f"Hepsi {label}"
            row.append({"text": txt, "callback_data": f"cv_tbulk:{session_id}:{val}"})
            if len(row) == 3:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)

        # Seçili yorumlar için tekil zaman butonları
        item_row = []
        for i in selected_indices:
            if i < min(8, len(comments)):
                t_lbl = format_sec(timings.get(i))
                item_row.append({"text": f"#{i+1}: {t_lbl}", "callback_data": f"cv_titem:{session_id}:{i}"})
                if len(item_row) == 3:
                    buttons.append(item_row)
                    item_row = []
        if item_row:
            buttons.append(item_row)

        buttons.append([
            {"text": "🔄 Zamanı Sıfırla", "callback_data": f"cv_treset:{session_id}"},
            {"text": "⬅️ Geri", "callback_data": f"cv_tback:{session_id}"}
        ])
        return {"inline_keyboard": buttons}

    # Ana Menü: Yorum Seçimi
    buttons.append([{"text": run_btn_text, "callback_data": f"cv_run:{session_id}"}])

    max_display = min(8, len(comments))
    toggle_row = []
    for i in range(max_display):
        is_sel = i in selected_indices
        label = f"✅ {i+1}" if is_sel else f"⬜ {i+1}"
        toggle_row.append({"text": label, "callback_data": f"cv_tog:{session_id}:{i}"})
        if len(toggle_row) == 4:
            buttons.append(toggle_row)
            toggle_row = []
    if toggle_row:
        buttons.append(toggle_row)

    t_summary = _timing_summary_label(start_after, timings)
    buttons.append([{"text": f"⏱️ Zamanlama: {t_summary}", "callback_data": f"cv_tmenu:{session_id}"}])

    buttons.append([
        {"text": "🔄 İlk 5'i Seç", "callback_data": f"cv_top5:{session_id}"},
        {"text": "❌ İptal", "callback_data": f"cv_cancel:{session_id}"}
    ])

    return {"inline_keyboard": buttons}


def build_session_message_text(
    comments: list,
    selected_indices: list,
    min_likes: int,
    url: str,
    is_anonymous: bool = False,
    start_after=None,
    timings: dict = None,
    ui_mode: str = "main",
    timing_target=None
) -> str:
    """Kullanıcıya gösterilecek şık yorum listesi ve zamanlama metnini oluşturur."""
    timings = timings or {}
    filter_desc = "⚠️ Instagram önizlemesi (sınırlı veri)" if is_anonymous else f"• <b>Filtre:</b> En az {min_likes:,} beğeni (En Popülerler Sıralı 🟢)"

    if comments and all(c.get("known") is False for c in comments):
        filter_desc = "⚠️ Beğeniler doğrulanamadı. Yorumlar beğeniye göre sıralanmadı."
    t_summary = _timing_summary_label(start_after, timings)
    lines = [
        f"🎬 <b>[Video v{VIDEO_VERSION}] Yorum seçimi</b>",
        f"• <b>Gönderi:</b> <code>{escape(url[:45])}...</code>",
        filter_desc,
        f"• <b>Seçilen:</b> {len(selected_indices)} / {len(comments)} yorum · <b>⏱️ Zamanlama:</b> {t_summary}\n"
    ]

    num_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣"]
    for i, c in enumerate(comments[:8]):
        prefix = num_emojis[i] if i < len(num_emojis) else f"{i+1}."
        check = "✅" if i in selected_indices else "▫️"
        handle = escape(c.get("author_handle") or "kullanici")
        likes_val = c.get("likes") or 0
        likes_tag = f" (❤️ {format_likes(likes_val)})" if likes_val > 10 else ""
        t_val = timings.get(i)
        if t_val is not None:
            time_tag = f" <code>[⏱️ {format_sec(t_val)}]</code>"
        elif start_after is not None and i in selected_indices:
            time_tag = f" <code>[⏱️ {format_sec(start_after)}+]</code>"
        else:
            time_tag = ""
        t_short = escape(c.get("text", "")[:75].replace("\n", " "))
        if len(c.get("text", "")) > 75:
            t_short += "..."

        lines.append(f"{prefix} {check} <b>@{handle}</b>{likes_tag}{time_tag}:\n   <i>\"{t_short}\"</i>\n")

    if is_anonymous:
        lines.append(
            "💡 <i>Bazı yorumlar veya beğeni sayıları eksik olabilir.</i>\n"
        )

    if ui_mode == "timing_item" and timing_target is not None:
        lines.append(
            f"⏱️ <b>Yorum #{timing_target + 1}</b> için başlangıç saniyesini seçin veya odaya doğrudan sayı yazın (ör. <code>3.5</code> veya <code>oto</code>):"
        )
    elif ui_mode == "timing":
        lines.append(
            "⏱️ <i>Toplu başlangıç (Hepsi 5s+) veya yorum bazlı saniye seçin. "
            "İsterseniz odaya doğrudan <code>5s</code> (hepsi 5s+) veya <code>1:1 2:5</code> yazabilirsiniz:</i>"
        )
    else:
        lines.append(
            "👇 <i>Numaralara basarak yorumları değiştirebilir, ⏱️ Zamanlama ile saniye ayarlayabilir "
            "(veya <code>5s</code> / <code>1:1 2:5</code> yazabilirsiniz) ya da videoyu hemen oluşturabilirsiniz:</i>"
        )
    return "\n".join(lines)

def handle_comment_video_message(
    chat_id: int,
    msg_id: int,
    text: str,
    message_thread_id=None,
    send_msg_func=None,
    edit_msg_func=None,
    send_video_func=None,
    delete_msg_func=None
) -> bool:
    """Yorum videosu odasına gelen komut ve linkleri yönetir."""
    t = (text or "").strip()
    
    # 1. /video_min veya /yorum_min: Beğeni eşiğini ayarlar
    if t.startswith("/video_min") or t.startswith("/video_set") or t.startswith("/yorum_min") or t.startswith("/min_likes"):
        parts = t.split()
        if len(parts) > 1:
            val = parse_stat_number(parts[1])
            if val is not None and val >= 0:
                set_min_likes(val)
                msg = (
                    "✅ <b>Yorum Videosu Beğeni Eşiği Güncellendi!</b>\n\n"
                    f"• <b>Yeni Eşik:</b> En az <b>{val:,}</b> beğeni\n"
                    "• <b>Etki:</b> Bundan sonra bu kanala atılan linklerde bu eşik ve üzerindeki en popüler yorumlar önceliklendirilecektir.\n\n"
                    "💡 <i>Geri dönmek için:</i> <code>/video_min 10000</code>"
                )
                send_msg_func(chat_id, msg, reply_to_message_id=msg_id, message_thread_id=message_thread_id)
                return True
        send_msg_func(
            chat_id,
            "⚠️ <b>Kullanım:</b> <code>/video_min &lt;sayı&gt;</code>\n"
            "Örnekler:\n"
            "• <code>/video_min 5000</code> (En az 5.000 beğeni)\n"
            "• <code>/video_min 10k</code> (En az 10.000 beğeni)\n"
            "• <code>/video_min 25000</code> (En az 25.000 beğeni)",
            reply_to_message_id=msg_id,
            message_thread_id=message_thread_id
        )
        return True
        
    # 2. /video_status veya /video_ayar: Mevcut ayarları gösterir
    if t.startswith("/video_status") or t.startswith("/video_ayar") or t.startswith("/video_bilgi"):
        cfg = load_config()
        min_l = cfg.get("min_likes", 10000)
        auto_g = "🟢 Açık (Direkt Üret)" if cfg.get("auto_generate") else "⚪ Kapalı (Butonlu / Seçimli)"
        pause_d = cfg.get("pause_duration", 0.40)

        # Instagram oturum durumu
        ig_status = "🔴 Tanımlı değil"
        try:
            from session_manager import session_manager
            sid = _ig_session()
            if sid:
                valid, _ = session_manager.verify_instagram_session(sid)
                ig_status = "🟢 Reels yanıt verdi" if valid else "⚠️ Reels yanıtı doğrulanamadı"
        except Exception:
            ig_status = "⚠️ Oturum okunamadı"

        msg = (
            f"⚙️ <b>[Video v{VIDEO_VERSION}] Yorum Videosu Motoru Ayarları</b>\n\n"
            f"• <b>Min Beğeni Eşiği:</b> <code>{min_l:,}</code> beğeni (Değiştirmek için: <code>/video_min 5000</code>)\n"
            f"• <b>Otomatik Mod:</b> {auto_g} (Değiştirmek için: <code>/video_auto on/off</code>)\n"
            f"• <b>Yorum Duraklama Payı:</b> <code>{pause_d:.2f} sn</code> (Akıcı kesintisiz akış)\n"
            f"• <b>Instagram Oturumu:</b> {ig_status} (Reels bağlantı testi, yorum erişimini doğrulamaz)\n"
            "• <b>Ses Motoru:</b> Microsoft Edge-TTS (Ahmet / Doğal Türkçe)\n"
            "• <b>Platform Desteği:</b> Instagram (Reels & Post) + Twitter/X (Video & Tweet)\n\n"
            "🎬 <i>Video üretmek için linki eşik değeriyle atabilirsiniz (Örn: <code>https://... -500</code> veya <code>https://... - 1000</code>)!</i>"
        )
        send_msg_func(chat_id, msg, reply_to_message_id=msg_id, message_thread_id=message_thread_id)
        return True

    # 3. /video_auto: Otomatik mod aç/kapat
    if t.startswith("/video_auto"):
        parts = t.split()
        if len(parts) > 1 and parts[1].lower() in ("on", "ac", "aç", "1", "true"):
            set_auto_generate(True)
            send_msg_func(chat_id, "🟢 <b>Otomatik Üretim Modu Açıldı:</b> Artık link atıldığında buton sormadan en iyi 5 yorumla doğrudan video kurgulanacaktır.", reply_to_message_id=msg_id, message_thread_id=message_thread_id)
            return True
        elif len(parts) > 1 and parts[1].lower() in ("off", "kapat", "0", "false"):
            set_auto_generate(False)
            send_msg_func(chat_id, "⚪ <b>İnteraktif / Butonlu Mod Açıldı:</b> Artık link atıldığında yorum listesi ve seçim butonları sunulacaktır.", reply_to_message_id=msg_id, message_thread_id=message_thread_id)
            return True
        send_msg_func(chat_id, "⚠️ <b>Kullanım:</b> <code>/video_auto on</code> veya <code>/video_auto off</code>", reply_to_message_id=msg_id, message_thread_id=message_thread_id)
        return True

    # 4. Link Tespiti (Instagram veya Twitter/X)
    link_match = re.search(r"https?://(?:www\.)?(?:instagram\.com/(?:p|reel|reels)/[a-zA-Z0-9_\-]+|(?:twitter\.com|x\.com|fixupx\.com|vxtwitter\.com|fxtwitter\.com)/[a-zA-Z0-9_]+/status/\d+)", t)
    if not link_match:
        # Aktif bir seçim oturumu varsa hızlı zamanlama metinlerini yakala (ör. "5s", "hepsi 5", "1:1 2:5", "oto")
        active_sid, active_sess = _find_latest_session(chat_id, message_thread_id)
        if active_sid and active_sess:
            parsed = parse_timing_command(
                t,
                max_comments=min(8, len(active_sess["comments"])),
                timing_target=active_sess.get("timing_target") if active_sess.get("ui_mode") == "timing_item" else None
            )
            if parsed:
                if parsed["action"] == "error":
                    send_msg_func(chat_id, parsed["message"], reply_to_message_id=msg_id, message_thread_id=message_thread_id)
                    return True
                with _session_lock:
                    if parsed["action"] == "reset":
                        active_sess["start_after"] = None
                        active_sess["timings"] = {}
                        active_sess["ui_mode"] = "main"
                        active_sess["timing_target"] = None
                    elif parsed["action"] == "bulk":
                        active_sess["start_after"] = parsed["start_after"]
                    elif parsed["action"] == "items":
                        for c_idx, sec in parsed["updates"].items():
                            if sec is None:
                                active_sess["timings"].pop(c_idx, None)
                            else:
                                active_sess["timings"][c_idx] = sec
                                if c_idx not in active_sess["selected"]:
                                    active_sess["selected"].append(c_idx)
                                    active_sess["selected"].sort()
                        if active_sess.get("ui_mode") == "timing_item":
                            active_sess["ui_mode"] = "timing"
                            active_sess["timing_target"] = None
                    snap = dict(active_sess, selected=list(active_sess["selected"]), timings=dict(active_sess["timings"]))

                new_text = build_session_message_text(
                    snap["comments"], snap["selected"], snap["min_likes"], snap["url"],
                    is_anonymous=snap.get("is_anonymous", False),
                    start_after=snap.get("start_after"), timings=snap.get("timings"),
                    ui_mode=snap.get("ui_mode", "main"), timing_target=snap.get("timing_target")
                )
                new_kb = build_session_keyboard(
                    active_sid, snap["comments"], snap["selected"],
                    start_after=snap.get("start_after"), timings=snap.get("timings"),
                    ui_mode=snap.get("ui_mode", "main"), timing_target=snap.get("timing_target")
                )
                if edit_msg_func and snap.get("status_msg_id"):
                    edit_msg_func(chat_id, snap["status_msg_id"], new_text, reply_markup=new_kb)
                if delete_msg_func:
                    delete_msg_func(chat_id, msg_id)
                return True

        # Eğer doğrudan link yoksa ama /video <link> denmişse
        if t.startswith("/video"):
            send_msg_func(
                chat_id,
                "⚠️ <b>Kullanım:</b> Bu odaya doğrudan bir Instagram veya Twitter linki gönderebilir veya <code>/video https://...</code> yazabilirsiniz.",
                reply_to_message_id=msg_id,
                message_thread_id=message_thread_id
            )
            return True
        return False

    target_url = link_match.group(0)

    # 5. Beğeni Eşiği Kontrolü (-500 veya - 500)
    thresh_match = re.search(r"(?:^|\s)-\s*(\d+(?:[.,]\d+)?\s*[kKmMbB]?)", t)
    min_likes = parse_stat_number(thresh_match.group(1)) if thresh_match else get_min_likes()
    if min_likes is None or min_likes < 0:
        send_msg_func(
            chat_id,
            "⚠️ <b>Geçersiz Beğeni Sayısı:</b> Lütfen geçerli bir sayı girin (Örn: <code>-500</code>, <code>- 1000</code>, <code>- 10k</code>).",
            reply_to_message_id=msg_id,
            message_thread_id=message_thread_id
        )
        return True

    auto_mode = get_auto_generate()

    # İlk bekleme mesajını gönder
    status_resp = send_msg_func(
        chat_id,
        f"⏳ <b>[Video v{VIDEO_VERSION}] Yorumlar inceleniyor...</b>\n"
        f"• <i>En az {min_likes:,} beğeni almış komik yorumlar taranıyor...</i>",
        reply_to_message_id=msg_id,
        message_thread_id=message_thread_id
    )
    status_msg_id = None
    if status_resp and hasattr(status_resp, "json"):
        try:
            status_msg_id = status_resp.json().get("result", {}).get("message_id")
        except Exception:
            pass

    # Arka plan iş parçacığında gönderiyi çek ve süreci başlat (Ana döngüyü ASLA bloklama!)
    def worker():
        try:
            fetch_res = fetch_post_and_comments(target_url, min_likes=min_likes)
            if "error" in fetch_res:
                err_text = (f"⚠️ <b>[Video v{VIDEO_VERSION}] Yorumlar doğrulanamadı</b>\n"
                            f"{escape(str(fetch_res['error']))}")
                if status_msg_id and edit_msg_func:
                    edit_msg_func(chat_id, status_msg_id, err_text)
                else:
                    send_msg_func(chat_id, err_text, reply_to_message_id=msg_id, message_thread_id=message_thread_id)
                return

            comments = fetch_res.get("comments") or []
            if not comments:
                no_c_text = (
                    f"⚠️ <b>Uygun Yorum Bulunamadı:</b>\n"
                    f"Okunabilen yorumlar arasında <b>{min_likes:,}</b> ve üzeri beğeni almış yorum bulunamadı.\n\n"
                    f"💡 <i>Daha düşük bir eşikle tekrar deneyebilirsiniz:</i>\n"
                    f"• <code>{target_url} -100</code>\n"
                    f"• <code>{target_url} -0</code>"
                )
                if status_msg_id and edit_msg_func:
                    edit_msg_func(chat_id, status_msg_id, no_c_text)
                else:
                    send_msg_func(chat_id, no_c_text, reply_to_message_id=msg_id, message_thread_id=message_thread_id)
                return

            # Otomatik mod aktifse buton sormadan direkt derle
            unranked = all(c.get("known") is False for c in comments)
            if auto_mode and not unranked:
                if status_msg_id and edit_msg_func:
                    edit_msg_func(
                        chat_id,
                        status_msg_id,
                        f"🎬 <b>Video Kurgulanıyor...</b>\n"
                        f"• {min(5, len(comments))} popüler yorum seçildi.\n"
                        f"• Yorum kartları ve doğal sesler hazırlanıyor...\n"
                        f"• Video duraklatma ve 0.40s geçişler uygulanıyor...\n"
                        f"<i>(Lütfen işlem tamamlanana kadar bekleyin)</i>"
                    )
                _run_build_and_upload(
                    chat_id=chat_id,
                    thread_id=message_thread_id,
                    url=target_url,
                    fetch_res=fetch_res,
                    selected_indices=list(range(min(5, len(comments)))),
                    status_msg_id=status_msg_id,
                    send_video_func=send_video_func,
                    delete_msg_func=delete_msg_func,
                    edit_msg_func=edit_msg_func
                )
                return

            # İnteraktif / Hibrit Mod: Kullanıcıya yorumları ve butonları sun
            session_id = f"cv_{uuid.uuid4().hex[:8]}"
            default_selected = [] if unranked else list(range(min(5, len(comments))))
            is_anonymous = fetch_res.get("is_anonymous", False)
            with _session_lock:
                CV_SESSIONS[session_id] = {
                    "url": target_url,
                    "fetch_res": fetch_res,
                    "comments": comments,
                    "selected": default_selected,
                    "start_after": None,
                    "timings": {},
                    "ui_mode": "main",
                    "timing_target": None,
                    "min_likes": min_likes,
                    "is_anonymous": is_anonymous,
                    "chat_id": chat_id,
                    "thread_id": message_thread_id,
                    "status_msg_id": status_msg_id
                }

            msg_text = build_session_message_text(comments, default_selected, min_likes, target_url, is_anonymous=is_anonymous)
            keyboard = build_session_keyboard(session_id, comments, default_selected)

            if status_msg_id and edit_msg_func:
                edit_msg_func(chat_id, status_msg_id, msg_text, reply_markup=keyboard)
            else:
                send_msg_func(
                    chat_id,
                    msg_text,
                    reply_to_message_id=msg_id,
                    message_thread_id=message_thread_id,
                    reply_markup=keyboard
                )

        except Exception as e:
            print(f"[CommentVideo] İşleme hatası: {type(e).__name__}")
            if status_msg_id and edit_msg_func:
                edit_msg_func(chat_id, status_msg_id, f"❌ <b>Yorumlar işlenemedi</b> ({type(e).__name__})")

    threading.Thread(target=worker, daemon=True).start()
    return True

def handle_comment_video_callback(
    callback_query: dict,
    edit_msg_func=None,
    send_video_func=None,
    answer_cb_func=None,
    delete_msg_func=None
) -> bool:
    """Inline buton tıklamalarını (seçim değiştirme, video derleme) yönetir."""
    data = (callback_query.get("data") or "").strip()
    if not data.startswith("cv_"):
        return False

    cb_id = callback_query.get("id")
    msg = callback_query.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    message_id = msg.get("message_id")

    parts = data.split(":")
    action = parts[0]
    session_id = parts[1] if len(parts) > 1 else ""

    with _session_lock:
        session = CV_SESSIONS.get(session_id)

    if not session or session["chat_id"] != chat_id or session.get("status_msg_id") not in (None, message_id):
        if answer_cb_func:
            answer_cb_func(cb_id, text="⚠️ Bu oturumun süresi dolmuş veya geçersiz.", show_alert=True)
        return True

    def _refresh_panel():
        with _session_lock:
            snap = dict(
                session,
                selected=list(session["selected"]),
                timings=dict(session.get("timings") or {}),
            )
        new_text = build_session_message_text(
            snap["comments"], snap["selected"], snap["min_likes"], snap["url"],
            is_anonymous=snap.get("is_anonymous", False),
            start_after=snap.get("start_after"), timings=snap.get("timings"),
            ui_mode=snap.get("ui_mode", "main"), timing_target=snap.get("timing_target")
        )
        new_kb = build_session_keyboard(
            session_id, snap["comments"], snap["selected"],
            start_after=snap.get("start_after"), timings=snap.get("timings"),
            ui_mode=snap.get("ui_mode", "main"), timing_target=snap.get("timing_target")
        )
        if edit_msg_func:
            edit_msg_func(chat_id, message_id, new_text, reply_markup=new_kb)

    # 1. Yorum Aç/Kapat (Toggle)
    if action == "cv_tog" and len(parts) >= 3:
        if not re.fullmatch(r"[0-7]", parts[2]) or not 0 <= int(parts[2]) < len(session["comments"]):
            return True
        idx = int(parts[2])
        with _session_lock:
            sel = session["selected"]
            if idx in sel:
                sel.remove(idx)
            else:
                sel.append(idx)
                sel.sort()

        if answer_cb_func:
            status_txt = "Eklendi" if idx in session["selected"] else "Çıkarıldı"
            answer_cb_func(cb_id, text=f"Yorum #{idx+1} {status_txt}")
        _refresh_panel()
        return True

    # 2. İlk 5'i Seç
    if action == "cv_top5":
        with _session_lock:
            session["selected"] = list(range(min(5, len(session["comments"]))))
        if answer_cb_func:
            answer_cb_func(cb_id, text="İlk 5 popüler yorum seçildi.")
        _refresh_panel()
        return True

    # 2b. Zamanlama Menüsü Aç
    if action == "cv_tmenu":
        with _session_lock:
            session["ui_mode"] = "timing"
            session["timing_target"] = None
        if answer_cb_func:
            answer_cb_func(cb_id, text="⏱️ Zamanlama menüsü açıldı")
        _refresh_panel()
        return True

    # 2c. Ana Seçim Menüsüne Dön
    if action == "cv_tback":
        with _session_lock:
            session["ui_mode"] = "main"
            session["timing_target"] = None
        if answer_cb_func:
            answer_cb_func(cb_id, text="Yorum seçimine dönüldü")
        _refresh_panel()
        return True

    # 2d. Tüm Zamanları Sıfırla (Otomatik)
    if action == "cv_treset":
        with _session_lock:
            session["start_after"] = None
            session["timings"] = {}
            session["timing_target"] = None
        if answer_cb_func:
            answer_cb_func(cb_id, text="⏱️ Zamanlama otomatiğe sıfırlandı")
        _refresh_panel()
        return True

    # 2e. Toplu Başlangıç Saniyesi (Hepsi Xs+)
    if action == "cv_tbulk" and len(parts) >= 3:
        val = parts[2]
        with _session_lock:
            if val == "auto":
                session["start_after"] = None
                cb_txt = "Toplu zaman: Otomatik"
            else:
                try:
                    sec = max(0.0, min(600.0, float(val)))
                except ValueError:
                    return True
                session["start_after"] = sec
                cb_txt = f"Hepsi {format_sec(sec)} sonrasına ayarlandı"
        if answer_cb_func:
            answer_cb_func(cb_id, text=cb_txt)
        _refresh_panel()
        return True

    # 2f. Tekil Yorum Zamanlama Ekranı Aç
    if action == "cv_titem" and len(parts) >= 3:
        if not re.fullmatch(r"[0-7]", parts[2]) or not 0 <= int(parts[2]) < len(session["comments"]):
            return True
        idx = int(parts[2])
        with _session_lock:
            session["ui_mode"] = "timing_item"
            session["timing_target"] = idx
        if answer_cb_func:
            answer_cb_func(cb_id, text=f"Yorum #{idx+1} zamanı seçiliyor")
        _refresh_panel()
        return True

    # 2g. Tekil Yorum Zamanı Kaydet
    if action == "cv_tset" and len(parts) >= 4:
        if not re.fullmatch(r"[0-7]", parts[2]) or not 0 <= int(parts[2]) < len(session["comments"]):
            return True
        idx = int(parts[2])
        val = parts[3]
        with _session_lock:
            timings = session.setdefault("timings", {})
            if val == "auto":
                timings.pop(idx, None)
                cb_txt = f"Yorum #{idx+1}: Otomatik"
            else:
                try:
                    sec = max(0.0, min(600.0, float(val)))
                except ValueError:
                    return True
                timings[idx] = sec
                if idx not in session["selected"]:
                    session["selected"].append(idx)
                    session["selected"].sort()
                cb_txt = f"Yorum #{idx+1} -> {format_sec(sec)}"
            session["ui_mode"] = "timing"
            session["timing_target"] = None
        if answer_cb_func:
            answer_cb_func(cb_id, text=cb_txt)
        _refresh_panel()
        return True

    # 3. İptal
    if action == "cv_cancel":
        with _session_lock:
            CV_SESSIONS.pop(session_id, None)
        if answer_cb_func:
            answer_cb_func(cb_id, text="İşlem iptal edildi.")
        if delete_msg_func:
            delete_msg_func(chat_id, message_id)
        return True

    # 4. Videoyu Derle (Run)
    if action == "cv_run":
        if not session["selected"]:
            if answer_cb_func:
                answer_cb_func(cb_id, text="⚠️ Lütfen videoya eklenecek en az 1 yorum seçin!", show_alert=True)
            return True

        if answer_cb_func:
            answer_cb_func(cb_id, text="🎬 Video kurgulanıyor, lütfen bekleyin...")

        with _session_lock:
            if CV_SESSIONS.pop(session_id, None) is not session:
                return True
            sess_data = dict(
                session,
                selected=list(session["selected"]),
                timings=dict(session.get("timings") or {}),
            )
        sel_count = len(sess_data["selected"])
        t_summary = _timing_summary_label(sess_data.get("start_after"), sess_data.get("timings"))
        loading_text = (
            f"🎬 <b>Yorum Videosu Kurgulanıyor...</b>\n\n"
            f"• <b>Seçilen Yorum:</b> {sel_count} adet\n"
            f"• <b>⏱️ Zamanlama:</b> {t_summary}\n"
            "• 🎨 1080p OLED dark kartlar hazırlanıyor...\n"
            "• 🎙️ Edge-TTS doğal Türkçe seslendirmesi üretiliyor...\n"
            "• ⏱️ Video duraklatma ve 0.40s geçişler ekleniyor...\n\n"
            "<i>⏳ 9:16 hikâye videosu hazırlanıyor...</i>"
        )
        if edit_msg_func:
            edit_msg_func(chat_id, message_id, loading_text, reply_markup=None)

        # Arka planda derle
        def worker_build():
            _run_build_and_upload(
                chat_id=chat_id,
                thread_id=sess_data.get("thread_id"),
                url=sess_data["url"],
                fetch_res=sess_data["fetch_res"],
                selected_indices=sess_data["selected"],
                status_msg_id=message_id,
                send_video_func=send_video_func,
                delete_msg_func=delete_msg_func,
                edit_msg_func=edit_msg_func,
                start_after=sess_data.get("start_after"),
                comment_timings=sess_data.get("timings")
            )

        threading.Thread(target=worker_build, daemon=True).start()
        return True

    return False

def _run_build_and_upload(
    chat_id: int,
    thread_id,
    url: str,
    fetch_res: dict,
    selected_indices: list,
    status_msg_id: int,
    send_video_func,
    delete_msg_func,
    edit_msg_func,
    start_after=None,
    comment_timings=None
):
    """Videonun FFmpeg ile kurgulanıp Telegram'a yüklenmesini yöneten arka plan fonksiyonu."""
    try:
        res = create_funny_comments_video(
            url=url,
            selected_indices=selected_indices,
            pre_fetched_data=fetch_res,
            start_after=start_after,
            comment_timings=comment_timings
        )

        if not res.get("success"):
            err_msg = res.get("error", "Bilinmeyen kurgu hatası.")
            if edit_msg_func and status_msg_id:
                edit_msg_func(chat_id, status_msg_id, f"❌ <b>Video Kurgu Hatası:</b>\n{err_msg}")
            return

        video_path = res["video_path"]
        fsize_mb = os.path.getsize(video_path) / (1024 * 1024)
        c_count = res.get("comments_used", len(selected_indices))

        caption = (
            f"🎉 <b>Komik Yorum Videosu Hazır!</b>\n\n"
            f"• <b>Yorum Sayısı:</b> {c_count} adet\n"
            f"• <b>Boyut:</b> {fsize_mb:.1f} MB\n"
            f"• <b>Orijinal:</b> {escape(url)}"
        )

        # Telegram'a yükle
        upload_resp = send_video_func(
            chat_id=chat_id,
            video_path=video_path,
            caption=caption,
            message_thread_id=thread_id
        )

        # Yükleme başarılıysa geçici bekleme mesajını sil
        if upload_resp and hasattr(upload_resp, "status_code") and upload_resp.status_code == 200:
            if delete_msg_func and status_msg_id:
                delete_msg_func(chat_id, status_msg_id)
        else:
            if edit_msg_func and status_msg_id:
                edit_msg_func(chat_id, status_msg_id, f"✅ Video hazırlandı ancak Telegram'a yüklenirken hata oluştu.")

        # Üretilen geçici video dosyasını temizle
        try:
            if os.path.exists(video_path):
                os.remove(video_path)
        except Exception:
            pass

    except Exception as e:
        print(f"[CommentVideo] Build hatası: {e}")
        if edit_msg_func and status_msg_id:
            edit_msg_func(chat_id, status_msg_id, f"❌ <b>Beklenmeyen Hata:</b> {e}")
