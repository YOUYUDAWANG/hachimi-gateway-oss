// Usage page: the busiest stretch, filters and chart clock labels.
process.env.TZ = 'Asia/Shanghai';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const read = name => require('node:fs').readFileSync(`${__dirname}/${name}`, 'utf8');
const app = read('app.js');
const pick = name => app.match(new RegExp(`^function ${name}\\(.*?^}$`, 'ms'))[0];

const busiestStretch = Function(`${pick('busiestStretch')}; return busiestStretch;`)();
const hourly = used => Object.entries(used).map(([hour, tokens]) => ({ hour: Number(hour), tokens }));

test('busiest stretch is the shortest run holding half of the use', () => {
  assert.deepEqual(busiestStretch(hourly({ 9: 10, 14: 40, 15: 30, 20: 20 })), { hours: [14, 15], share: 70, peak: 14 });
});

test('busiest stretch crosses midnight', () => {
  assert.deepEqual(busiestStretch(hourly({ 23: 30, 0: 30, 12: 40 })).hours, [23, 0]);
});

test('no use means no stretch', () => {
  assert.equal(busiestStretch([]), null);
  assert.equal(busiestStretch(undefined), null);
  assert.equal(busiestStretch(hourly({ 3: 0 })), null);
});

test('filters are set, read and cleared per page', () => {
  const state = Function(`let view = 'usage-consumers', unifiedScope = 'all', unifiedProvider = '', pDrill = {}, uFilters = { model: '', project: '', agent: '' };
    ${pick('activeUsageFilter')} ${pick('setUsageFilter')}
    return { get: activeUsageFilter, set: setUsageFilter, open: v => { view = v; }, scope: () => unifiedScope };`)();
  state.set('model', 'm1'); state.set('device', 'mac');
  assert.equal(state.get('model'), 'm1');
  assert.equal(state.scope(), 'device:mac');
  assert.equal(state.get('device'), 'mac');
  state.open('usage-providers');
  assert.equal(state.get('device'), '');
  state.set('provider', 'claude');
  assert.equal(state.get('provider'), 'claude');
  for (const kind of ['device', 'provider', 'model']) state.set(kind, '');
  assert.equal(state.scope(), 'all');
  assert.equal(state.get('provider') + state.get('model'), '');
});

test('chart labels use the local timezone', () => {
  let option;
  const window = { echarts: { init: el => ({ getDom: () => el, setOption: o => { option = o; }, dispose() {} }) }, addEventListener() {} };
  const document = { getElementById: () => ({}) };
  Function('window', 'document', 'globalThis', read('vendor/charts.js'))(window, document, window);
  const at = Date.UTC(2026, 11, 20, 15, 0);
  window.HGCharts.renderTrend('t', { bucket_mode: 'hour', series: [{ bucket: at, tokens: 5, requests: 1 }] });
  assert.deepEqual(option.xAxis.data, ['23:00']);
  window.HGCharts.renderTrend('t', { bucket_mode: 'day', series: ['2026-12-18', '2026-12-19', '2026-12-20', '2026-12-21'].map(bucket => ({ bucket, tokens: 5 })) });
  assert.deepEqual(option.series[0].markArea.data.map(([a]) => a.xAxis), [1, 2]);
  window.HGCharts.renderRhythm('r', { hourly_rhythm: [{ hour: 1, tokens: 5, requests: 1 }] }, [1]);
  assert.doesNotMatch(option.tooltip.formatter([{ dataIndex: 0 }]), /JST/);
});
