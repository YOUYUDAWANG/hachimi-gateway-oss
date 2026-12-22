"""Regression tests for the admin form / management API boundary."""
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

import backend


class ChannelSafetyTests(unittest.TestCase):
    def setUp(self):
        self.provider = 'openai-compatibility'
        self.group = {
            'name': '1', 'base-url': 'http://127.0.0.1:18095/v1', 'prefix': 'lab',
            'headers': {'Authorization': 'Bearer synthetic-secret', 'X-Tag': 'tag'},
            'models': [{'name': 'model', 'alias': 'alias', 'future': {'a': 1}}],
            'keys': [
                {'api-key': 'synthetic-first', 'weight': 0},
                {'api-key': 'synthetic-second', 'weight': 7, 'excluded-models': ['x'], 'unknown': 42},
                {'api-key': 'synthetic-third', 'proxy-url': 'direct'},
            ],
            'connection-pool': {'size': 3}, 'future': {'enabled': False},
        }
        self.other = {'name': 'other', 'keys': [{'api-key': 'synthetic-other'}]}
        self.cfg = {'api-keys': {self.provider: [self.group, self.other], 'claude': [deepcopy(self.group)]}}
        self.channel = backend.extract_model_governance(self.cfg)['channels'][0]
        self.target = {
            'provider': self.provider, 'orig_provider': self.provider, 'orig_name': self.channel['name'],
            'index': self.channel['index'], 'revision': self.channel['revision'],
        }

    def assert_rejected_without_write(self, operation, data, status=None):
        with patch.object(backend, 'management', return_value=(self.cfg, '"version"')) as api:
            with self.assertRaises(backend.Rejected) as caught:
                operation(data)
            if status:
                self.assertEqual(caught.exception.status, status)
            for call in api.call_args_list:
                self.assertEqual(call.args, ('/config',))
                self.assertNotIn('method', call.kwargs)

    def save(self, **changes):
        with patch.object(backend, 'management', side_effect=[(deepcopy(self.cfg), '"version"'), {}]) as api:
            backend.save_channel({**self.target, **changes})
        write = api.call_args
        self.assertEqual(write.args[0], '/config/api-keys/' + self.provider)
        self.assertEqual(write.kwargs, {'method': 'PUT', 'etag': '"version"'})
        self.assertEqual(write.args[1][1], self.other)
        return write.args[1][0]

    def test_priority_only_preserves_each_key_and_unknown_fields(self):
        self.assertNotIn('synthetic', json.dumps(self.channel))
        for legacy in ({}, {'weight': 1}, {'weight': None}, {'weight': 0}):
            with self.subTest(legacy=legacy):
                self.assertEqual(self.save(priority=10, **legacy), {**self.group, 'priority': 10})
        echoed = self.save(priority=10, headers=self.channel['headers'], models=self.channel['models'],
                           keep_key_indexes=[0, 1, 2], weight=1)
        self.assertEqual(echoed, {**self.group, 'priority': 10})

    def test_weights_use_original_indexes_and_new_keys_only_get_default(self):
        saved = self.save(keep_key_indexes=[0, 2], key_weights={'2': 3}, keys=['synthetic-new'], weight=9)
        self.assertEqual(saved['keys'], [
            self.group['keys'][0], {**self.group['keys'][2], 'weight': 3},
            {'api-key': 'synthetic-new', 'weight': 9},
        ])
        saved = self.save(key_weights={'0': 3, '1': 0})
        self.assertEqual(saved['keys'][1], {**self.group['keys'][1], 'weight': 0})
        self.assertEqual(saved['keys'][2], self.group['keys'][2])

    def test_ambiguous_or_masked_input_cannot_replace_secrets(self):
        for changes in (
            {'keep_key_indexes': [True]}, {'keep_key_indexes': [0, 0]}, {'keep_key_indexes': [-1]},
            {'keep_key_indexes': [0, 5]}, {'keep_key_indexes': []}, {'key_weights': {'3': 2}},
            {'keep_key_indexes': [0], 'key_weights': {'1': 3}}, {'key_weights': {'00': 1}},
            {'key_weights': {'0': False}}, {'key_weights': {'1': -1}}, {'key_weights': {'1': 1000001}},
            {'replace_keys': True, 'keys': ['synthetic-new']},
            {'keys': [self.channel['keys'][0]['masked_key']], 'keep_key_indexes': [1]},
            {'keys': ['[REDACTED]']}, {'keys': ['synthetic-first'], 'keep_key_indexes': [2]},
            {'headers': {'X-Different': self.channel['headers']['Authorization']}},
            {'headers': {'Authorization': 'different••••'}},
            {'headers': {'Authorization': 'new', 'authorization': 'other'}},
        ):
            with self.subTest(changes=changes):
                self.assert_rejected_without_write(backend.save_channel, {**self.target, **changes})

    def test_missing_or_mismatched_identity_never_falls_back_to_name_or_insert(self):
        invalid = [{k: v for k, v in self.target.items() if k != field}
                   for field in ('orig_provider', 'orig_name', 'index', 'revision')]
        invalid.extend({**self.target, **patch_data} for patch_data in (
            {'provider': 'claude'}, {'provider': 'claude', 'orig_provider': 'claude'},
            {'orig_name': 'other'}, {'index': True}, {'index': 1}, {'index': -1},
            {'index': 2}, {'index': '0'}, {'index': 1, 'orig_name': 'other'}, {'revision': 'stale'},
        ))
        for data in invalid:
            for operation in (backend.save_channel, backend.delete_channel):
                with self.subTest(operation=operation.__name__, data=data):
                    self.assert_rejected_without_write(operation, data, 409)
        self.assert_rejected_without_write(backend.delete_channel, {'provider': self.provider, 'index_or_name': '1'})

    def test_secret_rotation_reorder_and_other_config_edits_invalidate_form(self):
        initial = deepcopy(self.cfg)
        for change in ('key', 'header', 'reorder', 'routing'):
            self.cfg = deepcopy(initial)
            groups = self.cfg['api-keys'][self.provider]
            if change == 'key':
                groups[0]['keys'][1]['api-key'] = 'synthetic-rotated'
            elif change == 'header':
                groups[0]['headers']['Authorization'] = 'Bearer rotated'
            elif change == 'reorder':
                groups.reverse()
            else:
                self.cfg['routing'] = {'strategy': 'fill-first'}
            for operation in (backend.save_channel, backend.delete_channel):
                with self.subTest(change=change, operation=operation.__name__):
                    self.assert_rejected_without_write(operation, self.target, 409)

    def test_rename_and_delete_numeric_name_use_only_the_bound_row(self):
        self.assertEqual(self.save(name='renamed'), {**self.group, 'name': 'renamed'})
        with patch.object(backend, 'management', side_effect=[(self.cfg, '"v"'), {}]) as api:
            backend.delete_channel(self.target)
        api.assert_called_with('/config/api-keys/' + self.provider, [self.other], method='PUT', etag='"v"')

    def test_create_needs_no_original_and_cannot_overwrite(self):
        data = {'provider': 'claude', 'name': 'new', 'keys': ['new-synthetic'], 'weight': 2}
        with patch.object(backend, 'management', side_effect=[(self.cfg, '"v"'), {}]) as api:
            backend.save_channel(data)
        self.assertEqual(api.call_args.args[1], [self.group, {'name': 'new', 'keys': [
            {'api-key': 'new-synthetic', 'weight': 2}]}])
        self.assert_rejected_without_write(backend.save_channel, {**data, 'name': '1'}, 409)

    def test_missing_etag_or_concurrent_write_fails_closed(self):
        with patch.object(backend, 'management', return_value=(self.cfg, None)) as api:
            with self.assertRaises(backend.Rejected):
                backend.delete_channel(self.target)
            api.assert_called_once_with('/config', with_etag=True)
        response = io.BytesIO(json.dumps(self.cfg).encode())
        response.headers = {'ETag': '"live"'}
        conflict = urllib.error.HTTPError('local', 412, 'stale', {}, io.BytesIO(b'{}'))
        self.addCleanup(conflict.close)
        with patch.object(backend, '_auth_header', return_value='synthetic'), \
                patch('urllib.request.urlopen', side_effect=[response, conflict]) as http:
            with self.assertRaises(backend.Rejected) as caught:
                backend.save_channel({**self.target, 'priority': 4})
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(http.call_count, 2)
        self.assertEqual(http.call_args.args[0].get_header('If-match'), '"live"')


