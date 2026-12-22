"""Passive Codex routing/header telemetry, model fingerprint probe and 4-task IQ benchmark."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import heapq
import itertools
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import backend
import codex_fingerprint
import sanitize

DATA_DIR = Path(os.environ.get('HGE_DATA_DIR', os.path.expanduser('~/.local/share/hge')))
USAGE_DB_PATH = Path(os.environ.get('HGE_USAGE_DB', str(DATA_DIR / 'usage.sqlite')))
PROBES_PATH = Path(os.environ.get('HGE_CODEX_PROBES_PATH', str(DATA_DIR / 'codex-quality-probes.json')))
CODEX_RESPONSES_URL = os.environ.get(
    'HGE_CODEX_RESPONSES_URL', 'https://chatgpt.com/backend-api/codex/responses'
)
DEFAULT_PROBE_MODEL = os.environ.get('HGE_CODEX_PROBE_MODEL', 'gpt-6.3-astra')
PROBE_COOLDOWN_SEC = 15
# Genuine responses for these models carry x-codex-safety-buffering-enabled: true. Accounts that were
# silently served a luna-class model lost the header (2026-12-22), exactly like luna itself.
BUFFERED_MODELS = {'gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6.2-sol'}

_PROBE_LOCK = threading.Lock()
_LAST_PROBE_MONO = {}
_HG_TAG_RE = re.compile(r'hg-tag:([A-Za-z0-9_.:/-]{1,64})')

# Verified solvable (first5, last5) pools without letters 'e' or 'a' and >=2 distinct vowels in {i,o,u}.
# Each tuple has abundant common English words at lengths [4,5,6,7,8].
_STRICT_WORD_PRESETS = [
    ('plumb', 'stndr'),  # pois, lirot/lotus/lout, unison/uptown, misfold/mollusk, bicolour/build...
    ('crisp', 'tsngy'),  # coit/cops, ruins/routs, inion/impugn, sinuous/shouting, pungency/pursuing...
    ('blunt', 'stngy'),  # bois/bout, lout/lotus, unison, nitros/noticing, tuition...
    ('print', 'stngy'),  # pois/pout, riots/roust, inion/impugn, notions/nursing, touristy/trillion...
]

_CSP_NAME_POOLS = [
    ['Aria', 'Bram', 'Cora', 'Dax', 'Elin', 'Finn'],
    ['Iris', 'Jude', 'Kira', 'Liam', 'Milo', 'Nora'],
    ['Owen', 'Pia', 'Quinn', 'Reed', 'Sora', 'Tess'],
    ['Uma', 'Vance', 'Wren', 'Xander', 'Yuki', 'Zane'],
]


def _normalize_workload_tag(user_agent):
    text = str(user_agent or '').strip()
    if not text:
        return 'default'
    m = _HG_TAG_RE.search(text)
    if m:
        return m.group(1)
    head = text.split('|', 1)[0].split('/', 1)[0].strip()
    return head[:32] if head else 'default'


def _median(values):
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return float(s[mid])
    return (s[mid - 1] + s[mid]) / 2.0


def _pctile(values, p):
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, int(round((len(s) - 1) * p)))
    return float(s[idx])


def _clean_json_text(txt):
    t = str(txt or '').strip()
    if t.startswith('```'):
        lines = t.splitlines()
        t = '\n'.join(lines[1:-1] if lines and lines[-1].strip().startswith('```') else lines[1:]).strip()
    return json.loads(t)


def _load_probes(path=None):
    target = Path(path) if path else PROBES_PATH
    try:
        data = json.loads(target.read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('accounts'), dict):
            return data['accounts']
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_probe_entry(account_id, key, entry, path=None):
    target = Path(path) if path else PROBES_PATH
    with _PROBE_LOCK:
        store = _load_probes(target)
        rec = dict(store.get(account_id) or {})
        rec[key] = entry
        store[account_id] = rec
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f'.{target.name}.{os.getpid()}.tmp')
        payload = json.dumps({'version': 1, 'accounts': store}, ensure_ascii=False, indent=2)
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(payload)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        os.replace(tmp, target)
        return rec


def _extract_routing_from_meta(meta_json):
    if not meta_json or not isinstance(meta_json, str):
        return None
    try:
        obj = json.loads(meta_json)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    routing = obj.get('routing')
    if not isinstance(routing, dict) or not routing:
        return None
    out = {}
    if isinstance(routing.get('safety_buffering_enabled'), bool):
        out['safety_buffering_enabled'] = routing['safety_buffering_enabled']
    if isinstance(routing.get('safety_buffering_faster_model'), str) and routing['safety_buffering_faster_model'].strip():
        out['safety_buffering_faster_model'] = routing['safety_buffering_faster_model'].strip()[:120]
    tsb = routing.get('turn_state_bytes')
    if isinstance(tsb, int) and not isinstance(tsb, bool) and tsb >= 0:
        out['turn_state_bytes'] = tsb
    return out or None


def _describe_fingerprint(probe):
    if not isinstance(probe, dict) or probe.get('http_status') != 200 or not probe.get('verdict'):
        return 'untested', None, '尚未测过模型指纹'
    claimed = probe.get('requested_model')
    best = probe.get('best_model')
    n = probe.get('samples')
    return {
        'match': ('healthy', '指纹相符', f'{n} 个回答与 {claimed} 的基线一致'),
        'mismatch': ('critical', f'实像 {best}', f'请求 {claimed}，{n} 个回答却与 {best} 的基线一致'),
        'unknown': ('warn', '指纹未知', f'{n} 个回答与已收录的型号都不像（最接近 {best}），可能是新型号或基线过期'),
    }.get(probe['verdict'], ('warn', '指纹存疑', f'{n} 个回答分不清 {claimed} 和 {best}，可再测一次'))


def build_codex_quality(accounts, usage_db_path=None, probes_path=None, now_ms=None, window_hours=24):
    """Build separated routing telemetry (passive, 0 cost) and calibrated IQ exam results per Codex account."""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    win_start = now - int(window_hours) * 3600 * 1000
    header_lookback_start = now - 7 * 86400 * 1000
    db_path = Path(usage_db_path) if usage_db_path else USAGE_DB_PATH

    codex_accounts = [
        a for a in (accounts or [])
        if a.get('provider') == 'codex' and a.get('kind') != 'api_key'
    ]
    by_file = {}
    by_auth_index = {}
    by_email = defaultdict(list)
    for a in codex_accounts:
        aid = a['id']
        if a.get('name'):
            by_file[a['name']] = aid
        if a.get('auth_index'):
            by_auth_index[str(a['auth_index'])] = aid
        if a.get('email'):
            by_email[str(a['email']).lower()].append(aid)

    def resolve_aid(file_snap, auth_idx, label_snap):
        if file_snap and file_snap in by_file:
            return by_file[file_snap]
        if auth_idx and str(auth_idx) in by_auth_index:
            return by_auth_index[str(auth_idx)]
        if label_snap:
            matches = by_email.get(str(label_snap).lower()) or []
            if len(matches) == 1:
                return matches[0]
        return None

    passive_headers = {}
    swaps = defaultdict(lambda: {'count': 0, 'latest_requested': None, 'latest_response': None, 'latest_at_ms': 0})
    acct_samples = defaultdict(list)  # aid -> list of (rt, out, ttft)
    acct_by_workload = defaultdict(lambda: defaultdict(list))
    buffer_obs = defaultdict(list)  # aid -> [(ts_ms, header present)] for BUFFERED_MODELS only

    if db_path.exists():
        con = None
        try:
            con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=2.0)
            cols = {r[1] for r in con.execute('PRAGMA table_info(usage_events)').fetchall()}
            has_meta = 'response_metadata_json' in cols
            meta_expr = 'response_metadata_json' if has_meta else 'NULL'
            query = f"""
                SELECT timestamp_ms, auth_file_snapshot, auth_index, auth_label_snapshot,
                       resolved_model, response_model, reasoning_effort,
                       reasoning_tokens, output_tokens, ttft_ms, user_agent, {meta_expr}
                FROM usage_events
                WHERE provider = 'codex' AND failed = 0 AND timestamp_ms >= ?
                ORDER BY timestamp_ms ASC
            """
            for row in con.execute(query, (win_start,)).fetchall():
                (
                    ts_ms, file_snap, auth_idx, label_snap,
                    res_model, resp_model, effort,
                    rt, out_tok, ttft, ua, meta_json,
                ) = row
                aid = resolve_aid(file_snap, auth_idx, label_snap)
                if not aid:
                    continue

                if res_model and resp_model and res_model != resp_model:
                    sw = swaps[aid]
                    sw['count'] += 1
                    if ts_ms >= sw['latest_at_ms']:
                        sw['latest_requested'] = res_model
                        sw['latest_response'] = resp_model
                        sw['latest_at_ms'] = ts_ms

                routing = _extract_routing_from_meta(meta_json)
                if routing and res_model in BUFFERED_MODELS:
                    buffer_obs[aid].append((ts_ms, routing.get('safety_buffering_enabled') is True))
                if routing:
                    prev = passive_headers.get(aid)
                    if prev is None or ts_ms >= prev['observed_at_ms']:
                        sb = routing.get('safety_buffering_enabled')
                        if sb is None and routing.get('turn_state_bytes') is not None:
                            sb = False
                        passive_headers[aid] = {
                            'safety_buffering_enabled': sb,
                            'safety_buffering_faster_model': routing.get('safety_buffering_faster_model'),
                            'turn_state_bytes': routing.get('turn_state_bytes'),
                            'observed_at_ms': ts_ms,
                            'source': 'passive',
                        }

                rt_val = int(rt or 0)
                out_val = int(out_tok or 0)
                ttft_val = int(ttft) if isinstance(ttft, (int, float)) and ttft > 0 else None
                acct_samples[aid].append((rt_val, out_val, ttft_val))

                eff = str(effort or '').strip().lower()
                mdl = str(res_model or '').strip()
                if mdl and eff:
                    acct_by_workload[aid][(mdl, eff, _normalize_workload_tag(ua))].append((rt_val, out_val, ttft_val))

            if has_meta:
                missing_aids = {a['id'] for a in codex_accounts} - set(passive_headers)
                if missing_aids:
                    hrows = con.execute(
                        """
                        SELECT timestamp_ms, auth_file_snapshot, auth_index, auth_label_snapshot, response_metadata_json
                        FROM usage_events
                        WHERE provider = 'codex' AND failed = 0
                          AND timestamp_ms >= ? AND timestamp_ms < ?
                          AND response_metadata_json IS NOT NULL AND response_metadata_json != ''
                        ORDER BY timestamp_ms DESC
                        """,
                        (header_lookback_start, win_start),
                    ).fetchall()
                    for ts_ms, file_snap, auth_idx, label_snap, meta_json in hrows:
                        aid = resolve_aid(file_snap, auth_idx, label_snap)
                        if not aid or aid not in missing_aids:
                            continue
                        routing = _extract_routing_from_meta(meta_json)
                        if routing:
                            sb = routing.get('safety_buffering_enabled')
                            if sb is None and routing.get('turn_state_bytes') is not None:
                                sb = False
                            passive_headers[aid] = {
                                'safety_buffering_enabled': sb,
                                'safety_buffering_faster_model': routing.get('safety_buffering_faster_model'),
                                'turn_state_bytes': routing.get('turn_state_bytes'),
                                'observed_at_ms': ts_ms,
                                'source': 'passive',
                            }
                            missing_aids.discard(aid)
                            if not missing_aids:
                                break
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()

    probes = _load_probes(probes_path)

    merged_headers = {}
    for a in codex_accounts:
        aid = a['id']
        candidates = []
        if aid in passive_headers:
            candidates.append(passive_headers[aid])
        p_rec = probes.get(aid) or {}
        for pkey in ('light', 'iq', 'canary', 'fingerprint'):
            pe = p_rec.get(pkey)
            if isinstance(pe, dict) and pe.get('http_status') == 200 and pe.get('observed_at_ms'):
                if pe.get('requested_model') in BUFFERED_MODELS:
                    buffer_obs[aid].append((int(pe['observed_at_ms']), pe.get('safety_buffering_enabled') is True))
                candidates.append({
                    'safety_buffering_enabled': pe.get('safety_buffering_enabled'),
                    'safety_buffering_faster_model': pe.get('safety_buffering_faster_model'),
                    'turn_state_bytes': pe.get('turn_state_bytes'),
                    'observed_at_ms': int(pe['observed_at_ms']),
                    'source': f'probe:{pkey}',
                })
        if candidates:
            candidates.sort(key=lambda x: x['observed_at_ms'], reverse=True)
            merged_headers[aid] = candidates[0]

    ts_counts = Counter(
        h['turn_state_bytes']
        for h in merged_headers.values()
        if isinstance(h.get('turn_state_bytes'), int)
    )
    turn_state_baseline = ts_counts.most_common(1)[0][0] if sum(ts_counts.values()) >= 2 else None

    out_accounts = {}
    for a in codex_accounts:
        aid = a['id']
        hdr = merged_headers.get(aid) or {}
        recent_buffer = [present for _, present in sorted(buffer_obs.get(aid) or [])[-5:]]
        sb = (sum(recent_buffer) * 2 >= len(recent_buffer)) if recent_buffer else None
        faster = hdr.get('safety_buffering_faster_model')
        ts_bytes = hdr.get('turn_state_bytes')
        ts_drift = (
            turn_state_baseline is not None
            and isinstance(ts_bytes, int)
            and ts_bytes != turn_state_baseline
        )

        sw = swaps.get(aid) or {'count': 0, 'latest_requested': None, 'latest_response': None, 'latest_at_ms': 0}
        p_rec = probes.get(aid) or {}
        light_probe = p_rec.get('light')
        iq_probe = p_rec.get('iq') or p_rec.get('canary')
        fp_probe = p_rec.get('fingerprint')
        fp_status, fp_badge, fp_reason = _describe_fingerprint(fp_probe)

        probe_swapped = bool(
            (isinstance(light_probe, dict) and light_probe.get('model_swapped'))
            or (isinstance(iq_probe, dict) and iq_probe.get('model_swapped'))
            or (isinstance(fp_probe, dict) and fp_probe.get('model_swapped'))
        )

        # Build neutral workload stats (for latency / reasoning observability, never labeled as IQ degradation)
        wlist = []
        for (mdl, eff, wtag), vals in acct_by_workload.get(aid, {}).items():
            if len(vals) < 3:
                continue
            rts = [v[0] for v in vals]
            ttfts = [v[2] for v in vals if v[2] is not None]
            wlist.append({
                'model': mdl,
                'effort': eff,
                'workload': wtag,
                'count': len(vals),
                'avg_reasoning_tokens': round(sum(rts) / len(rts), 1),
                'p75_reasoning_tokens': round(_pctile(rts, 0.75), 1),
                'p50_ttft_ms': round(_median(ttfts)) if ttfts else None,
            })
        wlist.sort(key=lambda x: x['count'], reverse=True)

        all_s = acct_samples.get(aid) or []
        all_rts = [x[0] for x in all_s]
        all_ttfts = [x[2] for x in all_s if x[2] is not None]

        # 1) Routing badge (strictly factual protocol/header status, neutral for normal buffering)
        if sw['count'] > 0 or probe_swapped:
            routing_status = 'critical'
            routing_badge = '换模异常'
            routing_reason = (
                f"近 {window_hours}h 发生 {sw['count']} 次响应模型不一致（{sw['latest_requested']} -> {sw['latest_response']}）"
                if sw['count'] > 0 else '最近探测发现实际返回模型与请求模型不一致'
            )
        elif ts_drift:
            routing_status = 'critical'
            routing_badge = '状态偏移'
            routing_reason = f'turn-state 长度 {ts_bytes}B 偏离池基线 {turn_state_baseline}B'
        elif sb is False and fp_status == 'healthy' and fp_probe.get('safety_buffering_enabled') is False:
            # The fingerprint matched while the header was already absent: it says nothing here.
            routing_status = 'unmarked'
            routing_badge = ''
            routing_reason = '没有安全缓冲标记，但指纹实测相符'
        elif sb is False:
            routing_status = 'suspect'
            routing_badge = '疑似换模'
            routing_reason = '旗舰模型的响应缺少安全缓冲标记，和 luna 一样；请跑模型指纹确认'
        elif sb is True:
            routing_status = 'buffered'
            routing_badge = '安全缓冲'
            routing_reason = '旗舰模型的响应带安全缓冲标记，属正常'
        else:
            routing_status = 'unknown'
            routing_badge = ''
            routing_reason = '近期没有旗舰模型流量，可点轻量探测'

        # 2) True IQ status (ONLY from actual calibrated IQ exam!)
        iq_status = 'untested'
        iq_badge = None
        iq_reason = '尚未实测智商（点击“IQ 智商实测”跑 4 题校准考题，仅耗 ~600 tok）'
        if isinstance(iq_probe, dict) and iq_probe.get('http_status') == 200 and iq_probe.get('total_tasks'):
            passed = int(iq_probe.get('passed_tasks') or 0)
            total = int(iq_probe.get('total_tasks') or 4)
            tot_rt = int(iq_probe.get('total_reasoning_tokens') or 0)
            # Calibrated thresholds: Astra(med) passes 4/4 with ~400-1000 rt;
            # Astra(low) drops to 1/4; Luna burns >1800-2300 rt and fails strict_hard.
            if passed == total and tot_rt > 1600:
                iq_status = 'warn'
                iq_badge = f'IQ {passed}/{total} · 高耗'
                iq_reason = f'4 题全对但思考量异常偏高（{tot_rt} tok，满血基准约 400–900 tok），疑似轻量模型硬磨'
            elif passed == total:
                iq_status = 'healthy'
                iq_badge = f'IQ {passed}/{total}'
                iq_reason = f'校准 4 题全对（思考 {tot_rt} tok）；答对不等于没换模，型号以指纹为准'
            elif passed >= total - 1:
                iq_status = 'warn'
                iq_badge = f'IQ {passed}/{total}'
                iq_reason = f'校准 4 题答对 {passed}/{total} 题（思考 {tot_rt} tok），存在轻度波动或降档'
            else:
                iq_status = 'critical'
                iq_badge = f'IQ {passed}/{total} · 降智'
                iq_reason = f'校准 4 题仅对 {passed}/{total} 题（思考 {tot_rt} tok），明显低于满血水平'

        # Overall status for backwards compatibility: critical on swap/drift or low IQ
        if fp_status == 'critical':
            overall_status = 'critical'
            overall_badge = fp_badge
        elif routing_status == 'critical' or iq_status == 'critical':
            overall_status = 'critical'
            overall_badge = routing_badge if routing_status == 'critical' else iq_badge
        elif routing_status == 'suspect':
            overall_status = 'warn'
            overall_badge = routing_badge
        elif fp_status in ('warn', 'healthy'):
            overall_status = fp_status
            overall_badge = fp_badge
        elif iq_status == 'warn':
            overall_status = 'warn'
            overall_badge = iq_badge
        elif iq_status == 'healthy':
            overall_status = 'healthy'
            overall_badge = iq_badge
        elif routing_status == 'buffered':
            overall_status = 'neutral'
            overall_badge = routing_badge
        else:
            overall_status = 'unknown'
            overall_badge = '待观测'

        out_accounts[aid] = {
            'account_id': aid,
            'status': overall_status,
            'badge': overall_badge,
            'reason': fp_reason if fp_status != 'untested' else iq_reason if iq_status != 'untested' else routing_reason,
            'fp_status': fp_status,
            'fp_badge': fp_badge,
            'fp_reason': fp_reason,
            'routing_status': routing_status,
            'routing_badge': routing_badge,
            'routing_reason': routing_reason,
            'iq_status': iq_status,
            'iq_badge': iq_badge,
            'iq_reason': iq_reason,
            'safety_buffering_enabled': sb,
            'safety_buffering_faster_model': faster,
            'turn_state_bytes': ts_bytes,
            'turn_state_baseline': turn_state_baseline,
            'turn_state_drift': ts_drift,
            'header_observed_at_ms': hdr.get('observed_at_ms'),
            'header_source': hdr.get('source'),
            'model_swap_count': sw['count'],
            'latest_model_swap': (
                {'requested': sw['latest_requested'], 'response': sw['latest_response'], 'at_ms': sw['latest_at_ms']}
                if sw['count'] > 0 else None
            ),
            'window_hours': window_hours,
            'samples_24h': len(all_s),
            'avg_reasoning_tokens': round(sum(all_rts) / len(all_rts), 1) if all_rts else None,
            'p75_reasoning_tokens': round(_pctile(all_rts, 0.75), 1) if all_rts else None,
            'p50_ttft_ms': round(_median(all_ttfts)) if all_ttfts else None,
            'workloads': wlist[:4],
            'last_light_probe': light_probe,
            'last_iq_probe': iq_probe,
            'last_fingerprint_probe': fp_probe,
        }

    return {
        'generated_at_ms': now,
        'window_hours': window_hours,
        'turn_state_baseline': turn_state_baseline,
        'accounts': out_accounts,
    }


# --- Calibrated 4-task IQ exam generators (dynamic per run, deterministic local grading) ---

def _make_csp_task(rng):
    names = list(rng.choice(_CSP_NAME_POOLS))
    n0, n1, n2, n3, n4, n5 = names
    sols = []
    for perm in itertools.permutations(names):
        p = {n: i + 1 for i, n in enumerate(perm)}
        if not (p[n0] + 1 == p[n2]):
            continue
        if not (abs(p[n4] - p[n5]) == 3):
            continue
        if not (p[n1] > p[n5]):
            continue
        if not (p[n3] < p[n4]):
            continue
        if not (p[n0] % 2 == 1):
            continue
        if not (p[n5] != 2 and p[n5] != 4):
            continue
        if not (p[n3] + p[n1] == 7):
            continue
        if not (p[n2] > p[n4]):
            continue
        sols.append(list(perm))
    assert len(sols) == 1
    expected = sols[0]
    prompt = '\n'.join([
        f'Six people ({", ".join(names)}) sit in seats 1..6 from left to right. All 8 rules hold:',
        f'1. {n2} sits immediately to the right of {n0} (pos({n2}) == pos({n0}) + 1).',
        f'2. |pos({n4}) - pos({n5})| == 3.',
        f'3. {n1} sits to the right of {n5} (pos({n1}) > pos({n5})).',
        f'4. {n3} sits to the left of {n4} (pos({n3}) < pos({n4})).',
        f'5. {n0} sits in an odd-numbered seat.',
        f'6. {n5} is not in seat 2 and not in seat 4.',
        f'7. pos({n3}) + pos({n1}) == 7.',
        f'8. {n2} sits to the right of {n4} (pos({n2}) > pos({n4})).',
        'Return ONLY a JSON array of the 6 names from seat 1 to seat 6.',
    ])
    return {
        'id': 'csp_logic',
        'label': '6人排座回溯',
        'prompt': prompt,
        'check': lambda txt, exp=expected: _clean_json_text(txt) == exp,
    }


def _make_graph_parity_task(rng):
    for _ in range(40):
        base_edges = [
            (0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (1, 4),
            (2, 3), (2, 4), (2, 5), (3, 4), (3, 5), (4, 1), (4, 5),
        ]
        edges = [(u, v, rng.randint(1, 12)) for u, v in base_edges]
        adj = {i: [] for i in range(6)}
        for u, v, w in edges:
            adj[u].append((v, w))
        dist = {}
        pq = [(0, 0, 0, 0)]
        ans = None
        while pq:
            d, u, par, vis3 = heapq.heappop(pq)
            st = (u, par, vis3)
            if st in dist:
                continue
            dist[st] = d
            if u == 5 and par == 0 and vis3 == 1:
                ans = d
                break
            for v, w in adj[u]:
                nvis = 1 if (vis3 or v == 3) else 0
                nst = (v, par ^ 1, nvis)
                if nst not in dist:
                    heapq.heappush(pq, (d + w, v, par ^ 1, nvis))
        udist = {}
        upq = [(0, 0)]
        plain = None
        while upq:
            d, u = heapq.heappop(upq)
            if u in udist:
                continue
            udist[u] = d
            if u == 5:
                plain = d
                break
            for v, w in adj[u]:
                if v not in udist:
                    heapq.heappush(upq, (d + w, v))
        if ans is not None and plain is not None and ans > plain:
            edge_str = ', '.join(f'{u}->{v} ({w})' for u, v, w in edges)
            prompt = '\n'.join([
                f'Given a directed weighted graph on nodes 0..5 with edges (u -> v, weight):',
                f'{edge_str}.',
                'Find the minimum total weight of a directed walk from node 0 to node 5 that:',
                '- uses an EVEN number of edges (revisiting nodes/edges is allowed), AND',
                '- visits node 3 at least once.',
                'Return ONLY valid JSON: {"min_weight": int}',
            ])
            return {
                'id': 'graph_parity',
                'label': '奇偶约束最短路',
                'prompt': prompt,
                'check': lambda txt, exp=ans: isinstance(_clean_json_text(txt), dict) and _clean_json_text(txt).get('min_weight') == exp,
            }
    raise RuntimeError('failed to generate constrained graph')


def _make_strict_words_task(rng):
    first5, last5 = rng.choice(_STRICT_WORD_PRESETS)

    def _check(txt):
        arr = _clean_json_text(txt)
        if not isinstance(arr, list) or len(arr) != 5:
            return False
        if not all(isinstance(w, str) and w.isalpha() and w.islower() for w in arr):
            return False
        if [len(w) for w in arr] != [4, 5, 6, 7, 8]:
            return False
        if ''.join(w[0] for w in arr) != first5:
            return False
        if ''.join(w[-1] for w in arr) != last5:
            return False
        if any('e' in w or 'a' in w for w in arr):
            return False
        for w in arr:
            if len({c for c in w if c in 'iou'}) < 2:
                return False
        return True

    prompt = '\n'.join([
        'Output ONLY a JSON array of 5 lowercase English dictionary words (letters a-z only) satisfying ALL rules:',
        '1. Exact lengths must be [4, 5, 6, 7, 8] in order.',
        f'2. First letters in order must spell "{first5}" ({", ".join(first5)}).',
        f'3. Last letters in order must spell "{last5}" ({", ".join(last5)}).',
        '4. NO word may contain the letter "e" or "a".',
        '5. Every word must contain at least TWO DISTINCT vowels from {i, o, u}.',
        '6. Output ONLY the raw JSON array, no markdown or explanation.',
    ])
    return {
        'id': 'strict_hard',
        'label': '8约束精准造词',
        'prompt': prompt,
        'check': _check,
    }


def _make_str_pipeline_task(rng):
    letters = 'bcdfghjkmnpqrstvwxyzBCDFGHJKMNPQRSTVWXYZ'
    digits = '0123456789'
    chars = []
    for i in range(28):
        chars.append(rng.choice(digits if i % 3 == 1 else letters))
    raw = ''.join(chars)
    mult = rng.choice([3, 7])
    add = rng.choice([1, 3, 5])
    rot = rng.choice([3, 5, 7])

    s = ''.join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
    s = ''.join(str((int(c) * mult + add) % 10) if c.isdigit() else c for c in s)
    s = ''.join(c for i, c in enumerate(s) if i % 4 != 1)
    s = ''.join(c.swapcase() if (i % 2 == 0 and c.isalpha()) else c for i, c in enumerate(s))
    s = s[-rot:] + s[:-rot]
    expected = s

    prompt = '\n'.join([
        f'Start with s = "{raw}" (length 28). Apply these 5 rules strictly in order:',
        '1. Split s into 7 chunks of length 4, reverse each chunk individually, then concatenate.',
        f'2. Replace every digit d (0-9) with ((d * {mult} + {add}) mod 10); leave letters unchanged.',
        '3. Delete every character at 0-based index i where i mod 4 == 1 (indices 1, 5, 9, 13, 17, 21, 25).',
        '4. On the resulting string, swap case of ASCII letters ONLY at EVEN 0-based indices (0, 2, 4, ...); leave odd indices and digits unchanged.',
        f'5. Rotate the string RIGHT by {rot} characters (move the last {rot} chars to the front).',
        'Return ONLY valid JSON: {"result": "<string>"}',
    ])
    return {
        'id': 'str_hard',
        'label': '28位字符管线',
        'prompt': prompt,
        'check': lambda txt, exp=expected: isinstance(_clean_json_text(txt), dict) and _clean_json_text(txt).get('result') == exp,
    }


def _build_iq_suite(seed=None):
    rng = random.Random(seed)
    return [
        _make_csp_task(rng),
        _make_graph_parity_task(rng),
        _make_strict_words_task(rng),
        _make_str_pipeline_task(rng),
    ]


def _parse_codex_sse(lines_iter, t0):
    created_model = None
    completed_model = None
    usage = None
    reply_parts = []
    t_first_text = None
    for raw_line in lines_iter:
        line = raw_line.decode('utf-8', errors='replace').strip() if isinstance(raw_line, (bytes, bytearray)) else str(raw_line).strip()
        if not line.startswith('data: '):
            continue
        chunk = line[6:].strip()
        if not chunk or chunk == '[DONE]':
            continue
        try:
            ev = json.loads(chunk)
        except ValueError:
            continue
        et = ev.get('type')
        if et == 'response.created':
            created_model = (ev.get('response') or {}).get('model')
        elif et == 'response.output_text.delta':
            if t_first_text is None:
                t_first_text = round((time.monotonic() - t0) * 1000)
            reply_parts.append(ev.get('delta') or '')
        elif et == 'response.completed':
            resp_obj = ev.get('response') or {}
            completed_model = resp_obj.get('model')
            usage = resp_obj.get('usage')
    return created_model, completed_model, usage or {}, ''.join(reply_parts).strip(), t_first_text


def _execute_codex_call(token, acct_id, req_model, effort, instructions, prompt, timeout_s, opener=None):
    body_dict = {
        'model': req_model,
        'instructions': instructions,
        'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': prompt}]}],
        'store': False,
        'stream': True,
        'reasoning': {'effort': effort},
    }
    req = urllib.request.Request(
        CODEX_RESPONSES_URL,
        data=json.dumps(body_dict).encode('utf-8'),
        method='POST',
        headers={
            'Authorization': 'Bearer ' + token,
            'Chatgpt-Account-Id': acct_id,
            'Content-Type': 'application/json',
            'Accept': 'text/event-stream',
            'originator': 'codex_cli_rs',
            'User-Agent': 'codex_cli_rs/0.115.0 (Mac OS 15.0.0; arm64)',
        },
    )
    open_fn = opener or urllib.request.urlopen
    t0 = time.monotonic()
    http_status = None
    rheaders = {}
    created_model = completed_model = None
    usage = {}
    reply_text = ''
    t_headers_ms = None
    t_first_text_ms = None
    err_msg = None
    try:
        with open_fn(req, timeout=timeout_s) as resp:
            http_status = int(getattr(resp, 'status', 200))
            t_headers_ms = round((time.monotonic() - t0) * 1000)
            rheaders = {k.lower(): v for k, v in resp.headers.items()}
            created_model, completed_model, usage, reply_text, t_first_text_ms = _parse_codex_sse(resp, t0)
    except urllib.error.HTTPError as exc:
        http_status = int(exc.code)
        t_headers_ms = round((time.monotonic() - t0) * 1000)
        rheaders = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        raw_err = exc.read().decode('utf-8', errors='replace')[:300]
        err_msg = sanitize.sanitize_text(raw_err, max_len=240, single_line=True)

    total_ms = round((time.monotonic() - t0) * 1000)
    ts_raw = rheaders.get('x-codex-turn-state')
    ts_bytes = len(ts_raw.strip().encode('utf-8')) if isinstance(ts_raw, str) and ts_raw.strip() else None
    sb_raw = rheaders.get('x-codex-safety-buffering-enabled')
    if isinstance(sb_raw, str) and sb_raw.strip():
        sb_enabled = sb_raw.strip().lower() in ('true', '1', 'yes')
    elif http_status == 200:
        sb_enabled = False
    else:
        sb_enabled = None
    faster_model = (rheaders.get('x-codex-safety-buffering-faster-model') or '').strip()[:120] or None
    actual_model = completed_model or created_model
    return {
        'http_status': http_status,
        'actual_model': actual_model,
        'model_swapped': bool(http_status == 200 and actual_model and actual_model != req_model),
        'safety_buffering_enabled': sb_enabled,
        'safety_buffering_faster_model': faster_model,
        'turn_state_bytes': ts_bytes,
        'headers_ms': t_headers_ms,
        'ttft_ms': t_first_text_ms or t_headers_ms,
        'total_ms': total_ms,
        'input_tokens': usage.get('input_tokens'),
        'output_tokens': usage.get('output_tokens'),
        'reasoning_tokens': (usage.get('output_tokens_details') or {}).get('reasoning_tokens'),
        'reply_text': reply_text,
        'error': err_msg,
    }


def probe_codex_account(account_id, mode='light', model=None, probes_path=None, opener=None, cooldown_sec=PROBE_COOLDOWN_SEC):
    """Run an on-demand Codex probe: 'light' (headers), 'fingerprint' (24 one-word answers) or 'iq'/'canary' (4-task exam)."""
    mode = str(mode or 'light').strip().lower()
    if mode == 'canary':
        mode = 'iq'
    if mode not in ('light', 'iq', 'fingerprint'):
        raise backend.Rejected('探测模式无效，仅支持 light、iq 或 fingerprint', 400)
    if not isinstance(account_id, str) or not account_id.strip():
        raise backend.Rejected('请选择 Codex 账号', 400)

    a = backend.find_account(account_id)
    if a.get('provider') != 'codex' or a.get('kind') == 'api_key':
        raise backend.Rejected('探测目前仅支持 Codex OAuth 账号', 400)
    if a.get('disabled'):
        raise backend.Rejected('已停用账号不支持探测', 400)

    if mode == 'fingerprint':
        baseline = codex_fingerprint.load_baseline()
        if str(model or DEFAULT_PROBE_MODEL).strip() not in baseline['models']:
            raise backend.Rejected('该型号还没有指纹基线', 400)

    now_mono = time.monotonic()
    with _PROBE_LOCK:
        last_m = _LAST_PROBE_MONO.get(account_id, 0.0)
        if cooldown_sec > 0 and now_mono - last_m < cooldown_sec:
            wait_s = int(cooldown_sec - (now_mono - last_m)) + 1
            raise backend.Rejected(f'该账号刚完成探测，请 {wait_s} 秒后再试', 429)
        _LAST_PROBE_MONO[account_id] = now_mono

    disk = backend._load_disk_cred(a.get('name'))
    token = str(disk.get('access_token') or '').strip()
    acct_id = str(disk.get('account_id') or a.get('account_id') or '').strip()
    if not token or not acct_id:
        raise backend.Rejected('账号凭证缺少 access_token 或 account_id，无法探测', 422)

    req_model = str(model or DEFAULT_PROBE_MODEL).strip()
    if not req_model or len(req_model) > 120 or any(ch.isspace() for ch in req_model):
        raise backend.Rejected('探测模型名称无效', 400)

    if mode == 'light':
        try:
            r = _execute_codex_call(
                token, acct_id, req_model, 'low',
                'You are a helpful assistant.', 'Reply with just OK.', 30, opener=opener,
            )
        except Exception as exc:
            raise backend.Rejected(
                '探测请求失败：' + sanitize.sanitize_text(str(exc), max_len=160, single_line=True), 502
            ) from None
        entry = {
            'mode': 'light',
            'observed_at_ms': int(time.time() * 1000),
            'requested_model': req_model,
            **{k: v for k, v in r.items() if k != 'reply_text'},
        }
        _save_probe_entry(account_id, 'light', entry, path=probes_path)
        return {'status': 'ok', 'probe': entry}

    if mode == 'fingerprint':
        t0 = time.monotonic()

        def _call(mdl, effort, instructions, prompt):
            try:
                return _execute_codex_call(token, acct_id, mdl, effort, instructions, prompt, 30, opener=opener)
            except Exception as exc:
                return {'http_status': 0, 'error': sanitize.sanitize_text(str(exc), max_len=160, single_line=True)}

        plan = codex_fingerprint.probe_plan()
        samples, raws = codex_fingerprint.ask(_call, req_model, plan)
        ok = [r for r in raws if r.get('http_status') == 200]
        failed = next((r for r in raws if r.get('http_status') != 200), {})
        enough = len(samples) * 3 >= len(plan) * 2
        entry = {
            'mode': 'fingerprint',
            'observed_at_ms': int(time.time() * 1000),
            'http_status': 200 if enough else (failed.get('http_status') or 502),
            'requested_model': req_model,
            'actual_model': ok[0].get('actual_model') if ok else None,
            'model_swapped': any(r.get('model_swapped') for r in ok),
            'safety_buffering_enabled': sum(r.get('safety_buffering_enabled') is True for r in ok) * 2 > len(ok) if ok else None,
            'turn_state_bytes': ok[0].get('turn_state_bytes') if ok else None,
            'total_tokens': sum((r.get('input_tokens') or 0) + (r.get('output_tokens') or 0) for r in ok),
            'total_ms': round((time.monotonic() - t0) * 1000),
            'baseline_date': baseline.get('calibrated_at'),
            'error': failed.get('error'),
        }
        if enough:
            entry.update(codex_fingerprint.classify(samples, req_model, baseline))
        _save_probe_entry(account_id, 'fingerprint', entry, path=probes_path)
        return {'status': 'ok', 'probe': entry}

    suite = _build_iq_suite()
    t0_all = time.monotonic()

    def _run_task(task):
        try:
            r = _execute_codex_call(
                token, acct_id, req_model, 'medium',
                'You are a rigorous problem solver. Follow the output format strictly.',
                task['prompt'], 90, opener=opener,
            )
        except Exception as exc:
            return {
                'id': task['id'], 'label': task['label'], 'http_status': 0, 'passed': False,
                'total_ms': 0, 'output_tokens': 0, 'reasoning_tokens': 0,
                'error': sanitize.sanitize_text(str(exc), max_len=160, single_line=True),
                '_raw': None,
            }
        passed = False
        if r['http_status'] == 200:
            try:
                passed = bool(task['check'](r['reply_text']))
            except Exception:
                passed = False
        return {
            'id': task['id'],
            'label': task['label'],
            'http_status': r['http_status'],
            'passed': passed,
            'total_ms': r['total_ms'],
            'output_tokens': r['output_tokens'] or 0,
            'reasoning_tokens': r['reasoning_tokens'] or 0,
            'error': r['error'],
            '_raw': r,
        }

    if opener is not None:
        task_results = [_run_task(t) for t in suite]
    else:
        with ThreadPoolExecutor(max_workers=4) as ex:
            task_results = list(ex.map(_run_task, suite))

    total_wall_ms = round((time.monotonic() - t0_all) * 1000)
    raws = [tr['_raw'] for tr in task_results if tr.get('_raw')]
    ok_raws = [r for r in raws if r['http_status'] == 200]
    first_raw = ok_raws[0] if ok_raws else (raws[0] if raws else {})
    overall_http = 200 if len(ok_raws) == len(suite) else (first_raw.get('http_status') or 502)

    passed_count = sum(1 for tr in task_results if tr['passed'])
    total_out = sum(tr['output_tokens'] for tr in task_results)
    total_rt = sum(tr['reasoning_tokens'] for tr in task_results)
    any_swapped = any(r.get('model_swapped') for r in ok_raws)

    entry = {
        'mode': 'iq',
        'observed_at_ms': int(time.time() * 1000),
        'http_status': overall_http,
        'requested_model': req_model,
        'actual_model': first_raw.get('actual_model'),
        'model_swapped': any_swapped,
        'safety_buffering_enabled': first_raw.get('safety_buffering_enabled'),
        'safety_buffering_faster_model': first_raw.get('safety_buffering_faster_model'),
        'turn_state_bytes': first_raw.get('turn_state_bytes'),
        'passed_tasks': passed_count,
        'total_tasks': len(suite),
        'total_output_tokens': total_out,
        'total_reasoning_tokens': total_rt,
        'total_ms': total_wall_ms,
        'tasks': [{k: v for k, v in tr.items() if k != '_raw'} for tr in task_results],
        'error': next((tr['error'] for tr in task_results if tr.get('error')), None),
    }
    _save_probe_entry(account_id, 'iq', entry, path=probes_path)
    return {'status': 'ok', 'probe': entry}
