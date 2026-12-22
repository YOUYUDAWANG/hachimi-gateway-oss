"""Regression fixtures for stream coverage and single-flight dashboard counters."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import backend
import server
import test_unified_usage
import unified_usage as usage


class StreamCoverageTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(tmp)
        self.enterContext(patch.object(backend, 'DATA', root))
        self.enterContext(patch.object(backend, 'HISTORY_DB', root / 'usage.sqlite'))
        test_unified_usage._init_usage_db(backend.HISTORY_DB)

    def gateway(self, events):
        with sqlite3.connect(backend.HISTORY_DB) as db:
            db.executemany(
                'INSERT INTO usage_events(timestamp_ms, model, failed) VALUES (?,?,?)',
                events)

    def local(self, events):
        with usage.connect() as db:
            values = [(m, ts, m, failed) for ts, m, failed in events]
            db.executemany('''
                INSERT INTO external_usage_events(event_key, device_id, timestamp_ms,
                day_jst, hour_ms, origin, agent, model, failed, ingested_at_ms)
                VALUES (?, 'test-mac', ?, '2000-01-01', 0, 'test', 'Fixture', ?, ?, 0)
            ''', values)

    def test_failure_is_evaluated_before_limit_without_biasing_pulse(self):
        self.gateway([(ts, 'gpt-5', int(ts == 1)) for ts in range(1, 904)])
        self.local([(1, 'local-failure-model', 1), (904, 'local-success-model', 0)])
        result = usage.unified_stream(filter_mode='failed')
        self.assertEqual(result['total'], 2)
        self.assertFalse(result['coverage']['truncated'])
        self.assertFalse(result['coverage']['counts_are_partial'])
        self.assertEqual(result['pulse']['sample_size'], 200)
        self.assertEqual(result['pulse']['failed'], 0)
        self.assertTrue(all(row['failed'] for row in result['events']))

    def test_search_can_continue_from_empty_slice(self):
        self.gateway([(ts, 'hidden-match' if ts == 2 else 'gpt-5', 0) for ts in range(1, 903)])
        first = usage.unified_stream(q='hidden-match')
        self.assertEqual(first['total'], 0)
        self.assertFalse(first['has_more'])
        self.assertTrue(first['coverage']['truncated'])
        self.assertTrue(first['coverage']['counts_are_partial'])
        next_before = first['coverage']['next_before']
        self.assertTrue(next_before)
        second = usage.unified_stream(q='hidden-match', before=next_before)
        self.assertEqual(second['total'], 1)
        self.assertTrue(second['coverage']['counts_are_partial'])
        self.assertFalse(second['coverage']['truncated'])
        self.assertIsNone(second['coverage']['next_before'])
        self.assertEqual(first['pulse'], second['pulse'])

    def test_cursor_retains_tied_gateway_and_local_rows(self):
        self.gateway([(100, f'fixture-gw-{i}', 0) for i in range(810)])
        self.local([(100, f'fixture-local-{i}', 0) for i in range(5)])
        models = []
        first = usage.unified_stream(page_size=100)
        expected = first['coverage']['next_before']
        for page in range(8):
            result = usage.unified_stream(page=page, page_size=100)
            self.assertEqual(result['total'], 800)
            self.assertEqual(result['coverage']['next_before'], expected)
            models.extend(event['model'] for event in result['events'])
        second = usage.unified_stream(page_size=100, before=expected)
        self.assertEqual(second['total'], 15)
        self.assertIsNone(second['coverage']['next_before'])
        models.extend(event['model'] for event in second['events'])
        self.assertEqual(len(set(models)), 815)
        self.assertIn('fixture-local-4', models)

    def test_gateway_read_error_disclosed(self):
        @contextmanager
        def broken(*args):
            raise sqlite3.OperationalError('synthetic interruption')
            yield
        with patch.object(usage.insights, 'source', broken):
            result = usage.unified_stream(filter_mode='gateway')
        self.assertEqual(result['coverage']['unread_sources'], ['gateway'])
        self.assertTrue(result['coverage']['counts_are_partial'])
        self.assertIsNone(result['pulse']['success_rate'])


class QuotaSingleFlightTests(unittest.TestCase):
    def run_invalidated_build(self, builder, attrs, subject):
        started, release = threading.Event(), threading.Event()

        def build(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(2))
            return {'state': 'old'}

        with patch.object(*builder, side_effect=build), patch.multiple(server, **attrs):
            worker = threading.Thread(target=subject)
            worker.start()
            try:
                self.assertTrue(started.wait(1))
                self.assertTrue(server.LOCK.acquire(timeout=.25))
                server.LOCK.release()
                server.invalidate()
            finally:
                release.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())
            for attr in attrs:
                if attr.endswith('_AT'):
                    self.assertEqual(getattr(server, attr), 0)

    def test_quota_refresh_does_not_hold_session_lock_or_publish_old_state(self):
        self.run_invalidated_build(
            (server.backend, 'quota_snapshot'),
            {'QUOTA_CACHE': None, 'QUOTA_CACHE_AT': 0},
            server._quota_snapshot)

    def test_invalidated_capacity_does_not_publish_old_state(self):
        self.run_invalidated_build(
            (server.quota_capacity, 'build_quota_capacity'),
            {'QUOTA_CAP_CACHE': None, 'QUOTA_CAP_CACHE_AT': 0},
            lambda: server._quota_capacity_snapshot([]))

    def test_capacity_cold_concurrency_builds_once(self):
        callers = 8
        barrier = threading.Barrier(callers + 1)
        release = threading.Event()
        started = threading.Event()
        results = []

        def build(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(2))
            return {'accounts': []}

        def read():
            barrier.wait(2)
            results.append(server._quota_capacity_snapshot([]))

        with patch.object(server.quota_capacity, 'build_quota_capacity', side_effect=build) as builder, \
                patch.multiple(server, QUOTA_CAP_CACHE=None, QUOTA_CAP_CACHE_AT=0):
            workers = [threading.Thread(target=read) for _ in range(callers)]
            for worker in workers:
                worker.start()
            try:
                barrier.wait(2)
                self.assertTrue(started.wait(1))
                self.assertTrue(server.LOCK.acquire(timeout=.25))
                server.LOCK.release()
            finally:
                release.set()
                for worker in workers:
                    worker.join(2)
            self.assertEqual(len(results), callers)
            builder.assert_called_once()
            results[0]['accounts'].append('mutation')
            self.assertTrue(all(result['accounts'] == [] for result in results[1:]))

    def test_capacity_wait_bound_does_not_launch_second_builder(self):
        with patch.object(server, 'QUOTA_BUILD_WAIT_SECONDS', 0), \
                patch.object(server.quota_capacity, 'build_quota_capacity') as build, \
                patch.multiple(server, QUOTA_CAP_CACHE=None, QUOTA_CAP_CACHE_AT=0), \
                server.QUOTA_CAP_BUILD:
            with self.assertRaises(TimeoutError):
                server._quota_capacity_snapshot([])
            build.assert_not_called()
