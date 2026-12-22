"""Read credential metadata, account notes, and recorded quota observations."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time


@contextmanager
def database(*args, **kwargs):
    connection = sqlite3.connect(*args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def opaque(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:16]


def masked(value):
    """Legacy helper kept only for non-admin/fallback callers."""
    value = str(value or '')
    if '@' in value:
        left, right = value.rsplit('@', 1)
        return left[:2] + '…@' + right
    return '账号 ' + opaque(value)[:4]


def format_account_label(identity, note='', fallback=''):
    ident = str(identity or '').strip()
    note_s = str(note or '').strip()
    fb = str(fallback or '').strip()
    base = ident or fb
    if note_s and base and note_s != base:
        return f'{note_s} ({base})'
    if note_s:
        return note_s
    if base:
        return base
    return '未命名账号'


def load_account_notes(data_dir=None):
    base_dir = Path(data_dir) if data_dir is not None else Path(
        os.getenv('HGE_DATA', str(Path.home() / '.local/share/hge'))
    )
    pref_path = base_dir / 'preferences.sqlite'
    if not pref_path.exists():
        return {}
    try:
        with database('file:' + str(pref_path) + '?mode=ro', uri=True, timeout=0.5) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_notes'"
            ).fetchone()
            if not exists:
                return {}
            return {r[0]: r[1] for r in conn.execute('SELECT id, note FROM account_notes')}
    except sqlite3.Error:
        return {}


def credential_dir(home, data_dir=None):
    """Where the gateway keeps credential files: a scripts/init-local.py install has its own auths folder."""
    override = os.getenv('HGE_AUTH_DIR')
    if override:
        return Path(override).expanduser()
    local = Path(data_dir) / 'auths' if data_dir is not None else None
    return local if local is not None and local.is_dir() else Path(home) / '.cli-proxy-api'


def collect(history_db=None, data_dir=None, home_dir=None):
    now = int(time.time() * 1000)
    home = Path(home_dir) if home_dir is not None else Path.home()
    notes = load_account_notes(data_dir)
    accounts = []
    identities = {}
    errors = []
    auth_dir = credential_dir(home, data_dir)
    if auth_dir.exists():
        for path in sorted(auth_dir.glob('*.json')):
            try:
                value = json.loads(path.read_text())
                if not isinstance(value, dict):
                    continue
                provider = value.get('type') or value.get('provider') or 'unknown'
                email = str(value.get('email') or '').strip()
                identity = email or str(value.get('label') or '').strip() or path.stem
                aid = opaque(path.name)
                note = notes.get(aid, '')
                account = {
                    'id': aid,
                    'name': path.name,
                    'email': email,
                    'note': note,
                    'provider': provider,
                    'label': format_account_label(identity, note, fallback=path.name),
                    'enabled': value.get('disabled') is not True,
                    'prefix': str(value.get('prefix') or ''),
                    'quota_ids': [],
                }
                accounts.append(account)
                for candidate in [path.name, path.stem, email]:
                    if candidate:
                        identities[(provider, str(candidate))] = account
            except (OSError, ValueError):
                errors.append('有账号元数据无法读取')

    quotas = []
    db = Path(history_db) if history_db else (home / '.local/share/hge/usage.sqlite')
    try:
        with database('file:' + str(db) + '?mode=ro', uri=True, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute('''SELECT * FROM (
                SELECT s.*, ROW_NUMBER() OVER (
                PARTITION BY account_key, provider, provider_window_id ORDER BY observed_at_ms DESC, id DESC) rn
                FROM account_quota_snapshots s) WHERE rn=1''').fetchall()
            for row in rows:
                r = dict(row)
                raw = r['account_key']
                candidates = [raw]
                decoded_readable = ''
                for part in raw.split(':'):
                    if len(part) >= 8 and len(part) % 2 == 0 and re.fullmatch('[0-9a-fA-F]+', part):
                        try:
                            decoded = bytes.fromhex(part).decode()
                            candidates.extend([decoded, decoded.removesuffix('.json')])
                            if not decoded_readable:
                                decoded_readable = decoded.removesuffix('.json')
                        except (UnicodeError, ValueError):
                            pass
                account = next(
                    (identities[(r['provider'], c)] for c in candidates if (r['provider'], c) in identities),
                    None,
                )
                remaining = r['remaining_percent']
                if remaining is None and r['used_percent'] is not None:
                    remaining = 100 - r['used_percent']
                qid = opaque(raw + ':' + r['provider_window_id'])
                if account:
                    account['quota_ids'].append(qid)
                history = conn.execute(
                    '''SELECT observed_at_ms, remaining_percent, used_percent, cycle_end_ms
                    FROM account_quota_snapshots WHERE account_key=? AND provider=? AND provider_window_id=?
                    AND observed_at_ms>=? ORDER BY observed_at_ms DESC LIMIT 120''',
                    (raw, r['provider'], r['provider_window_id'], now - 48 * 3600000),
                ).fetchall()
                points = []
                for h in reversed(history):
                    pct = h['remaining_percent']
                    if pct is None and h['used_percent'] is not None:
                        pct = 100 - h['used_percent']
                    if pct is not None:
                        points.append({'at': h['observed_at_ms'], 'remaining': pct, 'reset_at': h['cycle_end_ms']})
                fallback_label = decoded_readable or ('历史账号 ' + opaque(raw)[:6])
                quotas.append({
                    'id': qid,
                    'account_id': account['id'] if account else None,
                    'provider': r['provider'],
                    'label': account['label'] if account else fallback_label,
                    'window': r['window_kind'] or r['provider_window_id'],
                    'scope': r['model_scope_key'],
                    'remaining': remaining,
                    'reset_at': r['cycle_end_ms'],
                    'observed_at': r['observed_at_ms'],
                    'source': r['source'],
                    'plan': r['plan_type'],
                    'history': points,
                })
    except (OSError, sqlite3.Error):
        errors.append('额度记录暂时不可读取')
    try:
        with database('file:' + str(db) + '?mode=ro', uri=True, timeout=0.2) as conn:
            conn.row_factory = sqlite3.Row
            records = conn.execute(
                'SELECT * FROM hge_header_observations WHERE observed_at>? ORDER BY observed_at DESC LIMIT 5000',
                (now - 48 * 3600000,),
            ).fetchall()
        groups = {}
        for r in records:
            groups.setdefault((r['account_id'], r['window'], r['scope']), []).append(dict(r))
        for (aid, window, scope), rows in groups.items():
            r = rows[0]
            account = next((a for a in accounts if a['id'] == aid), None)
            if not account:
                continue
            old = [
                q for q in quotas
                if q['account_id'] == aid and q['window'] == window and (q.get('scope') or '') == scope
            ]
            if old and max(q['observed_at'] for q in old) > r['observed_at']:
                continue
            quotas = [q for q in quotas if q not in old]
            quotas.append({
                'id': opaque('header:' + aid + window + scope),
                'account_id': aid,
                'provider': account['provider'],
                'label': account['label'],
                'window': window,
                'scope': scope,
                'remaining': r['remaining'],
                'reset_at': r['reset_at'],
                'observed_at': r['observed_at'],
                'source': 'response_header',
                'plan': r['plan'],
                'history': [
                    {'at': p['observed_at'], 'remaining': p['remaining'], 'reset_at': p['reset_at']}
                    for p in reversed(rows[:120])
                ],
            })
    except sqlite3.Error:
        errors.append('实时响应头额度暂不可读')
    return {'observed_at': now, 'accounts': accounts, 'quotas': quotas, 'errors': sorted(set(errors))}


if __name__ == '__main__':
    print(json.dumps(collect(), ensure_ascii=False))
