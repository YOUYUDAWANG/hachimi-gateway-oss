"""Explicit isolated HG acceptance: no production credentials or inference calls."""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time


def resolve_gateway_bin(root: Path) -> Path:
    candidates = [
        Path(os.environ['HG_BIN']) if os.getenv('HG_BIN') else None,
        root / 'bin/hachimi-gateway',
        root.parent / 'hachimi-gateway/bin/hachimi-gateway',
        root.parent / 'hg-wt-core/bin/hachimi-gateway',
    ]
    for c in candidates:
        if c and c.is_file():
            return c
    raise FileNotFoundError('hachimi-gateway binary not found for isolated integration test')


def main():
    root = Path(__file__).resolve().parents[1]
    gw_bin = resolve_gateway_bin(root)
    with tempfile.TemporaryDirectory(prefix='hge-admin-test-') as directory:
        temp = Path(directory)
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        key = secrets.token_urlsafe(32)
        key_file = temp / 'management-key'
        key_file.write_text(key)
        key_file.chmod(0o600)
        cfg = temp / 'config.yaml'
        cfg.write_text(f'''config-version: 8
server:
  host: "127.0.0.1"
  port: {port}
  discovery:
    enabled: false
management:
  allow-remote: false
  secret-key: "{key}"
  disable-control-panel: true
access:
  api-keys: ["test-client-initial"]
oauth:
  auth-dir: "{temp / '.cli-proxy-api'}"
api-keys:
  openai-compatibility: []
''')
        env = dict(os.environ, HOME=str(temp), XDG_CONFIG_HOME=str(temp / 'config'), XDG_DATA_HOME=str(temp / 'data'))
        for name in list(env):
            if name.startswith(('PGSTORE_', 'GITSTORE_', 'OBJECTSTORE_', 'HOME_JWT')):
                env.pop(name)
        with (temp / 'log').open('w') as log:
            process = subprocess.Popen(
                [str(gw_bin), '-local-model', '-config', str(cfg)],
                cwd=temp, env=env, stdout=log, stderr=log,
            )
            try:
                import backend
                backend.BASE_URL = f'http://127.0.0.1:{port}'
                backend.KEY_FILE = key_file
                backend.HOME = temp
                backend.DATA = temp / 'hge-data'
                backend.HISTORY_DB = backend.DATA / 'usage.sqlite'
                backend.init_store()

                for _ in range(80):
                    try:
                        backend.credentials()
                        break
                    except Exception:
                        time.sleep(0.2)
                else:
                    raise RuntimeError('isolated HG not ready')

                # 1. Legacy API key quick-add + enable/disable
                backend.add_api_key({
                    'provider': 'claude',
                    'name': 'test-group',
                    'key': 'synthetic-key-not-real',
                    'base_url': 'https://api.anthropic.com',
                    'models': ['synthetic-model'],
                })
                config = backend.management('/config/api-keys')
                assert len(config['claude']) == 1
                a = backend.api_accounts(config)[0]
                backend.set_status(a['id'], True)
                assert not backend.api_accounts(backend.management('/config/api-keys'))[0]['enabled']
                backend.set_status(a['id'], False)
                assert backend.api_accounts(backend.management('/config/api-keys'))[0]['enabled']

                # 2. Full Channel Workbench: loopback bridge + name!=alias + weight + lossless key edit + delete
                backend.save_channel({
                    'provider': 'openai-compatibility',
                    'name': 'trae-cn-local',
                    'base_url': 'http://127.0.0.1:18095/v1',
                    'prefix': 'trae-',
                    'priority': 10,
                    'weight': 3,
                    'headers': {'X-Bridge': 'loopback'},
                    'models': [{'name': 'deepseek-v4', 'alias': 'trae-deepseek-v4'}],
                    'keys': ['sk-bridge-synthetic-1'],
                })
                original = next(c for c in backend.snapshot()['model_governance']['channels']
                                if c['name'] == 'trae-cn-local')
                backend.save_channel({
                    'provider': 'openai-compatibility',
                    'orig_provider': original['provider'],
                    'revision': original['revision'],
                    'index': original['index'],
                    'orig_name': 'trae-cn-local',
                    'name': 'trae-cn-local',
                    'base_url': 'http://127.0.0.1:18095/v1',
                    'priority': 20,
                    'key_weights': {'0': 5},
                    'models': [{'name': 'deepseek-v4.1', 'alias': 'trae-deepseek-v4.1'}],
                    'keep_key_indexes': [0],
                })
                snap = backend.snapshot()
                ch_list = [c for c in snap['model_governance']['channels'] if c['name'] == 'trae-cn-local']
                assert len(ch_list) == 1 and ch_list[0]['priority'] == 20 and ch_list[0]['weight'] == 5
                assert ch_list[0]['models'] == [{'name': 'deepseek-v4.1', 'alias': 'trae-deepseek-v4.1'}]
                assert ch_list[0]['key_count'] == 1
                channel = ch_list[0]
                backend.delete_channel({'provider': channel['provider'], 'orig_provider': channel['provider'],
                                        'index': channel['index'], 'orig_name': channel['name'],
                                        'revision': channel['revision']})

                # 3. Routing, Model Governance, Client Keys & Online YAML with ETag
                backend.save_routing({
                    'strategy': 'weighted-round-robin',
                    'session_affinity': True,
                    'session_affinity_subagents': True,
                    'codex_stream_bootstrap_buffering': True,
                    'force_model_prefix': False,
                    'request_retry': 2,
                    'error_logs_max_files': 25,
                })
                backend.save_model_governance({
                    'aliases': {'codex': [{'name': 'gpt-6.1-terra', 'alias': 'gpt-latest'}]},
                    'excluded_models': {'claude': ['claude-legacy-*']},
                })
                ck = backend.add_client_key({'alias': 'Local CLI'})
                assert ck['key'].startswith('hg-')
                snap2 = backend.snapshot()
                assert snap2['routing']['strategy'] == 'weighted-round-robin'
                assert snap2['routing']['codex_stream_bootstrap_buffering'] is True
                assert snap2['routing']['error_logs_max_files'] == 25
                assert len(snap2['client_keys']) == 2
                backend.delete_client_key({'id': ck['id']})
                # Cannot delete the last remaining client key:
                last_id = backend.snapshot()['client_keys'][0]['id']
                try:
                    backend.delete_client_key({'id': last_id})
                except backend.Rejected as e:
                    assert e.status == 409
                else:
                    raise AssertionError('last client key deletion should be blocked')

                yaml_doc = backend.get_config_yaml()
                assert 'weighted-round-robin' in yaml_doc['yaml'] and yaml_doc['etag']
                saved_yaml = backend.save_config_yaml({'yaml': yaml_doc['yaml'], 'etag': yaml_doc['etag']})
                assert saved_yaml['status'] == 'ok'

                # 4. OAuth Credential Lifecycle: disabled import, duplicate rejection, overwrite, note, fields, export, delete
                doc = {
                    'type': 'codex',
                    'email': 'test-operator@example.com',
                    'access_token': 'synthetic-not-real',
                    'refresh_token': 'synthetic-not-real',
                    'expired': '2099-01-01T00:00:00Z',
                }
                backend.import_document(doc)
                for _ in range(30):
                    files = backend.credentials()
                    if files:
                        break
                    time.sleep(0.1)
                assert len(files) == 1 and files[0]['disabled'] is True
                try:
                    backend.import_document(doc)
                except backend.Rejected as e:
                    assert e.status == 409
                else:
                    raise AssertionError('duplicate accepted without overwrite')

                ow = backend.import_document({**doc, 'priority': 7}, overwrite=True)
                assert ow['overwritten'] is True
                aid = backend.opaque(files[0]['name'])
                note_res = backend.save_account_note({'id': aid, 'note': '测试主号'})
                assert '测试主号 (test-operator@example.com)' == note_res['label']
                backend.patch_account_fields({'id': aid, 'priority': 12, 'weight': 4, 'prefix': 'cx-'})
                exported = backend.export_account(aid)
                assert exported['filename'] == files[0]['name']
                assert exported['document']['email'] == 'test-operator@example.com'
                backend.delete_account(aid)

                # 5. Stale ETag protection
                old, etag = backend.management('/config/api-keys', with_etag=True)
                backend.management('/config/api-keys', {'gemini': []}, method='PATCH', etag=etag)
                try:
                    backend.management('/config/api-keys', old, method='PUT', etag=etag)
                except backend.Rejected:
                    pass
                else:
                    raise AssertionError('stale version accepted')

                print('PASS: full isolated HG backend integration (channels, loopback bridge, routing, governance, client keys, YAML ETag, OAuth lifecycle)')
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == '__main__':
    main()
