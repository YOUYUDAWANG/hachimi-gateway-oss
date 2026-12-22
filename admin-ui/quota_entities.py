"""Unified quota entity store, deterministic deduplication, history downsampling, and governance APIs.

Storage model (4 normalized tables inside unified_usage.sqlite):
1. quota_entities       - Canonical account entities (provider + fp/seat + human display_alias + T3 link)
2. quota_entity_aliases - Source-native ID -> canonical entity_id mappings (auto or manual_bind / manual_split)
3. quota_current        - Latest per-(entity_id, window_key, source) observations for instant SQL reconciliation
4. quota_history        - Downsampled 14-day time series (>=1% delta or >=15m interval) for burn-rate estimates

Privacy invariant: raw emails and credentials are never stored; emails are masked + 12-char sha256 fingerprinted.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import time
from typing import Any

import unified_usage

SCHEMA_VERSION = "hg.quota.unified.v2"
HISTORY_RETENTION_MS = 14 * 86400 * 1000
HISTORY_MIN_GAP_MS = 15 * 60 * 1000
HISTORY_MIN_DELTA = 1.0

DEFAULT_ENTITY_ALIASES: dict[tuple[str, str], str] = {
    ("antigravity", "f31c6beed4c5"): "demo1",
    ("antigravity", "aaaaaaaaaaaa"): "blue",
    ("antigravity", "bbbbbbbbbbbb"): "demo4",
}

DEFAULT_T3_BY_FP: dict[tuple[str, str], str] = {
    ("antigravity", "f31c6beed4c5"): "antigravity_demo1",
    ("antigravity", "aaaaaaaaaaaa"): "antigravity_blue",
    ("antigravity", "bbbbbbbbbbbb"): "antigravity",
}

CREDIT_POOL_PROVIDERS = frozenset({"sub2api-claude", "openrouter", "aistudio", "vertex"})

ENTITY_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS quota_entities (
    entity_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    account_fp TEXT NOT NULL DEFAULT '',
    seat_key TEXT NOT NULL DEFAULT '',
    display_alias TEXT NOT NULL DEFAULT '',
    masked_email TEXT NOT NULL DEFAULT '',
    plan_tier TEXT NOT NULL DEFAULT '',
    t3_provider_id TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS quota_entity_aliases (
    source TEXT NOT NULL,
    source_native_key TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    match_kind TEXT NOT NULL DEFAULT 'auto',
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, source_native_key)
);

CREATE TABLE IF NOT EXISTS quota_current (
    entity_id TEXT NOT NULL,
    window_key TEXT NOT NULL,
    source TEXT NOT NULL,
    window_label TEXT NOT NULL DEFAULT '',
    metric_kind TEXT NOT NULL DEFAULT 'window',
    remaining REAL,
    total REAL,
    unit TEXT NOT NULL DEFAULT '',
    display_text TEXT NOT NULL DEFAULT '',
    resets_at_ms INTEGER,
    observed_at_ms INTEGER,
    status TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (entity_id, window_key, source)
);

CREATE TABLE IF NOT EXISTS quota_history (
    entity_id TEXT NOT NULL,
    window_key TEXT NOT NULL,
    observed_at_ms INTEGER NOT NULL,
    remaining REAL NOT NULL,
    unit TEXT NOT NULL DEFAULT '%',
    source TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (entity_id, window_key, observed_at_ms)
);

CREATE INDEX IF NOT EXISTS idx_quota_history_lookup
    ON quota_history (entity_id, window_key, observed_at_ms DESC);
"""

_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_WS_HEX_RE = re.compile(r"\b([0-9a-f]{8})\b", re.I)


def mask_text(val: Any) -> str:
    return _EMAIL_RE.sub(lambda m: f"{m.group(1)[:2]}…@{m.group(2)}", str(val or ""))


def ensure_tables(conn) -> None:
    conn.executescript(ENTITY_TABLES_SQL)


