// HG 2.0 Frontend — Task Navigation & 3-Level Drill-Down Analytics
// Strict script-src 'self' CSP: zero inline styles, zero inline event handlers.

let stateError = '', quotaResult = '', quotaFailures = [], quotaFailuresOpen = false, quotaAccountBusy = new Set();
let state = null, view = 'overview', lastLoad = 0, loading = false, quotaBusy = false, oauth = null, pollTimer = null;
let stateRequest = null, statePaused = false;
let insightsData = null, insightsGeneration = 0, insightsError = '', insightDays = 1;
let unifiedData = null, unifiedLoading = false, unifiedError = '', unifiedWindow = '7d', unifiedScope = 'all', unifiedProvider = '';
let unifiedKey = '', unifiedPending = '', unifiedGeneration = 0;
let streamKey = '', streamPending = '', streamGeneration = 0, streamDevices = [], streamReadAt = 0, streamSearchTimer = null;
let inputComposing = false;
let chartMetric = 'tokens';
let uFilters = { model: '', project: '', agent: '' };
let uBdTab = 'model', uTrendStack = 'agent', uBdExpanded = false;
// Consumer 3-level drill-down: { catId: '' | 'coding' | 'biz' | 'external' | 'shared', appId: '' }
let cDrill = { catId: '', appId: '' }, cMode = 'matrix', cSubTab = 'hierarchy';
// Provider 2-level drill-down: { provId: '', provLabel: '', tab: 'accounts' | 'models' }
let pDrill = { provId: '', provLabel: '', tab: 'accounts' }, pMode = 'matrix';
// Accounts & System subtabs
let issuesOnly = false;
const needsAttention = a => a.enabled && (needsSignIn(a) || unavailable(a) || hasCooldown(a));
let accTab = 'pool', accFilter = 'all', accSearch = '', includeDisabled = false;
let sysTab = 'requests', logsKind = 'main', logsFilter = '', selectedErrorFile = '';
let requestData = null, requestPage = 0, requestStatus = 'all', requestModel = '', requestApp = '', requestAccount = '', requestGeneration = 0;
let requestError = '', requestResolved = '', impactData = null, impactError = '', impactLoading = false, impactModel = '';
let mainLogsData = null, errorFilesData = null, errorDetailData = null, errorDetailKey = '', logsLoading = false, logsError = '', logsGeneration = 0;
let healthData = null, healthLoading = false, healthError = '', pricesData = null, pricesSearch = '';
let pluginsChecking = false, pluginUpgrading = new Set(), passkeyBusy = false;
let yamlOpen = false, yamlSaving = false;
let yamlState = { loaded: false, loading: false, yaml: '', original: '', etag: '' };
let grantCache = new Map(), govAliasesDraft = null, govExcludedDraft = null;
let routingDraft = {}, routingExpected = {}, governanceBase = null;
let aliasDraft = { provider: 'antigravity', src: '', dst: '' }, excludedProvider = 'codex';
let drawerOpener = null;
let usageSearch = '';
let streamData = null, streamLoading = false, streamError = '', streamFilter = 'all', streamDevice = '', streamProvider = '', streamQ = '', streamPage = 0, streamLive = true, streamTimer = null;
let streamBefore = null, streamPreviousSlices = [];
let slotsData = null, slotsLoading = false, slotsError = '', slotsFilter = 'all';
let uqMode = 'cards', uqFilter = 'all', uqDrawerTarget = '';
const slotsProbing = new Set();

const $ = s => document.querySelector(s);
const $$ = s => document.querySelectorAll(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const providers = { codex: ['Codex (GPT)', '◉'], claude: ['Claude', '✳'], antigravity: ['Antigravity', 'A'], xai: ['Grok', '𝕏'], grok: ['Grok', '𝕏'], cursor: ['Cursor', '▸'], kimi: ['Kimi', 'K'], aistudio: ['AI Studio', '✦'], aistudio2api: ['AI Studio', '✦'], 'workbuddy-ai': ['WorkBuddy 国际', 'W'], workbuddy: ['WorkBuddy 国内', 'W'], openrouter: ['OpenRouter', '⇄'], vertex: ['Vertex AI', 'V'], trae: ['TRAE CN', 'T'], 'sub2api-claude': ['sub2api Claude', 'S'], credits_pool: ['API 余额池', '◈'] };
const channelProviderNames = { 'openai-compatibility': 'OpenAI 兼容', vertex: 'Vertex 桥接', claude: 'Claude API', gemini: 'Gemini API', codex: 'Codex API', xai: 'xAI API' };
const windows = { five_hour: '5 小时', weekly: '每周', seven_day: '每周', seven_day_overage_included: '每周', daily: '每日', monthly: '每月', billing: '账单周期', total_budget: '累计预算', model: '模型额度', primary: '主窗口', secondary: '次窗口', codex_rate_limits: 'Codex 速率' };
const windowOrder = ['five_hour', 'daily', 'weekly', 'seven_day', 'monthly', 'billing', 'total_budget', 'model'];
const winLabels = { today: '今日', '1d': '24h', '7d': '7 天', '30d': '30 天', '90d': '90 天', all: '全部' };
const AG_POOLS = ['five_hour', 'weekly'];
const AG_POOL_NAME = '谷歌共用池';

const provider = p => providers[p]?.[0] || channelProviderNames[p] || p || '未知';
// Brand marks: Lobe Icons (MIT).
const logoPaths = {
  claude: 'M4.709 15.955l4.72-2.647.08-.23-.08-.128H9.2l-.79-.048-2.698-.073-2.339-.097-2.266-.122-.571-.121L0 11.784l.055-.352.48-.321.686.06 1.52.103 2.278.158 1.652.097 2.449.255h.389l.055-.157-.134-.098-.103-.097-2.358-1.596-2.552-1.688-1.336-.972-.724-.491-.364-.462-.158-1.008.656-.722.881.06.225.061.893.686 1.908 1.476 2.491 1.833.365.304.145-.103.019-.073-.164-.274-1.355-2.446-1.446-2.49-.644-1.032-.17-.619a2.97 2.97 0 01-.104-.729L6.283.134 6.696 0l.996.134.42.364.62 1.414 1.002 2.229 1.555 3.03.456.898.243.832.091.255h.158V9.01l.128-1.706.237-2.095.23-2.695.08-.76.376-.91.747-.492.584.28.48.685-.067.444-.286 1.851-.559 2.903-.364 1.942h.212l.243-.242.985-1.306 1.652-2.064.73-.82.85-.904.547-.431h1.033l.76 1.129-.34 1.166-1.064 1.347-.881 1.142-1.264 1.7-.79 1.36.073.11.188-.02 2.856-.606 1.543-.28 1.841-.315.833.388.091.395-.328.807-1.969.486-2.309.462-3.439.813-.042.03.049.061 1.549.146.662.036h1.622l3.02.225.79.522.474.638-.079.485-1.215.62-1.64-.389-3.829-.91-1.312-.329h-.182v.11l1.093 1.068 2.006 1.81 2.509 2.33.127.578-.322.455-.34-.049-2.205-1.657-.851-.747-1.926-1.62h-.128v.17l.444.649 2.345 3.521.122 1.08-.17.353-.608.213-.668-.122-1.374-1.925-1.415-2.167-1.143-1.943-.14.08-.674 7.254-.316.37-.729.28-.607-.461-.322-.747.322-1.476.389-1.924.315-1.53.286-1.9.17-.632-.012-.042-.14.018-1.434 1.967-2.18 2.945-1.726 1.845-.414.164-.717-.37.067-.662.401-.589 2.388-3.036 1.44-1.882.93-1.086-.006-.158h-.055L4.132 18.56l-1.13.146-.487-.456.061-.746.231-.243 1.908-1.312-.006.006z',
  codex: 'M9.205 8.658v-2.26c0-.19.072-.333.238-.428l4.543-2.616c.619-.357 1.356-.523 2.117-.523 2.854 0 4.662 2.212 4.662 4.566 0 .167 0 .357-.024.547l-4.71-2.759a.797.797 0 00-.856 0l-5.97 3.473zm10.609 8.8V12.06c0-.333-.143-.57-.429-.737l-5.97-3.473 1.95-1.118a.433.433 0 01.476 0l4.543 2.617c1.309.76 2.189 2.378 2.189 3.948 0 1.808-1.07 3.473-2.76 4.163zM7.802 12.703l-1.95-1.142c-.167-.095-.239-.238-.239-.428V5.899c0-2.545 1.95-4.472 4.591-4.472 1 0 1.927.333 2.712.928L8.23 5.067c-.285.166-.428.404-.428.737v6.898zM12 15.128l-2.795-1.57v-3.33L12 8.658l2.795 1.57v3.33L12 15.128zm1.796 7.23c-1 0-1.927-.332-2.712-.927l4.686-2.712c.285-.166.428-.404.428-.737v-6.898l1.974 1.142c.167.095.238.238.238.428v5.233c0 2.545-1.974 4.472-4.614 4.472zm-5.637-5.303l-4.544-2.617c-1.308-.761-2.188-2.378-2.188-3.948A4.482 4.482 0 014.21 6.327v5.423c0 .333.143.571.428.738l5.947 3.449-1.95 1.118a.432.432 0 01-.476 0zm-.262 3.9c-2.688 0-4.662-2.021-4.662-4.519 0-.19.024-.38.047-.57l4.686 2.71c.286.167.571.167.856 0l5.97-3.448v2.26c0 .19-.07.333-.237.428l-4.543 2.616c-.619.357-1.356.523-2.117.523zm5.899 2.83a5.947 5.947 0 005.827-4.756C22.287 18.339 24 15.84 24 13.296c0-1.665-.713-3.282-1.998-4.448.119-.5.19-.999.19-1.498 0-3.401-2.759-5.947-5.946-5.947-.642 0-1.26.095-1.88.31A5.962 5.962 0 0010.205 0a5.947 5.947 0 00-5.827 4.757C1.713 5.447 0 7.945 0 10.49c0 1.666.713 3.283 1.998 4.448-.119.5-.19 1-.19 1.499 0 3.401 2.759 5.946 5.946 5.946.642 0 1.26-.095 1.88-.309a5.96 5.96 0 004.162 1.713z',
};
const icon = p => logoPaths[p] ? `<span class="p-icon p-logo"><svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" fill-rule="evenodd"><path d="${logoPaths[p]}"></path></svg></span>` : `<span class="p-icon">${esc(providers[p]?.[1] || String(p || '?')[0]?.toUpperCase())}</span>`;
const wname = w => windows[w] || w;
const pct = n => Number.isFinite(n) ? (n < 10 && !Number.isInteger(n) ? n.toFixed(1) : String(Math.round(n))) : '—';
const num = n => Number(n || 0).toLocaleString('zh-CN');
const compact = n => new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 }).format(n || 0);
const tokens = n => compact(n);
const ms = n => Number.isFinite(n) ? (n < 10000 ? (n / 1000).toFixed(2) : (n / 1000).toFixed(1)) + ' s' : '—';
const tokRate = v => Number.isFinite(v) && v > 0 ? `${Math.round(v)} tok/s` : '—';
const money = n => Number.isFinite(n) ? (n > 0 && n < 0.005 ? '< $0.01' : '$' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })) : '未计价';
const tip = text => `<span class="tip" tabindex="0" role="img" aria-label="${esc(text)}" data-tip="${esc(text)}">?</span>`;
const truncate = (s, max = 64) => { const str = String(s || '').trim(); return str.length > max ? str.slice(0, max - 1) + '…' : str; };
const clock = at => new Date(at).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Tokyo', hour: '2-digit', minute: '2-digit' });
const clockSec = at => new Date(at).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Tokyo', hour: '2-digit', minute: '2-digit', second: '2-digit' });
const tokShort = n => {
  const v = Number(n || 0);
  if (v >= 1000000) return (v / 1000000).toFixed(v >= 10000000 ? 1 : 2) + 'M';
  if (v >= 1000) return (v / 1000).toFixed(v >= 10000 ? 0 : 1) + 'K';
  return String(Math.round(v));
};
const secShort = n => !Number.isFinite(n) ? '—' : n < 1000 ? `${Math.round(n)}ms` : n < 10000 ? `${(n / 1000).toFixed(1)} 秒` : `${Math.round(n / 1000)} 秒`;
const usdMicro = n => !Number.isFinite(n) ? '—' : n === 0 ? '$0' : n < 0.001 ? '<$0.001' : n < 1 ? '$' + n.toFixed(3) : '$' + n.toFixed(2);
const date = at => at ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Tokyo', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(at)) : '—';
const daysLabel = d => d === 1 ? '24 小时' : d === 30 ? '30 天' : '7 天';
const formatBytes = b => !Number.isFinite(b) || b < 0 ? '未知' : b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} KB` : b < 1073741824 ? `${(b / 1048576).toFixed(1)} MB` : `${(b / 1073741824).toFixed(2)} GB`;
const syncAgo = at => { if (!at) return '从未同步'; const m = Math.max(0, Math.round((Date.now() - at) / 60000)); return m < 1 ? '刚刚' : m < 60 ? `${m} 分钟前` : m < 2880 ? `${Math.round(m / 60)} 小时前` : `${Math.round(m / 1440)} 天前`; };
const deltaTag = v => { if (!Number.isFinite(v)) return ''; const cls = v > 15 ? 'up' : v < -15 ? 'down' : 'flat'; return `<span class="delta ${cls}">${v > 0 ? '+' : ''}${v.toFixed(1)}%</span>`; };

function relative(at) {
  if (!at) return '无重置时间';
  const h = (at - Date.now()) / 3600000;
  return h <= 0 ? '已到重置时间' : h < 1 ? `${Math.max(1, Math.ceil(h * 60))} 分钟后重置` : h < 48 ? `${h < 10 ? h.toFixed(1) : Math.round(h)} 小时后重置` : `${Math.round(h / 24)} 天后重置`;
}

// --- Quota Helpers ---
const byOrder = (a, b) => (windowOrder.indexOf(a.window) + 1 || 99) - (windowOrder.indexOf(b.window) + 1 || 99);
const qs = a => (state?.quotas || []).filter(q => q.account_id === a.id);
const activeAccounts = () => (state?.accounts || []).filter(a => a.enabled);
const agPools = list => { const got = list.filter(q => AG_POOLS.includes(q.window)); return got.length ? AG_POOLS.map(w => got.find(q => q.window === w) || { window: w, placeholder: true }) : []; };
const scopeName = (q, a) => q.scope || (a?.provider === 'antigravity' ? AG_POOL_NAME : '主窗口');
const supportsResetGrant = a => !a || a.kind === 'api_key' ? false : typeof a.reset_grant_supported === 'boolean' ? a.reset_grant_supported : (a.provider === 'codex' || a.provider === 'claude');
const cooldownItems = a => Array.isArray(a?.cooldowns) ? a.cooldowns : a?.cooldowns && typeof a.cooldowns === 'object' ? Object.entries(a.cooldowns).map(([k, v]) => typeof v === 'object' ? { model_key: k, ...v } : { model_key: k, reason: String(v) }) : [];
const hasCooldown = a => cooldownItems(a).length > 0 || (a?.cooldown_count || 0) > 0 || a?.health === 'limited' || Boolean(a?.quota_blocked);
const wholeCooldown = cd => ['credential', 'account'].includes(cd.scope);
const cooldownScope = cd => wholeCooldown(cd) ? '整号' : cd.model_key || (cd.scope === 'model' ? '单模型' : '范围未知');
function cooldownScopeLabel(a) {
  const items = cooldownItems(a);
  if (items.some(wholeCooldown)) return '整号冷却';
  if (items.some(cd => cd.scope === 'model' || cd.model_key)) return '部分模型冷却';
  return '冷却范围未知';
}
const isTransientCooldown = cd => {
  const r = String(cd?.reason || '').toLowerCase();
  const st = Number(cd?.http_status);
  return r === 'transient_error' || st === 408 || (Number.isFinite(st) && st >= 500);
};
const isQuotaCooldown = cd => {
  const r = String(cd?.reason || '').toLowerCase();
  return Number(cd?.http_status) === 429 || r.includes('quota') || r.includes('rate_limit') || r.includes('limit');
};
function cooldownKind(a) {
  if (!hasCooldown(a)) return '';
  const cds = cooldownItems(a);
  if (a?.quota_blocked || cds.some(isQuotaCooldown)) return 'rate_limit';
  if (cds.length && cds.every(isTransientCooldown)) return 'overload';
  return 'cooldown';
}
function cooldownCountdown(cd) {
  let sec = null;
  if (Number.isFinite(cd?.retry_at)) sec = Math.ceil((cd.retry_at - Date.now()) / 1000);
  else if (Number.isFinite(cd?.remaining_seconds)) sec = Math.ceil(cd.remaining_seconds);
  if (sec == null) return '';
  if (sec <= 0) return '已到最早可重试时间，待确认';
  if (sec < 60) return `最早可重试：${sec} 秒后`;
  const mins = Math.ceil(sec / 60);
  return `最早可重试：${mins < 60 ? `${mins} 分钟` : `${(Math.ceil(mins / 6) / 10)} 小时`}后`;
}
function cooldownReasonText(cd) {
  const st = Number(cd?.http_status);
  if (isTransientCooldown(cd)) {
    if (st === 502 || st === 503) return `上游 ${st} 过载`;
    if (Number.isFinite(st) && st > 0) return `上游 ${st} 故障`;
    return '上游临时故障';
  }
  if (isQuotaCooldown(cd)) return Number.isFinite(st) && st > 0 ? `额度限流 (${st})` : '额度限流';
  const raw = truncate(cd?.reason || '临时冷却', 48);
  return Number.isFinite(st) && st > 0 && !raw.includes(String(st)) ? `${raw} (${st})` : raw;
}
function cooldownBrief(a) {
  const cds = cooldownItems(a);
  if (!cds.length) return a?.quota_blocked ? '账号额度限流' : '';
  const first = cds.find(wholeCooldown) || cds[0];
  const scope = cooldownScope(first);
  const parts = [scope, cooldownReasonText(first)];
  const cdText = cooldownCountdown(first);
  if (cdText) parts.push(cdText);
  return parts.join(' · ') + (cds.length > 1 ? ` 等 ${cds.length} 项` : '');
}
function hasCreditsBalance(a) {
  const c = a?.credits;
  if (!c || typeof c !== 'object') return false;
  if (c.unlimited) return true;
  if (Number.isFinite(c.balance) && c.balance > 0) return true;
  return Boolean(c.has_credits && Number.isFinite(c.balance));
}
function formatCredits(c, detailed = false) {
  if (!c || typeof c !== 'object') return '';
  if (c.unlimited) return '无限';
  if (!Number.isFinite(c.balance)) return '';
  if (detailed) return c.balance.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return c.balance >= 100 ? Math.round(c.balance).toLocaleString('en-US') : c.balance.toLocaleString('en-US', { maximumFractionDigits: 1 });
}
const needsSignIn = a => a.health === 'signin' || a.requires_sign_in;
const unavailable = a => ['error', 'unavailable'].includes(a.health) || a.unavailable;
const healthLabel = a => {
  if (!a.enabled || a.health === 'disabled') return '已停用';
  if (needsSignIn(a)) return '需重授权';
  if (unavailable(a)) return hasCooldown(a) ? `不可用 · ${cooldownScopeLabel(a)}` : '不可用';
  if (hasCooldown(a)) {
    return cooldownScopeLabel(a) + (cooldownKind(a) === 'overload' ? ' · 临时过载' : '');
  }
  return '已启用';
};

const quotaEntryFor = id => (state?.quota_report?.entries || []).find(e => e.entry_id === id) || null;
function quotaReportWindow(entry, raw) {
  const wins = entry?.windows || [];
  if (raw.id != null) {
    const exact = wins.find(w => w.window_id && String(raw.id) === w.window_id);
    if (exact) return exact;
  }
  const scoped = wins.filter(w => w.window === raw.window && (!raw.scope || w.scope === raw.scope));
  return scoped.length === 1 ? scoped[0] : null;
}
function quotaWindowStale(w) {
  return w && (w.stale || ['stale', 'unknown'].includes(w.data_quality) || (Number.isFinite(w.reset?.next_reset_at_ms) && w.reset.next_reset_at_ms <= Date.now()));
}
function accountMeters(a) {
  const raw = qs(a);
  if (a.provider === 'antigravity') return agPools(raw);
  const selected = new Map(byWindow(raw).map(q => [q.window, q]));
  for (const q of raw) {
    if (!selected.has(q.window)) selected.set(q.window, q);
    else if (!selected.get(q.window).valid && (q.observed_at || 0) > (selected.get(q.window).observed_at || 0)) selected.set(q.window, q);
  }
  return [...selected.values()].sort(byOrder).slice(0, 2);
}
function accountMeter(a, q, entry) {
  const w = quotaReportWindow(entry, q);
  const unknown = w?.data_quality === 'unknown';
  const stale = Boolean(q.stale || (Number.isFinite(q.reset_at) && q.reset_at <= Date.now()) || (w && !unknown && quotaWindowStale(w)));
  const measured = Number.isFinite(q.remaining) && q.valid !== false && !q.placeholder && !stale && !unknown;
  const label = q.placeholder ? '暂无' : unknown ? '未知' : stale ? '已过期' : measured ? pct(q.remaining) + '%' : '未知';
  return `<div class="acc-meter"><div class="acc-meter-top"><span>${esc(wname(q.window))}</span><b class="${measured ? '' : 'muted'}">${label}</b></div>
    <div class="meter-bar">${measured ? `<span class="meter-fill ${q.remaining <= 15 ? 'err' : q.remaining <= 35 ? 'warn' : ''}" data-width="${q.remaining}"></span>` : ''}</div>
    ${measured && q.reset_at ? `<small class="muted">${esc(relative(q.reset_at))}</small>` : ''}
    ${w?.sampled_at_ms && !measured ? `<small class="muted">上次采样 ${esc(syncAgo(w.sampled_at_ms))}</small>` : ''}
    ${measured ? renderMeterCapacityLine(a.id, q.window, q) : ''}</div>`;
}
const quotaCapacityFor = id => state?.quota_capacity?.accounts?.[id] || null;
function quotaCapacityWindow(accountId, win) {
  const entry = quotaCapacityFor(accountId);
  if (!entry?.windows) return null;
  const norm = (win === 'seven_day' || win === 'seven_day_overage_included') ? 'weekly' : win;
  return entry.windows[norm] || null;
}
function formatCapUsd(v) {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  const n = Number(v);
  return n >= 100 ? `$${Math.round(n).toLocaleString('en-US')}` : `$${n.toFixed(n >= 10 ? 1 : 2)}`;
}
function formatCapTokens(n) {
  if (!Number.isFinite(Number(n)) || n <= 0) return '';
  const v = Number(n);
  if (v >= 1e9) return `${(v / 1e9).toFixed(2)}B tok`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M tok`;
  if (v >= 1e3) return `${Math.round(v / 1e3)}K tok`;
  return `${Math.round(v)} tok`;
}
const capConfidenceLabel = c => c === 'high' ? '高可信' : c === 'medium' ? '中可信' : '低可信';
function renderMeterCapacityLine(accountId, win, q) {
  const cap = quotaCapacityWindow(accountId, win);
  if (!cap || q?.scope || cap.full_usd == null || !Number.isFinite(cap.full_usd) || cap.full_usd <= 0) return '';
  const tokStr = formatCapTokens(cap.full_tokens);
  const a = state?.accounts?.find(a=>a.id === accountId);
  const reading = a && q && !q.scope ? quotaValueReading(a, q, cap, Date.now()) : null;
  const remPart = reading?.currentUsd != null ? ` · 剩 ${formatCapUsd(reading.currentUsd)}` : '';
  const tip = `基于近 ${cap.sample_cycles} 个周期（累计变化 ${cap.sample_delta_pct}%）实耗反推 · 满额 ≈ ${formatCapUsd(cap.full_usd)}${tokStr ? ' / ' + tokStr : ''}（${capConfidenceLabel(cap.confidence)}）`;
  return `<small class="cap-est mono" title="${esc(tip)}">满额 ≈ ${esc(formatCapUsd(cap.full_usd))}${esc(remPart)}</small>`;
}
// --- 额度折合 API 美金（首页第一屏）---
const VALUE_WINDOWS = [['five_hour', '5 小时额度'], ['weekly', '7 天额度']];
// An estimate this rough reads better without cents.
const aboutUsd = n => n >= 10 ? '$' + Math.round(n).toLocaleString('en-US') : '$' + n.toFixed(1);
// Only a current, valid observation is eligible for an API-equivalent remainder.
function quotaValueReading(a, q, cap, now) {
  const full = Number.isFinite(cap?.full_usd) && cap.full_usd > 0 ? cap.full_usd : null;
  const valid = q?.valid === true && Number.isFinite(q.remaining) && q.remaining >= 0 && q.remaining <= 100;
  const timed = Number.isFinite(q?.observed_at) && q.observed_at > 0 && q.observed_at <= now + 60000;
  const report = q ? quotaReportWindow(quotaEntryFor(a.id), q) : null;
  const expired = Boolean(q && (q.stale || (timed && now - q.observed_at > 3600000) ||
    (Number.isFinite(q.reset_at) && q.reset_at <= now) || (report && report.data_quality !== 'unknown' && quotaWindowStale(report))));
  const stateUnavailable = Boolean(stateError || needsSignIn(a));
  const stale = expired || stateUnavailable;
  const current = !stale && valid && timed && report?.data_quality !== 'unknown' ? q.remaining : null;
  const status = expired ? '读数已过期' : needsSignIn(a) ? '需重授权' : stateError && q ? '上次结果' : '剩余额度未知';
  return { full, current, stale, status, prior: stale && valid && timed ? q.remaining : null,
    currentUsd: current !== null && full !== null ? full * current / 100 : null };
}
function quotaValueRows() {
  const now = Date.now();
  return (state?.accounts || []).filter(a => a.enabled && a.kind !== 'api_key').map(a => {
    const cells = VALUE_WINDOWS.map(([win]) => {
      const q = (state.quotas || []).filter(x => x.account_id === a.id && !x.scope && !x.placeholder &&
        (x.window === win || (win === 'weekly' && x.window === 'seven_day')))
        .sort((x,y) => (Number.isFinite(y.observed_at) ? y.observed_at : -Infinity) -
          (Number.isFinite(x.observed_at) ? x.observed_at : -Infinity) || byOrder(x,y))[0] || null;
      const cap = quotaCapacityWindow(a.id, win);
      return { win, q, cap, reading: quotaValueReading(a, q, cap, now) };
    });
    return { a, cells };
  }).filter(r => r.cells.some(c => c.cap || c.q))
    .sort((x, y) => {
      const rank = r => r.cells[1].reading.currentUsd !== null ? 2 : r.cells[1].reading.current !== null ? 1 : 0;
      return rank(y) - rank(x) || (y.cells[1].reading.currentUsd || 0) - (x.cells[1].reading.currentUsd || 0) ||
        (y.cells[1].reading.full || 0) - (x.cells[1].reading.full || 0);
    });
}
function quotaValueCell({ q, cap, reading }, label) {
  const { current:left, full, status, prior, currentUsd } = reading;
  const reset = left !== null && q?.reset_at > Date.now() ? relative(q.reset_at) : '';
  const past = (cap?.cycles || []).map(c => c.full_usd).filter(v => Number.isFinite(v) && v > 0);
  const range = past.length > 1 && Math.round(Math.min(...past)) !== Math.round(Math.max(...past))
    ? `近 ${past.length} 个周期 ${aboutUsd(Math.min(...past))}–${aboutUsd(Math.max(...past))}` : '';
  const fullLabel = full !== null ? `满额估算 ${aboutUsd(full)}` : '';
  if (left === null) {
    const history = prior !== null ? `上次读数 ${pct(prior)}% · ${syncAgo(q.observed_at)}` : '';
    return `<div class="qv-cell"><h3>${label}</h3><div class="qv-num qv-status muted">${status}</div>
      <div class="qv-sub">${esc([fullLabel,history,range].filter(Boolean).join(' · ') || '暂无可用窗口读数')}</div></div>`;
  }
  return `<div class="qv-cell">
    <h3>${label}</h3>
    <div class="qv-num">${currentUsd !== null ? aboutUsd(currentUsd) : pct(left) + '%'}<small>${currentUsd !== null ? esc(fullLabel) : '剩余'}</small></div>
    <div class="meter-bar"><span class="meter-fill ${left <= 15 ? 'err' : ''}" data-width="${left}"></span></div>
    <div class="qv-sub">${esc([currentUsd !== null ? '剩 ' + pct(left) + '%' : '暂无满额估算', reset, range].filter(Boolean).join(' · '))}</div>
  </div>`;
}
function quotaValueSection() {
  const rows = quotaValueRows();
  if (!rows.length) return (state?.accounts || []).length ? '' : `<section class="qv">
    <h2 class="qv-lead">先登录一个账号</h2>
    <p class="qv-note">登录后就能看到 5 小时和 7 天额度折合多少美金的 API，不用把请求改走网关。本机 Claude Code 和 Codex 的用量会自动统计。</p>
  </section>`;
  const eligible = rows.flatMap(r=>[r.cells[1].reading.currentUsd]).filter(v=>v !== null);
  const total = eligible.reduce((a,b)=>a+b,0);
  const count = (state?.accounts || []).filter(a=>a.enabled && a.kind !== 'api_key').length;
  return `<section class="qv" aria-label="额度 API 等值估算">
    <h2 class="qv-lead">${eligible.length ? `7 天剩余 · API 等值估算 <b>${aboutUsd(total)}</b>` : '7 天剩余额度 · 暂无当前估算'}</h2>
    <p class="qv-note">${eligible.length} / ${count} 个启用订阅账号纳入；仅合计有效读数，未计入过期、未知或缺少满额估算的账号。按 API 单价推算，非现金余额。${tip('用这段时间实际花掉的 Token 按 API 单价算出美金，再除以额度下降的百分比。只算得到本机日志和经过网关的用量，在网页或其他设备上用掉的看不到，所以满额可能偏低。')}</p>
    ${rows.map(({ a, cells }) => `<div class="qv-row">
      <button type="button" class="qv-acct" data-account="${esc(a.id)}">${icon(a.provider)}<span><b>${esc(a.note || a.label || a.email || provider(a.provider))}</b><small>${esc([provider(a.provider), a.plan || cells.map(c => c.q?.plan).find(Boolean)].filter(Boolean).join(' · '))}</small></span></button>
      ${cells.map((c, i) => quotaValueCell(c, VALUE_WINDOWS[i][1])).join('')}
    </div>`).join('')}
  </section>`;
}

function renderPoolCapacitySummary() {
  const ps = state?.quota_capacity?.pool_summary?.codex;
  if (!ps || (!ps.weekly_full_usd && !ps.five_hour_full_usd)) return '';
  const parts = [];
  if (ps.five_hour_full_usd > 0) parts.push(`5h 总池 ≈ ${formatCapUsd(ps.five_hour_full_usd)}（剩 ${formatCapUsd(ps.five_hour_remaining_usd)}）`);
  if (ps.weekly_full_usd > 0) parts.push(`周总池 ≈ ${formatCapUsd(ps.weekly_full_usd)}（剩 ${formatCapUsd(ps.weekly_remaining_usd)}）`);
  return parts.length ? `<span class="pill accent mono" title="基于真实用量与官方窗口百分比反推的 Codex 启用号池等值 API 额度">Codex ${esc(parts.join(' · '))}</span>` : '';
}
const codexQualityFor = id => state?.codex_quality?.accounts?.[id] || null;
const codexQualityTone = st => st === 'healthy' ? 'ok' : st === 'warn' ? 'warn' : st === 'critical' ? 'err' : '';

const codexRoutingTone = st => st === 'critical' ? 'err' : st === 'suspect' ? 'warn' : '';

function renderCodexQualityPill(a) {
  if (!a || a.provider !== 'codex' || a.kind === 'api_key') return '';
  const cq = codexQualityFor(a.id);
  if (!cq) return '';
  const pills = [];
  // 1) Fingerprint verdict: which model the answers actually look like
  if (cq.fp_badge) {
    pills.push(`<span class="pill ${codexQualityTone(cq.fp_status)}" title="${esc(cq.fp_reason || '')}">${esc(cq.fp_badge)}</span>`);
  }
  // 2) IQ badge (only shown once tested — never fabricated from reasoning length)
  if (cq.iq_badge) {
    pills.push(`<span class="pill ${codexQualityTone(cq.iq_status)}" title="${esc(cq.iq_reason || '')}">${esc(cq.iq_badge)}</span>`);
  }
  // 3) Routing badge (red for swap/drift, amber when a flagship response lacks the buffering header)
  if (cq.routing_badge) {
    pills.push(`<span class="pill ${codexRoutingTone(cq.routing_status)}" title="${esc(cq.routing_reason || '')}">${esc(cq.routing_badge)}</span>`);
  }
  if (cq.guard?.limited) pills.push('<span class="pill" title="文本请求不会分给这个号">只生图</span>');
  return pills.length ? ' ' + pills.join(' ') : '';
}

function renderCodexQualitySection(a) {
  if (!a || a.provider !== 'codex' || a.kind === 'api_key') return '';
  const cq = codexQualityFor(a.id);
  if (!cq) return '';
  const srcLabel = cq.header_source === 'passive' ? '被动流量' : cq.header_source === 'probe:light' ? '轻量探针' : cq.header_source === 'probe:iq' ? 'IQ 实测' : cq.header_source === 'probe:fingerprint' ? '指纹实测' : '';
  const obsMeta = cq.header_observed_at_ms ? `${srcLabel ? srcLabel + ' · ' : ''}${syncAgo(cq.header_observed_at_ms)}` : '';
  const sbText = cq.safety_buffering_enabled === true
    ? '有标记（正常）'
    : cq.safety_buffering_enabled === false
      ? '缺少标记（疑似换模）'
      : '待观测';
  const tsText = cq.turn_state_bytes != null
    ? `${cq.turn_state_bytes} B${cq.turn_state_baseline != null ? (cq.turn_state_drift ? `（偏离基线 ${cq.turn_state_baseline} B）` : `（基线 ${cq.turn_state_baseline} B）`) : ''}`
    : '待观测';
  const swapText = cq.model_swap_count > 0
    ? `${cq.model_swap_count} 次（${cq.latest_model_swap?.requested || '?'} → ${cq.latest_model_swap?.response || '?'}）`
    : '0 次';
  const trafficRef = cq.samples_24h > 0
    ? `近 ${cq.window_hours || 24}h 共 ${cq.samples_24h} 次${cq.p50_ttft_ms ? ` · 首字 p50 ${(cq.p50_ttft_ms / 1000).toFixed(2)}s` : ''}${cq.p75_reasoning_tokens != null ? ` · 思考 p75 ${cq.p75_reasoning_tokens} tok` : ''}`
    : `近 ${cq.window_hours || 24}h 暂无流量`;

  const fp = cq.last_fingerprint_probe;
  const fpSummary = !fp ? '尚未实测'
    : fp.http_status !== 200 ? `没测成（HTTP ${fp.http_status}） · ${syncAgo(fp.observed_at_ms)}`
      : `请求 ${fp.requested_model} · 最像 ${fp.best_model} · ${syncAgo(fp.observed_at_ms)}`;
  const g = cq.guard || {};
  const guardText = !g.enabled ? '已关闭'
    : g.limited ? `只生图${g.limited_at_ms ? `（${syncAgo(g.limited_at_ms)}自动限制）` : ''} · 指纹连续相符 ${g.matches}/2 后放回文本`
      : g.paused ? '你已手动放开，指纹相符前不再自动限制'
        : g.blocked ? '已确认换模，但没有别的正常号能接文本，暂未限制'
          : '定时自测，确认换模后转为只生图';
  const iq = cq.last_iq_probe;
  const iqSummary = iq && iq.total_tasks
    ? `${iq.http_status === 200 ? `${iq.passed_tasks}/${iq.total_tasks} 全对校验` : `HTTP ${iq.http_status}`} · 总思考 ${iq.total_reasoning_tokens ?? '—'} tok · ${(iq.total_ms / 1000).toFixed(1)}s · ${syncAgo(iq.observed_at_ms)}`
    : '尚未实测（点击下方按钮跑 4 题校准考题）';

  const iqTaskRows = iq && Array.isArray(iq.tasks) && iq.tasks.length
    ? `<div class="cq-workloads">${iq.tasks.map(t => `<div class="cq-wrow">
        <span>${t.passed ? '✓' : '✗'} ${esc(t.label || t.id)}</span>
        <span class="mono">${t.http_status === 200 ? (t.passed ? '通过' : '错误') : `HTTP ${t.http_status}`} · 思考 ${esc(t.reasoning_tokens ?? 0)} tok · ${(Number(t.total_ms || 0) / 1000).toFixed(1)}s</span>
      </div>`).join('')}</div>`
    : '';

  const headBadge = `<span class="pill ${codexQualityTone(cq.status)}">${esc(cq.badge || '未实测')}</span>`;

  return `<div class="sub-panel codex-quality-panel">
    <div class="form-section-head"><h3>模型一致性与推理表现</h3>${headBadge}</div>
    <p class="hrow-sub">${esc(cq.routing_status === 'suspect' && cq.fp_status === 'untested' ? cq.routing_reason : cq.reason)}${obsMeta ? ` · ${esc(obsMeta)}` : ''}</p>
    <div class="detail-list">
      <div class="detail-line"><span>模型指纹</span><span class="mono">${esc(fpSummary)}</span></div>
      <div class="detail-line"><span>自动处理</span><span>${esc(guardText)}</span></div>
      <div class="detail-line"><span>IQ 校准实测</span><span class="mono">${esc(iqSummary)}</span></div>
      <div class="detail-line"><span>安全缓冲标记</span><span>${esc(sbText)}</span></div>
      <div class="detail-line"><span>Turn-State 长度</span><span class="mono">${esc(tsText)}</span></div>
      <div class="detail-line"><span>硬换模（近 ${esc(cq.window_hours || 24)}h）</span><span class="mono">${esc(swapText)}</span></div>
      <div class="detail-line"><span>近期流量参考</span><span class="mono">${esc(trafficRef)}</span></div>
    </div>
    ${iqTaskRows}
    <p class="hrow-sub">指纹与校准题用于判断表现，不能单独证明模型身份。以下为真实请求，会消耗额度。</p>
    <div class="actions cq-actions">
      <button type="button" class="secondary" data-codex-probe="${esc(a.id)}" data-probe-mode="fingerprint" ${a.enabled ? '' : 'disabled'}>测模型指纹 (24 问)</button>
      <button type="button" class="secondary" data-codex-probe="${esc(a.id)}" data-probe-mode="iq" ${a.enabled ? '' : 'disabled'}>推理校准 (4 题 · 约 600 tok)</button>
      <button type="button" class="secondary" data-codex-probe="${esc(a.id)}" data-probe-mode="light" ${a.enabled ? '' : 'disabled'}>轻量头探测 (~26 tok)</button>
    </div>
  </div>`;
}
const qualityLabel = q => ({ measured: '实测', inferred: '推算', stale: '过期', unknown: '未知' }[q] || '未知');
const qualityTone = q => ({ measured: 'ok', inferred: 'warn', stale: 'warn', unknown: '' }[q] || '');
function formatWindowAmount(w) {
  const u = w?.usage || {};
  if (u.unlimited && u.unlimited_confirmed) return '无限（上游确认）';
  if (u.unit === 'usd' && Number.isFinite(u.remaining) && Number.isFinite(u.limit)) {
    return `$${u.remaining.toFixed(2)} / $${u.limit.toFixed(0)}`;
  }
  if ((u.unit === 'requests' || u.unit === 'models') && Number.isFinite(u.remaining) && Number.isFinite(u.limit)) {
    const unitText = u.unit === 'models' ? ' 模型' : ' 次';
    return `${Math.round(u.remaining)} / ${Math.round(u.limit)}${unitText}`;
  }
  if (Number.isFinite(u.remaining_percent)) return `${pct(u.remaining_percent)}%`;
  return '未知';
}
function formatWindowResetText(reset) {
  if (!reset) return '未知';
  if (reset.basis === 'none') return '无周期重置';
  if (Number.isFinite(reset.next_reset_at_ms)) {
    const tag = reset.confidence === 'inferred' ? '（推算）' : reset.confidence === 'stale' ? '（已过期）' : '';
    return `${relative(reset.next_reset_at_ms)} · ${date(reset.next_reset_at_ms)}${tag}`;
  }
  return '未返回重置时间';
}

