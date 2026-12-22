"""External read-only quota telemetry store & cross-source reconciliation for HG Admin UI.

Ingests sanitized read-only quota snapshots from:
- cockpit: MacBook Cockpit Tools (Antigravity 4-pool live quotas across accounts, Codex history)
- magpie: MacBook Magpie (Cursor Ultra, TRAE CN Enterprise, Grok, Claude, Codex credits/reset cards, sub2api)
- t3_pool: WSL/MacBook T3 dispatch pool (ready / cooling / disabled — strictly separate from upstream balances)

Invariants:
- Never persists raw emails or credentials (emails masked + 12-char sha256 fingerprint).
- Never sums upstream quotas across sources; aligns by (provider, account_fp / unique masked email, workspace, window).
- Stale, past-reset, auth-error, or disconnected observations always yield remaining=None with an explicit reason.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import time
from typing import Any

import quota_entities
import unified_usage

SCHEMA_VERSION = "hg.external_quotas.v1"
JST = dt.timezone(dt.timedelta(hours=9))

ALLOWED_SOURCES = ("cockpit", "magpie", "t3_pool", "kettu")
SOURCE_LABELS = {
    "cockpit": "Cockpit Tools",
    "magpie": "Magpie",
    "t3_pool": "T3 调度池",
    "hg": "HG 网关",
    "kettu": "Kettu",
}
SOURCE_STALE_MS = {
    "cockpit": 30 * 60 * 1000,
    "magpie": 30 * 60 * 1000,
    "t3_pool": 15 * 60 * 1000,
    "hg": 60 * 60 * 1000,
    "kettu": 30 * 60 * 1000,
}
SHORT_WINDOW_STALE_MS = 6 * 3600 * 1000
WINDOW_STALE_MS = 24 * 3600 * 1000
BALANCE_STALE_MS = 7 * 86400 * 1000
SAMPLE_DIVERGE_MS = 10 * 60 * 1000
SHORT_WINDOWS = frozenset({"five_hour", "gemini_5h", "third_party_5h"})

PROVIDER_ALIASES: dict[str, tuple[str, str]] = {
    "antigravity": ("antigravity", "Antigravity"),
    "agy": ("antigravity", "Antigravity"),
    "claude": ("claude", "Claude"),
    "claude code": ("claude", "Claude"),
    "codex": ("codex", "Codex (GPT)"),
    "codex (gpt)": ("codex", "Codex (GPT)"),
    "chatgpt": ("codex", "Codex (GPT)"),
    "cursor": ("cursor", "Cursor"),
    "grok": ("grok", "Grok"),
    "xai": ("grok", "Grok"),
    "grok_subscription": ("grok", "Grok"),
    "trae": ("trae", "TRAE CN"),
    "trae-cn": ("trae", "TRAE CN"),
    "trae cn": ("trae", "TRAE CN"),
    "trae_enterprise": ("trae", "TRAE CN"),
    "sub2api-claude": ("sub2api-claude", "sub2api Claude"),
    "sub2api claude": ("sub2api-claude", "sub2api Claude"),
    "openrouter": ("openrouter", "OpenRouter"),
    "aistudio": ("aistudio", "AI Studio"),
    "google_aistudio": ("aistudio", "AI Studio"),
    "vertex": ("vertex", "Vertex AI"),
    "kimi": ("kimi", "Kimi"),
    "moonshot": ("kimi", "Kimi"),
    "devin": ("devin", "Devin"),
}

WINDOW_ALIASES: dict[str, tuple[str, str]] = {
    "five_hour": ("five_hour", "5 小时"),
    "5 hours": ("five_hour", "5 小时"),
    "5h": ("five_hour", "5 小时"),
    "5 小时": ("five_hour", "5 小时"),
    "daily": ("daily", "每日"),
    "每日": ("daily", "每日"),
    "weekly": ("weekly", "每周"),
    "seven_day": ("weekly", "每周"),
    "7 days": ("weekly", "每周"),
    "每周": ("weekly", "每周"),
    "monthly": ("monthly", "每月"),
    "billing": ("billing", "账单周期"),
    "gemini-5h": ("gemini_5h", "Gemini 5h"),
    "gemini_5h": ("gemini_5h", "Gemini 5h"),
    "gemini-weekly": ("gemini_weekly", "Gemini 每周"),
    "gemini_weekly": ("gemini_weekly", "Gemini 每周"),
    "3p-5h": ("third_party_5h", "Claude/GPT 5h"),
    "third_party_5h": ("third_party_5h", "Claude/GPT 5h"),
    "3p-weekly": ("third_party_weekly", "Claude/GPT 每周"),
    "third_party_weekly": ("third_party_weekly", "Claude/GPT 每周"),
    "seat usage": ("seat_usage", "席位用量"),
    "seat_usage": ("seat_usage", "席位用量"),
    "credits": ("credits", "点数"),
    "cursor models": ("cursor_models", "Cursor 模型"),
    "cursor_models": ("cursor_models", "Cursor 模型"),
    "other models": ("other_models", "其他模型"),
    "other_models": ("other_models", "其他模型"),
    "grok bot": ("grok_bot", "Grok Bot"),
    "grok_bot": ("grok_bot", "Grok Bot"),
    "free usage": ("free_usage", "免费赠送"),
    "free_usage": ("free_usage", "免费赠送"),
    "total": ("total", "总预算"),
    "total_budget": ("total_budget", "总预算"),
    "balance": ("balance", "余额/点数"),
    "reset_cards": ("reset_cards", "重置卡"),
    "channel": ("channel", "网关通道"),
    "five_hour_gemini_models": ("gemini_5h", "Gemini 5h"),
    "seven_day_gemini_models": ("gemini_weekly", "Gemini 每周"),
    "five_hour_claude_and_gpt_models": ("third_party_5h", "Claude/GPT 5h"),
    "seven_day_claude_and_gpt_models": ("third_party_weekly", "Claude/GPT 每周"),
    "auto": ("auto", "Auto 模型"),
}

# Non-PII 12-char sha256 email prefixes linking T3 instances to Antigravity/Cursor/Grok accounts.
DEFAULT_T3_LINKS: dict[str, dict[str, str]] = {
    "antigravity_demo1": {"provider": "antigravity", "account_fp": "f31c6beed4c5", "alias": "demo1"},
    "antigravity_demo2": {"provider": "antigravity", "account_fp": "f31c6beed4c5", "alias": "demo1"},
    "antigravity_blue": {"provider": "antigravity", "account_fp": "aaaaaaaaaaaa", "alias": "blue"},
    "antigravity": {"provider": "antigravity", "account_fp": "bbbbbbbbbbbb", "alias": "demo4"},
    "cursor-cli": {"provider": "cursor", "account_fp": "", "alias": "cursor"},
    "grok": {"provider": "grok", "account_fp": "", "alias": "grok"},
}

_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_MASKED_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]{1,4}(?:\.\.\.|…)@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_SAFE_FP_RE = re.compile(r"^[0-9a-f]{8,64}$")
_WORKSPACE_HEX_RE = re.compile(r"\b([0-9a-f]{8})\b", re.I)

SNAPSHOT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS external_quota_snapshots (
    source TEXT PRIMARY KEY,
    device_id TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    collected_at_ms INTEGER NOT NULL,
    received_at_ms INTEGER NOT NULL,
    ok INTEGER NOT NULL DEFAULT 1,
    error TEXT NOT NULL DEFAULT '',
    via TEXT NOT NULL DEFAULT '',
    items_count INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
"""


def _ensure_table(conn) -> None:
    conn.execute(SNAPSHOT_TABLE_SQL)


def mask_emails(text: Any) -> str:
    return _EMAIL_RE.sub(lambda m: f"{m.group(1)[:2]}…@{m.group(2)}", str(text or ""))


def email_fp(text: Any) -> str:
    m = _EMAIL_RE.search(str(text or ""))
    if not m:
        return ""
    norm = f"{m.group(1)}@{m.group(2)}".strip().lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


def _normalize_masked_email(text: Any) -> str:
    m = _MASKED_EMAIL_RE.search(str(text or ""))
    if not m:
        return ""
    return m.group(1).replace("...", "…").lower()


