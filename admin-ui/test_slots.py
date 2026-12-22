import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import backend
import slots

SAMPLE_SLOTS = {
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
    'slot/bot-chat': {
        'id': 'slot/bot-chat', 'system': '应用乙', 'label': 'QQ 主对话',
        'kind': 'vision', 'model': 'gcp-gemini-3.8-flash', 'fallbacks': ['grok-4.7', 'gpt-6.1-terra'], 'enabled': True,
    },
    'slot/bot-vision': {
        'id': 'slot/bot-vision', 'system': '应用乙', 'label': '看图识别',
        'kind': 'vision', 'model': 'gpt-6.1-terra', 'fallbacks': ['gcp-gemini-3.8-flash', 'grok-4.7'], 'enabled': True,
    },
    'slot/shop-main': {
        'id': 'slot/shop-main', 'system': '电商系统', 'label': '回复起草 / 调价 / 实拍',
        'kind': 'vision', 'model': 'gpt-6.2-sol', 'fallbacks': ['claude-sonnet-5-5', 'gpt-6-luna'], 'enabled': True,
    },
    'slot/shop-vision': {
        'id': 'slot/shop-vision', 'system': '电商系统', 'label': '快拍识图（高精度视觉）',
        'kind': 'vision', 'model': 'studio/gemini-4-carbon',
        'fallbacks': ['studio/gemini-3.8-flash', 'gpt-6.3-astra', 'claude-sonnet-5-5'], 'enabled': True,
    },
    'slot/shop-translate': {
        'id': 'slot/shop-translate', 'system': '电商系统', 'label': '日语翻译',
        'kind': 'chat', 'model': 'gpt-6-luna', 'fallbacks': ['claude-sonnet-5-5', 'gpt-6.2-sol'], 'enabled': True,
    },
    'slot/shop-worker': {
        'id': 'slot/shop-worker', 'system': '电商系统', 'label': '执行器（DSH / Yahoo 上架）',
        'kind': 'chat', 'model': 'claude-sonnet-5-5', 'fallbacks': ['gpt-6.2-sol', 'grok-4.7'], 'enabled': True,
    },
    'slot/moviepilot': {
        'id': 'slot/moviepilot', 'system': 'MoviePilot', 'label': '剧集与片名识别',
        'kind': 'task', 'model': 'grok-4.6', 'fallbacks': ['grok-4.7', 'gcp-gemini-3.8-flash'], 'enabled': True,
    },
    'slot/other-chat': {
        'id': 'slot/other-chat', 'system': 'OCI Hermes', 'label': 'Mano 对话与巡检',
        'kind': 'chat', 'model': 'grok-4.6', 'fallbacks': ['grok-4.7', 'gpt-6.2-sol'], 'enabled': True,
    },
    'slot/demoapp3-distill': {
        'id': 'slot/demoapp3-distill', 'system': '应用丙', 'label': '蒸馏模型（OpenAI 通道）',
        'kind': 'task', 'model': 'gpt-6.1-sol', 'fallbacks': ['grok-4.7', 'gpt-6.2-sol'], 'enabled': True,
    },
}