def derive_seat_key(provider: str, workspace: str, plan: str, label: str = "") -> str:
    ws = str(workspace or "").strip().lower()
    if ws:
        return ws[:40]
    if provider == "codex":
        m = _WS_HEX_RE.search(str(label or ""))
        if m:
            return m.group(1).lower()
        pl = str(plan or "").strip().lower()
        for tier in ("team", "plus", "pro", "enterprise", "free"):
            if tier in pl:
                return tier
    if provider == "trae":
        pl = (str(plan or "") + " " + str(label or "")).lower()
        if "enterprise" in pl or "企业" in pl or "trae-ent" in pl:
            return "enterprise_cn"
    return ""


def make_source_native_key(obs: dict[str, Any]) -> str:
    src = str(obs.get("source") or "").strip().lower()
    prov = str(obs.get("provider") or "").strip().lower()
    aid = str(obs.get("native_account_id") or "").strip()
    if src == "hg" and aid:
        return f"{prov}:hg:{aid[:64]}"
    fp = str(obs.get("account_fp") or "").strip().lower()
    seat = str(obs.get("seat_key") or "").strip().lower()
    if fp:
        return f"{prov}:fp:{fp}:{seat}" if seat else f"{prov}:fp:{fp}"
    lbl = re.sub(r"\s+", "_", str(obs.get("account_masked") or obs.get("account_label") or "default").strip().lower())[:48]
    return f"{prov}:raw:{lbl}:{seat}" if seat else f"{prov}:raw:{lbl}"


def default_entity_id(obs: dict[str, Any]) -> str:
    prov = str(obs.get("provider") or "").strip().lower()
    fp = str(obs.get("account_fp") or "").strip().lower()
    seat = str(obs.get("seat_key") or "").strip().lower()
    if prov == "trae" and seat == "enterprise_cn":
        return "trae:enterprise_cn"
    if fp:
        return f"{prov}:fp:{fp}:{seat}" if seat else f"{prov}:fp:{fp}"
    lbl = re.sub(r"\s+", "_", str(obs.get("account_masked") or obs.get("account_label") or "default").strip().lower())[:48]
    return f"{prov}:raw:{lbl}:{seat}" if seat else f"{prov}:raw:{lbl}"


def load_governance_state() -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], dict[str, str]]]:
    """Read persisted entity metadata (aliases) and manual/auto source mappings strictly read-only."""
    entities: dict[str, dict[str, Any]] = {}
    aliases: dict[tuple[str, str], dict[str, str]] = {}
    with unified_usage.connect(readonly=True) as conn:
        if conn is None:
            return entities, aliases
        try:
            for r in conn.execute(
                "SELECT entity_id, provider, account_fp, seat_key, display_alias, masked_email, plan_tier, t3_provider_id FROM quota_entities"
            ).fetchall():
                entities[str(r[0])] = {
                    "entity_id": str(r[0]),
                    "provider": str(r[1] or ""),
                    "account_fp": str(r[2] or ""),
                    "seat_key": str(r[3] or ""),
                    "display_alias": str(r[4] or ""),
                    "masked_email": str(r[5] or ""),
                    "plan_tier": str(r[6] or ""),
                    "t3_provider_id": str(r[7] or ""),
                }
            for r in conn.execute(
                "SELECT source, source_native_key, entity_id, match_kind FROM quota_entity_aliases"
            ).fetchall():
                aliases[(str(r[0]), str(r[1]))] = {
                    "entity_id": str(r[2]),
                    "match_kind": str(r[3] or "auto"),
                }
        except Exception:
            return {}, {}
    return entities, aliases


