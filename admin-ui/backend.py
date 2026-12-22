"""Server-side HGE gateway adapter: accounts, reset grants, routing, channels, keys, logs."""
from contextlib import contextmanager
import datetime
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from read_remote import collect, credential_dir, format_account_label, load_account_notes, masked, opaque
import sanitize

HOME = Path.home()
DATA = Path(os.getenv('HGE_DATA', str(HOME / '.local/share/hge')))
BASE_URL = os.getenv('HGE_BACKEND', 'http://127.0.0.1:8317')
KEY_FILE = Path(os.getenv('HG_MANAGEMENT_KEY_FILE', str(HOME / '.config/hge/management-key')))
HISTORY_DB = DATA / 'usage.sqlite'
ADMIN_CREDENTIAL = DATA / 'admin-credential.json'

PROVIDERS = {'codex', 'claude', 'antigravity', 'xai', 'kimi', 'kimi-ai', 'workbuddy', 'workbuddy-ai'}
QUOTA_PROVIDERS = {'codex', 'claude', 'antigravity', 'xai', 'kimi', 'kimi-ai', 'aistudio2api', 'workbuddy'}
RESET_GRANT_PROVIDERS = {'codex', 'claude'}
GROK_PERIOD_WINDOWS = {
    'USAGE_PERIOD_TYPE_WEEKLY': ('weekly', 604800),
    'USAGE_PERIOD_TYPE_DAILY': ('daily', 86400),
    'USAGE_PERIOD_TYPE_MONTHLY': ('monthly', None),
}
GROK_BILLING_MARKERS = (
    'isUnifiedBillingUser', 'onDemandCap', 'onDemandUsed',
    'prepaidBalance', 'billingPeriodStart', 'billingPeriodEnd', 'productUsage',
)
CHANNEL_PROVIDERS = ('openai-compatibility', 'vertex', 'claude', 'gemini', 'codex', 'xai')
ROUTING_STRATEGIES = {'round-robin', 'weighted-round-robin', 'fill-first'}

CODEX_RESET_HEADERS = {
    'Authorization': 'Bearer $TOKEN$',
    'Accept': 'application/json',
    'Content-Type': 'application/json',
    'OpenAI-Beta': 'codex-1',
    'Originator': 'Codex Desktop',
    'User-Agent': 'codex-tui/0.149.1 (Mac OS 26.5.2; arm64) iTerm.app/3.6.11 (codex-tui; 0.149.1)',
}

CLAUDE_RESET_HEADERS = {
    'Authorization': 'Bearer $TOKEN$',
    'Content-Type': 'application/json',
    'User-Agent': 'claude-cli/2.1.280 (external, cli)',
    'anthropic-beta': 'oauth-2025-04-20',
}


