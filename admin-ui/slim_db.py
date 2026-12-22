"""Safe SQLite slimming & legacy CPAMP table cleanup for HGE usage.sqlite.

Can be invoked via CLI (`python3 slim_db.py`) or asynchronously via `POST /api/maintenance/slim`.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import threading
import time
import uuid

import backend
import sanitize

MIN_FREE_BYTES = int(2.5 * 1024 ** 3)  # 2.5 GiB safety floor

RETAINED_TABLES = {
    'usage_events',
    'account_quota_snapshots',
    'account_quota_cycles',
    'hge_header_observations',
    'model_prices',
    'model_price_context_tiers',
    'model_price_service_tiers',
    'api_key_aliases',
    'hge_collector_meta',
    'hge_dead_letters',
    'sqlite_sequence',
}

_THREAD_LOCK = threading.Lock()


def status_file(data_dir=None):
    return (Path(data_dir) if data_dir else backend.DATA) / 'slim-status.json'


def db_sizes(db_path=None):
    target = Path(db_path) if db_path else backend.HISTORY_DB
    wal = Path(str(target) + '-wal')
    db_b = target.stat().st_size if target.exists() else 0
    wal_b = wal.stat().st_size if wal.exists() else 0
    return db_b, wal_b


def status(data_dir=None):
    sf = status_file(data_dir)
    try:
        return json.loads(sf.read_text())
    except (OSError, ValueError):
        return {'status': 'idle'}


def write_status(value, data_dir=None):
    sf = status_file(data_dir)
    sf.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = sf.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    tmp.chmod(0o600)
    tmp.replace(sf)


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def backup_sqlite_verified(source_path, target_path, timeout_sec=300):
    source_path = Path(source_path)
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    src = sqlite3.connect('file:' + str(source_path) + '?mode=ro', uri=True, timeout=5)
    dst = sqlite3.connect(target_path, timeout=10)
    try:
        deadline = time.monotonic() + timeout_sec
        def progress(_status, remaining, _total):
            if time.monotonic() > deadline:
                raise RuntimeError('数据库离线备份超时')
            if remaining:
                time.sleep(0.002)
        src.backup(dst, pages=2048, progress=progress, sleep=0.005)
        dst.commit()
        chk = dst.execute('PRAGMA quick_check').fetchone()
        if not chk or chk[0] != 'ok':
            raise RuntimeError('备份文件完整性校验未通过')
    finally:
        dst.close()
        src.close()
    target_path.chmod(0o600)
    return target_path


def verify_existing_backup(backup_path):
    backup_path = Path(backup_path)
    if not backup_path.exists() or not backup_path.is_file() or backup_path.stat().st_size == 0:
        raise backend.Rejected('指定的外部备份快照不存在或为空')
    conn = sqlite3.connect('file:' + str(backup_path) + '?mode=ro', uri=True, timeout=5)
    try:
        chk = conn.execute('PRAGMA quick_check').fetchone()
        if not chk or chk[0] != 'ok':
            raise backend.Rejected('外部备份快照完整性校验失败')
    finally:
        conn.close()
    return backup_path


def run_slim(db_path=None, backup_dir=None, min_free_bytes=MIN_FREE_BYTES, external_backup=None):
    import insights
    target = Path(db_path) if db_path else backend.HISTORY_DB
    data_dir = target.parent
    if not target.exists():
        raise backend.Rejected('历史数据库文件不存在', 404)

    lock_path = data_dir / 'slim.lock'
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_fh = lock_path.open('a')
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        raise backend.Rejected('数据库瘦身维护正在进行中', 409) from None

    started_ms = int(time.time() * 1000)
    before_db, before_wal = db_sizes(target)
    try:
        free_bytes = shutil.disk_usage(data_dir).free
        if free_bytes <= min_free_bytes:
            need_gb = min_free_bytes / (1024 ** 3)
            cur_gb = free_bytes / (1024 ** 3)
            raise backend.Rejected(
                f'磁盘剩余空间不足（当前 {cur_gb:.2f} GB，至少需要 {need_gb:.2f} GB）', 507
            )

        write_status({
            'status': 'running',
            'phase': 'backup',
            'started_at': started_ms,
            'before_bytes': before_db + before_wal,
            'before_db_bytes': before_db,
            'before_wal_bytes': before_wal,
        }, data_dir=data_dir)

        if external_backup is not None:
            verified_backup = verify_existing_backup(external_backup)
        else:
            bdir = Path(backup_dir) if backup_dir else (data_dir / 'backups' / 'slim-snapshots')
            bdir.mkdir(parents=True, exist_ok=True, mode=0o700)
            snap_name = f"usage-pre-slim-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:6]}.sqlite"
            verified_backup = backup_sqlite_verified(target, bdir / snap_name)
            # Keep at most 3 pre-slim snapshots so snapshots themselves do not fill disk.
            snaps = sorted(bdir.glob('usage-pre-slim-*.sqlite'), key=lambda p: p.stat().st_mtime, reverse=True)
            for stale in snaps[3:]:
                try:
                    stale.unlink()
                except OSError:
                    pass

        write_status({
            'status': 'running',
            'phase': 'cleaning',
            'started_at': started_ms,
            'before_bytes': before_db + before_wal,
            'before_db_bytes': before_db,
            'before_wal_bytes': before_wal,
            'backup_file': verified_backup.name,
        }, data_dir=data_dir)

        dropped_tables = []
        backfilled = 0
        cleared_rows = 0

        conn = sqlite3.connect(target, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA busy_timeout=30000')
            conn.execute('PRAGMA foreign_keys=OFF')
            conn.execute('BEGIN IMMEDIATE')
            try:
                rows = conn.execute(
                    "SELECT name, COALESCE(sql, '') AS sql FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
                # Drop virtual tables (e.g. FTS5) first so shadow tables disappear cleanly.
                virtual_First = sorted(
                    rows,
                    key=lambda r: 0 if 'VIRTUAL TABLE' in r['sql'].upper() else 1,
                )
                for r in virtual_First:
                    tname = r['name']
                    if tname in RETAINED_TABLES:
                        continue
                    # Re-check existence in case dropping an FTS parent already removed this shadow table.
                    still_there = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tname,)
                    ).fetchone()
                    if still_there:
                        conn.execute(f'DROP TABLE IF EXISTS {_quote_ident(tname)}')
                        dropped_tables.append(tname)

                ue_exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage_events'"
                ).fetchone()
                if ue_exists:
                    ue_cols = {r[1] for r in conn.execute('PRAGMA table_info(usage_events)')}
                    if 'fail_summary' not in ue_cols:
                        conn.execute('ALTER TABLE usage_events ADD COLUMN fail_summary TEXT')
                        ue_cols.add('fail_summary')

                    if 'fail_body' in ue_cols:
                        has_status_col = 'fail_status_code' in ue_cols
                        status_expr = 'fail_status_code' if has_status_col else 'NULL AS fail_status_code'
                        candidates = conn.execute(
                            f"SELECT rowid AS _rowid, fail_body, {status_expr} FROM usage_events "
                            "WHERE (fail_summary IS NULL OR fail_summary = '') "
                            "AND fail_body IS NOT NULL AND fail_body != ''"
                        ).fetchall()
                        updates = []
                        for c in candidates:
                            summary = sanitize.extract_fail_summary(
                                None, c['fail_body'], c['fail_status_code']
                            )
                            if summary:
                                updates.append((summary, c['_rowid']))
                        if updates:
                            conn.executemany(
                                'UPDATE usage_events SET fail_summary = ? WHERE rowid = ?', updates
                            )
                            backfilled = len(updates)

                    clear_cols = [c for c in ('raw_json', 'fail_body') if c in ue_cols]
                    if clear_cols:
                        set_clause = ', '.join(f'{c} = NULL' for c in clear_cols)
                        where_clause = ' OR '.join(f'{c} IS NOT NULL' for c in clear_cols)
                        cur = conn.execute(f'UPDATE usage_events SET {set_clause} WHERE {where_clause}')
                        cleared_rows = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

                conn.execute('COMMIT')
            except Exception:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise

            write_status({
                'status': 'running',
                'phase': 'vacuum',
                'started_at': started_ms,
                'before_bytes': before_db + before_wal,
                'before_db_bytes': before_db,
                'before_wal_bytes': before_wal,
                'backup_file': verified_backup.name,
                'dropped_tables_count': len(dropped_tables),
                'backfilled_summaries': backfilled,
                'cleared_payload_rows': cleared_rows,
            }, data_dir=data_dir)

            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            conn.execute('VACUUM')
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            chk = conn.execute('PRAGMA quick_check').fetchone()
            quick_check = chk[0] if chk else 'failed'
            if quick_check != 'ok':
                raise RuntimeError(f'VACUUM 后完整性校验异常: {quick_check}')
        finally:
            conn.close()

        after_db, after_wal = db_sizes(target)
        completed_ms = int(time.time() * 1000)
        before_total = before_db + before_wal
        after_total = after_db + after_wal
        result = {
            'status': 'ok',
            'started_at': started_ms,
            'completed_at': completed_ms,
            'before_bytes': before_total,
            'after_bytes': after_total,
            'before_db_bytes': before_db,
            'before_wal_bytes': before_wal,
            'after_db_bytes': after_db,
            'after_wal_bytes': after_wal,
            'reclaimed_bytes': max(0, before_total - after_total),
            'backup_file': verified_backup.name,
            'dropped_tables': dropped_tables,
            'dropped_tables_count': len(dropped_tables),
            'backfilled_summaries': backfilled,
            'cleared_payload_rows': cleared_rows,
            'quick_check': quick_check,
        }
        write_status(result, data_dir=data_dir)
        insights.invalidate_cache()
        return result
    except Exception as exc:
        err_msg = str(exc) if isinstance(exc, backend.Rejected) else '数据库瘦身维护失败，原数据或备份已保留'
        write_status({
            'status': 'error',
            'started_at': started_ms,
            'completed_at': int(time.time() * 1000),
            'before_bytes': before_db + before_wal,
            'before_db_bytes': before_db,
            'before_wal_bytes': before_wal,
            'error': err_msg,
        }, data_dir=data_dir)
        raise
    finally:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def start_async(min_free_bytes=MIN_FREE_BYTES):
    with _THREAD_LOCK:
        cur = status()
        if cur.get('status') == 'running':
            raise backend.Rejected('数据库瘦身维护正在进行中', 409)
        target = backend.HISTORY_DB
        if not target.exists():
            raise backend.Rejected('历史数据库文件不存在', 404)
        free_bytes = shutil.disk_usage(target.parent).free
        if free_bytes <= min_free_bytes:
            need_gb = min_free_bytes / (1024 ** 3)
            cur_gb = free_bytes / (1024 ** 3)
            raise backend.Rejected(
                f'磁盘剩余空间不足（当前 {cur_gb:.2f} GB，至少需要 {need_gb:.2f} GB）', 507
            )
        write_status({
            'status': 'running',
            'phase': 'starting',
            'started_at': int(time.time() * 1000),
        })

        def _bg():
            try:
                run_slim(min_free_bytes=min_free_bytes)
            except Exception:
                pass

        t = threading.Thread(target=_bg, name='hge-slim-db', daemon=True)
        t.start()
        return {'status': 'running', 'slim_status': status()}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Safely slim HGE usage.sqlite')
    parser.add_argument('--db', default=str(backend.HISTORY_DB), help='Path to usage.sqlite')
    parser.add_argument('--backup-dir', default='', help='Directory for pre-slim backup')
    parser.add_argument('--external-backup', default='', help='Existing verified snapshot path')
    parser.add_argument('--min-free-gb', type=float, default=2.5, help='Minimum free disk space in GiB')
    args = parser.parse_args(argv)

    result = run_slim(
        db_path=Path(args.db),
        backup_dir=Path(args.backup_dir) if args.backup_dir else None,
        min_free_bytes=int(args.min_free_gb * (1024 ** 3)),
        external_backup=Path(args.external_backup) if args.external_backup else None,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
