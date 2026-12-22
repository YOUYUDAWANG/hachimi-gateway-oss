"""Tests for CPA plugin patrol, sha256 verification, atomic swap, and auto-rollback."""
import hashlib
import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend
import plugins_manager


def _make_zip(filename: str, payload: bytes) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, payload)
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


class PluginsManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_data = backend.DATA
        backend.DATA = self.root / 'data'
        backend.DATA.mkdir(parents=True, exist_ok=True)
        self.plugins_dir = self.root / 'plugins'
        sys_name, arch, ext = plugins_manager._platform_tag()
        self.plat_dir = self.plugins_dir / sys_name / arch
        self.plat_dir.mkdir(parents=True, exist_ok=True)
        self.ext = ext
        self.sys_name = sys_name
        self.arch = arch
        self.log_dir = self.root / 'logs'
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.root / 'cliproxyapi.conf'
        self.cfg_path.write_text(
            f'plugins:\n'
            f'  enabled: true\n'
            f'  dir: "{self.plugins_dir}"\n'
            f'  configs:\n'
            f'    aistudio2api:\n'
            f'      enabled: true\n'
            f'    cpa-quota-estimator:\n'
            f'      enabled: true\n'
            f'      store:\n'
            f'        name: CPA Quota Estimator\n'
            f'        version: 0.21.4\n'
            f'        release-tag: v0.21.4\n'
            f'        repository: https://github.com/Autsunset/cpa-quota-estimator\n',
            encoding='utf-8',
        )
        # Plain file plugin: aistudio2api
        (self.plat_dir / f'aistudio2api.{ext}').write_bytes(b'\xcf\xfa\xed\xfe' + b'OLD_AI' * 1000)
        # Symlinked plugin: cpa-quota-estimator
        old_est = self.plat_dir / f'cpa-quota-estimator-v0.21.4.{ext}'
        old_est.write_bytes(b'\xcf\xfa\xed\xfe' + b'OLD_EST' * 1000)
        os.symlink(old_est.name, self.plat_dir / f'cpa-quota-estimator.{ext}')
        os.symlink(f'{sys_name}/{arch}/{old_est.name}', self.plugins_dir / f'cpa-quota-estimator.{ext}')
        (self.log_dir / 'hg.stderr.log').write_text(
            '[2026-12-01 12:00:00] [info ] pluginhost: plugin registered plugin_id=aistudio2api plugin_name=aistudio2api version=1.2.6 path=x\n'
            '[2026-12-01 12:00:00] [info ] pluginhost: plugin registered plugin_id=cpa-quota-estimator plugin_name=CPA Quota Estimator version=0.21.4 path=y\n',
            encoding='utf-8',
        )
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                'HG_CPA_CONFIG': str(self.cfg_path),
                'HG_CORE_LOG_DIR': str(self.log_dir),
                'HG_DISABLE_NOTIFY': '1',
            },
        )
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        backend.DATA = self.old_data
        self.tmp.cleanup()

    def test_discover_and_check_detects_both_plugins(self):
        found = {p['id']: p for p in plugins_manager.discover_installed_plugins()}
        self.assertEqual(found['aistudio2api']['current_version'], '1.2.6')
        self.assertEqual(found['aistudio2api']['repo'], 'jianli9158/cpa-plugin-aistudio2api')
        self.assertEqual(found['cpa-quota-estimator']['current_version'], '0.21.4')
        self.assertTrue(found['cpa-quota-estimator']['is_symlink'])

        fake_releases = {
            'jianli9158/cpa-plugin-aistudio2api': {
                'latest_tag': 'v1.2.16', 'latest_version': '1.2.16',
                'published_at': '2026-11-30T05:00:00Z', 'release_url': 'https://example/1',
                'asset_name': f'aistudio2api_1.2.16_{self.sys_name}_{self.arch}.zip',
                'download_url': 'https://example/1.zip', 'sha256': 'a' * 64,
            },
            'Autsunset/cpa-quota-estimator': {
                'latest_tag': 'v0.23.0', 'latest_version': '0.23.0',
                'published_at': '2026-11-18T02:00:00Z', 'release_url': 'https://example/2',
                'asset_name': f'cpa-quota-estimator_0.23.0_{self.sys_name}_{self.arch}.zip',
                'download_url': 'https://example/2.zip', 'sha256': 'b' * 64,
            },
        }
        with mock.patch.object(plugins_manager, 'fetch_latest_release', side_effect=lambda r: fake_releases[r]):
            res = plugins_manager.check_plugins(force=True)
        self.assertEqual(res['updates_count'], 2)
        by_id = {p['id']: p for p in res['plugins']}
        self.assertTrue(by_id['aistudio2api']['has_update'])
        self.assertTrue(by_id['cpa-quota-estimator']['has_update'])

    def test_upgrade_rejects_bad_sha256(self):
        zbytes, _ = _make_zip(f'aistudio2api.{self.ext}', b'\xcf\xfa\xed\xfe' + b'NEW' * 2000)
        rel = {
            'latest_tag': 'v1.2.16', 'latest_version': '1.2.16',
            'published_at': '', 'release_url': '', 'asset_name': 'a.zip',
            'download_url': 'https://example/a.zip', 'sha256': '0' * 64,
        }
        with mock.patch.object(plugins_manager, 'fetch_latest_release', return_value=rel), \
             mock.patch.object(plugins_manager, '_http_get_bytes', return_value=zbytes):
            with self.assertRaises(backend.Rejected) as ctx:
                plugins_manager.upgrade_plugin('aistudio2api')
            self.assertIn('sha256', str(ctx.exception))

    def test_upgrade_symlink_plugin_and_updates_config(self):
        new_bin = b'\xcf\xfa\xed\xfe' + b'NEW_EST' * 2000
        zbytes, sha = _make_zip(f'cpa-quota-estimator.{self.ext}', new_bin)
        rel = {
            'latest_tag': 'v0.23.0', 'latest_version': '0.23.0',
            'published_at': '', 'release_url': '', 'asset_name': 'e.zip',
            'download_url': 'https://example/e.zip', 'sha256': sha,
        }
        with mock.patch.object(plugins_manager, 'fetch_latest_release', return_value=rel), \
             mock.patch.object(plugins_manager, '_http_get_bytes', return_value=zbytes), \
             mock.patch.object(plugins_manager, '_restart_core_service') as restart_mock, \
             mock.patch.object(plugins_manager, '_verify_plugin_after_restart', return_value=(True, 'HTTP 200')):
            res = plugins_manager.upgrade_plugin('cpa-quota-estimator')
        self.assertEqual(res['version'], '0.23.0')
        self.assertEqual(restart_mock.call_count, 1)
        self.assertEqual(os.readlink(self.plat_dir / f'cpa-quota-estimator.{self.ext}'), f'cpa-quota-estimator-v0.23.0.{self.ext}')
        self.assertIn('version: 0.23.0', self.cfg_path.read_text(encoding='utf-8'))
        self.assertIn('release-tag: v0.23.0', self.cfg_path.read_text(encoding='utf-8'))

    def test_detect_log_versions_prefers_newest_timestamp_across_files(self):
        (self.log_dir / 'hg.stderr.log').write_text(
            '[2026-12-01 15:04:00] [info ] pluginhost: plugin registered plugin_id=aistudio2api plugin_name=aistudio2api version=1.2.16 path=x\n',
            encoding='utf-8',
        )
        (self.log_dir / 'hg.stdout.log').write_text(
            '[2026-11-21 01:08:03] [info ] pluginhost: plugin registered plugin_id=aistudio2api plugin_name=aistudio2api version=1.2.6 path=x\n',
            encoding='utf-8',
        )
        self.assertEqual(plugins_manager._detect_log_versions()['aistudio2api'], '1.2.16')

    def test_upgrade_auto_rolls_back_on_verify_failure(self):
        orig_bytes = (self.plat_dir / f'aistudio2api.{self.ext}').read_bytes()
        new_bin = b'\xcf\xfa\xed\xfe' + b'BROKEN_AI' * 2000
        zbytes, sha = _make_zip(f'aistudio2api.{self.ext}', new_bin)
        rel = {
            'latest_tag': 'v1.2.16', 'latest_version': '1.2.16',
            'published_at': '', 'release_url': '', 'asset_name': 'a.zip',
            'download_url': 'https://example/a.zip', 'sha256': sha,
        }
        with mock.patch.object(plugins_manager, 'fetch_latest_release', return_value=rel), \
             mock.patch.object(plugins_manager, '_http_get_bytes', return_value=zbytes), \
             mock.patch.object(plugins_manager, '_restart_core_service') as restart_mock, \
             mock.patch.object(plugins_manager, '_verify_plugin_after_restart', return_value=(False, 'timeout')):
            with self.assertRaises(backend.Rejected) as ctx:
                plugins_manager.upgrade_plugin('aistudio2api')
            self.assertIn('回滚', str(ctx.exception))
        self.assertEqual(restart_mock.call_count, 2)
        self.assertEqual((self.plat_dir / f'aistudio2api.{self.ext}').read_bytes(), orig_bytes)


if __name__ == '__main__':
    unittest.main()