class Rejected(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@contextmanager
def database(*args, **kwargs):
    connection = sqlite3.connect(*args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


@contextmanager
def preferences_db():
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(DATA / 'preferences.sqlite', timeout=2)
    conn.execute('PRAGMA busy_timeout=2000')
    conn.execute('CREATE TABLE IF NOT EXISTS aliases (id TEXT PRIMARY KEY, name TEXT NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS account_notes (id TEXT PRIMARY KEY, note TEXT NOT NULL)')
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def timestamp(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
        return int(v * 1000) if v < 1e12 else int(v)
    if isinstance(v, str) and v.strip():
        s = v.strip()
        if s.isdigit():
            val = int(s)
            return val * 1000 if val < 1e12 else val
        try:
            return int(datetime.datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp() * 1000)
        except ValueError:
            pass
    return None


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _to_float(v):
    if number(v):
        return float(v)
    if isinstance(v, str) and v.strip():
        try:
            f = float(v.strip())
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _val_num(v):
    if isinstance(v, dict):
        return _to_float(v.get('val'))
    return _to_float(v)


def _is_openrouter_base_url(url):
    raw = str(url or '').strip()
    if not raw:
        return False
    try:
        host = (urllib.parse.urlsplit(raw).hostname or '').lower()
    except ValueError:
        return False
    return host == 'openrouter.ai' or host.endswith('.openrouter.ai')


def _auth_header():
    return 'Bearer ' + KEY_FILE.read_text().strip()


def management(path, payload=None, method=None, etag=None, with_etag=False, allow_error_json=False):
    headers = {'Authorization': _auth_header(), 'Content-Type': 'application/json'}
    if etag:
        headers['If-Match'] = etag
    req = urllib.request.Request(
        BASE_URL + '/v8/management' + path,
        headers=headers,
        data=json.dumps(payload).encode() if payload is not None else None,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as response:
            body = json.load(response)
            if allow_error_json:
                return (response.status, body, response.headers.get('ETag')) if with_etag else (response.status, body)
            return (body, response.headers.get('ETag')) if with_etag else body
    except urllib.error.HTTPError as e:
        raw_err = b''
        try:
            raw_err = e.read()
        except Exception:
            pass
        parsed_err = None
        if raw_err:
            try:
                parsed_err = json.loads(raw_err.decode('utf-8', errors='replace'))
            except ValueError:
                parsed_err = None
        if allow_error_json and isinstance(parsed_err, dict):
            return (e.code, parsed_err, e.headers.get('ETag')) if with_etag else (e.code, parsed_err)
        message = '管理服务拒绝操作'
        if e.code == 412 or (e.code == 409 and etag):
            message = '配置已被其他页面修改，请刷新后重试'
            raise Rejected(message, 409) from None
        elif e.code in (401, 403):
            message = '管理连接认证失败'
        elif e.code == 404:
            message = '目标资源不存在'
        elif e.code == 400 and isinstance(parsed_err, dict):
            detail = sanitize.sanitize_text(parsed_err.get('message') or parsed_err.get('error') or '', max_len=200, single_line=True)
            if detail:
                message = f'配置校验未通过: {detail}'
        raise Rejected(message, 400 if e.code == 400 else 502) from None
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
        raise Rejected('无法连接网关管理服务，请稍后重试', 502) from None


def management_raw(path, data_bytes=None, method='GET', content_type='application/octet-stream', etag=None, accept='*/*'):
    headers = {'Authorization': _auth_header(), 'Accept': accept}
    if data_bytes is not None:
        headers['Content-Type'] = content_type
    if etag:
        headers['If-Match'] = etag
    req = urllib.request.Request(
        BASE_URL + '/v8/management' + path,
        headers=headers,
        data=data_bytes,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as response:
            return response.read(), response.headers.get('ETag')
    except urllib.error.HTTPError as e:
        raw_err = b''
        try:
            raw_err = e.read()
        except Exception:
            pass
        parsed_err = None
        if raw_err:
            try:
                parsed_err = json.loads(raw_err.decode('utf-8', errors='replace'))
            except ValueError:
                parsed_err = None
        if e.code == 412:
            raise Rejected('配置已被其他页面修改，请刷新后重试', 409) from None
        if e.code in (401, 403):
            raise Rejected('管理连接认证失败', 502) from None
        if e.code == 404:
            raise Rejected('目标文件或配置不存在', 404) from None
        if e.code == 400 and isinstance(parsed_err, dict):
            detail = sanitize.sanitize_text(parsed_err.get('message') or parsed_err.get('error') or '', max_len=240, single_line=True)
            raise Rejected(f'校验未通过: {detail}' if detail else '请求格式或配置校验未通过', 400) from None
        raise Rejected('管理服务拒绝操作', 502) from None
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
        raise Rejected('无法连接网关管理服务，请稍后重试', 502) from None


def credentials():
    return management('/credentials')['files']


def auth_dir():
    return credential_dir(HOME, DATA)


def _load_disk_cred(name):
    if not name or '/' in name or '\\' in name or name.startswith('.'):
        return {}
    path = auth_dir() / name
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def client_key_id(raw_key):
    digest = hashlib.sha256(str(raw_key).strip().encode()).hexdigest()
    return opaque('app:' + digest)


def list_client_key_ids():
    try:
        cfg = management('/config')
        keys = (cfg.get('access') or {}).get('api-keys') or []
        return {client_key_id(k) for k in keys if isinstance(k, str) and k.strip()}
    except Exception:
        return set()


def _api_key_account_id(provider, group, key):
    secret = key.get('api-key')
    if isinstance(secret, str) and secret:
        identity = json.dumps([provider, group.get('name'), group.get('base-url'), secret])
        return opaque('api:' + identity)
    auth_index = str(key.get('auth_index') or '').strip()
    if auth_index:
        return opaque('api-idx:' + auth_index)
    return ''


def _api_key_enabled(group, key):
    if any(item.get('disabled') or item.get('status') == 'disabled' for item in (group, key)):
        return False
    excluded = key.get('excluded-models', group.get('excluded-models')) or []
    weight = key.get('weight')
    return '*' not in excluded and (weight is None or (type(weight) is int and weight > 0))


def api_accounts(config, notes=None):
    notes = notes if isinstance(notes, dict) else load_account_notes(DATA)
    result = []
    if not isinstance(config, dict):
        return result
    for provider, groups in config.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            group_name = str(group.get('name') or provider)
            for key in group.get('keys', []):
                if not isinstance(key, dict):
                    continue
                aid = _api_key_account_id(provider, group, key)
                if not aid:
                    continue
                excluded = list(key.get('excluded-models', group.get('excluded-models', [])) or [])
                weight = key.get('weight')
                enabled = _api_key_enabled(group, key)
                unavailable = any(item.get('unavailable') or item.get('status') in ('error', 'unavailable')
                                  for item in (group, key))
                note = notes.get(aid, '')
                base_label = f'{group_name} · API Key'
                proxy_raw = str(key.get('proxy-url') or group.get('proxy-url') or '')
                base_url = str(group.get('base-url') or '').strip()
                raw_models = group.get('models') if isinstance(group.get('models'), list) else []
                model_aliases = []
                for m in raw_models:
                    if isinstance(m, dict):
                        alias = str(m.get('alias') or m.get('name') or '').strip()
                    elif isinstance(m, str):
                        alias = m.strip()
                    else:
                        alias = ''
                    if alias and alias not in model_aliases:
                        model_aliases.append(alias)
                refresh_ok = _is_openrouter_base_url(base_url) and bool(key.get('auth_index'))
                result.append({
                    'id': aid,
                    'name': group_name,
                    'email': '',
                    'note': note,
                    'provider': provider,
                    'label': format_account_label(base_label, note),
                    'enabled': enabled,
                    'prefix': str(group.get('prefix') or key.get('prefix') or ''),
                    'priority': group.get('priority', key.get('priority', 0)) or 0,
                    'weight': weight if isinstance(weight, int) else None,
                    'proxy_url': sanitize.sanitize_text(proxy_raw),
                    'base_url': base_url,
                    'models': model_aliases,
                    'excluded_models': [str(x) for x in excluded if isinstance(x, str)],
                    'cooldowns': [],
                    'cooldown_count': 0,
                    'quota_blocked': False,
                    'credits': None,
                    'health': 'disabled' if not enabled else 'unavailable' if unavailable else 'ready',
                    'unavailable': unavailable,
                    'verify_supported': False,
                    'expires_at': None,
                    'last_refresh': None,
                    'success': None,
                    'failed': None,
                    'quota_ids': [],
                    'refresh_supported': refresh_ok,
                    'reset_grant_supported': False,
                    'kind': 'api_key',
                })
    return result


def set_status(account_id, disabled):
    config, etag = management('/config/api-keys', with_etag=True)
    matches = {a['id'] for a in api_accounts(config)}
    if account_id in matches:
        if not etag:
            raise Rejected('配置版本不可用，已取消操作', 502)
        for provider, groups in config.items():
            if not isinstance(groups, list):
                continue
            for group in groups:
                keys = group.get('keys', [])
                for key in keys:
                    one = api_accounts({provider: [{**group, 'keys': [key]}]}, notes={})
                    if not one or one[0]['id'] != account_id:
                        continue
                    if provider == 'openai-compatibility':
                        if len(keys) == 1:
                            group['disabled'] = bool(disabled)
                        else:
                            key['weight'] = 0 if disabled else max(1, int(key.get('weight') or 1))
                    else:
                        excluded = list(key.get('excluded-models', group.get('excluded-models', [])) or [])
                        key['excluded-models'] = (
                            list(dict.fromkeys(excluded + ['*'])) if disabled else [x for x in excluded if x != '*']
                        )
        management('/config/api-keys', config, method='PUT', etag=etag)
        return
    a = find_account(account_id)
    management('/credentials/status', {'name': a['name'], 'auth_index': a['auth_index'], 'disabled': disabled}, method='PATCH')


def find_account(account_id):
    if not isinstance(account_id, str) or not account_id:
        raise Rejected('请选择账号', 400)
    for a in credentials():
        if opaque(a['name']) == account_id:
            return a
    raise Rejected('账号不存在', 404)


def refreshable_api_channels():
    """Return internal refresh descriptors for enabled API-key channels with read-only quota endpoints."""
    try:
        config = management('/config/api-keys')
    except Exception:
        return []
    if not isinstance(config, dict):
        return []
    targets = []
    for provider, groups in config.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict) or group.get('disabled'):
                continue
            base_url = str(group.get('base-url') or '').strip()
            if not _is_openrouter_base_url(base_url):
                continue
            group_name = str(group.get('name') or provider)
            for key in group.get('keys', []):
                if not isinstance(key, dict):
                    continue
                auth_index = str(key.get('auth_index') or '').strip()
                if not auth_index:
                    continue
                if not _api_key_enabled(group, key):
                    continue
                aid = _api_key_account_id(provider, group, key)
                targets.append({
                    'id': aid,
                    'name': group_name,
                    'provider': 'openrouter',
                    'source_provider': provider,
                    'kind': 'api_key',
                    'base_url': base_url,
                    'auth_index': auth_index,
                    'disabled': False,
                })
    return targets


def find_refresh_target(account_id):
    if not isinstance(account_id, str) or not account_id:
        raise Rejected('请选择账号', 400)
    try:
        return find_account(account_id)
    except Rejected as exc:
        if exc.status != 404:
            raise
    for ch in refreshable_api_channels():
        if ch['id'] == account_id:
            return ch
    raise Rejected('账号不存在', 404)


def init_store():
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    with database(DATA / 'observations.sqlite') as db:
        db.execute('CREATE TABLE IF NOT EXISTS observations (id TEXT, account_id TEXT, at INTEGER, data TEXT)')
        db.execute('CREATE INDEX IF NOT EXISTS observation_id_at ON observations(id, at)')
    with preferences_db():
        pass


def _parse_cooldowns(raw_cooldowns):
    out = []
    if not isinstance(raw_cooldowns, list):
        return out
    for item in raw_cooldowns:
        if not isinstance(item, dict):
            continue
        out.append({
            'scope': str(item.get('scope') or 'account'),
            'model_key': str(item.get('model_key') or item.get('model') or ''),
            'reason': sanitize.sanitize_text(item.get('reason') or '', max_len=200, single_line=True),
            'retry_at': timestamp(item.get('retry_at')),
            'remaining_seconds': int(item['remaining_seconds']) if number(item.get('remaining_seconds')) else None,
            'http_status': int(item['http_status']) if number(item.get('http_status')) else None,
        })
    return out


def _parse_bool_flag(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ('true', '1', 'yes'):
            return True
        if s in ('false', '0', 'no'):
            return False
    return None


def _parse_codex_credits_body(body, observed_at=None):
    raw = body.get('credits') if isinstance(body, dict) else None
    if not isinstance(raw, dict):
        return None
    bal = _to_float(raw.get('balance'))
    has_flag = _parse_bool_flag(raw.get('has_credits'))
    unlimited = bool(_parse_bool_flag(raw.get('unlimited')))
    overage_reached = bool(_parse_bool_flag(raw.get('overage_limit_reached')))
    has_credits = bool(has_flag) or (bal is not None and bal > 0)
    if bal is None and not has_credits and not unlimited:
        return None
    out = {
        'balance': round(bal, 2) if bal is not None else None,
        'has_credits': has_credits,
        'unlimited': unlimited,
        'overage_limit_reached': overage_reached,
        'observed_at': timestamp(observed_at),
        'source': 'api_query',
    }
    for range_key in ('approx_local_messages', 'approx_cloud_messages'):
        rv = raw.get(range_key)
        if isinstance(rv, list) and len(rv) == 2 and all(number(x) for x in rv):
            out[range_key] = [int(rv[0]), int(rv[1])]
    return out


_SAFE_SIGNAL_PREFIXES = (
    'anthropic-ratelimit-unified-',
    'x-codex-',
    'x-ratelimit-',
    'retry-after',
)


def _extract_safe_quota_signals(cred):
    """Extract only allowlisted, non-secret rate-limit/quota header signals from a CPA credential."""
    if not isinstance(cred, dict):
        return None
    q = cred.get('quota')
    if not isinstance(q, dict):
        return None
    raw_signals = q.get('signals')
    if not isinstance(raw_signals, dict) or not raw_signals:
        return None
    kept = {}
    for k, v in raw_signals.items():
        kl = str(k).lower()
        if any(kl.startswith(pfx) for pfx in _SAFE_SIGNAL_PREFIXES):
            kept[kl] = str(v)[:120]
    if not kept:
        return None
    return {
        'observed_at': timestamp(q.get('observed_at')),
        'signals': kept,
    }


def _extract_codex_credits_from_signals(cred):
    if not isinstance(cred, dict):
        return None
    candidates = []
    q = cred.get('quota')
    if isinstance(q, dict):
        candidates.append((timestamp(q.get('observed_at')) or 0, q.get('signals')))
    mq = cred.get('model_quotas')
    if isinstance(mq, dict):
        for item in mq.values():
            if isinstance(item, dict):
                candidates.append((timestamp(item.get('observed_at')) or 0, item.get('signals')))
    best = None
    for obs_at, signals in candidates:
        if not isinstance(signals, dict) or not signals:
            continue
        low = {str(k).lower(): v for k, v in signals.items()}
        bal = _to_float(low.get('x-codex-credits-balance'))
        has_flag = _parse_bool_flag(low.get('x-codex-credits-has-credits'))
        unlimited = bool(_parse_bool_flag(low.get('x-codex-credits-unlimited')))
        if bal is None and has_flag is None and not unlimited:
            continue
        has_credits = bool(has_flag) or (bal is not None and bal > 0)
        cand = {
            'balance': round(bal, 2) if bal is not None else None,
            'has_credits': has_credits,
            'unlimited': unlimited,
            'overage_limit_reached': False,
            'observed_at': obs_at or None,
            'source': 'response_header',
        }
        if best is None or (cand['observed_at'] or 0) >= (best['observed_at'] or 0):
            best = cand
    return best


def _merge_latest_credits(a, b):
    if not isinstance(a, dict):
        return b if isinstance(b, dict) else None
    if not isinstance(b, dict):
        return a
    ta = a.get('observed_at') or 0
    tb = b.get('observed_at') or 0
    return b if tb > ta else a


def health_fields(a, parsed_cooldowns=None):
    cds = parsed_cooldowns if parsed_cooldowns is not None else _parse_cooldowns(a.get('cooldowns'))
    status = a.get('status')
    unavailable = bool(a.get('unavailable')) or status in ('error', 'unavailable', 'pending', 'refreshing')
    health = (
        'disabled' if a.get('disabled') or status == 'disabled'
        else 'signin' if a.get('requires_sign_in')
        else 'limited' if a.get('quota_blocked') or cds
        else 'unavailable' if unavailable
        else 'ready'
    )
    return {
        'health': health,
        'unavailable': unavailable,
        'verify_supported': bool(a.get('auth_index')),
        'expires_at': timestamp(a.get('access_token_expires_at')),
        'last_refresh': timestamp(a.get('last_refresh')),
        'success': a.get('success'),
        'failed': a.get('failed'),
        'cooldowns': cds,
        'cooldown_count': len(cds),
        'quota_blocked': bool(a.get('quota_blocked')),
    }


def extract_routing(cfg):
    cfg = cfg if isinstance(cfg, dict) else {}
    routing = cfg.get('routing') if isinstance(cfg.get('routing'), dict) else {}
    retry = routing.get('retry') if isinstance(routing.get('retry'), dict) else {}
    upstream = cfg.get('upstream') if isinstance(cfg.get('upstream'), dict) else {}
    codex_up = upstream.get('codex') if isinstance(upstream.get('codex'), dict) else {}
    obs = cfg.get('observability') if isinstance(cfg.get('observability'), dict) else {}
    logs_cfg = obs.get('logs') if isinstance(obs.get('logs'), dict) else {}
    subagents = routing.get('session-affinity-subagents')
    return {
        'strategy': str(routing.get('strategy') or 'round-robin'),
        'session_affinity': bool(routing.get('session-affinity', False)),
        'session_affinity_subagents': True if subagents is None else bool(subagents),
        'codex_stream_bootstrap_buffering': bool(codex_up.get('stream-bootstrap-buffering', False)),
        'force_model_prefix': bool(routing.get('force-model-prefix', False)),
        'request_retry': int(retry.get('request-retry', 0) or 0),
        'error_logs_max_files': int(logs_cfg.get('error-logs-max-files', 10) if logs_cfg.get('error-logs-max-files') is not None else 10),
    }


def _config_digest(cfg):
    # Bind the edit to the complete management view, including unmasked values.
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(',', ':')).encode()).digest()


def _channel_revision(digest, provider, index):
    return hashlib.sha256(digest + f'{provider}:{index}'.encode()).hexdigest()


def _channel_name(group, provider, index):
    return str(group.get('name') or f'{provider}-{index + 1}')


def _display_header(name, value):
    key = name.lower()
    if (key in sanitize.SECRET_HEADERS or any(s in key for s in ('secret', 'token', 'key', 'auth', 'cookie'))
            or sanitize.sanitize_text(value) != str(value)):
        return sanitize.mask_secret(value)
    return str(value)


def _channel_model_pair(model):
    if isinstance(model, dict) and (model.get('name') or model.get('alias')):
        name = str(model.get('name') or model['alias'])
        return name, str(model.get('alias') or name)
    if isinstance(model, str) and model.strip():
        return model.strip(), model.strip()
    return None


def _display_models(raw):
    if not isinstance(raw, list):
        return []
    return [{'name': pair[0], 'alias': pair[1]} for m in raw if (pair := _channel_model_pair(m))]


def extract_model_governance(cfg):
    cfg = cfg if isinstance(cfg, dict) else {}
    oauth = cfg.get('oauth') if isinstance(cfg.get('oauth'), dict) else {}
    raw_aliases = oauth.get('model-alias') if isinstance(oauth.get('model-alias'), dict) else {}
    aliases = {}
    for ch, items in raw_aliases.items():
        if not isinstance(items, list):
            continue
        aliases[str(ch)] = [
            {
                'name': str(m.get('name') or ''),
                'alias': str(m.get('alias') or ''),
                'fork': bool(m.get('fork', False)),
            }
            for m in items if isinstance(m, dict) and (m.get('name') or m.get('alias'))
        ]

    raw_excl = oauth.get('excluded-models') if isinstance(oauth.get('excluded-models'), dict) else {}
    excluded = {
        str(p): [str(m) for m in items if isinstance(m, str)]
        for p, items in raw_excl.items() if isinstance(items, list)
    }

    api_keys = cfg.get('api-keys') if isinstance(cfg.get('api-keys'), dict) else {}
    digest = _config_digest(cfg)
    channels = []
    for prov in CHANNEL_PROVIDERS:
        groups = api_keys.get(prov)
        if not isinstance(groups, list):
            continue
        for idx, g in enumerate(groups):
            if not isinstance(g, dict):
                continue
            g_name = _channel_name(g, prov, idx)
            raw_keys = g.get('keys') if isinstance(g.get('keys'), list) else []
            masked_keys = []
            first_weight = None
            for k_idx, k in enumerate(raw_keys):
                if not isinstance(k, dict):
                    continue
                if first_weight is None and isinstance(k.get('weight'), int):
                    first_weight = k['weight']
                masked_keys.append({
                    'index': k_idx,
                    'masked_key': sanitize.mask_secret(k.get('api-key') or ''),
                    'weight': k.get('weight') if isinstance(k.get('weight'), int) else None,
                    'excluded_models': [str(x) for x in (k.get('excluded-models') or []) if isinstance(x, str)],
                })
            raw_headers = g.get('headers') if isinstance(g.get('headers'), dict) else {}
            safe_headers = {str(k): _display_header(str(k), v) for k, v in raw_headers.items()}
            channels.append({
                'id': opaque(f'chan:{prov}:{idx}:{g_name}'),
                'revision': _channel_revision(digest, prov, idx),
                'provider': prov,
                'index': idx,
                'name': g_name,
                'disabled': bool(g.get('disabled', False)),
                'base_url': str(g.get('base-url') or ''),
                'prefix': str(g.get('prefix') or ''),
                'priority': int(g.get('priority', 0) or 0),
                'weight': first_weight,
                'headers': safe_headers,
                'models': _display_models(g.get('models')),
                'keys': masked_keys,
                'key_count': len(masked_keys),
                'connection_pool': g.get('connection-pool') if isinstance(g.get('connection-pool'), dict) else None,
            })
    return {'aliases': aliases, 'excluded_models': excluded, 'channels': channels}


def extract_client_keys(cfg):
    cfg = cfg if isinstance(cfg, dict) else {}
    access = cfg.get('access') if isinstance(cfg.get('access'), dict) else {}
    raw_keys = access.get('api-keys') if isinstance(access.get('api-keys'), list) else []
    alias_map = {}
    try:
        with preferences_db() as db:
            alias_map = dict(db.execute('SELECT id, name FROM aliases'))
    except sqlite3.Error:
        pass
    out = []
    for k in raw_keys:
        if not isinstance(k, str) or not k.strip():
            continue
        kid = client_key_id(k)
        out.append({
            'id': kid,
            'masked_key': sanitize.mask_secret(k),
            'alias': alias_map.get(kid, ''),
        })
    return out


def _account_fields(a, disk):
    # Use exactly the same projection for the form and its optimistic preconditions.
    def integer(key, default):
        if type(a.get(key)) is int:
            return a[key]
        return disk[key] if type(disk.get(key)) is int else default

    excluded = a.get('excluded_models')
    if not isinstance(excluded, list):
        excluded = disk.get('excluded_models') or disk.get('excluded-models') or []
    proxy = str(a.get('proxy_url') or disk.get('proxy_url') or disk.get('proxy-url') or '').strip()
    return {
        'prefix': str(a.get('prefix') or disk.get('prefix') or ''),
        'priority': integer('priority', 0),
        'weight': integer('weight', None),
        'proxy_url': sanitize.sanitize_text(proxy),
        'excluded_models': [x for x in excluded if isinstance(x, str)],
    }


def snapshot():
    import estimator
    value = collect(HISTORY_DB, data_dir=DATA, home_dir=HOME)
    live = credentials()
    notes = load_account_notes(DATA)

    full_cfg = None
    api_keys_cfg = {}
    try:
        full_cfg = management('/config')
        if isinstance(full_cfg, dict):
            api_keys_cfg = full_cfg.get('api-keys') if isinstance(full_cfg.get('api-keys'), dict) else {}
    except Exception:
        try:
            api_keys_cfg = management('/config/api-keys')
        except Exception:
            api_keys_cfg = {}

    accounts = []
    for a in live:
        disk = _load_disk_cred(a.get('name'))
        aid = opaque(a['name'])
        provider = a.get('provider') or disk.get('type') or 'unknown'
        email = str(a.get('email') or disk.get('email') or '').strip()
        note = notes.get(aid, '')
        identity = email or str(a.get('label') or disk.get('label') or '').strip() or a['name'].removesuffix('.json')
        label = format_account_label(identity, note, fallback=a['name'])
        hf = health_fields(a)
        accounts.append({
            'id': aid,
            'name': a['name'],
            'email': email,
            'note': note,
            'label': label,
            'provider': provider,
            'kind': 'oauth',
            'enabled': hf['health'] != 'disabled',
            **_account_fields(a, disk),
            **hf,
            'requires_sign_in': bool(a.get('requires_sign_in')),
            'organization_type': str(a.get('organization_type') or disk.get('organization_type') or '').strip() or None,
            'rate_limit_tier': str(a.get('rate_limit_tier') or disk.get('rate_limit_tier') or '').strip() or None,
            'plan_type': str(a.get('plan_type') or disk.get('plan_type') or '').strip() or None,
            'quota_signals': _extract_safe_quota_signals(a),
            'credits': _extract_codex_credits_from_signals(a) if provider == 'codex' else None,
            'quota_ids': [],
            'refresh_supported': provider in QUOTA_PROVIDERS,
            'reset_grant_supported': provider in RESET_GRANT_PROVIDERS,
        })

    accounts.extend(api_accounts(api_keys_cfg, notes=notes))
    value['accounts'] = accounts
    _attach_observations(value)
    value['config_available'] = isinstance(full_cfg, dict)
    value['routing'] = extract_routing(full_cfg) if value['config_available'] else None
    value['model_governance'] = extract_model_governance(full_cfg)
    value['client_keys'] = extract_client_keys(full_cfg)
    value['estimator'] = estimator.read_estimator(value['accounts'])
    return value


def _attach_observations(value):
    acct_label_by_id = {a['id']: a['label'] for a in value['accounts']}
    with database(DATA / 'observations.sqlite') as db:
        rows = db.execute(
            'SELECT data FROM observations WHERE at>? ORDER BY at',
            (int(time.time() * 1000) - 48 * 3600000,),
        ).fetchall()
    latest, histories, obs_credits_by_account = {}, {}, {}
    for (raw,) in rows:
        q = legacy_antigravity_pool(json.loads(raw))
        if q is None:
            continue
        # Legacy pre-upgrade Grok 'billing' rows may have filled reset_at from billingPeriodEnd.
        if q.get('provider') == 'xai' and q.get('window') == 'billing' and not isinstance(q.get('details'), dict):
            q = {
                **q,
                'reset_at': None,
                'details': {'legacy_reset_cleared': True},
            }
        if isinstance(q.get('credits'), dict) and q.get('account_id'):
            aid_c = q['account_id']
            obs_credits_by_account[aid_c] = _merge_latest_credits(obs_credits_by_account.get(aid_c), q['credits'])
        latest[q['id']] = q
        points = histories.setdefault(q['id'], [])
        point = {'at': q['observed_at'], 'remaining': q['remaining'], 'reset_at': q['reset_at']}
        if points and points[-1]['at'] == point['at']:
            # Legacy Antigravity rows held one copy per model of the same pool reading.
            if point['remaining'] < points[-1]['remaining']:
                points[-1] = point
            continue
        points.append(point)
    for q in latest.values():
        q['history'] = histories[q['id']][-120:]
        matches = [
            old for old in value['quotas']
            if old['account_id'] == q['account_id'] and old['window'] == q['window']
            and (old.get('scope') or '') == (q.get('scope') or '')
        ]
        if matches and max(old['observed_at'] for old in matches) > q['observed_at']:
            continue
        value['quotas'] = [old for old in value['quotas'] if old not in matches]
        value['quotas'].append(q)

    value['quotas'] = antigravity_pool_quotas(
        value['quotas'], {a['id']: a['provider'] for a in value['accounts']},
    )
    # Drop legacy xai 'billing' rows once a newer period-typed Grok observation exists for the same account.
    xai_typed_newest = {}
    for q in value['quotas']:
        if q.get('provider') == 'xai' and q.get('window') in ('weekly', 'daily', 'monthly') and number(q.get('observed_at')):
            aid_x = q.get('account_id')
            xai_typed_newest[aid_x] = max(xai_typed_newest.get(aid_x, 0), q['observed_at'])
    if xai_typed_newest:
        value['quotas'] = [
            q for q in value['quotas']
            if not (
                q.get('provider') == 'xai'
                and q.get('window') == 'billing'
                and q.get('account_id') in xai_typed_newest
                and (q.get('observed_at') or 0) <= xai_typed_newest[q['account_id']]
            )
        ]

    for q in value['quotas']:
        if q.get('account_id') in acct_label_by_id:
            q['label'] = acct_label_by_id[q['account_id']]

    for a in value['accounts']:
        a['quota_ids'] = [q['id'] for q in value['quotas'] if q['account_id'] == a['id']]
        if a['id'] in obs_credits_by_account:
            a['credits'] = _merge_latest_credits(a.get('credits'), obs_credits_by_account[a['id']])


def quota_snapshot():
    """Lightweight read-only snapshot for quota endpoints: never reads disk OAuth tokens or full /config."""
    init_store()
    value = {'accounts': [], 'quotas': [], 'errors': []}
    notes = load_account_notes(DATA)
    try:
        live = credentials()
    except Rejected as e:
        live = []
        value['errors'].append({'source': 'gateway', 'message': str(e)})
    try:
        api_keys_cfg = management('/config/api-keys')
    except Exception:
        api_keys_cfg = {}

    accounts = []
    for a in live:
        aid = opaque(a['name'])
        provider = a.get('provider') or a.get('type') or 'unknown'
        email = str(a.get('email') or '').strip()
        note = notes.get(aid, '')
        identity = email or str(a.get('label') or '').strip() or a['name'].removesuffix('.json')
        label = format_account_label(identity, note, fallback=a['name'])
        hf = health_fields(a)
        accounts.append({
            'id': aid,
            'name': a['name'],
            'email': email,
            'note': note,
            'label': label,
            'provider': provider,
            'kind': 'oauth',
            'enabled': hf['health'] != 'disabled',
            **hf,
            'requires_sign_in': bool(a.get('requires_sign_in')),
            'organization_type': str(a.get('organization_type') or '').strip() or None,
            'rate_limit_tier': str(a.get('rate_limit_tier') or '').strip() or None,
            'plan_type': str(a.get('plan_type') or '').strip() or None,
            'quota_signals': _extract_safe_quota_signals(a),
            'credits': _extract_codex_credits_from_signals(a) if provider == 'codex' else None,
            'quota_ids': [],
            'refresh_supported': provider in QUOTA_PROVIDERS,
            'reset_grant_supported': provider in RESET_GRANT_PROVIDERS,
        })
    accounts.extend(api_accounts(api_keys_cfg, notes=notes))
    value['accounts'] = accounts
    _attach_observations(value)
    return value


def save_account_note(data):
    import insights
    aid = data.get('id')
    note = data.get('note', '')
    if not isinstance(aid, str) or not 1 <= len(aid) <= 64 or not isinstance(note, str):
        raise Rejected('账号标识或备注格式无效')
    clean_note = note.strip()
    if len(clean_note) > 64:
        raise Rejected('账号备注最多 64 字')

    # Resolve target identity for immediate label preview (works for both OAuth & API keys).
    identity = ''
    try:
        a = find_account(aid)
        disk = _load_disk_cred(a.get('name'))
        identity = str(a.get('email') or disk.get('email') or a.get('label') or a['name'].removesuffix('.json')).strip()
    except Rejected:
        try:
            cfg = management('/config/api-keys')
            match = next((x for x in api_accounts(cfg, notes={}) if x['id'] == aid), None)
            if not match:
                raise Rejected('账号不存在', 404)
            identity = f"{match['name']} · API Key"
        except Rejected:
            raise

    with preferences_db() as db:
        if clean_note:
            db.execute('INSERT OR REPLACE INTO account_notes (id, note) VALUES (?, ?)', (aid, clean_note))
        else:
            db.execute('DELETE FROM account_notes WHERE id = ?', (aid,))
    insights.invalidate_cache()
    return {
        'status': 'ok',
        'id': aid,
        'note': clean_note,
        'label': format_account_label(identity, clean_note),
    }


def _validate_proxy_url(raw):
    s = str(raw or '').strip()
    if not s:
        return ''
    if len(s) > 512:
        raise Rejected('代理地址过长')
    u = urllib.parse.urlsplit(s)
    if u.scheme not in ('http', 'https', 'socks5', 'socks5h') or not u.hostname:
        raise Rejected('代理地址仅支持 http/https/socks5/socks5h 协议')
    if u.query or u.fragment or (u.path and u.path != '/'):
        raise Rejected('代理地址不可包含路径或查询参数')
    if u.scheme in ('socks5', 'socks5h') and not u.port:
        raise Rejected('SOCKS5 代理地址必须显式指定端口')
    return s


def _check_expected(data, current, changed):
    if 'expected' not in data:
        return
    expected = data['expected']
    if not isinstance(expected, dict) or expected.keys() != changed:
        raise Rejected('预期旧值必须与本次修改的字段一一对应')
    for field, old in expected.items():
        if field not in current or type(old) is not type(current[field]) or old != current[field]:
            raise Rejected('数据已被其他页面修改，请刷新后重试', 409)


def patch_account_fields(data, *, before_write=None, restore_defaults=False):
    a = find_account(data.get('id'))
    disk = _load_disk_cred(a.get('name'))
    payload = {'name': a['name']}
    updated = 0
    if 'priority' in data and data['priority'] is not None and data['priority'] != '':
        p = data['priority']
        if isinstance(p, bool) or not isinstance(p, int) or not -100000 <= p <= 100000:
            raise Rejected('优先级必须为整数')
        payload['priority'] = p
        updated += 1
    if 'weight' in data:
        w = data['weight']
        if w is None or w == '':
            payload['weight'] = None if restore_defaults else 1
        elif isinstance(w, bool) or not isinstance(w, int) or not 0 <= w <= 1000000:
            raise Rejected('权重必须为 0 到 1000000 之间的整数')
        else:
            payload['weight'] = w
        updated += 1
    if 'prefix' in data and data['prefix'] is not None:
        pfx = str(data['prefix']).strip()
        if len(pfx) > 64 or any(ch.isspace() for ch in pfx):
            raise Rejected('模型前缀长度不能超过 64 且不含空格')
        payload['prefix'] = pfx
        updated += 1
    if 'proxy_url' in data and data['proxy_url'] is not None:
        raw_proxy = str(data['proxy_url']).strip()
        if '[REDACTED]' in raw_proxy:
            orig_proxy = str(a.get('proxy_url') or disk.get('proxy_url') or disk.get('proxy-url') or '').strip()
            if not orig_proxy or sanitize.sanitize_text(orig_proxy) != raw_proxy:
                raise Rejected('代理地址已变更，请刷新后重试', 409)
            raw_proxy = orig_proxy
        payload['proxy_url'] = _validate_proxy_url(raw_proxy)
        updated += 1
    if 'excluded_models' in data and data['excluded_models'] is not None:
        em = data['excluded_models']
        if not isinstance(em, list) or len(em) > 200 or any(not isinstance(x, str) or len(x) > 160 for x in em):
            raise Rejected('排除模型列表格式无效')
        payload['excluded_models'] = [x.strip() for x in em if x.strip()]
        updated += 1
    if updated == 0:
        raise Rejected('未提供需要修改的账号字段')
    current = _account_fields(a, disk)
    _check_expected(data, current, payload.keys() - {'name'})
    etag = before_write(a, current, payload) if before_write else None
    management('/credentials/fields', payload, method='PATCH', **({'etag': etag} if etag else {}))
    return {'status': 'ok'}


def delete_account(account_id):
    if not isinstance(account_id, str) or not account_id:
        raise Rejected('请选择要删除的账号')
    # Check upstream API key accounts first.
    try:
        config, etag = management('/config/api-keys', with_etag=True)
    except Rejected:
        config, etag = {}, None
    matches = {a['id'] for a in api_accounts(config, notes={})}
    if account_id in matches:
        if not etag:
            raise Rejected('配置版本不可用，已取消删除', 502)
        for provider, groups in list(config.items()):
            if not isinstance(groups, list):
                continue
            new_groups = []
            for group in groups:
                kept_keys = []
                for key in group.get('keys', []):
                    one = api_accounts({provider: [{**group, 'keys': [key]}]}, notes={})
                    if one and one[0]['id'] == account_id:
                        continue
                    kept_keys.append(key)
                if kept_keys:
                    group['keys'] = kept_keys
                    new_groups.append(group)
            config[provider] = new_groups
        management('/config/api-keys', config, method='PUT', etag=etag)
        with preferences_db() as db:
            db.execute('DELETE FROM account_notes WHERE id = ?', (account_id,))
        return {'status': 'ok', 'kind': 'api_key'}

    a = find_account(account_id)
    management('/credentials?name=' + urllib.parse.quote(a['name'], safe=''), method='DELETE')
    with preferences_db() as db:
        db.execute('DELETE FROM account_notes WHERE id = ?', (account_id,))
    return {'status': 'ok', 'kind': 'oauth'}


def export_account(account_id):
    a = find_account(account_id)
    name = a['name']
    try:
        raw_bytes, _ = management_raw('/credentials/download?name=' + urllib.parse.quote(name, safe=''))
        doc = json.loads(raw_bytes.decode('utf-8'))
    except Exception:
        doc = _load_disk_cred(name)
        if not doc:
            raise Rejected('无法读取该账号的凭证文件', 502)
    return {'filename': name, 'document': doc}


def verify_account(data):
    aid = data.get('id')
    try:
        a = find_account(aid)
    except Rejected as exc:
        if exc.status != 404:
            raise
        cfg = management('/config/api-keys')
        if any(row['id'] == aid for row in api_accounts(cfg, notes={})):
            raise Rejected('API Key 渠道暂不支持连通性探测') from None
        raise
    if not a.get('auth_index'):
        raise Rejected('账号缺少可用的认证索引，暂不支持连通性探测')
    payload = {'name': a['name'], 'auth_index': a['auth_index']}
    model = str(data.get('model') or '').strip()
    if model:
        if len(model) > 160 or any(ch.isspace() for ch in model):
            raise Rejected('探活模型名称无效')
        payload['model'] = model
    code, resp = management('/credentials/verify', payload, method='POST', allow_error_json=True)
    verified = bool(resp.get('verified')) and 200 <= code < 300
    msg = sanitize.sanitize_text(
        resp.get('message') or resp.get('error') or ('凭证探活通过' if verified else '凭证探活未通过'),
        max_len=300, single_line=True,
    )
    return {
        'status': 'ok',
        'verified': verified,
        'http_status': resp.get('http_status', code),
        'model': resp.get('model') or model,
        'message': msg,
    }


def reset_account_cooldown(account_id):
    a = find_account(account_id)
    resp = management('/routing/cooldown/reset', {'auth_index': a['auth_index']}, method='POST')
    return {'status': 'ok', 'models': resp.get('models') or []}


def start_oauth_session(data):
    provider = str(data.get('provider') or '').strip()
    if provider not in PROVIDERS:
        raise Rejected('不支持该授权类型')
    target_id = str(data.get('target_id') or data.get('target_auth_id') or data.get('account_id') or '').strip()
    target = find_account(target_id) if target_id else None
    raw_proxy = str(data.get('proxy_url') or '').strip()
    if '[REDACTED]' in raw_proxy and target is not None:
        disk = _load_disk_cred(target.get('name'))
        orig_proxy = str(target.get('proxy_url') or disk.get('proxy_url') or disk.get('proxy-url') or '').strip()
        raw_proxy = orig_proxy if (orig_proxy and sanitize.sanitize_text(orig_proxy) == raw_proxy) else ''
    proxy_url = _validate_proxy_url(raw_proxy) if raw_proxy else ''
    domain = str(data.get('domain') or '').strip()
    if provider == 'kimi' and domain.lower() in ('ai', 'kimi.ai', 'kimi-ai'):
        effective_provider = 'kimi-ai'
    else:
        effective_provider = provider

    if not target and not proxy_url and not domain:
        r = management('/oauth/auth-url?provider=' + urllib.parse.quote(effective_provider))
    else:
        body = {'provider': effective_provider, 'is_webui': True}
        if target is not None:
            body['name'] = target['name']
            body['target_auth_id'] = target['name']
        if proxy_url:
            body['proxy_url'] = proxy_url
        if domain:
            body['domain'] = domain
        r = management('/oauth/auth-url', body, method='POST')
    callback_provider = 'kimi' if effective_provider in ('kimi', 'kimi-ai') else effective_provider
    return r, callback_provider


# Antigravity: every Google model draws from one shared pool with a 5-hour and a
# weekly window. retrieveUserQuotaSummary returns both windows per model group
# (Gemini, and Claude/GPT-OSS); only the Gemini group is shown. If that call
# fails, fetchAvailableModels is the fallback: it reports per model only the
# window that is currently tightest, without naming it, so the distance to its
# reset tells the 5-hour window apart from the weekly one.
ANTIGRAVITY_SUMMARY_URL = 'https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary'
ANTIGRAVITY_SUMMARY_WINDOWS = {
    '5h': 'five_hour', 'five_hour': 'five_hour', 'five-hour': 'five_hour', 'weekly': 'weekly', 'week': 'weekly',
}
ANTIGRAVITY_FIVE_HOUR_MS = 5 * 3600000
ANTIGRAVITY_WINDOW_SLACK_MS = 15 * 60000
ANTIGRAVITY_POOL_WINDOWS = ('five_hour', 'weekly')


def antigravity_summary_pools(body):
    """Google-model windows from retrieveUserQuotaSummary as {window: (remaining_percent, reset)}."""
    pools = {}
    for group in body.get('groups') or []:
        if not isinstance(group, dict):
            continue
        buckets = [b for b in group.get('buckets') or [] if isinstance(b, dict)]
        google = 'gemini' in str(group.get('displayName') or '').lower() or any(
            str(b.get('bucketId') or '').startswith('gemini-') for b in buckets
        )
        if not google:
            continue
        for b in buckets:
            window = ANTIGRAVITY_SUMMARY_WINDOWS.get(str(b.get('window') or '').lower())
            frac = b.get('remainingFraction')
            if frac is None and b.get('resetTime'):
                frac = 0.0  # proto3 JSON drops a zero fraction
            if not window or not number(frac):
                continue
            remaining = max(0.0, min(100.0, float(frac) * 100))
            if window not in pools or remaining < pools[window][0]:
                pools[window] = (remaining, b.get('resetTime'))
    return pools


def antigravity_pool_window(observed_at, reset_at):
    if not number(observed_at) or not number(reset_at):
        return None
    if reset_at - observed_at <= ANTIGRAVITY_FIVE_HOUR_MS + ANTIGRAVITY_WINDOW_SLACK_MS:
        return 'five_hour'
    return 'weekly'


def _antigravity_google_model(name, info):
    vendor = info.get('modelProvider')
    if vendor:
        return vendor == 'MODEL_PROVIDER_GOOGLE'
    return str(name).startswith('gemini-')


def antigravity_google_pool(models, now):
    """Tightest Google-model reading as (remaining_percent, reset_ms), or None."""
    best = None
    for name, info in (models or {}).items():
        if not isinstance(info, dict) or info.get('disabled') or not _antigravity_google_model(name, info):
            continue
        quota = info.get('quotaInfo')
        if not isinstance(quota, dict):
            continue
        reset = timestamp(quota.get('resetTime'))
        if not reset or reset <= now:
            continue  # tab/chat models carry no reset time: they are not metered
        frac = quota.get('remainingFraction')
        if frac is None:
            frac = 0.0  # proto3 JSON drops a zero fraction; the reset time shows the pool is metered
        if not number(frac):
            continue
        remaining = max(0.0, min(100.0, float(frac) * 100))
        if best is None or remaining < best[0]:
            best = (remaining, reset)
    return best


def antigravity_pool_quotas(quotas, providers_by_account):
    """Keep only the Google pool reading from each Antigravity account's newest refresh.

    Legacy per-model observations become pool readings so history stays continuous;
    third-party and older-window readings are dropped (the endpoint has moved on).
    """
    def is_antigravity(q):
        return q.get('provider') == 'antigravity' or providers_by_account.get(q.get('account_id')) == 'antigravity'

    pools = [
        q for q in quotas
        if is_antigravity(q) and q.get('window') in ANTIGRAVITY_POOL_WINDOWS and not q.get('scope')
        and number(q.get('observed_at'))
    ]
    newest = {}
    for q in pools:
        newest[q.get('account_id')] = max(newest.get(q.get('account_id'), 0), q['observed_at'])
    return [q for q in quotas if not is_antigravity(q)] + [
        q for q in pools if q['observed_at'] >= newest[q.get('account_id')] - 60000
    ]


def legacy_antigravity_pool(q):
    """Map a pre-pool per-model observation to the shared Google pool, or None."""
    if q.get('provider') != 'antigravity' or q.get('window') != 'model':
        return q
    if not str(q.get('scope') or '').startswith('gemini-'):
        return None
    window = antigravity_pool_window(q.get('observed_at'), q.get('reset_at'))
    if not window:
        return None
    return {**q, 'window': window, 'scope': '', 'id': opaque('hge:' + q['account_id'] + ':' + window + ':')}


def _sanitize_grok_user_profile(raw):
    """Extract only non-PII subscription/organization metadata from Grok /v1/user?include=subscription."""
    if not isinstance(raw, dict):
        return None
    tier = str(raw.get('subscriptionTier') or raw.get('subscription_tier') or '').strip() or None
    org_type = str(raw.get('organizationType') or '').strip() or None
    team_role = str(raw.get('teamRole') or '').strip() or None
    principal = str(raw.get('principalType') or '').strip() or None
    blocked = str(raw.get('userBlockedReason') or '').strip() or None
    out = {
        'subscription_tier': tier,
        'principal_type': principal,
        'has_grok_code_access': _parse_bool_flag(raw.get('hasGrokCodeAccess')),
        'organization_type': org_type,
        'team_role': team_role,
        'has_team': bool(raw.get('teamId')),
        'has_organization': bool(raw.get('organizationId')),
        'user_blocked_reason': sanitize.sanitize_text(blocked, max_len=120, single_line=True) if blocked else None,
    }
    if not any(v is not None and v is not False for v in out.values()):
        return None
    return out


def _antigravity_other_groups(body):
    """Return sanitized non-Google bucket summaries from retrieveUserQuotaSummary for machine APIs."""
    others = []
    for group in body.get('groups') or []:
        if not isinstance(group, dict):
            continue
        buckets = [b for b in group.get('buckets') or [] if isinstance(b, dict)]
        google = 'gemini' in str(group.get('displayName') or '').lower() or any(
            str(b.get('bucketId') or '').startswith('gemini-') for b in buckets
        )
        if google:
            continue
        group_name = str(group.get('displayName') or 'other').strip()
        for b in buckets:
            window = ANTIGRAVITY_SUMMARY_WINDOWS.get(str(b.get('window') or '').lower())
            frac = b.get('remainingFraction')
            if frac is None and b.get('resetTime'):
                frac = 0.0
            if not window or not number(frac):
                continue
            others.append({
                'group': group_name,
                'bucket_id': str(b.get('bucketId') or ''),
                'window': window,
                'remaining': round(max(0.0, min(100.0, float(frac) * 100.0)), 2),
                'reset_at': timestamp(b.get('resetTime')),
            })
    return others


def _parse_codex_model_usage(raw):
    if not isinstance(raw, dict):
        return None
    out = {}
    for model_name, info in raw.items():
        if not isinstance(info, dict):
            continue
        m_key = str(model_name or '').strip()
        if not m_key:
            continue
        out[m_key] = {
            'available': _parse_bool_flag(info.get('available')),
            'available_at': timestamp(info.get('available_at')),
            'credits_would_enable': _parse_bool_flag(info.get('credits_would_enable')),
        }
    return out or None


def normalize(a, body, extra=None):
    p = a['provider']
    now = int(time.time() * 1000)
    extra = extra if isinstance(extra, dict) else {}
    result = []
    is_api_key = a.get('kind') == 'api_key'
    disk = {}
    notes = load_account_notes(DATA)
    aid = str(a['id']) if is_api_key and a.get('id') else opaque(a['name'])
    email = '' if is_api_key else str(a.get('email') or disk.get('email') or '').strip()
    fallback_name = str(a.get('name') or aid)
    acct_label = format_account_label(
        email or a.get('label') or (f'{fallback_name} · API Key' if is_api_key else fallback_name.removesuffix('.json')),
        notes.get(aid, ''),
        fallback=fallback_name,
    )

    def add(window, remaining, reset, scope='', plan_override=None, source_override=None, details=None):
        if not number(remaining) or not 0 <= remaining <= 100:
            return
        plan_val = plan_override or (str(body.get('plan_type')) if body.get('plan_type') else None)
        entry = {
            'id': opaque('hge:' + aid + ':' + window + ':' + scope),
            'account_id': aid,
            'provider': p,
            'label': acct_label,
            'window': window,
            'scope': scope,
            'remaining': round(float(remaining), 2),
            'reset_at': timestamp(reset),
            'observed_at': now,
            'source': source_override or 'api_query',
            'plan': plan_val,
            'history': [],
        }
        if isinstance(details, dict) and details:
            entry['details'] = details
        result.append(entry)

    if p == 'codex':
        codex_credits = _parse_codex_credits_body(body, now)
        model_usage = _parse_codex_model_usage(body.get('model_usage'))
        reset_credits_raw = body.get('rate_limit_reset_credits') if isinstance(body.get('rate_limit_reset_credits'), dict) else None
        reset_credits = None
        if reset_credits_raw:
            reset_credits = {
                'available_count': int(reset_credits_raw.get('available_count') or 0),
                'applicable_available_count': int(reset_credits_raw.get('applicable_available_count') or 0),
            }
        reached_raw = body.get('rate_limit_reached_type')
        reached_type = None
        if isinstance(reached_raw, dict):
            reached_type = {
                'type': str(reached_raw.get('type') or '').strip() or None,
                'details': str(reached_raw.get('details') or '').strip() or None,
            }
        elif isinstance(reached_raw, str) and reached_raw.strip():
            reached_type = {'type': reached_raw.strip(), 'details': None}

        def _add_codex_section(sec_obj, scope_val, section_name):
            if not isinstance(sec_obj, dict):
                return
            sec_allowed = _parse_bool_flag(sec_obj.get('allowed'))
            sec_reached = _parse_bool_flag(sec_obj.get('limit_reached'))
            for key, w in sec_obj.items():
                if key not in ('primary_window', 'secondary_window') or not isinstance(w, dict):
                    continue
                seconds = w.get('limit_window_seconds')
                label = {18000: 'five_hour', 604800: 'weekly', 86400: 'daily'}.get(
                    seconds, str(seconds) + 's' if number(seconds) else key
                )
                used = w.get('used_percent')
                if number(used):
                    rem_pct = max(0.0, min(100.0, 100.0 - float(used)))
                    det = {
                        'endpoint': 'https://chatgpt.com/backend-api/wham/usage',
                        'provider_field': f'{section_name}.{key}',
                        'window_seconds': int(seconds) if number(seconds) else None,
                        'reset_after_seconds': int(w['reset_after_seconds']) if number(w.get('reset_after_seconds')) else None,
                        'used': round(float(used), 2),
                        'remaining_amount': round(rem_pct, 2),
                        'limit': 100.0,
                        'unit': 'percent',
                        'allowed': sec_allowed,
                        'limit_reached': sec_reached,
                    }
                    if section_name == 'rate_limit':
                        if model_usage:
                            det['model_usage'] = model_usage
                        if reset_credits:
                            det['reset_credits'] = reset_credits
                        if reached_type:
                            det['rate_limit_reached_type'] = reached_type
                    add(label, rem_pct, w.get('reset_at'), scope_val, details=det)
                    if codex_credits is not None and section_name == 'rate_limit' and result:
                        result[-1]['credits'] = codex_credits

        _add_codex_section(body.get('rate_limit'), '', 'rate_limit')
        _add_codex_section(body.get('code_review_rate_limit'), 'code_review', 'code_review_rate_limit')
        extra_limits = body.get('additional_rate_limits')
        if isinstance(extra_limits, list):
            for idx, item in enumerate(extra_limits):
                if not isinstance(item, dict):
                    continue
                sc = str(item.get('metered_feature') or item.get('limit_name') or f'additional_{idx + 1}').strip()
                rl = item.get('rate_limit') if isinstance(item.get('rate_limit'), dict) else item
                _add_codex_section(rl, sc, f'additional_rate_limits[{idx}]')
    elif p == 'claude':
        extra_usage_raw = body.get('extra_usage') if isinstance(body.get('extra_usage'), dict) else None
        extra_usage = None
        if extra_usage_raw:
            extra_usage = {
                'is_enabled': _parse_bool_flag(extra_usage_raw.get('is_enabled')),
                'monthly_limit': _to_float(extra_usage_raw.get('monthly_limit')),
                'used_credits': _to_float(extra_usage_raw.get('used_credits')),
                'utilization': _to_float(extra_usage_raw.get('utilization')),
                'currency': str(extra_usage_raw.get('currency') or '').strip() or None,
            }
        for key, w in body.items():
            if key in ('cedar_ember', 'extra_usage'):
                continue
            if isinstance(w, dict) and number(w.get('utilization')):
                used = float(w['utilization'])
                rem_pct = max(0.0, min(100.0, 100.0 - used))
                win_name = {'seven_day': 'weekly'}.get(key, key)
                win_sec = 18000 if key == 'five_hour' else (604800 if 'seven_day' in key else None)
                det = {
                    'endpoint': 'https://api.anthropic.com/api/oauth/usage',
                    'provider_field': key,
                    'window_seconds': win_sec,
                    'used': round(used, 2),
                    'remaining_amount': round(rem_pct, 2),
                    'limit': 100.0,
                    'unit': 'percent',
                }
                if extra_usage and key in ('five_hour', 'seven_day'):
                    det['extra_usage'] = extra_usage
                add(
                    win_name,
                    rem_pct,
                    w.get('resets_at'),
                    '' if key in ('five_hour', 'seven_day') else key,
                    details=det,
                )
    elif p == 'antigravity':
        if isinstance(body.get('groups'), list):
            pools = antigravity_summary_pools(body)
            other_groups = _antigravity_other_groups(body)
            attached_other = False
            for window in ANTIGRAVITY_POOL_WINDOWS:
                if window in pools:
                    rem_v, rst_v = pools[window]
                    det = {
                        'endpoint': ANTIGRAVITY_SUMMARY_URL,
                        'provider_field': f'groups[gemini].{window}',
                        'window_seconds': 18000 if window == 'five_hour' else 604800,
                        'used': round(max(0.0, 100.0 - float(rem_v)), 2),
                        'remaining_amount': round(float(rem_v), 2),
                        'limit': 100.0,
                        'unit': 'percent',
                        'scope_type': 'shared_pool',
                        'pool_name': 'google_gemini',
                        'window_inferred': False,
                    }
                    if other_groups and not attached_other:
                        det['other_groups'] = other_groups
                        attached_other = True
                    add(window, rem_v, rst_v, details=det)
        else:
            pool = antigravity_google_pool(body.get('models'), now)
            if pool:
                win_name = antigravity_pool_window(now, pool[1])
                det = {
                    'endpoint': 'https://cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels',
                    'provider_field': 'models.*.quotaInfo',
                    'window_seconds': 18000 if win_name == 'five_hour' else 604800,
                    'used': round(max(0.0, 100.0 - float(pool[0])), 2),
                    'remaining_amount': round(float(pool[0]), 2),
                    'limit': 100.0,
                    'unit': 'percent',
                    'scope_type': 'shared_pool',
                    'pool_name': 'google_gemini',
                    'window_inferred': True,
                }
                add(win_name, pool[0], pool[1], details=det)
    elif p == 'xai':
        config = body.get('config') if isinstance(body.get('config'), dict) else {}
        period = config.get('currentPeriod') if isinstance(config.get('currentPeriod'), dict) else {}
        user_prof = _sanitize_grok_user_profile(extra.get('user_profile'))
        plan_name = (
            (user_prof or {}).get('subscription_tier')
            or str(body.get('subscription_tier') or body.get('subscriptionTier') or '').strip()
            or None
        )
        period_type = str(period.get('type') or '').strip()
        win_name, win_sec = GROK_PERIOD_WINDOWS.get(period_type, ('billing', None))
        period_start = timestamp(period.get('start'))
        period_end = timestamp(period.get('end'))
        billing_start = timestamp(config.get('billingPeriodStart'))
        billing_end = timestamp(config.get('billingPeriodEnd'))

        used_val = None
        used_omitted_zero = False
        if 'creditUsagePercent' in config and number(config.get('creditUsagePercent')):
            used_val = float(config['creditUsagePercent'])
        elif 'creditUsagePercent' not in config:
            has_contract = bool(plan_name) or any(k in config for k in GROK_BILLING_MARKERS)
            if period_type in GROK_PERIOD_WINDOWS and period_start and period_end and period_end > period_start and has_contract:
                used_val = 0.0
                used_omitted_zero = True

        product_usage = []
        for item in config.get('productUsage') or []:
            if not isinstance(item, dict) or not item.get('product'):
                continue
            pu_val = _to_float(item.get('usagePercent'))
            product_usage.append({
                'product': str(item['product']),
                'used_percent': round(pu_val, 2) if pu_val is not None else 0.0,
                'omitted_zero': 'usagePercent' not in item,
            })

        if used_val is not None and 0.0 <= used_val <= 1000.0:
            rem_pct = max(0.0, min(100.0, 100.0 - used_val))
            det = {
                'endpoint': 'https://cli-chat-proxy.grok.com/v1/billing?format=credits',
                'provider_field': 'config.creditUsagePercent',
                'period_type': period_type or None,
                'window_start_at': period_start,
                'window_seconds': win_sec,
                'used': round(used_val, 2),
                'remaining_amount': round(rem_pct, 2),
                'limit': 100.0,
                'unit': 'percent',
                'used_omitted_zero': used_omitted_zero,
                'billing_period': {
                    'start_at': billing_start,
                    'end_at': billing_end,
                } if (billing_start or billing_end) else None,
                'product_usage': product_usage or None,
                'on_demand': {
                    'cap': _val_num(config.get('onDemandCap')),
                    'used': _val_num(config.get('onDemandUsed')),
                },
                'prepaid_balance': _val_num(config.get('prepaidBalance')),
                'is_unified_billing': _parse_bool_flag(config.get('isUnifiedBillingUser')),
                'top_up_method': str(config.get('topUpMethod') or '').strip() or None,
                'user_profile': user_prof,
            }
            # Never substitute billingPeriodEnd for quota reset when currentPeriod.end is missing.
            add(win_name, rem_pct, period_end, plan_override=plan_name, details=det)

        summary = body.get('rateLimits') or []
        for idx, q in enumerate(summary):
            if isinstance(q, dict) and number(q.get('limit')) and q['limit'] > 0 and number(q.get('remaining')):
                lim = float(q['limit'])
                rem_amt = float(q['remaining'])
                rem_pct = max(0.0, min(100.0, 100.0 * rem_amt / lim))
                raw_sc = str(q.get('scope') or q.get('model') or q.get('name') or '').strip()
                sc = raw_sc or (f'rate_limit_{idx + 1}' if idx > 0 else 'rate_limit')
                det = {
                    'endpoint': 'https://cli-chat-proxy.grok.com/v1/billing?format=credits',
                    'provider_field': f'rateLimits[{idx}]',
                    'scope_type': 'model' if q.get('model') else 'shared_pool',
                    'used': round(max(0.0, lim - rem_amt), 2),
                    'remaining_amount': round(rem_amt, 2),
                    'limit': round(lim, 2),
                    'unit': 'requests',
                }
                add(str(q.get('window', 'weekly')), rem_pct, q.get('resetAt'), scope=sc, plan_override=plan_name, details=det)
    elif p == 'aistudio2api':
        sub = body.get('subscription') if isinstance(body.get('subscription'), dict) else {}
        plan_name = str(sub.get('tierName') or sub.get('plan') or '').strip() or None
        total_models = None
        for s_item in body.get('summary') or []:
            if isinstance(s_item, dict) and 'model' in str(s_item.get('label') or '').lower() and number(s_item.get('value')):
                total_models = int(s_item['value'])
        for group in body.get('groups') or []:
            if not isinstance(group, dict):
                continue
            for b in group.get('buckets') or []:
                if not isinstance(b, dict):
                    continue
                desc = sanitize.sanitize_text(b.get('description') or '', max_len=240, single_line=True)
                avail_m = None
                tot_m = total_models
                m_cnt = re.search(r'(\d+)\s*/\s*(\d+)', desc)
                if m_cnt:
                    avail_m = int(m_cnt.group(1))
                    tot_m = int(m_cnt.group(2))
                frac = b.get('remainingFraction')
                if not number(frac):
                    if avail_m is not None and tot_m and tot_m > 0:
                        frac = avail_m / tot_m
                    else:
                        # Never fabricate 0% exhausted when remainingFraction is absent/null.
                        continue
                rem_pct = max(0.0, min(100.0, float(frac) * 100.0))
                raw_win = sanitize.sanitize_text(b.get('window') or 'daily', max_len=48, single_line=True).lower() or 'daily'
                win_name = 'daily' if raw_win == 'current' else raw_win
                det = {
                    'endpoint': '/v8/management/plugins/aistudio2api/quota',
                    'provider_field': 'groups[].buckets[]',
                    'window_seconds': 86400 if win_name == 'daily' else None,
                    'used': (tot_m - avail_m) if (avail_m is not None and tot_m is not None) else round(max(0.0, 100.0 - rem_pct), 2),
                    'remaining_amount': avail_m if avail_m is not None else round(rem_pct, 2),
                    'limit': tot_m if tot_m is not None else 100.0,
                    'unit': 'models' if (avail_m is not None and tot_m is not None) else 'percent',
                    'subscription': {
                        'plan': str(sub.get('plan') or '').strip() or None,
                        'tier_name': str(sub.get('tierName') or '').strip() or None,
                        'tier_id': str(sub.get('tierId') or '').strip() or None,
                    } if sub else None,
                    'description': desc or None,
                }
                add(win_name, rem_pct, b.get('resetTime'), plan_override=plan_name, source_override='plugin_quota', details=det)
    elif p == 'openrouter':
        data = body.get('data') if isinstance(body.get('data'), dict) else body
        if not isinstance(data, dict):
            return result
        is_free = _parse_bool_flag(data.get('is_free_tier'))
        plan_name = 'free_tier' if is_free else ('paid' if is_free is False else None)
        usage_stats = {
            'usage_total_usd': _to_float(data.get('usage')),
            'usage_daily_usd': _to_float(data.get('usage_daily')),
            'usage_weekly_usd': _to_float(data.get('usage_weekly')),
            'usage_monthly_usd': _to_float(data.get('usage_monthly')),
            'is_free_tier': is_free,
            'key_expires_at': timestamp(data.get('expires_at')),
        }
        free_daily = data.get('free_model_daily_requests') if isinstance(data.get('free_model_daily_requests'), dict) else None
        if free_daily:
            f_lim = _to_float(free_daily.get('limit'))
            f_rem = _to_float(free_daily.get('remaining'))
            f_used = _to_float(free_daily.get('used'))
            if f_lim and f_lim > 0 and (f_rem is not None or f_used is not None):
                rem_amt = f_rem if f_rem is not None else max(0.0, f_lim - f_used)
                used_amt = f_used if f_used is not None else max(0.0, f_lim - rem_amt)
                rem_pct = max(0.0, min(100.0, 100.0 * rem_amt / f_lim))
                det = {
                    'endpoint': 'https://openrouter.ai/api/v1/key',
                    'provider_field': 'data.free_model_daily_requests',
                    'scope_type': 'shared_pool',
                    'window_seconds': 86400,
                    'used': round(used_amt, 4),
                    'remaining_amount': round(rem_amt, 4),
                    'limit': round(f_lim, 4),
                    'unit': 'requests',
                    'reset_policy': 'utc_midnight_documented',
                    **usage_stats,
                }
                add('daily', rem_pct, None, scope='free_models', plan_override=plan_name, details=det)

        eff_budget = data.get('effective_budget') if isinstance(data.get('effective_budget'), dict) else {}
        lim_usd = _to_float(eff_budget.get('limit_usd')) if eff_budget.get('limit_usd') is not None else _to_float(data.get('limit'))
        rem_usd = _to_float(eff_budget.get('remaining_usd')) if eff_budget.get('remaining_usd') is not None else _to_float(data.get('limit_remaining'))
        spend_usd = _to_float(eff_budget.get('spend_usd')) if eff_budget.get('spend_usd') is not None else _to_float(data.get('usage'))
        raw_reset_int = eff_budget.get('reset_interval') if 'reset_interval' in eff_budget else data.get('limit_reset')
        reset_int = str(raw_reset_int or '').strip().lower() or None
        budget_reset_at = timestamp(eff_budget.get('resets_at')) if eff_budget else None
        if lim_usd and lim_usd > 0 and (rem_usd is not None or spend_usd is not None):
            rem_amt = rem_usd if rem_usd is not None else max(0.0, lim_usd - spend_usd)
            used_amt = spend_usd if spend_usd is not None else max(0.0, lim_usd - rem_amt)
            rem_pct = max(0.0, min(100.0, 100.0 * rem_amt / lim_usd))
            win_name = reset_int if reset_int in ('daily', 'weekly', 'monthly') else 'total_budget'
            det = {
                'endpoint': 'https://openrouter.ai/api/v1/key',
                'provider_field': 'data.effective_budget',
                'scope_type': 'account_budget',
                'window_seconds': {'daily': 86400, 'weekly': 604800}.get(reset_int),
                'used': round(used_amt, 6),
                'remaining_amount': round(rem_amt, 6),
                'limit': round(lim_usd, 6),
                'unit': 'usd',
                'reset_interval': reset_int,
                'has_key_limit': True,
                **usage_stats,
            }
            add(win_name, rem_pct, budget_reset_at, scope='key_budget', plan_override=plan_name, details=det)
    elif p in ('kimi', 'kimi-ai'):
        plan_name = str(body.get('user_level_name') or (body.get('user') or {}).get('membership', {}).get('level') or '') or None
        kimi_ep = _kimi_usage_url(a, disk)
        for idx, lim in enumerate(body.get('limits') or []):
            if not isinstance(lim, dict):
                continue
            detail = lim.get('detail') if isinstance(lim.get('detail'), dict) else lim
            win_info = lim.get('window') if isinstance(lim.get('window'), dict) else {}
            dur = _to_float(win_info.get('duration'))
            unit = str(win_info.get('timeUnit') or '').upper()
            win_sec = None
            if dur and 'MINUTE' in unit:
                mins = int(dur)
                win_sec = mins * 60
                w_name = {300: 'five_hour', 60: 'hourly', 1440: 'daily', 10080: 'weekly'}.get(mins, f'{mins}m')
            elif dur and 'HOUR' in unit:
                hrs = int(dur)
                win_sec = hrs * 3600
                w_name = {5: 'five_hour', 1: 'hourly', 24: 'daily', 168: 'weekly'}.get(hrs, f'{hrs}h')
            elif dur and 'DAY' in unit:
                days = int(dur)
                win_sec = days * 86400
                w_name = {1: 'daily', 7: 'weekly', 30: 'monthly'}.get(days, f'{days}d')
            else:
                w_name = f'limit_{idx + 1}' if idx > 0 else 'five_hour'
            limit_v = _to_float(detail.get('limit'))
            rem_v = _to_float(detail.get('remaining'))
            used_v = _to_float(detail.get('used'))
            pct = None
            if limit_v and limit_v > 0:
                if rem_v is not None:
                    pct = max(0.0, min(100.0, 100.0 * rem_v / limit_v))
                elif used_v is not None:
                    pct = max(0.0, min(100.0, 100.0 * (limit_v - used_v) / limit_v))
            reset_v = detail.get('reset_at') or detail.get('resetTime') or detail.get('reset_time')
            if pct is not None:
                det = {
                    'endpoint': kimi_ep,
                    'provider_field': f'limits[{idx}]',
                    'window_seconds': win_sec,
                    'used': used_v if used_v is not None else (round(limit_v - rem_v, 4) if rem_v is not None else None),
                    'remaining_amount': rem_v if rem_v is not None else (round(limit_v - used_v, 4) if used_v is not None else None),
                    'limit': limit_v,
                    'unit': 'requests',
                }
                add(w_name, pct, reset_v, plan_override=plan_name, details=det)

        usages = body.get('usages') if isinstance(body.get('usages'), dict) else {}
        month_total = usages.get('limit_month_total') if isinstance(usages.get('limit_month_total'), dict) else None
        if month_total:
            ratio = _to_float(month_total.get('used_ratio'))
            if ratio is not None:
                pct = (1.0 - ratio) * 100.0 if ratio <= 1.0 else (100.0 - ratio)
                used_pct = round(max(0.0, 100.0 - max(0.0, min(100.0, pct))), 2)
                det = {
                    'endpoint': kimi_ep,
                    'provider_field': 'usages.limit_month_total',
                    'used': used_pct,
                    'remaining_amount': round(max(0.0, min(100.0, pct)), 2),
                    'limit': 100.0,
                    'unit': 'percent',
                }
                add('monthly', max(0.0, min(100.0, pct)), month_total.get('reset_time') or month_total.get('reset_at'), plan_override=plan_name, details=det)
        top_usage = body.get('usage') if isinstance(body.get('usage'), dict) else None
        if top_usage and not month_total:
            limit_v = _to_float(top_usage.get('limit'))
            rem_v = _to_float(top_usage.get('remaining'))
            used_v = _to_float(top_usage.get('used'))
            if limit_v and limit_v > 0 and (rem_v is not None or used_v is not None):
                pct = 100.0 * rem_v / limit_v if rem_v is not None else 100.0 * (limit_v - used_v) / limit_v
                det = {
                    'endpoint': kimi_ep,
                    'provider_field': 'usage',
                    'used': used_v if used_v is not None else (round(limit_v - rem_v, 4) if rem_v is not None else None),
                    'remaining_amount': rem_v if rem_v is not None else (round(limit_v - used_v, 4) if used_v is not None else None),
                    'limit': limit_v,
                    'unit': 'requests',
                }
                add('weekly', max(0.0, min(100.0, pct)), top_usage.get('resetTime') or top_usage.get('reset_at'), plan_override=plan_name, details=det)
    return result


def _persist_observations(observations):
    if not observations:
        return
    init_store()
    with database(DATA / 'observations.sqlite') as db:
        db.executemany(
            'INSERT INTO observations VALUES(?,?,?,?)',
            [(q['id'], q['account_id'], q['observed_at'], json.dumps(q)) for q in observations],
        )
        db.execute('DELETE FROM observations WHERE at<?', (int(time.time() * 1000) - 30 * 86400000,))


def _kimi_usage_url(a, disk=None):
    disk = disk if isinstance(disk, dict) else {}
    prov = str(a.get('provider') or disk.get('type') or '').strip().lower()
    domain = str(a.get('domain') or disk.get('domain') or '').strip().lower()
    oauth_prov = str(a.get('oauth_provider') or disk.get('oauth_provider') or '').strip().lower()
    base_url = str(a.get('base_url') or disk.get('base_url') or disk.get('base-url') or '').strip().lower()
    if prov == 'kimi-ai' or domain in ('ai', 'kimi.ai', 'kimi-ai') or oauth_prov == 'kimi-ai' or 'kimi.ai' in base_url:
        return 'https://api.kimi.ai/coding/v1/usages'
    return 'https://api.kimi.com/coding/v1/usages'


def _antigravity_summary_observations(a, headers, disk):
    """Both Google-model windows from retrieveUserQuotaSummary; [] when unavailable."""
    project = a.get('project_id') or disk.get('project_id') or ''
    try:
        code, body, _ = _upstream_api_call(a, 'POST', ANTIGRAVITY_SUMMARY_URL, headers, {'project': project})
    except Rejected:
        return []
    if code != 200 or not isinstance(body, dict):
        return []
    return normalize(a, body)


def _fetch_grok_user_profile(a, headers):
    """Best-effort read-only Grok subscription tier query; never blocks billing refresh."""
    try:
        code, body, _ = _upstream_api_call(
            a, 'GET', 'https://cli-chat-proxy.grok.com/v1/user?include=subscription', headers
        )
    except Exception:
        return None
    if code == 200 and isinstance(body, dict):
        return body
    return None


def refresh(a):
    p = a['provider']
    if a.get('disabled'):
        raise Rejected('已停用账号不刷新额度')
    if a.get('kind') == 'api_key':
        if not (_is_openrouter_base_url(a.get('base_url')) and a.get('auth_index')):
            raise Rejected('该 API 渠道尚无只读额度查询接口', 422)
        payload = {
            'auth_index': a['auth_index'],
            'url': 'https://openrouter.ai/api/v1/key',
            'method': 'GET',
            'header': {'Authorization': 'Bearer $TOKEN$'},
        }
        r = management('/requests/api-call', payload)
        status = r.get('status_code')
        if status != 200:
            raise Rejected('额度服务返回 ' + str(status) + '，原记录已保留', 502)
        body = r.get('body')
        body = json.loads(body) if isinstance(body, str) else body
        if not isinstance(body, dict):
            raise Rejected('额度响应格式无法识别', 502)
        observations = normalize({**a, 'provider': 'openrouter'}, body)
        if not observations:
            raise Rejected('提供商未返回可识别的额度窗口，原记录已保留', 422)
        _persist_observations(observations)
        return {'status': 'ok', 'windows': len(observations)}

    if p == 'aistudio2api':
        auth_index = str(a.get('auth_index') or '').strip()
        if not auth_index:
            raise Rejected('缺少插件凭证索引，无法刷新额度', 422)
        code, body = management(
            '/plugins/aistudio2api/quota?auth_index=' + urllib.parse.quote(auth_index, safe=''),
            allow_error_json=True,
        )
        if code != 200 or not isinstance(body, dict):
            raise Rejected('插件额度服务返回 ' + str(code) + '，原记录已保留', 502)
        observations = normalize(a, body)
        if not observations:
            raise Rejected('插件未返回可识别的额度窗口，原记录已保留', 422)
        _persist_observations(observations)
        return {'status': 'ok', 'windows': len(observations)}

    need_disk = (
        (p == 'codex' and not a.get('account_id'))
        or (p == 'antigravity' and not a.get('project_id'))
        or (p == 'kimi' and not (a.get('domain') or a.get('oauth_provider') or a.get('base_url')))
    )
    disk = _load_disk_cred(a.get('name')) if need_disk else {}
    urls = {
        'codex': 'https://chatgpt.com/backend-api/wham/usage',
        'claude': 'https://api.anthropic.com/api/oauth/usage',
        'antigravity': 'https://cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels',
        'xai': 'https://cli-chat-proxy.grok.com/v1/billing?format=credits',
        'kimi': _kimi_usage_url(a, disk),
        'kimi-ai': _kimi_usage_url(a, disk),
    }
    if p not in urls:
        raise Rejected('该提供商尚无额度查询适配', 422)
    headers = {'Authorization': 'Bearer $TOKEN$', 'Content-Type': 'application/json'}
    if p == 'claude':
        headers['anthropic-beta'] = 'oauth-2025-04-20'
    elif p == 'antigravity':
        headers['User-Agent'] = 'antigravity/hub/2.23.0 darwin/arm64'
    elif p == 'codex':
        acct_id = str(a.get('account_id') or disk.get('account_id') or '').strip()
        if acct_id:
            headers['Chatgpt-Account-Id'] = acct_id
    if p == 'antigravity':
        observations = _antigravity_summary_observations(a, headers, disk)
        if observations:
            _persist_observations(observations)
            return {'status': 'ok', 'windows': len(observations)}
    payload = {
        'auth_index': a['auth_index'],
        'url': urls[p],
        'method': 'POST' if p == 'antigravity' else 'GET',
        'header': headers,
    }
    if p == 'antigravity':
        payload['data'] = json.dumps({'project': a.get('project_id') or disk.get('project_id') or ''})
    r = management('/requests/api-call', payload)
    status = r.get('status_code')
    if status != 200:
        raise Rejected('额度服务返回 ' + str(status) + '，原记录已保留', 502)
    body = r.get('body')
    body = json.loads(body) if isinstance(body, str) else body
    if not isinstance(body, dict):
        raise Rejected('额度响应格式无法识别', 502)
    extra = None
    if p == 'xai':
        user_prof = _fetch_grok_user_profile(a, headers)
        if user_prof:
            extra = {'user_profile': user_prof}
    observations = normalize(a, body, extra=extra)
    if not observations:
        raise Rejected('提供商未返回可识别的额度窗口，原记录已保留', 422)
    _persist_observations(observations)
    return {'status': 'ok', 'windows': len(observations)}


def _upstream_api_call(a, method, url, headers, json_body=None):
    payload = {
        'auth_index': a['auth_index'],
        'url': url,
        'method': method,
        'header': dict(headers),
    }
    if json_body is not None:
        payload['data'] = json.dumps(json_body)
    resp = management('/requests/api-call', payload)
    code = int(resp.get('status_code') or 0)
    raw_body = resp.get('body')
    parsed = None
    if isinstance(raw_body, dict):
        parsed = raw_body
    elif isinstance(raw_body, str) and raw_body.strip():
        try:
            parsed = json.loads(raw_body)
        except ValueError:
            parsed = None
    return code, parsed, raw_body


def query_reset_grants(account_id):
    a = find_account(account_id)
    p = a.get('provider')
    if p not in RESET_GRANT_PROVIDERS:
        return {
            'supported': False,
            'provider': str(p or 'unknown'),
            'grants': [],
            'message': '该提供商不支持重置卡/重置券',
        }
    if a.get('disabled'):
        raise Rejected('账号已停用，请先启用后再查询重置权益')

    disk = _load_disk_cred(a.get('name'))
    if p == 'codex':
        headers = dict(CODEX_RESET_HEADERS)
        acct_id = str(a.get('account_id') or disk.get('account_id') or '').strip()
        if acct_id:
            headers['Chatgpt-Account-Id'] = acct_id
        code, body, raw = _upstream_api_call(
            a, 'GET', 'https://chatgpt.com/backend-api/wham/rate-limit-reset-credits', headers
        )
        if code != 200 or not isinstance(body, dict):
            detail = sanitize.extract_fail_summary(None, raw if isinstance(raw, str) else json.dumps(body or {}), code)
            raise Rejected(f'查询 GPT/Codex 重置卡失败（HTTP {code}）' + (f': {detail}' if detail else ''), 502)
        avail = int(body.get('available_count') or 0)
        grants = []
        for item in (body.get('credits') or []):
            if not isinstance(item, dict):
                continue
            st = str(item.get('status') or 'unknown')
            usable = st.lower() == 'available'
            rtype = str(item.get('reset_type') or 'codex_rate_limits')
            grants.append({
                'grant_id': str(item.get('id') or ''),
                'title': f'GPT/Codex 限额重置卡 ({rtype})',
                'status': st,
                'starts_at': timestamp(item.get('granted_at')),
                'expires_at': timestamp(item.get('expires_at')),
                'windows': ['five_hour', 'weekly'],
                'details': {
                    'reset_type': rtype,
                    'granted_at': item.get('granted_at'),
                },
                'usable': usable,
            })
        if not grants and avail > 0:
            grants.append({
                'grant_id': 'codex_available_credit',
                'title': f'GPT/Codex 可用限额重置卡（剩余 {avail} 张）',
                'status': 'available',
                'starts_at': None,
                'expires_at': None,
                'windows': ['five_hour', 'weekly'],
                'details': {'available_count': avail},
                'usable': True,
            })
        return {
            'supported': True,
            'provider': 'codex',
            'available_count': avail,
            'grants': grants,
            'message': f'可用重置卡 {avail} 张' if avail > 0 else '当前暂无可用重置卡',
        }

    # Claude Cedar Ember Reset Grants
    code, body, raw = _upstream_api_call(
        a, 'GET', 'https://api.anthropic.com/api/oauth/usage?cedar_ember=1&skip_spend=1', CLAUDE_RESET_HEADERS
    )
    if code != 200 or not isinstance(body, dict):
        detail = sanitize.extract_fail_summary(None, raw if isinstance(raw, str) else json.dumps(body or {}), code)
        raise Rejected(f'查询 Claude 重置券失败（HTTP {code}）' + (f': {detail}' if detail else ''), 502)
    try:
        obs = normalize(a, body)
        if obs:
            _persist_observations(obs)
    except Exception:
        pass
    ce = body.get('cedar_ember') if isinstance(body.get('cedar_ember'), dict) else {}
    eligible = bool(ce.get('eligible'))
    at_limit = bool(ce.get('at_limit'))
    grants = []
    for g in (ce.get('grants') or []):
        if not isinstance(g, dict):
            continue
        left = int(g.get('resets_left') or 0)
        total = int(g.get('resets_total') or 0)
        paused = bool(g.get('paused'))
        usable_now = bool(g.get('usable_now'))
        req_limit = bool(g.get('use_requires_limit'))
        usable = usable_now and (not paused) and left > 0
        if usable:
            st = 'available'
        elif paused:
            st = 'paused'
        elif left <= 0:
            st = 'exhausted'
        elif req_limit and not at_limit:
            st = 'requires_limit'
        else:
            st = 'unavailable'
        label = str(g.get('label') or 'Claude 重置券')
        grants.append({
            'grant_id': str(g.get('id') or ''),
            'title': f'{label}（剩余 {left}/{total}）' if total else label,
            'status': st,
            'starts_at': timestamp(g.get('starts_at')),
            'expires_at': timestamp(g.get('ends_at')),
            'windows': [str(w) for w in (g.get('clears') or [])],
            'details': {
                'resets_left': left,
                'resets_total': total,
                'use_requires_limit': req_limit,
                'at_limit': at_limit,
                'percent_used': g.get('percent_used') or {},
                'cooldown_until': ce.get('cooldown_until'),
            },
            'usable': usable,
        })
    msg = str(ce.get('ineligible_reason') or '') if not eligible and not grants else (
        '当前暂无重置券' if not grants else ''
    )
    return {
        'supported': True,
        'provider': 'claude',
        'eligible': eligible,
        'at_limit': at_limit,
        'grants': grants,
        'message': msg,
    }


def use_reset_grant(data):
    if data.get('confirm') is not True:
        raise Rejected('使用重置卡属于不可逆消费操作，必须传入 confirm: true 二次确认', 400)
    a = find_account(data.get('id'))
    p = a.get('provider')
    if p not in RESET_GRANT_PROVIDERS:
        raise Rejected('该提供商不支持使用重置卡/重置券', 422)
    if a.get('disabled'):
        raise Rejected('账号已停用，请先启用后再使用重置卡')

    disk = _load_disk_cred(a.get('name'))
    grant_id = str(data.get('grant_id') or '').strip()

    if p == 'codex':
        headers = dict(CODEX_RESET_HEADERS)
        acct_id = str(a.get('account_id') or disk.get('account_id') or '').strip()
        if acct_id:
            headers['Chatgpt-Account-Id'] = acct_id
        code, body, raw = _upstream_api_call(
            a,
            'POST',
            'https://chatgpt.com/backend-api/wham/rate-limit-reset-credits/consume',
            headers,
            json_body={'redeem_request_id': str(uuid.uuid4())},
        )
        res_code = str((body or {}).get('code') or '')
        if code != 200 or (res_code and res_code not in ('reset', 'already_redeemed')):
            detail = sanitize.extract_fail_summary(None, raw if isinstance(raw, str) else json.dumps(body or {}), code)
            raise Rejected(f'兑换 GPT/Codex 重置卡未生效（HTTP {code}）' + (f': {detail}' if detail else ''), 502)
        try:
            management('/routing/cooldown/reset', {'auth_index': a['auth_index']}, method='POST')
        except Exception:
            pass
        refreshed = False
        try:
            refresh(a)
            refreshed = True
        except Exception:
            pass
        return {
            'status': 'ok',
            'provider': 'codex',
            'result': res_code or 'reset',
            'message': 'GPT/Codex 重置卡使用成功，已清除冷却锁并刷新额度',
            'refreshed': refreshed,
        }

    # Claude Cedar Ember 2-step consume
    if not grant_id:
        queried = query_reset_grants(opaque(a['name']))
        usable_list = [g for g in queried.get('grants', []) if g.get('usable') and g.get('grant_id')]
        if not usable_list:
            raise Rejected('当前没有立即满足使用条件的 Claude 重置券', 409)
        grant_id = usable_list[0]['grant_id']

    prof_code, prof_body, prof_raw = _upstream_api_call(
        a, 'GET', 'https://api.anthropic.com/api/oauth/profile', CLAUDE_RESET_HEADERS
    )
    org_uuid = ''
    if prof_code == 200 and isinstance(prof_body, dict):
        org_uuid = str((prof_body.get('organization') or {}).get('uuid') or '').strip()
    if not org_uuid:
        org_uuid = str(a.get('organization_uuid') or disk.get('organization_uuid') or '').strip()
    if not org_uuid or not re.fullmatch(r'[A-Za-z0-9-]{8,64}', org_uuid):
        detail = sanitize.extract_fail_summary(None, prof_raw if isinstance(prof_raw, str) else '', prof_code)
        raise Rejected('无法获取 Claude 组织 UUID，未能发起兑换' + (f': {detail}' if detail else ''), 502)

    code, body, raw = _upstream_api_call(
        a,
        'POST',
        f'https://api.anthropic.com/api/organizations/{urllib.parse.quote(org_uuid, safe="")}/reset_rate_limits',
        CLAUDE_RESET_HEADERS,
        json_body={
            'program': 'cedar_ember',
            'grant_id': grant_id,
            'request_id': str(uuid.uuid4()),
        },
    )
    res_val = str((body or {}).get('result') or '')
    if 200 <= code < 300 and res_val in ('reset', 'already_used'):
        try:
            management('/routing/cooldown/reset', {'auth_index': a['auth_index']}, method='POST')
        except Exception:
            pass
        refreshed = False
        try:
            refresh(a)
            refreshed = True
        except Exception:
            pass
        return {
            'status': 'ok',
            'provider': 'claude',
            'result': res_val,
            'message': 'Claude 重置券使用成功，已清除冷却锁并刷新额度',
            'refreshed': refreshed,
        }
    if res_val == 'not_limited':
        raise Rejected('当前账号尚未触及限流，该重置券需限流时方可使用', 409)
    if res_val == 'cooldown' or code == 429:
        raise Rejected('Claude 重置券处于冷却限频中，请稍后再试', 429)
    if res_val == 'ineligible':
        raise Rejected('当前账号不符合该重置券使用条件', 403)
    detail = sanitize.extract_fail_summary(None, raw if isinstance(raw, str) else json.dumps(body or {}), code)
    raise Rejected(f'Claude 重置券兑换失败（HTTP {code}）' + (f': {detail}' if detail else ''), 502)


def import_document(doc, overwrite=False):
    if not isinstance(doc, dict) or doc.get('type') not in {'codex', 'claude', 'antigravity', 'xai', 'kimi'}:
        raise Rejected('请选择支持的 OAuth 凭证 JSON 文件')
    allowed = {
        'type', 'provider', 'oauth_provider', 'portal', 'domain',
        'email', 'label', 'note', 'name',
        'access_token', 'refresh_token', 'id_token', 'expired', 'expires_at', 'expires_in',
        'timestamp', 'last_refresh', 'account_id', 'account_uuid', 'organization_uuid',
        'organization_name', 'project_id', 'token_type', 'scope', 'is_gcp_tos',
        'token', 'api_key', 'proxy_url', 'proxy-url', 'prefix', 'priority', 'weight',
        'excluded_models', 'excluded-models', 'disabled', 'headers',
        'request_retry', 'request-retry', 'websockets', 'device_id', 'device_ids',
        'claude_device_ids', 'base_url', 'base-url', 'user_id', 'plan_type',
    }
    if set(doc) - allowed:
        raise Rejected('文件包含不支持的字段，请仅保留合法 OAuth 凭证与路由元数据字段')
    if not any(isinstance(doc.get(k), str) and doc[k] for k in ('access_token', 'refresh_token', 'token', 'api_key')):
        raise Rejected('文件缺少凭证')
    for field in ('access_token', 'refresh_token', 'token', 'api_key', 'email', 'prefix'):
        v = doc.get(field)
        if v is not None and (not isinstance(v, str) or len(v) > 32000):
            raise Rejected('凭证字段无效')
    for pfield in ('proxy_url', 'proxy-url'):
        if doc.get(pfield):
            _validate_proxy_url(doc[pfield])
    if 'priority' in doc and doc['priority'] is not None:
        if isinstance(doc['priority'], bool) or not isinstance(doc['priority'], int):
            raise Rejected('priority 字段必须为整数')
    if 'weight' in doc and doc['weight'] is not None:
        if isinstance(doc['weight'], bool) or not isinstance(doc['weight'], int) or doc['weight'] < 0:
            raise Rejected('weight 字段必须为非负整数')
    for efield in ('excluded_models', 'excluded-models'):
        if doc.get(efield) is not None:
            if not isinstance(doc[efield], list) or any(not isinstance(x, str) for x in doc[efield]):
                raise Rejected('excluded_models 字段必须为字符串数组')

    matched_path = None
    folder = auth_dir()
    if folder.exists():
        for path in sorted(folder.glob('*.json')):
            try:
                old = json.loads(path.read_text())
            except (ValueError, OSError):
                continue
            if not isinstance(old, dict) or old.get('type') != doc['type']:
                continue
            if any(doc.get(k) and doc.get(k) == old.get(k) for k in ('refresh_token', 'access_token', 'api_key', 'email', 'account_id')):
                matched_path = (path, old)
                break

    if matched_path and not overwrite:
        raise Rejected('该账号已存在；不会覆盖原账号（如需原位修复请开启覆盖选项）', 409)

    clean_doc = dict(doc)
    note_val = clean_doc.pop('note', None)
    if matched_path and overwrite:
        target_name = matched_path[0].name
        prev_disabled = matched_path[1].get('disabled', False)
        if 'disabled' not in clean_doc:
            clean_doc['disabled'] = bool(prev_disabled)
        management('/credentials?name=' + urllib.parse.quote(target_name, safe=''), clean_doc)
        overwritten = True
    else:
        target_name = 'hge-' + secrets.token_hex(16) + '.json'
        if 'disabled' not in clean_doc:
            clean_doc['disabled'] = True
        management('/credentials?name=' + target_name, clean_doc)
        overwritten = False

    if isinstance(note_val, str) and note_val.strip():
        with preferences_db() as db:
            db.execute('INSERT OR REPLACE INTO account_notes (id, note) VALUES (?, ?)', (opaque(target_name), note_val.strip()[:64]))
    return {'status': 'ok', 'overwritten': overwritten, 'name': target_name}


def add_api_key(data):
    """Legacy strict public-HTTPS quick-add endpoint kept for compatibility."""
    provider = data.get('provider')
    if provider not in {'codex', 'claude', 'gemini', 'openai-compatibility'}:
        raise Rejected('不支持该 API 类型')
    key = data.get('key', '')
    name = data.get('name', '').strip()
    url = data.get('base_url', '').strip()
    if not isinstance(key, str) or not 8 <= len(key) <= 4096 or not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', name):
        raise Rejected('名称仅支持字母、数字、下划线和连字符；请填写有效密钥')
    u = urllib.parse.urlsplit(url)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise Rejected('API 地址必须为不含认证信息的 HTTPS 地址')
    try:
        addresses = socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM)
        if any(not ipaddress.ip_address(x[4][0]).is_global for x in addresses):
            raise Rejected('不允许内网 API 地址')
    except (ValueError, socket.gaierror):
        raise Rejected('API 地址无法解析') from None
    models = data.get('models', [])
    if not isinstance(models, list) or not models or len(models) > 100 or any(
        not isinstance(m, str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,160}', m) for m in models
    ):
        raise Rejected('请填写模型 ID，每行一个')
    config, etag = management('/config/api-keys', with_etag=True)
    groups = config.get(provider, []) if isinstance(config, dict) else None
    if not isinstance(groups, list) or not etag:
        raise Rejected('服务未提供安全的配置版本，已取消写入', 502)
    if any(g.get('name') == name or any(k.get('api-key') == key for k in g.get('keys', [])) for g in groups):
        raise Rejected('名称或密钥已存在', 409)
    groups.append({
        'name': name,
        'base-url': url,
        'models': [{'name': m, 'alias': m} for m in dict.fromkeys(models)],
        'keys': [{'api-key': key}],
    })
    management('/config/api-keys', {provider: groups}, method='PATCH', etag=etag)
    return {'status': 'ok'}


def validate_channel_base_url(url, provider):
    raw = str(url or '').strip()
    if not raw:
        if provider == 'openai-compatibility':
            raise Rejected('OpenAI 兼容渠道必须填写上游 Base URL')
        return ''
    if len(raw) > 512:
        raise Rejected('Base URL 长度不能超过 512')
    u = urllib.parse.urlsplit(raw)
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        raise Rejected('Base URL 不可包含账号密码、查询参数或锚点')
    host_low = u.hostname.lower()
    # Explicitly permit loopback bridge endpoints (e.g. local trae-cn 127.0.0.1:18095 / vertex 127.0.0.1:18318).
    if host_low in ('127.0.0.1', 'localhost', '::1'):
        if u.scheme not in ('http', 'https'):
            raise Rejected('本机桥接地址仅支持 http 或 https 协议')
        return raw
    if u.scheme != 'https':
        raise Rejected('非本机公网上游地址必须使用 https:// 协议')
    try:
        ip_lit = ipaddress.ip_address(host_low)
        if not ip_lit.is_global:
            raise Rejected('禁止访问非本机私有网段或云元数据地址')
        return raw
    except ValueError:
        pass
    try:
        addresses = socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM)
        for addr in addresses:
            ip_obj = ipaddress.ip_address(addr[4][0])
            if not ip_obj.is_global:
                raise Rejected('禁止解析到内网或云元数据网段的地址')
    except Rejected:
        raise
    except (ValueError, socket.gaierror):
        raise Rejected('上游 Base URL 域名无法解析') from None
    return raw


def _normalize_channel_models(raw_models, previous=()):
    if not isinstance(raw_models, list) or len(raw_models) > 300:
        raise Rejected('模型映射列表格式无效')
    out = []
    seen = set()
    originals = {_channel_model_pair(m): m for m in previous}
    for item in raw_models:
        if isinstance(item, str):
            m_name = item.strip()
            m_alias = m_name
        elif isinstance(item, dict):
            m_name = str(item.get('name') or '').strip()
            m_alias = str(item.get('alias') or m_name).strip()
        else:
            raise Rejected('模型映射项格式无效')
        if not m_name:
            continue
        if not re.fullmatch(r'[A-Za-z0-9_.:/@+-]{1,160}', m_name) or not re.fullmatch(r'[A-Za-z0-9_.:/@+-]{1,160}', m_alias):
            raise Rejected(f'模型名称或别名含非法字符: {m_name}')
        pair = (m_name, m_alias)
        if pair not in seen:
            seen.add(pair)
            out.append(originals.get(pair, {'name': m_name, 'alias': m_alias}))
    return out


def _versioned_config():
    full_cfg, etag = management('/config', with_etag=True)
    if not isinstance(full_cfg, dict) or not isinstance(etag, str) or not re.fullmatch(r'"[^"\r\n]+"', etag):
        raise Rejected('服务未提供安全的配置版本 ETag，已取消写入', 502)
    return full_cfg, etag


def _channel_target(data, *, deleting=False):
    provider = data.get('provider', data.get('orig_provider'))
    if provider not in CHANNEL_PROVIDERS:
        raise Rejected('不支持的上游渠道类型')
    index = data.get('index')
    original = data.get('orig_name')
    editing = deleting or any(k in data for k in (
        'index', 'orig_provider', 'orig_name', 'revision', 'original_name', 'index_or_name', 'keep_key_indexes',
    ))
    if editing and (
        type(index) is not int or index < 0 or data.get('orig_provider') != provider
        or not isinstance(original, str) or not original or not data.get('revision')
        or data.get('original_name', original) != original or 'index_or_name' in data
        or (deleting and data.get('name', original) != original)
    ):
        raise Rejected('渠道原类型、名称、行号或版本不匹配，请刷新后重试', 409)
    full_cfg, etag = _versioned_config()
    api_keys = full_cfg.get('api-keys', {})
    groups = api_keys.get(provider, []) if isinstance(api_keys, dict) else None
    if not isinstance(groups, list) or any(not isinstance(g, dict) for g in groups):
        raise Rejected('渠道配置结构异常，已取消写入', 502)
    if editing and (
        index >= len(groups) or _channel_name(groups[index], provider, index) != original
        or data['revision'] != _channel_revision(_config_digest(full_cfg), provider, index)
    ):
        raise Rejected('渠道配置已变更，请刷新后重试', 409)
    return provider, list(groups), index, etag


def _masked_input(value):
    return '•' in value or '[redacted]' in value.lower() or '****' in value


def _channel_headers(raw, old):
    if not isinstance(raw, dict) or len(raw) > 32 or not isinstance(old, dict):
        raise Rejected('自定义请求头格式无效')
    previous = {key.lower(): key for key in old}
    if len(previous) != len(old):
        raise Rejected('原配置存在重名请求头，已取消写入', 409)
    result = {}
    seen = set()
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str) or any(c in value for c in '\r\n'):
            raise Rejected('请求头格式无效')
        key, value = key.strip(), value.strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key) or len(value) > 2048 or key.lower() in seen:
            raise Rejected('请求头格式无效或名称重复')
        seen.add(key.lower())
        source = previous.get(key.lower())
        if source is not None and value == _display_header(source, old[source]).strip():
            value = old[source]
        elif _masked_input(value):
            raise Rejected('脱敏请求头与原值不匹配，请刷新或重新填写', 409)
        result[key] = value
    return result


