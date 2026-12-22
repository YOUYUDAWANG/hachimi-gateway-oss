"""Translate console identities to the gateway's read-only routing snapshot."""
from collections import Counter

import backend


def _identities(config):
    rows = []
    for cred in backend.credentials():
        if cred.get('name') and cred.get('auth_index'):
            rows.append((str(cred['auth_index']), {'id': backend.opaque(cred['name'])}))
    for provider in backend.CHANNEL_PROVIDERS:
        for pos, group in enumerate((config.get('api-keys') or {}).get(provider) or []):
            for i, key in enumerate(group.get('keys') or []):
                if key.get('auth_index'):
                    rows.append((str(key['auth_index']), {
                        'id': backend._api_key_account_id(provider, group, key),
                        'channel': backend.opaque(f'chan:{provider}:{pos}:{backend._channel_name(group, provider, pos)}'),
                        'key_index': i,
                    }))
    indexes = Counter(idx for idx, _ in rows)
    ids = Counter(row['id'] for _, row in rows)
    return {idx: row for idx, row in rows if row['id'] and indexes[idx] == ids[row['id']] == 1}


def preview(data):
    model = data.get('model')
    edits = data.get('overrides', [])
    strategy = data.get('strategy')
    if (not isinstance(model, str) or not 0 < len(model.strip()) <= 256 or model.startswith('slot/')
            or not isinstance(edits, list) or len(edits) > 500
            or not isinstance(data.get('websocket', False), bool)
            or (strategy is not None and (not isinstance(strategy, str) or strategy not in backend.ROUTING_STRATEGIES))):
        raise backend.Rejected('请选择实际模型和有效的调度策略')
    config = backend.management('/config')
    identities = _identities(config)
    ids = {row['id']: idx for idx, row in identities.items()}

    def resolve(aid):
        if not isinstance(aid, str) or aid not in ids:
            raise backend.Rejected('账号已变化或无法唯一对应，请刷新后重新试排', 409)
        return ids[aid]

    payload = {'model': model.strip(), 'websocket': data.get('websocket', False)}
    if strategy:
        payload['strategy'] = strategy
    if data.get('pinned'):
        payload['pinned_auth_index'] = resolve(data['pinned'])
    overrides, tiers = {}, {}
    for edit in edits:
        if not isinstance(edit, dict) or edit.keys() - {'id', 'priority', 'weight', 'simulate'}:
            raise backend.Rejected('无效的试排参数')
        idx = resolve(edit.get('id'))
        if idx in overrides:
            raise backend.Rejected('试排中有重复账号')
        item = overrides[idx] = {'auth_index': idx}
        if 'simulate' in edit:
            if edit['simulate'] not in ('cooldown', 'excluded'):
                raise backend.Rejected('不支持的模拟场景')
            item['simulate'] = edit['simulate']
        for field, lo, hi in [('priority', -100000, 100000), ('weight', 1, 1000000)]:
            if field not in edit:
                continue
            value = edit[field]
            if type(value) is not int or not lo <= value <= hi:
                raise backend.Rejected('优先级或权重超出范围')
            item[field] = value
        channel = identities[idx].get('channel')
        if channel and 'priority' in item and tiers.setdefault(channel, item['priority']) != item['priority']:
            raise backend.Rejected('同一渠道的 Key 共用优先级')
    for idx, row in identities.items():
        if row.get('channel') in tiers:
            overrides.setdefault(idx, {'auth_index': idx})['priority'] = tiers[row['channel']]
    payload['overrides'] = list(overrides.values())
    result = backend.management('/routing/preview', payload, method='POST')
    if not isinstance(result, dict) or not isinstance(result.get('candidates'), list):
        raise backend.Rejected('当前网关不支持试排', 502)
    out = {k: result[k] for k in ('model', 'strategy', 'failure', 'uncertain', 'warnings') if k in result}
    out['candidates'] = []
    for raw in result['candidates']:
        row = {k: raw[k] for k in ('provider', 'priority', 'weight', 'eligible', 'selected', 'share', 'reason')}
        row.update(identities.get(raw.get('auth_index'), {}))
        out['candidates'].append(row)
    return out