def record_observations_to_store(
    resolved_obs: list[tuple[str, dict[str, Any], dict[str, Any]]],
    *,
    now_ms: int | None = None,
) -> None:
    """Persist normalized entity metadata, current per-source readings, and downsampled history."""
    if not resolved_obs:
        return
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    with unified_usage.connect(readonly=False) as conn:
        ensure_tables(conn)
        seen_entities: set[str] = set()
        seen_aliases: set[tuple[str, str]] = set()
        for eid, o, ev in resolved_obs:
            prov = str(o.get("provider") or "")
            fp = str(o.get("account_fp") or "")
            seat = str(o.get("seat_key") or "")
            masked_em = str(o.get("account_masked") or "")
            plan = str(o.get("plan") or "")
            if eid not in seen_entities:
                seen_entities.add(eid)
                def_t3 = DEFAULT_T3_BY_FP.get((prov, fp), "")
                conn.execute(
                    """INSERT INTO quota_entities
                       (entity_id, provider, account_fp, seat_key, display_alias, masked_email, plan_tier, t3_provider_id, updated_at_ms)
                       VALUES (?, ?, ?, ?, '', ?, ?, ?, ?)
                       ON CONFLICT(entity_id) DO UPDATE SET
                         account_fp = CASE WHEN excluded.account_fp != '' THEN excluded.account_fp ELSE quota_entities.account_fp END,
                         seat_key = CASE WHEN excluded.seat_key != '' THEN excluded.seat_key ELSE quota_entities.seat_key END,
                         masked_email = CASE WHEN excluded.masked_email != '' THEN excluded.masked_email ELSE quota_entities.masked_email END,
                         plan_tier = CASE WHEN excluded.plan_tier != '' THEN excluded.plan_tier ELSE quota_entities.plan_tier END,
                         t3_provider_id = CASE WHEN quota_entities.t3_provider_id = '' THEN excluded.t3_provider_id ELSE quota_entities.t3_provider_id END,
                         updated_at_ms = excluded.updated_at_ms""",
                    (eid, prov, fp, seat, masked_em, plan, def_t3, now),
                )
            src = str(o.get("source") or "")
            nkey = str(o.get("source_native_key") or "")
            if src and nkey and (src, nkey) not in seen_aliases:
                seen_aliases.add((src, nkey))
                conn.execute(
                    """INSERT INTO quota_entity_aliases (source, source_native_key, entity_id, match_kind, updated_at_ms)
                       VALUES (?, ?, ?, 'auto', ?)
                       ON CONFLICT(source, source_native_key) DO UPDATE SET
                         entity_id = CASE WHEN quota_entity_aliases.match_kind IN ('manual_bind', 'manual_split')
                                          THEN quota_entity_aliases.entity_id ELSE excluded.entity_id END,
                         updated_at_ms = excluded.updated_at_ms""",
                    (src, nkey, eid, now),
                )
            win = str(o.get("window") or "")
            if not win or not src:
                continue
            conn.execute(
                """INSERT INTO quota_current
                   (entity_id, window_key, source, window_label, metric_kind, remaining, total, unit,
                    display_text, resets_at_ms, observed_at_ms, status, error_text, updated_at_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(entity_id, window_key, source) DO UPDATE SET
                     window_label=excluded.window_label, metric_kind=excluded.metric_kind,
                     remaining=excluded.remaining, total=excluded.total, unit=excluded.unit,
                     display_text=excluded.display_text, resets_at_ms=excluded.resets_at_ms,
                     observed_at_ms=excluded.observed_at_ms, status=excluded.status,
                     error_text=excluded.error_text, updated_at_ms=excluded.updated_at_ms""",
                (
                    eid,
                    win,
                    src,
                    str(o.get("window_label") or win)[:80],
                    str(o.get("kind") or "window")[:24],
                    ev.get("remaining"),
                    ev.get("total"),
                    str(ev.get("unit") or "")[:16],
                    str(ev.get("display") or "")[:120],
                    ev.get("resets_at_ms"),
                    ev.get("observed_at_ms"),
                    str(ev.get("status") or "")[:32],
                    str(ev.get("reason") or "")[:240],
                    now,
                ),
            )
            rem = ev.get("remaining")
            obs_ms = ev.get("observed_at_ms") or now
            if ev.get("usable") and isinstance(rem, (int, float)) and math.isfinite(rem) and ev.get("unit") == "%":
                prev = conn.execute(
                    """SELECT observed_at_ms, remaining FROM quota_history
                       WHERE entity_id = ? AND window_key = ?
                       ORDER BY observed_at_ms DESC LIMIT 1""",
                    (eid, win),
                ).fetchone()
                should_log = (
                    prev is None
                    or (obs_ms - int(prev[0]) >= HISTORY_MIN_GAP_MS)
                    or (abs(float(rem) - float(prev[1])) >= HISTORY_MIN_DELTA)
                )
                if should_log and obs_ms > 0:
                    conn.execute(
                        """INSERT OR REPLACE INTO quota_history
                           (entity_id, window_key, observed_at_ms, remaining, unit, source)
                           VALUES (?, ?, ?, ?, '%', ?)""",
                        (eid, win, int(obs_ms), round(float(rem), 3), src),
                    )
        cutoff = now - HISTORY_RETENTION_MS
        conn.execute("DELETE FROM quota_history WHERE observed_at_ms < ?", (cutoff,))


