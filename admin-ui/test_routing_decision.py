import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import backend
import collect_usage
import insights
import unified_usage
from test_unified_usage import _init_usage_db


DECISION = {
    'strategy': 'weighted-round-robin', 'priority': -2, 'weight': 3,
    'session_affinity': True, 'reason': 'account_switch', 'config_tag': '1234567890abcdef',
    'model_fallback': False, 'account_switch': True,
}


class RoutingDecisionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(backend, 'DATA', root))
        self.enterContext(patch.object(backend, 'HISTORY_DB', root / 'usage.sqlite'))
        self.enterContext(patch.object(backend, 'credentials', return_value=[
            {'name': 'oauth.json', 'auth_index': 'o', 'provider': 'codex'},
        ]))
        self.config = {'codex': [{'name': 'test', 'keys': [
            {'api-key': 'DO_NOT_STORE', 'auth_index': 'a'}, {'auth_index': 'b'},
        ]}]}
        self.management = self.enterContext(patch.object(backend, 'management', return_value=self.config))
        _init_usage_db(backend.HISTORY_DB)
        self.db = sqlite3.connect(backend.HISTORY_DB)
        self.addCleanup(self.db.close)
        insights.invalidate_cache()
        self.addCleanup(insights.invalidate_cache)
        self.now = int(time.time() * 1000)

    def event(self, number, idx='a', **fields):
        return dict(event_hash=str(number), timestamp_ms=self.now-number, model='m',
                    auth_index=idx, provider='codex', **fields)

    def test_no_backfill_migration_replay_and_stream(self):
        with self.db:
            collect_usage.persist(self.db, self.event(1), {})
        self.assertIsNone(insights.view({'kind': ['events']})['events'][0]['decision'])
        self.assertIsNone(unified_usage.unified_stream()['events'][0]['decision'])
        collect_usage.ensure_schema(self.db)
        collect_usage.ensure_schema(self.db)
        ev = self.event(2, decision={**DECISION, 'prompt': 'DROP', 'account': 'DROP'})
        with self.db:
            self.assertEqual(collect_usage.persist(self.db, ev, {}), 1)
            self.assertEqual(collect_usage.persist(self.db, self.event(2, decision={}), {}), 0)
            collect_usage.persist(self.db, self.event(3, decision_json='DROP', decision={'reason': 'DROP'}), {})
            collect_usage.persist(self.db, self.event(4), {})
        stored = self.db.execute('SELECT decision_json FROM usage_events ORDER BY id').fetchall()
        self.assertEqual([json.loads(s) if s else None for s, in stored], [None, DECISION, None, None])
        self.db.execute("UPDATE usage_events SET decision_json='malformed' WHERE id=4")
        self.db.commit()
        insights.invalidate_cache()
        unified_usage.ingest_batch({'device_id': 'test', 'events': [
            {'timestamp_ms': self.now-1000, 'origin': 'local', 'agent': 'cli',
             'model': 'local', 'input_tokens': 10, 'decision': DECISION},
        ]})
        history = insights.view({'kind': ['events']})['events']
        stream = unified_usage.unified_stream()['events']
        self.assertEqual([r['decision'] for r in history], [None, DECISION, None, None])
        self.assertEqual([r['decision'] for r in stream], [None, DECISION, None, None, None])
        self.assertEqual(stream[-1]['channel'], 'local')
        self.management.assert_not_called()

    def test_opaque_pool_ids_and_historical_filter_aliases(self):
        with self.db:
            for n, idx in enumerate(('a', 'b', 'o'), 1):
                collect_usage.persist(self.db, self.event(n, idx), {})
        collect_usage.ensure_schema(self.db)
        accounts = collect_usage.refresh_accounts(self.db)
        self.assertNotIn('DO_NOT_STORE', repr(accounts))
        pool = backend.api_accounts(self.config, notes={})
        ids = [a['id'] for a in pool] + [backend.opaque('oauth.json')]
        with self.db:
            for n, idx in enumerate(('a', 'b', 'o'), 4):
                collect_usage.persist(self.db, self.event(n, idx, decision=DECISION), accounts)
        self.assertNotIn('DO_NOT_STORE', '\n'.join(self.db.iterdump()))
        self.assertEqual([r['account_id'] for r in unified_usage.unified_stream()['events']], ids * 2)
        self.assertEqual({a['id'] for a in insights.view({})['accounts']}, set(ids))
        for i, idx in enumerate(('a', 'b', 'o')):
            for value in (ids[i], backend.opaque('auth:' + idx)):
                rows = insights.view({'kind': ['events'], 'account': [value]})['events']
                self.assertEqual({r['account_id'] for r in rows}, {ids[i]})
                self.assertEqual(len(rows), 1 if idx == 'o' and value != ids[i] else 2)
        self.management.assert_called_once_with('/config/api-keys')

    def test_ambiguous_alias_keeps_snapshot_and_never_merges_old_rows(self):
        collect_usage.ensure_schema(self.db)
        accounts = collect_usage.refresh_accounts(self.db)
        with self.db:
            collect_usage.persist(self.db, self.event(1), {})
            collect_usage.persist(self.db, self.event(2), accounts)
        self.config['codex'][0]['name'] = 'different'
        collect_usage.refresh_accounts(self.db)
        rows = insights.view({'kind': ['events']})['events']
        self.assertEqual([r['account_id'] for r in rows], [backend.opaque('auth:a'), accounts['a']['pool_id']])

    def test_duplicate_live_indexes_do_not_guess_a_pool_member(self):
        collect_usage.ensure_schema(self.db)
        self.config['codex'][0]['keys'].append({'api-key': 'different', 'auth_index': 'a'})
        accounts = collect_usage.refresh_accounts(self.db)
        self.assertNotIn('a', accounts)
        self.assertNotIn(backend.opaque('auth:a'), insights.pool_aliases(self.db))
        self.assertIn('b', accounts)

    def test_malformed_decisions_are_not_exposed(self):
        for key, bad in {'strategy': [], 'priority': True, 'weight': 2.5, 'config_tag': 'secret',
                         'model_fallback': '1', 'reason': 'guessed', 'account_switch': False}.items():
            self.assertIsNone(insights.safe_decision({**DECISION, key: bad}))
        self.assertIsNone(insights.safe_decision('[]'))
        self.assertIsNone(insights.safe_decision('x' * 5000))
