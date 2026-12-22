"""Tests for HG external read-only quota telemetry store, reconciliation, and HTTP routes."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend
import external_quotas
import server
import unified_usage

NOW_MS = 1_796_616_000_000  # 2026-12-07T04:00:00Z
UNMASKED_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{3,}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class ExternalQuotasCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_data = backend.DATA
        backend.DATA = self.root

    def tearDown(self):
        backend.DATA = self.orig_data
        self.tmp.cleanup()

    def test_empty_db_returns_never_synced_without_creating_db(self):
        view = external_quotas.build_external_quota_view(None, now_ms=NOW_MS)
        self.assertEqual(view["providers"], [])
        for src in ("cockpit", "magpie", "t3_pool"):
            self.assertEqual(view["sources"][src]["state"], "never_synced")
            self.assertFalse(view["sources"][src]["ok"])
        self.assertFalse(unified_usage.db_path().exists())

    def test_ingest_sanitizes_emails_and_preserves_old_payload_on_error(self):
        res = external_quotas.ingest_external_quotas(
            {
                "device_id": "mbp",
                "display_name": "MacBook",
                "snapshots": [
                    {
                        "source": "cockpit",
                        "collected_at_ms": NOW_MS - 30_000,
                        "via": "Cockpit SQLite",
                        "upstream_quotas": [
                            {
                                "provider": "antigravity",
                                "account": "ha.example@example.org",
                                "window": "gemini-5h",
                                "kind": "window",
                                "remaining": 95,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS + 3_600_000,
                                "observed_at_ms": NOW_MS - 60_000,
                            }
                        ],
                    }
                ],
            },
            now_ms=NOW_MS,
        )
        self.assertEqual(res["stored"][0]["items"], 1)
        snaps = external_quotas.load_snapshots()
        raw_json = json.dumps(snaps, ensure_ascii=False)
        self.assertNotIn("ha.example@example.org", raw_json)
        self.assertEqual(UNMASKED_EMAIL_RE.findall(raw_json), [])
        item = snaps["cockpit"]["payload"]["upstream_quotas"][0]
        self.assertEqual(item["account"], "ha…@example.org")
        self.assertEqual(item["account_fp"], external_quotas.email_fp("ha.example@example.org"))

        # Subsequent error preserves old payload while marking ok=0 so stale readings aren't presented as fresh.
        err_res = external_quotas.ingest_external_quotas(
            {
                "device_id": "mbp",
                "snapshots": [
                    {
                        "source": "cockpit",
                        "collected_at_ms": NOW_MS + 10_000,
                        "error": "sqlite locked for ha.example@example.org",
                    }
                ],
            },
            now_ms=NOW_MS + 10_000,
        )
        self.assertFalse(err_res["stored"][0]["ok"])
        view = external_quotas.build_external_quota_view(None, now_ms=NOW_MS + 10_000)
        self.assertEqual(view["sources"]["cockpit"]["state"], "error")
        self.assertNotIn("ha.example@example.org", view["sources"]["cockpit"]["reason"])
        ag = next(p for p in view["providers"] if p["provider"] == "antigravity")
        self.assertIsNone(ag["accounts"][0]["windows"][0]["remaining"])
        self.assertEqual(ag["accounts"][0]["windows"][0]["status"], "source_error")

    def test_rejects_unsupported_source(self):
        with self.assertRaises(ValueError):
            external_quotas.ingest_external_quotas({"source": "unknown_src", "upstream_quotas": []})

    def test_reconciliation_collision_prevention_staleness_and_t3_pool(self):
        fp_a = external_quotas.email_fp("ha.example@example.org")  # f31c6beed4c5
        fp_b = external_quotas.email_fp("ha.second@example.org")
        fp_blue = "aaaaaaaaaaaa"

        external_quotas.ingest_external_quotas(
            {
                "device_id": "mbp",
                "snapshots": [
                    {
                        "source": "cockpit",
                        "collected_at_ms": NOW_MS - 30_000,
                        "via": "Cockpit Tools SQLite",
                        "upstream_quotas": [
                            {
                                "provider": "antigravity",
                                "account": "ha…@example.org",
                                "account_fp": fp_a,
                                "window": "gemini-5h",
                                "remaining": 98,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS + 3_600_000,
                                "observed_at_ms": NOW_MS - 40_000,
                            },
                            {
                                "provider": "antigravity",
                                "account": "ha…@example.org",
                                "account_fp": fp_b,
                                "window": "gemini-5h",
                                "remaining": 40,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS + 3_600_000,
                                "observed_at_ms": NOW_MS - 40_000,
                            },
                            {
                                "provider": "antigravity",
                                "account": "bl…@example.org",
                                "account_fp": fp_blue,
                                "window": "gemini-weekly",
                                "remaining": 68,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS + 86_400_000,
                                "observed_at_ms": NOW_MS - 40_000,
                            },
                            {
                                # Past-reset reading must become remaining=None
                                "provider": "codex",
                                "account": "co…@example.org",
                                "window": "five_hour",
                                "remaining": 100,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS - 60_000,
                                "observed_at_ms": NOW_MS - 120_000,
                            },
                        ],
                    },
                    {
                        "source": "magpie",
                        "collected_at_ms": NOW_MS - 20_000,
                        "via": "Magpie HTTP",
                        "upstream_quotas": [
                            {
                                "provider": "grok",
                                "account": "ha…@example.org",
                                "window": "7 days",
                                "window_label": "7 days",
                                "remaining": 44,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS + 7_200_000,
                                "observed_at_ms": NOW_MS - 60_000,
                            },
                            {
                                "provider": "claude",
                                "account": "fu…@example.org",
                                "window": "5 hours",
                                "window_label": "5 hours",
                                "remaining": 93,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS + 7_200_000,
                                "observed_at_ms": NOW_MS - 3_600_000,  # 1 hour older than HG
                            },
                            {
                                "provider": "trae",
                                "account": "tr…@example.com",
                                "window": "Seat Usage",
                                "window_label": "Seat Usage",
                                "remaining": 20.3,
                                "total": 100,
                                "unit": "%",
                                "display": "¥203 / ¥1,000",
                                "observed_at_ms": NOW_MS - 20_000,
                            },
                            {
                                "provider": "codex",
                                "account": "ex…@example.org",
                                "window": "five_hour",
                                "status": "auth_error",
                                "error": "Sign-in expired",
                                "observed_at_ms": NOW_MS - 20_000,
                            },
                        ],
                    },
                    {
                        "source": "t3_pool",
                        "collected_at_ms": NOW_MS - 15_000,
                        "via": "T3 CLI",
                        "pool": {
                            "profile": "coding",
                            "allowed_providers": ["antigravity_demo1", "grok", "unlinked_cli"],
                            "disabled": ["antigravity_blue"],
                            "providers": [
                                {"rank": 1, "provider": "antigravity_demo1", "state": "ready", "model": "gemini-4"},
                                {"rank": 2, "provider": "unlinked_cli", "state": "ready", "model": "other"},
                            ],
                        },
                    },
                ],
            },
            now_ms=NOW_MS,
        )

        hg_report = {
            "entries": [
                {
                    "account": {"id": "g1", "label": "ha…@example.org", "enabled": True},
                    "source": {"canonical_provider": "grok"},
                    "plan": {"tier": "SuperGrok"},
                    "windows": [
                        {
                            "window": "weekly",
                            "usage": {"remaining_percent": 44.0},
                            "reset": {"next_reset_at_ms": NOW_MS + 7_200_000},
                            "sampled_at_ms": NOW_MS - 30_000,
                        }
                    ],
                },
                {
                    "account": {"id": "c1", "label": "fu…@example.org", "enabled": True},
                    "source": {"canonical_provider": "claude"},
                    "plan": {"tier": "Pro"},
                    "windows": [
                        {
                            "window": "five_hour",
                            "usage": {"remaining_percent": 90.0},
                            "reset": {"next_reset_at_ms": NOW_MS + 7_200_000},
                            "sampled_at_ms": NOW_MS - 30_000,
                        }
                    ],
                },
            ]
        }

        view = external_quotas.build_external_quota_view(hg_report, now_ms=NOW_MS)
        by_prov = {p["provider"]: p for p in view["providers"]}

        # 1. Two ha…@example.org Antigravity accounts stay strictly separated by account_fp (plus blue = 3 accounts).
        self.assertEqual(by_prov["antigravity"]["account_count"], 3)
        ag_fps = {a["account_fp"]: a["windows"][0]["remaining"] for a in by_prov["antigravity"]["accounts"]}
        self.assertEqual(ag_fps[fp_a], 98.0)
        self.assertEqual(ag_fps[fp_b], 40.0)
        self.assertEqual(ag_fps[fp_blue], 68.0)

        # 2. Grok consistent across HG & Magpie (44%, NOT summed to 88%) and normalized Chinese window label.
        grok_w = by_prov["grok"]["accounts"][0]["windows"][0]
        self.assertEqual(grok_w["remaining"], 44.0)
        self.assertEqual(grok_w["reconciliation"], "consistent")
        self.assertEqual(grok_w["window_label"], "每周")

        # 3. Claude diverged by sample time: picks newer HG (90%) and notes time gap.
        claude_w = by_prov["claude"]["accounts"][0]["windows"][0]
        self.assertEqual(claude_w["remaining"], 90.0)
        self.assertEqual(claude_w["primary_source"], "hg")
        self.assertEqual(claude_w["reconciliation"], "diverged_by_sample_time")
        self.assertEqual(claude_w["window_label"], "5 小时")

        # 4. Cross-source checks include Grok & Claude.
        check_map = {c["provider"]: c["reconciliation"] for c in view["cross_source_checks"]}
        self.assertEqual(check_map["grok"], "consistent")
        self.assertEqual(check_map["claude"], "diverged_by_sample_time")

        # 5. TRAE window normalized to Chinese label.
        self.assertEqual(by_prov["trae"]["windows"][0]["window_label"], "席位用量")

        # 6. Codex past-reset & auth_error both yield remaining=None.
        codex_statuses = {w["status"]: w["remaining"] for a in by_prov["codex"]["accounts"] for w in a["windows"]}
        self.assertIsNone(codex_statuses["past_reset"])
        self.assertIsNone(codex_statuses["auth_error"])

        # 7. T3 dispatch pool links demo1 & disabled blue to live Cockpit quotas, and warns on unlinked ready provider.
        t3_by = {p["provider"]: p for p in view["dispatch_pool"]["providers"]}
        self.assertTrue(t3_by["antigravity_demo1"]["upstream_quota_proven"])
        self.assertEqual(t3_by["antigravity_demo1"]["upstream_windows"][0]["remaining"], 98.0)
        self.assertEqual(t3_by["antigravity_blue"]["scheduler_state"], "disabled")
        self.assertTrue(t3_by["antigravity_blue"]["upstream_quota_proven"])
        self.assertEqual(t3_by["antigravity_blue"]["upstream_windows"][0]["remaining"], 68.0)
        self.assertFalse(t3_by["unlinked_cli"]["upstream_quota_proven"])
        self.assertIn("不能证明上游有余额", t3_by["unlinked_cli"]["note"])


class ExternalQuotasHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_data = backend.DATA
        backend.DATA = self.root
        self.token = unified_usage.ensure_ingest_token()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        self.host_hdr = server.urllib.parse.urlsplit(server.ORIGIN).netloc
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        backend.DATA = self.orig_data
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = {"Host": self.host_hdr}
        hdrs.update(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, json.loads(data) if data.startswith("{") else data

    def test_ingest_and_read_routes_enforce_auth_and_mask_pii(self):
        payload = {
            "device_id": "mbp",
            "snapshots": [
                {
                    "source": "magpie",
                    "collected_at_ms": int(NOW_MS),
                    "upstream_quotas": [
                        {
                            "provider": "cursor",
                            "account": "secret.user@example.com",
                            "window": "Cursor Models",
                            "remaining": 55,
                            "total": 100,
                            "unit": "%",
                            "observed_at_ms": int(NOW_MS),
                        }
                    ],
                }
            ],
        }
        # 1. Missing bearer token -> 401
        st, _ = self._req("POST", "/api/ingest/external-quotas", payload)
        self.assertEqual(st, 401)

        # 2. Valid bearer token -> 200
        st, body = self._req(
            "POST",
            "/api/ingest/external-quotas",
            payload,
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(body["status"], "ok")

        # 3. GET /api/external-quotas without admin cookie -> 401
        st, _ = self._req("GET", "/api/external-quotas")
        self.assertEqual(st, 401)

        # 4. GET /api/ingest/quotas with bearer token returns external_telemetry with masked emails
        with mock.patch.object(server, "_quota_snapshot", return_value={"accounts": []}):
            st, qdata = self._req(
                "GET",
                "/api/ingest/quotas",
                headers={"Authorization": f"Bearer {self.token}"},
            )
        self.assertEqual(st, 200)
        self.assertIn("external_telemetry", qdata)
        self.assertEqual(qdata["external_telemetry"]["providers"][0]["provider"], "cursor")
        raw_out = json.dumps(qdata, ensure_ascii=False)
        self.assertNotIn("secret.user@example.com", raw_out)
        self.assertEqual(UNMASKED_EMAIL_RE.findall(raw_out), [])
        self.assertIn("unified_quotas", qdata)


class UnifiedQuotaEntitiesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_data = backend.DATA
        backend.DATA = self.root

    def tearDown(self):
        backend.DATA = self.orig_data
        self.tmp.cleanup()

    def test_unified_view_dedup_codex_seats_trae_merge_and_credits_pool(self):
        import quota_entities

        fp_yi = external_quotas.email_fp("yi.example@example.org")
        external_quotas.ingest_external_quotas(
            {
                "device_id": "mbp",
                "snapshots": [
                    {
                        "source": "magpie",
                        "collected_at_ms": NOW_MS - 30_000,
                        "upstream_quotas": [
                            {
                                "provider": "codex",
                                "account": "yi.example@example.org · Team · 1234abcd",
                                "account_fp": fp_yi,
                                "workspace": "1234abcd",
                                "plan": "team",
                                "window": "5 hours",
                                "remaining": 100,
                                "total": 100,
                                "unit": "%",
                                "resets_at_ms": NOW_MS + 3_600_000,
                                "observed_at_ms": NOW_MS - 30_000,
                            },
                            {
                                "provider": "codex",
                                "account": "yi.example@example.org · Team · 1234abcd",
                                "account_fp": fp_yi,
                                "workspace": "1234abcd",
                                "plan": "team",
                                "window": "balance",
                                "kind": "balance",
                                "remaining": 31192.23,
                                "unit": "credits",
                                "display": "31192.23 credits",
                                "observed_at_ms": NOW_MS - 30_000,
                            },
                            {
                                "provider": "trae",
                                "account": "Signed in",
                                "plan": "Enterprise",
                                "window": "Seat Usage",
                                "remaining": 19.3,
                                "total": 100,
                                "unit": "%",
                                "display": "¥806.88 / ¥1,000.00",
                                "resets_at_ms": NOW_MS + 864_000_000,
                                "observed_at_ms": NOW_MS - 30_000,
                            },
                            {
                                "provider": "sub2api-claude",
                                "account": "sub2api Claude",
                                "window": "balance",
                                "kind": "balance",
                                "remaining": 75489.77,
                                "unit": "USD",
                                "display": "$75489.77",
                                "observed_at_ms": NOW_MS - 30_000,
                            },
                        ],
                    }
                ],
            },
            now_ms=NOW_MS,
        )

        hg_report = {
            "entries": [
                {
                    "account": {"id": "hg-codex-team", "label": "yi.example@example.org", "enabled": True},
                    "source": {"canonical_provider": "codex"},
                    "plan": {"tier": "team"},
                    "windows": [
                        {"window": "five_hour", "usage": {"remaining_percent": 100.0}, "reset": {"next_reset_at_ms": NOW_MS + 3_600_000}, "sampled_at_ms": NOW_MS - 20_000}
                    ],
                },
                {
                    "account": {"id": "hg-codex-plus", "label": "yi.example@example.org", "enabled": True},
                    "source": {"canonical_provider": "codex"},
                    "plan": {"tier": "plus"},
                    "windows": [
                        {"window": "five_hour", "usage": {"remaining_percent": 80.0}, "reset": {"next_reset_at_ms": NOW_MS + 3_600_000}, "sampled_at_ms": NOW_MS - 20_000}
                    ],
                },
                {
                    "account": {"id": "hg-trae-ent", "label": "trae-ent · API Key", "enabled": True},
                    "source": {"canonical_provider": "trae_enterprise"},
                    "plan": {"name": "TRAE 企业版（国内）"},
                    "windows": [],
                },
                {
                    "account": {"id": "hg-or", "label": "openrouter · API Key", "enabled": True},
                    "source": {"canonical_provider": "openrouter"},
                    "plan": {"tier": "free_tier"},
                    "windows": [
                        {"window": "total_budget", "usage": {"remaining_percent": 99.99}, "sampled_at_ms": NOW_MS - 20_000}
                    ],
                },
            ]
        }

        uni = external_quotas.build_unified_quota_view(hg_report, now_ms=NOW_MS)
        by_card = {c["card_id"]: c for c in uni["cards"]}
        # 1. Codex plus & team & 1234abcd stay cleanly separated by seat_key (3 distinct seats).
        codex_ents = [e for e in uni["entities"] if e["provider"] == "codex"]
        self.assertEqual({e["seat_key"] for e in codex_ents}, {"plus", "team", "1234abcd"})

        # 2. TRAE Enterprise auto-merges HG channel + Magpie 19.3% seat into ONE entity.
        trae_ents = [e for e in uni["entities"] if e["provider"] == "trae"]
        self.assertEqual(len(trae_ents), 1)
        self.assertEqual(sorted(trae_ents[0]["sources"]), ["hg", "magpie"])
        self.assertEqual(trae_ents[0]["windows"][0]["remaining"], 19.3)
        self.assertIn("trae-ent", trae_ents[0]["channel_status"])

        # 3. Credit-pool providers group into a single credits_pool card.
        self.assertIn("credits_pool", by_card)
        self.assertEqual(by_card["credits_pool"]["entity_count"], 2)

        # 4. Governance: rename alias, merge HG codex:team into Magpie 1234abcd, then unmerge back.
        team_e = next(e for e in codex_ents if e["seat_key"] == "team")
        ws_e = next(e for e in codex_ents if e["seat_key"] == "1234abcd")
        quota_entities.set_entity_alias({"entity_id": ws_e["entity_id"], "display_alias": "Codex 主席位"}, now_ms=NOW_MS)
        quota_entities.merge_entities(
            {
                "source_entity_id": team_e["entity_id"],
                "target_entity_id": ws_e["entity_id"],
                "native_keys": team_e["native_keys"],
            },
            now_ms=NOW_MS,
        )
        uni2 = external_quotas.build_unified_quota_view(hg_report, now_ms=NOW_MS)
        codex_ents2 = [e for e in uni2["entities"] if e["provider"] == "codex"]
        self.assertEqual(len(codex_ents2), 2)  # plus + merged(team+1234abcd)
        merged = next(e for e in codex_ents2 if e["entity_id"] == ws_e["entity_id"])
        self.assertEqual(merged["display_name"], "Codex 主席位")
        self.assertEqual(sorted(merged["sources"]), ["hg", "magpie"])
        self.assertEqual(len(merged["balances"]), 1)

        # Unmerge HG team key splits it back cleanly.
        hg_nk = next(nk for nk in merged["native_keys"] if nk["source"] == "hg")
        quota_entities.unmerge_alias({"source": "hg", "source_native_key": hg_nk["source_native_key"]}, now_ms=NOW_MS)
        uni3 = external_quotas.build_unified_quota_view(hg_report, now_ms=NOW_MS)
        self.assertEqual(len([e for e in uni3["entities"] if e["provider"] == "codex"]), 3)

        # Cross-provider merge must be rejected.
        with self.assertRaises(ValueError):
            quota_entities.merge_entities({"source_entity_id": "codex:a", "target_entity_id": "trae:enterprise_cn"})



    def test_kettu_quota_source_reconciles_and_masks_emails(self):
        now = int(external_quotas.time.time() * 1000)
        res = external_quotas.ingest_external_quotas({
            "device_id": "mac-studio",
            "display_name": "Mac Studio",
            "snapshots": [{
                "source": "kettu",
                "collected_at_ms": now,
                "via": "Kettu state/agents.json",
                "upstream_quotas": [
                    {
                        "provider": "antigravity",
                        "provider_label": "Antigravity",
                        "account": "demo.third@example.org",
                        "plan": "Google AI Pro",
                        "window": "seven_day_gemini_models",
                        "window_label": "Weekly · Gemini Models",
                        "kind": "window",
                        "remaining": 94.2,
                        "total": 100.0,
                        "unit": "%",
                        "observed_at_ms": now,
                        "status": "ok",
                    },
                    {
                        "provider": "devin",
                        "provider_label": "Devin",
                        "account": "Devin Max",
                        "plan": "Max",
                        "window": "seven_day",
                        "window_label": "Weekly",
                        "kind": "window",
                        "remaining": 100.0,
                        "total": 100.0,
                        "unit": "%",
                        "observed_at_ms": now,
                        "status": "ok",
                    },
                ],
            }],
        }, now_ms=now)
        self.assertTrue(res["stored"][0]["ok"])
        view = external_quotas.build_external_quota_view(now_ms=now)
        self.assertEqual(view["sources"]["kettu"]["state"], "fresh")
        raw_dump = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("demo.third@example.org", raw_dump)
        self.assertIn("Antigravity", raw_dump)
        self.assertIn("Devin", raw_dump)

    def test_exhausted_quota_not_counted_as_error_issue(self):
        now = 1_795_000_000_000
        external_quotas.ingest_external_quotas({
            "device_id": "studio",
            "display_name": "Mac Studio",
            "snapshots": [{
                "source": "kettu",
                "collected_at_ms": now,
                "ok": True,
                "upstream_quotas": [
                    {
                        "provider": "claude",
                        "provider_label": "Claude",
                        "account": "a@example.com",
                        "window": "seven_day",
                        "window_label": "Weekly",
                        "kind": "window",
                        "remaining": 0.0,
                        "total": 100.0,
                        "unit": "%",
                        "observed_at_ms": now,
                        "status": "exhausted",
                    },
                    {
                        "provider": "relay-demo",
                        "provider_label": "Relay Demo",
                        "account": "demo",
                        "window": "account",
                        "window_label": "Account",
                        "kind": "window",
                        "remaining": None,
                        "total": None,
                        "unit": "",
                        "observed_at_ms": now,
                        "status": "auth_error",
                    },
                ],
            }],
        }, now_ms=now)
        uq = external_quotas.build_unified_quota_view(now_ms=now)
        by_card = {c["provider"]: c for c in uq["cards"]}
        self.assertEqual(by_card["claude"]["issue_count"], 0)
        self.assertEqual(by_card["claude"]["exhausted_count"], 1)
        self.assertTrue(by_card["claude"]["is_low"])
        self.assertEqual(by_card["relay-demo"]["issue_count"], 1)
        by_ent = {e["provider"]: e for e in uq["entities"]}
        self.assertFalse(by_ent["claude"]["has_issue"])
        self.assertTrue(by_ent["claude"]["is_exhausted"])
        self.assertTrue(by_ent["relay-demo"]["has_issue"])


if __name__ == "__main__":
    unittest.main()
