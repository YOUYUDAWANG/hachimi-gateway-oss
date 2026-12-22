import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import backend
import backup
import collect_usage
import server


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.executescript('''
            CREATE TABLE usage_events(
                event_hash TEXT UNIQUE,
                timestamp_ms INTEGER,
                model TEXT,
                created_at_ms INTEGER,
                api_key_hash TEXT,
                auth_file_snapshot TEXT,
                auth_label_snapshot TEXT,
                auth_provider_snapshot TEXT,
                auth_snapshot_at_ms INTEGER,
                normalized_total_input_tokens INTEGER,
                failed INTEGER,
                fail_status_code INTEGER,
                fail_summary TEXT,
                raw_json TEXT,
                fail_body TEXT,
                response_metadata_json TEXT
            );
            CREATE TABLE hge_header_observations(
                event_hash TEXT,
                account_id TEXT,
                window TEXT,
                scope TEXT,
                remaining REAL,
                reset_at INTEGER,
                observed_at INTEGER,
                plan TEXT,
                PRIMARY KEY(event_hash, window)
            );
        ''')

    def tearDown(self):
        self.db.close()

    def test_dedupe_sanitization_quota(self):
        event = {
            'event_hash': 'test-hash',
            'timestamp_ms': 100,
            'created_at_ms': 100,
            'model': 'test',
            'auth_index': 'a',
            'normalized_total_input_tokens': 25,
            'raw_json': 'DO NOT KEEP',
            'fail_body': 'DO NOT KEEP',
            'response_metadata': {
                'quota': {
                    'plan_type': 'team',
                    'primary': {'used_percent': 20, 'reset_at_ms': 200, 'window_minutes': 300},
                }
            },
        }
        accounts = {'a': {'name': 'test.json', 'provider': 'codex', 'email': 'test@example.com'}}
        self.assertEqual(collect_usage.persist(self.db, event, accounts), 1)
        self.assertEqual(collect_usage.persist(self.db, event, accounts), 0)
        self.assertEqual(
            self.db.execute('SELECT raw_json, fail_body, fail_summary FROM usage_events').fetchone(),
            (None, None, None),
        )
        self.assertEqual(
            self.db.execute('SELECT remaining, window FROM hge_header_observations').fetchone(),
            (80, 'five_hour'),
        )

    def test_fail_summary_preserved_truncated_and_redacted(self):
        dirty_summary = (
            '[rate_limit] Upstream failed for owner.secret@corp.example with Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig '
            'and key sk-proj-1234567890abcdef and AIzaSyD1234567890abcdef ' + ('x' * 600)
        )
        event = {
            'event_hash': 'err-hash-1',
            'timestamp_ms': 200,
            'created_at_ms': 200,
            'model': 'gpt-6.1-terra',
            'normalized_total_input_tokens': 10,
            'failed': True,
            'fail_status_code': 429,
            'fail_summary': dirty_summary,
            'raw_json': '{"messages":[{"content":"secret prompt"}]}',
            'fail_body': '{"error":"raw body"}',
        }
        self.assertEqual(collect_usage.persist(self.db, event, {}), 1)
        raw_json, fail_body, fail_summary = self.db.execute(
            'SELECT raw_json, fail_body, fail_summary FROM usage_events WHERE event_hash="err-hash-1"'
        ).fetchone()
        self.assertIsNone(raw_json)
        self.assertIsNone(fail_body)
        self.assertTrue(fail_summary.startswith('[rate_limit]'))
        self.assertIn('[redacted-email]', fail_summary)
        self.assertLessEqual(len(fail_summary), 500)
        self.assertLessEqual(len(fail_summary.encode('utf-8')), 500)
        for secret in ('owner.secret@corp.example', 'corp.example', 'eyJhbGci', 'sk-proj-123456', 'AIzaSyD12345'):
            self.assertNotIn(secret, fail_summary)

    def test_wal_checkpointer_passive_and_idle_truncate(self):
        now = [1000.0]
        cp = collect_usage.WalCheckpointer(write_limit=3, interval_sec=600, idle_sec=45, clock=lambda: now[0])
        self.assertIsNone(cp.on_write(self.db, 1))
        self.assertIsNone(cp.on_write(self.db, 1))
        self.assertEqual(cp.on_write(self.db, 1), 'PASSIVE')
        # Time-based PASSIVE trigger after 600s
        now[0] += 601.0
        self.assertEqual(cp.on_write(self.db, 1), 'PASSIVE')
        # Idle TRUNCATE trigger after 45s without writes
        now[0] += 50.0
        self.assertEqual(cp.on_idle(self.db), 'TRUNCATE')
        # Does not repeatedly truncate when already truncated and no new writes arrived
        now[0] += 50.0
        self.assertIsNone(cp.on_idle(self.db))

    def test_backup_retention_prunes_to_14(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(18):
                bdir = root / f'20261111T0000{i:02d}Z-aaaaaa'
                bdir.mkdir()
                (bdir / 'manifest.json').write_text('{}')
            # Partial folder and slim-snapshots dir must NOT be deleted by prune_backups
            (root / '.partial-inprogress').mkdir()
            (root / 'slim-snapshots').mkdir()
            removed = backup.prune_backups(keep=14, root=root)
            self.assertEqual(removed, 4)
            remaining = [p.name for p in root.iterdir() if (p / 'manifest.json').is_file()]
            self.assertEqual(len(remaining), 14)
            self.assertTrue((root / '.partial-inprogress').exists())
            self.assertTrue((root / 'slim-snapshots').exists())

    def test_independent_login_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'admin.json'
            path.write_text(json.dumps({'salt': 's', 'keyHash': 'h', 'iterations': 1}))
            with patch.object(backend, 'ADMIN_CREDENTIAL', path), patch.object(
                server, 'database', side_effect=AssertionError('must not open old DB')
            ):
                self.assertEqual(server.admin_credential()['keyHash'], 'h')

    def test_reject_incomplete(self):
        with self.assertRaises(ValueError):
            collect_usage.persist(self.db, {'timestamp_ms': 1}, {})

    def test_spool_deferred_on_sqlite_locked_and_replayed_after_unlock(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            db_file = root / 'usage.sqlite'
            spool_dir = root / 'spool'
            spool_dir.mkdir()
            with patch.object(collect_usage, 'DB', db_file):
                conn = collect_usage.db_open()
            try:
                busy_ms = conn.execute('PRAGMA busy_timeout').fetchone()[0]
                self.assertEqual(busy_ms, 60000)
                conn.executescript('''
                    CREATE TABLE usage_events(
                        event_hash TEXT UNIQUE,
                        timestamp_ms INTEGER,
                        model TEXT,
                        normalized_total_input_tokens INTEGER,
                        fail_summary TEXT
                    );
                ''')
                spool_path = spool_dir / 'ev-lock-1.json'
                spool_path.write_text(json.dumps({
                    'event_hash': 'ev-lock-1',
                    'timestamp_ms': 12345,
                    'model': 'gpt-5.4',
                    'normalized_total_input_tokens': 42,
                }))

                # Simulate exclusive VACUUM lock raising OperationalError('database is locked')
                with patch.object(collect_usage, 'persist', side_effect=sqlite3.OperationalError('database is locked')):
                    wrote, deferred = collect_usage.drain_spool(conn, spool_dir, {})
                self.assertEqual(wrote, 0)
                self.assertTrue(deferred)
                self.assertTrue(spool_path.is_file(), 'spool file must not be deleted while DB is locked')

                # Once VACUUM finishes, next drain replays and removes spool file
                wrote2, deferred2 = collect_usage.drain_spool(conn, spool_dir, {})
                self.assertEqual(wrote2, 1)
                self.assertFalse(deferred2)
                self.assertFalse(spool_path.exists())
                row = conn.execute('SELECT event_hash, normalized_total_input_tokens FROM usage_events').fetchone()
                self.assertEqual(row, ('ev-lock-1', 42))
            finally:
                conn.close()


    def test_response_metadata_routing_persisted(self):
        event = {
            'event_hash': 'codex-routing-1',
            'timestamp_ms': 300,
            'created_at_ms': 300,
            'provider': 'codex',
            'model': 'gpt-6.3-astra',
            'auth_index': 'a',
            'response_metadata': {
                'routing': {
                    'safety_buffering_enabled': True,
                    'safety_buffering_faster_model': 'gpt-6-luna',
                    'turn_state_bytes': 780,
                },
            },
        }
        accounts = {'a': {'name': 'codex-1.json', 'provider': 'codex', 'email': 'c@example.com'}}
        self.assertEqual(collect_usage.persist(self.db, event, accounts), 1)
        row = self.db.execute(
            'SELECT response_metadata_json FROM usage_events WHERE event_hash="codex-routing-1"'
        ).fetchone()
        self.assertIsNotNone(row[0])
        parsed = json.loads(row[0])
        self.assertEqual(parsed['routing']['turn_state_bytes'], 780)
        self.assertTrue(parsed['routing']['safety_buffering_enabled'])
        self.assertEqual(parsed['routing']['safety_buffering_faster_model'], 'gpt-6-luna')

if __name__ == '__main__':
    unittest.main()
