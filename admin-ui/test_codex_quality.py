import io
import json
import random
import sqlite3
import tempfile
import unittest
import urllib.error
from collections import Counter
from pathlib import Path
from unittest import mock

import backend
import codex_fingerprint
import codex_quality


class _FakeHTTPResponse:
    def __init__(self, status, headers, sse_lines):
        self.status = status
        self.headers = headers
        self._lines = [line.encode('utf-8') for line in sse_lines]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._lines)


class CodexQualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / 'usage.sqlite'
        self.probes_path = Path(self.tmp.name) / 'probes.json'
        self.con = sqlite3.connect(self.db_path)
        self.con.execute(
            """
            CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp_ms INTEGER NOT NULL,
                provider TEXT,
                auth_file_snapshot TEXT,
                auth_index TEXT,
                auth_label_snapshot TEXT,
                resolved_model TEXT,
                response_model TEXT,
                reasoning_effort TEXT,
                reasoning_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                ttft_ms INTEGER,
                user_agent TEXT,
                failed INTEGER DEFAULT 0,
                response_metadata_json TEXT
            )
            """
        )
        self.con.commit()
        codex_quality._LAST_PROBE_MONO.clear()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_missing_buffer_header_is_suspect_and_drift_is_critical(self):
        now = 1_800_000_000_000
        accounts = [
            {'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json', 'auth_index': 'idx1', 'email': 'direct@example.com'},
            {'id': 'a2', 'provider': 'codex', 'name': 'codex-2.json', 'auth_index': 'idx2', 'email': 'buf@example.com'},
            {'id': 'a3', 'provider': 'codex', 'name': 'codex-3.json', 'auth_index': 'idx3', 'email': 'drift@example.com'},
        ]
        self.con.execute(
            'INSERT INTO usage_events (timestamp_ms, provider, auth_file_snapshot, auth_index, auth_label_snapshot, resolved_model, response_model, reasoning_effort, reasoning_tokens, output_tokens, ttft_ms, user_agent, failed, response_metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?)',
            (now - 1000, 'codex', 'codex-1.json', 'idx1', 'direct@example.com', 'gpt-6.3-astra', 'gpt-6.3-astra', 'high', 100, 300, 3500, 'hg-tag:kettu:codex', json.dumps({'routing': {'turn_state_bytes': 780}})),
        )
        self.con.execute(
            'INSERT INTO usage_events (timestamp_ms, provider, auth_file_snapshot, auth_index, auth_label_snapshot, resolved_model, response_model, reasoning_effort, reasoning_tokens, output_tokens, ttft_ms, user_agent, failed, response_metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?)',
            (now - 1000, 'codex', 'codex-2.json', 'idx2', 'buf@example.com', 'gpt-6.3-astra', 'gpt-6.3-astra', 'high', 30, 300, 6800, 'hg-tag:kettu:codex', json.dumps({'routing': {'safety_buffering_enabled': True, 'safety_buffering_faster_model': 'gpt-6-luna', 'turn_state_bytes': 780}})),
        )
        self.con.execute(
            'INSERT INTO usage_events (timestamp_ms, provider, auth_file_snapshot, auth_index, auth_label_snapshot, resolved_model, response_model, reasoning_effort, reasoning_tokens, output_tokens, ttft_ms, user_agent, failed, response_metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?)',
            (now - 500, 'codex', 'codex-3.json', 'idx3', 'drift@example.com', 'gpt-6.3-astra', 'gpt-6.3-astra', 'high', 80, 200, 4500, 'hg-tag:kettu:codex', json.dumps({'routing': {'turn_state_bytes': 812}})),
        )
        self.con.commit()

        rep = codex_quality.build_codex_quality(accounts, usage_db_path=self.db_path, probes_path=self.probes_path, now_ms=now)
        self.assertEqual(rep['turn_state_baseline'], 780)
        # Regression: a flagship response without the header used to be shown as healthy '直通'
        self.assertEqual(rep['accounts']['a1']['routing_status'], 'suspect')
        self.assertEqual(rep['accounts']['a1']['status'], 'warn')
        # Safety buffering alone must NOT be misclassified as IQ degradation
        self.assertEqual(rep['accounts']['a2']['routing_status'], 'buffered')
        self.assertEqual(rep['accounts']['a2']['iq_status'], 'untested')
        self.assertEqual(rep['accounts']['a2']['status'], 'neutral')
        self.assertEqual(rep['accounts']['a3']['routing_status'], 'critical')
        self.assertTrue(rep['accounts']['a3']['turn_state_drift'])

    def _event(self, ts, model, routing):
        self.con.execute(
            "INSERT INTO usage_events (timestamp_ms, provider, auth_file_snapshot, resolved_model, response_model, response_metadata_json) VALUES (?, 'codex', 'codex-1.json', ?, ?, ?)",
            (ts, model, model, json.dumps({'routing': routing})),
        )
        self.con.commit()

    def _report(self, now):
        account = {'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json'}
        return codex_quality.build_codex_quality(
            [account], usage_db_path=self.db_path, probes_path=self.probes_path, now_ms=now)['accounts']['a1']

    def test_luna_and_image_traffic_never_raise_suspicion(self):
        now = 1_800_000_000_000
        self._event(now - 3000, 'gpt-6.3-astra', {'safety_buffering_enabled': True, 'turn_state_bytes': 780})
        for i, model in enumerate(['gpt-6-luna', 'gpt-image-2.6']):
            self._event(now - 2000 + i, model, {'turn_state_bytes': 780})
        self.assertEqual(self._report(now)['routing_status'], 'buffered')

    def test_account_that_flips_mid_day_becomes_suspect(self):
        now = 1_800_000_000_000
        for i in range(8):
            self._event(now - 9000 + i, 'gpt-6.3-astra', {'safety_buffering_enabled': True, 'turn_state_bytes': 780})
        self.assertEqual(self._report(now)['routing_status'], 'buffered')
        for i in range(3):
            self._event(now - 1000 + i, 'gpt-6.2-sol', {'turn_state_bytes': 780})
        self.assertEqual(self._report(now)['routing_status'], 'suspect')

    def _probe_fingerprint(self, answer_as, buffered=True, status=200):
        base = codex_fingerprint.load_baseline()['models'][answer_as]
        by_prompt = {codex_fingerprint.PROMPTS[p]: list(Counter(d).elements()) for p, d in base.items()}
        rng = random.Random(7)

        def opener(req, timeout=30):
            if status != 200:
                raise urllib.error.HTTPError(req.full_url, status, 'x', {}, io.BytesIO(b'{"detail":"Rate limit exceeded"}'))
            prompt = json.loads(req.data)['input'][0]['content'][0]['text']
            headers = {'X-Codex-Turn-State': 'T' * 780}
            if buffered:
                headers['X-Codex-Safety-Buffering-Enabled'] = 'true'
            return _FakeHTTPResponse(200, headers, [
                'data: ' + json.dumps({'type': 'response.output_text.delta', 'delta': rng.choice(by_prompt[prompt])}),
                'data: ' + json.dumps({'type': 'response.completed', 'response': {'model': 'gpt-6.3-astra', 'usage': {'input_tokens': 25, 'output_tokens': 5}}}),
            ])

        account = {'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json', 'disabled': False}
        with mock.patch.object(backend, 'find_account', return_value=account), \
                mock.patch.object(backend, '_load_disk_cred', return_value={'access_token': 'SECRET-TOKEN-123', 'account_id': 'acc'}):
            return codex_quality.probe_codex_account(
                'a1', mode='fingerprint', probes_path=self.probes_path, opener=opener, cooldown_sec=0)['probe']

    def test_fingerprint_exposes_a_luna_hiding_behind_the_astra_name(self):
        probe = self._probe_fingerprint('gpt-5.6-luna', buffered=False)
        self.assertEqual(probe['actual_model'], 'gpt-6.3-astra')  # upstream lies about the name
        self.assertEqual((probe['verdict'], probe['best_model']), ('mismatch', 'gpt-5.6-luna'))
        rep = self._report(1_800_000_000_000)
        self.assertEqual((rep['status'], rep['badge']), ('critical', '实像 gpt-5.6-luna'))
        self.assertNotIn('SECRET-TOKEN-123', self.probes_path.read_text(encoding='utf-8'))

    def test_fingerprint_match_clears_suspicion_when_header_was_already_absent(self):
        self.assertEqual(self._probe_fingerprint('gpt-6.3-astra', buffered=False)['verdict'], 'match')
        rep = self._report(1_800_000_000_000)
        self.assertEqual((rep['status'], rep['badge']), ('healthy', '指纹相符'))

    def test_rate_limited_fingerprint_gives_no_verdict(self):
        probe = self._probe_fingerprint('gpt-6.3-astra', status=429)
        self.assertEqual(probe['http_status'], 429)
        self.assertNotIn('verdict', probe)
        self.assertEqual(self._report(1_800_000_000_000)['fp_status'], 'untested')

    def test_classifier_error_rates_on_every_baseline_model(self):
        baseline = codex_fingerprint.load_baseline()
        rng = random.Random(20261222)
        lunas = {'gpt-5.6-luna', 'gpt-6-luna'}
        for name, dist in baseline['models'].items():
            pools = {p: list(Counter(d).elements()) for p, d in dist.items()}
            verdicts = Counter()
            for _ in range(100):
                samples = [(p, rng.choice(pools[p])) for p in codex_fingerprint.probe_plan(rng)]
                verdicts[codex_fingerprint.classify(samples, 'gpt-6.3-astra', baseline)['verdict']] += 1
            if name == 'gpt-6.3-astra':
                self.assertEqual(verdicts['mismatch'], 0, verdicts)
                self.assertGreaterEqual(verdicts['match'], 90, verdicts)
            else:
                self.assertEqual(verdicts['match'], 0, (name, verdicts))
                if name in lunas:
                    self.assertGreaterEqual(verdicts['mismatch'], 95, (name, verdicts))

    def test_answers_unlike_any_known_model_are_not_named(self):
        samples = [(p, f'zzz{i}') for i, p in enumerate(codex_fingerprint.probe_plan())]
        self.assertEqual(
            codex_fingerprint.classify(samples, 'gpt-6.3-astra', codex_fingerprint.load_baseline())['verdict'], 'unknown')

    def test_hard_model_swap_triggers_critical(self):
        now = 1_800_000_000_000
        accounts = [{'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json', 'auth_index': 'idx1', 'email': 'swap@example.com'}]
        self.con.execute(
            'INSERT INTO usage_events (timestamp_ms, provider, auth_file_snapshot, auth_index, auth_label_snapshot, resolved_model, response_model, reasoning_effort, reasoning_tokens, output_tokens, ttft_ms, user_agent, failed, response_metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,NULL)',
            (now - 1000, 'codex', 'codex-1.json', 'idx1', 'swap@example.com', 'gpt-6.3-astra', 'gpt-6-luna', 'high', 20, 100, 3000, 'hg-tag:kettu:codex'),
        )
        self.con.commit()
        rep = codex_quality.build_codex_quality(accounts, usage_db_path=self.db_path, probes_path=self.probes_path, now_ms=now)
        self.assertEqual(rep['accounts']['a1']['status'], 'critical')
        self.assertEqual(rep['accounts']['a1']['routing_badge'], '换模异常')

    def test_iq_exam_scoring_and_secret_redaction(self):
        suite = codex_quality._build_iq_suite(seed=42)
        self.assertEqual(len(suite), 4)
        self.assertEqual([t['id'] for t in suite], ['csp_logic', 'graph_parity', 'strict_hard', 'str_hard'])

        fake_account = {'id': 'a1', 'provider': 'codex', 'name': 'codex-1.json', 'disabled': False}
        fake_disk = {'access_token': 'SECRET-TOKEN-123', 'account_id': 'acc-123'}
        opaque_turn = 'SECRET_TURN_' + ('Z' * 768)

        # Simulate 4/4 pass with 500 total reasoning tokens (healthy Astra)
        answers = ['ok1', 'ok2', 'ok3', 'ok4']
        idx = [0]

        def fake_opener(req, timeout=90):
            i = idx[0]
            idx[0] += 1
            sse = [
                'data: ' + json.dumps({'type': 'response.created', 'response': {'model': 'gpt-6.3-astra'}}) + '\n',
                'data: ' + json.dumps({'type': 'response.output_text.delta', 'delta': answers[i]}) + '\n',
                'data: ' + json.dumps({'type': 'response.completed', 'response': {'model': 'gpt-6.3-astra', 'usage': {'input_tokens': 150, 'output_tokens': 150, 'output_tokens_details': {'reasoning_tokens': 125}}}}) + '\n',
            ]
            return _FakeHTTPResponse(200, {'X-Codex-Turn-State': opaque_turn, 'X-Codex-Safety-Buffering-Enabled': 'true', 'X-Codex-Safety-Buffering-Faster-Model': 'gpt-6-luna'}, sse)

        mock_suite = [
            {'id': f't{i}', 'label': f'T{i}', 'prompt': 'p', 'check': lambda txt, k=i: txt == answers[k]}
            for i in range(4)
        ]
        with mock.patch.object(backend, 'find_account', return_value=fake_account),              mock.patch.object(backend, '_load_disk_cred', return_value=fake_disk),              mock.patch.object(codex_quality, '_build_iq_suite', return_value=mock_suite):
            res = codex_quality.probe_codex_account('a1', mode='iq', probes_path=self.probes_path, opener=fake_opener, cooldown_sec=60)
            self.assertEqual(res['probe']['passed_tasks'], 4)
            self.assertEqual(res['probe']['total_tasks'], 4)
            self.assertEqual(res['probe']['total_reasoning_tokens'], 500)
            self.assertEqual(res['probe']['turn_state_bytes'], 780)

        rep = codex_quality.build_codex_quality([fake_account], usage_db_path=self.db_path, probes_path=self.probes_path)
        self.assertEqual(rep['accounts']['a1']['iq_status'], 'healthy')
        self.assertEqual(rep['accounts']['a1']['iq_badge'], 'IQ 4/4')
        self.assertEqual(rep['accounts']['a1']['routing_badge'], '安全缓冲')

        raw_saved = self.probes_path.read_text(encoding='utf-8')
        self.assertNotIn('SECRET-TOKEN-123', raw_saved)
        self.assertNotIn('SECRET_TURN_', raw_saved)


if __name__ == '__main__':
    unittest.main()
