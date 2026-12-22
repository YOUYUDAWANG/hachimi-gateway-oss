import threading
import unittest
from unittest.mock import patch
import server


class DashboardTests(unittest.TestCase):
    def test_refresh_does_not_block_session_or_fresh_reader(self):
        started, release = threading.Event(), threading.Event()

        def build():
            started.set()
            release.wait(3)
            return {'version': 2}

        with patch.object(server, 'CACHE', {'version': 1}), \
                patch.object(server, 'CACHE_AT', server.time.monotonic()), \
                patch.object(server.backend, 'snapshot', build):
            worker = threading.Thread(target=server._raw_snapshot, args=(0,))
            worker.start()
            try:
                self.assertTrue(started.wait(1))
                self.assertTrue(server.LOCK.acquire(timeout=.5))
                server.LOCK.release()
                self.assertEqual(server._raw_snapshot(), {'version': 1})
                server.invalidate()
            finally:
                release.set()
                worker.join(3)
            self.assertEqual(server.CACHE_AT, 0)
            self.assertEqual(server.CACHE, {'version': 1})

    def test_cold_readers_share_one_build_and_get_independent_values(self):
        with patch.object(server, 'CACHE', None), patch.object(server, 'CACHE_AT', 0), \
                patch.object(server.backend, 'snapshot', return_value={'items': []}) as build:
            results = []
            workers = [threading.Thread(target=lambda: results.append(server._raw_snapshot())) for _ in range(8)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(2)
            self.assertEqual(len(results), 8)
            build.assert_called_once()
            results[0]['items'].append(1)
            self.assertEqual(results[1]['items'], [])