def _channel_keys(data, old_keys, *, restore_defaults=False):
    if not isinstance(old_keys, list) or any(
        not isinstance(k, dict) or not isinstance(k.get('api-key'), str) or not k['api-key'].strip()
        or _masked_input(k['api-key']) for k in old_keys
    ):
        raise Rejected('无法安全读取原 API Key，已取消写入', 502)
    if data.get('replace_keys') or ('keys' in data and 'key' in data):
        raise Rejected('请明确指定保留的 API Key 索引和新增密钥')
    keep = data.get('keep_key_indexes', list(range(len(old_keys))))
    if (not isinstance(keep, list) or any(type(i) is not int or not 0 <= i < len(old_keys) for i in keep)
            or len(set(keep)) != len(keep)):
        raise Rejected('保留的 API Key 索引无效或重复')
    retained = {str(i) for i in keep}
    weights = data.get('key_weights', {})
    if not isinstance(weights, dict) or not weights.keys() <= retained:
        raise Rejected('权重必须按保留的原 API Key 索引指定')
    if any(type(w) is not int or not 0 <= w <= 1000000 for w in weights.values()
           if not (restore_defaults and w is None)):
        raise Rejected('API Key 权重必须为 0 到 1000000 之间的整数')

    # Indices refer to the original array, even when earlier keys are removed.
    final_keys = []
    for i, key in enumerate(old_keys):
        if str(i) not in retained:
            continue
        item = dict(key)
        item.pop('auth_index', None)
        item.pop('auth-index', None)
        if restore_defaults and str(i) in weights and weights[str(i)] is None:
            item.pop('weight', None)
        elif str(i) in weights:
            item['weight'] = weights[str(i)]
        final_keys.append(item)

    new_keys = data.get('keys', [data['key']] if 'key' in data else [])
    if not isinstance(new_keys, list):
        raise Rejected('keys 必须为字符串数组')
    # The legacy default applies only to newly supplied keys.
    weight = data.get('weight')
    if new_keys and weight not in (None, '') and (type(weight) is not int or not 1 <= weight <= 1000000):
        raise Rejected('新增 API Key 权重必须为 1 到 1000000 之间的正整数')
    existing = {k['api-key'].strip() for k in old_keys}
    for raw in new_keys:
        if not isinstance(raw, str) or _masked_input(raw) or any(c in raw for c in '\r\n'):
            raise Rejected('请填写完整的新增 API Key，不可使用脱敏值')
        secret = raw.strip()
        if not 4 <= len(secret) <= 4096 or secret in existing:
            raise Rejected('API Key 长度无效或已存在')
        existing.add(secret)
        item = {'api-key': secret}
        if weight not in (None, ''):
            item['weight'] = weight
        final_keys.append(item)
    if not final_keys:
        raise Rejected('渠道组至少需要包含 1 把有效的 API Key')
    return final_keys


