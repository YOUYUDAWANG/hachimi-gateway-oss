"""Synthetic U1–U4: use exact usage selection for all dashboard sections."""
from contextlib import closing
import sqlite3
import time
import unittest

import backend
import test_unified_usage as fixtures
import unified_usage as uu


class AuditUsageFilters(unittest.TestCase):
    setUp = fixtures.UnifiedUsageTests.setUp
    tearDown = fixtures.UnifiedUsageTests.tearDown

    def seed(self, device, rows):
        uu.ingest_batch({"device_id": device, "events": rows})

    def event(self, key, ts, **kwargs):
        return dict(dict(event_key=key, timestamp_ms=ts, origin="custom_local",
                         agent="AuditTool", model="gpt-test", provider="chatgpt",
                         task_purpose="audit-project", input_tokens=10, session_id="mixed"), **kwargs)

    def test_period_session_dedup_and_heatmap_share_selection(self):
        now = int(time.time() * 1000)
        variants = [{"served_model": "claude-test"}, {"provider": "claude"},
                    {"task_purpose": "other"}, {"agent": "OtherTool"}]
        for period, ts in enumerate((now - 3600_000, now - 90_000_000)):
            self.seed("audit", [self.event(f"pick{period}", ts, model="requested-alias", served_model="gpt-test"),
                                self.event(f"dedup{period}", ts - 1, input_tokens=15),
                                self.event(f"wrongdedup{period}", ts - 2, input_tokens=99, provider="claude")]
                      + [self.event(f"other{period}.{i}", ts - 10 - i, input_tokens=1000, **variant)
                         for i, variant in enumerate(variants)])
            self.seed("other-device", [self.event(f"device{period}", ts, input_tokens=5000)])
        with uu.connect() as db:
            db.execute("UPDATE external_usage_events SET dedup_reason='gateway' WHERE input_tokens IN (15,99)")
            db.commit()
        # Distinct filters must not reuse the first heatmap entry.
        unfiltered = uu.unified_summary("1d", "device:audit")
        self.assertGreater(sum(day["tokens"] for day in unfiltered["heatmap"]["days"]), 20)
        filtered = uu.unified_summary("1d", "device:audit", provider="chatgpt",
                                      model="gpt-test", agent="AuditTool", project="audit-project")
        self.assertEqual(filtered["summary"]["tokens"], 10)
        self.assertEqual((filtered["summary"]["deduped_requests"], filtered["summary"]["deduped_tokens"]), (1, 15))
        self.assertEqual(filtered["comparison"]["prev_tokens"], 10)
        self.assertEqual(filtered["comparison"]["tokens_delta_pct"], 0)
        self.assertEqual(sum(day["tokens"] for day in filtered["heatmap"]["days"]), 20)
        self.assertEqual([(s["model"], s["tokens"], s["requests"]) for s in filtered["sessions"]],
                         [("gpt-test", 10, 1)])

    def test_gateway_period_uses_effective_model_tool_and_project(self):
        now = int(time.time() * 1000)
        with closing(sqlite3.connect(backend.HISTORY_DB)) as db, db:
            db.execute("ALTER TABLE usage_events ADD COLUMN path TEXT")
            db.execute("ALTER TABLE usage_events ADD COLUMN user_agent TEXT")
            for ts in (now - 3600_000, now - 90_000_000):
                for provider, model, app, purpose, tokens in (
                    ("codex", "gpt-test", "AuditTool", "auditproject", 10),
                    ("claude", "gpt-test", "AuditTool", "auditproject", 100),
                    ("codex", "claude-test", "AuditTool", "auditproject", 100),
                    ("codex", "gpt-test", "OtherTool", "auditproject", 100),
                    ("codex", "gpt-test", "AuditTool", "otherproject", 100),
                ):
                    db.execute(
                        "INSERT INTO usage_events(timestamp_ms,provider,model,resolved_model,input_tokens,total_tokens,path,user_agent) "
                        "VALUES(?,?,?,?,?,?,'/v1/chat/completions',?)",
                        (ts, provider, "requested-alias", model, tokens, tokens, f"hg-tag:{app}:{purpose}"),
                    )
        filtered = uu.unified_summary("1d", "gateway", provider="chatgpt", model="gpt-test",
                                      agent="AuditTool", project="auditproject")
        self.assertEqual(filtered["summary"]["tokens"], 10)
        self.assertEqual(filtered["comparison"]["prev_tokens"], 10)
        self.assertEqual(filtered["comparison"]["prev_requests"], 1)
        self.assertEqual(sum(day["tokens"] for day in filtered["heatmap"]["days"]), 20)

    def test_matrix_exceeds_sankey_limit_and_includes_no_token_calls(self):
        now = int(time.time() * 1000)
        self.seed("audit", [self.event(f"flow{i}", now - 10 - i, agent=f"Tool {i}",
                                      input_tokens=100 + i, session_id="") for i in range(31)])
        with uu.connect() as db:
            db.execute("UPDATE external_usage_events SET input_tokens=0, failed=1 WHERE input_tokens=100")
            db.commit()
        data = uu.unified_summary("1d", "local")
        self.assertEqual(len(data["flows"]), 24)
        self.assertEqual(len(data["matrix_flows"]), 31)
        coverage = data["matrix_coverage"]
        self.assertTrue(coverage["complete"])
        self.assertEqual(coverage["shown_edges"], 31)
        self.assertEqual(coverage["shown_requests"], data["summary"]["requests"])
        self.assertEqual(coverage["shown_tokens"], data["summary"]["tokens"])
        self.assertEqual((data["matrix_flows"][-1]["tokens"], data["matrix_flows"][-1]["requests"]), (0, 1))

    def test_matrix_reports_boundary_instead_of_implying_complete_coverage(self):
        now = int(time.time() * 1000)
        for start in (0, 300):
            self.seed("audit", [self.event(f"many{i}", now - 1000 - i, agent=f"Audit {i}",
                                          input_tokens=10, session_id="") for i in range(start, start+300)])
        data = uu.unified_summary("1d", "local")
        coverage = data["matrix_coverage"]
        self.assertFalse(coverage["complete"])
        self.assertEqual(len(data["matrix_flows"]), 512)
        self.assertEqual((coverage["shown_edges"], coverage["total_edges"]), (512, 600))
        self.assertEqual((coverage["shown_requests"], coverage["total_requests"]), (512, 600))
        self.assertEqual((coverage["shown_tokens"], coverage["total_tokens"]), (5120, 6000))
