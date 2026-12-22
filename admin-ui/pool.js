// The kernel owns selection. Only explicit configuration edits enter the write path.
const HGRouting = (() => {
  const strategies = {
    'fill-first': '集中单号', 'round-robin': '均衡轮询', 'weighted-round-robin': '按权重'
  };
  const reasons = {
    selected: '首选', eligible: '同档候选', lower_priority: '低档待命', websocket_preferred: '优先支持 WebSocket 的账号',
    pinned_elsewhere: '绑定其他账号', zero_weight: '权重为零', cooldown: '冷却中', excluded: '模拟屏蔽',
    disabled: '已停用', unavailable: '不可用', model_mismatch: '模型或前缀不匹配',
    protocol_mismatch: '协议不匹配', executor_unavailable: '服务未就绪'
  };
  const warnings = {
    session_not_evaluated: '不读取已有会话', plugin_not_evaluated: '不执行调度插件',
    custom_selector_not_evaluated: '自定义选择器未参与', fresh_rotation: '按新轮次估算',
    routing_changed: '试排时配置发生变化，请刷新', catalog_not_refreshed: '只使用已有模型目录'
  };
  const edits = new Map(), simulated = new Map();
  let model = '', pin = '', ws = false, strategy = '', original = '';
  let result = null, error = '', serial = 0, pending = false, saving = false;
  let records = [], historyError = '', historySerial = 0, ready = false;
  const active = () => view === 'accounts' && accTab === 'dispatch';
  const current = () => strategy || state.routing?.strategy || 'round-robin';
  const option = (value, text, match) => `<option value="${esc(value)}" ${value === match ? 'selected' : ''}>${esc(text)}</option>`;
  const options = (dict, match) => Object.entries(dict).map(([k, v]) => option(k, v, match)).join('');
  const account = id => state.accounts.find(a => a.id === id);
  const channel = row => normalizeChannels().find(ch => ch.id === row.channel);
  const label = row => {
    const a = account(row.id), ch = channel(row);
    return ch ? `${ch.name} · Key ${row.key_index + 1}` : a?.note || a?.label || a?.email || `${row.provider} · 未关联`;
  };
  const group = row => row.channel || row.id;
  const models = () => [...new Set([model, ...(slotsData?.slots || []).flatMap(s => [s.model, ...s.fallbacks || []]),
    ...(slotsData?.available_models || []).map(m => m.id)].filter(Boolean))];
  function select(value) {
    if (model === value) return;
    model = value;
    result = null; error = ''; pin = ''; simulated.clear();
    serial++;
  }
  function request() {
    const changes = new Map();
    for (const edit of edits.values()) {
      const id = edit.id;
      if ('priority' in edit) changes.set(id, { id, priority: edit.priority });
      for (const [key, weight] of Object.entries(edit.weights)) {
        changes.set(key, { ...changes.get(key), id: key, weight });
      }
    }
    for (const [id, simulate] of simulated) changes.set(id, { ...changes.get(id), id, simulate });
    return { model, strategy: current(), websocket: ws, pinned: pin, overrides: [...changes.values()] };
  }
  async function preview() {
    if (!active()) return;
    if (!model) select(models()[0] || '');
    const run = ++serial;
    error = ''; pending = true;
    if (active()) render();
    try {
      if (!model) throw Error(slotsError || '目录为空，请输入模型名');
      const response = await post('routing/preview', request());
      if (run === serial) result = response;
    } catch (e) {
      if (run === serial) { error = e.message; result = null; }
    } finally {
      if (run === serial) { pending = false; if (active()) render(); }
    }
  }
  function modify(row, field, value) {
    const a = account(row.id), ch = channel(row);
    if (!a || (row.channel && !ch)) throw Error('账号配置已变化，请刷新');
    const key = group(row);
    const edit = edits.get(key) || {
      id: row.id, ch, name: ch?.name || label(row), old: a, weights: {}, indexes: {}
    };
    if (field === 'priority') {
      if (value === (edit.ch?.priority ?? edit.old.priority ?? 0)) delete edit.priority;
      else edit.priority = value;
    } else {
      edit.indexes[row.id] = row.key_index;
      const old = edit.ch ? edit.ch.keys.find(k => k.index === row.key_index)?.weight : edit.old.weight;
      if (value === (old ?? 1)) delete edit.weights[row.id];
      else edit.weights[row.id] = value;
    }
    if ('priority' in edit || Object.keys(edit.weights).length) edits.set(key, edit);
    else edits.delete(key);
  }
  function setStrategy(value) {
    if (!strategy) original = state.routing.strategy;
    strategy = value === original ? '' : value;
  }
  function changes() {
    const items = [];
    if (strategy) items.push({
      name: '全局策略', lines: [`${strategies[original]} → ${strategies[strategy]} · 所有使用全局策略的号池`],
      conflict: original !== state.routing.strategy || 'strategy' in routingDraft,
      path: 'routing/save', data: { strategy, expected: { strategy: original } }
    });
    for (const [key, edit] of edits) {
      const { ch, id, old, name } = edit, a = account(id);
      const lines = [], data = ch ? channelIdentity(ch) : { id, expected: {} };
      let conflict = ch ? channel({channel: key})?.revision !== ch.revision : !a;
      if ('priority' in edit) {
        data.priority = edit.priority;
        lines.push(`优先级 ${ch?.priority ?? old.priority ?? 0} → ${edit.priority}${ch ? ` · 渠道全部 ${ch.key_count} 把 Key` : ''}`);
        if (!ch) {
          data.expected.priority = old.priority ?? 0;
          conflict ||= a?.priority !== old.priority;
        }
      }
      for (const [aid, weight] of Object.entries(edit.weights)) {
        if (ch) {
          const index = edit.indexes[aid];
          (data.key_weights ||= {})[index] = weight;
          lines.push(`Key ${index + 1} 权重 ${ch.keys.find(k => k.index === index)?.weight ?? 1} → ${weight}`);
        } else {
          data.weight = weight; data.expected.weight = old.weight ?? null;
          conflict ||= a?.weight !== old.weight;
          lines.push(`权重 ${old.weight ?? 1} → ${weight}`);
        }
      }
      items.push({ key, name, lines, conflict, path: ch ? 'channels/save' : 'accounts/fields', data });
    }
    return items;
  }
  function rowHtml(row, i) {
    const a = account(row.id), ch = channel(row), name = label(row);
    const editable = a && (row.channel ? ch?.revision : a.kind === 'oauth');
    const identity = `data-identity="${esc(row.id)}" data-row="${i}"`;
    const selectField = (field, html) => `<select data-field="${field}" ${identity} aria-label="${esc(name)} ${field === 'tier' ? '档位' : '模拟场景'}">${html}</select>`;
    const numeric = (field, text, min, max) => `<input type="number" data-field="${field}" ${identity} aria-label="${esc(name)} ${text}"
        min="${min}" max="${max}" required value="${row[field]}">`;
    const sim = simulated.get(row.id) || '';
    const reason = sim === 'cooldown' ? '模拟冷却' : reasons[row.reason] || '未匹配';
    const retry = cooldownItems(a).filter(c => !c.model_key || c.model_key === model).map(c => c.retry_at).filter(Boolean);
    const pct = row.eligible && current() !== 'fill-first' ? ` · ${+(row.share * 100).toFixed(1)}%` : '';
    const tiers = [[100, '主力'], [0, '默认'], [-50, '备用'], [-100, '兜底']];
    const status = row.selected && result.uncertain ? '模拟首选' : reason;
    return `<div class="dispatch-row">
      <div><strong>${esc(name)}</strong><small>${esc(provider(row.provider))}${ch ? ' · 同渠道共用优先级' : ''}${edits.has(group(row)) ? ' · 草稿' : ''}</small>${accountQuotaButton(row.id)}</div>
      <div class="dispatch-tier">${editable ? selectField('tier', tiers.map(([k,t]) => option(k,t,row.priority)).join('') +
        `<option value="custom" ${tiers.some(([k]) => k === row.priority) ? '' : 'selected'}>自定义</option>`) + numeric('priority', '优先级', -100000, 100000) : esc(row.priority)}</div>
      ${current() === 'weighted-round-robin' ? `<div class="dispatch-weight">${editable && row.weight > 0 ? numeric('weight', '权重', 1, 1000000) : esc(row.weight)}</div>` : ''}
      <div class="${row.selected ? 'dispatch-selected' : ''}">${esc(status + pct)}
        ${row.reason === 'cooldown' && !sim && retry.length ? `<small>最早重试 ${esc(date(Math.max(...retry)))}</small>` : ''}</div>
      <div>${row.id ? selectField('simulate', options({'':'实际状态',cooldown:'模拟冷却',excluded:'模拟屏蔽'}, sim)) : '只读'}</div>
    </div>`;
  }
  function html() {
    const rows = result?.candidates || [], eligible = rows.filter(r => r.eligible);
    const other = rows.filter(r => r.reason === 'model_mismatch' && !simulated.has(r.id) && !edits.has(group(r)));
    const winner = rows.find(r => r.selected);
    const headline = error || (pending ? '正在试排…' : winner
      ? `${result.uncertain ? '模拟首选' : '预计首选'} · ${label(winner)}` : result ? '没有可选账号' : '选择模型查看候选');
    const optionsById = rows.filter(r => r.id && !other.includes(r));
    const count = edits.size + Number(!!strategy);
    const changed = count || pin || ws || simulated.size;
    return `<section id="dispatch" aria-busy="${pending}">
      <div class="dispatch-controls">
        <label>实际模型<select data-field="model" aria-label="试排模型">${models().map(m => option(m,m,model)).join('')}</select></label>
        <label>传输<select data-field="transport">${options({http:'HTTP',ws:'WebSocket'},ws?'ws':'http')}</select></label>
        <label>模拟绑定<select data-field="pin">${option('','不绑定',pin)}${optionsById.map(r => option(r.id,label(r),pin)).join('')}</select></label>
        <button class="text-btn" data-pool-action="refresh">重新试排</button>
      </div>
      ${!models().length ? '<input data-field="model" aria-label="输入实际模型" placeholder="输入实际模型名">' : ''}
      <div class="dispatch-lead"><div role="status"><h2>${esc(headline)}</h2>
      <small>${eligible.length} 个同档候选 · 不发送模型请求${current() === 'fill-first' ? ' · 同档集中使用' : ' · 比例为长期目标'}</small>
      ${(result?.warnings || []).map(w => `<small>${esc(warnings[w] || '无法精确还原当前路由')}</small>`).join('')}</div>
      <div class="actions"><button class="text-btn" data-pool-action="reset" ${changed ? '' : 'disabled'}>清空模拟和草稿</button>
      <button class="primary" data-pool-action="review" ${pending || saving ? 'disabled' : ''}>查看变更影响${count ? ` · ${count}` : ''}</button></div></div>
      <div class="dispatch-controls"><label>全局同档策略<select data-field="strategy">${options(strategies,current())}</select></label>
      <span class="muted">预设</span>${[['daily','日常配置'],['fill-first','集中使用'],['round-robin','均衡使用'],['weighted-round-robin','权重分流']].map(([k,v]) =>
        `<button class="text-btn" data-pool-action="preset" data-mode="${k}">${v}</button>`).join('')}</div>
      <small>数字越大越优先。${strategy ? '当前为全局策略草稿。' : ''}调档影响该账号能接的全部模型；模拟场景不会保存。</small>
      <fieldset class="dispatch-list ${current() === 'weighted-round-robin' ? 'weighted' : ''}" ${pending || saving ? 'disabled' : ''}>
      <div class="dispatch-row dispatch-label"><span>账号 / 渠道</span><span>档位 · 优先级</span>${current()==='weighted-round-robin'?'<span>权重</span>':''}<span>本次判断</span><span>场景</span></div>
      ${rows.map((r,i) => other.includes(r) ? '' : rowHtml(r,i)).join('')}
      ${other.length ? `<details><summary>模型或前缀不匹配 · ${other.length}</summary>${other.map(r => `<p>${esc(label(r))}</p>`).join('')}</details>` : ''}
      </fieldset>${modelImpactHtml(model)}</section>`;
  }
  function review() {
    const list = changes();
    openDrawer(`<h2 id="drawer-title">变更影响</h2>
      <p class="muted dispatch-note">按对象单独确认，未选中的草稿保留。模拟冷却、屏蔽、绑定和传输不写入。</p>
      ${list.length ? list.map((item,i) => `<div class="change-item"><strong>${esc(item.name)}</strong>
        ${item.lines.map(l=>`<p>${esc(l)}</p>`).join('')}
        ${item.conflict ? '<p class="warning">配置已变更或有其他草稿，请还原并重新核对</p>' : ''}
        <button class="secondary" data-pool-action="save" data-index="${i}" ${item.conflict || error || pending ? 'disabled' : ''}>仅应用此项</button>
        <button class="text-btn" data-pool-action="discard" data-index="${i}">放弃此项</button></div>`).join('') : '<p>没有配置变化</p>'}
      <h3>当前模型 · ${esc(model)}</h3>${modelImpactHtml(model)}
      <p class="dispatch-note">上方统计只涵盖当前模型。调档影响同一账号或渠道能接的其他模型；全局策略还会影响其他号池。</p>`, true);
    $('#drawer-body').poolChanges = list;
  }
  const description = item => item.changes.map(c => `${c.field}：${c.before} → ${c.after}`).join('\n');
  async function history() {
    const run = ++historySerial;
    try {
      const response = await getApi('changes');
      if (run !== historySerial) return;
      records = response.items; historyError = ''; ready = true;
    } catch (e) {
      if (run !== historySerial) return;
      records = []; historyError = e.message;
    }
    if (view === 'system' && sysTab === 'changes') render();
  }
  function historyHtml() {
    return `<section class="dispatch-history"><p class="muted">最近 100 次配置变更 · 回退前重新核对版本</p>
      ${records.map(item => `<div class="change-item">
      <small>${esc(date(item.at))}</small><strong>${esc(item.action)} · ${esc(item.target)}</strong>
      <p>${esc(description(item))}</p>${item.reversible
        ? `<button class="secondary" data-pool-action="undo" data-uid="${esc(item.id)}" ${saving ? 'disabled':''}>回退此项</button>`
        : `<small>${esc(item.reason || '仅供查阅')}</small>`}</div>`).join('') || `<div class="empty">${esc(historyError || (ready?'暂无变更':'正在读取…'))}</div>`}
      </section>`;
  }
  async function act(button) {
    if (saving) return;
    const action = button.dataset.poolAction;
    if (action === 'history') { go('changes'); return; }
    if (action === 'review') return review();
    if (action === 'reset') {
      strategy = ''; pin = ''; ws = false; edits.clear(); simulated.clear();
    } else if (action === 'preset') {
      const preset = button.dataset.mode;
      setStrategy(preset === 'daily' ? state.routing.strategy : preset);
    } else if (action === 'undo') {
      const item = records.find(r => r.id === button.dataset.uid && r.reversible);
      if (!item || !await askConfirm({title:`回退 ${item.target}？`,desc:`将以下变更从右恢复至左：\n${description(item)}`,okText:'确认回退'})) return;
      saving = true; button.disabled = true;
      try {
        await post('changes/revert', {id:item.id});
        await load(true); await loadSlots(true,true); toast('已回退');
      } finally { saving = false; await history(); }
      return;
    } else if (action === 'save' || action === 'discard') {
      const item = $('#drawer-body').poolChanges?.[button.dataset.index];
      if (!item || saving) return;
      if (action === 'save') {
        if (item.conflict || !await askConfirm({title:`应用 ${item.name}？`,desc:item.lines.join('\n') +
          (item.key ? '\n对所有使用此账号或渠道的模型生效。' : ''),okText:'确认应用'})) return;
        saving = true; button.disabled = true;
        try { await post(item.path, item.data); }
        finally { saving = false; button.disabled = false; }
      }
      if (item.key) edits.delete(item.key); else strategy = '';
      $('#drawer').close();
      if (action === 'save') {
        await load(true);
        toast('已应用，可在变更历史核对');
        return;
      }
    }
    await preview();
  }
  document.addEventListener('change', e => {
    const t = e.target;
    if (!t.closest?.('#dispatch') || !t.dataset.field || saving) return;
    const row = result?.candidates[t.dataset.row], field = t.dataset.field, value = t.value;
    try {
      if (field === 'model') select(value.trim());
      else if (field === 'transport') ws = value === 'ws';
      else if (field === 'pin') pin = value;
      else if (field === 'strategy') setStrategy(value);
      else if (field === 'simulate') {
        if (value) simulated.set(row.id, value); else simulated.delete(row.id);
      } else if (field === 'tier' && value === 'custom') {
        t.nextElementSibling.select(); return;
      } else {
        if (!t.reportValidity()) { render(); return; }
        modify(row,field === 'tier' ? 'priority' : field,Number(value));
      }
      preview();
    } catch (err) { toast(err.message); render(); }
  });
  return {html, historyHtml, select, preview, history, act};
})();