def save_channel(data, *, before_write=None, restore_defaults=False):
    provider, groups, target_pos, etag = _channel_target(data)
    built = dict(groups[target_pos]) if target_pos is not None else {}
    built.pop('auth_index', None)
    built.pop('auth-index', None)
    name = data.get('name', data.get('orig_name'))
    if target_pos is None or name != data['orig_name']:
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.: -]{1,64}', name.strip()):
            raise Rejected('渠道名称不能为空，且仅支持字母、数字、点、冒号、空格、下划线与连字符')
        name = name.strip()
        if any(i != target_pos and _channel_name(g, provider, i) == name for i, g in enumerate(groups)):
            raise Rejected('同类型下已存在同名渠道组', 409)
        built['name'] = name

    changes = {}
    if target_pos is None or ('base_url' in data and data['base_url'] != built.get('base-url', '')):
        changes['base-url'] = validate_channel_base_url(data.get('base_url'), provider)
    if 'prefix' in data:
        prefix = str(data['prefix'] or '').strip()
        if len(prefix) > 64 or any(ch.isspace() for ch in prefix):
            raise Rejected('渠道前缀长度不能超过 64 且不含空格')
        changes['prefix'] = prefix
    if 'priority' in data:
        priority = data['priority']
        if type(priority) is not int or not -100000 <= priority <= 100000:
            raise Rejected('渠道优先级必须为整数')
        changes['priority'] = priority
    if 'models' in data and data['models'] != _display_models(built.get('models')):
        changes['models'] = _normalize_channel_models(data['models'], built.get('models') or [])
    if provider == 'openai-compatibility' and (target_pos is None or 'models' in changes) and not changes.get('models'):
        raise Rejected('OpenAI 兼容渠道至少需要配置一个模型映射')
    if 'headers' in data:
        changes['headers'] = _channel_headers(data['headers'], built.get('headers', {}))
    if 'connection_pool' in data:
        if not isinstance(data['connection_pool'], dict):
            raise Rejected('connection_pool 必须为对象')
        changes['connection-pool'] = data['connection_pool']
    for field, value in changes.items():
        if built.get(field) == value:
            continue
        if value:
            built[field] = value
        else:
            built.pop(field, None)
    if provider == 'openai-compatibility' and 'disabled' in data and isinstance(data['disabled'], bool):
        built['disabled'] = data['disabled']
    built['keys'] = _channel_keys(data, built.get('keys', []), restore_defaults=restore_defaults)

    if before_write:
        before_write(provider, groups, target_pos, built)
    if target_pos is not None:
        groups[target_pos] = built
    else:
        groups.append(built)

    management('/config/api-keys/' + provider, groups, method='PUT', etag=etag)
    return {'status': 'ok', 'provider': provider, 'name': name}


