"""Days, hours and window starts follow the machine's timezone, not a fixed one."""
import datetime as dt
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import backend
import quota_status
import test_unified_usage
import unified_usage as usage


def utc_ms(*parts):
    return int(dt.datetime(*parts, tzinfo=dt.timezone.utc).timestamp() * 1000)


class TimezoneTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(backend, 'DATA', root))
        self.enterContext(patch.object(backend, 'HISTORY_DB', root / 'usage.sqlite'))
        self.enterContext(patch.dict(os.environ))
        self.addCleanup(time.tzset)
        test_unified_usage._init_usage_db(backend.HISTORY_DB)

    def zone(self, name):
        os.environ['TZ'] = name
        time.tzset()
        usage.HEATMAP_CACHE.clear()
        usage.UNIFIED_CACHE.clear()

    def test_day_and_hour_follow_the_machine(self):
        # 15:30 UTC is 23:30 the same day in Shanghai, already 00:30 the next day in Tokyo.
        at, now = utc_ms(2026, 12, 20, 15, 30), utc_ms(2026, 12, 21, 3)
        with sqlite3.connect(backend.HISTORY_DB) as db:
            db.execute("INSERT INTO usage_events(timestamp_ms, model, input_tokens) VALUES (?, 'gpt-5', 100)", (at,))
        with usage.connect() as db:
            # Older versions stored the Tokyo day; it must not leak into results.
            db.execute('''INSERT INTO external_usage_events(event_key, device_id, timestamp_ms, day_jst, hour_ms,
                          origin, agent, model, input_tokens, total_tokens, ingested_at_ms)
                          VALUES ('k', 'mac', ?, '2026-12-21', 0, 'test', 'Fixture', 'gpt-5', 10, 10, 0)''', (at,))
        for name, day, hour in (('Asia/Shanghai', '2026-12-20', 23), ('Asia/Tokyo', '2026-12-21', 0),
                                ('America/New_York', '2026-12-20', 10)):
            with self.subTest(name), patch.object(usage.time, 'time', return_value=now / 1000):
                self.zone(name)
                result = usage.unified_summary('7d', 'all')
                self.assertEqual([(s['bucket'], s['tokens']) for s in result['series'] if s['tokens']], [(day, 110)])
                self.assertEqual({d['date']: d['tokens'] for d in result['heatmap']['days'] if d['tokens']}, {day: 110})
                self.assertEqual([h['hour'] for h in result['hourly_rhythm'] if h['tokens']], [hour])

    def test_windows_start_at_local_midnight_across_dst(self):
        for name, now, today, week in (
            ('Asia/Shanghai', utc_ms(2026, 12, 21, 3), utc_ms(2026, 12, 20, 16), utc_ms(2026, 12, 14, 16)),
            # New York leaves daylight saving on 2026-11-01, inside this window.
            ('America/New_York', utc_ms(2026, 11, 3, 12), utc_ms(2026, 11, 3, 5), utc_ms(2026, 10, 28, 4)),
        ):
            with self.subTest(name):
                self.zone(name)
                self.assertEqual(usage._window_bounds('today', now)[0], today)
                self.assertEqual(usage._window_bounds('7d', now)[0], week)

    def test_reported_name(self):
        self.zone('Asia/Shanghai')
        self.assertEqual(quota_status.local_timezone(), 'Asia/Shanghai')
        self.zone('CST-8')
        self.assertEqual(quota_status.local_timezone(), '+0800')


if __name__ == '__main__':
    unittest.main()
