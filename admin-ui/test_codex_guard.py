from pathlib import Path
import tempfile
import unittest

import codex_guard as guard

NOW = 1_800_000_000_000
HOUR = 3600 * 1000
HIDDEN = ['gpt-image-2', 'gpt-5.6-luna']
LIMITED = guard.TEXT_PATTERNS + ['gpt-image-2']


def fp(verdict='match', *, age=0, status=200, buffered=None, best='gpt-5.6-luna'):
    entry = {'http_status': status, 'observed_at_ms': NOW - age}
    if status == 200:
        entry.update(verdict=verdict, best_model=best if verdict == 'mismatch' else 'gpt-6.3-astra',
                     safety_buffering_enabled=verdict != 'mismatch' if buffered is None else buffered)
    return entry


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'guard.json'
        self.accounts = [self.account('bad'), self.account('good')]
        self.quality = {'bad': {'last_fingerprint_probe': fp(age=7 * HOUR)}, 'good': {'last_fingerprint_probe': fp(age=HOUR)}}
        self.probed = []

    def account(self, aid, **extra):
        return {'id': aid, 'provider': 'codex', 'kind': 'oauth', 'enabled': True, 'excluded_models': [], 'health': 'ok', **extra}

    def write(self, aid, new, expected):
        a = next(a for a in self.accounts if a['id'] == aid)
        self.assertEqual(a['excluded_models'], expected)
        a['excluded_models'] = list(new)

    def tick(self, *results):
        queue = list(results)

        def probe(aid):
            self.probed.append(aid)
            entry = queue.pop(0)
            if isinstance(entry, Exception):
                raise entry
            self.quality[aid] = {'last_fingerprint_probe': entry}
            return entry

        snap = {'config_available': True, 'accounts': self.accounts, 'model_governance': {'excluded_models': {'codex': HIDDEN}}}
        out = guard.tick(snap, self.quality, probe, self.write, now_ms=NOW, sleep=lambda s: None, path=self.path)
        self.assertEqual(queue, [])
        return out

    def test_confirmed_swap_limits_to_visible_image_models(self):
        self.assertEqual(self.tick(fp('mismatch'), fp('mismatch')), [('bad', 'limited')])
        self.assertEqual(self.accounts[0]['excluded_models'], LIMITED)
        self.assertTrue(guard.describe(self.accounts, self.path)['bad']['limited'])
        self.assertEqual(self.accounts[1]['excluded_models'], [])

    def test_one_signal_or_an_unconfirmed_result_never_limits(self):
        for results in (
            [fp('mismatch', buffered=True)],
            [fp('unknown', buffered=False)],
            [fp('uncertain', buffered=False)],
            [fp(status=429)],
            [fp('mismatch'), fp('match')],
            [fp('mismatch'), fp(status=429)],
            [fp('mismatch'), fp('mismatch', best='gpt-6-luna')],
            [RuntimeError('network')],
        ):
            self.quality['bad'] = {'last_fingerprint_probe': fp(age=7 * HOUR)}
            self.assertEqual(self.tick(*results), [])
            self.assertEqual(self.accounts[0]['excluded_models'], [])

    def test_last_text_account_is_reported_but_not_limited(self):
        for other in ({'enabled': False}, {'requires_sign_in': True}, {'unavailable': True}, {'excluded_models': LIMITED}):
            self.accounts = [self.account('bad'), self.account('good', **other)]
            verdict = 'mismatch' if other.get('excluded_models') else 'match'
            self.quality['good'] = {'last_fingerprint_probe': fp(verdict, age=HOUR)}
            self.quality['bad'] = {'last_fingerprint_probe': fp(age=7 * HOUR)}
            self.assertEqual(self.tick(fp('mismatch'), fp('mismatch')), [('bad', 'blocked')])
            self.assertEqual(self.accounts[0]['excluded_models'], [])
        self.assertTrue(guard.describe(self.accounts, self.path)['bad']['blocked'])

    def test_two_matching_rounds_restore_the_previous_list(self):
        self.accounts[0]['excluded_models'] = ['gpt-6.1-terra']
        self.tick(fp('mismatch'), fp('mismatch'))
        for entry, expected in ((fp(), []), (fp('mismatch'), []), (fp(), []), (fp(status=429), []), (fp(), [('bad', 'restored')])):
            self.quality['bad']['last_fingerprint_probe']['observed_at_ms'] = NOW - 7 * HOUR
            self.assertEqual(self.tick(entry), expected)
        self.assertEqual(self.accounts[0]['excluded_models'], ['gpt-6.1-terra'])

    def test_account_limited_by_hand_is_adopted_and_restored(self):
        self.accounts[0]['excluded_models'] = list(LIMITED)
        self.tick(fp(age=HOUR))
        self.assertEqual(self.tick(fp()), [('bad', 'restored')])
        self.assertEqual(self.accounts[0]['excluded_models'], [])

    def test_manual_release_wins_until_the_fingerprint_matches(self):
        self.tick(fp('mismatch'), fp('mismatch'))
        self.accounts[0]['excluded_models'] = []
        self.quality['bad'] = {'last_fingerprint_probe': fp('mismatch', age=7 * HOUR)}
        self.assertEqual(self.tick(fp('mismatch')), [])
        self.assertTrue(guard.describe(self.accounts, self.path)['bad']['paused'])
        self.quality['bad'] = {'last_fingerprint_probe': fp(age=7 * HOUR)}
        self.tick(fp(age=7 * HOUR))
        self.assertEqual(self.tick(fp('mismatch'), fp('mismatch')), [('bad', 'limited')])

    def test_probe_schedule(self):
        recent = {'last_fingerprint_probe': fp(age=HOUR)}
        login = {'last_refresh': '2027-01-15T07:59:00+00:00'}  # one minute before NOW
        dead = {'last_fingerprint_probe': fp(age=HOUR, status=401)}
        for extra, quality, expected in (
            ({}, recent, []),
            ({}, {**recent, 'routing_status': 'suspect'}, ['bad']),
            ({}, {'last_fingerprint_probe': fp(age=60_000), 'routing_status': 'suspect'}, []),
            (login, recent, ['bad']),
            ({}, dead, []),
            (login, dead, ['bad']),
            ({'requires_sign_in': True, **login}, recent, []),
            ({'enabled': False}, {}, []),
            ({}, {}, ['bad']),
        ):
            self.accounts[0] = self.account('bad', **extra)
            self.quality['bad'] = quality
            self.probed = []
            self.tick(*[fp()] * len(expected))
            self.assertEqual(self.probed, expected, (extra, quality))

    def test_nothing_happens_without_the_gateway_config(self):
        self.assertEqual(guard.tick({'config_available': False, 'accounts': self.accounts}, {}, None, None, path=self.path), [])


if __name__ == '__main__':
    unittest.main()