def load_burn_estimates(now_ms: int) -> dict[tuple[str, str], dict[str, float]]:
    """Compute lightweight burn-rate hours_left from recent 6h downsampled quota_history."""
    out: dict[tuple[str, str], dict[str, float]] = {}
    since_ms = now_ms - 6 * 3600 * 1000
    with unified_usage.connect(readonly=True) as conn:
        if conn is None:
            return out
        try:
            rows = conn.execute(
                """SELECT entity_id, window_key, observed_at_ms, remaining
                   FROM quota_history
                   WHERE observed_at_ms >= ?
                   ORDER BY entity_id, window_key, observed_at_ms ASC""",
                (since_ms,),
            ).fetchall()
        except Exception:
            return out
    grouped: dict[tuple[str, str], list[tuple[int, float]]] = {}
    for eid, wk, ts, rem in rows:
        grouped.setdefault((str(eid), str(wk)), []).append((int(ts), float(rem)))
    for key, pts in grouped.items():
        if len(pts) < 2:
            continue
        # Walk backwards until an upward reset jump so burn rate stays within the current cycle.
        seg = [pts[-1]]
        for i in range(len(pts) - 2, -1, -1):
            if pts[i][1] + 0.01 < seg[-1][1]:
                break
            seg.append(pts[i])
        if len(seg) < 2:
            continue
        first_ts, first_rem = seg[-1]
        last_ts, last_rem = seg[0]
        dt_hr = (last_ts - first_ts) / 3_600_000.0
        drop = first_rem - last_rem
        if dt_hr >= 0.15 and drop >= 2.0 and last_rem > 0:
            rate = drop / dt_hr
            out[key] = {
                "burn_per_hr": round(rate, 2),
                "hours_left": round(last_rem / rate, 1),
            }
    return out


def set_entity_alias(data: dict[str, Any], *, now_ms: int | None = None) -> dict[str, Any]:
    """Set or clear a human-readable alias for a canonical quota entity."""
    if not isinstance(data, dict):
        raise ValueError("invalid payload")
    eid = str(data.get("entity_id") or "").strip()[:120]
    if not eid or ":" not in eid:
        raise ValueError("无效的实体 ID")
    alias = mask_text(str(data.get("display_alias") or "").strip())[:48]
    prov = str(data.get("provider") or eid.split(":", 1)[0]).strip().lower()[:60]
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    with unified_usage.connect(readonly=False) as conn:
        ensure_tables(conn)
        conn.execute(
            """INSERT INTO quota_entities (entity_id, provider, display_alias, updated_at_ms)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(entity_id) DO UPDATE SET
                 display_alias = excluded.display_alias,
                 updated_at_ms = excluded.updated_at_ms""",
            (eid, prov, alias, now),
        )
    return {"status": "ok", "entity_id": eid, "display_alias": alias}


