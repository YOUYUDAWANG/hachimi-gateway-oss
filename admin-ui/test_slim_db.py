"""Unit tests for slim_db.py using synthetic bloated legacy CPAMP databases."""
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import backend
import slim_db


class SlimDbTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / 'usage.sqlite'
        self.patches = [
            patch.object(backend, 'DATA', self.root),
            patch.object(backend, 'HISTORY_DB', self.db_path),
        ]
        for p in self.patches:
            p.start()
        self._build_bloated_legacy_db()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def _build_bloated_legacy_db(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript('''
            CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_hash TEXT UNIQUE,
                timestamp_ms INTEGER,
                provider TEXT,
                model TEXT,
                normalized_total_input_tokens INTEGER,
                output_tokens INTEGER,
                total_tokens INTEGER,
                failed INTEGER,
                fail_status_code INTEGER,
                fail_summary TEXT,
                raw_json TEXT,
                fail_body TEXT
            );
            CREATE TABLE account_quota_observations (id INTEGER PRIMARY KEY, raw TEXT);
            CREATE TABLE account_quota_window_activations (id INTEGER PRIMARY KEY, raw TEXT);
            CREATE TABLE account_quota_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_key TEXT,
                provider TEXT,
                provider_window_id TEXT,
                window_kind TEXT,
                model_scope_key TEXT,
                remaining_percent REAL,
                used_percent REAL,
                cycle_start_ms INTEGER,
                cycle_end_ms INTEGER,
                plan_type TEXT,
                source TEXT,
                observed_at_ms INTEGER
            );
            CREATE TABLE account_quota_cycles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                window_id INTEGER,
                activation_id INTEGER,
                FOREIGN KEY(activation_id) REFERENCES account_quota_window_activations(id),
                FOREIGN KEY(window_id) REFERENCES account_quota_observations(id)
            );
            CREATE TABLE hge_header_observations (
                event_hash TEXT, account_id TEXT, window TEXT, scope TEXT,
                remaining REAL, reset_at INTEGER, observed_at INTEGER, plan TEXT,
                PRIMARY KEY(event_hash, window)
            );
            CREATE TABLE model_prices (model TEXT PRIMARY KEY, prompt_per_1m REAL, completion_per_1m REAL);
            CREATE TABLE model_price_context_tiers (model TEXT, threshold_tokens INTEGER, PRIMARY KEY(model, threshold_tokens));
            CREATE TABLE model_price_service_tiers (model TEXT, mode TEXT, service_tier TEXT, PRIMARY KEY(model, mode, service_tier));
            CREATE TABLE api_key_aliases (id TEXT PRIMARY KEY, alias TEXT);

            -- Legacy CPAMP zombie tables + FTS5 index
            CREATE TABLE usage_monitoring_event_projection_v1 (id INTEGER PRIMARY KEY, blob_text TEXT);
            CREATE TABLE usage_event_identity_ledger (id INTEGER PRIMARY KEY, blob_text TEXT);
            CREATE VIRTUAL TABLE usage_monitoring_event_search_v1 USING fts5(content);
        ''')
        now_ms = int(time.time() * 1000)
        big_raw = json.dumps({'messages': [{'role': 'user', 'content': 'A' * 8000}]})
        # Row 1: failed row missing fail_summary, has sensitive fail_body (including email + Bearer key)
        conn.execute(
            'INSERT INTO usage_events (event_hash, timestamp_ms, provider, model, normalized_total_input_tokens, '
            'output_tokens, total_tokens, failed, fail_status_code, fail_summary, raw_json, fail_body) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                'ev-fail-1', now_ms - 2000, 'codex', 'gpt-6.1-terra', 100, 20, 120, 1, 429, None,
                big_raw,
                json.dumps({
                    'error': {
                        'code': 'rate_limit_exceeded',
                        'message': 'Quota hit for account user.leak+prod@example.com with Bearer sk-live-secret987654321',
                    }
                }),
            ),
        )
        # Row 2: normal row with bloated raw_json
        conn.execute(
            'INSERT INTO usage_events (event_hash, timestamp_ms, provider, model, normalized_total_input_tokens, '
            'output_tokens, total_tokens, failed, fail_status_code, fail_summary, raw_json, fail_body) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            ('ev-ok-2', now_ms - 1000, 'claude', 'claude-opus-5-5', 200, 50, 250, 0, 200, '', big_raw, None),
        )
        conn.execute('INSERT INTO model_prices VALUES ("gpt-6.1-terra", 2.5, 15.0)')
        conn.execute('INSERT INTO account_quota_cycles VALUES (1, 1, 1)')
        for i in range(150):
            junk = f'legacy projection payload {i} ' + ('Z' * 4000)
            conn.execute('INSERT INTO usage_monitoring_event_projection_v1 (blob_text) VALUES (?)', (junk,))
            conn.execute('INSERT INTO usage_event_identity_ledger (blob_text) VALUES (?)', (junk,))
            conn.execute('INSERT INTO usage_monitoring_event_search_v1 (content) VALUES (?)', (junk,))
        conn.commit()
        conn.close()

    def test_rejects_when_free_disk_below_floor(self):
        with self.assertRaises(backend.Rejected) as ctx:
            slim_db.run_slim(db_path=self.db_path, min_free_bytes=10 ** 18)
        self.assertEqual(ctx.exception.status, 507)
        # Original zombie tables remain untouched on pre-check abort
        conn = sqlite3.connect(self.db_path)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        self.assertIn('usage_monitoring_event_projection_v1', tables)

    def test_full_slim_pipeline_drops_zombies_backfills_vacuums_and_verifies(self):
        before_db, before_wal = slim_db.db_sizes(self.db_path)
        result = slim_db.run_slim(db_path=self.db_path, min_free_bytes=1024)

        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['quick_check'], 'ok')
        self.assertEqual(result['backfilled_summaries'], 1)
        self.assertEqual(result['cleared_payload_rows'], 2)
        self.assertEqual(result['before_bytes'], result['before_db_bytes'] + result['before_wal_bytes'])
        self.assertEqual(result['after_bytes'], result['after_db_bytes'] + result['after_wal_bytes'])
        self.assertEqual(result['reclaimed_bytes'], result['before_bytes'] - result['after_bytes'])
        self.assertGreater(result['reclaimed_bytes'], 0)
        self.assertLess(result['after_bytes'], before_db + before_wal)

        saved_status = slim_db.status(self.root)
        self.assertEqual(saved_status['before_bytes'], result['before_bytes'])
        self.assertEqual(saved_status['after_bytes'], result['after_bytes'])

        # Verify offline pre-slim backup exists and passes integrity check
        snap_path = self.root / 'backups' / 'slim-snapshots' / result['backup_file']
        self.assertTrue(snap_path.is_file())
        bconn = sqlite3.connect(snap_path)
        self.assertEqual(bconn.execute('PRAGMA quick_check').fetchone()[0], 'ok')
        self.assertIsNotNone(
            bconn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='usage_monitoring_event_projection_v1'").fetchone()
        )
        bconn.close()

        # Verify slimmed database contents & integrity
        conn = sqlite3.connect(self.db_path)
        self.assertEqual(conn.execute('PRAGMA quick_check').fetchone()[0], 'ok')
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        for zombie in (
            'usage_monitoring_event_projection_v1',
            'usage_event_identity_ledger',
            'usage_monitoring_event_search_v1',
            'account_quota_observations',
            'account_quota_window_activations',
        ):
            self.assertNotIn(zombie, tables)
        for kept in (
            'usage_events', 'account_quota_snapshots', 'account_quota_cycles',
            'hge_header_observations', 'model_prices', 'model_price_context_tiers',
            'model_price_service_tiers', 'api_key_aliases',
        ):
            self.assertIn(kept, tables)

        rows = conn.execute(
            'SELECT event_hash, fail_summary, raw_json, fail_body FROM usage_events ORDER BY timestamp_ms ASC'
        ).fetchall()
        conn.close()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], 'ev-fail-1')
        self.assertIn('[rate_limit_exceeded]', rows[0][1])
        self.assertIn('[redacted-email]', rows[0][1])
        self.assertNotIn('user.leak+prod@example.com', rows[0][1])
        self.assertNotIn('example.com', rows[0][1])
        self.assertNotIn('sk-live-secret987654321', rows[0][1])
        self.assertIsNone(rows[0][2])
        self.assertIsNone(rows[0][3])
        self.assertIsNone(rows[1][2])


if __name__ == '__main__':
    unittest.main()