def delete_channel(data, *, before_write=None):
    provider, groups, index, etag = _channel_target(data, deleting=True)
    if before_write:
        before_write(provider, groups, index, None)
    groups.pop(index)
    management('/config/api-keys/' + provider, groups, method='PUT', etag=etag)
    return {'status': 'ok'}


def save_routing(data, *, before_write=None):
    full_cfg, etag = _versioned_config()
    patch_doc = {}
    routing_patch = {}
    if 'strategy' in data and data['strategy'] is not None:
        st = str(data['strategy']).strip()
        if st not in ROUTING_STRATEGIES:
            raise Rejected('不支持的路由策略')
        routing_patch['strategy'] = st
    if 'session_affinity' in data and data['session_affinity'] is not None:
        if not isinstance(data['session_affinity'], bool):
            raise Rejected('session_affinity 必须为布尔值')
        routing_patch['session-affinity'] = data['session_affinity']
    if 'session_affinity_subagents' in data and data['session_affinity_subagents'] is not None:
        if not isinstance(data['session_affinity_subagents'], bool):
            raise Rejected('session_affinity_subagents 必须为布尔值')
        routing_patch['session-affinity-subagents'] = data['session_affinity_subagents']
    if 'force_model_prefix' in data and data['force_model_prefix'] is not None:
        if not isinstance(data['force_model_prefix'], bool):
            raise Rejected('force_model_prefix 必须为布尔值')
        routing_patch['force-model-prefix'] = data['force_model_prefix']
    if 'request_retry' in data and data['request_retry'] is not None:
        rr = data['request_retry']
        if isinstance(rr, bool) or not isinstance(rr, int) or not 0 <= rr <= 20:
            raise Rejected('request_retry 必须为 0 到 20 之间的整数')
        routing_patch['retry'] = {'request-retry': rr}
    if routing_patch:
        patch_doc['routing'] = routing_patch

    if 'codex_stream_bootstrap_buffering' in data and data['codex_stream_bootstrap_buffering'] is not None:
        if not isinstance(data['codex_stream_bootstrap_buffering'], bool):
            raise Rejected('codex_stream_bootstrap_buffering 必须为布尔值')
        patch_doc['upstream'] = {'codex': {'stream-bootstrap-buffering': data['codex_stream_bootstrap_buffering']}}

    if 'error_logs_max_files' in data and data['error_logs_max_files'] is not None:
        mf = data['error_logs_max_files']
        if isinstance(mf, bool) or not isinstance(mf, int) or not 0 <= mf <= 10000:
            raise Rejected('error_logs_max_files 必须为 0 到 10000 之间的整数')
        patch_doc['observability'] = {'logs': {'error-logs-max-files': mf}}

    if not patch_doc:
        raise Rejected('未提供需要保存的路由或日志参数')
    current = extract_routing(full_cfg)
    changed = {field for field in current if data.get(field) is not None}
    _check_expected(data, current, changed)
    if before_write:
        projected = extract_routing(patch_doc)
        before_write(current, {field: projected[field] for field in changed})
    management('/config', patch_doc, method='PATCH', etag=etag)
    return {'status': 'ok'}


