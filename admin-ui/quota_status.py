"""Machine-readable read-only quota & recovery status view (schema hg.quota.v1).

Builds a unified, scheduler-friendly snapshot from HG's existing observations,
live CPA credential metadata/cooldowns, and channel definitions without performing
scheduling, calendar writes, auth changes, or secret reads.
"""
from datetime import datetime, timedelta, timezone
import math
import os
import re
import time
import urllib.parse

import backend
from domain import decorate
from read_remote import masked

_EMAIL_RE = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')


def _mask_free_text(val):
    if not isinstance(val, str) or not val:
        return val
    out = _EMAIL_RE.sub(lambda m: masked(m.group(0)), val)
    if '@' in out and out == val:
        return masked(val)
    return out


def _is_account_primary_window(w):
    if not isinstance(w, dict):
        return False
    st = w.get('scope_type')
    sc = str(w.get('scope') or '')
    if st in ('feature', 'model'):
        return False
    if sc == 'free_models' or sc.startswith('rate_limit'):
        return False
    if str((w.get('source') or {}).get('provider_field') or '').startswith('groups[') and sc not in ('shared_pool', 'google_gemini'):
        return False
    return True

SCHEMA_VERSION = 'hg.quota.v1'
STALE_AGE_MS = 3600000

_TRANSIENT_REASONS = {'transient_error'}


def local_timezone():
    """IANA name of this machine's timezone, or its UTC offset when the name is unknown."""
    name = os.environ.get('TZ', '').lstrip(':') or os.path.realpath('/etc/localtime').partition('zoneinfo/')[2]
    if '/' in name or name == 'UTC':
        return name
    return datetime.now().astimezone().strftime('%z')


def _iso(ms):
    if not backend.number(ms) or ms <= 0:
        return None
    dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    ts = 'milliseconds' if int(ms) % 1000 else 'seconds'
    return dt.isoformat(timespec=ts).replace('+00:00', 'Z')


def _seconds_until(target_ms, now_ms):
    if not backend.number(target_ms):
        return None
    diff = int(math.ceil((target_ms - now_ms) / 1000.0))
    return diff if diff > 0 else 0


