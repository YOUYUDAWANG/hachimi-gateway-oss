"""Loopback BFF behind a TLS reverse proxy; independent of the inference path."""
from contextlib import contextmanager
import base64
import gzip
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse

import backend
import backup
import change_history
import codex_guard
import codex_quality
import quota_capacity
import routing_preview
from domain import decorate
import external_quotas
import insights
import passkeys
import plugins_manager
import prices
import quota_entities
import quota_status
import slim_db
import slots
import subprocess
import host_telemetry
import local_usage
import storage
import unified_usage

ROOT = Path(__file__).resolve().parent
PORT = int(os.getenv('HG_UI_PORT', '28401'))
ORIGIN = os.getenv('HGE_ORIGIN', f'http://127.0.0.1:{PORT}').rstrip('/')
SECURE = ORIGIN.startswith('https://')
COOKIE = '__Host-hge' if SECURE else 'hge-local'
# Sessions live in SQLite (token hashes only) so a service restart does not log anyone out.
SESSION_DB = backend.DATA / 'sessions.sqlite'
SESSION_IDLE = 7 * 86400
SESSION_MAX = 30 * 86400
SESSION_LIMIT = 100
OAUTH = {}
ATTEMPTS = {}
ATTEMPTS_PER_IP = 10
ATTEMPTS_TOTAL = 100
COOLDOWNS = {}
QUOTA_INTERVAL = int(os.getenv('HGE_QUOTA_INTERVAL', '600'))
BACKUP_CHECK_INTERVAL = int(os.getenv('HGE_BACKUP_CHECK_INTERVAL', '3600'))
QUOTA_AUTO = {
    'interval_seconds': QUOTA_INTERVAL, 'running': False, 'last_started_at': None,
    'last_finished_at': None, 'next_at': None, 'ok': 0, 'failed': 0, 'skipped': 0,
}
LOCK = threading.RLock()
SNAPSHOT_BUILD = threading.Lock()
QUOTA_BUILD = threading.Lock()
QUOTA_CAP_BUILD = threading.Lock()
QUOTA_BUILD_WAIT_SECONDS = 8
DASHBOARD_WAKE = threading.Event()
STATE_VERSION = 0
MUTATION = threading.Lock()
REFRESH = threading.Lock()
CACHE = None
CACHE_AT = 0
QUOTA_CACHE = None
QUOTA_CACHE_AT = 0
CODEX_QUALITY_CACHE = None
CODEX_QUALITY_CACHE_AT = 0
QUOTA_CAP_CACHE = None
QUOTA_CAP_CACHE_AT = 0

CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


