import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import quota_capacity


class QuotaCapacityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / 'usage.sqlite'
        self.con = sqlite3.connect(self.db_path)
        self.con.executescript(
            """
            CREATE TABLE model_prices (
                model TEXT PRIMARY KEY,
                prompt_per_1m REAL NOT NULL,
                completion_per_1m REAL NOT NULL,
                cache_read_per_1m REAL NOT NULL DEFAULT 0,
                cache_per_1m REAL NOT NULL DEFAULT 0,
                cache_creation_per_1m REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE hge_header_observations (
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
            CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp_ms INTEGER NOT NULL,
                provider TEXT,
                model TEXT,
                resolved_model TEXT,
                auth_file_snapshot TEXT,
                auth_index TEXT,
                input_tokens INTEGER DEFAULT 0,
                cached_tokens INTEGER DEFAULT 0,
                normalized_uncached_input_tokens INTEGER,
                normalized_cache_read_tokens INTEGER,
                normalized_cache_creation_tokens INTEGER,
                output_tokens INTEGER DEFAULT 0,
                total_tokens INTEGER DEFAULT 0,
                failed INTEGER DEFAULT 0
            );
            """
        )
        # $2/1M input, $10/1M output, $0.2/1M cache read
        self.con.execute("INSERT INTO model_prices VALUES ('gpt-6.3-astra', 2.0, 10.0, 0.2, 0.2, 0.0)")
        self.con.commit()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_back_calculates_five_hour_and_weekly_capacity(self):
        now = 1_800_000_000_000
        accounts = [
            {'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json', 'auth_index': 'idx1', 'enabled': True},
        ]
        quotas = [
            {'account_id': 'a1', 'window': 'five_hour', 'remaining': 50.0},
            {'account_id': 'a1', 'window': 'weekly', 'remaining': 80.0},
        ]
        # Five-hour cycle: 100% -> 50% (delta = 50%), spent $9.00 -> full ≈ $18.00, remaining ≈ $9.00
        # Weekly cycle:    100% -> 90% (delta = 10%), spent $9.00 -> full ≈ $90.00, remaining ≈ $72.00
        self.con.execute("INSERT INTO hge_header_observations VALUES ('e0','a1','five_hour','codex_main',100.0,?,?,'team')", (now + 10_000_000, now - 10_000))
        self.con.execute("INSERT INTO hge_header_observations VALUES ('e1','a1','five_hour','codex_main',50.0,?,?,'team')", (now + 10_000_000, now - 1_000))
        self.con.execute("INSERT INTO hge_header_observations VALUES ('e0','a1','weekly','codex_main',100.0,?,?,'team')", (now + 500_000_000, now - 10_000))
        self.con.execute("INSERT INTO hge_header_observations VALUES ('e1','a1','weekly','codex_main',90.0,?,?,'team')", (now + 500_000_000, now - 1_000))

        # Event at t_min should NOT be double-counted; event inside (t_min, t_max] costs $9.00:
        # 2M uncached in ($4) + 0.5M output ($5) = $9.00, total_tokens = 2.5M
        self.con.execute(
            "INSERT INTO usage_events (timestamp_ms, provider, model, resolved_model, auth_file_snapshot, auth_index, input_tokens, cached_tokens, normalized_uncached_input_tokens, normalized_cache_read_tokens, output_tokens, total_tokens, failed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)",
            (now - 10_000, 'codex', 'gpt-6.3-astra', 'gpt-6.3-astra', 'codex-1.json', 'idx1', 1_000_000, 0, 1_000_000, 0, 0, 1_000_000),
        )
        self.con.execute(
            "INSERT INTO usage_events (timestamp_ms, provider, model, resolved_model, auth_file_snapshot, auth_index, input_tokens, cached_tokens, normalized_uncached_input_tokens, normalized_cache_read_tokens, output_tokens, total_tokens, failed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)",
            (now - 5_000, 'codex', 'gpt-6.3-astra', 'gpt-6.3-astra', 'codex-1.json', 'idx1', 2_000_000, 0, 2_000_000, 0, 500_000, 2_500_000),
        )
        self.con.commit()

        rep = quota_capacity.build_quota_capacity(accounts, quotas=quotas, usage_db_path=self.db_path, now_ms=now)
        w5 = rep['accounts']['a1']['windows']['five_hour']
        w7 = rep['accounts']['a1']['windows']['weekly']
        self.assertAlmostEqual(w5['full_usd'], 18.0, places=2)
        self.assertAlmostEqual(w5['remaining_usd'], 9.0, places=2)
        self.assertEqual(w5['full_tokens'], 5_000_000)
        self.assertEqual(w5['confidence'], 'high')

        self.assertAlmostEqual(w7['full_usd'], 90.0, places=2)
        self.assertAlmostEqual(w7['remaining_usd'], 72.0, places=2)
        self.assertEqual(w7['confidence'], 'medium')

        ps = rep['pool_summary']['codex']
        self.assertAlmostEqual(ps['five_hour_full_usd'], 18.0, places=2)
        self.assertAlmostEqual(ps['weekly_full_usd'], 90.0, places=2)
        self.assertAlmostEqual(ps['weekly_remaining_usd'], 72.0, places=2)

    def test_claude_capacity_from_polled_quota_and_direct_sessions(self):
        now = 1_800_000_000_000
        account = dict(id='c1', provider='claude', email='me@example.org', name='c.json')
        self.con.execute("INSERT INTO model_prices(model, prompt_per_1m, completion_per_1m, cache_read_per_1m) "
                         "VALUES ('claude-test', 5, 25, 0.5)")
        self.con.commit()
        obs = sqlite3.connect(self.db_path.with_name('observations.sqlite'))
        obs.execute('CREATE TABLE observations (id TEXT, account_id TEXT, at INTEGER, data TEXT)')
        for window in ('five_hour', 'weekly'):
            for at, remaining, scope in ((now - 9000, 100, ''), (now - 1000, 80, ''), (now - 500, 5, 'opus')):
                obs.execute('INSERT INTO observations VALUES (?,?,?,?)', (window, 'c1', at, json.dumps(
                    dict(window=window, remaining=remaining, reset_at=now + 900000, scope=scope))))
        obs.commit()
        obs.close()
        led = sqlite3.connect(self.db_path.with_name('unified_usage.sqlite'))
        led.execute("""CREATE TABLE external_usage_events(account, timestamp_ms, served_model, model,
                    input_tokens, cache_read_tokens, cache_write_tokens, output_tokens, total_tokens,
                    request_id, session_id, dedup_reason, failed, origin, provider, agent)""")
        for req, email, agent, reason in (
            ('r1', 'me@example.org', 'Claude Code', ''), ('r2', 'ME@example.org', 'Claude Desktop', ''),
            ('r3', 'me@example.org', 'Claude Desktop', 'source_twin'), ('r4', '', 'Claude Code', ''),
            ('r5', 'other@example.org', 'Claude Code', ''), ('r6', 'me@example.org', 'Codex', ''),
        ):
            led.execute("""INSERT INTO external_usage_events VALUES (?,?,'','claude-test',1000000,0,0,0,1000000,
                        ?,'s',?,0,'magpie_session','local',?)""", (email, now - 5000, req, reason, agent))
        led.commit()
        led.close()
        report = quota_capacity.build_quota_capacity(
            [account], quotas=[dict(account_id='c1', window='five_hour', remaining=80)],
            usage_db_path=self.db_path, now_ms=now)
        windows = report['accounts']['c1']['windows']
        # r1 + r2 = $10 spent for a 20% drop.
        self.assertEqual(windows['five_hour']['full_usd'], 50)
        self.assertEqual(windows['five_hour']['remaining_usd'], 40)
        self.assertEqual(windows['weekly']['full_usd'], 50)
        self.assertEqual(report['pool_summary']['claude']['five_hour_full_usd'], 50)

    def test_direct_subscription_windows_and_seat_isolation(self):
        now = 1_800_000_000_000
        account = dict(id='a1', provider='codex', email='A@example.org', name='a.json')
        for window in ('weekly', 'five_hour'):
            for n, remaining in enumerate((100, 50)):
                self.con.execute("INSERT INTO hge_header_observations VALUES (?,?,?,'main',?,?,?,'pro')",
                                 (str(n), 'a1', window, remaining, now + 900000, now - 10000 + n * 9000))
        self.con.execute("""INSERT INTO usage_events(timestamp_ms, model, auth_file_snapshot, input_tokens,
                          output_tokens, total_tokens) VALUES (?, 'gpt-6.3-astra','a.json',1000000,0,1000000)""",
                         (now - 5000,))
        self.con.commit()
        path = self.db_path.with_name('unified_usage.sqlite')
        db = sqlite3.connect(path)
        db.execute("""CREATE TABLE external_usage_events(account, timestamp_ms, served_model, model,
                   input_tokens, cache_read_tokens, cache_write_tokens, output_tokens, total_tokens,
                   request_id, session_id, dedup_reason, failed, origin, provider, agent)""")
        def add(req, offset=-1000, inp=2000000, reason='', failed=0, provider='chatgpt', email='a@example.org'):
            db.execute("""INSERT INTO external_usage_events VALUES (?,?,'','gpt-6.3-astra',?,0,0,0,?,
                        ?,'s',?,?,'magpie_session',?,'Codex (agent)')""",
                       (email, now + offset, inp, inp, req, reason, failed, provider))
        add('ok')
        add('ok')
        add('start', -10000)
        add('late', -999)
        add('duplicate', -5000, 1000000)
        add('gateway', reason='hg_window_match')
        add('failed', failed=1)
        add('api', provider='openai')
        add('other', email='b@example.org')
        db.commit()
        db.close()

        def windows(*extra):
            report = quota_capacity.build_quota_capacity([account, *extra], usage_db_path=self.db_path, now_ms=now)
            return report['accounts']['a1']['windows']

        for win in windows(dict(account, id='c', provider='claude')).values():
            self.assertEqual(win['full_usd'], 12)
            self.assertEqual(win['cycles'][0]['direct_events'], 1)
            self.assertEqual(win['cycles'][0]['direct_usd'], 4)
            self.assertEqual(win['full_tokens'], 6000000)
        self.assertEqual(windows(dict(account, id='team', name='b.json'))['weekly']['full_usd'], 4)
        path.write_bytes(b'bad database')
        self.assertEqual(windows()['weekly']['full_usd'], 4)

    def test_recent_cycles_override_stale_pricing_regime(self):
        now = 1_800_000_000_000
        accounts = [{'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json', 'auth_index': 'idx1', 'enabled': True}]
        # Stale cycle 10 days ago: delta=50%, spent=$3 -> $6 full
        stale_t0 = now - 10 * 86400 * 1000
        self.con.execute("INSERT INTO hge_header_observations VALUES ('s0','a1','five_hour','codex_main',100.0,?,?,'team')", (stale_t0 + 18_000_000, stale_t0))
        self.con.execute("INSERT INTO hge_header_observations VALUES ('s1','a1','five_hour','codex_main',50.0,?,?,'team')", (stale_t0 + 18_000_000, stale_t0 + 5_000))
        self.con.execute(
            "INSERT INTO usage_events (timestamp_ms, provider, model, resolved_model, auth_file_snapshot, auth_index, normalized_uncached_input_tokens, normalized_cache_read_tokens, output_tokens, total_tokens, failed) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
            (stale_t0 + 3_000, 'codex', 'gpt-6.3-astra', 'gpt-6.3-astra', 'codex-1.json', 'idx1', 0, 0, 300_000, 300_000),
        )
        # Recent cycle 1 hour ago: delta=100%, spent=$17 -> $17 full
        rec_t0 = now - 3600 * 1000
        self.con.execute("INSERT INTO hge_header_observations VALUES ('r0','a1','five_hour','codex_main',100.0,?,?,'team')", (rec_t0 + 18_000_000, rec_t0))
        self.con.execute("INSERT INTO hge_header_observations VALUES ('r1','a1','five_hour','codex_main',0.0,?,?,'team')", (rec_t0 + 18_000_000, rec_t0 + 5_000))
        self.con.execute(
            "INSERT INTO usage_events (timestamp_ms, provider, model, resolved_model, auth_file_snapshot, auth_index, normalized_uncached_input_tokens, normalized_cache_read_tokens, output_tokens, total_tokens, failed) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
            (rec_t0 + 3_000, 'codex', 'gpt-6.3-astra', 'gpt-6.3-astra', 'codex-1.json', 'idx1', 0, 0, 1_700_000, 1_700_000),
        )
        self.con.commit()

        rep = quota_capacity.build_quota_capacity(accounts, quotas=[], usage_db_path=self.db_path, now_ms=now)
        w5 = rep['accounts']['a1']['windows']['five_hour']
        self.assertAlmostEqual(w5['full_usd'], 17.0, places=2)
        self.assertEqual(w5['sample_cycles'], 1)


    def test_weekly_prefers_active_current_cycle_over_closed_previous_cycle(self):
        now = 1_800_000_000_000
        accounts = [{'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json', 'auth_index': 'idx1', 'enabled': True}]
        # Closed previous weekly cycle (reset 2 days ago, within 4-day window): delta=100%, spent=$20 -> $20 full
        prev_reset = now - 2 * 86400 * 1000
        prev_t0 = prev_reset - 10_000
        self.con.execute("INSERT INTO hge_header_observations VALUES ('p0','a1','weekly','codex_main',100.0,?,?,'team')", (prev_reset, prev_t0))
        self.con.execute("INSERT INTO hge_header_observations VALUES ('p1','a1','weekly','codex_main',0.0,?,?,'team')", (prev_reset, prev_reset - 1_000))
        self.con.execute(
            "INSERT INTO usage_events (timestamp_ms, provider, model, resolved_model, auth_file_snapshot, auth_index, normalized_uncached_input_tokens, normalized_cache_read_tokens, output_tokens, total_tokens, failed) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
            (prev_reset - 5_000, 'codex', 'gpt-6.3-astra', 'gpt-6.3-astra', 'codex-1.json', 'idx1', 0, 0, 2_000_000, 2_000_000),
        )
        # Current active weekly cycle (resets 5 days in the future): delta=50%, spent=$50 -> $100 full
        cur_reset = now + 5 * 86400 * 1000
        cur_t0 = now - 3600 * 1000
        self.con.execute("INSERT INTO hge_header_observations VALUES ('c0','a1','weekly','codex_main',100.0,?,?,'team')", (cur_reset, cur_t0))
        self.con.execute("INSERT INTO hge_header_observations VALUES ('c1','a1','weekly','codex_main',50.0,?,?,'team')", (cur_reset, now - 1_000))
        self.con.execute(
            "INSERT INTO usage_events (timestamp_ms, provider, model, resolved_model, auth_file_snapshot, auth_index, normalized_uncached_input_tokens, normalized_cache_read_tokens, output_tokens, total_tokens, failed) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
            (now - 5_000, 'codex', 'gpt-6.3-astra', 'gpt-6.3-astra', 'codex-1.json', 'idx1', 0, 0, 5_000_000, 5_000_000),
        )
        self.con.commit()

        rep = quota_capacity.build_quota_capacity(accounts, quotas=[], usage_db_path=self.db_path, now_ms=now)
        w7 = rep['accounts']['a1']['windows']['weekly']
        self.assertAlmostEqual(w7['full_usd'], 100.0, places=2)
        self.assertEqual(w7['sample_cycles'], 1)

if __name__ == '__main__':
    unittest.main()