def _next_utc_midnight_ms(now_ms):
    dt = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc)
    nxt = (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(nxt.timestamp() * 1000)


def _classify_source(acct):
    raw_provider = str(acct.get('provider') or 'unknown').strip().lower()
    kind = str(acct.get('kind') or 'oauth').strip().lower()
    name = str(acct.get('name') or '').strip()
    name_low = name.lower()
    base_url = str(acct.get('base_url') or '').strip()
    host = ''
    if base_url:
        try:
            host = (urllib.parse.urlsplit(base_url).hostname or '').lower()
        except ValueError:
            host = ''

    if raw_provider == 'xai':
        if kind == 'api_key':
            return {
                'provider': 'xai',
                'canonical_provider': 'xai_api',
                'product_type': 'developer_api',
                'auth_kind': 'api_key',
                'edition': None,
                'channel_name': name or 'xai-api',
                'endpoint_kind': 'official_api',
            }
        return {
            'provider': 'xai',
            'canonical_provider': 'grok_subscription',
            'product_type': 'consumer_subscription',
            'auth_kind': 'oauth',
            'edition': 'grok_cli_oauth',
            'channel_name': None,
            'endpoint_kind': 'official_oauth_proxy',
        }

    if raw_provider == 'openai-compatibility':
        if 'trae' in name_low or 'trae' in host:
            if 'ent' in name_low or 'enterprise' in name_low or 'enterprise.trae' in host:
                edition = 'enterprise_cn'
                canon = 'trae_enterprise'
            else:
                edition = 'personal_cn' if 'cn' in name_low else 'unknown'
                canon = 'trae'
            return {
                'provider': 'trae',
                'canonical_provider': canon,
                'product_type': 'enterprise_proxy' if edition == 'enterprise_cn' else 'openai_compatible_proxy',
                'auth_kind': 'api_key_proxy',
                'edition': edition,
                'channel_name': name,
                'endpoint_kind': 'local_bridge' if host in ('127.0.0.1', 'localhost', '::1') else 'remote_proxy',
            }
        if backend._is_openrouter_base_url(base_url) or 'openrouter' in name_low:
            return {
                'provider': 'openrouter',
                'canonical_provider': 'openrouter',
                'product_type': 'aggregator_api',
                'auth_kind': 'api_key',
                'edition': None,
                'channel_name': name,
                'endpoint_kind': 'official_api',
            }
        return {
            'provider': raw_provider,
            'canonical_provider': name_low or raw_provider,
            'product_type': 'openai_compatible_api',
            'auth_kind': 'api_key',
            'edition': None,
            'channel_name': name,
            'endpoint_kind': 'local_bridge' if host in ('127.0.0.1', 'localhost', '::1') else 'remote_api',
        }

    if raw_provider == 'aistudio2api':
        return {
            'provider': 'aistudio2api',
            'canonical_provider': 'aistudio',
            'product_type': 'consumer_subscription_plugin',
            'auth_kind': 'oauth_plugin',
            'edition': 'google_ai_studio',
            'channel_name': None,
            'endpoint_kind': 'cpa_plugin',
        }

    if raw_provider == 'vertex':
        return {
            'provider': 'vertex',
            'canonical_provider': 'vertex',
            'product_type': 'cloud_api',
            'auth_kind': 'api_key',
            'edition': 'google_cloud_vertex',
            'channel_name': name,
            'endpoint_kind': 'local_bridge' if host in ('127.0.0.1', 'localhost', '::1') else 'official_api',
        }

    if raw_provider in ('codex', 'claude', 'antigravity', 'kimi', 'kimi-ai'):
        canon = 'kimi' if raw_provider == 'kimi-ai' else raw_provider
        return {
            'provider': canon,
            'canonical_provider': canon,
            'product_type': 'consumer_subscription' if kind == 'oauth' else 'developer_api',
            'auth_kind': kind,
            'edition': None,
            'channel_name': name if kind == 'api_key' else None,
            'endpoint_kind': 'official_oauth' if kind == 'oauth' else 'official_api',
        }

    return {
        'provider': raw_provider,
        'canonical_provider': raw_provider,
        'product_type': 'api' if kind == 'api_key' else 'oauth',
        'auth_kind': kind,
        'edition': None,
        'channel_name': name if kind == 'api_key' else None,
        'endpoint_kind': 'unknown',
    }


def _cooldown_kind(cd):
    reason = str(cd.get('reason') or '').lower()
    st = cd.get('http_status')
    if reason in _TRANSIENT_REASONS or st == 408 or (isinstance(st, int) and st >= 500):
        return 'overload'
    if st == 429 or any(tok in reason for tok in ('quota', 'rate_limit', 'limit')):
        return 'rate_limit'
    return 'cooldown'


def _normalize_backoffs(acct, now_ms):
    out = []
    for cd in acct.get('cooldowns') or []:
        if not isinstance(cd, dict):
            continue
        retry_ms = backend.timestamp(cd.get('retry_at'))
        rem_sec = _seconds_until(retry_ms, now_ms) if retry_ms else (
            int(cd['remaining_seconds']) if backend.number(cd.get('remaining_seconds')) and cd['remaining_seconds'] > 0 else None
        )
        # Drop already-expired cooldown entries cleanly.
        if retry_ms and retry_ms <= now_ms:
            continue
        if retry_ms is None and rem_sec is not None and rem_sec <= 0:
            continue
        out.append({
            'scope': str(cd.get('scope') or 'account'),
            'model_key': str(cd.get('model_key') or '') or None,
            'kind': _cooldown_kind(cd),
            'http_status': cd.get('http_status') if isinstance(cd.get('http_status'), int) else None,
            'reason': str(cd.get('reason') or '') or None,
            'retry_at': _iso(retry_ms),
            'retry_at_ms': retry_ms,
            'seconds_remaining': rem_sec,
            'confidence': 'measured',
            'source': 'gateway_cooldown',
        })
    return out


def _synth_claude_signal_quotas(acct, existing_quotas):
    """Build fallback window observations from CPA Anthropic-Ratelimit-Unified-* headers."""
    sig_wrap = acct.get('quota_signals')
    if not isinstance(sig_wrap, dict):
        return []
    sigs = sig_wrap.get('signals') or {}
    obs_ms = sig_wrap.get('observed_at')
    if not isinstance(sigs, dict) or not backend.number(obs_ms):
        return []
    existing_by_win = {
        (q.get('window'), q.get('scope') or ''): q.get('observed_at') or 0
        for q in existing_quotas
    }
    out = []
    for win_name, pfx, win_sec in (
        ('five_hour', 'anthropic-ratelimit-unified-5h-', 18000),
        ('weekly', 'anthropic-ratelimit-unified-7d-', 604800),
    ):
        util = backend._to_float(sigs.get(pfx + 'utilization'))
        rst = backend.timestamp(sigs.get(pfx + 'reset'))
        if util is None:
            continue
        used_pct = util * 100.0 if util <= 1.0 else util
        if not 0.0 <= used_pct <= 100.0:
            continue
        if existing_by_win.get((win_name, ''), 0) >= obs_ms:
            continue
        rem_pct = round(max(0.0, min(100.0, 100.0 - used_pct)), 2)
        out.append({
            'id': backend.opaque('sig:' + str(acct.get('id')) + ':' + win_name),
            'account_id': acct.get('id'),
            'provider': 'claude',
            'window': win_name,
            'scope': '',
            'remaining': rem_pct,
            'reset_at': rst,
            'observed_at': obs_ms,
            'source': 'response_header',
            'plan': None,
            'history': [],
            'details': {
                'endpoint': 'response_header',
                'provider_field': pfx + 'utilization',
                'window_seconds': win_sec,
                'used': round(used_pct, 2),
                'remaining_amount': rem_pct,
                'limit': 100.0,
                'unit': 'percent',
                'header_status': sigs.get(pfx + 'status'),
                'overage_status': sigs.get('anthropic-ratelimit-unified-overage-status'),
                'overage_disabled_reason': sigs.get('anthropic-ratelimit-unified-overage-disabled-reason'),
            },
        })
    return out


def _window_entry(raw_q, acct, src_info, now_ms, backoffs):
    d = decorate(raw_q, now_ms)
    det = raw_q.get('details') if isinstance(raw_q.get('details'), dict) else {}
    obs_ms = d.get('observed_at') if backend.number(d.get('observed_at')) else None
    reset_ms = d.get('reset_at') if backend.number(d.get('reset_at')) else None
    rem_pct = round(float(d['remaining']), 2) if d.get('valid') else None
    used_pct = round(max(0.0, 100.0 - rem_pct), 2) if rem_pct is not None else None

    stale = bool(d.get('stale'))
    stale_reason = None
    inferred_utc_reset_ms = (
        _next_utc_midnight_ms(obs_ms)
        if (not backend.number(reset_ms) and det.get('reset_policy') == 'utc_midnight_documented' and backend.number(obs_ms))
        else None
    )
    if not backend.number(obs_ms):
        stale = True
        stale_reason = 'missing_observed_at'
    elif now_ms - obs_ms > STALE_AGE_MS:
        stale = True
        stale_reason = 'observation_expired'
    elif backend.number(reset_ms) and reset_ms <= now_ms:
        stale = True
        stale_reason = 'reset_time_passed'
    elif inferred_utc_reset_ms is not None and inferred_utc_reset_ms <= now_ms:
        stale = True
        stale_reason = 'reset_time_passed'
    elif acct.get('requires_sign_in'):
        stale = True
        stale_reason = 'account_requires_sign_in'

    unit = str(det.get('unit') or 'percent')
    used_val = det.get('used') if backend.number(det.get('used')) else used_pct
    rem_val = det.get('remaining_amount') if backend.number(det.get('remaining_amount')) else rem_pct
    lim_val = det.get('limit') if backend.number(det.get('limit')) else (100.0 if rem_pct is not None and unit == 'percent' else None)

    # Data quality strictly separates measured / inferred / stale / unknown.
    if not d.get('valid'):
        data_quality = 'unknown'
    elif stale:
        data_quality = 'stale'
    elif det.get('window_inferred'):
        data_quality = 'inferred'
    else:
        data_quality = 'measured'

    # Reset vs estimated recovery: never fabricate a measured timestamp or conflate billing renewal.
    reset_basis = 'unknown'
    reset_conf = 'unknown'
    reset_note = None
    next_reset_ms = reset_ms
    if backend.number(reset_ms):
        if reset_ms <= now_ms:
            reset_basis = 'upstream_window_reset'
            reset_conf = 'stale'
            reset_note = '重置时间已过，等待下一次上游采样确认新周期'
        else:
            reset_basis = 'upstream_window_reset'
            reset_conf = 'stale' if stale else 'measured'
    elif det.get('reset_policy') == 'utc_midnight_documented':
        next_reset_ms = inferred_utc_reset_ms
        reset_basis = 'documented_utc_midnight_inferred'
        if inferred_utc_reset_ms is not None and inferred_utc_reset_ms <= now_ms:
            reset_conf = 'stale'
            reset_note = '按 OpenRouter 官方文档 UTC 00:00 推算的重置时间已过，等待下一次上游采样确认新周期'
        elif inferred_utc_reset_ms is not None:
            reset_conf = 'stale' if stale else 'inferred'
            reset_note = '上游未返回重置时间戳；按 OpenRouter 官方文档 UTC 00:00 每日重置推算'
        else:
            reset_conf = 'unknown'
            reset_note = '缺少采样时间，无法推算 UTC 00:00 重置周期'
    elif det.get('scope_type') == 'account_budget' and not det.get('reset_interval'):
        reset_basis = 'none'
        reset_conf = 'stale' if stale else 'measured'
        reset_note = '该预算为累计总额度上限，无周期性自动重置'
    elif det.get('legacy_reset_cleared'):
        reset_note = '旧版采样重置时间来源未区分续费日与额度周期，已置空等待新采样'

    # Estimate when this window/pool recovers if currently exhausted or blocked.
    est_rec_ms = None
    rec_basis = None
    rec_conf = None
    acct_rl_backoffs = [
        b for b in backoffs
        if b['kind'] == 'rate_limit' and b['retry_at_ms'] and b.get('scope') != 'model'
    ]
    if not stale and rem_pct is not None and rem_pct <= 0:
        if next_reset_ms and next_reset_ms > now_ms:
            est_rec_ms = next_reset_ms
            rec_basis = reset_basis
            rec_conf = reset_conf
        elif acct_rl_backoffs:
            est_rec_ms = min(b['retry_at_ms'] for b in acct_rl_backoffs)
            rec_basis = 'upstream_cooldown_retry_after'
            rec_conf = 'measured'
    elif acct_rl_backoffs and (raw_q.get('scope') or '') in ('', 'codex_main'):
        est_rec_ms = min(b['retry_at_ms'] for b in acct_rl_backoffs)
        rec_basis = 'upstream_cooldown_retry_after'
        rec_conf = 'measured'

    if data_quality == 'unknown':
        avail = 'unknown'
    elif stale:
        avail = 'stale'
    elif rem_pct is not None and rem_pct <= 0:
        avail = 'exhausted'
    elif det.get('limit_reached') is True and det.get('allowed') is False:
        avail = 'limited'
    elif rem_pct is not None and rem_pct <= 15:
        avail = 'warning'
    else:
        avail = 'available'

    raw_scope = str(raw_q.get('scope') or '').strip()
    if det.get('scope_type'):
        scope_type = det['scope_type']
    elif raw_scope in ('code_review',):
        scope_type = 'feature'
    elif raw_scope and src_info['canonical_provider'] == 'claude' and raw_scope.startswith('seven_day_'):
        scope_type = 'model'
    else:
        scope_type = 'shared_pool'

    scope_val = raw_scope or (det.get('pool_name') or 'shared_pool')
    models = acct.get('models') if isinstance(acct.get('models'), list) and acct.get('models') else None
    if scope_val == 'free_models':
        models = [m for m in (models or []) if ':free' in m] or None

    fc = d.get('forecast') if isinstance(d.get('forecast'), dict) else None
    forecast_out = None
    if fc and fc.get('status') == 'estimate':
        forecast_out = {
            'status': 'estimate',
            'confidence': 'inferred',
            'rate_per_hour_pct': fc.get('rate_per_hour'),
            'hours_until_exhausted': fc.get('hours_left'),
            'remaining_at_reset_pct': fc.get('remaining_at_reset'),
            'exhausts_before_reset': fc.get('exhausts_before_reset'),
            'sample_count': fc.get('sample_count'),
            'span_hours': fc.get('span_hours'),
            'note': fc.get('reason'),
        }

    out = {
        'window_id': str(raw_q.get('id') or ''),
        'scope_type': scope_type,
        'scope': scope_val,
        'models': models,
        'window': str(raw_q.get('window') or 'unknown'),
        'window_seconds': det.get('window_seconds') if isinstance(det.get('window_seconds'), int) else (
            {'five_hour': 18000, 'daily': 86400, 'weekly': 604800, 'seven_day': 604800}.get(raw_q.get('window'))
        ),
        'window_start_at': _iso(det.get('window_start_at')),
        'window_start_at_ms': det.get('window_start_at') if backend.number(det.get('window_start_at')) else None,
        'data_quality': data_quality,
        'availability': avail,
        'usage': {
            'used': used_val,
            'remaining': rem_val,
            'limit': lim_val,
            'unit': unit,
            'used_percent': used_pct,
            'remaining_percent': rem_pct,
            'unlimited': False,
            'unlimited_confirmed': False,
            **({'used_omitted_zero': True} if det.get('used_omitted_zero') else {}),
        },
        'reset': {
            'next_reset_at': _iso(next_reset_ms),
            'next_reset_at_ms': next_reset_ms,
            'seconds_until_reset': _seconds_until(next_reset_ms, now_ms) if (next_reset_ms and next_reset_ms > now_ms) else None,
            'estimated_recovery_at': _iso(est_rec_ms),
            'estimated_recovery_at_ms': est_rec_ms,
            'seconds_until_recovery': _seconds_until(est_rec_ms, now_ms) if (est_rec_ms and est_rec_ms > now_ms) else None,
            'basis': reset_basis if next_reset_ms else (rec_basis or reset_basis),
            'confidence': reset_conf if next_reset_ms else (rec_conf or reset_conf),
            'note': reset_note,
        },
        'sampled_at': _iso(obs_ms),
        'sampled_at_ms': obs_ms,
        'stale': stale,
        'stale_reason': stale_reason,
        'source': {
            'method': str(raw_q.get('source') or 'unknown'),
            'endpoint': det.get('endpoint'),
            'provider_field': det.get('provider_field'),
        },
    }
    if det.get('product_usage'):
        out['breakdown'] = det['product_usage']
    if det.get('description'):
        out['note'] = det['description']
    if forecast_out:
        out['forecast'] = forecast_out
    return out


def _extract_plan_and_org(acct, src_info, raw_quotas):
    canon = src_info['canonical_provider']
    latest_det = {}
    latest_plan = None
    for q in sorted(raw_quotas, key=lambda x: x.get('observed_at') or 0):
        if q.get('plan'):
            latest_plan = str(q['plan'])
        if isinstance(q.get('details'), dict):
            for k, v in q['details'].items():
                if v is not None:
                    latest_det[k] = v

    org = None
    team = None
    tier = latest_plan or acct.get('plan_type') or None
    plan_name = tier
    billing_mode = None
    plan_verified = bool(tier)
    plan_source = 'upstream_quota_response' if latest_plan else ('credential_metadata' if acct.get('plan_type') else None)
    plan_note = None

    if canon == 'grok_subscription':
        up = latest_det.get('user_profile') if isinstance(latest_det.get('user_profile'), dict) else {}
        if up.get('subscription_tier'):
            tier = up['subscription_tier']
            plan_name = tier
            plan_verified = True
            plan_source = 'grok_user_subscription'
        if latest_det.get('is_unified_billing') is True:
            billing_mode = 'unified_subscription_credits'
        elif latest_det.get('is_unified_billing') is False:
            billing_mode = 'legacy_subscription'
        if up.get('has_organization') or up.get('organization_type'):
            org = {'present': True, 'type': up.get('organization_type')}
        if up.get('has_team') or up.get('team_role'):
            team = {'present': True, 'role': up.get('team_role')}
        if not plan_verified:
            plan_note = '尚未采集到 /v1/user?include=subscription 套餐档位'
    elif canon == 'xai_api':
        billing_mode = 'pay_as_you_go_api'
        plan_verified = False
        plan_note = 'xAI 开发者 API Key 与 Grok 消费订阅分开计费，HG 未配置单独的管理台账单密钥'
    elif canon == 'trae_enterprise':
        plan_name = 'TRAE 企业版（国内）'
        billing_mode = 'enterprise_seat_or_pool'
        plan_verified = False
        plan_source = 'channel_configuration'
        plan_note = '当前经个人 CLI PAT 反代接入（api.enterprise.trae.cn），上游不返回具体企业版档位（团队版/旗舰版）、账期与剩余额度；需旗舰版管理员 OpenAPI 授权方可实测'
    elif canon == 'codex':
        billing_mode = 'subscription_with_optional_credits'
    elif canon == 'claude':
        billing_mode = 'subscription_oauth'
        if acct.get('organization_type') or acct.get('rate_limit_tier'):
            org = {'present': True, 'type': acct.get('organization_type')}
            if not tier and acct.get('rate_limit_tier'):
                tier = acct['rate_limit_tier']
                plan_name = tier
                plan_verified = True
                plan_source = 'credential_metadata'
    elif canon == 'aistudio':
        sub = latest_det.get('subscription') if isinstance(latest_det.get('subscription'), dict) else {}
        if sub.get('tier_name') or sub.get('plan'):
            tier = sub.get('tier_id') or sub.get('tier_name')
            plan_name = ' · '.join(x for x in (sub.get('plan'), sub.get('tier_name')) if x)
            plan_verified = True
            plan_source = 'aistudio2api_plugin_quota'
        billing_mode = 'consumer_subscription_daily_limits'
    elif canon == 'openrouter':
        is_free = latest_det.get('is_free_tier')
        billing_mode = 'free_tier_plus_key_budget' if is_free else ('prepaid_key_budget' if is_free is False else 'api_key')
        if is_free is not None:
            plan_verified = True
            plan_source = 'openrouter_key_api'
    elif canon == 'vertex':
        billing_mode = 'cloud_pay_as_you_go'
        plan_verified = False
        plan_note = 'Google Cloud Vertex AI 按量 API，不提供只读剩余额度/重置时间接口（非无限额度）'

    plan = {
        'tier': tier,
        'name': plan_name,
        'billing_mode': billing_mode,
        'verified': plan_verified,
        'source': plan_source,
        'note': plan_note,
    }
    return plan, org, team, latest_det


def _extract_billing_period(src_info, latest_det, raw_quotas):
    """Extract billing/renewal period separately from quota window resets."""
    bp = latest_det.get('billing_period') if isinstance(latest_det.get('billing_period'), dict) else None
    if bp and (bp.get('start_at') or bp.get('end_at')):
        return {
            'start_at': _iso(bp.get('start_at')),
            'start_at_ms': bp.get('start_at'),
            'end_at': _iso(bp.get('end_at')),
            'end_at_ms': bp.get('end_at'),
            'confidence': 'measured',
            'source': latest_det.get('endpoint') or 'upstream_billing',
            'is_quota_reset': False,
            'note': '账单/续费周期起止时间；不可直接等同于各模型/窗口额度恢复时间',
        }
    return {
        'start_at': None,
        'start_at_ms': None,
        'end_at': None,
        'end_at_ms': None,
        'confidence': 'unknown',
        'source': None,
        'is_quota_reset': False,
        'note': '上游接口未返回订阅续费账期',
    }


def _extract_credits(acct, src_info, latest_det, now_ms=None):
    canon = src_info['canonical_provider']
    if canon == 'codex' and isinstance(acct.get('credits'), dict):
        c = acct['credits']
        unlim = bool(c.get('unlimited'))
        obs_c = c.get('observed_at') if backend.number(c.get('observed_at')) else None
        c_stale = (not backend.number(obs_c)) or (backend.number(now_ms) and (now_ms - obs_c > STALE_AGE_MS))
        return {
            'has_credits': bool(c.get('has_credits')),
            'balance': c.get('balance'),
            'unit': 'credits',
            'unlimited': unlim,
            'unlimited_confirmed': unlim,
            'overage_limit_reached': bool(c.get('overage_limit_reached')),
            'approx_local_messages': c.get('approx_local_messages'),
            'approx_cloud_messages': c.get('approx_cloud_messages'),
            'reset_credits': latest_det.get('reset_credits'),
            'sampled_at': _iso(obs_c),
            'sampled_at_ms': obs_c,
            'stale': bool(c_stale),
            'source': c.get('source'),
        }
    if canon == 'grok_subscription' and latest_det:
        od = latest_det.get('on_demand') if isinstance(latest_det.get('on_demand'), dict) else {}
        return {
            'has_credits': bool((latest_det.get('prepaid_balance') or 0) > 0 or (od.get('cap') or 0) > 0),
            'prepaid_balance': latest_det.get('prepaid_balance'),
            'on_demand_cap': od.get('cap'),
            'on_demand_used': od.get('used'),
            'top_up_method': latest_det.get('top_up_method'),
            'unlimited': False,
            'unlimited_confirmed': False,
            'source': latest_det.get('endpoint'),
        }
    if canon == 'claude' and isinstance(latest_det.get('extra_usage'), dict):
        eu = latest_det['extra_usage']
        return {
            'has_credits': bool(eu.get('is_enabled')),
            'is_enabled': eu.get('is_enabled'),
            'monthly_limit': eu.get('monthly_limit'),
            'used_credits': eu.get('used_credits'),
            'utilization': eu.get('utilization'),
            'unit': eu.get('currency') or 'credits',
            'unlimited': False,
            'unlimited_confirmed': False,
            'source': latest_det.get('endpoint'),
        }
    if canon == 'openrouter' and latest_det:
        return {
            'has_credits': bool(latest_det.get('has_key_limit')),
            'usage_total_usd': latest_det.get('usage_total_usd'),
            'usage_daily_usd': latest_det.get('usage_daily_usd'),
            'usage_weekly_usd': latest_det.get('usage_weekly_usd'),
            'usage_monthly_usd': latest_det.get('usage_monthly_usd'),
            'key_expires_at': _iso(latest_det.get('key_expires_at')),
            'key_expires_at_ms': latest_det.get('key_expires_at'),
            'unit': 'usd',
            'unlimited': False,
            'unlimited_confirmed': False,
            'source': latest_det.get('endpoint'),
        }
    return None


def _extract_model_availability(latest_det, backoffs, now_ms):
    items = {}
    raw_mu = latest_det.get('model_usage') if isinstance(latest_det.get('model_usage'), dict) else {}
    for m_name, info in raw_mu.items():
        if not isinstance(info, dict):
            continue
        av_ms = info.get('available_at') if backend.number(info.get('available_at')) else None
        items[m_name] = {
            'model': m_name,
            'available': info.get('available'),
            'available_at': _iso(av_ms),
            'available_at_ms': av_ms,
            'seconds_until_available': _seconds_until(av_ms, now_ms) if (av_ms and av_ms > now_ms) else None,
            'credits_would_enable': info.get('credits_would_enable'),
            'source': 'upstream_model_usage',
        }
    for b in backoffs:
        mk = b.get('model_key')
        if not mk:
            continue
        items[mk] = {
            'model': mk,
            'available': False,
            'available_at': b['retry_at'],
            'available_at_ms': b['retry_at_ms'],
            'seconds_until_available': b['seconds_remaining'],
            'reason': b['reason'],
            'http_status': b['http_status'],
            'backoff_kind': b['kind'],
            'source': 'gateway_cooldown',
        }
    return list(items.values())


def _build_account_entry(acct, all_quotas, now_ms, mask_pii=True, include_antigravity_other=True):
    aid = acct.get('id')
    src_info = _classify_source(acct)
    if mask_pii:
        src_info = {
            **src_info,
            'channel_name': _mask_free_text(src_info.get('channel_name')),
            'canonical_provider': _mask_free_text(src_info.get('canonical_provider')),
        }
    backoffs = _normalize_backoffs(acct, now_ms)
    mine = [q for q in all_quotas if q.get('account_id') == aid]
    if src_info['canonical_provider'] == 'claude':
        mine = mine + _synth_claude_signal_quotas(acct, mine)

    # Deduplicate same (window, scope) keeping newest observed_at.
    deduped = {}
    for q in mine:
        key = (str(q.get('window') or ''), str(q.get('scope') or ''))
        prev = deduped.get(key)
        if prev is None or (q.get('observed_at') or 0) >= (prev.get('observed_at') or 0):
            deduped[key] = q
    ordered_raw = sorted(
        deduped.values(),
        key=lambda q: (
            ['five_hour', 'daily', 'weekly', 'seven_day', 'monthly', 'billing', 'total_budget', 'model'].index(q.get('window'))
            if q.get('window') in ['five_hour', 'daily', 'weekly', 'seven_day', 'monthly', 'billing', 'total_budget', 'model']
            else 99,
            str(q.get('scope') or ''),
        ),
    )

    windows = [_window_entry(q, acct, src_info, now_ms, backoffs) for q in ordered_raw]
    # Surface Antigravity non-Google groups for machine consumers (UI stays Google-only per user decision).
    if include_antigravity_other and src_info['canonical_provider'] == 'antigravity':
        for q in ordered_raw:
            det = q.get('details') if isinstance(q.get('details'), dict) else {}
            for og in det.get('other_groups') or []:
                if not isinstance(og, dict):
                    continue
                synth_q = {
                    'id': backend.opaque(f'hge:{aid}:other:{og.get("bucket_id")}:{og.get("window")}'),
                    'account_id': aid,
                    'provider': 'antigravity',
                    'window': og.get('window'),
                    'scope': og.get('bucket_id') or og.get('group') or 'third_party',
                    'remaining': og.get('remaining'),
                    'reset_at': og.get('reset_at'),
                    'observed_at': q.get('observed_at'),
                    'source': q.get('source'),
                    'plan': q.get('plan'),
                    'history': [],
                    'details': {
                        'endpoint': det.get('endpoint'),
                        'provider_field': f'groups[{og.get("group")}].{og.get("window")}',
                        'scope_type': 'shared_pool',
                        'pool_name': str(og.get('group') or 'third_party'),
                        'window_seconds': 18000 if og.get('window') == 'five_hour' else 604800,
                        'unit': 'percent',
                    },
                }
                windows.append(_window_entry(synth_q, acct, src_info, now_ms, backoffs))

    plan, org, team, latest_det = _extract_plan_and_org(acct, src_info, ordered_raw)
    billing_period = _extract_billing_period(src_info, latest_det, ordered_raw)
    credits = _extract_credits(acct, src_info, latest_det, now_ms=now_ms)
    model_avail = _extract_model_availability(latest_det, backoffs, now_ms)

    # Account-level status & recovery summary.
    enabled = bool(acct.get('enabled'))
    req_signin = bool(acct.get('requires_sign_in')) or acct.get('health') == 'signin'
    rl_backoffs = [b for b in backoffs if b['kind'] == 'rate_limit']
    ov_backoffs = [b for b in backoffs if b['kind'] == 'overload']
    acct_rl_backoffs = [b for b in rl_backoffs if b.get('scope') != 'model']
    model_rl_backoffs = [b for b in rl_backoffs if b.get('scope') == 'model']
    acct_ov_backoffs = [b for b in ov_backoffs if b.get('scope') != 'model']
    model_ov_backoffs = [b for b in ov_backoffs if b.get('scope') == 'model']
    # CPA quota_blocked becomes True even for a single model cooldown; only treat it as whole-account
    # when no model-only cooldown explains it.
    acct_quota_blocked = bool(acct_rl_backoffs) or (bool(acct.get('quota_blocked')) and not model_rl_backoffs)

    fresh_wins = [w for w in windows if not w['stale'] and w['data_quality'] in ('measured', 'inferred')]
    primary_fresh_wins = [w for w in fresh_wins if _is_account_primary_window(w)]
    scoped_fresh_wins = [w for w in fresh_wins if not _is_account_primary_window(w)]
    primary_exhausted_wins = [w for w in primary_fresh_wins if w['availability'] == 'exhausted']
    scoped_exhausted_wins = [w for w in scoped_fresh_wins if w['availability'] == 'exhausted']

    has_credits_fallback = bool(
        credits and credits.get('has_credits') and not credits.get('overage_limit_reached')
        and not credits.get('stale')
        and (credits.get('unlimited') or (backend.number(credits.get('balance')) and credits['balance'] > 0))
    )

    if not enabled:
        state = 'disabled'
        reason = '账号已停用'
    elif req_signin:
        state = 'auth_required'
        reason = '凭证已过期或需要重新授权'
    elif acct_quota_blocked:
        state = 'rate_limited'
        reason = '网关处于 429 额度限流冷却'
    elif acct_ov_backoffs:
        state = 'overloaded'
        reason = '上游 5xx 临时过载冷却（非额度耗尽）'
    elif primary_exhausted_wins and not has_credits_fallback:
        state = 'exhausted'
        reason = '主额度窗口已耗尽，等待周期重置'
    elif any(w['availability'] == 'warning' for w in primary_fresh_wins) or (primary_exhausted_wins and has_credits_fallback):
        state = 'warning'
        reason = '主窗口已耗尽，当前由额外 Credits 兜底' if (primary_exhausted_wins and has_credits_fallback) else '额度余量偏低'
    elif scoped_exhausted_wins:
        state = 'warning'
        reason = '局部模型/功能池额度已耗尽（详见 windows）'
    elif model_rl_backoffs:
        state = 'warning'
        reason = '部分模型处于 429 限流冷却（详见 rate_limit_backoffs / model_availability）'
    elif model_ov_backoffs:
        state = 'warning'
        reason = '部分模型处于上游 5xx 过载冷却（详见 rate_limit_backoffs / model_availability）'
    elif fresh_wins:
        state = 'available'
        reason = None
    elif any(w['data_quality'] == 'stale' for w in windows):
        state = 'unknown'
        reason = '仅有过期历史采样，等待新观测'
    else:
        state = 'unknown'
        reason = plan.get('note') or '上游未提供只读额度查询接口'

    # Earliest upcoming window reset across fresh measured/inferred windows (prefer primary windows for recovery).
    future_resets = [
        (w['reset']['next_reset_at_ms'], w['reset']['confidence'], w['reset']['basis'])
        for w in fresh_wins
        if w['reset']['next_reset_at_ms'] and w['reset']['next_reset_at_ms'] > now_ms
    ]
    primary_future_resets = [
        (w['reset']['next_reset_at_ms'], w['reset']['confidence'], w['reset']['basis'])
        for w in primary_fresh_wins
        if w['reset']['next_reset_at_ms'] and w['reset']['next_reset_at_ms'] > now_ms
    ]
    earliest_reset_ms = min((x[0] for x in (primary_future_resets or future_resets)), default=None)
    primary_earliest_reset_ms = min((x[0] for x in primary_future_resets), default=None)

    est_rec_ms = None
    rec_conf = 'unknown'
    rec_basis = 'unknown'
    rec_note = None
    if state == 'available':
        rec_conf = 'measured' if any(w['data_quality'] == 'measured' for w in fresh_wins) else 'inferred'
        rec_basis = 'already_available'
    elif state == 'rate_limited':
        cand_ms = [b['retry_at_ms'] for b in acct_rl_backoffs if b['retry_at_ms'] and b['retry_at_ms'] > now_ms]
        if cand_ms:
            est_rec_ms = min(cand_ms)
            rec_conf = 'measured'
            rec_basis = 'upstream_cooldown_retry_after'
        elif primary_earliest_reset_ms:
            est_rec_ms = primary_earliest_reset_ms
            rec_conf = next(x[1] for x in primary_future_resets if x[0] == primary_earliest_reset_ms)
            rec_basis = next(x[2] for x in primary_future_resets if x[0] == primary_earliest_reset_ms)
    elif state == 'overloaded':
        cand_ms = [b['retry_at_ms'] for b in acct_ov_backoffs if b['retry_at_ms'] and b['retry_at_ms'] > now_ms]
        if cand_ms:
            est_rec_ms = min(cand_ms)
            rec_conf = 'measured'
            rec_basis = 'upstream_cooldown_retry_after'
    elif state == 'exhausted':
        ex_resets = [
            (w['reset']['next_reset_at_ms'], w['reset']['confidence'], w['reset']['basis'])
            for w in primary_exhausted_wins
            if w['reset']['next_reset_at_ms'] and w['reset']['next_reset_at_ms'] > now_ms
        ]
        if ex_resets:
            # All exhausted primary windows must reset before full recovery; take max of exhausted resets.
            target = max(ex_resets, key=lambda x: x[0])
            est_rec_ms, rec_conf, rec_basis = target
    elif state == 'warning' and primary_exhausted_wins and has_credits_fallback:
        rec_conf = 'measured'
        rec_basis = 'extra_credits_active'
        rec_note = '当前仍可通过额外 Credits 调用；订阅基础窗口将于 earliest_reset_at 恢复'
    elif state == 'warning' and scoped_exhausted_wins:
        rec_conf = 'measured' if any(w['data_quality'] == 'measured' for w in fresh_wins) else 'inferred'
        rec_basis = 'partial_scope_exhausted'
        rec_note = '账号未全局受限；局部池恢复时间见各 windows[].reset'
    elif state == 'warning' and (model_rl_backoffs or model_ov_backoffs):
        rec_conf = 'measured'
        rec_basis = 'partial_model_cooldown'
        rec_note = '账号整体可用，部分模型冷却时间见 rate_limit_backoffs / model_availability'
    elif state == 'auth_required':
        rec_note = '需人工重新 OAuth 授权后才可恢复'

    sampled_candidates = [w['sampled_at_ms'] for w in windows if w['sampled_at_ms']]
    if credits and credits.get('sampled_at_ms'):
        sampled_candidates.append(credits['sampled_at_ms'])
    sampled_ms = max(sampled_candidates) if sampled_candidates else None

    if fresh_wins:
        acct_quality = 'measured' if any(w['data_quality'] == 'measured' for w in fresh_wins) else 'inferred'
    elif any(w['data_quality'] == 'stale' for w in windows):
        acct_quality = 'stale'
    elif backoffs:
        acct_quality = 'measured'
    else:
        acct_quality = 'unknown'

    raw_email = str(acct.get('email') or '').strip()
    raw_label = str(acct.get('label') or '').strip()
    note_val = str(acct.get('note') or '').strip()
    if mask_pii:
        if raw_email:
            safe_label = masked(raw_email)
        elif src_info.get('channel_name'):
            safe_label = f"{src_info['channel_name']} · API Key"
        else:
            # Never echo free-text note or raw label for OAuth accounts lacking email metadata.
            safe_label = '账号 ' + str(aid)[:4]
        safe_note = None
        for w in windows:
            if isinstance(w.get('models'), list):
                w['models'] = [_mask_free_text(m) for m in w['models']]
            if isinstance(w.get('note'), str):
                w['note'] = _mask_free_text(w['note'])
    else:
        safe_label = raw_label or raw_email or src_info['channel_name'] or str(aid)
        safe_note = note_val or None

    raw_models = acct.get('models') if isinstance(acct.get('models'), list) and acct.get('models') else None
    safe_models = ([_mask_free_text(m) for m in raw_models] if (mask_pii and raw_models) else raw_models)

    collection_notes = []
    if state == 'unknown' and reason:
        collection_notes.append(reason)
    if req_signin:
        collection_notes.append('账号需要重新授权，历史额度读数已标为 stale')

    return {
        'entry_id': str(aid),
        'source': src_info,
        'account': {
            'id': str(aid),
            'label': safe_label,
            'note': safe_note,
            'enabled': enabled,
            'organization': org,
            'team': team,
        },
        'plan': plan,
        'status': {
            'state': state,
            'quota_blocked': bool(acct.get('quota_blocked')),
            'requires_sign_in': req_signin,
            'disabled': not enabled,
            'reason': reason,
        },
        'models': safe_models,
        'billing_period': billing_period,
        'windows': windows,
        'credits': credits,
        'model_availability': model_avail,
        'rate_limit_backoffs': backoffs,
        'next_recovery': {
            'status': state,
            'earliest_reset_at': _iso(earliest_reset_ms),
            'earliest_reset_at_ms': earliest_reset_ms,
            'seconds_until_earliest_reset': _seconds_until(earliest_reset_ms, now_ms) if earliest_reset_ms else None,
            'estimated_recovery_at': _iso(est_rec_ms),
            'estimated_recovery_at_ms': est_rec_ms,
            'seconds_until_recovery': _seconds_until(est_rec_ms, now_ms) if est_rec_ms else None,
            'confidence': rec_conf,
            'basis': rec_basis,
            'note': rec_note,
        },
        'sampled_at': _iso(sampled_ms),
        'sampled_at_ms': sampled_ms,
        'data_quality': acct_quality,
        'refresh_supported': bool(acct.get('refresh_supported')),
        'collection_source': sorted({w['source']['method'] for w in windows if w['source'].get('method')}),
        'collection_notes': collection_notes,
    }


def build_report(snap, now_ms=None, provider_filter='', include_disabled=False, mask_pii=True, include_antigravity_other=True):
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    accounts = snap.get('accounts') if isinstance(snap, dict) else []
    quotas = snap.get('quotas') if isinstance(snap, dict) else []
    pf = str(provider_filter or '').strip().lower()

    entries = []
    for acct in accounts or []:
        if not isinstance(acct, dict):
            continue
        if not include_disabled and not acct.get('enabled'):
            continue
        entry = _build_account_entry(
            acct,
            quotas or [],
            now,
            mask_pii=mask_pii,
            include_antigravity_other=include_antigravity_other,
        )
        if pf:
            s = entry['source']
            if pf not in (s['provider'].lower(), s['canonical_provider'].lower(), str(s.get('channel_name') or '').lower()):
                continue
        entries.append(entry)

    # Sort Grok & TRAE first, then enabled subscriptions, then API channels.
    priority_order = {
        'grok_subscription': 1,
        'xai_api': 2,
        'trae_enterprise': 3,
        'trae': 4,
        'codex': 5,
        'claude': 6,
        'aistudio': 7,
        'openrouter': 8,
        'antigravity': 9,
        'kimi': 10,
        'vertex': 11,
    }
    entries.sort(key=lambda e: (
        0 if e['account']['enabled'] else 1,
        priority_order.get(e['source']['canonical_provider'], 50),
        e['source']['canonical_provider'],
        e['account']['label'],
    ))

    by_provider = {}
    for e in entries:
        cp = e['source']['canonical_provider']
        st = e['status']['state']
        grp = by_provider.setdefault(cp, {
            'canonical_provider': cp,
            'provider': e['source']['provider'],
            'product_type': e['source']['product_type'],
            'total_entries': 0,
            'available': 0,
            'warning': 0,
            'exhausted': 0,
            'rate_limited': 0,
            'overloaded': 0,
            'auth_required': 0,
            'disabled': 0,
            'unknown': 0,
            'earliest_reset_at': None,
            'earliest_reset_at_ms': None,
        })
        grp['total_entries'] += 1
        if st in grp:
            grp[st] += 1
        er = e['next_recovery']['earliest_reset_at_ms']
        if er and (grp['earliest_reset_at_ms'] is None or er < grp['earliest_reset_at_ms']):
            grp['earliest_reset_at_ms'] = er
            grp['earliest_reset_at'] = _iso(er)

    return {
        'schema_version': SCHEMA_VERSION,
        'generated_at': _iso(now),
        'generated_at_ms': now,
        'timezone': local_timezone(),
        'filters': {
            'provider': pf or None,
            'include_disabled': bool(include_disabled),
        },
        'summary': {
            'total_entries': len(entries),
            'by_provider': list(by_provider.values()),
        },
        'entries': entries,
    }
