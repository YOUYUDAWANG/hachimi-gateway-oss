"""Lightweight in-memory + throttled-snapshot host telemetry store for Hachimi Gateway.

Receives real-time machine metrics from Mac Studio, OCI, WSL, and samples the local
Mac mini host asynchronously (never blocking /api/ingest/live-flow).

Privacy / accuracy invariant:
- Never fabricate CPU, memory, GPU, temperature, disk, or process numbers.
- Omit unavailable fields rather than guessing defaults.
"""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

import backend

_LOCK = threading.Lock()
_LOADED_DATA_DIR: Path | None = None
_HOST_RECORDS: dict[str, dict[str, Any]] = {}
_HISTORY: dict[str, dict[str, deque[float]]] = {}
_LAST_PERSIST_AT = 0.0
_MINI_SAMPLE_AT = 0.0
_MINI_SAMPLING = False

PERSIST_INTERVAL_SEC = 30.0
MINI_REFRESH_SEC = 15.0
HISTORY_LEN = 60

NODE_ALIASES: dict[str, str] = {
    "mac-studio": "studio",
    "macstudio": "studio",
    "studio": "studio",
    "mac-mini": "mini",
    "macmini": "mini",
    "mini": "mini",
    "home": "wsl",
    "wsl": "wsl",
    "wsl-nijika": "wsl",
    "wsl-niji-hermes": "wsl",
    "oci": "oci",
    "oci-apps": "oci",
}

SUMMARY_METRIC_KEYS = (
    "cpu_pct",
    "cpu_temp_c",
    "load_1m",
    "gpu_pct",
    "gpu_temp_c",
    "gpu_mem_mb",
    "vram_used_gb",
    "vram_total_gb",
    "vram_pct",
    "mem_pct",
    "mem_used_gb",
    "mem_total_gb",
    "swap_used_gb",
    "mem_pressure",
    "disk_pct",
    "disk_free_gb",
    "disk_total_gb",
    "system_power_w",
    "net_down_bps",
    "net_up_bps",
)


def normalize_node_id(raw: str | None) -> str:
    key = str(raw or "").strip().lower()
    if not key:
        return ""
    return NODE_ALIASES.get(key, key)


def _snapshot_path() -> Path:
    return backend.DATA / "host_telemetry.json"


def _ensure_loaded_locked() -> None:
    global _LOADED_DATA_DIR, _HOST_RECORDS, _HISTORY, _LAST_PERSIST_AT
    cur_dir = backend.DATA
    if _LOADED_DATA_DIR == cur_dir:
        return
    _LOADED_DATA_DIR = cur_dir
    _HOST_RECORDS = {}
    _HISTORY = {}
    _LAST_PERSIST_AT = 0.0
    p = _snapshot_path()
    try:
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                recs = raw.get("records")
                if isinstance(recs, dict):
                    for k, v in recs.items():
                        nid = normalize_node_id(k)
                        if nid and isinstance(v, dict):
                            _HOST_RECORDS[nid] = v
    except (OSError, ValueError):
        pass


def reset_state() -> None:
    global _LOADED_DATA_DIR, _HOST_RECORDS, _HISTORY, _LAST_PERSIST_AT, _MINI_SAMPLE_AT, _MINI_SAMPLING
    with _LOCK:
        _LOADED_DATA_DIR = None
        _HOST_RECORDS = {}
        _HISTORY = {}
        _LAST_PERSIST_AT = 0.0
        _MINI_SAMPLE_AT = 0.0
        _MINI_SAMPLING = False


def _opt_float(val: Any, digits: int = 2, lo: float | None = None, hi: float | None = None) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    if lo is not None and f < lo:
        f = lo
    if hi is not None and f > hi:
        f = hi
    return round(f, digits)


def _opt_int(val: Any, lo: int | None = None, hi: int | None = None) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        iv = int(round(float(val)))
    except (TypeError, ValueError):
        return None
    if lo is not None and iv < lo:
        iv = lo
    if hi is not None and iv > hi:
        iv = hi
    return iv


