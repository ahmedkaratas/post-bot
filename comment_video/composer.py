#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
composer.py: Arka plan videosunun baştan sona kesintisiz akmasını sağlayan,
videoyu eşit aralıklara bölerek yorum anında videoyu TAM O KAREDE DONDURAN (Still Image),
yorum okuması bitince videoyu kaldığı tam o kareden devam ettiren profesyonel montaj motoru.

Apple Silicon / macOS QuickTime & iOS Uyumlu:
- macOS üzerinde Apple donanım hızlandırmalı 'h264_videotoolbox' kullanılır (Sıfır siyah ekran riski, 180+ FPS).
- Linux / Sunucu üzerinde 'libx264 -profile:v high -level 4.1' kullanılır.
- Her iki platformda da '-tag:v avc1' ve '-movflags +faststart' uygulanır.
"""

import os
import sys
import subprocess
import tempfile
import shutil

FFMPEG_BIN = shutil.which("ffmpeg") or ("/opt/homebrew/bin/ffmpeg" if os.path.exists("/opt/homebrew/bin/ffmpeg") else "ffmpeg")
FFPROBE_BIN = shutil.which("ffprobe") or ("/opt/homebrew/bin/ffprobe" if os.path.exists("/opt/homebrew/bin/ffprobe") else "ffprobe")

def get_video_encoder_args():
    """Platforma göre en uyumlu ve kararlı video encoder parametrelerini döner."""
    if sys.platform == "darwin":
        # macOS donanım kodlayıcı: QuickTime ve iOS ile %100 kusursuz çalışır
        return ["-c:v", "h264_videotoolbox", "-b:v", "4M", "-tag:v", "avc1"]
    else:
        # Linux / Coolify sunucu: H.264 High Profile
        return ["-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-profile:v", "high", "-level", "4.1", "-tag:v", "avc1"]

def get_media_info(file_path: str) -> dict:
    """Medya dosyasının süresini, çözünürlüğünü ve ses kanalı varlığını kontrol eder."""
    try:
        cmd_v = [
            FFPROBE_BIN, "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration:format=duration",
            "-of", "default=noprint_wrappers=1",
            file_path
        ]
        out_v = subprocess.check_output(cmd_v).decode()
        info = {}
        for line in out_v.strip().split("\n"):
            if "=" in line:
                k, v = line.split("=", 1)
                info[k.strip()] = v.strip()

        # Ses kanalı kontrolü
        cmd_a = [
            FFPROBE_BIN, "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_name",
            "-of", "default=noprint_wrappers=1",
            file_path
        ]
        out_a = subprocess.check_output(cmd_a).decode().strip()
        has_audio = bool("codec_name=" in out_a)

        dur = float(info.get("duration", 0) or 0)
        width = int(info.get("width", 1080) or 1080)
        height = int(info.get("height", 1920) or 1920)
        return {"duration": dur, "width": width, "height": height, "has_audio": has_audio, "is_valid": True}
    except Exception as e:
        print(f"[Composer] ffprobe hatası: {e}")
        return {"duration": 10.0, "width": 1080, "height": 1920, "has_audio": False, "is_valid": False}

def extract_still_frame(video_path: str, timestamp: float, output_image_path: str) -> bool:
    """Videonun timestamp saniyesindeki tam karesini tek bir statik fotoğraf olarak çıkarır."""
    try:
        cmd = [
            FFMPEG_BIN, "-y", "-filter_complex_threads", "1",
            "-ss", str(timestamp),
            "-i", video_path,
            "-frames:v", "1",
            output_image_path
        ]
        subprocess.check_call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        return os.path.exists(output_image_path)
    except Exception as e:
        print(f"[Composer] Kare çıkarma hatası: {e}")
        return False

def create_frozen_comment_clip(
    still_frame_path: str,
    comment_png: str,
    audio_path: str,
    duration: float,
    output_path: str,
    target_width: int = 1080,
    target_height: int = 1920
) -> bool:
    """
    Statik arka plan fotoğrafını loop ederek TAMAMEN HAREKETSİZ dondurur,
    üzerine yorum kartını ortalar ve TTS sesini ekler.
    """
    try:
        filter_complex = (
            f"[0:v]scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,"
            f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[bg];"
            f"[1:v]scale=w='min(iw,{target_width}-60)':h=-1[card];"
            f"[bg][card]overlay=(W-w)/2:(H-h)/2[v];"
            f"[2:a]apad,atrim=0:{duration},aresample=async=1,"
            f"aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[a]"
        )

        enc_args = get_video_encoder_args()

        cmd = [
            FFMPEG_BIN, "-y", "-filter_complex_threads", "1",
            "-loop", "1", "-i", still_frame_path,
            "-loop", "1", "-i", comment_png,
            "-i", audio_path,
            "-filter_complex", filter_complex,
            "-map", "[v]",
            "-map", "[a]",
            "-t", str(duration),
            *enc_args,
            "-r", "30",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-ar", "44100",
            "-ac", "2",
            output_path
        ]
        subprocess.check_call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        return True
    except Exception as e:
        print(f"[Composer] Dondurulmuş klip oluşturma hatası: {e}")
        return False

def create_normal_play_clip(
    bg_path: str,
    start_time: float,
    duration: float,
    has_audio: bool,
    output_path: str,
    target_width: int = 1080,
    target_height: int = 1920
) -> bool:
    """Orijinal videonun start_time -> start_time + duration aralığını doğal akışında keser."""
    try:
        enc_args = get_video_encoder_args()
        if has_audio:
            filter_complex = (
                f"[0:v]scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,"
                f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v];"
                f"[0:a]aresample=async=1,aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[a]"
            )
            cmd = [
                FFMPEG_BIN, "-y", "-filter_complex_threads", "1",
                *(["-loop", "1"] if bg_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")) else []),
                "-ss", str(start_time),
                "-t", str(duration),
                "-i", bg_path,
                "-filter_complex", filter_complex,
                "-map", "[v]",
                "-map", "[a]",
                *enc_args,
                "-r", "30",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "192k",
                "-ar", "44100",
                "-ac", "2",
                output_path
            ]
        else:
            filter_complex = (
                f"[0:v]scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,"
                f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v];"
                f"anullsrc=r=44100:cl=stereo,atrim=0:{duration}[a]"
            )
            cmd = [
                FFMPEG_BIN, "-y", "-filter_complex_threads", "1",
                *(["-loop", "1"] if bg_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")) else []),
                "-ss", str(start_time),
                "-t", str(duration),
                "-i", bg_path,
                "-filter_complex", filter_complex,
                "-map", "[v]",
                "-map", "[a]",
                *enc_args,
                "-r", "30",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "192k",
                "-ar", "44100",
                "-ac", "2",
                output_path
            ]

        subprocess.check_call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        return True
    except Exception as e:
        print(f"[Composer] Normal oynatım klibi hatası: {e}")
        return False

def plan_comment_schedule(total_duration: float, comments_data: list, start_after: float = None) -> list:
    """
    Yorumların video üzerinde hangi saniyede dondurularak gösterileceğini hesaplar.
    Dönüş: [(comment_item, freeze_timestamp), ...] — daima kronolojik (artan) ve video sınırları içinde.

    Kurallar:
    - Hiçbir zaman seçilmediyse (start_after=None, özel saniye yok): [0..T] aralığı (N+1) eşit parçaya bölünür.
    - Toplu start_after=S seçiliyse (özel saniye yok): İlk yorum S anında başlar, kalanlar [S..T] aralığına eşit yayılır.
    - Tekil yorumlara özel saniye (c_item['start_time']) verildiyse:
      * Özel zamanlı yorumlar çapa (anchor) olur; sırasız verildilerse kronolojik sıraya oturtulur.
      * İki çapa arasında kalan otomatik (None) yorumlar o iki çapa arasına eşit aralıkla yerleştirilir.
      * Sınır aşan saniyeler [0, T - 0.15] aralığına güvenli şekilde sıkıştırılır.
    """
    n = len(comments_data)
    if n == 0:
        return []

    T = float(total_duration) if (total_duration and total_duration > 0) else 10.0
    t_max = max(0.0, T - 0.15)
    base_start = None
    if start_after is not None:
        base_start = min(max(float(start_after), 0.0), t_max)

    def _clamp_time(val):
        if val is None:
            return None
        return min(max(float(val), 0.0), t_max)

    # Her öğe için manuel zamanı normalize et
    raw_items = [(item, _clamp_time(item.get("start_time"))) for item in comments_data]
    manual_positions = [idx for idx, (_, t) in enumerate(raw_items) if t is not None]

    # Durum 1: Hiç manuel zaman yok
    if not manual_positions:
        if base_start is None:
            interval = T / (n + 1)
            return [(item, min(t_max, (i + 1) * interval)) for i, (item, _) in enumerate(raw_items)]
        rem = max(0.0, T - base_start)
        if rem < 0.25:
            return [(item, base_start) for item, _ in raw_items]
        step = rem / n
        return [(item, min(t_max, base_start + i * step)) for i, (item, _) in enumerate(raw_items)]

    # Durum 2: En az bir manuel zaman var.
    # Manuel çapalar kronolojik sırayı bozuyorsa (ör. 1. yorum 8s, 2. yorum 2s),
    # yalnızca manuel çapaların kendi aralarındaki sırasını kronolojik dizerek geri sarmayı engelle.
    ordered_items = list(raw_items)
    manual_entries = sorted(
        [(pos, raw_items[pos][0], raw_items[pos][1]) for pos in manual_positions],
        key=lambda x: (x[2], x[0])
    )
    for target_pos, (_, item, t_val) in zip(manual_positions, manual_entries):
        ordered_items[target_pos] = (item, t_val)

    # Çapalar arası parçalı doğrusal enterpolasyon (Piecewise Linear Interpolation)
    times = [t for _, t in ordered_items]
    anchors = [i for i, t in enumerate(times) if t is not None]

    # 2a. İlk çapadan önceki otomatik yorumlar
    first_a = anchors[0]
    if first_a > 0:
        left_t = base_start if (base_start is not None and base_start <= times[first_a]) else 0.0
        right_t = times[first_a]
        for j in range(first_a):
            times[j] = left_t + (j + 1) * (right_t - left_t) / (first_a + 1)

    # 2b. Ardışık iki çapa arasındaki otomatik yorumlar
    for a_idx in range(len(anchors) - 1):
        left_i = anchors[a_idx]
        right_i = anchors[a_idx + 1]
        gap_count = right_i - left_i - 1
        if gap_count > 0:
            left_t = times[left_i]
            right_t = times[right_i]
            for j in range(1, gap_count + 1):
                times[left_i + j] = left_t + j * (right_t - left_t) / (gap_count + 1)

    # 2c. Son çapadan sonraki otomatik yorumlar
    last_a = anchors[-1]
    tail_count = n - 1 - last_a
    if tail_count > 0:
        left_t = times[last_a]
        if base_start is not None and base_start > left_t:
            left_t = base_start
        right_t = T
        for j in range(1, tail_count + 1):
            times[last_a + j] = min(t_max, left_t + j * (right_t - left_t) / (tail_count + 1))

    return [(ordered_items[i][0], min(t_max, max(0.0, float(times[i])))) for i in range(n)]


def build_composite_video(
    background_media: str,
    is_video: bool,
    comments_data: list,
    output_video_path: str,
    start_after: float = None
) -> bool:
    """
    Kusursuz Kronolojik Video Akışı:
    - Orijinal video baştan sona (0.0s -> Son) kesintisiz oynar.
    - Yorumlar (N adet) otomatik, toplu başlangıç (start_after) veya yorum bazlı özel saniyelere göre yerleştirilir.
    - Video o karede TAMAMEN DURUR (Still Frame). Yorum okunur.
    - Yorum bittiğinde video donduğu tam o saniyeden oynamaya DEVAM EDER.
    - Asla başa sarmaz, asla ileri-geri zıplamaz.
    """
    temp_dir = tempfile.mkdtemp(prefix="comment_video_")
    segment_files = []

    try:
        bg_info = get_media_info(background_media)
        total_bg_dur = bg_info.get("duration", 10.0) or 10.0
        has_audio = bg_info.get("has_audio", False)
        num_comments = len(comments_data)

        if num_comments == 0:
            print("[Composer] Yorum listesi boş!")
            return False

        expected_segments = 0

        if is_video:
            schedule = plan_comment_schedule(total_bg_dur, comments_data, start_after=start_after)
            times_str = ", ".join(f"{t:.2f}s" for _, t in schedule)
            print(f"[Composer] ⏱️ Toplam Video: {total_bg_dur:.2f}s | {num_comments} Yorum | Zamanlar: [{times_str}]")

            cursor_time = 0.0
            last_still_frame = None

            for i, (c_item, freeze_time) in enumerate(schedule):
                play_dur = freeze_time - cursor_time

                # 1. Normal Oynatım: Video cursor_time -> freeze_time arası akar (aynı saniyede arka arkaya yorumda atlanır)
                if play_dur >= 0.05:
                    expected_segments += 1
                    play_seg = os.path.join(temp_dir, f"seg_{i:02d}_play.mp4")
                    ok_play = create_normal_play_clip(
                        bg_path=background_media,
                        start_time=cursor_time,
                        duration=play_dur,
                        has_audio=has_audio,
                        output_path=play_seg
                    )
                    if ok_play and os.path.exists(play_seg):
                        segment_files.append(play_seg)

                # 2. Tam Donma: freeze_time anındaki kareyi TEK BİR FOTOĞRAF olarak çıkar
                if play_dur < 0.05 and last_still_frame and os.path.exists(last_still_frame):
                    still_frame = last_still_frame
                else:
                    still_frame = os.path.join(temp_dir, f"frame_{i:02d}.jpg")
                    ok_extract = extract_still_frame(background_media, freeze_time, still_frame)
                    if not ok_extract:
                        return False
                    last_still_frame = still_frame

                # 3. Yorum Okuma: O kare TAMAMEN HAREKETSİZ durur, yorum okunur
                expected_segments += 1
                c_dur = c_item["audio_duration"] + 0.40  # Yorum bittikten sonra tam 0.40s bekleme
                freeze_seg = os.path.join(temp_dir, f"seg_{i:02d}_freeze.mp4")
                ok_freeze = create_frozen_comment_clip(
                    still_frame_path=still_frame,
                    comment_png=c_item["card_png"],
                    audio_path=c_item["audio_mp3"],
                    duration=c_dur,
                    output_path=freeze_seg
                )
                if ok_freeze and os.path.exists(freeze_seg):
                    segment_files.append(freeze_seg)

                cursor_time = freeze_time

            # 4. Final Oynatım: Son yorum bittikten sonra videonun kalan kısmı tam bitişe kadar oynar
            last_dur = total_bg_dur - cursor_time
            if last_dur >= 0.08:
                expected_segments += 1
                last_seg = os.path.join(temp_dir, f"seg_{num_comments:02d}_final_play.mp4")
                ok_last = create_normal_play_clip(
                    bg_path=background_media,
                    start_time=cursor_time,
                    duration=last_dur,
                    has_audio=has_audio,
                    output_path=last_seg
                )
                if ok_last and os.path.exists(last_seg):
                    segment_files.append(last_seg)

        else:
            # Arka plan fotoğraf ise
            photo_interval = 2.0
            for i in range(num_comments):
                c_item = comments_data[i]
                c_dur = c_item["audio_duration"] + 0.40
                expected_segments += 1
                freeze_seg = os.path.join(temp_dir, f"seg_{i:02d}_freeze.mp4")
                ok_freeze = create_frozen_comment_clip(
                    still_frame_path=background_media,
                    comment_png=c_item["card_png"],
                    audio_path=c_item["audio_mp3"],
                    duration=c_dur,
                    output_path=freeze_seg
                )
                if ok_freeze and os.path.exists(freeze_seg):
                    segment_files.append(freeze_seg)

                if i < num_comments - 1:
                    expected_segments += 1
                    play_seg = os.path.join(temp_dir, f"seg_{i:02d}_play.mp4")
                    create_normal_play_clip(
                        bg_path=background_media,
                        start_time=0.0,
                        duration=photo_interval,
                        has_audio=False,
                        output_path=play_seg
                    )
                    if os.path.exists(play_seg):
                        segment_files.append(play_seg)

        if len(segment_files) != expected_segments:
            print(f"[Composer] Eksik segment ({len(segment_files)}/{expected_segments}), video gönderilmedi.")
            return False

        # 5. Tüm segmentleri tek dosyada birleştir
        # macOS üzerinde h264_videotoolbox, Linux üzerinde libx264 high profile
        concat_list_file = os.path.join(temp_dir, "concat_list.txt")
        with open(concat_list_file, "w") as f:
            for s in segment_files:
                f.write(f"file '{s}'\n")

        os.makedirs(os.path.dirname(os.path.abspath(output_video_path)), exist_ok=True)
        enc_args = get_video_encoder_args()
        concat_cmd = [
            FFMPEG_BIN, "-y", "-filter_complex_threads", "1",
            "-f", "concat",
            "-safe", "0",
            "-i", concat_list_file,
            "-c", "copy", "-movflags", "+faststart",
            output_video_path
        ]
        subprocess.check_call(concat_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        print(f"[Composer] Final video başarıyla derlendi: {output_video_path}")
        return True

    except Exception as e:
        print(f"[Composer] Video derleme hatası: {e}")
        return False
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
