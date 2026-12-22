"""Unit tests for machine-readable read-only quota & recovery status (hg.quota.v1)."""
import unittest
from unittest import mock

import backend
import quota_status


NOW_MS = 1796447400000  # 2026-12-05T05:10:00Z


class QuotaStatusGrokAndTraeTests(unittest.TestCase):
    def test_grok_subscription_measured_with_billing_period_and_breakdown(self):
        acct_raw = {'name': 'xai-grok.json', 'provider': 'xai', 'email': 'alice@example.com'}
        body = {
            'config': {
                'isUnifiedBillingUser': True,
                'creditUsagePercent': 22.5,
                'currentPeriod': {
                    'type': 'USAGE_PERIOD_TYPE_WEEKLY',
                    'start': '2026-11-30T13:34:03.374Z',
                    'end': '2026-12-07T13:34:03.374Z',
                },
                'billingPeriodStart': '2026-11-10T00:00:00Z',
                'billingPeriodEnd': '2026-12-10T00:00:00Z',
                'onDemandCap': {'val': 0},
                'onDemandUsed': {'val': 0},
                'prepaidBalance': {'val': 15.5},
                'topUpMethod': 'TOP_UP_METHOD_SAVED_PAYMENT_METHOD',
                'productUsage': [
                    {'product': 'GrokBuild', 'usagePercent': 19.5},
                    {'product': 'GrokChat', 'usagePercent': 3.0},
                    {'product': 'GrokVoice'},
                ],
            },
        }
        user_profile = {
            'subscriptionTier': 'SuperGrokPro',
            'organizationId': 'org_secret_123',
            'organizationType': 'PERSONAL',
            'teamId': 'team_secret_456',
            'teamRole': 'OWNER',
            'email': 'alice@example.com',
        }
        obs = backend.normalize(acct_raw, body, extra={'user_profile': user_profile})
        self.assertEqual(len(obs), 1)
        obs[0]['observed_at'] = NOW_MS - 60_000

        aid = obs[0]['account_id']
        snap = {
            'accounts': [{
                'id': aid, 'name': 'xai-grok.json', 'email': 'alice@example.com',
                'label': 'alice@example.com', 'note': '主力号', 'provider': 'xai',
                'kind': 'oauth', 'enabled': True, 'refresh_supported': True,
            }],
            'quotas': obs,
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS, mask_pii=True)
        self.assertEqual(rep['schema_version'], 'hg.quota.v1')
        self.assertEqual(len(rep['entries']), 1)
        e = rep['entries'][0]
        self.assertEqual(e['source']['canonical_provider'], 'grok_subscription')
        self.assertEqual(e['source']['product_type'], 'consumer_subscription')
        self.assertEqual(e['account']['label'], 'al…@example.com')
        self.assertIsNone(e['account']['note'])
        self.assertNotIn('alice@example.com', str(e))
        self.assertNotIn('org_secret_123', str(e))
        self.assertEqual(e['plan']['tier'], 'SuperGrokPro')
        self.assertTrue(e['plan']['verified'])
        self.assertEqual(e['plan']['billing_mode'], 'unified_subscription_credits')
        self.assertEqual(e['status']['state'], 'available')
        self.assertEqual(e['data_quality'], 'measured')
        self.assertFalse(e['billing_period']['is_quota_reset'])
        self.assertEqual(e['billing_period']['end_at'], '2026-12-10T00:00:00Z')
        self.assertEqual(e['credits']['prepaid_balance'], 15.5)
        self.assertTrue(e['credits']['has_credits'])

        w = e['windows'][0]
        self.assertEqual(w['window'], 'weekly')
        self.assertEqual(w['window_seconds'], 604800)
        self.assertEqual(w['usage']['used'], 22.5)
        self.assertEqual(w['usage']['remaining'], 77.5)
        self.assertFalse(w['usage']['unlimited'])
        self.assertFalse(w['usage']['unlimited_confirmed'])
        self.assertEqual(w['reset']['next_reset_at'], '2026-12-07T13:34:03.374Z')
        self.assertEqual(w['reset']['confidence'], 'measured')
        self.assertEqual(len(w['breakdown']), 3)
        self.assertTrue(w['breakdown'][2]['omitted_zero'])

    def test_grok_omitted_zero_and_never_substitutes_billing_end_for_quota_reset(self):
        acct_raw = {'name': 'xai-zero.json', 'provider': 'xai', 'email': 'bob@example.com'}
        # Proto3 omits creditUsagePercent when 0.
        body_zero = {
            'config': {
                'isUnifiedBillingUser': True,
                'currentPeriod': {
                    'type': 'USAGE_PERIOD_TYPE_WEEKLY',
                    'start': '2026-11-30T13:34:03.374Z',
                    'end': '2026-12-07T13:34:03.374Z',
                },
            },
        }
        obs_zero = backend.normalize(acct_raw, body_zero)
        self.assertEqual(len(obs_zero), 1)
        self.assertEqual(obs_zero[0]['remaining'], 100.0)
        self.assertTrue(obs_zero[0]['details']['used_omitted_zero'])

        # Missing currentPeriod.end MUST NOT fall back to billingPeriodEnd.
        body_no_end = {
            'config': {
                'isUnifiedBillingUser': True,
                'creditUsagePercent': 40,
                'currentPeriod': {'type': 'USAGE_PERIOD_TYPE_WEEKLY', 'start': '2026-11-30T13:34:03.374Z'},
                'billingPeriodStart': '2026-11-10T00:00:00Z',
                'billingPeriodEnd': '2026-12-10T00:00:00Z',
            },
        }
        obs_no_end = backend.normalize(acct_raw, body_no_end)
        obs_no_end[0]['observed_at'] = NOW_MS - 30_000
        self.assertIsNone(obs_no_end[0]['reset_at'])
        snap = {
            'accounts': [{
                'id': obs_no_end[0]['account_id'], 'name': 'xai-zero.json', 'email': 'bob@example.com',
                'label': 'bob@example.com', 'provider': 'xai', 'kind': 'oauth', 'enabled': True,
            }],
            'quotas': obs_no_end,
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS)
        e = rep['entries'][0]
        self.assertEqual(e['billing_period']['end_at'], '2026-12-10T00:00:00Z')
        self.assertFalse(e['billing_period']['is_quota_reset'])
        self.assertIsNone(e['windows'][0]['reset']['next_reset_at'])
        self.assertEqual(e['windows'][0]['reset']['confidence'], 'unknown')

    def test_xai_api_separated_from_grok_subscription_and_trae_enterprise_honest_unknown(self):
        snap = {
            'accounts': [
                {
                    'id': 'acc_xai_api', 'name': 'xai-dev', 'provider': 'xai', 'kind': 'api_key',
                    'base_url': 'https://api.x.ai/v1', 'label': 'xai-dev · API Key',
                    'models': ['grok-4'], 'enabled': True, 'refresh_supported': False,
                },
                {
                    'id': 'acc_trae_ent', 'name': 'trae-ent', 'provider': 'openai-compatibility',
                    'kind': 'api_key', 'base_url': 'http://127.0.0.1:8788/v1',
                    'label': 'trae-ent · API Key',
                    'models': ['trae-ent-glm-5.4', 'trae-ent-minimax-m3'],
                    'enabled': True, 'refresh_supported': False,
                },
                {
                    'id': 'acc_vertex', 'name': 'vertex-1', 'provider': 'vertex', 'kind': 'api_key',
                    'base_url': 'https://aiplatform.googleapis.com', 'label': 'vertex-1 · API Key',
                    'models': ['gemini-3.1-pro'], 'enabled': True, 'refresh_supported': False,
                },
            ],
            'quotas': [],
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS)
        by_canon = {e['source']['canonical_provider']: e for e in rep['entries']}
        self.assertEqual([e['source']['canonical_provider'] for e in rep['entries']], ['xai_api', 'trae_enterprise', 'vertex'])

        xai_api = by_canon['xai_api']
        self.assertEqual(xai_api['source']['product_type'], 'developer_api')
        self.assertEqual(xai_api['status']['state'], 'unknown')
        self.assertEqual(xai_api['data_quality'], 'unknown')
        self.assertEqual(xai_api['windows'], [])

        trae = by_canon['trae_enterprise']
        self.assertEqual(trae['source']['provider'], 'trae')
        self.assertEqual(trae['source']['edition'], 'enterprise_cn')
        self.assertEqual(trae['source']['endpoint_kind'], 'local_bridge')
        self.assertFalse(trae['plan']['verified'])
        self.assertEqual(trae['status']['state'], 'unknown')
        self.assertEqual(trae['data_quality'], 'unknown')
        self.assertEqual(trae['models'], ['trae-ent-glm-5.4', 'trae-ent-minimax-m3'])
        self.assertEqual(trae['billing_period']['confidence'], 'unknown')

        vtx = by_canon['vertex']
        self.assertEqual(vtx['status']['state'], 'unknown')
        self.assertEqual(vtx['data_quality'], 'unknown')
        self.assertEqual(vtx['windows'], [])