@contextmanager
def database(*args, **kwargs):
    connection = sqlite3.connect(*args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def admin_credential():
    return json.loads(backend.ADMIN_CREDENTIAL.read_text())


def verify_password(password):
    c = admin_credential()
    decode = lambda x: base64.b64decode(x + '=' * (-len(x) % 4), validate=True)
    salt = decode(c['salt'])
    expected = decode(c['keyHash'])
    password = password.strip().encode()
    count = c.get('iterations', 1)
    actual = hmac.new(salt, password, hashlib.sha256).digest() if count <= 1 else hashlib.pbkdf2_hmac('sha256', password, salt, count, 32)
    return hmac.compare_digest(actual, expected)


def invalidate():
    global CACHE_AT, QUOTA_CACHE_AT, CODEX_QUALITY_CACHE_AT, QUOTA_CAP_CACHE_AT
    global STATE_VERSION
    with LOCK:
        STATE_VERSION += 1
        DASHBOARD_WAKE.set()
        CACHE_AT = 0
        QUOTA_CACHE_AT = 0
        CODEX_QUALITY_CACHE_AT = 0
        QUOTA_CAP_CACHE_AT = 0


def _quota_capacity_snapshot(accounts, quotas=None, now_ms=None, max_age=30, version=None):
    global QUOTA_CAP_CACHE, QUOTA_CAP_CACHE_AT
    with LOCK:
        input_version = STATE_VERSION if version is None else version
        value = QUOTA_CAP_CACHE if QUOTA_CAP_CACHE_AT and time.monotonic() - QUOTA_CAP_CACHE_AT <= max_age else None
    if value is not None:
        return json.loads(json.dumps(value))
    if not QUOTA_CAP_BUILD.acquire(timeout=QUOTA_BUILD_WAIT_SECONDS):
        raise TimeoutError('quota capacity refresh is busy')
    try:
        # Cold concurrent readers share a build; the session lock is never held over I/O.
        with LOCK:
            value = QUOTA_CAP_CACHE if QUOTA_CAP_CACHE_AT and time.monotonic() - QUOTA_CAP_CACHE_AT <= max_age else None
        if value is None:
            value = quota_capacity.build_quota_capacity(accounts, quotas=quotas, now_ms=now_ms)
            with LOCK:
                if input_version == STATE_VERSION:
                    QUOTA_CAP_CACHE = value
                    QUOTA_CAP_CACHE_AT = time.monotonic()
    finally:
        QUOTA_CAP_BUILD.release()
    return json.loads(json.dumps(value))


def _codex_quality_snapshot(accounts, now_ms=None):
    global CODEX_QUALITY_CACHE, CODEX_QUALITY_CACHE_AT
    with LOCK:
        version = STATE_VERSION
        if CODEX_QUALITY_CACHE is not None and time.monotonic() - CODEX_QUALITY_CACHE_AT <= 15:
            return json.loads(json.dumps(CODEX_QUALITY_CACHE))
    report = codex_quality.build_codex_quality(accounts, now_ms=now_ms)
    for aid, guard in codex_guard.describe(accounts).items():
        if aid in report['accounts']:
            report['accounts'][aid]['guard'] = guard
    with LOCK:
        if version != STATE_VERSION:
            return report
        CODEX_QUALITY_CACHE = report
        CODEX_QUALITY_CACHE_AT = time.monotonic()
        return json.loads(json.dumps(CODEX_QUALITY_CACHE))


def _raw_snapshot(max_age=30):
    global CACHE, CACHE_AT
    with LOCK:
        value = CACHE if CACHE_AT and time.monotonic() - CACHE_AT < max_age else None
    if value is None:
        # A cancelled dashboard request must not leave an unbounded queued reader
        # behind the active build. Timed-out readers retry instead of holding a worker.
        if not SNAPSHOT_BUILD.acquire(timeout=QUOTA_BUILD_WAIT_SECONDS):
            raise TimeoutError('dashboard snapshot is busy')
        try:
            with LOCK:
                version = STATE_VERSION
                value = CACHE if CACHE_AT and time.monotonic() - CACHE_AT < max_age else None
            if value is None:
                value = backend.snapshot()
                with LOCK:
                    if version == STATE_VERSION:
                        CACHE = value
                        CACHE_AT = time.monotonic()
        finally:
            SNAPSHOT_BUILD.release()
    return json.loads(json.dumps(value))


def warm_dashboard():
    while True:
        try:
            with LOCK:
                version = STATE_VERSION
            raw = _raw_snapshot(max_age=21)
            now = int(time.time() * 1000)
            quotas = [decorate(q, now) for q in raw.get('quotas') or []]
            accounts = raw.get('accounts') or []
            _quota_capacity_snapshot(accounts, quotas, now, max_age=20, version=version)
            _codex_quality_snapshot(accounts, now)
        except Exception as exc:
            print('Dashboard warmup failed:', type(exc).__name__, flush=True)
        DASHBOARD_WAKE.wait(22)
        DASHBOARD_WAKE.clear()


def warm_usage():
    while True:
        try:
            unified_usage.unified_summary(refresh=True)
        except Exception as exc:
            print('Usage warmup failed:', type(exc).__name__, flush=True)
        time.sleep(34)


def _quota_snapshot():
    global QUOTA_CACHE, QUOTA_CACHE_AT
    with LOCK:
        value = QUOTA_CACHE if QUOTA_CACHE_AT and time.monotonic() - QUOTA_CACHE_AT <= 30 else None
    if value is None:
        if not QUOTA_BUILD.acquire(timeout=QUOTA_BUILD_WAIT_SECONDS):
            raise TimeoutError('quota refresh is busy')
        try:
            with LOCK:
                version = STATE_VERSION
                value = QUOTA_CACHE if QUOTA_CACHE_AT and time.monotonic() - QUOTA_CACHE_AT <= 30 else None
            if value is None:
                value = backend.quota_snapshot()
                with LOCK:
                    if version == STATE_VERSION:
                        QUOTA_CACHE = value
                        QUOTA_CACHE_AT = time.monotonic()
        finally:
            QUOTA_BUILD.release()
    return json.loads(json.dumps(value))


def snapshot(csrf):
    with LOCK:
        version = STATE_VERSION
    value = _raw_snapshot()
    now_ms = int(time.time() * 1000)
    value['quotas'] = [decorate(q, now_ms) for q in value['quotas']]
    value['quota_report'] = quota_status.build_report(
        value,
        now_ms=now_ms,
        include_disabled=True,
        mask_pii=False,
        include_antigravity_other=False,
    )
    try:
        value['external_quotas'] = external_quotas.build_external_quota_view(
            value['quota_report'],
            now_ms=now_ms,
            mask_pii=False,
        )
    except Exception:
        value['external_quotas'] = {'schema_version': external_quotas.SCHEMA_VERSION, 'sources': {}, 'providers': [], 'cross_source_checks': [], 'dispatch_pool': {'state': 'error', 'providers': []}}
    try:
        value['unified_quotas'] = external_quotas.build_unified_quota_view(
            value['quota_report'],
            now_ms=now_ms,
            mask_pii=False,
        )
    except Exception:
        value['unified_quotas'] = {'schema_version': quota_entities.SCHEMA_VERSION, 'sources': {}, 'cards': [], 'entities': [], 'cross_source_checks': [], 'dispatch_pool': {'state': 'error', 'providers': []}}
    try:
        value['quota_capacity'] = _quota_capacity_snapshot(value.get('accounts') or [], value.get('quotas') or [], now_ms=now_ms, version=version)
    except Exception:
        value['quota_capacity'] = {'generated_at_ms': now_ms, 'lookback_days': 14, 'accounts': {}, 'pool_summary': {}}
    try:
        value['codex_quality'] = _codex_quality_snapshot(value.get('accounts') or [], now_ms=now_ms)
    except Exception:
        value['codex_quality'] = {'generated_at_ms': now_ms, 'window_hours': 24, 'turn_state_baseline': None, 'accounts': {}}
    value.update(
        csrf=csrf,
        writes_enabled=True,
        settings={
            'endpoint': backend.BASE_URL.rstrip('/') + '/v1',
            'old_endpoint': 'https://cpa.example.org/v1',
            'refresh_seconds': 60,
            'timezone': quota_status.local_timezone(),
            'quota_auto': dict(QUOTA_AUTO),
        },
    )
    return value


def quota_report_view(params, mask_pii=True):
    provider_filter = (params.get('provider') or [''])[0].strip()
    inc_raw = (params.get('include_disabled') or ['0'])[0].strip().lower()
    include_disabled = inc_raw in ('1', 'true', 'yes')
    masked_raw = (params.get('masked') or [''])[0].strip().lower()
    effective_mask = True if mask_pii else (masked_raw in ('1', 'true', 'yes'))
    raw = _quota_snapshot()
    now_ms = int(time.time() * 1000)
    report = quota_status.build_report(
        raw,
        now_ms=now_ms,
        provider_filter=provider_filter,
        include_disabled=include_disabled,
        mask_pii=effective_mask,
        include_antigravity_other=True,
    )
    try:
        ext = external_quotas.build_external_quota_view(report, now_ms=now_ms, mask_pii=effective_mask)
        if provider_filter:
            pf = external_quotas.normalize_provider(provider_filter)[0]
            ext = dict(ext)
            ext['providers'] = [p for p in ext.get('providers') or [] if p.get('provider') == pf]
            ext['cross_source_checks'] = [c for c in ext.get('cross_source_checks') or [] if c.get('provider') == pf]
        report['external_telemetry'] = ext
        uni = external_quotas.build_unified_quota_view(report, now_ms=now_ms, mask_pii=effective_mask)
        if provider_filter:
            pf = external_quotas.normalize_provider(provider_filter)[0]
            uni = dict(uni)
            uni['entities'] = [e for e in uni.get('entities') or [] if e.get('provider') == pf]
            uni['cards'] = [c for c in uni.get('cards') or [] if c.get('provider') == pf or any(eid.startswith(pf + ':') for eid in (c.get('entity_ids') or []))]
        report['unified_quotas'] = uni
    except Exception:
        pass
    return report


def token_id(token):
    return hashlib.sha256(token.encode()).hexdigest()


@contextmanager
def session_store():
    with database(SESSION_DB, timeout=2) as db:
        db.execute('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, csrf TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL)')
        yield db


def session_load(token, touch=True):
    if not token:
        return None
    now = time.time()
    sid = token_id(token)
    with session_store() as db:
        row = db.execute('SELECT csrf,created,seen FROM sessions WHERE id=?', (sid,)).fetchone()
        if not row:
            return None
        csrf, created, seen = row
        if created + SESSION_MAX < now or seen + SESSION_IDLE < now:
            db.execute('DELETE FROM sessions WHERE id=?', (sid,))
            return None
        # Sliding idle window; write at most once a minute per session.
        if touch and now - seen > 60:
            db.execute('UPDATE sessions SET seen=? WHERE id=?', (now, sid))
        return {'csrf': csrf, 'created': created, 'seen': seen}


def session_create():
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    now = time.time()
    with session_store() as db:
        db.execute('DELETE FROM sessions WHERE created<? OR seen<?', (now - SESSION_MAX, now - SESSION_IDLE))
        db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (token_id(token), csrf, now, now))
        db.execute('DELETE FROM sessions WHERE id NOT IN (SELECT id FROM sessions ORDER BY seen DESC LIMIT ?)', (SESSION_LIMIT,))
    return token


