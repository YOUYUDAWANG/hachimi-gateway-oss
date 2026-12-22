"""Model pricing store, manual overrides, and automated multi-source sync with family fallback."""
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request

import backend
import estimator

MODELS_DEV_URLS = (
    'https://models.dev/catalog.json',
    'https://models.dev/api.json',
)
LITELLM_URL = 'https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json'

# Built-in reference prices (USD per 1M tokens) for latest production models.
# Tuple: (prompt, completion, cache_read, cache_creation, long_threshold_or_None, long_tuple_or_None, priority_tuple_or_None)
BUILTIN_PRICES = {
    'gpt-image-2.6': (5.0, 40.0, 1.25, 0.0, None, None, None),
    'gpt-image-2.6-sunburst': (5.0, 40.0, 1.25, 0.0, None, None, None),
    'gpt-image-2.6-flare': (2.5, 20.0, 0.625, 0.0, None, None, None),
    'gpt-image-2.5': (5.0, 40.0, 1.25, 0.0, None, None, None),
    'gpt-6.1-terra': (2.5, 15.0, 0.25, 3.125, 272000, (5.0, 22.5, 0.5, 6.25), (5.0, 30.0, 0.5, 6.25)),
    'gpt-6.1-sol': (5.0, 25.0, 0.5, 6.25, 272000, (10.0, 37.5, 1.0, 12.5), (10.0, 50.0, 1.0, 12.5)),
    'gpt-6-luna': (0.25, 1.5, 0.025, 0.3125, 272000, (0.5, 2.25, 0.05, 0.625), (0.5, 3.0, 0.05, 0.625)),
    'gpt-6-astra': (10.0, 50.0, 1.0, 12.5, 272000, (20.0, 75.0, 2.0, 25.0), (20.0, 100.0, 2.0, 25.0)),
    'gpt-5.6-terra': (2.0, 12.0, 0.2, 2.5, 272000, (4.0, 18.0, 0.4, 5.0), (4.0, 24.0, 0.4, 5.0)),
    'gpt-5.6-sol': (4.0, 20.0, 0.4, 5.0, 272000, (8.0, 30.0, 0.8, 10.0), (8.0, 40.0, 0.8, 10.0)),
    'gpt-5.6-luna': (0.2, 1.2, 0.02, 0.25, 272000, (0.4, 1.8, 0.04, 0.5), (0.4, 2.4, 0.04, 0.5)),
    'gpt-5.5': (5.0, 30.0, 0.5, 0.0, 272000, (10.0, 45.0, 1.0, 0.0), (12.5, 75.0, 1.25, 0.0)),
    'gemini-4-argon': (2.0, 12.0, 0.2, 0.0, 200000, (4.0, 18.0, 0.4, 0.0), None),
    'gemini-4-argon-high': (2.0, 12.0, 0.2, 0.0, 200000, (4.0, 18.0, 0.4, 0.0), None),
    'gemini-3.8-flash': (0.5, 3.0, 0.05, 0.0, 200000, (1.0, 4.5, 0.1, 0.0), None),
    'gemini-3.8-flash-high': (0.75, 3.75, 0.075, 0.0, 200000, (1.5, 5.625, 0.15, 0.0), None),
    'gemini-3.8-flash-low': (0.3, 1.8, 0.03, 0.0, None, None, None),
    'gemini-3-flash': (0.35, 2.1, 0.035, 0.0, None, None, None),
    'gemini-omni-1.2-flash': (0.4, 2.4, 0.04, 0.0, None, None, None),
    'claude-opus-5-5': (15.0, 75.0, 1.5, 18.75, 200000, (30.0, 112.5, 3.0, 37.5), None),
    'claude-opus-5-5-high': (15.0, 75.0, 1.5, 18.75, 200000, (30.0, 112.5, 3.0, 37.5), None),
    'claude-sonnet-5-5': (3.0, 15.0, 0.3, 3.75, 200000, (6.0, 22.5, 0.6, 7.5), None),
    'claude-sonnet-5-5-high': (3.0, 15.0, 0.3, 3.75, 200000, (6.0, 22.5, 0.6, 7.5), None),
    'claude-opus-4-7': (15.0, 75.0, 1.5, 18.75, 200000, (30.0, 112.5, 3.0, 37.5), None),
    'claude-fable-5-1': (3.0, 15.0, 0.3, 3.75, 200000, (6.0, 22.5, 0.6, 7.5), None),
    'claude-fable-5-2': (3.0, 15.0, 0.3, 3.75, 200000, (6.0, 22.5, 0.6, 7.5), None),
    'grok-4.7': (3.0, 15.0, 0.75, 0.0, None, None, None),
    'grok-imagine-image-2.0': (2.0, 10.0, 0.0, 0.0, None, None, None),
}


