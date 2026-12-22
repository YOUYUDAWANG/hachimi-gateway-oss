"""Independent HGE telemetry writer; subscriber output is sanitized before spooling."""
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time

import backend
import insights
import sanitize
import storage

ROOT = backend.DATA
DB = ROOT / 'usage.sqlite'
STATUS = ROOT / 'collector-status.json'
SPOOL = ROOT / 'collector-spool'
STOP = threading.Event()

CHECKPOINT_WRITE_INTERVAL = 500
CHECKPOINT_SECONDS = 600
IDLE_TRUNCATE_SECONDS = 45


def status(value):
    tmp = STATUS.with_suffix('.tmp')
    tmp.write_text(json.dumps(value))
    tmp.chmod(0o600)
    tmp.replace(STATUS)


def db_open():
    db = sqlite3.connect(DB, timeout=60)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('PRAGMA busy_timeout=60000')
    return db


def ensure_schema(db):
    columns = {r[1] for r in db.execute('PRAGMA table_info(usage_events)')}
    if not {'event_hash', 'normalized_total_input_tokens'} <= columns:
        raise RuntimeError('storage not migrated')
    with db:
        for name in ('fail_summary', 'decision_json', 'pool_account_id'):
            if name not in columns:
                db.execute(f'ALTER TABLE usage_events ADD COLUMN {name} TEXT')
        db.execute('CREATE TABLE IF NOT EXISTS hge_collector_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)')


def refresh_accounts(db):
    accounts = {}
    ids = {}

    def remember(index, aid, account):
        idx = str(index or '').strip()
        if not idx or not aid:
            return
        if ids.setdefault(idx, aid) != aid:
            ids[idx] = ''
            accounts.pop(idx, None)
        else:
            accounts[idx] = account

    for a in backend.credentials():
        remember(a.get('auth_index'), backend.opaque(a['name']), a)
    try:
        config = backend.management('/config/api-keys')
    except Exception:
        # A missing API-key listing must not interrupt OAuth usage collection.
        config = {}
    if not isinstance(config, dict):
        config = {}
    for provider, groups in config.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get('keys'), list):
                continue
            for key in group['keys']:
                if not isinstance(key, dict):
                    continue
                aid = backend._api_key_account_id(provider, group, key)
                remember(key.get('auth_index'), aid, {'pool_id': aid})

    # Resolve old index-only events without storing key material or consulting
    # the live gateway on history reads. Ambiguous historical aliases stay unset.
    with db:
        db.executemany(
            """INSERT INTO hge_collector_meta(key,value) VALUES (?,?)
               ON CONFLICT(key) DO UPDATE SET value=''
               WHERE value<>excluded.value AND value<>''""",
            [('pool:' + backend.opaque('auth:' + idx), aid) for idx, aid in ids.items()],
        )
    return accounts


class WalCheckpointer:
    """Bounds -wal file growth via periodic PASSIVE checkpoints and idle TRUNCATE."""

    def __init__(self, write_limit=CHECKPOINT_WRITE_INTERVAL, interval_sec=CHECKPOINT_SECONDS,
                 idle_sec=IDLE_TRUNCATE_SECONDS, clock=time.monotonic):
        self.write_limit = write_limit
        self.interval_sec = interval_sec
        self.idle_sec = idle_sec
        self.clock = clock
        now = self.clock()
        self.writes_since_passive = 0
        self.last_passive_at = now
        self.last_write_at = now
        self.truncated_since_last_write = False

    def on_write(self, db, count=1):
        now = self.clock()
        if count > 0:
            self.writes_since_passive += count
            self.last_write_at = now
            self.truncated_since_last_write = False
        if self.writes_since_passive >= self.write_limit or (now - self.last_passive_at) >= self.interval_sec:
            try:
                db.execute('PRAGMA wal_checkpoint(PASSIVE)')
                self.writes_since_passive = 0
                self.last_passive_at = now
                return 'PASSIVE'
            except sqlite3.Error:
                return None
        return None

    def on_idle(self, db):
        now = self.clock()
        if not self.truncated_since_last_write and (now - self.last_write_at) >= self.idle_sec:
            try:
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                self.writes_since_passive = 0
                self.last_passive_at = now
                self.truncated_since_last_write = True
                return 'TRUNCATE'
            except sqlite3.Error:
                return None
        if (now - self.last_passive_at) >= self.interval_sec and self.writes_since_passive > 0:
            return self.on_write(db, 0)
        return None


