// Offline DOM fixtures: do not start the management server or send HTTP traffic.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(`${__dirname}/app.js`, 'utf8');

function setup() {
  const handlers = {}, nodes = {}, urls = [];
  const node = id => nodes[id] ||= {
    id: id.slice(1), classList: { toggle() {} }, dataset: {}, value: '', style: {},
    addEventListener() {}, focus() {}, setAttribute() {}, showModal() { this.open = true; }, close() { this.open = false; },
  };
  const context = vm.createContext({
    document: {
      querySelector: node, querySelectorAll: () => [], getElementById: id => node('#' + id),
      addEventListener(k, fn) { handlers[k] = fn; },
    },
    setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
    window: { addEventListener() {} }, location: { hash: '' }, URLSearchParams, URL, console,
    async fetch(url) {
      if (url === '/api/state') return new Promise(() => {});
      urls.push(url);
      return { ok: true, status: 200, json: async () => ({ events: [], total: 0 }) };
    }
  });
  const run = code => vm.runInContext(code, context);
  run(source);
  run('state = { accounts: [], quotas: [], routing: {}, settings: {} }');
  const click = dataset => handlers.click({ target: { dataset, closest(sel) { return sel === 'button' ? null : this; } } });
  return { run, node, context, urls, click, handlers };
}

const decision = {
  reason: 'account_switch', account_switch: true, model_fallback: true,
  priority: -2, weight: 0, strategy: 'weighted-round-robin', session_affinity: true, config_tag: '1234567890abcdef',
};

test('both observed switches, exact parameters, unknown history and local sessions', () => {
  const { run, node, context } = setup();
  context.sample = { decision, channel: 'gateway', requested_model: 'slot/old', model: 'm', resolved_model: 'studio/m', account_id: 'id', ts_ms: Date.now() };
  run('requestData = streamData = { events: [sample, {...sample, decision: null}, {...sample, channel: "local"}] }');
  for (const fn of ['streamDetail', 'requestDetail']) {
    run(fn + '(0)');
    const html = node('#drawer-body').innerHTML;
    for (const text of ['改走备用模型', '同模型换号', 'P-2 / 0', '按权重分配', '开启', decision.config_tag, 'data-account-requests="id"']) {
      assert.ok(html.includes(text), text);
    }
    run(fn + '(1)');
    assert.match(node('#drawer-body').innerHTML, /当时原因未记录/);
    assert.doesNotMatch(node('#drawer-body').innerHTML, /备用模型|换号|按权重/);
  }
  run('streamDetail(2)');
  assert.doesNotMatch(node('#drawer-body').innerHTML, /调度结果|data-account-requests|当时原因/);
  assert.match(run('streamView()'), /同模型换号/);
  assert.match(run('decisionLabel({...sample.decision, model_fallback: false})'), /^同模型换号$/);
  assert.match(run('decisionLabel({...sample.decision, account_switch: false})'), /^改走备用模型$/);
});