class QuotaStatusProvidersAndInvariantsTests(unittest.TestCase):
    def test_codex_merges_model_usage_and_credits_fallback_when_exhausted(self):
        acct_raw = {'name': 'codex-1.json', 'provider': 'codex', 'email': 'dev@example.com'}
        body = {
            'plan_type': 'plus',
            'rate_limit': {
                'allowed': False,
                'limit_reached': True,
                'primary_window': {'used_percent': 100, 'limit_window_seconds': 18000, 'reset_at': int((NOW_MS + 3600_000) / 1000)},
                'secondary_window': {'used_percent': 60, 'limit_window_seconds': 604800, 'reset_at': int((NOW_MS + 86400_000) / 1000)},
            },
            'code_review_rate_limit': {
                'allowed': True,
                'limit_reached': False,
                'primary_window': {'used_percent': 10, 'limit_window_seconds': 604800, 'reset_at': int((NOW_MS + 86400_000) / 1000)},
            },
            'model_usage': {
                'gpt-5.4': {'available': False, 'available_at': int((NOW_MS + 3600_000) / 1000), 'credits_would_enable': True},
            },
            'rate_limit_reset_credits': {'available_count': 2, 'applicable_available_count': 1},
            'credits': {
                'has_credits': True,
                'unlimited': False,
                'overage_limit_reached': False,
                'balance': '4500.50',
                'approx_local_messages': [100, 200],
            },
        }
        obs = backend.normalize(acct_raw, body)
        for q in obs:
            q['observed_at'] = NOW_MS - 10_000
        aid = obs[0]['account_id']
        snap = {
            'accounts': [{
                'id': aid, 'name': 'codex-1.json', 'email': 'dev@example.com', 'label': 'dev@example.com',
                'provider': 'codex', 'kind': 'oauth', 'enabled': True, 'refresh_supported': True,
                'credits': obs[0]['credits'],
            }],
            'quotas': obs,
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS)
        e = rep['entries'][0]
        # Regression check: code_review window with same observed_at must NOT wipe model_usage/reset_credits.
        self.assertEqual(len(e['model_availability']), 1)
        self.assertEqual(e['model_availability'][0]['model'], 'gpt-5.4')
        self.assertTrue(e['model_availability'][0]['credits_would_enable'])
        self.assertEqual(e['credits']['reset_credits']['available_count'], 2)
        self.assertEqual(e['credits']['approx_local_messages'], [100, 200])
        self.assertFalse(e['credits']['unlimited_confirmed'])
        # Main window exhausted + positive credits -> warning (not hard exhausted).
        self.assertEqual(e['status']['state'], 'warning')
        self.assertEqual(e['next_recovery']['basis'], 'extra_credits_active')
        self.assertIsNotNone(e['next_recovery']['earliest_reset_at_ms'])

        # Without credits -> hard exhausted and estimated_recovery_at = exhausted window reset.
        snap['accounts'][0]['credits'] = None
        rep_no_cred = quota_status.build_report(snap, now_ms=NOW_MS)
        e2 = rep_no_cred['entries'][0]
        self.assertEqual(e2['status']['state'], 'exhausted')
        self.assertEqual(e2['next_recovery']['estimated_recovery_at_ms'], (int((NOW_MS + 3600_000) / 1000)) * 1000)

    def test_claude_extra_usage_preserved_and_header_fallback_and_auth_required_stale(self):
        acct_raw = {'name': 'claude-1.json', 'provider': 'claude', 'email': 'cl@example.com'}
        body = {
            'five_hour': {'utilization': 30, 'resets_at': '2026-12-05T09:00:00Z'},
            'seven_day': {'utilization': 50, 'resets_at': '2026-12-10T00:00:00Z'},
            'seven_day_sonnet': {'utilization': 20, 'resets_at': '2026-12-10T00:00:00Z'},
            'extra_usage': {'is_enabled': True, 'monthly_limit': 5000, 'used_credits': 250, 'utilization': 5.0, 'currency': 'USD'},
        }
        obs = backend.normalize(acct_raw, body)
        for q in obs:
            q['observed_at'] = NOW_MS - 30_000
        aid = obs[0]['account_id']
        snap = {
            'accounts': [{
                'id': aid, 'name': 'claude-1.json', 'email': 'cl@example.com', 'label': 'cl@example.com',
                'provider': 'claude', 'kind': 'oauth', 'enabled': True, 'organization_type': 'claude_max',
                'rate_limit_tier': 'default_claude_max_20x',
            }],
            'quotas': obs,
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS)
        e = rep['entries'][0]
        self.assertIsNotNone(e['credits'])
        self.assertTrue(e['credits']['is_enabled'])
        self.assertEqual(e['credits']['monthly_limit'], 5000.0)
        self.assertEqual(e['plan']['tier'], 'default_claude_max_20x')
        self.assertEqual(e['account']['organization']['type'], 'claude_max')
        sonnet_w = next(w for w in e['windows'] if w['scope'] == 'seven_day_sonnet')
        self.assertEqual(sonnet_w['scope_type'], 'model')

        # Requires sign-in marks existing readings stale & state auth_required.
        snap['accounts'][0]['requires_sign_in'] = True
        rep_auth = quota_status.build_report(snap, now_ms=NOW_MS)
        ea = rep_auth['entries'][0]
        self.assertEqual(ea['status']['state'], 'auth_required')
        self.assertEqual(ea['data_quality'], 'stale')
        self.assertTrue(all(w['stale'] and w['stale_reason'] == 'account_requires_sign_in' for w in ea['windows']))

        # Header fallback when no api_query observations exist.
        snap_hdr = {
            'accounts': [{
                'id': aid, 'name': 'claude-1.json', 'email': 'cl@example.com', 'label': 'cl@example.com',
                'provider': 'claude', 'kind': 'oauth', 'enabled': True,
                'quota_signals': {
                    'observed_at': NOW_MS - 20_000,
                    'signals': {
                        'anthropic-ratelimit-unified-5h-utilization': '0.42',
                        'anthropic-ratelimit-unified-5h-reset': str(int((NOW_MS + 7200_000) / 1000)),
                    },
                },
            }],
            'quotas': [],
        }
        rep_hdr = quota_status.build_report(snap_hdr, now_ms=NOW_MS)
        eh = rep_hdr['entries'][0]
        self.assertEqual(eh['status']['state'], 'available')
        self.assertEqual(eh['windows'][0]['source']['method'], 'response_header')
        self.assertEqual(eh['windows'][0]['usage']['used'], 42.0)

    def test_aistudio_partial_model_cooldown_vs_account_cooldown(self):
        acct_raw = {'name': 'aistudio-ultra.json', 'provider': 'aistudio2api', 'email': 'gm@example.com'}
        body = {
            'subscription': {'plan': 'Google AI', 'tierName': 'Ultra', 'tierId': 'ultra'},
            'summary': [{'label': 'Models', 'value': 45}],
            'groups': [{
                'buckets': [{
                    'window': 'current',
                    'remainingFraction': 44 / 45,
                    'resetTime': '2026-12-06T08:00:00Z',
                    'description': '44/45 models available',
                }],
            }],
        }
        obs = backend.normalize(acct_raw, body)
        obs[0]['observed_at'] = NOW_MS - 30_000
        aid = obs[0]['account_id']
        snap = {
            'accounts': [{
                'id': aid, 'name': 'aistudio-ultra.json', 'email': 'gm@example.com', 'label': 'gm@example.com',
                'provider': 'aistudio2api', 'kind': 'oauth', 'enabled': True, 'quota_blocked': False,
                'cooldowns': [{
                    'scope': 'model', 'model_key': 'gemini-2.5-pro', 'reason': 'rate_limit',
                    'http_status': 429, 'retry_at': '2026-12-05T05:15:00Z', 'remaining_seconds': 300,
                }],
            }],
            'quotas': obs,
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS)
        e = rep['entries'][0]
        self.assertEqual(e['source']['canonical_provider'], 'aistudio')
        self.assertEqual(e['plan']['tier'], 'ultra')
        # Only 1/45 model cooled -> warning (NOT full-account rate_limited), window reset basis intact!
        self.assertEqual(e['status']['state'], 'warning')
        self.assertEqual(e['next_recovery']['basis'], 'partial_model_cooldown')
        self.assertEqual(e['windows'][0]['usage']['unit'], 'models')
        self.assertEqual(e['windows'][0]['usage']['remaining'], 44)
        self.assertEqual(e['windows'][0]['usage']['limit'], 45)
        self.assertEqual(e['windows'][0]['reset']['basis'], 'upstream_window_reset')
        self.assertEqual(e['model_availability'][0]['model'], 'gemini-2.5-pro')
        self.assertFalse(e['model_availability'][0]['available'])

        # Account-level 429 cooldown -> full-account rate_limited.
        snap['accounts'][0]['cooldowns'][0]['scope'] = 'account'
        snap['accounts'][0]['cooldowns'][0]['model_key'] = ''
        rep_full = quota_status.build_report(snap, now_ms=NOW_MS)
        self.assertEqual(rep_full['entries'][0]['status']['state'], 'rate_limited')
        self.assertEqual(rep_full['entries'][0]['next_recovery']['basis'], 'upstream_cooldown_retry_after')

    def test_openrouter_inferred_utc_midnight_and_cumulative_budget(self):
        acct_raw = {
            'id': 'acc_or_1', 'name': 'openrouter-main', 'provider': 'openrouter',
            'kind': 'api_key', 'base_url': 'https://openrouter.ai/api/v1',
        }
        body = {
            'data': {
                'is_free_tier': True,
                'usage': 1.25,
                'usage_daily': 0.1,
                'limit': 10.0,
                'limit_remaining': 8.75,
                'free_model_daily_requests': {'limit': 50, 'used': 12, 'remaining': 38},
                'effective_budget': {'limit_usd': 10.0, 'spend_usd': 1.25, 'remaining_usd': 8.75, 'reset_interval': None},
            },
        }
        obs = backend.normalize(acct_raw, body)
        for q in obs:
            q['observed_at'] = NOW_MS - 15_000
        snap = {
            'accounts': [{
                'id': 'acc_or_1', 'name': 'openrouter-main', 'provider': 'openai-compatibility',
                'kind': 'api_key', 'base_url': 'https://openrouter.ai/api/v1', 'label': 'openrouter-main · API Key',
                'models': ['google/gemma-3-27b-it:free', 'anthropic/claude-sonnet-4'],
                'enabled': True, 'refresh_supported': True,
            }],
            'quotas': obs,
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS)
        e = rep['entries'][0]
        self.assertEqual(e['source']['canonical_provider'], 'openrouter')
        by_scope = {w['scope']: w for w in e['windows']}
        free_w = by_scope['free_models']
        self.assertEqual(free_w['usage']['unit'], 'requests')
        self.assertEqual(free_w['usage']['remaining'], 38.0)
        self.assertEqual(free_w['reset']['basis'], 'documented_utc_midnight_inferred')
        self.assertEqual(free_w['reset']['confidence'], 'inferred')
        self.assertEqual(free_w['reset']['next_reset_at'], '2026-12-06T00:00:00Z')
        self.assertEqual(free_w['models'], ['google/gemma-3-27b-it:free'])

        bud_w = by_scope['key_budget']
        self.assertEqual(bud_w['window'], 'total_budget')
        self.assertEqual(bud_w['usage']['unit'], 'usd')
        self.assertEqual(bud_w['reset']['basis'], 'none')
        self.assertIsNone(bud_w['reset']['next_reset_at'])

    def test_antigravity_other_groups_and_inferred_fallback_and_stale_and_masking(self):
        # Summary with only weekly Gemini + non-Google Claude group.
        acct_ag = {'name': 'ag-1.json', 'provider': 'antigravity', 'email': 'ag@example.com'}
        summary_body = {
            'groups': [
                {
                    'displayName': 'Gemini Models',
                    'buckets': [{'bucketId': 'gemini-weekly', 'window': 'weekly', 'remainingFraction': 0.8, 'resetTime': '2026-12-10T00:00:00Z'}],
                },
                {
                    'displayName': 'Claude / Third-Party',
                    'buckets': [{'bucketId': 'claude-5h', 'window': '5h', 'remainingFraction': 0.5, 'resetTime': '2026-12-05T09:00:00Z'}],
                },
            ],
        }
        with mock.patch('backend.time.time', return_value=NOW_MS / 1000):
            obs_ag = backend.normalize(acct_ag, summary_body)
        obs_ag[0]['observed_at'] = NOW_MS - 10_000
        aid_ag = obs_ag[0]['account_id']

        # Fallback fetchAvailableModels -> inferred.
        acct_ag2 = {'name': 'ag-2.json', 'provider': 'antigravity', 'email': 'ag2@example.com'}
        fallback_body = {
            'models': {
                'gemini-3-pro': {'quotaInfo': {'remainingFraction': 0.65, 'resetTime': '2026-12-05T08:00:00Z'}},
            },
        }
        with mock.patch('backend.time.time', return_value=NOW_MS / 1000):
            obs_ag2 = backend.normalize(acct_ag2, fallback_body)
        obs_ag2[0]['observed_at'] = NOW_MS - 10_000
        aid_ag2 = obs_ag2[0]['account_id']

        # Stale observation (> 60m) + embedded email in label with empty email field.
        stale_q = dict(obs_ag[0], account_id='acc_stale', observed_at=NOW_MS - 4000_000)

        snap = {
            'accounts': [
                {'id': aid_ag, 'name': 'ag-1.json', 'email': 'ag@example.com', 'label': 'ag@example.com', 'provider': 'antigravity', 'kind': 'oauth', 'enabled': True},
                {'id': aid_ag2, 'name': 'ag-2.json', 'email': 'ag2@example.com', 'label': 'ag2@example.com', 'provider': 'antigravity', 'kind': 'oauth', 'enabled': True},
                {'id': 'acc_stale', 'name': 'stale.json', 'email': '', 'label': '备用 (secret.user@example.com)', 'provider': 'codex', 'kind': 'oauth', 'enabled': True},
                {'id': 'acc_off', 'name': 'off.json', 'email': 'off@example.com', 'label': 'off@example.com', 'provider': 'codex', 'kind': 'oauth', 'enabled': False},
            ],
            'quotas': obs_ag + obs_ag2 + [stale_q],
        }
        rep = quota_status.build_report(snap, now_ms=NOW_MS, include_disabled=False, mask_pii=True)
        self.assertEqual(rep['summary']['total_entries'], 3)
        by_id = {e['entry_id']: e for e in rep['entries']}
        # Antigravity summary surfaces both Gemini weekly and third-party claude-5h.
        self.assertEqual(len(by_id[aid_ag]['windows']), 2)
        self.assertEqual(by_id[aid_ag]['data_quality'], 'measured')
        # Fallback marked inferred.
        self.assertEqual(by_id[aid_ag2]['data_quality'], 'inferred')
        self.assertEqual(by_id[aid_ag2]['windows'][0]['data_quality'], 'inferred')
        # Stale + OAuth without email metadata omits private label/note cleanly when mask_pii=True.
        self.assertEqual(by_id['acc_stale']['data_quality'], 'stale')
        self.assertEqual(by_id['acc_stale']['windows'][0]['stale_reason'], 'observation_expired')
        self.assertNotIn('secret.user@example.com', by_id['acc_stale']['account']['label'])
        self.assertNotIn('备用', by_id['acc_stale']['account']['label'])
        self.assertIsNone(by_id['acc_stale']['account']['note'])

        # Provider filter + include_disabled.
        rep_codex = quota_status.build_report(snap, now_ms=NOW_MS, provider_filter='codex', include_disabled=True)
        self.assertEqual(rep_codex['summary']['total_entries'], 2)

        # UI mode (include_antigravity_other=False) keeps Antigravity Google-only.
        rep_ui = quota_status.build_report(snap, now_ms=NOW_MS, include_antigravity_other=False)
        by_id_ui = {e['entry_id']: e for e in rep_ui['entries']}
        self.assertEqual(len(by_id_ui[aid_ag]['windows']), 1)

    def test_review_regressions_pii_partial_scope_cooldown_rollover_kimi_and_four_state(self):
        # 1) Blocker 1: emails in note, label, email, and channel_name never leak when mask_pii=True.
        snap_pii = {
            'accounts': [
                {
                    'id': 'a1', 'name': 'x.json', 'email': 'real@example.com',
                    'note': 'contact note.leak@example.com', 'label': 'note.leak@example.com (real@example.com)',
                    'provider': 'xai', 'kind': 'oauth', 'enabled': True,
                },
                {
                    'id': 'a2', 'name': 'chan-chan.leak@example.com', 'email': '',
                    'note': 'owner api.leak@example.com', 'label': 'api.leak@example.com (chan-chan.leak@example.com · API Key)',
                    'provider': 'openai-compatibility', 'kind': 'api_key',
                    'models': ['alias-model.leak@example.com'],
                    'base_url': 'https://custom.invalid/v1', 'enabled': True,
                },
                {
                    'id': 'a3', 'name': 'no-email-oauth.json', 'email': '',
                    'note': 'private-note-secret', 'label': 'private-note-secret (no-email-oauth)',
                    'provider': 'codex', 'kind': 'oauth', 'enabled': True,
                },
            ],
            'quotas': [],
        }
        rep_pii = quota_status.build_report(snap_pii, now_ms=NOW_MS, mask_pii=True)
        dump = str(rep_pii)
        for leak in (
            'real@example.com', 'note.leak@example.com', 'chan.leak@example.com',
            'api.leak@example.com', 'model.leak@example.com', 'private-note-secret',
        ):
            self.assertNotIn(leak, dump)

        # 1b) Blocker 3 extra: whole-account rate_limited without account retry_at must NOT use code_review reset.
        snap_rl_scoped = {
            'accounts': [{
                'id': 'rl_sc', 'name': 'cx.json', 'email': 'rl@example.com', 'provider': 'codex',
                'kind': 'oauth', 'enabled': True, 'quota_blocked': True, 'cooldowns': [],
            }],
            'quotas': [{
                'id': 'q_cr_only', 'account_id': 'rl_sc', 'provider': 'codex', 'window': 'weekly',
                'scope': 'code_review', 'remaining': 50.0, 'reset_at': NOW_MS + 7200_000,
                'observed_at': NOW_MS - 10_000, 'source': 'api_query', 'history': [],
            }],
        }
        rep_rl_sc = quota_status.build_report(snap_rl_scoped, now_ms=NOW_MS)
        self.assertEqual(rep_rl_sc['entries'][0]['status']['state'], 'rate_limited')
        self.assertIsNone(rep_rl_sc['entries'][0]['next_recovery']['estimated_recovery_at_ms'])

        # 1c) Blocker 7 extra: aistudio2api remainingFraction=null must NOT fabricate 0% exhausted.
        obs_ai_null = backend.normalize(
            {'name': 'ai-null.json', 'provider': 'aistudio2api'},
            {'groups': [{'buckets': [{'window': 'daily', 'remainingFraction': None, 'resetTime': '2026-12-06T08:00:00Z'}]}]},
        )
        self.assertEqual(obs_ai_null, [])

        # 2) Blocker 3: CPA quota_blocked=True with model-only cooldown stays warning; simultaneous account+model picks account retry.
        snap_cd = {
            'accounts': [{
                'id': 'cd1', 'name': 'ai.json', 'email': 'u@example.com', 'label': 'u@example.com',
                'provider': 'aistudio2api', 'kind': 'oauth', 'enabled': True, 'quota_blocked': True,
                'cooldowns': [{
                    'scope': 'model', 'model_key': 'gemini-2.5-pro', 'reason': 'rate_limit',
                    'http_status': 429, 'retry_at': NOW_MS + 60_000,
                }],
            }],
            'quotas': [{
                'id': 'q_ai', 'account_id': 'cd1', 'provider': 'aistudio2api', 'window': 'daily',
                'scope': '', 'remaining': 95.0, 'reset_at': NOW_MS + 3600_000,
                'observed_at': NOW_MS - 10_000, 'source': 'plugin_quota', 'history': [],
            }],
        }
        rep_cd = quota_status.build_report(snap_cd, now_ms=NOW_MS)
        self.assertEqual(rep_cd['entries'][0]['status']['state'], 'warning')
        snap_cd['accounts'][0]['cooldowns'].append({
            'scope': 'account', 'model_key': '', 'reason': 'rate_limit',
            'http_status': 429, 'retry_at': NOW_MS + 600_000,
        })
        rep_cd2 = quota_status.build_report(snap_cd, now_ms=NOW_MS)
        self.assertEqual(rep_cd2['entries'][0]['status']['state'], 'rate_limited')
        self.assertEqual(rep_cd2['entries'][0]['next_recovery']['estimated_recovery_at_ms'], NOW_MS + 600_000)

        # 3) Blocker 4: Codex code_review exhausted & OpenRouter free_models exhausted do NOT mark whole account exhausted.
        snap_partial = {
            'accounts': [
                {'id': 'cx', 'name': 'cx.json', 'email': 'c@example.com', 'label': 'c@example.com', 'provider': 'codex', 'kind': 'oauth', 'enabled': True},
                {
                    'id': 'or', 'name': 'openrouter', 'provider': 'openai-compatibility', 'kind': 'api_key',
                    'base_url': 'https://openrouter.ai/api/v1', 'label': 'openrouter · API Key',
                    'models': ['anthropic/claude-sonnet-4'], 'enabled': True,
                },
            ],
            'quotas': [
                {'id': 'cx5', 'account_id': 'cx', 'provider': 'codex', 'window': 'five_hour', 'scope': '', 'remaining': 80.0, 'reset_at': NOW_MS + 7200_000, 'observed_at': NOW_MS - 10_000, 'source': 'api_query', 'history': []},
                {'id': 'cxcr', 'account_id': 'cx', 'provider': 'codex', 'window': 'weekly', 'scope': 'code_review', 'remaining': 0.0, 'reset_at': NOW_MS + 86400_000, 'observed_at': NOW_MS - 10_000, 'source': 'api_query', 'history': []},
                {'id': 'orf', 'account_id': 'or', 'provider': 'openrouter', 'window': 'daily', 'scope': 'free_models', 'remaining': 0.0, 'reset_at': None, 'observed_at': NOW_MS - 10_000, 'source': 'api_query', 'history': [], 'details': {'scope_type': 'shared_pool', 'reset_policy': 'utc_midnight_documented', 'unit': 'requests', 'used': 50, 'remaining_amount': 0, 'limit': 50}},
                {'id': 'orb', 'account_id': 'or', 'provider': 'openrouter', 'window': 'total_budget', 'scope': 'key_budget', 'remaining': 90.0, 'reset_at': None, 'observed_at': NOW_MS - 10_000, 'source': 'api_query', 'history': [], 'details': {'scope_type': 'account_budget', 'reset_interval': None, 'unit': 'usd', 'used': 1.0, 'remaining_amount': 9.0, 'limit': 10.0}},
            ],
        }
        rep_p = quota_status.build_report(snap_partial, now_ms=NOW_MS)
        by_id_p = {e['entry_id']: e for e in rep_p['entries']}
        self.assertEqual(by_id_p['cx']['status']['state'], 'warning')
        self.assertEqual(by_id_p['or']['status']['state'], 'warning')
        free_w = next(w for w in by_id_p['or']['windows'] if w['scope'] == 'free_models')
        self.assertIsNone(free_w['models'])

        # 4) Blocker 5: Grok weekly credits + weekly rateLimits do not overwrite each other.
        grok_both = {
            'config': {
                'isUnifiedBillingUser': True,
                'creditUsagePercent': 20,
                'currentPeriod': {'type': 'USAGE_PERIOD_TYPE_WEEKLY', 'start': '2026-11-30T00:00:00Z', 'end': '2026-12-07T00:00:00Z'},
            },
            'rateLimits': [{'window': 'weekly', 'limit': 100, 'remaining': 80, 'resetAt': '2026-12-07T00:00:00Z'}],
        }
        obs_both = backend.normalize({'name': 'g.json', 'provider': 'xai'}, grok_both)
        self.assertEqual(len(obs_both), 2)
        self.assertNotEqual(obs_both[0]['id'], obs_both[1]['id'])

        # 5) Blocker 6: OpenRouter UTC midnight rollover marks yesterday's 23:59 sample stale & effective_budget.reset_interval=None preserved.
        t_2359 = backend.timestamp('2026-12-05T23:59:00Z')
        t_0001 = backend.timestamp('2026-12-06T00:01:00Z')
        snap_roll = {
            'accounts': [{'id': 'or2', 'name': 'or', 'provider': 'openai-compatibility', 'kind': 'api_key', 'base_url': 'https://openrouter.ai/api/v1', 'enabled': True}],
            'quotas': [{
                'id': 'orf2', 'account_id': 'or2', 'provider': 'openrouter', 'window': 'daily', 'scope': 'free_models',
                'remaining': 0.0, 'reset_at': None, 'observed_at': t_2359, 'source': 'api_query', 'history': [],
                'details': {'scope_type': 'shared_pool', 'reset_policy': 'utc_midnight_documented', 'unit': 'requests', 'used': 50, 'remaining_amount': 0, 'limit': 50},
            }],
        }
        rep_roll = quota_status.build_report(snap_roll, now_ms=t_0001)
        w_roll = rep_roll['entries'][0]['windows'][0]
        self.assertTrue(w_roll['stale'])
        self.assertEqual(w_roll['stale_reason'], 'reset_time_passed')
        self.assertEqual(w_roll['data_quality'], 'stale')
        self.assertEqual(w_roll['reset']['next_reset_at'], '2026-12-06T00:00:00Z')
        obs_or_null = backend.normalize(
            {'id': 'or2', 'name': 'or', 'provider': 'openrouter', 'kind': 'api_key'},
            {'data': {'limit': 10, 'limit_remaining': 8, 'limit_reset': 'monthly', 'effective_budget': {'limit_usd': 10, 'remaining_usd': 8, 'reset_interval': None}}},
        )
        self.assertEqual(obs_or_null[0]['window'], 'total_budget')
        self.assertIsNone(obs_or_null[0]['details']['reset_interval'])

        # 6) Blocker 7: unknown window stays unknown (not stale) and stale Codex credits don't rescue exhausted main window.
        snap_q = {
            'accounts': [
                {'id': 'u1', 'name': 'u1.json', 'email': 'u1@example.com', 'provider': 'codex', 'kind': 'oauth', 'enabled': True},
                {
                    'id': 'c_old', 'name': 'c_old.json', 'email': 'co@example.com', 'provider': 'codex', 'kind': 'oauth', 'enabled': True,
                    'credits': {'has_credits': True, 'balance': 500.0, 'unlimited': False, 'overage_limit_reached': False, 'observed_at': NOW_MS - 7200_000, 'source': 'api_query'},
                },
            ],
            'quotas': [
                {'id': 'qu', 'account_id': 'u1', 'provider': 'codex', 'window': 'five_hour', 'scope': '', 'remaining': None, 'reset_at': NOW_MS + 3600_000, 'observed_at': NOW_MS - 10_000, 'source': 'api_query', 'history': []},
                {'id': 'qc', 'account_id': 'c_old', 'provider': 'codex', 'window': 'five_hour', 'scope': '', 'remaining': 0.0, 'reset_at': NOW_MS + 3600_000, 'observed_at': NOW_MS - 10_000, 'source': 'api_query', 'history': []},
            ],
        }
        rep_q = quota_status.build_report(snap_q, now_ms=NOW_MS)
        by_id_q = {e['entry_id']: e for e in rep_q['entries']}
        self.assertEqual(by_id_q['u1']['data_quality'], 'unknown')
        self.assertIsNone(by_id_q['u1']['next_recovery']['earliest_reset_at_ms'])
        self.assertEqual(by_id_q['c_old']['status']['state'], 'exhausted')
        self.assertTrue(by_id_q['c_old']['credits']['stale'])

        # 7) Blocker 8: kimi-ai provider supported in QUOTA_PROVIDERS, normalize & URL routing.
        self.assertIn('kimi-ai', backend.QUOTA_PROVIDERS)
        self.assertEqual(backend._kimi_usage_url({'provider': 'kimi-ai', 'name': 'k.json'}, {}), 'https://api.kimi.ai/coding/v1/usages')
        obs_kimi = backend.normalize(
            {'name': 'kimi-ai.json', 'provider': 'kimi-ai'},
            {'limits': [{'window': {'duration': 5, 'timeUnit': 'TIME_UNIT_HOUR'}, 'detail': {'limit': 100, 'remaining': 75, 'resetTime': '2026-12-05T10:00:00Z'}}]},
        )
        self.assertEqual(len(obs_kimi), 1)
        self.assertEqual(obs_kimi[0]['details']['endpoint'], 'https://api.kimi.ai/coding/v1/usages')


if __name__ == '__main__':
    unittest.main()
