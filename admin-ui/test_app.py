"""Comprehensive front-end unit & security tests evaluated in Node with a stub DOM."""
import json
import pathlib
import shutil
import subprocess
import unittest
from html.parser import HTMLParser


class _HtmlAttributeAuditor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inline_events = []
        self.inline_styles = []
        self.tags = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        self.tags.append(t)
        for k, _ in attrs:
            kl = k.lower()
            if kl.startswith('on'):
                self.inline_events.append((t, k))
            elif kl == 'style':
                self.inline_styles.append((t, k))


def _audit_html(fragment: str) -> _HtmlAttributeAuditor:
    auditor = _HtmlAttributeAuditor()
    auditor.feed(fragment)
    return auditor

ROOT = pathlib.Path(__file__).resolve().parent
APP = ROOT / 'app.js'
INDEX_HTML = ROOT / 'index.html'
STYLE_CSS = ROOT / 'style.css'

HARNESS = r"""
const vm = require('vm'), fs = require('fs');

function makeElement(id = '') {
  const attrs = new Map();
  const classes = new Set();
  const listeners = {};
  const el = {
    id,
    innerHTML: '',
    textContent: '',
    value: '',
    checked: false,
    disabled: false,
    hidden: false,
    open: false,
    returnValue: '',
    dataset: {},
    style: {},
    offsetWidth: 120,
    offsetHeight: 36,
    classList: {
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : Boolean(force);
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
      contains: c => classes.has(c)
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => attrs.has(k) ? attrs.get(k) : null,
    hasAttribute: k => attrs.has(k),
    removeAttribute: k => attrs.delete(k),
    matches: () => false,
    closest: () => null,
    focus: () => {},
    click: () => {},
    remove: () => {},
    scrollIntoView: () => {},
    setCustomValidity: () => {},
    setSelectionRange: () => {},
    querySelectorAll: () => [],
    querySelector: () => null,
    getBoundingClientRect: () => ({ left: 10, top: 10, right: 130, bottom: 46, width: 120, height: 36 }),
    addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
    dispatch: (ev, payload = {}) => {
      const fns = (listeners[ev] || []).slice();
      listeners[ev] = [];
      fns.forEach(fn => fn(payload));
    },
    showModal() {
      this.open = true;
      if (this.id === 'confirm-dialog' && ctx.__confirmAuto !== undefined) {
        this.returnValue = ctx.__confirmAuto ? 'confirm' : 'cancel';
        this.open = false;
        this.dispatch('close');
      }
    },
    close() {
      this.open = false;
      this.dispatch('close');
    }
  };
  return el;
}

const elements = new Map();
function getEl(sel) {
  if (!elements.has(sel)) {
    const id = sel.startsWith('#') ? sel.slice(1) : '';
    elements.set(sel, makeElement(id));
  }
  return elements.get(sel);
}

const apiCalls = [];
let mockResponses = {};

const ctx = {
  console,
  URL,
  URLSearchParams,
  Blob: class { constructor(parts) { this.parts = parts; } },
  Int32Array,
  Math,
  Date,
  Intl,
  JSON,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Map,
  Set,
  RegExp,
  Error,
  Promise,
  document: {
    hidden: false,
    activeElement: null,
    body: { appendChild() {} },
    createElement: () => makeElement(),
    getElementById: id => getEl('#' + id),
    querySelector: sel => getEl(sel),
    querySelectorAll: () => [],
    addEventListener: () => {}
  },
  window: { addEventListener: () => {} },
  location: { hash: '', replace: () => {} },
  localStorage: { getItem: () => null, setItem: () => {} },
  navigator: { clipboard: { writeText: async () => {} } },
  fetch: async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : null;
    apiCalls.push({ url, method: opts.method || 'GET', body, headers: opts.headers || {} });
    const handler = mockResponses[url];
    const data = typeof handler === 'function' ? handler(body) : (handler || { status: 'ok' });
    return { status: 200, ok: true, json: async () => data };
  },
  setInterval: () => 0,
  clearInterval: () => {},
  setTimeout: () => 0,
  clearTimeout: () => {},
  requestAnimationFrame: cb => cb(),
  innerWidth: 1280
};
ctx.globalThis = ctx;

vm.createContext(ctx);
const src = fs.readFileSync(process.argv[1], 'utf8');
vm.runInContext(src + `;
globalThis.__t = {
  pct, money, relative, windowStats, formatBytes,
  parseChannelModels, formatChannelModels, parseHeadersText, isAllowedChannelUrl,
  computeLineDiff, renderDiffHtml, parseErrorLogDetail,
  render, go, detail, add, importForm, openChannelEditor, openPricesDrawer, renderPricesDrawer, requestDetail,
  queryResetGrants, useResetGrant,
  setAll: s => {
    if ('state' in s) state = s.state;
    if ('insightsData' in s) insightsData = s.insightsData;
    if ('unifiedData' in s) unifiedData = s.unifiedData;
    if ('streamData' in s) streamData = s.streamData;
    if ('requestData' in s) requestData = s.requestData;
    if ('healthData' in s) healthData = s.healthData;
    if ('pricesData' in s) pricesData = s.pricesData;
    if ('mainLogsData' in s) mainLogsData = s.mainLogsData;
    if ('errorFilesData' in s) errorFilesData = s.errorFilesData;
    if ('errorDetailData' in s) errorDetailData = s.errorDetailData;
    if ('yamlState' in s) yamlState = s.yamlState;
    if ('requestsSubTab' in s) sysTab = s.requestsSubTab === 'logs' ? 'logs' : 'requests';
    if ('sysTab' in s) sysTab = s.sysTab;
    if ('accTab' in s) accTab = s.accTab;
    if ('cDrill' in s) cDrill = s.cDrill;
    if ('logsKind' in s) logsKind = s.logsKind;
    if ('selectedErrorFile' in s) selectedErrorFile = s.selectedErrorFile;
    govAliasesDraft = null;
    govExcludedDraft = null;
  },
  getViewHtml: () => document.querySelector('#view').innerHTML,
  getDrawerHtml: () => document.querySelector('#drawer-body').innerHTML
};`, ctx);

(async () => {
  await new Promise(r => setImmediate(r));
  const t = ctx.__t, now = Date.now(), h = 3600000;
  const q = (account, window, remaining, extra = {}) => ({
    account_id: account, provider: 'codex', label: 'acc', window, remaining,
    valid: true, stale: false, observed_at: now - 60000, reset_at: now + 50 * h,
    forecast: { status: 'estimate', exhausts_before_reset: true, hours_left: 4.2, reason: '样本充足', sample_count: 8, span_hours: 2 },
    history: [{ at: now - 3600000, remaining: 60 }, { at: now, remaining }],
    ...extra
  });

  // 1. Original window stats & formatting checks
  t.setAll({
    state: {
      quotas: [
        q('a', 'weekly', 13, { reset_at: now + 20 * h }),
        q('b', 'weekly', 50),
        q('b', 'weekly', 30, { stale: true }),
        q('c', 'five_hour', 90, { scope: 'x' }),
        q('c', 'five_hour', 40, { scope: 'y' })
      ]
    }
  });
  const stats = w => t.windowStats(w.map(id => ({ id }))).map(s => ({
    window: s.window, avg: s.avg, min: s.min, reset: s.reset === now + 20 * h ? 'early' : 'other'
  }));
  const pooled = stats(['a', 'b']);
  const scoped = stats(['c']);

  // 2. Channel model & URL parsers
  const parsedModels = t.parseChannelModels(`
    # Trae bridge models
    deepseek-v4.1-flash -> trae-deepseek-v4.1-flash
    gemini-2.5-pro => vertex-gemini-2.5-pro
    gpt-5.4
    gpt-5.4
  `);
  const formattedModels = t.formatChannelModels(parsedModels);
  const headersParsed = t.parseHeadersText("X-Bridge-Token: abc:123\nUser-Agent: HGE/1.0");
  const urlChecks = {
    localLoopback: t.isAllowedChannelUrl('http://127.0.0.1:18095/v1'),
    localhostBridge: t.isAllowedChannelUrl('http://localhost:18318'),
    publicHttps: t.isAllowedChannelUrl('https://api.openai.com/v1'),
    metadataBlocked: t.isAllowedChannelUrl('http://169.254.169.254/latest/meta-data/'),
    plainHttpRemoteBlocked: t.isAllowedChannelUrl('http://api.openai.com/v1'),
    javascriptBlocked: t.isAllowedChannelUrl('javascript:alert(1)'),
    credentialUrlBlocked: t.isAllowedChannelUrl('https://user:pass@api.example.com/v1')
  };

  // 3. YAML line diff & XSS safety inside diff
  const diffSame = t.computeLineDiff('a: 1\nb: 2', 'a: 1\nb: 2');
  const diffChanged = t.computeLineDiff(
    'server:\n  port: 8317\nrouting:\n  strategy: round-robin\n',
    'server:\n  port: 8317\nrouting:\n  strategy: fill-first\n   note: "<script>alert(1)</script>"\n'
  );
  const diffHtml = t.renderDiffHtml(diffChanged);

  // 4. Full view rendering, XSS escaping & Reset Grant interaction
  const xss = '<img src=x onerror=alert(1)>';
  const richState = {
    csrf: 'csrf-tok-1',
    observed_at: now,
    writes_enabled: true,
    errors: [],
    settings: {
      endpoint: 'https://gateway.example.org/v1',
      old_endpoint: 'https://cpa.example.org/v1',
      quota_auto: { interval_seconds: 600, running: false, last_finished_at: now - 30000, ok: 4, failed: 0 }
    },
    accounts: [
      {
        id: 'acc_codex_1',
        name: 'codex-main.json',
        email: 'owner@example.com',
        note: '主力号 ' + xss,
        label: '主力号 (owner@example.com) ' + xss,
        provider: 'codex',
        kind: 'oauth',
        enabled: true,
        prefix: '',
        priority: 10,
        weight: 2,
        proxy_url: 'http://127.0.0.1:7890',
        excluded_models: ['o1-preview'],
        cooldowns: [{ model_key: 'gpt-5.4', reason: '429 ' + xss, retry_at: now + 600000, http_status: 429 }],
        cooldown_count: 1,
        quota_blocked: false,
        credits: { balance: 45452.9, has_credits: true, unlimited: false, overage_limit_reached: false, observed_at: now - 5000 },
        health: 'limited',
        expires_at: now + 86400000,
        last_refresh: now - 60000,
        refresh_supported: true,
        reset_grant_supported: true
      },
      {
        id: 'acc_codex_overload',
        name: 'codex-plus.json',
        email: 'plus@example.com',
        note: '个人',
        label: '个人 (plus@example.com)',
        provider: 'codex',
        kind: 'oauth',
        enabled: true,
        cooldowns: [{ scope: 'model', model_key: 'gpt-6.2-sol', reason: 'transient_error', retry_at: now + 240000, remaining_seconds: 240, http_status: 502 }],
        cooldown_count: 1,
        quota_blocked: false,
        credits: { balance: 45452.9, has_credits: true, unlimited: false, overage_limit_reached: false, observed_at: now - 5000 },
        health: 'limited',
        refresh_supported: true,
        reset_grant_supported: true
      },
      {
        id: 'acc_claude_1',
        name: 'claude-pro.json',
        email: 'claude@example.com',
        note: 'Claude Pro',
        label: 'Claude Pro (claude@example.com)',
        provider: 'claude',
        kind: 'oauth',
        enabled: true,
        health: 'ready',
        refresh_supported: true,
        reset_grant_supported: true
      },
      {
        id: 'acc_grok_1',
        name: 'xai-grok.json',
        email: 'grok@example.com',
        note: 'Grok主力',
        label: 'Grok主力 (grok@example.com)',
        provider: 'xai',
        kind: 'oauth',
        enabled: true,
        health: 'ready',
        refresh_supported: true,
        reset_grant_supported: false
      },
      {
        id: 'acc_trae_1',
        name: 'trae-ent',
        email: '',
        note: '',
        label: 'trae-ent · API Key',
        provider: 'openai-compatibility',
        kind: 'api_key',
        enabled: true,
        health: 'ready',
        refresh_supported: false,
        reset_grant_supported: false
      },
      {
        id: 'acc_ai_1',
        name: 'aistudio.json',
        email: 'ai@example.com',
        note: 'AI Studio',
        label: 'AI Studio (ai@example.com)',
        provider: 'aistudio2api',
        kind: 'oauth',
        enabled: true,
        health: 'ready',
        refresh_supported: true,
        reset_grant_supported: false
      }
    ],
    quotas: [
      q('acc_codex_1', 'five_hour', 12),
      q('acc_claude_1', 'weekly', 78, { provider: 'claude' }),
      q('acc_grok_1', 'weekly', 78, { provider: 'xai' }),
      q('acc_ai_1', 'custom_' + xss, 90, { provider: 'aistudio2api' })
    ],
    quota_report: {
      schema_version: 'hg.quota.v1',
      entries: [
        {
          entry_id: 'acc_grok_1',
          source: { provider: 'xai', canonical_provider: 'grok_subscription' },
          plan: { tier: 'SuperGrokPro', name: 'SuperGrokPro', verified: true },
          status: { state: 'available', reason: null },
          data_quality: 'measured',
          billing_period: { start_at_ms: now - 5 * 86400000, end_at_ms: now + 25 * 86400000, is_quota_reset: false },
          next_recovery: { status: 'available', estimated_recovery_at_ms: null, confidence: 'measured' },
          windows: [{
            window: 'weekly', scope: 'shared_pool', data_quality: 'measured',
            usage: { remaining_percent: 78, unit: 'percent', unlimited: false, unlimited_confirmed: false },
            reset: { next_reset_at_ms: now + 2 * 86400000, confidence: 'measured', basis: 'upstream_window_reset', note: null },
            sampled_at_ms: now - 60000, source: { method: 'api_query' },
            breakdown: [{ product: 'GrokBuild', used_percent: 19 }, { product: 'GrokChat', used_percent: 3 }]
          }]
        },
        {
          entry_id: 'acc_trae_1',
          source: { provider: 'trae', canonical_provider: 'trae_enterprise' },
          plan: { tier: null, name: 'TRAE 企业版（国内）', verified: false, note: '上游不返回额度 ' + xss },
          status: { state: 'unknown', reason: '上游不返回额度 ' + xss },
          data_quality: 'unknown',
          billing_period: { start_at_ms: null, end_at_ms: null, is_quota_reset: false },
          next_recovery: { status: 'unknown', estimated_recovery_at_ms: null, confidence: 'unknown' },
          windows: []
        }
      ]
    },
    unified_quotas: {
      schema_version: 'hg.quota.unified.v2',
      sources: {
        hg: { source: 'hg', label: 'HG 网关', state: 'fresh', ok: true, items_count: 3, collected_at_ms: now },
        cockpit: { source: 'cockpit', label: 'Cockpit Tools', state: 'fresh', ok: true, items_count: 4, collected_at_ms: now - 60000 },
        magpie: { source: 'magpie', label: 'Magpie', state: 'fresh', ok: true, items_count: 4, collected_at_ms: now - 60000 },
        t3_pool: { source: 't3_pool', label: 'T3 调度池', state: 'fresh', ok: true, items_count: 1, collected_at_ms: now - 30000 }
      },
      cards: [
        {
          card_id: 'codex', provider: 'codex', provider_label: 'Codex (GPT)', is_credit_pool: false,
          entity_ids: ['codex:fp:111111111111:team'], entity_count: 1, issue_count: 0, is_low: false,
          is_merged: true, t3_linked: false, plan: 'team', sources: ['hg', 'magpie'], source_labels: ['HG 网关', 'Magpie'],
          windows: [{ window: 'five_hour', window_label: '5 小时', avg: 100, min: 100, max: 100, count: 1, unit: '%', display: '', earliest_reset_ms: now + 3600000, latest_obs_ms: now }],
          balances: [{ label: '额外额度', display: '45,453 credits', tail: 'team', observed_at_ms: now }],
          pool_highlights: []
        },
        {
          card_id: 'grok', provider: 'grok', provider_label: 'Grok', is_credit_pool: false,
          entity_ids: ['grok:fp:222222222222'], entity_count: 1, issue_count: 0, is_low: false,
          is_merged: true, t3_linked: true, plan: 'SuperGrokPro', sources: ['hg', 'magpie'], source_labels: ['HG 网关', 'Magpie'],
          windows: [{ window: 'weekly', window_label: '每周', avg: 78, min: 78, max: 78, count: 1, unit: '%', display: '', earliest_reset_ms: now + 2 * 86400000, latest_obs_ms: now }],
          balances: [], pool_highlights: []
        }
      ],
      entities: [
        {
          entity_id: 'codex:fp:111111111111:team', provider: 'codex', provider_label: 'Codex (GPT)',
          display_name: 'Codex 主力 ' + xss, display_alias: 'Codex 主力 ' + xss, account_label: 'yi…@example.org',
          account_fp: '111111111111', seat_key: 'team', plan: 'team', hg_account_id: 'acc_codex_1',
          sources: ['hg', 'magpie'], source_labels: ['HG 网关', 'Magpie'],
          native_keys: [{ source: 'hg', source_label: 'HG 网关', source_native_key: 'codex:hg:acc_codex_1', label: 'yi…@example.org', match_kind: 'auto_fp' }],
          is_merged: true, has_issue: false, is_low: false, lowest_pct: 100,
          windows: [{ window: 'five_hour', window_label: '5 小时', status: 'ok', remaining: 100, unit: '%', display: '', resets_at_ms: now + 3600000, observed_at_ms: now, primary_source: 'hg', primary_source_label: 'HG 网关', reconciliation: 'consistent', reconciliation_note: '多源一致', observations: [] }],
          balances: [{ window: 'credits', window_label: '额外额度', status: 'ok', remaining: 45453, unit: 'credits', display: '45,453 credits', primary_source: 'hg', observed_at_ms: now, observations: [] }],
          channel_status: '', t3: null
        }
      ],
      cross_source_checks: [{ provider: 'grok', provider_label: 'Grok', window: 'weekly', window_label: '每周', remaining: 78, unit: '%', reconciliation: 'consistent', note: '' }],
      dispatch_pool: { state: 'fresh', ok: true, profile: 'default', providers: [] }
    },
    routing: {
      strategy: 'fill-first',
      session_affinity: true,
      session_affinity_subagents: true,
      codex_stream_bootstrap_buffering: true,
      force_model_prefix: false,
      request_retry: 3,
      error_logs_max_files: 50
    },
    model_governance: {
      aliases: { antigravity: [{ name: 'gemini-3.8-flash-high', alias: 'gemini-3.7-flash-high' }] },
      excluded_models: { codex: ['legacy-davinci'] },
      channels: [{
        provider: 'openai-compatibility',
        index: 0,
        name: 'trae-cn ' + xss,
        base_url: 'http://127.0.0.1:18095/v1',
        prefix: 'trae-',
        priority: 5,
        weight: 1,
        headers: { 'X-Source': 'local' },
        models: [{ name: 'deepseek-v4.1-flash', alias: 'trae-deepseek-v4.1-flash' }],
        keys: [{ index: 0, masked_key: 'sk-***1234' }]
      }]
    },
    client_keys: [{ id: 'app_1', masked_key: 'hg-***abcd', alias: 'Cursor ' + xss }],
    estimator: {
      available: true,
      reference_model: 'gpt-6-astra',
      accounts: {
        acc_codex_1: {
          windows: { five_hour: { full_usd: 42.5, full_credits: 250, full_tokens: 3200000 } },
          wasted_avg_pct: 18.4,
          closed_cycles: 6
        }
      },
      image_isolation: { enabled: true, main_requests: 120, main_cost_usd: 35.2, image_requests: 14, image_cost_usd: 5.6 },
      monthly: { month: '2026-11', requests: 134, total_tokens: 8500000, cost_usd: 40.8 },
      waste: { closed_cycles: 6, avg_wasted_pct: 18.4 }
    }
  };

  const richInsights = {
    days: 30,
    generated_at: now,
    truncated: false,
    row_limit: 100000,
    price_updated_at: now - 3600000,
    unpriced_models: ['gpt-image-2.6-flare'],
    summary: {
      requests: 200, failed: 3, input: 100000, output: 50000, reasoning: 10000,
      cache_read: 40000, cache_write: 5000, ttft_p50: 420, ttft_p95: 1200, ttft_samples: 200,
      latency_p50: 2100, latency_p95: 6500, latency_samples: 200,
      estimated_usd: 18.75, priced_requests: 195, unpriced_models: ['gpt-image-2.6-flare']
    },
    models: [{ id: 'gpt-5.4', label: 'gpt-5.4', requests: 200, failed: 3, tokens: 150000, ttft_p95: 1200, priced_requests: 195, estimated_usd: 18.75 }],
    apps: [{ id: 'app_1', label: 'Cursor', requests: 200, failed: 3, tokens: 150000, ttft_p95: 1200, priced_requests: 195, estimated_usd: 18.75 }],
    accounts: [],
    hours: [{ id: String(now - 3600000), requests: 12, failed: 1, tokens: 9000, priced_requests: 12, estimated_usd: 1.2 }]
  };

  const richRequests = {
    total: 1,
    page: 0,
    truncated: false,
    events: [{
      at: now - 5000,
      app: 'Cursor',
      model: 'gpt-5.4',
      requested_model: 'gpt-5.4',
      resolved_model: 'gpt-5.4',
      account: 'owner@example.com',
      ttft_ms: 500,
      latency_ms: 1200,
      input: 1000,
      output: 200,
      reasoning: 0,
      cache_read: 500,
      failed: true,
      status_code: 429,
      error: '限流',
      fail_summary: '[model_cooldown] exhausted capacity ' + xss,
      estimated_usd: 0.02
    }]
  };

  const richHealth = {
    database_readable: true,
    last_event_at: now - 10000,
    services: { collector: true, gateway: true },
    db_bytes: 52428800,
    wal_bytes: 2097152,
    slim_status: {
      status: 'ok',
      completed_at: now - 60000,
      before_bytes: 157286400,
      after_bytes: 52428800,
      before_db_bytes: 155189248,
      before_wal_bytes: 2097152,
      after_db_bytes: 52428800,
      after_wal_bytes: 0,
      reclaimed_bytes: 104857600,
      quick_check: 'ok'
    },
    backup: { status: 'ok', completed_at: now - 120000, files: 12 },
    core_update: { state: 'up_to_date', current_tag: 'v8.1.2', latest_upstream_tag: 'v8.1.2', checked_at: now - 60000, message: '已是最新上游内核 v8.1.2' }
  };

  const richUnified = {
    window: '7d',
    scope: 'all',
    provider: '',
    bucket_mode: 'day',
    generated_at: now,
    query_ms: 12.4,
    summary: {
      requests: 350, failed: 3, input: 1200000, output: 300000, reasoning: 15000,
      cache_read: 4500000, cache_write: 100000, tokens: 1515000, total_with_cache: 6115000,
      estimated_usd: 42.8, priced_requests: 340, unpriced_requests: 10,
      ttft_avg_ms: 1450, tok_per_sec: 148.2, cache_hit_rate: 78.9,
      deduped_requests: 12, deduped_tokens: 55000,
      cache_savings_usd: 18.5, provider_count: 2, account_count: 3
    },
    comparison: { prev_tokens: 1200000, prev_requests: 300, tokens_delta_pct: 26.3, requests_delta_pct: 16.7 },
    heatmap: {
      days: [{ date: '2026-11-24', weekday: 1, tokens: 1515000, requests: 350, level: 4 }],
      streak_days: 7, active_days: 14, total_days: 91, daily_avg_tokens: 800000,
      peak_day: { date: '2026-11-24', tokens: 1515000, requests: 350 }
    },
    hourly_rhythm: Array.from({ length: 24 }, (_, h) => ({ hour: h, tokens: h === 20 ? 500000 : 20000, requests: 10 })),
    flows: [{ provider_id: 'chatgpt', provider_label: 'ChatGPT', agent_id: 'agent:Codex', agent_label: 'Codex', tokens: 900000, requests: 150, cost_usd: 22.0, share: 59.4 }],
    series: [{ bucket: '2026-11-24', gateway_tokens: 500000, local_tokens: 1015000, top_providers: [{ label: 'ChatGPT', tokens: 900000 }], tokens: 1515000, requests: 350, failed: 3, estimated_usd: 42.8 }],
    devices: [{ id: 'mbp', label: 'MacBook Pro ' + xss, platform: 'macos', requests: 200, failed: 0, input: 800000, output: 200000, cache_read: 3000000, tokens: 1000000, share: 66.0, priced_requests: 200, estimated_usd: 28.0, ttft_avg_ms: 1200, tok_per_sec: 160 }],
    agents: [
      { id: 'biz:应用甲', label: '应用甲', sub: '自有业务 · ChatGPT', source: 'biz_app', is_external: false, requests: 120, failed: 0, input: 400000, output: 100000, cache_read: 0, tokens: 500000, share: 33.0, priced_requests: 120, estimated_usd: 12.0, sub_tasks: [{ label: '曲绘文案与构图', requests: 80, tokens: 350000, input: 280000, output: 70000, cache_read: 0, share: 70.0, estimated_usd: 8.5 }] },
      { id: 'biz:外部分享 · 肥', label: '外部分享 · 肥', sub: '同学共享 · ChatGPT', source: 'external_share', is_external: true, requests: 30, failed: 0, input: 100000, output: 15000, cache_read: 0, tokens: 115000, share: 7.6, priced_requests: 30, estimated_usd: 2.0 },
      { id: 'agent:Antigravity CLI', label: 'Antigravity CLI', sub: 'Antigravity', requests: 200, failed: 0, input: 800000, output: 200000, cache_read: 3000000, tokens: 1000000, share: 66.0, priced_requests: 200, estimated_usd: 28.0, ttft_avg_ms: 1200, tok_per_sec: 160 }
    ],
    providers: [{ id: 'chatgpt', label: 'ChatGPT', channel_label: '直连 + 反代', account_count: 2, requests: 150, failed: 1, input: 700000, output: 200000, cache_read: 2000000, tokens: 900000, share: 59.4, priced_requests: 150, estimated_usd: 22.0, ttft_avg_ms: 1100, tok_per_sec: 140 }],
    models: [{ id: 'gemini-4-neon', label: 'gemini-4-neon', sub: 'Antigravity', requests: 200, failed: 0, input: 800000, output: 200000, cache_read: 3000000, tokens: 1000000, share: 66.0, priced_requests: 200, estimated_usd: 28.0 }],
    accounts: [{ id: 'chatgpt:owner@example.com', label: 'owner@example.com', sub: 'ChatGPT · 直连 + 反代', requests: 150, failed: 1, input: 700000, output: 200000, cache_read: 2000000, tokens: 900000, share: 59.4, priced_requests: 150, estimated_usd: 22.0 }],
    sessions: [{ device_id: 'mbp', device: 'MacBook Pro', agent: 'Antigravity CLI', provider_label: 'Antigravity', session_id: 'sess-1', model: 'gemini-4-neon', requests: 20, tokens: 120000, cache_read: 500000, share: 7.9, estimated_usd: 2.5, last_at: now - 30000 }],
    registered_devices: [{ device_id: 'mbp', display_name: 'MacBook Pro ' + xss, platform: 'macos', magpie_version: '0.1.4709', total_events: 1234, last_sync_at_ms: now - 60000 }]
  };

  mockResponses['/api/state'] = richState;
  mockResponses['/api/health'] = richHealth;
  mockResponses['/api/insights?days=30'] = richInsights;
  mockResponses['/api/unified-usage?window=7d&scope=all'] = richUnified;
  const richStream = {
    page: 0, page_size: 50, total: 2, has_more: false, query_ms: 8.2,
    pulse: { sample_size: 2, failed: 1, slow: 1, low_cache: 0, low_speed: 0, success_rate: 50.0, p95_duration_ms: 42000, median_tok_per_sec: 148, avg_cache_hit_rate: 98.5 },
    devices: [{ id: 'hg-gateway', label: 'HG 网关 (实时)' }, { id: 'mbp', label: 'MacBook Pro' }],
    events: [
      { ts_ms: now - 5000, channel: 'local', device_id: 'mbp', device: 'MacBook Pro', agent: 'Antigravity CLI', purpose: '', provider_id: 'antigravity', provider: 'Antigravity', account: 'Antigravity · 本机直连', model: 'gemini-4-neon', input_total: 466000, uncached_input: 2200, cache_read: 463800, cache_write: 0, output: 346, reasoning: 0, cache_hit_rate: 99.53, cost_usd: 0.081, ttft_ms: 5700, duration_ms: 8600, tok_per_sec: 117, failed: false, status_code: null, fail_summary: '' },
      { ts_ms: now - 15000, channel: 'gateway', device_id: 'hg-gateway', device: 'HG 网关', agent: '应用甲', purpose: '曲绘文案与构图', provider_id: 'claude', provider: 'Claude', account: 'owner@example.com', model: 'claude-opus-5-5', input_total: 12000, uncached_input: 12000, cache_read: 0, cache_write: 0, output: 0, reasoning: 0, cache_hit_rate: 0, cost_usd: 0.02, ttft_ms: null, duration_ms: 42000, tok_per_sec: null, failed: true, status_code: 429, fail_summary: 'rate limit ' + xss }
    ]
  };
  mockResponses['/api/unified-stream?page=0&size=50&filter=all'] = richStream;
  mockResponses['/api/requests?days=30&page=0&limit=50'] = richRequests;
  mockResponses['/api/logs?kind=main&limit=200'] = { lines: ['2026-11-11 INFO ready', '2026-11-11 ERROR upstream 502 ' + xss] };
  mockResponses['/api/logs?kind=errors'] = { files: [{ name: 'error-1.log', size: 2048, modified: now }] };
  mockResponses['/api/logs?kind=error_detail&name=error-1.log'] = {
    name: 'error-1.log',
    method: 'POST',
    url: 'https://api.anthropic.com/v1/messages',
    status_code: 429,
    upstream_response: { error: { type: 'rate_limit_error', message: 'Quota exceeded ' + xss } },
    content: 'POST https://api.anthropic.com/v1/messages\nStatus: 429'
  };

  t.setAll({
    state: richState,
    insightsData: richInsights,
    unifiedData: richUnified,
    streamData: richStream,
    requestData: richRequests,
    healthData: richHealth,
    pricesData: { prices: [{ model: 'gpt-5.4', prompt_per_1m: 2.5, completion_per_1m: 10, source: 'manual' }] },
    mainLogsData: { lines: ['2026-11-11 INFO ready', '2026-11-11 ERROR upstream 502 ' + xss] },
    errorFilesData: { files: [{ name: 'error-1.log', size: 2048, modified: now }] },
    errorDetailData: {
      name: 'error-1.log',
      method: 'POST',
      url: 'https://api.anthropic.com/v1/messages',
      status_code: 429,
      upstream_response: { error: { type: 'rate_limit_error', message: 'Quota exceeded ' + xss } },
      content: 'POST https://api.anthropic.com/v1/messages\nStatus: 429'
    },
    yamlState: { loaded: true, loading: false, yaml: 'server:\n  port: 8317\n', original: 'server:\n  port: 8317\n', etag: '"v1"' }
  });

  const renderedViews = {};
  for (const v of ['overview', 'stream', 'usage-consumers', 'usage-providers', 'accounts', 'routing', 'requests', 'settings']) {
    t.go(v);
    renderedViews[v] = t.getViewHtml();
  }
  // Test 3-level consumer drill-down: Level 1 -> Level 2 (biz) -> Level 3 (应用甲)
  t.go('usage-consumers');
  t.setAll({ cDrill: { catId: 'biz', appId: '' } });
  t.render();
  renderedViews.consumersL2 = t.getViewHtml();
  t.setAll({ cDrill: { catId: 'biz', appId: 'biz:应用甲' } });
  t.render();
  renderedViews.consumersL3 = t.getViewHtml();
  t.setAll({ cDrill: { catId: '', appId: '' } });

  t.setAll({ sysTab: 'logs', logsKind: 'main' });
  t.go('system');
  renderedViews.logsMain = t.getViewHtml();

  t.setAll({ sysTab: 'logs', logsKind: 'errors', selectedErrorFile: 'error-1.log' });
  t.render();
  renderedViews.logsErrors = t.getViewHtml();

  // Drawers
  mockResponses['/api/prices'] = {
    prices: [{
      model: 'gpt-5.4',
      prompt_per_1m: 2.5,
      completion_per_1m: 10,
      source: 'manual',
      context_tiers: [{ threshold_tokens: 272000, prompt_per_1m: 5, completion_per_1m: 20 }]
    }]
  };
  t.detail('acc_codex_1');
  renderedViews.drawerAccount = t.getDrawerHtml();
  t.detail('acc_codex_overload');
  renderedViews.drawerOverload = t.getDrawerHtml();
  t.detail('acc_grok_1');
  renderedViews.drawerGrokQuota = t.getDrawerHtml();
  t.detail('acc_trae_1');
  renderedViews.drawerTraeQuota = t.getDrawerHtml();
  t.add();
  renderedViews.drawerAdd = t.getDrawerHtml();
  t.importForm();
  renderedViews.drawerImport = t.getDrawerHtml();
  t.openChannelEditor(0);
  renderedViews.drawerChannel = t.getDrawerHtml();
  await t.openPricesDrawer();
  renderedViews.drawerPrices = t.getDrawerHtml();
  t.renderPricesDrawer('gpt-5.4');
  renderedViews.drawerPricesEdit = t.getDrawerHtml();
  t.requestDetail(0);
  renderedViews.drawerRequest = t.getDrawerHtml();

  // Verify fallback when slim_status only contains before_db_bytes / after_db_bytes
  t.setAll({
    healthData: {
      ...richHealth,
      slim_status: {
        status: 'ok',
        completed_at: now - 60000,
        before_db_bytes: 104857600,
        before_wal_bytes: 52428800,
        after_db_bytes: 52428800,
        after_wal_bytes: 0,
        reclaimed_bytes: 104857600
      }
    }
  });
  t.go('settings');
  renderedViews.settingsLegacySlim = t.getViewHtml();

  // Reset Grants query & redeem flow
  apiCalls.length = 0;
  mockResponses['/api/quota/reset-grants'] = {
    supported: true,
    provider: 'codex',
    grants: [{
      grant_id: 'crd_test_01',
      title: 'Codex Rate Limit Reset ' + xss,
      status: 'available',
      expires_at: '2026-11-30T00:00:00Z',
      windows: ['five_hour', 'weekly'],
      details: { resets_left: 1, resets_total: 1 },
      usable: true
    }]
  };
  mockResponses['/api/quota/reset-grants/use'] = { status: 'ok', provider: 'codex', result: 'reset', refreshed: true };
  mockResponses['/api/state'] = richState;

  t.detail('acc_codex_1');
  await t.queryResetGrants('acc_codex_1');
  const grantDrawerHtml = t.getDrawerHtml();

  // Cancel confirmation -> must NOT call /api/quota/reset-grants/use
  ctx.__confirmAuto = false;
  await t.useResetGrant('acc_codex_1', 'crd_test_01', 'Codex Rate Limit Reset', '5 小时 / 每周');
  const callsAfterCancel = apiCalls.map(c => c.url);

  // Confirm -> MUST call /api/quota/reset-grants/use with confirm: true
  ctx.__confirmAuto = true;
  await t.useResetGrant('acc_codex_1', 'crd_test_01', 'Codex Rate Limit Reset', '5 小时 / 每周');
  const useCall = apiCalls.find(c => c.url === '/api/quota/reset-grants/use');

  console.log(JSON.stringify({
    pct: [t.pct(13), t.pct(4.56), t.pct(99.99), t.pct(NaN)],
    money: [t.money(605.517), t.money(1234.5), t.money(0.001), t.money(0), t.money(null)],
    relative: [t.relative(now + 3.7 * h), t.relative(now + 3 * 24 * h + h), t.relative(now - 1), t.relative(null)],
    bytes: [t.formatBytes(512), t.formatBytes(2097152), t.formatBytes(1610612736)],
    pooled,
    scoped,
    parsedModels,
    formattedModels,
    headersParsed,
    urlChecks,
    diffSame,
    diffChanged: { changed: diffChanged.changed, added: diffChanged.added, removed: diffChanged.removed },
    diffHtml,
    renderedViews,
    grantDrawerHtml,
    callsAfterCancel,
    useCall
  }));
})().catch(err => { console.error(err); process.exit(1); });
"""


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class FrontendWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(['node', '--check', str(APP)], check=True, timeout=15)
        out = subprocess.run(['node', '-e', HARNESS, str(APP)], capture_output=True, text=True, check=True, timeout=30)
        cls.r = json.loads(out.stdout)
        cls.index_html = INDEX_HTML.read_text(encoding='utf-8')
        cls.style_css = STYLE_CSS.read_text(encoding='utf-8')

    def test_percent_money_and_bytes_formats(self):
        self.assertEqual(self.r['pct'], ['13', '4.6', '100', '—'])
        self.assertEqual(self.r['money'], ['$605.52', '$1,234.50', '< $0.01', '$0.00', '未计价'])
        self.assertEqual(self.r['bytes'], ['512 B', '2.0 MB', '1.50 GB'])

    def test_relative_reset_text(self):
        self.assertEqual(self.r['relative'], ['3.7 小时后重置', '3 天后重置', '已到重置时间', '无重置时间'])

    def test_provider_pool_and_scope_collapse(self):
        self.assertEqual(self.r['pooled'], [{'window': 'weekly', 'avg': 31.5, 'min': 13, 'reset': 'early'}])
        self.assertEqual(self.r['scoped'], [{'window': 'five_hour', 'avg': 40, 'min': 40, 'reset': 'other'}])

    def test_static_html_navigation_and_modern_web_primitives(self):
        for nav_view in ('overview', 'stream', 'usage-consumers', 'usage-providers', 'accounts', 'system'):
            self.assertIn(f'data-view="{nav_view}"', self.index_html)
        self.assertNotIn('<aside class="sidebar"', self.index_html)
        self.assertIn('/api/vendor/charts.js', self.index_html)
        self.assertIn('closedby="any"', self.index_html)
        self.assertIn('id="confirm-dialog"', self.index_html)
        self.assertIn('name="color-scheme" content="light dark"', self.index_html)
        for token in ('color-scheme: light dark', 'overscroll-behavior: contain', '@starting-style', 'allow-discrete', '@container', ':user-invalid'):
            self.assertIn(token, self.style_css)

    def test_strict_csp_no_inline_handlers_or_inline_styles(self):
        static_audit = _audit_html(self.index_html)
        self.assertEqual(static_audit.inline_events, [], 'index.html must not contain inline event handlers')
        self.assertEqual(static_audit.inline_styles, [], 'index.html must not contain inline style attributes')
        for name, html in self.r['renderedViews'].items():
            audit = _audit_html(html)
            self.assertEqual(audit.inline_events, [], f'{name} view emitted inline event attribute')
            self.assertEqual(audit.inline_styles, [], f'{name} view emitted inline style attribute')
            self.assertNotIn('img', audit.tags, f'{name} view allowed injected <img> tag')
            self.assertNotIn('script', audit.tags, f'{name} view allowed injected <script> tag')
        for extra_name, extra_html in (('grantDrawerHtml', self.r['grantDrawerHtml']), ('diffHtml', self.r['diffHtml'])):
            audit = _audit_html(extra_html)
            self.assertEqual(audit.inline_events, [], f'{extra_name} emitted inline event attribute')
            self.assertEqual(audit.inline_styles, [], f'{extra_name} emitted inline style attribute')
            self.assertNotIn('img', audit.tags, f'{extra_name} allowed injected <img> tag')
            self.assertNotIn('script', audit.tags, f'{extra_name} allowed injected <script> tag')

    def test_xss_escaping_across_all_views_and_drawers(self):
        for name, html in self.r['renderedViews'].items():
            self.assertNotIn('<img src=x', html, f'Unescaped HTML injection in {name}')
            self.assertNotIn('<script>', html, f'Unescaped script tag in {name}')
        self.assertNotIn('<img src=x', self.r['grantDrawerHtml'])
        self.assertNotIn('<script>', self.r['diffHtml'])
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', self.r['diffHtml'])

    def test_channel_model_alias_parser_and_local_bridge_urls(self):
        self.assertEqual(self.r['parsedModels'], [
            {'name': 'deepseek-v4.1-flash', 'alias': 'trae-deepseek-v4.1-flash'},
            {'name': 'gemini-2.5-pro', 'alias': 'vertex-gemini-2.5-pro'},
            {'name': 'gpt-5.4', 'alias': 'gpt-5.4'},
        ])
        self.assertIn('deepseek-v4.1-flash -> trae-deepseek-v4.1-flash', self.r['formattedModels'])
        self.assertEqual(self.r['headersParsed'], {'X-Bridge-Token': 'abc:123', 'User-Agent': 'HGE/1.0'})
        u = self.r['urlChecks']
        self.assertTrue(u['localLoopback'])
        self.assertTrue(u['localhostBridge'])
        self.assertTrue(u['publicHttps'])
        self.assertFalse(u['metadataBlocked'])
        self.assertFalse(u['plainHttpRemoteBlocked'])
        self.assertFalse(u['javascriptBlocked'])
        self.assertFalse(u['credentialUrlBlocked'])

    def test_yaml_line_diff_computation_and_rendering(self):
        self.assertFalse(self.r['diffSame']['changed'])
        self.assertEqual(self.r['diffChanged'], {'changed': True, 'added': 2, 'removed': 1})
        self.assertIn('diff-add', self.r['diffHtml'])
        self.assertIn('diff-del', self.r['diffHtml'])
        self.assertIn('fill-first', self.r['diffHtml'])

    def test_reset_grants_query_and_two_step_confirmation(self):
        html = self.r['grantDrawerHtml']
        self.assertIn('data-use-grant="crd_test_01"', html)
        self.assertIn('5 小时 / 每周', html)
        self.assertIn('剩余次数 1/1', html)
        self.assertNotIn('[object Object]', html)
        self.assertNotIn('/api/quota/reset-grants/use', self.r['callsAfterCancel'])
        self.assertIsNotNone(self.r['useCall'])
        self.assertEqual(self.r['useCall']['body'], {'id': 'acc_codex_1', 'grant_id': 'crd_test_01', 'confirm': True})
        self.assertEqual(self.r['useCall']['headers']['X-HG-CSRF'], 'csrf-tok-1')

    def test_new_views_feature_coverage(self):
        views = self.r['renderedViews']
        # Overview: quotas + live stream preview + macro drill-down links
        self.assertIn('工作台', views['overview'])
        self.assertIn('最近实时调用', views['overview'])
        self.assertIn('data-jump-consumer=', views['overview'])
        self.assertIn('data-jump-provider=', views['overview'])
        # Real-time Magpie-style Monitoring Stream
        self.assertIn('实时监测', views['stream'])
        self.assertIn('gemini-4-neon', views['stream'])
        self.assertIn('99.5%', views['stream'])
        self.assertIn('117 tok/s', views['stream'])
        self.assertIn('曲绘文案与构图', views['stream'])
        self.assertIn('失败 429', views['stream'])
        # Routing tab inside accounts: strategies, local bridge badge
        self.assertIn('weighted-round-robin', views['routing'])
        self.assertIn('本机桥接', views['routing'])
        # Consumers 3-level drill-down (Level 1 macro -> Level 2 biz apps -> Level 3 purposes)
        self.assertIn('总消耗 Token', views['usage-consumers'])
        self.assertIn('净入', views['usage-consumers'])
        self.assertIn('id="ec-consumer-hier"', views['usage-consumers'])
        self.assertIn('data-cmode="sunburst"', views['usage-consumers'])
        self.assertIn('自有业务系统', views['usage-consumers'])
        self.assertIn('ku-figs', views['usage-consumers'])
        self.assertIn('ku-act-cell', views['usage-consumers'])
        self.assertIn('ku-tod-bar', views['usage-consumers'])
        self.assertIn('同学外部分享', views['usage-consumers'])
        self.assertIn('应用甲', views['consumersL2'])
        self.assertIn('曲绘文案与构图', views['consumersL3'])
        # Providers 2-level drill-down + Sankey toggle
        self.assertIn('总供给 Token', views['usage-providers'])
        self.assertIn('id="ec-provider-hier"', views['usage-providers'])
        self.assertIn('data-pmode="sankey"', views['usage-providers'])
        self.assertIn('ChatGPT', views['usage-providers'])
        self.assertIn('直连 + 反代', views['usage-providers'])
        # System: requests forensics, logs, core update & DB slimming
        self.assertIn('[model_cooldown] exhausted capacity', views['requests'])
        self.assertIn('rate_limit_error', views['logsErrors'])
        self.assertIn('check-core-update', views['settings'])
        self.assertIn('v8.1.2', views['settings'])
        self.assertIn('50.0 MB', views['settings'])
        self.assertIn('2.0 MB', views['settings'])
        self.assertIn('150.0 MB → 50.0 MB（释放 100.0 MB）', views['settings'])
        self.assertIn('150.0 MB → 50.0 MB（释放 100.0 MB）', views['settingsLegacySlim'])
        self.assertIn('start-slim', views['settings'])
        self.assertIn('preview-yaml-diff', views['settings'])
        # Prices drawer edit prefill includes context_tiers
        self.assertIn('id="pr-tier-th" value="272000"', views['drawerPricesEdit'])
        self.assertIn('id="pr-tier-in" value="5"', views['drawerPricesEdit'])
        self.assertIn('id="pr-tier-out" value="20"', views['drawerPricesEdit'])
        # Account lifecycle controls in drawer & import form
        self.assertIn('data-reset-cooldown="acc_codex_1"', views['drawerAccount'])
        self.assertIn('处于限流冷却状态', views['drawerAccount'])
        self.assertIn('45,452.90', views['drawerAccount'])
        self.assertIn('上游临时过载冷却（非额度耗尽）', views['drawerOverload'])
        self.assertIn('gpt-6.2-sol', views['drawerOverload'])
        self.assertIn('上游 502 过载', views['drawerOverload'])
        self.assertNotIn('处于限流冷却状态', views['drawerOverload'])
        self.assertIn('临时过载', views['accounts'])
        self.assertIn('额外额度', views['accounts'])
        self.assertIn('45,453', views['accounts'])
        self.assertIn('额外额度', views['overview'])
        self.assertIn('遇上游过载冷却', views['overview'])
        self.assertIn('data-verify-account="acc_codex_1"', views['drawerAccount'])
        self.assertIn('data-reauth-account="acc_codex_1"', views['drawerAccount'])
        self.assertIn('data-export-account="acc_codex_1"', views['drawerAccount'])
        self.assertIn('data-delete-account="acc_codex_1"', views['drawerAccount'])
        self.assertIn('id="import-overwrite"', views['drawerImport'])
        self.assertIn('data-provider="kimi"', views['drawerAdd'])
        self.assertIn('id="oauth-proxy-url"', views['drawerAdd'])
        # Quota schedule & recovery detail drawer (Grok subscription + TRAE enterprise unknown)
        self.assertIn('SuperGrokPro', views['overview'])
        self.assertIn('额度与恢复明细', views['drawerGrokQuota'])
        self.assertIn('订阅账期（非重置保证）', views['drawerGrokQuota'])
        self.assertIn('GrokBuild', views['drawerGrokQuota'])
        self.assertIn('实测', views['drawerGrokQuota'])
        self.assertIn('trae_enterprise', views['drawerTraeQuota'])
        self.assertIn('TRAE 企业版（国内）（未核实）', views['drawerTraeQuota'])
        self.assertIn('未知', views['drawerTraeQuota'])
        self.assertIn('额度未知（无只读接口）', views['accounts'])


    def test_toast_uses_manual_popover_above_modal_dialogs(self):
        self.assertIn('id="toast" popover="manual"', self.index_html)
        self.assertIn('#toast:popover-open', self.style_css)
        app_src = APP.read_text(encoding='utf-8')
        self.assertIn('el.showPopover()', app_src)
        self.assertIn("addEventListener?.('close'", app_src)


if __name__ == '__main__':
    unittest.main()
