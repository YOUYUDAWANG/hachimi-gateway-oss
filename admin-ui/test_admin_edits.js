// Run with node --test test_admin_edits.js. All HTTP and dialog responses are local fixtures.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(`${__dirname}/app.js`, 'utf8');

async function fixture() {
  const nodes = new Map(), events = {}, posts = [];
  const server = { accounts: [], routing: { strategy: 'fill-first', request_retry: 3 }, quotas: [] };
  const slots = {
    slots: [
      { id: 'slot/art', system: 'art', label: 'story', kind: 'chat', model: 'sol', fallbacks: ['astra'], enabled: true, revision: 'v1' },
      { id: 'slot/img', kind: 'image', model: 'gpt-image-2.6', enabled: true, revision: 'v2' },
      { id: 'slot/off', kind: 'chat', enabled: false }
    ],
    available_models: [{ id: 'sol' }, { id: 'astra' }, { id: 'gpt-image-2.6' }]
  };
  let confirm = false;
  function node(sel) {
    if (!nodes.has(sel)) {
      const listeners = {};
      nodes.set(sel, {
        id: sel.slice(1), value: '', dataset: {}, classList: { toggle() {}, add() {}, remove() {} },
        style: {}, getAttribute() {}, setAttribute() {}, focus() {}, querySelector() { return null; },
        addEventListener(k, fn) { listeners[k] = fn; },
        close() { this.open = false; listeners.close?.(); },
        showModal() {
          this.open = true;
          if (sel === '#confirm-dialog') {
            this.returnValue = confirm ? 'confirm' : 'cancel';
            this.close();
          }
        }
      });
    }
    return nodes.get(sel);
  }
  const ctx = vm.createContext({
    document: {
      querySelector: node, querySelectorAll: () => [], getElementById: id => node('#' + id),
      addEventListener(k, fn) { events[k] = fn; }
    },
    window: { addEventListener() {} }, location: { hash: '#accounts' },
    setInterval() {}, clearInterval() {}, setTimeout() {}, clearTimeout() {},
    URL, URLSearchParams, console,
    async fetch(url, opts = {}) {
      if (opts.body) posts.push([url, JSON.parse(opts.body)]);
      const body = url === '/api/state' ? server : url === '/api/slots' ? slots : { ok: true, verified: true };
      return { status: 200, ok: true, json: async () => structuredClone(body) };
    }
  });
  const run = code => vm.runInContext(code, ctx);
  run(source);
  await new Promise(resolve => setImmediate(resolve));
  await run('loadSlots(true, true)');
  const dispatch = (type, target) => events[type]({ target, preventDefault() {} });
  return {
    run, node, posts, server, dispatch, confirm: value => { confirm = value; },
    click: dataset => dispatch('click', { dataset, closest(sel) { return sel === 'button' ? null : this; } })
  };
}

test('channel edits pin original identity and preserve sparse per-key weights without showing secrets', async () => {
  const { run, node } = await fixture();
  run(`const ch = { id:'old', provider:'vertex', index:2, revision:'v1', name:'A', priority:0,
    keys:[{index:0, weight:3}, {index:1, weight:1}, {index:2, weight:0}] };
    state.model_governance = {channels:[ch]}; openChannelEditor(0);
    state.model_governance.channels = [{...ch, provider:'claude', revision:'v2'}];`);
  const html = node('#drawer-body').innerHTML;
  assert.match(html, /id="ch-provider" disabled/);
  assert.doesNotMatch(html, /id="ch-weight"/);
  assert.match(html, /data-delete-channel/);
  const edit = run(`channelChanges($('#channel-editor-form').original, {provider:'vertex', priority:9, weight:3},
    [], new Map([[0,3],[1,1],[2,0]]))`);
  assert.deepEqual({ ...edit.payload }, { provider: 'vertex', orig_provider: 'vertex', orig_name: 'A', index: 2, revision: 'v1', priority: 9 });
  const weight = run(`channelChanges(ch, {provider:'vertex', headers:{Authorization:'hidden'}},
    ['secret-key'], new Map([[1,3],[2,0]]))`);
  assert.deepEqual({ ...weight.payload.key_weights }, { 1: 3 });
  assert.deepEqual([...weight.payload.keep_key_indexes], [1, 2]);
  assert.doesNotMatch(weight.lines.join(' '), /hidden|secret-key/);
  assert.throws(() => run(`channelChanges(ch, {provider:'claude'}, [], new Map())`), /类型/);
});

