"""Yalnızca metin tweetleri için tarayıcı gerektirmeyen sade OLED kart."""
import io
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont
import requests


def _wrap(text, font, width):
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            new = f"{line} {word}".strip()
            if font.getlength(new) <= width:
                line = new
                continue
            if line:
                lines.append(line)
            line = ""
            for char in word:
                if font.getlength(line + char) > width:
                    lines.append(line)
                    line = ""
                line += char
        lines.append(line)
    return lines


def text_card(tweet_id, metrics, translate_to):
    """Veriyi aynı açık kaynaktan al. Alıntı, anket ve medyayı sessizce atlama."""
    if not tweet_id or not re.fullmatch(r"\d{1,25}", str(tweet_id)):
        return None
    suffix = "/tr" if translate_to == "tr" else ""
    response = requests.get(f"https://api.fxtwitter.com/i/status/{tweet_id}{suffix}", timeout=8)
    response.raise_for_status()
    tw = response.json().get("tweet") or {}
    if str(tw.get("id")) != str(tweet_id) or tw.get("media") or tw.get("quote") or tw.get("poll"):
        return None
    text = tw.get("text") or ""
    if suffix and tw.get("lang") not in ("tr", "und", "zxx", "qme", "art", "qam"):
        text = (tw.get("translation") or {}).get("text") or ""
    author = tw.get("author") or {}
    handle = author.get("screen_name")
    if not handle or not text.strip() or len(text) > 1200:
        return None
    name = author.get("name") or handle
    fonts = Path("/usr/share/fonts/truetype/dejavu")
    bold = ImageFont.truetype(str(fonts / "DejaVuSans-Bold.ttf"), 39)
    small = ImageFont.truetype(str(fonts / "DejaVuSans.ttf"), 31)
    image = Image.new("RGB", (1080, 1350), "black")
    draw = ImageDraw.Draw(image)
    for size in range(48, 27, -2):
        body = ImageFont.truetype(str(fonts / "DejaVuSans.ttf"), size)
        lines = _wrap(text, body, 944)
        spacing = int(size * 1.4)
        height = 118 + len(lines) * spacing + (78 if metrics else 0)
        if height <= 1210:
            break
    else:
        return None
    y = (1350 - height) // 2
    title = " ".join(name.split())
    if bold.getlength(title) > 944:
        title = _wrap(title, bold, 875)[0] + "…"
    draw.text((68, y), title, font=bold, fill="white")
    draw.text((68, y + 52), f"@{handle}", font=small, fill="#90999f")
    y += 118
    for line in lines:
        draw.text((68, y), line, font=body, fill="#f2f2f2")
        y += spacing
    if metrics:
        draw.line((68, y+12, 1012, y+12), fill="#2f3336", width=2)
        for x, key, label in ((68, "replies", "yanıt"), (376, "retweets", "repost"), (694, "likes", "beğeni")):
            if isinstance(tw.get(key), int):
                count = f"{tw[key]:,}".replace(",", ".")
                draw.text((x, y+34), f"{count} {label}", font=small, fill="#a7afb5")
    out = io.BytesIO()
    image.save(out, format="PNG")
    out.seek(0)
    return out, {"id": str(tweet_id), "author": handle, "name": name, "text": text,
                 "likes": tw.get("likes") or 0, "photoUrls": [], "renderer": "pillow"}, None