def session_delete(token):
    if token:
        with session_store() as db:
            db.execute('DELETE FROM sessions WHERE id=?', (token_id(token),))


def prune():
    now = time.monotonic()
    for key, s in list(OAUTH.items()):
        if s['expires'] < now or session_load(s['owner'], touch=False) is None:
            OAUTH.pop(key, None)
    for ip, times in list(ATTEMPTS.items()):
        times[:] = [at for at in times if now - at < 60]
        if not times:
            ATTEMPTS.pop(ip, None)


def auto_quota_once():
    """Serial quota-endpoint queries for enabled accounts; never an inference request."""
    QUOTA_AUTO.update(running=True, last_started_at=int(time.time() * 1000))
    ok = failed = skipped = 0
    try:
        accounts = [a for a in backend.credentials() if not a.get('disabled') and a.get('provider') in backend.QUOTA_PROVIDERS]
        accounts.extend(backend.refreshable_api_channels())
    except Exception:
        accounts = []
        failed = 1
    for a in accounts:
        aid = str(a['id']) if a.get('kind') == 'api_key' and a.get('id') else backend.opaque(a['name'])
        if not REFRESH.acquire(timeout=120):
            skipped += 1
            continue
        try:
            if time.monotonic() - COOLDOWNS.get(aid, -1e9) < 60:
                skipped += 1
                continue
            COOLDOWNS[aid] = time.monotonic()
            backend.refresh(a)
            ok += 1
        except Exception:
            failed += 1
        finally:
            REFRESH.release()
        time.sleep(2)
    invalidate()
    now = int(time.time() * 1000)
    QUOTA_AUTO.update(running=False, last_finished_at=now, next_at=now + QUOTA_INTERVAL * 1000, ok=ok, failed=failed, skipped=skipped)


def auto_quota_loop():
    time.sleep(20)
    while True:
        try:
            auto_quota_once()
        except Exception:
            QUOTA_AUTO.update(running=False)
        time.sleep(QUOTA_INTERVAL)


def auto_backup_once():
    if not MUTATION.acquire(timeout=10):
        return False
    try:
        return backup.auto_start_if_due(interval_seconds=86400)
    finally:
        MUTATION.release()


def auto_backup_loop():
    time.sleep(60)
    while True:
        try:
            auto_backup_once()
        except Exception:
            pass
        time.sleep(max(300, BACKUP_CHECK_INTERVAL))


def auto_prices_once():
    if not MUTATION.acquire(timeout=10):
        return None
    try:
        res = prices.auto_sync_if_due(interval_seconds=43200)
        if res is not None:
            invalidate()
        return res
    finally:
        MUTATION.release()


def auto_prices_loop():
    time.sleep(30)
    while True:
        try:
            auto_prices_once()
        except Exception:
            pass
        time.sleep(3600)


def auto_plugins_once():
    try:
        return plugins_manager.auto_check_if_due(interval_seconds=43200)
    except Exception:
        return None


def auto_plugins_loop():
    time.sleep(45)
    while True:
        try:
            auto_plugins_once()
        except Exception:
            pass
        time.sleep(3600)


def auto_codex_guard_once():
    raw = _raw_snapshot(max_age=0)
    quality = codex_quality.build_codex_quality(raw.get('accounts') or [])['accounts']

    def write(aid, new, expected):
        with MUTATION:
            try:
                change_history.apply(change_history.ACCOUNT, {
                    'id': aid, 'excluded_models': new, 'expected': {'excluded_models': expected},
                })
            finally:
                invalidate()

    try:
        return codex_guard.tick(
            raw, quality, lambda aid: codex_quality.probe_codex_account(aid, mode='fingerprint')['probe'], write)
    finally:
        invalidate()


