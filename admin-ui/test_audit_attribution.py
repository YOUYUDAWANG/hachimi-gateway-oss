"""Regression tests for shared gateway accounting and Magpie replay attribution."""
import sqlite3
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import backend
import insights
import unified_usage as usage
from test_unified_usage import _init_usage_db


class AttributionAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        root = Path(tmp)
        self.enterContext(mock.patch.object(backend, "DATA", root))
        self.enterContext(mock.patch.object(backend, "HISTORY_DB", root / "usage.sqlite"))
        _init_usage_db(backend.HISTORY_DB)
        self.addCleanup(insights.invalidate_cache)
        self.addCleanup(usage.invalidate_cache)
        insights.invalidate_cache()
        usage.invalidate_cache()
        self.ts = int(time.time()) * 1000 - 5000

    def ingest(self, *events):
        return usage.ingest_batch({"device_id": "fixture", "events": list(events)})

    def magpie_events(self):
        common = dict(origin="magpie_session", agent="Claude Code", provider="local",
                      model="claude-opus-5-6", session_id="fixture", input_tokens=47,
                      output_tokens=31, cache_read_tokens=5, cache_write_tokens=3)
        cli = dict(common, timestamp_ms=self.ts, request_id="id-cli")
        first = dict(common, timestamp_ms=self.ts + 111)
        other = dict(common, timestamp_ms=self.ts + 222, cost_usd=1.25)
        return cli, first, other

    def test_paired_alias_survives_reconnections_and_never_consumes_a_second_event(self):
        cli, first, other = self.magpie_events()
        for order in ((cli, first), (first, cli)):
            with usage.connect() as db:
                db.execute("DELETE FROM external_usage_events")
            for event in order + order + (other, other) + order:
                self.ingest(event)  # one independent connection/transaction per event
            with usage.connect(readonly=True) as db:
                kept = db.execute("""SELECT timestamp_ms, request_id, cost_usd FROM external_usage_events
                                     ORDER BY timestamp_ms""").fetchall()
                self.assertEqual(len(kept), 2)
                self.assertEqual(tuple(kept[1]), (other["timestamp_ms"], "", 1.25))
                self.assertEqual(kept[0]["request_id"], "id-cli")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM source_twin_pairs").fetchone()[0], 1)

    def test_ambiguous_twins_preserve_events_in_batch_and_across_ingests(self):
        cli, first, other = self.magpie_events()
        for batches in (((cli, first, other),), ((first, other), (cli,))):
            with usage.connect() as db:
                db.execute("DELETE FROM external_usage_events")
            for batch in batches + batches:
                self.ingest(*batch)
            with usage.connect(readonly=True) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM external_usage_events").fetchone()[0], 3)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM source_twin_pairs").fetchone()[0], 0)

    def test_existing_database_adds_pair_table_without_rewriting_historical_events(self):
        cli, first, other = self.magpie_events()
        # Old deployment schema, then an existing real (unpaired) row.
        with mock.patch.object(usage, "_merge_source_twin", return_value=False):
            self.ingest(cli, first, other)
        with usage.connect() as db:
            db.execute("DROP TABLE source_twin_pairs")
            before = db.execute("SELECT * FROM external_usage_events ORDER BY event_key").fetchall()
        self.ingest(cli, first, other)
        with usage.connect(readonly=True) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM source_twin_pairs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT * FROM external_usage_events ORDER BY event_key").fetchall(), before)

    def test_attribution_is_bounded_by_provider_and_model_and_conserves_cost(self):
        with sqlite3.connect(backend.HISTORY_DB) as db:
            db.execute("""INSERT INTO model_prices(model,prompt_per_1m,completion_per_1m)
                          VALUES ('gpt-6-astra', 1000, 2000)""")
            for n, provider, model, tok in (
                (1, "codex", "gpt-6-astra", 100),
                (2, "codex", "gpt-6-astra", 100),
                (3, "codex", "gpt-6.2-sol", 1000),
                (4, "vertex", "gemini-3.8-flash", 1200),
            ):
                db.execute("""INSERT INTO usage_events(event_hash,timestamp_ms,provider,model,api_key_hash,
                              normalized_uncached_input_tokens,normalized_total_input_tokens,
                              output_tokens,total_tokens,failed) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                           (str(n), self.ts, provider, model, "41a2d52a6101deadbeef",
                            tok-1,tok-1,1,tok,n == 1))
        baseline = usage.unified_summary("7d", "gateway")
        hint = dict(origin="app_breakdown", timestamp_ms=self.ts, task_purpose="synthetic")
        self.ingest(dict(hint, event_key="a", agent="A", model="gpt-6-astra", input_tokens=5000, cost_usd=45),
                    dict(hint, event_key="b", agent="B", model="gpt-6-astra", input_tokens=5000, cost_usd=99),
                    dict(hint, event_key="c", agent="C", model="gemini-3.2-pro", input_tokens=8000),
                    dict(hint, event_key="d", agent="D", model="grok-4.8", input_tokens=9000))
        after = usage.unified_summary("7d", "gateway", refresh=True)
        self.assertEqual(after["summary"], baseline["summary"])
        agents = {r["label"]: r for r in after["agents"]}
        for label in ("A", "B"):
            self.assertEqual(agents[label]["estimated_attribution_tokens"], 100)
            self.assertEqual(agents[label]["requests"], 1)
            self.assertEqual(agents[label]["tokens"], 100)
        self.assertNotIn("C", agents)
        self.assertNotIn("D", agents)
        for rows in (after["agents"], after["flows"]):
            self.assertEqual(sum(r["tokens"] for r in rows), 2400)
            self.assertEqual(sum(r["requests"] for r in rows), 4)
        self.assertAlmostEqual(sum(r["estimated_usd"] or 0 for r in after["agents"]),
                               after["summary"]["estimated_usd"], places=4)
        self.assertAlmostEqual(sum(r["cost_usd"] for r in after["flows"]),
                               after["summary"]["estimated_usd"], places=4)
        for metric in ("uncached_input", "input", "output", "net_tokens", "failed", "priced_requests"):
            self.assertEqual(sum(r[metric] for r in after["agents"]), after["summary"][metric])
        self.assertNotIn("B", {r["label"] for r in usage.unified_summary("7d", "gateway", "vertex")["agents"]})


if __name__ == "__main__":
    unittest.main()