def persist(db, record, accounts):
    if not record.get('event_hash') or not record.get('timestamp_ms') or not record.get('model'):
        raise ValueError('incomplete event')
    record = dict(record)
    record.pop('decision_json', None)
    record.pop('pool_account_id', None)
    decision = insights.safe_decision(record.pop('decision', None))
    if decision:
        record['decision_json'] = json.dumps(decision, separators=(',', ':'))
    a = accounts.get(str(record.get('auth_index') or ''))
    if a and a.get('pool_id'):
        record['pool_account_id'] = a['pool_id']
        a = None
    if a:
        record.update(
            auth_file_snapshot=a['name'],
            auth_label_snapshot=a.get('email') or a.get('label') or '',
            auth_provider_snapshot=a['provider'],
            auth_snapshot_at_ms=int(time.time() * 1000),
        )

    # Defense-in-depth sanitization for fail_summary; raw_json and fail_body are never stored.
    raw_summary = record.get('fail_summary')
    is_failed = bool(record.get('failed')) or (
        isinstance(record.get('fail_status_code'), int) and not isinstance(record.get('fail_status_code'), bool)
        and record['fail_status_code'] >= 400
    )
    if isinstance(raw_summary, str) and raw_summary.strip():
        record['fail_summary'] = sanitize.sanitize_text(raw_summary.strip(), max_len=500, single_line=True)
    elif is_failed and isinstance(record.get('fail_body'), str) and record['fail_body'].strip():
        record['fail_summary'] = sanitize.extract_fail_summary(
            None, record['fail_body'], record.get('fail_status_code')
        )
    elif 'fail_summary' in record:
        record['fail_summary'] = ''

    raw_ua = record.get('user_agent')
    if isinstance(raw_ua, str) and raw_ua.strip():
        record['user_agent'] = sanitize.sanitize_text(raw_ua.strip(), max_len=256, single_line=True)
    elif 'user_agent' in record:
        record['user_agent'] = ''

    raw_meta = record.get('response_metadata')
    if isinstance(raw_meta, dict) and raw_meta and not record.get('response_metadata_json'):
        compact = {}
        for k in ('routing', 'quota', 'errors', 'trace'):
            if isinstance(raw_meta.get(k), dict) and raw_meta[k]:
                compact[k] = raw_meta[k]
        if compact:
            encoded = json.dumps(compact, ensure_ascii=False, separators=(',', ':'))
            if len(encoded.encode('utf-8')) <= 4096:
                record['response_metadata_json'] = encoded

    cols = {r[1] for r in db.execute('PRAGMA table_info(usage_events)')}
    excluded = {
        'id', 'raw_json', 'fail_body', 'client_ip', 'x_forwarded_for',
        'source', 'access_token_sha256',
    }
    values = {
        k: v for k, v in record.items()
        if k in cols and k not in excluded and isinstance(v, (str, int, float, bool))
    }
    keys = list(values)
    cursor = db.execute(
        'INSERT INTO usage_events (' + ','.join(keys) + ') VALUES (' + ','.join('?' for _ in keys) + ') '
        'ON CONFLICT(event_hash) DO NOTHING',
        tuple(values[k] for k in keys),
    )
    inserted = cursor.rowcount
    quota = (record.get('response_metadata') or {}).get('quota') or {}
    if a:
        for key in ('primary', 'secondary'):
            w = quota.get(key) or {}
            used = w.get('used_percent')
            minutes = w.get('window_minutes')
            if not backend.number(used) or not 0 <= used <= 100:
                continue
            window = {300: 'five_hour', 1440: 'daily', 10080: 'weekly'}.get(minutes, key)
            reset = w.get('reset_at_ms') or None
            db.execute(
                'INSERT OR IGNORE INTO hge_header_observations VALUES (?,?,?,?,?,?,?,?)',
                (
                    record['event_hash'], backend.opaque(a['name']), window,
                    'codex_main' if a['provider'] == 'codex' else '',
                    100 - used, reset, record['timestamp_ms'], quota.get('plan_type'),
                ),
            )
    return inserted


