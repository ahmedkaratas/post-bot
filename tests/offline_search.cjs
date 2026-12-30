// Arama CLI'sini gerçek bir stdout borusu ve taklit sayfa ile test eder.
const launcher = require('../shots/tweet-shot/node_modules/puppeteer-core').default;
const listeners = {};
const page = {
  setDefaultTimeout() {}, setViewport() {}, setRequestInterception() {},
  setUserAgent() {}, evaluateOnNewDocument() {},
  on(name, callback) { listeners[name] = callback; },
  async goto() {
    if (process.env.TEST_DOCUMENT_HTTP) {
      return { status: () => Number(process.env.TEST_DOCUMENT_HTTP) };
    }
    if (process.env.TEST_SSR_HTML) {
      const payload = JSON.stringify({
        data: {
          search_by_raw_query: {
            search_timeline: {
              timeline: {
                instructions: [{
                  entries: [{
                    entry_id: 'tweet-2134231192954388844',
                    content: {
                      itemContent: {
                        tweet_results: {
                          result: {
                            __typename: 'Tweet',
                            rest_id: '2134231192954388844',
                            core: { user_results: { result: { core: { screen_name: 'deneme_ssr', name: 'Deneme SSR' }, relationship_counts: { followers: 1850 } } } },
                            counts: { favorite_count: 2124, retweet_count: 267, reply_count: 270, quote_count: 266, bookmark_count: 58 },
                            details: { full_text: 'Yeni Relay SSR metni', created_at_ms: 1797675343000 },
                            legacy: { lang: 'tr' },
                            views: { count: '26718' },
                          },
                        },
                      },
                    },
                  }],
                }],
              },
            },
          },
        },
      });
      const html = `<script>($R=>$R[29].next({result:{kind:0,value:${JSON.stringify(payload)}}}))()</script>`;
      return { status: () => 200, text: async () => html };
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
launcher.launch = async () => ({newPage: async () => page, setCookie: async () => {}, close: async () => {}});