def _clean_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    pct_keys = ("cpu_pct", "cpu_user_pct", "cpu_sys_pct", "gpu_pct", "mem_pct", "disk_pct", "vram_pct")
    for k in pct_keys:
        v = _opt_float(raw.get(k), 1, 0.0, 100.0)
        if v is not None:
            out[k] = v

    for k in ("cpu_temp_c", "gpu_temp_c"):
        v = _opt_float(raw.get(k), 1, 0.0, 140.0)
        if v is not None:
            out[k] = v

    for k in ("load_1m", "load_5m"):
        v = _opt_float(raw.get(k), 2, 0.0, 10000.0)
        if v is not None:
            out[k] = v

    for k in (
        "mem_used_gb", "mem_total_gb", "mem_app_gb", "mem_wired_gb",
        "mem_compressed_gb", "swap_used_gb",
        "vram_used_gb", "vram_total_gb",
        "disk_free_gb", "disk_total_gb",
    ):
        v = _opt_float(raw.get(k), 2, 0.0, 1_000_000.0)
        if v is not None:
            out[k] = v

    for k in ("gpu_mem_mb", "disk_read_bps", "disk_write_bps", "net_down_bps", "net_up_bps"):
        v = _opt_int(raw.get(k), 0, 10**14)
        if v is not None:
            out[k] = v

    pw = _opt_float(raw.get("system_power_w"), 1, 0.0, 2000.0)
    if pw is not None:
        out["system_power_w"] = pw

    if isinstance(raw.get("fan_rpms"), list):
        rpms = []
        for x in raw["fan_rpms"][:6]:
            iv = _opt_int(x, 0, 20000)
            if iv is not None:
                rpms.append(iv)
        if rpms:
            out["fan_rpms"] = rpms

    for k in ("mem_pressure", "net_interface", "local_ip", "hostname", "chip", "uptime_text"):
        s = raw.get(k)
        if isinstance(s, str) and s.strip():
            out[k] = s.strip()[:64]

    if isinstance(raw.get("volumes"), list):
        vols = []
        for item in raw["volumes"][:8]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()[:32]
            if not name:
                continue
            vobj: dict[str, Any] = {"name": name}
            mount = str(item.get("mount") or "").strip()[:80]
            if mount:
                vobj["mount"] = mount
            fg = _opt_float(item.get("free_gb"), 1, 0.0, 1_000_000.0)
            tg = _opt_float(item.get("total_gb"), 1, 0.0, 1_000_000.0)
            up = _opt_float(item.get("used_pct"), 1, 0.0, 100.0)
            if fg is not None:
                vobj["free_gb"] = fg
            if tg is not None:
                vobj["total_gb"] = tg
            if up is not None:
                vobj["used_pct"] = up
            elif fg is not None and tg is not None and tg > 0:
                vobj["used_pct"] = round(max(0.0, min(100.0, (tg - fg) / tg * 100.0)), 1)
            vols.append(vobj)
        if vols:
            out["volumes"] = vols

    # Derive mem_pct / disk_pct cleanly if totals were given
    if "mem_pct" not in out and "mem_used_gb" in out and "mem_total_gb" in out and out["mem_total_gb"] > 0:
        out["mem_pct"] = round(min(100.0, max(0.0, out["mem_used_gb"] / out["mem_total_gb"] * 100.0)), 1)
    if "disk_pct" not in out and "disk_free_gb" in out and "disk_total_gb" in out and out["disk_total_gb"] > 0:
        out["disk_pct"] = round(
            min(100.0, max(0.0, (out["disk_total_gb"] - out["disk_free_gb"]) / out["disk_total_gb"] * 100.0)),
            1,
        )
    return out


def _clean_processes(raw: Any) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for bucket in ("by_cpu", "by_mem"):
        items = raw.get(bucket)
        if not isinstance(items, list):
            continue
        cleaned = []
        for it in items[:12]:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or "").strip()[:64]
            if not name:
                continue
            pid = _opt_int(it.get("pid"), 0, 10**8) or 0
            cpu = _opt_float(it.get("cpu_pct"), 1, 0.0, 6400.0) or 0.0
            mem = _opt_float(it.get("mem_mb"), 1, 0.0, 10**7) or 0.0
            cleaned.append({"pid": pid, "name": name, "cpu_pct": cpu, "mem_mb": mem})
        if cleaned:
            out[bucket] = cleaned
    return out


