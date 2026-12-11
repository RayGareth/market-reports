// Render the dashboard with synthetic public payloads and no network requests.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const script = fs.readFileSync(require('node:path').join(__dirname, '../assets/market.js'), 'utf8');
const kospi = {
  id: 'kospi', name: 'KOSPI', region: 'kr', close: 1234.56, changePct: 1.25,
  asOf: '2026-12-10', previousAsOf: '2026-12-09',
  closeAt: '2026-12-10T06:30:00Z', collectedAt: '2026-12-10T07:00:00Z',
  verified: false, validated: true, verificationStatus: 'pending',
  source: 'https://finance.naver.com/sise/sise_index_day.naver?code=KOSPI',
  sourceName: '네이버 금융',
};
const kosdaq = {
  ...kospi, id: 'kosdaq', name: 'KOSDAQ', close: 654.32,
  source: 'https://finance.yahoo.com/quote/%5EKQ11/history/', sourceName: 'Yahoo Finance',
};
const state = row => ({
  id: row.id, name: row.name, region: row.region, expectedAsOf: row.asOf, status: 'single_source',
});
const node = tag => ({
  tag, children: [], dataset: {},
  append(...children) { this.children.push(...children); },
  querySelectorAll() { return []; },
});

async function render(indices, marketStatus) {
  let finish;
  const rendered = new Promise(resolve => { finish = resolve; });
  const metrics = node('main');
  metrics.replaceChildren = (...cards) => finish(cards);
  const summary = node('div');
  vm.runInNewContext(script, {
    fetch: async () => ({ok: true, json: async () => ({indices, marketStatus})}),
    document: {
      getElementById: id => id === 'market-metrics' ? metrics : summary,
      createElement: node, querySelectorAll: () => [], addEventListener() {},
    },
    setInterval() {}, window: {addEventListener() {}},
  });
  return rendered;
}

const price = card => card.children.find(child => child.tag === 'strong').textContent;
const badge = card => card.children.find(child => child.className === 'metric-validation')?.textContent;
const details = card => card.children.find(child => child.tag === 'details').children[1].children;

async function run() {
  const [naver, yahoo] = await render([kospi, kosdaq], [{...state(kospi), verificationReason: 'invalid'}, state(kosdaq)]);
  assert.equal(price(naver), '1,234.56');
  assert.equal(price(yahoo), '654.32');
  for (const [card, row] of [[naver, kospi], [yahoo, kosdaq]]) {
    assert.equal(badge(card), '교차 검증 전');
    assert(details(card).some(child => child.textContent.includes('기준 거래일 2026-12-10 (KST)')));
    assert(details(card).some(child => child.href === row.source));
  }
  const [verified] = await render([{...kospi, verified: true}], [{...state(kospi), status: 'verified'}]);
  assert.equal(badge(verified), '교차 검증 완료');
  const sp500 = {
    ...kospi, id: 'sp500', name: 'S&P 500', region: 'us',
    source: 'https://finance.yahoo.com/quote/%5EGSPC/history/', sourceName: 'Yahoo Finance',
    closeAt: '2026-12-10T21:00:00Z', collectedAt: '2026-12-10T22:00:00Z',
  };
  const [, , us] = await render([sp500], [state(sp500)]);
  assert.equal(price(us), '1,234.56');
  assert.equal(badge(us), '교차 검증 전');
  for (const [row, marketState] of [
    [null, {...state(kospi), status: 'missing'}],
    [kospi, {...state(kospi), status: 'disagreement'}],
    [kospi, {...state(kospi), status: 'invalid'}],
    [{...kospi, validated: false}, state(kospi)],
    [{...kospi, verificationStatus: 'failed'}, state(kospi)],
    [{...kospi, publication: {status: 'private_only'}}, state(kospi)],
    [{...kospi, source: kosdaq.source}, state(kospi)],
    [{...kospi, close: 0}, state(kospi)],
    [{...kospi, changePct: Infinity}, state(kospi)],
    [{...kospi, previousAsOf: kospi.asOf}, state(kospi)],
    [kospi, {...state(kospi), expectedAsOf: '2026-12-09'}],
    [{...kospi, collectedAt: '2026-12-10T06:29:59Z'}, state(kospi)],
  ]) {
    const [blocked, independent] = await render([...(row ? [row] : []), kosdaq], [marketState, state(kosdaq)]);
    assert.equal(price(blocked), '자료 확인 대기');
    assert.equal(price(independent), '654.32');
  }
  console.log('Korean dashboard: pending sources, verification labels, and blocked quotes passed');
}

if (require.main === module) run().catch(error => { console.error(error); process.exitCode = 1; });
module.exports = run;