def save_model_governance(data):
    full_cfg, etag = management('/config', with_etag=True)
    if not etag or not isinstance(full_cfg, dict):
        raise Rejected('服务未提供安全的配置版本 ETag', 502)
    cur_oauth = full_cfg.get('oauth') if isinstance(full_cfg.get('oauth'), dict) else {}
    oauth_patch = {}

    if 'aliases' in data and data['aliases'] is not None:
        raw_aliases = data['aliases']
        if not isinstance(raw_aliases, dict):
            raise Rejected('aliases 必须为按渠道分组的对象')
        alias_patch = {k: None for k in (cur_oauth.get('model-alias') or {})}
        for ch, items in raw_aliases.items():
            ch_s = str(ch).strip()
            if not ch_s or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', ch_s) or not isinstance(items, list):
                raise Rejected(f'别名渠道 {ch_s} 格式无效')
            cleaned = []
            for m in items:
                if not isinstance(m, dict):
                    raise Rejected('模型别名项必须为对象')
                mn = str(m.get('name') or '').strip()
                ma = str(m.get('alias') or '').strip()
                if not mn or not ma:
                    continue
                if len(mn) > 160 or len(ma) > 160 or any(c.isspace() for c in mn + ma):
                    raise Rejected('模型名称或别名无效')
                entry = {'name': mn, 'alias': ma}
                if m.get('fork'):
                    entry['fork'] = True
                cleaned.append(entry)
            alias_patch[ch_s] = cleaned if cleaned else None
        oauth_patch['model-alias'] = alias_patch

    if 'excluded_models' in data and data['excluded_models'] is not None:
        raw_excl = data['excluded_models']
        if not isinstance(raw_excl, dict):
            raise Rejected('excluded_models 必须为按渠道分组的对象')
        excl_patch = {k: None for k in (cur_oauth.get('excluded-models') or {})}
        for prov, items in raw_excl.items():
            p_s = str(prov).strip()
            if not p_s or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', p_s) or not isinstance(items, list):
                raise Rejected(f'排除模型分组 {p_s} 格式无效')
            cleaned = [str(x).strip() for x in items if isinstance(x, str) and str(x).strip()]
            if any(len(x) > 160 for x in cleaned):
                raise Rejected('排除模型模式过长')
            excl_patch[p_s] = cleaned if cleaned else None
        oauth_patch['excluded-models'] = excl_patch

    if not oauth_patch:
        raise Rejected('未提供模型治理修改项')
    management('/config', {'oauth': oauth_patch}, method='PATCH', etag=etag)
    return {'status': 'ok'}


