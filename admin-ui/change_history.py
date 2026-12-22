"""Bounded admin journal. Only verified, allowlisted deltas acquire an inverse."""
from contextlib import contextmanager
import json
import re
import secrets
import sqlite3
import time

import backend
import sanitize
import slots


LIMIT = 100
ROUTING = '/api/routing/save'
ACCOUNT = '/api/accounts/fields'
CHANNEL = '/api/channels/save'
DELETE_CHANNEL = '/api/channels/delete'
SLOT = '/api/slots/save'
DELETE_SLOT = '/api/slots/delete'
REVERT = '/api/changes/revert'
PATHS = {ROUTING, ACCOUNT, CHANNEL, DELETE_CHANNEL, SLOT, DELETE_SLOT, REVERT}
PENDING = '操作结果未确认，请核对当前配置，勿重复提交'
CONFLICT = '配置已变更或记录已失效，请刷新后核对'
NO_CHANGE = '配置未变化'
LABELS = {
    'strategy': '调度策略', 'session_affinity': '会话粘性',
    'session_affinity_subagents': '子代理会话粘性', 'force_model_prefix': '强制模型前缀',
    'codex_stream_bootstrap_buffering': 'Codex 流式启动缓冲',
    'request_retry': '请求重试次数', 'error_logs_max_files': '错误日志文件上限',
    'priority': '优先级', 'weight': '权重', 'prefix': '模型前缀', 'proxy_url': '代理地址',
    'excluded_models': '排除模型', 'name': '名称', 'base-url': '接口地址',
    'headers': '请求头', 'models': '模型映射', 'connection-pool': '连接池',
    'disabled': '停用', 'model': '主模型', 'fallbacks': '备用模型',
    'kind': '类型', 'enabled': '启用', 'system': '系统', 'label': '用途',
}


