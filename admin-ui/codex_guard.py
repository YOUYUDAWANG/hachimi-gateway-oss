"""Keep Codex accounts that are silently served another model on image work only.

Limits an account only when two independent signals agree twice (fingerprint names another model AND
flagship responses lost the safety-buffering header), and never the last account able to serve text.
Limited accounts return to text after two matching rounds. A limit the user lifts by hand stays
lifted until the account's fingerprint matches again.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

import codex_quality

STATE_PATH = Path(os.environ.get('HGE_CODEX_GUARD_PATH', str(codex_quality.DATA_DIR / 'codex-guard.json')))
INTERVAL_MS = int(os.environ.get('HGE_CODEX_GUARD_INTERVAL', '21600')) * 1000
RETRY_MS = 30 * 60 * 1000
CONFIRM_DELAY_SEC = 60
MATCHES_TO_RESTORE = 2
TEXT_PATTERNS = ['gpt-5*', 'gpt-6*', 'gpt-7*', 'codex*']


def _load(path=None):
    try:
        data = json.loads(Path(path or STATE_PATH).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state, path=None):
    target = Path(path or STATE_PATH)
    tmp = target.with_name(f'.{target.name}.tmp')
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, target)


def _is_codex(a):
    return a.get('provider') == 'codex' and a.get('kind') != 'api_key'


def _image_only(a):
    return set(TEXT_PATTERNS) <= set(a.get('excluded_models') or [])


def _signed_in(a):
    return bool(a.get('enabled')) and not a.get('requires_sign_in') and a.get('health') != 'signin'


def _refreshed_ms(a):
    raw = a.get('last_refresh')
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return int(raw if raw > 1e11 else raw * 1000)
    try:
        return int(datetime.fromisoformat(str(raw).replace('Z', '+00:00')).timestamp() * 1000)
    except ValueError:
        return 0


def _swapped(probe):
    return (probe.get('http_status') == 200 and probe.get('verdict') == 'mismatch'
            and probe.get('safety_buffering_enabled') is False)


def _due(a, probe, routing_status, now):
    if not _signed_in(a):
        return False
    last = probe.get('observed_at_ms') or 0
    age = now - last
    if _refreshed_ms(a) > last or age >= INTERVAL_MS:
        return True
    if probe.get('http_status') == 401:
        return False  # only a new login helps
    soon = (
        probe.get('http_status') != 200
        or (_image_only(a) and probe.get('verdict') == 'match')
        or (not _image_only(a) and routing_status == 'suspect')
    )
    return soon and age >= RETRY_MS


def tick(snapshot, quality, probe, write, *, now_ms=None, sleep=time.sleep, path=None):
    """probe(account_id) -> fingerprint entry; write(account_id, new, expected) persists excluded_models."""
    if not snapshot.get('config_available'):
        return []
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    accounts = [a for a in snapshot.get('accounts') or [] if _is_codex(a)]
    governance = (snapshot.get('model_governance') or {}).get('excluded_models') or {}
    # A per-account list replaces the gateway-wide one, so carry over the image models hidden there.
    limited_list = TEXT_PATTERNS + [m for m in governance.get('codex') or [] if m.startswith('gpt-image')]
    probes = {a['id']: ((quality.get(a['id']) or {}).get('last_fingerprint_probe') or {}) for a in accounts}
    state = _load(path)
    actions = []

    for a in accounts:
        st = state.setdefault(a['id'], {})
        if _image_only(a):
            st['limited'] = True
        elif st.get('limited'):
            state[a['id']] = {'paused': True}

    for a in accounts:
        aid = a['id']
        st = state[aid]
        if not _due(a, probes[aid], (quality.get(aid) or {}).get('routing_status'), now):
            continue
        try:
            result = probes[aid] = probe(aid)
            matched = result.get('http_status') == 200 and result.get('verdict') == 'match'
            if _image_only(a):
                if result.get('http_status') == 200:
                    st['matches'] = st.get('matches', 0) + 1 if matched else 0
                if st.get('matches', 0) >= MATCHES_TO_RESTORE:
                    write(aid, st.get('before') or [], a['excluded_models'])
                    state[aid] = {}
                    actions.append((aid, 'restored'))
                continue
            if matched:
                state[aid] = {}
                continue
            if st.get('paused') or not _swapped(result):
                continue
            sleep(CONFIRM_DELAY_SEC)
            again = probes[aid] = probe(aid)
            if not _swapped(again) or again.get('best_model') != result.get('best_model'):
                continue
            others = [
                b for b in accounts
                if b['id'] != aid and _signed_in(b) and not b.get('unavailable')
                and not state[b['id']].get('limited') and probes[b['id']].get('verdict') != 'mismatch'
            ]
            if not others:
                st['blocked'] = True
                actions.append((aid, 'blocked'))
                continue
            before = list(a.get('excluded_models') or [])
            write(aid, limited_list, before)
            state[aid] = {'limited': True, 'before': before, 'limited_at_ms': int(time.time() * 1000)}
            actions.append((aid, 'limited'))
        except Exception as exc:
            print(f'codex guard: {aid}: {type(exc).__name__}', file=sys.stderr, flush=True)
        finally:
            _save(state, path)
    _save(state, path)
    return actions


def describe(accounts, path=None):
    state = _load(path)
    out = {}
    for a in accounts or []:
        if _is_codex(a):
            st = state.get(a['id']) or {}
            limited = _image_only(a)
            out[a['id']] = {
                'enabled': INTERVAL_MS > 0,
                'limited': limited,
                'limited_at_ms': st.get('limited_at_ms') if limited else None,
                'matches': st.get('matches', 0) if limited else 0,
                'paused': bool(st.get('paused') or (st.get('limited') and not limited)),
                'blocked': bool(st.get('blocked')) and not limited,
            }
    return out
