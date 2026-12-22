import base64
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import backend
import insights
import local_usage
import quota_capacity
import storage
import unified_usage

NOW = 1_800_000_000_000


def iso(ms):
    return local_usage.dt.datetime.fromtimestamp(ms / 1000, local_usage.dt.timezone.utc).isoformat().replace('+00:00', 'Z')


class LocalUsageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / '.claude/projects/p').mkdir(parents=True)
        (self.root / '.codex/sessions/2027/01/15').mkdir(parents=True)
        (self.root / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': 'me@example.org'}}))
        claims = base64.urlsafe_b64encode(json.dumps({'email': 'gpt@example.org'}).encode()).decode().rstrip('=')
        (self.root / '.codex/auth.json').write_text(json.dumps({'tokens': {'id_token': f'h.{claims}.s'}}))
        env = {k: v for k, v in os.environ.items() if k not in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME')}
        for p in (mock.patch.object(Path, 'home', return_value=self.root), mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(backend, 'DATA', self.root), mock.patch.object(local_usage.time, 'time', return_value=NOW / 1000),
                  mock.patch.object(backend, 'HISTORY_DB', self.root / 'usage.sqlite')):
            p.start()
            self.addCleanup(p.stop)
        backend.init_store()
        storage.init()
        insights.invalidate_cache()
        unified_usage.invalidate_cache()

    def claude(self, mid, ts, out, **extra):
        return dict({'type': 'assistant', 'timestamp': iso(ts), 'sessionId': 's', 'requestId': 'r-' + mid,
                     'message': {'id': mid, 'model': 'claude-opus-5-6', 'content': 'SECRET PROMPT', 'usage': {
                         'input_tokens': 2, 'output_tokens': out, 'cache_read_input_tokens': 100,
                         'cache_creation_input_tokens': 10}}}, **extra)

    def write(self, path, rows):
        path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
        os.utime(path, (NOW / 1000, NOW / 1000))

    def rows(self):
        with unified_usage.connect() as db:
            return [tuple(r) for r in db.execute(
                'SELECT agent, account, provider, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens '
                'FROM external_usage_events ORDER BY timestamp_ms')]

    def test_reads_both_tools_once_and_stores_no_text(self):
        self.write(self.root / '.claude/projects/p/a.jsonl', [
            self.claude('m1', NOW - 90000, 5), self.claude('m1', NOW - 89000, 40),
            self.claude('m2', NOW - 80000, 7, entrypoint='claude-desktop'),
            {'type': 'assistant', 'timestamp': iso(NOW - 70000), 'message': {'model': '<synthetic>', 'usage': {}}},
        ])
        # A resumed session copies earlier messages into a new file.
        self.write(self.root / '.claude/projects/p/b.jsonl', [self.claude('m1', NOW - 89000, 40)])
        count = lambda total, ts: {'type': 'event_msg', 'timestamp': iso(ts), 'payload': {'type': 'token_count', 'info': {
            'total_token_usage': {'total_tokens': total},
            'last_token_usage': {'input_tokens': 1000, 'cached_input_tokens': 800, 'output_tokens': 50}}}}
        self.write(self.root / '.codex/sessions/2027/01/15/r.jsonl', [
            {'type': 'session_meta', 'payload': {'id': 'cx', 'model_provider': 'openai'}},
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.3-astra', 'effort': 'high'}},
            count(1050, NOW - 60000), count(1050, NOW - 59000), count(2100, NOW - 50000)])
        collector = local_usage.Collector()
        collector.run_once(NOW)
        expected = [
            ('Claude Code', 'me@example.org', 'anthropic', 2, 40, 100, 10),
            ('Claude Desktop', 'me@example.org', 'anthropic', 2, 7, 100, 10),
            ('Codex', 'gpt@example.org', 'chatgpt', 200, 50, 800, 0),
            ('Codex', 'gpt@example.org', 'chatgpt', 200, 50, 800, 0),
        ]
        self.assertEqual(self.rows(), expected)
        self.assertEqual(collector.run_once(NOW), 0)
        local_usage.Collector().run_once(NOW)
        self.assertEqual(self.rows(), expected)
        self.assertNotIn(b'SECRET', unified_usage.db_path().read_bytes())

    def test_message_still_streaming_waits_for_final_usage(self):
        path = self.root / '.claude/projects/p/a.jsonl'
        self.write(path, [self.claude('m1', NOW - 1000, 5)])
        collector = local_usage.Collector()
        collector.run_once(NOW)
        self.assertEqual(self.rows(), [])
        self.write(path, [self.claude('m1', NOW - 1000, 5), self.claude('m1', NOW - 500, 90)])
        collector.run_once(NOW + 60000)
        self.assertEqual([r[4] for r in self.rows()], [90])

    def test_login_only_install_estimates_claude_window_in_usd(self):
        with sqlite3.connect(backend.HISTORY_DB) as db:
            db.execute("INSERT INTO model_prices(model, prompt_per_1m, completion_per_1m, updated_at_ms) "
                       "VALUES ('claude-opus-5-6', 5, 25, 0)")
        with sqlite3.connect(self.root / 'observations.sqlite') as db:
            for at, left in ((NOW - 100000, 90), (NOW - 1000, 80)):
                db.execute('INSERT INTO observations VALUES (?,?,?,?)', ('q', 'a', at, json.dumps(
                    dict(window='five_hour', remaining=left, reset_at=NOW + 3600000, scope=''))))
        self.write(self.root / '.claude/projects/p/a.jsonl', [self.claude('m1', NOW - 50000, 200000)])
        local_usage.Collector().run_once(NOW)
        report = quota_capacity.build_quota_capacity(
            [dict(id='a', provider='claude', name='c.json', email='me@example.org')],
            usage_db_path=backend.HISTORY_DB, now_ms=NOW)
        # 200k output tokens at $25/1M is $5 for a 10% drop.
        self.assertEqual(report['accounts']['a']['windows']['five_hour']['full_usd'], 50)

    def test_storage_init_keeps_existing_rows(self):
        with sqlite3.connect(backend.HISTORY_DB) as db:
            db.execute("INSERT INTO usage_events(event_hash, timestamp_ms, model) VALUES ('h', 1, 'm')")
        storage.init()
        with sqlite3.connect(backend.HISTORY_DB) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM usage_events').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