function byWindow(list) {
  const m = new Map();
  for (const q of list.filter(q => q.valid && !q.stale)) {
    const o = m.get(q.window);
    if (!o || q.remaining < o.remaining) m.set(q.window, q);
  }
  return [...m.values()].sort(byOrder);
}

function windowStats(accounts) {
  const m = new Map(), now = Date.now();
  for (const a of accounts) {
    for (const q of byWindow(qs(a))) {
      const s = m.get(q.window) || { window: q.window, values: [], reset: null };
      s.values.push(q.remaining);
      if (q.reset_at > now && (!s.reset || q.reset_at < s.reset)) s.reset = q.reset_at;
      m.set(q.window, s);
    }
  }
  return [...m.values()].map(s => ({ ...s, avg: s.values.reduce((x, y) => x + y, 0) / s.values.length, min: Math.min(...s.values) })).sort(byOrder);
}

// --- Channel & Diff Parsers (Unit-Tested Utilities) ---
function parseChannelModels(text) {
  const out = [], seen = new Set();
  for (const raw of String(text || '').split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    const m = line.match(/^(.+?)\s*(?:->|=>|=)\s*(.+)$/);
    const name = (m ? m[1] : line).trim();
    const alias = (m ? m[2] : name).trim();
    if (!name || seen.has(name + '\0' + alias)) continue;
    seen.add(name + '\0' + alias);
    out.push({ name, alias });
  }
  return out;
}

const formatChannelModels = list => (Array.isArray(list) ? list : []).map(m => {
  const n = typeof m === 'string' ? m : (m.name || '');
  const a = typeof m === 'string' ? m : (m.alias || n);
  return a && a !== n ? `${n} -> ${a}` : n;
}).filter(Boolean).join('\n');

function parseHeadersText(text) {
  const out = {};
  for (const raw of String(text || '').split(/\r?\n/)) {
    const idx = raw.indexOf(':');
    if (idx <= 0) continue;
    const k = raw.slice(0, idx).trim(), v = raw.slice(idx + 1).trim();
    if (k) out[k] = v;
  }
  return out;
}

const isLocalBridgeHost = host => ['127.0.0.1', 'localhost', '::1'].includes(String(host || '').toLowerCase());

function isAllowedChannelUrl(raw) {
  try {
    const u = new URL(String(raw || '').trim());
    if (u.username || u.password) return false;
    if (u.protocol === 'https:') return true;
    return u.protocol === 'http:' && isLocalBridgeHost(u.hostname);
  } catch { return false; }
}

function computeLineDiff(before, after) {
  const a = String(before ?? '').split('\n'), b = String(after ?? '').split('\n');
  if (a.length === b.length && a.every((x, i) => x === b[i])) return { changed: false, added: 0, removed: 0, lines: [] };
  const n = a.length, m = b.length, dp = Array.from({ length: n + 1 }, () => new Int32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const lines = [];
  let i = 0, j = 0, added = 0, removed = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) { lines.push({ type: 'eq', text: a[i++] }); j++; }
    else if (j < m && (i === n || dp[i][j + 1] >= dp[i + 1][j])) { lines.push({ type: 'add', text: b[j++] }); added++; }
    else { lines.push({ type: 'del', text: a[i++] }); removed++; }
  }
  return { changed: true, added, removed, lines };
}

const renderDiffHtml = diff => `<div class="diff-box">${(diff.lines || []).filter(l => l.type !== 'eq').map(l => `<div class="diff-line ${l.type === 'add' ? 'diff-add' : 'diff-del'}">${l.type === 'add' ? '+ ' : '- '}${esc(l.text)}</div>`).join('') || '<div class="empty">无差异</div>'}</div>`;

// --- 3-Level Consumer Hierarchy Builder (Level 1 Macro -> Level 2 App -> Level 3 Purpose) ---
const CONSUMER_CATS = [
  { id: 'coding', label: '编程与本地工具', badge: '开发主力', match: a => a.source === 'local' || a.source === 'local_gw' },
  { id: 'biz', label: '自有业务系统 · 经 HG 网关', badge: '应用甲 / 应用乙 / 应用丙 / 电商', match: a => a.source === 'biz_app' || a.label === '电商系统' },
  { id: 'external', label: '同学外部分享 · 经 Sub2API', badge: '无需细查', match: a => Boolean(a.is_external) },
  { id: 'shared', label: '历史共享 Key 残留', badge: '旧共享通道', match: () => true }
];

function buildConsumerTree(d) {
  const agents = d?.agents || [];
  const totalTok = Math.max(1, d?.summary?.tokens || agents.reduce((s, a) => s + (a.tokens || 0), 0));
  const groups = new Map(CONSUMER_CATS.map(c => [c.id, {
    id: c.id, label: c.label, badge: c.badge,
    tokens: 0, net_tokens: 0, requests: 0, failed: 0, estimated_usd: 0, priced: 0,
    items: [], drillable: true
  }]));
  for (const ag of agents) {
    const cat = CONSUMER_CATS.find(c => c.match(ag)) || CONSUMER_CATS[3];
    const g = groups.get(cat.id);
    g.tokens += ag.tokens || 0;
    g.net_tokens += ag.net_tokens ?? ((ag.input || 0) + (ag.output || 0));
    g.requests += ag.requests || 0;
    g.failed += ag.failed || 0;
    if (ag.estimated_usd != null) { g.estimated_usd += ag.estimated_usd; g.priced += ag.priced_requests || 1; }
    g.items.push(ag);
  }
  return [...groups.values()]
    .filter(g => g.tokens > 0 || g.requests > 0)
    .map(g => ({
      ...g,
      share: Math.round((g.tokens / totalTok) * 1000) / 10,
      estimated_usd: g.priced > 0 ? g.estimated_usd : null,
      sub: `${g.items.length} 项 · ${g.items.slice(0, 3).map(x => x.label).join(' / ')}`
    }))
    .sort((a, b) => b.tokens - a.tokens);
}

// --- 2-Level Provider Hierarchy Builder (Level 1 Major Providers -> Level 2 Accounts/Models) ---
function buildProviderTop(d) {
  const provs = d?.providers || [];
  const totalTok = Math.max(1, d?.summary?.tokens || provs.reduce((s, p) => s + (p.tokens || 0), 0));
  const major = [], tail = [];
  provs.forEach((p, i) => {
    if (i < 6 || (p.share || 0) >= 1.5) major.push({ ...p, badge: p.channel_label || '', drillable: true });
    else tail.push(p);
  });
  if (tail.length === 1) {
    major.push({ ...tail[0], badge: tail[0].channel_label || '', drillable: true });
  } else if (tail.length > 1) {
    const tok = tail.reduce((s, x) => s + (x.tokens || 0), 0);
    const netTok = tail.reduce((s, x) => s + (x.net_tokens ?? ((x.input || 0) + (x.output || 0))), 0);
    const req = tail.reduce((s, x) => s + (x.requests || 0), 0);
    const usd = tail.reduce((s, x) => s + (x.estimated_usd || 0), 0);
    major.push({
      id: '__others__', label: `其他小额平台 (${tail.length})`, badge: '展开查看',
      tokens: tok, net_tokens: netTok, requests: req, share: Math.round((tok / totalTok) * 1000) / 10,
      estimated_usd: usd > 0 ? usd : null, tail, drillable: true
    });
  }
  return major;
}

// --- Hairline Row Renderer (Mercari / Plausible Style) ---
function hairlineRow({ title, sub = '', badge = '', badgeKind = '', val, share, cost, extraAction = '', attrs = '', clickable = false }) {
  const fillPct = Math.max(0, Math.min(100, Number(share) || 0));
  return `<div class="hrow ${clickable ? 'clickable' : ''}" ${attrs}>
    <span class="hrow-bg" data-width="${fillPct}"></span>
    <div class="hrow-main">
      ${clickable ? `<button type="button" class="hrow-title drill-button" ${attrs}>${esc(title)}</button>` : `<span class="hrow-title">${esc(title)}</span>`}
      ${badge ? `<span class="pill ${badgeKind}">${esc(badge)}</span>` : ''}
      ${sub ? `<span class="hrow-sub">${esc(sub)}</span>` : ''}
    </div>
    <div class="hrow-metrics">
      <span class="hrow-val">${esc(val)}</span>
      <span class="hrow-pct">${pct(share)}%</span>
      ${cost !== undefined ? `<span class="hrow-cost">${esc(cost)}</span>` : ''}
    </div>
    <div class="hrow-act">${extraAction}${clickable ? '<span aria-hidden="true">›</span>' : ''}</div>
  </div>`;
}

const sameValue = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const linesOf = text => text.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
const fieldLabels = {
  strategy: '同档策略', session_affinity: '对话锁定', session_affinity_subagents: '子代理继承',
  codex_stream_bootstrap_buffering: 'Codex 首包过载切号', force_model_prefix: '严格匹配前缀',
  request_retry: '失败重试次数', error_logs_max_files: '保留错误日志数',
  priority: '优先级', weight: '权重', prefix: '模型前缀', excluded_models: '屏蔽模型', note: '备注',
  system: '所属系统', label: '用途', kind: '类型', enabled: '状态', model: '主模型', fallbacks: '备用顺序',
  name: '名称', base_url: '接口地址', models: '模型映射'
};
const strategyLabels = { 'fill-first': '优先填满单号', 'round-robin': '均衡轮询', 'weighted-round-robin': '按权重分配' };
const kindLabels = { chat: '对话', vision: '看图', task: '后台任务', image: '生图' };
function displayField(key, value) {
  if (key === 'strategy') return strategyLabels[value] || value;
  if (key === 'kind') return kindLabels[value] || value;
  if (key === 'models') return formatChannelModels(value).replaceAll('\n', '、') || '无';
  if (key === 'base_url' && value) {
    try { return new URL(value).origin; } catch { return '已设置'; }
  }
  if (Array.isArray(value)) return value.join(' → ') || '无';
  if (typeof value === 'boolean') return value ? '开启' : '关闭';
  return value == null || value === '' ? '无' : String(value);
}
function changedFields(before, after) {
  const patch = {}, expected = {}, lines = [];
  for (const [k, value] of Object.entries(after)) {
    if (sameValue(before[k], value)) continue;
    patch[k] = value;
    expected[k] = before[k] ?? null;
    if (k === 'proxy_url') lines.push(`独立代理：${value ? '设置新地址' : '清除'}`);
    else if (k === 'headers') lines.push(`请求头变更：${[...new Set([...Object.keys(before[k] || {}), ...Object.keys(value)])].filter(name => before[k]?.[name] !== value[name]).join('、')}`);
    else {
      const from = displayField(k, before[k]), to = displayField(k, value);
      lines.push(`${fieldLabels[k] || k}：${from === to ? `${to}（内容变更）` : `${from} → ${to}`}`);
    }
  }
  return { patch, expected, lines };
}
async function confirmChanges(title, lines, danger = false) {
  if (!lines.length) { toast('没有修改'); return false; }
  return askConfirm({ eyebrow: '核对变更', title, desc: lines.join('\n'), okText: '确认应用', danger });
}

// Prefer declared modalities. An unrecognized alias is not evidence of compatibility.
function modelFit(m, kind) {
  const inputs = m?.input_modalities || [], outputs = m?.output_modalities || [];
  if (outputs.length && !outputs.includes(kind === 'image' ? 'image' : 'text')) return false;
  if (kind === 'vision' && inputs.length && !inputs.includes('image')) return false;
  if (outputs.length) return kind === 'vision' && !inputs.length ? null : true;
  const id = m?.id?.toLowerCase() || '';
  if (/(?:^|[/-])(?:gpt-image|grok-imagine-image|dall-e|imagen)(?:[.-]|$)/.test(id)) return kind === 'image';
  if (/(?:^|[/-])(?:embedding|embeddings|whisper|tts|rerank|grok-imagine-video)(?:[.-]|$)/.test(id)) return false;
  if (/(?:^|[/-])(?:gpt-\d|claude-|grok-\d|gemini-\d)/.test(id) && !/image|imagine/.test(id)) {
    if (kind === 'vision') return inputs.includes('image') || null;
    return kind !== 'image';
  }
  return null;
}
function buildModelOptionsHtml(selected, available, coolingModels, kind) {
  const list = (available || []).filter(m => m.id === selected || modelFit(m, kind) !== false);
  const exists = list.some(m => m.id === selected);
  const groups = new Map();
  for (const m of list) {
    const g = m.owned_by || 'other';
    (groups.get(g) || groups.set(g, []).get(g)).push(m);
  }
  let html = '';
  if (selected && !exists) {
    const tag = (coolingModels && coolingModels[selected]) ? '冷却中' : '未注册';
    html += `<option value="${esc(selected)}" selected>⚠ ${esc(selected)}（${tag}）</option>`;
  }
  for (const [owner, ids] of groups.entries()) {
    html += `<optgroup label="${esc(provider(owner))}">`;
    for (const m of ids) {
      const fit = modelFit(m, kind);
      html += `<option value="${esc(m.id)}" ${m.id === selected ? 'selected' : ''}>${esc(m.id)}${fit === null ? '（能力未知）' : fit ? '' : '（能力不符）'}</option>`;
    }
    html += '</optgroup>';
  }
  return html;
}

function promoteModel(slot, model) {
  const fallbacks = (slot.fallbacks || []).map(fb => fb.toLowerCase() === model.toLowerCase() ? slot.model : fb);
  return { id: slot.id, system: slot.system, label: slot.label, kind: slot.kind, enabled: slot.enabled !== false, model, fallbacks };
}

