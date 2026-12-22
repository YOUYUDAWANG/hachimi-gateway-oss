import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import backend
import backup
import estimator
import insights
import prices


class InsightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patches = [
            patch.object(backend, 'DATA', self.root),
            patch.object(backend, 'HISTORY_DB', self.root / 'source.sqlite'),
            patch.dict('os.environ', {'HGE_ESTIMATOR_DB': str(self.root / 'estimator.sqlite')}),
        ]
        for p in self.patches:
            p.start()
        self.db = sqlite3.connect(backend.HISTORY_DB)
        columns = [x.strip() for x in insights.FIELDS.replace('\n', '').split(',')]
        text = {
            'provider', 'model', 'requested_model', 'resolved_model', 'response_model',
            'reasoning_effort', 'service_tier', 'api_key_hash', 'auth_index',
            'auth_file_snapshot', 'auth_label_snapshot', 'auth_provider_snapshot', 'fail_summary',
        }
        self.db.execute(
            'CREATE TABLE usage_events ('
            + ','.join(c + (' TEXT' if c in text else ' INTEGER') for c in columns)
            + ', raw_json TEXT)'
        )
        prices.ensure_schema(self.db)
        self.db.execute(
            'INSERT INTO model_prices (model,prompt_per_1m,completion_per_1m,cache_per_1m,'
            'cache_read_per_1m,cache_creation_per_1m,prompt_configured,completion_configured,'
            'cache_read_configured,cache_creation_configured,source,updated_at_ms) '
            'VALUES ("test",1,2,.1,.1,1,1,1,1,1,"builtin",1000)'
        )
        now = int(time.time() * 1000)
        for i in range(6):
            row = {k: 0 for k in columns}
            row.update({k: '' for k in text})
            row.update(
                timestamp_ms=now - i * 1000,
                model='test',
                resolved_model='test',
                api_key_hash='raw-client-hash',
                auth_file_snapshot='secret-email@example.com.json',
                auth_label_snapshot='secret-email@example.com',
                latency_ms=i * 100,
                ttft_ms=i * 20,
                failed=int(i == 0),
                fail_status_code=429 if i == 0 else 200,
                fail_summary='[rate_limit] Upstream 429 Bearer sk-secret-123456789' if i == 0 else '',
                normalized_total_input_tokens=100,
                normalized_uncached_input_tokens=100,
                output_tokens=50,
                total_tokens=150,
                service_tier='auto',
            )
            self.db.execute(
                'INSERT INTO usage_events (' + ','.join(columns) + ',raw_json) VALUES ('
                + ','.join('?' for _ in range(len(columns) + 1)) + ')',
                [row[c] for c in columns] + ['DO-NOT-READ-PROMPTS'],
            )
        self.db.commit()
        insights.invalidate_cache()

    def tearDown(self):
        self.db.close()
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()
        insights.invalidate_cache()

    def test_aggregate_and_admin_unblinded_identity(self):
        result = insights.analytics(1)
        self.assertEqual(result['summary']['requests'], 6)
        self.assertEqual(result['summary']['failed'], 1)
        self.assertEqual(result['summary']['ttft_p95'], 100)
        self.assertAlmostEqual(result['summary']['estimated_usd'], 0.0012)
        serialized = json.dumps(result, ensure_ascii=False)
        for secret in ('DO-NOT-READ-PROMPTS', 'raw-client-hash', 'sk-secret-123456789'):
            self.assertNotIn(secret, serialized)
        # Authenticated admin sees full account email and can attach custom note.
        self.assertIn('secret-email@example.com', serialized)
        acct_id = result['accounts'][0]['id']
        with backend.preferences_db() as pdb:
            pdb.execute('INSERT INTO account_notes VALUES (?, ?)', (acct_id, '主力号'))
        insights.invalidate_cache()
        updated = insights.analytics(1)
        self.assertEqual(updated['accounts'][0]['label'], '主力号 (secret-email@example.com)')

    def test_filters_pagination_and_fail_summary(self):
        result = insights.view({'kind': ['events'], 'status': ['failed']})
        self.assertEqual(result['total'], 1)
        ev = result['events'][0]
        self.assertEqual(ev['error'], '限流')
        self.assertIn('[rate_limit] Upstream 429', ev['fail_summary'])
        self.assertNotIn('sk-secret-123456789', ev['fail_summary'])
        self.assertNotIn('events', insights.view({}))

    def test_cache_no_rescan(self):
        first = insights.analytics(1)
        with patch.object(insights, 'source', side_effect=AssertionError('rescan')):
            self.assertIs(insights.analytics(1), first)

    def test_row_cap(self):
        with patch.object(insights, 'MAX_ROWS', 3):
            result = insights.analytics(1)
            self.assertTrue(result['truncated'])
            self.assertEqual(result['summary']['requests'], 3)

    def test_alias_persisted_without_raw_key(self):
        aid = insights.analytics(1)['apps'][0]['id']
        insights.save_alias({'id': aid, 'name': 'My bot'})
        self.assertEqual(insights.analytics(1)['apps'][0]['label'], 'My bot')
        self.assertNotIn('raw-client-hash', (self.root / 'preferences.sqlite').read_bytes().decode(errors='ignore'))

    def test_deadline_readonly(self):
        with insights.source() as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('DELETE FROM usage_events')

    def test_tiered_pricing_regression_context_and_priority(self):
        # Regression: >272k input tokens and service_tier='priority' used to always return None!
        base = {
            'gpt-6.1-terra': {
                'prompt_per_1m': 2.5, 'completion_per_1m': 15.0,
                'cache_read_per_1m': 0.25, 'cache_creation_per_1m': 0.0,
                'prompt_configured': 1, 'completion_configured': 1,
                'cache_read_configured': 1, 'cache_creation_configured': 1,
            }
        }
        ctx_tiers = {
            'gpt-6.1-terra': [
                {
                    'threshold_tokens': 272000,
                    'prompt_per_1m': 5.0, 'completion_per_1m': 22.5,
                    'cache_read_per_1m': 0.5, 'cache_creation_per_1m': 0.0,
                    'prompt_configured': 1, 'completion_configured': 1,
                    'cache_read_configured': 1, 'cache_creation_configured': 1,
                },
                {
                    'threshold_tokens': 500000,
                    'prompt_per_1m': 10.0, 'completion_per_1m': 45.0,
                    'cache_read_per_1m': 1.0, 'cache_creation_per_1m': 0.0,
                    'prompt_configured': 1, 'completion_configured': 1,
                    'cache_read_configured': 1, 'cache_creation_configured': 1,
                },
            ]
        }
        svc_tiers = {
            ('gpt-6.1-terra', 'priority'): {
                'prompt_per_1m': 5.0, 'completion_per_1m': 30.0,
                'cache_read_per_1m': 0.5, 'cache_creation_per_1m': 0.0,
                'prompt_configured': 1, 'completion_configured': 1,
                'cache_read_configured': 1, 'cache_creation_configured': 1,
            }
        }
        row_over_272k = {
            'model': 'gpt-6.1-terra',
            'service_tier': 'default',
            'normalized_total_input_tokens': 300_000,
            'normalized_uncached_input_tokens': 200_000,
            'normalized_cache_read_tokens': 100_000,
            'normalized_cache_creation_tokens': 0,
            'output_tokens': 10_000,
        }
        # Expected at >272k tier: 0.2M * $5 + 0.1M * $0.5 + 0.01M * $22.5 = 1.0 + 0.05 + 0.225 = $1.275
        cost_272k = insights.estimated_cost(row_over_272k, base, ctx_tiers, svc_tiers)
        self.assertIsNotNone(cost_272k)
        self.assertAlmostEqual(cost_272k, 1.275)

        # Highest applicable threshold (>500k) selected when total_input = 600k:
        row_over_500k = {**row_over_272k, 'normalized_total_input_tokens': 600_000}
        cost_500k = insights.estimated_cost(row_over_500k, base, ctx_tiers, svc_tiers)
        self.assertAlmostEqual(cost_500k, 2.55)

        # Priority service_tier uses model_price_service_tiers:
        row_priority = {
            'model': 'gpt-6.1-terra',
            'service_tier': 'priority',
            'normalized_total_input_tokens': 100_000,
            'normalized_uncached_input_tokens': 100_000,
            'normalized_cache_read_tokens': 0,
            'normalized_cache_creation_tokens': 0,
            'output_tokens': 10_000,
        }
        # Expected at priority: 0.1M * $5 + 0.01M * $30 = 0.5 + 0.3 = $0.8
        cost_prio = insights.estimated_cost(row_priority, base, ctx_tiers, svc_tiers)
        self.assertIsNotNone(cost_prio)
        self.assertAlmostEqual(cost_prio, 0.8)

        # Unconfigured model or unconfigured priority tier still safely returns None:
        self.assertIsNone(insights.estimated_cost({'model': 'unknown'}, {}, {}))
        self.assertIsNone(insights.estimated_cost({'model': 'test', 'service_tier': 'priority'}, {'test': {}}, {}))

    def test_30_days_and_unpriced_models(self):
        columns = [x.strip() for x in insights.FIELDS.replace('\n', '').split(',')]
        now = int(time.time() * 1000)
        row = {k: 0 for k in columns}
        row.update(
            timestamp_ms=now - 20 * 86400 * 1000,
            provider='codex',
            model='mystery-new-model',
            resolved_model='mystery-new-model',
            api_key_hash='h2',
            auth_file_snapshot='a.json',
            auth_label_snapshot='a@example.com',
            service_tier='auto',
            normalized_total_input_tokens=1000,
            normalized_uncached_input_tokens=1000,
            output_tokens=200,
            total_tokens=1200,
            fail_summary='',
        )
        self.db.execute(
            'INSERT INTO usage_events (' + ','.join(columns) + ') VALUES (' + ','.join('?' for _ in columns) + ')',
            [row[c] for c in columns],
        )
        self.db.commit()
        res_30 = insights.analytics(30)
        self.assertEqual(res_30['days'], 30)
        self.assertEqual(res_30['summary']['requests'], 7)
        self.assertIn('mystery-new-model', res_30['summary']['unpriced_models'])

    def test_prices_save_and_sync_preserves_manual(self):
        # Save manual override with context tier
        prices.save_price({
            'model': 'gpt-6.1-terra',
            'prompt_per_1m': 99.0,
            'completion_per_1m': 199.0,
            'context_tiers': [{'threshold_tokens': 272000, 'prompt_per_1m': 150.0, 'completion_per_1m': 300.0}],
        })
        # Create local estimator DB with a model price
        est_db = sqlite3.connect(self.root / 'estimator.sqlite')
        est_db.execute(
            'CREATE TABLE model_prices (model TEXT PRIMARY KEY, input REAL, output REAL, cache_read REAL, cache_write REAL, long_input REAL, long_output REAL, fast_input REAL, fast_output REAL)'
        )
        est_db.execute('INSERT INTO model_prices VALUES ("gpt-6.1-sol", 5.5, 27.5, 0.55, 0, 11.0, 40.0, 11.0, 55.0)')
        est_db.commit()
        est_db.close()

        def fake_fetch(url, timeout=6):
            if 'models.dev' in url:
                return {'openai': {'models': {'gpt-4o-mini': {'cost': {'input': 0.15, 'output': 0.6}}}}}
            return {}

        sync_res = prices.sync_prices(fetcher=fake_fetch)
        self.assertEqual(sync_res['status'], 'ok')
        self.assertEqual(sync_res['skipped_manual'], 1)
        self.assertIn('estimator', sync_res['sources'])
        self.assertIn('models.dev', sync_res['sources'])

        catalog = {p['model']: p for p in prices.list_prices()['prices']}
        # Manual price was NOT overwritten:
        self.assertEqual(catalog['gpt-6.1-terra']['source'], 'manual')
        self.assertEqual(catalog['gpt-6.1-terra']['prompt_per_1m'], 99.0)
        # Estimator & builtin models present:
        self.assertEqual(catalog['gpt-6.1-sol']['source'], 'estimator')
        self.assertEqual(catalog['gpt-6.1-sol']['prompt_per_1m'], 5.5)
        self.assertEqual(len(catalog['gpt-6.1-sol']['service_tiers']), 1)
        self.assertIn('gpt-image-2.6', catalog)
        self.assertIn('gemini-4-argon', catalog)
        self.assertIn('claude-opus-5-5', catalog)

    def test_estimator_readonly_adapter(self):
        # Missing DB degrades gracefully
        self.assertEqual(estimator.read_estimator([]), {'available': False})

        now_sec = int(time.time())
        est_path = self.root / 'estimator.sqlite'
        conn = sqlite3.connect(est_path)
        conn.executescript('''
            CREATE TABLE weight_fits (id INTEGER PRIMARY KEY, fitted_at INTEGER, fit_json TEXT);
            CREATE TABLE model_prices (model TEXT PRIMARY KEY, input REAL, output REAL);
            CREATE TABLE online_cycle_scales (account TEXT, window TEXT, cycle_id INTEGER, log_scale REAL, precision REAL, updated_at INTEGER);
            CREATE TABLE quota_cycles (account TEXT, ended_at INTEGER, close_reason TEXT, peak_used_percent REAL);
            CREATE TABLE usage_events (account TEXT, requested_at INTEGER, total_tokens INTEGER, cost_usd REAL, quota_scope TEXT);
        ''')
        conn.execute('INSERT INTO weight_fits VALUES (1, ?, ?)', (now_sec, json.dumps({'reference_model': 'gpt-6-astra', 'reference_input_credits': 250.0})))
        conn.execute('INSERT INTO model_prices VALUES ("gpt-6-astra", 10.0, 50.0)')
        conn.execute('INSERT INTO online_cycle_scales VALUES ("team@example.com", "five_hour", 1, 3.912023, 36.0, ?)', (now_sec,))
        conn.execute('INSERT INTO quota_cycles VALUES ("team@example.com", ?, "observed_reset", 62.5)', (now_sec - 100,))
        conn.execute('INSERT INTO usage_events VALUES ("team@example.com", ?, 50000, 1.25, "main")', (now_sec - 60,))
        conn.execute('INSERT INTO usage_events VALUES ("team@example.com", ?, 8000, 0.40, "image")', (now_sec - 30,))
        conn.commit()
        conn.close()

        acct_id = backend.opaque('codex-team.json')
        est = estimator.read_estimator([{'id': acct_id, 'name': 'codex-team.json', 'email': 'team@example.com', 'label': 'team@example.com'}])
        self.assertTrue(est['available'])
        self.assertAlmostEqual(est['accounts'][acct_id]['windows']['five_hour']['full_usd'], 50.0, places=1)
        self.assertEqual(est['accounts'][acct_id]['wasted_avg_pct'], 37.5)
        self.assertTrue(est['image_isolation']['enabled'])
        self.assertEqual(est['image_isolation']['image_requests'], 1)
        self.assertAlmostEqual(est['image_isolation']['main_cost_usd'], 1.25)

    def test_sql_backup(self):
        out = self.root / 'copy.sqlite'
        backup.copy_db(backend.HISTORY_DB, out)
        with insights.database(out) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM usage_events').fetchone()[0], 6)
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)

    def test_invalid_parameters(self):
        with self.assertRaises(backend.Rejected):
            insights.analytics(365)
        with self.assertRaises(backend.Rejected):
            insights.view({'kind': ['events'], 'status': ['everything']})


if __name__ == '__main__':
    unittest.main()