test('quick promotion previews swap, cancels without writes, preserves order on confirmation', async () => {
  const { node, run, posts, confirm, dispatch } = await fixture();
  const select = { dataset: { slotQuickModel: 'slot/art' }, value: 'astra' };
  await dispatch('change', select);
  assert.equal(select.value, 'sol');
  assert.match(node('#confirm-title').textContent, /主备互换/);
  assert.match(node('#confirm-desc').textContent, /备用顺序：astra → sol/);
  assert.equal(posts.length, 0);
  confirm(true);
  select.value = 'astra';
  await dispatch('change', select);
  assert.equal(posts[0][1].revision, 'v1');
  assert.deepEqual(posts[0][1].fallbacks, ['sol']);
  select.value = 'other';
  await dispatch('change', select);
  assert.match(node('#confirm-title').textContent, /替换主模型/);
  assert.deepEqual(posts[1][1].fallbacks, ['astra']);
  assert.equal(run(`modelFit({id:'gpt-image-2.6'},'chat')`), false);
  assert.equal(run(`modelFit({id:'gpt-6.3-astra'},'image')`), false);
  assert.equal(run(`modelFit({id:'unknown', input_modalities:['text'], output_modalities:['text']},'vision')`), false);
  assert.match(run(`buildModelOptionsHtml('', [{id:'alias'}], {}, 'image')`), /能力未知/);
  await run(`saveSlotChanges(slotsData.slots[0], {...promoteModel(slotsData.slots[0], 'sol'), fallbacks:[]})`);
  assert.match(node('#confirm-desc').textContent, /移除最后一个备用模型/);
  assert.equal(posts[2][1].confirm_remove_fallbacks, true);
});

test('routing draft survives refresh, detects overlapping changes and only writes touched fields', async () => {
  const { node, run, posts, server, confirm, dispatch } = await fixture();
  run(`go('routing')`);
  const form = node('#routing-form');
  await dispatch('input', { form, name: 'routing-strategy', type: 'radio', checked: true, value: 'round-robin' });
  server.routing.request_retry = 5;
  await run('load(true)');
  assert.match(node('#view').innerHTML, /value="round-robin" checked/);
  assert.match(node('#view').innerHTML, /id="rt-retry"[^>]+value="5"/);
  server.routing.strategy = 'weighted-round-robin';
  await run('load(true)');
  assert.match(node('#view').innerHTML, /外部已修改/);
  confirm(true);
  await dispatch('submit', form);
  assert.equal(posts.length, 0);
  server.routing.strategy = 'fill-first';
  await run('load(true)');
  await dispatch('submit', form);
  assert.deepEqual(posts, [['/api/routing/save', { strategy: 'round-robin', expected: { strategy: 'fill-first' } }]]);
});

test('account form uses opening values, handles null weight and avoids false health claims', async () => {
  const { node, run, posts, confirm, dispatch } = await fixture();
  run(`state.accounts = [{ id:'acc', kind:'oauth', enabled:true, priority:0, weight:null, health:'unavailable' }]; render(); detail('acc')`);
  assert.match(node('#view').innerHTML, /<button[^>]+data-account="acc"/);
  assert.match(node('#view').innerHTML, /不可用/);
  assert.match(node('#view').innerHTML, /P0/);
  assert.match(run(`healthLabel({enabled:true,cooldowns:[{scope:'credential'}]})`), /整号冷却/);
  assert.match(run(`healthLabel({enabled:true,cooldowns:[{scope:'model',model_key:'abc'}]})`), /部分模型冷却/);
  assert.match(run(`cooldownBrief({cooldowns:[{scope:'credential',remaining_seconds:10}]})`), /整号.*最早可重试/);
  run(`state.accounts[0] = {...state.accounts[0], priority:5}`);
  node('#af-priority').value = '9';
  node('#af-weight').value = '1';
  confirm(true);
  await dispatch('submit', node('#account-fields-form'));
  assert.deepEqual(posts[0], ['/api/accounts/fields', { id: 'acc', priority: 9, expected: { priority: 0 } }]);
});

test('directory check cannot trigger a live call; batch skips disabled and image slots; API keys are unsupported', async () => {
  const { node, run, posts, confirm, click } = await fixture();
  await run(`probeSlots('slot/art')`);
  await run('probeSlots()');
  assert.match(node('#confirm-desc').textContent, /共 1 次.*消耗额度.*跳过 1 个生图/);
  assert.equal(posts.length, 0);
  await run(`checkSlotDirectory('slot/art')`);
  assert.deepEqual(posts[0], ['/api/slots/probe', { id: 'slot/art', mode: 'catalog_check' }]);
  confirm(true);
  await run('probeSlots()');
  assert.deepEqual(posts[1], ['/api/slots/probe', { id: 'slot/art', mode: 'live_chat', confirm: true, revision: 'v1' }]);
  run(`state.accounts = [{id:'key', kind:'api_key', enabled:true}, {id:'oauth', kind:'oauth', enabled:true}]; detail('key')`);
  assert.match(node('#drawer-body').innerHTML, /API Key 不支持/);
  assert.doesNotMatch(node('#drawer-body').innerHTML, /data-verify-account/);
  await click({ verifyAccount: 'key' });
  confirm(false);
  await click({ verifyAccount: 'oauth' });
  assert.equal(posts.length, 2);
  confirm(true);
  await click({ verifyAccount: 'oauth' });
  assert.deepEqual(posts[2], ['/api/accounts/verify', { id: 'oauth', confirm: true }]);
});