def merge_entities(data: dict[str, Any], *, now_ms: int | None = None) -> dict[str, Any]:
    """Bind all source-native keys of source_entity_id into target_entity_id (same provider)."""
    if not isinstance(data, dict):
        raise ValueError("invalid payload")
    src_eid = str(data.get("source_entity_id") or "").strip()[:120]
    dst_eid = str(data.get("target_entity_id") or "").strip()[:120]
    native_pairs = data.get("native_keys")
    if not src_eid or not dst_eid or src_eid == dst_eid:
        raise ValueError("请选择两个不同的实体进行合并")
    src_prov = src_eid.split(":", 1)[0]
    dst_prov = dst_eid.split(":", 1)[0]
    if src_prov != dst_prov:
        raise ValueError("只能合并同一服务商下的实体")
    now = int(now_ms if now_ms is not None else time.time() * 1000)

    bound = 0
    with unified_usage.connect(readonly=False) as conn:
        ensure_tables(conn)
        conn.execute(
            """INSERT OR IGNORE INTO quota_entities (entity_id, provider, updated_at_ms)
               VALUES (?, ?, ?)""",
            (dst_eid, dst_prov, now),
        )
        rows = conn.execute(
            "SELECT source, source_native_key FROM quota_entity_aliases WHERE entity_id = ?",
            (src_eid,),
        ).fetchall()
        pairs: set[tuple[str, str]] = {(str(r[0]), str(r[1])) for r in rows}
        if isinstance(native_pairs, list):
            for item in native_pairs[:20]:
                if isinstance(item, dict):
                    s = str(item.get("source") or "").strip().lower()
                    k = str(item.get("source_native_key") or "").strip()
                    if s and k:
                        pairs.add((s, k))
        if not pairs:
            raise ValueError("未找到可绑定的来源标识，请刷新页面后重试")
        for s, k in pairs:
            conn.execute(
                """INSERT INTO quota_entity_aliases (source, source_native_key, entity_id, match_kind, updated_at_ms)
                   VALUES (?, ?, ?, 'manual_bind', ?)
                   ON CONFLICT(source, source_native_key) DO UPDATE SET
                     entity_id = excluded.entity_id,
                     match_kind = 'manual_bind',
                     updated_at_ms = excluded.updated_at_ms""",
                (s, k, dst_eid, now),
            )
            bound += 1
        conn.execute(
            """INSERT OR REPLACE INTO quota_current
               (entity_id, window_key, source, window_label, metric_kind, remaining, total, unit,
                display_text, resets_at_ms, observed_at_ms, status, error_text, updated_at_ms)
               SELECT ?, window_key, source, window_label, metric_kind, remaining, total, unit,
                      display_text, resets_at_ms, observed_at_ms, status, error_text, ?
               FROM quota_current WHERE entity_id = ?""",
            (dst_eid, now, src_eid),
        )
        conn.execute("DELETE FROM quota_current WHERE entity_id = ?", (src_eid,))
    return {"status": "ok", "source_entity_id": src_eid, "target_entity_id": dst_eid, "bound": bound}


def unmerge_alias(data: dict[str, Any], *, now_ms: int | None = None) -> dict[str, Any]:
    """Split a source-native key back into its own independent entity (blocks auto re-merge)."""
    if not isinstance(data, dict):
        raise ValueError("invalid payload")
    src = str(data.get("source") or "").strip().lower()[:32]
    nkey = str(data.get("source_native_key") or "").strip()[:120]
    if not src or not nkey:
        raise ValueError("缺少来源标识")
    prov = nkey.split(":", 1)[0] if ":" in nkey else "unknown"
    split_eid = f"{prov}:split:{src}:{nkey}"[:120]
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    with unified_usage.connect(readonly=False) as conn:
        ensure_tables(conn)
        conn.execute(
            """INSERT INTO quota_entity_aliases (source, source_native_key, entity_id, match_kind, updated_at_ms)
               VALUES (?, ?, ?, 'manual_split', ?)
               ON CONFLICT(source, source_native_key) DO UPDATE SET
                 entity_id = excluded.entity_id,
                 match_kind = 'manual_split',
                 updated_at_ms = excluded.updated_at_ms""",
            (src, nkey, split_eid, now),
        )
    return {"status": "ok", "source": src, "source_native_key": nkey, "entity_id": split_eid}