def add_client_key(data):
    import insights
    raw_key = str(data.get('key') or '').strip()
    if not raw_key:
        raw_key = 'hg-' + secrets.token_urlsafe(24)
    if not 8 <= len(raw_key) <= 512 or any(c.isspace() for c in raw_key):
        raise Rejected('客户端 Key 长度需在 8~512 字符之间且不含空白字符')
    alias = str(data.get('alias') or '').strip()
    if len(alias) > 32:
        raise Rejected('客户端应用名称最多 32 字')

    full_cfg, etag = management('/config', with_etag=True)
    if not etag or not isinstance(full_cfg, dict):
        raise Rejected('服务未提供安全的配置版本 ETag', 502)
    cur_keys = list(((full_cfg.get('access') or {}).get('api-keys')) or [])
    if raw_key in cur_keys:
        raise Rejected('该客户端密钥已存在', 409)

    kid = client_key_id(raw_key)
    management('/config/access/api-keys', cur_keys + [raw_key], method='PUT', etag=etag)
    if alias:
        with preferences_db() as db:
            db.execute('INSERT OR REPLACE INTO aliases (id, name) VALUES (?, ?)', (kid, alias))
        insights.invalidate_cache()
    return {
        'status': 'ok',
        'id': kid,
        'key': raw_key,
        'masked_key': sanitize.mask_secret(raw_key),
        'alias': alias,
    }