def _parse_ts_ms(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        if not math.isfinite(raw) or raw <= 0:
            return None
        return int(raw if raw > 1e11 else raw * 1000)
    if isinstance(raw, str) and raw.strip():
        try:
            d = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return int(d.timestamp() * 1000)
    return None


def _iso_utc(ms: int | None) -> str | None:
    if ms is None or ms <= 0:
        return None
    return dt.datetime.fromtimestamp(ms / 1000.0, tz=dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _num_or_none(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return round(n, 4) if math.isfinite(n) else None


def normalize_provider(raw: str) -> tuple[str, str]:
    s = str(raw or "").strip()
    hit = PROVIDER_ALIASES.get(s.lower())
    if hit:
        return hit
    canon = re.sub(r"[^a-z0-9_-]+", "_", s.lower()).strip("_") or "unknown"
    return canon, s or canon


def normalize_window(raw: str) -> tuple[str, str]:
    s = str(raw or "").strip()
    hit = WINDOW_ALIASES.get(s.lower()) or WINDOW_ALIASES.get(s)
    if hit:
        return hit
    canon = re.sub(r"[^a-z0-9_-]+", "_", s.lower()).strip("_") or "default"
    return canon, s or canon


def _sanitize_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    prov = str(raw.get("provider") or "").strip().lower()[:60]
    if not prov:
        return None
    raw_fp = str(raw.get("account_fp") or "").strip().lower()
    acct_fp = raw_fp if _SAFE_FP_RE.fullmatch(raw_fp) else email_fp(raw.get("account") or "")
    ws = str(raw.get("workspace") or "").strip().lower()[:60]
    if not ws and prov == "codex":
        m = _WORKSPACE_HEX_RE.search(str(raw.get("account") or ""))
        if m:
            ws = m.group(1).lower()
    obs_ms = _parse_ts_ms(raw.get("observed_at_ms") if raw.get("observed_at_ms") is not None else raw.get("observed_at"))
    rst_ms = _parse_ts_ms(raw.get("resets_at_ms") if raw.get("resets_at_ms") is not None else raw.get("resets_at"))
    return {
        "provider": prov,
        "provider_label": mask_emails(str(raw.get("provider_label") or prov).strip())[:80],
        "account_id": mask_emails(str(raw.get("account_id") or "").strip())[:80],
        "account": mask_emails(str(raw.get("account") or "").strip())[:120],
        "account_fp": acct_fp,
        "workspace": ws,
        "plan": mask_emails(str(raw.get("plan") or "").strip())[:60],
        "window": str(raw.get("window") or "").strip()[:60],
        "window_label": mask_emails(str(raw.get("window_label") or raw.get("window") or "").strip())[:80],
        "kind": str(raw.get("kind") or "window").strip().lower()[:32],
        "remaining": _num_or_none(raw.get("remaining")),
        "total": _num_or_none(raw.get("total")),
        "unit": str(raw.get("unit") or "").strip()[:24],
        "display": mask_emails(str(raw.get("display") or "").strip())[:120],
        "resets_at_ms": rst_ms,
        "observed_at_ms": obs_ms,
        "status": str(raw.get("status") or "").strip().lower()[:32],
        "error": mask_emails(str(raw.get("error") or "").strip())[:240],
    }


def _sanitize_t3_pool(raw: dict[str, Any]) -> dict[str, Any]:
    provs_out = []
    for p in (raw.get("providers") or [])[:40]:
        if not isinstance(p, dict):
            continue
        pname = str(p.get("provider") or "").strip()[:80]
        if not pname:
            continue
        provs_out.append({
            "rank": p.get("rank"),
            "provider": pname,
            "label": mask_emails(str(p.get("label") or pname).strip())[:80],
            "model": str(p.get("model") or "").strip()[:80],
            "state": str(p.get("state") or p.get("scheduler_state") or "unknown").strip()[:32],
            "cooldown_kind": str(p.get("cooldown_kind") or "").strip()[:32],
            "cooldown_remaining": str(p.get("cooldown_remaining") or "").strip()[:48],
            "cooldown_until": str(p.get("cooldown_until") or "").strip()[:48],
        })
    return {
        "profile": str(raw.get("profile") or "").strip()[:40],
        "allowed_providers": [str(x)[:80] for x in (raw.get("allowed_providers") or [])[:20]],
        "disabled": [str(x)[:80] for x in (raw.get("disabled") or [])[:20]],
        "disabled_until": {
            str(k)[:80]: str(v)[:48]
            for k, v in (raw.get("disabled_until") or {}).items()
        } if isinstance(raw.get("disabled_until"), dict) else {},
        "providers": provs_out,
    }


def ingest_external_quotas(body: dict[str, Any], *, now_ms: int | None = None) -> dict[str, Any]:
    """Ingest one or more external quota snapshots (cockpit / magpie / t3_pool)."""
    if not isinstance(body, dict):
        raise ValueError("invalid payload")
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    device_id = str(body.get("device_id") or "").strip()[:80]
    display_name = mask_emails(str(body.get("display_name") or device_id).strip())[:120]

    raw_list = body.get("snapshots") if isinstance(body.get("snapshots"), list) else [body]
    stored: list[dict[str, Any]] = []

    with unified_usage.connect(readonly=False) as conn:
        _ensure_table(conn)
        for snap in raw_list[:10]:
            if not isinstance(snap, dict):
                continue
            src = str(snap.get("source") or "").strip().lower()
            if src not in ALLOWED_SOURCES:
                raise ValueError(f"unsupported source: {src}")
            col_ms = _parse_ts_ms(snap.get("collected_at_ms") if snap.get("collected_at_ms") is not None else snap.get("collected_at")) or now
            via = mask_emails(str(snap.get("via") or SOURCE_LABELS.get(src, src)).strip())[:200]
            err = mask_emails(str(snap.get("error") or "").strip())[:400]
            dev = str(snap.get("device_id") or device_id).strip()[:80]
            disp = mask_emails(str(snap.get("display_name") or display_name or dev).strip())[:120]

            if err:
                # Preserve prior payload_json while marking ok=0 so UI can show stale/error honestly.
                conn.execute(
                    """INSERT INTO external_quota_snapshots
                       (source, device_id, display_name, collected_at_ms, received_at_ms, ok, error, via, items_count, payload_json)
                       VALUES (?, ?, ?, ?, ?, 0, ?, ?, 0, '{}')
                       ON CONFLICT(source) DO UPDATE SET
                         device_id=excluded.device_id, display_name=excluded.display_name,
                         collected_at_ms=excluded.collected_at_ms, received_at_ms=excluded.received_at_ms,
                         ok=0, error=excluded.error, via=excluded.via""",
                    (src, dev, disp, col_ms, now, err, via),
                )
                stored.append({"source": src, "ok": False, "error": err})
                continue

            if src == "t3_pool":
                pool_obj = snap.get("pool") if isinstance(snap.get("pool"), dict) else snap
                clean_payload = {
                    "schema": "t3.pool.v1",
                    "collected_at_ms": col_ms,
                    "pool": _sanitize_t3_pool(pool_obj),
                }
                items_cnt = len(clean_payload["pool"]["providers"]) + len(clean_payload["pool"]["disabled"])
            else:
                raw_items = snap.get("upstream_quotas")
                if not isinstance(raw_items, list):
                    raise ValueError(f"{src} missing upstream_quotas list")
                clean_items = [x for it in raw_items[:400] if isinstance(it, dict) and (x := _sanitize_item(it))]
                notes = [mask_emails(str(n).strip())[:200] for n in (snap.get("notes") or [])[:10] if str(n or "").strip()]
                clean_payload = {
                    "schema": f"{src}.quota.v1",
                    "collected_at_ms": col_ms,
                    "upstream_quotas": clean_items,
                    **({"notes": notes} if notes else {}),
                }
                items_cnt = len(clean_items)

            conn.execute(
                """INSERT INTO external_quota_snapshots
                   (source, device_id, display_name, collected_at_ms, received_at_ms, ok, error, via, items_count, payload_json)
                   VALUES (?, ?, ?, ?, ?, 1, '', ?, ?, ?)
                   ON CONFLICT(source) DO UPDATE SET
                     device_id=excluded.device_id, display_name=excluded.display_name,
                     collected_at_ms=excluded.collected_at_ms, received_at_ms=excluded.received_at_ms,
                     ok=1, error='', via=excluded.via, items_count=excluded.items_count,
                     payload_json=excluded.payload_json""",
                (src, dev, disp, col_ms, now, via, items_cnt, json.dumps(clean_payload, ensure_ascii=False)),
            )
            stored.append({"source": src, "ok": True, "items": items_cnt})
        conn.commit()

    # Synchronize ingested cockpit/magpie observations into the 4 normalized quota entity tables.
    try:
        snaps_now = load_snapshots()
        src_states_now = _eval_source_states(snaps_now, now)
        _, alias_map = quota_entities.load_governance_state()
        to_record: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        for s_item in stored:
            src = s_item["source"]
            if src not in ("cockpit", "magpie", "kettu") or not s_item.get("ok"):
                continue
            s_obj = snaps_now.get(src) or {}
            for it in (s_obj.get("payload") or {}).get("upstream_quotas") or []:
                if not isinstance(it, dict):
                    continue
                obs = _ext_item_to_obs(src, it, s_obj.get("collected_at_ms") or now)
                if not obs:
                    continue
                nkey = obs["source_native_key"]
                mapped = alias_map.get((src, nkey))
                eid = mapped["entity_id"] if mapped else quota_entities.default_entity_id(obs)
                ev = _eval_obs(obs, src_states_now, now)
                to_record.append((eid, obs, ev))
        if to_record:
            quota_entities.record_observations_to_store(to_record, now_ms=now)
    except Exception:
        pass
    return {"status": "ok", "stored": stored, "received_at_ms": now}


def load_snapshots() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    with unified_usage.connect(readonly=True) as conn:
        if conn is None:
            return out
        try:
            rows = conn.execute(
                """SELECT source, device_id, display_name, collected_at_ms, received_at_ms, ok, error, via, items_count, payload_json
                   FROM external_quota_snapshots"""
            ).fetchall()
        except Exception:
            return out
    for r in rows:
        try:
            payload = json.loads(r[9] or "{}")
        except ValueError:
            payload = {}
        out[str(r[0])] = {
            "source": str(r[0]),
            "device_id": str(r[1] or ""),
            "display_name": str(r[2] or ""),
            "collected_at_ms": int(r[3] or 0),
            "received_at_ms": int(r[4] or 0),
            "ok": bool(r[5]),
            "error": str(r[6] or ""),
            "via": str(r[7] or ""),
            "items_count": int(r[8] or 0),
            "payload": payload if isinstance(payload, dict) else {},
        }
    return out


def _eval_source_states(snaps: dict[str, dict[str, Any]], now_ms: int) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for src in ALLOWED_SOURCES:
        stale_ms = SOURCE_STALE_MS[src]
        s = snaps.get(src)
        if not s:
            out[src] = {
                "source": src,
                "label": SOURCE_LABELS[src],
                "state": "never_synced",
                "ok": False,
                "collected_at_ms": None,
                "received_at_ms": None,
                "age_ms": None,
                "device_id": "",
                "display_name": "",
                "via": "",
                "items_count": 0,
                "reason": "尚未收到端侧上报",
            }
            continue
        col_ms = int(s["collected_at_ms"] or 0)
        age_ms = max(0, now_ms - col_ms) if col_ms > 0 else None
        if not s["ok"]:
            st, reason = "error", s["error"] or "最近一次端侧采集失败"
        elif age_ms is None or age_ms > stale_ms:
            mins = int((age_ms or 0) // 60000)
            st, reason = "stale", f"同步已停更（上次 {mins} 分钟前，阈值 {stale_ms // 60000} 分钟）"
        else:
            st, reason = "fresh", ""
        out[src] = {
            "source": src,
            "label": SOURCE_LABELS[src],
            "state": st,
            "ok": st == "fresh",
            "collected_at_ms": col_ms or None,
            "received_at_ms": int(s["received_at_ms"] or 0) or None,
            "age_ms": age_ms,
            "device_id": s["device_id"],
            "display_name": s["display_name"],
            "via": s["via"],
            "items_count": s["items_count"],
            "reason": reason,
        }
    return out


def _ext_item_to_obs(src: str, it: dict[str, Any], fallback_obs_ms: int) -> dict[str, Any] | None:
    prov, prov_lbl = normalize_provider(str(it.get("provider") or it.get("provider_label") or ""))
    if not prov:
        return None
    kind = str(it.get("kind") or "window").lower()
    win, win_lbl = normalize_window(str(it.get("window") or it.get("window_label") or ("balance" if kind == "balance" else "default")))
    acct = str(it.get("account") or "").strip()
    ws = str(it.get("workspace") or "").strip().lower()
    plan = str(it.get("plan") or "").strip()
    seat_key = quota_entities.derive_seat_key(prov, ws, plan, acct)
    obs = {
        "source": src,
        "provider": prov,
        "provider_label": prov_lbl,
        "native_account_id": str(it.get("account_id") or "").strip(),
        "account_fp": str(it.get("account_fp") or "").strip().lower(),
        "account_masked": _normalize_masked_email(acct),
        "account_label": acct or str(it.get("account_id") or "")[:16],
        "workspace": ws,
        "seat_key": seat_key,
        "plan": plan,
        "window": win,
        "window_label": win_lbl,
        "kind": kind,
        "remaining": it.get("remaining"),
        "total": it.get("total"),
        "unit": str(it.get("unit") or ""),
        "display": str(it.get("display") or ""),
        "resets_at_ms": it.get("resets_at_ms"),
        "observed_at_ms": it.get("observed_at_ms") or fallback_obs_ms,
        "status": str(it.get("status") or ""),
        "error": str(it.get("error") or ""),
    }
    obs["source_native_key"] = quota_entities.make_source_native_key(obs)
    return obs


def _hg_entries_to_obs(
    hg_quota_report: dict[str, Any] | None,
    *,
    now_ms: int,
    include_all_providers: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(hg_quota_report, dict):
        return []
    out: list[dict[str, Any]] = []
    for entry in hg_quota_report.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        acct = entry.get("account") or {}
        if not acct.get("enabled", True):
            continue
        src_meta = entry.get("source") or {}
        canon_raw = str(src_meta.get("canonical_provider") or src_meta.get("provider") or "")
        prov, prov_lbl = normalize_provider(canon_raw)
        if not include_all_providers and prov not in ("grok", "claude", "codex", "antigravity", "trae"):
            continue
        raw_lbl = str(acct.get("label") or "")
        fp = email_fp(raw_lbl)
        masked_em = mask_emails(raw_lbl) if "@" in raw_lbl else _normalize_masked_email(raw_lbl)
        plan = str((entry.get("plan") or {}).get("tier") or (entry.get("plan") or {}).get("name") or "")
        ws = ""
        if prov == "codex":
            m = _WORKSPACE_HEX_RE.search(raw_lbl)
            if m:
                ws = m.group(1).lower()
            elif "个人" in str(acct.get("note") or ""):
                ws = "personal"
        seat_key = quota_entities.derive_seat_key(prov, ws, plan, f"{raw_lbl} {canon_raw}")
        native_id = str(acct.get("id") or "").strip()
        hg_note = mask_emails(str(acct.get("note") or "").strip())
        base_obs = {
            "source": "hg",
            "provider": prov,
            "provider_label": prov_lbl,
            "native_account_id": native_id,
            "hg_account_id": native_id,
            "account_fp": fp,
            "account_masked": _normalize_masked_email(masked_em),
            "account_label": masked_em or mask_emails(raw_lbl) or native_id[:16],
            "hg_note": hg_note,
            "workspace": ws,
            "seat_key": seat_key,
            "plan": plan,
        }
        nkey = quota_entities.make_source_native_key(base_obs)
        base_obs["source_native_key"] = nkey

        added = 0
        for w in entry.get("windows") or []:
            if not isinstance(w, dict):
                continue
            usage = w.get("usage") or {}
            rem = _num_or_none(usage.get("remaining_percent"))
            if rem is None:
                continue
            win_norm, win_lbl = normalize_window(str(w.get("window") or ""))
            rst_ms = _parse_ts_ms((w.get("reset") or {}).get("next_reset_at_ms"))
            obs_ms = _parse_ts_ms(w.get("sampled_at_ms")) or _parse_ts_ms(entry.get("sampled_at_ms")) or now_ms
            stale = bool(w.get("stale")) or str(w.get("data_quality") or "") == "stale"
            out.append({
                **base_obs,
                "window": win_norm,
                "window_label": win_lbl,
                "kind": "window",
                "remaining": rem,
                "total": 100.0,
                "unit": "%",
                "display": "",
                "resets_at_ms": rst_ms,
                "observed_at_ms": obs_ms,
                "status": "stale" if stale else "",
                "error": str(w.get("stale_reason") or "") if stale else "",
            })
            added += 1
        credits = entry.get("credits")
        if isinstance(credits, dict) and (credits.get("unlimited") or credits.get("balance") is not None):
            unlim = bool(credits.get("unlimited"))
            bal = _num_or_none(credits.get("balance"))
            disp = "无限" if unlim else (f"{bal:,.2f} credits" if bal is not None else "")
            if disp:
                out.append({
                    **base_obs,
                    "window": "credits",
                    "window_label": "额外额度",
                    "kind": "balance",
                    "remaining": bal,
                    "total": None,
                    "unit": "credits",
                    "display": disp,
                    "resets_at_ms": None,
                    "observed_at_ms": _parse_ts_ms(entry.get("sampled_at_ms")) or now_ms,
                    "status": "ok",
                    "error": "",
                })
                added += 1
        if include_all_providers and added == 0:
            obs_ms = _parse_ts_ms(entry.get("sampled_at_ms")) or now_ms
            out.append({
                **base_obs,
                "window": "channel",
                "window_label": "网关通道",
                "kind": "channel_status",
                "remaining": None,
                "total": None,
                "unit": "",
                "display": f"{mask_emails(raw_lbl) or prov_lbl} 在线",
                "resets_at_ms": None,
                "observed_at_ms": obs_ms,
                "status": "ok",
                "error": "",
            })
    return out


def _eval_obs(obs: dict[str, Any], src_states: dict[str, dict[str, Any]], now_ms: int) -> dict[str, Any]:
    src = str(obs["source"])
    ss = src_states.get(src)
    obs_ms = obs.get("observed_at_ms")
    rst_ms = obs.get("resets_at_ms")
    raw_rem = _num_or_none(obs.get("remaining"))
    raw_tot = _num_or_none(obs.get("total"))
    unit = str(obs.get("unit") or "")
    display = str(obs.get("display") or "")
    err = str(obs.get("error") or "")
    raw_st = str(obs.get("status") or "")
    kind = str(obs.get("kind") or "window")
    win = str(obs.get("window") or "")
    age_ms = max(0, now_ms - obs_ms) if isinstance(obs_ms, int) and obs_ms > 0 else None
    max_age = BALANCE_STALE_MS if kind in ("balance", "reset_cards") else (SHORT_WINDOW_STALE_MS if win in SHORT_WINDOWS else WINDOW_STALE_MS)

    usable, st, reason = True, "ok", ""
    if raw_st == "auth_error" or (err and ("sign-in" in err.lower() or "expired" in err.lower() or "auth" in err.lower())):
        usable, st, reason = False, "auth_error", err or "账号登录已过期"
    elif raw_st == "stale":
        usable, st, reason = False, "stale", err or "读数已过期"
    elif err:
        usable, st, reason = False, "error", err
    elif ss is not None and ss["state"] == "error":
        usable, st, reason = False, "source_error", f"{ss['label']} 同步失败（{ss['reason']}）"
    elif ss is not None and ss["state"] == "stale":
        usable, st, reason = False, "stale", f"{ss['label']} 同步已停更，旧读数不作数"
    elif rst_ms is not None and kind == "window" and rst_ms <= now_ms:
        usable, st, reason = False, "past_reset", "已过重置时间，旧读数不再代表当前余量"
    elif age_ms is not None and age_ms > max_age:
        usable, st, reason = False, "stale", f"读数已过有效期（采样于 {age_ms // 3600000} 小时前）"
    elif raw_rem is None and not display:
        usable, st, reason = False, "unknown", "上游未提供可核实额度"
    elif raw_rem is not None:
        if raw_rem <= 0:
            st = "exhausted"
        elif (unit == "%" and raw_rem <= 20.0) or (raw_tot and raw_tot > 0 and raw_rem / raw_tot <= 0.2):
            st = "low"

    return {
        "source": src,
        "source_label": SOURCE_LABELS.get(src, src),
        "usable": usable,
        "status": st,
        "remaining": raw_rem if usable else None,
        "raw_remaining": raw_rem,
        "total": raw_tot,
        "unit": unit,
        "display": display if usable else "",
        "resets_at_ms": rst_ms,
        "resets_at": _iso_utc(rst_ms),
        "observed_at_ms": obs_ms,
        "observed_at": _iso_utc(obs_ms),
        "reason": reason,
    }


def _reconcile_window(win: str, win_lbl: str, kind: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    prio = {"hg": 1, "cockpit": 2, "magpie": 3, "kettu": 4}
    usable = [x for x in items if x["usable"]]
    if not usable:
        rank = {"auth_error": 0, "past_reset": 1, "source_error": 2, "stale": 3, "unknown": 4, "error": 5}
        best = sorted(items, key=lambda x: (rank.get(x["status"], 9), -(x["observed_at_ms"] or 0)))[0]
        return {
            "window": win,
            "window_label": win_lbl,
            "kind": kind,
            "status": best["status"],
            "remaining": None,
            "total": best["total"],
            "unit": best["unit"],
            "display": "",
            "resets_at_ms": best["resets_at_ms"],
            "resets_at": best["resets_at"],
            "observed_at_ms": best["observed_at_ms"],
            "observed_at": best["observed_at"],
            "primary_source": None,
            "reconciliation": "no_valid_reading",
            "reconciliation_note": "",
            "reason": best["reason"] or "暂无可用新鲜读数",
            "observations": items,
        }

    # Authority beats tiny clock skew (< 3 min); beyond 3 min, newer reading wins.
    newest_ms = max((x["observed_at_ms"] or 0) for x in usable)
    usable.sort(key=lambda x: (
        0 if newest_ms - (x["observed_at_ms"] or 0) <= 180_000 else 1,
        prio.get(x["source"], 9) if newest_ms - (x["observed_at_ms"] or 0) <= 180_000 else 0,
        -(x["observed_at_ms"] or 0),
        prio.get(x["source"], 9),
    ))
    primary = usable[0]
    by_src: dict[str, dict[str, Any]] = {}
    for x in usable:
        by_src.setdefault(x["source"], x)
    peers = list(by_src.values())
    recon, recon_note = "single_source", ""
    if len(peers) >= 2:
        nums = [(p["source"], p["remaining"], p["observed_at_ms"], p["unit"]) for p in peers if p["remaining"] is not None]
        if len(nums) >= 2 and len({n[3] for n in nums}) == 1:
            vals = [n[1] for n in nums]
            tol = 2.0 if primary["unit"] == "%" else 0.01
            times = [n[2] for n in nums if n[2]]
            gap_ms = (max(times) - min(times)) if len(times) >= 2 else 0
            if max(vals) - min(vals) <= tol:
                recon = "consistent"
                recon_note = "多源一致（已按同号对齐，未重复累计）"
            elif gap_ms >= SAMPLE_DIVERGE_MS:
                recon = "diverged_by_sample_time"
                parts = []
                for s_name, val, t_ms, u in nums:
                    hhmm = dt.datetime.fromtimestamp(t_ms / 1000.0, tz=JST).strftime("%H:%M") if t_ms else "?"
                    parts.append(f"{SOURCE_LABELS.get(s_name, s_name)}({hhmm})={val:g}{u}")
                recon_note = f"{' vs '.join(parts)}（采样时差，采用更新的 {primary['source_label']}）"
            else:
                recon = "diverged"
                parts = [f"{SOURCE_LABELS.get(s_name, s_name)}={val:g}{u}" for s_name, val, _, u in nums]
                recon_note = f"相近采样存在分歧（{' vs '.join(parts)}），优先 {primary['source_label']}"
        else:
            recon = "consistent"

    return {
        "window": win,
        "window_label": win_lbl,
        "kind": kind,
        "status": primary["status"],
        "remaining": primary["remaining"],
        "total": primary["total"],
        "unit": primary["unit"],
        "display": primary["display"],
        "resets_at_ms": primary["resets_at_ms"],
        "resets_at": primary["resets_at"],
        "observed_at_ms": primary["observed_at_ms"],
        "observed_at": primary["observed_at"],
        "primary_source": primary["source"],
        "primary_source_label": primary["source_label"],
        "reconciliation": recon,
        "reconciliation_note": recon_note,
        "reason": "",
        "observations": items,
    }


def build_external_quota_view(
    hg_quota_report: dict[str, Any] | None = None,
    *,
    snaps: dict[str, dict[str, Any]] | None = None,
    now_ms: int | None = None,
    mask_pii: bool = False,
) -> dict[str, Any]:
    """Build reconciled external quotas & T3 dispatch pool view for HG UI and /api/quotas."""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    raw_snaps = load_snapshots() if snaps is None else snaps
    src_states = _eval_source_states(raw_snaps, now)

    raw_obs: list[dict[str, Any]] = []
    for src in ("cockpit", "magpie", "kettu"):
        s = raw_snaps.get(src)
        if not s:
            continue
        p = s.get("payload") or {}
        for it in p.get("upstream_quotas") or []:
            if not isinstance(it, dict):
                continue
            prov, prov_lbl = normalize_provider(str(it.get("provider") or it.get("provider_label") or ""))
            kind = str(it.get("kind") or "window").lower()
            win, win_lbl = normalize_window(str(it.get("window") or it.get("window_label") or ("balance" if kind == "balance" else "default")))
            acct = str(it.get("account") or "").strip()
            raw_obs.append({
                "source": src,
                "provider": prov,
                "provider_label": prov_lbl,
                "account_fp": str(it.get("account_fp") or "").strip().lower(),
                "account_masked": _normalize_masked_email(acct),
                "account_label": acct or str(it.get("account_id") or "")[:16],
                "workspace": str(it.get("workspace") or "").strip().lower(),
                "plan": str(it.get("plan") or "").strip(),
                "window": win,
                "window_label": win_lbl,
                "kind": kind,
                "remaining": it.get("remaining"),
                "total": it.get("total"),
                "unit": str(it.get("unit") or ""),
                "display": str(it.get("display") or ""),
                "resets_at_ms": it.get("resets_at_ms"),
                "observed_at_ms": it.get("observed_at_ms") or s.get("collected_at_ms"),
                "status": str(it.get("status") or ""),
                "error": str(it.get("error") or ""),
            })

    # Include HG native entries for cross-source reconciliation on shared providers (Grok/Claude/Codex/Antigravity/TRAE).
    hg_obs = _hg_entries_to_obs(hg_quota_report, now_ms=now)
    all_obs = raw_obs + hg_obs
    evals = [_eval_obs(o, src_states, now) for o in all_obs]

    # Group accounts safely: exact account_fp first, unique masked email second, never collide same prefix.
    groups: dict[str, dict[str, Any]] = {}
    deferred: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for o, ev in zip(all_obs, evals):
        if o["account_fp"]:
            ws_sfx = f":{o['workspace']}" if o["workspace"] else ""
            gkey = f"{o['provider']}:fp:{o['account_fp']}{ws_sfx}"
            g = groups.setdefault(gkey, {
                "provider": o["provider"], "provider_label": o["provider_label"],
                "account_key": gkey, "account_fp": o["account_fp"],
                "account_masked": o["account_masked"], "workspace": o["workspace"],
                "account_label": o["account_label"], "plan": o["plan"],
                "match_confidence": "exact_fp", "pairs": [],
            })
            if not g["plan"] and o["plan"]:
                g["plan"] = o["plan"]
            g["pairs"].append((o, ev))
        else:
            deferred.append((o, ev))

    for o, ev in deferred:
        prov, masked_em, ws = o["provider"], o["account_masked"], o["workspace"]
        hit = None
        conf = "single_source"
        if masked_em:
            cands = [g for g in groups.values() if g["provider"] == prov and g["account_masked"] == masked_em and g["workspace"] == ws]
            if len(cands) == 1:
                hit = cands[0]
                conf = "unique_masked_email"
        if hit is not None:
            if not hit["plan"] and o["plan"]:
                hit["plan"] = o["plan"]
            hit["pairs"].append((o, ev))
        else:
            ws_sfx = f":{ws}" if ws else ""
            gkey = f"{prov}:raw:{(masked_em or o['account_label'] or 'default').lower()}{ws_sfx}"
            g = groups.setdefault(gkey, {
                "provider": prov, "provider_label": o["provider_label"],
                "account_key": gkey, "account_fp": "", "account_masked": masked_em,
                "workspace": ws, "account_label": o["account_label"], "plan": o["plan"],
                "match_confidence": conf, "pairs": [],
            })
            g["pairs"].append((o, ev))

    accounts_out: list[dict[str, Any]] = []
    for g in groups.values():
        ext_sources = {ev["source"] for _, ev in g["pairs"] if ev["source"] != "hg"}
        if not ext_sources:
            continue  # Pure HG accounts already live in HG's native quota grid.
        win_b: dict[tuple[str, str], list[dict[str, Any]]] = {}
        bal_b: dict[tuple[str, str], list[dict[str, Any]]] = {}
        wlabels: dict[tuple[str, str], str] = {}
        for o, ev in g["pairs"]:
            k = (o["window"], o["kind"])
            wlabels[k] = o["window_label"] or o["window"]
            (bal_b if o["kind"] in ("balance", "reset_cards") else win_b).setdefault(k, []).append(ev)
        wins = [_reconcile_window(w, wlabels[(w, k)], k, items) for (w, k), items in sorted(win_b.items())]
        bals = [_reconcile_window(w, wlabels[(w, k)], k, items) for (w, k), items in sorted(bal_b.items())]
        accounts_out.append({
            "provider": g["provider"],
            "provider_label": g["provider_label"],
            "account_key": g["account_key"],
            "account_label": mask_emails(g["account_label"]) if mask_pii else g["account_label"],
            "account_fp": g["account_fp"],
            "workspace": g["workspace"],
            "plan": g["plan"],
            "sources": sorted({ev["source"] for _, ev in g["pairs"]}),
            "windows": wins,
            "balances": bals,
        })
    accounts_out.sort(key=lambda a: (a["provider"], a["account_label"], a["account_key"]))

    # Group into provider tiles (for HG overview) + cross-source checks (where HG and external overlap).
    prov_order = ["antigravity", "cursor", "trae", "codex", "sub2api-claude", "grok", "claude"]
    by_prov: dict[str, list[dict[str, Any]]] = {}
    for a in accounts_out:
        by_prov.setdefault(a["provider"], []).append(a)

    provider_tiles: list[dict[str, Any]] = []
    cross_checks: list[dict[str, Any]] = []
    ordered_provs = [p for p in prov_order if p in by_prov] + sorted(p for p in by_prov if p not in prov_order)

    for prov in ordered_provs:
        alist = by_prov[prov]
        all_sources = sorted({s for a in alist for s in a["sources"]})
        plans = [a["plan"] for a in alist if a.get("plan")]
        # Aggregate per-window stats across fresh usable windows in this provider
        win_agg: dict[str, dict[str, Any]] = {}
        bal_lines: list[dict[str, Any]] = []
        issue_count = 0
        for a in alist:
            if any(w["status"] in ("auth_error", "source_error") for w in a["windows"]):
                issue_count += 1
            for w in a["windows"]:
                if len({o["source"] for o in w["observations"] if o["usable"]}) >= 2:
                    cross_checks.append({
                        "provider": prov,
                        "provider_label": alist[0]["provider_label"],
                        "account_label": a["account_label"],
                        "window": w["window"],
                        "window_label": w["window_label"],
                        "remaining": w["remaining"],
                        "unit": w["unit"],
                        "primary_source": w["primary_source"],
                        "reconciliation": w["reconciliation"],
                        "note": w["reconciliation_note"],
                    })
                if w["primary_source"] is None or w["remaining"] is None:
                    continue
                cur = win_agg.setdefault(w["window"], {
                    "window": w["window"], "window_label": w["window_label"],
                    "vals": [], "unit": w["unit"], "display": w["display"],
                    "earliest_reset_ms": None, "latest_obs_ms": 0,
                })
                cur["vals"].append(w["remaining"])
                if w["resets_at_ms"] and (cur["earliest_reset_ms"] is None or w["resets_at_ms"] < cur["earliest_reset_ms"]):
                    cur["earliest_reset_ms"] = w["resets_at_ms"]
                if (w["observed_at_ms"] or 0) > cur["latest_obs_ms"]:
                    cur["latest_obs_ms"] = w["observed_at_ms"] or 0
            for b in a["balances"]:
                if b["primary_source"] is not None:
                    bal_lines.append({
                        "label": b["window_label"],
                        "display": b["display"] or (f"{b['remaining']:g} {b['unit']}".strip() if b["remaining"] is not None else "—"),
                        "remaining": b["remaining"],
                        "unit": b["unit"],
                        "observed_at_ms": b["observed_at_ms"],
                        "account_label": a["account_label"],
                    })

        w_rank = ["gemini_5h", "gemini_weekly", "cursor_models", "seat_usage", "five_hour", "weekly", "other_models", "grok_bot", "credits", "total", "third_party_5h", "third_party_weekly"]
        win_summaries = []
        for wk, st_obj in sorted(win_agg.items(), key=lambda kv: (w_rank.index(kv[0]) if kv[0] in w_rank else 99, kv[0])):
            vals = st_obj["vals"]
            win_summaries.append({
                "window": wk,
                "window_label": st_obj["window_label"],
                "avg": round(sum(vals) / len(vals), 1),
                "min": round(min(vals), 1),
                "max": round(max(vals), 1),
                "count": len(vals),
                "unit": st_obj["unit"],
                "display": st_obj["display"] if len(vals) == 1 else "",
                "earliest_reset_ms": st_obj["earliest_reset_ms"],
                "latest_obs_ms": st_obj["latest_obs_ms"] or None,
            })

        provider_tiles.append({
            "provider": prov,
            "provider_label": alist[0]["provider_label"],
            "sources": all_sources,
            "source_labels": [SOURCE_LABELS.get(s, s) for s in all_sources],
            "account_count": len(alist),
            "issue_count": issue_count,
            "plan": plans[0] if plans else "",
            "windows": win_summaries,
            "balances": bal_lines[:4],
            "accounts": alist,
        })

    # T3 Dispatch Pool (strictly separated from upstream balances; linked by account_fp when fresh).
    t3_state = src_states["t3_pool"]
    t3_snap = raw_snaps.get("t3_pool")
    t3_pool_raw = ((t3_snap or {}).get("payload") or {}).get("pool") if isinstance(t3_snap, dict) else None
    t3_providers_out: list[dict[str, Any]] = []
    if isinstance(t3_pool_raw, dict):
        disabled_set = set(t3_pool_raw.get("disabled") or [])
        seen_p: set[str] = set()

        def _link_upstream(pname: str):
            lk = DEFAULT_T3_LINKS.get(pname)
            if not lk:
                return None, [], ""
            lprov, lfp = lk["provider"], lk["account_fp"]
            acct = None
            if lfp:
                acct = next((a for a in accounts_out if a["provider"] == lprov and a["account_fp"] == lfp), None)
            else:
                same = [a for a in accounts_out if a["provider"] == lprov]
                if len(same) == 1:
                    acct = same[0]
            wins_ok = []
            if acct:
                for w in acct["windows"]:
                    if w["primary_source"] is not None and w["remaining"] is not None:
                        wins_ok.append({
                            "window": w["window"],
                            "window_label": w["window_label"],
                            "remaining": w["remaining"],
                            "unit": w["unit"],
                            "resets_at_ms": w["resets_at_ms"],
                            "primary_source": w["primary_source"],
                            "observed_at_ms": w["observed_at_ms"],
                        })
            return acct, wins_ok, lk.get("alias", "")

        for p in t3_pool_raw.get("providers") or []:
            pname = str(p.get("provider") or "")
            if not pname:
                continue
            seen_p.add(pname)
            sched_st = str(p.get("state") or ("disabled" if pname in disabled_set else "unknown"))
            acct, wins_ok, alias = _link_upstream(pname)
            proven = bool(wins_ok)
            if t3_state["state"] != "fresh":
                note = f"T3 调度池同步已过期（{t3_state['reason']}），状态仅供参考"
            elif sched_st == "ready" and not proven:
                note = "ready 仅表示调度池未冷却，当前缺少新鲜上游额度读数，不能证明上游有余额"
            elif proven:
                note = "已关联上游新鲜额度（调度冷却态与上游余额为独立信号）"
            else:
                note = "调度池状态与上游余额相互独立"
            t3_providers_out.append({
                "rank": p.get("rank"),
                "provider": pname,
                "label": p.get("label") or pname,
                "model": p.get("model") or "",
                "scheduler_state": sched_st,
                "cooldown_kind": p.get("cooldown_kind") or "",
                "cooldown_remaining": p.get("cooldown_remaining") or "",
                "cooldown_until": p.get("cooldown_until") or "",
                "linked_account_key": acct["account_key"] if acct else "",
                "linked_account_label": acct["account_label"] if acct else alias,
                "upstream_quota_proven": proven,
                "upstream_windows": wins_ok,
                "note": note,
            })

        for dname in sorted(disabled_set - seen_p):
            acct, wins_ok, alias = _link_upstream(dname)
            t3_providers_out.append({
                "rank": None,
                "provider": dname,
                "label": dname,
                "model": "",
                "scheduler_state": "disabled",
                "cooldown_kind": "disabled",
                "cooldown_remaining": "",
                "cooldown_until": str((t3_pool_raw.get("disabled_until") or {}).get(dname) or ""),
                "linked_account_key": acct["account_key"] if acct else "",
                "linked_account_label": acct["account_label"] if acct else alias,
                "upstream_quota_proven": bool(wins_ok),
                "upstream_windows": wins_ok,
                "note": "调度池策略禁用（禁用不等于上游额度耗尽）",
            })

    dispatch_pool = {
        "state": t3_state["state"],
        "ok": t3_state["ok"],
        "collected_at_ms": t3_state["collected_at_ms"],
        "device_id": t3_state["device_id"],
        "display_name": t3_state["display_name"],
        "reason": t3_state["reason"],
        "profile": str((t3_pool_raw or {}).get("profile") or ""),
        "allowed_providers": list((t3_pool_raw or {}).get("allowed_providers") or []),
        "disabled": list((t3_pool_raw or {}).get("disabled") or []),
        "providers": t3_providers_out,
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _iso_utc(now),
        "generated_at_ms": now,
        "sources": src_states,
        "providers": provider_tiles,
        "cross_source_checks": cross_checks,
        "dispatch_pool": dispatch_pool,
    }


def _entity_display_name(
    prov: str,
    alias: str,
    seat: str,
    masked_em: str,
    raw_label: str,
    hg_note: str,
    fp: str,
) -> str:
    if alias:
        return alias
    def_alias = quota_entities.DEFAULT_ENTITY_ALIASES.get((prov, fp), "")
    if def_alias:
        return def_alias
    if prov == "trae" and seat == "enterprise_cn":
        return "TRAE CN 企业版"
    if prov == "codex" and seat:
        base = masked_em or raw_label or "Codex"
        return f"{base} · {seat}"
    if hg_note:
        return f"{masked_em or raw_label} · {hg_note}"
    return masked_em or raw_label or prov


def build_unified_quota_view(
    hg_quota_report: dict[str, Any] | None = None,
    *,
    snaps: dict[str, dict[str, Any]] | None = None,
    now_ms: int | None = None,
    mask_pii: bool = False,
) -> dict[str, Any]:
    """Build the single deduplicated quota view replacing the legacy dual-wall layout.

    Combines HG native entries + Cockpit + Magpie + T3 dispatch pool under canonical entity_ids,
    applying persisted aliases and manual_bind / manual_split governance mappings.
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    raw_snaps = load_snapshots() if snaps is None else snaps
    src_states = _eval_source_states(raw_snaps, now)
    hg_entries = (hg_quota_report or {}).get("entries") if isinstance(hg_quota_report, dict) else []
    src_states["hg"] = {
        "source": "hg",
        "label": SOURCE_LABELS["hg"],
        "state": "fresh" if hg_entries is not None else "never_synced",
        "ok": True,
        "collected_at_ms": now,
        "received_at_ms": now,
        "age_ms": 0,
        "device_id": "macmini",
        "display_name": "HG 网关",
        "via": "本地实时快照",
        "items_count": len(hg_entries or []),
        "reason": "",
    }

    persisted_entities, persisted_aliases = quota_entities.load_governance_state()
    burn_map = quota_entities.load_burn_estimates(now)

    raw_obs: list[dict[str, Any]] = []
    for src in ("cockpit", "magpie", "kettu"):
        s = raw_snaps.get(src)
        if not s:
            continue
        for it in (s.get("payload") or {}).get("upstream_quotas") or []:
            if not isinstance(it, dict):
                continue
            o = _ext_item_to_obs(src, it, s.get("collected_at_ms") or now)
            if o:
                raw_obs.append(o)
    hg_obs = _hg_entries_to_obs(hg_quota_report, now_ms=now, include_all_providers=True)
    all_obs = hg_obs + raw_obs
    evals = [_eval_obs(o, src_states, now) for o in all_obs]

    # Resolve canonical entity_id: manual_bind/manual_split > fp+seat / TRAE enterprise > unique masked email.
    groups: dict[str, dict[str, Any]] = {}
    deferred: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def _add_to_group(eid: str, o: dict[str, Any], ev: dict[str, Any], match_kind: str) -> None:
        g = groups.setdefault(eid, {
            "entity_id": eid,
            "provider": o["provider"],
            "provider_label": o["provider_label"],
            "account_fp": o["account_fp"],
            "seat_key": o["seat_key"],
            "account_masked": o["account_masked"],
            "account_label": o["account_label"],
            "hg_note": o.get("hg_note") or "",
            "hg_account_id": o.get("hg_account_id") or "",
            "plan": o["plan"],
            "native_keys": {},
            "pairs": [],
        })
        if not g["account_fp"] and o["account_fp"]:
            g["account_fp"] = o["account_fp"]
        if not g["seat_key"] and o["seat_key"]:
            g["seat_key"] = o["seat_key"]
        if not g["account_masked"] and o["account_masked"]:
            g["account_masked"] = o["account_masked"]
        if not g["hg_account_id"] and o.get("hg_account_id"):
            g["hg_account_id"] = o["hg_account_id"]
        if not g["hg_note"] and o.get("hg_note"):
            g["hg_note"] = o["hg_note"]
        if not g["plan"] and o["plan"]:
            g["plan"] = o["plan"]
        nk = (o["source"], o["source_native_key"])
        prev_nk = g["native_keys"].get(nk)
        if prev_nk is None or match_kind in ("manual_bind", "manual_split"):
            g["native_keys"][nk] = {
                "source": o["source"],
                "source_label": SOURCE_LABELS.get(o["source"], o["source"]),
                "source_native_key": o["source_native_key"],
                "label": o["account_label"],
                "match_kind": match_kind,
            }
        g["pairs"].append((o, ev))

    for o, ev in zip(all_obs, evals):
        mapped = persisted_aliases.get((o["source"], o["source_native_key"]))
        if mapped and mapped.get("match_kind") in ("manual_bind", "manual_split"):
            _add_to_group(mapped["entity_id"], o, ev, mapped["match_kind"])
        elif o["provider"] == "trae" and o["seat_key"] == "enterprise_cn":
            _add_to_group("trae:enterprise_cn", o, ev, "auto_enterprise")
        elif o["account_fp"]:
            _add_to_group(quota_entities.default_entity_id(o), o, ev, "auto_fp")
        else:
            deferred.append((o, ev))

    for o, ev in deferred:
        prov, masked_em, seat = o["provider"], o["account_masked"], o["seat_key"]
        hit_eid = None
        if masked_em:
            cands = [
                eid for eid, g in groups.items()
                if g["provider"] == prov and g["account_masked"] == masked_em and g["seat_key"] == seat
            ]
            if len(cands) == 1:
                hit_eid = cands[0]
        if hit_eid:
            _add_to_group(hit_eid, o, ev, "auto_unique_email")
        else:
            _add_to_group(quota_entities.default_entity_id(o), o, ev, "single_source")

    # Build normalized entity objects + T3 dispatch pool map.
    t3_state = src_states["t3_pool"]
    t3_snap = raw_snaps.get("t3_pool")
    t3_pool_raw = ((t3_snap or {}).get("payload") or {}).get("pool") if isinstance(t3_snap, dict) else None

    entities_out: list[dict[str, Any]] = []
    cross_checks: list[dict[str, Any]] = []
    for eid, g in groups.items():
        win_b: dict[tuple[str, str], list[dict[str, Any]]] = {}
        bal_b: dict[tuple[str, str], list[dict[str, Any]]] = {}
        chan_notes: list[str] = []
        wlabels: dict[tuple[str, str], str] = {}
        for o, ev in g["pairs"]:
            if o["kind"] == "channel_status":
                if o.get("display"):
                    chan_notes.append(str(o["display"]))
                continue
            k = (o["window"], o["kind"])
            wlabels[k] = o["window_label"] or o["window"]
            (bal_b if o["kind"] in ("balance", "reset_cards", "free_usage") or o["window"] in ("free_usage", "reset_cards", "balance") else win_b).setdefault(k, []).append(ev)

        w_rank = ["gemini_5h", "gemini_weekly", "cursor_models", "seat_usage", "five_hour", "daily", "weekly", "other_models", "grok_bot", "credits", "total_budget", "total", "third_party_5h", "third_party_weekly"]
        wins: list[dict[str, Any]] = []
        for (w, k), items in sorted(win_b.items(), key=lambda kv: (w_rank.index(kv[0][0]) if kv[0][0] in w_rank else 99, kv[0][0])):
            rw = _reconcile_window(w, wlabels[(w, k)], k, items)
            burn = burn_map.get((eid, w))
            if burn and rw["remaining"] is not None:
                rw["burn_estimate"] = burn
            wins.append(rw)
        bals = [_reconcile_window(w, wlabels[(w, k)], k, items) for (w, k), items in sorted(bal_b.items())]

        saved = persisted_entities.get(eid) or {}
        alias = str(saved.get("display_alias") or "")
        disp_name = _entity_display_name(
            g["provider"], alias, g["seat_key"], g["account_masked"], g["account_label"], g["hg_note"], g["account_fp"]
        )
        if mask_pii:
            disp_name = mask_emails(disp_name)
        srcs = sorted({ev["source"] for _, ev in g["pairs"]})
        has_issue = any(w["status"] in ("auth_error", "source_error") for w in wins)
        is_exhausted = any(w["status"] == "exhausted" for w in wins)
        lowest_pct = min((w["remaining"] for w in wins if w["unit"] == "%" and w["remaining"] is not None), default=None)
        is_low = (lowest_pct is not None and lowest_pct <= 25.0) or is_exhausted or has_issue
        manual_bound = any(nk["match_kind"] == "manual_bind" for nk in g["native_keys"].values())

        for w in wins:
            if len({o["source"] for o in w["observations"] if o["usable"]}) >= 2:
                cross_checks.append({
                    "entity_id": eid,
                    "provider": g["provider"],
                    "provider_label": g["provider_label"],
                    "account_label": disp_name,
                    "window": w["window"],
                    "window_label": w["window_label"],
                    "remaining": w["remaining"],
                    "unit": w["unit"],
                    "reconciliation": w["reconciliation"],
                    "note": w["reconciliation_note"],
                })

        entities_out.append({
            "entity_id": eid,
            "provider": g["provider"],
            "provider_label": g["provider_label"],
            "display_name": disp_name,
            "display_alias": alias,
            "account_label": mask_emails(g["account_label"]) if mask_pii else g["account_label"],
            "account_fp": g["account_fp"],
            "seat_key": g["seat_key"],
            "plan": g["plan"],
            "hg_account_id": g["hg_account_id"],
            "sources": srcs,
            "source_labels": [SOURCE_LABELS.get(s, s) for s in srcs],
            "native_keys": list(g["native_keys"].values()),
            "is_merged": len(srcs) >= 2 or manual_bound,
            "has_issue": has_issue,
            "is_exhausted": is_exhausted,
            "is_low": is_low,
            "lowest_pct": lowest_pct,
            "windows": wins,
            "balances": bals,
            "channel_status": chan_notes[0] if chan_notes else "",
            "t3": None,
        })

    # Attach T3 dispatch pool status onto linked canonical entities + build dispatch_pool summary.
    t3_providers_out: list[dict[str, Any]] = []
    if isinstance(t3_pool_raw, dict):
        disabled_set = set(t3_pool_raw.get("disabled") or [])
        seen_p: set[str] = set()

        def _link_entity(pname: str):
            lk = DEFAULT_T3_LINKS.get(pname)
            if not lk:
                return None, [], ""
            lprov, lfp = lk["provider"], lk["account_fp"]
            ent = None
            if lfp:
                ent = next((e for e in entities_out if e["provider"] == lprov and e["account_fp"] == lfp), None)
            else:
                same = [e for e in entities_out if e["provider"] == lprov]
                if len(same) == 1:
                    ent = same[0]
            wins_ok = []
            if ent:
                for w in ent["windows"]:
                    if w["primary_source"] is not None and w["remaining"] is not None:
                        wins_ok.append({
                            "window": w["window"],
                            "window_label": w["window_label"],
                            "remaining": w["remaining"],
                            "unit": w["unit"],
                            "resets_at_ms": w["resets_at_ms"],
                            "primary_source": w["primary_source"],
                            "observed_at_ms": w["observed_at_ms"],
                        })
            return ent, wins_ok, lk.get("alias", "")

        for p in t3_pool_raw.get("providers") or []:
            pname = str(p.get("provider") or "")
            if not pname:
                continue
            seen_p.add(pname)
            sched_st = str(p.get("state") or ("disabled" if pname in disabled_set else "unknown"))
            ent, wins_ok, alias = _link_entity(pname)
            proven = bool(wins_ok)
            if t3_state["state"] != "fresh":
                note = f"T3 调度池同步已过期（{t3_state['reason']}），状态仅供参考"
            elif sched_st == "disabled":
                note = "策略禁用（禁用不等于上游耗尽）"
            elif sched_st == "ready" and not proven:
                note = "无上游额度读数（ready 不代表有余额）"
            else:
                note = ""
            t3_item = {
                "rank": p.get("rank"),
                "provider": pname,
                "label": p.get("label") or pname,
                "model": p.get("model") or "",
                "scheduler_state": sched_st,
                "cooldown_kind": p.get("cooldown_kind") or "",
                "cooldown_remaining": p.get("cooldown_remaining") or "",
                "cooldown_until": p.get("cooldown_until") or "",
                "linked_entity_id": ent["entity_id"] if ent else "",
                "linked_account_label": ent["display_name"] if ent else alias,
                "upstream_quota_proven": proven,
                "upstream_windows": wins_ok,
                "note": note,
            }
            t3_providers_out.append(t3_item)
            if ent is not None and ent["t3"] is None:
                ent["t3"] = {
                    "provider": pname,
                    "label": t3_item["label"],
                    "model": t3_item["model"],
                    "state": sched_st,
                    "cooldown_remaining": t3_item["cooldown_remaining"],
                }

        for dname in sorted(disabled_set - seen_p):
            ent, wins_ok, alias = _link_entity(dname)
            t3_item = {
                "rank": None,
                "provider": dname,
                "label": dname,
                "model": "",
                "scheduler_state": "disabled",
                "cooldown_kind": "disabled",
                "cooldown_remaining": "",
                "cooldown_until": str((t3_pool_raw.get("disabled_until") or {}).get(dname) or ""),
                "linked_entity_id": ent["entity_id"] if ent else "",
                "linked_account_label": ent["display_name"] if ent else alias,
                "upstream_quota_proven": bool(wins_ok),
                "upstream_windows": wins_ok,
                "note": "策略禁用（禁用不等于上游耗尽）",
            }
            t3_providers_out.append(t3_item)
            if ent is not None and ent["t3"] is None:
                ent["t3"] = {"provider": dname, "label": dname, "model": "", "state": "disabled", "cooldown_remaining": ""}

    # Sort entities nicely: primary providers first, T3-linked & aliased accounts first.
    prov_order = ["antigravity", "codex", "trae", "claude", "grok", "cursor", "kimi", "sub2api-claude", "openrouter", "aistudio", "vertex"]
    entities_out.sort(key=lambda e: (
        prov_order.index(e["provider"]) if e["provider"] in prov_order else 99,
        0 if e["t3"] else (1 if e["display_alias"] else 2),
        e["display_name"],
        e["entity_id"],
    ))

    # Build unified overview cards (grouping low-frequency API credit channels into one "credits_pool" card).
    by_card: dict[str, list[dict[str, Any]]] = {}
    for e in entities_out:
        ckey = "credits_pool" if e["provider"] in quota_entities.CREDIT_POOL_PROVIDERS else e["provider"]
        by_card.setdefault(ckey, []).append(e)

    card_order = ["antigravity", "codex", "trae", "claude", "grok", "cursor", "kimi", "credits_pool"]
    ordered_cards = [k for k in card_order if k in by_card] + sorted(k for k in by_card if k not in card_order)

    cards_out: list[dict[str, Any]] = []
    for ckey in ordered_cards:
        elist = by_card[ckey]
        all_srcs = sorted({s for e in elist for s in e["sources"]})
        plans = [e["plan"] for e in elist if e.get("plan")]
        issue_cnt = sum(1 for e in elist if e["has_issue"])
        exhausted_cnt = sum(1 for e in elist if e.get("is_exhausted"))
        t3_linked = any(e["t3"] is not None for e in elist)
        is_merged = any(e["is_merged"] for e in elist) or len(all_srcs) >= 2
        if ckey == "credits_pool":
            bal_rows = []
            for e in elist:
                b0 = e["balances"][0] if e["balances"] else None
                w0 = next((w for w in e["windows"] if w["remaining"] is not None), None)
                if b0 and b0.get("display"):
                    bal_rows.append({"label": e["display_name"], "display": b0["display"], "tail": e["source_labels"][0] if e["source_labels"] else ""})
                elif w0:
                    bal_rows.append({"label": e["display_name"], "display": f"{w0['window_label']} {w0['remaining']:g}{w0['unit']}", "tail": e["source_labels"][0] if e["source_labels"] else ""})
                elif e["channel_status"]:
                    bal_rows.append({"label": e["display_name"], "display": "在线（无余额接口）", "tail": "HG"})
            cards_out.append({
                "card_id": "credits_pool",
                "provider": "credits_pool",
                "provider_label": "API 余额池",
                "is_credit_pool": True,
                "entity_ids": [e["entity_id"] for e in elist],
                "entity_count": len(elist),
                "issue_count": issue_cnt,
                "exhausted_count": exhausted_cnt,
                "is_low": any(e["is_low"] for e in elist),
                "is_merged": is_merged,
                "t3_linked": t3_linked,
                "plan": "按量 / 渠道",
                "sources": all_srcs,
                "source_labels": [SOURCE_LABELS.get(s, s) for s in all_srcs],
                "windows": [],
                "balances": bal_rows[:4],
                "pool_highlights": [],
            })
            continue

        win_agg: dict[str, dict[str, Any]] = {}
        bal_lines: list[dict[str, Any]] = []
        pool_highlights: list[dict[str, Any]] = []
        for e in elist:
            if len(elist) > 1:
                w0 = next((w for w in e["windows"] if w["remaining"] is not None), None)
                if e["t3"] or e["display_alias"] or e["seat_key"]:
                    pool_highlights.append({
                        "entity_id": e["entity_id"],
                        "label": e["display_name"],
                        "remaining": w0["remaining"] if w0 else None,
                        "unit": w0["unit"] if w0 else "",
                        "t3_state": e["t3"]["state"] if e["t3"] else "",
                        "has_issue": e["has_issue"],
                    })
            for w in e["windows"]:
                if w["primary_source"] is None or w["remaining"] is None:
                    continue
                cur = win_agg.setdefault(w["window"], {
                    "window": w["window"], "window_label": w["window_label"],
                    "vals": [], "unit": w["unit"], "display": w["display"],
                    "earliest_reset_ms": None, "latest_obs_ms": 0,
                })
                cur["vals"].append(w["remaining"])
                if w["resets_at_ms"] and (cur["earliest_reset_ms"] is None or w["resets_at_ms"] < cur["earliest_reset_ms"]):
                    cur["earliest_reset_ms"] = w["resets_at_ms"]
                if (w["observed_at_ms"] or 0) > cur["latest_obs_ms"]:
                    cur["latest_obs_ms"] = w["observed_at_ms"] or 0
            for b in e["balances"]:
                if b["primary_source"] is not None:
                    bal_lines.append({
                        "label": b["window_label"],
                        "display": b["display"] or (f"{b['remaining']:g} {b['unit']}".strip() if b["remaining"] is not None else "—"),
                        "tail": e["seat_key"] or (e["display_name"] if len(elist) > 1 else ""),
                        "observed_at_ms": b["observed_at_ms"],
                    })

        w_rank = ["gemini_5h", "gemini_weekly", "cursor_models", "seat_usage", "five_hour", "daily", "weekly", "other_models", "grok_bot", "credits", "total", "third_party_5h", "third_party_weekly"]
        win_summaries = []
        for wk, st_obj in sorted(win_agg.items(), key=lambda kv: (w_rank.index(kv[0]) if kv[0] in w_rank else 99, kv[0])):
            vals = st_obj["vals"]
            win_summaries.append({
                "window": wk,
                "window_label": st_obj["window_label"],
                "avg": round(sum(vals) / len(vals), 1),
                "min": round(min(vals), 1),
                "max": round(max(vals), 1),
                "count": len(vals),
                "unit": st_obj["unit"],
                "display": st_obj["display"] if len(vals) == 1 else "",
                "earliest_reset_ms": st_obj["earliest_reset_ms"],
                "latest_obs_ms": st_obj["latest_obs_ms"] or None,
            })

        cards_out.append({
            "card_id": ckey,
            "provider": ckey,
            "provider_label": elist[0]["provider_label"],
            "is_credit_pool": False,
            "entity_ids": [e["entity_id"] for e in elist],
            "entity_count": len(elist),
            "issue_count": issue_cnt,
            "exhausted_count": exhausted_cnt,
            "is_low": any(e["is_low"] for e in elist),
            "is_merged": is_merged,
            "t3_linked": t3_linked,
            "plan": plans[0] if plans else "",
            "sources": all_srcs,
            "source_labels": [SOURCE_LABELS.get(s, s) for s in all_srcs],
            "windows": win_summaries,
            "balances": bal_lines[:3],
            "pool_highlights": pool_highlights[:4],
        })

    dispatch_pool = {
        "state": t3_state["state"],
        "ok": t3_state["ok"],
        "collected_at_ms": t3_state["collected_at_ms"],
        "device_id": t3_state["device_id"],
        "display_name": t3_state["display_name"],
        "reason": t3_state["reason"],
        "profile": str((t3_pool_raw or {}).get("profile") or ""),
        "allowed_providers": list((t3_pool_raw or {}).get("allowed_providers") or []),
        "disabled": list((t3_pool_raw or {}).get("disabled") or []),
        "providers": t3_providers_out,
    }

    return {
        "schema_version": quota_entities.SCHEMA_VERSION,
        "generated_at": _iso_utc(now),
        "generated_at_ms": now,
        "sources": src_states,
        "cards": cards_out,
        "entities": entities_out,
        "cross_source_checks": cross_checks,
        "dispatch_pool": dispatch_pool,
    }
