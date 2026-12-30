#!/usr/bin/env node
'use strict';

/**
 * X/Twitter Search Scraper via Puppeteer
 * 
 * Verilen arama sorgusunu (örn: min_faves:5000 lang:tr since:2026-10-25) 
 * Puppeteer ve kullanıcının oturum çerezleri (auth_token, ct0) ile çalıştırır.
 */

const puppeteer = require('puppeteer-core').default;
const { findChrome } = require('../lib/shot');

async function searchTwitter(query, authToken, ct0, maxWait = 45000, searchMode = 'both') {
  if (!authToken || !ct0) {
    return {
      success: false,
      error: 'TWITTER_AUTH_TOKEN ve TWITTER_CT0 çerezleri gerekli.',
      tweets: []
    };
  }

  authToken = String(authToken).trim();
  ct0 = String(ct0).trim();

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
      '--no-first-run',
      '--disable-extensions',
      '--disable-component-update',
      '--disable-background-networking',
      '--disable-sync',
      '--disable-default-apps',
      '--mute-audio',
      '--no-default-browser-check',
      '--disable-blink-features=AutomationControlled',
      '--window-size=1280,900',
      '--js-flags=--max-old-space-size=256',
    ],
  });

  const tweetsFound = [];
  const seenIds = new Set();

  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(maxWait);
    await page.setViewport({ width: 1280, height: 900 });

    // Ağ trafiğini ve RAM kullanımını %70 azaltmak için resim, video ve font indirmelerini iptal et
    await page.setRequestInterception(true);
    page.on('request', (req) => {
      const type = req.resourceType();
      if (['image', 'media', 'font'].includes(type)) {
        req.abort();
      } else {
        req.continue();
      }
    });

    // Doğal Chrome User-Agent ve webdriver gizleme
    await page.setUserAgent({
      userAgent:
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
    });
    await page.evaluateOnNewDocument(() => {
      Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    });

    // Oturum çerezlerini doğrudan çerez deposuna ekle (CORS hatası yaratmaz)
    const cookiesToSet = [
      { name: 'auth_token', value: authToken, domain: '.x.com', path: '/', secure: true, httpOnly: true },
      { name: 'ct0', value: ct0, domain: '.x.com', path: '/', secure: true },
      { name: 'auth_token', value: authToken, domain: '.twitter.com', path: '/', secure: true, httpOnly: true },
      { name: 'ct0', value: ct0, domain: '.twitter.com', path: '/', secure: true },
    ];
    await browser.setCookie(...cookiesToSet);

    // SearchTimeline / SearchByRawQuery GraphQL yanıtlarını sürekli dinle (sayfalama / scroll cevaplarını da birleştirir)
    let resolveTabResponse = null;
    let timelineReceived = false;
    let searchError = '';

    page.on('response', async (res) => {
      try {
        const url = res.url();
        const isSearchEndpoint =
          url.includes('SearchTimeline') ||
          url.includes('SearchByRawQuery') ||
          url.includes('search_by_raw_query');
        if (!isSearchEndpoint) return;
        if ([401, 403, 429].includes(res.status())) {
          searchError = res.status() === 429
            ? 'X arama sınırına ulaşıldı (429). Daha sonra tekrar deneyin.'
            : 'X arama isteğini reddetti. Oturum durumunu kontrol edin.';
          if (resolveTabResponse) resolveTabResponse(false);
          return;
        }
        if (res.status() === 200) {
          const json = await res.json();
          timelineReceived = true;
          extractTweetsRecursively(json, tweetsFound, seenIds);
          if (resolveTabResponse) {
            const cb = resolveTabResponse;
            resolveTabResponse = null;
            cb(true);
          }
        }
      } catch (_) {}
    });

    // Hesap algoritmasından etkilenmemek için önce kronolojik & tarafsız 'live' sekmesini,
    // ardından (searchMode === 'both' ise) 'top' sekmesini aynı tarayıcı oturumunda tara.
    const tabsToScan = searchMode === 'top'
      ? [{ f: 'top', scrolls: 3 }]
      : searchMode === 'live'
      ? [{ f: 'live', scrolls: 4 }]
      : [{ f: 'live', scrolls: 4 }, { f: 'top', scrolls: 2 }];

    let currentUrl = '';
    let pageTitle = '';

    for (const tab of tabsToScan) {
      const tabPromise = new Promise((resolve) => {
        resolveTabResponse = resolve;
        setTimeout(() => {
          if (resolveTabResponse === resolve) resolveTabResponse = null;
          resolve(null);
        }, 20000).unref();
      });

      const searchUrl = `https://x.com/search?q=${encodeURIComponent(query)}&f=${tab.f}`;
      const document = await page.goto(searchUrl, {
        waitUntil: 'domcontentloaded',
        timeout: 30000,
      }).catch(() => null);
      const status = document?.status?.();
      if ([401, 403, 429].includes(status)) {
        searchError = status === 429
          ? 'X arama sınırına ulaşıldı (429). Daha sonra tekrar deneyin.'
          : `X arama sayfasına erişimi reddetti (HTTP ${status}). X oturumunu ve sunucu erişimini kontrol edin.`;
        break;
      }

      currentUrl = page.url();
      pageTitle = await page.title().catch(() => '');
      if (currentUrl.includes('/login') || currentUrl.includes('/i/flow/login')) {
        return {
          success: false,
          error: 'Twitter oturumu geçersiz (Login sayfasına yönlendirildi). Lütfen güncel TWITTER_AUTH_TOKEN ve TWITTER_CT0 çerezlerini girin.',
          currentUrl,
          title: pageTitle,
          tweets: []
        };
      }

      // Yeni X Relay SSR arayüzü ilk arama sonuçlarını doğrudan HTML yanıtına gömer
      if (status === 200 && typeof document?.text === 'function') {
        const htmlText = await document.text().catch(() => '');
        const ssrPayloads = extractEmbeddedJsonPayloads(htmlText);
        let ssrMatched = false;
        for (const payload of ssrPayloads) {
          if (payload?.data?.search_by_raw_query || payload?.data?.search_by_raw_query_v2) {
            timelineReceived = true;
            ssrMatched = true;
            extractTweetsRecursively(payload, tweetsFound, seenIds);
          }
        }
        if (ssrMatched && resolveTabResponse) {
          const cb = resolveTabResponse;
          resolveTabResponse = null;
          cb(true);
        }
      }

      await tabPromise;
      if (searchError) break;

      for (let scrollCount = 0; scrollCount < tab.scrolls; scrollCount++) {
        try {
          await page.evaluate(() => window.scrollBy(0, 1600));
          await new Promise((r) => setTimeout(r, 1500));
        } catch (_) {}
      }
    }

    // GraphQL ve SSR yakalanamadıysa DOM makale elemanlarını yedek olarak tara
    if (tweetsFound.length === 0) {
      await page.waitForSelector('article[data-testid="tweet"], article', { timeout: 3000 }).catch(() => {});
      const domTweets = await page.$$eval('article[data-testid="tweet"], article', (articles) => {
        return articles.map((art) => {
          const links = Array.from(art.querySelectorAll('a[href*="/status/"]'));
          let targetHref = '';
          for (const l of links) {
            const h = l.getAttribute('href') || '';
            if (h.includes('/status/') && !h.includes('/photo/') && !h.includes('/video/')) {
              targetHref = h;
              break;
            }
          }
          if (!targetHref && links.length > 0) {
            targetHref = links[0].getAttribute('href') || '';
          }

          const match = targetHref.match(/\/([a-zA-Z0-9_]+)\/status\/(\d+)/);
          const textEl = art.querySelector('div[data-testid="tweetText"]');

          let likeCount = 0;
          let replyCount = 0;
          let hasMetrics = false;
          const likeBtn =
            art.querySelector('button[data-testid="like"]') ||
            art.querySelector('button[aria-label*="Likes"], button[aria-label*="Like"]');
          if (likeBtn) {
            const label = likeBtn.getAttribute('aria-label') || '';
            const numMatch = label.match(/(\d[\d,\.]*)/);
            if (numMatch) {
              likeCount = parseInt(numMatch[1].replace(/[,\.]/g, ''), 10) || 0;
              hasMetrics = true;
            }
          }
          const replyBtn =
            art.querySelector('button[data-testid="reply"]') ||
            art.querySelector('button[aria-label*="Replies"], button[aria-label*="Reply"]');
          if (replyBtn) {
            const rLabel = replyBtn.getAttribute('aria-label') || '';
            const rMatch = rLabel.match(/(\d[\d,\.]*)/);
            if (rMatch) {
              replyCount = parseInt(rMatch[1].replace(/[,\.]/g, ''), 10) || 0;
              hasMetrics = true;
            }
          }
          const timeEl = art.querySelector('time[datetime]');
          const createdAtIso = timeEl ? (timeEl.getAttribute('datetime') || '') : '';

          return {
            id: match ? match[2] : null,
            author: match ? match[1] : '',
            url: match ? `https://x.com/${match[1]}/status/${match[2]}` : '',
            text: textEl ? textEl.innerText.trim() : (art.innerText || '').trim(),
            likes: likeCount,
            replies: replyCount,
            createdAt: createdAtIso,
            has_video: Boolean(art.querySelector('video, [data-testid="videoPlayer"]')),
            has_metrics: hasMetrics,
          };
        }).filter((t) => t.id && t.author);
      }).catch(() => []);

      for (const dt of domTweets) {
        if (!seenIds.has(dt.id)) {
          seenIds.add(dt.id);
          // Sayısal verisi olmayan adayı varsayılan 5000 basmak yerine metriksiz olarak kaydet
          tweetsFound.push({
            id: dt.id,
            author: dt.author,
            name: dt.author,
            text: dt.text,
            likes: dt.likes || 0,
            retweets: 0,
            replies: dt.replies || 0,
            quotes: 0,
            bookmarks: 0,
            views: 0,
            author_followers: 0,
            lang: '',
            url: dt.url,
            createdAt: dt.createdAt || '',
            is_promoted: false,
            has_video: dt.has_video,
            video_url: '',
            has_metrics: Boolean(dt.has_metrics),
            is_metric_missing: !dt.has_metrics
          });
        }
      }
    }

    if (!tweetsFound.length && (searchError || !timelineReceived)) {
      return { success: false, error: searchError || 'X arama yanıtı alınamadı. Erişimi ve oturumu kontrol edin.', tweets: [] };
    }

    // Beğeniye göre sırala (en popüler en üstte)
    tweetsFound.sort((a, b) => (b.likes || 0) - (a.likes || 0));

    return {
      success: true,
      query,
      count: tweetsFound.length,
      currentUrl,
      title: pageTitle,
      tweets: tweetsFound,
    };
  } catch (err) {
    return {
      success: false,
      error: err.message,
      tweets: tweetsFound,
    };
  } finally {
    await browser.close().catch(() => {});
  }
}