def is_transient_lock_error(exc):
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return 'locked' in msg or 'busy' in msg


def apply_spool_file(db, path, accounts, checkpointer=None):
    """Persist one spooled telemetry JSON file. Returns (wrote, deferred_by_lock)."""
    record = json.loads(path.read_text())
    try:
        with db:
            wrote = persist(db, record, accounts)
    except sqlite3.OperationalError as exc:
        if is_transient_lock_error(exc):
            print(f'collect_usage: sqlite busy/locked, deferring spool {path.name}: {exc}', file=sys.stderr, flush=True)
            return 0, True
        raise
    path.unlink()
    if checkpointer is not None:
        checkpointer.on_write(db, max(1, wrote))
    return wrote, False


def drain_spool(db, spool_dir, accounts, checkpointer=None):
    """Replay all pending spool files in order until exhausted or blocked by an exclusive lock."""
    total_wrote = 0
    for path in sorted(Path(spool_dir).glob('*.json')):
        wrote, deferred = apply_spool_file(db, path, accounts, checkpointer)
        if deferred:
            return total_wrote, True
        total_wrote += wrote
    return total_wrote, False


def run():
    os.umask(0o077)
    lock = (ROOT / 'collector.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    SPOOL.mkdir(mode=0o700, exist_ok=True)
    storage.init()
    accounts = {}
    last_accounts = 0
    inserted = 0
    errors = 0
    db = db_open()
    checkpointer = WalCheckpointer()
    ensure_schema(db)
    accounts = refresh_accounts(db)
    last_accounts = time.monotonic()
    wrote_initial, _ = drain_spool(db, SPOOL, accounts, checkpointer)
    inserted += wrote_initial
    state = {'state': 'starting', 'started_at': int(time.time() * 1000), 'inserted': inserted, 'errors': 0}
    env = dict(os.environ, HG_MANAGEMENT_KEY_FILE=str(backend.KEY_FILE))
    proc = subprocess.Popen(
        [str(Path(__file__).with_name('hge-subscriber'))],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True,
    )

    def stop(signum, frame):
        STOP.set()
        proc.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for line in proc.stdout:
            if len(line) > 2 * 1024 * 1024:
                raise RuntimeError('oversize telemetry')
            record = json.loads(line)
            now = int(time.time() * 1000)
            control = record.get('control')
            if control:
                state['heartbeat_at'] = now
                if control in ('connected', 'heartbeat'):
                    state['state'] = 'running'
                    wrote_pending, deferred = drain_spool(db, SPOOL, accounts, checkpointer)
                    inserted += wrote_pending
                    if not deferred:
                        checkpointer.on_idle(db)
                if control == 'disconnected':
                    state['state'] = 'reconnecting'
                    state['reconnects'] = state.get('reconnects', 0) + 1
                if control in ('parse_error', 'backlog_error'):
                    errors += 1
                status({**state, 'errors': errors, 'inserted': inserted})
                continue
            path = SPOOL / (record['event_hash'] + '.json')
            with path.open('w') as f:
                json.dump(record, f)
                f.flush()
                os.fsync(f.fileno())
            if time.monotonic() - last_accounts > 60:
                try:
                    accounts = refresh_accounts(db)
                    last_accounts = time.monotonic()
                except Exception:
                    pass
            try:
                wrote_batch, deferred = drain_spool(db, SPOOL, accounts, checkpointer)
                inserted += wrote_batch
            except Exception:
                errors += 1
                status({**state, 'state': 'error', 'errors': errors, 'inserted': inserted})
                raise
            if deferred:
                state.update(state='running', last_event_at=record['timestamp_ms'], heartbeat_at=now)
            else:
                state.update(state='running', last_event_at=record['timestamp_ms'], last_insert_at=now, heartbeat_at=now)
            status({**state, 'errors': errors, 'inserted': inserted})
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        try:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except sqlite3.Error:
            pass
        db.close()
        status({**state, 'state': 'stopped', 'inserted': inserted, 'errors': errors})


if __name__ == '__main__':
    run()
