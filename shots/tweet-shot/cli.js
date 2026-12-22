#!/usr/bin/env node
'use strict';

const path = require('path');
const fs = require('fs');
const puppeteer = require('puppeteer-core').default;
const { parseTweetInput, fetchTweet } = require('./lib/tweet');
const { renderCard } = require('./lib/card');
const { findChrome } = require('./lib/shot');

async function main() {
  const input = process.argv[2];
  const outputPath = process.argv[3];

  if (!input) {
    console.error(JSON.stringify({ success: false, error: 'Tweet URL veya ID gerekli' }));
    process.exit(1);
  }

  const parsed = parseTweetInput(input);
  if (!parsed || !parsed.id) {
    console.error(JSON.stringify({ success: false, error: 'Geçersiz Twitter / X linki veya ID' }));
    process.exit(1);
  }

  // 1. Tweet verilerini çek (yabancı dil ise otomatik Türkçe çeviri varsayılan; --no-translate ile kapatılabilir)
  const noTranslate = process.argv.includes('--no-translate');
  const trFlag = process.argv.find((a) => a.startsWith('--translate='));
  const translateTo = noTranslate ? '' : (trFlag ? trFlag.split('=')[1] : 'tr');
  const tweet = await fetchTweet(parsed.id, { translateTo });

  // 2. Metrik (etkileşim çubuğu) kontrolü: --no-metrics veya --metrics (Varsayılan: açık)
  const hasNoMetrics = process.argv.includes('--no-metrics') || process.argv[4] === '0' || process.argv[4] === 'false';
  const enableMetrics = !hasNoMetrics;

  const opts = {
    theme: 'oled',
    time: false,
    date: false,
    metrics: enableMetrics,
    views: false,
    media: true,
    footer: false,
    scale: 2,
  };

  const publicPath = path.resolve(__dirname, 'public');
  const html = renderCard(tweet, opts).replace('<head>', `<head><base href="file://${publicPath}/">`);

  // 3. Headless Chrome ile render (Linux container & Docker için optimize argümanlar)
  const browser = await puppeteer.launch({
    executablePath: findChrome(),
    headless: true,
    args: [
      '--no-sandbox',
      '--disable-setuid-sandbox',
      '--disable-dev-shm-usage',
      '--disable-gpu',
      '--renderer-process-limit=2',
      '--num-raster-threads=1',
      '--disable-software-rasterizer',
      '--no-first-run',
      '--disable-extensions',
      '--allow-file-access-from-files',
      '--font-render-hinting=none',
      '--force-color-profile=srgb',
    ],
  });

  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    await page.setViewport({ width: 560, height: 1200, deviceScaleFactor: opts.scale });
    await page.setContent(html, { waitUntil: 'domcontentloaded', timeout: 15000 });
    await page.waitForFunction("document.documentElement.dataset.ready === '1'", { timeout: 10000 }).catch(() => {});

    const el = await page.$('#shot');
    if (!el) throw new Error('Shot elementi bulunamadı');

    const buf = await el.screenshot({ type: 'png', captureBeyondViewport: true });

    if (outputPath) {
      fs.writeFileSync(outputPath, buf);
    } else {
      process.stdout.write(buf);
    }

    console.log(
      JSON.stringify({
        success: true,
        id: tweet.id,
        author: tweet.author.handle,
        name: tweet.author.name,
        text: tweet.text || '',
        likes: tweet.metrics?.likes ?? 0,
        photoUrls: (tweet.media || []).filter(m => m.type === 'photo' && m.url).map(m => m.url),
        mediaCount: tweet.media ? tweet.media.length : 0,
        translated: !!tweet.translated,
        translatedFrom: tweet.translatedFrom || null,
        translationProvider: tweet.translationProvider || null,
      })
    );
  } finally {
    await browser.close().catch(() => {});
  }
}

main().catch((err) => {
  console.error(JSON.stringify({ success: false, error: err.message || String(err) }));
  process.exit(1);
});
