import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import backend
import insights


class ImpactTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(backend, 'DATA', root))
        self.enterContext(patch.object(backend, 'HISTORY_DB', root / 'history.sqlite'))
        self.enterContext(patch.object(insights.time, 'time', return_value=100000))
        self.db = sqlite3.connect(backend.HISTORY_DB)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TABLE usage_events(
            timestamp_ms INTEGER, model TEXT, requested_model TEXT, resolved_model TEXT,
            api_key_hash TEXT, failed INTEGER, user_agent TEXT, raw_json TEXT, auth_index TEXT)''')
        insights.invalidate_cache()
        self.addCleanup(insights.invalidate_cache)

    def event(self, request, actual, age=1, failed=0, ua='', key='private-hash'):
        with self.db:
            self.db.execute(
                'INSERT INTO usage_events VALUES (?,?,?,?,?,?,?,?,?)',
                (100000000 - age, request or 'display-only', request, actual, key,
                 failed, ua, 'private-body', 'account-index'),
            )

    def impact(self):
        return insights.view({'kind': ['impact']})

    def test_only_observed_routes_exact_names_and_bounded_time_range(self):
        with insights.local() as db:
            db.execute('INSERT INTO aliases VALUES (?,?)', (insights.opaque('app:private-hash'), '我的应用'))
        self.event('slot/deleted', 'studio/m', failed=1)
        self.event('alias', 'studio/m', ua='hg-tag:studioX:story | private-agent')
        self.event('studio/m', 'studio/m', ua='Claude-Code private-agent')
        self.event(None, 'studio/m')
        self.event('slot/now', 'm')
        self.event('slot/now', None)
        self.event('slot/now', 'slot/now')
        self.event('slot/now', 'm', age=86400001)
        self.event('slot/now', 'm', age=-1)
        with patch.object(insights, 'analytics', side_effect=AssertionError('full analytics')):
            data = self.impact()
        self.assertEqual((data['scanned'], data['unresolved']), (7, 2))
        first, second = data['models']
        self.assertEqual((first['model'], first['requests'], first['failed'], first['unknown']), ('studio/m', 4, 1, 1))
        self.assertEqual(first['slots'], [{'label': 'slot/deleted', 'requests': 1}])
        self.assertEqual({r['label'] for r in first['direct']}, {'studioX · story', '我的应用'})
        self.assertEqual((second['model'], second['requests']), ('m', 1))
        self.assertNotIn('private-', json.dumps(data))
        with patch.object(insights, 'source', side_effect=AssertionError('rescan')):
            self.assertIs(data, self.impact())
        with self.assertRaises(backend.Rejected):
            insights.view({'kind': ['impact'], 'days': ['7']})

    def test_report_truncation_without_losing_group_totals(self):
        for i in range(5):
            self.event('slot/' + str(i), 'a' if i < 3 else 'b', age=i)
        with patch.multiple(insights, IMPACT_ROWS=4, IMPACT_MODELS=1, IMPACT_SOURCES=2):
            data = self.impact()
        self.assertTrue(data['truncated'])
        self.assertEqual(data['omitted_models'], 1)
        self.assertEqual(data['models'][0]['slots_count'], 3)
        self.assertEqual(len(data['models'][0]['slots']), 2)

    def test_timeout_is_not_cached_as_zero(self):
        self.event('m', 'm')
        with patch.object(insights.time, 'monotonic', side_effect=[0, 0, 3]):
            with self.assertRaises(backend.Rejected):
                self.impact()
        self.assertEqual(self.impact()['scanned'], 1)

    def test_old_schema_never_implies_direct_call(self):
        self.db.execute('ALTER TABLE usage_events RENAME TO old_events')
        self.db.execute('CREATE TABLE usage_events(timestamp_ms INTEGER, model TEXT, resolved_model TEXT)')
        self.db.execute("INSERT INTO usage_events VALUES(99999999, 'm', 'm')")
        self.db.commit()
        row = self.impact()['models'][0]
        self.assertEqual((row['unknown'], row['direct_count'], row['slots_count']), (1, 0, 0))

    def test_account_and_resolved_filter_keep_slot_calls(self):
        self.event('slot/old', 'm', failed=1)
        self.event('m', 'm')
        self.event('slot/old', 'other', failed=1)
        params = {'kind': ['events'], 'account': [insights.opaque('auth:account-index')], 'resolved': ['m']}
        self.assertEqual(insights.view(params)['total'], 2)
        row, = insights.view({**params, 'status': ['failed']})['events']
        self.assertEqual(row['requested_model'], 'slot/old')
        self.assertIsNone(row['decision'])
        self.assertEqual(insights.view({**params, 'account': ['other']})['total'], 0)