function parseMetricCount(val) {
  if (val === undefined || val === null || val === '') return 0;
  if (typeof val === 'number') return val;
  const cleaned = String(val).replace(/,/g, '').trim();
  const num = parseInt(cleaned, 10);
  return isNaN(num) ? 0 : num;
}

function extractEmbeddedJsonPayloads(htmlText) {
  if (!htmlText || typeof htmlText !== 'string') return [];
  const payloads = [];
  const marker = '"{\\"data\\":';
  let pos = 0;
  while (true) {
    const start = htmlText.indexOf(marker, pos);
    if (start === -1) break;
    let i = start + 1;
    let escaped = false;
    while (i < htmlText.length) {
      const ch = htmlText[i];
      if (escaped) {
        escaped = false;
      } else if (ch === '\\') {
        escaped = true;
      } else if (ch === '"') {
        break;
      }
      i++;
    }
    if (i < htmlText.length && htmlText[i] === '"') {
      try {
        const unescaped = JSON.parse(htmlText.slice(start, i + 1));
        const obj = JSON.parse(unescaped);
        if (obj && typeof obj === 'object') payloads.push(obj);
      } catch (_) {}
      pos = i + 1;
    } else {
      break;
    }
  }
  return payloads;
}

function extractVideoMedia(legacy, tweetObj) {
  const extended = legacy?.extended_entities || tweetObj?.extended_entities;
  const mediaList = extended?.media || tweetObj?.media_entities2 || tweetObj?.media_entities || [];
  for (const m of mediaList) {
    if ((m.type === 'video' || m.type === 'animated_gif') && m.video_info) {
      const variants = m.video_info.variants || [];
      const mp4s = variants
        .filter((v) => v.content_type === 'video/mp4' && v.url)
        .sort((a, b) => (b.bitrate || 0) - (a.bitrate || 0));
      return {
        has_video: true,
        video_url: mp4s[0]?.url || '',
        aspect_ratio: m.video_info.aspect_ratio || [],
        width: m.original_info?.width || 0,
        height: m.original_info?.height || 0,
        thumbnail_url: m.media_url_https || ''
      };
    }
  }
  return { has_video: false, video_url: '', aspect_ratio: [], width: 0, height: 0, thumbnail_url: '' };
}

