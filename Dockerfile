FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

WORKDIR /app

# Node.js, Chromium, FFmpeg ve yazı tipleri (TweetShot headless capture, video kurgu ve Türkçe/Emoji desteği)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    tini \
    ffmpeg \
    chromium \
    fonts-liberation \
    fonts-noto-color-emoji \
    fonts-dejavu-core \
    fonts-freefont-ttf \
    && rm -rf /var/lib/apt/lists/*

# Node.js resmi imajdan gelir; sürümünü Renovate takip eder
COPY --from=node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e /usr/local/bin/node /usr/local/bin/node
COPY --from=node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# TweetShot bağımlılıkları ve kodları
COPY shots/tweet-shot/package*.json ./shots/tweet-shot/
RUN cd shots/tweet-shot && npm install --omit=dev

COPY shots/ ./shots/
COPY comment_video/ ./comment_video/
COPY *.py ./

ENV PYTHONUNBUFFERED=1
ENV PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium
ENV PORT=8080

VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["curl", "-fsS", "--max-time", "4", "-o", "/dev/null", "http://127.0.0.1:8080/"]

EXPOSE 8080

ENTRYPOINT ["/usr/bin/tini", "-g", "--"]
CMD ["python", "bot.py"]
