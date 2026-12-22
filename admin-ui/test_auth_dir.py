"""A scripts/init-local.py install keeps credentials beside its data, not in ~/.cli-proxy-api."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import backend
import backup
import codex_quality


class AuthDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / 'home'
        self.data = Path(tmp.name) / '.hg-local'
        self.local = self.data / 'auths'
        self.shared = self.home / '.cli-proxy-api'
        for folder in (self.local, self.shared):
            folder.mkdir(parents=True)
        self.cred = {'type': 'codex', 'email': 'a@example.org', 'access_token': 'local', 'account_id': 'acc', 'excluded_models': ['gpt-6*']}
        (self.local / 'codex-a.json').write_text(json.dumps(self.cred))
        for p in (patch.object(backend, 'HOME', self.home), patch.object(backend, 'DATA', self.data)):
            p.start()
            self.addCleanup(p.stop)

    def test_local_install_reads_its_own_folder(self):
        self.assertEqual(backend._load_disk_cred('codex-a.json')['access_token'], 'local')
        self.assertEqual(backend._account_fields({}, backend._load_disk_cred('codex-a.json'))['excluded_models'], ['gpt-6*'])
        self.assertEqual([a['email'] for a in backend.collect(data_dir=self.data, home_dir=self.home)['accounts']], ['a@example.org'])

    def test_codex_probe_finds_the_token(self):
        used = []

        def call(token, account, *_args, **_kw):
            used.append((token, account))
            return {'http_status': 200, 'reply_text': 'OK'}

        with patch.object(backend, 'find_account', return_value={'id': 'x', 'name': 'codex-a.json', 'provider': 'codex', 'kind': 'oauth'}), \
                patch.object(codex_quality, '_execute_codex_call', side_effect=call):
            codex_quality.probe_codex_account('x', mode='light', probes_path=self.data / 'probes.json', cooldown_sec=0)
        self.assertEqual(used, [('local', 'acc')])

    def test_backup_includes_local_credentials_and_config(self):
        (self.data / 'config.yaml').write_text('config-version: 8\n')
        backend.init_store()
        with patch.object(backup, 'ROOT', self.data / 'backups'), patch.object(backup, 'STATUS', self.data / 'status.json'), \
                patch.object(backend, 'KEY_FILE', self.data / 'none'), patch.object(backend, 'ADMIN_CREDENTIAL', self.data / 'none'), \
                patch('os.umask'), patch('os.nice'), patch('time.sleep'):
            backup.worker()
        saved = [p for p in self.data.rglob('private/credentials/codex-a.json')]
        self.assertEqual(len(saved), 1)
        self.assertEqual((saved[0].parents[1] / 'gateway-config.yaml').read_text(), 'config-version: 8\n')

    def test_shared_folder_and_override_still_work(self):
        (self.shared / 'codex-b.json').write_text('{"access_token": "shared"}')
        with patch.object(backend, 'DATA', self.home / 'data'):
            self.assertEqual(backend._load_disk_cred('codex-b.json')['access_token'], 'shared')
        with patch.dict(os.environ, {'HGE_AUTH_DIR': str(self.shared)}):
            self.assertEqual(backend._load_disk_cred('codex-b.json')['access_token'], 'shared')


if __name__ == '__main__':
    unittest.main()