@contextmanager
def _journal():
    try:
        with backend.preferences_db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS config_changes (
                id TEXT PRIMARY KEY, at INTEGER NOT NULL, subject TEXT NOT NULL,
                target TEXT NOT NULL, action TEXT NOT NULL, changes TEXT NOT NULL,
                reason TEXT NOT NULL, undo TEXT)''')
            yield db
    except (sqlite3.Error, OSError) as exc:
        raise backend.Rejected('变更历史暂不可用，请先核对当前配置', 503) from exc


def history():
    with _journal() as db:
        rows = db.execute('''SELECT id,at,target,action,changes,reason,undo IS NOT NULL
                             FROM config_changes ORDER BY rowid DESC LIMIT ?''', (LIMIT,))
        return {'items': [
            dict(id=uid, at=at, target=target, action=action, changes=json.loads(changes),
                 reversible=bool(allowed), reason=reason)
            for uid, at, target, action, changes, reason, allowed in rows
        ]}


def _conflict():
    raise backend.Rejected(CONFLICT, 409)


def _safe_id(value):
    return (isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._:/ -]{0,95}', value)
            and not re.search(r'(?i)(?://|secret|password|bearer|token|api[-_]?key|(?:^|/)(?:sk-|hg-|xai-|AIza)|[a-z0-9]{32})', value)
            and sanitize.sanitize_text(value) == value)


def _display(value):
    if value is None:
        return '默认'
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, list):
        return '、'.join(value) or '无'
    return str(value)


def _hidden(value):
    if isinstance(value, (list, dict)):
        return f'{len(value)} 项'
    return '已设置' if value else '未设置'


def _diff(label, old, new, *, public=False):
    if type(old) is type(new) and old == new:
        return []
    show = _display if public else _hidden
    before, after = show(old), show(new)
    if before == after:
        after += '（已更新）'
    return [dict(field=label, before=before, after=after)]


def _valid_number(key, value):
    if key == 'weight':
        return value is None or (type(value) is int and 0 <= value <= 1000000)
    return type(value) is int and -100000 <= value <= 100000


def _group_view(group):
    # The management GET injects these read-only indexes; the PUT strips them.
    view = dict(group)
    view.pop('auth_index', None)
    view.pop('auth-index', None)
    if isinstance(group.get('keys'), list):
        view['keys'] = [{k: v for k, v in item.items() if k not in ('auth_index', 'auth-index')}
                        for item in group['keys']]
    return view


def _digest(value):
    return backend._config_digest(value).hex()


def _groups(config, provider):
    groups = config.get('api-keys', {}).get(provider, [])
    if not isinstance(groups, list):
        _conflict()
    return [_group_view(g) for g in groups]


def _account_tag(account):
    # Never send unguarded reversions to older gateways that ignore If-Match.
    revision = account.get('fields_revision')
    if isinstance(revision, str) and re.fullmatch(r'[a-f0-9]{64}', revision):
        return f'"{revision}"'
    return None


class _Write:
    """Prepare from the writer's validated snapshot, commit the intent before I/O."""

    def __init__(self, source=None):
        self.source = source
        self.uid = secrets.token_hex(16)
        self.started = False

    def begin(self, subject, target, action, changes, undo, reason, verify):
        if self.source and (reason or not changes):
            _conflict()
        self.reason = reason or ('' if changes else NO_CHANGE)
        self.undo = undo
        self.verify = verify
        with _journal() as db:
            db.execute('BEGIN IMMEDIATE')
            if self.source:
                action = '回退' + action.removeprefix('修改')
                claimed = db.execute('''UPDATE config_changes SET undo=NULL,reason=?
                                        WHERE id=? AND subject=? AND undo=?''',
                                     (PENDING, self.source[0], subject, self.source[1]))
                if claimed.rowcount != 1:
                    _conflict()
            if changes:
                db.execute('''UPDATE config_changes SET undo=NULL,reason=?
                              WHERE subject=? AND undo IS NOT NULL''', ('已有后续修改', subject))
            db.execute('INSERT INTO config_changes VALUES (?,?,?,?,?,?,?,NULL)',
                       (self.uid, int(time.time() * 1000), subject, target, action,
                        json.dumps(changes, ensure_ascii=False), PENDING))
            db.execute('''DELETE FROM config_changes WHERE rowid NOT IN
                          (SELECT rowid FROM config_changes ORDER BY rowid DESC LIMIT ?)''', (LIMIT,))
        self.started = True

    def finish(self):
        try:
            if not self.started or not self.verify():
                raise backend.Rejected('写入后配置与预期不一致，请核对当前配置', 409)
            with _journal() as db:
                db.execute('BEGIN IMMEDIATE')
                if self.source:
                    db.execute('UPDATE config_changes SET reason=? WHERE id=?', ('已回退', self.source[0]))
                reason = '回退操作不再自动回退' if self.source else self.reason
                saved = db.execute('UPDATE config_changes SET reason=?,undo=? WHERE id=?',
                                   (reason, None if reason else json.dumps(self.undo), self.uid))
                if saved.rowcount != 1:
                    _conflict()
        except backend.Rejected as exc:
            if exc.status == 409:
                raise
            raise backend.Rejected(PENDING, 502) from exc
        except Exception as exc:
            raise backend.Rejected(PENDING, 502) from exc

    def routing(self, current, patch):
        changes, old, new = [], {}, {}
        reason = ''
        for field, value in sorted(patch.items()):
            previous = current[field]
            if previous == value:
                continue
            safe = (field != 'strategy' or previous in backend.ROUTING_STRATEGIES)
            if field in ('request_retry', 'error_logs_max_files'):
                safe = 0 <= previous <= (20 if field == 'request_retry' else 10000)
            if not safe:
                reason = '旧策略或参数超出可恢复范围'
            changes += _diff(LABELS[field], previous, value, public=safe)
            old[field], new[field] = previous, value

        def verify():
            config = backend.management('/config')
            if not isinstance(config, dict):
                return False
            live = backend.extract_routing(config)
            return all(live[k] == v for k, v in patch.items())

        self.begin('routing', '全局调度', '修改调度', changes,
                   [ROUTING, {**old, 'expected': new}], reason, verify)

    def account(self, account, current, payload):
        aid = backend.opaque(account['name'])
        tag = _account_tag(account)
        if self.source and (not tag or tag != self.expected_tag):
            _conflict()
        patch = {k: v for k, v in payload.items() if k != 'name'}
        changes, old, new = [], {}, {}
        reason = '' if tag else '网关不支持账号版本校验，无法安全回退'
        for field, value in patch.items():
            safe = field in ('priority', 'weight') and _valid_number(field, current[field])
            if not safe:
                reason = '仅支持回退账号优先级和权重'
            if field == 'proxy_url':
                value = sanitize.sanitize_text(value)
            changes += _diff(LABELS[field], current[field], value, public=safe)
            if safe and current[field] != value:
                old[field], new[field] = current[field], value
        undo = [ACCOUNT, {'id': aid, **old, 'expected': new}]

        def verify():
            live = backend.find_account(aid)
            fields = backend._account_fields(live, backend._load_disk_cred(live['name']))
            if tag:
                next_tag = _account_tag(live)
                if not next_tag or (old and next_tag == tag):
                    return False
                undo.append(next_tag)
            return all(fields[k] == (sanitize.sanitize_text(v) if k == 'proxy_url' else v)
                       for k, v in patch.items())

        self.begin('account:' + aid, '账号 · ' + aid[:8], '修改账号', changes, undo, reason, verify)
        return tag

    def slot(self, prev, saved):
        sid = (prev or saved)['id']
        action = '删除槽位' if not saved else ('修改槽位' if prev else '新增槽位')
        changes, old = [], {}
        reason = '' if prev and saved else '新增或删除槽位不自动回退'
        for field in ('model', 'fallbacks', 'kind', 'enabled', 'system', 'label'):
            a, b = prev.get(field), (saved or {}).get(field)
            if a == b:
                continue
            safe = (field == 'enabled' or (field == 'kind' and a in slots.ALLOWED_KINDS)
                    or (field == 'model' and all(_safe_id(x) for x in (a, b) if x is not None))
                    or (field == 'fallbacks' and all(_safe_id(x) for x in (a or []) + (b or []))))
            changes += _diff(LABELS[field], a, b, public=safe)
            if not safe:
                reason = reason or '涉及自由文本或非标准模型名，未保留原值'
            elif not self.source and field == 'fallbacks' and not a and b:
                reason = reason or '回退会移除最后一个备用模型，请手动确认'
            else:
                old[field] = a
        if not _safe_id(sid):
            reason = '槽位标识已隐藏'
        if prev and saved:
            models = [prev['model'], *prev['fallbacks']]
            if (len(models) > 5 or len({m.lower() for m in models}) != len(models)
                    or any(not m or m.lower().startswith('slot/') for m in models)):
                reason = '原槽位配置无法无损还原'
        if self.source and any(saved[field] != value for field, value in self.slot_values.items()):
            _conflict()
        revision = slots._revision(saved) if saved else None

        def verify():
            return slots.load_catalog(seed_if_missing=False)['slots'].get(sid) == saved

        self.begin('slot:' + backend.opaque(sid), sid if _safe_id(sid) else '业务槽位', action,
                   changes, [SLOT, {'id': sid, 'revision': revision, **old}], reason, verify)

    def channel(self, provider, groups, index, built):
        rows = [_group_view(g) for g in groups]
        pos = len(rows) if index is None else index
        before = rows[pos] if index is not None else {}
        after = _group_view(built) if built else {}
        action = '删除渠道' if not built else ('修改渠道' if before else '新增渠道')
        rows[pos:pos + 1] = [after] if built else []
        expected = _digest(rows)
        name = backend._channel_name(before or after, provider, pos)
        sensitive = any(k.get('api-key') and k['api-key'] in name
                        for group in (before, after) for k in group.get('keys', []))
        target = f'{provider} · {name}' if _safe_id(name) and not sensitive else f'{provider} · 渠道 {pos + 1}'
        changes, old = [], {}
        reason = '' if before and after else '新增或删除渠道涉及凭据，不自动回退'
        for key in ('name', 'base-url', 'prefix', 'headers', 'models', 'connection-pool', 'disabled'):
            if before.get(key) != after.get(key):
                changes += _diff(LABELS[key], before.get(key), after.get(key))
                reason = reason or '仅支持回退渠道优先级及各 Key 权重'
        a, b = before.get('priority', 0), after.get('priority', 0)
        if a != b:
            safe = _valid_number('priority', a) and _valid_number('priority', b)
            changes += _diff('优先级', a, b, public=safe)
            if not safe:
                reason = '旧优先级超出可恢复范围'
            old['priority'] = a
        keys1, keys2 = before.get('keys', []), after.get('keys', [])
        changed_keys = [k.get('api-key') for k in keys1] != [k.get('api-key') for k in keys2]
        if changed_keys:
            changes += _diff('API Key', keys1, keys2)
            reason = reason or 'Key 已增删或替换，不保留凭据'
        retained = {k.get('api-key'): k for k in keys2}
        weights = {}
        for i, left in enumerate(keys1):
            right = retained.get(left.get('api-key')) if changed_keys else keys2[i]
            if not right or left.get('weight') == right.get('weight'):
                continue
            a, b = left.get('weight'), right.get('weight')
            safe = _valid_number('weight', a) and _valid_number('weight', b)
            changes += _diff(f'Key {i + 1} 权重', a, b, public=safe)
            if not safe:
                reason = '旧权重超出可恢复范围'
            weights[str(i)] = a
        if weights:
            old['key_weights'] = weights

        def verify():
            return _digest(_groups(backend.management('/config'), provider)) == expected

        self.begin(f'channel:{provider}:{pos}', target, action, changes,
                   [CHANNEL, old, provider, pos, _digest(after)], reason, verify)

    def restore(self):
        path, data, *guard = json.loads(self.source[1])
        if path == CHANNEL:
            provider, pos, digest = guard
            config = backend.management('/config')
            groups = _groups(config, provider)
            if pos >= len(groups) or _digest(groups[pos]) != digest:
                _conflict()
            data.update(provider=provider, orig_provider=provider, index=pos,
                        orig_name=backend._channel_name(groups[pos], provider, pos),
                        revision=backend._channel_revision(backend._config_digest(config), provider, pos))
        elif path == ACCOUNT:
            self.expected_tag, = guard
        elif path == SLOT:
            self.slot_values = {k: v for k, v in data.items() if k not in ('id', 'revision')}
        elif path != ROUTING:
            _conflict()
        return path, data


def apply(path, data):
    """Called under server.MUTATION. A lost response must never authorize a retry."""
    source = None
    if path == REVERT:
        if set(data) != {'id'} or not isinstance(data['id'], str) or not data['id']:
            raise backend.Rejected('回退仅接受一条历史记录 ID')
        with _journal() as db:
            source = db.execute('SELECT id,undo FROM config_changes WHERE id=? AND undo IS NOT NULL',
                                (data['id'],)).fetchone()
        if not source:
            _conflict()
    write = _Write(source)
    try:
        if source:
            path, data = write.restore()
        if path == ROUTING:
            result = backend.save_routing(data, before_write=write.routing)
        elif path == ACCOUNT:
            result = backend.patch_account_fields(data, before_write=write.account, restore_defaults=bool(source))
        elif path == CHANNEL:
            result = backend.save_channel(data, before_write=write.channel, restore_defaults=bool(source))
        elif path == DELETE_CHANNEL:
            result = backend.delete_channel(data, before_write=write.channel)
        elif path == SLOT:
            result = slots.save_slot(data, before_write=write.slot)
        elif path == DELETE_SLOT:
            result = slots.delete_slot(data, before_write=write.slot)
        else:
            raise backend.Rejected('不支持的操作', 404)
        write.finish()
        return {'status': 'ok'} if source else result
    except backend.Rejected as exc:
        if source and exc.status in (404, 409):
            with _journal() as db:
                db.execute('UPDATE config_changes SET undo=NULL,reason=? WHERE id=? AND undo IS NOT NULL',
                           (CONFLICT, source[0]))
            _conflict()
        raise