def _clean_services(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(raw.get("llm"), dict):
        llm = raw["llm"]
        out["llm"] = {
            "name": str(llm.get("name") or "本地模型").strip()[:48],
            "online": bool(llm.get("online")),
            "busy_slots": _opt_int(llm.get("busy_slots"), 0, 128) or 0,
            "total_slots": _opt_int(llm.get("total_slots"), 0, 128) or 0,
            "detail": str(llm.get("detail") or "").strip()[:64],
        }
    if isinstance(raw.get("demoapp"), dict):
        hk = raw["demoapp"]
        failed = [str(x).strip()[:32] for x in (hk.get("failed") or [])[:12] if str(x).strip()]
        out["demoapp"] = {
            "healthy": bool(hk.get("healthy")),
            "ok_count": _opt_int(hk.get("ok_count"), 0, 64) or 0,
            "total_count": _opt_int(hk.get("total_count"), 0, 64) or 0,
            "failed": failed,
        }
    if isinstance(raw.get("kettu"), dict):
        kt = raw["kettu"]
        out["kettu"] = {
            "active_sessions": _opt_int(kt.get("active_sessions"), 0, 256) or 0,
            "worker_online": bool(kt.get("worker_online")),
            "detail": str(kt.get("detail") or "").strip()[:64],
        }
    if isinstance(raw.get("units"), list):
        units = []
        for u in raw["units"][:12]:
            if not isinstance(u, dict):
                continue
            name = str(u.get("name") or "").strip()[:32]
            if not name:
                continue
            units.append({"name": name, "ok": bool(u.get("ok"))})
        if units:
            out["units"] = units
    if isinstance(raw.get("summary"), str) and raw["summary"].strip():
        out["summary"] = raw["summary"].strip()[:80]
    return out


def _services_summary(services: dict[str, Any]) -> str:
    if not services:
        return ""
    if services.get("summary"):
        return str(services["summary"])
    parts: list[str] = []
    llm = services.get("llm")
    if isinstance(llm, dict):
        if llm.get("online"):
            busy = int(llm.get("busy_slots") or 0)
            tot = int(llm.get("total_slots") or 0)
            if tot > 0:
                parts.append(f"模型 {busy}/{tot}" if busy > 0 else "模型空闲")
            else:
                parts.append("模型在线")
        else:
            parts.append("模型离线")
    hk = services.get("demoapp")
    if isinstance(hk, dict) and int(hk.get("total_count") or 0) > 0:
        ok = int(hk.get("ok_count") or 0)
        tot = int(hk.get("total_count") or 0)
        if ok == tot:
            parts.append(f"应用甲 {ok}/{tot}")
        else:
            failed = hk.get("failed") or []
            bad_txt = ",".join(failed[:2])
            parts.append(f"应用甲异常({bad_txt})" if bad_txt else f"应用甲 {ok}/{tot}")
    units = services.get("units")
    if isinstance(units, list) and units:
        ok_cnt = sum(1 for u in units if u.get("ok"))
        if ok_cnt == len(units):
            parts.append(f"服务 {ok_cnt}/{len(units)}")
        else:
            bad = [u["name"] for u in units if not u.get("ok")]
            bad_u = ",".join(bad[:2])
            parts.append(f"异常:{bad_u}")
    return " · ".join(parts)


def _persist_locked(force: bool = False) -> None:
    global _LAST_PERSIST_AT
    now_mono = time.monotonic()
    if not force and (now_mono - _LAST_PERSIST_AT) < PERSIST_INTERVAL_SEC:
        return
    _LAST_PERSIST_AT = now_mono
    p = _snapshot_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        # Persist compact records (drop heavy process lists on disk to keep write tiny)
        compact: dict[str, Any] = {}
        for nid, rec in _HOST_RECORDS.items():
            compact[nid] = {
                "node_id": nid,
                "source": rec.get("source") or "",
                "sampled_at_ms": rec.get("sampled_at_ms") or 0,
                "received_at_ms": rec.get("received_at_ms") or 0,
                "metrics": rec.get("metrics") or {},
                "services": rec.get("services") or {},
            }
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"records": compact}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def _ingest_one_locked(item: dict[str, Any], now_ms: int) -> bool:
    nid = normalize_node_id(item.get("node_id") or item.get("device_id"))
    if not nid:
        return False
    sampled_at_ms = _opt_int(item.get("sampled_at_ms"), 0, 10**15) or now_ms
    if sampled_at_ms > now_ms + 60_000:
        sampled_at_ms = now_ms
    if_newer = bool(item.get("if_newer"))
    prev = _HOST_RECORDS.get(nid)
    if if_newer and prev:
        prev_sampled = int(prev.get("sampled_at_ms") or 0)
        if prev_sampled >= sampled_at_ms:
            return False

    metrics = _clean_metrics(item.get("metrics"))
    services = _clean_services(item.get("services"))
    processes = _clean_processes(item.get("processes"))
    source = str(item.get("source") or "push").strip()[:48]

    # Preserve previous detailed fields if this update is a lightweight heartbeat
    if not metrics and prev and isinstance(prev.get("metrics"), dict):
        metrics = dict(prev["metrics"])
    if not services and prev and isinstance(prev.get("services"), dict):
        services = dict(prev["services"])
    if not processes and prev and isinstance(prev.get("processes"), dict):
        processes = dict(prev["processes"])

    _HOST_RECORDS[nid] = {
        "node_id": nid,
        "source": source,
        "sampled_at_ms": sampled_at_ms,
        "received_at_ms": now_ms,
        "metrics": metrics,
        "services": services,
        "processes": processes,
    }

    if "net_down_bps" in metrics or "net_up_bps" in metrics:
        hist = _HISTORY.setdefault(
            nid,
            {
                "down": deque([0.0] * HISTORY_LEN, maxlen=HISTORY_LEN),
                "up": deque([0.0] * HISTORY_LEN, maxlen=HISTORY_LEN),
            },
        )
        hist["down"].append(float(metrics.get("net_down_bps") or 0.0))
        hist["up"].append(float(metrics.get("net_up_bps") or 0.0))
    return True


