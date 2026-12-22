"""Tests for unified cross-platform token usage ingest, dedup, and Magpie-style analytics."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import datetime
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend
import insights
import unified_usage


def _init_usage_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_hash TEXT UNIQUE,
            timestamp_ms INTEGER NOT NULL,
            provider TEXT,
            model TEXT NOT NULL,
            resolved_model TEXT,
            api_key_hash TEXT,
            auth_index TEXT,
            auth_file_snapshot TEXT,
            auth_label_snapshot TEXT,
            normalized_uncached_input_tokens INTEGER,
            normalized_total_input_tokens INTEGER,
            normalized_cache_read_tokens INTEGER,
            normalized_cache_creation_tokens INTEGER,
            input_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            reasoning_tokens INTEGER DEFAULT 0,
            cached_tokens INTEGER DEFAULT 0,
            cache_read_tokens INTEGER DEFAULT 0,
            cache_creation_tokens INTEGER DEFAULT 0,
            total_tokens INTEGER DEFAULT 0,
            latency_ms INTEGER,
            ttft_ms INTEGER,
            failed INTEGER DEFAULT 0
        );
        CREATE TABLE model_prices (
            model TEXT PRIMARY KEY,
            prompt_per_1m REAL NOT NULL,
            completion_per_1m REAL NOT NULL,
            cache_per_1m REAL NOT NULL DEFAULT 0,
            cache_read_per_1m REAL NOT NULL DEFAULT 0,
            cache_creation_per_1m REAL NOT NULL DEFAULT 0,
            prompt_configured INTEGER NOT NULL DEFAULT 1,
            completion_configured INTEGER NOT NULL DEFAULT 1,
            cache_read_configured INTEGER NOT NULL DEFAULT 1,
            cache_creation_configured INTEGER NOT NULL DEFAULT 1,
            updated_at_ms INTEGER NOT NULL DEFAULT 0
        );
    """)
    conn.commit()
    conn.close()


class UnifiedUsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_data = backend.DATA
        self.orig_history = backend.HISTORY_DB
        backend.DATA = self.root
        backend.HISTORY_DB = self.root / "usage.sqlite"
        _init_usage_db(backend.HISTORY_DB)
        insights.invalidate_cache()
        unified_usage.invalidate_cache()
        unified_usage._LIVE_ACTIVE_STREAMS.clear()

    def tearDown(self):
        backend.DATA = self.orig_data
        backend.HISTORY_DB = self.orig_history
        insights.invalidate_cache()
        unified_usage.invalidate_cache()
        unified_usage._LIVE_ACTIVE_STREAMS.clear()
        self.tmp.cleanup()

    def test_ingest_idempotent_and_dedup_against_hg_gateway(self):
        now = int(time.time() * 1000)
        # Seed one HG gateway call + price
        conn = sqlite3.connect(backend.HISTORY_DB)
        conn.execute(
            "INSERT INTO model_prices(model, prompt_per_1m, completion_per_1m, cache_read_per_1m, cache_creation_per_1m) VALUES (?,?,?,?,?)",
            ("gpt-6-astra", 2.0, 10.0, 0.2, 0.0),
        )
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash,
                auth_label_snapshot, normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, output_tokens, total_tokens, latency_ms, ttft_ms, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("hg1", now - 30_000, "codex", "gpt-6-astra", "gpt-6-astra", "keyhash1",
             "codex-acc@example.com", 1000, 1000, 5000, 400, 1400, 5000, 1000, 0),
        )
        conn.commit()
        conn.close()

        batch = {
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "magpie_version": "0.1.4709",
            "collectors": ["magpie"],
            "events": [
                # 1. Pure local direct call (Antigravity CLI)
                {
                    "timestamp_ms": now - 60_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "local",
                    "model": "gemini-4-neon",
                    "input_tokens": 10000,
                    "output_tokens": 1200,
                    "cache_read_tokens": 80000,
                    "cost_usd": 0.08,
                    "duration_ms": 11000,
                    "ttft_ms": 3000,
                    "session_id": "sess-1",
                },
                # 2. Explicit HG provider call -> must dedup
                {
                    "timestamp_ms": now - 45_000,
                    "origin": "magpie_gateway",
                    "agent": "codex",
                    "provider": "cpa",
                    "model": "cpa/gpt-6-astra",
                    "input_tokens": 1000,
                    "output_tokens": 400,
                    "cost_usd": 0.01,
                    "session_id": "sess-2",
                },
                # 3. Local session that actually hit HG (fuzzy match within 15s + same model + same output) -> must dedup
                {
                    "timestamp_ms": now - 28_000,
                    "origin": "magpie_session",
                    "agent": "codex",
                    "provider": "local",
                    "model": "gpt-6-astra",
                    "input_tokens": 1020,
                    "output_tokens": 400,
                    "session_id": "sess-3",
                },
            ],
        }
        r1 = unified_usage.ingest_batch(batch)
        self.assertEqual(r1["inserted"], 3)
        self.assertEqual(r1["deduped_against_hg"], 2)

        # Second identical push must be 100% idempotent
        r2 = unified_usage.ingest_batch(batch)
        self.assertEqual(r2["inserted"], 0)
        self.assertEqual(r2["skipped_existing"], 3)

        # Unified summary should have exactly 2 non-duplicate calls: 1 HG gateway (codex->ChatGPT) + 1 local Antigravity
        # Magpie-aligned AllTokens: HG (1000+400+5000=6400) + local (10000+1200+80000=91200) = 97600
        u = unified_usage.unified_summary("7d", "all")
        self.assertEqual(u["summary"]["requests"], 2)
        self.assertEqual(u["summary"]["tokens"], 6400 + 91200)
        self.assertEqual(u["summary"]["net_tokens"], 1400 + 11200)
        self.assertEqual(u["summary"]["total_with_cache"], 6400 + 91200)
        self.assertEqual(u["summary"]["deduped_requests"], 2)
        self.assertEqual(len(u["devices"]), 2)
        self.assertEqual(len(u["sessions"]), 1)
        self.assertEqual(u["sessions"][0]["session_id"], "sess-1")
        # Speed check: 1200 tok / 8s = 150 tok/s for agy; 400 / 4s = 100 tok/s for hg -> 1600 / 12s = 133.3 tok/s
        self.assertAlmostEqual(u["summary"]["tok_per_sec"], 133.3, places=1)
        # Provider unwrapping: HG codex -> ChatGPT, local agy -> Antigravity (no 'HG 网关' provider!)
        prov_ids = {p["id"]: p["label"] for p in u["providers"]}
        self.assertEqual(prov_ids, {"chatgpt": "ChatGPT", "antigravity": "Antigravity"})
        self.assertTrue(len(u["flows"]) == 2)
        self.assertEqual(len(u["hourly_rhythm"]), 24)
        self.assertGreaterEqual(len(u["heatmap"]["days"]), 91)
        # Provider filter drill-down
        u_gpt = unified_usage.unified_summary("7d", "all", provider="chatgpt")
        self.assertEqual(u_gpt["summary"]["requests"], 1)
        self.assertEqual(u_gpt["providers"][0]["label"], "ChatGPT")

        # Scoped views
        u_gw = unified_usage.unified_summary("7d", "gateway")
        self.assertEqual(u_gw["summary"]["requests"], 1)
        u_local = unified_usage.unified_summary("7d", "local")
        self.assertEqual(u_local["summary"]["requests"], 1)
        u_dev = unified_usage.unified_summary("7d", "device:mbp")
        self.assertEqual(u_dev["summary"]["requests"], 1)

    def test_grok_bot_calls_on_cursor_account_get_their_own_agent(self):
        now = int(time.time() * 1000)
        def ev(i, model):
            return {"timestamp_ms": now - 60_000 + i, "origin": "magpie_session", "agent": "cursor",
                    "provider": "cursor", "model": model, "input_tokens": 100 + i, "output_tokens": 10,
                    "session_id": f"s-{i}"}
        unified_usage.ingest_batch({"device_id": "mbp", "display_name": "MacBook Pro", "platform": "macos",
                                    "collectors": ["magpie"],
                                    "events": [ev(1, "grok-bot-default"), ev(2, "grok-bot-cua"), ev(3, "grok-4.7-high")]})
        unified_usage.invalidate_cache()
        agents = {a["label"]: a["requests"] for a in unified_usage.unified_summary("24h")["agents"]}
        self.assertEqual(agents.get("Grok Bot"), 2)
        self.assertEqual(agents.get("Cursor CLI"), 1)

    def test_account_normalization_merges_proxy_and_direct_same_email(self):
        k1, l1 = unified_usage.normalize_account("codex-abcd1234-DemoUser@example.org-plus.json", "chatgpt", "ChatGPT", "proxy")
        k2, l2 = unified_usage.normalize_account("demouser@example.org · Team · 1234abcd", "chatgpt", "ChatGPT", "direct")
        self.assertEqual(k1, k2)
        self.assertEqual(l1, "demouser@example.org")
        self.assertEqual(l2, "demouser@example.org")

    def test_same_request_from_both_magpie_readers_counts_once(self):
        now = int(time.time()) * 1000 - 60000
        base = dict(origin="magpie_session", agent="Claude Code", provider="local", model="claude-opus-5-6",
                    session_id="s1", input_tokens=2, output_tokens=300, cache_read_tokens=9000, cache_write_tokens=10)
        http = dict(base, timestamp_ms=now + 292)
        cli = dict(base, timestamp_ms=now, request_id="req_1", account="me@example.org")
        for order in ([http, cli], [cli, http]):
            with unified_usage.connect(readonly=False) as db:
                db.execute("DELETE FROM external_usage_events")
            for ev in order + order:
                unified_usage.ingest_batch({"device_id": "mac", "events": [ev]})
            with unified_usage.connect() as db:
                rows = [tuple(r) for r in db.execute("SELECT request_id, account FROM external_usage_events")]
            self.assertEqual(rows, [("req_1", "me@example.org")])

        distinct = [
            dict(cli, request_id="req_2"),                                  # another real request, same second
            dict(http, session_id="s2"), dict(http, output_tokens=301),     # other session / other usage
            dict(http, timestamp_ms=now + 1292),                            # next second
        ]
        unified_usage.ingest_batch({"device_id": "mac", "events": distinct})
        with unified_usage.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM external_usage_events").fetchone()[0], 5)

    def test_mark_source_twins_is_reversible(self):
        import subprocess
        script = Path(__file__).resolve().parents[1] / "scripts" / "mark-source-twins.py"
        now = int(time.time()) * 1000 - 60000
        base = dict(origin="magpie_session", agent="Claude Desktop", provider="local", model="claude-opus-5-6",
                    session_id="s1", output_tokens=300, cost_usd=1.5)
        events = [dict(base, timestamp_ms=now + 5, account="me@example.org"),
                  dict(base, timestamp_ms=now, request_id="r"), dict(base, timestamp_ms=now + 3005)]
        with mock.patch.object(unified_usage, "_merge_source_twin", return_value=False):
            unified_usage.ingest_batch({"device_id": "mac", "events": events})
        def run(*args):
            subprocess.run([sys.executable, str(script), "--db", str(unified_usage.db_path()), *args],
                           check=True, capture_output=True)
            with unified_usage.connect() as db:
                return [tuple(r) for r in db.execute(
                    "SELECT COALESCE(request_id,''), COALESCE(account,'') FROM external_usage_events "
                    "WHERE dedup_reason='' ORDER BY timestamp_ms")]
        self.assertEqual(len(run()), 3)
        self.assertEqual(run("--apply"), [("r", "me@example.org"), ("", "")])
        self.assertEqual(len(run("--undo")), 3)

    def test_ingest_token_generation_and_verification(self):
        tok = unified_usage.ensure_ingest_token()
        self.assertTrue(len(tok) >= 32)
        self.assertTrue(unified_usage.verify_ingest_token(f"Bearer {tok}"))
        self.assertFalse(unified_usage.verify_ingest_token("Bearer wrong"))
        self.assertFalse(unified_usage.verify_ingest_token(""))

    def test_app_breakdown_decomposes_shared_keys_without_double_counting(self):
        now = int(time.time() * 1000)
        conn = sqlite3.connect(backend.HISTORY_DB)
        # Seed 2 HG gateway calls: 1 on mercari key (cccccccccccc), 1 on shared OCI key (111111111111)
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash,
                auth_label_snapshot, normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, output_tokens, total_tokens, latency_ms, ttft_ms, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("hg_merc", now - 20_000, "xai", "grok-4.2", "grok-4.2", "ccccccccccccdeadbeef",
             "xai-key", 1000, 1000, 0, 500, 1500, 2000, 400, 0),
        )
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash,
                auth_label_snapshot, normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, output_tokens, total_tokens, latency_ms, ttft_ms, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("hg_shared", now - 15_000, "codex", "gpt-6-astra", "gpt-6-astra", "111111111111deadbeef",
             "codex-acc@example.com", 4000, 4000, 0, 1000, 5000, 3000, 500, 0),
        )
        conn.commit()
        conn.close()

        # Ingest OCI app_breakdown events (DemoApp + Alice + External classmate share)
        res = unified_usage.ingest_batch({
            "device_id": "oci-apps",
            "display_name": "OCI 业务系统",
            "platform": "service",
            "events": [
                {
                    "event_key": "demoapp:mc:1",
                    "timestamp_ms": now - 14_000,
                    "origin": "app_breakdown",
                    "agent": "应用甲",
                    "task_purpose": "曲绘文案与构图",
                    "model": "gpt-6-astra",
                    "input_tokens": 2000,
                    "output_tokens": 500,
                },
                {
                    "event_key": "alice:sess:s1",
                    "timestamp_ms": now - 13_000,
                    "origin": "app_breakdown",
                    "agent": "应用乙",
                    "task_purpose": "QQ 群聊",
                    "model": "gpt-6-astra",
                    "input_tokens": 800,
                    "output_tokens": 200,
                },
                {
                    "event_key": "sub2api:log:99",
                    "timestamp_ms": now - 12_000,
                    "origin": "app_breakdown",
                    "agent": "外部分享 · 肥",
                    "task_purpose": "同学共享配额",
                    "model": "gpt-6-astra",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                },
            ],
        })
        self.assertEqual(res["deduped_against_hg"], 0)

        # Upsert updated Alice session (same event_key, larger token count) -> must replace in-place, not duplicate!
        unified_usage.ingest_batch({
            "device_id": "oci-apps",
            "display_name": "OCI 业务系统",
            "platform": "service",
            "events": [{
                "event_key": "alice:sess:s1",
                "timestamp_ms": now - 10_000,
                "origin": "app_breakdown",
                "agent": "应用乙",
                "task_purpose": "QQ 群聊",
                "model": "gpt-6-astra",
                "input_tokens": 1200,
                "output_tokens": 300,
            }],
        })

        u = unified_usage.unified_summary("7d", "all")
        # Summary totals MUST equal only the 2 HG calls (1500 + 5000 = 6500), ZERO double-counting!
        self.assertEqual(u["summary"]["tokens"], 6500)
        self.assertEqual(u["summary"]["requests"], 2)
        self.assertEqual(u["summary"]["deduped_requests"], 0)

        by_label = {a["label"]: a for a in u["agents"]}
        self.assertIn("电商系统", by_label)
        self.assertEqual(by_label["电商系统"]["tokens"], 1500)
        self.assertEqual(by_label["电商系统"]["sub_tasks"][0]["label"], "选品调研与比价")

        self.assertIn("应用甲", by_label)
        # 5,500 telemetry tokens are estimates within the 5,000 shared HG budget.
        self.assertEqual(by_label["应用甲"]["tokens"], 2273)
        self.assertEqual(by_label["应用甲"]["estimated_attribution_tokens"], 2273)
        self.assertEqual(by_label["应用甲"]["sub_tasks"][0]["label"], "曲绘文案与构图")

        self.assertIn("应用乙", by_label)
        self.assertEqual(by_label["应用乙"]["tokens"], 1363)  # updated hint 1500; budget-capped share
        self.assertEqual(by_label["应用乙"]["sub_tasks"][0]["label"], "QQ 群聊")

        self.assertIn("外部分享 · 肥", by_label)
        self.assertTrue(by_label["外部分享 · 肥"]["is_external"])
        self.assertEqual(by_label["外部分享 · 肥"]["tokens"], 1364)
        self.assertNotIn("sub_tasks", by_label["外部分享 · 肥"])
        for rows in (u["agents"], u["flows"]):
            self.assertEqual(sum(r["tokens"] for r in rows), 6500)
            self.assertEqual(sum(r["requests"] for r in rows), 2)

        # Real-time unified stream: merges HG gateway + local non-deduped events, enriches shared key via app_breakdown
        st = unified_usage.unified_stream(page=0, page_size=20)
        self.assertEqual(st["total"], 2)
        self.assertEqual(st["pulse"]["sample_size"], 2)
        agents_in_stream = {e["agent"] for e in st["events"]}
        self.assertIn("电商系统", agents_in_stream)
        self.assertTrue(any(a in agents_in_stream for a in ("应用甲", "应用乙", "外部分享 · 肥")))

    def test_auto_price_patrol_infers_new_models_and_preserves_manual_locks(self):
        import prices
        now = int(time.time() * 1000)
        conn = sqlite3.connect(backend.HISTORY_DB)
        for idx, m in enumerate(("gpt-6.2-sol", "gemini-4-argon-low", "grok-4.7-build-fast", "gemini-4-neon")):
            conn.execute(
                "INSERT INTO usage_events(event_hash, timestamp_ms, provider, model, resolved_model, input_tokens, output_tokens, total_tokens) VALUES (?,?,?,?,?,?,?,?)",
                (f"evp{idx}", now - 10_000, "codex", m, m, 1000, 200, 1200),
            )
        conn.commit()
        conn.close()

        # Lock one manual price; auto patrol must NOT overwrite it
        prices.save_price({"model": "gpt-6.2-sol", "prompt_per_1m": 9.99, "completion_per_1m": 39.99})
        res = prices.auto_sync_if_due(interval_seconds=43200, fetcher=lambda _u: {})
        self.assertIsNotNone(res)
        self.assertGreaterEqual(res["inferred"], 3)

        by_m = {r["model"]: r for r in prices.list_prices()["prices"]}
        self.assertEqual(by_m["gpt-6.2-sol"]["prompt_per_1m"], 9.99)
        self.assertEqual(by_m["gpt-6.2-sol"]["source"], "manual")
        self.assertEqual(by_m["gemini-4-argon-low"]["source"], "auto_inferred")
        self.assertEqual(by_m["grok-4.7-build-fast"]["source"], "auto_inferred")
        self.assertEqual(by_m["gemini-4-neon"]["source"], "auto_inferred")

    def test_dedicated_keys_realtime_purpose_and_lagged_breakdown_no_double_count(self):
        from read_remote import opaque
        now = int(time.time() * 1000)
        hk_hash = "222222222222aaaa"
        nr_hash = "333333333333bbbb"
        old_hash = "111111111111cccc"
        with backend.preferences_db() as pdb:
            pdb.execute("INSERT OR REPLACE INTO aliases (id, name) VALUES (?, ?)", (opaque("app:" + hk_hash), "应用甲"))
            pdb.execute("INSERT OR REPLACE INTO aliases (id, name) VALUES (?, ?)", (opaque("app:" + nr_hash), "应用丙"))
            pdb.execute("INSERT OR REPLACE INTO aliases (id, name) VALUES (?, ?)", (opaque("app:" + old_hash), "历史共享Key · 321fe4"))

        conn = sqlite3.connect(backend.HISTORY_DB)
        # Ensure path column exists for fallback purpose test
        cols = {r[1] for r in conn.execute("PRAGMA table_info(usage_events)")}
        if "path" not in cols:
            conn.execute("ALTER TABLE usage_events ADD COLUMN path TEXT")
        # 1) Dedicated DemoApp image call that takes 71s (breakdown logged 71s after start!)
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash, path,
                auth_label_snapshot, normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, output_tokens, total_tokens, latency_ms, ttft_ms, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("hk_img_1", now - 120_000, "codex", "gpt-image-2.6", "gpt-image-2.6", hk_hash, "/v1/images/generations",
             "acc@example.com", 2600, 2600, 0, 1287, 3887, 71000, 70000, 0),
        )
        # 2) Dedicated DemoApp3 call (no app_breakdown needed -> 0ms instant identity + purpose)
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash, path,
                auth_label_snapshot, normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, output_tokens, total_tokens, latency_ms, ttft_ms, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("nr_1", now - 30_000, "vertex", "gemini-3.8-flash", "gemini-3.8-flash", nr_hash, "/v1/chat/completions",
             "vertex-sa", 3000, 3000, 0, 200, 3200, 4500, 4000, 0),
        )
        # 3) Legacy shared key call from before migration
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash, path,
                auth_label_snapshot, normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, output_tokens, total_tokens, latency_ms, ttft_ms, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("old_hk_1", now - 300_000, "codex", "gpt-6.2-sol", "gpt-6.2-sol", old_hash, "/v1/chat/completions",
             "acc@example.com", 4000, 4000, 0, 500, 4500, 3000, 700, 0),
        )
        conn.commit()
        conn.close()

        # Ingest DemoApp breakdowns: one lagged +71s for dedicated key, one for legacy shared call
        unified_usage.ingest_batch({
            "device_id": "oci-apps",
            "display_name": "OCI 业务系统",
            "platform": "service",
            "events": [
                {
                    "event_key": "demoapp:mc:9001",
                    "timestamp_ms": now - 49_000,  # +71s after hk_img_1!
                    "origin": "app_breakdown",
                    "agent": "应用甲",
                    "task_purpose": "曲绘生图",
                    "model": "gpt-image-2.6",
                    "input_tokens": 2600,
                    "output_tokens": 1287,
                },
                {
                    "event_key": "demoapp:mc:9000",
                    "timestamp_ms": now - 297_000,
                    "origin": "app_breakdown",
                    "agent": "应用甲",
                    "task_purpose": "曲绘文案与构图",
                    "model": "gpt-6.2-sol",
                    "input_tokens": 4000,
                    "output_tokens": 500,
                },
            ],
        })

        # Verify stream matches lagged 71s image call & gives 0ms purpose to DemoApp3
        st = unified_usage.unified_stream(page=0, page_size=20)
        by_model = {e["model"]: e for e in st["events"]}
        self.assertEqual(by_model["gpt-image-2.6"]["agent"], "应用甲")
        self.assertEqual(by_model["gpt-image-2.6"]["purpose"], "曲绘生图")
        self.assertEqual(by_model["gemini-3.8-flash"]["agent"], "应用丙")
        self.assertEqual(by_model["gemini-3.8-flash"]["purpose"], "记忆蒸馏与事实抽取")
        self.assertEqual(by_model["gpt-6.2-sol"]["agent"], "应用甲")
        self.assertEqual(by_model["gpt-6.2-sol"]["purpose"], "曲绘文案与构图")

        # Verify summary has ONLY ONE 应用甲 entry, ZERO double-counting (total = 3887 + 3200 + 4500 = 11587)
        u = unified_usage.unified_summary("7d", "all")
        self.assertEqual(u["summary"]["tokens"], 11587)
        hk_entries = [a for a in u["agents"] if a["label"] == "应用甲"]
        self.assertEqual(len(hk_entries), 1)
        self.assertEqual(hk_entries[0]["tokens"], 3887 + 4500)
        sub_labels = {s["label"] for s in hk_entries[0]["sub_tasks"]}
        self.assertEqual(sub_labels, {"曲绘生图", "曲绘文案与构图"})
        by_label = {a["label"]: a for a in u["agents"]}
        self.assertIn("应用丙", by_label)
        self.assertEqual(by_label["应用丙"]["source"], "biz_app")
        self.assertEqual(by_label["应用丙"]["sub_tasks"][0]["label"], "记忆蒸馏与事实抽取")

    def test_single_master_key_client_tag_and_ua_attribution(self):
        from read_remote import opaque
        now = int(time.time() * 1000)
        shared_hash = "111111111111eeee"
        with backend.preferences_db() as pdb:
            pdb.execute("INSERT OR REPLACE INTO aliases (id, name) VALUES (?, ?)", (opaque("app:" + shared_hash), "历史共享Key · 321fe4"))

        conn = sqlite3.connect(backend.HISTORY_DB)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(usage_events)")}
        if "path" not in cols:
            conn.execute("ALTER TABLE usage_events ADD COLUMN path TEXT")
        if "user_agent" not in cols:
            conn.execute("ALTER TABLE usage_events ADD COLUMN user_agent TEXT")
        rows = [
            ("ev_tag", now - 30_000, "codex", "gpt-6.2-sol", "gpt-6.2-sol", shared_hash, "/v1/chat/completions", "hg-tag:助手:主脑思考 | python-httpx/0.28", 5000, 400, 5400),
            ("ev_hdr", now - 20_000, "codex", "gpt-6.1-sol", "gpt-6.1-sol", shared_hash, "/v1/chat/completions", "hg-hdr:Cherry Studio | Mozilla/5.0", 2000, 200, 2200),
            ("ev_ua", now - 10_000, "codex", "gpt-6-sol", "gpt-6-sol", shared_hash, "/v1/chat/completions", "SillyTavern/1.12.5", 1000, 150, 1150),
        ]
        for eh, ts, prov, m, rm, akh, p, ua, inp, out, tot in rows:
            conn.execute(
                """INSERT INTO usage_events(
                    event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash, path, user_agent,
                    auth_label_snapshot, normalized_uncached_input_tokens, normalized_total_input_tokens,
                    normalized_cache_read_tokens, output_tokens, total_tokens, latency_ms, ttft_ms, failed
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (eh, ts, prov, m, rm, akh, p, ua, "acc@example.com", inp, inp, 0, out, tot, 2000, 400, 0),
            )
        conn.commit()
        conn.close()

        st = unified_usage.unified_stream(page=0, page_size=10)
        by_m = {e["model"]: e for e in st["events"]}
        self.assertEqual(by_m["gpt-6.2-sol"]["agent"], "助手")
        self.assertEqual(by_m["gpt-6.2-sol"]["purpose"], "主脑思考")
        self.assertEqual(by_m["gpt-6.1-sol"]["agent"], "Cherry Studio")
        self.assertEqual(by_m["gpt-6-sol"]["agent"], "SillyTavern")
        self.assertEqual(by_m["gpt-6-sol"]["purpose"], "酒馆角色对话")

        u = unified_usage.unified_summary("7d", "all")
        by_label = {a["label"]: a for a in u["agents"]}
        self.assertIn("助手", by_label)
        self.assertEqual(by_label["助手"]["sub_tasks"][0]["label"], "主脑思考")
        self.assertIn("Cherry Studio", by_label)
        self.assertIn("SillyTavern", by_label)
        self.assertNotIn("历史共享Key · 321fe4", by_label)

    def test_magpie_aligned_tokens_cache_write_hit_rate_reasoning_and_calendar_window(self):
        import datetime as dt
        now = int(time.time() * 1000)
        conn = sqlite3.connect(backend.HISTORY_DB)
        conn.executemany(
            "INSERT INTO model_prices(model, prompt_per_1m, completion_per_1m, cache_read_per_1m, cache_creation_per_1m) VALUES (?,?,?,?,?)",
            [
                ("claude-opus-5-5", 4.0, 20.0, 0.2, 5.0),
                ("gemini-3.8-flash-high", 1.0, 4.0, 0.1, 0.0),
            ],
        )
        # 1) HG Claude call: reasoning_tokens (600) ALREADY inside output_tokens (800), plus cache_write (4000) & cache_read (6000)
        #    total_tokens = (2 + 4000 + 6000) + 800 = 10802 -> must NOT double-count reasoning!
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash,
                normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, normalized_cache_creation_tokens,
                input_tokens, output_tokens, reasoning_tokens, total_tokens, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("ev_claude_gw", now - 20_000, "claude", "claude-opus-5-5", "claude-opus-5-5", "k1",
             2, 10002, 6000, 4000, 2, 800, 600, 10802, 0),
        )
        # 2) HG Gemini call: reasoning_tokens (300) SEPARATE from output_tokens (100)
        #    total_tokens = 1000 + 100 + 300 = 1400 -> MUST add separate reasoning to output, tokens, and completion cost!
        conn.execute(
            """INSERT INTO usage_events(
                event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash,
                normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, normalized_cache_creation_tokens,
                input_tokens, output_tokens, reasoning_tokens, total_tokens, failed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("ev_gemini_gw", now - 15_000, "antigravity", "gemini-3.8-flash-high", "gemini-3.8-flash-high", "k1",
             1000, 1000, 0, 0, 1000, 100, 300, 1400, 0),
        )
        conn.commit()
        conn.close()

        # 3) Local Magpie Claude Desktop call: input=2, cache_write=10000, cache_read=90000, output=500, reasoning=200 (inside output)
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [{
                "timestamp_ms": now - 10_000,
                "origin": "magpie_session",
                "agent": "claude-desktop",
                "provider": "local",
                "model": "claude-opus-5-5",
                "input_tokens": 2,
                "output_tokens": 500,
                "cache_write_tokens": 10000,
                "cache_read_tokens": 90000,
                "reasoning_tokens": 200,
                "cost_usd": 0.078,
                "session_id": "sess-opus",
            }],
        })

        u = unified_usage.unified_summary("7d", "all")
        s = u["summary"]
        # Total AllTokens = 10802 (Claude GW) + 1400 (Gemini GW) + (2+10000+500+90000=100502) = 112704
        self.assertEqual(s["tokens"], 112704)
        self.assertEqual(s["total_with_cache"], 112704)
        # Net input = (2+4000) + 1000 + (2+10000) = 15004 (includes cache_write!)
        self.assertEqual(s["input"], 15004)
        self.assertEqual(s["uncached_input"], 1004)
        self.assertEqual(s["cache_write"], 14000)
        self.assertEqual(s["cache_read"], 96000)
        # Output = 800 (Claude GW, no double count) + 400 (Gemini GW, 100+300) + 500 (local, no double count) = 1700
        self.assertEqual(s["output"], 1700)
        self.assertEqual(s["net_tokens"], 15004 + 1700)
        # Cache hit rate denominator includes cache_write: 96000 / (1004 + 14000 + 96000) = 86.5%
        self.assertEqual(s["cache_hit_rate"], round(96000 / 111004 * 100, 1))

        # Cost check:
        # Claude GW: (2*4 + 800*20 + 6000*0.2 + 4000*5) / 1e6 = 0.037208 (cache_write billed once, NOT twice!)
        # Gemini GW: (1000*1 + 400*4) / 1e6 = 0.0026 (separate reasoning 300 billed at completion rate!)
        # Local Claude: 0.078
        self.assertAlmostEqual(s["estimated_usd"], round(0.037208 + 0.0026 + 0.078, 4), places=4)

        # Claude Desktop sub-task check: cache_hit_rate = 90000 / (2 + 10000 + 90000) = 90.0% (NOT 99.998%!)
        cd = next(a for a in u["agents"] if a["label"] == "Claude Desktop")
        self.assertEqual(cd["tokens"], 100502)
        self.assertEqual(cd["input"], 10002)
        self.assertEqual(cd["cache_hit_rate"], 90.0)

        # Stream check: includes cache_write in input_total and cache_hit_rate denominator
        st = unified_usage.unified_stream(page=0, page_size=10)
        local_ev = next(e for e in st["events"] if e["channel"] == "local")
        self.assertEqual(local_ev["input_total"], 100002)
        self.assertEqual(local_ev["net_input"], 10002)
        self.assertAlmostEqual(local_ev["cache_hit_rate"], 90.0, places=1)
        gem_ev = next(e for e in st["events"] if e["model"] == "gemini-3.8-flash-high")
        self.assertEqual(gem_ev["output"], 400)

        # Calendar-day window check (Magpie alignment: 30d starts at today_jst - 29d 00:00 JST)
        sample_now = int(dt.datetime(2026, 11, 26, 14, 0, 0, tzinfo=unified_usage.JST).timestamp() * 1000)
        since_30d, _, _ = unified_usage._window_bounds("30d", sample_now)
        expected_oct28 = int(dt.datetime(2026, 10, 28, 0, 0, 0, tzinfo=unified_usage.JST).timestamp() * 1000)
        self.assertEqual(since_30d, expected_oct28)

    def test_live_flow_combines_gateway_and_external_with_30s_window(self):
        # Anchor at JST midday so now - 120s never crosses JST midnight when run near 00:00
        now = int(datetime.datetime(2026, 12, 14, 12, 0, tzinfo=unified_usage.JST).timestamp() * 1000)
        conn = sqlite3.connect(backend.HISTORY_DB)
        conn.execute(
            """INSERT INTO usage_events
               (event_hash, timestamp_ms, provider, model, resolved_model,
                normalized_uncached_input_tokens, normalized_total_input_tokens,
                normalized_cache_read_tokens, normalized_cache_creation_tokens,
                input_tokens, output_tokens, reasoning_tokens, total_tokens)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("ev-live-1", now - 10_000, "openai", "gpt-6.2-astra", "gpt-6.2-astra",
             600, 2600, 2000, 0, 600, 300, 0, 2900),
        )
        conn.commit()
        conn.close()
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [
                {
                    "timestamp_ms": now - 8_000,
                    "origin": "magpie_session",
                    "agent": "codex",
                    "provider": "openai",
                    "model": "gpt-6.2-astra",
                    "input_tokens": 900,
                    "output_tokens": 1200,
                    "reasoning_tokens": 400,
                    "cache_read_tokens": 10000,
                    "cache_write_tokens": 0,
                    "cost_usd": 0.04,
                },
                # Older than 60s, still today: included in today_total_tokens, excluded from 60s window
                {
                    "timestamp_ms": now - 120_000,
                    "origin": "magpie_session",
                    "agent": "codex",
                    "provider": "openai",
                    "model": "gpt-6.2-astra",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "reasoning_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                },
            ],
        })
        flow = unified_usage.live_flow(now_ms=now)
        self.assertEqual(flow["status"], "ok")
        self.assertEqual(flow["source"], "hg")
        self.assertEqual(flow["window_requests"], 2)
        # 30s output-only = HG(300) + ext(max(1200, 400)) = 1500 => 50.0 tok/s (excludes input & avoids double-counting reasoning)
        self.assertEqual(flow["window_effective_tokens"], 1500)
        self.assertAlmostEqual(flow["effective_tok_per_sec"], 50.0, places=1)
        self.assertEqual(flow["today_effective_tokens"], 2000)
        self.assertEqual(flow["today_calls"], 3)
        self.assertIn("本机", flow["active_sources"])
        self.assertIn("网关", flow["active_sources"])
        self.assertEqual(flow["top_model"], "gpt-6.2-astra")

    def test_live_flow_combines_completion_window_and_concurrent_stream_decode_speed(self):
        now = int(time.time() * 1000)
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [
                # Stream A step 1: started 50s ago, lasted 45s (ended 5s ago), TTFT 5s => decode 40s, 4000 tok => 100 tok/s
                # Must enter 30s window by completion time despite start_ms < now - 30s!
                {
                    "timestamp_ms": now - 50_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-a",
                    "input_tokens": 5000,
                    "output_tokens": 4000,
                    "reasoning_tokens": 0,
                    "duration_ms": 45_000,
                    "ttft_ms": 5_000,
                },
                # Stream A step 2 (burst tool call: 200ms decode < 1000ms): must NOT distort Stream A decode speed or double-count stream
                {
                    "timestamp_ms": now - 8_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-a",
                    "input_tokens": 1000,
                    "output_tokens": 300,
                    "reasoning_tokens": 0,
                    "duration_ms": 5_200,
                    "ttft_ms": 5_000,
                },
                # Stream B (concurrent second conversation): started 16s ago, lasted 14s (ended 2s ago), TTFT 4s => decode 10s, 2000 tok => 200 tok/s
                {
                    "timestamp_ms": now - 16_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-b",
                    "input_tokens": 3000,
                    "output_tokens": 2000,
                    "reasoning_tokens": 0,
                    "duration_ms": 14_000,
                    "ttft_ms": 4_000,
                },
            ],
        })
        flow = unified_usage.live_flow(now_ms=now)
        self.assertEqual(flow["window_requests"], 3)
        self.assertEqual(flow["active_streams"], 2)
        # Stream A step 1: decode [-45s, -5s] (40s, 4000 tok), clipped to [-30s, 0] => [-30s, -5s] (25s) => 2500 tok
        # Stream A step 2 (burst): whole call [-8s, -2.8s] (5.2s, 300 tok), all inside [-30s, 0] => 300 tok
        # Stream B: decode [-12s, -2s] (10s, 2000 tok), all inside [-30s, 0] => 2000 tok
        # Clipped union = [-30s, -2s] = 28s, tokens_in_30s = 2500 + 300 + 2000 = 4800
        # Active rate = 4800 / 28s = 171.4 tok/s; throughput = 4800 / 30s = 160.0 tok/s (active >= throughput always!)
        self.assertAlmostEqual(flow["effective_tok_per_sec"], round(4800.0 / 28.0, 1), places=1)
        self.assertGreaterEqual(flow["effective_tok_per_sec"], flow["throughput_tok_per_sec"])
        self.assertAlmostEqual(flow["throughput_tok_per_sec"], 160.0, places=1)
        # Global single-stream decode avg = (4000 + 2000) / (40 + 10) = 120.0 tok/s
        self.assertAlmostEqual(flow["decode_tok_per_sec"], 120.0, places=1)

        # Full overlap case: two 10s decode calls running in parallel [now-12s, now-2s] -> union = 10s -> 2x speed!
        act_par, thr_par = unified_usage._active_decode_rate(
            [(now - 12_000, now - 2_000, 1600), (now - 12_000, now - 2_000, 1600)],
            now - 30_000,
            now,
        )
        self.assertAlmostEqual(act_par, 320.0, places=1)
        self.assertGreaterEqual(act_par, thr_par)
        # Serial non-overlapping case: two 10s decode calls back-to-back -> union = 20s -> stays 160 tok/s!
        act_ser, _ = unified_usage._active_decode_rate(
            [(now - 25_000, now - 15_000, 1600), (now - 12_000, now - 2_000, 1600)],
            now - 30_000,
            now,
        )
        self.assertAlmostEqual(act_ser, 160.0, places=1)

    def test_live_flow_includes_nodes_and_quota_summary(self):
        now = int(time.time() * 1000)
        unified_usage._LIVE_QUOTA_CACHE["at_ms"] = 0
        # Hermetic: the quota reader keeps only accounts the gateway lists as enabled.
        orig_credentials = backend.credentials
        backend.credentials = lambda: [{"name": "codex-acct", "provider": "codex"},
                                       {"name": "claude-acct", "provider": "claude"}]
        self.addCleanup(setattr, backend, "credentials", orig_credentials)
        a1, a2 = backend.opaque("codex-acct"), backend.opaque("claude-acct")
        # Seed observations.sqlite with Codex (5h 86% / weekly 40%) and Claude (5h 99% / weekly 0%)
        obs_path = backend.DATA / "observations.sqlite"
        with backend.database(obs_path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS observations (id TEXT, account_id TEXT, at INTEGER, data TEXT)")
            for row in [
                {"id": "q1", "account_id": a1, "provider": "codex", "window": "five_hour", "remaining": 86.0, "reset_at": now + 3_600_000, "observed_at": now - 10_000},
                {"id": "q2", "account_id": a1, "provider": "codex", "window": "weekly", "remaining": 40.0, "reset_at": now + 86_400_000, "observed_at": now - 10_000},
                {"id": "q3", "account_id": a2, "provider": "claude", "window": "five_hour", "remaining": 99.0, "reset_at": now + 7_200_000, "observed_at": now - 10_000},
                {"id": "q4", "account_id": a2, "provider": "claude", "window": "weekly", "remaining": 0.0, "reset_at": now + 10_800_000, "observed_at": now - 10_000},
            ]:
                db.execute("INSERT INTO observations VALUES (?, ?, ?, ?)", (row["id"], row["account_id"], row["observed_at"], json.dumps(row)))
        # Seed recent WSL sync heartbeat
        unified_usage.ingest_batch({
            "device_id": "wsl-nijika",
            "display_name": "WSL · 助手",
            "platform": "linux",
            "events": [],
        })
        flow = unified_usage.live_flow(now_ms=now)
        quotas = {q["id"]: q for q in flow["quotas"]}
        self.assertIn("codex", quotas)
        self.assertIn("claude", quotas)
        self.assertAlmostEqual(quotas["codex"]["primary_pct"], 40.0)
        self.assertEqual(quotas["codex"]["primary_window"], "周")
        self.assertAlmostEqual(quotas["claude"]["primary_pct"], 0.0)
        # Also seed recent Mac Studio sync heartbeat & verify Studio short label + node
        unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [
                {
                    "event_key": "kettu:studio-timing-backfill-1",
                    "timestamp_ms": now - 5_000,
                    "origin": "magpie_session",
                    "agent": "Antigravity (demo3)",
                    "provider": "antigravity",
                    "model": "gemini-4-neon",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                }
            ],
        })
        # Re-ingest same event_key with duration_ms/ttft_ms: should enrich in place without duplicating
        res_enrich = unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [
                {
                    "event_key": "kettu:studio-timing-backfill-1",
                    "timestamp_ms": now - 15_000,
                    "origin": "magpie_session",
                    "agent": "Antigravity (demo3)",
                    "provider": "antigravity",
                    "model": "gemini-4-neon",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "duration_ms": 10_000,
                    "ttft_ms": 2_000,
                }
            ],
        })
        self.assertEqual(res_enrich["inserted"], 1)
        # Third ingest with duration already present must be a no-op (idempotent)
        res_repeat = unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [
                {
                    "event_key": "kettu:studio-timing-backfill-1",
                    "timestamp_ms": now - 15_000,
                    "origin": "magpie_session",
                    "agent": "Antigravity (demo3)",
                    "provider": "antigravity",
                    "model": "gemini-4-neon",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "duration_ms": 99_999,
                    "ttft_ms": 9_999,
                }
            ],
        })
        self.assertEqual(res_repeat["inserted"], 0)
        with unified_usage.connect(readonly=True) as db:
            rows = db.execute(
                "SELECT timestamp_ms, duration_ms, ttft_ms FROM external_usage_events WHERE device_id=?",
                ("mac-studio",),
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["duration_ms"], 10_000)
        self.assertEqual(rows[0]["ttft_ms"], 2_000)
        flow = unified_usage.live_flow(now_ms=now)
        self.assertIn("Studio", flow["active_sources"])
        self.assertEqual([n["id"] for n in flow["nodes"][:4]], ["mini", "studio", "wsl", "gateway"])
        nodes = {n["id"]: n for n in flow["nodes"]}
        self.assertEqual(nodes["mini"]["status"], "online")
        self.assertEqual(nodes["studio"]["status"], "online")
        self.assertEqual(nodes["studio"]["label"], "Studio")
        self.assertEqual(nodes["wsl"]["status"], "online")
        self.assertEqual(nodes["oci"]["status"], "offline")

    def test_live_flow_short_tool_calls_do_not_inflate_union_with_ttft(self):
        now = int(time.time() * 1000)
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [
                # Normal decode call: decode [-10s, -5s] (5s, 1000 tok => 200 tok/s)
                {
                    "timestamp_ms": now - 15_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-1",
                    "input_tokens": 1000,
                    "output_tokens": 1000,
                    "duration_ms": 10_000,
                    "ttft_ms": 5_000,
                },
                # Short tool burst (<1s decode, 8s TTFT): decode is only 0.4s [-18.4s, -18.0s]
                # Must NOT expand into an 8.4s interval covering its TTFT wait!
                {
                    "timestamp_ms": now - 26_400,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-2",
                    "input_tokens": 1000,
                    "output_tokens": 80,
                    "duration_ms": 8_400,
                    "ttft_ms": 8_000,
                },
            ],
        })
        flow = unified_usage.live_flow(now_ms=now)
        # True union is 5.0s + 0.4s = 5.4s, tokens = 1080 => 200.0 tok/s
        # (Old bug expanded the burst to 8.4s => union 13.4s => ~80.6 tok/s)
        self.assertAlmostEqual(flow["effective_tok_per_sec"], 200.0, places=1)

    def test_live_flow_captures_ultra_long_call_over_10_minutes(self):
        now = int(time.time() * 1000)
        # 11.5-minute (690s) xhigh thinking call: started 695s ago, TTFT 10s, decode 680s, 68000 tok => 100 tok/s, ended 5s ago
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [
                {
                    "timestamp_ms": now - 695_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-long",
                    "input_tokens": 5000,
                    "output_tokens": 68_000,
                    "duration_ms": 690_000,
                    "ttft_ms": 10_000,
                },
            ],
        })
        flow = unified_usage.live_flow(now_ms=now)
        self.assertEqual(flow["window_requests"], 1)
        # Clipped to [-30s, -5s] = 25s at 100 tok/s => 2500 tok / 25s = 100.0 tok/s
        self.assertAlmostEqual(flow["effective_tok_per_sec"], 100.0, places=1)
        self.assertAlmostEqual(flow["decode_tok_per_sec"], 100.0, places=1)

    def test_live_flow_merges_inflight_streams_and_deduplicates_on_completion(self):
        midday_s = datetime.datetime(2026, 12, 14, 12, 0, tzinfo=unified_usage.JST).timestamp()
        p_time = mock.patch.object(unified_usage.time, "time", return_value=midday_s)
        p_time.start()
        self.addCleanup(p_time.stop)
        now = int(midday_s * 1000)
        # Seed a completed baseline call 2 minutes ago so model decode speed is measured at 150 tok/s
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [
                {
                    "timestamp_ms": now - 130_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-hist",
                    "input_tokens": 2000,
                    "output_tokens": 3000,
                    "duration_ms": 25_000,
                    "ttft_ms": 5_000,
                },
            ],
            "active_streams": [
                {
                    "session_id": "sess-live-1",
                    "agent": "agy",
                    "model": "gemini-4-neon",
                    "started_at_ms": now - 120_000,
                    "decode_started_at_ms": now - 110_000,
                    "updated_at_ms": now - 2_000,
                },
                {
                    "session_id": "sess-live-2",
                    "agent": "agy",
                    "model": "gemini-4-neon",
                    "started_at_ms": now - 90_000,
                    "decode_started_at_ms": now - 80_000,
                    "updated_at_ms": now - 1_000,
                },
                {
                    "session_id": "sess-live-3",
                    "agent": "agy",
                    "model": "gemini-4-neon",
                    "started_at_ms": now - 60_000,
                    "decode_started_at_ms": now - 50_000,
                    "updated_at_ms": now - 3_000,
                },
            ],
        })
        flow = unified_usage.live_flow(now_ms=now)
        # 3 concurrent in-flight streams * 150 tok/s = 450.0 tok/s
        self.assertEqual(flow["inflight_streams"], 3)
        self.assertEqual(flow["active_streams"], 3)
        self.assertAlmostEqual(flow["effective_tok_per_sec"], 450.0, places=1)
        self.assertAlmostEqual(flow["decode_tok_per_sec"], 150.0, places=1)
        # Exact today totals must remain untouched by ephemeral in-flight streams
        self.assertEqual(flow["today_calls"], 1)
        self.assertEqual(flow["today_effective_tokens"], 3000)

        # Once sess-live-1 completes and syncs (even before active_streams clears), it must deduplicate!
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [
                {
                    "timestamp_ms": now - 120_000,
                    "origin": "magpie_session",
                    "agent": "agy",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "session_id": "sess-live-1",
                    "input_tokens": 2000,
                    "output_tokens": 16_500,
                    "duration_ms": 120_000,
                    "ttft_ms": 10_000,
                },
            ],
        })
        flow_after = unified_usage.live_flow(now_ms=now)
        self.assertEqual(flow_after["inflight_streams"], 2)
        self.assertEqual(flow_after["active_streams"], 3)
        self.assertAlmostEqual(flow_after["effective_tok_per_sec"], 450.0, places=1)

        # Heartbeat clears active_streams -> immediately drops to completed-only (sess-live-1: 150 tok/s)
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [],
            "active_streams": [],
        })
        flow_cleared = unified_usage.live_flow(now_ms=now)
        self.assertEqual(flow_cleared["inflight_streams"], 0)
        self.assertAlmostEqual(flow_cleared["effective_tok_per_sec"], 150.0, places=1)

        # Stale heartbeat expiry (>25s old) also drops in-flight automatically
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [],
            "active_streams": [
                {
                    "session_id": "sess-ghost",
                    "agent": "agy",
                    "model": "gemini-4-neon",
                    "started_at_ms": now - 40_000,
                    "decode_started_at_ms": now - 35_000,
                    "updated_at_ms": now - 1_000,
                },
            ],
        })
        flow_expired = unified_usage.live_flow(now_ms=now + 30_000)
        self.assertEqual(flow_expired["inflight_streams"], 0)

    def test_live_flow_includes_today_cost_usd_total_and_per_source(self):
        now = int(time.time() * 1000)
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "platform": "macos",
            "events": [
                {
                    "timestamp_ms": now - 15_000,
                    "origin": "magpie_session",
                    "agent": "claude-code",
                    "provider": "anthropic",
                    "model": "claude-opus-4-6",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "cost_usd": 1.25,
                },
            ],
        })
        unified_usage.ingest_batch({
            "device_id": "wsl-nijika",
            "display_name": "WSL 助手",
            "platform": "linux",
            "events": [
                {
                    "timestamp_ms": now - 20_000,
                    "origin": "hermes",
                    "agent": "hermes",
                    "provider": "openai",
                    "model": "gpt-5.4",
                    "input_tokens": 2000,
                    "output_tokens": 800,
                    "cost_usd": 0.75,
                },
            ],
        })
        flow = unified_usage.live_flow(now_ms=now)
        self.assertAlmostEqual(flow["today_cost_usd"], 2.0, places=4)
        by_id = {s["id"]: s for s in flow["sources"]}
        self.assertAlmostEqual(by_id["mbp"]["today_cost_usd"], 1.25, places=4)
        self.assertAlmostEqual(by_id["wsl-nijika"]["today_cost_usd"], 0.75, places=4)



    def test_projects_unpriced_tokens_and_drilldown_filters(self):
        now = int(time.time() * 1000)
        res = unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [
                {
                    "event_key": "k1",
                    "timestamp_ms": now - 1000,
                    "origin": "magpie_session",
                    "agent": "Antigravity (demo3)",
                    "provider": "antigravity",
                    "account": "demo.third@example.org",
                    "model": "gemini-4-neon",
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "cache_read_tokens": 5000,
                    "cache_write_tokens": 0,
                    "task_purpose": "demoapp",
                    "session_id": "s1",
                },
                {
                    "event_key": "k2",
                    "timestamp_ms": now - 500,
                    "origin": "magpie_session",
                    "agent": "Devin",
                    "provider": "devin",
                    "model": "unpriced-test-model-xyz",
                    "input_tokens": 300,
                    "output_tokens": 50,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "task_purpose": "demoapp3",
                    "session_id": "s2",
                },
            ],
        })
        self.assertEqual(res["inserted"], 2)
        summary = unified_usage.unified_summary(window="7d", scope="all")
        self.assertGreaterEqual(summary["summary"]["unpriced_tokens"], 350)
        proj_ids = {p["id"] for p in summary["projects"]}
        self.assertIn("demoapp", proj_ids)
        self.assertIn("demoapp3", proj_ids)
        self.assertIn("longest_streak", summary["heatmap"])
        self.assertTrue(any("by_agent" in b for b in summary["series"]))
        filtered = unified_usage.unified_summary(window="7d", scope="all", project="demoapp")
        self.assertEqual(filtered["summary"]["requests"], 1)
        self.assertEqual(filtered["models"][0]["id"], "gemini-4-neon")


    def test_kettu_export_dedup_and_pagination(self):
        now = int(time.time() * 1000)
        # Seed gateway usage_events
        with sqlite3.connect(backend.HISTORY_DB) as hdb:
            hdb.execute("ALTER TABLE usage_events ADD COLUMN user_agent TEXT")
            hdb.execute("ALTER TABLE usage_events ADD COLUMN path TEXT")
            hdb.execute("ALTER TABLE usage_events ADD COLUMN session_id TEXT")
            hdb.execute(
                "INSERT INTO usage_events (event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash, "
                "input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, user_agent, path, session_id) "
                "VALUES (?, ?, 'antigravity', 'gemini-2.5-pro', 'gemini-2.5-pro', 'h1', 400, 100, 200, 0, "
                "'hg-tag:demoapp | OpenAI/Python', '/v1/chat/completions', 'gw-s1')",
                ('eh-gw-1', now - 4000),
            )
            hdb.commit()

        # Ingest external events across mac-studio (should exclude non-Hermes) and mbp (should keep non-dedup)
        unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "events": [
                {
                    "event_key": "kettu:studio-agy-1",
                    "timestamp_ms": now - 3500,
                    "origin": "magpie_session",
                    "agent": "Antigravity",
                    "model": "gemini-4-neon",
                    "session_id": "stu-agy-covered-1",
                    "input_tokens": 500,
                    "output_tokens": 100,
                },
                {
                    "event_key": "devin:studio-1",
                    "timestamp_ms": now - 3200,
                    "origin": "magpie_session",
                    "agent": "Devin",
                    "model": "devin-swe",
                    "session_id": "stu-devin-uncovered-1",
                    "input_tokens": 1500,
                    "output_tokens": 300,
                },
                {
                    "event_key": "hermes:studio-1",
                    "timestamp_ms": now - 3000,
                    "origin": "custom_local",
                    "agent": "Hermes",
                    "model": "gemini-2.5-pro",
                    "input_tokens": 700,
                    "output_tokens": 200,
                },
            ],
        })
        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MBP",
            "events": [
                {
                    "event_key": "mbp-cc-1",
                    "timestamp_ms": now - 2500,
                    "origin": "magpie_session",
                    "agent": "Claude Code",
                    "model": "claude-sonnet-4-5",
                    "input_tokens": 800,
                    "output_tokens": 150,
                    "task_purpose": "mercari",
                },
                {
                    "event_key": "mbp-bd-1",
                    "timestamp_ms": now - 2400,
                    "origin": "app_breakdown",
                    "agent": "Sub2API",
                    "model": "gemini-2.5-pro",
                    "input_tokens": 999,
                    "output_tokens": 999,
                },
            ],
        })

        unified_usage.report_kettu_coverage({
            "device_id": "mac-studio",
            "system_name": "demodeMac-Studio.local",
            "sessions": [["antigravity", "stu-agy-covered-1"]],
            "full_sync": True,
        })
        # Page limit=1 exercises cursor pagination cleanly
        p1 = unified_usage.export_for_kettu(limit=1, exclude_device="mac-studio")
        self.assertTrue(p1["has_more"])
        collected = list(p1["events"])
        cur = p1["next"]
        for _ in range(10):
            pn = unified_usage.export_for_kettu(
                ext_ts=cur["ext_ts"], ext_key=cur["ext_key"],
                gw_ts=cur["gw_ts"], gw_id=cur["gw_id"],
                limit=1, exclude_device="mac-studio",
            )
            collected.extend(pn["events"])
            cur = pn["next"]
            if not pn["has_more"]:
                break
        keys = [e["k"] for e in collected]
        self.assertEqual(len(keys), len(set(keys)))
        # Expect: gw (demoapp), studio Hermes, studio uncovered Devin, mbp Claude Code -> 4 events; studio covered Antigravity and app_breakdown excluded
        self.assertEqual(len(collected), 4)
        by_agent = {e["a"]: e for e in collected}
        self.assertIn("hermes", by_agent)
        self.assertIn("claude-code", by_agent)
        self.assertEqual(by_agent["claude-code"]["p"], "mbp · mercari")
        gw_evs = [e for e in collected if e["k"].startswith("hg:gw:")]
        self.assertEqual(len(gw_evs), 1)
        self.assertIn("应用甲", gw_evs[0]["p"])


    def test_cross_host_kettu_paired_coverage_dedup_and_reconcile(self):
        now = int(time.time() * 1000)
        with sqlite3.connect(backend.HISTORY_DB) as hdb:
            hdb.execute("ALTER TABLE usage_events ADD COLUMN user_agent TEXT")
            hdb.execute("ALTER TABLE usage_events ADD COLUMN path TEXT")
            hdb.execute("ALTER TABLE usage_events ADD COLUMN session_id TEXT")
            hdb.execute(
                "INSERT INTO usage_events (event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash, "
                "input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, user_agent, path, session_id) "
                "VALUES (?, ?, 'codex', 'gpt-6.3-astra', 'gpt-6.3-astra', 'h1', 300, 100, 0, 0, 'codex-tui', '/v1/responses', 'gw-shared-s2')",
                ('eh-cov-1', now - 5000),
            )
            hdb.execute(
                "INSERT INTO usage_events (event_hash, timestamp_ms, provider, model, resolved_model, api_key_hash, "
                "input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, user_agent, path, session_id) "
                "VALUES (?, ?, 'antigravity', 'gemini-2.5-pro', 'gemini-2.5-pro', 'h1', 500, 120, 0, 0, 'hg-tag:demoapp', '/v1/chat/completions', 'gw-keep-s3')",
                ('eh-cov-2', now - 4000),
            )
            hdb.commit()

        unified_usage.ingest_batch({
            "device_id": "mbp",
            "display_name": "MacBook Pro",
            "events": [
                {
                    "event_key": "mbp-codex-cov",
                    "timestamp_ms": now - 3000,
                    "origin": "magpie_session",
                    "agent": "Codex",
                    "model": "gpt-6.3-astra",
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "session_id": "codex-s1",
                },
                {
                    "event_key": "mbp-cursor-gap",
                    "timestamp_ms": now - 2000,
                    "origin": "magpie_gateway",
                    "agent": "Cursor CLI",
                    "model": "claude-sonnet-4-5",
                    "input_tokens": 900,
                    "output_tokens": 180,
                    "session_id": "cursor-gap-s9",
                },
            ],
        })

        unified_usage.report_kettu_coverage({
            "device_id": "mbp",
            "system_name": "demonoMacBook-Air-3.local",
            "kettu_device_id": "k-air",
            "sessions": [["codex", "codex-s1"], ["codex", "gw-shared-s2"]],
        })
        unified_usage.report_kettu_coverage({
            "device_id": "mac-studio",
            "system_name": "demodeMac-Studio.local",
            "kettu_device_id": "k-studio",
            "paired_hosts": [{"id": "h1", "system_name": "demonoMacBook-Air-3.local", "name": "MacBook Air"}],
            "sessions": [],
        })

        exp = unified_usage.export_for_kettu(
            limit=100,
            exclude_device="mac-studio",
            paired_systems="demonoMacBook-Air-3.local",
        )
        sids = {e["s"] for e in exp["events"]}
        self.assertEqual(sids, {"cursor-gap-s9", "gw-keep-s3"})
        man = unified_usage.kettu_reconcile_manifest(
            exclude_device="mac-studio",
            paired_systems="demonoMacBook-Air-3.local",
        )
        self.assertEqual(man["paired_devices"], ["mac-studio", "mbp"])
        self.assertEqual(man["covered_sessions"], ["codex-s1", "gw-shared-s2"])
        self.assertTrue(len(man["revision"]) == 16)

    def test_dedup_matches_cached_input_and_longer_latency_against_hg(self):
        now = int(time.time() * 1000)
        db = sqlite3.connect(str(backend.HISTORY_DB))
        try:
            db.execute(
                "INSERT INTO usage_events (timestamp_ms, provider, model, resolved_model, "
                "input_tokens, output_tokens, cache_read_tokens, cached_tokens, "
                "normalized_uncached_input_tokens, normalized_total_input_tokens, normalized_cache_read_tokens, "
                "total_tokens, latency_ms, failed) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                (now - 20_000, "openai-compatible-home-qwen4", "qwen4-35b-a3b-local", "tsukiko-qwen4",
                 89299, 3771, 89274, 89274, 25, 89299, 89274, 93070, 16000),
            )
            db.commit()
        finally:
            db.close()

        res = unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [{
                "timestamp_ms": now - 4_500,
                "origin": "magpie_session",
                "agent": "Claude Code",
                "provider": "local",
                "model": "qwen4-35b-a3b-local",
                "served_model": "tsukiko-qwen4",
                "input_tokens": 25,
                "output_tokens": 3771,
                "cache_read_tokens": 89274,
                "cache_write_tokens": 0,
            }],
        })
        self.assertEqual(res["deduped_against_hg"], 1)

    def test_custom_local_hermes_upserts_in_place_and_timing_upgrades(self):
        now = int(time.time() * 1000)
        unified_usage.ingest_batch({
            "device_id": "wsl-niji-hermes",
            "display_name": "WSL",
            "platform": "wsl",
            "events": [{
                "event_key": "hermes_sess:abc123",
                "timestamp_ms": now - 5_000,
                "origin": "custom_local",
                "agent": "Hermes",
                "provider": "hermes",
                "model": "gpt-6.2-sol",
                "input_tokens": 1000,
                "output_tokens": 500,
                "cache_read_tokens": 98500,
                "session_id": "sess-1",
            }],
        })
        unified_usage.ingest_batch({
            "device_id": "wsl-niji-hermes",
            "display_name": "WSL",
            "platform": "wsl",
            "events": [{
                "event_key": "hermes_sess:abc123",
                "timestamp_ms": now - 1_000,
                "origin": "custom_local",
                "agent": "Hermes",
                "provider": "hermes",
                "model": "gpt-6.2-sol",
                "input_tokens": 3000,
                "output_tokens": 2000,
                "cache_read_tokens": 345000,
                "session_id": "sess-1",
            }],
        })
        unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [{
                "event_key": "kettu:agy-step-1",
                "timestamp_ms": now - 30_000,
                "origin": "magpie_session",
                "agent": "Antigravity (cat)",
                "provider": "antigravity",
                "model": "gemini-4-neon",
                "input_tokens": 4000,
                "output_tokens": 4900,
                "cache_read_tokens": 200000,
                "duration_ms": 27342,
                "ttft_ms": 26967,
            }],
        })
        unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [{
                "event_key": "kettu:agy-step-1",
                "timestamp_ms": now - 30_000,
                "origin": "magpie_session",
                "agent": "Antigravity (cat)",
                "provider": "antigravity",
                "model": "gemini-4-neon",
                "input_tokens": 4000,
                "output_tokens": 4900,
                "cache_read_tokens": 200000,
                "duration_ms": 27342,
                "ttft_ms": 3800,
            }],
        })
        with unified_usage.connect(readonly=True) as db:
            h_rows = db.execute(
                "SELECT total_tokens FROM external_usage_events WHERE device_id=? AND session_id=?",
                ("wsl-niji-hermes", "sess-1"),
            ).fetchall()
            self.assertEqual(len(h_rows), 1)
            self.assertEqual(h_rows[0]["total_tokens"], 350000)
            a_row = db.execute(
                "SELECT duration_ms, ttft_ms FROM external_usage_events WHERE device_id=? AND agent=?",
                ("mac-studio", "Antigravity (cat)"),
            ).fetchone()
            self.assertEqual(a_row["duration_ms"], 27342)
            self.assertEqual(a_row["ttft_ms"], 3800)

    def test_live_flow_total_tok_per_sec_never_below_effective_when_inflight(self):
        now = int(time.time() * 1000)
        unified_usage.ingest_batch({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "platform": "darwin",
            "events": [],
            "active_streams": [
                {
                    "session_id": f"inflight-{i}",
                    "agent": "agy",
                    "model": "gemini-4-neon",
                    "started_at_ms": now - 15_000,
                    "decode_started_at_ms": now - 12_000,
                    "updated_at_ms": now - 1_000,
                }
                for i in range(4)
            ],
        })
        flow = unified_usage.live_flow(now_ms=now)
        self.assertGreater(flow["effective_tok_per_sec"], 0)
        self.assertGreaterEqual(flow["total_tok_per_sec"], flow["effective_tok_per_sec"])

if __name__ == "__main__":
    unittest.main()
