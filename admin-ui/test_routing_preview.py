import unittest
from unittest.mock import patch

import backend
import routing_preview


class PreviewTest(unittest.TestCase):
    def setUp(self):
        self.group = {'name': 'multi', 'keys': [
            {'auth_index': 'a1', 'api-key': 'private-a'},
            {'auth_index': 'a2', 'api-key': 'private-b'},
        ]}
        self.cfg = {'api-keys': {'codex': [self.group]}}
        self.a, self.b = [backend._api_key_account_id('codex', self.group, k) for k in self.group['keys']]
        self.live = [{'auth_index': 'c1', 'name': 'oauth.json'}]
        self.calls = []
        manager = patch.object(backend, 'management', self.manage)
        manager.start()
        self.addCleanup(manager.stop)

    def manage(self, path, payload=None, method=None):
        if path == '/config':
            return self.cfg
        if path == '/credentials':
            return {'files': self.live}
        self.assertEqual((path, method), ('/routing/preview', 'POST'))
        self.calls.append(payload)
        return {'model': 'm', 'candidates': [
            dict(auth_index=k, provider='codex', priority=5, weight=2, eligible=True,
                 selected=False, share=.5, reason='eligible', ignored='private-extra')
            for k in ['a1', 'a2', 'c1', 'unknown']
        ]}

    def test_group_tier_individual_weight_and_no_raw_identity(self):
        data = dict(model='m', websocket=True, strategy='weighted-round-robin',
                    pinned=backend.opaque('oauth.json'),
                    overrides=[dict(id=self.a, priority=5, weight=2), dict(id=self.b, simulate='cooldown')])
        result = routing_preview.preview(data)
        self.assertEqual(self.calls[0]['pinned_auth_index'], 'c1')
        self.assertEqual(self.calls[0]['overrides'], [
            dict(auth_index='a1', priority=5, weight=2),
            dict(auth_index='a2', priority=5, simulate='cooldown')])
        self.assertNotIn('private-', str(result))
        self.assertNotIn('auth_index', str(result))
        a, b, c, unmapped = result['candidates']
        self.assertEqual(a['channel'], b['channel'])
        self.assertEqual(b['key_index'], 1)
        self.assertEqual(c['id'], backend.opaque('oauth.json'))
        self.assertNotIn('id', unmapped)

    def test_unknown_colliding_or_invalid_edits_never_reach_selector(self):
        for edits in [[dict(id=self.a, priority=2), dict(id=self.b, priority=3)],
                      [dict(id=self.a, weight=True)], [dict(id='stale')], [dict(id=self.a, disabled=True)]]:
            with self.assertRaises(backend.Rejected):
                routing_preview.preview(dict(model='m', overrides=edits))
        self.live.append({'auth_index': 'a1', 'name': 'conflict.json'})
        with self.assertRaises(backend.Rejected):
            routing_preview.preview(dict(model='m', pinned=self.a))
        self.assertEqual(self.calls, [])