def _open_rw():
    backend.HISTORY_DB.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(backend.HISTORY_DB, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=10000')
    return conn


def ensure_schema(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS model_prices (
            model TEXT PRIMARY KEY,
            prompt_per_1m REAL NOT NULL DEFAULT 0,
            completion_per_1m REAL NOT NULL DEFAULT 0,
            cache_per_1m REAL NOT NULL DEFAULT 0,
            cache_read_per_1m REAL NOT NULL DEFAULT 0,
            cache_creation_per_1m REAL NOT NULL DEFAULT 0,
            prompt_configured INTEGER NOT NULL DEFAULT 0,
            completion_configured INTEGER NOT NULL DEFAULT 0,
            cache_read_configured INTEGER NOT NULL DEFAULT 0,
            cache_creation_configured INTEGER NOT NULL DEFAULT 0,
            source TEXT,
            source_model_id TEXT,
            raw_json TEXT,
            updated_at_ms INTEGER NOT NULL DEFAULT 0,
            synced_at_ms INTEGER
        )
    ''')
    mp_cols = {r[1] for r in conn.execute('PRAGMA table_info(model_prices)')}
    for col, ddl in [
        ('cache_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('cache_read_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('cache_creation_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('prompt_configured', 'INTEGER NOT NULL DEFAULT 1'),
        ('completion_configured', 'INTEGER NOT NULL DEFAULT 1'),
        ('cache_read_configured', 'INTEGER NOT NULL DEFAULT 1'),
        ('cache_creation_configured', 'INTEGER NOT NULL DEFAULT 1'),
        ('source', 'TEXT'),
        ('source_model_id', 'TEXT'),
        ('raw_json', 'TEXT'),
        ('updated_at_ms', 'INTEGER NOT NULL DEFAULT 0'),
        ('synced_at_ms', 'INTEGER'),
    ]:
        if col not in mp_cols:
            conn.execute(f'ALTER TABLE model_prices ADD COLUMN {col} {ddl}')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS model_price_context_tiers (
            model TEXT NOT NULL,
            threshold_tokens INTEGER NOT NULL,
            prompt_per_1m REAL NOT NULL DEFAULT 0,
            completion_per_1m REAL NOT NULL DEFAULT 0,
            cache_per_1m REAL NOT NULL DEFAULT 0,
            cache_read_per_1m REAL NOT NULL DEFAULT 0,
            cache_creation_per_1m REAL NOT NULL DEFAULT 0,
            prompt_configured INTEGER NOT NULL DEFAULT 0,
            completion_configured INTEGER NOT NULL DEFAULT 0,
            cache_configured INTEGER NOT NULL DEFAULT 0,
            cache_read_configured INTEGER NOT NULL DEFAULT 0,
            cache_creation_configured INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (model, threshold_tokens)
        )
    ''')
    ct_cols = {r[1] for r in conn.execute('PRAGMA table_info(model_price_context_tiers)')}
    for col, ddl in [
        ('prompt_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('completion_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('cache_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('cache_read_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('cache_creation_per_1m', 'REAL NOT NULL DEFAULT 0'),
        ('prompt_configured', 'INTEGER NOT NULL DEFAULT 0'),
        ('completion_configured', 'INTEGER NOT NULL DEFAULT 0'),
        ('cache_configured', 'INTEGER NOT NULL DEFAULT 0'),
        ('cache_read_configured', 'INTEGER NOT NULL DEFAULT 0'),
        ('cache_creation_configured', 'INTEGER NOT NULL DEFAULT 0'),
    ]:
        if col not in ct_cols:
            conn.execute(f'ALTER TABLE model_price_context_tiers ADD COLUMN {col} {ddl}')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS model_price_service_tiers (
            model TEXT NOT NULL,
            mode TEXT NOT NULL,
            service_tier TEXT NOT NULL,
            prompt_per_1m REAL NOT NULL DEFAULT 0,
            completion_per_1m REAL NOT NULL DEFAULT 0,
            cache_per_1m REAL NOT NULL DEFAULT 0,
            cache_read_per_1m REAL NOT NULL DEFAULT 0,
            cache_creation_per_1m REAL NOT NULL DEFAULT 0,
            prompt_configured INTEGER NOT NULL DEFAULT 0,
            completion_configured INTEGER NOT NULL DEFAULT 0,
            cache_configured INTEGER NOT NULL DEFAULT 0,
            cache_read_configured INTEGER NOT NULL DEFAULT 0,
            cache_creation_configured INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (model, mode, service_tier)
        )
    ''')


def list_prices():
    if not backend.HISTORY_DB.exists():
        return {'prices': [], 'updated_at': 0}
    conn = sqlite3.connect('file:' + str(backend.HISTORY_DB) + '?mode=ro', uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'model_prices' not in tables:
            return {'prices': [], 'updated_at': 0}
        mp_cols = {r[1] for r in conn.execute('PRAGMA table_info(model_prices)')}
        select_cols = [c for c in (
            'model', 'prompt_per_1m', 'completion_per_1m', 'cache_read_per_1m',
            'cache_creation_per_1m', 'prompt_configured', 'completion_configured',
            'cache_read_configured', 'cache_creation_configured', 'source', 'updated_at_ms',
        ) if c in mp_cols]
        rows = [dict(r) for r in conn.execute(f"SELECT {','.join(select_cols)} FROM model_prices ORDER BY model ASC LIMIT 5000")]
        ctx_map = {}
        if 'model_price_context_tiers' in tables:
            ct_cols = {r[1] for r in conn.execute('PRAGMA table_info(model_price_context_tiers)')}
            if 'prompt_per_1m' in ct_cols:
                for r in conn.execute(
                    'SELECT model, threshold_tokens, prompt_per_1m, completion_per_1m, '
                    'cache_read_per_1m, cache_creation_per_1m FROM model_price_context_tiers '
                    'ORDER BY threshold_tokens ASC'
                ):
                    ctx_map.setdefault(r['model'], []).append(dict(r))
        svc_map = {}
        if 'model_price_service_tiers' in tables:
            for r in conn.execute(
                'SELECT model, mode, service_tier, prompt_per_1m, completion_per_1m, '
                'cache_read_per_1m, cache_creation_per_1m FROM model_price_service_tiers'
            ):
                svc_map.setdefault(r['model'], []).append(dict(r))
        updated_at = 0
        for item in rows:
            item.setdefault('source', '')
            item['source'] = item['source'] or 'unknown'
            item.setdefault('updated_at_ms', 0)
            updated_at = max(updated_at, int(item['updated_at_ms'] or 0))
            item['context_tiers'] = ctx_map.get(item['model'], [])
            item['service_tiers'] = svc_map.get(item['model'], [])
        return {'prices': rows, 'updated_at': updated_at}
    finally:
        conn.close()


def _validate_rate(value, field_name, default=0.0):
    if value is None or value == '':
        return default, False
    if not backend.number(value) or float(value) < 0 or float(value) > 100000:
        raise backend.Rejected(f'{field_name} 价格必须为非负数值')
    return float(value), True


def _upsert_model_price(conn, model, prompt, completion, cache_read, cache_write, source, now_ms,
                        context_tiers=None, service_tiers=None):
    conn.execute('''
        INSERT INTO model_prices (
            model, prompt_per_1m, completion_per_1m, cache_per_1m,
            cache_read_per_1m, cache_creation_per_1m,
            prompt_configured, completion_configured, cache_read_configured, cache_creation_configured,
            source, source_model_id, updated_at_ms, synced_at_ms
        ) VALUES (?, ?, ?, ?, ?, ?, 1, 1, 1, 1, ?, ?, ?, ?)
        ON CONFLICT(model) DO UPDATE SET
            prompt_per_1m=excluded.prompt_per_1m,
            completion_per_1m=excluded.completion_per_1m,
            cache_per_1m=excluded.cache_per_1m,
            cache_read_per_1m=excluded.cache_read_per_1m,
            cache_creation_per_1m=excluded.cache_creation_per_1m,
            prompt_configured=1,
            completion_configured=1,
            cache_read_configured=1,
            cache_creation_configured=1,
            source=excluded.source,
            source_model_id=excluded.source_model_id,
            updated_at_ms=excluded.updated_at_ms,
            synced_at_ms=excluded.synced_at_ms
    ''', (model, prompt, completion, cache_read, cache_read, cache_write, source, model, now_ms, now_ms))

    if context_tiers is not None:
        conn.execute('DELETE FROM model_price_context_tiers WHERE model=?', (model,))
        for tier in context_tiers:
            thr = int(tier['threshold_tokens'])
            tp = float(tier['prompt_per_1m'])
            tc = float(tier['completion_per_1m'])
            tcr = float(tier.get('cache_read_per_1m', 0.0))
            tcw = float(tier.get('cache_creation_per_1m', 0.0))
            conn.execute('''
                INSERT INTO model_price_context_tiers (
                    model, threshold_tokens, prompt_per_1m, completion_per_1m, cache_per_1m,
                    cache_read_per_1m, cache_creation_per_1m,
                    prompt_configured, completion_configured, cache_configured,
                    cache_read_configured, cache_creation_configured
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, 1, 1, 1)
            ''', (model, thr, tp, tc, tcr, tcr, tcw))

    if service_tiers is not None:
        conn.execute('DELETE FROM model_price_service_tiers WHERE model=?', (model,))
        for st in service_tiers:
            mode = str(st.get('mode') or 'fast')
            tier_name = str(st.get('service_tier') or 'priority')
            sp = float(st['prompt_per_1m'])
            sc = float(st['completion_per_1m'])
            scr = float(st.get('cache_read_per_1m', 0.0))
            scw = float(st.get('cache_creation_per_1m', 0.0))
            conn.execute('''
                INSERT INTO model_price_service_tiers (
                    model, mode, service_tier, prompt_per_1m, completion_per_1m, cache_per_1m,
                    cache_read_per_1m, cache_creation_per_1m,
                    prompt_configured, completion_configured, cache_configured,
                    cache_read_configured, cache_creation_configured
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 1, 1, 1)
            ''', (model, mode, tier_name, sp, sc, scr, scr, scw))


def save_price(data):
    import insights
    model = str(data.get('model') or '').strip()
    if not model or len(model) > 160 or any(ch.isspace() for ch in model):
        raise backend.Rejected('请填写有效的模型 ID')
    prompt, p_ok = _validate_rate(data.get('prompt_per_1m'), '输入')
    completion, c_ok = _validate_rate(data.get('completion_per_1m'), '输出')
    if not p_ok or not c_ok:
        raise backend.Rejected('请填写输入与输出每百万 Token 价格')
    cache_read, _ = _validate_rate(data.get('cache_read_per_1m'), '缓存读取', default=0.0)
    cache_write, _ = _validate_rate(data.get('cache_creation_per_1m'), '缓存写入', default=0.0)

    raw_ctx = data.get('context_tiers')
    parsed_ctx = None
    if raw_ctx is not None:
        if not isinstance(raw_ctx, list) or len(raw_ctx) > 10:
            raise backend.Rejected('长上下文阶梯价格式无效')
        parsed_ctx = []
        for item in raw_ctx:
            if not isinstance(item, dict):
                raise backend.Rejected('长上下文阶梯价格式无效')
            thr = item.get('threshold_tokens')
            if not isinstance(thr, int) or isinstance(thr, bool) or thr <= 0 or thr > 10_000_000:
                raise backend.Rejected('阶梯阈值 Token 必须为正整数')
            tp, tp_ok = _validate_rate(item.get('prompt_per_1m'), '阶梯输入')
            tc, tc_ok = _validate_rate(item.get('completion_per_1m'), '阶梯输出')
            if not tp_ok or not tc_ok:
                raise backend.Rejected('请填写完整的阶梯输入与输出单价')
            tcr, _ = _validate_rate(item.get('cache_read_per_1m'), '阶梯缓存读取', default=0.0)
            tcw, _ = _validate_rate(item.get('cache_creation_per_1m'), '阶梯缓存写入', default=0.0)
            parsed_ctx.append({
                'threshold_tokens': thr, 'prompt_per_1m': tp, 'completion_per_1m': tc,
                'cache_read_per_1m': tcr, 'cache_creation_per_1m': tcw,
            })

    raw_svc = data.get('service_tiers')
    parsed_svc = None
    if raw_svc is not None:
        if not isinstance(raw_svc, list) or len(raw_svc) > 10:
            raise backend.Rejected('服务档位价格格式无效')
        parsed_svc = []
        for item in raw_svc:
            if not isinstance(item, dict):
                raise backend.Rejected('服务档位价格格式无效')
            sp, sp_ok = _validate_rate(item.get('prompt_per_1m'), '档位输入')
            sc, sc_ok = _validate_rate(item.get('completion_per_1m'), '档位输出')
            if not sp_ok or not sc_ok:
                raise backend.Rejected('请填写完整的档位输入与输出单价')
            scr, _ = _validate_rate(item.get('cache_read_per_1m'), '档位缓存读取', default=0.0)
            scw, _ = _validate_rate(item.get('cache_creation_per_1m'), '档位缓存写入', default=0.0)
            parsed_svc.append({
                'mode': str(item.get('mode') or 'fast')[:32],
                'service_tier': str(item.get('service_tier') or 'priority')[:32],
                'prompt_per_1m': sp, 'completion_per_1m': sc,
                'cache_read_per_1m': scr, 'cache_creation_per_1m': scw,
            })

    now_ms = int(time.time() * 1000)
    conn = _open_rw()
    try:
        conn.execute('BEGIN IMMEDIATE')
        ensure_schema(conn)
        _upsert_model_price(
            conn, model, prompt, completion, cache_read, cache_write,
            source='manual', now_ms=now_ms, context_tiers=parsed_ctx, service_tiers=parsed_svc,
        )
        conn.execute('COMMIT')
    except Exception:
        if conn.in_transaction:
            conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()
    insights.invalidate_cache()
    try:
        import unified_usage
        unified_usage.invalidate_cache()
    except Exception:
        pass
    return {'status': 'ok', 'model': model, 'source': 'manual'}


def fetch_json_url(url, timeout=6):
    req = urllib.request.Request(url, headers={'User-Agent': 'HGE-Admin/1.0', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _parse_models_dev(payload):
    out = {}
    if not isinstance(payload, dict):
        return out
    providers = payload.get('providers') if isinstance(payload.get('providers'), dict) else payload
    for _, prov_data in providers.items():
        if not isinstance(prov_data, dict):
            continue
        models = prov_data.get('models') if isinstance(prov_data.get('models'), dict) else prov_data
        if not isinstance(models, dict):
            continue
        for mid, mdata in models.items():
            if not isinstance(mdata, dict):
                continue
            cost = mdata.get('cost') or mdata.get('pricing')
            if not isinstance(cost, dict):
                continue
            inp = cost.get('input')
            comp = cost.get('output')
            if not backend.number(inp) or not backend.number(comp) or inp < 0 or comp < 0:
                continue
            cr = cost.get('cache_read') if backend.number(cost.get('cache_read')) else 0.0
            cw = cost.get('cache_write') if backend.number(cost.get('cache_write')) else 0.0
            clean_id = str(mdata.get('id') or mid).split('/')[-1].strip()
            if not clean_id:
                continue
            ctx_tiers = []
            over = cost.get('context_over_200k')
            if isinstance(over, dict) and backend.number(over.get('input')) and backend.number(over.get('output')):
                ctx_tiers.append({
                    'threshold_tokens': 200000,
                    'prompt_per_1m': float(over['input']),
                    'completion_per_1m': float(over['output']),
                    'cache_read_per_1m': float(over['cache_read']) if backend.number(over.get('cache_read')) else float(cr),
                    'cache_creation_per_1m': float(over['cache_write']) if backend.number(over.get('cache_write')) else float(cw),
                })
            out[clean_id] = {
                'prompt': float(inp), 'completion': float(comp),
                'cache_read': float(cr), 'cache_write': float(cw),
                'source': 'models.dev', 'context_tiers': ctx_tiers or None, 'service_tiers': None,
            }
    return out


def _parse_litellm(payload):
    out = {}
    if not isinstance(payload, dict):
        return out
    for raw_key, info in payload.items():
        if not isinstance(info, dict) or raw_key == 'sample_spec':
            continue
        in_tok = info.get('input_cost_per_token')
        out_tok = info.get('output_cost_per_token')
        if not backend.number(in_tok) or not backend.number(out_tok) or in_tok < 0 or out_tok < 0:
            continue
        prompt = round(float(in_tok) * 1_000_000, 6)
        comp = round(float(out_tok) * 1_000_000, 6)
        if prompt > 50000 or comp > 50000:
            continue
        cr_tok = info.get('cache_read_input_token_cost')
        cw_tok = info.get('cache_creation_input_token_cost')
        cr = round(float(cr_tok) * 1_000_000, 6) if backend.number(cr_tok) and cr_tok >= 0 else 0.0
        cw = round(float(cw_tok) * 1_000_000, 6) if backend.number(cw_tok) and cw_tok >= 0 else 0.0
        clean_id = str(raw_key).split('/')[-1].strip()
        if not clean_id or clean_id in out:
            continue
        ctx_tiers = []
        in_above = info.get('input_cost_per_token_above_200k_tokens')
        out_above = info.get('output_cost_per_token_above_200k_tokens')
        if backend.number(in_above) and backend.number(out_above):
            ctx_tiers.append({
                'threshold_tokens': 200000,
                'prompt_per_1m': round(float(in_above) * 1_000_000, 6),
                'completion_per_1m': round(float(out_above) * 1_000_000, 6),
                'cache_read_per_1m': cr, 'cache_creation_per_1m': cw,
            })
        out[clean_id] = {
            'prompt': prompt, 'completion': comp,
            'cache_read': cr, 'cache_write': cw,
            'source': 'litellm', 'context_tiers': ctx_tiers or None, 'service_tiers': None,
        }
    return out


def _read_estimator_prices():
    out = {}
    path = estimator.estimator_db_path()
    if not path.exists() or not path.is_file():
        return out
    try:
        conn = sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True, timeout=0.5)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return out
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'model_prices' not in tables:
            return out
        cols = {r[1] for r in conn.execute('PRAGMA table_info(model_prices)')}
        if not {'model', 'input', 'output'} <= cols:
            return out
        for r in conn.execute('SELECT * FROM model_prices'):
            d = dict(r)
            model = str(d.get('model') or '').strip()
            if not model or not backend.number(d.get('input')) or not backend.number(d.get('output')):
                continue
            ctx_tiers = []
            if backend.number(d.get('long_input')) and backend.number(d.get('long_output')) and (d['long_input'] > 0 or d['long_output'] > 0):
                thr = 272000 if model.startswith(('gpt-', 'o1', 'o3', 'o4', 'codex')) else 200000
                ctx_tiers.append({
                    'threshold_tokens': thr,
                    'prompt_per_1m': float(d['long_input']),
                    'completion_per_1m': float(d['long_output']),
                    'cache_read_per_1m': float(d.get('long_cache_read') or 0.0),
                    'cache_creation_per_1m': float(d.get('long_cache_write') or 0.0),
                })
            svc_tiers = []
            if backend.number(d.get('fast_input')) and backend.number(d.get('fast_output')) and (d['fast_input'] > 0 or d['fast_output'] > 0):
                svc_tiers.append({
                    'mode': 'fast', 'service_tier': 'priority',
                    'prompt_per_1m': float(d['fast_input']),
                    'completion_per_1m': float(d['fast_output']),
                    'cache_read_per_1m': float(d.get('fast_cache_read') or 0.0),
                    'cache_creation_per_1m': float(d.get('fast_cache_write') or 0.0),
                })
            out[model] = {
                'prompt': float(d['input']),
                'completion': float(d['output']),
                'cache_read': float(d.get('cache_read') or 0.0),
                'cache_write': float(d.get('cache_write') or 0.0),
                'source': 'estimator',
                'context_tiers': ctx_tiers or None,
                'service_tiers': svc_tiers or None,
            }
        return out
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _builtin_catalog():
    out = {}
    for model, (p, c, cr, cw, thr, long_t, prio_t) in BUILTIN_PRICES.items():
        ctx = None
        if thr and long_t:
            ctx = [{
                'threshold_tokens': thr, 'prompt_per_1m': long_t[0],
                'completion_per_1m': long_t[1], 'cache_read_per_1m': long_t[2], 'cache_creation_per_1m': long_t[3],
            }]
        svc = None
        if prio_t:
            svc = [{
                'mode': 'fast', 'service_tier': 'priority', 'prompt_per_1m': prio_t[0],
                'completion_per_1m': prio_t[1], 'cache_read_per_1m': prio_t[2], 'cache_creation_per_1m': prio_t[3],
            }]
        out[model] = {
            'prompt': p, 'completion': c, 'cache_read': cr, 'cache_write': cw,
            'source': 'builtin', 'context_tiers': ctx, 'service_tiers': svc,
        }
    return out


SUFFIX_RE = re.compile(
    r'(?:-(?:low|medium|high|xhigh|fast|slow|build|control|tiered|trial|preview|latest|exp|mini|nano|thinking)|@default)$',
    re.I,
)
PREFIX_RE = re.compile(r'^(?:trae-|vertex-|gcp-|cpa/|hachimi/|hg/|studio/|antigravity/)', re.I)
MINOR_VER_RE = re.compile(r'^([a-z]+-)(\d+)\.(\d+)(-[a-z0-9._-]+)?$', re.I)


def _resolve_family_fallback(model, catalog):
    """Infer a sensible fallback rate for brand-new/effort-variant models from official catalog siblings."""
    raw = (model or '').strip()
    if not raw or raw in catalog:
        return None
    cur = PREFIX_RE.sub('', raw)
    if cur in catalog:
        return {**catalog[cur], 'source': 'auto_inferred'}

    # 1. Iteratively strip effort/speed/build suffixes (e.g. gemini-4-carbon-low -> gemini-4-carbon, grok-4.7-build-fast -> grok-4.7)
    base = cur
    for _ in range(4):
        nxt = SUFFIX_RE.sub('', base)
        if nxt == base:
            break
        base = nxt
        if base in catalog:
            return {**catalog[base], 'source': 'auto_inferred'}

    # 2. Minor version fallback (e.g. gpt-6.2-sol -> gpt-6.1-sol -> gpt-6-sol)
    m = MINOR_VER_RE.match(base)
    if m:
        pfx, maj, minor, tail = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4) or ''
        for dec in range(minor - 1, -1, -1):
            cand = f'{pfx}{maj}.{dec}{tail}' if dec > 0 else f'{pfx}{maj}{tail}'
            if cand in catalog:
                return {**catalog[cand], 'source': 'auto_inferred'}

    # 3. Known codename sibling fallback (e.g. gemini-4-neon / gemini-4-hydrogen -> gemini-4-argon / gemini-4-carbon)
    low = base.lower()
    if low.startswith('gemini-4-'):
        for ref in ('gemini-4-argon', 'gemini-4-carbon', 'gemini-3.8-flash'):
            if ref in catalog:
                return {**catalog[ref], 'source': 'auto_inferred'}
    if low.startswith('grok-4'):
        for ref in ('grok-4.7', 'grok-4'):
            if ref in catalog:
                return {**catalog[ref], 'source': 'auto_inferred'}
    if low.startswith('claude-'):
        for ref in ('claude-sonnet-5-5', 'claude-opus-5-5'):
            if ref in catalog:
                return {**catalog[ref], 'source': 'auto_inferred'}
    return None


def _discover_recent_models(conn, lookback_days=90):
    cutoff = int((time.time() - lookback_days * 86400) * 1000)
    models = set()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'usage_events' in tables:
            cols = {r[1] for r in conn.execute('PRAGMA table_info(usage_events)')}
            m_expr = "COALESCE(NULLIF(resolved_model, ''), model)" if 'resolved_model' in cols else 'model'
            for r in conn.execute(f'SELECT DISTINCT {m_expr} FROM usage_events WHERE timestamp_ms >= ?', (cutoff,)):
                if r[0]:
                    models.add(str(r[0]).strip())
    except sqlite3.Error:
        pass
    ext_db = backend.DATA / 'unified_usage.sqlite'
    if ext_db.exists():
        try:
            ec = sqlite3.connect('file:' + str(ext_db) + '?mode=ro', uri=True, timeout=1.0)
            try:
                for r in ec.execute(
                    "SELECT DISTINCT COALESCE(NULLIF(served_model, ''), model) FROM external_usage_events "
                    "WHERE timestamp_ms >= ? AND dedup_reason = ''",
                    (cutoff,),
                ):
                    if r[0]:
                        models.add(str(r[0]).strip())
            finally:
                ec.close()
        except sqlite3.Error:
            pass
    return models


def _status_path():
    return backend.DATA / 'price-sync-status.json'


def sync_status():
    try:
        data = json.loads(_status_path().read_text(encoding='utf-8'))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {'state': 'pending', 'synced_at_ms': 0, 'message': '等待首次自动巡检'}


def _write_sync_status(payload):
    try:
        p = _status_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False) + '\n', encoding='utf-8')
        tmp.replace(p)
    except OSError:
        pass


def sync_prices(fetcher=fetch_json_url):
    """Merge prices in priority order (manual > estimator > models.dev > litellm > builtin > auto_inferred)."""
    import insights
    merged = _builtin_catalog()
    sources_used = ['builtin']

    # Lower-priority public sources first so higher-priority sources overwrite them cleanly.
    try:
        litellm_data = _parse_litellm(fetcher(LITELLM_URL))
        if litellm_data:
            merged.update(litellm_data)
            sources_used.append('litellm')
    except Exception:
        pass

    for url in MODELS_DEV_URLS:
        try:
            md_data = _parse_models_dev(fetcher(url))
            if md_data:
                merged.update(md_data)
                sources_used.append('models.dev')
                break
        except Exception:
            continue

    est_data = _read_estimator_prices()
    if est_data:
        merged.update(est_data)
        sources_used.append('estimator')

    now_ms = int(time.time() * 1000)
    updated = 0
    inferred = 0
    skipped_manual = 0
    unpriced_remaining = []
    conn = _open_rw()
    try:
        recent_models = _discover_recent_models(conn, lookback_days=90)
        for m in sorted(recent_models):
            if m in merged:
                continue
            fb = _resolve_family_fallback(m, merged)
            if fb is not None:
                merged[m] = fb
                inferred += 1
            else:
                unpriced_remaining.append(m)
        if inferred:
            sources_used.append('auto_inferred')

        conn.execute('BEGIN IMMEDIATE')
        ensure_schema(conn)
        manual_models = {
            r[0] for r in conn.execute("SELECT model FROM model_prices WHERE LOWER(COALESCE(source, '')) = 'manual'")
        }
        for model, entry in merged.items():
            if model in manual_models:
                skipped_manual += 1
                continue
            _upsert_model_price(
                conn, model, entry['prompt'], entry['completion'],
                entry['cache_read'], entry['cache_write'],
                source=entry['source'], now_ms=now_ms,
                context_tiers=entry.get('context_tiers'),
                service_tiers=entry.get('service_tiers'),
            )
            updated += 1
        conn.execute('COMMIT')
    except Exception:
        if conn.in_transaction:
            conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()
    insights.invalidate_cache()
    try:
        import unified_usage
        unified_usage.invalidate_cache()
    except Exception:
        pass
    out = {
        'status': 'ok',
        'state': 'ok',
        'updated': updated,
        'inferred': inferred,
        'skipped_manual': skipped_manual,
        'unpriced_remaining': unpriced_remaining[:20],
        'sources': sources_used,
        'synced_at_ms': now_ms,
        'message': f'已自动同步 {updated} 个模型（其中智能补齐 {inferred} 个新模型）',
    }
    _write_sync_status(out)
    return out


def auto_sync_if_due(interval_seconds=43200, fetcher=fetch_json_url):
    """Run sync automatically every 12h OR whenever a brand-new unpriced model appears in last 7 days."""
    st = sync_status()
    last_ms = int(st.get('synced_at_ms') or 0)
    due = (int(time.time() * 1000) - last_ms) >= int(interval_seconds * 1000)
    if not due and backend.HISTORY_DB.exists():
        try:
            conn = sqlite3.connect('file:' + str(backend.HISTORY_DB) + '?mode=ro', uri=True, timeout=1.0)
            try:
                priced = {r[0] for r in conn.execute('SELECT model FROM model_prices WHERE prompt_configured=1')}
                recent = _discover_recent_models(conn, lookback_days=7)
                if any(m not in priced for m in recent):
                    due = True
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    if not due:
        return None
    return sync_prices(fetcher=fetcher)