def ingest_host_metrics(payload: dict[str, Any], now_ms: int | None = None) -> dict[str, Any]:
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    updated: list[str] = []
    with _LOCK:
        _ensure_loaded_locked()
        if isinstance(payload.get("nodes"), list):
            for entry in payload["nodes"][:16]:
                if isinstance(entry, dict) and _ingest_one_locked(entry, now):
                    nid = normalize_node_id(entry.get("node_id") or entry.get("device_id"))
                    if nid:
                        updated.append(nid)
        else:
            if _ingest_one_locked(payload, now):
                nid = normalize_node_id(payload.get("node_id") or payload.get("device_id"))
                if nid:
                    updated.append(nid)
        if updated:
            _persist_locked(force=False)
    return {"status": "ok", "updated": updated, "server_time_ms": now}


def _sample_local_mini_sync() -> dict[str, Any] | None:
    """Fast, zero-dependency local Mac mini snapshot (runs on background thread)."""
    try:
        out: dict[str, Any] = {}
        # 1. CPU via `top -l 2 -n 0 -s 1` (accurate instantaneous CPU%)
        p_top = subprocess.run(
            ["/usr/bin/top", "-l", "2", "-n", "0", "-s", "1"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if p_top.returncode == 0:
            cpu_lines = [ln for ln in p_top.stdout.splitlines() if ln.startswith("CPU usage:")]
            if cpu_lines:
                m_idle = re.search(r"([0-9]+(?:\.[0-9]+)?)%\s*idle", cpu_lines[-1])
                if m_idle:
                    out["cpu_pct"] = round(max(0.0, min(100.0, 100.0 - float(m_idle.group(1)))), 1)

        # 2. Memory via sysctl hw.memsize + vm_stat
        mem_bytes_raw = subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip()
        mem_bytes = int(mem_bytes_raw) if mem_bytes_raw.isdigit() else 0
        load_raw = subprocess.check_output(["/usr/sbin/sysctl", "-n", "vm.loadavg"], text=True, timeout=2).strip()
        load_parts = load_raw.replace("{", "").replace("}", "").split()
        if load_parts:
            out["load_1m"] = round(float(load_parts[0]), 2)
        vm_out = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=2)
        page_size = 16384
        pages: dict[str, int] = {}
        for idx, ln in enumerate(vm_out.splitlines()):
            if idx == 0:
                m_ps = re.search(r"([0-9]+)", ln)
                if m_ps:
                    page_size = int(m_ps.group(1))
            elif ":" in ln:
                k, _, v = ln.partition(":")
                v_clean = v.strip().rstrip(".")
                if v_clean.isdigit():
                    pages[k.strip()] = int(v_clean)
        if mem_bytes > 0:
            active = pages.get("Pages active", 0)
            wired = pages.get("Pages wired down", 0)
            comp = pages.get("Pages occupied by compressor", 0)
            purge = pages.get("Pages purgeable", 0)
            used_pages = max(wired + comp, active + wired + comp - min(active, purge))
            used_b = min(mem_bytes, used_pages * page_size)
            out["mem_total_gb"] = round(mem_bytes / (1024.0 ** 3), 2)
            out["mem_used_gb"] = round(used_b / (1024.0 ** 3), 2)
            out["mem_pct"] = round(used_b / mem_bytes * 100.0, 1)

        # 3. Disk via df -k /System/Volumes/Data
        df_out = subprocess.check_output(["/bin/df", "-k", "/System/Volumes/Data"], text=True, timeout=2)
        df_lines = df_out.strip().splitlines()
        if len(df_lines) >= 2:
            cols = df_lines[1].split()
            if len(cols) >= 4 and cols[1].isdigit() and cols[3].isdigit():
                tot_kb = int(cols[1])
                avail_kb = int(cols[3])
                used_kb = max(tot_kb - avail_kb, 0)
                if tot_kb > 0:
                    out["disk_total_gb"] = round(tot_kb / (1024.0 ** 2), 1)
                    out["disk_free_gb"] = round(avail_kb / (1024.0 ** 2), 1)
                    out["disk_pct"] = round(used_kb / tot_kb * 100.0, 1)
        return out if out else None
    except Exception:
        return None


def trigger_local_mini_refresh(enabled: bool = True) -> None:
    """Kick off non-blocking local Mac mini refresh if stale; never slows callers."""
    global _MINI_SAMPLING, _MINI_SAMPLE_AT
    if not enabled or os.uname().sysname != "Darwin":
        return
    now_mono = time.monotonic()
    with _LOCK:
        _ensure_loaded_locked()
        if _MINI_SAMPLING or (now_mono - _MINI_SAMPLE_AT) < MINI_REFRESH_SEC:
            return
        _MINI_SAMPLING = True

    def _worker() -> None:
        global _MINI_SAMPLING, _MINI_SAMPLE_AT
        try:
            snap = _sample_local_mini_sync()
            if snap:
                ingest_host_metrics(
                    {
                        "node_id": "mini",
                        "source": "local-mini",
                        "sampled_at_ms": int(time.time() * 1000),
                        "metrics": snap,
                    }
                )
        finally:
            with _LOCK:
                _MINI_SAMPLE_AT = time.monotonic()
                _MINI_SAMPLING = False

    threading.Thread(target=_worker, name="hge-mini-telemetry", daemon=True).start()


def get_node_summary(node_id: str, now_ms: int | None = None) -> dict[str, Any] | None:
    """Return compact summary for live-flow nodes list."""
    nid = normalize_node_id(node_id)
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    with _LOCK:
        _ensure_loaded_locked()
        rec = _HOST_RECORDS.get(nid)
        if not rec:
            return None
        metrics = rec.get("metrics") or {}
        compact_m: dict[str, Any] = {}
        for k in SUMMARY_METRIC_KEYS:
            if k in metrics:
                compact_m[k] = metrics[k]
        sampled_ms = int(rec.get("sampled_at_ms") or 0)
        received_ms = int(rec.get("received_at_ms") or sampled_ms)
        sample_age_sec = max(int((now - sampled_ms) / 1000), 0) if sampled_ms > 0 else None
        heartbeat_age_sec = max(int((now - received_ms) / 1000), 0) if received_ms > 0 else sample_age_sec
        return {
            "node_id": nid,
            "source": rec.get("source") or "",
            "sampled_at_ms": sampled_ms,
            "received_at_ms": received_ms,
            "sample_age_sec": sample_age_sec,
            "heartbeat_age_sec": heartbeat_age_sec,
            "metrics": compact_m,
            "services_summary": _services_summary(rec.get("services") or {}),
        }


def get_host_detail(node_id: str, now_ms: int | None = None) -> dict[str, Any]:
    """Return full host snapshot (including volumes, net history, services, processes)."""
    nid = normalize_node_id(node_id)
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    with _LOCK:
        _ensure_loaded_locked()
        rec = _HOST_RECORDS.get(nid)
        if not rec:
            return {
                "status": "ok",
                "available": False,
                "node_id": nid,
                "server_time_ms": now,
            }
        sampled_ms = int(rec.get("sampled_at_ms") or 0)
        received_ms = int(rec.get("received_at_ms") or sampled_ms)
        age_sec = max(int((now - received_ms) / 1000), 0) if received_ms > 0 else None
        sample_age_sec = max(int((now - sampled_ms) / 1000), 0) if sampled_ms > 0 else None
        hist = _HISTORY.get(nid)
        down_hist = list(hist["down"]) if hist else []
        up_hist = list(hist["up"]) if hist else []
        return {
            "status": "ok",
            "available": True,
            "node_id": nid,
            "source": rec.get("source") or "",
            "sampled_at_ms": sampled_ms,
            "received_at_ms": received_ms,
            "age_sec": age_sec,
            "sample_age_sec": sample_age_sec,
            "online": (age_sec is not None and age_sec <= 60),
            "metrics": dict(rec.get("metrics") or {}),
            "down_history": down_hist,
            "up_history": up_hist,
            "services": dict(rec.get("services") or {}),
            "services_summary": _services_summary(rec.get("services") or {}),
            "processes": dict(rec.get("processes") or {}),
            "server_time_ms": now,
        }