async function saveSlotChanges(slot, payload) {
  if (slot && !slot.revision) throw Error('缺少槽位版本，请刷新后重试');
  const { model, fallbacks, kind } = payload;
  if (!model || fallbacks.length > 4 || [model, ...fallbacks].some(m => /^slot\//i.test(m))) throw Error('请选择真实模型，备用最多 4 个');
  if (new Set([model, ...fallbacks].map(m => m.toLowerCase())).size !== 1 + fallbacks.length) throw Error('主备模型不能重复');
  const { id, ...fields } = payload;
  const { lines } = changedFields(slot || {}, fields);
  if (!lines.length) { toast('没有修改'); return false; }
  const swap = slot && model !== slot.model && slot.fallbacks?.some(f => f.toLowerCase() === model.toLowerCase()) && fallbacks.includes(slot.model);
  const action = !slot ? '新建槽位' : model === slot.model ? '修改槽位' : swap ? '主备互换' : '替换主模型';
  if (slot && model !== slot.model && sameValue(slot.fallbacks, fallbacks)) lines.push(`备用不变：${displayField('fallbacks', fallbacks)}`);
  const unknown = [];
  for (const name of [model, ...fallbacks]) {
    const entry = slotsData?.available_models?.find(m => m.id === name);
    const fit = modelFit(entry, kind);
    if (fit === false) throw Error(`${name} 不适用于${kindLabels[kind]}，请在详情调整主备模型`);
    if (!entry || fit === null) unknown.push(name);
  }
  if (unknown.length) lines.push(`能力未知或未登记：${unknown.join('、')}`);
  const removeLast = Boolean(slot?.fallbacks?.length && !fallbacks.length);
  if (removeLast) lines.unshift('将移除最后一个备用模型，主模型故障时无法切备。');
  if (!await confirmChanges(`${action} · ${payload.system} / ${payload.label}（${id}）`, lines, removeLast)) return false;
  await post('slots/save', { ...payload, revision: slot?.revision, ...(removeLast ? { confirm_remove_fallbacks: true } : {}) });
  return true;
}

function slotTestButtons(s) {
  const disabled = slotsProbing.has(s.id) || !s.enabled ? 'disabled' : '';
  return `<button type="button" class="ghost-btn" data-check-slot="${esc(s.id)}" ${disabled}>查目录</button>
    ${s.kind === 'image' ? '<span class="hrow-sub">不实测生图</span>' : `<button type="button" class="ghost-btn" data-probe-slot="${esc(s.id)}" ${disabled}>真实测试</button>`}`;
}

function poolButton(model, label = '查看调度') {
  if (!model || model === '-' || model === 'unknown' || /^slot\//i.test(model)) return '';
  return `<button type="button" class="text-btn pool-link" data-open-pool="${esc(model)}" aria-label="查看 ${esc(model)} 的调度候选">${esc(label)}</button>`;
}

function impactSources(row, key) {
  const items = row[key] || [];
  const extra = row[key + '_count'] - items.reduce((n, item) => n + item.requests, 0);
  return items.map(item => `${esc(item.label)} ${num(item.requests)} 条`).concat(extra > 0 ? [`其余 ${num(extra)} 条`] : []).join('、');
}

function modelImpactHtml(model) {
  if (!model) return '';
  const configured = [];
  for (const slot of slotsData?.slots || []) {
    const pos = (slot.fallbacks || []).indexOf(model);
    if (slot.model !== model && pos < 0) continue;
    const role = slot.model === model ? '主用' : `备用 ${pos + 1}`;
    configured.push(`${esc(slot.system)} · ${esc(slot.label || slot.id)}（${role}${slot.enabled === false ? '，已停用' : ''}）`);
  }
  const config = !slotsData ? (slotsError ? '配置读取失败' : '正在读取配置…')
    : (slotsError ? '刷新失败，上次配置：' : '') + (configured.join('、') || '没有同名主备槽位');
  const d = impactData;
  const r = d?.models?.find(x => x.model === model);
  const notes = [];
  if (d?.truncated) notes.push(`仅统计最近 ${num(d.scanned)} 条`);
  if (d?.unresolved) notes.push(`另有 ${num(d.unresolved)} 条缺解析模型，未归组`);
  if (d?.omitted_models) notes.push(`另有 ${num(d.omitted_models)} 个模型未列出`);
  return `<section class="model-impact" data-impact-for="${esc(model)}" aria-label="${esc(model)} 的业务依赖">
    <p><strong>槽位配置</strong> ${config}</p>
    <p><strong>近 24 小时 · 按解析模型</strong> ${r
      ? `${num(r.requests)} 条，失败 ${num(r.failed)} · 直调 ${num(r.direct_count)} · 槽位 ${num(r.slots_count)}${r.unknown ? ` · 入口未知 ${num(r.unknown)}` : ''}`
      : !d ? (impactError ? '读取失败' : '正在读取…') : '统计范围内未列出此模型'}</p>
    ${r?.direct_count ? `<p>直调应用：${impactSources(r, 'direct')}</p>` : ''}
    ${r?.slots_count ? `<p>历史槽位：${impactSources(r, 'slots')}</p>` : ''}
    ${impactError ? `<p class="warning">历史刷新失败${d ? '，显示上次结果' : ''} <button type="button" class="text-btn" data-retry-impact="1">重试</button></p>` : ''}
    ${d ? `<small>截至 ${esc(date(d.generated_at))} JST · 含失败${notes.length ? ' · ' + notes.join(' · ') : ''}</small>` : ''}
  </section>`;
}

function impactPicker() {
  const models = new Set((impactData?.models || []).map(r => r.model));
  for (const s of slotsData?.slots || []) {
    if (s.model) models.add(s.model);
    for (const fb of s.fallbacks || []) models.add(fb);
  }
  const selected = models.has(impactModel) ? impactModel : models.values().next().value;
  return `<div class="impact-picker"><div class="head-tools">
    <h2>业务依赖</h2>${models.size ? `<select id="impact-model" class="select-sm" aria-label="查看模型的业务依赖">
      ${[...models].map(m => `<option value="${esc(m)}" ${m === selected ? 'selected' : ''}>${esc(m)}</option>`).join('')}
    </select>${poolButton(selected)}` : ''}</div>
    ${modelImpactHtml(selected) || (impactError ? '历史读取失败' : impactData ? '暂无可归组的记录' : '正在读取…')}</div>`;
}

function refreshImpact() {
  if (view === 'overview' || view === 'slots') render();
  else $$('[data-impact-for]').forEach(el => { el.outerHTML = modelImpactHtml(el.dataset.impactFor); });
}

async function loadImpact(force = false) {
  if (impactLoading || (!force && impactData && Date.now() - impactData.generated_at < 60000)) return;
  impactLoading = true;
  try {
    impactData = await getApi('insights?kind=impact');
    impactError = '';
  } catch (e) {
    impactError = e.message;
  } finally {
    impactLoading = false;
    refreshImpact();
  }
}

function slotsView() {
  if (!slotsData && !slotsError) return '<div class="page-head"><h1>业务模型</h1></div><div class="empty" role="status">正在读取业务模型状态…</div>';
  if (slotsError && !slotsData) return `<div class="page-head"><h1>业务模型</h1></div><div class="warning">${esc(slotsError)} <button type="button" class="ghost-btn" id="retry-slots">重试</button></div>`;
  const d = slotsData || { summary: {}, slots: [], available_models: [] };
  const sum = d.summary || {};
  const all = d.slots || [];
  const models = d.available_models || [];
  const problems = all.filter(s => s.health === 'error' || s.health === 'warn');
  const shown = slotsFilter === 'issues' ? problems : slotsFilter === 'ok' ? all.filter(s => s.health === 'ok') : all;

  const grouped = new Map();
  for (const s of shown) {
    const sys = s.system || '未分组';
    (grouped.get(sys) || grouped.set(sys, []).get(sys)).push(s);
  }

  const req24 = sum.requests_24h || 0;
  const fail24 = sum.failed_24h || 0;
  const chFail24 = sum.channel_failed_24h ?? fail24;
  const nonCh24 = (sum.client_cancel_24h || 0) + (sum.request_rejected_24h || 0);
  const reqSub = chFail24
    ? `通道失败 ${num(chFail24)} 次${nonCh24 ? ` · 另 ${num(nonCh24)} 次取消/拒答` : ''}`
    : nonCh24
      ? `通道零失败 · 另 ${num(nonCh24)} 次取消/拒答`
      : '近 24h 零失败';
  const issueCount = (sum.error || 0) + (sum.warn || 0);

  return `
    <div class="page-head"><h1>业务模型</h1><button class="secondary" data-go="dispatch">调度试排</button></div>
    <div class="kpi-strip">
      <div class="kpi-item">
        <div class="kpi-label">已管槽位</div>
        <div class="kpi-value mono">${num(sum.total || all.length)}</div>
        <div class="kpi-sub">正常 ${num(sum.ok || 0)} · 待流量 ${num(sum.idle || 0)}</div>
      </div>
      <div class="kpi-item">
        <div class="kpi-label">异常与告警</div>
        <div class="kpi-value mono ${sum.error ? 'err' : sum.warn ? 'warn' : ''}">${num(issueCount)}</div>
        <div class="kpi-sub">${sum.error ? `${sum.error} 项异常需处理` : sum.warn ? `${sum.warn} 项需留意` : '暂无告警'}</div>
      </div>
      <div class="kpi-item">
        <div class="kpi-label">近 24h 槽位调用</div>
        <div class="kpi-value mono">${num(req24)}</div>
        <div class="kpi-sub">${esc(reqSub)}</div>
      </div>
    </div>

    ${slotsError ? `<div class="warning">刷新失败，当前为上次结果：${esc(slotsError)}</div>` : ''}
    ${d.gateway_models_error ? `<div class="warning">${esc(d.gateway_models_error)}</div>` : ''}
    ${impactPicker()}

    ${problems.length ? `<div class="slot-alert-strip ${sum.error ? '' : 'is-warn'}">
      ${problems.slice(0, 5).map(s => `<div class="slot-alert-row">
        <div>
          <span class="pill ${s.health === 'error' ? 'err' : 'warn'}">${s.health === 'error' ? '异常' : '告警'}</span>
          <strong>${esc(s.system)} · ${esc(s.label)}</strong>
          <span class="slot-alert-msg ${s.health === 'error' ? '' : 'is-warn'}">${esc(s.health_reason)}</span>
        </div>
        <div class="slot-acts">
          ${slotTestButtons(s)}
          <button type="button" class="secondary" data-edit-slot="${esc(s.id)}">查看 / 换模型</button>
        </div>
      </div>`).join('')}
    </div>` : ''}

    <div class="slot-toolbar">
      <div class="seg" role="group" aria-label="筛选槽位状态">
        <button type="button" class="seg-btn ${slotsFilter === 'all' ? 'active' : ''}" data-slot-filter="all">全部 (${all.length})</button>
        <button type="button" class="seg-btn ${slotsFilter === 'issues' ? 'active' : ''}" data-slot-filter="issues">异常 / 告警 (${problems.length})</button>
        <button type="button" class="seg-btn ${slotsFilter === 'ok' ? 'active' : ''}" data-slot-filter="ok">运行正常 (${sum.ok || 0})</button>
      </div>
      <div class="slot-acts">
        <button type="button" class="secondary" id="check-all-slots" ${slotsLoading ? 'disabled' : ''}>检查目录</button>
        <button type="button" class="secondary" id="probe-all-slots" ${slotsProbing.size ? 'disabled' : ''}>${slotsProbing.size ? '测试中…' : '批量真实测试'}</button>
        <button type="button" class="primary" id="new-slot-btn">新建槽位</button>
      </div>
    </div>

    ${shown.length === 0 ? '<div class="empty">当前筛选下没有槽位</div>' : [...grouped.entries()].map(([sys, items]) => `
      <section class="slot-group">
        <div class="slot-group-head">
          <h3 class="slot-group-title">${esc(sys)}</h3>
          <span class="slot-group-meta">${items.length} 项</span>
        </div>
        ${items.map(s => {
          const st = s.stats || {};
          const probe = s.probe?.mode === 'live_chat' ? s.probe : null;
          const missing = s.model_available === false;
          const backups = (s.fallbacks || []).map(m => poolButton(m, m)).join(' → ');
          const statusMsg = probe && s.health === 'ok' && probe.checked_at >= (st.last_at || 0)
            ? (probe.ok
              ? `实测通过 · ${probe.resolved_model || s.model}${probe.fallback_from ? '（已切备）' : ''} · ${secShort(probe.latency_ms)}`
              : `实测失败 · ${truncate(probe.error_summary, 70)}`)
            : truncate(s.health_reason || '运行正常', 72);
          const statBits = [];
          if (st.requests_1h) statBits.push(`近 1h ${num(st.requests_1h)} 次`);
          if (st.requests_24h) statBits.push(`24h ${num(st.requests_24h)} 次`);
          const chFail = st.channel_failed_24h ?? st.failed_24h ?? 0;
          const nonCh = (st.client_cancel_24h || 0) + (st.request_rejected_24h || 0);
          if (chFail) statBits.push(`通道失败 ${num(chFail)}`);
          if (nonCh) statBits.push(`取消/拒答 ${num(nonCh)}`);
          if (s.health === 'ok' && (s.fallback_hits_24h || 0) > 0) statBits.push(`24h 曾切备 ${num(s.fallback_hits_24h)}`);
          if (st.p50_latency_ms) statBits.push(`P50 ${secShort(st.p50_latency_ms)}`);
          if (st.last_at) statBits.push(`最近 ${syncAgo(st.last_at)}`);
          return `<div class="slot-row ${s.enabled ? '' : 'is-disabled'}">
            <div class="slot-ident">
              <div class="slot-title-line">
                <span class="slot-dot ${esc(s.health)}" aria-hidden="true"></span>
                <span class="slot-label">${esc(s.label)}</span>
              </div>
              <button type="button" class="slot-id-btn mono" data-copy="${esc(s.id)}" title="点击复制槽位名">${esc(s.id)}</button>
            </div>
            <div class="slot-picker">
              <select class="slot-select ${missing ? 'is-missing' : ''}" data-slot-quick-model="${esc(s.id)}" aria-label="${esc(s.system)} ${esc(s.label)} 主模型">
                ${buildModelOptionsHtml(s.model, models, d.cooling_models, s.kind)}
              </select>
              <div class="slot-pool-links">${poolButton(s.model, '主号池')} ${backups ? `备：${backups}` : '未设备用模型'}</div>
            </div>
            <div class="slot-status-col">
              <span class="slot-status-line ${esc(s.health)}">${esc(statusMsg)}</span>
              <span class="slot-stats-line">${statBits.length ? statBits.map(esc).join(' · ') : '尚未通过此槽位发起请求'}</span>
            </div>
            <div class="slot-acts">
              ${slotTestButtons(s)}
              <button type="button" class="ghost-btn" data-edit-slot="${esc(s.id)}">详情</button>
            </div>
          </div>`;
        }).join('')}
      </section>
    `).join('')}
  `;
}

function openSlotEditor(slot) {
  const s = slot || { id: 'slot/', system: '', label: '', kind: 'chat', model: '', fallbacks: [], enabled: true, stats: {} };
  const isNew = !slot;
  const models = slotsData?.available_models || [];
  const errs = s.stats?.recent_errors || [];
  const probe = s.probe?.mode === 'live_chat' ? s.probe : null;
  openDrawer(`
    <p class="eyebrow">${isNew ? '新建业务槽位' : esc(s.system)}</p>
    <h2 id="drawer-title">${isNew ? '添加统一模型槽位' : esc(s.label)}</h2>
    <form id="slot-editor-form" data-is-new="${isNew ? '1' : '0'}">
      <label class="field">槽位 ID（业务系统里填这个名字）
        <input id="sl-id" class="mono" value="${esc(s.id)}" ${isNew ? '' : 'readonly'} placeholder="slot/my-app" required>
      </label>
      <div class="two-col">
        <label class="field">所属系统
          <input id="sl-system" value="${esc(s.system)}" placeholder="如：应用甲 / 应用乙" required>
        </label>
        <label class="field">用途名称
          <input id="sl-label" value="${esc(s.label)}" placeholder="如：QQ 主对话" required>
        </label>
      </div>
      <div class="two-col">
        <label class="field">类型
          <select id="sl-kind">
            <option value="chat" ${s.kind === 'chat' ? 'selected' : ''}>对话 (chat)</option>
            <option value="vision" ${s.kind === 'vision' ? 'selected' : ''}>多模态/看图 (vision)</option>
            <option value="task" ${s.kind === 'task' ? 'selected' : ''}>后台任务 (task)</option>
            <option value="image" ${s.kind === 'image' ? 'selected' : ''}>生图 (image)</option>
          </select>
        </label>
        <label class="field">状态
          <select id="sl-enabled">
            <option value="1" ${s.enabled !== false ? 'selected' : ''}>启用</option>
            <option value="0" ${s.enabled === false ? 'selected' : ''}>停用</option>
          </select>
        </label>
      </div>
      <label class="field">主模型
        <select id="sl-model" required><option value="">请选择主模型</option>${buildModelOptionsHtml(s.model, models, slotsData?.cooling_models, s.kind)}</select>
      </label>
      <label class="field">备用模型（每行一个，主模型报错或下线时按顺序自动切换）
        <textarea id="sl-fallbacks" rows="3" class="mono" placeholder="grok-4.7&#10;claude-sonnet-5-5">${esc((s.fallbacks || []).join('\n'))}</textarea>
      </label>
      <p class="form-error" id="form-error"></p>
      <div class="actions">
        <button type="submit" class="primary">核对并保存</button>
        ${isNew ? '' : `<button type="button" class="secondary" data-copy="${esc(s.id)}">复制槽位名</button>`}
        ${isNew ? '' : `<button type="button" class="danger-btn" data-delete-slot="${esc(s.id)}">删除</button>`}
      </div>
    </form>
    ${probe ? `<div class="detail-block">
      <h4>最近一次真实测试</h4>
      <p class="slot-status-line ${probe.ok ? 'ok' : 'error'}">${probe.ok ? `通过 · 实际响应 ${esc(probe.resolved_model)}${probe.fallback_from ? `（从 ${esc(probe.fallback_from)} 切备）` : ''} · ${secShort(probe.latency_ms)}` : `失败 · ${esc(probe.error_summary)}`}</p>
      <p class="hrow-sub">${date(probe.checked_at)}</p>
    </div>` : ''}
    ${!isNew ? `<div class="detail-block">
      <h4>当前配置近期异常/取消记录（${errs.length}）</h4>
      ${errs.length ? `<div class="slot-err-list">${errs.map(er => {
        const cat = er.category || 'channel';
        const catLabel = cat === 'client_cancel' ? '调用方超时/取消' : cat === 'request_scoped' ? '请求拒答/入参错' : '通道故障';
        return `<div class="slot-err-item ${cat === 'channel' ? '' : 'is-client'}">
        <div class="slot-err-meta"><span>${date(er.timestamp_ms)}</span><span class="pill ${cat === 'channel' ? 'err' : ''}">${esc(catLabel)}</span><span>${er.status_code ? 'HTTP ' + er.status_code : '失败'}</span><span class="mono">${esc(er.resolved_model || '—')}</span></div>
        <div class="slot-err-text">${esc(er.summary)}</div>
      </div>`;
      }).join('')}</div>` : '<p class="hrow-sub">当前配置下暂无报错记录。</p>'}
    </div>` : ''}
  `, true);
  $('#slot-editor-form').original = slot;
}

async function loadSlots(force = false, silent = false) {
  if (slotsLoading) return;
  if (slotsData && !force && Date.now() - (slotsData.generated_at || 0) < 20000) return;
  slotsLoading = true;
  if (!silent && view === 'slots') render();
  try {
    slotsData = await getApi('slots');
    slotsError = '';
  } catch (e) {
    slotsError = e.message;
  } finally {
    slotsLoading = false;
    if (view === 'slots' || !silent) render();
    else {
      refreshImpact();
      const b = $('#nav-slots-badge');
      if (b && slotsData?.summary) {
        const eN = slotsData.summary.error || 0, wN = slotsData.summary.warn || 0;
        b.textContent = eN > 0 ? `${eN} 异常` : wN > 0 ? `${wN} 告警` : String(slotsData.summary.total || '');
        b.className = 'nav-badge' + (eN > 0 ? ' err' : wN > 0 ? ' warn' : '');
      }
    }
  }
}

async function checkSlotDirectory(id) {
  if (slotsProbing.has(id)) return;
  slotsProbing.add(id);
  render();
  try {
    const res = await post('slots/probe', { id, mode: 'catalog_check' });
    toast(res.ok ? `${res.resolved_model} 已登记，未发起模型请求` : `目录检查：${truncate(res.error_summary, 80)}`);
  } catch (e) {
    toast(e.message);
  } finally {
    slotsProbing.delete(id);
    render();
  }
}

async function checkAllSlotDirectories() {
  if (slotsLoading) return;
  await loadSlots(true);
  if (slotsError || slotsData?.gateway_models_error) return toast(slotsError || slotsData.gateway_models_error);
  const list = (slotsData?.slots || []).filter(s => s.enabled);
  const n = list.filter(s => s.model_available === true).length;
  toast(`主模型已登记 ${n}/${list.length} 个启用槽位，未发起模型请求`);
}

async function probeSlots(id) {
  const enabled = (slotsData?.slots || []).filter(s => s.enabled && (!id || s.id === id));
  const list = enabled.filter(s => s.kind !== 'image');
  if (!list.length) return toast('没有可实测的槽位，生图仅支持目录检查');
  if (slotsProbing.size) return toast('请等待当前检查完成');
  if (list.some(s => !s.revision)) return toast('缺少槽位版本，请刷新后重试');
  const count = list.length;
  const desc = `每个槽位向网关发 1 次真实请求，共 ${count} 次。可能消耗额度或产生费用，重试和切备可能增加上游调用。${enabled.length !== count ? `跳过 ${enabled.length - count} 个生图槽位。` : ''}\n` +
    list.map(s => `${s.system} · ${s.label}：${s.model}`).join('\n');
  if (!await askConfirm({ title: `发起 ${count} 次真实测试？`, desc, okText: `发送 ${count} 次` })) return;
  list.forEach(s => slotsProbing.add(s.id));
  render();
  const failed = [];
  try {
    for (const s of list) {
      try {
        const res = await post('slots/probe', { id: s.id, mode: 'live_chat', confirm: true, revision: s.revision });
        if (!res.ok) failed.push(`${s.label}：${truncate(res.error_summary, 48)}`);
      } catch (e) { failed.push(`${s.label}：${e.message}`); }
    }
    await loadSlots(true);
    toast(`真实测试通过 ${count - failed.length}/${count}${failed.length ? ` · ${failed[0]}` : ''}`);
  } finally {
    list.forEach(s => slotsProbing.delete(s.id));
    render();
  }
}

// --- 1. Overview (工作台) ---
function businessSummary() {
  const d = slotsData;
  const groups = ['异常', '主模型冷却', '告警', '待确认', '可用'];
  const slots = (d?.slots || []).filter(s => s.enabled && s.health !== 'disabled').map(s => {
    const cooling = s.model_available === false && Object.hasOwn(d.cooling_models || {}, s.model);
    const hasSuccess = s.stats?.last_ok_at || (s.probe?.ok && s.probe.mode === 'live_chat');
    const status = cooling ? 1 : s.health === 'error' ? 0 : s.health === 'warn' ? 2
      : s.health === 'ok' && hasSuccess && s.model_available === true && !d.gateway_models_error && !slotsError ? 4 : 3;
    return { s, status };
  }).sort((a, b) => a.status - b.status);
  const totals = [4, 1, 0, 2, 3].map(i => `${groups[i]} ${slots.filter(x => x.status === i).length}`);
  const direct = impactData?.models?.filter(x => x.direct_count).sort((a, b) => b.direct_count - a.direct_count)[0];
  return `<section>
    <div class="section-head"><h2>业务槽位 <small>· 目录与近期调用</small></h2><button type="button" class="text-btn" data-go="slots">业务依赖 →</button></div>
    ${slotsError || d?.gateway_models_error ? `<p class="hrow-sub">${slotsError ? '读取失败，槽位状态仅供参考' : '模型目录读取失败'}</p>` : ''}
    <p class="hrow-sub">${d ? totals.join(' · ') : slotsError ? '暂无槽位数据' : '正在读取…'}</p>
    ${slots.slice(0, 3).map(({ s, status }) => `<div class="desk-line">
      <div><b>${esc(s.system)} · ${esc(s.label)}</b><div class="hrow-sub">${esc(s.model)}</div></div>
      <span class="pill ${status === 0 ? 'err' : [1, 2].includes(status) ? 'warn' : ''}">${groups[status]}</span>
      ${poolButton(s.model)}</div>`).join('')}
    ${direct ? `<div class="desk-line"><div><b>${esc(direct.model)}</b><div class="hrow-sub">近 24h 直调 ${num(direct.direct_count)} 条${impactData.truncated ? ' · 部分记录' : ''}${impactError ? ' · 上次结果' : ''}</div></div>${poolButton(direct.model)}</div>` : ''}
  </section>`;
}

function recoveryTimeline(accounts) {
  const now = Date.now(), rows = [];
  let pending = 0;
  for (const a of accounts) {
    const add = (at, text) => {
      if (!Number.isFinite(at) || at <= now || at > 8640000000000000) { pending++; return; }
      rows.push({ at, text, id: a.id, name: a.note || a.label || provider(a.provider) });
    };
    for (const cd of cooldownItems(a)) {
      const at = cd.retry_at ?? (Number.isFinite(state.observed_at) && Number.isFinite(cd.remaining_seconds) ? state.observed_at + cd.remaining_seconds * 1000 : null);
      add(at, `${cooldownScope(cd)} · 最早可重试`);
    }
    if (hasCooldown(a) && !cooldownItems(a).length) pending++;
    const entry = quotaEntryFor(a.id);
    for (const w of entry?.windows || []) {
      if (a.provider === 'antigravity' && !AG_POOLS.includes(w.window)) continue;
      if (w.stale || ['stale', 'unknown'].includes(w.data_quality) || needsSignIn(a)) continue;
      const left = w.usage?.remaining_percent;
      const scope = ['feature', 'model'].includes(w.scope_type) ? `${w.scope} · ` : '';
      const at = w.reset?.next_reset_at_ms;
      if (!Number.isFinite(left) && w.availability !== 'exhausted') continue;
      if (!at && left > 0) continue;
      add(at, `${scope}${wname(w.window)} · ${Number.isFinite(left) ? `剩 ${pct(left)}%` : '已用尽'} · ${w.reset?.confidence === 'measured' ? '' : '预计'}重置`);
    }
  }
  rows.sort((a, b) => a.at - b.at);
  const line = r => `<div class="desk-line"><time class="mono" datetime="${new Date(r.at).toISOString()}">${date(r.at)}</time>
    <div><button type="button" class="text-btn" data-account="${esc(r.id)}">${esc(r.name)}</button><div class="hrow-sub">${esc(r.text)}</div></div></div>`;
  return `<section><div class="section-head"><h2>额度恢复时间线 <small>· HG / JST</small></h2></div>
    <p class="hrow-sub">按窗口列出，重置不代表整号恢复${pending ? ` · ${pending} 项时间待确认` : ''}</p>
    ${rows.slice(0, 4).map(line).join('') || '<div class="empty">暂无已知的重置或重试时间</div>'}
    ${rows.length > 4 ? `<details id="recovery-more"><summary>还有 ${rows.length - 4} 项</summary>${rows.slice(4).map(line).join('')}</details>` : ''}</section>`;
}

function quotaResultHtml() {
  return quotaResult ? `<div class="operation-result" role="status"><p>${esc(quotaResult)}</p>
    ${quotaFailures.length ? `<details id="quota-failures" ${quotaFailuresOpen ? 'open' : ''}><summary>失败账号与原因（${quotaFailures.length}）</summary>
      <ul>${quotaFailures.map(f => `<li><button class="text-btn" type="button" data-account="${esc(f.id)}">${esc(f.label)}</button> · ${esc(f.reason)}</li>`).join('')}</ul></details>` : ''}</div>` : '';
}
function overviewView() {
  const accs = activeAccounts();
  const limited = accs.filter(hasCooldown);
  const signin = accs.filter(needsSignIn);
  const broken = accs.filter(a => unavailable(a) && !needsSignIn(a));
  const overloaded = limited.filter(a => cooldownKind(a) === 'overload');
  const signals = [`HG 已启用 ${accs.length} 个账号`];
  if (signin.length) signals.push(`${signin.length} 个需重授权`);
  if (broken.length) signals.push(`${broken.length} 个不可用`);
  for (const label of ['整号冷却', '部分模型冷却', '冷却范围未知']) {
    const count = limited.filter(a => cooldownScopeLabel(a) === label).length;
    if (count) signals.push(`${count} 个${label}`);
  }
  if (overloaded.length) signals.push(`其中 ${overloaded.length} 个账号遇上游过载冷却`);
  const devs = (unifiedData?.registered_devices || []).length;
  if (devs) signals.push(`${devs} 个登记节点`);
  if (state.estimator?.available && state.estimator.monthly?.cost_usd) signals.push(`本月网关约 ${money(state.estimator.monthly.cost_usd)}`);
  const tone = broken.length || signin.length ? 'err' : limited.length ? 'warn' : '';
  const banner = `<div class="banner desk-banner ${tone}"><span>${esc(signals.join(' · '))}</span><div class="head-tools">
    ${tone ? '<button type="button" class="text-btn" data-shortcut="issues">查看异常账号</button>' : ''}
    <button type="button" class="text-btn" id="query-quotas" ${quotaBusy || quotaAccountBusy.size ? 'disabled' : ''}>${quotaBusy ? '正在查询额度…' : '查询全部额度'}</button></div></div>`;

  // Quick 7d Top Macro Summary + Live 8-Row Invocation Pulse
  const u = unifiedData;
  const cTop = u ? buildConsumerTree(u).slice(0, 4) : [];
  const pTop = u ? buildProviderTop(u).slice(0, 4) : [];
  const liveRows = (streamData?.events || []).slice(0, 8);
  const pulse = streamData?.pulse;

  return `<div class="page-head">
    <h1>工作台</h1>
    <div class="head-tools">
      <button type="button" class="secondary" data-shortcut="failures">失败请求</button>
      <button type="button" class="secondary" data-go="dispatch">调度试排</button>
      <button type="button" class="primary" id="add-account">＋ 添加账号</button>
    </div>
  </div>
  ${quotaValueSection()}
  ${banner}
  ${quotaResultHtml()}
  <div class="two-col desk-summary">${businessSummary()}${recoveryTimeline(accs)}</div>
  ${renderUnifiedQuotasSection()}
  <div class="section-head">
    <h2>最近实时调用 ${pulse?.sample_size ? `<small>· 近 ${pulse.sample_size} 次成功率 ${pulse.success_rate}%${pulse.failed ? ` · ${pulse.failed} 失败` : ''}${pulse.slow ? ` · ${pulse.slow} 慢请求` : ''}</small>` : ''}</h2>
    <button type="button" class="text-btn" data-go="stream">打开完整实时监测 →</button>
  </div>
  ${readStatus(streamError, streamLoading, streamReadAt, Boolean(streamData), 'retry-stream')}
  ${streamTableHtml(liveRows, true)}
  ${readStatus(unifiedError, unifiedLoading, unifiedData?.generated_at, Boolean(unifiedData), 'retry-insights')}
  <div class="two-col">
    <div>
      <div class="section-head">
        <h2>谁在用 · ${winLabels[unifiedWindow] || '7 天'}</h2>
        <button type="button" class="text-btn" data-go="usage-consumers">查看用量 →</button>
      </div>
      <div class="hairline-list">
        ${cTop.length ? cTop.map(g => hairlineRow({
          title: g.label, sub: g.sub, val: tokens(g.tokens), share: g.share,
          clickable: true, attrs: `data-jump-consumer="${esc(g.id)}"`
        })).join('') : `<div class="empty">${unifiedData ? '这段时间还没有用量' : esc(unifiedError || '正在读取…')}</div>`}
      </div>
    </div>
    <div>
      <div class="section-head">
        <h2>谁提供 · ${winLabels[unifiedWindow] || '7 天'}</h2>
        <button type="button" class="text-btn" data-go="usage-providers">查看用量 →</button>
      </div>
      <div class="hairline-list">
        ${pTop.length ? pTop.map(p => hairlineRow({
          title: p.label, badge: p.channel_label || '', val: tokens(p.tokens), share: p.share,
          clickable: true, attrs: `data-jump-provider="${esc(p.id)}" data-jump-plabel="${esc(p.label)}"`
        })).join('') : `<div class="empty">${unifiedData ? '这段时间还没有用量' : esc(unifiedError || '正在读取…')}</div>`}
      </div>
    </div>
  </div>`;
}

// --- 1.2 Unified Deduplicated Quota Hub (HG + Cockpit + Magpie + T3) ---
function uqSourcePill(s, isHg = false) {
  if (!s) return '';
  const st = s.state || 'never_synced';
  const cls = st === 'fresh' ? 'ok' : (st === 'stale' ? 'warn' : (st === 'error' ? 'err' : ''));
  const txt = isHg
    ? `${s.label}${s.items_count ? ` · ${s.items_count}` : ''}`
    : st === 'fresh'
      ? `${s.label} · ${syncAgo(s.collected_at_ms)}`
      : st === 'stale'
        ? `${s.label} · 已停更 (${syncAgo(s.collected_at_ms)})`
        : st === 'error'
          ? `${s.label} · 同步异常`
          : `${s.label} · 未上报`;
  return `<span class="pill ${cls}" title="${esc(s.reason || s.via || '')}">${esc(txt)}</span>`;
}

function uqWindows(item) {
  const list = item.windows || [];
  if (item.provider !== 'antigravity') return list;
  // HG's UI report only includes Gemini; other sources use explicit Gemini window IDs.
  return AG_POOLS.flatMap((key, i) => {
    const candidates = list.filter(w => w.window === (i ? 'gemini_weekly' : 'gemini_5h') ||
      (key === w.window && (w.primary_source === 'hg' || w.observations?.some(o => o.source === 'hg'))));
    const newest = candidates.filter(uqReading).sort((a, b) => (b.observed_at_ms || 0) - (a.observed_at_ms || 0))[0] || candidates[0];
    return newest ? [{ ...newest, window_label: i ? 'Gemini 每周' : 'Gemini 5 小时' }] : [];
  });
}

function uqReading(w) {
  if (!w || !w.primary_source || w.stale || (w.status && !['ok', 'low', 'exhausted'].includes(w.status))) return false;
  const sourceState = state?.unified_quotas?.sources?.[w.primary_source]?.state;
  if (sourceState && sourceState !== 'fresh') return false;
  if (w.resets_at_ms && w.resets_at_ms <= Date.now()) return false;
  return Number.isFinite(w.remaining) || Boolean(w.display && w.unit !== '%');
}

function uqValue(w) {
  if (!uqReading(w)) return ['stale', 'past_reset'].includes(w?.status) || w?.stale || (w?.resets_at_ms && w.resets_at_ms <= Date.now()) ? '已过期' : '未知';
  return w.display || `${pct(w.remaining)}${w.unit || ''}`;
}

function t3Pill(t3) {
  if (!t3) return '';
  const uq = state?.unified_quotas;
  const source = uq?.sources?.t3_pool?.state, pool = uq?.dispatch_pool?.state;
  const fresh = (source || pool) === 'fresh' && (!pool || pool === 'fresh');
  const status = t3.scheduler_state || t3.state;
  const label = status === 'ready' ? '可用' : status === 'disabled' ? '已禁用' : t3.cooldown_remaining ? `冷却 ${t3.cooldown_remaining}` : status === 'cooldown' ? '冷却中' : '未知';
  const tone = !fresh ? 'warn' : status === 'ready' ? 'ok' : status === 'disabled' ? '' : 'warn';
  return `<span class="pill ${tone}">T3 ${fresh ? '' : '上次'}${esc(label)}</span>`;
}

function uqCardPrimary(c, members) {
  const count = c.entity_count || members.length;
  if (c.is_credit_pool) return { label: '独立通道 · 余额不合计', num: `${count} 个` };
  const windows = members.flatMap(uqWindows);
  const readings = windows.filter(uqReading);
  const percents = readings.filter(w => w.unit === '%' && Number.isFinite(w.remaining));
  const limit = percents.sort((a, b) => a.remaining - b.remaining)[0];
  const unavailable = windows.length - readings.length;
  const coverage = unavailable ? ` · ${unavailable} 个窗口无有效读数` : '';
  if (limit) {
    const msg = limit.remaining <= 0 && count === 1 ? '已用尽' : `${pct(limit.remaining)}%`;
    return {
      label: `${limit.window_label} · ${count > 1 || percents.length > 1 ? '最低剩余' : '剩余'}${coverage}`,
      num: msg, width: limit.remaining, warnState: limit.remaining <= 15 ? 'err' : limit.remaining <= 35 ? 'warn' : '',
    };
  }
  const b = c.provider !== 'antigravity' && members[0]?.balances?.find(uqReading);
  if (!windows.length && b && count === 1) return { label: b.window_label, num: uqValue(b) };
  if (readings.length === 1) return { label: readings[0].window_label + coverage, num: uqValue(readings[0]) };
  return { label: readings.length ? '有效窗口 · 单位分列' + coverage : '无有效额度读数', num: readings.length ? `${readings.length} 个` : '未知' };
}

function uqWindowLines(members) {
  const groups = new Map();
  for (const w of members.flatMap(uqWindows)) {
    const key = `${w.window_label} · ${w.unit}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(w);
  }
  return [...groups.values()].map(list => {
    const good = list.filter(uqReading);
    const values = good.map(w => w.remaining).filter(Number.isFinite);
    const lo = Math.min(...values), hi = Math.max(...values);
    const val = !good.length ? uqValue(list[0]) : values.length > 1
      ? `${pct(lo)}${lo === hi ? '' : '–' + pct(hi)}${list[0].unit}` : uqValue(good[0]);
    const tail = members.length > 1 ? `${good.length}/${members.length} 有读数` : good[0]?.resets_at_ms ? relative(good[0].resets_at_ms) : '';
    return `<div class="qt-line"><span>${esc(list[0].window_label)}</span><b>${esc(val)}</b><span>${esc(tail)}</span></div>`;
  }).join('');
}

function uqMatchFilter(item) {
  if (uqFilter === 'low') {
    if (item.provider === 'antigravity') {
      const members = item.entity_ids ? state.unified_quotas.entities.filter(e => item.entity_ids.includes(e.entity_id)) : [item];
      return members.flatMap(uqWindows).some(w => !uqReading(w) || w.remaining <= 25);
    }
    return Boolean(item.is_low || item.has_issue || item.issue_count);
  }
  if (uqFilter === 't3') return Boolean(item.t3_linked || item.t3);
  if (uqFilter === 'merged') return Boolean(item.is_merged);
  return true;
}

function renderUnifiedQuotasSection() {
  const uq = state?.unified_quotas;
  if (!uq || typeof uq !== 'object') return '';
  const srcs = uq.sources || {};
  const allCards = uq.cards || [];
  const allEntities = uq.entities || [];
  const checks = (uq.cross_source_checks || []).filter(w => uqWindows({ provider: w.provider, windows: [w] }).length);
  const dp = uq.dispatch_pool || {};
  const dpProviders = dp.providers || [];
  const companions = [srcs.cockpit, srcs.magpie, srcs.t3_pool].filter(x => x?.state && x.state !== 'never_synced');
  const sourcePills = [
    uqSourcePill(srcs.hg, true),
    // Optional companions are listed only once they have reported.
    ...companions.map(x => uqSourcePill(x)),
  ].join('');

  if (!allCards.length && !dpProviders.length) {
    return `<div class="section-head">
      <h2>统一额度</h2>
      <div class="ext-source-bar">${sourcePills}</div>
    </div>
    <div class="empty">暂无订阅额度数据，点右上角添加账号。</div>`;
  }

  const cards = allCards.filter(uqMatchFilter);
  const entities = allEntities.filter(uqMatchFilter);

  const cardsHtml = cards.map(c => {
    const members = allEntities.filter(e => c.entity_ids?.includes(e.entity_id));
    const hgIds = new Set(members.map(e => e.hg_account_id).filter(Boolean));
    const cooling = (state.accounts || []).filter(a => hgIds.has(a.id) && a.enabled && hasCooldown(a));
    const prim = uqCardPrimary(c, members);
    const srcTag = (c.source_labels || []).join(' + ');
    const poolHtml = (c.pool_highlights || []).length ? `<div class="uq-pool-dots">${c.pool_highlights.map(h => {
      return `<span class="uq-pdot" data-uq-entity="${esc(h.entity_id)}">${esc(h.label)}</span>`;
    }).join('')}</div>` : '';
    const winLines = c.is_credit_pool ? '' : uqWindowLines(members);
    const balances = members.flatMap(e => {
      if (e.provider === 'antigravity') return [];
      if (c.is_credit_pool) {
        const reading = e.balances?.find(uqReading) || uqWindows(e).find(uqReading);
        return [{ label: e.display_name, display: uqValue(reading), tail: reading?.window_label || '无读数' }];
      }
      return (e.balances || []).map(b => ({ label: b.window_label, display: uqValue(b), tail: members.length > 1 ? e.display_name : syncAgo(b.observed_at_ms) }));
    });
    const balLines = balances.slice(0, c.is_credit_pool ? 4 : 2).map(b =>
      `<div class="qt-line"><span>${esc(b.label)}</span><b>${esc(b.display)}</b><span>${esc(b.tail)}</span></div>`
    ).join('');
    const badgeHtml = members.length === 1 ? t3Pill(members[0].t3) : '';
    return `<article class="quota-tile ext-tile" tabindex="0" role="button" data-uq-card="${esc(c.card_id)}" aria-label="查看 ${esc(c.provider_label)} 额度明细与治理">
      <div class="qt-head">
        <div class="qt-name">${icon(c.provider)}<span>${esc(c.provider_label)}</span>${c.plan ? `<span class="pill">${esc(c.plan)}</span>` : ''}</div>
        ${badgeHtml}
      </div>
      <div>
        <div class="qt-sub">HG 接入 ${hgIds.size} · 有冷却 ${cooling.length} · 跨源实体 ${num(c.entity_count)}</div>
        <div class="qt-sub">${esc(prim.label)}</div>
        <div class="qt-num">${esc(prim.num)}</div>
      </div>
      ${Number.isFinite(prim.width) ? `<div class="meter-bar"><span class="meter-fill ${prim.warnState}" data-width="${prim.width}"></span></div>` : ''}
      ${poolHtml}
      <div class="qt-rows">
        ${winLines}${balLines}
        <div class="ext-src-line"><span class="ext-src-text">${esc(srcTag)}</span><span class="ext-detail-link">明细 ↗</span></div>
      </div>
    </article>`;
  }).join('') || '<div class="empty">当前筛选条件下无匹配服务</div>';

  const tableHtml = `<div class="hairline-list uq-table">
    <div class="uq-trow uq-thead">
      <span>规范化账号（别名 / 席位）</span>
      <span class="uq-col-hide">主窗口</span>
      <span class="uq-col-hide">次窗口 / 余额</span>
      <span>状态 / T3</span>
      <span class="uq-col-hide">来源</span>
    </div>
    ${entities.map(e => {
      const wins = uqWindows(e);
      const [w0, w1] = wins;
      const b0 = (e.balances || [])[0];
      const winText = w => `${w.window_label} ${uqValue(w)}`;
      const w0Txt = w0 ? winText(w0) : (e.channel_status ? '已登记' : '—');
      const w1Txt = w1 ? winText(w1) : (b0 ? winText(b0) : '—');
      const valid = wins.filter(uqReading);
      const limited = valid.find(w => w.status === 'exhausted' || w.remaining === 0);
      const stPill = (wins.some(w => ['auth_error', 'source_error', 'error'].includes(w.status))
        ? '<span class="pill err">读数异常</span>'
        : limited ? `<span class="pill warn">${esc(limited.window_label)}用尽</span>`
        : valid.length < wins.length ? '<span class="pill warn">过期或未知</span>'
        : valid.some(w => w.status === 'low') ? '<span class="pill warn">偏低</span>'
        : valid.length || uqReading(b0) ? '<span class="pill">有读数</span>' : '<span class="pill">额度未知</span>') + t3Pill(e.t3);
      const subMeta = [e.provider_label, e.plan, e.account_label && e.account_label !== e.display_name ? e.account_label : ''].filter(Boolean).join(' · ');
      return `<div class="uq-trow clickable" tabindex="0" role="button" data-uq-entity="${esc(e.entity_id)}">
        <div class="uq-acct-cell">
          <b>${esc(e.display_name)}</b>
          <span class="muted">${esc(subMeta)}</span>
        </div>
        <div class="mono uq-col-hide">${esc(w0Txt)}</div>
        <div class="mono uq-col-hide">${esc(w1Txt)}</div>
        <div>${stPill}</div>
        <div class="muted uq-col-hide">${esc((e.source_labels || []).join('+'))}</div>
      </div>`;
    }).join('') || '<div class="empty">当前筛选条件下无匹配账号</div>'}
  </div>`;

  const reconStrip = checks.length ? `<div class="ext-recon-strip">
    <span class="muted">跨源去重对账：</span>
    ${checks.map(c => {
      const cls = c.reconciliation === 'consistent' ? 'ok' : (c.reconciliation === 'diverged_by_sample_time' ? 'warn' : 'err');
      const short = c.reconciliation === 'consistent'
        ? `${c.provider_label} ${c.window_label} 一致 ${pct(c.remaining)}%`
        : `${c.provider_label} ${c.window_label} ${c.note || `${pct(c.remaining)}%`}`;
      return `<span class="pill ${cls}">${esc(short)}</span>`;
    }).join('')}
  </div>` : '';

  const t3Html = dpProviders.length ? `<div class="ext-t3-wrap">
    <div class="section-head">
      <h2>T3 调度池 <small>· 调度冷却态（≠ 上游余额）${dp.profile ? ` · profile: ${esc(dp.profile)}` : ''}</small></h2>
      ${uqSourcePill(srcs.t3_pool)}
    </div>
    <div class="hairline-list">
      ${dpProviders.map(tp => {
        const linked = allEntities.find(e => e.entity_id === tp.linked_entity_id);
        const upWins = uqWindows({ provider: linked?.provider || tp.provider, windows: tp.upstream_windows }).filter(uqReading).map(w => `${w.window_label} ${uqValue(w)}`).join(' · ');
        const rightText = tp.upstream_quota_proven && upWins
          ? `${tp.linked_account_label ? tp.linked_account_label + ' · ' : ''}${upWins}`
          : '无有效上游额度读数';
        const subHint = dp.state !== 'fresh' ? '调度状态不是实时数据' : tp.scheduler_state === 'disabled' ? '策略禁用不等于上游耗尽' : '';
        const clickAttr = tp.linked_entity_id ? `data-uq-entity="${esc(tp.linked_entity_id)}"` : '';
        return `<div class="hrow ext-t3-row ${clickAttr ? 'clickable' : ''}" ${clickAttr}>
          <div class="hrow-main">
            <div class="hrow-title">
              <span>${esc(tp.label || tp.provider)}</span>
              ${tp.model ? `<span class="pill mono">${esc(tp.model)}</span>` : ''}
              ${t3Pill(tp)}
            </div>
            ${subHint ? `<div class="hrow-sub">${esc(subHint)}</div>` : ''}
          </div>
          <div class="hrow-right">
            <span class="${tp.upstream_quota_proven ? 'mono' : 'muted'}">${esc(rightText)}</span>
          </div>
        </div>`;
      }).join('')}
    </div>
  </div>` : '';

  return `<div class="section-head uq-top-head">
    <div class="uq-title-group">
      <h2>统一额度</h2>
      <div class="ext-source-bar">${sourcePills}</div>
    </div>
    <div class="seg" role="tablist" aria-label="额度视图切换">
      <button type="button" class="seg-btn ${uqMode === 'cards' ? 'active' : ''}" data-uq-mode="cards">服务卡片 (${allCards.length})</button>
      <button type="button" class="seg-btn ${uqMode === 'table' ? 'active' : ''}" data-uq-mode="table">全号明细 (${allEntities.length})</button>
    </div>
  </div>
  <div class="uq-toolbar">
    <div class="chips">
      <button type="button" class="chip ${uqFilter === 'all' ? 'active' : ''}" data-uq-filter="all">全部</button>
      <button type="button" class="chip ${uqFilter === 'low' ? 'active' : ''}" data-uq-filter="low">快见底 / 异常</button>
      ${dpProviders.length ? `<button type="button" class="chip ${uqFilter === 't3' ? 'active' : ''}" data-uq-filter="t3">T3 派活</button>` : ''}
      ${companions.length ? `<button type="button" class="chip ${uqFilter === 'merged' ? 'active' : ''}" data-uq-filter="merged">多源合体</button>` : ''}
    </div>
    ${reconStrip}
  </div>
  ${uqMode === 'cards' ? `<div class="quota-grid">${cardsHtml}</div>` : tableHtml}
  ${t3Html}`;
}

function openUnifiedQuotaDrawer(cardId, focusEntityId = '') {
  const uq = state?.unified_quotas;
  if (!uq) return;
  const allEntities = uq.entities || [];
  let list = [];
  let title = '';
  let subtitle = '';
  if (focusEntityId) {
    const focus = allEntities.find(e => e.entity_id === focusEntityId);
    if (!focus) return;
    uqDrawerTarget = `entity:${focusEntityId}`;
    const card = (uq.cards || []).find(c => (c.entity_ids || []).includes(focusEntityId));
    list = card ? [focus, ...allEntities.filter(e => (card.entity_ids || []).includes(e.entity_id) && e.entity_id !== focusEntityId)] : [focus];
    title = `${focus.provider_label} · ${focus.display_name}`;
    subtitle = `规范实体 ${focus.entity_id} · 可原地修改别名或合并同服务商来源`;
  } else {
    const card = (uq.cards || []).find(c => c.card_id === cardId);
    if (!card) return;
    uqDrawerTarget = `card:${cardId}`;
    list = allEntities.filter(e => (card.entity_ids || []).includes(e.entity_id));
    title = card.provider_label;
    subtitle = `${list.length} 个规范实体 · 来源：${(card.source_labels || []).join(' + ')} · 绝不跨源累加`;
  }

  const acctBlocks = list.map(e => {
    const sameProvPeers = allEntities.filter(x => x.provider === e.provider && x.entity_id !== e.entity_id);
    const wins = uqWindows(e).map(w => {
      const val = uqValue(w);
      const tone = !uqReading(w) ? '' : w.status === 'ok' ? 'ok' : (w.status === 'low' ? 'warn' : 'err');
      const burn = uqReading(w) && w.burn_estimate?.hours_left ? ` · 约 ${w.burn_estimate.hours_left} 小时耗尽` : '';
      const obsDetail = (w.observations || []).length >= 2
        ? `<div class="hrow-sub">多源证据：${w.observations.map(o => `${esc(o.source_label)} ${esc(o.usable && o.remaining != null ? `${pct(o.remaining)}${o.unit}` : (o.reason || o.status))} (${esc(syncAgo(o.observed_at_ms))})`).join(' · ')}</div>`
        : '';
      const note = w.reconciliation_note || w.reason || '';
      return `<div class="quota-win-item">
        <div class="quota-win-top">
          <span><strong>${esc(w.window_label)}</strong> ${tone ? `<span class="pill ${tone}">${esc(w.status)}</span>` : ''}</span>
          <span class="mono"><b>${esc(val)}</b></span>
        </div>
        <div class="quota-win-meta">
          <span>重置：${esc(w.resets_at_ms ? `${relative(w.resets_at_ms)} · ${date(w.resets_at_ms)}` : '无重置时间')}${esc(burn)}</span>
          <span>采样：${esc(syncAgo(w.observed_at_ms))}${w.primary_source_label ? ` (${esc(w.primary_source_label)})` : ''}</span>
        </div>
        ${obsDetail}
        ${note ? `<div class="hrow-sub">${esc(note)}</div>` : ''}
      </div>`;
    }).join('');

    const bals = (e.balances || []).map(b => `<div class="detail-line">
      <span>${esc(b.window_label)}</span>
      <span class="mono">${esc(uqReading(b) ? uqValue(b) : b.reason || uqValue(b))}</span>
    </div>`).join('');

    const nativeHtml = (e.native_keys || []).map(nk => {
      const canUnmerge = (e.native_keys || []).length > 1 || nk.match_kind === 'manual_bind';
      return `<span class="pill">${esc(nk.source_label)}${nk.label ? ` · ${esc(nk.label)}` : ''}${canUnmerge ? ` <button type="button" class="text-btn uq-inline-act" data-uq-unmerge-src="${esc(nk.source)}" data-uq-unmerge-key="${esc(nk.source_native_key)}">拆分</button>` : ''}</span>`;
    }).join('');

    const mergeFormHtml = sameProvPeers.length ? `<form class="uq-gov-row uq-merge-form" data-src-entity="${esc(e.entity_id)}" data-native-keys="${esc(JSON.stringify(e.native_keys || []))}">
      <select class="uq-select" name="target_entity_id" aria-label="合并到同服务商目标实体">
        <option value="">合并到同服务商另一个实体…</option>
        ${sameProvPeers.map(p => `<option value="${esc(p.entity_id)}">${esc(p.display_name)}${p.seat_key ? ` (${esc(p.seat_key)})` : ''} [${esc((p.source_labels || []).join('+'))}]</option>`).join('')}
      </select>
      <button type="submit" class="secondary">合并</button>
    </form>` : '';

    const hgAcc = e.hg_account_id ? (state?.accounts || []).find(a => a.id === e.hg_account_id) : null;
    const grantBtn = hgAcc && supportsResetGrant(hgAcc)
      ? `<button type="button" class="text-btn" data-open-grants="${esc(hgAcc.id)}">重置卡 ↗</button>`
      : '';

    return `<div class="sub-panel">
      <div class="form-section-head">
        <h3>${esc(e.display_name)}${e.plan ? ` <span class="pill">${esc(e.plan)}</span>` : ''} ${t3Pill(e.t3)}</h3>
        ${grantBtn}
      </div>
      <div class="hrow-sub mono">${esc(e.entity_id)}${e.account_label && e.account_label !== e.display_name ? ` · ${esc(e.account_label)}` : ''}</div>
      <div class="ext-source-bar uq-native-bar">${nativeHtml}</div>
      <form class="uq-gov-row uq-alias-form" data-entity-id="${esc(e.entity_id)}" data-provider="${esc(e.provider)}">
        <input type="text" name="display_alias" value="${esc(e.display_alias || '')}" placeholder="设置易读别名（如 demo1 / 主力席位）" maxlength="48" />
        <button type="submit" class="secondary">保存别名</button>
      </form>
      ${mergeFormHtml}
      ${e.channel_status ? '<div class="hrow-sub">通道已登记，未验证连通性</div>' : ''}
      ${hgAcc ? accountRequestsButton(hgAcc.id) : ''}
      ${bals ? `<div class="detail-list">${bals}</div>` : ''}
      ${wins ? `<div class="quota-win-list">${wins}</div>` : ''}
    </div>`;
  }).join('');

  openDrawer(`<p class="eyebrow">统一额度实体与治理</p>
    <h2 id="drawer-title">${esc(title)}</h2>
    <p class="hrow-sub">${esc(subtitle)}</p>
    ${acctBlocks}`);
}

function reopenUqDrawerIfOpen() {
  if (!$('#drawer')?.open || !uqDrawerTarget) return;
  if (uqDrawerTarget.startsWith('entity:')) openUnifiedQuotaDrawer('', uqDrawerTarget.slice(7));
  else if (uqDrawerTarget.startsWith('card:')) openUnifiedQuotaDrawer(uqDrawerTarget.slice(5));
}

// --- 1.5 Live Stream View (实时监测 · Magpie 风格高密度掌控台) ---
function decisionLabel(d) {
  if (!d) return '当时原因未记录';
  const changes = [];
  if (d.model_fallback) changes.push('改走备用模型');
  if (d.account_switch) changes.push('同模型换号');
  return changes.join(' · ') || (d.reason === 'pinned' ? '指定账号' : '按策略选中');
}

function decisionHtml(d) {
  if (!d) return '<p class="hrow-sub">当时原因未记录</p>';
  const strategy = strategyLabels[d.strategy] || ({ custom: '自定义', plugin: '插件', 'antigravity-credits': 'Antigravity 点数' })[d.strategy] || d.strategy;
  return `<div class="detail-list">
    ${[['调度结果', decisionLabel(d)], ['当时策略', strategy], ['优先级 / 权重', `P${d.priority} / ${d.weight}`],
      ['会话亲和', d.session_affinity ? '开启' : '关闭'], ['调度参数指纹', d.config_tag]]
      .map(([k, v]) => `<div class="detail-line"><span>${k}</span><span>${esc(v)}</span></div>`).join('')}
  </div>`;
}

function accountQuotaButton(id) {
  if (!id || !state.accounts.some(a => a.id === id)) return '';
  return `<button type="button" class="text-btn" data-account="${esc(id)}" aria-haspopup="dialog">查看账号额度</button>`;
}

function accountRequestsButton(id, resolved = '') {
  if (!id) return '';
  return `<button type="button" class="text-btn" data-account-requests="${esc(id)}" data-resolved="${esc(resolved)}">${resolved ? '同账号 · 同解析模型' : '查看此账号请求'}</button>`;
}

function streamTableHtml(events, compactMode = false) {
  if (!events.length) return `<div class="stream-wrap"><div class="empty">${streamError && !streamData ? '未能取得调用记录' : streamLoading || !streamData ? '读取实时调用流…' : streamData.coverage?.counts_are_partial || streamData.coverage?.truncated ? '此扫描片段暂无匹配记录，不能确认完整历史无记录' : '当前筛选条件下暂无调用记录'}</div></div>`;
  return `<div class="stream-wrap" tabindex="0" role="region" aria-label="全平台实时调用监测流">
    <table class="stream-table">
      <thead><tr>
        <th>时间</th>
        <th>来源 / 业务</th>
        <th>供应商 · 账号</th>
        <th>实际模型</th>
        <th class="num">输入</th>
        <th class="num">输出</th>
        <th class="num">缓存命中</th>
        <th class="num">费用</th>
        <th class="num">首字</th>
        <th class="num">耗时</th>
        <th class="num">速度</th>
        <th>状态</th>
      </tr></thead>
      <tbody>
        ${events.map((e, i) => {
          const dur = e.duration_ms;
          const durCls = dur == null ? '' : dur >= 30000 ? 's-dur-slow' : dur >= 10000 ? 's-dur-warn' : 's-dur-ok';
          const cacheLow = e.input_total >= 8000 && e.cache_hit_rate != null && e.cache_hit_rate < 50;
          const acctShow = e.account && !e.account.includes('· 本机直连') && !e.account.includes('· 反代池')
            ? `${e.provider} · ${truncate(e.account, 24)}`
            : `${e.provider}${e.channel === 'local' ? ' · 本地' : ' · 反代'}`;
          return `<tr class="${e.failed ? 'is-fail' : ''}" data-stream-idx="${i}" data-stream-compact="${compactMode ? '1' : '0'}">
            <td class="s-time"><button type="button" class="text-btn" data-stream-idx="${i}" data-stream-compact="${compactMode ? '1' : '0'}" aria-label="查看 ${esc(clockSec(e.ts_ms))} 调用详情">${esc(clockSec(e.ts_ms))}</button></td>
            <td>
              <span class="s-agent">${esc(truncate(e.agent, 18))}</span>
              ${e.purpose ? `<span class="s-purpose">${esc(truncate(e.purpose, 14))}</span>` : ''}
              <span class="s-dev">${esc(truncate(e.device, 12))}</span>
            </td>
            <td class="muted">${esc(acctShow)}</td>
            <td class="s-model">${esc(truncate(e.model, 26))}${e.channel === 'gateway' && e.decision
              ? `<div class="hrow-sub">P${esc(e.decision.priority)} · ${esc(decisionLabel(e.decision))}</div>` : ''}</td>
            <td class="num">${tokShort(e.input_total)}</td>
            <td class="num">${tokShort(e.output)}</td>
            <td class="num ${cacheLow ? 's-cache-low' : ''}">${e.cache_hit_rate != null ? e.cache_hit_rate.toFixed(1) + '%' : '—'}</td>
            <td class="num s-cost">${usdMicro(e.cost_usd)}</td>
            <td class="num muted">${secShort(e.ttft_ms)}</td>
            <td class="num ${durCls}">${secShort(dur)}</td>
            <td class="num muted">${e.tok_per_sec ? `${Math.round(e.tok_per_sec)} tok/s` : '—'}</td>
            <td class="${e.failed ? 's-status-err' : 's-status-ok'}"><i class="dot ${e.failed ? 'err' : ''}"></i>${e.failed ? `失败${e.status_code ? ' ' + esc(e.status_code) : ''}` : '成功'}</td>
          </tr>`;
        }).join('')}
      </tbody>
    </table>
  </div>`;
}

function readStatus(error, busy, at, hasData, retryId) {
  if (error) return `<div class="read-status warning" role="status"><span>${esc(error)}${hasData ? ' · 显示上次结果' : ' · 尚无结果'}${at ? '（' + esc(clockSec(at)) + ' JST）' : ''}</span><button class="text-btn" type="button" id="${retryId}">重试</button></div>`;
  if (at && hasData) return `<p class="read-status muted">读取于 ${esc(clockSec(at))} JST${busy ? ' · 正在刷新…' : ''}</p>`;
  return '';
}
function streamView() {
  const d = streamData || { events: [], pulse: {}, devices: [], total: 0 };
  const p = d.pulse || {};
  const hasIssue = (p.failed || 0) > 0 || (p.slow || 0) >= 5;
  const coverage = d.coverage;
  const partial = Boolean(coverage?.counts_are_partial || coverage?.truncated || coverage?.unread_sources?.length);
  const historical = Boolean(streamBefore || streamPage > 0);

  return `<div class="page-head">
    <h1>实时监测</h1>
    <div class="head-tools">
      <button type="button" class="live-pill" id="toggle-stream-live" aria-pressed="${streamLive && !historical}" ${historical ? 'disabled title="回到最新即可自动刷新"' : ''}><i class="dot ${streamLive && !historical ? '' : 'warn'}"></i>${historical ? '历史片段 · 刷新暂停' : streamLive ? '自动刷新 (10s)' : '已暂停刷新'}</button>
      <button type="button" class="secondary" id="refresh-stream" ${streamLoading ? 'disabled' : ''}>${streamLoading ? '刷新中…' : '立即刷新'}</button>
    </div>
  </div>
  <div class="pulse-bar">
    <div class="pulse-metrics">
      <span><i class="dot ${hasIssue ? 'warn' : ''}"></i>所选来源最近 ${p.sample_size ?? '—'} 次调用（异常/搜索筛选前）</span>
      <span>成功率 <b>${Number.isFinite(p.success_rate) && p.sample_size > 0 ? pct(p.success_rate) + '%' : '—'}</b></span>
      <span>失败 <b class="${p.failed ? 's-status-err' : ''}">${p.failed ?? '—'}</b></span>
      <span>慢请求 ≥30s <b class="${p.slow ? 's-dur-warn' : ''}">${p.slow ?? '—'}</b></span>
      <span>P95 耗时 <b>${secShort(p.p95_duration_ms)}</b></span>
      <span>平均缓存命中 <b>${p.avg_cache_hit_rate != null ? p.avg_cache_hit_rate + '%' : '—'}</b></span>
      <span>中位速度 <b>${p.median_tok_per_sec ? Math.round(p.median_tok_per_sec) + ' tok/s' : '—'}</b></span>
    </div>
    <small class="muted">${d.query_ms ? d.query_ms + 'ms' : ''}</small>
  </div>
  <div class="pulse-filters">
    <div class="seg" role="group" aria-label="异常与来源过滤">
      ${[
        ['all', '全部'],
        ['failed', `失败 (${p.failed ?? '—'})`],
        ['slow', `慢请求 (${p.slow ?? '—'})`],
        ['low_cache', `低缓存 (${p.low_cache ?? '—'})`],
        ['low_speed', `慢速 (${p.low_speed ?? '—'})`],
        ['gateway', '仅网关实时'],
        ['local', '仅本地会话']
      ].map(([id, lb]) => `<button type="button" class="seg-btn ${streamFilter === id ? 'active' : ''}" data-sfilter="${id}" aria-pressed="${streamFilter === id}">${lb}</button>`).join('')}
    </div>
    <div class="head-tools">
      <select class="select-sm" id="stream-device" aria-label="按设备筛选">
        <option value="">全部设备</option>
        ${streamDevices.map(dv => `<option value="${esc(dv.id)}" ${streamDevice === dv.id ? 'selected' : ''}>${esc(dv.label)}</option>`).join('')}
      </select>
      <select class="select-sm" id="stream-provider" aria-label="按平台筛选">
        <option value="">全部供给平台</option>
        ${[['antigravity', 'Antigravity'], ['chatgpt', 'ChatGPT'], ['claude', 'Claude'], ['cursor', 'Cursor'], ['xai', 'xAI (Grok)'], ['vertex', 'Google Vertex'], ['deepseek', 'DeepSeek']].map(([k, lb]) => `<option value="${k}" ${streamProvider === k ? 'selected' : ''}>${lb}</option>`).join('')}
      </select>
      <input class="search-sm" id="stream-search" type="search" aria-label="搜索调用记录" placeholder="搜索模型、业务、账号…" value="${esc(streamQ)}" autocorrect="off" autocapitalize="none" spellcheck="false">
      ${streamFilter !== 'all' || streamDevice || streamProvider || streamQ ? '<button type="button" class="text-btn" id="reset-stream">清除筛选</button>' : ''}
    </div>
  </div>
  ${readStatus(streamError, streamLoading, streamReadAt, Boolean(streamData), 'retry-stream')}
  ${partial ? `<div class="read-status warning stream-coverage" role="status"><span>当前仅统计已扫描片段；匹配数量不是完整历史总数。${coverage?.unread_sources?.length ? '部分来源读取失败。' : ''}</span><button class="text-btn" data-go="requests" type="button">网关历史请求 →</button></div>` : ''}
  ${streamTableHtml(d.events || [], false)}
  <div class="pagination">
    <button type="button" class="secondary" id="stream-prev" ${streamPage <= 0 ? 'disabled' : ''}>上一页</button>
    <span>片段 ${streamPreviousSlices.length+1} · 第 ${streamPage + 1} 页 · ${partial ? '片段内匹配' : '匹配'} ${streamData ? num(d.total) + ' 条' : '待确认'}</span>
    <button type="button" class="secondary" id="stream-next" ${!d.has_more ? 'disabled' : ''}>下一页</button>
  </div>
  ${streamPreviousSlices.length || coverage?.next_before ? `<div class="pagination stream-slice-nav">
    <button type="button" class="secondary" id="stream-head" ${!streamBefore && streamPage === 0 ? 'disabled' : ''}>回到最新</button>
    <button type="button" class="secondary" id="stream-newer" ${!streamPreviousSlices.length ? 'disabled' : ''}>较新片段</button>
    <button type="button" class="secondary" id="stream-older" ${!coverage?.next_before ? 'disabled' : ''}>搜索更早记录</button>
  </div>` : ''}`;
}

function streamDetail(idx, isCompact = false) {
  const list = isCompact ? (streamData?.events || []).slice(0, 8) : (streamData?.events || []);
  const e = list[idx];
  if (!e) return;
  openDrawer(`<p class="eyebrow">调用诊断详情</p>
    <h2 id="drawer-title">${esc(e.model)}</h2>
    <p class="hrow-sub">${esc(date(e.ts_ms))} (${esc(clockSec(e.ts_ms))}) · ${esc(e.agent)}${e.purpose ? ' · ' + esc(e.purpose) : ''}</p>
    ${e.failed ? `<div class="banner err"><span>状态：失败${e.status_code ? ` (HTTP ${esc(e.status_code)})` : ''}${e.fail_summary ? ` · ${esc(e.fail_summary)}` : ''}</span></div>` : ''}
    ${e.channel === 'gateway' ? decisionHtml(e.decision) + accountQuotaButton(e.account_id) + accountRequestsButton(e.account_id) : ''}
    <div class="detail-list">
      ${[
        ['来源设备 / 通道', `${e.device} (${e.channel === 'gateway' ? 'HG 网关实时' : '本地会话同步'})`],
        ...(e.client_ua ? [['客户端标识 / UA', e.client_ua]] : []),
        ['供给平台 / 账号', `${e.provider} · ${e.account}`],
        ['请求 → 归一化模型', `${e.requested_model || '未记录'} → ${e.model}`],
        ['总输入 / 净输入', `${num(e.input_total)} / ${num(e.net_input ?? ((e.uncached_input || 0) + (e.cache_write || 0)))}`],
        ['缓存读 / 缓存写 / 命中率', `${num(e.cache_read)} / ${num(e.cache_write)} (${e.cache_hit_rate != null ? e.cache_hit_rate + '%' : '—'})`],
        ['输出 / 思考 Token', `${num(e.output)} / ${num(e.reasoning)}`],
        ['首字耗时 / 总耗时', `${secShort(e.ttft_ms)} / ${secShort(e.duration_ms)}`],
        ['生成速度', e.tok_per_sec ? `${e.tok_per_sec} token/秒` : '—'],
        ['估算费用', usdMicro(e.cost_usd)]
      ].map(([k, v]) => `<div class="detail-line"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('')}
    </div>`, false);
}

// --- 2. Consumers View (谁在用 · 三级交互钻取) ---
function getConsumerLevelData(d) {
  const tree = buildConsumerTree(d);
  if (!cDrill.catId) {
    return { level: 1, title: '全部消耗', nodes: tree };
  }
  const cat = tree.find(g => g.id === cDrill.catId);
  if (!cat) { cDrill = { catId: '', appId: '' }; return { level: 1, title: '全部消耗', nodes: tree }; }
  if (!cDrill.appId) {
    const parentTok = Math.max(1, cat.tokens);
    const nodes = cat.items.map(ag => ({
      ...ag,
      share: Math.round(((ag.tokens || 0) / parentTok) * 1000) / 10,
      badge: ag.is_external ? '同学共享' : ag.source === 'biz_app' ? '业务系统' : '',
      drillable: !ag.is_external && Array.isArray(ag.sub_tasks) && ag.sub_tasks.length > 0
    }));
    return { level: 2, cat, title: cat.label, nodes };
  }
  const app = cat.items.find(a => a.id === cDrill.appId);
  if (!app || !app.sub_tasks?.length) {
    cDrill.appId = '';
    return getConsumerLevelData(d);
  }
  const nodes = app.sub_tasks.map((st, idx) => ({
    id: `st:${idx}`, label: st.label, tokens: st.tokens, net_tokens: st.net_tokens, requests: st.requests,
    input: st.input, output: st.output, cache_read: st.cache_read, cache_write: st.cache_write,
    estimated_usd: st.estimated_usd, share: st.share,
    sub: `${num(st.requests)} 次 · 净入 ${tokens(st.input)} / 出 ${tokens(st.output)}${st.cache_read ? ` / 缓 ${tokens(st.cache_read)}` : ''}`,
    drillable: false
  }));
  return { level: 3, cat, app, title: app.label, nodes };
}


const KU_PALETTE = ['#46637f', '#4c756a', '#a87c4f', '#9e5c5c', '#6e6087', '#4b7485', '#6b6d6b', '#8f6b53'];
const KU_WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日'];
const KU_WEEKDAYS_FULL = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function kuFormatBucketLabel(d, bucket) {
  if (d?.bucket_mode === 'hour') {
    const dt = new Date(Number(bucket));
    if (!Number.isNaN(dt.getTime())) {
      return dt.toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Tokyo', hour: '2-digit', minute: '2-digit' });
    }
  }
  return String(bucket || '');
}

function kuMinibarsHtml(d, metricKey) {
  const raw = (d?.series || []).slice(-14);
  if (raw.length < 2) return '';
  const vals = raw.map(s => metricKey === 'cost' ? Number(s.estimated_usd || 0) : metricKey === 'requests' ? Number(s.requests || 0) : Number(s.tokens || 0));
  const max = Math.max(1e-9, ...vals);
  return `<div class="ku-minibars" aria-hidden="true">${vals.map((v, i) => {
    const h = v > 0 ? Math.max(10, Math.round((v / max) * 100)) : 8;
    const lbl = kuFormatBucketLabel(d, raw[i].bucket);
    const valText = metricKey === 'cost' ? money(v) : metricKey === 'requests' ? `${num(v)} 次` : tokens(v);
    return `<span class="ku-minibar ${i === vals.length - 1 ? 'is-last' : ''}" data-height="${h}" data-tip="${esc(lbl)} · ${esc(valText)}"></span>`;
  }).join('')}</div>`;
}

function kuCacheMixHtml(x) {
  const inU = Math.max(0, Number(x.uncached_input ?? Math.max(0, (x.input || 0) - (x.cache_write || 0))) || 0);
  const cw = Math.max(0, Number(x.cache_write || 0));
  const cr = Math.max(0, Number(x.cache_read || 0));
  const out = Math.max(0, Number(x.output || 0));
  const tot = Math.max(1, inU + cw + cr + out);
  const segs = [
    ['in', '未缓存输入', inU],
    ['cw', '缓存写入', cw],
    ['cr', '缓存读取', cr],
    ['out', '有效输出', out]
  ].filter(([, , v]) => v > 0);
  if (!segs.length) return '';
  return `<div class="ku-mix" role="img" aria-label="Token 构成比例">${segs.map(([k, name, v]) => {
    const pctW = Math.max(4, Math.round((v / tot) * 100));
    return `<span class="ku-mix-seg" data-mix="${k}" data-width="${pctW}" data-tip="${esc(name)}：${esc(tokens(v))} (${((v / tot) * 100).toFixed(1)}%)"></span>`;
  }).join('')}</div>`;
}

function kuFilterChipsHtml() {
  const chips = [];
  if (unifiedScope.startsWith('device:') && view === 'usage-consumers') {
    const devId = unifiedScope.slice(7);
    const devMeta = (unifiedData?.registered_devices || []).find(x => x.device_id === devId);
    chips.push({ kind: 'device', label: '设备', value: devMeta?.display_name || devId, mono: false });
  }
  if (view === 'usage-providers' && unifiedProvider) chips.push({ kind: 'provider', label: '供给', value: provider(unifiedProvider), mono: false });
  if (uFilters.model) chips.push({ kind: 'model', label: '模型', value: uFilters.model, mono: true });
  if (uFilters.project) chips.push({ kind: 'project', label: '项目', value: uFilters.project, mono: false });
  if (uFilters.agent) chips.push({ kind: 'agent', label: '工具', value: uFilters.agent, mono: false });
  if (!chips.length) return '';
  return `<div class="ku-drill" aria-label="当前下钻筛选">
    ${chips.map(c => `<button type="button" class="ku-chip" data-ku-clear="${esc(c.kind)}" title="移除「${esc(c.value)}」筛选">
      <span class="ku-chip-kind">${esc(c.label)}</span>
      <span class="ku-chip-val ${c.mono ? 'mono' : ''}">${esc(c.value)}</span>
      <span class="ku-chip-x" aria-hidden="true">×</span>
    </button>`).join('')}
    ${chips.length > 1 ? '<button type="button" class="ku-drill-clear" data-ku-clear="all">清除筛选</button>' : ''}
  </div>`;
}

function attributionNotice(d) {
  return d.matrix_coverage?.total_estimated_attribution_tokens > 0
    ? '<p class="read-status muted">部分业务归因是依照实际网关用量上限分配的估算，不是逐请求匹配；总量不重复累加。</p>' : '';
}
function kuFiguresHtml(d, isProvider = false) {
  const x = d.summary || {}, cmp = d.comparison || {};
  const daysN = Math.max(1, (d.series || []).length || (unifiedWindow === 'today' || unifiedWindow === '1d' ? 1 : unifiedWindow === '30d' ? 30 : unifiedWindow === '90d' ? 90 : 7));
  const avgDailyTok = (x.tokens || 0) / daysN;
  const tokPerReq = x.requests > 0 ? Math.round((x.tokens || 0) / x.requests) : 0;
  const costPerReq = x.requests > 0 && Number.isFinite(x.estimated_usd) ? x.estimated_usd / x.requests : null;
  const unpricedTok = Number(x.unpriced_tokens || 0);
  const okRate = x.requests > 0 ? ((1 - (x.failed || 0) / x.requests) * 100).toFixed(1) + '%' : '—';
  const winTxt = winLabels[unifiedWindow] || '7 天';
  return `<section class="ku-figs" aria-label="核心用量概览">
    <article class="ku-fig">
      <div class="ku-fig-top">
        <span class="ku-fig-name">${isProvider ? '总供给 Token' : '总消耗 Token'} ${deltaTag(cmp.tokens_delta_pct)}</span>
        <span class="ku-fig-cap">${esc(winTxt)}</span>
      </div>
      <div class="ku-fig-mid">
        <span class="ku-fig-val">${tokens(x.tokens)}</span>
        ${kuMinibarsHtml(d, 'tokens')}
      </div>
      <div class="ku-fig-foot">
        <span>净入 ${tokens(x.input)} · 出 ${tokens(x.output)}</span>
        <span>日均 <b>${tokens(avgDailyTok)}</b></span>
      </div>
    </article>

    <article class="ku-fig">
      <div class="ku-fig-top">
        <span class="ku-fig-name">调用次数 ${deltaTag(cmp.requests_delta_pct)}</span>
        <span class="ku-fig-cap">${esc(winTxt)}</span>
      </div>
      <div class="ku-fig-mid">
        <span class="ku-fig-val">${num(x.requests)}</span>
        ${kuMinibarsHtml(d, 'requests')}
      </div>
      <div class="ku-fig-foot">
        <span>均值 <b>${tokens(tokPerReq)}</b> / 次</span>
        <span>成功 ${okRate}${x.tok_per_sec ? ` · ${tokRate(x.tok_per_sec)}` : ''}</span>
      </div>
    </article>

    <article class="ku-fig">
      <div class="ku-fig-top">
        <span class="ku-fig-name">${isProvider ? '供给等效价值' : '等效 API 费用'} ${tip('按官方模型公开单价估算，非订阅实际扣费')}</span>
        <span class="ku-fig-cap">${esc(winTxt)}</span>
      </div>
      <div class="ku-fig-mid">
        <span class="ku-fig-val">${money(x.estimated_usd)}</span>
        ${kuMinibarsHtml(d, 'cost')}
      </div>
      <div class="ku-fig-foot">
        <span>${costPerReq != null ? `单次 <b>${money(costPerReq)}</b>` : `已计价 ${num(x.priced_requests)} / ${num(x.requests)}`}</span>
        ${unpricedTok > 0 ? `<span class="ku-fig-hint" data-tip="部分模型暂无公开单价，按 Token 计入总消耗但不计入美元估算">含 ${tokens(unpricedTok)} 未计价</span>` : `<span>${x.provider_count || 0} 平台 · ${x.account_count || 0} 账号</span>`}
      </div>
    </article>

    <article class="ku-fig">
      <div class="ku-fig-top">
        <span class="ku-fig-name">缓存命中与构成</span>
        <span class="ku-fig-cap">4 项占比</span>
      </div>
      <div class="ku-fig-mid">
        <span class="ku-fig-val">${x.cache_hit_rate != null ? `${x.cache_hit_rate}%` : '—'}</span>
        ${kuCacheMixHtml(x)}
      </div>
      <div class="ku-fig-foot">
        <span>${x.cache_savings_usd ? `省下 <span class="ku-fig-saved">${money(x.cache_savings_usd)}</span>` : `读取 ${tokens(x.cache_read)}`}</span>
        <span>${x.cache_savings_usd ? `读 ${tokens(x.cache_read)} · 写 ${tokens(x.cache_write)}` : `写入 ${tokens(x.cache_write)}`}</span>
      </div>
    </article>
  </section>`;
}

function kuDonutSvg(rows, metricKey) {
  const valOf = r => metricKey === 'cost' ? Number(r.estimated_usd || 0) : metricKey === 'requests' ? Number(r.requests || 0) : Number(r.tokens || 0);
  const total = rows.reduce((s, r) => s + Math.max(0, valOf(r)), 0);
  if (total <= 0) return '<svg class="ku-donut" viewBox="0 0 36 36" aria-hidden="true"><circle cx="18" cy="18" r="13.5" fill="none" stroke="currentColor" stroke-opacity="0.12" stroke-width="5"/></svg>';
  const circ = 2 * Math.PI * 13.5;
  let offset = 0;
  const arcs = rows.slice(0, 7).map((r, idx) => {
    const v = Math.max(0, valOf(r));
    const len = (v / total) * circ;
    const col = r.color || KU_PALETTE[idx % KU_PALETTE.length];
    const el = `<circle cx="18" cy="18" r="13.5" fill="none" stroke="${esc(col)}" stroke-width="5" stroke-dasharray="${len.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}"/>`;
    offset += len;
    return el;
  });
  return `<svg class="ku-donut" viewBox="0 0 36 36" aria-hidden="true">${arcs.join('')}</svg>`;
}

function kuBreakdownHtml(d, isProvider = false) {
  const x = d.summary || {};
  const tabs = isProvider
    ? [['provider', '供给'], ['account', '账号'], ['model', '模型'], ['type', '构成']]
    : [['model', '模型'], ['project', '项目'], ['agent', '工具'], ['device', '设备'], ['type', '构成']];
  const validTab = tabs.some(([id]) => id === uBdTab) ? uBdTab : tabs[0][0];

  let rows = [];
  let drillKind = '';
  if (validTab === 'model') {
    drillKind = 'model';
    rows = (d.models || []).map(r => ({ id: r.id, label: r.label, tokens: r.tokens, requests: r.requests, estimated_usd: r.estimated_usd, share: r.share }));
  } else if (validTab === 'project') {
    drillKind = 'project';
    rows = (d.projects || []).map(r => ({ id: r.id, label: r.label, tokens: r.tokens, requests: r.requests, estimated_usd: r.estimated_usd, share: r.share }));
  } else if (validTab === 'agent') {
    drillKind = 'agent';
    rows = (d.agents || []).map(r => ({ id: r.label, label: r.label, tokens: r.tokens, requests: r.requests, estimated_usd: r.estimated_usd, share: r.share }));
  } else if (validTab === 'device') {
    drillKind = 'device';
    rows = (d.devices || []).map(r => ({ id: r.id, label: r.label, tokens: r.tokens, requests: r.requests, estimated_usd: r.estimated_usd, share: r.share }));
  } else if (validTab === 'provider') {
    drillKind = 'provider';
    rows = (d.providers || []).map(r => ({ id: r.id, label: r.label, tokens: r.tokens, requests: r.requests, estimated_usd: r.estimated_usd, share: r.share }));
  } else if (validTab === 'account') {
    rows = (d.accounts || []).map(r => ({ id: r.id, label: r.label, tokens: r.tokens, requests: r.requests, estimated_usd: r.estimated_usd, share: r.share }));
  } else {
    const inU = Math.max(0, Number(x.uncached_input ?? Math.max(0, (x.input || 0) - (x.cache_write || 0))) || 0);
    const cw = Math.max(0, Number(x.cache_write || 0));
    const cr = Math.max(0, Number(x.cache_read || 0));
    const out = Math.max(0, Number(x.output || 0));
    const den = Math.max(1, inU + cw + cr + out);
    rows = [
      { id: 'cr', label: '缓存读取', tokens: cr, requests: x.requests, estimated_usd: null, share: (cr / den) * 100, color: '#4c756a' },
      { id: 'in', label: '未缓存输入', tokens: inU, requests: x.requests, estimated_usd: null, share: (inU / den) * 100, color: '#46637f' },
      { id: 'out', label: '有效输出', tokens: out, requests: x.requests, estimated_usd: null, share: (out / den) * 100, color: '#6e6087' },
      { id: 'cw', label: '缓存写入', tokens: cw, requests: x.requests, estimated_usd: null, share: (cw / den) * 100, color: '#a87c4f' },
    ].filter(r => r.tokens > 0);
  }

  const metricKey = validTab === 'type' ? 'tokens' : chartMetric;
  const valFmt = r => metricKey === 'cost' ? money(r.estimated_usd) : metricKey === 'requests' ? `${num(r.requests)} 次` : tokens(r.tokens);
  const sumText = metricKey === 'cost' ? money(x.estimated_usd) : metricKey === 'requests' ? `${num(x.requests)} 次` : tokens(x.tokens);
  const shown = uBdExpanded ? rows : rows.slice(0, 7);

  return `<section class="ku-card ku-span-4 ku-bd" aria-label="构成明细">
    <header class="ku-card-head">
      <div class="ku-card-title"><h3>构成明细</h3></div>
      <div class="seg" role="tablist" aria-label="分组维度">
        ${tabs.map(([id, lb]) => `<button type="button" role="tab" aria-selected="${validTab === id}" class="seg-btn ${validTab === id ? 'active' : ''}" data-kubd="${id}">${lb}</button>`).join('')}
      </div>
    </header>
    <div class="ku-bd-top">
      ${kuDonutSvg(rows, metricKey)}
      <div class="ku-bd-sum">
        <strong>${esc(sumText)}</strong>
        <span>${validTab === 'type' ? '按 Token 构成拆解' : `共 ${rows.length} 项 · 点击可下钻筛选`}</span>
      </div>
    </div>
    <div class="ku-bd-list">
      ${shown.length ? shown.map((r, idx) => {
        const col = r.color || KU_PALETTE[idx % KU_PALETTE.length];
        const fillPct = Math.max(0, Math.min(100, Number(r.share) || 0));
        const isActive = (drillKind === 'model' && uFilters.model === r.id)
          || (drillKind === 'project' && uFilters.project === r.id)
          || (drillKind === 'agent' && uFilters.agent === r.id)
          || (drillKind === 'device' && unifiedScope === 'device:' + r.id)
          || (drillKind === 'provider' && unifiedProvider === r.id);
        const drillAttr = drillKind ? `data-ku-drill="${drillKind}" data-ku-val="${esc(r.id)}"` : '';
        return `<button type="button" class="ku-bd-row ${drillKind ? 'is-clickable' : ''} ${isActive ? 'is-active' : ''}" ${drillAttr}>
          <span class="ku-bd-fill" data-width="${fillPct}"></span>
          <span class="ku-bd-dot" data-bg="${esc(col)}"></span>
          <span class="ku-bd-lbl" title="${esc(r.label)}">${esc(r.label)}</span>
          <span class="ku-bd-val">${esc(valFmt(r))}</span>
          <span class="ku-bd-pct">${pct(r.share)}%</span>
        </button>`;
      }).join('') : '<div class="empty">当前维度暂无记录</div>'}
    </div>
    ${rows.length > 7 ? `<button type="button" class="ku-bd-more" id="ku-bd-toggle">${uBdExpanded ? '收起至前 7 项' : `展开全部 ${rows.length} 项`}</button>` : ''}
  </section>`;
}

function kuHeatmapHtml(d) {
  if (!d.heatmap || !Array.isArray(d.heatmap.days)) return `<section class="stage"><h2>近 13 周活跃热力</h2><div class="empty" role="status">热力数据暂不可用，未计算连续活跃天数。</div></section>`;
  const hm = d.heatmap || {};
  const days = hm.days || [];
  const todayStr = new Date(Date.now() + 9 * 3600000).toISOString().slice(0, 10);
  const firstPad = days.length ? ((Number(days[0].weekday) || 0) % 7) : 0;
  const cells = [];
  for (let i = 0; i < firstPad; i++) cells.push(null);
  for (const c of days) cells.push(c);
  const cols = Math.max(1, Math.ceil(cells.length / 7));
  const months = [];
  for (let col = 0; col < cols; col++) {
    const cell = cells[col * 7] || cells.slice(col * 7, col * 7 + 7).find(Boolean);
    if (!cell || !cell.date) continue;
    const dayNum = Number(cell.date.slice(8, 10));
    if (dayNum <= 7 || col === 0) {
      const mText = `${Number(cell.date.slice(5, 7))}月`;
      if (!months.length || (col - months[months.length - 1].col >= 2 && months[months.length - 1].text !== mText)) {
        months.push({ col, text: mText });
      }
    }
  }
  const peakWd = hm.peak_weekday;
  const peakWdText = peakWd ? KU_WEEKDAYS_FULL[peakWd.weekday] || '—' : '—';
  return `<section class="ku-card ku-span-8 ku-act" aria-label="活跃热力图">
    <header class="ku-card-head">
      <div class="ku-card-title">
        <h3>近 13 周活跃热力</h3>
        <span class="ku-meta">活跃 ${hm.active_days || 0} / ${hm.total_days || days.length || 91} 天</span>
      </div>
      <span class="ku-act-legend" aria-hidden="true">少 <i data-v="0"></i><i data-v="1"></i><i data-v="2"></i><i data-v="3"></i><i data-v="4"></i> 多</span>
    </header>
    ${days.length ? `<div class="ku-heat-wrap">
      <div class="ku-heat-wd" aria-hidden="true"><span>一</span><span></span><span>三</span><span></span><span>五</span><span></span><span>日</span></div>
      <div class="ku-heat-cols">
        <div class="ku-heat-months" aria-hidden="true">${months.map(m => `<span data-left="${((m.col / cols) * 100).toFixed(2)}">${esc(m.text)}</span>`).join('')}</div>
        <div class="ku-heat-grid">
          ${cells.map(c => !c ? '<span class="ku-act-cell" data-empty="1"></span>' : `<button type="button" class="ku-act-cell" data-v="${c.level || 0}" ${c.date === todayStr ? 'data-today="1"' : ''} data-tip="${esc(c.date)} · ${esc(tokens(c.tokens))} Token · ${num(c.requests)} 次" aria-label="${esc(c.date)}"></button>`).join('')}
        </div>
      </div>
    </div>` : '<div class="empty">暂无热力数据</div>'}
    <dl class="ku-act-stats">
      <div><dt>活跃天数</dt><dd>${hm.active_days || 0}<small>/ ${hm.total_days || 91} 天</small></dd></div>
      <div><dt>当前连续</dt><dd>${hm.streak_days || 0} 天<small>${hm.daily_avg_tokens ? `日均 ${tokens(hm.daily_avg_tokens)}` : ''}</small></dd></div>
      <div><dt>最长连续</dt><dd>${hm.longest_streak || hm.streak_days || 0} 天</dd></div>
      <div><dt>高峰星期</dt><dd>${esc(peakWdText)}${peakWd?.share ? `<small>${peakWd.share}%</small>` : ''}</dd></div>
    </dl>
  </section>`;
}

function kuRhythmHtml(d) {
  const raw = d.hourly_rhythm || [];
  const hours = Array.from({ length: 24 }, (_, h) => {
    const found = raw.find(x => Number(x.hour) === h);
    return { hour: h, tokens: Number(found?.tokens || 0), requests: Number(found?.requests || 0) };
  });
  const totalTok = hours.reduce((s, h) => s + h.tokens, 0);
  const maxTok = Math.max(1, ...hours.map(h => h.tokens));
  let peakHour = 0;
  hours.forEach((h, i) => { if (h.tokens > hours[peakHour].tokens) peakHour = i; });
  // Find busiest contiguous 4-hour band (wrapping allowed, render split if wrapped)
  let bestStart = 0, bestSum = -1;
  for (let start = 0; start < 24; start++) {
    let sum = 0;
    for (let k = 0; k < 4; k++) sum += hours[(start + k) % 24].tokens;
    if (sum > bestSum) { bestSum = sum; bestStart = start; }
  }
  const bands = bestStart + 4 <= 24
    ? [[bestStart, bestStart + 4]]
    : [[bestStart, 24], [0, (bestStart + 4) - 24]];
  const bandShare = totalTok > 0 ? Math.round((bestSum / totalTok) * 100) : 0;
  const pad2 = n => String(n).padStart(2, '0');
  return `<section class="ku-card ku-span-4 ku-tod" aria-label="24 小时节律">
    <header class="ku-card-head">
      <div class="ku-card-title"><h3>24 小时节律</h3></div>
      <span class="ku-meta">东京时间 · ${esc(winLabels[unifiedWindow] || '7 天')}</span>
    </header>
    ${totalTok > 0 ? `<div class="ku-tod-plot">
      <div class="ku-tod-bars">
        ${bands.map(([a, b]) => `<span class="ku-tod-band" data-left="${((a / 24) * 100).toFixed(2)}" data-width="${(((b - a) / 24) * 100).toFixed(2)}" aria-hidden="true"></span>`).join('')}
        ${hours.map(h => {
          const pctH = h.tokens > 0 ? Math.max(4, Math.round((h.tokens / maxTok) * 100)) : 0;
          return `<span class="ku-tod-bar" data-peak="${h.hour === peakHour ? '1' : '0'}" data-tip="${pad2(h.hour)}:00–${pad2((h.hour + 1) % 24)}:00 · ${esc(tokens(h.tokens))} Token · ${num(h.requests)} 次"><i data-height="${pctH}"></i></span>`;
        }).join('')}
      </div>
      <div class="ku-tod-axis" aria-hidden="true">
        <span data-left="0">00</span>
        <span data-left="25">06</span>
        <span data-left="50">12</span>
        <span data-left="75">18</span>
      </div>
    </div>
    <footer class="ku-tod-foot">
      <span>最忙时段 <b>${pad2(peakHour)}:00</b></span>
      <span><i class="ku-tod-swatch" aria-hidden="true"></i>${pad2(bestStart)}:00–${pad2((bestStart + 4) % 24)}:00 占 <b>${bandShare}%</b></span>
    </footer>` : '<div class="empty">暂无时段数据</div>'}
  </section>`;
}

function usagePendingView(title) {
  return `<div class="page-head"><h1>${title}</h1><div class="head-tools"><div class="seg" role="group" aria-label="时间范围">
    ${['today', '1d', '7d', '30d', '90d', 'all'].map(w => `<button type="button" class="seg-btn ${unifiedWindow === w ? 'active' : ''}" data-uwin="${w}" aria-pressed="${unifiedWindow === w}">${winLabels[w]}</button>`).join('')}
    </div></div></div>
    ${kuFilterChipsHtml()}
    ${readStatus(unifiedError, unifiedLoading, null, false, 'retry-insights')}
    <div class="empty" role="status">${unifiedError ? '未取得统计数据，可重试或切换时间范围' : '正在读取统计数据…'}</div>`;
}
function consumersView() {
  if (!unifiedData) return usagePendingView('谁在用');
  const d = unifiedData, x = d.summary || {}, cmp = d.comparison || {};
  const devs = d.registered_devices || [];
  const filterDevs = devs.length ? devs.filter(dv => (dv.total_events || 0) > 0).map(dv => ({ device_id: dv.device_id, display_name: dv.display_name || dv.device_id })) : (d.devices || []).filter(dv => dv.id !== 'hg-clients').map(dv => ({ device_id: dv.id, display_name: dv.label }));
  const lvl = getConsumerLevelData(d);
  const selectedMode = cMode === 'matrix' && lvl.level > 1 ? 'treemap' : cMode;
  const q = usageSearch.trim().toLowerCase();
  const visibleNodes = q ? lvl.nodes.filter(n => [n.label, n.sub, n.badge].join(' ').toLowerCase().includes(q)) : lvl.nodes;

  const crumbs = [`<button type="button" class="${lvl.level === 1 ? 'crumb-current' : 'crumb-btn'}" data-cdrill-cat="">全部消耗</button>`];
  if (lvl.cat) crumbs.push(`<span class="crumb-sep">/</span><button type="button" class="${lvl.level === 2 ? 'crumb-current' : 'crumb-btn'}" data-cdrill-cat="${esc(lvl.cat.id)}">${esc(lvl.cat.label)}</button>`);
  if (lvl.app) crumbs.push(`<span class="crumb-sep">/</span><span class="crumb-current">${esc(lvl.app.label)}</span>`);

  const hierBody = cSubTab === 'activity'
    ? `<div class="chart-split">
        <div>${d.heatmap ? `<div class="kpi-sub">近 13 周活跃热力 · 连续 ${d.heatmap.streak_days || 0} 天 · 日均 ${tokens(d.heatmap.daily_avg_tokens)}</div><div class="chart-canvas chart-md" id="ec-heatmap" role="img" aria-label="近 13 周热力图"></div>` : '<div class="empty">热力数据暂不可用</div>'}</div>
        <div><div class="kpi-sub">24 小时节律（东京时间）</div><div class="chart-canvas chart-md" id="ec-rhythm" role="img" aria-label="24 小时节律图"></div></div>
      </div>`
    : cMode === 'matrix' && lvl.level === 1 ? usageMatrix(d, 'agent')
    : `<div class="chart-canvas chart-lg" id="ec-consumer-hier" role="img" aria-label="消耗层级交互图"></div>
       <div class="stage-hint">${lvl.level === 1 ? '一级大类视图：点击任意区块进入具体业务或工具。' : lvl.level === 2 ? '二级明细视图：点击「应用甲 / 应用乙 / 电商」等继续拆解内部用途；点击顶部面包屑返回。' : `${esc(lvl.app.label)} 内部用途拆解（三级最细粒度）。`}</div>`;

  return `<div class="page-head">
    <h1>谁在用</h1>
    <div class="head-tools">
      <div class="seg" role="group" aria-label="时间范围">
        ${['today', '1d', '7d', '30d', '90d', 'all'].map(w => `<button type="button" class="seg-btn ${unifiedWindow === w ? 'active' : ''}" data-uwin="${w}" aria-pressed="${unifiedWindow === w}">${winLabels[w]}</button>`).join('')}
      </div>
      <div class="seg" role="group" aria-label="指标">
        ${[['tokens', 'Token'], ['cost', '费用'], ['requests', '调用']].map(([m, lb]) => `<button type="button" class="seg-btn ${chartMetric === m ? 'active' : ''}" data-cmetric="${m}">${lb}</button>`).join('')}
      </div>
      ${filterDevs.length ? `<select class="select-sm" id="usage-device-select" aria-label="筛选设备">
        <option value="all">全部设备 (${filterDevs.length})</option>
        ${filterDevs.map(dv => `<option value="device:${esc(dv.device_id)}" ${unifiedScope === 'device:' + dv.device_id ? 'selected' : ''}>${esc(dv.display_name || dv.device_id)}</option>`).join('')}
      </select>` : ''}
      <button type="button" class="secondary" id="open-devices-drawer">${devs.length} 节点同步</button>
      <button type="button" class="secondary" id="export-usage-csv">导出</button>
    </div>
  </div>

  ${kuFilterChipsHtml()}
  ${readStatus(unifiedError, unifiedLoading, d.generated_at, true, 'retry-insights')}
  ${attributionNotice(d)}
  <div class="kpi-strip">
    <div class="kpi-item">
      <div class="kpi-label">总消耗 Token ${deltaTag(cmp.tokens_delta_pct)}</div>
      <div class="kpi-val">${tokens(x.tokens)}</div>
      <div class="kpi-sub">净入 ${tokens(x.input)} · 出 ${tokens(x.output)} · 缓存 ${tokens(x.cache_read)}${x.cache_hit_rate != null ? ` (${x.cache_hit_rate}%)` : ''}</div>
    </div>
    <div class="kpi-item">
      <div class="kpi-label">等效 API 费用 ${tip('按官方模型单价估算，并非订阅实际扣费')}</div>
      <div class="kpi-val">${money(x.estimated_usd)}</div>
      <div class="kpi-sub">已计价 ${num(x.priced_requests)} / ${num(x.requests)} 次</div>
    </div>
    <div class="kpi-item">
      <div class="kpi-label">调用总量 ${deltaTag(cmp.requests_delta_pct)}</div>
      <div class="kpi-val">${num(x.requests)}</div>
      <div class="kpi-sub">成功率 ${x.requests ? ((1 - x.failed / x.requests) * 100).toFixed(1) + '%' : '—'}${x.tok_per_sec ? ` · ${tokRate(x.tok_per_sec)}` : ''}</div>
    </div>
  </div>

  <div class="${cMode === 'matrix' && lvl.level === 1 ? '' : 'drill-grid'}">
    <section class="stage">
      <div class="stage-bar">
        <div class="crumbs">${crumbs.join('')}</div>
        <div class="head-tools">
          <div class="seg" role="group" aria-label="图表视图">
            <button type="button" class="seg-btn ${cSubTab !== 'activity' && selectedMode === 'matrix' ? 'active' : ''}" data-cmode="matrix" aria-pressed="${lvl.level === 1 && selectedMode === 'matrix'}" ${lvl.level > 1 ? 'disabled title="返回全部消耗查看对照表"' : ''}>对照表</button>
            <button type="button" class="seg-btn ${cSubTab !== 'activity' && selectedMode === 'treemap' ? 'active' : ''}" data-cmode="treemap" aria-pressed="${selectedMode === 'treemap'}">矩形图</button>
            <button type="button" class="seg-btn ${cSubTab !== 'activity' && selectedMode === 'sunburst' ? 'active' : ''}" data-cmode="sunburst" aria-pressed="${selectedMode === 'sunburst'}">旭日图</button>
          </div>
        </div>
      </div>
      ${hierBody}
    </section>

    <div class="drill-list-box">
      <div class="section-head">
        <h2>${lvl.level === 1 ? '一级分类' : lvl.level === 2 ? `${esc(lvl.cat.label)}` : `${esc(lvl.app.label)} · 用途`}</h2>
        <div class="head-tools">
          <input class="search-sm" id="usage-table-search" type="search" placeholder="筛选当前列表…" value="${esc(usageSearch)}" autocorrect="off" autocapitalize="none" spellcheck="false">
          <small>${visibleNodes.length} 项</small>
        </div>
      </div>
      <div class="hairline-list">
        ${visibleNodes.length ? visibleNodes.map(n => {
          const clickAttr = lvl.level === 1
            ? `data-cdrill-cat="${esc(n.id)}"`
            : (lvl.level === 2 && n.drillable ? `data-cdrill-app="${esc(n.id)}"` : '');
          const extraBtn = lvl.level === 2 && n.alias_id ? `<button type="button" class="text-btn" data-alias="${esc(n.alias_id)}" data-alias-current="${esc(n.label)}">改名</button>` : '';
          return hairlineRow({
            title: n.label,
            badge: n.badge || '',
            badgeKind: n.is_external ? '' : n.source === 'biz_app' ? 'accent' : '',
            sub: n.sub || `${num(n.requests)} 次`,
            val: chartMetric === 'cost' ? money(n.estimated_usd) : chartMetric === 'requests' ? `${num(n.requests)} 次` : tokens(n.tokens),
            share: n.share,
            cost: chartMetric === 'cost' ? tokens(n.tokens) : money(n.estimated_usd),
            extraAction: extraBtn,
            clickable: Boolean(clickAttr),
            attrs: clickAttr
          });
        }).join('') : '<div class="empty">当前筛选条件下暂无记录</div>'}
      </div>
    </div>
  </div>

  <div class="section-head ku-section-gap">
    <h2>多维统计与节律</h2>
  </div>
  ${kuFiguresHtml(d, false)}

  <div class="ku-grid">
    <section class="ku-card ku-span-8" aria-label="消耗趋势">
      <header class="ku-card-head">
        <div class="ku-card-title">
          <h3>${d.bucket_mode === 'hour' ? '24 小时趋势' : '每日趋势'}</h3>
          <span class="ku-meta">${(d.series || []).length} 个时段 · 虚线为均值</span>
        </div>
        ${chartMetric === 'tokens' ? `<div class="seg" role="tablist" aria-label="堆叠维度">
          ${[['agent', '按工具'], ['provider', '按供给'], ['mix', '按构成']].map(([k, lb]) => `<button type="button" role="tab" aria-selected="${uTrendStack === k}" class="seg-btn ${uTrendStack === k ? 'active' : ''}" data-utrendstack="${k}">${lb}</button>`).join('')}
        </div>` : ''}
      </header>
      <div class="ku-trend-canvas" id="ec-main-trend" role="img" aria-label="消耗趋势图"></div>
    </section>

    ${kuBreakdownHtml(d, false)}
    ${kuHeatmapHtml(d)}
    ${kuRhythmHtml(d)}
  </div>`;
}

// --- 用量对照表：行是主角，列是另一侧，底色深浅表示多少 ---
function usageMatrix(d, rowKey, rowMax = 8, colMax = 6) {
  const colKey = rowKey === 'agent' ? 'provider' : 'agent';
  const flows = Array.isArray(d.matrix_flows) ? d.matrix_flows : (d.flows || []);
  const metric = chartMetric === 'cost' ? 'cost_usd' : chartMetric === 'requests' ? 'requests' : 'tokens';
  const value = f => Number.isFinite(f[metric]) && f[metric] >= 0 ? f[metric] : 0;
  const show = v => chartMetric === 'cost' ? formatCapUsd(v) : chartMetric === 'requests' ? num(v) : tokens(v);
  const total = flows.reduce((n,f) => n + value(f),0);
  const summary = d.summary || {};
  const whole = chartMetric === 'cost' ? summary.estimated_usd : summary[metric];
  const hasWhole = Number.isFinite(whole) && whole >= 0;
  const difference = hasWhole && Math.abs(whole-total) > (chartMetric === 'cost' ? Math.max(0.01, flows.length * 0.00005) : 0);
  const incomplete = d.matrix_coverage?.complete === false || difference || (!Array.isArray(d.matrix_flows) && !hasWhole);
  const pricingPartial = chartMetric === 'cost' && Number.isFinite(summary.priced_requests) && Number.isFinite(summary.requests) && summary.priced_requests < summary.requests;
  const caveat = [incomplete ? `矩阵覆盖不完整：已纳入 ${show(total)}${hasWhole ? ' / 全局 ' + show(whole) : ''}；占比按已纳入部分计算，空白单元格可能未统计。` : '',
    pricingPartial ? `费用仅统计已计价 ${num(summary.priced_requests)} / ${num(summary.requests)} 次；未计价不等于零费用。` : ''].filter(Boolean).join(' ');
  const note = caveat ? `<p class="mx-note warning" role="status">${esc(caveat)}</p>` : '';
  const axis = (key, max) => {
    const sums = new Map();
    for (const f of flows) {
      const e = sums.get(f[key + '_id']) || { id: f[key + '_id'], label: f[key + '_label'], sum: 0 };
      e.sum += value(f);
      sums.set(e.id, e);
    }
    const all = [...sums.values()].filter(e => e.sum > 0).sort((x, y) => y.sum - x.sum);
    if (all.length <= max) return all;
    const tail = all.slice(max - 1);
    return [...all.slice(0, max - 1), { id: '__rest__', label: `其他 ${tail.length} 个`, sum: tail.reduce((n, e) => n + e.sum, 0), ids: new Set(tail.map(e => e.id)) }];
  };
  const rows = axis(rowKey, rowMax), cols = axis(colKey, colMax);
  if (!rows.length) {
    const hasCalls = Number(summary.requests) > 0 || flows.some(f => f.requests > 0);
    const message = chartMetric === 'cost' && hasCalls
      ? (summary.priced_requests === 0 || !hasWhole ? '有调用记录，但费用尚未计价' : incomplete ? '已纳入关系没有可展示费用，完整统计仍有限' : '已计价费用为零')
      : hasCalls ? (incomplete ? '已纳入关系暂无该指标数据' : '有调用记录，但当前指标为零') :
        incomplete ? '已纳入关系暂无数据，不能确认全部无用量' : '这段时间还没有用量';
    return note + `<div class="empty" role="status">${message}</div>`;
  }
  const has = (e, id) => e.ids ? e.ids.has(id) : e.id === id;
  const cell = (r, c) => flows.filter(f => has(r,f[rowKey+'_id']) && has(c,f[colKey+'_id']));
  const cells = rows.map(r=>cols.map(c=>cell(r,c)));
  const grid = cells.map(row=>row.map(fs=>fs.reduce((n,f)=>n+value(f),0)));
  const peak = Math.max(...grid.flat(), 1e-9);
  return note + `<div class="mx-scroll" tabindex="0" role="region" aria-label="用量对照表（可横向滚动）"><table class="mx">
    <thead><tr><th scope="col">${rowKey === 'agent' ? '谁在用' : '谁提供'}</th><th scope="col">${incomplete ? '已纳入合计' : '合计'}</th>${cols.map(c => `<th scope="col" class="mx-c" title="${esc(c.label)}">${esc(truncate(c.label, 18))}</th>`).join('')}</tr></thead>
    <tbody>${rows.map((r,i)=>`<tr>
      <th scope="row">${rowKey === 'provider' && !r.ids ? `<button type="button" class="mx-name" data-pdrill-id="${esc(r.id)}" data-pdrill-label="${esc(r.label)}">${esc(r.label)}</button>` : `<span class="mx-name">${esc(r.label)}</span>`}</th>
      <td class="mx-sum">${show(r.sum)}<small>${pct(r.sum / total * 100)}%</small></td>
      ${grid[i].map((v,j)=>{
        const fs=cells[i][j], unpriced=chartMetric==='cost' && fs.some(f=>f.requests>0 && (f.priced_requests===0 || f.cost_usd==null));
        const unknown=unpriced || incomplete || (pricingPartial && fs.length>0 && !fs.some(f=>Number(f.priced_requests)>0));
        return `<td class="mx-c" title="${esc(r.label+' × '+cols[j].label)}">${v>0 ? `<span class="mx-cell" data-tint="${(6 + Math.sqrt(v / peak) * 28).toFixed(1)}">${show(v)}</span>` : unknown ? '<span class="mx-zero" aria-label="未确认或未计价">—</span>' : '<span class="mx-zero" aria-label="零">·</span>'}</td>`;
      }).join('')}
    </tr>`).join('')}</tbody></table></div>`;
}

// --- 3. Providers View (谁提供 · 两级交互钻取 + 桑基流向) ---
function providersView() {
  if (!unifiedData) return usagePendingView('谁提供');
  const d = unifiedData, x = d.summary || {}, cmp = d.comparison || {};
  const isLevel2 = Boolean(pDrill.provId);
  const selectedMode = pMode === 'matrix' && isLevel2 ? 'treemap' : pMode;
  const topNodes = buildProviderTop(d);
  let levelNodes = topNodes;
  if (pDrill.provId === '__others__') {
    const otherGroup = topNodes.find(n => n.id === '__others__');
    levelNodes = (otherGroup?.tail || []).map(p => ({ ...p, badge: p.channel_label || '', drillable: true }));
  } else if (isLevel2) {
    const raw = pDrill.tab === 'models' ? (d.models || []) : (d.accounts || []);
    const denom = Math.max(1, x.tokens);
    levelNodes = raw.map(r => ({ ...r, share: Math.round(((r.tokens || 0) / denom) * 1000) / 10, drillable: false }));
  }

  const q = usageSearch.trim().toLowerCase();
  const visibleNodes = q ? levelNodes.filter(n => [n.label, n.sub, n.badge, n.channel_label].join(' ').toLowerCase().includes(q)) : levelNodes;

  const crumbs = [`<button type="button" class="${!isLevel2 ? 'crumb-current' : 'crumb-btn'}" data-pdrill-reset="1">全部供给</button>`];
  if (isLevel2) crumbs.push(`<span class="crumb-sep">/</span><span class="crumb-current">${esc(pDrill.provLabel || pDrill.provId)}</span>`);

  const stageBody = pMode === 'sankey'
    ? `<div class="chart-canvas chart-sankey" id="ec-sankey" role="img" aria-label="算力流向桑基图"></div><div class="stage-hint">悬停高亮整条链路；点击左侧供给平台直接进入二级账号详情。</div>`
    : pMode === 'trend'
      ? `<div class="chart-canvas chart-lg" id="ec-main-trend" role="img" aria-label="算力供给趋势图"></div>`
      : pMode === 'matrix' && !isLevel2 ? usageMatrix(d, 'provider')
      : `<div class="chart-canvas chart-lg" id="ec-provider-hier" role="img" aria-label="供给平台层级交互图"></div>
         <div class="stage-hint">${!isLevel2 ? '一级供给视图：已将反代池还原为真实上游平台，点击任意区块查看具体账号与模型。' : `二级明细视图：当前展示「${esc(pDrill.provLabel)}」下的${pDrill.tab === 'models' ? '模型' : '具体账号'}分布。`}</div>`;

  return `<div class="page-head">
    <h1>谁提供</h1>
    <div class="head-tools">
      <div class="seg" role="group" aria-label="时间范围">
        ${['today', '1d', '7d', '30d', '90d', 'all'].map(w => `<button type="button" class="seg-btn ${unifiedWindow === w ? 'active' : ''}" data-uwin="${w}" aria-pressed="${unifiedWindow === w}">${winLabels[w]}</button>`).join('')}
      </div>
      <button type="button" class="secondary" id="open-prices">单价表</button>
      <button type="button" class="secondary" id="export-usage-csv">导出</button>
    </div>
  </div>

  ${kuFilterChipsHtml()}
  ${readStatus(unifiedError, unifiedLoading, d.generated_at, true, 'retry-insights')}
  ${attributionNotice(d)}
  <div class="kpi-strip">
    <div class="kpi-item">
      <div class="kpi-label">总供给 Token ${deltaTag(cmp.tokens_delta_pct)}</div>
      <div class="kpi-val">${tokens(x.tokens)}</div>
      <div class="kpi-sub">净消耗 ${tokens(x.net_tokens ?? ((x.input || 0) + (x.output || 0)))} · 缓存读取 ${tokens(x.cache_read)}</div>
    </div>
    <div class="kpi-item">
      <div class="kpi-label">供给等效价值 ${tip('HG 反代流量已拆解还原为真实上游平台与具体邮箱账号')}</div>
      <div class="kpi-val">${money(x.estimated_usd)}</div>
      <div class="kpi-sub">${num(x.provider_count)} 个供给平台 · ${num(x.account_count)} 个活跃账号</div>
    </div>
    <div class="kpi-item">
      <div class="kpi-label">缓存命中与速度</div>
      <div class="kpi-val">${x.cache_hit_rate != null ? `${x.cache_hit_rate}%` : tokRate(x.tok_per_sec)}</div>
      <div class="kpi-sub">${tokRate(x.tok_per_sec)}${x.ttft_avg_ms != null ? ` · 平均首字 ${ms(x.ttft_avg_ms)}` : ''}</div>
    </div>
  </div>

  <div class="${pMode === 'treemap' || pMode === 'sunburst' || (pMode === 'matrix' && isLevel2) ? 'drill-grid' : ''}">
    <section class="stage">
      <div class="stage-bar">
        <div class="crumbs">${crumbs.join('')}</div>
        <div class="head-tools">
          <div class="seg" role="group" aria-label="视图模式">
            <button type="button" class="seg-btn ${selectedMode === 'matrix' ? 'active' : ''}" data-pmode="matrix" aria-pressed="${selectedMode === 'matrix'}" ${isLevel2 ? 'disabled title="返回全部供给查看对照表"' : ''}>对照表</button>
            <button type="button" class="seg-btn ${selectedMode === 'treemap' ? 'active' : ''}" data-pmode="treemap" aria-pressed="${selectedMode === 'treemap'}">矩形图</button>
            <button type="button" class="seg-btn ${selectedMode === 'sunburst' ? 'active' : ''}" data-pmode="sunburst" aria-pressed="${selectedMode === 'sunburst'}">旭日图</button>
            <button type="button" class="seg-btn ${selectedMode === 'sankey' ? 'active' : ''}" data-pmode="sankey" aria-pressed="${selectedMode === 'sankey'}">流向图</button>
            <button type="button" class="seg-btn ${selectedMode === 'trend' ? 'active' : ''}" data-pmode="trend" aria-pressed="${selectedMode === 'trend'}">趋势</button>
          </div>
          ${pMode !== 'sankey' ? `<div class="seg" role="group" aria-label="指标">
            ${[['tokens', 'Token'], ['cost', '费用'], ['requests', '调用']].map(([m, lb]) => `<button type="button" class="seg-btn ${chartMetric === m ? 'active' : ''}" data-cmetric="${m}">${lb}</button>`).join('')}
          </div>` : ''}
        </div>
      </div>
      ${stageBody}
    </section>

    <div class="drill-list-box">
      <div class="section-head">
        <h2>${!isLevel2 ? '供给平台' : pDrill.provId === '__others__' ? '其他小额平台' : `${esc(pDrill.provLabel)} · 明细`}</h2>
        <div class="head-tools">
          ${isLevel2 && pDrill.provId !== '__others__' ? `<div class="seg" role="tablist">
            <button type="button" class="seg-btn ${pDrill.tab === 'accounts' ? 'active' : ''}" data-ptab="accounts">账号</button>
            <button type="button" class="seg-btn ${pDrill.tab === 'models' ? 'active' : ''}" data-ptab="models">模型</button>
          </div>` : ''}
          <input class="search-sm" id="usage-table-search" type="search" placeholder="筛选平台、账号或模型…" value="${esc(usageSearch)}" autocorrect="off" autocapitalize="none" spellcheck="false">
          <small>${visibleNodes.length} 项</small>
        </div>
      </div>
      <div class="hairline-list">
        ${visibleNodes.length ? visibleNodes.map(n => {
          const canDrill = (!isLevel2 || pDrill.provId === '__others__') && n.drillable;
          const attrs = canDrill ? `data-pdrill-id="${esc(n.id)}" data-pdrill-label="${esc(n.label)}"` : '';
          const subText = !isLevel2 && n.account_count ? `${n.account_count} 个账号 · ${num(n.requests)} 次` : (n.sub || `${num(n.requests)} 次`);
          const extraBtn = isLevel2 && pDrill.tab === 'models' && !n.priced_requests ? `<button type="button" class="text-btn" data-price-model="${esc(n.id)}">补录</button>` : '';
          return hairlineRow({
            title: n.label,
            badge: n.channel_label || n.badge || '',
            sub: subText,
            val: chartMetric === 'cost' ? money(n.estimated_usd) : chartMetric === 'requests' ? `${num(n.requests)} 次` : tokens(n.tokens),
            share: n.share,
            cost: chartMetric === 'cost' ? tokens(n.tokens) : money(n.estimated_usd),
            extraAction: extraBtn,
            clickable: canDrill,
            attrs
          });
        }).join('') : '<div class="empty">暂无记录</div>'}
      </div>
    </div>
  </div>

  <div class="section-head ku-section-gap">
    <h2>供给指标汇总</h2>
  </div>
  ${kuFiguresHtml(d, true)}`;
}

function mountCharts() {
  const C = globalThis.HGCharts;
  if (!C || !unifiedData) return;
  if (view === 'usage-consumers') {
    if ($('#ec-main-trend')) C.renderTrend('ec-main-trend', unifiedData, chartMetric, uTrendStack);
    if ($('#ec-heatmap')) C.renderHeatmap('ec-heatmap', unifiedData);
    if ($('#ec-rhythm')) C.renderRhythm('ec-rhythm', unifiedData);
    if ($('#ec-consumer-hier')) {
      const lvl = getConsumerLevelData(unifiedData);
      C.renderHierarchy('ec-consumer-hier', {
        nodes: lvl.nodes, mode: cMode === 'matrix' ? 'treemap' : cMode, metric: chartMetric,
        onSelect: node => {
          if (lvl.level === 1) { cDrill = { catId: node.id, appId: '' }; usageSearch = ''; render(); }
          else if (lvl.level === 2 && node.drillable) { cDrill.appId = node.id; usageSearch = ''; render(); }
        }
      });
    }
  } else if (view === 'usage-providers') {
    if (pMode === 'sankey') {
      C.renderSankey('ec-sankey', unifiedData, (pid, plabel) => enterProviderDrill(pid, plabel));
    } else if (pMode === 'trend') {
      C.renderTrend('ec-main-trend', unifiedData, chartMetric, uTrendStack);
    } else {
      const isLevel2 = Boolean(pDrill.provId);
      let nodes = buildProviderTop(unifiedData);
      if (pDrill.provId === '__others__') nodes = (nodes.find(n => n.id === '__others__')?.tail || []).map(p => ({ ...p, badge: p.channel_label || '', drillable: true }));
      else if (isLevel2) nodes = (pDrill.tab === 'models' ? (unifiedData.models || []) : (unifiedData.accounts || [])).map(r => ({ ...r, drillable: false }));
      C.renderHierarchy('ec-provider-hier', {
        nodes, mode: pMode === 'matrix' ? 'treemap' : pMode, metric: chartMetric,
        onSelect: node => enterProviderDrill(node.id, node.label)
      });
    }
  }
}

function enterProviderDrill(pid, plabel) {
  if (!pid) return;
  usageSearch = '';
  if (pid === '__others__') {
    pDrill = { provId: '__others__', provLabel: '其他小额平台', tab: 'accounts' };
    if (pMode === 'sankey') pMode = 'treemap';
    render();
    return;
  }
  pDrill = { provId: pid, provLabel: plabel || pid, tab: 'accounts' };
  if (pMode === 'sankey') pMode = 'treemap';
  unifiedProvider = pid;
  unifiedData = null;
  render();
  ensureUnifiedUsage(true);
}

// --- 4. Accounts & Routing View (账号 · 订阅与渠道 / 下游密钥 / 转发策略) ---
function normalizeChannels() {
  return Array.isArray(state?.model_governance?.channels) ? state.model_governance.channels : [];
}

const routingControls = {
  'routing-strategy': 'strategy', 'rt-affinity': 'session_affinity', 'rt-subagents': 'session_affinity_subagents',
  'rt-codex-buf': 'codex_stream_bootstrap_buffering', 'rt-force-prefix': 'force_model_prefix',
  'rt-retry': 'request_retry', 'rt-err-max': 'error_logs_max_files'
};
function routingConflicts() {
  return Object.keys(routingExpected).filter(k => routingExpected[k] !== state.routing?.[k]);
}
function routingNotice() {
  const conflicts = routingConflicts();
  if (conflicts.length) return `外部已修改：${conflicts.map(k => `${fieldLabels[k]}（当前 ${displayField(k, state.routing?.[k])}）`).join('、')}。草稿已保留，请先还原冲突项。`;
  const n = Object.keys(routingDraft).length;
  return n ? `${n} 项未保存 · 刷新时保留草稿` : '';
}
function editRouting(t) {
  const key = routingControls[t.name || t.id];
  if (!key || (t.type === 'radio' && !t.checked)) return;
  const value = t.type === 'checkbox' ? t.checked : t.type === 'number' && t.value !== '' ? Number(t.value) : t.value;
  if (value === state.routing?.[key]) {
    delete routingExpected[key]; delete routingDraft[key];
  } else {
    if (!(key in routingExpected)) routingExpected[key] = state.routing?.[key];
    routingDraft[key] = value;
  }
  $('#routing-notice').textContent = routingNotice();
  $('#reset-routing').hidden = !Object.keys(routingDraft).length;
  $('#reset-routing').textContent = routingConflicts().length ? '还原冲突项' : '还原';
  $('#affinity-hint').textContent = $('#rt-affinity').checked ? '并行子任务复用父会话账号' : '保留设置，当前不生效';
}
function governanceSnapshot() {
  const g = state.model_governance || {};
  const aliases = [];
  for (const [provider, list] of Object.entries(g.aliases || {})) {
    for (const item of list || []) if (item?.name && item?.alias) aliases.push({ provider, ...item });
  }
  return { aliases, excluded_models: g.excluded_models || {} };
}
function initGovernanceDrafts() {
  if (govAliasesDraft && govExcludedDraft) return;
  governanceBase = governanceSnapshot();
  govAliasesDraft = governanceBase.aliases.slice();
  govExcludedDraft = { ...governanceBase.excluded_models };
}
const governanceDirty = () => governanceBase && (!sameValue(governanceBase.aliases, govAliasesDraft) || !sameValue(governanceBase.excluded_models, govExcludedDraft));
const governanceConflict = () => governanceDirty() && !sameValue(governanceBase, governanceSnapshot());
async function saveGovernance() {
  if (governanceConflict()) throw Error('模型规则已在外部修改，请先还原并核对');
  const payload = {}, lines = [];
  if (!sameValue(governanceBase.aliases, govAliasesDraft)) {
    payload.aliases = {};
    for (const { provider, ...item } of govAliasesDraft) (payload.aliases[provider] ||= []).push(item);
    const describe = list => list.map(it => `${it.provider}：${it.name} → ${it.alias}`).join('\n');
    lines.push(...computeLineDiff(describe(governanceBase.aliases), describe(govAliasesDraft)).lines
      .filter(l => l.type !== 'eq' && l.text).map(l => `${l.type === 'add' ? '新增' : '移除'}映射 ${l.text}`));
  }
  if (!sameValue(governanceBase.excluded_models, govExcludedDraft)) {
    payload.excluded_models = govExcludedDraft;
    for (const [prov, list] of Object.entries(govExcludedDraft)) {
      const old = governanceBase.excluded_models[prov] || [];
      if (!sameValue(old, list)) lines.push(`${provider(prov)} 屏蔽：${old.join('、') || '无'} → ${list.join('、') || '无'}`);
    }
  }
  if (!await confirmChanges('保存模型规则？', lines)) return;
  await post('models/governance', payload);
  governanceBase = govAliasesDraft = govExcludedDraft = null;
  await load(true);
  toast('模型规则已保存');
}

function accountsView() {
  const head = `<div class="page-head">
    <h1>账号与接入</h1>
    <div class="head-tools">
      <div class="seg" role="tablist" aria-label="账号管理子页">
        ${[['pool', '账号池'], ['dispatch', '调度视图'], ['keys', '客户端密钥'], ['routing', '转发与渠道']].map(([id, lb]) => `<button type="button" role="tab" aria-selected="${accTab === id}" class="seg-btn ${accTab === id ? 'active' : ''}" data-acctab="${id}">${lb}</button>`).join('')}
      </div>
      ${accTab === 'dispatch' ? '<button type="button" class="text-btn" data-pool-action="history">变更历史</button>' : accTab === 'pool' ? `<button type="button" class="primary" id="add-account">＋ 添加账号</button>` : accTab === 'keys' ? `<button type="button" class="primary" id="open-add-client-key">＋ 生成密钥</button>` : `<button type="button" class="primary" id="add-channel">＋ 新增渠道</button>`}
    </div>
  </div>`;

  if (accTab === 'dispatch') return head + HGRouting.html();
  if (accTab === 'keys') {
    const keys = state.client_keys || [];
    return `${head}<div class="banner"><span>免分 Key 技巧：直接用主 Key 后缀 <span class="mono">#项目名</span>（或 <span class="mono">#项目名:用途</span>），或将地址改为 <span class="mono">/app/项目名/v1</span>，实时监测即可自动识别来源。</span></div><div class="hairline-list">
      ${keys.length ? keys.map(k => `<div class="hrow">
        <div class="hrow-main"><span class="hrow-title">${esc(k.alias || '未命名客户端')}</span><span class="hrow-sub mono">${esc(k.masked_key || k.id)}</span></div>
        <div class="hrow-metrics"></div>
        <div class="hrow-act">
          <button type="button" class="text-btn" data-alias="${esc(k.id)}" data-alias-current="${esc(k.alias || '')}">改名</button>
          <button type="button" class="text-btn danger-text" data-revoke-client-key="${esc(k.id)}" data-revoke-label="${esc(k.alias || k.masked_key || k.id)}" ${keys.length <= 1 ? 'disabled' : ''}>吊销</button>
        </div>
      </div>`).join('') : '<div class="empty">暂无下游客户端密钥</div>'}
    </div>`;
  }

  if (accTab === 'routing') {
    initGovernanceDrafts();
    const r = { ...state.routing, ...routingDraft }, strategy = r.strategy || 'fill-first', channels = normalizeChannels();
    return `${head}
    <form class="form-section" id="routing-form">
      <div class="form-section-head"><h3>多账号调度方式</h3><div class="head-tools">
        <button type="button" class="text-btn" id="reset-routing" ${Object.keys(routingDraft).length ? '' : 'hidden'}>${routingConflicts().length ? '还原冲突项' : '还原'}</button>
        <button type="submit" class="primary">保存设置</button></div></div>
      <p class="draft-notice" role="status" id="routing-notice">${esc(routingNotice())}</p>
      <div class="option-grid">
        ${[['fill-first', '优先填满单号', '集中在主力号，提高缓存命中'], ['round-robin', '均衡轮询', '请求均匀分摊到各健康账号'], ['weighted-round-robin', '按权重分配', '根据每个账号配置的权重分流']].map(([v, t, d]) => `<label class="check-tile"><input type="radio" name="routing-strategy" value="${v}" ${strategy === v ? 'checked' : ''}><span><strong>${t}</strong><small>${d}</small></span></label>`).join('')}
      </div>
      <div class="option-grid">
        <label class="check-tile"><input type="checkbox" id="rt-affinity" ${r.session_affinity ? 'checked' : ''}><span><strong>同一对话锁定原账号</strong><small>提升上下文缓存命中率</small></span></label>
        <label class="check-tile"><input type="checkbox" id="rt-subagents" ${r.session_affinity_subagents ? 'checked' : ''}><span><strong>子代理继承粘性</strong><small id="affinity-hint">${r.session_affinity ? '并行子任务复用父会话账号' : '保留设置，当前不生效'}</small></span></label>
        <label class="check-tile"><input type="checkbox" id="rt-codex-buf" ${r.codex_stream_bootstrap_buffering ? 'checked' : ''}><span><strong>Codex 首包过载自动切号</strong><small>首字返回前遇限流自动无感重试</small></span></label>
        <label class="check-tile"><input type="checkbox" id="rt-force-prefix" ${r.force_model_prefix ? 'checked' : ''}><span><strong>严格匹配模型前缀</strong><small>带前缀的渠道仅响应带前缀的模型</small></span></label>
      </div>
      <div class="inline-fields">
        <label class="field" for="rt-retry">失败重试次数<input type="number" id="rt-retry" min="0" max="20" required value="${esc(r.request_retry ?? 0)}"></label>
        <label class="field" for="rt-err-max">保留错误日志数<input type="number" id="rt-err-max" min="0" max="10000" required value="${esc(r.error_logs_max_files ?? 10)}"></label>
      </div>
    </form>
    <div class="section-head"><h2>上游 API 渠道与本机桥接</h2><small>${channels.length} 个渠道</small></div>
    <div class="hairline-list">
      ${channels.length ? channels.map((ch, idx) => {
        let local = false; try { local = isLocalBridgeHost(new URL(ch.base_url).hostname); } catch {}
        const models = Array.isArray(ch.models) ? ch.models : [];
        return `<div class="hrow channel-row">
          <div class="hrow-main">
            <span class="hrow-title">${esc(ch.name)}</span>
            <span class="pill">${esc(provider(ch.provider))}</span>
            ${local ? '<span class="pill accent">本机桥接</span>' : ''}
            <span class="hrow-sub">${esc(ch.base_url || '官方端点')} · ${models.length} 个模型</span>
          </div>
          <div class="hrow-metrics"><span class="hrow-sub">P${esc(ch.priority ?? 0)} · Key 权重 ${esc((ch.keys || []).map(k => k.weight ?? 1).join(' : ') || '—')}</span></div>
          <div class="hrow-act">
            <button type="button" class="text-btn" data-edit-channel="${idx}" data-channel-id="${esc(ch.id)}" aria-label="编辑 ${esc(ch.name)}">编辑</button>
          </div>
        </div>`;
      }).join('') : '<div class="empty">暂无额外上游 API 渠道</div>'}
    </div>
    <details id="governance" class="sub-panel" ${$('#governance')?.open || governanceDirty() || aliasDraft.src || aliasDraft.dst ? 'open' : ''}>
      <summary>高级：模型别名重定向与屏蔽（${govAliasesDraft.length} 条映射）</summary>
      ${governanceConflict() ? '<p class="draft-notice">外部已修改模型规则，草稿已保留，请先还原并核对。</p>' : ''}
      <div class="actions"><button type="button" class="primary" id="save-governance">保存模型规则</button><button type="button" class="text-btn" id="reset-governance">还原</button></div>
      <div class="hairline-list">${govAliasesDraft.map((item, idx) => `<div class="hrow"><div class="hrow-main"><span class="pill">${esc(item.provider)}</span><span>${esc(item.name)} → <b>${esc(item.alias)}</b></span></div><div></div><div class="hrow-act"><button type="button" class="text-btn danger-text" data-remove-alias="${idx}">移除</button></div></div>`).join('') || '<div class="empty">暂无别名映射</div>'}</div>
      <div class="inline-fields">
        <label class="field" for="alias-prov">平台<select id="alias-prov">${['antigravity', 'gemini-cli', 'codex', 'claude', 'xai', 'kimi'].map(p => `<option value="${p}" ${aliasDraft.provider === p ? 'selected' : ''}>${esc(provider(p))}</option>`).join('')}</select></label>
        <label class="field" for="alias-src">源模型名<input id="alias-src" value="${esc(aliasDraft.src)}" placeholder="gemini-3.8-flash-high"></label>
        <label class="field" for="alias-dst">对外别名<input id="alias-dst" value="${esc(aliasDraft.dst)}" placeholder="gemini-3.7-flash-high"></label>
      </div>
      <div class="actions"><button type="button" class="secondary" id="add-alias-row">＋ 添加映射</button></div>
      <label class="field" for="excl-prov">屏蔽列表平台<select id="excl-prov">${['codex', 'claude', 'antigravity', 'xai', 'kimi', 'gemini-cli'].map(p => `<option value="${p}" ${excludedProvider === p ? 'selected' : ''}>${esc(provider(p))} (${(govExcludedDraft[p] || []).length})</option>`).join('')}</select></label>
      <label class="field" for="excl-models-text">屏蔽模型（每行一个）<textarea id="excl-models-text">${esc((govExcludedDraft[excludedProvider] || []).join('\n'))}</textarea></label>
    </details>`;
  }

  // Default tab: Account Pool (一行一账号，极简清爽)
  const listAll = (state.accounts || []).filter(a => includeDisabled || a.enabled);
  const provList = [...new Set(listAll.map(a => a.provider))];
  if (!provList.includes(accFilter)) accFilter = 'all';
  const q = accSearch.trim().toLowerCase();
  const matches = listAll.filter(a => (accFilter === 'all' || a.provider === accFilter) && (!q || [a.label, a.email, a.note, provider(a.provider)].join(' ').toLowerCase().includes(q)));

  const issues = matches.filter(needsAttention);
  const rows = issuesOnly ? issues : matches;
  return `${head}
  <div class="section-head account-tools">
    <div class="head-tools">
      <div class="seg account-platforms" role="group" aria-label="按平台筛选">
        <button type="button" class="seg-btn ${accFilter === 'all' ? 'active' : ''}" data-accfilter="all">全部 (${listAll.length})</button>
        ${provList.map(p => `<button type="button" class="seg-btn ${accFilter === p ? 'active' : ''}" data-accfilter="${esc(p)}">${esc(provider(p))}</button>`).join('')}
      </div>
      <select class="select-sm" id="account-platform" aria-label="按平台筛选"><option value="all">全部平台 (${listAll.length})</option>${provList.map(p => `<option value="${esc(p)}" ${accFilter === p ? 'selected' : ''}>${esc(provider(p))}</option>`).join('')}</select>
      <input class="search-sm" id="search" type="search" aria-label="搜索邮箱、备注" placeholder="搜索邮箱、备注…" value="${esc(accSearch)}" autocorrect="off" autocapitalize="none" spellcheck="false">
      <label class="hrow-sub"><input type="checkbox" id="disabled-toggle" ${includeDisabled ? 'checked' : ''}> 含停用</label>
    </div>
    <button type="button" class="text-btn" id="query-quotas" ${quotaBusy || quotaAccountBusy.size ? 'disabled' : ''}>${quotaBusy ? '正在查询额度…' : '查询全部额度'}</button>
  </div>
  ${quotaResultHtml()}
  <div class="account-summary head-tools">
    <button class="chip" id="issues-toggle" aria-pressed="${issuesOnly}">只看异常 · ${issues.length}</button>
    <span class="muted" role="status">显示 ${rows.length} / ${state.accounts.length} 个账号 · 额度为剩余比例</span>
    ${issuesOnly || accSearch || accFilter !== 'all' || includeDisabled ? '<button class="text-btn" id="reset-accounts">清除筛选</button>' : ''}
  </div>
  <div class="hairline-list">
    ${rows.length ? rows.map(a => {
      const meters = accountMeters(a);
      const qEntry = quotaEntryFor(a.id);
      const stKind = !a.enabled || a.health === 'disabled' ? '' : needsSignIn(a) || unavailable(a) ? 'err' : hasCooldown(a) ? 'warn' : '';
      const cdBrief = a.enabled && hasCooldown(a) ? cooldownBrief(a) : '';
      const hasCredit = hasCreditsBalance(a);
      const creditHtml = hasCredit ? `<div class="acc-credit"><div class="acc-meter-top"><span>额外额度</span><b>${esc(formatCredits(a.credits))}</b></div><div class="hrow-sub">${a.credits?.overage_limit_reached ? '已达上限' : 'Credits'}</div></div>` : '';
      const planTag = qEntry?.plan?.tier ? ` <span class="pill">${esc(qEntry.plan.tier)}</span>` : '';
      const emptyQuotaText = qEntry?.data_quality === 'stale' ? '读数已过期' : (a.kind === 'api_key' && !a.refresh_supported ? '额度未知（无只读接口）' : '暂无实时额度');
      return `<div class="acc-row">
        <button type="button" class="hrow-main account-open" data-account="${esc(a.id)}" aria-haspopup="dialog">
          ${icon(qEntry?.source?.provider || a.provider)}
          <span>
            <span class="hrow-title">${esc(a.note || provider(qEntry?.source?.provider || a.provider))} <span class="pill ${stKind}">${esc(healthLabel(a))}</span>${planTag}${renderCodexQualityPill(a)}</span>
            <span class="hrow-sub">${esc(a.email || a.label)} · P${esc(a.priority ?? 0)} · 权重 ${esc(a.weight ?? 1)}</span>
            ${cdBrief ? `<span class="acc-cooldown-note">${esc(cdBrief)}</span>` : ''}
          </span>
        </button>
        <div class="acc-meters">
          ${meters.length ? meters.map(q => accountMeter(a, q, qEntry)).join('') : !hasCredit ? `<span class="hrow-sub">${esc(emptyQuotaText)}</span>` : ''}
          ${creditHtml}
        </div>
        <div class="hrow-act">›</div>
      </div>`;
    }).join('') : '<div class="empty">没有匹配的账号</div>'}
  </div>`;
}

// --- 5. System & Diagnostics View (系统 · 请求排查 / 运行日志 / 系统维护) ---
function parseErrorLogDetail(detail) {
  if (!detail) return null;
  if (typeof detail === 'string') return { raw: detail };
  const raw = detail.content || detail.raw || '';
  const method = detail.method || (raw.match(/\b(POST|GET|PUT|PATCH|DELETE)\s+\S+/) || [])[1] || '';
  const url = detail.url || detail.request_url || detail.path || (raw.match(/\b(?:POST|GET|PUT|PATCH|DELETE)\s+(\S+)/) || [])[1] || '';
  const status = detail.status_code || detail.status || (raw.match(/(?:Status|HTTP\/\d(?:\.\d)?)\s*:?\s*(\d{3})/i) || [])[1] || '';
  let upstreamJson = detail.upstream_response ?? detail.response_body ?? detail.error_body ?? null;
  if (upstreamJson && typeof upstreamJson === 'object') upstreamJson = JSON.stringify(upstreamJson, null, 2);
  else if (typeof upstreamJson === 'string' && upstreamJson.trim()) { try { upstreamJson = JSON.stringify(JSON.parse(upstreamJson), null, 2); } catch {} }
  let paramsJson = detail.request_params ?? detail.request_body ?? null;
  if (paramsJson && typeof paramsJson === 'object') paramsJson = JSON.stringify(paramsJson, null, 2);
  return { name: detail.name || detail.filename || selectedErrorFile, timestamp: detail.timestamp || null, method, url, status, params: paramsJson, upstreamJson, raw };
}

function requestOptions(items, selected) {
  const options = new Map((items || []).map(r => [r.id, r.label || r.id]));
  if (selected && !options.has(selected)) {
    const a = state?.accounts?.find(x => x.id === selected);
    options.set(selected, `${a?.note || a?.label || selected}（本期无记录）`);
  }
  return [...options].filter(([id]) => id).map(([id, label]) =>
    `<option value="${esc(id)}" ${selected === id ? 'selected' : ''}>${esc(label)}</option>`).join('');
}

function systemView() {
  const head = `<div class="page-head">
    <h1>系统与排查</h1>
    <div class="head-tools">
      <div class="seg" role="tablist" aria-label="系统子页">
        ${[['requests', '请求明细'], ['changes', '变更历史'], ['logs', '运行日志'], ['maint', '内核与维护']].map(([id, lb]) => `<button type="button" role="tab" aria-selected="${sysTab === id}" class="seg-btn ${sysTab === id ? 'active' : ''}" data-systab="${id}">${lb}</button>`).join('')}
      </div>
    </div>
  </div>`;

  if (sysTab === 'changes') return head + HGRouting.historyHtml();
  if (sysTab === 'logs') {
    const rawLines = Array.isArray(mainLogsData) ? mainLogsData : (mainLogsData?.lines || []);
    const lines = logsFilter ? rawLines.filter(l => String(l).toLowerCase().includes(logsFilter.toLowerCase())) : rawLines;
    const errFiles = Array.isArray(errorFilesData) ? errorFilesData : (errorFilesData?.files || []);
    const parsed = selectedErrorFile && (errorDetailData?.name || errorDetailData?.filename || errorDetailKey) === selectedErrorFile ? parseErrorLogDetail(errorDetailData) : null;
    return `${head}
    <div class="section-head">
      <div class="seg"><button type="button" class="seg-btn ${logsKind === 'main' ? 'active' : ''}" data-logs-kind="main">实时日志</button><button type="button" class="seg-btn ${logsKind === 'errors' ? 'active' : ''}" data-logs-kind="errors">错误现场 (${errorFilesData ? errFiles.length : '—'})</button></div>
      <div class="head-tools">
        ${logsKind === 'main' ? `<input class="search-sm" id="logs-filter" aria-label="过滤日志关键字" placeholder="过滤关键字…" value="${esc(logsFilter)}">` : ''}
        <button type="button" class="secondary" id="refresh-logs">${logsLoading ? '刷新中…' : '刷新'}</button>
      </div>
    </div>
    ${readStatus(logsError, logsLoading, null, Boolean(logsKind === 'main' ? mainLogsData : errorFilesData), 'refresh-logs-retry')}
    ${logsKind === 'main'
      ? (lines.length ? `<div class="log-viewer">${lines.map(l => { const s = String(l); const c = /error|fatal|\b5\d\d\b/i.test(s) ? 'is-err' : /warn|\b429\b/i.test(s) ? 'is-warn' : ''; return `<div class="log-line ${c}">${esc(s)}</div>`; }).join('')}</div>` : `<div class="empty">${!mainLogsData ? (logsError ? '未能取得日志' : '正在读取日志…') : logsFilter ? '没有匹配日志' : '暂无运行日志'}</div>`)
      : `<div class="error-split">
          <div class="hairline-list">${errFiles.map(f => { const fn = typeof f === 'string' ? f : (f.name || ''); return `<button type="button" class="error-file-btn ${selectedErrorFile === fn ? 'active' : ''}" data-error-file="${esc(fn)}">${esc(fn)}</button>`; }).join('') || `<div class="empty">${errorFilesData ? '无错误转储' : logsError ? '未能取得错误文件目录' : '正在读取错误文件目录…'}</div>`}</div>
          <div>${parsed ? `<h3>${esc(parsed.name)}</h3>${parsed.upstreamJson ? `<div class="json-viewer">${esc(parsed.upstreamJson)}</div>` : ''}${parsed.raw ? `<details class="sub-panel" ${parsed.upstreamJson ? '' : 'open'}><summary>原文</summary><div class="log-viewer">${esc(parsed.raw)}</div></details>` : ''}` : `<div class="empty">${selectedErrorFile ? logsLoading ? '读取所选文件…' : '未取得所选文件详情' : '选择错误文件查看详情'}</div>`}</div>
        </div>`}`;
  }

  if (sysTab === 'maint') {
    if (!healthData) return head + readStatus(healthError, healthLoading, null, false, 'retry-health') + `<div class="empty">${healthError ? '未取得维护状态' : '正在读取维护状态…'}</div>`;
    const h = healthData || {}, cu = h.core_update || {}, ps = h.price_sync || {}, slim = h.slim_status || {}, pl = h.plugins || {};
    const beforeB = slim.before_bytes ?? ((slim.before_db_bytes || 0) + (slim.before_wal_bytes || 0));
    const afterB = slim.after_bytes ?? ((slim.after_db_bytes || 0) + (slim.after_wal_bytes || 0));
    const slimText = slim.reclaimed_bytes != null ? `${formatBytes(beforeB)} → ${formatBytes(afterB)}（释放 ${formatBytes(slim.reclaimed_bytes)}）` : '尚未压缩过';
    const cuErr = ['conflict', 'test_failed', 'rolled_back', 'fetch_error', 'error'].includes(cu.state);
    const cuWarn = cu.state === 'update_available' || cu.state === 'checking';
    const cuTone = (cu.state === 'up_to_date' || cu.state === 'updated') ? 'ok' : (cuErr ? 'err' : (cuWarn ? 'warn' : ''));
    const cuConflicts = Array.isArray(cu.conflicts) && cu.conflicts.length ? ` · 冲突：${cu.conflicts.slice(0, 3).join(', ')}${cu.conflicts.length > 3 ? '…' : ''}` : '';
    const cuTagLabel = cuErr && cu.latest_upstream_tag && cu.latest_upstream_tag !== cu.current_tag
      ? `${cu.current_tag || '—'} → ${cu.latest_upstream_tag} 异常`
      : (cu.current_tag || '—');
    const pluginList = Array.isArray(pl.plugins) ? pl.plugins : [];
    const pluginRows = pluginList.map(p => {
      const busy = pluginUpgrading.has(p.id);
      const curV = p.current_version ? `v${p.current_version}` : '未知版本';
      const latV = p.latest_tag || (p.latest_version ? `v${p.latest_version}` : '');
      const pillTone = p.state === 'error' || p.state === 'rolled_back' ? 'err' : (p.has_update ? 'warn' : (p.state === 'up_to_date' ? 'ok' : ''));
      const pillText = p.has_update && latV ? `${curV} → ${latV}` : curV;
      const subText = p.message || (p.has_update ? `上游已发布 ${latV}` : (latV ? `已是最新 ${latV}` : '尚未检查上游版本'));
      return `<div class="hrow">
        <div class="hrow-main">
          <span class="hrow-title">${esc(p.name || p.id)}</span>
          <span class="pill ${pillTone}">${esc(pillText)}</span>
          <span class="hrow-sub">${esc(subText)}</span>
        </div>
        <div></div>
        <div class="hrow-act">
          ${p.id === 'cpa-workbuddy' ? `<a class="secondary" href="/api/plugin-panel/cpa-workbuddy" target="_blank" rel="noopener noreferrer">打开面板 ↗</a>` : ''}
          ${p.has_update ? `<button type="button" class="primary" data-upgrade-plugin="${esc(p.id)}" ${busy ? 'disabled' : ''}>${busy ? '升级中…' : '安全升级'}</button>` : ''}
        </div>
      </div>`;
    }).join('');
    return `${head}
    ${readStatus(healthError, healthLoading, null, true, 'retry-health')}
    <div class="hairline-list">
      <div class="hrow"><div class="hrow-main"><span class="hrow-title">CPA 网关内核自动跟踪</span><span class="pill ${cuTone}">${esc(cuTagLabel)}</span><span class="hrow-sub">${esc((cu.message || '每 6 小时自动检测上游新版本') + cuConflicts)}</span></div><div></div><div class="hrow-act"><button type="button" class="secondary" id="check-core-update">立即检查更新</button></div></div>
      <div class="hrow"><div class="hrow-main"><span class="hrow-title">模型单价自动巡检</span><span class="pill ${ps.state === 'ok' ? 'ok' : ''}">${ps.synced_at_ms ? syncAgo(ps.synced_at_ms) : '每 12h 自动'}</span><span class="hrow-sub">${esc(ps.message || '每 12 小时自动拉取官方价，发现新模型 1 小时内自动补齐')}</span></div><div></div><div class="hrow-act"><button type="button" class="secondary" id="sync-prices">立即同步</button></div></div>
      <div class="hrow"><div class="hrow-main"><span class="hrow-title">数据库体积与维护</span><span class="hrow-sub">主库 ${formatBytes(h.db_bytes)} · WAL ${formatBytes(h.wal_bytes)} · ${esc(slimText)}</span></div><div></div><div class="hrow-act"><button type="button" class="secondary" id="start-backup">立即备份</button><button type="button" class="secondary" id="start-slim">压缩瘦身</button></div></div>
      <div class="hrow"><div class="hrow-main"><span class="hrow-title">API 推理入口</span><span class="hrow-sub mono">${esc(state.settings?.endpoint || 'https://gateway.example.org/v1')}</span></div><div></div><div class="hrow-act"><button type="button" class="secondary" data-copy="${esc(state.settings?.endpoint || '')}">复制</button></div></div>
      <div class="hrow"><div class="hrow-main"><span class="hrow-title">界面自动同步</span><span class="hrow-sub">每 60 秒静默刷新一次</span></div><div></div><div class="hrow-act"><label><input type="checkbox" id="auto-refresh" ${autoOn() ? 'checked' : ''}> 开启</label></div></div>
    </div>
    <div class="section-head section-gap">
      <h3>通行密钥（Passkey）${(h.passkeys?.count || 0) ? ` · <small>已登记 ${num(h.passkeys.count)} 把</small>` : ''}</h3>
      <div class="head-tools"><button type="button" class="secondary" id="add-passkey" ${passkeyBusy || (h.passkeys && h.passkeys.available === false) ? 'disabled' : ''}>${passkeyBusy ? '登记中…' : '添加本机 Passkey'}</button></div>
    </div>
    <div class="hairline-list">${(Array.isArray(h.passkeys?.items) && h.passkeys.items.length)
      ? h.passkeys.items.map(pk => `<div class="hrow">
          <div class="hrow-main">
            <span class="hrow-title">${esc(pk.name)}</span>
            <span class="hrow-sub">登记于 ${esc(date(pk.created_at))}${pk.last_used_at ? ` · 最近使用 ${esc(date(pk.last_used_at))}` : ' · 尚未使用'}</span>
          </div>
          <div></div>
          <div class="hrow-act"><button type="button" class="text-btn danger" data-delete-passkey="${esc(pk.id)}">移除</button></div>
        </div>`).join('')
      : `<div class="empty">${h.passkeys?.available === false ? '服务端未安装 webauthn 依赖，暂不可用' : '尚未登记 Passkey；点击右上角「添加本机 Passkey」绑定当前设备，原管理密码保留作应急兜底。'}</div>`}</div>
    <div class="section-head section-gap">
      <h3>CPA 插件${pl.checked_at ? ` · <small>${esc(syncAgo(pl.checked_at))}</small>` : ''}</h3>
      <div class="head-tools"><button type="button" class="secondary" id="check-plugins-update" ${pluginsChecking ? 'disabled' : ''}>${pluginsChecking ? '检查中…' : '检查插件更新'}</button></div>
    </div>
    <div class="hairline-list">${pluginRows || '<div class="empty">未检测到已安装的 CPA 插件</div>'}</div>
    <details id="yaml-panel" class="sub-panel" ${yamlOpen || yamlState.yaml !== yamlState.original ? 'open' : ''}>
      <summary>高级：在线编辑 config.yaml${yamlState.yaml !== yamlState.original ? ' · 有未保存修改' : ''}</summary>
      <div class="actions">
        <button type="button" class="secondary" id="load-yaml" ${yamlState.loading ? 'disabled' : ''}>${yamlState.loaded ? '重新读取' : '读取 config.yaml'}</button>
        ${yamlState.loaded ? `<button type="button" class="primary" id="preview-yaml-diff">预览差异并保存</button><button type="button" class="text-btn" id="reset-yaml-draft">还原</button>` : ''}
      </div>
      ${yamlState.loaded ? `<textarea id="yaml-editor" ${yamlState.loading ? 'disabled' : ''} class="yaml-textarea" aria-label="配置 YAML 草稿" autocorrect="off" autocapitalize="none" spellcheck="false">${esc(yamlState.yaml)}</textarea>` : ''}
    </details>`;
  }

  // Default tab: Requests forensics
  if (!insightsData) return `${head}<div class="empty">${esc(insightsError || '读取请求记录中…')} <button type="button" class="text-btn" id="retry-insights">重试</button></div>`;
  return `${head}
  ${insightsError ? `<div class="warning">刷新失败：${esc(insightsError)} <button type="button" class="text-btn" id="retry-insights">重试</button></div>` : ''}
  <div class="section-head request-filters">
    <div class="head-tools">
      <select class="select-sm" id="request-status" aria-label="状态">${[['all', '全部请求'], ['failed', '仅失败'], ['slow', '首字 ≥ 10s']].map(([v, l]) => `<option value="${v}" ${requestStatus === v ? 'selected' : ''}>${l}</option>`).join('')}</select>
      <select class="select-sm" id="request-model" aria-label="请求模型"><option value="">全部请求模型</option>${requestOptions(insightsData.models, requestModel)}</select>
      <select class="select-sm" id="request-app" aria-label="应用"><option value="">全部应用</option>${requestOptions(insightsData.apps, requestApp)}</select>
      <select class="select-sm" id="request-account" aria-label="命中账号"><option value="">全部账号</option>${requestOptions(insightsData.accounts, requestAccount)}</select>
      ${requestStatus !== 'all' || requestApp || requestModel || requestAccount || requestResolved ? '<button class="text-btn" id="reset-requests">清除筛选</button>' : ''}
      ${requestResolved ? `<button type="button" class="chip" id="clear-resolved" aria-label="取消解析模型筛选">解析：${esc(requestResolved)} ×</button>` : ''}
      <div class="seg">${[1, 7, 30].map(n => `<button type="button" class="seg-btn ${insightDays === n ? 'active' : ''}" data-days="${n}">${daysLabel(n)}</button>`).join('')}</div>
    </div>
    <small role="status">${requestData ? `${requestData.truncated ? '部分记录 · ' : ''}匹配 ${num(requestData.total)} 条` : ''}</small>
  </div>
  <div class="hairline-list">
    ${requestData ? (requestData.events.map((r, i) => `<div class="hrow clickable request-row" data-request="${i}">
      <div class="hrow-main">
        <span class="pill ${r.failed ? 'err' : 'ok'}">${r.failed ? esc(r.error || '失败') : '成功'}</span>
        <button type="button" class="text-btn" data-request="${i}">${esc(r.requested_model || r.model || '请求详情')}${r.resolved_model && r.resolved_model !== (r.requested_model || r.model) ? ' → ' + esc(r.resolved_model) : ''}</button>
        ${r.decision ? `<span class="hrow-sub">P${esc(r.decision.priority)} · ${esc(decisionLabel(r.decision))}</span>` : ''}
        <span class="hrow-sub">${esc(r.app)} · ${esc(r.account)}${r.failed && r.fail_summary ? ' · ' + esc(truncate(r.fail_summary, 72)) : ''}</span>
      </div>
      <div class="hrow-metrics"><span class="hrow-sub">${ms(r.ttft_ms)} / ${ms(r.latency_ms)}</span><span class="hrow-sub">${date(r.at)}</span></div>
      ${poolButton(r.resolved_model || r.requested_model || r.model)}
    </div>`).join('') || '<div class="empty">暂无符合条件的请求</div>') : requestError ? `<div class="warning">${esc(requestError)} <button type="button" class="text-btn" id="retry-insights">重试</button></div>` : '<div class="empty">读取中…</div>'}
  </div>
  <div class="pagination">
    <button type="button" class="secondary" id="prev-requests" ${!requestPage ? 'disabled' : ''}>上一页</button>
    <span>${requestPage + 1} / ${Math.max(1, Math.ceil((requestData?.total || 0) / 50))}</span>
    <button type="button" class="secondary" id="next-requests" ${!requestData || (requestPage + 1) * 50 >= requestData.total ? 'disabled' : ''}>下一页</button>
  </div>`;
}

// --- Main Render & Navigation ---
function paintDynamicBars() {
  $$('[data-width]').forEach(el => { el.style.width = Math.max(0, Math.min(100, Number(el.dataset.width) || 0)) + '%'; });
  $$('[data-height]').forEach(el => { el.style.height = Math.max(0, Math.min(100, Number(el.dataset.height) || 0)) + '%'; });
  $$('[data-left]').forEach(el => { el.style.left = Math.max(0, Math.min(100, Number(el.dataset.left) || 0)) + '%'; });
  $$('[data-tint]').forEach(el => { el.style.setProperty('--p', Number(el.dataset.tint) || 0); });
  $$('[data-bg]').forEach(el => { if (el.dataset.bg) el.style.backgroundColor = el.dataset.bg; });
}

const routeAliases = {
  overview: 'overview',
  forecast: 'overview',
  stream: 'stream',
  'usage-consumers': 'usage-consumers',
  usage: 'usage-consumers',
  'usage-providers': 'usage-providers',
  slots: 'slots',
  accounts: 'accounts',
  keys: 'accounts',
  dispatch: 'accounts',
  routing: 'accounts',
  system: 'system',
  logs: 'system',
  changes: 'system',
  requests: 'system',
  settings: 'system'
};

function updateSystemBadge() {
  const b = $('#nav-system-badge');
  if (!b || !healthData) return;
  const cu = healthData.core_update || {};
  const pl = healthData.plugins || {};
  const cuErr = ['conflict', 'test_failed', 'rolled_back', 'fetch_error', 'error'].includes(cu.state);
  const updCount = (pl.updates_count || 0) + (cu.state === 'update_available' ? 1 : 0);
  if (cuErr) {
    b.textContent = '异常';
    b.className = 'nav-badge err';
  } else if (updCount > 0) {
    b.textContent = `${updCount} 更新`;
    b.className = 'nav-badge';
  } else {
    b.textContent = '';
    b.className = 'nav-badge';
  }
}

function restoreControl(el) {
  if (!el) return;
  if (el.isConnected) { el.focus({ preventScroll: true }); return; }
  let replacement = el.id ? document.getElementById(el.id) : null;
  if (el.dataset?.field) {
    replacement = [...$$('#dispatch [data-field]')].find(x =>
      x.dataset.field === el.dataset.field && x.dataset.identity === el.dataset.identity);
  }
  if (el.name === 'routing-strategy') replacement = [...$$('[name="routing-strategy"]')].find(x => x.value === el.value);
  for (const key of ['account', 'channelId', 'editSlot', 'slotQuickModel', 'acctab', 'accfilter']) {
    if (el.dataset?.[key]) {
      replacement = [...$$('#view button, #view select')].find(x => x.dataset[key] === el.dataset[key]);
      break;
    }
  }
  replacement?.focus?.({ preventScroll: true });
}

function usageQuery() {
  const q = new URLSearchParams({ window: unifiedWindow, scope: view === 'usage-consumers' ? unifiedScope : 'all' });
  if (view === 'usage-providers' && unifiedProvider) q.set('provider', unifiedProvider);
  if (view !== 'overview') for (const k of ['model', 'project', 'agent']) if (uFilters[k]) q.set(k, uFilters[k]);
  return q.toString();
}
function resetStreamPosition() {
  streamPage = 0;
  streamBefore = null;
  streamPreviousSlices = [];
}
function streamQuery() {
  const home = view === 'overview';
  return new URLSearchParams({ page: String(home ? 0 : streamPage), size: '50', filter: home ? 'all' : streamFilter,
    ...(!home && streamBefore ? { before: streamBefore } : {}),
    ...(!home && streamProvider ? { provider: streamProvider } : {}),
    ...(!home && streamDevice ? { device: streamDevice } : {}),
    ...(!home && streamQ.trim() ? { q: streamQ.trim() } : {})
  }).toString();
}
function syncReadContexts() {
  if (['overview', 'usage-consumers', 'usage-providers'].includes(view)) {
    const key = usageQuery();
    if (unifiedKey && unifiedKey !== key) { unifiedData = null; unifiedError = ''; unifiedKey = ''; }
    unifiedLoading = unifiedPending === key;
  }
  if (['overview', 'stream'].includes(view)) {
    const key = streamQuery();
    if (streamKey && streamKey !== key) { streamData = null; streamError = ''; streamKey = ''; streamReadAt = 0; }
    streamLoading = streamPending === key;
  }
}
function renderInitial() {
  const title = {overview:'工作台',slots:'业务模型',stream:'实时监测','usage-consumers':'谁在用','usage-providers':'谁提供',accounts:'账号与接入',system:'系统与排查'}[view] || '工作台';
  const panel = $('#view');
  panel?.setAttribute?.('aria-busy', loading && !stateError ? 'true' : 'false');
  if (panel) panel.innerHTML = `<div class="page-head"><h1>${title}</h1></div>
    ${stateError ? '<div class="empty">暂未取得网关状态。可重试读取，不会发起模型请求。</div>' :
      '<section class="initial-state" role="status"><h2>正在读取网关状态</h2><p>较慢时仍可停止等待，再尝试读取。</p><button type="button" class="secondary" id="cancel-state-read">停止等待</button></section>'}`;
  $('#notice').innerHTML = stateError ? `<div class="warning read-status" role="status"><span>${esc(stateError)}</span><button type="button" class="text-btn" data-retry-state="1">重试</button></div>` : '';
  $$('.nav').forEach(n=>{ const active=n.dataset.view===view; n.classList.toggle('active',active); if(active)n.setAttribute('aria-current','page'); else n.removeAttribute?.('aria-current'); });
}
function render() {
  if (inputComposing) return;
  if (!state) { renderInitial(); return; }
  $('#view').setAttribute?.('aria-busy','false');
  syncReadContexts();
  if ($('#yaml-panel')) yamlOpen = $('#yaml-panel').open;
  if ($('#quota-failures')) quotaFailuresOpen = $('#quota-failures').open;
  const streamWrap = $('#view').querySelector?.('.stream-wrap');
  const tableScrollLeft = streamWrap?.scrollLeft || 0;
  const focus = $('#view').contains?.(document.activeElement) ? document.activeElement : null;
  const selection = focus && typeof focus.selectionStart === 'number' ? [focus.selectionStart, focus.selectionEnd, focus.selectionDirection] : null;
  const moreOpen = view === 'overview' && $('#recovery-more')?.open;
  globalThis.HGCharts?.disposeAll?.();
  if ($('#nav-count')) $('#nav-count').textContent = state.accounts.length;
  const slotsBadge = $('#nav-slots-badge');
  if (slotsBadge) {
    const errN = slotsData?.summary?.error || 0;
    const warnN = slotsData?.summary?.warn || 0;
    slotsBadge.textContent = errN > 0 ? `${errN} 异常` : warnN > 0 ? `${warnN} 告警` : (slotsData?.summary?.total ? String(slotsData.summary.total) : '');
    slotsBadge.className = 'nav-badge' + (errN > 0 ? ' err' : warnN > 0 ? ' warn' : '');
  }
  updateSystemBadge();

  $$('.nav').forEach(n => {
    const isCur = n.dataset.view === view;
    if (isCur) document.title = ({dispatch:'调度视图', requests:'请求明细', changes:'变更历史', logs:'运行日志', settings:'内核与维护', keys:'客户端密钥', routing:'转发与渠道'}[currentRoute()] || n.firstChild.textContent) + ' · HG';
    if (isCur && !n.classList.contains('active')) {
      const bar = n.parentElement;
      const delta = n.getBoundingClientRect().left - bar.getBoundingClientRect().left;
      if (delta < 0 || delta + n.offsetWidth > bar.clientWidth) {
        bar.scrollLeft += delta - (bar.clientWidth - n.offsetWidth) / 2;
      }
    }
    n.classList.toggle('active', isCur);
    if (isCur) n.setAttribute('aria-current', 'page');
    else n.removeAttribute('aria-current');
  });

  $('#view').innerHTML = view === 'overview' ? overviewView()
    : view === 'slots' ? slotsView()
    : view === 'stream' ? streamView()
    : view === 'usage-consumers' ? consumersView()
    : view === 'usage-providers' ? providersView()
    : view === 'accounts' ? accountsView()
    : systemView();

  if (moreOpen && $('#recovery-more')) $('#recovery-more').open = true;
  paintDynamicBars();
  mountCharts();
  $('#notice').innerHTML = (stateError ? `<div class="warning read-status" role="status"><span>${esc(stateError)}${state.observed_at ? '（最后读取 ' + esc(clockSec(state.observed_at)) + ' JST）' : ''}</span><button type="button" class="text-btn" data-retry-state="1">重试</button></div>` : '') +
    ((state.errors || []).length ? `<div class="warning">${state.errors.map(esc).join('；')}</div>` : '');
  const newWrap = $('#view').querySelector?.('.stream-wrap');
  if (newWrap) newWrap.scrollLeft = tableScrollLeft;
  restoreControl(focus);
  if (selection && document.activeElement?.id === focus.id) document.activeElement.setSelectionRange?.(...selection);
}

function currentRoute() {
  if (view === 'accounts') return accTab === 'pool' ? 'accounts' : accTab;
  if (view === 'system') return sysTab === 'maint' ? 'settings' : sysTab;
  return view;
}

function applyRoute(route) {
  if (!Object.hasOwn(routeAliases, route)) return false;
  if (view !== routeAliases[route]) usageSearch = '';
  view = routeAliases[route];
  if (view === 'accounts') accTab = route === 'accounts' ? 'pool' : route;
  if (view === 'system') sysTab = route === 'settings' ? 'maint' : route === 'system' ? 'requests' : route;
  return true;
}

function go(v) {
  if ($('#yaml-panel')) yamlOpen = $('#yaml-panel').open;
  if ($('#quota-failures')) quotaFailuresOpen = $('#quota-failures').open;
  if (!applyRoute(v)) return;
  location.hash = currentRoute();
  render();
  window.scrollTo?.(0, 0);
  if (state) ensureInsights();
}

// --- Modal Drawers & Confirmation ---
function openDrawer(html, wide = false) {
  const d = $('#drawer');
  if (!d.open) drawerOpener = document.activeElement;
  d.classList.toggle('wide', Boolean(wide));
  $('#drawer-body').innerHTML = html;
  paintDynamicBars();
  if (!d.open) d.showModal();
}

function askConfirm({ eyebrow = '确认操作', title, desc, okText = '确认执行', danger = true }) {
  const dlg = $('#confirm-dialog');
  if (dlg.open) return Promise.resolve(false);
  dlg.setAttribute('aria-describedby', 'confirm-desc');
  $('#confirm-eyebrow').textContent = eyebrow;
  $('#confirm-title').textContent = title;
  $('#confirm-desc').textContent = desc;
  const okBtn = $('#confirm-ok');
  okBtn.textContent = okText;
  okBtn.className = danger ? 'danger-btn' : 'primary';
  dlg.returnValue = '';
  return new Promise(resolve => {
    dlg.addEventListener('close', () => {
      const ok = dlg.returnValue === 'confirm';
      dlg.returnValue = '';
      resolve(ok);
    }, { once: true });
    dlg.showModal();
    $('#confirm-cancel')?.focus?.();
  });
}

function renderGrantSection(a) {
  if (!supportsResetGrant(a)) return '';
  const cached = grantCache.get(a.id);
  const title = a.provider === 'codex' ? 'Codex 速率重置卡' : 'Claude 重置券';
  let body = '<p class="hrow-sub">点击查询核验当前账号可用重置权益（只读不消耗）。</p>';
  if (cached?.loading) body = '<p class="hrow-sub">查询中…</p>';
  else if (cached?.error) body = `<p class="form-error">${esc(cached.error)}</p>`;
  else if (cached?.data) {
    const d = cached.data, grants = Array.isArray(d.grants) ? d.grants : [];
    if (!grants.length && !(d.available_count > 0)) body = `<p class="hrow-sub">${esc(d.message || '当前无可用重置卡')}</p>`;
    else {
      body = grants.map(g => {
        const gid = g.grant_id ?? g.id ?? '', det = g.details || {};
        const usable = Boolean(g.usable ?? g.usable_now ?? (g.status === 'available' || g.status === 'usable'));
        const wins = Array.isArray(g.windows) ? g.windows.map(wname).join(' / ') : '当前限额窗口';
        const left = g.resets_left ?? det.resets_left, tot = g.resets_total ?? det.resets_total;
        return `<div class="grant-card ${usable ? 'usable' : ''}">
          <div><strong>${esc(g.title || gid || '重置卡')}</strong><div class="hrow-sub">${esc(wins)}${Number.isFinite(left) && Number.isFinite(tot) ? ` · 剩余次数 ${left}/${tot}` : ''}</div></div>
          ${usable ? `<button type="button" class="primary" data-use-grant="${esc(gid)}" data-grant-account="${esc(a.id)}" data-grant-title="${esc(g.title || '重置卡')}" data-grant-windows="${esc(wins)}">使用</button>` : ''}
        </div>`;
      }).join('');
    }
  }
  return `<div class="sub-panel"><div class="form-section-head"><h3>${title}</h3><button type="button" class="secondary" data-query-grants="${esc(a.id)}" ${!a.enabled || cached?.loading ? 'disabled' : ''}>查询重置卡</button></div>${body}</div>`;
}

function renderQuotaDetailSection(qEntry) {
  if (!qEntry) return '';
  const wins = Array.isArray(qEntry.windows) ? qEntry.windows : [];
  const bp = qEntry.billing_period;
  const bpLine = bp && (bp.start_at_ms || bp.end_at_ms)
    ? `<div class="detail-line"><span>订阅账期（非重置保证）</span><span class="mono">${esc(date(bp.start_at_ms))} → ${esc(date(bp.end_at_ms))}</span></div>`
    : '';
  const planText = qEntry.plan?.name ? `${qEntry.plan.name}${qEntry.plan.verified ? '' : '（未核实）'}` : '未返回';
  const rec = qEntry.next_recovery || {};
  const recLine = Number.isFinite(rec.estimated_recovery_at_ms)
    ? `<div class="detail-line"><span>预计恢复</span><span class="mono">${esc(relative(rec.estimated_recovery_at_ms))} · ${esc(date(rec.estimated_recovery_at_ms))} (${esc(qualityLabel(rec.confidence))})</span></div>`
    : '';
  const winRows = wins.length ? `<div class="quota-win-list">${wins.map(w => {
    const scopeLabel = w.scope && w.scope !== 'shared_pool' ? ` · ${w.scope}` : '';
    const bd = Array.isArray(w.breakdown) && w.breakdown.length
      ? `<div class="hrow-sub">分项：${w.breakdown.map(b => `${esc(b.product)} ${pct(b.used_percent)}%`).join(' · ')}</div>`
      : '';
    const noteLine = w.reset?.note ? `<div class="hrow-sub">${esc(w.reset.note)}</div>` : '';
    return `<div class="quota-win-item">
      <div class="quota-win-top">
        <span><strong>${esc(wname(w.window))}</strong>${esc(scopeLabel)} <span class="pill ${qualityTone(w.data_quality)}">${esc(qualityLabel(w.data_quality))}</span></span>
        <span class="mono"><b>${quotaWindowStale(w) && w.data_quality !== 'unknown' ? '上次 ' : ''}${esc(formatWindowAmount(w))}</b></span>
      </div>
      <div class="quota-win-meta">
        <span>重置：${esc(formatWindowResetText(w.reset))}</span>
        <span>采样：${esc(syncAgo(w.sampled_at_ms))} (${esc(w.source?.method || 'unknown')})</span>
      </div>
      ${(() => {
        const cap = quotaCapacityWindow(qEntry.entry_id, w.window);
        if (!cap || w.scope_type && w.scope_type !== 'shared_pool' || !Number.isFinite(cap.full_usd) || cap.full_usd <= 0) return '';
        const tokStr = formatCapTokens(cap.full_tokens);
        const currentPct = w.usage?.remaining_percent;
        const current = !stateError && qEntry.data_quality !== 'unknown' && !quotaWindowStale(w) &&
          Number.isFinite(w.sampled_at_ms) && w.sampled_at_ms > 0 && w.sampled_at_ms <= Date.now() + 60000 && Date.now() - w.sampled_at_ms <= 3600000 &&
          Number.isFinite(currentPct) && currentPct >= 0 && currentPct <= 100 && Number.isFinite(cap.full_usd);
        const remStr = current ? ` · 剩余 API 等值 ≈ ${formatCapUsd(cap.full_usd * currentPct / 100)}` : '';
        const cycHtml = Array.isArray(cap.cycles) && cap.cycles.length
          ? `<div class="hrow-sub mono">实测反推：${cap.cycles.slice(0, 2).map(c => `${c.used_from_pct}%→${c.used_to_pct}% 耗 $${c.spent_usd} ⇒ 满额 ${formatCapUsd(c.full_usd)}`).join(' ｜ ')}</div>`
          : '';
        return `<div class="hrow-sub mono cap-detail">推算满额：<b>≈ ${esc(formatCapUsd(cap.full_usd))}</b>${tokStr ? `（~${esc(tokStr)}）` : ''}${esc(remStr)} · ${esc(capConfidenceLabel(cap.confidence))}</div>${cycHtml}`;
      })()}
      ${bd}${noteLine}
    </div>`;
  }).join('')}</div>` : `<p class="hrow-sub">${esc(qEntry.status?.reason || qEntry.plan?.note || '该来源未返回只读额度窗口（不视为无限）')}</p>`;
  return `<div class="sub-panel">
    <div class="form-section-head"><h3>额度与恢复明细</h3><span class="pill ${qualityTone(qEntry.data_quality)}">${esc(qualityLabel(qEntry.data_quality))}</span></div>
    <div class="detail-list">
      <div class="detail-line"><span>来源类别 / 套餐</span><span>${esc(qEntry.source?.canonical_provider || '—')} · ${esc(planText)}</span></div>
      ${bpLine}${recLine}
    </div>
    ${winRows}
  </div>`;
}

function detail(id, openGrants = false) {
  const a = (state?.accounts || []).find(x => x.id === id);
  if (!a) return;
  const qEntry = quotaEntryFor(a.id);
  const isOAuth = a.kind !== 'api_key', cds = cooldownItems(a);
  const cdKind = cooldownKind(a);
  const cdBannerTitle = cooldownScopeLabel(a) + (cdKind === 'overload' ? ' · 上游临时过载冷却（非额度耗尽）' : cdKind === 'rate_limit' ? ' · 处于限流冷却状态' : '');
  const cdDetailRows = cds.length ? `<div class="cooldown-list">${cds.map(cd => {
    const scope = cooldownScope(cd);
    const countdown = cooldownCountdown(cd);
    const recoverAt = Number.isFinite(cd.retry_at) ? `${date(cd.retry_at)} JST` : '';
    const timing = [countdown, recoverAt].filter(Boolean).join(' · ');
    return `<div class="cooldown-item">
      <span class="mono">${esc(scope)}</span>
      <span class="cooldown-reason">${esc(cooldownReasonText(cd))}</span>
      <span class="hrow-sub mono">${esc(timing || '最早可重试时间未知')}</span>
    </div>`;
  }).join('')}</div>` : '';
  const creditDetail = hasCreditsBalance(a) ? `<div class="detail-line"><span>额外额度 (Credits)</span><span class="mono">${esc(formatCredits(a.credits, true))}${a.credits?.overage_limit_reached ? ' · 已达上限' : ''}</span></div>` : '';
  openDrawer(`<p class="eyebrow">账号详情</p>
    <h2 id="drawer-title">${esc(a.note || provider(qEntry?.source?.provider || a.provider))}</h2>
    <p class="hrow-sub">${esc(a.email || a.label)}</p>
    ${accountRequestsButton(a.id)}
    <form class="actions" id="account-note-form" data-account-id="${esc(a.id)}">
      <input class="search-sm" id="account-note-input" aria-label="账号备注" maxlength="64" placeholder="添加备注名…" value="${esc(a.note || '')}">
      <button type="submit" class="secondary">保存备注</button>
    </form>
    ${hasCooldown(a) ? `<div class="banner warn"><span>${esc(cdBannerTitle)}</span>${isOAuth ? `<button type="button" class="secondary" data-reset-cooldown="${esc(a.id)}">清除冷却</button>` : ''}</div>${cdDetailRows}` : ''}
    ${renderQuotaDetailSection(qEntry)}
    ${renderCodexQualitySection(a)}
    ${renderGrantSection(a)}
    <div class="detail-list">
      <div class="detail-line"><span>状态</span><span>${esc(healthLabel(a))}</span></div>
      ${creditDetail}
      <div class="detail-line"><span>类型</span><span>${isOAuth ? 'OAuth 订阅' : 'API Key'}</span></div>
      <div class="detail-line"><span>优先级 / 权重</span><span>P${esc(a.priority ?? 0)} / ${esc(a.weight ?? 1)}</span></div>
      ${isOAuth ? `<div class="detail-line"><span>凭证到期</span><span>${date(a.expires_at)}</span></div>` : ''}
    </div>
    <div class="actions">
      <button type="button" class="primary" data-refresh-account="${esc(a.id)}" ${!a.enabled || !a.refresh_supported || quotaBusy || quotaAccountBusy.has(a.id) ? 'disabled' : ''}>刷新额度</button>
      ${!isOAuth ? '<span class="hrow-sub">API Key 不支持单号实测，凭证测试仅适用于 OAuth。</span>' : a.verify_supported === false ? '<span class="hrow-sub">缺少认证索引，暂不支持单号实测。</span>' : `<button type="button" class="secondary" data-verify-account="${esc(a.id)}" ${a.enabled ? '' : 'disabled'}>真实请求测试</button>`}
      <button type="button" class="secondary" data-toggle-account="${esc(a.id)}">${a.enabled ? '停用' : '启用'}</button>
      ${isOAuth ? `<button type="button" class="secondary" data-reauth-account="${esc(a.id)}" data-reauth-provider="${esc(a.provider)}">重新授权</button>` : ''}
      ${isOAuth ? `<button type="button" class="secondary" data-export-account="${esc(a.id)}">导出 JSON</button>` : ''}
      <button type="button" class="danger-btn" data-delete-account="${esc(a.id)}" data-delete-label="${esc(a.label)}">删除</button>
    </div>
    <p id="account-result" class="hrow-sub" role="status"></p>
    ${isOAuth ? `<details class="sub-panel"><summary>优先级、权重与单号屏蔽</summary>
      <form id="account-fields-form" data-account-id="${esc(a.id)}">
        <div class="inline-fields">
          <label class="field" for="af-priority">优先级<input type="number" id="af-priority" required min="-100000" max="100000" value="${esc(a.priority ?? 0)}"></label>
          <label class="field" for="af-weight">权重<input type="number" id="af-weight" required min="0" max="1000000" value="${esc(a.weight ?? 1)}"></label>
        </div>
        <p class="field-hint">档位越高越优先。${state.routing?.strategy === 'weighted-round-robin' ? '同档按权重分配。' : '当前同档不按权重分配。'}</p>
        <label class="field" for="af-prefix">模型前缀<input id="af-prefix" value="${esc(a.prefix || '')}"></label>
        <label class="field" for="af-proxy">独立代理<input id="af-proxy" value="${esc(a.proxy_url || '')}"></label>
        <label class="field" for="af-excluded">屏蔽模型（每行一个）<textarea id="af-excluded">${esc((a.excluded_models || []).join('\n'))}</textarea></label>
        <div class="actions"><button type="submit" class="primary">保存属性</button></div>
      </form>
    </details>` : ''}`, false);
  $('#account-note-form').original = a;
  if (isOAuth) $('#account-fields-form').original = a;
  if (openGrants && !grantCache.has(a.id) && a.enabled) queryResetGrants(a.id);
}

async function queryResetGrants(accountId) {
  grantCache.set(accountId, { loading: true });
  if ($('#drawer')?.open) detail(accountId);
  try { grantCache.set(accountId, { loading: false, data: await post('quota/reset-grants', { id: accountId }) }); }
  catch (e) { grantCache.set(accountId, { loading: false, error: e.message }); }
  if ($('#drawer')?.open) detail(accountId);
}

async function useResetGrant(accountId, grantId, grantTitle, grantWindows) {
  const a = state?.accounts?.find(x => x.id === accountId);
  if (!a) return;
  const ok = await askConfirm({ eyebrow: '兑换重置卡', title: '确认立即重置限额？', desc: `将为「${a.label}」兑换「${grantTitle}」（${grantWindows}），不可撤销。`, okText: '确认重置', danger: false });
  if (!ok) return;
  const payload = { id: accountId, confirm: true };
  if (grantId) payload.grant_id = grantId;
  await post('quota/reset-grants/use', payload);
  grantCache.delete(accountId);
  await load(true);
  detail(accountId);
  toast('重置卡已生效');
}

function clearPendingOAuth() {
  if (!oauth) return;
  const pending = oauth;
  oauth = null;
  post('oauth/cancel', { state: pending.state }).catch(() => {});
}

function add() {
  clearPendingOAuth();
  openDrawer(`<p class="eyebrow">添加账号</p><h2 id="drawer-title">连接新的模型账号</h2>
    <label class="field" for="oauth-proxy-url">授权代理（可选）<input id="oauth-proxy-url" placeholder="留空直连"></label>
    <div class="hairline-list">${Object.entries(providers).map(([id, [lb]]) => `<div class="hrow clickable" data-provider="${esc(id)}"><div class="hrow-main">${icon(id)}<span class="hrow-title">${esc(lb)}</span></div><div></div><div class="hrow-act">OAuth 授权 ›</div></div>`).join('')}</div>
    <div class="actions"><button type="button" class="secondary" id="import-file">导入 JSON 凭证</button><button type="button" class="secondary" id="add-api-key">添加 API 渠道</button></div>`, false);
}

function importForm() {
  openDrawer(`<p class="eyebrow">导入凭证</p><h2 id="drawer-title">导入 OAuth 凭证文件</h2>
    <form id="import-credential-form">
      <label class="field" for="credential-file">选择 JSON 文件<input type="file" id="credential-file" accept="application/json,.json" required></label>
      <label class="check-tile"><input type="checkbox" id="import-overwrite"><span><strong>允许覆盖同名已有账号</strong><small>匹配已有凭证时直接原位更新</small></span></label>
      <div class="actions"><button type="submit" class="primary full">导入</button></div>
      <p class="form-error" id="form-error" role="alert"></p>
    </form>`, false);
}

function openChannelEditor(editIdx = null) {
  const existing = editIdx !== null ? normalizeChannels()[editIdx] : null;
  if (editIdx !== null && !existing) return toast('渠道已变更，请刷新后重试');
  const keys = Array.isArray(existing?.keys) ? existing.keys : [];
  openDrawer(`<p class="eyebrow">上游渠道</p><h2 id="drawer-title">${existing ? `编辑 ${esc(existing.name)}` : '新增上游 API 渠道'}</h2>
    <form id="channel-editor-form" data-edit-idx="${editIdx ?? ''}">
      <div class="inline-fields">
        <label class="field" for="ch-provider">类型<select id="ch-provider" ${existing ? 'disabled' : ''}>${Object.entries(channelProviderNames).map(([k, lb]) => `<option value="${esc(k)}" ${existing?.provider === k ? 'selected' : ''}>${esc(lb)}</option>`).join('')}</select>${existing ? '<span class="field-hint">更换类型请新建渠道</span>' : ''}</label>
        <label class="field" for="ch-name">名称<input id="ch-name" required value="${esc(existing?.name || '')}"></label>
      </div>
      <label class="field" for="ch-url">接口地址<input id="ch-url" value="${esc(existing?.base_url || '')}" placeholder="https://... 或 http://127.0.0.1:..."></label>
      <div class="inline-fields">
        <label class="field" for="ch-prefix">前缀<input id="ch-prefix" value="${esc(existing?.prefix || '')}"></label>
        <label class="field" for="ch-priority">优先级<input type="number" id="ch-priority" required min="-100000" max="100000" value="${esc(existing?.priority ?? 0)}"></label>
        ${existing ? '' : '<label class="field" for="ch-weight">新 Key 权重<input type="number" id="ch-weight" required min="1" max="1000000" value="1"></label>'}
      </div>
      ${keys.length ? `<div class="field">保留已有 Key（取消勾选将移除）${keys.map(k => `<div class="channel-key">
        <label><input type="checkbox" name="keep-channel-key" data-key-index="${esc(k.index)}" checked> <span class="mono">${esc(k.masked_key)}</span></label>
        <label>权重<input type="number" data-key-weight="${esc(k.index)}" aria-label="Key ${esc(k.index + 1)} 权重" min="0" max="1000000" required value="${esc(k.weight ?? 1)}"></label>
      </div>`).join('')}<span class="field-hint">权重 0 表示停用；同档按权重分配时正权重才影响比例。</span></div>` : ''}
      <label class="field" for="ch-new-keys">新增 API Key（每行一把${existing ? '，默认权重 1' : ''}）<textarea id="ch-new-keys" autocomplete="off" spellcheck="false"></textarea></label>
      <label class="field" for="ch-models">模型映射（源 -> 别名，每行一条）<textarea id="ch-models">${esc(formatChannelModels(existing?.models))}</textarea></label>
      <label class="field" for="ch-headers">自定义请求头<textarea id="ch-headers">${esc(Object.entries(existing?.headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n'))}</textarea></label>
      <div class="actions"><button type="submit" class="primary">核对并保存</button>${existing ? '<button type="button" class="danger-btn" data-delete-channel="current">删除渠道</button>' : ''}</div>
      <p class="form-error" id="form-error" role="alert"></p>
    </form>`, true);
  $('#channel-editor-form').original = existing;
}

function channelIdentity(ch) {
  if (!ch?.revision || !Number.isInteger(ch.index)) throw Error('缺少渠道版本，请刷新并重新打开');
  return { provider: ch.provider, orig_provider: ch.provider, orig_name: ch.name, index: ch.index, revision: ch.revision };
}

function channelChanges(ch, fields, newKeys, retained) {
  const { provider: type, ...values } = fields;
  if (ch && ch.provider !== type) throw Error('编辑时不能更换渠道类型');
  if (ch) delete values.weight;
  const { lines, patch } = changedFields(ch || {}, values);
  const payload = ch ? { ...channelIdentity(ch), ...patch } : { ...fields };
  if (newKeys.length) {
    payload.keys = newKeys;
    lines.push(`新增 ${newKeys.length} 把 Key`);
  }
  const removed = [];
  if (ch) {
    const weights = {};
    for (const key of ch.keys || []) {
      if (!retained.has(key.index)) { removed.push(key.index + 1); continue; }
      const weight = retained.get(key.index);
      if (weight === (key.weight ?? 1)) continue;
      weights[key.index] = weight;
      lines.push(`Key ${key.index + 1} 权重：${key.weight ?? 1} → ${weight}${weight === 0 ? '（停用）' : key.weight === 0 ? '（启用）' : ''}`);
    }
    if (removed.length) {
      payload.keep_key_indexes = [...retained.keys()];
      lines.push(`移除 Key：${removed.join('、')}`);
    }
    if (Object.keys(weights).length) payload.key_weights = weights;
  }
  return { payload, lines, danger: Boolean(removed.length || Object.values(payload.key_weights || {}).includes(0)) };
}

async function saveChannelForm(form) {
  const ch = form.original;
  const base_url = $('#ch-url').value.trim();
  if (base_url && base_url !== ch?.base_url && !isAllowedChannelUrl(base_url)) throw Error('接口地址仅支持 https:// 或本机 127.0.0.1');
  const fields = {
    provider: $('#ch-provider').value, name: $('#ch-name').value.trim(), base_url,
    prefix: $('#ch-prefix').value.trim(), priority: Number($('#ch-priority').value),
    headers: parseHeadersText($('#ch-headers').value), models: parseChannelModels($('#ch-models').value)
  };
  if (ch && $('#ch-headers').value === $('#ch-headers').defaultValue) delete fields.headers;
  if (ch && $('#ch-models').value === $('#ch-models').defaultValue) delete fields.models;
  if (!ch) fields.weight = Number($('#ch-weight').value);
  const retained = new Map();
  for (const input of form.querySelectorAll('[name="keep-channel-key"]:checked')) {
    const index = Number(input.dataset.keyIndex);
    retained.set(index, Number(form.querySelector(`[data-key-weight="${index}"]`).value));
  }
  const newKeys = [...new Set(linesOf($('#ch-new-keys').value))];
  if (!retained.size && !newKeys.length) throw Error('请至少保留或新增一把 Key');
  const { payload, lines, danger } = channelChanges(ch, fields, newKeys, retained);
  if (!await confirmChanges(`${ch ? '修改' : '新增'}${channelProviderNames[fields.provider]}渠道 · ${ch?.name || fields.name}`, lines, danger)) return;
  await post('channels/save', payload);
  $('#drawer').close();
  await load(true);
  toast('渠道已保存');
}

async function saveAccountForm(form) {
  const a = form.original;
  const note = form.id === 'account-note-form';
  const values = note ? { note: $('#account-note-input').value.trim() } : {
    priority: Number($('#af-priority').value), weight: Number($('#af-weight').value),
    prefix: $('#af-prefix').value.trim(), proxy_url: $('#af-proxy').value.trim(),
    excluded_models: linesOf($('#af-excluded').value)
  };
  const before = { priority: 0, prefix: '', proxy_url: '', excluded_models: [], note: '', ...a, weight: a.weight ?? 1 };
  const { patch, expected, lines } = changedFields(before, values);
  if ('weight' in patch) expected.weight = a.weight ?? null;
  if (!await confirmChanges(`修改${note ? '备注' : '账号属性'} · ${a.email || a.label}`, lines)) return;
  await post(note ? 'accounts/note' : 'accounts/fields', { id: a.id, ...patch, expected });
  await load(true);
  if ($('#drawer').open && form.isConnected) detail(a.id);
  toast(note ? '备注已保存' : '属性已保存');
}

function openDevicesDrawer() {
  const devs = unifiedData?.registered_devices || [];
  openDrawer(`<p class="eyebrow">跨平台采集</p><h2 id="drawer-title">同步节点心跳（${devs.length}）</h2>
    <div class="hairline-list">${devs.map(dv => {
      const stale = !dv.last_sync_at_ms || (Date.now() - dv.last_sync_at_ms) > 3600000;
      return `<div class="hrow"><div class="hrow-main"><span class="hrow-title">${esc(dv.display_name || dv.device_id)}</span><span class="hrow-sub">${esc(dv.platform)} · 累计 ${num(dv.total_events)} 条</span></div><div class="hrow-metrics"><span class="hrow-sub">${syncAgo(dv.last_sync_at_ms)}</span></div><div class="hrow-act"><span class="pill ${stale ? 'warn' : 'ok'}">${stale ? '待同步' : '在线'}</span></div></div>`;
    }).join('') || '<div class="empty">暂无同步节点</div>'}</div>`, false);
}

function openAddClientKeyDrawer() {
  openDrawer(`<p class="eyebrow">客户端密钥</p><h2 id="drawer-title">生成下游连接 Key</h2>
    <form id="add-client-key-form">
      <label class="field" for="ck-alias">应用备注名<input id="ck-alias" required maxlength="32" placeholder="如：应用甲 / 应用乙 / Cursor"></label>
      <label class="field" for="ck-custom">自定义密钥（可选，留空自动生成）<input id="ck-custom" maxlength="128"></label>
      <div class="actions"><button type="submit" class="primary full">生成密钥</button></div>
      <p class="form-error" id="form-error" role="alert"></p>
    </form>`, false);
}

async function openPricesDrawer(prefill = '') {
  pricesData = await getApi('prices');
  renderPricesDrawer(prefill);
}

function renderPricesDrawer(prefill = '') {
  const list = pricesData?.prices || [];
  const q = pricesSearch.trim().toLowerCase();
  const filtered = q ? list.filter(r => String(r.model).toLowerCase().includes(q)) : list;
  const hit = prefill ? list.find(r => r.model === prefill) : null;
  const t0 = hit?.context_tiers?.[0];
  openDrawer(`<p class="eyebrow">计费参考</p><h2 id="drawer-title">模型单价表</h2>
    <div class="actions"><button type="button" class="secondary" id="sync-prices">同步官方单价</button><input class="search-sm" id="prices-search" type="search" placeholder="搜索模型…" value="${esc(pricesSearch)}"></div>
    <details class="sub-panel" ${prefill ? 'open' : ''}><summary>手动锁定模型单价</summary>
      <form id="price-save-form">
        <label class="field" for="pr-model">模型名<input id="pr-model" required value="${esc(prefill)}"></label>
        <div class="inline-fields">
          <label class="field" for="pr-in">输入 $/1M<input type="number" step="0.0001" id="pr-in" required value="${hit?.prompt_per_1m ?? ''}"></label>
          <label class="field" for="pr-out">输出 $/1M<input type="number" step="0.0001" id="pr-out" required value="${hit?.completion_per_1m ?? ''}"></label>
          <label class="field" for="pr-cr">缓存读 $/1M<input type="number" step="0.0001" id="pr-cr" value="${hit?.cache_read_per_1m ?? ''}"></label>
          <label class="field" for="pr-cw">缓存写 $/1M<input type="number" step="0.0001" id="pr-cw" value="${hit?.cache_creation_per_1m ?? ''}"></label>
        </div>
        <div class="inline-fields">
          <label class="field" for="pr-tier-th">阶梯阈值<input type="number" id="pr-tier-th" value="${t0?.threshold_tokens ?? ''}"></label>
          <label class="field" for="pr-tier-in">超阈值输入<input type="number" step="0.0001" id="pr-tier-in" value="${t0?.prompt_per_1m ?? ''}"></label>
          <label class="field" for="pr-tier-out">超阈值输出<input type="number" step="0.0001" id="pr-tier-out" value="${t0?.completion_per_1m ?? ''}"></label>
        </div>
        <div class="actions"><button type="submit" class="primary">保存单价</button></div>
        <p class="form-error" id="form-error" role="alert"></p>
      </form>
    </details>
    <div class="hairline-list">${filtered.slice(0, 120).map(r => `<div class="hrow"><div class="hrow-main"><span class="hrow-title mono">${esc(r.model)}</span><span class="pill">${r.source === 'manual' ? '已锁定' : esc(r.source || '同步')}</span></div><div class="hrow-metrics"><span class="hrow-sub">$${Number(r.prompt_per_1m || 0).toFixed(2)} / $${Number(r.completion_per_1m || 0).toFixed(2)}</span></div><div class="hrow-act"><button type="button" class="text-btn" data-price-model="${esc(r.model)}">改</button></div></div>`).join('') || '<div class="empty">无匹配记录</div>'}</div>`, true);
}

function requestDetail(idx) {
  const r = requestData?.events?.[idx];
  if (!r) return;
  openDrawer(`<p class="eyebrow">请求诊断</p><h2 id="drawer-title">${esc(r.requested_model || r.model)}</h2>
    ${r.failed ? `<div class="banner err"><span>${esc(r.error || '失败')} ${r.status_code ? `(HTTP ${esc(r.status_code)})` : ''} · ${esc(r.fail_summary || '')}</span></div>` : ''}
    ${decisionHtml(r.decision)}
    <div class="actions">${accountQuotaButton(r.account_id)}${accountRequestsButton(r.account_id)}${r.resolved_model ? accountRequestsButton(r.account_id, r.resolved_model) : ''}${poolButton(r.resolved_model || r.requested_model || r.model)}</div>
    <div class="detail-list">
      ${[['时间', date(r.at)], ['应用', r.app], ['命中账号', r.account], ['解析模型', r.resolved_model || '—'], ['首字 / 总耗时', `${ms(r.ttft_ms)} / ${ms(r.latency_ms)}`], ['输入 / 输出', `${num(r.input)} / ${num(r.output)}`], ['估算费用', money(r.estimated_usd)]].map(([k, v]) => `<div class="detail-line"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('')}
    </div>`, false);
}

// --- Passkey (WebAuthn) Helpers ---
function b64uToBuf(s) {
  const pad = "=".repeat((4 - (s.length % 4)) % 4);
  const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes.buffer;
}
function bufToB64u(buf) {
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}
function guessDeviceName() {
  const ua = navigator.userAgent || "";
  const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Mac OS X/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Android/.test(ua) ? "Android" : "设备";
  const br = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : /Firefox\//.test(ua) ? "Firefox" : "";
  return br ? `${os} · ${br}` : os;
}
function openPasskeyDrawer() {
  if (!window.PublicKeyCredential) { toast("当前浏览器不支持 Passkey（需 HTTPS 访问）"); return; }
  openDrawer(`<p class="eyebrow">通行密钥</p><h2 id="drawer-title">登记本机 Passkey</h2>
    <p class="hrow-sub">登记后可直接使用 Touch ID / Face ID / 浏览器通行密钥免密登录，原管理密码仍保留为应急兜底。</p>
    <form id="passkey-register-form">
      <label class="field" for="passkey-device-name">设备名称<input id="passkey-device-name" required maxlength="48" value="${esc(guessDeviceName())}"></label>
      <div class="actions"><button type="submit" class="primary full" id="passkey-register-submit">开始验证并登记</button></div>
      <p class="form-error" id="form-error" role="alert"></p>
    </form>`, false);
}
async function registerPasskey(deviceName) {
  if (passkeyBusy) return;
  passkeyBusy = true;
  try {
    const optData = await post("passkeys/register/options", {});
    const pub = optData.options;
    pub.challenge = b64uToBuf(pub.challenge);
    pub.user.id = b64uToBuf(pub.user.id);
    if (Array.isArray(pub.excludeCredentials)) {
      pub.excludeCredentials = pub.excludeCredentials.map(c => ({ ...c, id: b64uToBuf(c.id) }));
    }
    const cred = await navigator.credentials.create({ publicKey: pub });
    if (!cred) throw Error("未收到通行密钥响应");
    const payload = {
      id: cred.id,
      rawId: bufToB64u(cred.rawId),
      type: cred.type,
      response: {
        attestationObject: bufToB64u(cred.response.attestationObject),
        clientDataJSON: bufToB64u(cred.response.clientDataJSON),
        transports: typeof cred.response.getTransports === "function" ? cred.response.getTransports() : [],
      },
    };
    const res = await post("passkeys/register/verify", {
      challenge_id: optData.challenge_id,
      credential: payload,
      name: deviceName,
    });
    if (healthData && res.passkeys) healthData.passkeys = res.passkeys;
    else await loadHealth(true);
    closeDrawer();
    render();
    toast(`Passkey「${res.item?.name || deviceName}」已登记`);
  } catch (e) {
    const msg = e && e.name === "NotAllowedError" ? "已取消或超时，请重试" : (e?.message || "登记失败");
    const errEl = $("#form-error");
    if (errEl) errEl.textContent = msg;
    else toast(msg);
  } finally {
    passkeyBusy = false;
  }
}

// --- OAuth, Export & Data Loaders ---
async function begin(p, targetAccountId = '', defaultProxy = '') {
  const proxyUrl = ($('#oauth-proxy-url')?.value || defaultProxy || '').trim();
  const res = await post('oauth/start', { provider: p, ...(targetAccountId ? { account_id: targetAccountId } : {}), ...(proxyUrl ? { proxy_url: proxyUrl } : {}) });
  oauth = { provider: p, state: res.state };
  openDrawer(`<p class="eyebrow">OAuth 授权</p><h2 id="drawer-title">连接 ${esc(provider(p))}</h2>
    <p class="hrow-sub">打开下方链接完成登录；若未自动回调，请粘贴浏览器跳转后的完整地址。</p>
    <div class="actions"><a class="primary" href="${esc(res.url)}" target="_blank" rel="noopener noreferrer">前往授权 ↗</a><button type="button" class="secondary" id="check-oauth">检查状态</button><button type="button" class="text-btn" id="cancel-oauth">取消</button></div>
    <label class="field" for="callback-url">手动粘贴回调地址（可选）<input id="callback-url" placeholder="http://localhost:.../callback?code=..."></label>
    <div class="actions"><button type="button" class="secondary" id="submit-callback">提交回调</button></div>
    <p id="oauth-status" class="hrow-sub" role="status"></p>`, false);
}

function exportUsageCsv(rows, filename) {
  const headers = ['name', 'sub', 'share_pct', 'requests', 'tokens', 'net_tokens', 'input', 'output', 'cache_write', 'cache_read', 'estimated_usd'];
  const escCsv = v => `"${String(v ?? '').replace(/"/g, '""')}"`;
  const lines = [headers.join(',')].concat((rows || []).map(r => [r.label || '', r.sub || '', r.share ?? '', r.requests ?? 0, r.tokens ?? 0, r.net_tokens ?? ((r.input || 0) + (r.output || 0)), r.input ?? 0, r.output ?? 0, r.cache_write ?? 0, r.cache_read ?? 0, r.estimated_usd ?? ''].map(escCsv).join(',')));
  const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function downloadJsonBlob(filename, obj) {
  const blob = new Blob([typeof obj === 'string' ? obj : JSON.stringify(obj, null, 2)], { type: 'application/json;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename || 'credential.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

let toastTimer = null;
function toast(text) {
  const el = $('#toast');
  if (!el) return;
  el.textContent = text;
  if (typeof el.showPopover === 'function') {
    try { el.hidePopover(); } catch {}
    try { el.showPopover(); } catch {}
  }
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.classList.remove('show');
    if (typeof el.hidePopover === 'function') {
      try { el.hidePopover(); } catch {}
    }
  }, 2600);
}

const toLogin = () => location.replace('/login' + (/^#[a-z-]{1,24}$/.test(location.hash) ? location.hash : ''));
const autoOn = () => { try { return localStorage.getItem('hg-auto') !== '0'; } catch { return true; } };

// Bound GET waits even if the transport does not resolve promptly. POSTs are not retried.
function startRead(path, deadline = 20000) {
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  let reason = '', rejectWait;
  const waiting = new Promise((_, reject) => { rejectWait = reject; });
  const cancel = (why = '已停止等待') => {
    if (reason) return;
    reason = why;
    rejectWait(Error(why));
    controller?.abort();
  };
  const timer = setTimeout(() => cancel('读取超时'), deadline);
  const fetchJson = async () => {
    const r = await fetch('/api/' + path, controller ? {signal:controller.signal} : {});
    if (r.status === 401) { toLogin(); throw Error('登录已过期'); }
    let d;
    try { d = await r.json(); } catch { throw Error(r.ok ? '返回数据不可读取' : '读取失败 (HTTP ' + r.status + ')'); }
    if (!r.ok) throw Error(d.error || '读取失败');
    return d;
  };
  return {cancel, promise:Promise.race([fetchJson(),waiting]).finally(()=>clearTimeout(timer))};
}
async function getApi(path) {
  return startRead(path, 25000).promise;
}

async function post(path, data) {
  const r = await fetch('/api/' + path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-HG-CSRF': state?.csrf || '' }, body: JSON.stringify(data) });
  const v = await r.json();
  if (r.status === 401) { toLogin(); throw Error('登录已过期'); }
  if (!r.ok) throw Error(v.error || '操作失败');
  return v;
}

async function load(force = false, automatic = false) {
  if (loading || (automatic && statePaused)) return false;
  if (!automatic) statePaused = false;
  loading = true;
  if ($('#refresh')) $('#refresh').disabled = true;
  if (!state) {
    stateError = '';
    if ($('#sync')) $('#sync').textContent = '读取中';
    renderInitial();
  } else if ($('#sync')) $('#sync').textContent = '正在更新…';
  const request = stateRequest = startRead('state', 15000);
  try {
    const next = await request.promise;
    next.accounts ||= []; next.quotas ||= []; next.settings ||= {};
    state = next;
    stateError = '';
    if (!governanceDirty()) governanceBase = govAliasesDraft = govExcludedDraft = null;
    lastLoad = Date.now();
    if ($('#sync')) $('#sync').textContent = `更新 ${clock(state.observed_at)}`;
    render();
    ensureInsights(force, automatic);
    if (!healthData || force) loadHealth(true);
    return true;
  } catch (e) {
    const reason = ['读取超时','已停止等待','登录已过期'].includes(e.message) ? e.message : '连接中断';
    stateError = reason + (state ? '，正在显示上次结果，状态未更新' : '，未取得网关状态');
    if ($('#sync')) $('#sync').textContent = reason;
    if (state) render();
    else renderInitial();
    return false;
  } finally {
    if (stateRequest === request) stateRequest = null;
    loading = false;
    if ($('#refresh')) $('#refresh').disabled = false;
  }
}

async function ensureUnifiedUsage(force = false) {
  const key = usageQuery();
  if (unifiedPending === key) return;
  if (unifiedKey === key && unifiedData && !unifiedError && !force && Date.now() - unifiedData.generated_at < 45000) {
    mountCharts();
    return;
  }
  const gen = ++unifiedGeneration;
  unifiedPending = key;
  syncReadContexts();
  unifiedError = '';
  render();
  try {
    const next = await getApi('unified-usage?' + key);
    if (gen !== unifiedGeneration || key !== usageQuery()) return;
    unifiedKey = key;
    unifiedData = next;
  } catch (e) {
    if (gen !== unifiedGeneration || key !== usageQuery()) return;
    unifiedKey = key;
    unifiedError = e.message;
  } finally {
    if (gen === unifiedGeneration) {
      unifiedPending = '';
      unifiedLoading = false;
      if (['overview', 'usage-consumers', 'usage-providers'].includes(view)) render();
    }
  }
}

async function loadStream(silent = false) {
  const key = streamQuery();
  if (streamPending === key) return;
  const gen = ++streamGeneration;
  streamPending = key;
  syncReadContexts();
  streamError = '';
  if ((!silent && view === 'stream') || (!streamData && ['overview', 'stream'].includes(view))) render();
  try {
    const next = await getApi('unified-stream?' + key);
    if (gen !== streamGeneration || key !== streamQuery()) return;
    streamKey = key;
    streamData = next;
    if (next.devices?.length) streamDevices = next.devices;
    streamReadAt = Date.now();
  } catch (e) {
    if (gen !== streamGeneration || key !== streamQuery()) return;
    streamKey = key;
    streamError = e.message;
  } finally {
    if (gen === streamGeneration) {
      streamPending = '';
      streamLoading = false;
      if (['overview', 'stream'].includes(view)) render();
    }
  }
}
function scheduleStream() {
  clearInterval(streamTimer);
  if (streamLive) {
    streamTimer = setInterval(() => {
      if (document.hidden || inputComposing || $('#drawer')?.open || $('#confirm-dialog')?.open || document.activeElement?.matches?.('input,select,textarea')) return;
      if ((view === 'stream' && streamPage === 0 && !streamBefore) || view === 'overview') loadStream(true);
    }, 10000);
  }
}

async function ensureInsights(force = false, automatic = false) {
  if (['overview', 'slots', 'accounts'].includes(view)) loadImpact(force);
  if (view === 'accounts') {
    await loadSlots(force, true);
    if (view === 'accounts' && accTab === 'dispatch') await HGRouting.preview();
    return;
  }
  if (view === 'slots') { await loadSlots(force); return; }
  if (view === 'stream') { if (!automatic || (streamLive && streamPage === 0 && !streamBefore)) await loadStream(); return; }
  if (view === 'overview') { ensureUnifiedUsage(force); loadStream(true); loadSlots(force, true); return; }
  if (['usage-consumers', 'usage-providers'].includes(view)) { await ensureUnifiedUsage(force); return; }
  if (view === 'system') {
    if (sysTab === 'changes') return HGRouting.history();
    if (sysTab === 'maint') { await loadHealth(); return; }
    if (sysTab === 'logs') { await loadLogs(); return; }
    if (insightsData && !force && insightsData.days === insightDays && Date.now() - insightsData.generated_at < 60000) { if (!requestData) await loadRequests(); return; }
    const gen = ++insightsGeneration;
    insightsError = '';
    try {
      const data = await getApi('insights?days=' + insightDays);
      if (gen !== insightsGeneration) return;
      insightsData = data;
      if (view === 'system' && sysTab === 'requests') await loadRequests();
      else requestData = null;
    } catch (e) {
      if (gen !== insightsGeneration) return;
      insightsError = e.message;
      if (view === 'system' && sysTab === 'requests') render();
    }
  }
}

async function loadRequests() {
  const gen = ++requestGeneration;
  requestData = null;
  requestError = '';
  if (view === 'system' && sysTab === 'requests') render();
  try {
    const q = new URLSearchParams({ kind: 'events', days: String(insightDays), page: String(requestPage), status: requestStatus, model: requestModel, app: requestApp, account: requestAccount });
    if (requestResolved) q.set('resolved', requestResolved);
    const d = await getApi('insights?' + q);
    if (gen !== requestGeneration) return;
    requestData = d;
  } catch (e) {
    if (gen !== requestGeneration) return;
    requestError = e.message;
  }
  if (view === 'system' && sysTab === 'requests') render();
}

async function loadLogs(forceDetail = '') {
  const kind = logsKind, target = kind === 'errors' ? forceDetail || selectedErrorFile : '';
  const gen = ++logsGeneration;
  logsLoading = true;
  logsError = '';
  if (view === 'system' && sysTab === 'logs') render();
  try {
    if (kind === 'main') {
      const next = await getApi('logs?kind=main&limit=200');
      if (gen !== logsGeneration) return;
      mainLogsData = next;
    } else {
      const next = await getApi('logs?kind=errors');
      if (gen !== logsGeneration) return;
      errorFilesData = next;
      if (target) {
        selectedErrorFile = target;
        const detail = await getApi('logs?kind=error_detail&name=' + encodeURIComponent(target));
        if (gen !== logsGeneration) return;
        errorDetailData = detail;
        errorDetailKey = target;
      }
    }
  } catch (e) {
    if (gen === logsGeneration) logsError = e.message;
  } finally {
    if (gen === logsGeneration) {
      logsLoading = false;
      if (view === 'system' && sysTab === 'logs') render();
    }
  }
}

async function loadHealth(silent = false) {
  if (healthLoading) return;
  healthLoading = true;
  try {
    healthData = await getApi('health');
    healthError = '';
    updateSystemBadge();
  } catch (e) {
    healthError = e.message;
    if (!silent) toast(e.message);
  } finally {
    healthLoading = false;
    if (view === 'system' && sysTab === 'maint') render();
  }
}

async function loadYamlConfig() {
  if (yamlState.loading || yamlSaving) return;
  if (yamlState.loaded && yamlState.yaml !== yamlState.original && !await askConfirm({
    title: '放弃未保存的配置修改？', desc: '重新读取会用服务端当前配置替换本地草稿，不会修改服务端。', okText: '放弃并重新读取'
  })) return;
  yamlState.loading = true;
  render();
  try { const d = await getApi('config/yaml'); yamlState = { loaded: true, loading: false, yaml: d.yaml || '', original: d.yaml || '', etag: d.etag || '' }; }
  catch (e) { yamlState.loading = false; toast(e.message); }
  if (view === 'system' && sysTab === 'maint') render();
}

async function refreshAll() {
  if (!state || quotaBusy || quotaAccountBusy.size) return;
  const list = activeAccounts().filter(a => a.refresh_supported);
  quotaFailures = []; quotaFailuresOpen = false;
  if (!list.length) { quotaResult = '没有支持额度查询的已启用账号'; render(); toast(quotaResult); return; }
  quotaBusy = true;
  let succeeded = 0, failed = 0;
  quotaResult = `正在查询 0 / ${list.length} 个账号（只查询额度，不发起模型推理）`;
  render();
  try {
    for (const a of list) {
      try { await post('quota/refresh', { id: a.id }); succeeded++; }
      catch (e) { failed++; quotaFailures.push({ id:a.id, label:a.note || a.label || provider(a.provider), reason:truncate(e.message, 180) }); }
      quotaResult = `正在查询 ${succeeded + failed} / ${list.length} · 成功 ${succeeded} · 失败 ${failed}`;
      render();
    }
    const loaded = await load(true);
    quotaResult = `额度查询完成：成功 ${succeeded} / ${list.length}，失败 ${failed}${failed ? '（失败账号仍显示原读数）' : ''}${loaded ? '' : '；界面回读未确认'}`;
  } finally {
    quotaBusy = false;
    render();
    toast(quotaResult);
  }
}

// --- Delegated Events (Zero Inline Handlers) ---
document.addEventListener('compositionstart', () => { inputComposing = true; });
document.addEventListener('compositionend', () => { inputComposing = false; });
document.addEventListener('input', e => {
  const t = e.target;
  if (e.isComposing || inputComposing) return;
  if (t.form?.id === 'routing-form') { editRouting(t); return; }
  if (t.id === 'sl-fallbacks') t.dataset.modified = '1';
  if (t.id === 'alias-src') aliasDraft.src = t.value;
  if (t.id === 'alias-dst') aliasDraft.dst = t.value;
  if (t.id === 'stream-search') {
    streamQ = t.value; resetStreamPosition();
    render();
    clearTimeout(streamSearchTimer);
    streamSearchTimer = setTimeout(() => { if (view === 'stream') loadStream(); }, 180);
    return;
  }
  if (t.id === 'usage-table-search' || t.id === 'search' || t.id === 'logs-filter' || t.id === 'prices-search') {
    const pos = t.selectionStart;
    if (t.id === 'usage-table-search') { usageSearch = t.value; render(); }
    else if (t.id === 'search') { accSearch = t.value; render(); }
    else if (t.id === 'logs-filter') { logsFilter = t.value; render(); }
    else { pricesSearch = t.value; renderPricesDrawer(); }
    const next = document.getElementById(t.id);
    if (next) { next.focus(); next.setSelectionRange(pos, pos); }
  }
  if (t.id === 'yaml-editor') yamlState.yaml = t.value;
  if (t.id === 'excl-models-text' && govExcludedDraft) govExcludedDraft[$('#excl-prov')?.value || 'codex'] = t.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
});

document.addEventListener('change', async e => {
  const t = e.target;
  if (t.form?.id === 'routing-form') { editRouting(t); return; }
  if (t.id === 'account-platform') { accFilter = t.value; render(); return; }
  if (t.name === 'keep-channel-key') {
    t.form.querySelector(`[data-key-weight="${Number(t.dataset.keyIndex)}"]`).disabled = !t.checked;
    return;
  }
  if (t.id === 'sl-kind') {
    const model = $('#sl-model'), list = slotsData?.available_models || [];
    const current = list.find(m => m.id === model.value);
    const selected = modelFit(current, t.value) === false ? '' : model.value;
    model.innerHTML = '<option value="">请选择主模型</option>' + buildModelOptionsHtml(selected, list, slotsData?.cooling_models, t.value);
    return;
  }
  if (t.id === 'sl-model') {
    const old = t.form.original;
    const area = $('#sl-fallbacks');
    if (old && !area.dataset.modified) {
      area.value = promoteModel(old, t.value).fallbacks.join('\n');
    }
    return;
  }
  if (t.dataset?.slotQuickModel) {
    const sid = t.dataset.slotQuickModel;
    const slot = (slotsData?.slots || []).find(x => x.id === sid);
    if (!slot || t.value === slot.model) return;
    const next = promoteModel(slot, t.value);
    t.value = slot.model;
    try {
      if (!await saveSlotChanges(slot, next)) return;
      await loadSlots(true);
      toast(`${slot.system} · ${slot.label} 已切至 ${next.model}`);
    } catch (err) {
      toast(err.message);
      await loadSlots(true);
    }
    return;
  }
  if (t.id === 'disabled-toggle') { includeDisabled = t.checked; render(); }
  if (t.id === 'auto-refresh') { try { localStorage.setItem('hg-auto', t.checked ? '1' : '0'); } catch {} schedule(); }
  if (t.id === 'usage-device-select') { unifiedScope = t.value || 'all'; unifiedData = null; cDrill = { catId: '', appId: '' }; render(); ensureUnifiedUsage(true); }
  if (t.id === 'stream-device') { streamDevice = t.value; resetStreamPosition(); loadStream(); }
  if (t.id === 'stream-provider') { streamProvider = t.value; resetStreamPosition(); loadStream(); }
  if (t.id === 'impact-model') { impactModel = t.value; render(); }
  if (['request-status', 'request-model', 'request-app', 'request-account'].includes(t.id)) {
    requestStatus = $('#request-status').value; requestModel = $('#request-model').value; requestApp = $('#request-app').value;
    requestAccount = $('#request-account').value; requestPage = 0; loadRequests();
  }
  if (t.id === 'alias-prov') aliasDraft.provider = t.value;
  if (t.id === 'excl-prov' && govExcludedDraft) { excludedProvider = t.value; $('#excl-models-text').value = (govExcludedDraft[t.value] || []).join('\n'); }
});

document.addEventListener('submit', async e => {
  const form = e.target;
  if (form.getAttribute('method') === 'dialog') return;
  e.preventDefault();
  const btn = form.querySelector('button[type="submit"]');
  if (btn) btn.disabled = true;
  try {
    if (form.id === 'account-note-form' || form.id === 'account-fields-form') {
      await saveAccountForm(form);
    } else if (form.id === 'passkey-register-form') {
      const btn = $('#passkey-register-submit');
      if (btn) btn.disabled = true;
      try { await registerPasskey($('#passkey-device-name')?.value?.trim() || guessDeviceName()); }
      finally { if (btn) btn.disabled = false; }
    } else if (form.id === 'import-credential-form') {
      const f = $('#credential-file').files[0];
      if (!f || f.size > 200000) throw Error('请选择小于 200 KB 的 JSON 文件');
      await post('accounts/import', { document: JSON.parse(await f.text()), overwrite: Boolean($('#import-overwrite')?.checked) });
      $('#drawer').close(); await load(true); toast('凭证已导入');
    } else if (form.id === 'routing-form') {
      if (routingConflicts().length) throw Error(routingNotice());
      const { patch, expected, lines } = changedFields(routingExpected, routingDraft);
      if (!await confirmChanges('修改全局路由设置？', lines)) return;
      await post('routing/save', { ...patch, expected });
      for (const key of Object.keys(patch)) {
        if (routingDraft[key] === patch[key]) { delete routingDraft[key]; delete routingExpected[key]; }
      }
      await load(true); toast('路由策略已保存');
    } else if (form.id === 'channel-editor-form') {
      await saveChannelForm(form);
    } else if (form.id === 'add-client-key-form') {
      const alias = $('#ck-alias').value.trim(), custom = $('#ck-custom').value.trim();
      const res = await post('client-keys/add', { alias, ...(custom ? { key: custom } : {}) });
      await load(true);
      if (res.key || res.api_key) openDrawer(`<p class="eyebrow">生成成功</p><h2 id="drawer-title">${esc(alias)}</h2><p class="hrow-sub">密钥仅展示一次，请立即复制保存。</p><div class="log-viewer">${esc(res.key || res.api_key)}</div><div class="actions"><button type="button" class="primary" data-copy="${esc(res.key || res.api_key)}">复制密钥</button></div>`, false);
      else { $('#drawer').close(); toast('密钥已生成'); }
    } else if (form.id === 'alias-modal-form') {
      await post('apps/alias', { id: form.dataset.appId, name: $('#app-alias').value.trim() });
      unifiedData = null; $('#drawer').close(); await load(true); await ensureUnifiedUsage(true); toast('名称已更新');
    } else if (form.id === 'slot-editor-form') {
      const payload = {
        id: form.original?.id || 'slot/' + $('#sl-id').value.trim().toLowerCase().replace(/^slot\//, ''),
        system: $('#sl-system').value.trim(),
        label: $('#sl-label').value.trim(),
        kind: $('#sl-kind').value,
        enabled: $('#sl-enabled').value === '1',
        model: $('#sl-model').value.trim(),
        fallbacks: linesOf($('#sl-fallbacks').value)
      };
      if (!await saveSlotChanges(form.original, payload)) return;
      $('#drawer').close();
      await loadSlots(true);
      toast(`已保存 ${payload.id}`);
    } else if (form.id === 'price-save-form') {
      const model = $('#pr-model').value.trim();
      const payload = { model, prompt_per_1m: Number($('#pr-in').value), completion_per_1m: Number($('#pr-out').value) };
      if ($('#pr-cr').value !== '') payload.cache_read_per_1m = Number($('#pr-cr').value);
      if ($('#pr-cw').value !== '') payload.cache_creation_per_1m = Number($('#pr-cw').value);
      if ($('#pr-tier-th').value !== '' && $('#pr-tier-in').value !== '') payload.context_tiers = [{ threshold_tokens: Number($('#pr-tier-th').value), prompt_per_1m: Number($('#pr-tier-in').value), completion_per_1m: $('#pr-tier-out').value !== '' ? Number($('#pr-tier-out').value) : payload.completion_per_1m }];
      await post('prices/save', payload); pricesData = await getApi('prices'); renderPricesDrawer(); toast(`已锁定 ${model} 单价`);
    } else if (form.classList.contains('uq-alias-form')) {
      const entity_id = form.dataset.entityId;
      const provider = form.dataset.provider || '';
      const display_alias = form.querySelector('input[name="display_alias"]')?.value?.trim() || '';
      await post('quota-entities/alias', { entity_id, provider, display_alias });
      await load(true);
      reopenUqDrawerIfOpen();
      toast(display_alias ? `已保存别名「${display_alias}」` : '已清除别名');
    } else if (form.classList.contains('uq-merge-form')) {
      const source_entity_id = form.dataset.srcEntity;
      const target_entity_id = form.querySelector('select[name="target_entity_id"]')?.value || '';
      if (!target_entity_id) throw Error('请先选择要合并的目标实体');
      let native_keys = [];
      try { native_keys = JSON.parse(form.dataset.nativeKeys || '[]'); } catch { native_keys = []; }
      await post('quota-entities/merge', { source_entity_id, target_entity_id, native_keys });
      await load(true);
      uqDrawerTarget = `entity:${target_entity_id}`;
      reopenUqDrawerIfOpen();
      toast('已合并为一个实体');
    }
  } catch (err) {
    const el = form.querySelector('#form-error') || (form.id.startsWith('account-') ? $('#account-result') : null);
    if (el) el.textContent = err.message; else toast(err.message);
  } finally {
    if (btn) {
      btn.disabled = false;
      if (btn.isConnected && document.activeElement === document.body) btn.focus({ preventScroll: true });
    }
  }
});

document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key?.toLowerCase() === 'k' && !e.altKey && !e.shiftKey && !document.querySelector('dialog[open]')) {
    e.preventDefault();
    const menu = $('#quick-menu');
    if (!e.repeat) {
      menu.togglePopover();
      if (menu.matches(':popover-open')) menu.querySelector('button').focus();
    }
    return;
  }
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const t = e.target.closest?.('[data-uq-card], [data-uq-entity]');
  if (!t) return;
  e.preventDefault();
  if (t.dataset.uqEntity) openUnifiedQuotaDrawer('', t.dataset.uqEntity);
  else if (t.dataset.uqCard) openUnifiedQuotaDrawer(t.dataset.uqCard);
});

document.addEventListener('click', async e => {
  const target = e.target.closest('button, [data-account], [data-provider], [data-uq-card], [data-uq-entity], [data-cdrill-cat], [data-cdrill-app], [data-pdrill-id], [data-jump-consumer], [data-jump-provider], [data-request], [data-stream-idx]');
  if (!target) return;
  // Let nested action buttons handle their own click without triggering parent row drill
  if (e.target.closest('button') && e.target.closest('button') !== target) return;
  try {
    if (target.closest?.('#quick-menu')) $('#quick-menu')?.hidePopover?.();
    if (target.dataset.acctab) { go(target.dataset.acctab === 'pool' ? 'accounts' : target.dataset.acctab); return; }
    if (target.dataset.systab) { go(target.dataset.systab === 'maint' ? 'settings' : target.dataset.systab); return; }
    if (target.dataset.uqMode) { uqMode = target.dataset.uqMode; render(); return; }
    if (target.dataset.uqFilter) { uqFilter = target.dataset.uqFilter; render(); return; }
    if (target.dataset.uqUnmergeSrc && target.dataset.uqUnmergeKey) {
      await post('quota-entities/unmerge', { source: target.dataset.uqUnmergeSrc, source_native_key: target.dataset.uqUnmergeKey });
      await load(true);
      reopenUqDrawerIfOpen();
      toast('已拆分为独立实体');
      return;
    }
    if (target.dataset.uqEntity) { openUnifiedQuotaDrawer('', target.dataset.uqEntity); return; }
    if (target.dataset.uqCard) { openUnifiedQuotaDrawer(target.dataset.uqCard); return; }
    if (target.dataset.retryImpact) { await loadImpact(true); return; }
    if (target.dataset.accountRequests) {
      if ($('#drawer')?.open) $('#drawer').close();
      requestGeneration++;
      requestData = null; requestError = ''; requestPage = 0; requestStatus = 'all';
      requestApp = requestModel = '';
      requestAccount = target.dataset.accountRequests;
      requestResolved = target.dataset.resolved || '';
      go('requests');
      return;
    }
    if (target.id === 'clear-resolved') { requestResolved = ''; requestPage = 0; await loadRequests(); return; }
    if (target.dataset.shortcut === 'failures' || target.id === 'reset-requests') {
      requestGeneration++;
      requestStatus = target.dataset.shortcut === 'failures' ? 'failed' : 'all';
      requestApp = requestModel = requestAccount = requestResolved = requestError = '';
      requestPage = 0; requestData = null;
      go('requests'); return;
    }
    if (target.id === 'issues-toggle') { issuesOnly = !issuesOnly; render(); return; }
    if (target.dataset.shortcut === 'issues' || target.id === 'reset-accounts') {
      issuesOnly = target.dataset.shortcut === 'issues';
      accFilter = 'all'; accSearch = ''; includeDisabled = false;
      if (issuesOnly) go('accounts'); else render();
      return;
    }
    if (target.dataset.view) { go(target.dataset.view); return; }
    if (target.dataset.go) { go(target.dataset.go); return; }
    if (target.dataset.streamIdx !== undefined) { streamDetail(Number(target.dataset.streamIdx), target.dataset.streamCompact === '1'); return; }
    if (target.id === 'reset-stream') { clearTimeout(streamSearchTimer); streamFilter = 'all'; streamDevice = streamProvider = streamQ = ''; resetStreamPosition(); await loadStream(); return; }
    if (target.dataset.sfilter) { streamFilter = target.dataset.sfilter; resetStreamPosition(); loadStream(); return; }
    if (target.id === 'toggle-stream-live') { streamLive = !streamLive; scheduleStream(); render(); return; }
    if (target.id === 'refresh-stream' || target.id === 'retry-stream') { await loadStream(); return; }
    if (target.id === 'stream-head') { resetStreamPosition(); await loadStream(); return; }
    if (target.id === 'stream-newer') {
      if (!streamPreviousSlices.length) return;
      const prev = streamPreviousSlices.pop(); streamBefore = prev.before; streamPage = prev.page; await loadStream(); return;
    }
    if (target.id === 'stream-older') {
      const before = streamData?.coverage?.next_before;
      if (typeof before !== 'string' || !before || before === streamBefore) return;
      streamPreviousSlices.push({before:streamBefore,page:streamPage}); streamBefore = before; streamPage = 0; await loadStream(); return;
    }
    if (target.id === 'stream-prev' || target.id === 'stream-next') { streamPage += target.id === 'stream-next' ? 1 : -1; await loadStream(); return; }
    if (target.dataset.jumpConsumer) { cDrill = { catId: target.dataset.jumpConsumer, appId: '' }; cSubTab = 'hierarchy'; go('usage-consumers'); return; }
    if (target.dataset.jumpProvider) { view = 'usage-providers'; location.hash = 'usage-providers'; enterProviderDrill(target.dataset.jumpProvider, target.dataset.jumpPlabel); return; }
    if (target.dataset.cdrillCat !== undefined) { cDrill = { catId: target.dataset.cdrillCat, appId: '' }; usageSearch = ''; render(); return; }
    if (target.dataset.cdrillApp) { cDrill.appId = target.dataset.cdrillApp; usageSearch = ''; render(); return; }
    if (target.dataset.pdrillReset) { pDrill = { provId: '', provLabel: '', tab: 'accounts' }; unifiedProvider = ''; unifiedData = null; usageSearch = ''; render(); await ensureUnifiedUsage(true); return; }
    if (target.dataset.pdrillId) { enterProviderDrill(target.dataset.pdrillId, target.dataset.pdrillLabel); return; }
    if (target.dataset.cmode) {
      const m = target.dataset.cmode;
      if (m === 'matrix' && getConsumerLevelData(unifiedData || {}).level > 1) return;
      if (m === 'trend' || m === 'activity') cSubTab = m;
      else { cSubTab = 'hierarchy'; cMode = m; }
      render(); return;
    }
    if (target.dataset.pmode) { if (target.dataset.pmode === 'matrix' && pDrill.provId) return; pMode = target.dataset.pmode; render(); return; }
    if (target.dataset.ptab) { pDrill.tab = target.dataset.ptab; render(); return; }
    if (target.dataset.cmetric) { chartMetric = target.dataset.cmetric; render(); return; }
    if (target.dataset.utrendstack) { uTrendStack = target.dataset.utrendstack; render(); return; }
    if (target.dataset.kubd) { uBdTab = target.dataset.kubd; uBdExpanded = false; render(); return; }
    if (target.id === 'ku-bd-toggle') { uBdExpanded = !uBdExpanded; render(); return; }
    if (target.dataset.kuDrill) {
      const k = target.dataset.kuDrill, v = target.dataset.kuVal || '';
      if (k === 'device') {
        const nextScope = 'device:' + v;
        unifiedScope = unifiedScope === nextScope ? 'all' : nextScope;
      } else if (k === 'provider') {
        if (unifiedProvider === v) { pDrill = { provId: '', provLabel: '', tab: 'accounts' }; unifiedProvider = ''; }
        else { enterProviderDrill(v, v); return; }
      } else if (k === 'model' || k === 'project' || k === 'agent') {
        uFilters[k] = uFilters[k] === v ? '' : v;
      }
      unifiedData = null; render(); await ensureUnifiedUsage(true); return;
    }
    if (target.dataset.kuClear) {
      const k = target.dataset.kuClear;
      if (k === 'all') { uFilters = { model: '', project: '', agent: '' }; unifiedProvider = ''; unifiedScope = 'all'; pDrill = { provId: '', provLabel: '', tab: 'accounts' }; }
      else if (k === 'device') { unifiedScope = 'all'; }
      else if (k === 'provider') { unifiedProvider = ''; pDrill = { provId: '', provLabel: '', tab: 'accounts' }; }
      else if (k in uFilters) { uFilters[k] = ''; }
      unifiedData = null; render(); await ensureUnifiedUsage(true); return;
    }
    if (target.dataset.uwin) { unifiedWindow = target.dataset.uwin; unifiedData = null; render(); await ensureUnifiedUsage(true); return; }
    if (target.dataset.openPool) {
      if ($('#drawer').open) $('#drawer').close();
      HGRouting.select(target.dataset.openPool);
      go('dispatch'); return;
    }
    if (target.dataset.poolAction) { await HGRouting.act(target); return; }
    if (target.dataset.accfilter) { accFilter = target.dataset.accfilter; render(); return; }
    if (target.dataset.days) { requestGeneration++; insightDays = Number(target.dataset.days); insightsData = null; requestData = null; requestPage = 0; render(); ensureInsights(true); return; }
    if (target.dataset.logsKind) { logsKind = target.dataset.logsKind; await loadLogs(); return; }
    if (target.dataset.errorFile) { selectedErrorFile = target.dataset.errorFile; await loadLogs(selectedErrorFile); return; }
    if (target.dataset.request !== undefined) { requestDetail(Number(target.dataset.request)); return; }
    if (target.dataset.account) { detail(target.dataset.account); return; }
    if (target.dataset.openGrants) { detail(target.dataset.openGrants, true); return; }
    if (target.dataset.queryGrants) { await queryResetGrants(target.dataset.queryGrants); return; }
    if (target.dataset.useGrant !== undefined) { await useResetGrant(target.dataset.grantAccount, target.dataset.useGrant, target.dataset.grantTitle, target.dataset.grantWindows); return; }
    if (target.dataset.provider) { await begin(target.dataset.provider); return; }
    if (target.dataset.copy !== undefined) { await navigator.clipboard.writeText(target.dataset.copy); toast('已复制'); return; }
    if (target.id === 'cancel-state-read') { statePaused = true; stateRequest?.cancel('已停止等待'); return; }
    if (target.id === 'refresh' || target.dataset.retryState) { await load(true); return; }
    if (target.id === 'logout') { await post('logout', {}); location.replace('/login'); return; }
    if (target.id === 'add-account') { add(); return; }
    if (target.id === 'query-quotas') { await refreshAll(); return; }
    if (target.id === 'open-devices-drawer') { openDevicesDrawer(); return; }
    if (target.id === 'open-prices') { await openPricesDrawer(); return; }
    if (target.dataset.priceModel) { await openPricesDrawer(target.dataset.priceModel); return; }
    if (target.id === 'sync-prices') { const r = await post('prices/sync', {}); pricesData = await getApi('prices'); if ($('#drawer')?.open) renderPricesDrawer(); else await loadHealth(); toast(r.message || '价格已同步'); return; }
    if (target.id === 'export-usage-csv' && unifiedData) { exportUsageCsv(view === 'usage-providers' ? unifiedData.providers : unifiedData.agents, `hg-${view}-${unifiedWindow}.csv`); toast('已导出 CSV'); return; }
    if (target.id === 'retry-insights') { await ensureInsights(true); return; }
    if (target.id === 'import-file') { importForm(); return; }
    if (target.id === 'add-api-key' || target.id === 'add-channel') { openChannelEditor(null); return; }
    if (target.dataset.editChannel !== undefined) { openChannelEditor(Number(target.dataset.editChannel)); drawerOpener = target; return; }
    if (target.dataset.deleteChannel !== undefined) {
      const ch = target.form?.original;
      if (ch && await askConfirm({ title: `删除渠道「${ch.name}」？`, desc: `${channelProviderNames[ch.provider]} · P${ch.priority ?? 0}\n移除 ${ch.keys.length} 把 Key 和 ${ch.models.length} 条模型映射，使用此渠道的请求将失去该来源。`, okText: '删除' })) {
        await post('channels/delete', { ...channelIdentity(ch), name: ch.name });
        $('#drawer').close();
        await load(true); toast('渠道已删除');
      }
      return;
    }
    if (target.id === 'open-add-client-key') { openAddClientKeyDrawer(); return; }
    if (target.dataset.revokeClientKey) {
      if (await askConfirm({ title: '吊销客户端密钥？', desc: `使用「${target.dataset.revokeLabel}」的请求将被立即拒绝。`, okText: '吊销' })) {
        await post('client-keys/delete', { id: target.dataset.revokeClientKey }); await load(true); toast('已吊销');
      }
      return;
    }
    if (target.dataset.alias) {
      openDrawer(`<p class="eyebrow">修改备注</p><h2 id="drawer-title">重命名客户端</h2><form id="alias-modal-form" data-app-id="${esc(target.dataset.alias)}"><label class="field" for="app-alias">备注名<input id="app-alias" maxlength="32" value="${esc(target.dataset.aliasCurrent || '')}" autofocus></label><div class="actions"><button type="submit" class="primary full">保存</button></div></form>`, false);
      return;
    }
    if (target.dataset.refreshAccount) {
      const id = target.dataset.refreshAccount;
      if (quotaBusy || quotaAccountBusy.has(id)) return;
      quotaAccountBusy.add(id); target.disabled = true;
      try {
        await post('quota/refresh', { id });
        const loaded = await load(true);
        quotaAccountBusy.delete(id);
        if ($('#drawer')?.open && target.isConnected) detail(id);
        toast(loaded ? '额度已更新' : '额度已查询，界面回读未确认');
      } finally { quotaAccountBusy.delete(id); if (target.isConnected) target.disabled = false; }
      return;
    }
    if (target.dataset.verifyAccount) {
      const a = state.accounts.find(x => x.id === target.dataset.verifyAccount);
      if (!a || !a.enabled || a.kind === 'api_key' || a.verify_supported === false) return toast('仅支持测试有认证索引且已启用的 OAuth 账号');
      if (!await askConfirm({ title: '发起 1 次真实请求测试？', desc: `${a.email || a.label}\n将发起 1 次凭证测试，可能消耗额度或产生费用。`, okText: '测试 1 次' })) return;
      target.disabled = true;
      try {
        const r = await post('accounts/verify', { id: a.id, confirm: true });
        toast(`${r.verified ? '实测通过' : '未通过'}：${r.message || r.model || a.label}`);
      } finally { target.disabled = false; }
      return;
    }
    if (target.dataset.codexProbe) {
      const aid = target.dataset.codexProbe;
      const mode = target.dataset.probeMode || 'light';
      const a = state.accounts.find(x => x.id === aid);
      if (!a || !a.enabled || a.provider !== 'codex') return toast('仅支持探测已启用的 Codex 账号');
      if (mode === 'iq' || mode === 'canary') {
        const ok = await askConfirm({
          title: '发起 4 题校准 IQ 智商实测？',
          desc: `${a.email || a.label}\n并发运行 4 道经 Astra vs Luna 校准的动态确定性难题（排座回溯/奇偶最短路/8约束造词/28位字符管线），总耗约 600 tokens（≈$0.006），耗时约 8–18 秒。`,
          okText: '开始 IQ 实测',
        });
        if (!ok) return;
      } else {
        const fingerprint = mode === 'fingerprint';
        if (!await askConfirm({
          title: fingerprint ? '发起真实模型指纹测试？' : '发起真实轻量探测？',
          desc: `${a.email || a.label}\n${fingerprint ? '提交 24 个指纹问题，与基线比较。' : '发送轻量请求（约 26 tok）。'}会消耗账号额度，可能产生费用。`,
          okText: fingerprint ? '开始指纹测试' : '开始探测',
        })) return;
      }
      if (!target.isConnected) return;
      const origText = target.textContent;
      target.disabled = true;
      target.textContent = mode === 'fingerprint' ? '指纹实测中…' : (mode === 'iq' || mode === 'canary') ? '4 题并发实测中…' : '探测中…';
      try {
        const r = await post('accounts/codex-probe', { id: a.id, mode });
        if (r.codex_quality) state.codex_quality = r.codex_quality;
        const p = r.probe || {};
        if (mode === 'fingerprint') {
          toast(p.http_status === 200
            ? `指纹测完：${r.codex_quality?.accounts?.[a.id]?.fp_reason || `最像 ${p.best_model}`}`
            : `指纹没测成：HTTP ${p.http_status}，稍后再试`);
        } else if (mode === 'iq' || mode === 'canary') {
          const verdict = p.http_status === 200 ? `${p.passed_tasks}/${p.total_tasks} 通过` : `HTTP ${p.http_status}`;
          toast(`IQ 实测完成：${verdict} · 总思考 ${p.total_reasoning_tokens ?? '—'} tok · ${(Number(p.total_ms || 0) / 1000).toFixed(1)}s`);
        } else {
          const sb = p.safety_buffering_enabled === true ? `安全缓冲(${p.safety_buffering_faster_model || 'luna'})` : p.safety_buffering_enabled === false ? '无缓冲' : `HTTP ${p.http_status}`;
          toast(`轻量探测完成：${p.actual_model || p.requested_model || '—'} · ${sb}${p.turn_state_bytes ? ` · ${p.turn_state_bytes}B` : ''}`);
        }
        render();
        if ($('#drawer')?.open && target.isConnected) detail(a.id);
      } finally {
        if (target.isConnected) {
          target.disabled = false;
          target.textContent = origText;
        }
      }
      return;
    }
    if (target.dataset.resetCooldown) {
      const a = state.accounts.find(x => x.id === target.dataset.resetCooldown);
      if (!a || !await askConfirm({ title: '清除账号的全部冷却？', desc: `${a.email || a.label} · ${cooldownScopeLabel(a)}\n清除后可再次尝试，不代表上游已恢复。`, okText: '清除冷却' })) return;
      await post('accounts/cooldown-reset', { id: a.id }); await load(true); detail(a.id); toast('冷却已清除'); return;
    }
    if (target.dataset.toggleAccount) {
      const a = state.accounts.find(x => x.id === target.dataset.toggleAccount);
      if (a && await askConfirm({ title: `${a.enabled ? '停用' : '启用'}账号？`, desc: a.label, okText: a.enabled ? '停用' : '启用', danger: a.enabled })) {
        await post('accounts/status', { id: a.id, disabled: a.enabled }); await load(true); detail(a.id);
      }
      return;
    }
    if (target.dataset.reauthAccount) {
      const a = state.accounts.find(x => x.id === target.dataset.reauthAccount);
      const origText = target.textContent;
      target.disabled = true;
      target.textContent = '启动授权…';
      if ($('#account-result')) $('#account-result').textContent = '';
      try {
        await begin(target.dataset.reauthProvider, target.dataset.reauthAccount, a?.proxy_url || '');
      } catch (err) {
        if ($('#account-result')) $('#account-result').textContent = err?.message || '启动授权失败';
        throw err;
      } finally {
        if (target.isConnected) {
          target.disabled = false;
          target.textContent = origText;
        }
      }
      return;
    }
    if (target.dataset.exportAccount) { const res = await post('accounts/export', { id: target.dataset.exportAccount }); downloadJsonBlob(res.filename, res.document || res); toast('已导出'); return; }
    if (target.dataset.deleteAccount) {
      if (await askConfirm({ title: '永久删除账号？', desc: target.dataset.deleteLabel || target.dataset.deleteAccount, okText: '删除' })) {
        await post('accounts/delete', { id: target.dataset.deleteAccount }); $('#drawer').close(); await load(true); toast('已删除');
      }
      return;
    }
    if (target.id === 'check-oauth' && oauth) {
      const r = await post('oauth/status', { state: oauth.state });
      if ($('#oauth-status')) $('#oauth-status').textContent = r.status === 'ok' ? '授权完成' : '等待授权…';
      if (r.status === 'ok') { oauth = null; $('#drawer').close(); await load(true); toast('账号已连接'); }
      return;
    }
    if (target.id === 'submit-callback' && oauth) {
      await post('oauth/callback', { state: oauth.state, redirect_url: $('#callback-url').value.trim() });
      const r = await post('oauth/status', { state: oauth.state });
      if (r.status === 'ok') { oauth = null; $('#drawer').close(); await load(true); toast('账号已连接'); }
      return;
    }
    if (target.id === 'cancel-oauth' && oauth) { await post('oauth/cancel', { state: oauth.state }); oauth = null; add(); return; }
    if (target.id === 'reset-routing') {
      const conflicts = routingConflicts();
      for (const k of conflicts.length ? conflicts : Object.keys(routingDraft)) { delete routingExpected[k]; delete routingDraft[k]; }
      render(); return;
    }
    if (target.id === 'reset-governance') {
      governanceBase = govAliasesDraft = govExcludedDraft = null;
      aliasDraft.src = aliasDraft.dst = '';
      render(); return;
    }
    if (target.id === 'add-alias-row') { initGovernanceDrafts(); const s = $('#alias-src').value.trim(), d = $('#alias-dst').value.trim(); if (s && d) { govAliasesDraft.push({ provider: $('#alias-prov').value, name: s, alias: d }); aliasDraft.src = aliasDraft.dst = ''; render(); } return; }
    if (target.dataset.removeAlias !== undefined) { initGovernanceDrafts(); govAliasesDraft.splice(Number(target.dataset.removeAlias), 1); render(); return; }
    if (target.id === 'save-governance') { await saveGovernance(); return; }
    if (target.id === 'add-passkey') { openPasskeyDrawer(); return; }
    if (target.dataset.deletePasskey) {
      const pkId = Number(target.dataset.deletePasskey);
      const item = (healthData?.passkeys?.items || []).find(x => x.id === pkId);
      if (!await askConfirm({ title: `移除 Passkey「${item?.name || pkId}」？`, desc: '移除后该设备无法再用此 Passkey 登录，管理密码不受影响。', okText: '确认移除', danger: true })) return;
      const res = await post('passkeys/delete', { id: pkId });
      if (healthData && res.passkeys) healthData.passkeys = res.passkeys;
      else await loadHealth(true);
      render();
      toast('Passkey 已移除');
      return;
    }
    if (target.id === 'check-core-update') { await post('core-update/check', { force: true }); toast('已启动内核更新检查'); setTimeout(loadHealth, 2500); return; }
    if (target.id === 'check-plugins-update') {
      if (pluginsChecking) return;
      pluginsChecking = true; render();
      try {
        const res = await post('plugins/check', { force: true });
        if (healthData) healthData.plugins = res;
        else await loadHealth(true);
        toast(res.message || '插件检查完成');
      } finally {
        pluginsChecking = false; updateSystemBadge(); render();
      }
      return;
    }
    if (target.dataset.upgradePlugin) {
      const pid = target.dataset.upgradePlugin;
      if (pluginUpgrading.has(pid)) return;
      const item = (healthData?.plugins?.plugins || []).find(x => x.id === pid);
      const label = item?.name || pid;
      const targetTag = item?.latest_tag || '最新版';
      if (!await askConfirm({ title: `升级插件 ${label} 至 ${targetTag}？`, desc: '将校验 sha256 并短暂重启网关，20 秒验活失败自动回滚。', okText: '开始升级', danger: false })) return;
      pluginUpgrading.add(pid); render();
      try {
        const res = await post('plugins/upgrade', { id: pid });
        if (healthData && res.plugins) healthData.plugins = res.plugins;
        else await loadHealth(true);
        toast(`${label} 已升级至 ${res.tag || targetTag}`);
      } finally {
        pluginUpgrading.delete(pid); updateSystemBadge(); render();
      }
      return;
    }
    if (target.id === 'start-backup') { await post('backup', {}); toast('已启动后台备份'); loadHealth(); return; }
    if (target.id === 'start-slim') {
      if (await askConfirm({ title: '备份并压缩数据库？', desc: '先离线备份再执行 VACUUM 瘦身。', okText: '开始压缩', danger: false })) {
        await post('maintenance/slim', { confirm: true }); toast('压缩任务已启动'); loadHealth();
      }
      return;
    }
    if (target.id === 'load-yaml') { await loadYamlConfig(); return; }
    if (target.id === 'reset-yaml-draft') { if (yamlState.yaml !== yamlState.original && await askConfirm({title:'还原未保存的配置修改？', desc:'只丢弃本地草稿，不修改网关。', okText:'还原草稿'})) { yamlState.yaml = yamlState.original; render(); } return; }
    if (target.id === 'preview-yaml-diff') {
      const diff = computeLineDiff(yamlState.original, yamlState.yaml);
      if (!diff.changed) { toast('未改动'); return; }
      openDrawer(`<p class="eyebrow">YAML 变更预览</p><h2 id="drawer-title">+${diff.added} / -${diff.removed}</h2>${renderDiffHtml(diff)}<div class="actions"><button type="button" class="primary full" id="confirm-save-yaml">确认保存并热重载</button></div><p class="form-error" id="yaml-save-error"></p>`, true);
      return;
    }
    if (target.id === 'confirm-save-yaml') {
      if (yamlSaving) return;
      yamlSaving = true; target.disabled = true;
      try {
        const res = await post('config/yaml', { yaml: yamlState.yaml, etag: yamlState.etag });
        yamlState.original = yamlState.yaml; if (res.etag) yamlState.etag = res.etag;
        $('#drawer').close(); await load(true); toast('配置已生效');
      } finally { yamlSaving = false; if (target.isConnected) target.disabled = false; }
      return;
    }
    if (target.id === 'retry-health') { await loadHealth(); return; }
    if (target.id === 'refresh-logs' || target.id === 'refresh-logs-retry') { await loadLogs(selectedErrorFile); return; }
    if (target.id === 'retry-slots') { await loadSlots(true); return; }
    if (target.id === 'new-slot-btn') { openSlotEditor(null); return; }
    if (target.id === 'check-all-slots') { await checkAllSlotDirectories(); return; }
    if (target.id === 'probe-all-slots') { await probeSlots(); return; }
    if (target.dataset.slotFilter) { slotsFilter = target.dataset.slotFilter; render(); return; }
    if (target.dataset.checkSlot) { await checkSlotDirectory(target.dataset.checkSlot); return; }
    if (target.dataset.probeSlot) { await probeSlots(target.dataset.probeSlot); return; }
    if (target.dataset.editSlot) {
      const s = (slotsData?.slots || []).find(x => x.id === target.dataset.editSlot);
      if (s) { openSlotEditor(s); drawerOpener = target; }
      return;
    }
    if (target.dataset.deleteSlot) {
      const s = target.form?.original;
      if (!s?.revision) throw Error('缺少槽位版本，请刷新并重新打开');
      const sid = s.id;
      if (await askConfirm({ title: `删除槽位 ${sid}？`, desc: `${s.system} · ${s.label}\n主模型：${s.model}\n备用：${displayField('fallbacks', s.fallbacks)}\n已指向该槽位的系统需改为其他槽位或真实模型。`, okText: '删除' })) {
        await post('slots/delete', { id: sid, revision: s.revision });
        $('#drawer').close();
        await loadSlots(true);
        toast(`已删除 ${sid}`);
      }
      return;
    }
    if (target.id === 'prev-requests' || target.id === 'next-requests') { requestPage += target.id === 'next-requests' ? 1 : -1; await loadRequests(); return; }
  } catch (err) { toast(err.message); }
});

function showTip(t) {
  const el = $('#hover-tip');
  if (!el) return;
  if (!t) { el.classList.remove('show'); return; }
  el.textContent = t.dataset.tip;
  el.classList.add('show');
  const r = t.getBoundingClientRect();
  el.style.left = Math.max(8, Math.min(innerWidth - el.offsetWidth - 8, r.left + r.width / 2 - el.offsetWidth / 2)) + 'px';
  el.style.top = (r.top - el.offsetHeight - 8 < 8 ? r.bottom + 8 : r.top - el.offsetHeight - 8) + 'px';
}

function schedule() {
  clearInterval(pollTimer);
  if (autoOn()) pollTimer = setInterval(() => { if (!document.hidden && !$('#drawer')?.open && !$('#confirm-dialog')?.open && !document.activeElement?.matches?.('input,select,textarea')) load(true, true); }, 60000);
}

document.addEventListener('mouseover', e => showTip(e.target.closest?.('[data-tip]')));
document.addEventListener('focusin', e => showTip(e.target.closest?.('[data-tip]')));
document.addEventListener('focusout', () => showTip(null));
window.addEventListener('scroll', () => showTip(null), { passive: true });
window.addEventListener('hashchange', () => {
  const prev = currentRoute();
  if (applyRoute(location.hash.slice(1) || 'overview') && prev !== currentRoute()) {
    render();
    if (state) ensureInsights();
  }
});
try {
  globalThis.matchMedia?.('(prefers-color-scheme: dark)')?.addEventListener?.('change', () => {
    if (view === 'usage-consumers' || view === 'usage-providers') mountCharts();
  });
} catch {}

// Charts may finish downloading after the first render.
if (!globalThis.echarts) $('script[src="/api/vendor/echarts.min.js"]')?.addEventListener?.('load', mountCharts);
applyRoute(location.hash.slice(1));
load();
schedule();
scheduleStream();
$('#drawer')?.addEventListener?.('close', () => {
  clearPendingOAuth();
  restoreControl(drawerOpener);
  drawerOpener = null;
});
document.addEventListener('visibilitychange', () => { if (!document.hidden && Date.now() - lastLoad > 15000) load(true, true); });
