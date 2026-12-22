import base64
import hashlib
import hmac
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import backend
import server


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data_dir = Path(cls.tmp.name) / 'data'
        cls.data_dir.mkdir(parents=True, exist_ok=True)
        backend.DATA = cls.data_dir
        backend.HISTORY_DB = cls.data_dir / 'usage.sqlite'
        server.SESSION_DB = cls.data_dir / 'sessions.sqlite'
        cls.http = server.Server(('127.0.0.1', 0), server.Handler)
        cls.port = cls.http.server_port
        server.ORIGIN = f'http://127.0.0.1:{cls.port}'
        server.SECURE = False
        server.COOKIE = 'hge-local'
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        server.ATTEMPTS.clear()
        server.OAUTH.clear()
        server.COOLDOWNS.clear()
        with server.session_store() as db:
            db.execute('DELETE FROM sessions')
        self.cookie = ''
        self.csrf = ''

    def request(self, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        h = {
            'Origin': server.ORIGIN, 'Content-Type': 'application/json',
            'Cookie': self.cookie, 'X-HG-CSRF': self.csrf, **(headers or {}),
        }
        c.request('POST' if body is not None else 'GET', path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        out = (r.status, dict(r.getheaders()), r.read())
        c.close()
        return out

    def login(self):
        with patch.object(server, 'verify_password', return_value=True):
            s, h, _ = self.request('/api/login', {'password': 'test'})
        self.assertEqual(s, 200)
        self.cookie = h['Set-Cookie'].split(';')[0]
        self.csrf = server.session_load(self.cookie.split('=', 1)[1])['csrf']

    def age(self, seen=0, created=0):
        with server.session_store() as db:
            db.execute('UPDATE sessions SET seen=seen-?,created=created-?', (seen, created))

    def test_unauthenticated(self):
        with patch.object(backend, 'snapshot') as spy:
            self.assertEqual(self.request('/api/state')[0], 401)
            self.assertEqual(self.request('/api/logs?kind=main')[0], 401)
            self.assertEqual(self.request('/api/prices')[0], 401)
            self.assertEqual(self.request('/api/config/yaml')[0], 401)
            self.assertEqual(self.request('/api/accounts/import', {})[0], 401)
            self.assertEqual(self.request('/api/ingest/live-flow')[0], 401)
            self.assertEqual(self.request('/api/ingest/quotas')[0], 401)
            self.assertEqual(self.request('/api/quotas')[0], 401)
            self.assertEqual(self.request('/')[0], 303)
            spy.assert_not_called()

    def test_ingest_live_flow_bearer_auth(self):
        token = server.unified_usage.ensure_ingest_token()
        self.assertEqual(self.request('/api/ingest/live-flow', headers={'Authorization': 'Bearer wrong'})[0], 401)
        status, _, body = self.request('/api/ingest/live-flow', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data['status'], 'ok')
        self.assertEqual(data['source'], 'hg')
        self.assertIn('effective_tok_per_sec', data)
        self.assertIn('today_total_tokens', data)

    def test_ingest_quotas_and_admin_quotas_endpoints(self):
        token = server.unified_usage.ensure_ingest_token()
        now_ms = int(time.time() * 1000)
        fake_snap = {
            'accounts': [
                {
                    'id': 'acc_grok', 'name': 'xai-1.json', 'email': 'owner@example.com',
                    'note': '备忘 secret.note@example.com',
                    'label': '备忘 secret.note@example.com (owner@example.com)', 'provider': 'xai', 'kind': 'oauth',
                    'enabled': True, 'refresh_supported': True,
                },
                {
                    'id': 'acc_trae', 'name': 'trae-ent', 'email': '',
                    'label': 'trae-ent · API Key', 'provider': 'openai-compatibility',
                    'kind': 'api_key', 'base_url': 'http://127.0.0.1:8788/v1',
                    'models': ['trae-ent-glm-5.4'], 'enabled': True, 'refresh_supported': False,
                },
            ],
            'quotas': [{
                'id': 'q_grok_w', 'account_id': 'acc_grok', 'provider': 'xai', 'window': 'weekly',
                'scope': '', 'remaining': 78.0, 'reset_at': now_ms + 7200_000,
                'observed_at': now_ms - 30_000, 'source': 'api_query', 'plan': 'SuperGrokPro',
                'history': [],
                'details': {
                    'endpoint': 'https://cli-chat-proxy.grok.com/v1/billing?format=credits',
                    'provider_field': 'config.creditUsagePercent',
                    'window_seconds': 604800, 'used': 22.0, 'remaining_amount': 78.0,
                    'limit': 100.0, 'unit': 'percent',
                    'user_profile': {'subscription_tier': 'SuperGrokPro'},
                },
            }],
        }
        server.invalidate()
        with patch.object(backend, 'quota_snapshot', return_value=fake_snap), \
                patch.object(backend, 'snapshot', return_value=fake_snap), \
                patch.object(backend, '_load_disk_cred') as disk_spy:
            self.assertEqual(self.request('/api/ingest/quotas', headers={'Authorization': 'Bearer wrong'})[0], 401)
            # Machine endpoint forces PII masking even if ?masked=0 is passed, and never reads disk credentials.
            st, _, body = self.request('/api/ingest/quotas?masked=0', headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(st, 200)
            body_text = body.decode('utf-8')
            rep = json.loads(body_text)
            self.assertEqual(rep['schema_version'], 'hg.quota.v1')
            self.assertEqual(rep['summary']['total_entries'], 2)
            self.assertNotIn('owner@example.com', body_text)
            self.assertNotIn('secret.note@example.com', body_text)
            self.assertIn('ow…@example.com', body_text)
            disk_spy.assert_not_called()

            # Provider filter matches canonical_provider or channel_name.
            st_f, _, body_f = self.request('/api/ingest/quotas?provider=trae-ent', headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(st_f, 200)
            rep_f = json.loads(body_f.decode('utf-8'))
            self.assertEqual(rep_f['summary']['total_entries'], 1)
            self.assertEqual(rep_f['entries'][0]['source']['canonical_provider'], 'trae_enterprise')

            # Admin cookie endpoint returns unmasked labels by default, and respects ?masked=1.
            self.login()
            st_a, _, body_a = self.request('/api/quotas')
            self.assertEqual(st_a, 200)
            self.assertIn('owner@example.com', body_a.decode('utf-8'))
            st_am, _, body_am = self.request('/api/quotas?masked=1')
            self.assertEqual(st_am, 200)
            self.assertNotIn('owner@example.com', body_am.decode('utf-8'))
            self.assertNotIn('secret.note@example.com', body_am.decode('utf-8'))

            # /api/state includes quota_report.
            st_s, _, body_s = self.request('/api/state')
            self.assertEqual(st_s, 200)
            self.assertEqual(json.loads(body_s.decode('utf-8'))['quota_report']['schema_version'], 'hg.quota.v1')
        server.invalidate()

    def test_origin_and_host(self):
        self.assertEqual(self.request('/api/login', {'password': 'a'}, {'Origin': 'https://evil.test'})[0], 403)
        self.assertEqual(self.request('/login', headers={'Host': 'evil.test'})[0], 403)

    def test_csrf_logout(self):
        self.login()
        token = self.cookie
        self.assertEqual(self.request('/api/logout', {}, {'X-HG-CSRF': 'bad'})[0], 403)
        self.assertEqual(self.request('/api/logout', {})[0], 200)
        self.cookie = token
        self.assertEqual(self.request('/api/state')[0], 401)

    def test_session_expiration(self):
        self.login()
        self.age(seen=server.SESSION_IDLE + 1)
        self.assertEqual(self.request('/api/state')[0], 401)

    def test_idle_window_slides(self):
        self.login()
        self.age(seen=3 * 3600, created=3 * 3600)
        with patch.object(server, 'snapshot', return_value={'accounts': [], 'quotas': []}):
            self.assertEqual(self.request('/api/state')[0], 200)
        self.assertLess(time.time() - server.session_load(self.cookie.split('=', 1)[1], touch=False)['seen'], 60)

    def test_absolute_expiration(self):
        self.login()
        self.age(created=server.SESSION_MAX + 1)
        self.assertEqual(self.request('/api/state')[0], 401)

    def test_session_survives_restart(self):
        self.login()
        other = server.Server(('127.0.0.1', 0), server.Handler)
        port = other.server_port
        threading.Thread(target=other.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            with patch.object(server, 'snapshot', return_value={'accounts': [], 'quotas': []}):
                c.request('GET', '/api/state', headers={'Host': f'127.0.0.1:{self.port}', 'Cookie': self.cookie})
                self.assertEqual(c.getresponse().status, 200)
            c.close()
        finally:
            other.shutdown()
            other.server_close()

    def test_cookie_lasts_and_token_hashed(self):
        with patch.object(server, 'verify_password', return_value=True):
            _, h, _ = self.request('/api/login', {'password': 'test'})
        self.assertIn(f'Max-Age={server.SESSION_MAX}', h['Set-Cookie'])
        token = h['Set-Cookie'].split(';')[0].split('=', 1)[1]
        self.assertNotIn(token.encode(), server.SESSION_DB.read_bytes())

    def test_rate_limit(self):
        with patch.object(server, 'verify_password', return_value=False):
            for _ in range(10):
                self.assertEqual(self.request('/api/login', {'password': 'bad'})[0], 401)
            self.assertEqual(self.request('/api/login', {'password': 'bad'})[0], 429)

    def test_rate_limit_is_per_ip(self):
        with patch.object(server, 'verify_password', return_value=False):
            for _ in range(10):
                self.request('/api/login', {'password': 'bad'}, {'CF-Connecting-IP': '203.0.113.1'})
            self.assertEqual(self.request('/api/login', {'password': 'bad'}, {'CF-Connecting-IP': '203.0.113.1'})[0], 429)
            self.assertEqual(self.request('/api/login', {'password': 'bad'}, {'CF-Connecting-IP': '198.51.100.2'})[0], 401)

    def test_success_resets_ip_counter(self):
        with patch.object(server, 'verify_password', return_value=False):
            for _ in range(9):
                self.request('/api/login', {'password': 'bad'})
        self.login()
        with patch.object(server, 'verify_password', return_value=False):
            self.assertEqual(self.request('/api/login', {'password': 'bad'})[0], 401)

    def test_oauth_start_replaces_stale_owner_session_and_supports_account_id(self):
        self.login()
        owner_token = self.cookie.split('=', 1)[1]
        server.OAUTH['stale-state'] = {'owner': owner_token, 'provider': 'codex', 'expires': time.monotonic() + 600}
        acct_name = 'codex-74748bb8-test@example.com-team.json'
        acct_id = backend.opaque(acct_name)
        calls = []

        def fake_mgmt(path, payload=None, method=None, **kwargs):
            calls.append((method or 'GET', path, payload))
            if method == 'DELETE' and path.startswith('/oauth/session?'):
                return {'status': 'ok'}
            if method == 'POST' and path == '/oauth/auth-url':
                return {'state': 'fresh-state', 'url': 'https://auth.openai.com/oauth/authorize?state=fresh-state'}
            raise AssertionError(f'unexpected management call: {method} {path}')

        with patch.object(backend, 'management', side_effect=fake_mgmt), \
                patch.object(backend, 'credentials', return_value=[{'name': acct_name, 'provider': 'codex'}]):
            status, _, body = self.request('/api/oauth/start', {'provider': 'codex', 'account_id': acct_id})
        self.assertEqual(status, 200)
        parsed = json.loads(body)
        self.assertEqual(parsed['state'], 'fresh-state')
        self.assertNotIn('stale-state', server.OAUTH)
        self.assertIn('fresh-state', server.OAUTH)
        self.assertEqual(calls[0], ('DELETE', '/oauth/session?state=stale-state', None))
        self.assertEqual(calls[1][0], 'POST')
        self.assertEqual(calls[1][1], '/oauth/auth-url')
        self.assertEqual(calls[1][2]['name'], acct_name)
        self.assertEqual(calls[1][2]['target_auth_id'], acct_name)

    def test_oauth_owner(self):
        self.login()
        server.OAUTH['state'] = {'owner': 'someone', 'provider': 'codex', 'expires': time.monotonic() + 600}
        with patch.object(backend, 'management') as spy:
            self.assertEqual(
                self.request('/api/oauth/callback', {'state': 'state', 'redirect_url': 'http://localhost/?state=state&code=hi'})[0],
                400,
            )
            spy.assert_not_called()

    def test_unknown_proxy(self):
        self.login()
        with patch.object(backend, 'management') as spy:
            self.assertEqual(self.request('/api/requests/api-call', {'url': 'http://localhost'})[0], 404)
            spy.assert_not_called()

    def test_large_request(self):
        self.assertEqual(self.request('/api/login', {'password': 'a' * 9000})[0], 413)

    def test_safe_error(self):
        self.login()
        with patch.object(backend, 'import_document', side_effect=RuntimeError('secret-token')):
            s, _, b = self.request('/api/accounts/import', {})
            self.assertEqual(s, 502)
            self.assertNotIn(b'secret-token', b)

    def test_codex_quality_and_probe_endpoints(self):
        # Unauthenticated GET /api/codex-quality returns 401
        code, _, _ = self.request('/api/codex-quality')
        self.assertEqual(code, 401)
        code, _, _ = self.request('/api/quota-capacity')
        self.assertEqual(code, 401)
        self.login()
        fake_raw = {'accounts': [{'id': 'codex-1', 'provider': 'codex', 'name': 'codex-1.json', 'enabled': True}], 'quotas': []}
        fake_cq = {'generated_at_ms': 1000, 'window_hours': 24, 'turn_state_baseline': 780, 'accounts': {'codex-1': {'status': 'healthy', 'badge': '满血'}}}
        with patch.object(server, '_raw_snapshot', return_value=fake_raw),              patch.object(server.codex_quality, 'build_codex_quality', return_value=fake_cq):
            code, _, body = self.request('/api/codex-quality', headers={'Cookie': self.cookie})
            self.assertEqual(code, 200)
            self.assertIn('codex-1', json.loads(body)['accounts'])
            code, _, qbody = self.request('/api/quota-capacity', headers={'Cookie': self.cookie})
            self.assertEqual(code, 200)
            self.assertIn('pool_summary', json.loads(qbody))
            fake_probe = {'status': 'ok', 'probe': {'mode': 'light', 'http_status': 200, 'turn_state_bytes': 780, 'safety_buffering_enabled': False}}
            with patch.object(server.codex_quality, 'probe_codex_account', return_value=fake_probe) as m:
                code, _, body = self.request('/api/accounts/codex-probe', {'id': 'codex-1', 'mode': 'light'})
                self.assertEqual(code, 200)
                res = json.loads(body)
                self.assertEqual(res['status'], 'ok')
                self.assertEqual(res['probe']['turn_state_bytes'], 780)
                m.assert_called_once()

    def test_valid_state(self):
        self.login()
        with patch.object(server, 'snapshot', return_value={'accounts': [], 'quotas': []}):
            self.assertEqual(self.request('/api/state')[0], 200)

    def test_broken_pipe_and_connection_reset_never_trigger_secondary_send(self):
        # Regression: client disconnect during GET/POST fell into broad except Exception and called send(503/502) again!
        self.login()
        for err_cls in (BrokenPipeError, ConnectionResetError):
            h = server.Handler.__new__(server.Handler)
            h.headers = {'Host': f'127.0.0.1:{self.port}', 'Cookie': self.cookie, 'Origin': server.ORIGIN,
                         'Content-Type': 'application/json', 'X-HG-CSRF': self.csrf, 'Content-Length': '2'}
            h.path = '/api/state'
            h.client_address = ('127.0.0.1', 55555)
            h.rfile = io.BytesIO(b'{}')
            send_statuses = []

            def broken_send(status, data, *args, **kwargs):
                send_statuses.append(status)
                raise err_cls('peer disconnected')

            h.send = broken_send
            with patch.object(server, 'snapshot', return_value={'accounts': [], 'quotas': []}):
                # Note: send() itself also swallows BrokenPipeError in production; even if send() raises,
                # do_GET/do_POST must NOT catch it in except Exception and invoke send(503/502)!
                h.do_GET()
            self.assertEqual(send_statuses, [200])

            # Also verify real Handler.send() swallows wfile BrokenPipeError cleanly without raising:
            h2 = server.Handler.__new__(server.Handler)
            h2.request_version = 'HTTP/1.1'
            h2.send_response = lambda *a, **kw: None
            h2.send_header = lambda *a, **kw: None
            h2.end_headers = lambda *a, **kw: None

            class BrokenWriter:
                def write(self, _b):
                    raise err_cls('client gone')

            h2.wfile = BrokenWriter()
            h2.send(200, {'ok': True})  # Must not raise!

    def test_logs_routes_and_redaction(self):
        self.login()
        raw_error_log = (
            '=== REQUEST INFO ===\n'
            'URL: https://api.openai.com/v1/responses?api_key=sk-secretquery123456\n'
            'Method: POST\n'
            'Timestamp: 2026-11-11T01:02:03Z\n\n'
            '=== HEADERS ===\n'
            'Authorization: Bearer sk-live-supersecret999999\n'
            'Cookie: session=mysecretcookie\n'
            'Content-Type: application/json\n\n'
            '=== REQUEST BODY ===\n'
            '{"model":"gpt-6.1-terra","stream":true,"messages":[{"role":"user","content":"TOP SECRET PROMPT TEXT"}]}\n\n'
            '=== API ERROR RESPONSE ===\n'
            'HTTP Status: 429\n'
            '{"error":{"code":"insufficient_quota","message":"You exceeded your quota"}}\n'
        ).encode('utf-8')

        with patch.object(backend, 'management', return_value=(200, {'lines': ['2026-11-11 auth Bearer sk-testsecret12345678'], 'line-count': 1, 'latest-timestamp': 99})):
            st, _, body = self.request('/api/logs?kind=main&limit=50')
            self.assertEqual(st, 200)
            payload = json.loads(body)
            self.assertNotIn('sk-testsecret12345678', payload['lines'][0])
            self.assertIn('[REDACTED]', payload['lines'][0])

        with patch.object(backend, 'management_raw', return_value=(raw_error_log, None)):
            st, _, body = self.request('/api/logs?kind=error_detail&name=error-v1-responses-1.log')
            self.assertEqual(st, 200)
            detail = json.loads(body)
            serialized = json.dumps(detail)
            for forbidden in ('sk-live-supersecret999999', 'mysecretcookie', 'sk-secretquery123456', 'TOP SECRET PROMPT TEXT'):
                self.assertNotIn(forbidden, serialized)
            self.assertEqual(detail['status_code'], 429)
            self.assertEqual(detail['request_params']['model'], 'gpt-6.1-terra')
            self.assertEqual(detail['upstream_response']['error']['code'], 'insufficient_quota')

        # Path traversal attempt rejected with 400
        self.assertEqual(self.request('/api/logs?kind=error_detail&name=../secret.json')[0], 400)


class QuotaAutoTests(unittest.TestCase):
    def setUp(self):
        server.COOLDOWNS.clear()

    def test_queries_enabled_supported_accounts_only(self):
        files = [
            {'name': 'a.json', 'provider': 'codex'},
            {'name': 'b.json', 'provider': 'codex', 'disabled': True},
            {'name': 'c.json', 'provider': 'gemini'},
            {'name': 'd.json', 'provider': 'claude'},
        ]
        with patch.object(backend, 'credentials', return_value=files), patch.object(
            backend, 'refreshable_api_channels', return_value=[]
        ), patch.object(
            backend, 'refresh', side_effect=[{'status': 'ok'}, backend.Rejected('x', 502)]
        ) as spy, patch.object(server.time, 'sleep'):
            server.auto_quota_once()
        self.assertEqual([c.args[0]['name'] for c in spy.call_args_list], ['a.json', 'd.json'])
        self.assertEqual((server.QUOTA_AUTO['ok'], server.QUOTA_AUTO['failed'], server.QUOTA_AUTO['running']), (1, 1, False))
        self.assertIsNotNone(server.QUOTA_AUTO['next_at'])

    def test_backend_down_is_reported(self):
        with patch.object(backend, 'credentials', side_effect=backend.Rejected('down', 502)), patch.object(
            backend, 'refreshable_api_channels', return_value=[]
        ):
            server.auto_quota_once()
        self.assertEqual(server.QUOTA_AUTO['failed'], 1)
        self.assertFalse(server.QUOTA_AUTO['running'])

    def test_state_reports_auto_status(self):
        with patch.object(backend, 'snapshot', return_value={'accounts': [], 'quotas': []}):
            server.invalidate()
            self.assertIn('quota_auto', server.snapshot('csrf')['settings'])


class AdapterTests(unittest.TestCase):
    def test_password_compatibility(self):
        salt = b'0123456789012345'
        enc = lambda x: base64.b64encode(x).decode().rstrip('=')
        for iterations in (1, 1000):
            digest = hmac.new(salt, b'pass', hashlib.sha256).digest() if iterations == 1 else hashlib.pbkdf2_hmac('sha256', b'pass', salt, iterations, 32)
            with patch.object(server, 'admin_credential', return_value={'salt': enc(salt), 'keyHash': enc(digest), 'iterations': iterations}):
                self.assertTrue(server.verify_password('pass'))
                self.assertFalse(server.verify_password('wrong'))

    def test_normalizers_including_kimi(self):
        cases = [
            ('codex', {'rate_limit': {'primary_window': {'used_percent': 20, 'limit_window_seconds': 18000, 'reset_at': 1800000000}}}, 80),
            ('claude', {'five_hour': {'utilization': 25, 'resets_at': '2026-11-08T00:00:00Z'}}, 75),
            ('antigravity', {'models': {'gemini-3.8-flash-high': {
                'modelProvider': 'MODEL_PROVIDER_GOOGLE',
                'quotaInfo': {'remainingFraction': 0.5, 'resetTime': time.time() + 7200},
            }}}, 50),
            ('xai', {'config': {'creditUsagePercent': 2, 'currentPeriod': {'end': '2026-11-08T00:00:00Z'}}}, 98),
            ('kimi', {
                'user_level_name': '专业版',
                'limits': [{'window': {'duration': 300, 'timeUnit': 'TIME_UNIT_MINUTE'}, 'detail': {'limit': '100', 'remaining': '65', 'resetTime': '2026-11-12T00:00:00Z'}}],
                'usages': {'limit_month_total': {'used_ratio': 0.35, 'reset_time': '2026-11-30T00:00:00Z'}},
            }, 65),
        ]
        for p, body, remaining in cases:
            q = backend.normalize({'name': 'test.json', 'provider': p}, body)
            self.assertEqual(q[0]['remaining'], remaining)
        # Verify Kimi domain URL selection (kimi.ai vs kimi.com)
        self.assertEqual(backend._kimi_usage_url({'name': 'k.json', 'domain': 'ai'}, {}), 'https://api.kimi.ai/coding/v1/usages')
        self.assertEqual(backend._kimi_usage_url({'name': 'k.json'}, {}), 'https://api.kimi.com/coding/v1/usages')

    def test_antigravity_reports_only_the_google_pool(self):
        now = time.time()
        iso = lambda s: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now + s))
        google = lambda frac, reset: {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'quotaInfo': {'remainingFraction': frac, 'resetTime': reset}}
        body = {'models': {
            'gemini-3.8-flash-high': google(0.92, iso(3 * 3600)),
            'gemini-4-argon-high': google(0.92, iso(3 * 3600)),
            'gemini-4-argon-disabled': {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'disabled': True},
            'claude-opus-5-5-high': {'modelProvider': 'MODEL_PROVIDER_ANTHROPIC', 'quotaInfo': {'remainingFraction': 0.02, 'resetTime': iso(100 * 3600)}},
            'gpt-oss-120b-medium': {'modelProvider': 'MODEL_PROVIDER_OPENAI', 'quotaInfo': {'remainingFraction': 0.02, 'resetTime': iso(100 * 3600)}},
            'chat_20706': {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'quotaInfo': {'remainingFraction': 1}},
        }}
        q = backend.normalize({'name': 'ag.json', 'provider': 'antigravity'}, body)
        self.assertEqual([(x['window'], x['scope'], x['remaining']) for x in q], [('five_hour', '', 92.0)])

        # The weekly window shows up when it is the tighter one; a reset far beyond 5 hours.
        body['models']['gemini-3.8-flash-high'] = google(0.135, iso(54 * 3600))
        body['models']['gemini-4-argon-high'] = google(0.135, iso(54 * 3600))
        q = backend.normalize({'name': 'ag.json', 'provider': 'antigravity'}, body)
        self.assertEqual([(x['window'], x['remaining']) for x in q], [('weekly', 13.5)])

        # proto3 JSON drops a zero fraction: a reset time without a fraction means empty.
        body['models'] = {'gemini-3-flash': {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'quotaInfo': {'resetTime': iso(20 * 3600)}}}
        q = backend.normalize({'name': 'ag.json', 'provider': 'antigravity'}, body)
        self.assertEqual([(x['window'], x['remaining']) for x in q], [('weekly', 0.0)])

        # Only third-party or unmetered models: nothing to report.
        body['models'] = {'claude-sonnet-4-6': {'modelProvider': 'MODEL_PROVIDER_ANTHROPIC', 'quotaInfo': {'remainingFraction': 1, 'resetTime': iso(3600)}}}
        self.assertEqual(backend.normalize({'name': 'ag.json', 'provider': 'antigravity'}, body), [])

    AG_SUMMARY = {'groups': [
        {'displayName': 'Gemini Models', 'buckets': [
            {'bucketId': 'gemini-weekly', 'window': 'weekly', 'resetTime': '2026-11-13T23:49:40Z', 'remainingFraction': 0.0049711973},
            {'bucketId': 'gemini-5h', 'window': '5h', 'resetTime': '2026-11-13T10:13:45Z', 'remainingFraction': 0.98917407},
        ]},
        {'displayName': 'Claude and GPT models', 'buckets': [
            {'bucketId': '3p-weekly', 'window': 'weekly', 'resetTime': '2026-11-17T22:16:28Z', 'remainingFraction': 0.02},
            {'bucketId': '3p-5h', 'window': '5h', 'resetTime': '2026-11-13T14:25:04Z', 'remainingFraction': 1},
        ]},
    ]}

    def test_antigravity_summary_gives_both_google_windows(self):
        q = backend.normalize({'name': 'ag.json', 'provider': 'antigravity'}, self.AG_SUMMARY)
        self.assertEqual(
            [(x['window'], x['scope'], x['remaining'], x['reset_at']) for x in q],
            [('five_hour', '', 98.92, backend.timestamp('2026-11-13T10:13:45Z')),
             ('weekly', '', 0.5, backend.timestamp('2026-11-13T23:49:40Z'))],
        )
        empty = {'groups': [{'displayName': 'Gemini Models', 'buckets': [{'bucketId': 'gemini-weekly', 'window': 'weekly', 'resetTime': '2026-11-14T00:00:00Z'}]}]}
        self.assertEqual([(x['window'], x['remaining']) for x in backend.normalize({'name': 'ag.json', 'provider': 'antigravity'}, empty)], [('weekly', 0.0)])

    def test_antigravity_refresh_prefers_summary_and_falls_back(self):
        account = {'name': 'ag.json', 'provider': 'antigravity', 'auth_index': 1}
        models = {'models': {'gemini-3-flash': {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'quotaInfo': {'remainingFraction': 0.4, 'resetTime': time.time() + 3600}}}}
        calls = []

        def fake(summary_status):
            def management(path, payload=None, **_):
                calls.append(payload['url'])
                if payload['url'] == backend.ANTIGRAVITY_SUMMARY_URL:
                    return {'status_code': summary_status, 'body': json.dumps(self.AG_SUMMARY)}
                return {'status_code': 200, 'body': json.dumps(models)}
            return management

        for status, expect in ((200, ['five_hour', 'weekly']), (403, ['five_hour'])):
            calls.clear()
            with patch.object(backend, 'management', side_effect=fake(status)), \
                    patch.object(backend, '_load_disk_cred', return_value={'project_id': 'p'}), \
                    patch.object(backend, '_persist_observations') as persist:
                backend.refresh(account)
            self.assertEqual([q['window'] for q in persist.call_args[0][0]], expect)
            self.assertEqual(calls[0], backend.ANTIGRAVITY_SUMMARY_URL)
            self.assertEqual(len(calls), 1 if status == 200 else 2)

    def test_antigravity_pool_keeps_newest_refresh_only(self):
        t = 1_794_560_000_000
        acct = {'ag': 'antigravity', 'cx': 'codex'}
        rows = [
            {'id': '1', 'account_id': 'ag', 'provider': 'antigravity', 'window': 'weekly', 'scope': '', 'observed_at': t - 3600000},
            {'id': '2', 'account_id': 'ag', 'provider': 'antigravity', 'window': 'five_hour', 'scope': '', 'observed_at': t},
            {'id': '3', 'account_id': 'ag', 'provider': 'antigravity', 'window': 'model', 'scope': 'claude-opus-5-5-high', 'observed_at': t},
            {'id': '4', 'account_id': 'ag', 'provider': 'antigravity', 'window': 'model', 'scope': 'gemini-3-flash', 'observed_at': t},
            {'id': '5', 'account_id': 'cx', 'provider': 'codex', 'window': 'weekly', 'scope': '', 'observed_at': t - 3600000},
        ]
        self.assertEqual(sorted(q['id'] for q in backend.antigravity_pool_quotas(rows, acct)), ['2', '5'])

    def test_legacy_antigravity_rows_join_the_pool(self):
        t = 1_794_560_000_000
        base = {'id': 'x', 'account_id': 'ag', 'provider': 'antigravity', 'window': 'model', 'observed_at': t, 'remaining': 13.5}
        five = backend.legacy_antigravity_pool({**base, 'scope': 'gemini-3.8-flash-high', 'reset_at': t + 4 * 3600000})
        week = backend.legacy_antigravity_pool({**base, 'scope': 'gemini-2.5-pro', 'reset_at': t + 54 * 3600000})
        self.assertEqual((five['window'], five['scope']), ('five_hour', ''))
        self.assertEqual((week['window'], week['scope']), ('weekly', ''))
        self.assertEqual(five['id'], backend.legacy_antigravity_pool({**base, 'scope': 'gemini-3-flash', 'reset_at': t + 3600000})['id'])
        self.assertIsNone(backend.legacy_antigravity_pool({**base, 'scope': 'claude-opus-5-5-high', 'reset_at': t + 3600000}))
        codex = {**base, 'provider': 'codex', 'window': 'weekly', 'scope': ''}
        self.assertIs(backend.legacy_antigravity_pool(codex), codex)

    def test_missing_is_not_zero(self):
        self.assertEqual(backend.normalize({'name': 'test', 'provider': 'codex'}, {'rate_limit': {'primary_window': {'used_percent': None}}}), [])

    def test_import_validation(self):
        with patch.object(backend, 'management') as spy:
            for doc in ({'type': 'codex', 'access_token': 'test', 'quota_probe': {}}, {'type': '../escape', 'access_token': 'test'}, {'type': 'codex'}):
                with self.assertRaises(backend.Rejected):
                    backend.import_document(doc)
            spy.assert_not_called()

    def test_import_unique_duplicate_and_overwrite_in_place(self):
        with tempfile.TemporaryDirectory() as d, patch.object(backend, 'HOME', Path(d)), patch.object(backend, 'DATA', Path(d) / 'data'), patch.object(backend, 'management') as api:
            folder = Path(d) / '.cli-proxy-api'
            folder.mkdir()
            doc = {'type': 'codex', 'email': 'admin@example.com', 'access_token': 'test', 'priority': 5, 'weight': 2, 'proxy_url': 'http://127.0.0.1:7890'}
            backend.import_document(doc)
            self.assertRegex(api.call_args.args[0], r'^/credentials\?name=hge-[a-f0-9]{32}\.json$')
            (folder / 'existing-codex.json').write_text(json.dumps({'type': 'codex', 'email': 'admin@example.com', 'access_token': 'old', 'disabled': False}))
            with self.assertRaises(backend.Rejected):
                backend.import_document(doc, overwrite=False)
            # With overwrite=True, updates existing-codex.json in place and preserves disabled=False
            res = backend.import_document(doc, overwrite=True)
            self.assertTrue(res['overwritten'])
            self.assertEqual(api.call_args.args[0], '/credentials?name=existing-codex.json')
            self.assertFalse(api.call_args.args[1]['disabled'])

    def test_codex_and_claude_reset_grants_query_and_use(self):
        codex_file = {'name': 'codex-1.json', 'provider': 'codex', 'auth_index': 'idx-codex', 'account_id': 'acct-team-123'}
        codex_id = backend.opaque('codex-1.json')
        claude_file = {'name': 'claude-1.json', 'provider': 'claude', 'auth_index': 'idx-claude'}
        claude_id = backend.opaque('claude-1.json')

        # 1. Codex query & consume
        with patch.object(backend, 'credentials', return_value=[codex_file]), patch.object(
            backend, 'management', side_effect=[
                # query_reset_grants
                {'status_code': 200, 'body': {'credits': [{'id': 'crd_1', 'reset_type': 'codex_rate_limits', 'status': 'available', 'expires_at': '2026-11-30T00:00:00Z'}], 'available_count': 1}},
                # use_reset_grant -> consume
                {'status_code': 200, 'body': {'code': 'reset'}},
                # cooldown reset
                {'status': 'ok', 'models': ['gpt-6.1-terra']},
                # post-reset refresh
                {'status_code': 200, 'body': {'rate_limit': {'primary_window': {'used_percent': 0, 'limit_window_seconds': 18000, 'reset_at': 1800000000}}}},
            ]
        ) as api, tempfile.TemporaryDirectory() as d, patch.object(backend, 'DATA', Path(d)):
            q_res = backend.query_reset_grants(codex_id)
            self.assertTrue(q_res['supported'])
            self.assertEqual(len(q_res['grants']), 1)
            self.assertTrue(q_res['grants'][0]['usable'])
            # Must send Chatgpt-Account-Id header
            self.assertEqual(api.call_args_list[0].args[1]['header']['Chatgpt-Account-Id'], 'acct-team-123')

            # Missing confirm=True must reject
            with self.assertRaises(backend.Rejected):
                backend.use_reset_grant({'id': codex_id, 'confirm': False})

            u_res = backend.use_reset_grant({'id': codex_id, 'grant_id': 'crd_1', 'confirm': True})
            self.assertEqual(u_res['status'], 'ok')
            self.assertTrue(u_res['refreshed'])
            self.assertEqual(api.call_args_list[2].args[0], '/routing/cooldown/reset')

        # 2. Claude Cedar Ember query & 2-step consume (profile -> organizations/{uuid}/reset_rate_limits)
        with patch.object(backend, 'credentials', return_value=[claude_file]), patch.object(
            backend, 'management', side_effect=[
                # query_reset_grants
                {'status_code': 200, 'body': {
                    'cedar_ember': {
                        'eligible': True, 'at_limit': True,
                        'grants': [{'id': 'grant_01abc', 'label': 'Weekly Pro allowance', 'resets_total': 1, 'resets_left': 1, 'clears': ['five_hour', 'seven_day'], 'paused': False, 'usable_now': True}],
                    },
                    'five_hour': {'utilization': 100.0, 'resets_at': '2026-11-12T00:00:00Z'},
                }},
                # step 1: GET /api/oauth/profile
                {'status_code': 200, 'body': {'organization': {'uuid': '11111111-2222-3333-4444-555555555555'}}},
                # step 2: POST /api/organizations/{uuid}/reset_rate_limits
                {'status_code': 200, 'body': {'result': 'reset'}},
                # cooldown reset
                {'status': 'ok'},
                # post-reset refresh
                {'status_code': 200, 'body': {'five_hour': {'utilization': 0.0, 'resets_at': '2026-11-12T00:00:00Z'}}},
            ]
        ) as api, tempfile.TemporaryDirectory() as d, patch.object(backend, 'DATA', Path(d)):
            cq = backend.query_reset_grants(claude_id)
            self.assertTrue(cq['grants'][0]['usable'])
            self.assertEqual(cq['grants'][0]['grant_id'], 'grant_01abc')

            cu = backend.use_reset_grant({'id': claude_id, 'grant_id': 'grant_01abc', 'confirm': True})
            self.assertEqual(cu['result'], 'reset')
            consume_call = api.call_args_list[2].args[1]
            self.assertIn('/api/organizations/11111111-2222-3333-4444-555555555555/reset_rate_limits', consume_call['url'])
            sent_body = json.loads(consume_call['data'])
            self.assertEqual(sent_body['program'], 'cedar_ember')
            self.assertEqual(sent_body['grant_id'], 'grant_01abc')

    def test_channels_workbench_loopback_bridge_ssrf_and_lossless_keys(self):
        # 1. Loopback HTTP bridges (trae-cn 127.0.0.1:18095 / localhost:18318) MUST be allowed:
        self.assertEqual(backend.validate_channel_base_url('http://127.0.0.1:18095/v1', 'openai-compatibility'), 'http://127.0.0.1:18095/v1')
        self.assertEqual(backend.validate_channel_base_url('http://localhost:18318', 'vertex'), 'http://localhost:18318')

        # 2. Cloud metadata & private LAN SSRF MUST be rejected:
        for bad_url in (
            'http://169.254.169.254/latest/meta-data',
            'https://169.254.169.254/v1',
            'http://api.example.com/v1',
            'https://192.168.1.10/v1',
        ):
            with self.assertRaises(backend.Rejected):
                backend.validate_channel_base_url(bad_url, 'openai-compatibility')

        # 3. Editing an existing channel without new keys preserves original keys losslessly and maps name != alias:
        existing_cfg = {
            'api-keys': {
                'openai-compatibility': [{
                    'name': 'trae-cn',
                    'base-url': 'http://127.0.0.1:18095/v1',
                    'models': [{'name': 'deepseek-v4', 'alias': 'trae-deepseek'}],
                    'keys': [{'api-key': 'sk-orig-key-1', 'weight': 1}, {'api-key': 'sk-orig-key-2', 'weight': 1}],
                }]
            }
        }
        with patch.object(backend, 'management', side_effect=[(existing_cfg, '"etag-1"'), {}]) as api:
            channel = backend.extract_model_governance(existing_cfg)['channels'][0]
            backend.save_channel({
                'provider': 'openai-compatibility',
                'orig_provider': channel['provider'],
                'revision': channel['revision'],
                'index': 0,
                'orig_name': 'trae-cn',
                'name': 'trae-cn',
                'base_url': 'http://127.0.0.1:18095/v1',
                'priority': 10,
                'key_weights': {'0': 3, '1': 3},
                'headers': {'X-Bridge': 'local'},
                'models': [{'name': 'deepseek-v4.1-flash', 'alias': 'trae-deepseek-v4.1-flash'}],
                'keep_key_indexes': [0, 1],
            })
            put_call = api.call_args
            self.assertEqual(put_call.args[0], '/config/api-keys/openai-compatibility')
            self.assertEqual(put_call.kwargs['etag'], '"etag-1"')
            saved_group = put_call.args[1][0]
            self.assertEqual(saved_group['models'], [{'name': 'deepseek-v4.1-flash', 'alias': 'trae-deepseek-v4.1-flash'}])
            self.assertEqual([k['api-key'] for k in saved_group['keys']], ['sk-orig-key-1', 'sk-orig-key-2'])
            self.assertEqual([k['weight'] for k in saved_group['keys']], [3, 3])
            self.assertNotIn('weight', saved_group)  # weight lives on keys[], never on group!

    def test_client_keys_add_alias_and_last_key_guard(self):
        with tempfile.TemporaryDirectory() as d, patch.object(backend, 'DATA', Path(d)):
            cfg1 = {'access': {'api-keys': ['hg-initial-key-12345']}}
            with patch.object(backend, 'management', side_effect=[(cfg1, '"e1"'), {}]):
                added = backend.add_client_key({'alias': 'Cursor 桌面端'})
                self.assertTrue(added['key'].startswith('hg-'))
                self.assertIn('••••', added['masked_key'])
                self.assertEqual(added['alias'], 'Cursor 桌面端')

            # Cannot revoke when only 1 client key remains
            with patch.object(backend, 'management', return_value=(cfg1, '"e2"')):
                only_id = backend.client_key_id('hg-initial-key-12345')
                with self.assertRaises(backend.Rejected) as ctx:
                    backend.delete_client_key({'id': only_id})
                self.assertEqual(ctx.exception.status, 409)

    def test_api_key_conditional_write(self):
        with patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('8.8.8.8', 443))]), patch.object(
            backend, 'management', side_effect=[({}, '"version"'), {}]
        ) as api:
            backend.add_api_key({'provider': 'openai-compatibility', 'key': 'test-key', 'name': 'test', 'base_url': 'https://api.example.com/v1', 'models': ['test-model']})
            self.assertEqual(api.call_args.kwargs['etag'], '"version"')
            self.assertEqual(api.call_args.kwargs['method'], 'PATCH')

    def test_api_accounts_do_not_expose_key(self):
        result = backend.api_accounts({'claude': [{'name': 'team', 'keys': [{'api-key': 'secret-test', 'excluded-models': ['*']}]}]}, notes={})
        self.assertEqual(len(result), 1)
        self.assertFalse(result[0]['enabled'])
        self.assertNotIn('secret-test', json.dumps(result))

    def test_api_status_preserves_exclusions(self):
        config = {'claude': [{'name': 'team', 'keys': [{'api-key': 'secret', 'excluded-models': ['model-x']}]}]}
        aid = backend.api_accounts(config, notes={})[0]['id']
        with patch.object(backend, 'management', side_effect=[(config, '"v"'), {}]) as api:
            backend.set_status(aid, True)
            self.assertEqual(api.call_args.args[1]['claude'][0]['keys'][0]['excluded-models'], ['model-x', '*'])

    def test_api_key_private_address(self):
        with patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 443))]):
            with self.assertRaises(backend.Rejected):
                backend.add_api_key({'provider': 'claude', 'key': 'test-key', 'name': 'test', 'base_url': 'https://localhost', 'models': ['test']})

    def test_codex_credits_parsing_and_snapshot_merge(self):
        body = {
            'plan_type': 'plus',
            'rate_limit': {
                'primary_window': {'used_percent': 49, 'limit_window_seconds': 18000, 'reset_at': 1796365110},
                'secondary_window': {'used_percent': 48, 'limit_window_seconds': 604800, 'reset_at': 1796888656},
            },
            'credits': {
                'has_credits': True,
                'unlimited': False,
                'overage_limit_reached': False,
                'balance': '45452.8983995000',
            },
        }
        acct = {'name': 'codex-plus.json', 'provider': 'codex', 'email': 'u@example.com'}
        obs = backend.normalize(acct, body)
        self.assertEqual(len(obs), 2)
        for item in obs:
            self.assertIn('credits', item)
            self.assertEqual(item['credits']['balance'], 45452.9)
            self.assertTrue(item['credits']['has_credits'])
            self.assertFalse(item['credits']['unlimited'])

        live_cred = {
            'name': 'codex-plus.json',
            'provider': 'codex',
            'quota': {
                'observed_at': '2026-12-04T10:25:36+09:00',
                'signals': {
                    'X-Codex-Credits-Balance': '45452.8983995000',
                    'X-Codex-Credits-Has-Credits': 'True',
                    'X-Codex-Credits-Unlimited': 'False',
                },
            },
            'cooldowns': [{
                'scope': 'model',
                'model_key': 'gpt-6.2-sol',
                'reason': 'transient_error',
                'retry_at': '2026-12-04T01:31:31Z',
                'remaining_seconds': 285,
                'http_status': 502,
            }],
            'quota_blocked': False,
        }
        sig_credits = backend._extract_codex_credits_from_signals(live_cred)
        self.assertIsNotNone(sig_credits)
        self.assertEqual(sig_credits['balance'], 45452.9)
        self.assertEqual(sig_credits['source'], 'response_header')
        hf = backend.health_fields(live_cred)
        self.assertFalse(hf['quota_blocked'])
        self.assertEqual(hf['cooldowns'][0]['http_status'], 502)
        self.assertEqual(hf['cooldowns'][0]['reason'], 'transient_error')

        newer = {'balance': 45000.0, 'has_credits': True, 'unlimited': False, 'observed_at': 2000, 'source': 'api_query'}
        older = {'balance': 45452.9, 'has_credits': True, 'unlimited': False, 'observed_at': 1000, 'source': 'response_header'}
        self.assertEqual(backend._merge_latest_credits(older, newer)['balance'], 45000.0)
        self.assertEqual(backend._merge_latest_credits(newer, older)['balance'], 45000.0)

    def test_openrouter_and_aistudio_refresh_paths(self):
        # auth_index alone suffices — no raw api-key string required or read.
        cfg = {
            'openai-compatibility': [{
                'name': 'openrouter-main',
                'base-url': 'https://openrouter.ai/api/v1',
                'keys': [{'auth_index': 'idx_or_1'}],
            }],
        }
        with patch.object(backend, 'management', return_value=cfg):
            targets = backend.refreshable_api_channels()
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0]['provider'], 'openrouter')
            self.assertEqual(targets[0]['auth_index'], 'idx_or_1')
            # Verify quota_snapshot never reads disk credentials or full /config.
            with patch.object(backend, 'credentials', return_value=[]), \
                    patch.object(backend, '_load_disk_cred') as disk_spy, \
                    patch.object(backend, 'management', return_value=cfg) as mgmt_spy:
                qs = backend.quota_snapshot()
                disk_spy.assert_not_called()
                mgmt_spy.assert_called_once_with('/config/api-keys')
                self.assertEqual(qs['accounts'][0]['id'], targets[0]['id'])

        # Legacy Grok 'billing' row without details has its provenance-unknown reset_at cleared on load (isolated temp dir).
        legacy_row = {
            'id': 'q_legacy_xai', 'account_id': 'acc_x', 'provider': 'xai',
            'window': 'billing', 'scope': '', 'remaining': 70.0,
            'reset_at': int(time.time() * 1000) + 86400_000,
            'observed_at': int(time.time() * 1000) - 60_000,
            'source': 'api_query', 'history': [],
        }
        with tempfile.TemporaryDirectory() as td, patch.object(backend, 'DATA', Path(td)):
            backend._persist_observations([legacy_row])
            val = {'accounts': [{'id': 'acc_x', 'label': 'x', 'provider': 'xai'}], 'quotas': []}
            backend._attach_observations(val)
            self.assertIsNone(val['quotas'][0]['reset_at'])
            self.assertTrue(val['quotas'][0]['details']['legacy_reset_cleared'])

            # quota_snapshot handles credentials() Rejected error cleanly without raising 503.
            with patch.object(backend, 'credentials', side_effect=backend.Rejected('网关不可用', 502)), \
                    patch.object(backend, 'management', return_value={}):
                err_snap = backend.quota_snapshot()
                self.assertEqual(err_snap['errors'][0]['message'], '网关不可用')

        # Existing API-key account ID stays backward-compatible when api-key is present alongside auth_index.
        compat_old = backend.api_accounts({'vertex': [{'name': 'v1', 'base-url': 'https://v.invalid', 'keys': [{'api-key': 'sk-v1'}]}]}, notes={})[0]['id']
        compat_new = backend.api_accounts({'vertex': [{'name': 'v1', 'base-url': 'https://v.invalid', 'keys': [{'api-key': 'sk-v1', 'auth_index': 'idx-v1'}]}]}, notes={})[0]['id']
        self.assertEqual(compat_old, compat_new)

        # Refresh OpenRouter via CPA $TOKEN$ proxy (never reads raw secret in request header).
        or_resp = {
            'status_code': 200,
            'body': json.dumps({
                'data': {
                    'is_free_tier': True,
                    'free_model_daily_requests': {'limit': 50, 'used': 5, 'remaining': 45},
                },
            }),
        }
        with patch.object(backend, 'management', return_value=or_resp) as mgmt_mock, \
                patch.object(backend, '_persist_observations') as persist_mock:
            res = backend.refresh(targets[0])
            self.assertEqual(res, {'status': 'ok', 'windows': 1})
            sent_payload = mgmt_mock.call_args[0][1]
            self.assertEqual(sent_payload['header']['Authorization'], 'Bearer $TOKEN$')
            persist_mock.assert_called_once()

        # Refresh aistudio2api via plugin quota endpoint.
        ai_body = {
            'subscription': {'tierName': 'Ultra'},
            'groups': [{'buckets': [{'window': 'current', 'remainingFraction': 0.9, 'resetTime': '2026-12-06T08:00:00Z', 'description': '9/10 models available'}]}],
        }
        ai_acct = {'name': 'aistudio-1.json', 'provider': 'aistudio2api', 'auth_index': 'idx_ai_1'}
        with patch.object(backend, 'management', return_value=(200, ai_body)) as mgmt_mock, \
                patch.object(backend, '_persist_observations') as persist_mock:
            res_ai = backend.refresh(ai_acct)
            self.assertEqual(res_ai, {'status': 'ok', 'windows': 1})
            self.assertIn('/plugins/aistudio2api/quota?auth_index=idx_ai_1', mgmt_mock.call_args[0][0])
            persist_mock.assert_called_once()

        # Refresh kimi-ai via api.kimi.ai endpoint.
        kimi_resp = {
            'status_code': 200,
            'body': json.dumps({'limits': [{'window': {'duration': 5, 'timeUnit': 'TIME_UNIT_HOUR'}, 'detail': {'limit': 100, 'remaining': 90}}]}),
        }
        kimi_acct = {'name': 'kimi-ai.json', 'provider': 'kimi-ai', 'auth_index': 'idx_k_1'}
        with patch.object(backend, 'management', return_value=kimi_resp) as mgmt_mock, \
                patch.object(backend, '_persist_observations') as persist_mock:
            res_k = backend.refresh(kimi_acct)
            self.assertEqual(res_k, {'status': 'ok', 'windows': 1})
            self.assertEqual(mgmt_mock.call_args[0][1]['url'], 'https://api.kimi.ai/coding/v1/usages')
            persist_mock.assert_called_once()


if __name__ == '__main__':
    unittest.main()