/**
 * Twitter'ın karmaşık GraphQL / Relay SSR JSON çıktısını derinlemesine tarayarak tweet objelerini bulur.
 */
function extractTweetsRecursively(obj, tweetsList, seenIds) {
  if (!obj || typeof obj !== 'object') return;

  // Tweet objesi tespiti (eski legacy şeması + yeni Relay details/counts şeması)
  if (obj.tweet_results?.result || (obj.rest_id && (obj.legacy || obj.details))) {
    const tweetObj = obj.tweet_results?.result?.tweet || obj.tweet_results?.result || obj;
    const legacy = tweetObj.legacy || {};
    const details = tweetObj.details || {};
    const counts = tweetObj.counts || {};
    const fullText = legacy.full_text || details.full_text || '';
    if (fullText) {
      const tweetId = tweetObj.rest_id || legacy.id_str;
      if (tweetId && !seenIds.has(tweetId)) {
        const userRes = tweetObj.core?.user_results?.result || {};
        const userCore = userRes.core || userRes.legacy || userRes;
        const userLegacy = userRes.legacy || {};
        const userRel = userRes.relationship_counts || {};
        const authorHandle = userCore.screen_name || userRes.screen_name || '';
        const authorName = userCore.name || userRes.name || authorHandle;
        const pAuthorFollowers = parseMetricCount(
          userLegacy.followers_count ??
          userRel.followers ??
          userRes.followers_count ??
          userCore.followers_count
        );
        const cleanUrl = authorHandle
          ? `https://x.com/${authorHandle}/status/${tweetId}`
          : `https://x.com/i/status/${tweetId}`;

        // Promoted / Sponsorlu reklam tespiti
        const isPromoted = Boolean(
          tweetObj.promotedMetadata ||
          tweetObj.promoted_metadata ||
          obj.promotedMetadata ||
          obj.itemContent?.promotedMetadata ||
          (typeof tweetObj.source === 'string' && tweetObj.source.toLowerCase().includes('promoted'))
        );

        const vInfo = extractVideoMedia(legacy, tweetObj);

        const pLikes = parseMetricCount(legacy.favorite_count ?? counts.favorite_count);
        const pRetweets = parseMetricCount(legacy.retweet_count ?? counts.retweet_count);
        const pQuotes = parseMetricCount(legacy.quote_count ?? counts.quote_count);
        const pReplies = parseMetricCount(legacy.reply_count ?? counts.reply_count);
        const pBookmarks = parseMetricCount(legacy.bookmark_count ?? counts.bookmark_count);
        const pViews = parseMetricCount(tweetObj.views?.count);
        const createdAt =
          legacy.created_at ||
          (details.created_at_ms ? new Date(Number(details.created_at_ms)).toISOString() : '');
        const lang =
          legacy.lang ||
          tweetObj.grok_translated_post_with_availability?.data?.source_language ||
          '';

        if (tweetsList.length < 3) {
          console.error(`[x-search schema log] id=${tweetId} likes=${pLikes} rt=${pRetweets} quotes=${pQuotes} views=${pViews} followers=${pAuthorFollowers}`);
        }

        seenIds.add(tweetId);
        tweetsList.push({
          id: tweetId,
          author: authorHandle,
          name: authorName,
          author_followers: pAuthorFollowers,
          text: fullText,
          likes: pLikes,
          retweets: pRetweets,
          replies: pReplies,
          quotes: pQuotes,
          bookmarks: pBookmarks,
          views: pViews,
          lang,
          createdAt,
          url: cleanUrl,
          is_promoted: isPromoted,
          has_video: vInfo.has_video,
          video_url: vInfo.video_url,
          video_width: vInfo.width,
          video_height: vInfo.height,
          video_thumbnail: vInfo.thumbnail_url,
          has_metrics: true
        });
      }
    }
  }

  // Alt nesneleri tara
  if (Array.isArray(obj)) {
    for (const item of obj) {
      extractTweetsRecursively(item, tweetsList, seenIds);
    }
  } else {
    for (const key of Object.keys(obj)) {
      extractTweetsRecursively(obj[key], tweetsList, seenIds);
    }
  }
}

async function main() {
  // Python çağırıcısı zaman aşımında önce SIGTERM gönderir.
  try {
    const query = process.argv[2] || 'min_faves:5000 lang:tr';
    const authToken = process.env.TWITTER_AUTH_TOKEN || process.argv[3];
    const ct0 = process.env.TWITTER_CT0 || process.argv[4];
    const searchMode = process.env.TWEET_SEARCH_MODE || process.argv[5] || 'both';

    const result = await searchTwitter(query, authToken, ct0, 45000, searchMode);
    console.log(JSON.stringify(result));
    if (!result.success) process.exitCode = 1;
  } catch (err) {
    console.error('Scraper main hatası:', err);
    console.log(JSON.stringify({ success: false, error: err.message || String(err), tweets: [] }));
    process.exitCode = 1;
  }
}

if (require.main === module) {
  main();
}

module.exports = { searchTwitter };