def auto_codex_guard_loop():
    time.sleep(90)
    while True:
        try:
            auto_codex_guard_once()
        except Exception as exc:
            print(f'codex guard: {type(exc).__name__}', file=sys.stderr, flush=True)
        time.sleep(300)


class Handler(BaseHTTPRequestHandler):
    server_version = 'HGE'
    sys_version = ''

    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def log_message(self, *args):
        pass

    def send(self, status, data, content_type='application/json; charset=utf-8', headers=None, compress=False):
        body = json.dumps(data, ensure_ascii=False).encode() if isinstance(data, (dict, list)) else data
        extra_headers = dict(headers or {})
        if compress and 'gzip' in (self.headers.get('Accept-Encoding', '').lower()):
            body = gzip.compress(body, compresslevel=5)
            extra_headers['Content-Encoding'] = 'gzip'
        if compress:
            extra_headers['Vary'] = 'Accept-Encoding'
        try:
            self.send_response(status)
            for k, v in {
                'Content-Type': content_type,
                'Content-Length': str(len(body)),
                'Cache-Control': 'no-store',
                'X-Content-Type-Options': 'nosniff',
                'Referrer-Policy': 'no-referrer',
                'X-Frame-Options': 'DENY',
                'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
                'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                **({'Strict-Transport-Security': 'max-age=31536000'} if SECURE else {}),
                **extra_headers,
            }.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except CLIENT_DISCONNECT_ERRORS:
            # Silently ignore peer disconnect without attempting a secondary error write.
            return

    def allowed_host(self):
        return self.headers.get('Host') == urllib.parse.urlsplit(ORIGIN).netloc

    def session(self):
        try:
            cookie = SimpleCookie()
            cookie.load(self.headers.get('Cookie', ''))
            key = cookie[COOKIE].value
        except (KeyError, ValueError):
            return None, None
        with LOCK:
            prune()
            return key, session_load(key)

    def client_ip(self):
        # Bound to loopback behind cloudflared, which sets CF-Connecting-IP for every request.
        return (self.headers.get('CF-Connecting-IP') or self.client_address[0]).strip()[:64]

    def cookie(self, token, age=SESSION_MAX):
        return f'{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}' + ('; Secure' if SECURE else '')

    def _parse_plugin_panel_path(self, path):
        prefix = '/api/plugin-panel/'
        if not path.startswith(prefix):
            return None, None, False
        rest = path[len(prefix):]
        parts = rest.split('/', 2)
        plugin_id = parts[0] if parts else ''
        if len(parts) == 1 or (len(parts) == 2 and parts[1] == ''):
            return plugin_id, '', False
        if len(parts) >= 2 and parts[1] == 'api':
            subpath = parts[2] if len(parts) == 3 else ''
            return plugin_id, subpath, True
        return plugin_id, None, True

    def _handle_plugin_api_mutation(self, method):
        try:
            if not self.allowed_host():
                return self.send(403, {'error': '请求来源验证失败'})
            parsed = urllib.parse.urlsplit(self.path)
            plugin_id, subpath, is_api = self._parse_plugin_panel_path(parsed.path)
            if not plugin_id or not is_api or subpath is None:
                return self.send(404, {'error': '不支持的操作'})
            if self.headers.get('Origin') != ORIGIN:
                return self.send(403, {'error': '请求来源验证失败'})
            _, session = self.session()
            if not session:
                return self.send(401, {'error': '登录已过期'})
            if self.headers.get('Transfer-Encoding'):
                return self.send(415, {'error': '不支持的传输编码'})
            length = int(self.headers.get('Content-Length', '0') or '0')
            if length < 0 or length > 2 * 1024 * 1024:
                return self.send(413, {'error': '请求过大'})
            raw_body = self.rfile.read(length) if length > 0 else b''
            ct = self.headers.get('Content-Type') or None
            status, body, resp_ct = backend.proxy_plugin_api(
                plugin_id, subpath, method=method, body=raw_body, content_type=ct, query=parsed.query
            )
            return self.send(status, body, content_type=resp_ct)
        except CLIENT_DISCONNECT_ERRORS:
            return
        except backend.Rejected as e:
            return self.send(e.status, {'error': str(e)})
        except (ValueError, TypeError):
            return self.send(400, {'error': '请求格式无效'})
        except Exception:
            return self.send(502, {'error': '插件接口请求失败'})

    def do_PUT(self):
        return self._handle_plugin_api_mutation('PUT')

    def do_PATCH(self):
        return self._handle_plugin_api_mutation('PATCH')

    def do_DELETE(self):
        return self._handle_plugin_api_mutation('DELETE')

    def do_GET(self):
        try:
            if not self.allowed_host():
                return self.send(403, {'error': '请求地址不允许'})
            path = urllib.parse.urlsplit(self.path).path
            if path == '/api/ingest/ping':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                return self.send(200, {'status': 'ok', 'time': int(time.time() * 1000)})
            if path == '/api/ingest/live-flow':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                if not os.environ.get('HGE_DISABLE_LOCAL_TELEMETRY'):
                    host_telemetry.trigger_local_mini_refresh()
                return self.send(200, unified_usage.live_flow())
            if path == '/api/ingest/host-detail':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                node_id = str(params.get('node', ['studio'])[0] or 'studio')
                if node_id.lower() in ('mini', 'mac-mini', 'macmini') and not os.environ.get('HGE_DISABLE_LOCAL_TELEMETRY'):
                    host_telemetry.trigger_local_mini_refresh()
                return self.send(200, host_telemetry.get_host_detail(node_id))
            if path == '/api/ingest/quotas':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                return self.send(200, quota_report_view(params, mask_pii=True))
            if path == '/api/ingest/kettu-export':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                since_ms = int(params.get('since_ms', ['0'])[0] or 0)
                ext_ts = int(params.get('ext_ts', [str(since_ms)])[0] or since_ms)
                ext_key = str(params.get('ext_key', [''])[0] or '')
                gw_ts = int(params.get('gw_ts', [str(since_ms)])[0] or since_ms)
                gw_id = int(params.get('gw_id', ['0'])[0] or 0)
                limit = int(params.get('limit', ['10000'])[0] or 10000)
                exclude_device = str(params.get('exclude_device', ['mac-studio'])[0] or '')
                paired_systems = str(params.get('paired_systems', [''])[0] or '')
                return self.send(
                    200,
                    unified_usage.export_for_kettu(
                        ext_ts=ext_ts,
                        ext_key=ext_key,
                        gw_ts=gw_ts,
                        gw_id=gw_id,
                        limit=limit,
                        exclude_device=exclude_device,
                        paired_systems=paired_systems,
                    ),
                    compress=True,
                )
            if path == '/api/ingest/prices':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                return self.send(200, unified_usage.export_prices_for_kettu(), compress=True)
            if path == '/api/ingest/kettu-reconcile':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                exclude_device = str(params.get('exclude_device', ['mac-studio'])[0] or '')
                paired_systems = str(params.get('paired_systems', [''])[0] or '')
                return self.send(
                    200,
                    unified_usage.kettu_reconcile_manifest(
                        exclude_device=exclude_device,
                        paired_systems=paired_systems,
                    ),
                    compress=True,
                )
            if path == '/api/passkeys/status':
                return self.send(200, passkeys.status())
            _, session = self.session()
            public = {
                '/login': 'login.html',
                '/login.js': 'login.js',
                '/style.css': 'style.css',
                '/api/vendor/echarts.min.js': 'vendor/echarts.min.js',
            }
            private = {'/': 'index.html', '/app.js': 'app.js', '/api/assets/pool.js': 'pool.js',
                       '/api/assets/pool.css': 'pool.css', '/api/vendor/charts.js': 'vendor/charts.js'}
            if path in public or (session and path in private):
                name = (public | private)[path]
                mime = {'html': 'text/html', 'js': 'text/javascript', 'css': 'text/css'}[name.rsplit('.', 1)[1]]
                extra_headers = {'Cache-Control': 'public, max-age=86400'} if path == '/api/vendor/echarts.min.js' else None
                return self.send(200, (ROOT / name).read_bytes(), mime + '; charset=utf-8', headers=extra_headers, compress=True)
            if not session:
                pid, _, is_api = self._parse_plugin_panel_path(path)
                if path == '/' or (pid and not is_api):
                    return self.send(303, b'', headers={'Location': '/login'})
                return self.send(401, {'error': '请先登录'})
            if path == '/api/state':
                return self.send(200, snapshot(session['csrf']), compress=True)
            if path == '/api/changes':
                return self.send(200, change_history.history())
            if path == '/api/quotas':
                params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                return self.send(200, quota_report_view(params, mask_pii=False))
            if path == '/api/external-quotas':
                now_ms = int(time.time() * 1000)
                qr = quota_status.build_report(_quota_snapshot(), now_ms=now_ms, include_disabled=True, mask_pii=False, include_antigravity_other=False)
                return self.send(200, external_quotas.build_external_quota_view(qr, now_ms=now_ms, mask_pii=False))
            if path == '/api/unified-quotas':
                now_ms = int(time.time() * 1000)
                qr = quota_status.build_report(_quota_snapshot(), now_ms=now_ms, include_disabled=True, mask_pii=False, include_antigravity_other=False)
                return self.send(200, external_quotas.build_unified_quota_view(qr, now_ms=now_ms, mask_pii=False))
            if path == '/api/slots':
                return self.send(200, slots.list_slots_status())
            if path == '/api/quota-capacity':
                with LOCK:
                    version = STATE_VERSION
                raw = _raw_snapshot()
                now_ms = int(time.time() * 1000)
                qs = [decorate(q, now_ms) for q in raw.get('quotas') or []]
                return self.send(200, _quota_capacity_snapshot(raw.get('accounts') or [], qs, now_ms=now_ms, version=version))
            if path == '/api/codex-quality':
                raw = _raw_snapshot()
                return self.send(200, _codex_quality_snapshot(raw.get('accounts') or []))
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if path == '/api/insights':
                return self.send(200, insights.view(params))
            if path == '/api/unified-usage':
                window = params.get('window', ['7d'])[0]
                scope = params.get('scope', ['all'])[0]
                prov = params.get('provider', [''])[0]
                mdl = params.get('model', [''])[0]
                ag = params.get('agent', [''])[0]
                proj = params.get('project', [''])[0]
                return self.send(200, unified_usage.unified_summary(window=window, scope=scope, provider=prov, model=mdl, agent=ag, project=proj), compress=True)
            if path == '/api/unified-stream':
                page = int(params.get('page', ['0'])[0])
                size = int(params.get('size', ['50'])[0])
                fmode = params.get('filter', ['all'])[0]
                prov = params.get('provider', [''])[0]
                dev = params.get('device', [''])[0]
                q = params.get('q', [''])[0]
                before = params.get('before', [''])[0]
                return self.send(200, unified_usage.unified_stream(page=page, page_size=size, filter_mode=fmode, provider=prov, device=dev, q=q, before=before))
            if path == '/api/core-update/status':
                return self.send(200, unified_usage.core_update_status())
            if path == '/api/plugins/status':
                return self.send(200, plugins_manager.status())
            if path == '/api/account-history':
                return self.send(200, insights.account_history(params.get('id', [''])[0]))
            if path == '/api/passkeys':
                return self.send(200, passkeys.summary())
            if path.startswith('/api/plugin-panel/'):
                parsed = urllib.parse.urlsplit(self.path)
                pid, subpath, is_api = self._parse_plugin_panel_path(path)
                if not pid or (is_api and subpath is None):
                    return self.send(404, {'error': '页面不存在'})
                if not is_api:
                    html_bytes = backend.proxy_plugin_panel_html(pid)
                    panel_csp = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
                    return self.send(
                        200,
                        html_bytes,
                        content_type='text/html; charset=utf-8',
                        headers={'Content-Security-Policy': panel_csp, 'X-Frame-Options': 'SAMEORIGIN'},
                    )
                status, body, resp_ct = backend.proxy_plugin_api(pid, subpath, method='GET', query=parsed.query)
                return self.send(status, body, content_type=resp_ct)
            if path == '/api/health':
                return self.send(200, {
                    **insights.health(),
                    'backup': backup.status(),
                    'core_update': unified_usage.core_update_status(),
                    'price_sync': prices.sync_status(),
                    'plugins': plugins_manager.status(),
                    'passkeys': passkeys.summary(),
                })
            if path == '/api/logs':
                return self.send(200, backend.get_logs(params))
            if path == '/api/prices':
                return self.send(200, prices.list_prices())
            if path == '/api/config/yaml':
                return self.send(200, backend.get_config_yaml())
            if path == '/api/config/payload':
                return self.send(200, backend.get_config_payload())
            return self.send(404, {'error': '页面不存在'})
        except CLIENT_DISCONNECT_ERRORS:
            return
        except backend.Rejected as e:
            return self.send(e.status, {'error': str(e)})
        except (ValueError, TypeError):
            return self.send(400, {'error': '查询参数无效'})
        except Exception:
            return self.send(503, {'error': '数据查询超时或暂不可用，请稍后重试'})

    def do_POST(self):
        try:
            if not self.allowed_host():
                return self.send(403, {'error': '请求来源验证失败'})
            if self.path == '/api/ingest/usage':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json' or self.headers.get('Transfer-Encoding'):
                    return self.send(415, {'error': '仅接受 JSON 请求'})
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4 * 1024 * 1024:
                    return self.send(413, {'error': '上报批次过大或为空'})
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise backend.Rejected('无效请求')
                return self.send(200, unified_usage.ingest_batch(data))
            if self.path == '/api/ingest/kettu-coverage':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json' or self.headers.get('Transfer-Encoding'):
                    return self.send(415, {'error': '仅接受 JSON 请求'})
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 8 * 1024 * 1024:
                    return self.send(413, {'error': '上报批次过大或为空'})
                raw_body = self.rfile.read(length)
                if (self.headers.get('Content-Encoding') or '').strip().lower() == 'gzip':
                    raw_body = gzip.decompress(raw_body)
                data = json.loads(raw_body)
                if not isinstance(data, dict):
                    raise backend.Rejected('无效请求')
                return self.send(200, unified_usage.report_kettu_coverage(data))
            if self.path == '/api/ingest/host-metrics':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json' or self.headers.get('Transfer-Encoding'):
                    return self.send(415, {'error': '仅接受 JSON 请求'})
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 512 * 1024:
                    return self.send(413, {'error': '上报批次过大或为空'})
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise backend.Rejected('无效请求')
                return self.send(200, host_telemetry.ingest_host_metrics(data))
            if self.path == '/api/ingest/external-quotas':
                if not unified_usage.verify_ingest_token(self.headers.get('Authorization', '')):
                    return self.send(401, {'error': '无效的上报令牌'})
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json' or self.headers.get('Transfer-Encoding'):
                    return self.send(415, {'error': '仅接受 JSON 请求'})
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 1024 * 1024:
                    return self.send(413, {'error': '上报批次过大或为空'})
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise backend.Rejected('无效请求')
                try:
                    res = external_quotas.ingest_external_quotas(data)
                except ValueError as e:
                    raise backend.Rejected(str(e), 400) from e
                # External quotas are read from their own store on every response.
                return self.send(200, res)
            if self.path.startswith('/api/plugin-panel/'):
                return self._handle_plugin_api_mutation('POST')
            if self.headers.get('Origin') != ORIGIN:
                return self.send(403, {'error': '请求来源验证失败'})
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json' or self.headers.get('Transfer-Encoding'):
                return self.send(415, {'error': '仅接受 JSON 请求'})
            key, session = self.session()
            login = self.path == '/api/login'
            passkey_login = self.path in ('/api/passkeys/login/options', '/api/passkeys/login/verify')
            if not login and not passkey_login:
                if not session:
                    return self.send(401, {'error': '登录已过期'})
                if not secrets.compare_digest(self.headers.get('X-HG-CSRF', ''), session['csrf']):
                    return self.send(403, {'error': '请求验证失败，请刷新页面'})
            length = int(self.headers.get('Content-Length', '0'))
            max_len = 8192 if login else (32768 if passkey_login else 786432)
            if not 0 < length <= max_len:
                return self.send(413, {'error': '请求过大或为空'})
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise backend.Rejected('无效请求')
            if login:
                ip = self.client_ip()
                with LOCK:
                    prune()
                    mine = ATTEMPTS.setdefault(ip, [])
                    if len(mine) >= ATTEMPTS_PER_IP or sum(map(len, ATTEMPTS.values())) >= ATTEMPTS_TOTAL:
                        return self.send(429, {'error': '尝试过于频繁，请一分钟后重试'}, headers={'Retry-After': '60'})
                    mine.append(time.monotonic())
                password = data.get('password')
                if not isinstance(password, str) or not 1 <= len(password) <= 1024 or not verify_password(password):
                    return self.send(401, {'error': '管理密码不正确'})
                with LOCK:
                    ATTEMPTS.pop(ip, None)
                    session_delete(key)
                    token = session_create()
                return self.send(200, {'status': 'ok'}, headers={'Set-Cookie': self.cookie(token)})
            if passkey_login:
                ip = self.client_ip()
                with LOCK:
                    prune()
                    mine = ATTEMPTS.setdefault(ip, [])
                    if len(mine) >= ATTEMPTS_PER_IP or sum(map(len, ATTEMPTS.values())) >= ATTEMPTS_TOTAL:
                        return self.send(429, {'error': '尝试过于频繁，请一分钟后重试'}, headers={'Retry-After': '60'})
                    if self.path == '/api/passkeys/login/verify':
                        mine.append(time.monotonic())
                if self.path == '/api/passkeys/login/options':
                    return self.send(200, passkeys.login_options(ORIGIN))
                verified = passkeys.login_verify(ORIGIN, data.get('challenge_id', ''), data.get('credential'))
                with LOCK:
                    ATTEMPTS.pop(ip, None)
                    session_delete(key)
                    token = session_create()
                return self.send(
                    200,
                    {'status': 'ok', 'device': verified['name']},
                    headers={'Set-Cookie': self.cookie(token)},
                )
            if self.path == '/api/logout':
                with LOCK:
                    session_delete(key)
                    prune()
                return self.send(200, {'status': 'ok'}, headers={'Set-Cookie': self.cookie('', 0)})
            result = self.action(data, key)
            return self.send(200, result)
        except CLIENT_DISCONNECT_ERRORS:
            return
        except backend.Rejected as e:
            return self.send(e.status, {'error': str(e)})
        except (ValueError, TypeError, KeyError):
            return self.send(400, {'error': '请求格式无效'})
        except Exception:
            return self.send(502, {'error': '操作未确认完成，请先检查账号列表，勿重复提交'})

    def action(self, data, owner):
        path = self.path
        if path == '/api/routing/preview':
            return routing_preview.preview(data)
        if path == '/api/passkeys/register/options':
            return passkeys.register_options(ORIGIN)
        if path == '/api/passkeys/register/verify':
            item = passkeys.register_verify(ORIGIN, data.get('challenge_id', ''), data.get('credential'), data.get('name', ''))
            return {'status': 'ok', 'item': item, 'passkeys': passkeys.summary()}
        if path == '/api/passkeys/delete':
            res = passkeys.delete_passkey(data.get('id'))
            return {**res, 'passkeys': passkeys.summary()}
        if path == '/api/apps/alias':
            res = insights.save_alias(data)
            unified_usage.invalidate_cache()
            invalidate()
            return res
        if path == '/api/quota-entities/alias':
            try:
                res = quota_entities.set_entity_alias(data)
            except ValueError as e:
                raise backend.Rejected(str(e), 400) from e
            invalidate()
            return res
        if path == '/api/quota-entities/merge':
            try:
                res = quota_entities.merge_entities(data)
            except ValueError as e:
                raise backend.Rejected(str(e), 400) from e
            invalidate()
            return res
        if path == '/api/quota-entities/unmerge':
            try:
                res = quota_entities.unmerge_alias(data)
            except ValueError as e:
                raise backend.Rejected(str(e), 400) from e
            invalidate()
            return res
        if path in change_history.PATHS:
            with MUTATION:
                try:
                    return change_history.apply(path, data)
                finally:
                    invalidate()
        if path == '/api/slots/probe':
            return slots.probe_slot(data)
        if path == '/api/core-update/check':
            tracker = Path(os.getenv('HG_CORE_TRACKER', str(Path.home() / 'Services/hachimi-gateway/scripts/auto-track-cpa.py')))
            if not tracker.is_file():
                raise backend.Rejected('未找到内核自动跟踪脚本，请检查部署路径', 404)
            cmd = [os.getenv('HG_PYTHON', '/usr/local/bin/python3'), str(tracker), '--apply']
            if data.get('force'):
                cmd.append('--force')
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return {'status': 'started', 'core_update': unified_usage.core_update_status()}
        if path == '/api/plugins/check':
            return plugins_manager.check_plugins(force=bool(data.get('force', True)))
        if path == '/api/plugins/upgrade':
            with MUTATION:
                res = plugins_manager.upgrade_plugin(data.get('id'))
                invalidate()
                return res
        if path == '/api/backup':
            with MUTATION:
                return backup.start()
        if path == '/api/maintenance/slim':
            with MUTATION:
                return slim_db.start_async()
        if path == '/api/quota/refresh':
            aid = data.get('id')
            if not isinstance(aid, str):
                raise backend.Rejected('请选择账号')
            if not REFRESH.acquire(timeout=30):
                raise backend.Rejected('正在查询额度，请稍后重试', 429)
            try:
                a = backend.find_refresh_target(aid)
                if time.monotonic() - COOLDOWNS.get(aid, -1e9) < 60:
                    raise backend.Rejected('每个账号一分钟内只能查询一次', 429)
                COOLDOWNS[aid] = time.monotonic()
                result = backend.refresh(a)
                invalidate()
                return result
            finally:
                REFRESH.release()
        if path == '/api/quota/reset-grants':
            aid = data.get('id')
            if not isinstance(aid, str) or not aid:
                raise backend.Rejected('请选择账号')
            return backend.query_reset_grants(aid)
        if path == '/api/quota/reset-grants/use':
            with MUTATION:
                result = backend.use_reset_grant(data)
                COOLDOWNS.pop(data.get('id'), None)
                invalidate()
                return result
        if path == '/api/accounts/export':
            return backend.export_account(data.get('id'))
        if path == '/api/accounts/verify':
            result = backend.verify_account(data)
            invalidate()
            return result
        if path == '/api/accounts/codex-probe':
            result = codex_quality.probe_codex_account(
                data.get('id'),
                mode=data.get('mode') or 'light',
                model=data.get('model'),
            )
            invalidate()
            try:
                raw = _raw_snapshot()
                result['codex_quality'] = _codex_quality_snapshot(raw.get('accounts') or [])
            except Exception:
                pass
            return result
        if path in (
            '/api/accounts/status', '/api/accounts/import', '/api/accounts/api-key',
            '/api/accounts/note', '/api/accounts/delete',
            '/api/accounts/cooldown-reset',
        ):
            with MUTATION:
                if path.endswith('/status'):
                    if not isinstance(data.get('disabled'), bool):
                        raise backend.Rejected('账号状态无效')
                    backend.set_status(data.get('id'), data['disabled'])
                    result = {'status': 'ok'}
                elif path.endswith('/import'):
                    result = backend.import_document(data.get('document'), overwrite=bool(data.get('overwrite', False)))
                elif path.endswith('/api-key'):
                    result = backend.add_api_key(data)
                elif path.endswith('/note'):
                    result = backend.save_account_note(data)
                elif path.endswith('/delete'):
                    result = backend.delete_account(data.get('id'))
                else:
                    result = backend.reset_account_cooldown(data.get('id'))
                    COOLDOWNS.pop(data.get('id'), None)
                invalidate()
                return result
        if path == '/api/oauth/start':
            provider = data.get('provider')
            if provider not in backend.PROVIDERS:
                raise backend.Rejected('不支持该授权类型')
            with MUTATION:
                stale_states = []
                with LOCK:
                    prune()
                    stale_states = [k for k, s in OAUTH.items() if s['owner'] == owner]
                    for k in stale_states:
                        OAUTH.pop(k, None)
                    if len(OAUTH) >= 20:
                        raise backend.Rejected('授权会话过多，请稍后重试', 429)
                for old_state in stale_states:
                    try:
                        backend.management('/oauth/session?state=' + urllib.parse.quote(old_state), method='DELETE')
                    except Exception:
                        pass
                r, cb_provider = backend.start_oauth_session(data)
                state = r.get('state')
                url = r.get('url') or r.get('auth_url') or r.get('verification_uri_complete') or r.get('verification_uri')
                if not state or not url or urllib.parse.urlsplit(url).scheme != 'https':
                    raise backend.Rejected('服务未返回可用授权链接', 502)
                with LOCK:
                    OAUTH[state] = {'owner': owner, 'provider': cb_provider, 'expires': time.monotonic() + 600}
            out = {'state': state, 'url': url}
            if r.get('user_code'):
                out['user_code'] = r['user_code']
            return out
        if path in ('/api/oauth/status', '/api/oauth/callback', '/api/oauth/cancel'):
            state = data.get('state')
            if not isinstance(state, str):
                raise backend.Rejected('授权会话无效')
            with LOCK:
                prune()
                o = OAUTH.get(state)
                if not o or o['owner'] != owner:
                    raise backend.Rejected('授权会话无效或过期')
            if path.endswith('/cancel'):
                backend.management('/oauth/session?state=' + urllib.parse.quote(state), method='DELETE')
                with LOCK:
                    OAUTH.pop(state, None)
                return {'status': 'cancelled'}
            if path.endswith('/status'):
                r = backend.management('/oauth/status?state=' + urllib.parse.quote(state))
                st = r.get('status')
                if st == 'ok':
                    with LOCK:
                        OAUTH.pop(state, None)
                    invalidate()
                return {'status': st if st in ('ok', 'wait', 'error') else 'error'}
            redirect = data.get('redirect_url', '')
            u = urllib.parse.urlsplit(redirect)
            params = urllib.parse.parse_qs(u.query)
            if params.get('state') != [state] or not params.get('code') or u.scheme not in ('http', 'https'):
                raise backend.Rejected('回调地址与当前授权不匹配')
            backend.management('/oauth/callback', {'provider': o['provider'], 'state': state, 'code': params['code'][0]})
            return {'status': 'submitted'}
        if path in (
            '/api/models/governance', '/api/client-keys/add', '/api/client-keys/delete',
            '/api/config/yaml', '/api/config/payload', '/api/prices/save', '/api/prices/sync',
        ):
            with MUTATION:
                if path == '/api/models/governance':
                    result = backend.save_model_governance(data)
                elif path == '/api/client-keys/add':
                    result = backend.add_client_key(data)
                elif path == '/api/client-keys/delete':
                    result = backend.delete_client_key(data)
                elif path == '/api/config/yaml':
                    result = backend.save_config_yaml(data)
                elif path == '/api/config/payload':
                    result = backend.save_config_payload(data)
                elif path == '/api/prices/save':
                    result = prices.save_price(data)
                else:
                    result = prices.sync_prices()
                invalidate()
                return result
        raise backend.Rejected('不支持的操作', 404)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    slots = threading.BoundedSemaphore(24)

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        except CLIENT_DISCONNECT_ERRORS:
            pass
        finally:
            self.slots.release()


if __name__ == '__main__':
    os.umask(0o077)
    backend.init_store()
    storage.init()
    if local_usage.INTERVAL > 0:
        threading.Thread(target=local_usage.Collector().loop, name='local-usage', daemon=True).start()
    threading.Thread(target=warm_dashboard, name='dashboard-warm', daemon=True).start()
    threading.Thread(target=warm_usage, name='usage-warm', daemon=True).start()
    if QUOTA_INTERVAL > 0:
        threading.Thread(target=auto_quota_loop, name='quota-auto', daemon=True).start()
    if BACKUP_CHECK_INTERVAL > 0:
        threading.Thread(target=auto_backup_loop, name='backup-auto', daemon=True).start()
    threading.Thread(target=auto_prices_loop, name='prices-auto', daemon=True).start()
    threading.Thread(target=auto_plugins_loop, name='plugins-auto', daemon=True).start()
    if codex_guard.INTERVAL_MS > 0:
        threading.Thread(target=auto_codex_guard_loop, name='codex-guard', daemon=True).start()
    print('HGE management ready on loopback', flush=True)
    Server(('127.0.0.1', PORT), Handler).serve_forever()