class TestSlots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        seeded = mock.patch.object(slots, 'DEFAULT_SLOTS', SAMPLE_SLOTS)
        seeded.start()
        self.addCleanup(seeded.stop)
        self.slots_file = Path(self.tmp.name) / 'model-slots.json'
        self.db_file = Path(self.tmp.name) / 'usage.sqlite'
        self.old_env = os.environ.get('HG_SLOTS_FILE')
        os.environ['HG_SLOTS_FILE'] = str(self.slots_file)
        with slots.PROBE_LOCK:
            slots.PROBE_CACHE.clear()

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop('HG_SLOTS_FILE', None)
        else:
            os.environ['HG_SLOTS_FILE'] = self.old_env
        self.tmp.cleanup()

    def _init_usage_db(self, rows):
        conn = sqlite3.connect(self.db_file)
        conn.execute(
            """
            CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                requested_model TEXT,
                resolved_model TEXT,
                model TEXT,
                timestamp_ms INTEGER,
                latency_ms INTEGER,
                failed INTEGER,
                fail_status_code INTEGER,
                fail_summary TEXT
            )
            """
        )
        conn.executemany(
            'INSERT INTO usage_events (requested_model, resolved_model, model, timestamp_ms, latency_ms, failed, fail_status_code, fail_summary) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            rows,
        )
        conn.commit()
        conn.close()

    def test_fresh_install_has_no_slots(self):
        with mock.patch.object(slots, 'DEFAULT_SLOTS', {}):
            self.assertEqual(slots.load_catalog()['slots'], {})

    def test_seed_save_delete_and_validation(self):
        cat = slots.load_catalog(seed_if_missing=True)
        self.assertIn('slot/demoapp-chat', cat['slots'])
        self.assertIn('slot/shop-vision', cat['slots'])
        self.assertTrue(self.slots_file.is_file())

        res = slots.save_slot({
            'id': 'custom-bot',
            'system': '测试系统',
            'label': '对话',
            'kind': 'chat',
            'model': 'grok-4.7',
            'fallbacks': ['claude-sonnet-5-5', 'slot/demoapp-chat', 'grok-4.7'],
            'enabled': True,
        })
        self.assertEqual(res['slot']['id'], 'slot/custom-bot')
        self.assertEqual(res['slot']['fallbacks'], ['claude-sonnet-5-5'])

        with self.assertRaises(backend.Rejected):
            slots.save_slot({'id': 'slot/bad', 'model': 'slot/demoapp-chat'})

        slots.delete_slot({'id': 'slot/custom-bot', 'revision': res['slot']['revision']})
        self.assertNotIn('slot/custom-bot', slots.load_catalog()['slots'])

    def test_promote_preserves_fallback_position_and_rejects_stale_or_missing_revision(self):
        with mock.patch.object(slots, '_now_ms', return_value=1000):
            original = slots.save_slot({'id': 'swap', 'model': 'sol', 'fallbacks': ['astra']})['slot']
            swapped = slots.save_slot({**original, 'model': 'astra'})['slot']
            self.assertEqual(swapped['fallbacks'], ['sol'])
            self.assertNotEqual(original['revision'], swapped['revision'])
            for revision in (None, original['revision']):
                for operation in (slots.save_slot, slots.delete_slot):
                    with self.assertRaises(backend.Rejected) as exc:
                        operation({**swapped, 'revision': revision})
                    self.assertEqual(exc.exception.status, 409)
            with self.assertRaisesRegex(backend.Rejected, '最后一个备用'):
                slots.save_slot({**swapped, 'fallbacks': []})
            replaced = slots.save_slot({**swapped, 'model': 'luna'})['slot']
            self.assertEqual(replaced['fallbacks'], ['sol'])
            multi = slots.save_slot({**replaced, 'fallbacks': ['a', 'sol', 'b']})['slot']
            promoted = slots.save_slot({'id': multi['id'], 'revision': multi['revision'], 'model': 'sol'})['slot']
            self.assertEqual(promoted['fallbacks'], ['a', 'luna', 'b'])
            slots.delete_slot({'id': multi['id'], 'revision': promoted['revision']})
            with self.assertRaises(backend.Rejected) as exc:
                slots.save_slot(multi)
            self.assertEqual(exc.exception.status, 409)

    def test_revision_covers_external_edit_without_timestamp_change(self):
        with mock.patch.object(slots, 'fetch_live_models', return_value=([], '')), \
                mock.patch.object(slots, 'fetch_cooling_models', return_value={}):
            report = slots.list_slots_status(self.db_file)
        first = report['slots'][0]
        catalog = slots.load_catalog()
        catalog['slots'][first['id']]['label'] = 'changed elsewhere'
        self.slots_file.write_text(json.dumps(catalog), encoding='utf-8')
        with self.assertRaises(backend.Rejected) as exc:
            slots.save_slot(first)
        self.assertEqual(exc.exception.status, 409)
        self.assertEqual(slots.load_catalog()['slots'][first['id']]['label'], 'changed elsewhere')

    def test_catalog_is_not_a_live_probe_and_live_requires_explicit_confirmation(self):
        chat = slots.save_slot({'id': 'chat', 'model': 'sol'})['slot']
        image = slots.save_slot({'id': 'image', 'model': 'paint', 'kind': 'image'})['slot']
        with mock.patch.object(slots, 'fetch_live_models', return_value=([{'id': 'sol'}], '')), \
                mock.patch.object(slots, '_first_client_key') as key, \
                mock.patch.object(slots.urllib.request, 'build_opener') as opener:
            self.assertTrue(slots.probe_slot({'id': chat['id']})['ok'])
            self.assertFalse(slots.probe_slot({**image, 'mode': 'catalog_check'})['ok'])
            self.assertFalse(slots.PROBE_CACHE)
            for payload in ({**chat, 'mode': 'live_chat'},
                            {**image, 'mode': 'live_chat', 'confirm': True},
                            {**chat, 'mode': 'live_chat', 'confirm': True, 'revision': 'stale'}):
                with self.assertRaises(backend.Rejected):
                    slots.probe_slot(payload)
            key.assert_not_called()
            opener.assert_not_called()
            key.return_value = 'mock'
            resp = opener.return_value.open.return_value.__enter__.return_value
            resp.status, resp.headers = 200, {}
            resp.read.return_value = b'{"model":"sol"}'
            live = slots.probe_slot({**chat, 'mode': 'live_chat', 'confirm': True})
            opener.return_value.open.assert_called_once()
            self.assertEqual(live['mode'], 'live_chat')
            slots.probe_slot({**chat, 'mode': 'catalog_check'})
            self.assertEqual(slots.PROBE_CACHE[chat['id']], live)

    def test_empty_catalog_and_late_probe_do_not_imply_success(self):
        slot = slots.save_slot({'id': 'late', 'model': 'sol'})['slot']
        slots.save_slot({**slot, 'model': 'astra'})
        slots.PROBE_CACHE[slot['id']] = {'mode': 'live_chat', 'revision': slot['revision'], 'ok': True}
        with mock.patch.object(slots, 'fetch_live_models', side_effect=[([], ''), ([], 'offline')]), \
                mock.patch.object(slots, 'fetch_cooling_models', return_value={}):
            def row():
                return next(s for s in slots.list_slots_status(self.db_file)['slots'] if s['id'] == slot['id'])
            empty = row()
            self.assertFalse(empty['model_available'])
            self.assertEqual(empty['health'], 'error')
            offline = row()
            self.assertIsNone(offline['model_available'])
            self.assertIsNone(offline['probe'])
            self.assertEqual(offline['health'], 'idle')

    def test_prefixed_resolved_model_not_counted_as_fallback(self):
        self.assertTrue(slots._same_model_target('gemini-3.8-flash', 'gcp-gemini-3.8-flash'))
        self.assertTrue(slots._same_model_target('gemini-3.8-flash', 'studio/gemini-3.8-flash'))
        self.assertFalse(slots._same_model_target('grok-4.7', 'gcp-gemini-3.8-flash'))
        self.assertEqual(slots._count_fallback_hits({'gemini-3.8-flash': 5, 'slot/bot-chat': 1}, 'gcp-gemini-3.8-flash', 'slot/bot-chat'), 0)
        self.assertEqual(slots._count_fallback_hits({'grok-4.7': 2}, 'gcp-gemini-3.8-flash', 'slot/bot-chat'), 2)

    def test_health_and_telemetry_aggregation(self):
        now = int(time.time() * 1000)
        self._init_usage_db([
            ('slot/demoapp-chat', 'claude-sonnet-5-5', 'claude-sonnet-5-5', now - 60000, 1200, 0, 200, ''),
            ('slot/bot-chat', 'grok-4.7', 'grok-4.7', now - 120000, 900, 0, 200, ''),  # fallback hit!
            ('slot/moviepilot', 'grok-4.6', 'grok-4.6', now - 30000, 500, 1, 429, '[rate_limit] quota exceeded'),
            ('slot/moviepilot', 'grok-4.6', 'grok-4.6', now - 40000, 500, 1, 429, '[rate_limit] quota exceeded'),
        ])
        live_models = [
            {'id': 'claude-sonnet-5-5', 'owned_by': 'claude'},
            {'id': 'grok-4.7', 'owned_by': 'xai'},
            {'id': 'grok-4.6', 'owned_by': 'xai'},
            {'id': 'gcp-gemini-3.8-flash', 'owned_by': 'vertex'},
            {'id': 'gpt-6.1-terra', 'owned_by': 'codex'},
            {'id': 'gpt-6.2-sol', 'owned_by': 'codex'},
            {'id': 'gpt-6-luna', 'owned_by': 'codex'},
            {'id': 'gpt-image-2.6', 'owned_by': 'codex'},
        ]
        with mock.patch.object(slots, 'fetch_live_models', return_value=(live_models, '')), \
                mock.patch.object(slots, 'fetch_cooling_models', return_value={}):
            report = slots.list_slots_status(db_path=self.db_file)
        by_id = {s['id']: s for s in report['slots']}
        self.assertEqual(by_id['slot/demoapp-chat']['health'], 'ok')
        self.assertEqual(by_id['slot/bot-chat']['health'], 'warn')
        self.assertEqual(by_id['slot/bot-chat']['fallback_hits_24h'], 1)
        self.assertEqual(by_id['slot/moviepilot']['health'], 'error')
        self.assertIn('quota exceeded', by_id['slot/moviepilot']['health_reason'])
        self.assertEqual(len(by_id['slot/moviepilot']['stats']['recent_errors']), 2)

    def test_cooling_model_distinguished_from_unregistered(self):
        slots.load_catalog(seed_if_missing=True)
        slots.save_slot({
            'id': 'slot/bad-slot',
            'system': '测试系统',
            'label': '不存在模型',
            'kind': 'chat',
            'model': 'nonexistent-model',
            'fallbacks': [],
            'enabled': True,
        })
        slots.save_slot({
            'id': 'slot/cooling-no-fallback',
            'system': '测试系统',
            'label': '无在线备选',
            'kind': 'chat',
            'model': 'grok-4.7',
            'fallbacks': ['nonexistent-fallback'],
            'enabled': True,
        })
        live_models = [
            {'id': 'claude-sonnet-5-5', 'owned_by': 'claude'},
            {'id': 'grok-4.6', 'owned_by': 'xai'},
            {'id': 'gcp-gemini-3.8-flash', 'owned_by': 'vertex'},
            {'id': 'gpt-6.1-terra', 'owned_by': 'codex'},
            {'id': 'gpt-6.2-sol', 'owned_by': 'codex'},
            {'id': 'gpt-6-luna', 'owned_by': 'codex'},
            {'id': 'gpt-image-2.6', 'owned_by': 'codex'},
        ]
        cooling = {
            'grok-4.7': {'remaining_seconds': 354, 'http_status': 403, 'reason': 'payment_required'},
        }
        with mock.patch.object(slots, 'fetch_live_models', return_value=(live_models, '')), \
                mock.patch.object(slots, 'fetch_cooling_models', return_value=cooling):
            report = slots.list_slots_status(db_path=self.db_file)
        by_id = {s['id']: s for s in report['slots']}
        self.assertEqual(by_id['slot/demoapp-deep']['health'], 'warn')
        self.assertIn('临时冷却中', by_id['slot/demoapp-deep']['health_reason'])
        self.assertIn('备用模型 claude-sonnet-5-5 已登记', by_id['slot/demoapp-deep']['health_reason'])
        self.assertIn('最早可重试', by_id['slot/demoapp-deep']['health_reason'])
        self.assertNotIn('接管', by_id['slot/demoapp-deep']['health_reason'])
        self.assertIn('HTTP 403', by_id['slot/demoapp-deep']['health_reason'])
        self.assertNotIn('未在网关注册', by_id['slot/demoapp-deep']['health_reason'])

        self.assertEqual(by_id['slot/cooling-no-fallback']['health'], 'error')
        self.assertIn('临时冷却中', by_id['slot/cooling-no-fallback']['health_reason'])
        self.assertNotIn('接管', by_id['slot/cooling-no-fallback']['health_reason'])

        self.assertEqual(by_id['slot/bad-slot']['health'], 'error')
        self.assertIn('当前未在网关注册', by_id['slot/bad-slot']['health_reason'])

        self.assertEqual(by_id['slot/bot-chat']['health'], 'warn')
        self.assertIn('备用模型冷却中：grok-4.7', by_id['slot/bot-chat']['health_reason'])
        self.assertIn('grok-4.7', report['cooling_models'])


    def test_model_switch_ignores_pre_switch_history_and_empty_fallbacks(self):
        now = int(time.time() * 1000)
        # Switch slot/demoapp-image from grok-imagine-image-2.0 to gpt-image-2.6 with NO fallbacks.
        original = slots.load_catalog(seed_if_missing=True)['slots']['slot/demoapp-image']
        slots.save_slot({
            'id': 'slot/demoapp-image',
            'revision': slots._revision(original),
            'confirm_remove_fallbacks': True,
            'system': '应用甲',
            'label': '生图',
            'kind': 'image',
            'model': 'gpt-image-2.6',
            'fallbacks': [],
            'enabled': True,
        })
        cat = json.loads(self.slots_file.read_text(encoding='utf-8'))
        switch_at = now - 120000
        cat['slots']['slot/demoapp-image']['updated_at'] = switch_at
        cat['slots']['slot/demoapp-image']['model_updated_at'] = switch_at
        self.slots_file.write_text(json.dumps(cat), encoding='utf-8')

        self._init_usage_db([
            # Pre-switch traffic on old model should not count as fallback or error.
            ('slot/demoapp-image', 'grok-imagine-image-2.0', 'grok-imagine-image-2.0', switch_at - 60000, 15000, 0, 200, ''),
            ('slot/demoapp-image', 'grok-imagine-image-2.0', 'grok-imagine-image-2.0', switch_at - 30000, 15000, 1, 502, 'upstream down'),
            # Post-switch healthy traffic + one client cancel + one moderation 400.
            ('slot/demoapp-image', 'gpt-image-2.6', 'gpt-image-2.6', switch_at + 10000, 30000, 1, 499, '[http_499] context canceled'),
            ('slot/demoapp-image', 'gpt-image-2.6', 'gpt-image-2.6', switch_at + 20000, 20000, 1, 400, '[moderation_blocked] rejected'),
            ('slot/demoapp-image', 'gpt-image-2.6', 'gpt-image-2.6', switch_at + 30000, 32000, 0, 200, ''),
            ('slot/demoapp-image', 'gpt-image-2.6', 'gpt-image-2.6', switch_at + 40000, 31000, 0, 200, ''),
            ('slot/demoapp-image', 'gpt-image-2.6', 'gpt-image-2.6', switch_at + 50000, 30000, 0, 200, ''),
            ('slot/demoapp-image', 'gpt-image-2.6', 'gpt-image-2.6', switch_at + 60000, 29000, 0, 200, ''),
        ])
        live_models = [{'id': 'gpt-image-2.6', 'owned_by': 'openai'}]
        with mock.patch.object(slots, 'fetch_live_models', return_value=(live_models, '')), \
                mock.patch.object(slots, 'fetch_cooling_models', return_value={}):
            report = slots.list_slots_status(db_path=self.db_file)
        img = {s['id']: s for s in report['slots']}['slot/demoapp-image']
        self.assertEqual(img['health'], 'ok')
        self.assertEqual(img['fallback_hits_24h'], 0)
        self.assertEqual(img['stats']['channel_failed_24h'], 0)
        self.assertEqual(img['stats']['client_cancel_24h'], 1)
        self.assertEqual(img['stats']['request_rejected_24h'], 1)
        self.assertEqual(img['stats']['requests_24h'], 6)
        self.assertEqual(img['stats']['total_requests_24h'], 8)

    def test_old_fallback_recovers_and_persistent_499_warns_not_errors(self):
        now = int(time.time() * 1000)
        self._init_usage_db([
            # Old fallback 4 hours ago, followed by healthy primary traffic -> auto-heals to ok.
            ('slot/demoapp-chat', 'grok-4.7', 'grok-4.7', now - 4 * 3600 * 1000, 1200, 0, 200, ''),
            ('slot/demoapp-chat', 'claude-sonnet-5-5', 'claude-sonnet-5-5', now - 60000, 1000, 0, 200, ''),
            # Persistent 499 caller timeouts (>= 20% and >= 3 in 1h) -> warn (not red error).
            ('slot/other-chat', 'grok-4.6', 'grok-4.6', now - 60000, 29970, 1, 499, '[http_499] context canceled'),
            ('slot/other-chat', 'grok-4.6', 'grok-4.6', now - 50000, 29970, 1, 499, '[http_499] context canceled'),
            ('slot/other-chat', 'grok-4.6', 'grok-4.6', now - 40000, 29970, 1, 499, '[http_499] context canceled'),
            ('slot/other-chat', 'grok-4.6', 'grok-4.6', now - 30000, 5000, 0, 200, ''),
            ('slot/other-chat', 'grok-4.6', 'grok-4.6', now - 20000, 5000, 0, 200, ''),
            # Request-scoped 403 refusal never triggers channel error.
            ('slot/bot-vision', 'gpt-6.1-terra', 'gpt-6.1-terra', now - 30000, 500, 1, 403, '[request_scoped/permission-denied] refused'),
            ('slot/bot-vision', 'gpt-6.1-terra', 'gpt-6.1-terra', now - 20000, 500, 1, 403, '[request_scoped/permission-denied] refused'),
        ])
        live_models = [
            {'id': 'claude-sonnet-5-5', 'owned_by': 'claude'},
            {'id': 'grok-4.7', 'owned_by': 'xai'},
            {'id': 'grok-4.6', 'owned_by': 'xai'},
            {'id': 'gpt-6.2-sol', 'owned_by': 'codex'},
            {'id': 'gpt-6.1-terra', 'owned_by': 'codex'},
            {'id': 'gcp-gemini-3.8-flash', 'owned_by': 'vertex'},
        ]
        with mock.patch.object(slots, 'fetch_live_models', return_value=(live_models, '')), \
                mock.patch.object(slots, 'fetch_cooling_models', return_value={}):
            report = slots.list_slots_status(db_path=self.db_file)
        by_id = {s['id']: s for s in report['slots']}
        self.assertEqual(by_id['slot/demoapp-chat']['health'], 'ok')
        self.assertEqual(by_id['slot/demoapp-chat']['fallback_hits_24h'], 1)
        self.assertEqual(by_id['slot/demoapp-chat']['fallback_hits_30m'], 0)
        self.assertEqual(by_id['slot/other-chat']['health'], 'warn')
        self.assertIn('调用方超时/取消', by_id['slot/other-chat']['health_reason'])
        self.assertEqual(by_id['slot/bot-vision']['health'], 'ok')

    def test_fetch_cooling_models_respects_healthy_peer_in_same_provider(self):
        fake_creds = [
            {
                'provider': 'codex', 'disabled': False, 'unavailable': False, 'requires_sign_in': False,
                'cooldowns': [{'scope': 'model', 'model_key': 'gpt-6.2-sol', 'remaining_seconds': 3600, 'http_status': 429, 'reason': 'quota'}],
            },
            {
                'provider': 'codex', 'disabled': False, 'unavailable': False, 'requires_sign_in': False,
                'cooldowns': [],
            },
            {
                'provider': 'claude', 'disabled': False, 'unavailable': False, 'requires_sign_in': False,
                'cooldowns': [{'scope': 'model', 'model_key': 'claude-sonnet-5-5', 'remaining_seconds': 1800, 'http_status': 429, 'reason': 'quota'}],
            },
        ]
        with mock.patch.object(slots.backend, 'credentials', return_value=fake_creds):
            cooling = slots.fetch_cooling_models()
        self.assertNotIn('gpt-6.2-sol', cooling)
        self.assertIn('claude-sonnet-5-5', cooling)

    def test_channel_prefix_stripping_for_dash_prefixes(self):
        self.assertTrue(slots._same_model_target('minimax-m4-highspeed-max', 'trae-ent-minimax-m4-highspeed-max'))
        self.assertFalse(slots._same_model_target('grok-4.7', 'grok-4.6'))


if __name__ == '__main__':
    unittest.main()
