// Arama CLI'sini gerçek bir stdout borusu ve taklit sayfa ile test eder.
const launcher = require('../shots/tweet-shot/node_modules/puppeteer-core');
const listeners = {};
const page = {
  setDefaultTimeout() {}, setViewport() {}, setRequestInterception() {},
  setUserAgent() {}, evaluateOnNewDocument() {}, setCookie() {},
  on(name, callback) { listeners[name] = callback; },
  async goto() {
    if (process.env.TEST_DOCUMENT_HTTP) {
      return { status: () => Number(process.env.TEST_DOCUMENT_HTTP) };
    }
    await listeners.response({
      url: () => 'https://example.invalid/SearchTimeline',
      status: () => Number(process.env.TEST_HTTP),
      json: async () => Array.from({length: 300}, (_, i) => ({
        rest_id: String(100000 + i),
        legacy: {full_text: 'ğ'.repeat(500), favorite_count: i, lang:'tr'},
      })),
    });
  },
  url: () => '', async title() { return ''; },
  async evaluate() { throw Error('scroll disabled'); },
  async waitForSelector() {}, async $$eval() { return []; },
};
launcher.launch = async () => ({newPage: async () => page, close: async () => {}});
