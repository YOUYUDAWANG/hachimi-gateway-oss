"""Private, local, asynchronous recovery bundles. Never downloadable over HTTP."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

import backend

ROOT = backend.DATA / 'backups'
STATUS = backend.DATA / 'backup-status.json'
KEEP_BACKUPS = int(os.getenv('HGE_BACKUP_KEEP', '14'))


@contextmanager
def database(*args, **kwargs):
    connection = sqlite3.connect(*args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def status():
    try:
        return json.loads(STATUS.read_text())
    except (OSError, ValueError):
        return {'status': 'none'}


def write_status(value):
    STATUS.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = STATUS.with_suffix('.tmp')
    tmp.write_text(json.dumps(value))
    tmp.chmod(0o600)
    tmp.replace(STATUS)


def prune_backups(keep=KEEP_BACKUPS, root=None):
    target_root = Path(root) if root is not None else ROOT
    if keep <= 0 or not target_root.exists():
        return 0
    completed = []
    for entry in target_root.iterdir():
        if not entry.is_dir() or entry.name.startswith('.'):
            continue
        if (entry / 'manifest.json').is_file():
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            completed.append((mtime, entry.name, entry))
    completed.sort(key=lambda item: (item[0], item[1]), reverse=True)
    removed = 0
    for _, _, stale_dir in completed[keep:]:
        try:
            shutil.rmtree(stale_dir)
            removed += 1
        except OSError:
            pass
    return removed


def start(min_interval=300):
    old = status()
    if old.get('status') == 'running':
        try:
            os.kill(old['pid'], 0)
            raise backend.Rejected('备份正在进行', 409)
        except (ProcessLookupError, KeyError, TypeError):
            pass
    if min_interval > 0 and time.time() - old.get('started', 0) < min_interval:
        raise backend.Rejected('两次备份至少间隔 5 分钟', 429)
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), 'worker'],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    write_status({'status': 'running', 'pid': process.pid, 'started': time.time()})
    return {'status': 'running'}


def auto_start_if_due(interval_seconds=86400, now_fn=time.time):
    cur = status()
    now_sec = now_fn()
    if cur.get('status') == 'running':
        try:
            os.kill(cur['pid'], 0)
            return False
        except (ProcessLookupError, KeyError, TypeError):
            pass
    completed_ms = cur.get('completed_at')
    if isinstance(completed_ms, (int, float)) and (now_sec - completed_ms / 1000.0) < interval_seconds:
        return False
    started_sec = cur.get('started')
    if isinstance(started_sec, (int, float)) and (now_sec - started_sec) < 3600:
        return False
    try:
        start(min_interval=300)
        return True
    except backend.Rejected:
        return False


def copy_db(source, target):
    with database('file:' + str(source) + '?mode=ro', uri=True, timeout=0.5) as src, database(target) as dst:
        deadline = time.monotonic() + 30

        def progress(_status, remaining, _total):
            if time.monotonic() > deadline:
                raise RuntimeError('backup deadline')
            if remaining:
                time.sleep(0.01)

        src.backup(dst, pages=64, progress=progress, sleep=0.05)
        if dst.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('integrity')
    target.chmod(0o600)


def worker():
    os.umask(0o077)
    try:
        os.nice(10)
    except OSError:
        pass
    # Allow the parent to publish the running state before the worker completes.
    time.sleep(0.3)
    started = time.time()
    name = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + uuid.uuid4().hex[:6]
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = ROOT / ('.partial-' + name)
    folder.mkdir(mode=0o700)
    try:
        if shutil.disk_usage(ROOT).free < 200 * 1024 * 1024:
            raise RuntimeError('disk space')
        for filename in ('observations.sqlite', 'preferences.sqlite'):
            source = backend.DATA / filename
            if source.exists():
                copy_db(source, folder / filename)
        # Recovery secrets remain private on the server; never return them to the UI.
        secrets_dir = folder / 'private'
        secrets_dir.mkdir(mode=0o700)
        local_config = backend.DATA / 'config.yaml'
        paths = {
            'gateway-config.yaml': local_config if local_config.is_file() else Path('/opt/homebrew/etc/cliproxyapi.conf'),
            'management-key': backend.KEY_FILE,
            'admin-credential.json': backend.ADMIN_CREDENTIAL,
        }
        for name_, source in paths.items():
            if source.exists():
                shutil.copyfile(source, secrets_dir / name_)
                (secrets_dir / name_).chmod(0o600)
        auth = secrets_dir / 'credentials'
        auth.mkdir(mode=0o700)
        for source in backend.auth_dir().glob('*.json'):
            if source.is_symlink():
                continue
            if source.stat().st_size > 2 * 1024 * 1024:
                raise RuntimeError('oversize credential')
            shutil.copyfile(source, auth / source.name)
            (auth / source.name).chmod(0o600)
        manifest = {
            'version': 1,
            'created_at': int(time.time() * 1000),
            'scope': 'HGE preferences/quota observations, gateway config/credentials, independent HGE login verifier',
            'excluded': [
                'HGE full request history database (retained separately)',
                'atomic OAuth token rotation snapshot',
            ],
            'files': {
                str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in folder.rglob('*') if p.is_file()
            },
        }
        (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2))
        for path, digest in manifest['files'].items():
            if hashlib.sha256((folder / path).read_bytes()).hexdigest() != digest:
                raise RuntimeError('checksum')
        final = ROOT / name
        folder.rename(final)
        pruned = prune_backups(keep=KEEP_BACKUPS, root=ROOT)
        write_status({
            'status': 'ok',
            'started': started,
            'completed_at': int(time.time() * 1000),
            'name': name,
            'files': len(manifest['files']),
            'bytes': sum(p.stat().st_size for p in final.rglob('*') if p.is_file()),
            'pruned': pruned,
            'retained_limit': KEEP_BACKUPS,
            'verified': True,
            'scope': '配置、凭证、登录配置、HGE 额度与应用名称；不含原管理器请求历史',
        })
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        write_status({'status': 'error', 'started': started, 'error': '备份未完成，未生成可用恢复包'})


if __name__ == '__main__' and sys.argv[1:] == ['worker']:
    worker()
