"""Exercise the journal at the HTTP, management service and on-disk boundaries."""
from copy import deepcopy
import http.client
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import backend
import change_history as journal
import codex_guard
import server
import slots


class ChangeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = self.root / 'slots.json'
        self.enterContext(patch.dict(os.environ, HG_SLOTS_FILE=str(self.catalog)))
        self.enterContext(patch.multiple(backend, DATA=self.root, HOME=self.root))
        self.enterContext(patch.object(backend, 'management', side_effect=self.gateway))
        self.cred = {'name': 'private@example.org.json', 'access_token': 'private-credential',
                     'priority': 5, 'weight': 0}
        self.aid = backend.opaque(self.cred['name'])
        self.config = {
            'routing': {'strategy': 'round-robin', 'retry': {'request-retry': 3}},
            'api-keys': {'claude': [
                {'name': 'edge', 'headers': {'Authorization': 'Bearer private-header'},
                 'base-url': 'https://example.org/private-address',
                 'keys': [{'api-key': 'private-key-one', 'weight': 0, 'auth_index': 'idx'},
                          {'api-key': 'private-key-two', 'weight': 3, 'future': 7},
                          {'api-key': 'private-key-three'}]},
                {'name': 'another', 'keys': [{'api-key': 'private-key-four'}]},
            ]},
        }
        self.writes = []
        self.on_write = None
        self.on_readback = None

    def gateway(self, path, payload=None, *, method=None, with_etag=False, etag=None):
        if method is None:
            if self.on_readback and self.writes:
                self.on_readback()
            if path == '/credentials':
                return {'files': [deepcopy(self.cred)]}
            self.assertEqual(path, '/config')
            value = deepcopy(self.config)
            return (value, '"etag"') if with_etag else value
        if self.on_write:
            self.on_write()
        self.writes.append((path, payload, etag))
        if path == '/credentials/fields':
            self.assertEqual(method, 'PATCH')
            self.assertEqual(payload['name'], self.cred['name'])
            if 'fields_revision' in self.cred:
                self.assertEqual(etag, '"' + self.cred['fields_revision'] + '"')
                self.cred['fields_revision'] = str(len(self.writes)) * 64
            self.cred.update(payload)
        elif path == '/config/api-keys/claude':
            self.assertEqual((method, etag), ('PUT', '"etag"'))
            self.config['api-keys']['claude'] = deepcopy(payload)
        else:
            self.assertEqual((path, method, etag), ('/config', 'PATCH', '"etag"'))
            for section, values in payload.items():
                self.config.setdefault(section, {}).update(values)
        return {'status': 'ok'}

    def items(self):
        return journal.history()['items']

    def revert(self, item):
        return journal.apply(journal.REVERT, {'id': item['id']})

    def conflict(self, item):
        count = len(self.writes)
        with self.assertRaises(backend.Rejected) as exc:
            self.revert(item)
        self.assertEqual(exc.exception.status, 409)
        self.assertEqual(count, len(self.writes))

    def target(self):
        channel = backend.extract_model_governance(self.config)['channels'][0]
        return dict(provider='claude', orig_provider='claude', orig_name=channel['name'],
                    index=0, revision=channel['revision'])

    def assert_private(self):
        for value in ('private-', 'example.org', 'Authorization', 'Bearer', 'sk-hidden', 'access_token'):
            self.assertNotIn(value, json.dumps(self.items()))
            self.assertNotIn(value.encode(), (self.root / 'preferences.sqlite').read_bytes())

    def test_routing_preserves_other_edits_and_rejects_replay_or_injection(self):
        data = {'request_retry': 0, 'session_affinity': True,
                'strategy': 'fill-first', 'codex_stream_bootstrap_buffering': True}
        journal.apply(journal.ROUTING, data)
        item, = self.items()
        self.assertEqual(set(item), {'id', 'at', 'action', 'target', 'reason', 'reversible', 'changes'})
        self.assertGreater(item['at'], 10**12)
        self.assertTrue(item['reversible'])
        self.assertEqual(item['reason'], '')
        self.assertIn({'field': '请求重试次数', 'before': '3', 'after': '0'}, item['changes'])
        for injected in ({'id': item['id'], 'strategy': 'round-robin'}, {'id': ['bad']}, {}):
            with self.assertRaises(backend.Rejected) as exc:
                journal.apply(journal.REVERT, injected)
            self.assertEqual(exc.exception.status, 400)
        self.assertEqual(len(self.writes), 1)
        self.config['routing']['force-model-prefix'] = True
        self.assertEqual(self.revert(item), {'status': 'ok'})
        live = backend.extract_routing(self.config)
        self.assertTrue(live['force_model_prefix'])
        self.assertFalse(live['session_affinity'])
        self.assertEqual(live['request_retry'], 3)
        self.assertEqual(live['strategy'], 'round-robin')
        self.assertFalse(live['codex_stream_bootstrap_buffering'])
        self.assertEqual(self.items()[1]['reason'], '已回退')
        self.assertTrue(self.items()[0]['action'].startswith('回退'))
        for row in self.items():
            self.assertFalse(row['reversible'])
            self.conflict(row)

    def test_codex_guard_limits_through_the_gateway_and_is_journaled(self):
        self.cred['fields_revision'] = 'a' * 64
        base = {'provider': 'codex', 'kind': 'oauth', 'enabled': True, 'health': 'ok', 'excluded_models': []}
        snap = {'config_available': True, 'model_governance': {'excluded_models': {'codex': ['gpt-image-2']}},
                'accounts': [{**base, 'id': self.aid}, {**base, 'id': 'other'}]}
        now = int(time.time() * 1000)
        swapped = {'http_status': 200, 'verdict': 'mismatch', 'best_model': 'gpt-5.6-luna',
                   'safety_buffering_enabled': False, 'observed_at_ms': now}
        quality = {'other': {'last_fingerprint_probe': {**swapped, 'verdict': 'match', 'safety_buffering_enabled': True}}}
        limited = codex_guard.TEXT_PATTERNS + ['gpt-image-2']
        with patch.object(server, '_raw_snapshot', return_value=snap), \
                patch.object(server.codex_quality, 'build_codex_quality', return_value={'accounts': quality}), \
                patch.object(server.codex_quality, 'probe_codex_account', return_value={'probe': swapped}), \
                patch.object(codex_guard, 'CONFIRM_DELAY_SEC', 0), \
                patch.object(codex_guard, 'STATE_PATH', self.root / 'guard.json'):
            self.assertEqual(server.auto_codex_guard_once(), [(self.aid, 'limited')])
        self.assertEqual(self.cred['excluded_models'], limited)
        item, = self.items()
        self.assertEqual([c['field'] for c in item['changes']], ['排除模型'])
        self.assertEqual(item['reason'], '仅支持回退账号优先级和权重')
        self.assert_private()

    def test_external_edit_invalidates_history_even_if_value_later_matches(self):
        journal.apply(journal.ROUTING, {'request_retry': 2})
        item, = self.items()
        self.config['routing']['retry']['request-retry'] = 5
        self.conflict(item)
        self.config['routing']['retry']['request-retry'] = 2
        self.conflict(item)
        self.assertFalse(self.items()[0]['reversible'])

    def test_limit_and_supersession_survive_reopening_database(self):
        with patch.object(journal, 'LIMIT', 3), patch.object(journal.time, 'time', return_value=800):
            for i in range(5):
                journal.apply(journal.ROUTING, {'request_retry': i})
                if not i:
                    first = self.items()[0]
        self.assertEqual([r['reversible'] for r in self.items()], [True, False, False])
        self.assertEqual([r['changes'][0]['after'] for r in self.items()], ['4', '3', '2'])
        self.conflict(first)

    def test_failed_prewrite_aborts_before_mutation(self):
        with patch.object(backend, 'preferences_db', side_effect=sqlite3.OperationalError('full')):
            with self.assertRaises(backend.Rejected) as exc:
                journal.apply(journal.ROUTING, {'strategy': 'fill-first'})
            self.assertEqual(exc.exception.status, 503)
            with self.assertRaises(backend.Rejected):
                journal.apply(journal.SLOT, {'id': 'new-slot', 'model': 'sol'})
        self.assertFalse(self.catalog.exists())
        self.assertEqual(self.writes, [])
        self.assertEqual(self.items(), [])

    def test_failed_finalize_leaves_pending_not_a_replayable_inverse(self):
        self.assertFalse(self.items())
        with backend.preferences_db() as db:
            db.execute("""CREATE TRIGGER fail_finalize BEFORE UPDATE OF undo ON config_changes
                          WHEN NEW.undo IS NOT NULL BEGIN SELECT RAISE(ABORT, 'full'); END""")
        with self.assertRaises(backend.Rejected) as exc:
            journal.apply(journal.ROUTING, {'request_retry': 9})
        self.assertEqual(exc.exception.status, 502)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.config['routing']['retry']['request-retry'], 9)
        self.assertIn('未确认', self.items()[0]['reason'])
        self.conflict(self.items()[0])

    def test_nonconditional_config_and_invalid_requests_never_get_journal_entries(self):
        for etag in (None, '*', 'W/"weak"', '"a", "b"'):
            with patch.object(backend, 'management', return_value=(self.config, etag)) as api:
                with self.assertRaises(backend.Rejected):
                    journal.apply(journal.ROUTING, {'request_retry': 1})
                api.assert_called_once_with('/config', with_etag=True)
        with self.assertRaises(backend.Rejected):
            journal.apply(journal.CHANNEL, {**self.target(), 'key_weights': {'1': None}, 'restore_defaults': True})
        with self.assertRaises(backend.Rejected):
            journal.apply(journal.ACCOUNT, {'id': self.aid, 'priority': 8, 'expected': {'priority': 0}})
        self.assertFalse(self.items())
        self.assertFalse(self.writes)

    def test_pending_is_durable_before_write_and_interruption_cannot_replay(self):
        journal.apply(journal.ROUTING, {'request_retry': 8})
        original = self.items()[0]

        def interrupt():
            pending, old = self.items()
            self.assertFalse(old['reversible'])
            self.assertFalse(pending['reversible'])
            self.assertIn('未确认', pending['reason'])
            raise backend.Rejected('private-error', 502)

        self.on_write = interrupt
        with self.assertRaises(backend.Rejected):
            self.revert(original)
        self.conflict(original)
        self.conflict(self.items()[0])
        self.assert_private()

    def test_postwrite_mismatch_and_read_failure_are_not_success(self):
        def drift():
            self.config['routing']['strategy'] = 'weighted-round-robin'
        self.on_readback = drift
        with self.assertRaises(backend.Rejected) as exc:
            journal.apply(journal.ROUTING, {'strategy': 'fill-first'})
        self.assertEqual(exc.exception.status, 409)
        self.conflict(self.items()[0])
        self.assertEqual(len(self.writes), 1)
        self.writes.clear()

        def unavailable():
            raise OSError('private-error')
        self.on_readback = unavailable
        with self.assertRaises(backend.Rejected) as exc:
            journal.apply(journal.ROUTING, {'request_retry': 7})
        self.assertEqual(exc.exception.status, 502)
        self.assertEqual(len(self.writes), 1)
        self.conflict(self.items()[0])
        self.assert_private()

    def test_account_is_single_and_requires_gateway_conditional_support(self):
        journal.apply(journal.ACCOUNT, {'id': self.aid, 'weight': 4, 'priority': 7})
        row, = self.items()
        self.assertIn('版本校验', row['reason'])
        self.conflict(row)
        self.assertEqual(self.writes[0][1], {'name': self.cred['name'], 'weight': 4, 'priority': 7})
        self.cred['fields_revision'] = 'a' * 64
        journal.apply(journal.ACCOUNT, {'id': self.aid, 'weight': 0, 'priority': -1})
        self.revert(self.items()[0])
        self.assertEqual((self.cred['priority'], self.cred['weight']), (7, 4))
        self.assertEqual(self.writes[-1][2], '"' + '2' * 64 + '"')
        self.assert_private()

    def test_account_replacement_or_mixed_sensitive_edit_not_restored(self):
        self.cred['fields_revision'] = 'a' * 64
        journal.apply(journal.ACCOUNT, {'id': self.aid, 'weight': 6})
        self.cred['fields_revision'] = 'b' * 64
        self.conflict(self.items()[0])
        journal.apply(journal.ACCOUNT, {'id': self.aid, 'prefix': 'private-prefix',
                                        'proxy_url': 'http://private-user:private-pass@localhost:8080',
                                        'excluded_models': ['private-model'], 'priority': 0})
        self.conflict(self.items()[0])
        self.assert_private()

    def test_account_missing_weight_only_restored_with_guard(self):
        self.cred.pop('weight')
        self.cred['fields_revision'] = 'a' * 64
        journal.apply(journal.ACCOUNT, {'id': self.aid, 'weight': 0})
        self.revert(self.items()[0])
        self.assertIsNone(self.writes[-1][1]['weight'])
        self.assertIsNotNone(self.writes[-1][2])
        journal.apply(journal.ACCOUNT, {'id': self.aid, 'weight': None, 'restore_defaults': True})
        self.assertEqual(self.writes[-1][1]['weight'], 1)

    def test_channel_reverts_each_weight_and_missing_default_without_touching_secrets(self):
        journal.apply(journal.CHANNEL, {**self.target(), 'priority': 8, 'key_weights': {'0': 2, '1': 0, '2': 6}})
        item, = self.items()
        self.assertTrue(item['reversible'])
        self.assertIn({'field': 'Key 1 权重', 'before': '0', 'after': '2'}, item['changes'])
        self.assertIn({'field': 'Key 3 权重', 'before': '默认', 'after': '6'}, item['changes'])
        groups = self.config['api-keys']['claude']
        groups[1]['priority'] = 33
        self.revert(item)
        group, other = self.config['api-keys']['claude']
        self.assertNotIn('priority', group)
        self.assertEqual(group['keys'][0], {'api-key': 'private-key-one', 'weight': 0})
        self.assertEqual(group['keys'][1], {'api-key': 'private-key-two', 'weight': 3, 'future': 7})
        self.assertNotIn('weight', group['keys'][2])
        self.assertEqual(other['priority'], 33)
        self.assert_private()

    def test_key_rotation_or_reorder_or_external_header_change_blocks_revert(self):
        for change in ('rotate', 'reorder', 'header', 'move'):
            with self.subTest(change=change):
                original = deepcopy(self.config)
                journal.apply(journal.CHANNEL, {**self.target(), 'key_weights': {'0': 2}})
                groups = self.config['api-keys']['claude']
                if change == 'rotate':
                    groups[0]['keys'][1]['api-key'] = 'private-rotated'
                if change == 'reorder':
                    groups[0]['keys'].reverse()
                if change == 'header':
                    groups[0]['headers']['Authorization'] = 'private-new'
                if change == 'move':
                    groups.reverse()
                self.conflict(self.items()[0])
                self.config = original
        self.assert_private()

    def test_channel_create_sensitive_edit_and_delete_are_summary_only(self):
        journal.apply(journal.CHANNEL, {'name': 'private-new', 'provider': 'claude', 'keys': ['private-new']})
        journal.apply(journal.CHANNEL, {**self.target(), 'priority': 20,
                                       'headers': {'X-Tag': 'private-header-new'},
                                       'key_weights': {'0': 9},
                                       'keys': ['private-new-2'], 'keep_key_indexes': [0, 1]})
        journal.apply(journal.DELETE_CHANNEL, self.target())
        self.assertEqual([row['action'] for row in self.items()], ['删除渠道', '修改渠道', '新增渠道'])
        self.assertIn({'field': 'Key 1 权重', 'before': '0', 'after': '9'}, self.items()[1]['changes'])
        for row in self.items():
            self.assertTrue(row['reason'])
            self.conflict(row)
        self.assert_private()

    def test_slot_promote_and_revert_use_final_normalized_order_and_fresh_revision(self):
        row = journal.apply(journal.SLOT, {'id': 'test-slot', 'model': 'alpha', 'fallbacks': ['beta', 'gamma'],
                                          'label': 'private-label'})['slot']
        self.conflict(self.items()[0])
        saved = journal.apply(journal.SLOT, {**row, 'model': 'gamma'})['slot']
        item = self.items()[0]
        self.assertIn({'field': '备用模型', 'before': 'beta、gamma', 'after': 'beta、alpha'}, item['changes'])
        self.revert(item)
        live = slots.load_catalog()['slots'][row['id']]
        self.assertEqual((live['model'], live['fallbacks']), ('alpha', ['beta', 'gamma']))
        self.assertGreater(live['updated_at'], saved['updated_at'])
        journal.apply(journal.DELETE_SLOT, {'id': row['id'], 'revision': slots._revision(live)})
        self.assertEqual(self.items()[0]['action'], '删除槽位')
        self.conflict(self.items()[0])
        self.assert_private()

    def test_slot_revision_includes_external_fields_and_file_race_does_not_clobber(self):
        one = slots.save_slot({'id': 'custom', 'model': 'alpha'})['slot']
        journal.apply(journal.SLOT, {**one, 'model': 'beta'})
        catalog = slots.load_catalog()
        catalog['slots'][one['id']]['label'] = 'private-external'
        self.catalog.write_text(json.dumps(catalog))
        self.conflict(self.items()[0])
        self.assertEqual(slots.load_catalog(), catalog)
        updated = catalog['slots'][one['id']]
        journal.apply(journal.SLOT, {**updated, 'model': 'gamma', 'revision': slots._revision(updated)})
        self.assertTrue(self.items()[0]['reversible'])
        external = slots.load_catalog()
        external['slots'][one['id']]['model'] = 'external'
        with patch.object(slots.os, 'fsync', side_effect=lambda fd: self.catalog.write_text(json.dumps(external))):
            self.conflict(self.items()[0])
        self.assertEqual(slots.load_catalog(), external)
        self.assert_private()

    def test_slot_private_fields_and_last_fallback_protection(self):
        original = slots.save_slot({'id': 'custom', 'model': 'alpha'})['slot']
        saved = journal.apply(journal.SLOT, {**original, 'fallbacks': ['beta']})['slot']
        self.assertIn('最后一个', self.items()[0]['reason'])
        self.conflict(self.items()[0])
        journal.apply(journal.SLOT, {**saved, 'model': 'sk-hidden-value', 'label': 'private-label'})
        self.conflict(self.items()[0])
        self.assert_private()

    def test_http_auth_csrf_and_serialization(self):
        httpd = server.Server(('127.0.0.1', 0), server.Handler)
        self.addCleanup(httpd.server_close)
        self.enterContext(patch.multiple(server, ORIGIN=f'http://127.0.0.1:{httpd.server_port}',
                                         SESSION_DB=self.root / 'sessions.sqlite', OAUTH={}))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        headers = {'Origin': server.ORIGIN, 'Content-Type': 'application/json'}

        def request(path, payload=None):
            con = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=3)
            try:
                con.request('GET' if payload is None else 'POST', path,
                            None if payload is None else json.dumps(payload), headers)
                response = con.getresponse()
                return response.status, json.loads(response.read())
            finally:
                con.close()

        self.assertEqual(request('/api/changes')[0], 401)
        self.assertEqual(request(journal.REVERT, {'id': 'x'})[0], 401)
        token = server.session_create()
        headers['Cookie'] = f'{server.COOKIE}={token}'
        self.assertEqual(request(journal.REVERT, {'id': 'x'})[0], 403)
        self.assertEqual(request('/api/changes'), (200, {'items': []}))
        headers['X-HG-CSRF'] = server.session_load(token)['csrf']
        self.on_write = lambda: self.assertTrue(server.MUTATION.locked())
        self.assertEqual(request(journal.ROUTING, {'request_retry': 1})[0], 200)
        payload = {'id': request('/api/changes')[1]['items'][0]['id']}
        self.assertEqual(request(journal.REVERT, payload), (200, {'status': 'ok'}))
        self.assertEqual(request(journal.REVERT, payload)[0], 409)
        self.assertEqual(len(self.writes), 2)
