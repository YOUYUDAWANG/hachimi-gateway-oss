"""Count Claude Code and Codex usage on this machine from their own session logs.

Only timestamps, model names, token counts and ids are read into the ledger; prompts,
replies and file paths are never stored. Set HGE_LOCAL_USAGE_INTERVAL=0 to turn it off.
"""
import base64
import datetime as dt
import json
import os
from pathlib import Path
import platform
import re
import socket
import time

import unified_usage

INTERVAL = int(os.getenv('HGE_LOCAL_USAGE_INTERVAL', '60'))
LOOKBACK_DAYS = int(os.getenv('HGE_LOCAL_USAGE_DAYS', '30'))
# Claude Code writes one line per content block and usage grows until the last one.
SETTLE_MS = 15_000


def _ms(raw):
    try:
        return int(dt.datetime.fromisoformat(str(raw).replace('Z', '+00:00')).timestamp() * 1000)
    except ValueError:
        return None


def _lines(path, needle):
    with path.open('rb') as f:
        for raw in f:
            if needle(raw):
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue  # the last line may still be being written
                if isinstance(row, dict):
                    yield row


def claude_dir():
    return Path(os.getenv('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')


def codex_dir():
    return Path(os.getenv('CODEX_HOME') or Path.home() / '.codex')


def claude_account():
    candidates = [Path.home() / '.claude.json']
    if os.getenv('CLAUDE_CONFIG_DIR'):
        candidates.insert(0, claude_dir() / '.claude.json')
    for path in candidates:
        try:
            email = (json.loads(path.read_text(encoding='utf-8')).get('oauthAccount') or {}).get('emailAddress')
        except (OSError, ValueError, AttributeError):
            continue
        if email:
            return str(email)
    return ''


def codex_account():
    """Return (email, provider); API-key logins are billed separately from the subscription."""
    try:
        auth = json.loads((codex_dir() / 'auth.json').read_text(encoding='utf-8'))
        payload = auth['tokens']['id_token'].split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        return str(claims.get('email') or ''), 'chatgpt'
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return '', 'openai'


def read_claude(path, account=''):
    latest = {}
    for row in _lines(path, lambda raw: b'"assistant"' in raw and b'"usage"' in raw):
        message = row.get('message')
        if row.get('type') != 'assistant' or not isinstance(message, dict):
            continue
        usage, model = message.get('usage'), str(message.get('model') or '')
        ts = _ms(row.get('timestamp'))
        if not isinstance(usage, dict) or not model or model.startswith('<') or ts is None:
            continue
        key = message.get('id') or row.get('requestId') or row.get('uuid')
        latest[key] = {
            'event_key': f'claude:{key}',
            'timestamp_ms': ts,
            'origin': 'magpie_session',
            'agent': 'Claude Desktop' if row.get('entrypoint') == 'claude-desktop' else 'Claude Code',
            'provider': 'anthropic',
            'account': account,
            'model': model,
            'input_tokens': usage.get('input_tokens'),
            'output_tokens': usage.get('output_tokens'),
            'cache_read_tokens': usage.get('cache_read_input_tokens'),
            'cache_write_tokens': usage.get('cache_creation_input_tokens'),
            'session_id': row.get('sessionId'),
            'request_id': row.get('requestId'),
        }
    return list(latest.values())


def read_codex(path, account='', provider='chatgpt'):
    events, session, model, effort, last_total = [], path.stem, '', '', None
    for row in _lines(path, lambda raw: b'token_count' in raw or b'turn_context' in raw or b'session_meta' in raw):
        body = row.get('payload')
        if not isinstance(body, dict):
            continue
        if row.get('type') == 'session_meta':
            session = str(body.get('id') or session)
            if body.get('model_provider') not in (None, '', 'openai'):
                provider, account = str(body['model_provider']), ''
        elif row.get('type') == 'turn_context':
            model, effort = str(body.get('model') or model), str(body.get('effort') or '')
        elif body.get('type') == 'token_count':
            info = body.get('info') or {}
            used = info.get('last_token_usage') or {}
            total = (info.get('total_token_usage') or {}).get('total_tokens')
            ts = _ms(row.get('timestamp'))
            # The same reading is repeated whenever only the rate limits change.
            if not used or not model or ts is None or total == last_total:
                continue
            last_total = total
            cached = int(used.get('cached_input_tokens') or 0)
            written = int(used.get('cache_write_input_tokens') or 0)
            events.append({
                'event_key': f'codex:{session}:{total}',
                'timestamp_ms': ts,
                'origin': 'magpie_session',
                'agent': 'Codex',
                'provider': provider,
                'account': account,
                'model': model,
                'effort': effort,
                'input_tokens': max(0, int(used.get('input_tokens') or 0) - cached - written),
                'output_tokens': used.get('output_tokens'),
                'cache_read_tokens': cached,
                'cache_write_tokens': written,
                'reasoning_tokens': used.get('reasoning_output_tokens'),
                'session_id': session,
            })
    return events


class Collector:
    """Re-reads only the session files that changed since the previous pass."""

    def __init__(self):
        self.seen = {}
        name = re.sub(r'[^A-Za-z0-9._-]+', '-', socket.gethostname().split('.')[0]).strip('-')
        self.device = (name or 'this-machine')[:48]

    def _changed(self, root, now_ms):
        if not root.is_dir():
            return
        for path in root.rglob('*.jsonl'):
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_mtime * 1000 < now_ms - LOOKBACK_DAYS * 86400_000:
                continue
            stamp = (st.st_size, st.st_mtime_ns)
            if self.seen.get(path) != stamp:
                yield path, stamp

    def run_once(self, now_ms=None):
        now = now_ms or int(time.time() * 1000)
        cutoff = now - LOOKBACK_DAYS * 86400_000
        batch, done, added = [], [], 0
        claude = claude_account()
        codex, codex_provider = codex_account()
        sources = [(p, s, lambda p=p: read_claude(p, claude)) for p, s in self._changed(claude_dir() / 'projects', now)]
        sources += [(p, s, lambda p=p: read_codex(p, codex, codex_provider))
                    for p, s in self._changed(codex_dir() / 'sessions', now)]

        def flush():
            nonlocal added
            if batch:
                added += int(unified_usage.ingest_batch({
                    'device_id': self.device, 'platform': platform.system().lower(),
                    'collectors': ['local_logs'], 'events': batch,
                }).get('inserted') or 0)
                batch.clear()
            self.seen.update(done)
            done.clear()

        for path, stamp, read in sources:
            try:
                events = read()
            except OSError:
                continue
            settled = [e for e in events if e['timestamp_ms'] <= now - SETTLE_MS]
            for event in settled:
                if event['timestamp_ms'] >= cutoff:
                    batch.append(event)
                if len(batch) >= 1000:
                    flush()
            if len(settled) == len(events):
                done.append((path, stamp))
        flush()
        return added

    def loop(self):
        while True:
            try:
                self.run_once()
            except Exception as exc:
                print(f'local usage: {type(exc).__name__}', flush=True)
            time.sleep(INTERVAL)