test('account drill clears unrelated filters, preserves the selected account and pages by active filters', async () => {
  const { run, node, urls, click, handlers } = setup();
  run(`state.accounts = [{ id: "id", note: "test", kind: "api_key", enabled: true }];
    insightsData = { days: 1, generated_at: Date.now(), accounts: [] };
    requestStatus = "failed"; requestApp = "other"; requestModel = "other"; requestPage = 9;
    detail("id")`);
  assert.match(node('#drawer-body').innerHTML, /data-account-requests="id"/);
  await click({ accountRequests: 'id', resolved: 'studio/m' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(node('#drawer').open, false);
  assert.match(node('#view').innerHTML, /id="request-account".*value="id" selected>test/);
  const q = new URL(urls.at(-1), 'http://fixture').searchParams;
  assert.equal(q.get('account'), 'id');
  assert.equal(q.get('resolved'), 'studio/m');
  assert.equal(q.get('page'), '0');
  assert.equal(q.get('app'), '');
  assert.equal(q.get('status'), 'all');
  node('#request-account').value = 'alt';
  node('#request-status').value = 'failed';
  node('#request-app').value = 'app';
  node('#request-model').value = 'slot/name';
  await handlers.change({ target: node('#request-account') });
  const changed = new URL(urls.at(-1), 'http://fixture').searchParams;
  assert.equal(changed.get('account'), 'alt');
  assert.equal(changed.get('status'), 'failed');
  assert.equal(changed.get('model'), 'slot/name');
  assert.equal(changed.get('app'), 'app');
  run(`requestData = {events: [{ model: 'slot/name', resolved_model: 'studio/m' }]}`);
  assert.match(run('systemView()'), /data-open-pool="studio\/m"/);
  assert.doesNotMatch(run('systemView()'), /data-open-pool="slot\//);
});

test('business dependencies keep configuration, past slots and direct-only models separate; escape every label', () => {
  const { run, context } = setup();
  context.model = 'm"><img src=x>';
  run(`slotsData = {slots: [
    { id: "slot/one", system: "<img>", label: "one", model, enabled: true },
    { id: "slot/two", label: "two", model: "other", fallbacks: ["a", model], enabled: false }
  ]};
  impactData = { generated_at: Date.now(), truncated: true, scanned: 100, models: [
    { model, requests: 8, failed: 1, slots_count: 3, direct_count: 4, unknown: 1,
      direct: [{ label: "<img>", requests: 2 }], slots: [{ label: "slot/deleted", requests: 3 }] },
    { model: "direct-only", requests: 1, direct_count: 1, slots_count: 0 }
  ]};`);
  const html = run('modelImpactHtml(model)');
  assert.doesNotMatch(html + run('slotsView()'), /<img/);
  for (const text of ['主用', '备用 2，已停用', 'slot/deleted', '直调 4', '入口未知 1', '其余 2 条', '仅统计最近 100 条']) {
    assert.ok(html.includes(text), text);
  }
  assert.match(run('slotsView()'), /data-open-pool="m&quot;&gt;&lt;img/);
  assert.match(run('impactPicker()'), /direct-only/);
  assert.match(run('modelImpactHtml("direct-only")'), /没有同名主备槽位/);
  assert.doesNotMatch(run('modelImpactHtml("other")'), /slot\/deleted|直调 4/);
});

test('workbench separates quota entities from HG accounts, highlights the limiting window and never advertises stale T3', () => {
  const { run } = setup();
  run(`const w = (window, remaining, status = 'ok') => ({ window, window_label: window, unit: '%', remaining, primary_source: 'hg', status });
    const claude = {provider: 'claude', entity_id: 'c', hg_account_id: 'id', t3: { state: 'ready' }, windows: [w('5 小时', 100), w('每周', 0, 'exhausted')]};
    const ag = {provider: 'antigravity', entity_id: 'g', windows: [w('third_party_5h', 0), w('gemini_weekly', 51)]};
    const old = {provider: 'codex', entity_id: 'old', windows: [w('旧', 100, 'stale'), w('未知', null)]};
    state.accounts = [{id: 'id', enabled: true, cooldown_count: 1}];
    state.unified_quotas = {
      cards: [claude, ag, old].map(e => ({...e, entity_count: 1, entity_ids: [e.entity_id]})),
      entities: [claude, ag, old], sources: {t3_pool: {state:'stale'}},
      dispatch_pool: {state:'stale', providers: [{ scheduler_state:'ready', linked_entity_id:'c' }]}
    };`);
  const html = run('renderUnifiedQuotasSection()');
  assert.match(html, /HG 接入 1 · 有冷却 1 · 跨源实体 1/);
  assert.match(html, /每周 · 最低剩余[\s\S]*已用尽/);
  assert.match(html, /Gemini 每周/);
  assert.match(html, /无有效额度读数/);
  assert.match(html, /T3 上次可用/);
  assert.doesNotMatch(html, /T3 ready|third_party|—%|<div class="qt-num">100%/);
  assert.doesNotMatch(run("uqMode='table'; renderUnifiedQuotasSection()"), /正常|T3 ready|third_party|—%/);
  const primary = run(`uqCardPrimary({entity_count: 7}, [{windows:[w("5h", 0)]}, {windows:[w("5h", 88)]}])`);
  assert.match(primary.label, /最低/);
  assert.equal(primary.num, '0%');
});

test('coalesces Gemini windows, rejects stale sources and never equates channel registration with a balance', () => {
  const { run } = setup();
  run(`const item = {provider:'antigravity', windows: [
    {window:'gemini_5h', remaining:99, unit:'%', primary_source:'magpie', observed_at_ms:1},
    {window:'five_hour', remaining:36, unit:'%', primary_source:'hg', observed_at_ms:2},
    {window:'third_party_weekly', remaining:0, unit:'%', primary_source:'magpie'}
  ]};
  state.unified_quotas = {
    sources: {hg:{state:'fresh'}},
    entities: [{entity_id:'key', channel_status:'在线', display_name:'Key'}],
    cards: [{provider:'credits_pool', is_credit_pool:true, entity_ids:['key'], balances:[{display:'在线'}]}]
  }`);
  assert.equal(run('uqWindows(item).length'), 1);
  assert.equal(run('uqWindows(item)[0].remaining'), 36);
  assert.equal(run(`state.unified_quotas.sources.hg.state = 'stale'; uqWindows(item)[0].remaining`), 99);
  assert.doesNotMatch(run('renderUnifiedQuotasSection()'), /在线/);
  assert.match(run(`uqMode='table'; renderUnifiedQuotasSection()`), /已登记/);
});

test('workbench orders future resets and cooldowns without predicting recovery or global outages', () => {
  const { run } = setup();
  const html = run(`state.accounts = [{ id: 'a', label: 'test', enabled: true, cooldowns: [{scope: 'model', model_key: 'm', retry_at: Date.now()+90000}] }];
    state.quota_report = {entries:[{entry_id:'a', windows:[
      {window:'weekly', usage:{remaining_percent:0}, reset:{next_reset_at_ms: Date.now()+60000}},
      {window:'daily', stale:true, usage:{remaining_percent:5}, reset:{next_reset_at_ms: Date.now()+50000}}
    ]}]};
    slotsData = {slots: [
      {enabled:true, model_available:false, health:'warn', model:'cold'},
      {enabled:true, model_available:true, health:'ok', model:'ok', stats: {last_ok_at: Date.now()}},
      {enabled:true, model_available:true, health:'error', model:'err'},
      {enabled:true, model_available:null, health:'ok', model:'maybe'}
    ], cooling_models: {cold:{}}};
    overviewView()`);
  assert.match(html, /可用 1 · 主模型冷却 1 · 异常 1 · 告警 0 · 待确认 1/);
  assert.match(html, /data-open-pool="cold"/);
  assert.match(html, /部分模型冷却/);
  assert.match(html, /每周 · 剩 0%[\s\S]*m · 最早可重试/);
  assert.doesNotMatch(html, /每日 · 剩 5%|整号冷却|已恢复/);
});

test('first screen prices each window in USD and says so when it cannot yet', () => {
  const { run } = setup();
  run(`state.accounts = [{ id: 'c', provider: 'claude', enabled: true, label: 'main' },
      { id: 'x', provider: 'codex', enabled: true, label: 'new' }, { id: 'off', provider: 'codex', enabled: false }];
    state.quotas = [
      { account_id: 'c', window: 'five_hour', remaining: 80, valid: true, stale: false, observed_at: Date.now()-1000, reset_at: Date.now() + 3600000 },
      { account_id: 'c', window: 'weekly', remaining: 50, valid: true, stale: false, observed_at: Date.now()-1000 },
      { account_id: 'c', window: 'weekly', scope: 'opus', remaining: 1 },
      { account_id: 'x', window: 'weekly', remaining: 98, valid: true, stale: false, observed_at: Date.now()-1000 }];
    state.quota_capacity = { accounts: { c: { windows: {
      five_hour: { full_usd: 55, cycles: [{ full_usd: 50 }, { full_usd: 60 }] },
      weekly: { full_usd: 400, cycles: [{ full_usd: 400 }] } } } } };`);
  const html = run('quotaValueSection()');
  for (const text of ['7 天剩余 · API 等值估算 <b>$200</b>', '$44<', '满额估算 $55<', '近 2 个周期 $50–$60', '暂无满额估算']) {
    assert.ok(html.includes(text), text);
  }
  assert.equal(html.match(/class="qv-row"/g).length, 2);
  assert.equal(run('state.quotas = []; state.quota_capacity = null; quotaValueSection()'), '');
});

test('usage matrix folds the tail on both axes and transposes', () => {
  const { run } = setup();
  run(`chartMetric = 'tokens'; globalThis.flows = Array.from({ length: 12 }, (_, i) => ({
    agent_id: 'a' + i, agent_label: 'Agent' + i, provider_id: 'p' + i % 8, provider_label: 'Prov' + i % 8, tokens: 1000 - i * 10 }));`);
  const agents = run(`usageMatrix({ flows }, 'agent')`), providers = run(`usageMatrix({ flows }, 'provider')`);
  assert.ok(agents.includes('其他 5 个') && agents.includes('其他 3 个'));
  assert.ok(providers.includes('其他 7 个') && providers.includes('data-pdrill-id="p0"'));
  assert.doesNotMatch(agents + providers, /style=/);
});

test('homepage API-equivalent amount counts only current valid unscoped observations', () => {
  const { run } = setup();
  run(`
    const ts = Date.now();
    state.accounts = [{id:'fresh',enabled:true,provider:'claude'}, {id:'stale',enabled:true,provider:'codex'},
      {id:'invalid',enabled:true,provider:'codex'}, {id:'unknown',enabled:true,provider:'claude'},
      {id:'zero',enabled:true,provider:'codex'}, {id:'late',enabled:true,provider:'claude'},
      {id:'reset',enabled:true,provider:'claude'}, {id:'off',enabled:false,provider:'codex'}];
    state.quotas = [
      {account_id:'fresh',window:'weekly',remaining:60,valid:true,stale:false,observed_at:ts-1000,reset_at:ts+90000},
      {account_id:'fresh',window:'weekly',scope:'opus',remaining:1,valid:true,observed_at:ts-10},
      {account_id:'stale',window:'weekly',remaining:60,valid:true,stale:true,observed_at:ts-1000},
      {account_id:'invalid',window:'weekly',remaining:60,valid:false,stale:false,observed_at:ts-1000},
      {account_id:'zero',window:'seven_day',remaining:0,valid:true,stale:false,observed_at:ts-1000},
      {account_id:'late',window:'weekly',remaining:60,valid:true,stale:false,observed_at:ts-3600001},
      {account_id:'reset',window:'weekly',remaining:60,valid:true,stale:false,observed_at:ts-1000,reset_at:ts-1},
      {account_id:'off',window:'weekly',remaining:90,valid:true,observed_at:ts-1000}
    ];
    state.quota_capacity = {accounts:Object.fromEntries(state.accounts.map(a=>[a.id,{windows:{
      weekly:{full_usd:100,remaining_pct:99,remaining_usd:99}
    }}]))};
  `);
  const html = run('quotaValueSection()');
  assert.match(html, /7 天剩余 · API 等值估算 <b>\$60<\/b>/);
  assert.match(html, /2 \/ 7 个启用订阅账号/);
  assert.match(html, /已过期/);
  assert.match(html, /剩余额度未知/);
  assert.doesNotMatch(html, /class="qv-num">\$100|class="qv-num">\$99/);
  const rows = run('quotaValueRows().map(({a,cells})=>[a.id,cells[1].reading])');
  assert.equal(rows.find(r=>r[0]==='fresh')[1].current,60);
  assert.equal(rows.find(r=>r[0]==='zero')[1].current,0);
  for (const id of ['stale','invalid','unknown','late','reset']) assert.equal(rows.find(r=>r[0]===id)[1].current,null,id);
  assert.doesNotMatch(run("stateError='offline'; quotaValueSection()"), /7 天剩余 · API 等值估算 <b>/);
});