def delete_client_key(data):
    import insights
    target_id = str(data.get('id') or '').strip()
    if not target_id:
        raise Rejected('请指定要吊销的客户端密钥')
    full_cfg, etag = management('/config', with_etag=True)
    if not etag or not isinstance(full_cfg, dict):
        raise Rejected('服务未提供安全的配置版本 ETag', 502)
    cur_keys = [k for k in (((full_cfg.get('access') or {}).get('api-keys')) or []) if isinstance(k, str) and k.strip()]
    remaining = [k for k in cur_keys if client_key_id(k) != target_id]
    if len(remaining) == len(cur_keys):
        raise Rejected('未找到该客户端密钥', 404)
    if len(remaining) < 1:
        raise Rejected('不能吊销最后一把客户端密钥，以免所有客户端断联', 409)
    management('/config/access/api-keys', remaining, method='PUT', etag=etag)
    with preferences_db() as db:
        db.execute('DELETE FROM aliases WHERE id = ?', (target_id,))
    insights.invalidate_cache()
    return {'status': 'ok'}


def get_config_yaml():
    raw_bytes, etag = management_raw('/config.yaml', accept='application/yaml')
    return {'yaml': raw_bytes.decode('utf-8', errors='replace'), 'etag': etag or ''}


def save_config_yaml(data):
    yaml_text = data.get('yaml')
    etag = str(data.get('etag') or '').strip()
    if not isinstance(yaml_text, str) or not yaml_text.strip() or len(yaml_text) > 512000:
        raise Rejected('YAML 内容不能为空且不超过 512 KB')
    if not etag:
        raise Rejected('缺少配置版本 ETag，请先重新加载最新配置', 400)
    _, new_etag = management_raw(
        '/config.yaml',
        data_bytes=yaml_text.encode('utf-8'),
        method='PUT',
        content_type='application/yaml; charset=utf-8',
        etag=etag,
    )
    return {'status': 'ok', 'etag': new_etag or ''}


def get_config_payload():
    full_cfg, etag = management('/config', with_etag=True)
    req_sec = (full_cfg.get('requests') or {}) if isinstance(full_cfg, dict) else {}
    raw_payload = req_sec.get('payload') if isinstance(req_sec.get('payload'), dict) else {}
    normalized = {
        'default': list(raw_payload.get('default') or []),
        'default-raw': list(raw_payload.get('default-raw') or []),
        'override': list(raw_payload.get('override') or []),
        'override-raw': list(raw_payload.get('override-raw') or []),
        'filter': list(raw_payload.get('filter') or []),
    }
    return {'payload': normalized, 'etag': etag or ''}


def save_config_payload(data):
    payload_obj = data.get('payload')
    if not isinstance(payload_obj, dict):
        raise Rejected('payload 规则必须为对象')
    allowed_keys = {'default', 'default-raw', 'override', 'override-raw', 'filter'}
    if set(payload_obj) - allowed_keys:
        raise Rejected('payload 包含不支持的规则分组字段')
    cleaned = {}
    for k in allowed_keys:
        if k in payload_obj and payload_obj[k] is not None:
            if not isinstance(payload_obj[k], list):
                raise Rejected(f'payload.{k} 必须为数组')
            cleaned[k] = payload_obj[k]
    etag = str(data.get('etag') or '').strip()
    if not etag:
        _, etag = management('/config', with_etag=True)
    _, new_etag = management('/config/requests/payload', cleaned, method='PUT', etag=etag, with_etag=True)
    return {'status': 'ok', 'etag': new_etag or ''}


def get_logs(params):
    kind = params.get('kind', ['main'])[0]
    if kind == 'main':
        limit = max(1, min(1000, int(params.get('limit', ['200'])[0])))
        after = params.get('after', [''])[0].strip()
        q = f'/observability/logs?limit={limit}'
        if after and after.lstrip('-').isdigit():
            q += f'&after={int(after)}'
        code, resp = management(q, allow_error_json=True)
        if code == 400 and isinstance(resp, dict) and 'disabled' in str(resp.get('error', '')).lower():
            return {
                'lines': [],
                'count': 0,
                'latest_timestamp': 0,
                'disabled': True,
                'message': '网关当前未开启常规文件日志（logging-to-file: false），可切换查看错误请求日志',
            }
        if code != 200 or not isinstance(resp, dict):
            raise Rejected('网关日志暂不可读取', 502)
        raw_lines = resp.get('lines') or []
        clean_lines = [sanitize.sanitize_text(ln, max_len=4000) for ln in raw_lines if isinstance(ln, str)]
        return {
            'lines': clean_lines,
            'count': int(resp.get('line-count') or len(clean_lines)),
            'latest_timestamp': resp.get('latest-timestamp') or 0,
            'disabled': False,
        }
    if kind == 'errors':
        code, resp = management('/observability/logs/errors', allow_error_json=True)
        if code in (400, 404):
            return {'files': []}
        if code != 200 or not isinstance(resp, dict):
            raise Rejected('错误日志列表暂不可读取', 502)
        files = []
        for f in (resp.get('files') or []):
            if not isinstance(f, dict) or not f.get('name'):
                continue
            files.append({
                'name': str(f['name']),
                'size': int(f.get('size') or 0),
                'modified': timestamp(f.get('modified')) or f.get('modified') or 0,
            })
        files.sort(key=lambda x: x.get('modified') or 0, reverse=True)
        return {'files': files}
    if kind == 'error_detail':
        name = params.get('name', [''])[0].strip()
        if not name or '/' in name or '\\' in name or '..' in name or len(name) > 200:
            raise Rejected('无效的错误日志文件名', 400)
        raw_bytes, _ = management_raw('/observability/logs/errors/' + urllib.parse.quote(name, safe=''))
        return sanitize.parse_error_log(name, raw_bytes)
    raise Rejected('无效的日志查询类型', 400)

ALLOWED_PLUGIN_PANELS = {'cpa-workbuddy'}
_PLUGIN_SUBPATH_RE = re.compile(r'^[A-Za-z0-9._/-]*$')


def _validate_plugin_panel_target(plugin_id, subpath=''):
    pid = str(plugin_id or '').strip()
    if pid not in ALLOWED_PLUGIN_PANELS:
        raise Rejected('不支持的插件面板', 404)
    clean_sub = str(subpath or '').lstrip('/')
    if not _PLUGIN_SUBPATH_RE.match(clean_sub) or '..' in clean_sub.split('/'):
        raise Rejected('非法的插件接口路径', 400)
    return pid, clean_sub


def proxy_plugin_panel_html(plugin_id):
    pid, _ = _validate_plugin_panel_target(plugin_id)
    req = urllib.request.Request(BASE_URL + f'/v0/resource/plugins/{pid}/panel', method='GET')
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
    except urllib.error.HTTPError as e:
        raise Rejected(f'插件面板不可用 (HTTP {e.code})', 502) from e
    except Exception as e:
        raise Rejected('无法连接插件面板服务', 502) from e
    upstream_base = f'"/v0/management/plugins/{pid}"'
    proxied_base = f'"/api/plugin-panel/{pid}/api"'
    rewritten = raw.replace(upstream_base, proxied_base)
    return rewritten.encode('utf-8')


def proxy_plugin_api(plugin_id, subpath, method='GET', body=None, content_type=None, query=''):
    pid, clean_sub = _validate_plugin_panel_target(plugin_id, subpath)
    url = BASE_URL + f'/v0/management/plugins/{pid}' + (f'/{clean_sub}' if clean_sub else '')
    if query:
        url += '?' + query
    raw_key = KEY_FILE.read_text(encoding='utf-8').strip()
    headers = {
        'Authorization': f'Bearer {raw_key}',
        'X-Management-Key': raw_key,
        'Accept': 'application/json',
    }
    if content_type:
        headers['Content-Type'] = content_type
    elif body is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            return resp.status, resp.read(), resp.headers.get('Content-Type', 'application/json; charset=utf-8')
    except urllib.error.HTTPError as e:
        err_body = b''
        try:
            err_body = e.read()
        except Exception:
            pass
        ct = e.headers.get('Content-Type', 'application/json; charset=utf-8') if e.headers else 'application/json; charset=utf-8'
        return int(e.code), err_body or json.dumps({'error': f'HTTP {e.code}'}).encode(), ct
    except Exception as e:
        raise Rejected('插件接口请求失败', 502) from e

