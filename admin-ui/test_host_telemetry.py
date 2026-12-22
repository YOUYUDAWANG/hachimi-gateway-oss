import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

import backend
import host_telemetry
import server
import unified_usage


class HostTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._orig_data = backend.DATA
        self._orig_history = backend.HISTORY_DB
        backend.DATA = self.data_dir
        backend.HISTORY_DB = self.data_dir / "usage.sqlite"
        host_telemetry.reset_state()
        unified_usage._LIVE_QUOTA_CACHE["at_ms"] = 0

    def tearDown(self):
        host_telemetry.reset_state()
        backend.DATA = self._orig_data
        backend.HISTORY_DB = self._orig_history
        self.tmp.cleanup()

    def test_ingest_and_detail_roundtrip_with_history_and_services(self):
        now = int(time.time() * 1000)
        res = host_telemetry.ingest_host_metrics(
            {
                "node_id": "mac-studio",
                "source": "studio-probe",
                "sampled_at_ms": now - 1000,
                "metrics": {
                    "cpu_pct": 28.4,
                    "cpu_temp_c": 56.2,
                    "gpu_pct": 14.0,
                    "gpu_temp_c": 49.5,
                    "gpu_mem_mb": 19200,
                    "mem_used_gb": 42.1,
                    "mem_total_gb": 64.0,
                    "swap_used_gb": 0.3,
                    "mem_pressure": "正常",
                    "disk_read_bps": 1200000,
                    "disk_write_bps": 450000,
                    "disk_free_gb": 84.5,
                    "disk_total_gb": 460.4,
                    "system_power_w": 31.2,
                    "fan_rpms": [1325, 1327],
                    "net_down_bps": 2048000,
                    "net_up_bps": 512000,
                    "volumes": [
                        {"name": "内置盘", "mount": "/System/Volumes/Data", "free_gb": 84.5, "total_gb": 460.4},
                        {"name": "写真", "mount": "/Volumes/写真", "free_gb": 267.0, "total_gb": 477.0},
                    ],
                },
                "services": {
                    "llm": {"name": "Qwen4-35B", "online": True, "busy_slots": 1, "total_slots": 2},
                    "demoapp": {"healthy": True, "ok_count": 7, "total_count": 7, "failed": []},
                },
                "processes": {
                    "by_cpu": [{"pid": 100, "name": "llama-server", "cpu_pct": 42.5, "mem_mb": 24000}],
                    "by_mem": [{"pid": 100, "name": "llama-server", "cpu_pct": 42.5, "mem_mb": 24000}],
                },
            },
            now_ms=now,
        )
        self.assertEqual(res["updated"], ["studio"])

        detail = host_telemetry.get_host_detail("studio", now_ms=now + 2000)
        self.assertTrue(detail["available"])
        self.assertTrue(detail["online"])
        self.assertEqual(detail["metrics"]["cpu_pct"], 28.4)
        self.assertAlmostEqual(detail["metrics"]["mem_pct"], 65.8, places=1)
        self.assertEqual(len(detail["metrics"]["volumes"]), 2)
        self.assertEqual(len(detail["down_history"]), host_telemetry.HISTORY_LEN)
        self.assertEqual(detail["down_history"][-1], 2048000.0)
        self.assertEqual(detail["services_summary"], "模型 1/2 · 应用甲 7/7")
        self.assertEqual(detail["processes"]["by_cpu"][0]["name"], "llama-server")

    def test_if_newer_does_not_overwrite_fresher_direct_probe(self):
        now = int(time.time() * 1000)
        host_telemetry.ingest_host_metrics(
            {"node_id": "oci", "source": "oci-sync", "sampled_at_ms": now, "metrics": {"cpu_pct": 5.0}},
            now_ms=now,
        )
        res = host_telemetry.ingest_host_metrics(
            {
                "nodes": [
                    {
                        "node_id": "oci",
                        "source": "demoapp-pg",
                        "sampled_at_ms": now - 60_000,
                        "if_newer": True,
                        "metrics": {"cpu_pct": 99.0},
                    }
                ]
            },
            now_ms=now + 1000,
        )
        self.assertEqual(res["updated"], [])
        summary = host_telemetry.get_node_summary("oci", now_ms=now + 1000)
        self.assertEqual(summary["metrics"]["cpu_pct"], 5.0)

    def test_live_flow_uses_oci_telemetry_heartbeat_and_300s_threshold(self):
        now = int(time.time() * 1000)
        # OCI had no usage events for 18 hours, but sent a telemetry heartbeat 240s ago
        host_telemetry.ingest_host_metrics(
            {
                "node_id": "oci",
                "source": "oci-sync",
                "sampled_at_ms": now - 240_000,
                "metrics": {"cpu_pct": 3.1, "mem_used_gb": 8.6, "mem_total_gb": 22.4, "disk_pct": 76.1},
                "services": {"units": [{"name": "demoapp", "ok": True}, {"name": "beszel", "ok": True}]},
            },
            now_ms=now - 240_000,
        )
        flow = unified_usage.live_flow(now_ms=now)
        nodes = {n["id"]: n for n in flow["nodes"]}
        self.assertEqual(nodes["oci"]["status"], "online")
        self.assertEqual(nodes["oci"]["metrics"]["cpu_pct"], 3.1)
        self.assertEqual(nodes["oci"]["services_summary"], "服务 2/2")

    def test_http_host_metrics_and_host_detail_auth(self):
        orig_sess = server.SESSION_DB
        server.SESSION_DB = self.data_dir / "sessions.sqlite"
        http_srv = server.Server(("127.0.0.1", 0), server.Handler)
        port = http_srv.server_port
        orig_origin = server.ORIGIN
        server.ORIGIN = f"http://127.0.0.1:{port}"
        threading.Thread(target=http_srv.serve_forever, daemon=True).start()
        try:
            tok = unified_usage.ensure_ingest_token()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            # Unauthorized rejected
            conn.request("GET", "/api/ingest/host-detail?node=studio")
            self.assertEqual(conn.getresponse().status, 401)
            conn.request(
                "POST",
                "/api/ingest/host-metrics",
                body=json.dumps({"node_id": "studio", "metrics": {"cpu_pct": 12.3}}),
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            )
            r1 = conn.getresponse()
            self.assertEqual(r1.status, 200)
            self.assertEqual(json.loads(r1.read())["updated"], ["studio"])

            conn.request(
                "GET",
                "/api/ingest/host-detail?node=studio",
                headers={"Authorization": f"Bearer {tok}"},
            )
            r2 = conn.getresponse()
            self.assertEqual(r2.status, 200)
            body = json.loads(r2.read())
            self.assertTrue(body["available"])
            self.assertEqual(body["metrics"]["cpu_pct"], 12.3)
        finally:
            http_srv.shutdown()
            http_srv.server_close()
            server.ORIGIN = orig_origin
            server.SESSION_DB = orig_sess


if __name__ == "__main__":
    unittest.main()
