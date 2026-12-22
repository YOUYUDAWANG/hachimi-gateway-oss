"""Bounded read-only analytics with tiered pricing & 30-day window. Never reads raw prompts."""
from contextlib import contextmanager
import json
import math
import re
import sqlite3
import threading
import time
from collections import Counter

import backend
from read_remote import format_account_label, load_account_notes, opaque
import sanitize
import slim_db

LOCK = threading.Lock()
CACHE = {}
MAX_ROWS = 150000
IMPACT_ROWS = 50000
IMPACT_MODELS = 256
IMPACT_SOURCES = 12
IMPACT_LOCK = threading.Lock()
IMPACT_CACHE = {}

STANDARD_SERVICE_TIERS = {'', 'auto', 'default', 'standard', 'on_demand'}


@contextmanager
def database(*args, **kwargs):
    connection = sqlite3.connect(*args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


@contextmanager
def source(seconds=4):
    db = sqlite3.connect('file:' + str(backend.HISTORY_DB) + '?mode=ro', uri=True, timeout=0.4)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    deadline = time.monotonic() + seconds
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
    try:
        yield db
    finally:
        db.close()


@contextmanager
def local():
    db = sqlite3.connect(backend.DATA / 'preferences.sqlite', timeout=0.5)
    db.execute('CREATE TABLE IF NOT EXISTS aliases (id TEXT PRIMARY KEY, name TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS account_notes (id TEXT PRIMARY KEY, note TEXT NOT NULL)')
    try:
        with db:
            yield db
    finally:
        db.close()


def invalidate_cache():
    with LOCK:
        CACHE.clear()
    with IMPACT_LOCK:
        IMPACT_CACHE.clear()


def aliases():
    with local() as db:
        return dict(db.execute('SELECT id, name FROM aliases'))


def save_alias(data):
    identity = data.get('id')
    name = data.get('name', '')
    if not isinstance(identity, str) or not isinstance(name, str) or len(name.strip()) > 32:
        raise backend.Rejected('应用名称最多 32 字')
    valid = {a['id'] for a in analytics(7)['apps']}
    if identity not in valid:
        try:
            valid |= {a['id'] for a in analytics(30)['apps']}
        except Exception:
            pass
    if identity not in valid:
        valid |= backend.list_client_key_ids()
    if identity not in valid:
        raise backend.Rejected('该客户端不在近期记录或已配置密钥中', 404)
    clean_name = name.strip()
    with local() as db:
        if clean_name:
            db.execute('INSERT OR REPLACE INTO aliases VALUES (?, ?)', (identity, clean_name))
        else:
            db.execute('DELETE FROM aliases WHERE id = ?', (identity,))
    invalidate_cache()
    return {'status': 'ok'}


def percentile(values, p):
    values = sorted(v for v in values if backend.number(v) and v >= 0)
    return values[max(0, math.ceil(len(values) * p) - 1)] if values else None


def estimated_cost(row, prices, context_tiers=None, service_tiers=None):
    """Exact model pricing with long-context threshold tiers and service-tier rates."""
    model = row.get('resolved_model') or row.get('model')
    if not model:
        return None
    base_price = prices.get(model)
    svc_raw = str(row.get('service_tier') or '').strip()
    svc_norm = svc_raw.lower()

    active_price = None
    is_custom_svc = svc_norm not in STANDARD_SERVICE_TIERS
    if is_custom_svc:
        svc_map = service_tiers if isinstance(service_tiers, dict) else {}
        svc_entry = svc_map.get((model, svc_norm))
        if not svc_entry:
            return None
        active_price = dict(base_price or {})
        active_price.update(svc_entry)
    else:
        active_price = dict(base_price) if isinstance(base_price, dict) else None

    if not active_price:
        return None

    total_in = row.get('normalized_total_input_tokens') or 0
    if context_tiers:
        if isinstance(context_tiers, dict):
            model_tiers = context_tiers.get(model)
        elif model in context_tiers:
            model_tiers = 0
        else:
            model_tiers = None

        if isinstance(model_tiers, list):
            matched = [
                t for t in model_tiers
                if isinstance(t, dict) and backend.number(t.get('threshold_tokens')) and total_in > t['threshold_tokens']
            ]
            if matched:
                best = max(matched, key=lambda t: t['threshold_tokens'])
                if best.get('unpriced') or not best.get('prompt_configured', 1) or not best.get('completion_configured', 1):
                    return None
                if is_custom_svc:
                    for rk in ('prompt_per_1m', 'completion_per_1m', 'cache_read_per_1m', 'cache_creation_per_1m'):
                        if backend.number(best.get(rk)):
                            active_price[rk] = max(float(active_price.get(rk) or 0), float(best[rk]))
                else:
                    active_price = dict(active_price)
                    active_price.update(best)
        elif backend.number(model_tiers) and total_in > model_tiers:
            return None

    fields = [
        ('normalized_uncached_input_tokens', 'prompt_per_1m', 'prompt_configured'),
        ('output_tokens', 'completion_per_1m', 'completion_configured'),
        ('normalized_cache_read_tokens', 'cache_read_per_1m', 'cache_read_configured'),
        ('normalized_cache_creation_tokens', 'cache_creation_per_1m', 'cache_creation_configured'),
    ]
    cost = 0.0
    for field, rate, configured in fields:
        tokens = row.get(field)
        if tokens is None and field in ('normalized_cache_read_tokens', 'normalized_cache_creation_tokens'):
            tokens = 0
        if not backend.number(tokens) or tokens < 0:
            return None
        if tokens and (not active_price.get(configured) or not backend.number(active_price.get(rate)) or active_price[rate] < 0):
            return None
        cost += tokens * (active_price.get(rate) or 0) / 1_000_000.0
    return cost


def summarize(rows):
    n = len(rows)
    lat = [r['latency_ms'] for r in rows if backend.number(r.get('latency_ms')) and r['latency_ms'] >= 0]
    ttft = [r['ttft_ms'] for r in rows if backend.number(r.get('ttft_ms')) and r['ttft_ms'] >= 0]
    costs = [r['_cost'] for r in rows if r.get('_cost') is not None]

    def total(field):
        return sum(r.get(field) or 0 for r in rows)

    return {
        'requests': n,
        'failed': sum(bool(r.get('failed')) for r in rows),
        'input': total('normalized_total_input_tokens'),
        'output': total('output_tokens'),
        'reasoning': total('reasoning_tokens'),
        'cache_read': total('normalized_cache_read_tokens'),
        'cache_write': total('normalized_cache_creation_tokens'),
        'tokens': total('total_tokens'),
        'latency_p50': percentile(lat, 0.5),
        'latency_p95': percentile(lat, 0.95),
        'ttft_p50': percentile(ttft, 0.5),
        'ttft_p95': percentile(ttft, 0.95),
        'latency_samples': len(lat),
        'ttft_samples': len(ttft),
        'estimated_usd': sum(costs) if costs else None,
        'priced_requests': len(costs),
    }


FIELDS = '''timestamp_ms,provider,model,requested_model,resolved_model,response_model,reasoning_effort,
service_tier,api_key_hash,auth_index,auth_file_snapshot,auth_label_snapshot,auth_provider_snapshot,
normalized_uncached_input_tokens,normalized_total_input_tokens,normalized_cache_read_tokens,
normalized_cache_creation_tokens,input_tokens,output_tokens,reasoning_tokens,total_tokens,
latency_ms,ttft_ms,failed,fail_status_code,fail_summary,decision_json,pool_account_id'''


_OPAQUE_ID = re.compile(r'[0-9a-f]{16}')
_STRATEGIES = backend.ROUTING_STRATEGIES | {'custom', 'plugin', 'antigravity-credits'}
_FLAGS = ('session_affinity', 'account_switch', 'model_fallback')


def safe_decision(value):
    """Accept only a complete observed snapshot; never infer one from current settings."""
    if isinstance(value, str) and len(value) <= 512:
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
    if not isinstance(value, dict):
        return None
    strategy = value.get('strategy')
    reason = value.get('reason')
    tag = value.get('config_tag')
    if not isinstance(strategy, str) or strategy not in _STRATEGIES:
        return None
    if not isinstance(tag, str) or not _OPAQUE_ID.fullmatch(tag):
        return None
    if any(type(value.get(k)) is not int or abs(value[k]) >= 2**53 for k in ('priority', 'weight')):
        return None
    if any(type(value.get(k)) is not bool for k in _FLAGS):
        return None
    if value['account_switch']:
        if reason != 'account_switch':
            return None
    elif value['model_fallback']:
        if reason != 'model_fallback':
            return None
    elif reason not in ('selected', 'pinned'):
        return None
    return {k: value[k] for k in ('strategy', 'priority', 'weight', 'reason', 'config_tag', *_FLAGS)}


def pool_aliases(db):
    """Only opaque index aliases from the collector; history reads stay offline."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hge_collector_meta'").fetchone():
        return {}
    return {
        key.removeprefix('pool:'): value
        for key, value in db.execute("SELECT key,value FROM hge_collector_meta WHERE key GLOB 'pool:*'")
        if isinstance(value, str) and _OPAQUE_ID.fullmatch(value)
    }


def account_ids(filename, index, snapshot, aliases):
    legacy = opaque(filename) if filename else opaque('auth:' + str(index or 'unknown'))
    if isinstance(snapshot, str) and _OPAQUE_ID.fullmatch(snapshot):
        return snapshot, legacy
    return (legacy if filename else aliases.get(legacy, legacy)), legacy


def _load_pricing_tables(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    prices = {}
    if 'model_prices' in tables:
        prices = {
            r['model']: dict(r)
            for r in db.execute(
                'SELECT model,prompt_per_1m,completion_per_1m,cache_read_per_1m,cache_creation_per_1m,'
                'prompt_configured,completion_configured,cache_read_configured,cache_creation_configured,'
                'updated_at_ms FROM model_prices LIMIT 5000'
            )
        }
    context_tiers = {}
    if 'model_price_context_tiers' in tables:
        ct_cols = {r[1] for r in db.execute('PRAGMA table_info(model_price_context_tiers)')}
        if 'prompt_per_1m' in ct_cols:
            for r in db.execute(
                'SELECT model, threshold_tokens, prompt_per_1m, completion_per_1m, '
                'cache_read_per_1m, cache_creation_per_1m, prompt_configured, completion_configured, '
                'cache_read_configured, cache_creation_configured '
                'FROM model_price_context_tiers ORDER BY threshold_tokens ASC'
            ):
                context_tiers.setdefault(r['model'], []).append(dict(r))
        else:
            for r in db.execute('SELECT model, MIN(threshold_tokens) AS thr FROM model_price_context_tiers GROUP BY model'):
                context_tiers[r['model']] = [{'threshold_tokens': r['thr'], 'unpriced': True}]

    service_tiers = {}
    if 'model_price_service_tiers' in tables:
        st_cols = {r[1] for r in db.execute('PRAGMA table_info(model_price_service_tiers)')}
        if 'prompt_per_1m' in st_cols:
            for r in db.execute(
                'SELECT model, mode, service_tier, prompt_per_1m, completion_per_1m, '
                'cache_read_per_1m, cache_creation_per_1m, prompt_configured, completion_configured, '
                'cache_read_configured, cache_creation_configured FROM model_price_service_tiers'
            ):
                d = dict(r)
                if d.get('service_tier'):
                    service_tiers[(d['model'], str(d['service_tier']).lower())] = d
                if d.get('mode'):
                    service_tiers.setdefault((d['model'], str(d['mode']).lower()), d)
    return prices, context_tiers, service_tiers


def analytics(days=1):
    if days not in (1, 7, 30):
        raise backend.Rejected('仅支持最近 24 小时、7 天或 30 天')
    with LOCK:
        cached = CACHE.get(days)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        start = time.monotonic()
        now = int(time.time() * 1000)
        deadline_sec = 8 if days == 30 else 4
        with source(deadline_sec) as db:
            ue_cols = {r[1] for r in db.execute('PRAGMA table_info(usage_events)')}
            wanted_cols = [x.strip() for x in FIELDS.replace('\n', '').split(',')]
            select_expr = ','.join(c if c in ue_cols else f'NULL AS {c}' for c in wanted_cols)
            rows = [
                dict(r) for r in db.execute(
                    f'SELECT {select_expr} FROM usage_events '
                    'WHERE timestamp_ms>=? AND timestamp_ms<=? ORDER BY timestamp_ms DESC LIMIT ?',
                    (now - days * 86400000, now, MAX_ROWS + 1),
                )
            ]
            truncated = len(rows) > MAX_ROWS
            rows = rows[:MAX_ROWS]
            prices, context_tiers, service_tiers = _load_pricing_tables(db)
            pool_ids = pool_aliases(db)

        names = aliases()
        acct_notes = load_account_notes(backend.DATA)
        groups = {key: {} for key in ('models', 'apps', 'accounts', 'hours')}
        app_cache = {}
        acct_cache = {}
        acct_labels = {}
        decisions = {}
        unpriced_set = set()
        safe = []

        for r in rows:
            cost = estimated_cost(r, prices, context_tiers, service_tiers)
            r['_cost'] = cost
            eff_model = r.get('resolved_model') or r.get('model') or ''
            if cost is None and eff_model:
                unpriced_set.add(eff_model)

            akh = r.get('api_key_hash')
            if akh:
                app = app_cache.get(akh)
                if app is None:
                    app = opaque('app:' + akh)
                    app_cache[akh] = app
            else:
                app = 'unknown'

            afs = r.get('auth_file_snapshot')
            aidx = r.get('auth_index')
            acct_raw_key = (afs, aidx, r.get('pool_account_id'))
            if acct_raw_key not in acct_cache:
                acct_cache[acct_raw_key] = account_ids(*acct_raw_key, pool_ids)
            account, legacy = acct_cache[acct_raw_key]

            label = acct_labels.get(account)
            if label is None:
                raw_ident = (
                    r.get('auth_label_snapshot')
                    or (afs.removesuffix('.json') if isinstance(afs, str) and afs else '')
                    or str(aidx or '')
                )
                label = format_account_label(raw_ident, acct_notes.get(account, ''), fallback='未知账号')
                acct_labels[account] = label

            hour_bucket = str(r['timestamp_ms'] // 3600000 * 3600000)
            groups['models'].setdefault(r['model'], []).append(r)
            groups['apps'].setdefault(app, []).append(r)
            groups['accounts'].setdefault(account, []).append(r)
            groups['hours'].setdefault(hour_bucket, []).append(r)

            status = r.get('fail_status_code')
            error = (
                '客户端取消' if status == 499
                else '限流' if status == 429
                else '认证失败' if status in (401, 403)
                else '上游异常' if status and status >= 500
                else '请求失败'
            ) if r.get('failed') else None
            raw_fs = r.get('fail_summary')
            fail_summary = (
                sanitize.sanitize_text(raw_fs, max_len=500, single_line=True)
                if isinstance(raw_fs, str) and raw_fs.strip()
                else ''
            )
            raw_decision = r.pop('decision_json', None)
            if raw_decision not in decisions:
                decisions[raw_decision] = safe_decision(raw_decision)
            safe.append({
                'at': r['timestamp_ms'],
                'provider': r['provider'],
                'model': r['model'],
                'requested_model': r.get('requested_model'),
                'resolved_model': r.get('resolved_model'),
                'response_model': r.get('response_model'),
                'effort': r.get('reasoning_effort'),
                'service_tier': r.get('service_tier'),
                'app_id': app,
                'app': names.get(app) or ('未识别客户端' if app == 'unknown' else '应用 ' + app[:6]),
                'account_id': account,
                'legacy_account_id': legacy,
                'account': label,
                'decision': decisions[raw_decision],
                'input': r.get('normalized_total_input_tokens'),
                'output': r.get('output_tokens'),
                'reasoning': r.get('reasoning_tokens'),
                'cache_read': r.get('normalized_cache_read_tokens'),
                'latency_ms': r.get('latency_ms'),
                'ttft_ms': r.get('ttft_ms'),
                'failed': bool(r.get('failed')),
                'status_code': status,
                'error': error,
                'fail_summary': fail_summary,
                'estimated_usd': cost,
            })

        unpriced_models = sorted(unpriced_set)
        summary_obj = {**summarize(rows), 'unpriced_models': unpriced_models}
        result = {
            'days': days,
            'from': now - days * 86400000,
            'to': now,
            'generated_at': now,
            'truncated': truncated,
            'row_limit': MAX_ROWS,
            'summary': summary_obj,
            'unpriced_models': unpriced_models,
            'events': safe,
            'models': [],
            'apps': [],
            'accounts': [],
            'hours': [],
            'price_updated_at': max((p.get('updated_at_ms') or 0 for p in prices.values()), default=0),
        }
        for group in groups:
            for k, items in groups[group].items():
                g_label = k
                if group == 'apps':
                    g_label = names.get(k) or ('未识别客户端' if k == 'unknown' else '应用 ' + k[:6])
                elif group == 'accounts':
                    g_label = acct_labels.get(k) or k
                result[group].append({'id': k, 'label': g_label, **summarize(items)})
            result[group].sort(key=lambda r: r['requests'], reverse=True)
        by_hour = {int(r['id']): r for r in result['hours']}
        first = (rows[-1]['timestamp_ms'] if truncated and rows else now - days * 86400000) // 3600000 * 3600000
        result['hours'] = [
            by_hour.get(at, {'id': str(at), 'label': str(at), **summarize([])})
            for at in range(first, now // 3600000 * 3600000 + 1, 3600000)
        ]
        result['query_ms'] = round((time.monotonic() - start) * 1000, 1)
        CACHE[days] = (time.monotonic(), result)
        return result


def model_impact():
    """Count observed routes only. Do not join past events to today's slots or pool."""
    with IMPACT_LOCK:
        if IMPACT_CACHE and time.monotonic() - IMPACT_CACHE['at'] < 60:
            return IMPACT_CACHE['data']
        start = time.monotonic()
        now = int(time.time() * 1000)
        since = now - 86400000
        names = aliases()
        models = {}
        clients = {}
        skipped = scanned = 0
        truncated = False
        with source(2) as db:
            cols = {r[1] for r in db.execute('PRAGMA table_info(usage_events)')}
            fields = ('resolved_model', 'requested_model', 'api_key_hash', 'failed')
            select = ','.join(c if c in cols else 'NULL' for c in fields)
            tag = "CASE WHEN user_agent GLOB 'hg-tag:*' THEN substr(user_agent,1,192) END" if 'user_agent' in cols else 'NULL'
            rows = db.execute(
                f'SELECT {select},{tag} FROM usage_events WHERE timestamp_ms BETWEEN ? AND ? '
                'ORDER BY timestamp_ms DESC LIMIT ?', (since, now, IMPACT_ROWS + 1),
            )
            for model, requested, key, failed, descriptor in rows:
                if scanned == IMPACT_ROWS:
                    truncated = True
                    break
                if scanned % 256 == 0 and time.monotonic() - start > 2:
                    raise backend.Rejected('业务依赖查询超时，请稍后重试', 503)
                scanned += 1
                if not isinstance(model, str) or not model or len(model) > 256 or model in ('-', 'unknown') or model.lower().startswith('slot/'):
                    skipped += 1
                    continue
                if model not in models:
                    models[model] = dict(model=model, requests=0, failed=0, unknown=0, slots=Counter(), direct=Counter())
                item = models[model]
                item['requests'] += 1
                item['failed'] += int(bool(failed))
                if not isinstance(requested, str) or requested in ('', '-', 'unknown') or len(requested) > 256:
                    item['unknown'] += 1
                elif requested.lower().startswith('slot/'):
                    item['slots'][requested] += 1
                else:
                    ident = (key, descriptor)
                    if ident not in clients:
                        clients[ident] = _direct_client(key, descriptor, names)
                    item['direct'][clients[ident]] += 1

        top = sorted(models.values(), key=lambda m: -m['requests'])[:IMPACT_MODELS]
        for item in top:
            for kind in ('slots', 'direct'):
                counts = item[kind]
                item[kind + '_count'] = sum(counts.values())
                item[kind] = [{'label': k, 'requests': v} for k, v in counts.most_common(IMPACT_SOURCES)]
        result = {
            'from': since, 'generated_at': now, 'row_limit': IMPACT_ROWS, 'scanned': scanned,
            'truncated': truncated, 'unresolved': skipped, 'omitted_models': len(models) - len(top), 'models': top,
        }
        IMPACT_CACHE.update(at=start, data=result)
        return result


def _direct_client(key, descriptor, names):
    # Reuse explicit client tags and known key names only, never UA heuristics.
    from unified_usage import KNOWN_HG_KEY_APPS, _parse_client_descriptor
    if descriptor:
        app, purpose, _ = _parse_client_descriptor(descriptor)
        if app:
            return sanitize.sanitize_text(' · '.join(filter(None, (app, purpose))), max_len=80, single_line=True)
    if not isinstance(key, str) or not key:
        return '未识别客户端'
    identity = opaque('app:' + key)
    known = KNOWN_HG_KEY_APPS.get(key[:12])
    return names.get(identity) or (known[1] if known else '应用 ' + identity[:6])


def view(params):
    days = int(params.get('days', ['1'])[0])
    kind = params.get('kind', ['summary'])[0]
    if kind == 'impact' and days == 1:
        return model_impact()
    if kind not in ('summary', 'events'):
        raise backend.Rejected('无效查询')
    data = analytics(days)
    if kind == 'summary':
        return {k: v for k, v in data.items() if k != 'events'}
    model = params.get('model', [''])[0]
    resolved = params.get('resolved', [''])[0]
    app = params.get('app', [''])[0]
    account = params.get('account', [''])[0]
    status = params.get('status', ['all'])[0]
    if status not in ('all', 'failed', 'slow'):
        raise backend.Rejected('无效筛选')
    rows = [
        r for r in data['events']
        if (not model or r['model'] == model)
        and (not resolved or r['resolved_model'] == resolved)
        and (not app or r['app_id'] == app)
        and (not account or r['account_id'] == account or r.get('legacy_account_id') == account)
        and (status != 'failed' or r['failed'])
        and (status != 'slow' or (r.get('ttft_ms') or 0) >= 10000)
    ]
    page = max(0, min((MAX_ROWS - 1) // 50, int(params.get('page', ['0'])[0])))
    return {
        'events': rows[page * 50:(page + 1) * 50],
        'page': page,
        'total': len(rows),
        'truncated': data['truncated'],
        'generated_at': data['generated_at'],
    }


def account_history(account_id):
    a = backend.find_account(account_id)
    identities = {a['name'], a['name'].removesuffix('.json')}
    if a.get('email'):
        identities.add(a['email'])
    with source() as db:
        keys = [
            r[0] for r in db.execute(
                'SELECT DISTINCT account_key FROM account_quota_snapshots WHERE provider=? LIMIT 500',
                (a['provider'],),
            )
        ]
        matched = []
        for key in keys:
            candidates = {key}
            for part in key.split(':'):
                try:
                    candidates.add(bytes.fromhex(part).decode())
                except (ValueError, UnicodeError):
                    pass
            if candidates & identities:
                matched.append(key)
        result = []
        for key in matched[:5]:
            rows = db.execute(
                '''SELECT provider_window_id,window_kind,model_scope_key,cycle_id,cycle_start_ms,cycle_end_ms,plan_type,remaining_percent,used_percent,observed_at_ms
                FROM account_quota_snapshots WHERE account_key=? AND provider=? ORDER BY observed_at_ms DESC LIMIT 3000''',
                (key, a['provider']),
            ).fetchall()
            seen = set()
            for r in rows:
                identity = (r['window_kind'] or r['provider_window_id'], r['model_scope_key'], r['cycle_start_ms'], r['cycle_end_ms'])
                if identity in seen:
                    continue
                seen.add(identity)
                result.append({
                    'window': r['window_kind'] or r['provider_window_id'],
                    'scope': r['model_scope_key'],
                    'start': r['cycle_start_ms'],
                    'end': r['cycle_end_ms'],
                    'plan': r['plan_type'],
                    'remaining': (
                        r['remaining_percent'] if r['remaining_percent'] is not None
                        else 100 - r['used_percent'] if r['used_percent'] is not None else None
                    ),
                    'at': r['observed_at_ms'],
                })
                if len(result) >= 24:
                    break
    with source() as db:
        fresh = db.execute(
            'SELECT * FROM hge_header_observations WHERE account_id=? ORDER BY observed_at DESC LIMIT 3000',
            (account_id,),
        ).fetchall()
        seen = set()
        for row in fresh:
            identity = (row['window'], row['scope'], row['reset_at'])
            if identity in seen:
                continue
            seen.add(identity)
            result = [r for r in result if (r['window'], r.get('scope') or '', r['end']) != identity or r['at'] > row['observed_at']]
            result.append({
                'window': row['window'],
                'scope': row['scope'],
                'start': None,
                'end': row['reset_at'],
                'plan': row['plan'],
                'remaining': row['remaining'],
                'at': row['observed_at'],
            })
    if (backend.DATA / 'observations.sqlite').exists():
        with database(backend.DATA / 'observations.sqlite') as db:
            for (raw,) in db.execute('SELECT data FROM observations WHERE account_id=? ORDER BY at DESC LIMIT 1000', (account_id,)):
                q = backend.legacy_antigravity_pool(json.loads(raw))
                if q is None:
                    continue
                identity = (q['window'], q.get('scope'), q['reset_at'])
                if any((r['window'], r.get('scope'), r['end']) == identity for r in result):
                    continue
                result.append({
                    'window': q['window'],
                    'scope': q.get('scope'),
                    'start': None,
                    'end': q['reset_at'],
                    'plan': q.get('plan'),
                    'remaining': q['remaining'],
                    'at': q['observed_at'],
                })
    return {'cycles': sorted(result, key=lambda r: r['at'], reverse=True)[:24], 'limit': 24}


def health():
    import subprocess
    latest = None
    available = False
    try:
        with source(0.5) as db:
            latest = db.execute('SELECT timestamp_ms FROM usage_events ORDER BY timestamp_ms DESC LIMIT 1').fetchone()
        available = True
    except sqlite3.Error:
        pass
    services = {}
    for name, label in [('collector', 'com.hachimi.hge-collector'), ('gateway', 'com.hachimi.hg')]:
        try:
            r = subprocess.run(['launchctl', 'print', 'gui/501/' + label], capture_output=True, text=True, timeout=2)
            services[name] = r.returncode == 0 and 'state = running' in r.stdout
        except (OSError, subprocess.TimeoutExpired):
            services[name] = None
    try:
        collector = json.loads((backend.DATA / 'collector-status.json').read_text())
    except (OSError, ValueError):
        collector = {}
    services['collector'] = bool(
        services.get('collector')
        and collector.get('state') == 'running'
        and int(time.time() * 1000) - collector.get('heartbeat_at', 0) < 45000
    )
    db_bytes, wal_bytes = slim_db.db_sizes(backend.HISTORY_DB)
    return {
        'collector': collector,
        'database_readable': available,
        'last_event_at': latest[0] if latest else None,
        'services': services,
        'checked_at': int(time.time() * 1000),
        'database_bytes': db_bytes if available else None,
        'db_bytes': db_bytes,
        'wal_bytes': wal_bytes,
        'slim_status': slim_db.status(backend.DATA),
        'queries': {'max_rows': MAX_ROWS, 'cache_seconds': 60, 'sql_deadline_seconds': 8},
        'dependency': None,
        'note': '最近无记录可能是没有流量，不单凭时间判断采集故障',
    }
