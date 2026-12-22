"""Business model slot registry, live status aggregation, and active probes.

Stores slot->model mappings in ~/.local/share/hge/model-slots.json (shared with the Go gateway
via mtime-cached hot-reload) so all business systems can point to stable slot IDs (`slot/<name>`)
and switch primary/fallback models from HG without touching remote service configs.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request

import backend

SLOTS_FILE = Path(os.getenv('HG_SLOTS_FILE', str(backend.DATA / 'model-slots.json')))
CATALOG_LOCK = threading.RLock()
PROBE_LOCK = threading.Lock()
PROBE_CACHE: dict[str, dict] = {}
SLOT_ID_RE = re.compile(r'^slot/[a-z0-9][a-z0-9._-]{1,48}$')
ALLOWED_KINDS = ('chat', 'vision', 'image', 'task')
SYSTEM_ORDER = ('应用甲', '应用乙', '电商系统', 'MoviePilot', 'OCI Hermes', '应用丙')

_CHANNEL_400_TOKENS = (
    'model_not_found',
    'unknown provider',
    'no auth',
    'unsupported model',
    'cooldown',
    'quota',
    'invalid_api_key',
    'billing',
    'rate_limit',
)

DEFAULT_SLOTS: dict[str, dict] = {
    'slot/demoapp-chat': {
        'id': 'slot/demoapp-chat', 'system': '应用甲', 'label': '主对话（含助手）',
        'kind': 'chat', 'model': 'claude-sonnet-5-5', 'fallbacks': ['grok-4.7', 'gpt-6.2-sol'], 'enabled': True,
    },
    'slot/demoapp-deep': {
        'id': 'slot/demoapp-deep', 'system': '应用甲', 'label': '深想与思考层（Hindsight）',
        'kind': 'chat', 'model': 'grok-4.7', 'fallbacks': ['claude-sonnet-5-5', 'gpt-6.2-sol'], 'enabled': True,
    },
    'slot/demoapp-fast': {
        'id': 'slot/demoapp-fast', 'system': '应用甲', 'label': '轻量快任务（邮件/清洗/标题）',
        'kind': 'task', 'model': 'grok-4.7', 'fallbacks': ['claude-haiku-5-5', 'gcp-gemini-3.8-flash'], 'enabled': True,
    },
    'slot/demoapp-image': {
        'id': 'slot/demoapp-image', 'system': '应用甲', 'label': '生图（曲绘/壁纸/画室）',
        'kind': 'image', 'model': 'gpt-image-2.6', 'fallbacks': ['grok-imagine-image-2.0'], 'enabled': True,
    },
    'slot/alice-chat': {
        'id': 'slot/alice-chat', 'system': '应用乙', 'label': 'QQ 主对话',
        'kind': 'vision', 'model': 'gcp-gemini-3.8-flash', 'fallbacks': ['grok-4.7', 'gpt-6.1-terra'], 'enabled': True,
    },
    'slot/alice-vision': {
        'id': 'slot/alice-vision', 'system': '应用乙', 'label': '看图识别',
        'kind': 'vision', 'model': 'gpt-6.1-terra', 'fallbacks': ['gcp-gemini-3.8-flash', 'grok-4.7'], 'enabled': True,
    },
    'slot/mercari-main': {
        'id': 'slot/mercari-main', 'system': '电商系统', 'label': '回复起草 / 调价 / 实拍',
        'kind': 'vision', 'model': 'gpt-6.2-sol', 'fallbacks': ['claude-sonnet-5-5', 'gpt-6-luna'], 'enabled': True,
    },
    'slot/mercari-vision': {
        'id': 'slot/mercari-vision', 'system': '电商系统', 'label': '快拍识图（高精度视觉）',
        'kind': 'vision', 'model': 'studio/gemini-4-carbon',
        'fallbacks': ['studio/gemini-3.8-flash', 'gpt-6.3-astra', 'claude-sonnet-5-5'], 'enabled': True,
    },
    'slot/mercari-translate': {
        'id': 'slot/mercari-translate', 'system': '电商系统', 'label': '日语翻译',
        'kind': 'chat', 'model': 'gpt-6-luna', 'fallbacks': ['claude-sonnet-5-5', 'gpt-6.2-sol'], 'enabled': True,
    },
    'slot/mercari-dsh': {
        'id': 'slot/mercari-dsh', 'system': '电商系统', 'label': '执行器（DSH / Yahoo 上架）',
        'kind': 'chat', 'model': 'claude-sonnet-5-5', 'fallbacks': ['gpt-6.2-sol', 'grok-4.7'], 'enabled': True,
    },
    'slot/moviepilot': {
        'id': 'slot/moviepilot', 'system': 'MoviePilot', 'label': '剧集与片名识别',
        'kind': 'task', 'model': 'grok-4.6', 'fallbacks': ['grok-4.7', 'gcp-gemini-3.8-flash'], 'enabled': True,
    },
    'slot/mano-chat': {
        'id': 'slot/mano-chat', 'system': 'OCI Hermes', 'label': 'Mano 对话与巡检',
        'kind': 'chat', 'model': 'grok-4.6', 'fallbacks': ['grok-4.7', 'gpt-6.2-sol'], 'enabled': True,
    },
    'slot/demoapp3-distill': {
        'id': 'slot/demoapp3-distill', 'system': '应用丙', 'label': '蒸馏模型（OpenAI 通道）',
        'kind': 'task', 'model': 'gpt-6.1-sol', 'fallbacks': ['grok-4.7', 'gpt-6.2-sol'], 'enabled': True,
    },
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _slots_path() -> Path:
    env = os.getenv('HG_SLOTS_FILE', '').strip()
    return Path(env) if env else SLOTS_FILE


def _atomic_write(path: Path, payload: dict, *, expected=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + '\n'
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(raw.encode('utf-8'))
            out.flush()
            os.fsync(out.fileno())
        if expected is None:
            os.link(tmp, path)
        else:
            # Serialize the final comparison and replacement across admin processes.
            with path.open('rb') as current:
                fcntl.flock(current, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not os.path.samestat(os.fstat(current.fileno()), path.stat()) or current.read() != expected:
                    raise backend.Rejected('槽位配置已变更，请刷新后重试', 409)
                os.replace(tmp, path)
    except (FileExistsError, FileNotFoundError, BlockingIOError) as exc:
        raise backend.Rejected('槽位配置已变更，请刷新后重试', 409) from exc
    finally:
        Path(tmp).unlink(missing_ok=True)


def load_catalog(seed_if_missing: bool = True) -> dict:
    with CATALOG_LOCK:
        return _read_catalog(seed_if_missing)


def _defaults():
    # Seeded defaults use updated_at=0 so pre-existing usage history is still visible.
    return {
        'version': 1,
        'slots': {k: {**v, 'updated_at': 0, 'model_updated_at': 0} for k, v in DEFAULT_SLOTS.items()},
    }


def _read_catalog(seed_if_missing: bool, *, raw=None) -> dict:
    path = _slots_path()
    if raw is None and not path.is_file():
        if not seed_if_missing:
            return {'version': 1, 'slots': {}}
        seeded = _defaults()
        try:
            _atomic_write(path, seeded)
        except OSError:
            pass
        return seeded
    try:
        data = json.loads(raw if raw is not None else path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise backend.Rejected('无法读取槽位配置，请检查文件后重试', 503) from exc
    if not isinstance(data, dict) or not isinstance(data.get('slots'), dict):
        raise backend.Rejected('槽位配置格式无效，已停止写入', 503)
    out = {}
    for k, v in data['slots'].items():
        if not isinstance(v, dict):
            continue
        sid = str(v.get('id') or k).strip()
        if not sid:
            continue
        if sid in out:
            raise backend.Rejected('槽位 ID 重复，已停止写入', 409)
        upd = int(v.get('updated_at') or 0)
        mod_upd = int(v.get('model_updated_at', upd) or 0)
        out[sid] = {
            'id': sid,
            'system': str(v.get('system') or '未分组').strip(),
            'label': str(v.get('label') or sid).strip(),
            'kind': str(v.get('kind') or 'chat').strip(),
            'model': str(v.get('model') or '').strip(),
            'fallbacks': [str(x).strip() for x in (v.get('fallbacks') or []) if isinstance(x, str) and x.strip()],
            'enabled': bool(v.get('enabled', True)),
            'updated_at': upd,
            'model_updated_at': mod_upd,
        }
    return {'version': int(data.get('version') or 1), 'slots': out}


def _first_client_key() -> str:
    try:
        cfg = backend.management('/config')
        keys = ((cfg.get('access') or {}).get('api-keys')) or []
        for k in keys:
            if isinstance(k, str) and k.strip():
                return k.strip()
    except Exception:
        pass
    return ''


def fetch_live_models() -> tuple[list[dict], str]:
    """Read live /v1/models from local HG gateway (real models only, excluding slot/*)."""
    key = _first_client_key()
    headers = {'Accept': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    req = urllib.request.Request(backend.BASE_URL.rstrip('/') + '/v1/models', headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=4) as resp:
            body = json.loads(resp.read().decode('utf-8'))
        rows = body.get('data') if isinstance(body, dict) else []
        models = []
        seen = set()
        for item in rows or []:
            if not isinstance(item, dict):
                continue
            mid = str(item.get('id') or '').strip()
            owned = str(item.get('owned_by') or '').strip()
            if not mid or mid in seen or owned == 'hachimi-slot' or mid.lower().startswith('slot/'):
                continue
            seen.add(mid)
            model = {'id': mid, 'owned_by': owned or 'unknown'}
            for field, alias in (('input_modalities', 'supportedInputModalities'),
                                 ('output_modalities', 'supportedOutputModalities')):
                values = item.get(field) or item.get(alias)
                if isinstance(values, list):
                    model[field] = [x.lower() for x in values if isinstance(x, str)]
            models.append(model)
        models.sort(key=lambda m: (m['owned_by'], m['id']))
        return models, ''
    except Exception as exc:
        return [], f'无法读取网关 /v1/models：{exc}'


def fetch_cooling_models() -> dict[str, dict]:
    """Collect active pool-wide per-model cooldowns from non-disabled credentials.

    A model is only marked cooling if NO healthy peer credential in the same provider
    is currently available to serve it.
    """
    cooling: dict[str, dict] = {}
    try:
        creds = backend.credentials()
    except Exception:
        return cooling
    if isinstance(creds, dict):
        creds = creds.get('credentials') or creds.get('files') or creds.get('data') or []
    if not isinstance(creds, list):
        return cooling

    by_provider: dict[str, list[dict]] = {}
    for idx, cred in enumerate(creds):
        if not isinstance(cred, dict) or cred.get('disabled'):
            continue
        prov = str(cred.get('provider') or '').strip().lower() or f'__anon_{idx}'
        by_provider.setdefault(prov, []).append(cred)

    for _prov, group in by_provider.items():
        # Collect per-credential cooldown state within this provider pool.
        cred_states = []
        models_seen: dict[str, dict] = {}
        for cred in group:
            unusable = bool(cred.get('requires_sign_in')) or bool(cred.get('unavailable'))
            whole_cred_cooling = False
            model_cds: dict[str, dict] = {}
            for cd in cred.get('cooldowns') or []:
                if not isinstance(cd, dict):
                    continue
                rem = cd.get('remaining_seconds')
                if not isinstance(rem, (int, float)) or rem <= 0:
                    continue
                rem_sec = int(rem)
                scope = str(cd.get('scope') or '').strip().lower()
                if scope in ('credential', 'account'):
                    whole_cred_cooling = True
                elif scope == 'model':
                    mk = str(cd.get('model_key') or '').strip()
                    if not mk:
                        continue
                    info = {
                        'remaining_seconds': rem_sec,
                        'http_status': cd.get('http_status'),
                        'reason': str(cd.get('reason') or '').strip(),
                    }
                    model_cds[mk] = info
                    prev = models_seen.get(mk)
                    if prev is None or rem_sec < prev['remaining_seconds']:
                        models_seen[mk] = info
            cred_states.append((unusable, whole_cred_cooling, model_cds))

        for mk, best_cd in models_seen.items():
            # If any enabled credential in the same provider is healthy for this model, skip.
            has_healthy_peer = any(
                (not unusable) and (not whole_cd) and (mk not in m_cds)
                for unusable, whole_cd, m_cds in cred_states
            )
            if has_healthy_peer:
                continue
            prev = cooling.get(mk)
            if prev is None or best_cd['remaining_seconds'] < prev['remaining_seconds']:
                cooling[mk] = best_cd
    return cooling


def _format_cooldown_hint(cd: dict) -> str:
    rem = max(1, int(cd.get('remaining_seconds') or 0))
    duration = f'{rem} 秒' if rem < 60 else f'约 {math.ceil(rem / 60)} 分钟'
    status = cd.get('http_status')
    prefix = f'HTTP {status} · ' if status else ''
    return prefix + duration


def _classify_error(status_code: int, summary: str) -> str:
    """Classify a failed gateway event into client_cancel, request_scoped, or channel."""
    low = (summary or '').lower()
    code = int(status_code or 0)
    if code == 499 or '[http_499]' in low or 'context canceled' in low or 'client disconnected' in low:
        return 'client_cancel'
    if '[request_scoped' in low or code == 422:
        return 'request_scoped'
    if code == 400:
        if any(tok in low for tok in _CHANNEL_400_TOKENS):
            return 'channel'
        return 'request_scoped'
    return 'channel'


def _same_model_target(actual: str, primary: str) -> bool:
    a = (actual or '').strip().lower()
    p = (primary or '').strip().lower()
    if not a or not p:
        return True
    if a == p:
        return True
    # Channel/provider prefixes (e.g. gcp-gemini-3.8-flash -> gemini-3.8-flash,
    # trae-ent-minimax-m4-highspeed-max -> minimax-m4-highspeed-max, studio/foo -> foo).
    if p.endswith('/' + a) or a.endswith('/' + p):
        return True
    if len(a) >= 6 and p.endswith('-' + a):
        return True
    if len(p) >= 6 and a.endswith('-' + p):
        return True
    return False


def _is_fallback_event(actual: str, primary: str, fallbacks: list[str] | None, slot_id: str) -> bool:
    a = (actual or '').strip()
    if not a or a.lower() == (slot_id or '').strip().lower():
        return False
    if _same_model_target(a, primary):
        return False
    if fallbacks is None:
        return True
    if not fallbacks:
        return False
    return any(_same_model_target(a, fb) for fb in fallbacks)


def _count_fallback_hits(
    actual_models: dict[str, int],
    primary: str,
    slot_id: str,
    fallbacks: list[str] | None = None,
) -> int:
    return sum(
        cnt for m, cnt in (actual_models or {}).items()
        if _is_fallback_event(m, primary, fallbacks, slot_id)
    )


def _empty_stats() -> dict:
    return {
        'requests_24h': 0,
        'total_requests_24h': 0,
        'failed_24h': 0,
        'channel_failed_24h': 0,
        'client_cancel_24h': 0,
        'request_rejected_24h': 0,
        'requests_1h': 0,
        'failed_1h': 0,
        'channel_failed_1h': 0,
        'client_cancel_1h': 0,
        'request_rejected_1h': 0,
        'requests_30m': 0,
        'fallback_hits_30m': 0,
        'fallback_hits_24h': 0,
        'success_rate_24h': None,
        'channel_success_rate_24h': None,
        'success_rate_1h': None,
        'p50_latency_ms': None,
        'last_at': None,
        'last_ok_at': None,
        'last_primary_ok_at': None,
        'last_fallback_at': None,
        'last_fallback_model': '',
        'last_error_at': None,
        'last_error_status': None,
        'last_error_summary': '',
        'last_channel_error_at': None,
        'last_channel_error_status': None,
        'last_channel_error_summary': '',
        'consecutive_channel_fails': 0,
        'recent_primary_ok_streak': 0,
        'recent_ok_streak': 0,
        'last_actual_model': '',
        'actual_models': {},
        'recent_errors': [],
    }


def _query_slot_telemetry(slot_map: dict[str, dict], db_path: Path | None = None) -> dict[str, dict]:
    """Aggregate 30m / 1h / 24h metrics, fallback hits, and classified errors per slot.

    Events predating a slot's model switch (`model_updated_at`) are excluded from current-config
    health, fallback counts, and failure rates, while `total_requests_24h` preserves overall volume.
    """
    out: dict[str, dict] = {}
    slot_ids = list(slot_map.keys())
    if not slot_ids:
        return out
    path = db_path or backend.HISTORY_DB
    if not path.is_file():
        return out
    now_ms = _now_ms()
    since_24h = now_ms - 86400 * 1000
    since_1h = now_ms - 3600 * 1000
    since_30m = now_ms - 1800 * 1000
    placeholders = ','.join('?' for _ in slot_ids)
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2)
        conn.execute('PRAGMA busy_timeout=1500')
    except Exception:
        return out
    try:
        rows = conn.execute(
            f"""
            SELECT requested_model,
                   coalesce(resolved_model, model, '') AS actual_model,
                   timestamp_ms,
                   coalesce(latency_ms, 0) AS latency_ms,
                   coalesce(failed, 0) AS failed,
                   coalesce(fail_status_code, 0) AS status_code,
                   coalesce(fail_summary, '') AS fail_summary
            FROM usage_events
            WHERE timestamp_ms >= ?
              AND requested_model IN ({placeholders})
            ORDER BY timestamp_ms DESC
            LIMIT 20000
            """,
            [since_24h, *slot_ids],
        ).fetchall()
    except Exception:
        return out
    finally:
        conn.close()

    by_slot: dict[str, list] = {}
    for row in rows:
        by_slot.setdefault(row[0], []).append(row)

    for sid, all_evs in by_slot.items():
        slot = slot_map.get(sid) or {}
        primary = str(slot.get('model') or '').strip()
        fallbacks = list(slot.get('fallbacks') or [])
        cutoff_ms = int(slot.get('model_updated_at', slot.get('updated_at')) or 0)
        evs = [r for r in all_evs if r[2] >= cutoff_ms] if cutoff_ms > 0 else all_evs

        req_24h = len(evs)
        total_req_24h = len(all_evs)
        fail_24h = 0
        ch_fail_24h = 0
        cancel_24h = 0
        rej_24h = 0
        req_1h = 0
        fail_1h = 0
        ch_fail_1h = 0
        cancel_1h = 0
        rej_1h = 0
        req_30m = 0
        fb_30m = 0
        fb_24h = 0
        latencies = []
        last_ok_at = None
        last_primary_ok_at = None
        last_fallback_at = None
        last_fallback_model = ''
        last_err_at = None
        last_err_status = None
        last_err_summary = ''
        last_ch_err_at = None
        last_ch_err_status = None
        last_ch_err_summary = ''
        last_actual_model = ''
        last_at = evs[0][2] if evs else (all_evs[0][2] if all_evs else None)
        recent_errors = []
        actual_models: dict[str, int] = {}

        # Streaks evaluated from newest event backwards.
        consec_ch_fails = 0
        consec_ch_open = True
        primary_ok_streak = 0
        primary_ok_open = True
        ok_streak = 0
        ok_open = True

        for _req_m, actual_m, ts_ms, lat_ms, failed, code, summary in evs:
            is_fail = bool(failed) or (code >= 400)
            is_fb = _is_fallback_event(actual_m, primary, fallbacks, sid)
            is_primary = _same_model_target(actual_m, primary)

            if not last_actual_model and actual_m:
                last_actual_model = actual_m
            if actual_m:
                actual_models[actual_m] = actual_models.get(actual_m, 0) + 1
            if ts_ms >= since_30m:
                req_30m += 1
            if is_fb:
                fb_24h += 1
                if ts_ms >= since_30m:
                    fb_30m += 1
                if last_fallback_at is None:
                    last_fallback_at = ts_ms
                    last_fallback_model = actual_m
            if ts_ms >= since_1h:
                req_1h += 1

            if is_fail:
                kind = _classify_error(code, summary)
                fail_24h += 1
                if ts_ms >= since_1h:
                    fail_1h += 1
                if kind == 'client_cancel':
                    cancel_24h += 1
                    if ts_ms >= since_1h:
                        cancel_1h += 1
                    ok_open = False
                elif kind == 'request_scoped':
                    rej_24h += 1
                    if ts_ms >= since_1h:
                        rej_1h += 1
                else:
                    ch_fail_24h += 1
                    if ts_ms >= since_1h:
                        ch_fail_1h += 1
                    if last_ch_err_at is None:
                        last_ch_err_at = ts_ms
                        last_ch_err_status = code or None
                        last_ch_err_summary = (summary or '').strip()[:240]
                    if consec_ch_open:
                        consec_ch_fails += 1
                    primary_ok_open = False
                    ok_open = False

                if last_err_at is None:
                    last_err_at = ts_ms
                    last_err_status = code or None
                    last_err_summary = (summary or '').strip()[:240]
                if len(recent_errors) < 8:
                    recent_errors.append({
                        'timestamp_ms': ts_ms,
                        'resolved_model': actual_m,
                        'status_code': code or None,
                        'category': kind,
                        'summary': (summary or '').strip()[:300] or (f'HTTP {code}' if code else '请求失败'),
                    })
            else:
                if last_ok_at is None:
                    last_ok_at = ts_ms
                consec_ch_open = False
                if ok_open:
                    ok_streak += 1
                if is_primary and not is_fb:
                    if last_primary_ok_at is None:
                        last_primary_ok_at = ts_ms
                    if primary_ok_open:
                        primary_ok_streak += 1
                elif is_fb:
                    primary_ok_open = False
                if lat_ms and lat_ms > 0:
                    latencies.append(int(lat_ms))

        latencies.sort()
        p50 = latencies[len(latencies) // 2] if latencies else None
        out[sid] = {
            'requests_24h': req_24h,
            'total_requests_24h': total_req_24h,
            'failed_24h': fail_24h,
            'channel_failed_24h': ch_fail_24h,
            'client_cancel_24h': cancel_24h,
            'request_rejected_24h': rej_24h,
            'requests_1h': req_1h,
            'failed_1h': fail_1h,
            'channel_failed_1h': ch_fail_1h,
            'client_cancel_1h': cancel_1h,
            'request_rejected_1h': rej_1h,
            'requests_30m': req_30m,
            'fallback_hits_30m': fb_30m,
            'fallback_hits_24h': fb_24h,
            'success_rate_24h': round(((req_24h - fail_24h) / req_24h) * 100.0, 1) if req_24h else None,
            'channel_success_rate_24h': round(((req_24h - ch_fail_24h) / req_24h) * 100.0, 1) if req_24h else None,
            'success_rate_1h': round(((req_1h - ch_fail_1h) / req_1h) * 100.0, 1) if req_1h else None,
            'p50_latency_ms': p50,
            'last_at': last_at,
            'last_ok_at': last_ok_at,
            'last_primary_ok_at': last_primary_ok_at,
            'last_fallback_at': last_fallback_at,
            'last_fallback_model': last_fallback_model,
            'last_error_at': last_err_at,
            'last_error_status': last_err_status,
            'last_error_summary': last_err_summary,
            'last_channel_error_at': last_ch_err_at,
            'last_channel_error_status': last_ch_err_status,
            'last_channel_error_summary': last_ch_err_summary,
            'consecutive_channel_fails': consec_ch_fails,
            'recent_primary_ok_streak': primary_ok_streak,
            'recent_ok_streak': ok_streak,
            'last_actual_model': last_actual_model,
            'actual_models': actual_models,
            'recent_errors': recent_errors,
        }
    return out


def _compute_health(
    slot: dict,
    live_set: set[str] | None,
    stats: dict,
    probe: dict | None,
    cooling_models: dict[str, dict] | None = None,
    now_ms: int | None = None,
) -> tuple[str, str]:
    if not slot.get('enabled', True):
        return 'disabled', '已停用'
    primary = slot.get('model') or ''
    if not primary:
        return 'error', '未选择主模型'
    if live_set is not None and primary not in live_set:
        if cooling_models and primary in cooling_models:
            live_fallbacks = [fb for fb in (slot.get('fallbacks') or []) if fb in live_set]
            hint = _format_cooldown_hint(cooling_models[primary])
            if live_fallbacks:
                return 'warn', f'主模型 {primary} 临时冷却中（{hint}后最早可重试），备用模型 {live_fallbacks[0]} 已登记'
            return 'error', f'主模型 {primary} 临时冷却中（{hint}后最早可重试）'
        return 'error', f'主模型 {primary} 当前未在网关注册'

    now = now_ms if now_ms is not None else _now_ms()
    since_1h = now - 3600 * 1000

    last_ok = stats.get('last_ok_at') or 0
    last_primary_ok = stats.get('last_primary_ok_at') or 0
    last_ch_err = stats.get('last_channel_error_at') or 0
    last_fb_at = stats.get('last_fallback_at') or 0

    probe_ts = int(probe.get('checked_at') or 0) if probe else 0
    probe_ok_primary = bool(probe and probe.get('ok') and not probe.get('fallback_from'))
    if probe and probe_ts:
        if not probe.get('ok') and probe_ts >= last_ok:
            return 'error', probe.get('error_summary') or '最近探活失败'
        if probe.get('ok') and probe.get('fallback_from') and probe_ts >= last_primary_ok:
            return 'warn', f'探活已切备：{probe.get("resolved_model") or "备用模型"}'

    req_1h = stats.get('requests_1h') or 0
    ch_fail_1h = stats.get('channel_failed_1h') or 0
    cancel_1h = stats.get('client_cancel_1h') or 0
    rej_1h = stats.get('request_rejected_1h') or 0
    req_30m = stats.get('requests_30m') or 0
    fb_30m = stats.get('fallback_hits_30m') or 0
    consec_ch_fails = stats.get('consecutive_channel_fails') or 0
    primary_ok_streak = stats.get('recent_primary_ok_streak') or 0
    ok_streak = stats.get('recent_ok_streak') or 0

    # Active probe on primary after last error/fallback clears stale traffic alerts.
    probed_clear_err = probe_ok_primary and probe_ts > last_ch_err
    probed_clear_fb = probe_ok_primary and probe_ts > last_fb_at

    # --- ERROR: ongoing channel/upstream failures only (never 499 or 400 refusals) ---
    if not probed_clear_err and last_ch_err >= since_1h:
        if consec_ch_fails >= 2:
            code = stats.get('last_channel_error_status')
            prefix = f'HTTP {code} · ' if code else ''
            summary = stats.get('last_channel_error_summary') or '近期连续失败'
            return 'error', f'连续 {consec_ch_fails} 次通道失败 · {prefix}{summary}'
        if req_1h >= 3 and ch_fail_1h / req_1h >= 0.30 and primary_ok_streak < 3:
            pct = round(ch_fail_1h / req_1h * 100, 1)
            return 'error', f'近 1h 通道失败 {ch_fail_1h}/{req_1h}（{pct}%）'

    # --- WARN: active/recent fallback, offline fallback, moderate channel fail, or persistent 499 ---
    if not probed_clear_fb and fb_30m > 0:
        if last_fb_at > last_primary_ok:
            fb_m = stats.get('last_fallback_model') or '备用模型'
            return 'warn', f'正由备用 {fb_m} 接管（近 30m 切备 {fb_30m} 次）'
        if fb_30m >= 3 and fb_30m / max(req_30m, 1) >= 0.20 and primary_ok_streak < 3:
            return 'warn', f'近 30m 频繁切备 {fb_30m}/{req_30m} 次'

    offline_fb = [fb for fb in (slot.get('fallbacks') or []) if live_set and fb not in live_set]
    if offline_fb:
        fb0 = offline_fb[0]
        if cooling_models and fb0 in cooling_models:
            return 'warn', f'备用模型冷却中：{fb0}（{_format_cooldown_hint(cooling_models[fb0])}后最早可重试）'
        return 'warn', f'备用模型未注册：{fb0}'

    if not probed_clear_err and last_ch_err >= since_1h:
        if req_1h >= 5 and ch_fail_1h >= 2 and ch_fail_1h / req_1h >= 0.15 and primary_ok_streak < 5:
            return 'warn', f'近 1h 通道失败 {ch_fail_1h}/{req_1h}'
        if consec_ch_fails == 1 and req_1h <= 2:
            code = stats.get('last_channel_error_status')
            prefix = f'HTTP {code} · ' if code else ''
            return 'warn', f'最近调用失败 · {prefix}{stats.get("last_channel_error_summary") or "通道报错"}'

    if req_1h >= 5 and cancel_1h >= 3 and cancel_1h / req_1h >= 0.20 and ok_streak < 5:
        return 'warn', f'近 1h 调用方超时/取消 {cancel_1h}/{req_1h} 次（非模型故障）'

    # --- IDLE / OK ---
    req_24h = stats.get('requests_24h') or 0
    total_24h = stats.get('total_requests_24h') or 0
    if req_24h == 0 and not (probe and probe.get('ok')):
        if total_24h > 0:
            return 'idle', '已切换主模型 · 待新流量'
        return 'idle', '近 24h 暂无流量'

    if req_1h > 0:
        ok_1h = max(0, req_1h - ch_fail_1h - cancel_1h - rej_1h)
        if ch_fail_1h == 0 and cancel_1h == 0 and rej_1h == 0:
            return 'ok', f'运行正常 · 近 1h {req_1h} 次全通'
        if ch_fail_1h == 0:
            return 'ok', f'运行正常 · 近 1h {ok_1h}/{req_1h} 成功（通道零故障）'
        return 'ok', f'运行正常 · 近 1h {ok_1h}/{req_1h} 成功'

    if probe and probe.get('ok'):
        return 'ok', '运行正常 · 探活通过'
    return 'ok', f'运行正常 · 24h {req_24h} 次'


def _revision(slot: dict) -> str:
    raw = json.dumps(slot, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _check_revision(slot: dict | None, data: dict) -> None:
    # An absent revision is create-only, never an unconditional upsert.
    if data.get('revision') != (_revision(slot) if slot else None):
        raise backend.Rejected('槽位已变更，请刷新后重新核对', 409)


def list_slots_status(db_path: Path | None = None) -> dict:
    catalog = load_catalog(seed_if_missing=True)
    slot_map = catalog['slots']
    live_models, live_err = fetch_live_models()
    live_set = {m['id'] for m in live_models}
    cooling_models = fetch_cooling_models()
    telemetry = _query_slot_telemetry(slot_map, db_path=db_path)

    items = []
    summary = {
        'total': 0, 'ok': 0, 'warn': 0, 'error': 0, 'idle': 0, 'disabled': 0,
        'requests_24h': 0, 'failed_24h': 0,
        'channel_failed_24h': 0, 'client_cancel_24h': 0, 'request_rejected_24h': 0,
    }

    def sort_key(s: dict):
        sys_name = s.get('system') or ''
        idx = SYSTEM_ORDER.index(sys_name) if sys_name in SYSTEM_ORDER else 999
        return (idx, sys_name, s.get('id') or '')

    with PROBE_LOCK:
        probes = dict(PROBE_CACHE)

    now_ms = _now_ms()
    for slot in sorted(slot_map.values(), key=sort_key):
        sid = slot['id']
        stats = telemetry.get(sid) or _empty_stats()
        revision = _revision(slot)
        probe = probes.get(sid)
        if probe and (probe.get('mode') != 'live_chat' or probe.get('revision') != revision):
            probe = None
        health, reason = _compute_health(slot, None if live_err else live_set, stats, probe, cooling_models, now_ms=now_ms)
        primary = slot.get('model') or ''
        fb_24h = int(stats.get('fallback_hits_24h') or 0)
        fb_30m = int(stats.get('fallback_hits_30m') or 0)

        summary['total'] += 1
        summary[health] = summary.get(health, 0) + 1
        summary['requests_24h'] += stats.get('total_requests_24h') or stats['requests_24h']
        summary['failed_24h'] += stats['failed_24h']
        summary['channel_failed_24h'] += stats.get('channel_failed_24h') or 0
        summary['client_cancel_24h'] += stats.get('client_cancel_24h') or 0
        summary['request_rejected_24h'] += stats.get('request_rejected_24h') or 0

        items.append({
            **slot,
            'revision': revision,
            'model_available': None if live_err else primary in live_set,
            'fallbacks_available': {} if live_err else {fb: (fb in live_set) for fb in slot.get('fallbacks', [])},
            'health': health,
            'health_reason': reason,
            'fallback_hits_24h': fb_24h,
            'fallback_hits_30m': fb_30m,
            'stats': stats,
            'probe': probe,
        })

    return {
        'generated_at': now_ms,
        'gateway_models_error': live_err,
        'available_models': live_models,
        'cooling_models': cooling_models,
        'summary': summary,
        'slots': items,
    }


def _edit_catalog(sid):
    path = _slots_path()
    raw = path.read_bytes() if path.is_file() else None
    if raw is None:
        catalog = _defaults()
        return catalog, None, catalog['slots'].get(sid)
    prev = _read_catalog(False, raw=raw)['slots'].get(sid)
    # Preserve unrelated rows and extension fields exactly as supplied by other writers.
    catalog = json.loads(raw)
    entry = catalog['slots'].get(sid)
    if (sid in catalog['slots']) != bool(prev) or (prev and (
            not isinstance(entry, dict) or entry.get('id', sid) != sid)):
        raise backend.Rejected('槽位 ID 与配置不匹配', 409)
    return catalog, raw, prev


def save_slot(data: dict, *, before_write=None) -> dict:
    with CATALOG_LOCK:
        return _save_slot(data, before_write)


def _save_slot(data: dict, before_write=None) -> dict:
    if not isinstance(data, dict):
        raise backend.Rejected('槽位参数无效')
    sid = str(data.get('id') or '').strip().lower()
    if not sid.startswith('slot/'):
        sid = 'slot/' + sid
    if not SLOT_ID_RE.match(sid):
        raise backend.Rejected('槽位 ID 需为 slot/<字母数字短横线>，长度 2–49')
    catalog, raw, prev = _edit_catalog(sid)
    prev = prev or {}
    _check_revision(prev, data)
    data = {**prev, **data}
    system = str(data.get('system') or '').strip() or '未分组'
    if len(system) > 32:
        raise backend.Rejected('系统名称过长')
    label = str(data.get('label') or '').strip() or sid
    if len(label) > 64:
        raise backend.Rejected('用途名称过长')
    kind = str(data.get('kind') or 'chat').strip().lower()
    if kind not in ALLOWED_KINDS:
        kind = 'chat'
    model = str(data.get('model') or '').strip()
    if not model or model.lower().startswith('slot/'):
        raise backend.Rejected('请选择有效的真实主模型（不能嵌套指向槽位）')
    prev_model = prev.get('model', '')
    raw_fb = data.get('fallbacks')
    if raw_fb is None:
        raw_fb = prev.get('fallbacks', [])
    if isinstance(raw_fb, str):
        raw_fb = [x.strip() for x in re.split(r'[\n,]+', raw_fb) if x.strip()]
    elif not isinstance(raw_fb, list):
        raise backend.Rejected('备用模型格式无效')
    # Preserve the promoted fallback's position even for clients sending the original list.
    if prev and raw_fb == prev['fallbacks'] and prev_model.lower() != model.lower():
        raw_fb = [prev_model if x.lower() == model.lower() else x for x in raw_fb]
    fallbacks = []
    seen = {model.lower()}
    for fb in raw_fb:
        if not isinstance(fb, str):
            continue
        t = fb.strip()
        if not t or t.lower().startswith('slot/') or t.lower() in seen:
            continue
        seen.add(t.lower())
        fallbacks.append(t)
        if len(fallbacks) >= 4:
            break
    enabled = bool(data.get('enabled', True))

    if prev and prev['fallbacks'] and not fallbacks and data.get('confirm_remove_fallbacks') is not True:
        raise backend.Rejected('需明确确认移除最后一个备用模型')
    now = max(_now_ms(), prev.get('updated_at', 0) + 1)
    if prev and prev_model == model:
        model_updated_at = prev['model_updated_at']
    else:
        model_updated_at = now
    saved = {
        'id': sid,
        'system': system,
        'label': label,
        'kind': kind,
        'model': model,
        'fallbacks': fallbacks,
        'enabled': enabled,
        'updated_at': now,
        'model_updated_at': model_updated_at,
    }
    if before_write:
        before_write(prev, saved)
    catalog['slots'][sid] = {**catalog['slots'].get(sid, {}), **saved}
    _atomic_write(_slots_path(), catalog, expected=raw)
    with PROBE_LOCK:
        PROBE_CACHE.pop(sid, None)
    return {'status': 'ok', 'slot': {**saved, 'revision': _revision(saved)}}


def delete_slot(data: dict, *, before_write=None) -> dict:
    with CATALOG_LOCK:
        return _delete_slot(data, before_write)


def _delete_slot(data: dict, before_write=None) -> dict:
    sid = str((data or {}).get('id') or '').strip().lower()
    if not sid:
        raise backend.Rejected('请提供要删除的槽位 ID')
    catalog, raw, prev = _edit_catalog(sid)
    if not prev:
        raise backend.Rejected('槽位不存在', 404)
    _check_revision(prev, data)
    if before_write:
        before_write(prev, None)
    del catalog['slots'][sid]
    _atomic_write(_slots_path(), catalog, expected=raw)
    with PROBE_LOCK:
        PROBE_CACHE.pop(sid, None)
    return {'status': 'ok', 'id': sid}


def _sanitize_error(text: str) -> str:
    s = ' '.join((text or '').split())
    s = re.sub(r'\b(?:sk|hg|xai|AIza)-[A-Za-z0-9._-]{6,}', '[redacted]', s)
    return s[:260]


def probe_slot(data: dict) -> dict:
    sid = str((data or {}).get('id') or '').strip().lower()
    catalog = load_catalog(seed_if_missing=True)
    slot = catalog['slots'].get(sid)
    if not slot:
        raise backend.Rejected('槽位不存在', 404)
    if not slot.get('enabled', True):
        raise backend.Rejected('该槽位已停用，请先启用')

    started = time.monotonic()
    checked_at = _now_ms()
    mode = data.get('mode', 'catalog_check')
    if mode == 'catalog_check':
        live_models, err = fetch_live_models()
        live_set = {m['id'] for m in live_models}
        ok = (not err) and (slot['model'] in live_set)
        res = {
            'id': sid,
            'ok': ok,
            'mode': 'catalog_check',
            'status_code': 503 if err else 200 if ok else 404,
            'latency_ms': int((time.monotonic() - started) * 1000),
            'resolved_model': slot['model'] if ok else '',
            'fallback_from': '',
            'error_summary': '' if ok else (err or f"模型 {slot['model']} 未在网关 /v1/models 注册"),
            'checked_at': checked_at,
        }
        return res

    if mode != 'live_chat' or data.get('confirm') is not True:
        raise backend.Rejected('发起真实请求前请确认额度消耗')
    _check_revision(slot, data)
    if slot.get('kind') == 'image':
        raise backend.Rejected('生图槽位仅支持目录检查')

    api_key = _first_client_key()
    if not api_key:
        raise backend.Rejected('网关未配置客户端 API Key，无法发起探活', 503)

    payload = json.dumps({
        'model': sid,
        'messages': [{'role': 'user', 'content': 'Reply with OK.'}],
        'max_tokens': 16,
        'stream': False,
    }).encode('utf-8')
    req = urllib.request.Request(
        backend.BASE_URL.rstrip('/') + '/v1/chat/completions',
        data=payload,
        method='POST',
        headers={
            'Authorization': 'Bearer ' + api_key,
            'Content-Type': 'application/json',
            'X-HG-App': 'hg-probe',
            'X-HG-Purpose': 'slot-probe',
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=25) as resp:
            status = resp.status
            resolved = resp.headers.get('X-HG-Resolved-Model') or ''
            fb_from = resp.headers.get('X-HG-Fallback-From') or ''
            raw = resp.read().decode('utf-8', errors='replace')
        parsed = json.loads(raw) if raw.strip().startswith('{') else {}
        if not resolved:
            resolved = str(parsed.get('model') or slot['model'])
        res = {
            'id': sid,
            'ok': 200 <= status < 300,
            'mode': 'live_chat',
            'status_code': status,
            'latency_ms': int((time.monotonic() - started) * 1000),
            'resolved_model': resolved,
            'fallback_from': fb_from,
            'error_summary': '',
            'checked_at': checked_at,
        }
    except urllib.error.HTTPError as exc:
        body = ''
        try:
            body = exc.read().decode('utf-8', errors='replace')
        except Exception:
            pass
        msg = _sanitize_error(body) or f'HTTP {exc.code}'
        res = {
            'id': sid,
            'ok': False,
            'mode': 'live_chat',
            'status_code': exc.code,
            'latency_ms': int((time.monotonic() - started) * 1000),
            'resolved_model': '',
            'fallback_from': '',
            'error_summary': f'HTTP {exc.code}: {msg}',
            'checked_at': checked_at,
        }
    except Exception as exc:
        res = {
            'id': sid,
            'ok': False,
            'mode': 'live_chat',
            'status_code': 0,
            'latency_ms': int((time.monotonic() - started) * 1000),
            'resolved_model': '',
            'fallback_from': '',
            'error_summary': _sanitize_error(str(exc)),
            'checked_at': checked_at,
        }

    res['revision'] = _revision(slot)
    with PROBE_LOCK:
        PROBE_CACHE[sid] = res
    return res