class FieldSafetyTests(unittest.TestCase):
    def test_unavailable_config_does_not_publish_default_routing_as_current(self):
        with tempfile.TemporaryDirectory() as home, \
                patch.multiple(backend, HOME=Path(home), DATA=Path(home), HISTORY_DB=Path(home) / 'usage.sqlite'), \
                patch('estimator.read_estimator', return_value={}), \
                patch.object(backend, 'management', side_effect=[
                    {'files': []}, backend.Rejected('不可用', 502), {},
                ]):
            backend.init_store()
            snapshot = backend.snapshot()
        self.assertFalse(snapshot['config_available'])
        self.assertIsNone(snapshot['routing'])

    def test_legacy_partial_patches_without_expected_still_work(self):
        with patch.object(backend, 'management', side_effect=[({}, '"v"'), {}]) as api:
            backend.save_routing({'request_retry': 2})
        api.assert_called_with('/config', {'routing': {'retry': {'request-retry': 2}}}, method='PATCH', etag='"v"')
        with tempfile.TemporaryDirectory() as home, patch.object(backend, 'HOME', Path(home)), \
                patch.object(backend, 'management', side_effect=[{'files': [{'name': 'test.json'}]}, {}]) as api:
            backend.patch_account_fields({'id': backend.opaque('test.json'), 'priority': 2})
        api.assert_called_with('/credentials/fields', {'name': 'test.json', 'priority': 2}, method='PATCH')

    def test_routing_expected_only_for_edited_fields_and_etag(self):
        cfg = {'routing': {'session-affinity': True, 'strategy': 'fill-first'}}
        data = {'session_affinity': False, 'expected': {'session_affinity': True}}
        with patch.object(backend, 'management', side_effect=[(cfg, '"v"'), {}]) as api:
            backend.save_routing(data)
        api.assert_called_with('/config', {'routing': {'session-affinity': False}}, method='PATCH', etag='"v"')
        for old in (False, 1):
            with patch.object(backend, 'management', return_value=(cfg, '"v"')) as api:
                with self.assertRaises(backend.Rejected) as caught:
                    backend.save_routing({**data, 'expected': {'session_affinity': old}})
                self.assertEqual(caught.exception.status, 409)
                api.assert_called_once_with('/config', with_etag=True)

    def test_account_compares_visible_live_and_disk_fields_without_forwarding_expected(self):
        cred = {'name': 'test.json', 'priority': 7}
        with tempfile.TemporaryDirectory() as home, patch.object(backend, 'HOME', Path(home)), \
                patch.object(backend, 'credentials', return_value=[cred]), patch.object(backend, 'management') as api:
            auth = Path(home) / '.cli-proxy-api'
            auth.mkdir()
            (auth / 'test.json').write_text(json.dumps({'priority': 1, 'weight': 0}))
            data = {'id': backend.opaque('test.json'), 'priority': 8, 'weight': 3}
            for expected in ({'priority': 1, 'weight': 0}, {'priority': 7, 'weight': None}, {'priority': 7}, None):
                with self.assertRaises(backend.Rejected) as caught:
                    backend.patch_account_fields({**data, 'expected': expected})
                if expected and 'weight' in expected:
                    self.assertEqual(caught.exception.status, 409)
                api.assert_not_called()
            backend.patch_account_fields({**data, 'expected': {'priority': 7, 'weight': 0}})
            api.assert_called_once_with('/credentials/fields', {'name': 'test.json', 'priority': 8, 'weight': 3},
                                        method='PATCH')

    def test_unavailable_and_unsupported_verify_are_not_reported_as_ready(self):
        for cred in ({'unavailable': True}, {'status': 'error'}, {'status': 'unavailable'}):
            self.assertEqual(backend.health_fields(cred)['health'], 'unavailable')
        self.assertEqual(backend.health_fields({'status': 'disabled', 'unavailable': True})['health'], 'disabled')
        cfg = {'claude': [{'name': 'test', 'keys': [{'api-key': 'synthetic', 'weight': 0}]}]}
        row = backend.api_accounts(cfg, notes={})[0]
        self.assertFalse(row['verify_supported'])
        self.assertFalse(row['enabled'])
        with patch.object(backend, 'credentials', return_value=[]), patch.object(backend, 'management', return_value=cfg) as api:
            with self.assertRaisesRegex(backend.Rejected, 'API Key.*不支持'):
                backend.verify_account({'id': row['id']})
            api.assert_called_once_with('/config/api-keys')
