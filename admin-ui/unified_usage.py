"""Unified cross-platform token usage store, deduplicating ingest, and Magpie-style analytics.

Privacy invariant: only aggregate/metadata fields are accepted and stored.
Prompts, message bodies, raw payloads, and credentials are never accepted or persisted.
"""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

import backend
import host_telemetry
import insights
from read_remote import format_account_label, load_account_notes, opaque

# Days and hours follow this machine's timezone (or the standard TZ variable). They are derived from
# timestamp_ms on read, so stored day_jst values from older versions never affect results.
LOCAL_DAY_SQL = "date(timestamp_ms / 1000, 'unixepoch', 'localtime')"
LOCAL_HOUR_SQL = "CAST(strftime('%H', timestamp_ms / 1000, 'unixepoch', 'localtime') AS INTEGER)"
UNIFIED_LOCK = threading.Lock()
CACHE_VERSION = 0
UNIFIED_CACHE: dict[tuple[str, ...], tuple[float, dict]] = {}
HEATMAP_CACHE: dict[tuple, tuple[float, dict]] = {}
CACHE_TTL_SEC = 45.0
HEATMAP_TTL_SEC = 300.0
MAX_INGEST_BATCH = 2500
MAX_CALL_DUR_MS = 1_800_000
ACTIVE_STREAM_REPORT_TTL_MS = 25_000
ACTIVE_STREAM_UPDATE_TTL_MS = 50_000
DEFAULT_INFLIGHT_DECODE_TPS = 120.0
_LIVE_ACTIVE_STREAMS: dict[str, dict] = {}

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

PROVIDER_CATALOG: dict[str, str] = {
    "chatgpt": "ChatGPT",
    "claude": "Claude",
    "antigravity": "Antigravity",
    "cursor": "Cursor",
    "xai": "xAI (Grok)",
    "vertex": "Google Vertex",
    "aistudio": "Google AI Studio",
    "deepseek": "DeepSeek",
    "devin": "Devin",
    "kimi": "Kimi",
    "trae": "Trae CN",
    "sub2api-gpt": "Sub2API · ChatGPT",
    "sub2api-claude": "Sub2API · Claude",
    "other": "其他直连",
}

AGENT_LABELS = {
    "agy": "Antigravity CLI",
    "antigravity-cli": "Antigravity CLI",
    "antigravity": "Antigravity",
    "antigravity-app": "Antigravity",
    "cursor": "Cursor CLI",
    "cursor-cli": "Cursor CLI",
    "codex": "Codex",
    "claude": "Claude Code",
    "claude-code": "Claude Code",
    "claude-desktop": "Claude Desktop",
    "dsh": "DeepSeek Harness",
    "deepseek-harness": "DeepSeek Harness",
    "grok": "Grok Build",
    "grok-build": "Grok Build",
    "grokbot": "GrokBot",
    "devin": "Devin",
    "hermes": "Hermes",
    "opencode": "OpenCode",
    "cline": "Cline",
    "kimi": "Kimi",
    "pi": "Pi",
    "alma": "Alma",
    "workbuddy": "WorkBuddy",
    "zcode": "ZCode",
    "droid": "Droid",
}

HG_PROVIDER_NAMES = {"cpa", "hachimi", "hg", "hachimi-gateway", "cliproxyapi", "cpa-claude", "cpa-gemini"}
HG_HOST_PATTERNS = ("cpa.example.org", "hg.example.org", ":8317", "gateway.example.org")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    platform TEXT NOT NULL,
    magpie_version TEXT,
    collectors_json TEXT,
    last_sync_at_ms INTEGER,
    last_event_at_ms INTEGER,
    last_batch_inserted INTEGER NOT NULL DEFAULT 0,
    last_batch_deduped INTEGER NOT NULL DEFAULT 0,
    total_events INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL DEFAULT 'ok',
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS external_usage_events (
    event_key TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    day_jst TEXT NOT NULL,
    hour_ms INTEGER NOT NULL,
    origin TEXT NOT NULL,
    agent TEXT NOT NULL,
    provider TEXT,
    account TEXT,
    model TEXT NOT NULL,
    served_model TEXT,
    effort TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    duration_ms INTEGER,
    ttft_ms INTEGER,
    failed INTEGER NOT NULL DEFAULT 0,
    status_code INTEGER,
    session_id TEXT,
    request_id TEXT,
    upstream_host TEXT,
    dedup_reason TEXT NOT NULL DEFAULT '',
    task_purpose TEXT NOT NULL DEFAULT '',
    ingested_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ext_ts ON external_usage_events(timestamp_ms DESC);
CREATE INDEX IF NOT EXISTS idx_ext_dedup_ts ON external_usage_events(dedup_reason, timestamp_ms DESC);
CREATE INDEX IF NOT EXISTS idx_ext_dev_ts ON external_usage_events(device_id, timestamp_ms DESC);
CREATE INDEX IF NOT EXISTS idx_ext_day ON external_usage_events(day_jst);

CREATE TABLE IF NOT EXISTS source_twin_pairs (
    alias_key TEXT PRIMARY KEY,
    kept_key TEXT NOT NULL UNIQUE REFERENCES external_usage_events(event_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS kettu_host_links (
    device_id TEXT PRIMARY KEY,
    system_name TEXT NOT NULL DEFAULT '',
    kettu_device_id TEXT NOT NULL DEFAULT '',
    paired_hosts_json TEXT NOT NULL DEFAULT '[]',
    updated_at_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS kettu_covered_sessions (
    device_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (device_id, session_id)
);

CREATE INDEX IF NOT EXISTS idx_kettu_cov_sid ON kettu_covered_sessions(session_id);
"""

KNOWN_HG_KEY_APPS: dict[str, tuple[str, str]] = {
    "cccccccccccc": ("biz:电商系统", "电商系统"),
}

HG_LOCAL_TOOL_ALIASES = {"Kettu", "Claude Code", "MacBook Hermes", "OCI Hermes", "MacBook Magpie"}
HG_LEGACY_SHARED_PREFIX = "历史共享Key"

# Recognizable downstream client User-Agent fingerprints (checked only when no explicit tag/key alias exists)
UA_CLIENT_FINGERPRINTS: list[tuple[str, str, str]] = [
    ("sillytavern", "SillyTavern", "酒馆角色对话"),
    ("cherrystudio", "Cherry Studio", "桌面对话客户端"),
    ("cherry-studio", "Cherry Studio", "桌面对话客户端"),
    ("claude-cli", "Claude Code", "终端编程助手"),
    ("codex_cli", "Codex", "终端编程助手"),
    ("codex-tui", "Codex", "终端编程助手"),
    ("grok-shell", "Grok Build", "终端编程助手"),
    ("opencode", "OpenCode", "终端编程助手"),
    ("cursor", "Cursor", "编辑器编程助手"),
    ("cline", "Cline", "编辑器编程助手"),
    ("roo-code", "Roo Code", "编辑器编程助手"),
    ("roocode", "Roo Code", "编辑器编程助手"),
    ("kilocode", "Kilo Code", "编辑器编程助手"),
    ("chatbox", "ChatBox", "桌面对话客户端"),
    ("lobechat", "LobeChat", "网页对话客户端"),
    ("nextchat", "NextChat", "网页对话客户端"),
    ("open-webui", "Open WebUI", "网页对话客户端"),
    ("raycast", "Raycast AI", "快捷启动器助手"),
    ("hermes", "Hermes", "终端智能体"),
    ("deepseek-harness", "DeepSeek Harness", "自动化执行器"),
    ("magpie", "Magpie", "本机 Magpie 代理"),
    ("astrbot", "AstrBot", "QQ 机器人对话"),
    ("dify", "Dify", "工作流应用"),
    ("langchain", "LangChain 脚本", "自动化调用"),
]

# Friendly display names for common ASCII tags (so callers can use pure ASCII in HTTP headers/URLs)
TAG_DISPLAY_ALIASES: dict[str, str] = {
    "nijika": "助手",
    "niji": "助手",
    "demoapp": "应用甲",
    "hindsight": "应用甲 · 思考层",
    "demoapp3": "应用丙",
    "kettu": "Kettu",
    "alice": "应用乙",
    "mercari": "电商系统",
    "sillytavern": "SillyTavern",
    "astrbot": "AstrBot",
    "moviepilot": "MoviePilot",
    "sub2api": "Sub2API",
}

TAG_PURPOSE_ALIASES: dict[str, str] = {
    "brain": "主脑思考",
    "chat": "对话",
    "image": "生图",
    "distill": "记忆蒸馏",
    "reflect": "长期记忆反思",
    "search": "检索",
    "translate": "翻译",
}


def _prettify_tag(app: str, purpose: str) -> tuple[str, str]:
    a = TAG_DISPLAY_ALIASES.get(app.lower(), app) if app else ""
    p = TAG_PURPOSE_ALIASES.get(purpose.lower(), purpose) if purpose else ""
    return a, p


def _parse_client_descriptor(raw_ua: str) -> tuple[str, str, str]:
    """Parse gateway user_agent descriptor into (explicit_app, explicit_purpose, inferred_ua_app).

    Supports:
      - 'hg-tag:<app> | <ua>' or 'hg-tag:<app>:<purpose> | <ua>' (from /app/<tag>/v1 or key#<tag> or X-HG-App)
      - 'hg-hdr:<X-Title> | <ua>' (from client-supplied X-Title / X-OpenRouter-Title)
      - Direct recognizable client User-Agent fingerprints (SillyTavern, Cherry Studio, Cline, etc.)
    """
    s = (raw_ua or "").strip()
    if not s:
        return "", "", ""
    head, _, tail = s.partition(" | ")
    head = head.strip()
    ua_part = tail.strip() if tail else s

    if head.startswith("hg-tag:"):
        tag = head[len("hg-tag:"):].strip()
        if ":" in tag:
            app, purpose = tag.split(":", 1)
            a, p = _prettify_tag(app.strip(), purpose.strip())
            return a, p, ""
        if "/" in tag and not tag.startswith("/"):
            app, purpose = tag.split("/", 1)
            a, p = _prettify_tag(app.strip(), purpose.strip())
            return a, p, ""
        a, _ = _prettify_tag(tag, "")
        return a, "", ""

    if head.startswith("hg-hdr:"):
        title = head[len("hg-hdr:"):].strip()
        if title:
            return "", "", title

    low = ua_part.lower()
    for needle, label, _default_p in UA_CLIENT_FINGERPRINTS:
        if needle in low:
            return "", "", label
    return "", "", ""


def _ua_default_purpose(app_label: str, path: str, model: str) -> str:
    low = (app_label or "").lower()
    for _needle, label, default_p in UA_CLIENT_FINGERPRINTS:
        if label.lower() == low:
            return default_p
    return _hg_app_default_purpose(app_label, path, model)


def _mercari_task_purpose(model: str) -> str:
    m = (model or "").lower()
    if "claude" in m:
        return "Yahoo 上架与执行器 (DSH)"
    if "image" in m:
        return "商品图片处理与生图"
    if "grok" in m:
        return "选品调研与比价"
    if "luna" in m or "gpt" in m:
        return "商品翻译与客服起草"
    return "电商其他任务"


def _hg_app_default_purpose(app_label: str, path: str, model: str) -> str:
    """Zero-latency fallback purpose derived from dedicated service key + endpoint path + model."""
    p = (path or "").lower()
    m = (model or "").lower()
    is_img = "/images/" in p or "image" in m
    if app_label == "电商系统":
        return _mercari_task_purpose(model)
    if app_label == "应用甲":
        return "曲绘与画室生图" if is_img else "对话与后台处理"
    if app_label == "应用甲 · 思考层":
        return "长期记忆反思与检索"
    if app_label == "应用丙":
        return "记忆蒸馏与事实抽取"
    if app_label == "应用乙":
        return "QQ 机器人画图" if is_img else "QQ 对话与代理"
    if app_label == "QQ 机器人 2":
        return "QQ 机器人 2 画图" if is_img else "QQ 机器人 2 对话"
    if app_label == "AstrBot":
        return "QQ 机器人画图" if is_img else "QQ 机器人对话"
    if app_label == "SillyTavern":
        return "酒馆角色对话"
    if app_label == "MoviePilot":
        return "影视刮削与整理"
    if app_label == "OCI Hermes":
        return "云主机终端代理"
    if app_label == "MacBook Hermes":
        return "MacBook 终端代理"
    if app_label == "MacBook Magpie":
        return "本机 Magpie 代理"
    if app_label == "Sub2API":
        return "分发转发"
    return canonical_model(model) if model else ""


def _match_breakdown_candidate(cands: list[tuple[int, str, str, int, int]], ts_cur: int, out_tok: int,
                               allowed_agents: set[str] | None = None,
                               agent_prefixes: tuple[str, ...] | None = None) -> tuple[str, str] | None:
    """Match an HG usage_events row to an app_breakdown record, tolerating completion-time lag up to +180s."""
    best_score: tuple[int, int, int] | None = None
    best_hit: tuple[str, str] | None = None
    for b_ts, b_agent, b_tp, b_out, _b_in in cands:
        if allowed_agents is not None and b_agent not in allowed_agents:
            continue
        if agent_prefixes is not None and not b_agent.startswith(agent_prefixes):
            continue
        dt_ms = b_ts - ts_cur
        # App logs (e.g. DemoApp model_calls) record completion time, which can trail HG start time by up to ~180s
        if dt_ms < -25_000 or dt_ms > 180_000:
            continue
        out_diff = abs(b_out - out_tok) if (out_tok > 0 and b_out > 0) else 999_999
        exact_tok = 0 if (out_tok > 0 and b_out > 0 and out_diff <= max(5, int(out_tok * 0.05))) else 1
        score = (exact_tok, out_diff if exact_tok == 0 else abs(dt_ms), abs(dt_ms))
        if best_score is None or score < best_score:
            best_score = score
            best_hit = (b_agent, b_tp)
    return best_hit


def db_path() -> Path:
    return backend.DATA / "unified_usage.sqlite"


def token_path() -> Path:
    return backend.DATA / "ingest-token"


def ensure_ingest_token() -> str:
    env_tok = os.environ.get("HGE_INGEST_TOKEN", "").strip()
    if env_tok:
        return env_tok
    p = token_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        val = p.read_text(encoding="utf-8").strip()
        if val:
            return val
    val = secrets.token_urlsafe(32)
    p.write_text(val + "\n", encoding="utf-8")
    os.chmod(p, 0o600)
    return val


def verify_ingest_token(auth_header: str) -> bool:
    if not isinstance(auth_header, str) or not auth_header.startswith("Bearer "):
        return False
    supplied = auth_header[7:].strip()
    expected = ensure_ingest_token()
    return bool(supplied and expected and secrets.compare_digest(supplied, expected))


@contextmanager
def connect(readonly: bool = False):
    p = db_path()
    if readonly:
        if not p.exists():
            yield None
            return
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(p, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(SCHEMA_SQL)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(external_usage_events)")}
        if "task_purpose" not in cols:
            conn.execute("ALTER TABLE external_usage_events ADD COLUMN task_purpose TEXT NOT NULL DEFAULT ''")
    try:
        if readonly:
            yield conn
        else:
            with conn:
                yield conn
    finally:
        conn.close()


def invalidate_cache() -> None:
    global CACHE_VERSION
    with UNIFIED_LOCK:
        CACHE_VERSION += 1
        UNIFIED_CACHE.clear()
        HEATMAP_CACHE.clear()


def resolve_provider(raw_provider: str | None, agent: str | None = "", model: str | None = "") -> tuple[str, str]:
    """Unwrap HG/local wrappers into the real upstream token provider (ChatGPT, Claude, Antigravity, etc.)."""
    p = (raw_provider or "").strip().lower()
    a = (agent or "").strip().lower()
    m = (model or "").strip().lower()

    if p in ("codex", "openai", "chatgpt"):
        pid = "chatgpt"
    elif p in ("claude", "anthropic"):
        pid = "claude"
    elif p == "antigravity":
        pid = "antigravity"
    elif p == "cursor":
        pid = "cursor"
    elif p in ("xai", "grok"):
        pid = "xai"
    elif p in ("vertex", "gcp", "gemini"):
        pid = "vertex"
    elif p in ("aistudio2api", "aistudio", "studio"):
        pid = "aistudio"
    elif p == "deepseek":
        pid = "deepseek"
    elif p == "devin":
        pid = "devin"
    elif p == "kimi":
        pid = "kimi"
    elif "trae" in p:
        pid = "trae"
    elif p == "sub2api-gpt":
        pid = "sub2api-gpt"
    elif p == "sub2api-claude":
        pid = "sub2api-claude"
    elif p in ("", "local", "session-unknown", "hermes", "magpie"):
        # Infer true provider from agent first, then model family
        if "antigravity" in a or a == "agy":
            pid = "antigravity"
        elif "claude" in a:
            pid = "claude"
        elif "codex" in a:
            pid = "chatgpt"
        elif "cursor" in a:
            pid = "cursor"
        elif "grok" in a:
            pid = "xai"
        elif "deepseek" in a or a == "dsh":
            pid = "deepseek"
        elif "devin" in a:
            pid = "devin"
        elif "kimi" in a:
            pid = "kimi"
        elif "claude" in m:
            pid = "claude"
        elif m.startswith(("gpt-", "o1", "o3", "o4", "codex")):
            pid = "chatgpt"
        elif "grok" in m:
            pid = "xai"
        elif "deepseek" in m:
            pid = "deepseek"
        elif "gemini-3.8" in m or "gemini-4" in m or any(k in m for k in ("-neon", "-carbon", "-argon")):
            pid = "antigravity"
        elif "gemini" in m:
            pid = "vertex"
        elif "kimi" in m or "moonshot" in m:
            pid = "kimi"
        else:
            pid = "other"
    else:
        pid = p
    return pid, PROVIDER_CATALOG.get(pid, pid.title())


def normalize_account(raw_account: str | None, provider_id: str, provider_label: str, channel: str,
                      note: str = "") -> tuple[str, str]:
    """Normalize account identity across HG proxy pool and local sessions so the same email merges cleanly."""
    s = (raw_account or "").strip()
    if s.endswith(".json"):
        s = s[:-5]
    # Strip CPA credential filename wrappers: e.g. codex-abcd1234-user@example.org-plus
    s = re.sub(r"^(?:codex|claude|antigravity|xai|kimi|aistudio2api|gemini)-(?:[0-9a-f]{6,16}-)?", "", s, flags=re.I)
    s = re.sub(r"-(?:plus|pro|team|ultra|free|enterprise|max)$", "", s, flags=re.I)
    email_m = EMAIL_RE.search(s)
    if email_m:
        email = email_m.group(0).lower()
        label = f"{note.strip()} ({email})" if note and note.strip() and note.strip().lower() != email else email
        return f"{provider_id}:{email}", label
    # Clean provider prefix noise like vertex-1 / chatgpt.com
    cleaned = re.sub(r"\s*[·路]\s*Team.*$", "", s).strip()
    if cleaned and cleaned.lower() not in ("unknown", "local", "hermes", "session-unknown", provider_id):
        label = f"{note.strip()} ({cleaned})" if note and note.strip() else cleaned
        return f"{provider_id}:{cleaned.lower()}", label
    suffix = "反代池" if channel == "proxy" else "本机直连"
    return f"{provider_id}:_{channel}", f"{provider_label} · {suffix}"


def normalize_agent(raw: str | None, model: str | None = "") -> str:
    s = (raw or "").strip()
    if not s:
        return "Unknown"
    low = s.lower()
    # Grok Bot desktop runs on the Cursor account, so magpie reports its calls
    # as Cursor; its models are the grok-bot-* family.
    if low in ("cursor", "cursor-cli", "cursor cli") and canonical_model(model).lower().startswith("grok-bot"):
        return "Grok Bot"
    if low in AGENT_LABELS:
        return AGENT_LABELS[low]
    return s[:48]


def canonical_model(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return "unknown"
    for prefix in ("local session/", "cpa/", "hachimi/", "hg/", "cursor/", "codex/", "claude/", "antigravity/", "grok/", "studio/", "gcp-", "vertex-"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
    if " @ " in s:
        s = s.split(" @ ", 1)[0].strip()
    return s[:128] or "unknown"


def _int_or_zero(val) -> int:
    try:
        n = int(float(val))
        return n if n > 0 else 0
    except (TypeError, ValueError):
        return 0


def _opt_int(val) -> int | None:
    if val is None or val == "":
        return None
    try:
        n = int(float(val))
        return n if n >= 0 else None
    except (TypeError, ValueError):
        return None


def _opt_float(val) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if f >= 0 and f == f else None
    except (TypeError, ValueError):
        return None


def _clean_str(val, max_len: int = 128) -> str:
    if not isinstance(val, str):
        return ""
    s = re.sub(r"[\r\n\t]+", " ", val).strip()
    return s[:max_len]


def _make_event_key(device_id: str, ev: dict, ts_ms: int, agent: str, model: str, inp: int, out: int, cr: int, cw: int) -> str:
    explicit = _clean_str(ev.get("event_key"), 128)
    if explicit:
        return hashlib.sha256(f"{device_id}:{explicit}".encode("utf-8")).hexdigest()[:32]
    req_id = _clean_str(ev.get("request_id"), 128)
    sess = _clean_str(ev.get("session_id"), 128)
    raw = f"{device_id}|{ts_ms}|{agent}|{model}|{req_id}|{sess}|{inp}|{out}|{cr}|{cw}|{_opt_int(ev.get('duration_ms')) or 0}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _source_twin_side(row: dict) -> tuple:
    timestamp = row["timestamp_ms"]
    return (timestamp // 1000, timestamp % 1000 == 0, *(row[k] for k in (
        "device_id", "agent", "origin", "model", "session_id",
        "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
    )))


def _merge_source_twin(db, row: dict, batch_sides: dict | None = None) -> bool:
    """Pair at most one whole-second CLI event with one precise HTTP event."""
    if row["origin"] not in ("magpie_session", "magpie_gateway") or row["total_tokens"] <= 0:
        return False
    key = row["event_key"]
    if db.execute("SELECT 1 FROM external_usage_events WHERE event_key = ?", (key,)).fetchone():
        return False  # Ordinary upsert/replay of a row is not a new pairing.
    if db.execute("""SELECT 1 FROM source_twin_pairs p
                     JOIN external_usage_events e ON e.event_key = p.kept_key
                     WHERE p.alias_key = ?""", (key,)).fetchone():
        return True
    side = _source_twin_side(row)
    other_side = (side[0], not side[1], *side[2:])
    if batch_sides and (len(batch_sides.get(side, ())) > 1
                        or len(batch_sides.get(other_side, ())) > 1):
        return False
    ts = row["timestamp_ms"]
    second = ts // 1000 * 1000
    span = (second + 1, second + 999) if ts == second else (second, second)
    twin = db.execute(
        """SELECT e.event_key FROM external_usage_events e
           WHERE timestamp_ms BETWEEN :lo AND :hi AND event_key <> :k AND dedup_reason <> 'source_twin'
             AND NOT EXISTS (SELECT 1 FROM source_twin_pairs p WHERE p.kept_key = e.event_key)
             AND device_id = :d AND agent = :a AND origin = :o AND model = :m
             AND COALESCE(session_id, '') = :s AND input_tokens = :i AND output_tokens = :out
             AND cache_read_tokens = :cr AND cache_write_tokens = :cw
             AND (COALESCE(request_id, '') = '' OR :r = '' OR request_id = :r)
           LIMIT 2""",
        {
            "lo": span[0], "hi": span[1], "k": row["event_key"], "d": row["device_id"],
            "a": row["agent"], "o": row["origin"], "m": row["model"], "s": row["session_id"],
            "i": row["input_tokens"], "out": row["output_tokens"], "cr": row["cache_read_tokens"],
            "cw": row["cache_write_tokens"], "r": row["request_id"],
        },
    ).fetchall()
    if len(twin) != 1:
        return False
    kept = twin[0]["event_key"]
    # Maintenance by older executables may have deleted the canonical event
    # without FK enforcement. Only those orphaned aliases are reclaimable.
    db.execute("""DELETE FROM source_twin_pairs WHERE alias_key = ?
                  AND NOT EXISTS (SELECT 1 FROM external_usage_events WHERE event_key = kept_key)""", (key,))
    db.execute("INSERT INTO source_twin_pairs(alias_key, kept_key) VALUES (?, ?)", (key, kept))
    db.execute(
        """UPDATE external_usage_events SET
             request_id = COALESCE(NULLIF(request_id, ''), :r),
             account = COALESCE(NULLIF(account, ''), :acct),
             cost_usd = COALESCE(cost_usd, :cost),
             duration_ms = COALESCE(duration_ms, :dur),
             ttft_ms = COALESCE(ttft_ms, :ttft)
           WHERE event_key = :k""",
        {"r": row["request_id"], "acct": row["account"], "dur": row["duration_ms"],
         "ttft": row["ttft_ms"], "cost": row["cost_usd"], "k": kept},
    )
    return True


def _load_hg_dedup_index(min_ts: int, max_ts: int) -> dict[tuple[str, int], list[tuple[int, int, int, int, int]]]:
    """Index HG usage_events within [min_ts-65s, max_ts+65s] by (canonical_model, output_tokens)."""
    index: dict[tuple[str, int], list[tuple[int, int, int, int, int]]] = {}
    if not backend.HISTORY_DB.exists():
        return index
    try:
        with insights.source(4) as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(usage_events)")}
            lat_expr = "COALESCE(latency_ms, 0)" if "latency_ms" in cols else "0"
            unc_expr = (
                "COALESCE(normalized_uncached_input_tokens, input_tokens, 0)"
                if "normalized_uncached_input_tokens" in cols else "COALESCE(input_tokens, 0)"
            )
            cr_expr = (
                "COALESCE(normalized_cache_read_tokens, cache_read_tokens, cached_tokens, 0)"
                if "normalized_cache_read_tokens" in cols else "COALESCE(cache_read_tokens, cached_tokens, 0)"
            )
            rows = db.execute(
                f"SELECT timestamp_ms, {lat_expr} AS lat_ms, model, resolved_model, output_tokens, "
                f"COALESCE(normalized_total_input_tokens, input_tokens, 0) AS in_tok, "
                f"{unc_expr} AS unc_in, {cr_expr} AS cr_tok "
                "FROM usage_events WHERE timestamp_ms >= ? AND timestamp_ms <= ?",
                (min_ts - 65000, max_ts + 65000),
            ).fetchall()
        for r in rows:
            out_tok = int(r["output_tokens"] or 0)
            if out_tok <= 0:
                continue
            in_tok = int(r["in_tok"] or 0)
            unc_in = int(r["unc_in"] or 0)
            cr_tok = int(r["cr_tok"] or 0)
            ts = int(r["timestamp_ms"])
            lat = min(max(int(r["lat_ms"] or 0), 0), MAX_CALL_DUR_MS)
            end_ts = ts + lat
            seen_cm: set[str] = set()
            for raw_m in (r["resolved_model"], r["model"]):
                cm = canonical_model(raw_m)
                if cm and cm != "unknown" and cm not in seen_cm:
                    seen_cm.add(cm)
                    index.setdefault((cm, out_tok), []).append((ts, end_ts, in_tok, unc_in, cr_tok))
    except Exception:
        return {}
    return index


def _classify_dedup(
    provider: str,
    upstream_host: str,
    model: str,
    ts_ms: int,
    inp: int,
    out: int,
    hg_index: dict,
    *,
    served_model: str = "",
    cr: int = 0,
    cw: int = 0,
) -> str:
    p_low = provider.lower()
    if p_low in HG_PROVIDER_NAMES or any(p_low.startswith(x + "/") for x in ("cpa", "hachimi", "hg")):
        return "hg_provider"
    h_low = upstream_host.lower()
    if any(pat in h_low for pat in HG_HOST_PATTERNS):
        return "hg_host"
    if out > 0 and hg_index:
        ext_tot_in = max(0, inp) + max(0, cr) + max(0, cw)
        seen_cm: set[str] = set()
        for raw_m in (served_model, model):
            cm = canonical_model(raw_m)
            if not cm or cm == "unknown" or cm in seen_cm:
                continue
            seen_cm.add(cm)
            candidates = hg_index.get((cm, out))
            if not candidates:
                continue
            for cand in candidates:
                if len(cand) == 2:
                    hg_ts, hg_tot_in = cand
                    hg_end_ts, hg_unc_in, hg_cr = hg_ts, hg_tot_in, 0
                else:
                    hg_ts, hg_end_ts, hg_tot_in, hg_unc_in, hg_cr = cand
                in_time_window = (
                    (hg_ts - 15000 <= ts_ms <= hg_end_ts + 15000)
                    or abs(hg_ts - ts_ms) <= 60000
                )
                if not in_time_window:
                    continue
                if ext_tot_in == 0 or hg_tot_in == 0:
                    return "hg_window_match"
                tot_tol = max(250, int(max(ext_tot_in, hg_tot_in) * 0.12))
                if abs(ext_tot_in - hg_tot_in) <= tot_tol:
                    return "hg_window_match"
                unc_tol = max(250, int(max(inp, hg_unc_in) * 0.12))
                if hg_unc_in > 0 and abs(inp - hg_unc_in) <= unc_tol:
                    if cr == 0 or hg_cr == 0 or abs(cr - hg_cr) <= max(250, int(max(cr, hg_cr) * 0.12)):
                        return "hg_window_match"
    return ""


def _update_active_streams(device_id: str, raw_streams: list, now_ms: int) -> int:
    """Store ephemeral in-flight decoding streams for a device (memory-only, TTL-expired)."""
    cleaned: list[dict] = []
    seen_sids: set[str] = set()
    for item in raw_streams[:64]:
        if not isinstance(item, dict):
            continue
        sid = _clean_str(item.get("session_id"), 128)
        if not sid or sid in seen_sids:
            continue
        dec_start = _opt_int(item.get("decode_started_at_ms"))
        if dec_start is None or dec_start < now_ms - MAX_CALL_DUR_MS or dec_start > now_ms + 30_000:
            continue
        started = _opt_int(item.get("started_at_ms")) or dec_start
        updated = _opt_int(item.get("updated_at_ms")) or now_ms
        seen_sids.add(sid)
        cleaned.append({
            "session_id": sid,
            "agent": normalize_agent(item.get("agent")),
            "model": _clean_str(item.get("model"), 128),
            "started_at_ms": started,
            "decode_started_at_ms": dec_start,
            "updated_at_ms": updated,
        })
    with UNIFIED_LOCK:
        _LIVE_ACTIVE_STREAMS[device_id] = {
            "reported_at_ms": now_ms,
            "streams": cleaned,
        }
    return len(cleaned)


def ingest_batch(payload: dict) -> dict:
    """Validate, deduplicate, and idempotently ingest external usage metadata."""
    device_id = _clean_str(payload.get("device_id"), 48)
    if not device_id or not re.match(r"^[a-zA-Z0-9._-]+$", device_id):
        raise backend.Rejected("device_id 格式无效", 400)
    display_name = _clean_str(payload.get("display_name"), 64) or device_id
    platform = _clean_str(payload.get("platform"), 32).lower() or "unknown"
    magpie_version = _clean_str(payload.get("magpie_version"), 32)
    collectors = payload.get("collectors")
    collectors_json = json.dumps(collectors[:16] if isinstance(collectors, list) else [], ensure_ascii=False)

    events = payload.get("events")
    if not isinstance(events, list):
        raise backend.Rejected("events 必须为数组", 400)
    if len(events) > MAX_INGEST_BATCH:
        raise backend.Rejected(f"单批事件不能超过 {MAX_INGEST_BATCH} 条", 413)

    now = int(time.time() * 1000)
    cleaned: list[dict] = []
    ts_list: list[int] = []

    for ev in events:
        if not isinstance(ev, dict):
            continue
        ts_ms = _opt_int(ev.get("timestamp_ms"))
        if ts_ms is None or ts_ms < 1577836800000 or ts_ms > now + 86400000:
            continue
        model = _clean_str(ev.get("model") or ev.get("served_model") or ev.get("requested_model"), 128)
        if not model:
            continue
        agent = normalize_agent(ev.get("agent"))
        provider = _clean_str(ev.get("provider"), 64)
        account = _clean_str(ev.get("account"), 128)
        served_model = _clean_str(ev.get("served_model"), 128) or model
        effort = _clean_str(ev.get("effort"), 32)
        origin = _clean_str(ev.get("origin"), 32) or "magpie_session"
        if origin not in ("magpie_gateway", "magpie_session", "custom_local", "app_breakdown"):
            origin = "magpie_session"
        task_purpose = _clean_str(ev.get("task_purpose"), 64)
        inp = _int_or_zero(ev.get("input_tokens"))
        out = _int_or_zero(ev.get("output_tokens"))
        cr = _int_or_zero(ev.get("cache_read_tokens"))
        cw = _int_or_zero(ev.get("cache_write_tokens"))
        reas = _int_or_zero(ev.get("reasoning_tokens"))
        tot = inp + out + cr + cw
        cost = _opt_float(ev.get("cost_usd"))
        dur = _opt_int(ev.get("duration_ms"))
        ttft = _opt_int(ev.get("ttft_ms"))
        failed = 1 if ev.get("failed") else 0
        status_code = _opt_int(ev.get("status_code"))
        session_id = _clean_str(ev.get("session_id"), 128)
        request_id = _clean_str(ev.get("request_id"), 128)
        upstream_host = _clean_str(ev.get("upstream_host"), 128)
        event_key = _make_event_key(device_id, ev, ts_ms, agent, model, inp, out, cr, cw)
        day_jst = dt.datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d")
        hour_ms = (ts_ms // 3600000) * 3600000
        cleaned.append({
            "event_key": event_key, "device_id": device_id, "timestamp_ms": ts_ms,
            "day_jst": day_jst, "hour_ms": hour_ms, "origin": origin, "agent": agent,
            "provider": provider, "account": account, "model": model, "served_model": served_model,
            "effort": effort, "input_tokens": inp, "output_tokens": out, "cache_read_tokens": cr,
            "cache_write_tokens": cw, "reasoning_tokens": reas, "total_tokens": tot,
            "cost_usd": cost, "duration_ms": dur, "ttft_ms": ttft, "failed": failed,
            "status_code": status_code, "session_id": session_id, "request_id": request_id,
            "upstream_host": upstream_host, "task_purpose": task_purpose, "ingested_at_ms": now,
        })
        ts_list.append(ts_ms)

    hg_index = _load_hg_dedup_index(min(ts_list), max(ts_list)) if ts_list else {}
    inserted = 0
    deduped = 0
    batch_sides: dict[tuple, set[str]] = {}
    for row in cleaned:
        if row["origin"] in ("magpie_session", "magpie_gateway") and row["total_tokens"] > 0:
            batch_sides.setdefault(_source_twin_side(row), set()).add(row["event_key"])
    with connect(readonly=False) as db:
        # Serialize lookup + pair registration with other ingests. Exact replays and
        # new events in the same batch must see the previous row's pairing.
        db.execute("BEGIN IMMEDIATE")
        for row in cleaned:
            if _merge_source_twin(db, row, batch_sides):
                continue
            if row["origin"] == "app_breakdown":
                row["dedup_reason"] = "app_breakdown"
            else:
                dr = _classify_dedup(
                    row["provider"], row["upstream_host"], row["model"],
                    row["timestamp_ms"], row["input_tokens"], row["output_tokens"], hg_index,
                    served_model=row["served_model"], cr=row["cache_read_tokens"], cw=row["cache_write_tokens"],
                )
                row["dedup_reason"] = dr
                if dr:
                    deduped += 1
            if row["origin"] == "app_breakdown":
                cur = db.execute(
                    """INSERT INTO external_usage_events (
                        event_key, device_id, timestamp_ms, day_jst, hour_ms, origin, agent,
                        provider, account, model, served_model, effort,
                        input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                        reasoning_tokens, total_tokens, cost_usd, duration_ms, ttft_ms,
                        failed, status_code, session_id, request_id, upstream_host,
                        task_purpose, dedup_reason, ingested_at_ms
                    ) VALUES (
                        :event_key, :device_id, :timestamp_ms, :day_jst, :hour_ms, :origin, :agent,
                        :provider, :account, :model, :served_model, :effort,
                        :input_tokens, :output_tokens, :cache_read_tokens, :cache_write_tokens,
                        :reasoning_tokens, :total_tokens, :cost_usd, :duration_ms, :ttft_ms,
                        :failed, :status_code, :session_id, :request_id, :upstream_host,
                        :task_purpose, :dedup_reason, :ingested_at_ms
                    )
                    ON CONFLICT(event_key) DO UPDATE SET
                        timestamp_ms=excluded.timestamp_ms,
                        day_jst=excluded.day_jst,
                        hour_ms=excluded.hour_ms,
                        agent=excluded.agent,
                        model=excluded.model,
                        served_model=excluded.served_model,
                        input_tokens=excluded.input_tokens,
                        output_tokens=excluded.output_tokens,
                        cache_read_tokens=excluded.cache_read_tokens,
                        cache_write_tokens=excluded.cache_write_tokens,
                        reasoning_tokens=excluded.reasoning_tokens,
                        total_tokens=excluded.total_tokens,
                        cost_usd=excluded.cost_usd,
                        duration_ms=excluded.duration_ms,
                        ttft_ms=excluded.ttft_ms,
                        task_purpose=excluded.task_purpose,
                        ingested_at_ms=excluded.ingested_at_ms""",
                    row,
                )
            else:
                cur = db.execute(
                    """INSERT INTO external_usage_events (
                        event_key, device_id, timestamp_ms, day_jst, hour_ms, origin, agent,
                        provider, account, model, served_model, effort,
                        input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                        reasoning_tokens, total_tokens, cost_usd, duration_ms, ttft_ms,
                        failed, status_code, session_id, request_id, upstream_host,
                        task_purpose, dedup_reason, ingested_at_ms
                    ) VALUES (
                        :event_key, :device_id, :timestamp_ms, :day_jst, :hour_ms, :origin, :agent,
                        :provider, :account, :model, :served_model, :effort,
                        :input_tokens, :output_tokens, :cache_read_tokens, :cache_write_tokens,
                        :reasoning_tokens, :total_tokens, :cost_usd, :duration_ms, :ttft_ms,
                        :failed, :status_code, :session_id, :request_id, :upstream_host,
                        :task_purpose, :dedup_reason, :ingested_at_ms
                    )
                    ON CONFLICT(event_key) DO UPDATE SET
                        timestamp_ms=excluded.timestamp_ms,
                        day_jst=excluded.day_jst,
                        hour_ms=excluded.hour_ms,
                        input_tokens=CASE WHEN excluded.origin = 'custom_local' AND excluded.total_tokens >= external_usage_events.total_tokens THEN excluded.input_tokens ELSE external_usage_events.input_tokens END,
                        output_tokens=CASE WHEN excluded.origin = 'custom_local' AND excluded.total_tokens >= external_usage_events.total_tokens THEN excluded.output_tokens ELSE external_usage_events.output_tokens END,
                        cache_read_tokens=CASE WHEN excluded.origin = 'custom_local' AND excluded.total_tokens >= external_usage_events.total_tokens THEN excluded.cache_read_tokens ELSE external_usage_events.cache_read_tokens END,
                        cache_write_tokens=CASE WHEN excluded.origin = 'custom_local' AND excluded.total_tokens >= external_usage_events.total_tokens THEN excluded.cache_write_tokens ELSE external_usage_events.cache_write_tokens END,
                        reasoning_tokens=CASE WHEN excluded.origin = 'custom_local' AND excluded.total_tokens >= external_usage_events.total_tokens THEN excluded.reasoning_tokens ELSE external_usage_events.reasoning_tokens END,
                        total_tokens=CASE WHEN excluded.origin = 'custom_local' AND excluded.total_tokens >= external_usage_events.total_tokens THEN excluded.total_tokens ELSE external_usage_events.total_tokens END,
                        cost_usd=CASE WHEN excluded.origin = 'custom_local' AND excluded.total_tokens >= external_usage_events.total_tokens THEN COALESCE(excluded.cost_usd, external_usage_events.cost_usd) ELSE external_usage_events.cost_usd END,
                        duration_ms=COALESCE(excluded.duration_ms, external_usage_events.duration_ms),
                        ttft_ms=CASE
                            WHEN excluded.ttft_ms IS NOT NULL AND excluded.duration_ms IS NOT NULL
                                 AND (external_usage_events.duration_ms IS NULL
                                      OR external_usage_events.ttft_ms IS NULL
                                      OR (external_usage_events.duration_ms - external_usage_events.ttft_ms <= 1000
                                          AND excluded.duration_ms - excluded.ttft_ms > 1000))
                            THEN excluded.ttft_ms
                            ELSE COALESCE(external_usage_events.ttft_ms, excluded.ttft_ms)
                        END,
                        account=COALESCE(NULLIF(external_usage_events.account, ''), excluded.account),
                        ingested_at_ms=excluded.ingested_at_ms
                    WHERE (COALESCE(external_usage_events.account, '') = '' AND COALESCE(excluded.account, '') <> '')
                       OR (excluded.origin = 'custom_local' AND excluded.total_tokens > external_usage_events.total_tokens)
                       OR (external_usage_events.duration_ms IS NULL AND excluded.duration_ms IS NOT NULL)
                       OR (excluded.ttft_ms IS NOT NULL AND excluded.duration_ms IS NOT NULL
                           AND external_usage_events.duration_ms IS NOT NULL
                           AND external_usage_events.ttft_ms IS NOT NULL
                           AND external_usage_events.duration_ms - external_usage_events.ttft_ms <= 1000
                           AND excluded.duration_ms - excluded.ttft_ms > 1000)""",
                    row,
                )
            if cur.rowcount:
                inserted += 1

        stats = db.execute(
            "SELECT COUNT(*) AS cnt, MAX(timestamp_ms) AS max_ts FROM external_usage_events WHERE device_id=?",
            (device_id,),
        ).fetchone()
        db.execute(
            """INSERT INTO devices (
                device_id, display_name, platform, magpie_version, collectors_json,
                last_sync_at_ms, last_event_at_ms, last_batch_inserted, last_batch_deduped,
                total_events, last_status, last_error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', NULL)
            ON CONFLICT(device_id) DO UPDATE SET
                display_name=excluded.display_name,
                platform=excluded.platform,
                magpie_version=excluded.magpie_version,
                collectors_json=excluded.collectors_json,
                last_sync_at_ms=excluded.last_sync_at_ms,
                last_event_at_ms=COALESCE(excluded.last_event_at_ms, devices.last_event_at_ms),
                last_batch_inserted=excluded.last_batch_inserted,
                last_batch_deduped=excluded.last_batch_deduped,
                total_events=excluded.total_events,
                last_status='ok',
                last_error=NULL""",
            (
                device_id, display_name, platform, magpie_version, collectors_json,
                now, stats["max_ts"], inserted, deduped, int(stats["cnt"] or 0),
            ),
        )

    active_streams_raw = payload.get("active_streams")
    active_streams_count: int | None = None
    if isinstance(active_streams_raw, list):
        active_streams_count = _update_active_streams(device_id, active_streams_raw, now)

    # Normal ingestion follows the dashboard TTLs. Explicit edits still invalidate immediately.
    result = {
        "status": "ok",
        "device_id": device_id,
        "received": len(cleaned),
        "inserted": inserted,
        "skipped_existing": len(cleaned) - inserted,
        "deduped_against_hg": deduped,
        "total_device_events": int(stats["cnt"] or 0),
    }
    if active_streams_count is not None:
        result["active_streams"] = active_streams_count
    return result


def _window_bounds(window: str, now_ms: int) -> tuple[int, str, str]:
    """Return (since_ms, normalized_window, bucket_mode: 'hour'|'day').

    Calendar-day windows (today/7d/30d/90d) align to local midnight.
    """
    w = (window or "7d").strip().lower()
    # Naive local datetimes keep midnight correct across daylight saving changes.
    today_start = dt.datetime.fromtimestamp(now_ms / 1000.0).replace(hour=0, minute=0, second=0, microsecond=0)
    if w == "today":
        return int(today_start.timestamp() * 1000), "today", "hour"
    if w in ("1d", "24h"):
        return now_ms - 86400_000, "1d", "hour"
    if w == "7d":
        return int((today_start - dt.timedelta(days=6)).timestamp() * 1000), "7d", "day"
    if w == "30d":
        return int((today_start - dt.timedelta(days=29)).timestamp() * 1000), "30d", "day"
    if w == "90d":
        return int((today_start - dt.timedelta(days=89)).timestamp() * 1000), "90d", "day"
    if w == "all":
        return 0, "all", "day"
    raise backend.Rejected("仅支持 today / 1d / 7d / 30d / 90d / all", 400)


def _hg_token_sql_exprs(cols: set[str]) -> dict[str, str]:
    """Build consistent SQL token expressions for HG gateway usage_events.

    Separates reasoning tokens only when they are NOT already included inside output_tokens
    (e.g. Gemini/Vertex thoughtsTokenCount), avoiding double-counting for Claude/OpenAI/xAI.
    """
    in_expr = "COALESCE(normalized_uncached_input_tokens, input_tokens, 0)" if "normalized_uncached_input_tokens" in cols else "COALESCE(input_tokens, 0)"
    cr_expr = "COALESCE(normalized_cache_read_tokens, cache_read_tokens, cached_tokens, 0)" if "normalized_cache_read_tokens" in cols else "COALESCE(cached_tokens, 0)"
    cw_expr = "COALESCE(normalized_cache_creation_tokens, cache_creation_tokens, 0)" if "normalized_cache_creation_tokens" in cols else "0"
    tot_in_expr = (
        f"COALESCE(normalized_total_input_tokens, ({in_expr}) + ({cr_expr}) + ({cw_expr}))"
        if "normalized_total_input_tokens" in cols
        else f"(({in_expr}) + ({cr_expr}) + ({cw_expr}))"
    )
    if "reasoning_tokens" in cols:
        if "total_tokens" in cols:
            extra_reas_expr = (
                "CASE WHEN COALESCE(reasoning_tokens, 0) > 0 AND ("
                "COALESCE(reasoning_tokens, 0) > COALESCE(output_tokens, 0) OR ("
                "COALESCE(total_tokens, 0) > 0 AND "
                f"ABS(total_tokens - (({tot_in_expr}) + COALESCE(output_tokens, 0) + COALESCE(reasoning_tokens, 0))) "
                f"< ABS(total_tokens - (({tot_in_expr}) + COALESCE(output_tokens, 0)))"
                ")) THEN COALESCE(reasoning_tokens, 0) ELSE 0 END"
            )
        else:
            extra_reas_expr = (
                "CASE WHEN COALESCE(reasoning_tokens, 0) > COALESCE(output_tokens, 0) "
                "THEN COALESCE(reasoning_tokens, 0) ELSE 0 END"
            )
        reas_expr = "COALESCE(reasoning_tokens, 0)"
    else:
        extra_reas_expr = "0"
        reas_expr = "0"
    eff_out_expr = f"(COALESCE(output_tokens, 0) + ({extra_reas_expr}))"
    all_tok_expr = f"(({in_expr}) + ({cw_expr}) + ({eff_out_expr}) + ({cr_expr}))"
    return {
        "in": in_expr,
        "cr": cr_expr,
        "cw": cw_expr,
        "reas": reas_expr,
        "extra_reas": extra_reas_expr,
        "eff_out": eff_out_expr,
        "all_tok": all_tok_expr,
    }


def _new_acc() -> dict:
    return {
        "requests": 0, "failed": 0,
        "uncached_input": 0, "input": 0, "output": 0, "reasoning": 0,
        "cache_read": 0, "cache_write": 0, "net_tokens": 0, "tokens": 0,
        "cost_usd": 0.0, "priced_requests": 0, "unpriced_tokens": 0,
        "ttft_sum": 0.0, "ttft_count": 0,
        "speed_tokens": 0, "speed_ms": 0,
    }


def _add_acc(dst: dict, req: int, fail: int, uncached_inp: int, out: int, reas: int, cr: int, cw: int,
             cost: float | None, priced_n: int, ttft_sum: float, ttft_n: int, spd_tok: int, spd_ms: int,
             unpriced_tok: int | None = None) -> None:
    net_in = uncached_inp + cw
    tot = net_in + out + cr
    dst["requests"] += req
    dst["failed"] += fail
    dst["uncached_input"] += uncached_inp
    dst["input"] += net_in
    dst["output"] += out
    dst["reasoning"] += reas
    dst["cache_read"] += cr
    dst["cache_write"] += cw
    dst["net_tokens"] += net_in + out
    dst["tokens"] += tot
    if cost is not None:
        dst["cost_usd"] += cost
    if unpriced_tok is not None:
        dst["unpriced_tokens"] += max(0, int(unpriced_tok))
    elif priced_n <= 0 or cost is None:
        dst["unpriced_tokens"] += tot
    dst["priced_requests"] += priced_n
    dst["ttft_sum"] += ttft_sum
    dst["ttft_count"] += ttft_n
    dst["speed_tokens"] += spd_tok
    dst["speed_ms"] += spd_ms


def _finalize_acc(acc: dict, total_tokens_den: int = 0) -> dict:
    req = acc["requests"]
    tok = acc["tokens"]
    tot_in_with_cache = acc["input"] + acc["cache_read"]
    return {
        "requests": req,
        "failed": acc["failed"],
        "uncached_input": acc["uncached_input"],
        "input": acc["input"],
        "output": acc["output"],
        "reasoning": acc["reasoning"],
        "cache_read": acc["cache_read"],
        "cache_write": acc["cache_write"],
        "net_tokens": acc["net_tokens"],
        "tokens": tok,
        "total_with_cache": tok,
        "share": round((tok / total_tokens_den) * 100, 2) if total_tokens_den > 0 else 0.0,
        "estimated_usd": round(acc["cost_usd"], 4) if acc["priced_requests"] > 0 else None,
        "priced_requests": acc["priced_requests"],
        "unpriced_requests": max(0, req - acc["priced_requests"]),
        "unpriced_tokens": acc["unpriced_tokens"],
        "ttft_avg_ms": round(acc["ttft_sum"] / acc["ttft_count"], 1) if acc["ttft_count"] > 0 else None,
        "tok_per_sec": round(acc["speed_tokens"] * 1000.0 / acc["speed_ms"], 1) if acc["speed_ms"] >= 1000 else None,
        "cache_hit_rate": round((acc["cache_read"] / tot_in_with_cache) * 100, 1) if tot_in_with_cache > 0 else None,
    }


def _estimate_model_cost(model: str, inp: int, out: int, cr: int, cw: int, prices: dict) -> float | None:
    p = prices.get(model) or prices.get(canonical_model(model))
    if not p or not p.get("prompt_configured") or not p.get("completion_configured"):
        return None
    cost = (inp * (p.get("prompt_per_1m") or 0.0) + out * (p.get("completion_per_1m") or 0.0)) / 1_000_000.0
    if cr and p.get("cache_read_configured"):
        cost += cr * (p.get("cache_read_per_1m") or 0.0) / 1_000_000.0
    if cw and p.get("cache_creation_configured"):
        cost += cw * (p.get("cache_creation_per_1m") or 0.0) / 1_000_000.0
    return cost


def _estimate_cache_savings(model: str, cr: int, prices: dict) -> float:
    if cr <= 0:
        return 0.0
    p = prices.get(model) or prices.get(canonical_model(model))
    if not p or not p.get("prompt_configured"):
        return 0.0
    full_rate = float(p.get("prompt_per_1m") or 0.0)
    cr_rate = float(p.get("cache_read_per_1m") or 0.0) if p.get("cache_read_configured") else full_rate * 0.1
    diff = max(0.0, full_rate - cr_rate)
    return cr * diff / 1_000_000.0


def _channel_label(channels: set[str]) -> str:
    has_p = "proxy" in channels
    has_d = "direct" in channels
    if has_p and has_d:
        return "直连 + 反代"
    if has_p:
        return "HG 反代"
    return "本机直连"


def _resolve_hg_consumer(akh: str, req_path: str, raw_ua: str, cm: str, names: dict) -> tuple[str, str, bool, str, str, str, str, str]:
    """Classify a gateway usage_events row into (agent_key, app_label, is_shared_gw, source_tag, task_name, sub_tag, proj_label, app_id)."""
    akh12 = akh[:12]
    tag_app, tag_purpose, ua_app = _parse_client_descriptor(raw_ua)
    app_id = opaque("app:" + akh) if akh else "hg-unknown"
    alias = names.get(app_id, "") if akh else ""
    # Before Kettu sent X-HG-App, its protocol bridge used the entry labelled 应用丙.
    # Restrict fallback to the observed route. A generic Go UA alone identifies no client.
    if not tag_app and alias == "应用丙":
        if (raw_ua == "Go-http-client/1.1" and req_path == "/v1/chat/completions"
                and cm in ("gpt-6.3-astra", "gpt-6.1-terra")):
            tag_app, tag_purpose = "Kettu", "codex"
        elif raw_ua.lower().startswith("claude-cli/"):
            tag_app = "Claude Code"
    if tag_app:
        app_label = tag_app
        is_shared_gw = False
        if tag_app in HG_LOCAL_TOOL_ALIASES:
            agent_key = f"agent:{tag_app}"
            source_tag = "local_gw"
            sub_tag = "终端工具 · 经 HG 网关"
        else:
            agent_key = f"biz:{tag_app}"
            source_tag = "biz_app"
            sub_tag = "自有业务 · 经 HG 网关"
        task_name = tag_purpose or _ua_default_purpose(app_label, req_path, cm)
    elif akh12 in KNOWN_HG_KEY_APPS:
        agent_key, app_label = KNOWN_HG_KEY_APPS[akh12]
        is_shared_gw = False
        source_tag = "biz_app"
        task_name = tag_purpose or _hg_app_default_purpose(app_label, req_path, cm)
        sub_tag = "自有业务 · 经 HG 网关"
    elif alias and not alias.startswith(HG_LEGACY_SHARED_PREFIX) and alias != "Sub2API":
        app_label = alias
        is_shared_gw = False
        if alias in HG_LOCAL_TOOL_ALIASES:
            agent_key = f"agent:{alias}"
            source_tag = "local_gw"
            sub_tag = "终端工具 · 经 HG 网关"
        else:
            agent_key = f"biz:{alias}"
            source_tag = "biz_app"
            sub_tag = "自有业务 · 经 HG 网关"
        task_name = tag_purpose or _hg_app_default_purpose(app_label, req_path, cm)
    elif ua_app:
        app_label = ua_app
        is_shared_gw = False
        agent_key = f"biz:{ua_app}"
        source_tag = "biz_app"
        task_name = tag_purpose or _ua_default_purpose(app_label, req_path, cm)
        sub_tag = "自动识别客户端 · 经 HG 网关"
    elif akh:
        app_label = alias or ("历史共享Key · " + app_id[:6])
        agent_key = f"hg:{app_id}"
        is_shared_gw = True
        source_tag = "gateway"
        task_name = tag_purpose or _hg_app_default_purpose(app_label, req_path, cm)
        sub_tag = "经 HG 网关分发" if alias == "Sub2API" else "旧共享 Key"
    else:
        app_label = "未命名网关调用"
        agent_key = "hg:unknown"
        is_shared_gw = True
        source_tag = "gateway"
        task_name = cm
        sub_tag = "旧共享 Key"
    proj_label = tag_purpose or (app_label if not is_shared_gw else "")
    return agent_key, app_label, is_shared_gw, source_tag, task_name, sub_tag, proj_label, app_id


def _matches_usage_filters(cm: str, pid: str, agent_key: str, agent_label: str, project: str,
                           provider_filter: str, model_filter: str, agent_filter: str, project_filter: str) -> bool:
    return (
        (not provider_filter or pid == provider_filter)
        and (not model_filter or cm.lower() == model_filter)
        and (not agent_filter or agent_filter in (agent_key.lower(), agent_label.lower()))
        and (not project_filter or project.lower() == project_filter)
    )


def _external_usage_identity(agent: str, model: str, provider: str, task_purpose: str) -> tuple:
    eff_model = model or "unknown"
    agent_name = normalize_agent(agent, eff_model)
    pid, plabel = resolve_provider(provider, agent_name, eff_model)
    return canonical_model(eff_model), pid, plabel, f"agent:{agent_name}", agent_name, str(task_purpose or "").strip()


def _fold_hg_gateway(since_ms: int, now_ms: int, bucket_mode: str, provider_filter: str, prices: dict,
                     summary_acc: dict, series_map: dict, devices_map: dict, agents_map: dict,
                     providers_map: dict, models_map: dict, accounts_map: dict,
                     flows_map: dict, rhythm: list[dict], savings_box: list[float],
                     projects_map: dict | None = None, model_filter: str = "",
                     agent_filter: str = "", project_filter: str = "") -> None:
    """Aggregate HG gateway usage_events via SQL GROUP BY, unwrapping into real upstream providers & accounts."""
    if not backend.HISTORY_DB.exists():
        return
    names = insights.aliases()
    acct_notes = load_account_notes(backend.DATA)
    with insights.source(12) as db:
        cols = {r[1] for r in db.execute("PRAGMA table_info(usage_events)")}
        exprs = _hg_token_sql_exprs(cols)
        m_expr = "COALESCE(NULLIF(resolved_model, ''), model)" if "resolved_model" in cols else "model"
        bucket_expr = (
            "(timestamp_ms / 3600000) * 3600000"
            if bucket_mode == "hour"
            else LOCAL_DAY_SQL
        )
        path_expr = "COALESCE(path, '')" if "path" in cols else "''"
        ua_expr = "COALESCE(user_agent, '')" if "user_agent" in cols else "''"
        q = f"""
            SELECT
                {bucket_expr} AS bucket,
                {LOCAL_HOUR_SQL} AS local_hour,
                {m_expr} AS eff_model,
                COALESCE(provider, '') AS provider,
                COALESCE(api_key_hash, '') AS api_key_hash,
                COALESCE(NULLIF(auth_label_snapshot, ''), NULLIF(auth_file_snapshot, ''), CAST(auth_index AS TEXT), '') AS acct_raw,
                COALESCE(auth_file_snapshot, '') AS auth_file,
                {path_expr} AS req_path,
                {ua_expr} AS user_agent,
                COUNT(*) AS req,
                SUM(CASE WHEN failed != 0 THEN 1 ELSE 0 END) AS fail,
                SUM({exprs['in']}) AS inp,
                SUM({exprs['eff_out']}) AS out_tok,
                SUM({exprs['reas']}) AS reas,
                SUM({exprs['cr']}) AS cr,
                SUM({exprs['cw']}) AS cw,
                SUM(CASE WHEN ttft_ms IS NOT NULL AND ttft_ms >= 0 THEN ttft_ms ELSE 0 END) AS ttft_sum,
                SUM(CASE WHEN ttft_ms IS NOT NULL AND ttft_ms >= 0 THEN 1 ELSE 0 END) AS ttft_cnt,
                SUM(CASE WHEN COALESCE(output_tokens,0) >= 100 AND latency_ms IS NOT NULL AND latency_ms > COALESCE(ttft_ms,0) + 1000
                    THEN output_tokens ELSE 0 END) AS spd_tok,
                SUM(CASE WHEN COALESCE(output_tokens,0) >= 100 AND latency_ms IS NOT NULL AND latency_ms > COALESCE(ttft_ms,0) + 1000
                    THEN (latency_ms - COALESCE(ttft_ms,0)) ELSE 0 END) AS spd_ms
            FROM usage_events
            WHERE timestamp_ms >= ? AND timestamp_ms <= ?
            GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9
        """
        for r in db.execute(q, (since_ms, now_ms)):
            eff_model = r["eff_model"] or "unknown"
            cm = canonical_model(eff_model)
            pid, plabel = resolve_provider(r["provider"], "", eff_model)

            akh = r["api_key_hash"] or ""
            req_path = r["req_path"] or ""
            raw_ua = r["user_agent"] or ""
            agent_key, app_label, is_shared_gw, source_tag, task_name, sub_tag, proj_label, app_id = _resolve_hg_consumer(
                akh, req_path, raw_ua, cm, names
            )
            if not _matches_usage_filters(cm, pid, agent_key, app_label, proj_label,
                                          provider_filter, model_filter, agent_filter, project_filter):
                continue

            req, fail = int(r["req"]), int(r["fail"])
            inp, out, reas = int(r["inp"] or 0), int(r["out_tok"] or 0), int(r["reas"] or 0)
            cr, cw = int(r["cr"] or 0), int(r["cw"] or 0)
            tok = inp + cw + out + cr
            ttft_s, ttft_n = float(r["ttft_sum"] or 0), int(r["ttft_cnt"] or 0)
            spd_t, spd_m = int(r["spd_tok"] or 0), int(r["spd_ms"] or 0)
            cost = _estimate_model_cost(eff_model, inp, out, cr, cw, prices)
            priced_n = req if cost is not None else 0
            savings_box[0] += _estimate_cache_savings(eff_model, cr, prices)

            args = (req, fail, inp, out, reas, cr, cw, cost, priced_n, ttft_s, ttft_n, spd_t, spd_m)
            _add_acc(summary_acc, *args)

            h_idx = int(r["local_hour"] or 0) % 24
            rhythm[h_idx]["tokens"] += tok
            rhythm[h_idx]["requests"] += req

            hg_dev = devices_map.setdefault("hg-clients", {"id": "hg-clients", "label": "网关服务端应用", "platform": "service", "acc": _new_acc()})
            _add_acc(hg_dev["acc"], *args)

            bk = str(r["bucket"])
            sb = series_map.setdefault(bk, {"bucket": bk, "gateway_tokens": 0, "local_tokens": 0, "by_provider": {}, "by_agent": {}, "acc": _new_acc()})
            sb["gateway_tokens"] += tok
            sb["by_provider"][plabel] = sb["by_provider"].get(plabel, 0) + tok
            sb["by_agent"][app_label] = sb["by_agent"].get(app_label, 0) + tok
            _add_acc(sb["acc"], *args)

            if projects_map is not None and proj_label:
                pj = projects_map.setdefault(proj_label, {"id": proj_label, "label": proj_label, "providers": set(), "acc": _new_acc()})
                pj["providers"].add(plabel)
                _add_acc(pj["acc"], *args)

            ag = agents_map.setdefault(agent_key, {
                "id": agent_key, "label": app_label, "sub": sub_tag, "source": source_tag,
                "alias_id": app_id if akh else "", "shared_gw": is_shared_gw,
                "direct_hg": not is_shared_gw,
                "providers": set(), "sub_tasks": {}, "acc": _new_acc(),
            })
            ag["providers"].add(plabel)
            _add_acc(ag["acc"], *args)
            st = ag["sub_tasks"].setdefault(task_name, _new_acc())
            _add_acc(st, *args)

            afs = r["auth_file"]
            acct_raw = r["acct_raw"] or ""
            legacy_id = opaque(afs) if afs else opaque("auth:" + (acct_raw or "unknown"))
            note = acct_notes.get(legacy_id, "")
            acct_key, acct_label = normalize_account(acct_raw, pid, plabel, "proxy", note=note)

            pv = providers_map.setdefault(pid, {
                "id": pid, "label": plabel, "channels": set(), "account_ids": set(), "acc": _new_acc(),
            })
            pv["channels"].add("proxy")
            pv["account_ids"].add(acct_key)
            _add_acc(pv["acc"], *args)

            ac = accounts_map.setdefault(acct_key, {
                "id": acct_key, "label": acct_label, "provider_id": pid, "provider_label": plabel,
                "channels": set(), "acc": _new_acc(),
            })
            ac["channels"].add("proxy")
            if note and "(" not in ac["label"] and "@" in ac["label"]:
                ac["label"] = acct_label
            _add_acc(ac["acc"], *args)

            mm = models_map.setdefault(cm, {"id": cm, "label": cm, "providers": set(), "acc": _new_acc()})
            mm["providers"].add(plabel)
            _add_acc(mm["acc"], *args)

            fk = (pid, plabel, agent_key, app_label)
            fl = flows_map.setdefault(fk, {"tokens": 0, "requests": 0, "cost_usd": 0.0})
            budget = fl.setdefault("_hg_budgets", {}).setdefault((cm, task_name), _new_acc())
            _add_acc(budget, *args)
            fl["tokens"] += tok
            fl["requests"] += req
            if cost is not None:
                fl["cost_usd"] += cost


def _fold_external_events(since_ms: int, now_ms: int, bucket_mode: str, device_filter: str, provider_filter: str,
                          prices: dict, summary_acc: dict, series_map: dict, devices_map: dict,
                          agents_map: dict, providers_map: dict, models_map: dict, accounts_map: dict,
                          flows_map: dict, rhythm: list[dict], savings_box: list[float],
                          projects_map: dict | None = None, model_filter: str = "",
                          agent_filter: str = "", project_filter: str = "") -> tuple[list[dict], dict, list[dict]]:
    """Aggregate deduplicated multi-platform external events + top sessions + device heartbeats."""
    sessions_out: list[dict] = []
    dedup_stats = {"requests": 0, "tokens": 0}
    registered_devices: list[dict] = []
    with connect(readonly=True) as db:
        if db is None:
            return sessions_out, dedup_stats, registered_devices
        dev_rows = db.execute("SELECT * FROM devices ORDER BY last_sync_at_ms DESC").fetchall()
        dev_lookup: dict[str, dict] = {}
        for d in dev_rows:
            dd = dict(d)
            try:
                dd["collectors"] = json.loads(dd.get("collectors_json") or "[]")
            except ValueError:
                dd["collectors"] = []
            dd.pop("collectors_json", None)
            dev_lookup[dd["device_id"]] = dd
            registered_devices.append(dd)

        where = ["timestamp_ms >= ?", "timestamp_ms <= ?"]
        params: list = [since_ms, now_ms]
        if device_filter:
            where.append("device_id = ?")
            params.append(device_filter)
        where_sql = " AND ".join(where)

        bucket_expr = "hour_ms" if bucket_mode == "hour" else LOCAL_DAY_SQL
        ext_cols = {r[1] for r in db.execute("PRAGMA table_info(external_usage_events)")}
        tp_expr = "COALESCE(task_purpose, '')" if "task_purpose" in ext_cols else "''"
        model_expr = "COALESCE(NULLIF(served_model, ''), model)"
        filter_args = (provider_filter, model_filter, agent_filter, project_filter)
        match_where = ""
        if any(filter_args):
            def match_event(agent, model, provider, purpose):
                cm, pid, _, key, label, project = _external_usage_identity(agent, model, provider, purpose)
                return _matches_usage_filters(cm, pid, key, label, project, *filter_args)

            db.create_function("usage_matches", 4, match_event, deterministic=True)
            match_where = f" AND usage_matches(agent, {model_expr}, provider, {tp_expr})"

        dr = db.execute(
            f"SELECT COUNT(*) AS req, COALESCE(SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens), 0) AS tok "
            f"FROM external_usage_events WHERE {where_sql} AND dedup_reason != '' AND dedup_reason != 'app_breakdown'{match_where}",
            params,
        ).fetchone()
        dedup_stats = {"requests": int(dr["req"] or 0), "tokens": int(dr["tok"] or 0)}

        q = f"""
            SELECT
                {bucket_expr} AS bucket,
                {LOCAL_HOUR_SQL} AS local_hour,
                device_id,
                agent,
                {tp_expr} AS task_purpose,
                COALESCE(provider, '') AS provider,
                COALESCE(account, '') AS account,
                COALESCE(NULLIF(served_model, ''), model) AS eff_model,
                COUNT(*) AS req,
                SUM(CASE WHEN failed != 0 THEN 1 ELSE 0 END) AS fail,
                SUM(input_tokens) AS inp,
                SUM(output_tokens) AS out_tok,
                SUM(reasoning_tokens) AS reas,
                SUM(cache_read_tokens) AS cr,
                SUM(cache_write_tokens) AS cw,
                SUM(CASE WHEN cost_usd IS NOT NULL THEN cost_usd ELSE 0 END) AS cost_sum,
                SUM(CASE WHEN cost_usd IS NOT NULL THEN 1 ELSE 0 END) AS priced_cnt,
                SUM(CASE WHEN cost_usd IS NULL THEN input_tokens ELSE 0 END) AS unp_in,
                SUM(CASE WHEN cost_usd IS NULL THEN output_tokens ELSE 0 END) AS unp_out,
                SUM(CASE WHEN cost_usd IS NULL THEN cache_read_tokens ELSE 0 END) AS unp_cr,
                SUM(CASE WHEN cost_usd IS NULL THEN cache_write_tokens ELSE 0 END) AS unp_cw,
                SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS unp_cnt,
                SUM(CASE WHEN ttft_ms IS NOT NULL AND ttft_ms >= 0 THEN ttft_ms ELSE 0 END) AS ttft_sum,
                SUM(CASE WHEN ttft_ms IS NOT NULL AND ttft_ms >= 0 THEN 1 ELSE 0 END) AS ttft_cnt,
                SUM(CASE WHEN output_tokens >= 100 AND duration_ms IS NOT NULL AND duration_ms > COALESCE(ttft_ms, 0) + 1000
                    THEN output_tokens ELSE 0 END) AS spd_tok,
                SUM(CASE WHEN output_tokens >= 100 AND duration_ms IS NOT NULL AND duration_ms > COALESCE(ttft_ms, 0) + 1000
                    THEN (duration_ms - COALESCE(ttft_ms, 0)) ELSE 0 END) AS spd_ms
            FROM external_usage_events
            WHERE {where_sql} AND dedup_reason = ''
            GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
        """
        for r in db.execute(q, params):
            eff_model = r["eff_model"] or "unknown"
            cm, pid, plabel, agent_key, agent_name, proj_label = _external_usage_identity(
                r["agent"], eff_model, r["provider"], r["task_purpose"]
            )
            if not _matches_usage_filters(cm, pid, agent_key, agent_name, proj_label, *filter_args):
                continue

            req, fail = int(r["req"]), int(r["fail"])
            inp, out, reas = int(r["inp"] or 0), int(r["out_tok"] or 0), int(r["reas"] or 0)
            cr, cw = int(r["cr"] or 0), int(r["cw"] or 0)
            tok = inp + cw + out + cr
            cost_val = float(r["cost_sum"] or 0.0)
            priced_n = int(r["priced_cnt"] or 0)
            unp_cnt = int(r["unp_cnt"] or 0)
            unp_tok = 0
            if unp_cnt > 0:
                u_in, u_out, u_cr, u_cw = int(r["unp_in"] or 0), int(r["unp_out"] or 0), int(r["unp_cr"] or 0), int(r["unp_cw"] or 0)
                fallback = _estimate_model_cost(eff_model, u_in, u_out, u_cr, u_cw, prices)
                if fallback is not None:
                    cost_val += fallback
                    priced_n += unp_cnt
                else:
                    unp_tok = u_in + u_out + u_cr + u_cw
            cost = cost_val if priced_n > 0 else None
            savings_box[0] += _estimate_cache_savings(eff_model, cr, prices)
            ttft_s, ttft_n = float(r["ttft_sum"] or 0), int(r["ttft_cnt"] or 0)
            spd_t, spd_m = int(r["spd_tok"] or 0), int(r["spd_ms"] or 0)
            args = (req, fail, inp, out, reas, cr, cw, cost, priced_n, ttft_s, ttft_n, spd_t, spd_m, unp_tok)

            _add_acc(summary_acc, *args)

            h_idx = int(r["local_hour"] or 0) % 24
            rhythm[h_idx]["tokens"] += tok
            rhythm[h_idx]["requests"] += req

            dev_id = r["device_id"]
            dmeta = dev_lookup.get(dev_id, {})
            dv = devices_map.setdefault(dev_id, {
                "id": dev_id,
                "label": dmeta.get("display_name") or dev_id,
                "platform": dmeta.get("platform") or "unknown",
                "last_sync_at_ms": dmeta.get("last_sync_at_ms"),
                "acc": _new_acc(),
            })
            _add_acc(dv["acc"], *args)

            bk = str(r["bucket"])
            sb = series_map.setdefault(bk, {"bucket": bk, "gateway_tokens": 0, "local_tokens": 0, "by_provider": {}, "by_agent": {}, "acc": _new_acc()})
            sb["local_tokens"] += tok
            sb["by_provider"][plabel] = sb["by_provider"].get(plabel, 0) + tok
            sb["by_agent"][agent_name] = sb["by_agent"].get(agent_name, 0) + tok
            _add_acc(sb["acc"], *args)

            ag = agents_map.setdefault(agent_key, {
                "id": agent_key, "label": agent_name, "sub": "客户端工具", "source": "local",
                "providers": set(), "sub_tasks": {}, "acc": _new_acc(),
            })
            ag["providers"].add(plabel)
            _add_acc(ag["acc"], *args)
            st = ag["sub_tasks"].setdefault(proj_label or cm, _new_acc())
            _add_acc(st, *args)

            if projects_map is not None and proj_label:
                pj = projects_map.setdefault(proj_label, {"id": proj_label, "label": proj_label, "providers": set(), "acc": _new_acc()})
                pj["providers"].add(plabel)
                _add_acc(pj["acc"], *args)

            acct_key, acct_label = normalize_account(r["account"], pid, plabel, "direct")

            pv = providers_map.setdefault(pid, {
                "id": pid, "label": plabel, "channels": set(), "account_ids": set(), "acc": _new_acc(),
            })
            pv["channels"].add("direct")
            pv["account_ids"].add(acct_key)
            _add_acc(pv["acc"], *args)

            ac = accounts_map.setdefault(acct_key, {
                "id": acct_key, "label": acct_label, "provider_id": pid, "provider_label": plabel,
                "channels": set(), "acc": _new_acc(),
            })
            ac["channels"].add("direct")
            _add_acc(ac["acc"], *args)

            mm = models_map.setdefault(cm, {"id": cm, "label": cm, "providers": set(), "acc": _new_acc()})
            mm["providers"].add(plabel)
            _add_acc(mm["acc"], *args)

            fk = (pid, plabel, agent_key, agent_name)
            fl = flows_map.setdefault(fk, {"tokens": 0, "requests": 0, "cost_usd": 0.0})
            fl["tokens"] += tok
            fl["requests"] += req
            if cost is not None:
                fl["cost_usd"] += cost

        db.create_function("usage_agent", 2, lambda agent, model: normalize_agent(agent, model or "unknown"), deterministic=True)
        db.create_function("usage_model", 1, lambda model: canonical_model(model or "unknown"), deterministic=True)
        db.create_function("usage_provider", 3, lambda provider, agent, model: resolve_provider(
            provider, normalize_agent(agent, model or "unknown"), model or "unknown")[1], deterministic=True)
        sq = f"""
            SELECT
                device_id, usage_agent(agent, {model_expr}) AS session_agent, session_id,
                MIN(usage_provider(provider, agent, {model_expr})) AS min_provider,
                MAX(usage_provider(provider, agent, {model_expr})) AS max_provider,
                COUNT(*) AS req,
                SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens) AS tok,
                SUM(input_tokens + cache_write_tokens) AS inp,
                SUM(output_tokens) AS out_tok,
                SUM(cache_read_tokens) AS cr,
                SUM(cache_write_tokens) AS cw,
                SUM(CASE WHEN cost_usd IS NOT NULL THEN cost_usd ELSE 0 END) AS cost_sum,
                SUM(CASE WHEN cost_usd IS NOT NULL THEN 1 ELSE 0 END) AS priced_cnt,
                MAX(timestamp_ms) AS last_at,
                MIN(usage_model({model_expr})) AS min_model,
                MAX(usage_model({model_expr})) AS max_model
            FROM external_usage_events
            WHERE {where_sql} AND dedup_reason = '' AND session_id != ''{match_where}
            GROUP BY device_id, session_agent, session_id
            ORDER BY tok DESC, last_at DESC, device_id, session_agent, session_id
            LIMIT 30
        """
        for sr in db.execute(sq, params):
            dev_id = sr["device_id"]
            dmeta = dev_lookup.get(dev_id, {})
            sessions_out.append({
                "device_id": dev_id,
                "device": dmeta.get("display_name") or dev_id,
                "agent": sr["session_agent"],
                "provider_label": sr["min_provider"] if sr["min_provider"] == sr["max_provider"] else "多供给",
                "session_id": sr["session_id"],
                "model": sr["min_model"] if sr["min_model"] == sr["max_model"] else "多模型",
                "requests": int(sr["req"]),
                "tokens": int(sr["tok"] or 0),
                "input": int(sr["inp"] or 0),
                "output": int(sr["out_tok"] or 0),
                "cache_read": int(sr["cr"] or 0),
                "cache_write": int(sr["cw"] or 0),
                "estimated_usd": round(float(sr["cost_sum"]), 4) if int(sr["priced_cnt"] or 0) > 0 else None,
                "last_at": int(sr["last_at"] or 0),
            })

    return sessions_out, dedup_stats, registered_devices


def _usage_period_buckets(since_ms: int, end_ms: int, norm_scope: str, provider_filter: str,
                          model_filter: str, agent_filter: str, project_filter: str, *, by_day: bool) -> dict:
    """Use the same event dimensions as the summary, projecting only dimensions required by the filters."""
    buckets = {}
    filters = (provider_filter, model_filter, agent_filter, project_filter)

    def accumulate(r):
        v = buckets.setdefault(r["d"], {"tokens": 0, "requests": 0})
        v["tokens"] += int(r["tok"] or 0)
        v["requests"] += int(r["req"] or 0)

    if norm_scope in ("all", "gateway") and backend.HISTORY_DB.exists():
        with insights.source(6) as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(usage_events)")}
            exprs = _hg_token_sql_exprs(cols)
            day = LOCAL_DAY_SQL if by_day else "''"
            m = "COALESCE(NULLIF(resolved_model, ''), model)" if "resolved_model" in cols else "model"
            consumer = bool(agent_filter or project_filter)
            if consumer:
                names = insights.aliases()
            fields = [
                (day, "d"),
                (m if any(filters) else "''", "eff_model"),
                ("COALESCE(provider,'')" if provider_filter else "''", "provider"),
                ("COALESCE(api_key_hash,'')" if consumer else "''", "akh"),
                ("COALESCE(path,'')" if consumer and "path" in cols else "''", "req_path"),
                ("COALESCE(user_agent,'')" if consumer and "user_agent" in cols else "''", "user_agent"),
            ]
            projection = ", ".join(f"{expr} AS {label}" for expr, label in fields)
            for r in db.execute(
                f"SELECT {projection}, COUNT(*) AS req, SUM({exprs['all_tok']}) AS tok "
                "FROM usage_events WHERE timestamp_ms >= ? AND timestamp_ms <= ? GROUP BY 1,2,3,4,5,6",
                (since_ms, end_ms),
            ):
                eff_model = r["eff_model"] or "unknown"
                cm = canonical_model(eff_model) if any(filters) else ""
                pid = resolve_provider(r["provider"], "", eff_model)[0] if provider_filter else ""
                agent_key = app_label = project = ""
                if consumer:
                    agent_key, app_label, _, _, _, _, project, _ = _resolve_hg_consumer(
                        r["akh"], r["req_path"], r["user_agent"], cm, names
                    )
                if _matches_usage_filters(cm, pid, agent_key, app_label, project, *filters):
                    accumulate(r)

    if norm_scope in ("all", "local") or norm_scope.startswith("device:"):
        dev_filter = norm_scope.split(":", 1)[1] if norm_scope.startswith("device:") else ""
        with connect(readonly=True) as db:
            if db is not None:
                where = ["timestamp_ms >= ?", "timestamp_ms <= ?", "dedup_reason = ''"]
                params: list = [since_ms, end_ms]
                if dev_filter:
                    where.append("device_id = ?")
                    params.append(dev_filter)
                cols = {r[1] for r in db.execute("PRAGMA table_info(external_usage_events)")} if project_filter else set()
                fields = [
                    (LOCAL_DAY_SQL if by_day else "''", "d"),
                    ("agent" if agent_filter or provider_filter else "''", "agent"),
                    ("COALESCE(provider,'')" if provider_filter else "''", "provider"),
                    ("COALESCE(NULLIF(served_model,''), model)" if model_filter or agent_filter or provider_filter else "''", "eff_model"),
                    ("COALESCE(task_purpose,'')" if "task_purpose" in cols else "''", "task_purpose"),
                ]
                projection = ", ".join(f"{expr} AS {label}" for expr, label in fields)
                for r in db.execute(
                    f"SELECT {projection}, COUNT(*) AS req, "
                    "SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens) AS tok "
                    f"FROM external_usage_events WHERE {' AND '.join(where)} GROUP BY 1,2,3,4,5",
                    params,
                ):
                    if any(filters):
                        cm, pid, _, key, label, project = _external_usage_identity(
                            r["agent"], r["eff_model"], r["provider"], r["task_purpose"]
                        )
                        if not _matches_usage_filters(cm, pid, key, label, project, *filters):
                            continue
                    accumulate(r)
    return buckets


def _compute_heatmap(now_ms: int, norm_scope: str, provider_filter: str, model_filter: str = "",
                     agent_filter: str = "", project_filter: str = "", *, refresh: bool = False) -> dict | None:
    """Compute 91-day (13-week) GitHub-style daily token heatmap, streak, and peak day."""
    today = dt.date.fromtimestamp(now_ms / 1000.0)
    ck = (today, norm_scope, provider_filter, model_filter, agent_filter, project_filter)
    with UNIFIED_LOCK:
        version = CACHE_VERSION
        cached = HEATMAP_CACHE.get(ck)
        if not refresh and cached and time.monotonic() - cached[0] < HEATMAP_TTL_SEC:
            return cached[1]

    # Align start to Monday 12+ weeks ago (total 91..97 days ending today)
    start_date = today - dt.timedelta(days=90)
    start_date = start_date - dt.timedelta(days=start_date.weekday())
    since_ms = int(dt.datetime(start_date.year, start_date.month, start_date.day).timestamp() * 1000)
    try:
        daily = _usage_period_buckets(since_ms, now_ms, norm_scope, provider_filter, model_filter,
                                      agent_filter, project_filter, by_day=True)
    except sqlite3.Error:
        # A failed source cannot be represented as zero usage.
        return None

    days_list = []
    cur = start_date
    while cur <= today:
        ds = cur.isoformat()
        v = daily.get(ds, {"tokens": 0, "requests": 0})
        days_list.append({"date": ds, "weekday": cur.weekday(), "tokens": v["tokens"], "requests": v["requests"]})
        cur += dt.timedelta(days=1)

    non_zero = sorted(d["tokens"] for d in days_list if d["tokens"] > 0)
    p25 = non_zero[len(non_zero) // 4] if non_zero else 1
    p50 = non_zero[len(non_zero) // 2] if non_zero else 1
    p80 = non_zero[int(len(non_zero) * 0.8)] if non_zero else 1
    for d in days_list:
        t = d["tokens"]
        d["level"] = 0 if t <= 0 else 1 if t <= p25 else 2 if t <= p50 else 3 if t <= p80 else 4

    streak = 0
    for d in reversed(days_list):
        if d["tokens"] > 0:
            streak += 1
        elif d["date"] == today.isoformat():
            continue
        else:
            break

    longest_streak = 0
    cur_run = 0
    weekday_totals = [0] * 7
    for d in days_list:
        if d["tokens"] > 0:
            cur_run += 1
            if cur_run > longest_streak:
                longest_streak = cur_run
            weekday_totals[d["weekday"]] += d["tokens"]
        else:
            cur_run = 0
    peak = max(days_list, key=lambda d: d["tokens"], default=None)
    active_days = sum(1 for d in days_list if d["tokens"] > 0)
    total_hm = sum(d["tokens"] for d in days_list)
    peak_wd_idx = max(range(7), key=lambda w: weekday_totals[w]) if total_hm > 0 else None
    out = {
        "days": days_list,
        "streak_days": streak,
        "longest_streak": longest_streak,
        "active_days": active_days,
        "total_days": len(days_list),
        "daily_avg_tokens": round(total_hm / active_days) if active_days else 0,
        "peak_weekday": {
            "weekday": peak_wd_idx,
            "tokens": weekday_totals[peak_wd_idx],
            "share": round(weekday_totals[peak_wd_idx] * 100.0 / total_hm, 1) if total_hm > 0 else 0.0,
        } if peak_wd_idx is not None and weekday_totals[peak_wd_idx] > 0 else None,
        "peak_day": {"date": peak["date"], "tokens": peak["tokens"], "requests": peak["requests"]} if peak and peak["tokens"] > 0 else None,
    }
    with UNIFIED_LOCK:
        if version == CACHE_VERSION:
            if len(HEATMAP_CACHE) >= 64 and ck not in HEATMAP_CACHE:
                del HEATMAP_CACHE[next(iter(HEATMAP_CACHE))]
            HEATMAP_CACHE[ck] = (time.monotonic(), out)
    return out


def _compute_prev_comparison(since_ms: int, now_ms: int, norm_scope: str, provider_filter: str,
                             cur_tokens: int, cur_reqs: int, model_filter: str = "",
                             agent_filter: str = "", project_filter: str = "") -> dict | None:
    if since_ms <= 0:
        return None
    span = now_ms - since_ms
    if span <= 0 or span > 100 * 86400_000:
        return None
    try:
        prior = _usage_period_buckets(since_ms - span, since_ms - 1, norm_scope, provider_filter,
                                      model_filter, agent_filter, project_filter, by_day=False)
    except sqlite3.Error:
        return None
    prev = prior.get("", {})
    prev_tok, prev_req = prev.get("tokens", 0), prev.get("requests", 0)

    return {
        "prev_tokens": prev_tok,
        "prev_requests": prev_req,
        "tokens_delta_pct": round((cur_tokens - prev_tok) * 100.0 / prev_tok, 1) if prev_tok > 0 else None,
        "requests_delta_pct": round((cur_reqs - prev_req) * 100.0 / prev_req, 1) if prev_req > 0 else None,
    }


def _partition_usage_budget(acc: dict, weights: list[int]) -> list[dict]:
    """Partition one observed budget without inventing counters or token components."""
    def distribute(total: int, sizes: list[int]) -> list[int]:
        denominator = sum(sizes)
        if not denominator:
            return [0] * len(sizes)
        qr = [divmod(total * size, denominator) for size in sizes]
        result = [q for q, _ in qr]
        for i in sorted(range(len(sizes)), key=lambda i: -qr[i][1])[:total - sum(result)]:
            result[i] += 1
        return result

    shares = [_new_acc() for _ in weights]
    component_caps = weights.copy()
    for field in ("uncached_input", "cache_write", "output", "cache_read"):
        portions = distribute(acc[field], component_caps)
        for i, value in enumerate(portions):
            shares[i][field] = value
            component_caps[i] -= value
    for share in shares:
        share["input"] = share["uncached_input"] + share["cache_write"]
        share["net_tokens"] = share["input"] + share["output"]
        share["tokens"] = share["net_tokens"] + share["cache_read"]
    for field in ("requests", "reasoning", "unpriced_tokens", "speed_tokens", "speed_ms"):
        for share, value in zip(shares, distribute(acc[field], weights)):
            share[field] = value
    for field in ("failed", "priced_requests", "ttft_count"):
        for share, value in zip(shares, distribute(acc[field], [s["requests"] for s in shares])):
            share[field] = value
    for field, measure in (("cost_usd", "priced_requests"), ("ttft_sum", "ttft_count")):
        sizes = [s[measure] for s in shares]
        denominator = sum(sizes)
        if denominator:
            for share, size in zip(shares, sizes):
                share[field] = acc[field] * size / denominator
    return shares


def _fold_app_breakdowns(since_ms: int, now_ms: int, provider_filter: str, prices: dict,
                         agents_map: dict, flows_map: dict) -> None:
    """Use app telemetry as attribution hints, not as another source of usage.

    Budgets are real HG usage for one provider + canonical model in the chosen
    window. Dedicated usage consumes its own app's hints before shared keys can
    be reattributed. Both application and purpose estimates are bounded by the
    observed budgets, including the unattributed remainder.
    """
    with connect(readonly=True) as db:
        if db is None:
            return
        cols = {r[1] for r in db.execute("PRAGMA table_info(external_usage_events)")}
        purpose = "COALESCE(task_purpose, '')" if "task_purpose" in cols else "''"
        hints: dict[tuple[str, str], dict[tuple[str, str], int]] = {}
        for r in db.execute(f"""
            SELECT agent, {purpose} AS purpose, COALESCE(NULLIF(served_model, ''), model) AS model,
                   SUM(input_tokens+output_tokens+cache_read_tokens+cache_write_tokens) AS tokens
            FROM external_usage_events
            WHERE timestamp_ms BETWEEN ? AND ? AND origin = 'app_breakdown'
            GROUP BY 1,2,3 ORDER BY 1,2,3
        """, (since_ms, now_ms)):
            model = r["model"] or "unknown"
            pid, _ = resolve_provider("", "", model)
            if provider_filter and pid != provider_filter:
                continue
            app = (r["agent"] or "").strip()
            tok = int(r["tokens"] or 0)
            if not app or tok <= 0:
                continue
            cm = canonical_model(model)
            key = (app, (r["purpose"] or cm).strip() or cm)
            group = hints.setdefault((pid, cm), {})
            group[key] = group.get(key, 0) + tok

    def add(dst, entry, factor=1):
        for metric, value in entry.items():
            dst[metric] += factor * value

    # Dedicated traffic has known app identity; only its purpose may be estimated.
    # Visit known budgets before shared budgets, so the same hint is not spent twice.
    budgets = sorted(
        (bool(agents_map[fk[2]].get("shared_gw")), fk, cm, task, acc)
        for fk, flow in flows_map.items() if fk[2] in agents_map
        for (cm, task), acc in flow.get("_hg_budgets", {}).items()
        if acc["tokens"] > 0
    )
    for shared, fk, cm, task, budget in budgets:
        pid, plabel, aid, label = fk
        group = hints.get((pid, cm), {})
        keys = [key for key, weight in group.items()
                if weight > 0 and (shared or (aid == f"biz:{key[0]}" and label == key[0]))]
        weights = [group[key] for key in keys]
        available = budget["tokens"]
        if not weights:
            continue
        # Proportional integer allocation avoids query-order bias if telemetry overflows.
        wanted = sum(weights)
        if wanted > available:
            qr = [divmod(w * available, wanted) for w in weights]
            weights = [q for q, _ in qr]
            for i in sorted(range(len(weights)), key=lambda i: -qr[i][1])[:available - sum(weights)]:
                weights[i] += 1
        weights.append(available - sum(weights))
        portions = _partition_usage_budget(budget, weights)
        old = agents_map[aid]
        source_flow = flows_map[fk]
        for key, portion in zip(keys, portions):
            app, purpose = key
            tok = portion["tokens"]
            if not tok:
                continue
            group[key] -= tok
            if not shared:
                if task != purpose and not app.startswith("外部分享"):
                    add(old["sub_tasks"][task], portion, -1)
                    add(old["sub_tasks"].setdefault(purpose, _new_acc()), portion)
                    old["estimated_purpose_tokens"] = old.get("estimated_purpose_tokens", 0) + tok
                continue
            external = app.startswith("外部分享")
            target = f"biz:{app}"
            dest = agents_map.setdefault(target, {
                "id": target, "label": app, "source": "external_share" if external else "biz_app",
                "is_external": external, "providers": set(), "sub_tasks": {}, "acc": _new_acc(),
            })
            dest["providers"].add(plabel)
            dest["estimated_attribution_tokens"] = dest.get("estimated_attribution_tokens", 0) + tok
            add(old["acc"], portion, -1)
            add(dest["acc"], portion)
            add(old["sub_tasks"][task], portion, -1)
            if not external:
                add(dest["sub_tasks"].setdefault(purpose, _new_acc()), portion)
            flow = flows_map.setdefault((pid, plabel, target, app), {
                "tokens": 0, "requests": 0, "cost_usd": 0.0,
            })
            flow["estimated_attribution_tokens"] = flow.get("estimated_attribution_tokens", 0) + tok
            for metric in ("tokens", "requests", "cost_usd"):
                source_flow[metric] -= portion[metric]
                flow[metric] += portion[metric]

    for shared, fk, _, _, _ in budgets:
        aid = fk[2]
        if shared and aid in agents_map and not any(agents_map[aid]["acc"].values()):
            del agents_map[aid]


def unified_summary(window: str = "7d", scope: str = "all", provider: str = "",
                    model: str = "", agent: str = "", project: str = "", *, refresh: bool = False) -> dict:
    """Return separated Consumer (who uses) & Provider (who supplies) analytics with Sankey flows & heatmap."""
    now = int(time.time() * 1000)
    since_ms, norm_win, bucket_mode = _window_bounds(window, now)
    norm_scope = (scope or "all").strip()
    if norm_scope not in ("all", "gateway", "local") and not norm_scope.startswith("device:"):
        raise backend.Rejected("scope 参数无效", 400)
    norm_prov = (provider or "").strip().lower()
    norm_model = (model or "").strip().lower()
    norm_agent = (agent or "").strip().lower()
    norm_project = (project or "").strip().lower()

    cache_key = (norm_win, norm_scope, norm_prov, norm_model, norm_agent, norm_project)
    with UNIFIED_LOCK:
        version = CACHE_VERSION
        cached = UNIFIED_CACHE.get(cache_key)
        if not refresh and cached and time.monotonic() - cached[0] < CACHE_TTL_SEC:
            return cached[1]

    t0 = time.monotonic()
    prices: dict = {}
    if backend.HISTORY_DB.exists():
        try:
            with insights.source(4) as db:
                prices, _, _ = insights._load_pricing_tables(db)
        except Exception:
            prices = {}

    summary_acc = _new_acc()
    series_map: dict[str, dict] = {}
    devices_map: dict[str, dict] = {}
    agents_map: dict[str, dict] = {}
    providers_map: dict[str, dict] = {}
    models_map: dict[str, dict] = {}
    accounts_map: dict[str, dict] = {}
    projects_map: dict[str, dict] = {}
    flows_map: dict[tuple[str, str, str, str], dict] = {}
    rhythm = [{"hour": h, "tokens": 0, "requests": 0} for h in range(24)]
    savings_box = [0.0]

    if norm_scope in ("all", "gateway"):
        _fold_hg_gateway(
            since_ms, now, bucket_mode, norm_prov, prices,
            summary_acc, series_map, devices_map, agents_map,
            providers_map, models_map, accounts_map, flows_map, rhythm, savings_box,
            projects_map=projects_map, model_filter=norm_model,
            agent_filter=norm_agent, project_filter=norm_project,
        )

    sessions_out: list[dict] = []
    dedup_stats = {"requests": 0, "tokens": 0}
    registered_devices: list[dict] = []
    if norm_scope in ("all", "local") or norm_scope.startswith("device:"):
        dev_filter = norm_scope.split(":", 1)[1] if norm_scope.startswith("device:") else ""
        sessions_out, dedup_stats, registered_devices = _fold_external_events(
            since_ms, now, bucket_mode, dev_filter, norm_prov, prices,
            summary_acc, series_map, devices_map, agents_map,
            providers_map, models_map, accounts_map, flows_map, rhythm, savings_box,
            projects_map=projects_map, model_filter=norm_model,
            agent_filter=norm_agent, project_filter=norm_project,
        )
    else:
        with connect(readonly=True) as db:
            if db is not None:
                for d in db.execute("SELECT * FROM devices ORDER BY last_sync_at_ms DESC").fetchall():
                    dd = dict(d)
                    try:
                        dd["collectors"] = json.loads(dd.get("collectors_json") or "[]")
                    except ValueError:
                        dd["collectors"] = []
                    dd.pop("collectors_json", None)
                    registered_devices.append(dd)

    if norm_scope in ("all", "gateway") and not (norm_model or norm_agent or norm_project):
        _fold_app_breakdowns(since_ms, now, norm_prov, prices, agents_map, flows_map)

    total_tok = summary_acc["tokens"]

    def finalize_group(raw_map: dict) -> list[dict]:
        items = []
        for entry in raw_map.values():
            acc = entry["acc"]
            row = {k: v for k, v in entry.items() if k not in ("acc", "channels", "account_ids", "providers", "sub_tasks", "shared_gw", "direct_hg")}
            if "channels" in entry:
                row["channel_label"] = _channel_label(entry["channels"])
                row["channels"] = sorted(entry["channels"])
            if "account_ids" in entry:
                row["account_count"] = len(entry["account_ids"])
            if "providers" in entry:
                pl = sorted(entry["providers"])
                row["providers"] = pl
                if entry.get("is_external"):
                    row["sub"] = "同学共享 · " + " / ".join(pl[:2])
                elif entry.get("source") == "biz_app":
                    row["sub"] = "自有业务 · " + " / ".join(pl[:3])
                elif not row.get("sub") or row.get("source") in ("gateway", "local"):
                    row["sub"] = " · ".join(pl[:3]) + (f" +{len(pl) - 3}" if len(pl) > 3 else "")
            if "provider_label" in entry and "channel_label" in row:
                row["sub"] = f"{entry['provider_label']} · {row['channel_label']}"
            row.update(_finalize_acc(acc, total_tok))
            if "sub_tasks" in entry and entry["sub_tasks"]:
                parent_tok = max(1, acc["tokens"])
                subs = []
                for tlabel, tacc in entry["sub_tasks"].items():
                    if tacc["tokens"] <= 0:
                        continue
                    subs.append({"label": tlabel, **_finalize_acc(tacc, parent_tok)})
                subs.sort(key=lambda s: (s["tokens"], s["requests"]), reverse=True)
                row["sub_tasks"] = subs[:15]
            items.append(row)
        items.sort(key=lambda x: (x["tokens"], x["requests"]), reverse=True)
        return items

    series_list = []
    for k in sorted(series_map.keys()):
        sb = series_map[k]
        top_p = sorted(sb["by_provider"].items(), key=lambda kv: kv[1], reverse=True)[:5]
        top_a = sorted((sb.get("by_agent") or {}).items(), key=lambda kv: kv[1], reverse=True)[:6]
        row = {
            "bucket": sb["bucket"],
            "gateway_tokens": sb["gateway_tokens"],
            "local_tokens": sb["local_tokens"],
            "top_providers": [{"label": p, "tokens": t} for p, t in top_p],
            "by_provider": dict(sb["by_provider"]),
            "top_agents": [{"label": a, "tokens": t} for a, t in top_a],
            "by_agent": dict(sb.get("by_agent") or {}),
        }
        row.update(_finalize_acc(sb["acc"], total_tok))
        series_list.append(row)

    for s in sessions_out:
        s["share"] = round((s["tokens"] / total_tok) * 100, 2) if total_tok > 0 else 0.0

    flows_list = [
        {
            "provider_id": pid,
            "provider_label": plabel,
            "agent_id": aid,
            "agent_label": alabel,
            "tokens": v["tokens"],
            "requests": v["requests"],
            "estimated_attribution_tokens": v.get("estimated_attribution_tokens", 0),
            "cost_usd": round(v["cost_usd"], 4),
            "share": round((v["tokens"] / total_tok) * 100, 2) if total_tok > 0 else 0.0,
        }
        for (pid, plabel, aid, alabel), v in flows_map.items()
        if v["tokens"] > 0 or v["requests"] > 0 or v["cost_usd"] > 0
    ]
    flows_list.sort(key=lambda x: (-x["tokens"], x["provider_id"], x["agent_id"],
                                    x["provider_label"], x["agent_label"]))
    matrix_flows = flows_list[:512]
    matrix_coverage = {
        "complete": len(matrix_flows) == len(flows_list),
        "shown_edges": len(matrix_flows),
        "total_edges": len(flows_list),
        "shown_tokens": sum(edge["tokens"] for edge in matrix_flows),
        "total_tokens": sum(edge["tokens"] for edge in flows_list),
        "shown_requests": sum(edge["requests"] for edge in matrix_flows),
        "total_requests": sum(edge["requests"] for edge in flows_list),
        "shown_estimated_attribution_tokens": sum(edge["estimated_attribution_tokens"] for edge in matrix_flows),
        "total_estimated_attribution_tokens": sum(edge["estimated_attribution_tokens"] for edge in flows_list),
        "shown_cost_usd": round(sum(edge["cost_usd"] for edge in matrix_flows), 4),
        "total_cost_usd": round(sum(edge["cost_usd"] for edge in flows_list), 4),
    }

    providers_final = finalize_group(providers_map)
    accounts_final = finalize_group(accounts_map)
    heatmap = _compute_heatmap(now, norm_scope, norm_prov, norm_model, norm_agent, norm_project, refresh=refresh)
    comparison = _compute_prev_comparison(since_ms, now, norm_scope, norm_prov, total_tok,
                                          summary_acc["requests"], norm_model, norm_agent, norm_project)

    result = {
        "window": norm_win,
        "scope": norm_scope,
        "provider": norm_prov,
        "bucket_mode": bucket_mode,
        "since_ms": since_ms,
        "generated_at": now,
        "query_ms": round((time.monotonic() - t0) * 1000, 1),
        "summary": {
            **_finalize_acc(summary_acc, total_tok),
            "deduped_requests": dedup_stats["requests"],
            "deduped_tokens": dedup_stats["tokens"],
            "cache_savings_usd": round(savings_box[0], 2) if savings_box[0] >= 0.01 else None,
            "provider_count": len(providers_final),
            "account_count": len(accounts_final),
        },
        "comparison": comparison,
        "heatmap": heatmap,
        "hourly_rhythm": rhythm,
        "flows": [edge for edge in flows_list[:24] if edge["tokens"] > 0],
        "matrix_flows": matrix_flows,
        "matrix_coverage": matrix_coverage,
        "series": series_list,
        "devices": finalize_group(devices_map),
        "agents": finalize_group(agents_map),
        "providers": providers_final,
        "models": finalize_group(models_map),
        "projects": finalize_group(projects_map),
        "accounts": accounts_final,
        "sessions": sessions_out,
        "registered_devices": registered_devices,
    }
    with UNIFIED_LOCK:
        if version == CACHE_VERSION:
            if len(UNIFIED_CACHE) >= 64 and cache_key not in UNIFIED_CACHE:
                del UNIFIED_CACHE[next(iter(UNIFIED_CACHE))]
            UNIFIED_CACHE[cache_key] = (time.monotonic(), result)
    return result


def unified_stream(page: int = 0, page_size: int = 50, filter_mode: str = "all",
                   provider: str = "", device: str = "", q: str = "", before: str = "") -> dict:
    """Return Magpie-style high-density real-time invocation stream across HG gateway + all synced devices."""
    t0 = time.monotonic()
    page = max(0, min(79, int(page or 0)))
    page_size = max(10, min(100, int(page_size or 50)))
    fmode = (filter_mode or "all").strip().lower()
    prov_f = (provider or "").strip().lower()
    dev_f = (device or "").strip()
    q_low = (q or "").strip().lower()
    scan = 800  # Fixed coverage, independent of displayed page or page size.
    cursor = None
    if before:
        if len(before) > 48:
            raise ValueError("invalid stream cursor")
        ts, source_rank, rowid = map(int, before.split(":"))
        if (source_rank not in (0, 1) or not 0 <= ts < 2**63
                or not -2**63 <= rowid < 2**63):
            raise ValueError("invalid stream cursor")
        cursor = ts, source_rank, rowid

    def _before(source_rank):
        if cursor is None:
            return "1", []
        ts, rank, rid = cursor
        if source_rank == rank:
            return "timestamp_ms <= ? AND (timestamp_ms < ? OR rowid < ?)", [ts, ts, rid]
        return ("timestamp_ms <= ?" if source_rank < rank else "timestamp_ms < ?"), [ts]

    pulse_only = bool(cursor or fmode == "failed")
    pulse_gateway, pulse_external = [], []
    unread_sources = []

    prices: dict = {}
    if backend.HISTORY_DB.exists():
        try:
            with insights.source(4) as db:
                prices, _, _ = insights._load_pricing_tables(db)
        except Exception:
            prices = {}

    names = insights.aliases()
    acct_notes = load_account_notes(backend.DATA)
    rows: list[dict] = []

    # 1. Load newest HG gateway real-time calls
    hg_rows_raw: list[dict] = []
    pool_ids = {}
    if fmode != "local" and (not dev_f or dev_f == "hg-gateway") and backend.HISTORY_DB.exists():
        try:
            with insights.source(6) as db:
                cols = {r[1] for r in db.execute("PRAGMA table_info(usage_events)")}
                exprs = _hg_token_sql_exprs(cols)
                m_expr = "COALESCE(NULLIF(resolved_model, ''), model)" if "resolved_model" in cols else "model"
                req_m_expr = "COALESCE(requested_model, '')" if "requested_model" in cols else "''"
                sc_expr = "fail_status_code" if "fail_status_code" in cols else "NULL"
                fs_expr = "COALESCE(fail_summary, '')" if "fail_summary" in cols else "''"
                path_expr = "COALESCE(path, '')" if "path" in cols else "''"
                ua_expr = "COALESCE(user_agent, '')" if "user_agent" in cols else "''"
                pool_ids = insights.pool_aliases(db)
                routing_fields = ', '.join(
                    c if c in cols else f'NULL AS {c}' for c in
                    ('auth_label_snapshot', 'auth_file_snapshot', 'auth_index', 'pool_account_id', 'decision_json')
                )
                sql = f"""
                    SELECT rowid AS stream_rowid, timestamp_ms, COALESCE(provider,'') AS provider,
                           {req_m_expr} AS req_model, {m_expr} AS eff_model,
                           COALESCE(api_key_hash,'') AS api_key_hash,
                           {path_expr} AS req_path,
                           {ua_expr} AS user_agent,
                           {routing_fields},
                           {exprs['in']} AS inp, {exprs['eff_out']} AS out_tok,
                           {exprs['reas']} AS reas, {exprs['cr']} AS cr, {exprs['cw']} AS cw,
                           latency_ms, ttft_ms, COALESCE(failed,0) AS failed,
                           {sc_expr} AS status_code, {fs_expr} AS fail_summary
                    FROM usage_events
                """
                order = "ORDER BY timestamp_ms DESC, rowid DESC LIMIT ?"
                clause, params = _before(1)
                # Failure is a stored flag, unlike normalized provider, purpose,
                # speed and cache metrics which need the Python row mapping.
                failed = " AND COALESCE(failed,0) != 0" if fmode == "failed" else ""
                hg_rows_raw = [dict(r) for r in db.execute(f"{sql} WHERE {clause}{failed} {order}", [*params, scan + 1])]
                if pulse_only:
                    pulse_gateway = [dict(r) for r in db.execute(f"{sql} {order}", [200])]
        except Exception:
            hg_rows_raw = []
            unread_sources.append("gateway")

    # Load device metadata + recent app_breakdown window for enriching HG rows with exact business purpose
    dev_lookup: dict[str, dict] = {}
    bd_index: dict[str, list[tuple[int, str, str, int, int]]] = {}
    ext_rows_raw: list[dict] = []
    try:
        with connect(readonly=True) as db:
            if db is not None:
                deadline = time.monotonic() + 6
                db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
                for d in db.execute("SELECT device_id, display_name, platform FROM devices").fetchall():
                    dev_lookup[d["device_id"]] = dict(d)
                if hg_rows_raw:
                    min_ts = min(r["timestamp_ms"] for r in hg_rows_raw) - 30_000
                    max_ts = max(r["timestamp_ms"] for r in hg_rows_raw) + 240_000
                    ecols = {r[1] for r in db.execute("PRAGMA table_info(external_usage_events)")}
                    tp_expr = "COALESCE(task_purpose, '')" if "task_purpose" in ecols else "''"
                    for br in db.execute(
                        f"SELECT timestamp_ms, agent, {tp_expr} AS tp, COALESCE(NULLIF(served_model,''), model) AS m, "
                        "COALESCE(output_tokens,0) AS out_tok, COALESCE(input_tokens,0) AS in_tok "
                        "FROM external_usage_events WHERE origin='app_breakdown' AND timestamp_ms BETWEEN ? AND ? "
                        "ORDER BY timestamp_ms DESC LIMIT 2400",
                        (min_ts, max_ts),
                    ):
                        cm_b = canonical_model(br["m"]).lower()
                        bd_index.setdefault(cm_b, []).append(
                            (int(br["timestamp_ms"]), br["agent"], br["tp"], int(br["out_tok"] or 0), int(br["in_tok"] or 0))
                        )

                if fmode != "gateway" and dev_f != "hg-gateway":
                    where = ["dedup_reason = ''"]
                    params: list = []
                    if dev_f:
                        where.append("device_id = ?")
                        params.append(dev_f)
                    base_where = " AND ".join(where)
                    clause, cursor_params = _before(0)
                    failed = " AND COALESCE(failed,0) != 0" if fmode == "failed" else ""
                    ecols = {r[1] for r in db.execute("PRAGMA table_info(external_usage_events)")}
                    tp_expr = "COALESCE(task_purpose, '')" if "task_purpose" in ecols else "''"
                    sql_ext = f"""
                        SELECT rowid AS stream_rowid, timestamp_ms, device_id, origin, agent, COALESCE(provider,'') AS provider,
                               COALESCE(account,'') AS account, model, COALESCE(NULLIF(served_model,''), model) AS eff_model,
                               input_tokens, output_tokens, reasoning_tokens, cache_read_tokens, cache_write_tokens,
                               cost_usd, duration_ms, ttft_ms, failed, status_code, session_id, {tp_expr} AS task_purpose
                        FROM external_usage_events
                        WHERE {base_where}
                    """
                    order = "ORDER BY timestamp_ms DESC, rowid DESC LIMIT ?"
                    ext_rows_raw = [dict(r) for r in db.execute(f"{sql_ext} AND {clause}{failed} {order}", [*params, *cursor_params, scan + 1])]
                    if pulse_only:
                        pulse_external = [dict(r) for r in db.execute(f"{sql_ext} {order}", [*params, 200])]
    except sqlite3.Error:
        ext_rows_raw = []
        unread_sources.append("local")

    def _key(row, rank):
        return int(row["timestamp_ms"]), rank, int(row["stream_rowid"])

    merged = sorted([(_key(r, 1), r) for r in hg_rows_raw]
                    + [(_key(r, 0), r) for r in ext_rows_raw],
                    key=lambda item: item[0], reverse=True)
    truncated = len(merged) > scan
    merged = merged[:scan]
    next_before = ":".join(map(str, merged[-1][0])) if truncated else None

    def _calc_speed(out_tok: int, dur_ms: int | None, ttft_ms: int | None) -> float | None:
        if out_tok < 20 or not dur_ms or dur_ms <= 0:
            return None
        gen_ms = (dur_ms - ttft_ms) if (ttft_ms is not None and 0 <= ttft_ms < dur_ms - 250) else dur_ms
        if gen_ms < 250:
            return None
        return round(out_tok * 1000.0 / gen_ms, 1)

    for key, r in merged:
        if key[1] == 0:
            continue
        eff_model = r["eff_model"] or "unknown"
        cm = canonical_model(eff_model)
        pid, plabel = resolve_provider(r["provider"], "", eff_model)
        akh = r["api_key_hash"] or ""
        akh12 = akh[:12]
        req_path = r.get("req_path") or ""
        raw_ua = r.get("user_agent") or ""
        tag_app, tag_purpose, ua_app = _parse_client_descriptor(raw_ua)
        ts_cur = int(r["timestamp_ms"])
        out_cur = int(r["out_tok"] or 0)
        cands = bd_index.get(cm.lower()) or []
        purpose = ""
        dev_label = "HG 网关"
        if tag_app:
            ag_label = tag_app
            purpose = tag_purpose or _ua_default_purpose(ag_label, req_path, cm)
        elif akh12 in KNOWN_HG_KEY_APPS:
            _, ag_label = KNOWN_HG_KEY_APPS[akh12]
            purpose = tag_purpose or _hg_app_default_purpose(ag_label, req_path, cm)
        else:
            app_id = opaque("app:" + akh) if akh else "hg-unknown"
            alias = names.get(app_id, "")
            if alias and not alias.startswith(HG_LEGACY_SHARED_PREFIX):
                ag_label = alias
                if alias == "Sub2API":
                    hit = _match_breakdown_candidate(cands, ts_cur, out_cur, agent_prefixes=("外部分享", "Sub2API"))
                    if hit:
                        ag_label = hit[0]
                        purpose = "" if ag_label.startswith("外部分享") else hit[1]
                        dev_label = "Sub2API"
                    else:
                        purpose = tag_purpose or _hg_app_default_purpose(alias, req_path, cm)
                elif alias in ("应用甲", "应用乙"):
                    hit = _match_breakdown_candidate(cands, ts_cur, out_cur, allowed_agents={alias})
                    purpose = tag_purpose or (hit[1] if (hit and hit[1]) else _hg_app_default_purpose(alias, req_path, cm))
                else:
                    purpose = tag_purpose or _hg_app_default_purpose(alias, req_path, cm)
            elif ua_app:
                ag_label = ua_app
                purpose = tag_purpose or _ua_default_purpose(ua_app, req_path, cm)
            else:
                ag_label = alias or ("历史共享Key · " + app_id[:6])
                hit = _match_breakdown_candidate(cands, ts_cur, out_cur)
                if hit:
                    ag_label = hit[0]
                    purpose = "" if ag_label.startswith("外部分享") else hit[1]
                    if ag_label.startswith(("外部分享", "Sub2API")):
                        dev_label = "Sub2API"

        auth_file = r["auth_file_snapshot"]
        account_id, _ = insights.account_ids(auth_file, r["auth_index"], r["pool_account_id"], pool_ids)
        raw_account = r["auth_label_snapshot"] or auth_file or str(r["auth_index"] or "")
        note = acct_notes.get(account_id) or acct_notes.get(auth_file) or acct_notes.get(raw_account) or ""
        _, acct_label = normalize_account(raw_account, pid, plabel, "proxy", note=note)
        inp, out, reas = int(r["inp"] or 0), out_cur, int(r["reas"] or 0)
        cr, cw = int(r["cr"] or 0), int(r["cw"] or 0)
        net_in = inp + cw
        in_tot = net_in + cr
        hit = round(cr * 100.0 / in_tot, 2) if in_tot > 0 and cr > 0 else (0.0 if in_tot > 0 else None)
        cost = _estimate_model_cost(eff_model, inp, out, cr, cw, prices)
        dur = _opt_int(r["latency_ms"])
        ttft = _opt_int(r["ttft_ms"])
        rows.append((key, {
            "ts_ms": ts_cur,
            "channel": "gateway",
            "device_id": "hg-gateway",
            "device": dev_label,
            "agent": ag_label,
            "purpose": purpose,
            "client_ua": raw_ua,
            "provider_id": pid,
            "provider": plabel,
            "account": acct_label,
            "account_id": account_id,
            "decision": insights.safe_decision(r["decision_json"]),
            "requested_model": r["req_model"] or "",
            "model": cm,
            "input_total": in_tot,
            "net_input": net_in,
            "uncached_input": inp,
            "cache_read": cr,
            "cache_write": cw,
            "output": out,
            "reasoning": reas,
            "cache_hit_rate": hit,
            "cost_usd": round(cost, 4) if cost is not None else None,
            "ttft_ms": ttft,
            "duration_ms": dur,
            "tok_per_sec": _calc_speed(out, dur, ttft),
            "failed": bool(r["failed"]),
            "status_code": r["status_code"],
            "fail_summary": r["fail_summary"] or "",
        }))

    for key, r in merged:
        if key[1] == 1:
            continue
        ag_label = normalize_agent(r["agent"], r["eff_model"])
        eff_model = r["eff_model"] or "unknown"
        cm = canonical_model(eff_model)
        pid, plabel = resolve_provider(r["provider"], ag_label, eff_model)
        _, acct_label = normalize_account(r["account"], pid, plabel, "direct")
        dmeta = dev_lookup.get(r["device_id"], {})
        inp, out, reas = int(r["input_tokens"] or 0), int(r["output_tokens"] or 0), int(r["reasoning_tokens"] or 0)
        cr, cw = int(r["cache_read_tokens"] or 0), int(r["cache_write_tokens"] or 0)
        net_in = inp + cw
        in_tot = net_in + cr
        hit = round(cr * 100.0 / in_tot, 2) if in_tot > 0 and cr > 0 else (0.0 if in_tot > 0 else None)
        cost = _opt_float(r["cost_usd"])
        if cost is None:
            cost = _estimate_model_cost(eff_model, inp, out, cr, cw, prices)
        dur = _opt_int(r["duration_ms"])
        ttft = _opt_int(r["ttft_ms"])
        rows.append((key, {
            "ts_ms": int(r["timestamp_ms"]),
            "channel": "local",
            "device_id": r["device_id"],
            "device": dmeta.get("display_name") or r["device_id"],
            "agent": ag_label,
            "purpose": r["task_purpose"] or "",
            "provider_id": pid,
            "provider": plabel,
            "account": acct_label,
            "account_id": None,
            "decision": None,
            "requested_model": r["model"] if r["model"] != eff_model else "",
            "model": cm,
            "input_total": in_tot,
            "net_input": net_in,
            "uncached_input": inp,
            "cache_read": cr,
            "cache_write": cw,
            "output": out,
            "reasoning": reas,
            "cache_hit_rate": hit,
            "cost_usd": round(cost, 4) if cost is not None else None,
            "ttft_ms": ttft,
            "duration_ms": dur,
            "tok_per_sec": _calc_speed(out, dur, ttft),
            "failed": bool(r["failed"]),
            "status_code": r["status_code"],
            "fail_summary": "",
        }))

    rows = [r for _, r in sorted(rows, key=lambda item: item[0], reverse=True)]

    # Health stays on the newest unfiltered 200 calls of the selected sources,
    # even when browsing an older slice or pushing failure filtering into SQL.
    if pulse_only:
        def _pulse_row(r, rank):
            inp, cr, cw, out = (int(r[k] or 0) for k in
                (("inp", "cr", "cw", "out_tok") if rank else
                 ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")))
            total = inp + cr + cw
            dur = _opt_int(r["latency_ms" if rank else "duration_ms"])
            return {"input_total": total, "failed": bool(r["failed"]), "duration_ms": dur,
                    "cache_hit_rate": round(cr * 100.0 / total, 2) if total > 0 else None,
                    "tok_per_sec": _calc_speed(out, dur, _opt_int(r["ttft_ms"]))}

        newest = sorted([(_key(r, 1), r) for r in pulse_gateway]
                        + [(_key(r, 0), r) for r in pulse_external],
                        key=lambda item: item[0], reverse=True)
        sample = [_pulse_row(r, key[1]) for key, r in newest[:200]]
    else:
        sample = rows[:200]
    sn = len(sample)
    s_fail = sum(1 for x in sample if x["failed"])
    s_slow = sum(1 for x in sample if (x["duration_ms"] or 0) >= 30_000)
    s_low_cache = sum(1 for x in sample if x["input_total"] >= 8000 and (x["cache_hit_rate"] or 0) < 50.0)
    s_low_spd = sum(1 for x in sample if x["tok_per_sec"] is not None and x["tok_per_sec"] < 30.0)
    durs = sorted(x["duration_ms"] for x in sample if x["duration_ms"] is not None and x["duration_ms"] > 0)
    spds = sorted(x["tok_per_sec"] for x in sample if x["tok_per_sec"] is not None and x["tok_per_sec"] > 0)
    hits = [x["cache_hit_rate"] for x in sample if x["cache_hit_rate"] is not None and x["input_total"] >= 1000]
    pulse = {
        "sample_size": sn,
        "failed": s_fail,
        "slow": s_slow,
        "low_cache": s_low_cache,
        "low_speed": s_low_spd,
        "success_rate": round((sn - s_fail) * 100.0 / sn, 1) if sn else None,
        "p95_duration_ms": durs[int(len(durs) * 0.95)] if durs else None,
        "median_tok_per_sec": spds[len(spds) // 2] if spds else None,
        "avg_cache_hit_rate": round(sum(hits) / len(hits), 1) if hits else None,
    }

    # Apply interactive filters
    filtered = rows
    if fmode == "failed":
        filtered = [x for x in filtered if x["failed"]]
    elif fmode == "slow":
        filtered = [x for x in filtered if (x["duration_ms"] or 0) >= 30_000]
    elif fmode == "low_cache":
        filtered = [x for x in filtered if x["input_total"] >= 8000 and (x["cache_hit_rate"] or 0) < 50.0]
    elif fmode == "low_speed":
        filtered = [x for x in filtered if x["tok_per_sec"] is not None and x["tok_per_sec"] < 30.0]
    if prov_f:
        filtered = [x for x in filtered if x["provider_id"] == prov_f]
    if q_low:
        filtered = [
            x for x in filtered
            if q_low in f"{x['agent']} {x['purpose']} {x['device']} {x['provider']} {x['account']} {x['model']} {x['fail_summary']}".lower()
        ]

    start = page * page_size
    events = filtered[start:start + page_size]
    devices_list = [{"id": "hg-gateway", "label": "HG 网关 (实时)"}] + [
        {"id": k, "label": v.get("display_name") or k}
        for k, v in dev_lookup.items()
        if k != "oci-apps"
    ]
    return {
        "page": page,
        "page_size": page_size,
        "total": len(filtered),
        "coverage": {
            "truncated": truncated,
            "next_before": next_before,
            "counts_are_partial": bool(cursor or truncated or unread_sources),
            "scan_limit_per_source": scan,
            "unread_sources": unread_sources,
        },
        "has_more": start + page_size < len(filtered),
        "query_ms": round((time.monotonic() - t0) * 1000, 1),
        "pulse": pulse,
        "devices": devices_list,
        "events": events,
    }


def _short_device_label(device_id: str, display_name: str = "") -> str:
    low = (device_id or "").strip().lower()
    if low == "hg-gateway":
        return "网关"
    if low in ("mbp", "macbook", "macbook-pro"):
        return "本机"
    if "nijika" in low or "niji" in low:
        return "助手"
    if "win" in low:
        return "Win"
    if "studio" in low:
        return "Studio"
    if "mini" in low:
        return "Mini"
    if "oci" in low:
        return "OCI"
    raw = (display_name or device_id or "").strip()
    return raw[:8] if raw else "设备"


def _union_interval_ms(intervals: list[tuple[int, int]]) -> int:
    """Total covered milliseconds of a set of [start_ms, end_ms] intervals."""
    if not intervals:
        return 0
    ordered = sorted(intervals)
    total = 0
    cur_s, cur_e = ordered[0]
    for s, e in ordered[1:]:
        if s <= cur_e:
            if e > cur_e:
                cur_e = e
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def _clipped_interval_flow(
    items: list[tuple[int, int, int]],
    win_start: int,
    win_end: int,
) -> tuple[float, int]:
    """Given (iv_start_ms, iv_end_ms, tokens) items, clip each interval to [win_start, win_end]
    and return (tokens_in_window, union_active_ms_in_window).
    Items with zero-length intervals inside the window contribute full tokens and 0 union ms.
    """
    tok_sum = 0.0
    ivs: list[tuple[int, int]] = []
    for s, e, tok in items:
        if tok <= 0:
            continue
        if e <= s:
            if win_start <= e <= win_end:
                tok_sum += tok
            continue
        cs = max(s, win_start)
        ce = min(e, win_end)
        if ce <= cs:
            continue
        tok_sum += tok * (ce - cs) / (e - s)
        ivs.append((cs, ce))
    return tok_sum, _union_interval_ms(ivs)


def _active_decode_rate(
    items: list[tuple[int, int, int]],
    win_start: int,
    win_end: int,
) -> tuple[float, float]:
    """Return (active_rate_tok_per_sec, throughput_tok_per_sec) for [win_start, win_end].

    - active_rate = tokens_in_window / union_active_seconds (excludes TTFT & tool gaps, sums real overlap)
    - throughput  = tokens_in_window / window_seconds
    Because union_active_seconds <= window_seconds, active_rate >= throughput always holds.
    """
    win_sec = max((win_end - win_start) / 1000.0, 1.0)
    tok_in_win, union_ms = _clipped_interval_flow(items, win_start, win_end)
    if tok_in_win <= 0:
        return 0.0, 0.0
    throughput = tok_in_win / win_sec
    if union_ms >= 1000:
        active = min(tok_in_win * 1000.0 / union_ms, 10_000.0)
    else:
        active = throughput
    return active, throughput


_LIVE_QUOTA_CACHE: dict = {"at_ms": 0, "quotas": [], "gateway_ok": None}
_LIVE_PROVIDER_LABELS = {
    "codex": "Codex",
    "claude": "Claude",
    "antigravity": "Antigravity",
    "xai": "xAI",
    "aistudio2api": "AI Studio",
}
_LIVE_PROVIDER_ORDER = {"codex": 0, "claude": 1, "antigravity": 2, "xai": 3, "aistudio2api": 4}


def _cached_live_quotas_and_gateway(now_ms: int, ttl_ms: int = 30_000) -> tuple[list[dict], bool | None]:
    """Read lightweight provider quota summary from observations.sqlite + check HG gateway liveness (30s cached)."""
    cached_at = _LIVE_QUOTA_CACHE.get("at_ms") or 0
    if cached_at and (now_ms - cached_at) < ttl_ms and (now_ms >= cached_at):
        return list(_LIVE_QUOTA_CACHE.get("quotas") or []), _LIVE_QUOTA_CACHE.get("gateway_ok")

    enabled_ids: set[str] | None = None
    providers_by_account: dict[str, str] = {}
    gateway_ok: bool | None = None
    try:
        creds = backend.credentials()
        gateway_ok = True
        enabled_ids = set()
        for a in creds:
            aid = backend.opaque(a["name"])
            prov = str(a.get("provider") or a.get("type") or "").strip().lower()
            providers_by_account[aid] = prov
            if not a.get("disabled", False):
                enabled_ids.add(aid)
    except Exception:
        gateway_ok = False

    quotas_out: list[dict] = []
    obs_path = backend.DATA / "observations.sqlite"
    if obs_path.exists():
        try:
            with backend.database(obs_path) as db:
                rows = db.execute(
                    "SELECT data FROM observations WHERE at > ? ORDER BY at",
                    (now_ms - 48 * 3_600_000,),
                ).fetchall()
            latest: dict[str, dict] = {}
            for (raw,) in rows:
                q = backend.legacy_antigravity_pool(json.loads(raw))
                if q is None:
                    continue
                latest[q["id"]] = q
            deduped = backend.antigravity_pool_quotas(list(latest.values()), providers_by_account)

            # Group by provider -> window -> account readings
            by_prov: dict[str, dict[str, list[dict]]] = {}
            for q in deduped:
                aid = q.get("account_id") or ""
                if enabled_ids is not None and aid and aid not in enabled_ids:
                    continue
                rem = q.get("remaining")
                if rem is None:
                    continue
                try:
                    rem_val = max(0.0, min(100.0, float(rem)))
                except (TypeError, ValueError):
                    continue
                prov = (q.get("provider") or providers_by_account.get(aid) or "").strip().lower()
                if not prov:
                    continue
                win = (q.get("window") or "").strip().lower()
                reset_at = _opt_int(q.get("reset_at"))
                by_prov.setdefault(prov, {}).setdefault(win, []).append({
                    "aid": aid,
                    "rem": rem_val,
                    "reset_at": reset_at,
                })

            for prov, wins in sorted(by_prov.items(), key=lambda kv: (_LIVE_PROVIDER_ORDER.get(kv[0], 99), kv[0])):
                # Normalize windows: five_hour, weekly, or single billing/other window
                def _agg(items: list[dict]) -> tuple[float, float, int | None, set[str]]:
                    rems = [x["rem"] for x in items]
                    avg_v = round(sum(rems) / len(rems), 1)
                    min_v = round(min(rems), 1)
                    resets = [x["reset_at"] for x in items if x["reset_at"] and x["reset_at"] > now_ms]
                    earliest = min(resets) if resets else None
                    aids = {x["aid"] for x in items if x["aid"]}
                    return avg_v, min_v, earliest, aids

                fh_items = wins.get("five_hour") or []
                wk_items = wins.get("weekly") or []
                other_items = []
                for wk, lst in wins.items():
                    if wk not in ("five_hour", "weekly"):
                        other_items.extend(lst)

                all_aids: set[str] = set()
                entry: dict = {
                    "id": prov,
                    "label": _LIVE_PROVIDER_LABELS.get(prov, prov.title()),
                }
                candidates: list[tuple[float, str, int | None]] = []
                if fh_items:
                    avg_v, min_v, rst, aids = _agg(fh_items)
                    all_aids |= aids
                    entry["five_hour_pct"] = avg_v
                    entry["five_hour_min_pct"] = min_v
                    if rst:
                        entry["five_hour_reset_ms"] = rst
                    candidates.append((min_v, "5h", rst))
                if wk_items:
                    avg_v, min_v, rst, aids = _agg(wk_items)
                    all_aids |= aids
                    entry["weekly_pct"] = avg_v
                    entry["weekly_min_pct"] = min_v
                    if rst:
                        entry["weekly_reset_ms"] = rst
                    candidates.append((min_v, "周", rst))
                if not candidates and other_items:
                    avg_v, min_v, rst, aids = _agg(other_items)
                    all_aids |= aids
                    candidates.append((min_v, "额", rst))
                if not candidates:
                    continue
                # Pick the tightest window as primary bar so bottlenecks surface immediately
                primary_pct, primary_win, primary_rst = min(candidates, key=lambda c: c[0])
                entry["accounts"] = max(len(all_aids), 1)
                entry["primary_pct"] = primary_pct
                entry["primary_window"] = primary_win
                if primary_rst:
                    entry["reset_at_ms"] = primary_rst
                quotas_out.append(entry)
        except Exception:
            pass

    _LIVE_QUOTA_CACHE["at_ms"] = now_ms
    _LIVE_QUOTA_CACHE["quotas"] = quotas_out
    _LIVE_QUOTA_CACHE["gateway_ok"] = gateway_ok
    return list(quotas_out), gateway_ok


def _build_live_nodes(
    now_ms: int,
    dev_sync_ms: dict[str, int],
    gateway_ok: bool | None,
    has_recent_hg_event: bool,
) -> list[dict]:
    def _attach_telemetry(node: dict, nid: str) -> dict:
        summary = host_telemetry.get_node_summary(nid, now_ms=now_ms)
        if not summary:
            return node
        sample_age = summary.get("sample_age_sec")
        metrics = summary.get("metrics") or {}
        if metrics and (sample_age is None or sample_age <= 1800):
            m_out = dict(metrics)
            if sample_age is not None:
                m_out["sample_age_sec"] = sample_age
            node["metrics"] = m_out
        svc_sum = summary.get("services_summary") or ""
        if svc_sum:
            node["services_summary"] = svc_sum
        return node

    def _sync_node(
        nid: str,
        label: str,
        dev_keys: tuple[str, ...],
        online_sec: int = 180,
        warn_sec: int = 600,
    ) -> dict:
        ts_list = [dev_sync_ms.get(k, 0) for k in dev_keys if dev_sync_ms.get(k, 0) > 0]
        summary = host_telemetry.get_node_summary(nid, now_ms=now_ms)
        if summary:
            src = str(summary.get("source") or "")
            # Direct probes prove liveness via received_at_ms; DB mirrors use sampled_at_ms
            t_ts = int(summary.get("sampled_at_ms") or 0) if src == "demoapp-pg" else int(summary.get("received_at_ms") or 0)
            if t_ts > 0:
                ts_list.append(t_ts)
        if not ts_list:
            return _attach_telemetry(
                {"id": nid, "label": label, "status": "offline", "age_sec": None, "detail": "未见心跳"},
                nid,
            )
        age_sec = max(int((now_ms - max(ts_list)) / 1000), 0)
        if age_sec <= online_sec:
            st = "online"
        elif age_sec <= warn_sec:
            st = "warn"
        else:
            st = "offline"
        if age_sec < 60:
            detail = f"{age_sec}秒前心跳"
        elif age_sec < 3600:
            detail = f"{age_sec // 60}分钟前心跳"
        else:
            detail = f"{age_sec // 3600}小时前心跳"
        return _attach_telemetry(
            {"id": nid, "label": label, "status": st, "age_sec": age_sec, "detail": detail},
            nid,
        )

    gw_online = bool(gateway_ok) or has_recent_hg_event
    mini_node = _attach_telemetry(
        {"id": "mini", "label": "Mini", "status": "online", "age_sec": 0, "detail": "Mac mini 管理台在线"},
        "mini",
    )
    return [
        mini_node,
        _sync_node("studio", "Studio", ("mac-studio",), online_sec=180, warn_sec=600),
        _sync_node("wsl", "WSL", ("wsl-nijika", "wsl-niji-hermes"), online_sec=180, warn_sec=600),
        {
            "id": "gateway",
            "label": "网关",
            "status": "online" if gw_online else "offline",
            "age_sec": 0 if gw_online else None,
            "detail": "HG 网关运行中" if gw_online else "HG 网关未响应",
        },
        _sync_node("oci", "OCI", ("oci", "oci-apps"), online_sec=300, warn_sec=600),
    ]


def live_flow(now_ms: int | None = None) -> dict:
    """Ultra-lightweight live output flow across HG gateway + all synced devices.

    Clips each call's active decode interval to the 30s/60s window and divides
    by the union of active intervals: matches Magpie decode speed on a single
    stream, scales with true concurrent overlap, never drops long calls up to
    30m, and merges ephemeral in-flight decoding streams without touching
    exact completed-call totals.
    """
    t0 = time.monotonic()
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    today_since, _, _ = _window_bounds("today", now)
    cutoff_60 = now - 60_000
    cutoff_30 = now - 30_000
    scan_since = cutoff_60 - MAX_CALL_DUR_MS  # Look back 30m so ultra-long thinking calls are captured

    tot30 = 0
    eff60 = 0
    tot60 = 0
    req60 = 0
    cost60 = 0.0
    today_eff = 0
    today_tot = 0
    today_calls = 0
    today_cost = 0.0
    prices: dict = {}
    global_dec_out60 = 0
    global_dec_ms60 = 0
    global_dec_out30m = 0
    global_dec_ms30m = 0
    model_dec_30m: dict[str, list[int]] = {}
    completed_starts: dict[tuple[str, str], int] = {}
    dev_recent_model: dict[str, tuple[int, str]] = {}

    all_items: list[tuple[int, int, int]] = []
    src_items: dict[str, list[tuple[int, int, int]]] = {}
    sessions30: set[tuple[str, str]] = set()
    sessions60: set[tuple[str, str]] = set()

    src_today: dict[str, dict] = {}
    src_eff60: dict[str, int] = {}
    model_eff60: dict[str, int] = {}
    dev_names: dict[str, str] = {}
    dev_sync_ms: dict[str, int] = {}
    has_recent_hg_event = False

    def _bump_today(sid: str, label: str, calls: int, eff: int, tot: int, cost: float = 0.0):
        nonlocal today_eff, today_tot, today_calls, today_cost
        today_calls += calls
        today_eff += eff
        today_tot += tot
        today_cost += cost
        entry = src_today.setdefault(
            sid,
            {"id": sid, "label": label, "today_calls": 0, "today_effective": 0, "today_tokens": 0, "today_cost_usd": 0.0},
        )
        entry["today_calls"] += calls
        entry["today_effective"] += eff
        entry["today_tokens"] += tot
        entry["today_cost_usd"] += cost

    def _record_window_event(
        sid: str,
        start_ms: int,
        dur_ms: int,
        ttft_ms: int,
        eff: int,
        tot: int,
        cost: float,
        session_id: str,
        model_name: str,
    ):
        nonlocal tot30, eff60, tot60, req60, cost60, global_dec_out60, global_dec_ms60
        nonlocal global_dec_out30m, global_dec_ms30m
        clamped_dur = min(max(dur_ms, 0), MAX_CALL_DUR_MS)
        end_ms = min(start_ms + clamped_dur, now) if clamped_dur > 0 else start_ms
        sess_clean = (session_id or "").strip()
        if sess_clean:
            prev_s = completed_starts.get((sid, sess_clean), 0)
            if start_ms > prev_s:
                completed_starts[(sid, sess_clean)] = start_ms

        cm = canonical_model(model_name)
        if cm:
            prev_m = dev_recent_model.get(sid)
            if prev_m is None or end_ms >= prev_m[0]:
                dev_recent_model[sid] = (end_ms, cm)

        dec_ms = clamped_dur - ttft_ms if (ttft_ms > 0 and clamped_dur > ttft_ms) else 0
        valid_decode = (
            eff >= 100
            and dec_ms >= 1000
            and eff * 1000 <= 10_000 * dec_ms
        )
        if valid_decode:
            global_dec_out30m += eff
            global_dec_ms30m += dec_ms
            if cm:
                bucket = model_dec_30m.setdefault(cm, [0, 0])
                bucket[0] += eff
                bucket[1] += dec_ms

        if end_ms < cutoff_60:
            return
        if tot == 0 and cost == 0:
            return

        eff60 += eff
        tot60 += tot
        req60 += 1
        cost60 += cost
        if eff > 0:
            src_eff60[sid] = src_eff60.get(sid, 0) + eff
        if cm and eff > 0:
            model_eff60[cm] = model_eff60.get(cm, 0) + eff

        if valid_decode:
            global_dec_out60 += eff
            global_dec_ms60 += dec_ms

        stream_id = sess_clean or (cm or model_name or "default")
        if eff > 0:
            sessions60.add((sid, stream_id))
            # Never fall back to full duration when TTFT is known: short tool bursts
            # (<1s decode with 5-15s TTFT) would otherwise inflate union_active_ms.
            if dec_ms > 0:
                iv_start = end_ms - dec_ms
            elif ttft_ms <= 0 and clamped_dur >= 1000:
                iv_start = end_ms - clamped_dur
            else:
                iv_start = end_ms
            item = (iv_start, end_ms, eff)
            all_items.append(item)
            src_items.setdefault(sid, []).append(item)

        if end_ms >= cutoff_30:
            tot30 += tot
            if eff > 0:
                sessions30.add((sid, stream_id))

    # 1. HG gateway real-time events (usage.sqlite)
    if backend.HISTORY_DB.exists():
        try:
            with insights.source(4) as db:
                try:
                    prices, _, _ = insights._load_pricing_tables(db)
                except Exception:
                    prices = {}
                cols = {r[1] for r in db.execute("PRAGMA table_info(usage_events)")}
                exprs = _hg_token_sql_exprs(cols)
                m_expr = "COALESCE(NULLIF(resolved_model, ''), model)" if "resolved_model" in cols else "model"
                dur_expr = "COALESCE(latency_ms, 0)" if "latency_ms" in cols else "0"
                ttft_expr = "COALESCE(ttft_ms, 0)" if "ttft_ms" in cols else "0"
                sess_expr = "COALESCE(session_id, '')" if "session_id" in cols else "''"
                eff_expr = exprs["eff_out"]
                hg_calls = 0
                hg_eff = 0
                hg_tot = 0
                hg_cost = 0.0
                for r in db.execute(
                    f"SELECT {m_expr} AS eff_model, COUNT(*) AS c, "
                    f"COALESCE(SUM({exprs['in']}),0) AS inp, COALESCE(SUM({eff_expr}),0) AS eff, "
                    f"COALESCE(SUM({exprs['cr']}),0) AS cr, COALESCE(SUM({exprs['cw']}),0) AS cw, "
                    f"COALESCE(SUM({exprs['all_tok']}),0) AS tot "
                    "FROM usage_events WHERE timestamp_ms >= ? GROUP BY 1",
                    (today_since,),
                ):
                    c = int(r["c"] or 0)
                    if c <= 0:
                        continue
                    inp = int(r["inp"] or 0)
                    eff = int(r["eff"] or 0)
                    cr = int(r["cr"] or 0)
                    cw = int(r["cw"] or 0)
                    tot = int(r["tot"] or 0)
                    hg_calls += c
                    hg_eff += eff
                    hg_tot += tot
                    est = _estimate_model_cost(str(r["eff_model"] or "unknown"), inp, eff, cr, cw, prices)
                    if est is not None:
                        hg_cost += est
                if hg_calls:
                    _bump_today("hg-gateway", "网关", hg_calls, hg_eff, hg_tot, hg_cost)
                for r in db.execute(
                    f"SELECT timestamp_ms, {eff_expr} AS eff, {exprs['all_tok']} AS tot, {m_expr} AS m, "
                    f"{dur_expr} AS dur_ms, {ttft_expr} AS ttft_ms, {sess_expr} AS sess "
                    "FROM usage_events WHERE timestamp_ms >= ?",
                    (scan_since,),
                ):
                    if int(r["timestamp_ms"]) >= now - 300_000:
                        has_recent_hg_event = True
                    eff = max(int(r["eff"] or 0), 0)
                    tot = max(int(r["tot"] or 0), eff)
                    _record_window_event(
                        sid="hg-gateway",
                        start_ms=int(r["timestamp_ms"]),
                        dur_ms=int(r["dur_ms"] or 0),
                        ttft_ms=int(r["ttft_ms"] or 0),
                        eff=eff,
                        tot=tot,
                        cost=0.0,
                        session_id=str(r["sess"] or ""),
                        model_name=str(r["m"] or ""),
                    )
        except Exception:
            pass

    # 2. External synced devices (unified_usage.sqlite, deduplicated against HG)
    with connect(readonly=True) as db:
        if db is not None:
            try:
                for d in db.execute("SELECT device_id, display_name, last_sync_at_ms FROM devices").fetchall():
                    dev_names[d["device_id"]] = d["display_name"] or ""
                    if d["last_sync_at_ms"]:
                        dev_sync_ms[d["device_id"]] = int(d["last_sync_at_ms"])
                for r in db.execute(
                    "SELECT device_id, COALESCE(NULLIF(served_model, ''), model) AS eff_model, COUNT(*) AS c, "
                    "COALESCE(SUM(MAX(output_tokens, reasoning_tokens)),0) AS eff, "
                    "COALESCE(SUM(input_tokens + MAX(output_tokens, reasoning_tokens) + cache_read_tokens + cache_write_tokens),0) AS tot, "
                    "COALESCE(SUM(CASE WHEN cost_usd IS NOT NULL THEN cost_usd ELSE 0 END),0) AS cost_sum, "
                    "COALESCE(SUM(CASE WHEN cost_usd IS NULL THEN input_tokens ELSE 0 END),0) AS unp_in, "
                    "COALESCE(SUM(CASE WHEN cost_usd IS NULL THEN output_tokens ELSE 0 END),0) AS unp_out, "
                    "COALESCE(SUM(CASE WHEN cost_usd IS NULL THEN cache_read_tokens ELSE 0 END),0) AS unp_cr, "
                    "COALESCE(SUM(CASE WHEN cost_usd IS NULL THEN cache_write_tokens ELSE 0 END),0) AS unp_cw, "
                    "COALESCE(SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END),0) AS unp_cnt "
                    "FROM external_usage_events WHERE dedup_reason = '' AND timestamp_ms >= ? GROUP BY 1, 2",
                    (today_since,),
                ):
                    did = r["device_id"] or "unknown"
                    if did == "oci-apps":
                        continue
                    c_val = float(r["cost_sum"] or 0.0)
                    if int(r["unp_cnt"] or 0) > 0:
                        fb = _estimate_model_cost(
                            str(r["eff_model"] or "unknown"),
                            int(r["unp_in"] or 0),
                            int(r["unp_out"] or 0),
                            int(r["unp_cr"] or 0),
                            int(r["unp_cw"] or 0),
                            prices,
                        )
                        if fb is not None:
                            c_val += fb
                    _bump_today(
                        did,
                        _short_device_label(did, dev_names.get(did, "")),
                        int(r["c"] or 0),
                        int(r["eff"] or 0),
                        int(r["tot"] or 0),
                        c_val,
                    )
                for r in db.execute(
                    "SELECT timestamp_ms, device_id, session_id, COALESCE(NULLIF(served_model,''), model) AS m, "
                    "input_tokens, output_tokens, reasoning_tokens, cache_read_tokens, cache_write_tokens, "
                    "cost_usd, duration_ms, ttft_ms "
                    "FROM external_usage_events WHERE dedup_reason = '' AND timestamp_ms >= ?",
                    (scan_since,),
                ):
                    did = r["device_id"] or "unknown"
                    if did == "oci-apps":
                        continue
                    inp = max(int(r["input_tokens"] or 0), 0)
                    out = max(int(r["output_tokens"] or 0), 0)
                    reas = max(int(r["reasoning_tokens"] or 0), 0)
                    cr = max(int(r["cache_read_tokens"] or 0), 0)
                    cw = max(int(r["cache_write_tokens"] or 0), 0)
                    eff = max(out, reas)
                    tot = inp + eff + cr + cw
                    cost = float(r["cost_usd"] or 0.0)
                    _record_window_event(
                        sid=did,
                        start_ms=int(r["timestamp_ms"]),
                        dur_ms=int(r["duration_ms"] or 0),
                        ttft_ms=int(r["ttft_ms"] or 0),
                        eff=eff,
                        tot=tot,
                        cost=cost,
                        session_id=str(r["session_id"] or ""),
                        model_name=str(r["m"] or ""),
                    )
            except Exception:
                pass

    # 3. Ephemeral in-flight decoding streams (reported by local collectors; never touches today totals)
    def _est_decode_tps(model_key: str) -> float:
        if model_key and model_key in model_dec_30m and model_dec_30m[model_key][1] >= 1000:
            out_m, ms_m = model_dec_30m[model_key]
            raw = out_m * 1000.0 / ms_m
        elif global_dec_ms30m >= 1000:
            raw = global_dec_out30m * 1000.0 / global_dec_ms30m
        else:
            raw = DEFAULT_INFLIGHT_DECODE_TPS
        return max(20.0, min(raw, 600.0))

    with UNIFIED_LOCK:
        inflight_snap = {
            did: (int(rec.get("reported_at_ms") or 0), list(rec.get("streams") or []))
            for did, rec in _LIVE_ACTIVE_STREAMS.items()
        }

    inflight_count = 0
    for did, (rep_ms, streams) in inflight_snap.items():
        if did == "oci-apps":
            continue
        if rep_ms <= 0 or (now - rep_ms) > ACTIVE_STREAM_REPORT_TTL_MS or rep_ms > now + 30_000:
            continue
        for st in streams:
            dec_start = int(st.get("decode_started_at_ms") or 0)
            started = int(st.get("started_at_ms") or dec_start)
            updated = int(st.get("updated_at_ms") or rep_ms)
            sess_id = str(st.get("session_id") or "").strip()
            if not sess_id or dec_start <= 0 or dec_start > now:
                continue
            if (now - updated) > ACTIVE_STREAM_UPDATE_TTL_MS:
                continue
            # Deduplicate: if this step has already completed & synced, skip the in-flight estimate.
            if completed_starts.get((did, sess_id), 0) >= started - 2_000:
                continue
            iv_s = max(dec_start, cutoff_30)
            iv_e = now
            if iv_e <= iv_s:
                continue
            cm = canonical_model(str(st.get("model") or ""))
            if not cm and did in dev_recent_model:
                cm = dev_recent_model[did][1]
            tps = _est_decode_tps(cm)
            est_tok = max(1, int(round(tps * (iv_e - iv_s) / 1000.0)))
            item = (iv_s, iv_e, est_tok)
            all_items.append(item)
            src_items.setdefault(did, []).append(item)
            sessions30.add((did, sess_id))
            sessions60.add((did, sess_id))
            src_eff60[did] = src_eff60.get(did, 0) + est_tok
            if cm:
                model_eff60[cm] = model_eff60.get(cm, 0) + est_tok
            if did not in src_today:
                src_today[did] = {
                    "id": did,
                    "label": _short_device_label(did, dev_names.get(did, "")),
                    "today_calls": 0,
                    "today_effective": 0,
                    "today_tokens": 0,
                    "today_cost_usd": 0.0,
                }
            inflight_count += 1

    active30, thr30 = _active_decode_rate(all_items, cutoff_30, now)
    _, thr60 = _active_decode_rate(all_items, cutoff_60, now)
    if global_dec_ms60 > 0:
        decode_per_sec = round(global_dec_out60 * 1000.0 / global_dec_ms60, 1)
    elif inflight_count > 0 and global_dec_ms30m > 0:
        decode_per_sec = round(global_dec_out30m * 1000.0 / global_dec_ms30m, 1)
    else:
        decode_per_sec = 0.0
    if active30 > 0:
        eff_per_sec = round(active30, 1)
        throughput_per_sec = round(thr30, 1)
        active_streams = len(sessions30)
    else:
        eff_per_sec = round(thr60, 1)
        throughput_per_sec = round(thr60, 1)
        active_streams = len(sessions60)
    raw_tot_tps = (tot30 / 30.0) if tot30 > 0 else (tot60 / 60.0)
    tot_per_sec = round(max(raw_tot_tps, eff_per_sec) if inflight_count > 0 else raw_tot_tps, 1)

    active_ids = sorted(src_eff60.keys(), key=lambda k: src_eff60[k], reverse=True)
    active_labels = [_short_device_label(sid, dev_names.get(sid, "")) for sid in active_ids]
    top_model = max(model_eff60.items(), key=lambda kv: kv[1])[0] if model_eff60 else ""

    sources = []
    for sid, info in sorted(src_today.items(), key=lambda kv: kv[1]["today_tokens"], reverse=True):
        s_items = src_items.get(sid, [])
        s_act30, _ = _active_decode_rate(s_items, cutoff_30, now)
        if s_act30 > 0:
            s_rate = round(s_act30, 1)
        else:
            _, s_thr60 = _active_decode_rate(s_items, cutoff_60, now)
            s_rate = round(s_thr60, 1)
        sources.append({
            **info,
            "today_cost_usd": round(float(info.get("today_cost_usd") or 0.0), 4),
            "effective_tok_per_sec": s_rate,
        })

    quotas, gateway_ok = _cached_live_quotas_and_gateway(now)
    nodes = _build_live_nodes(now, dev_sync_ms, gateway_ok, has_recent_hg_event)

    return {
        "status": "ok",
        "source": "hg",
        "window_sec": 60,
        "effective_tok_per_sec": eff_per_sec,
        "decode_tok_per_sec": decode_per_sec,
        "throughput_tok_per_sec": throughput_per_sec,
        "active_streams": active_streams,
        "inflight_streams": inflight_count,
        "total_tok_per_sec": tot_per_sec,
        "window_effective_tokens": eff60,
        "window_total_tokens": tot60,
        "window_requests": req60,
        "window_cost_usd": round(cost60, 4),
        "today_effective_tokens": today_eff,
        "today_total_tokens": today_tot,
        "today_calls": today_calls,
        "today_cost_usd": round(today_cost, 4),
        "active_sources": active_labels,
        "top_model": top_model,
        "sources": sources,
        "quotas": quotas,
        "nodes": nodes,
        "server_time_ms": now,
        "query_ms": round((time.monotonic() - t0) * 1000, 1),
    }


def core_update_status() -> dict:
    p = backend.DATA / "core-update-status.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"state": "unconfigured", "message": "尚未运行 CPA 内核自动跟踪器"}


_EXT_AGENT_TO_KETTU_HARNESS: dict[str, str] = {
    "antigravity": "antigravity",
    "antigravity cli": "antigravity",
    "antigravity (demo3)": "antigravity~demo3",
    "claude code": "claude-code",
    "claude desktop": "claude-code",
    "codex": "codex",
    "cursor": "cursor",
    "cursor cli": "cursor",
    "opencode": "opencode",
    "pi": "pi",
    "grok build": "grok",
    "grok": "grok",
    "devin": "devin",
    "deepseek harness": "deepseek",
    "deepseek": "deepseek",
    "hermes": "hermes",
    "zcode": "zcode",
    "cline": "cline",
    "roo code": "cline",
    "kilo code": "kilo",
    "gemini cli": "gemini",
}


def _kettu_harness_for_model(model: str) -> str:
    m = (model or "").lower()
    if "claude" in m:
        return "claude-code"
    if m.startswith(("gpt-", "o1", "o3", "o4")) or "codex" in m:
        return "codex"
    if "deepseek" in m:
        return "deepseek"
    if "grok" in m:
        return "grok"
    if "kimi" in m or "moonshot" in m:
        return "kimi"
    if "glm" in m:
        return "glm"
    if "minimax" in m:
        return "minimax"
    return "gemini"


def _kettu_harness_for_ext_agent(agent: str, model: str) -> str:
    low = (agent or "").strip().lower()
    if low in _EXT_AGENT_TO_KETTU_HARNESS:
        return _EXT_AGENT_TO_KETTU_HARNESS[low]
    if low.startswith("antigravity~"):
        return low
    return _kettu_harness_for_model(model)


def _kettu_harness_for_gw_client(app_label: str, model: str) -> str:
    low = (app_label or "").strip().lower()
    if low in _EXT_AGENT_TO_KETTU_HARNESS:
        return _EXT_AGENT_TO_KETTU_HARNESS[low]
    if "nijika" in low or "助手" in low or "astrbot" in low:
        return "hermes"
    if "magpie" in low:
        return _kettu_harness_for_model(model)
    return _kettu_harness_for_model(model)


def _norm_host_key(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s.endswith(".local"):
        s = s[:-6]
    return s


def report_kettu_coverage(data: dict) -> dict:
    """Persist a Kettu host's identity, paired peer links, and locally-covered session IDs."""
    device_id = _clean_str(data.get("device_id"), 64)
    if not device_id:
        raise backend.Rejected("缺少 device_id")
    system_name = _clean_str(data.get("system_name"), 128)
    kettu_device_id = _clean_str(data.get("kettu_device_id"), 128)
    raw_paired = data.get("paired_hosts")
    paired_clean: list[dict] = []
    if isinstance(raw_paired, list):
        for item in raw_paired[:64]:
            if not isinstance(item, dict):
                continue
            paired_clean.append({
                "id": _clean_str(item.get("id"), 96),
                "system_name": _clean_str(item.get("system_name"), 128),
                "name": _clean_str(item.get("name"), 96),
            })
    now_ms = int(time.time() * 1000)

    has_sessions = "sessions" in data
    raw_sessions = data.get("sessions") if isinstance(data.get("sessions"), list) else []
    full_sync = bool(data.get("full_sync", True))
    sess_rows: list[tuple[str, str, str, int]] = []
    seen_sids: set[str] = set()
    for item in raw_sessions[:80000]:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            aid = _clean_str(item[0], 64)
            sid = _clean_str(item[1], 128)
        elif isinstance(item, str):
            aid = ""
            sid = _clean_str(item, 128)
        elif isinstance(item, dict):
            aid = _clean_str(item.get("agent_id"), 64)
            sid = _clean_str(item.get("session_id"), 128)
        else:
            continue
        if not sid or sid in seen_sids:
            continue
        seen_sids.add(sid)
        sess_rows.append((device_id, sid, aid, now_ms))

    with connect(readonly=False) as db:
        db.execute(
            """INSERT INTO kettu_host_links (device_id, system_name, kettu_device_id, paired_hosts_json, updated_at_ms)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(device_id) DO UPDATE SET
                 system_name = CASE WHEN excluded.system_name != '' THEN excluded.system_name ELSE kettu_host_links.system_name END,
                 kettu_device_id = CASE WHEN excluded.kettu_device_id != '' THEN excluded.kettu_device_id ELSE kettu_host_links.kettu_device_id END,
                 paired_hosts_json = excluded.paired_hosts_json,
                 updated_at_ms = excluded.updated_at_ms""",
            (device_id, system_name, kettu_device_id, json.dumps(paired_clean, ensure_ascii=False), now_ms),
        )
        if has_sessions:
            if full_sync:
                db.execute("DELETE FROM kettu_covered_sessions WHERE device_id = ?", (device_id,))
            if sess_rows:
                db.executemany(
                    """INSERT OR REPLACE INTO kettu_covered_sessions (device_id, session_id, agent_id, updated_at_ms)
                       VALUES (?, ?, ?, ?)""",
                    sess_rows,
                )
    return {
        "status": "ok",
        "device_id": device_id,
        "sessions_stored": len(sess_rows) if has_sessions else None,
        "paired_hosts": len(paired_clean),
    }


def _resolve_paired_kettu_coverage(
    db: sqlite3.Connection | None,
    exclude_device: str = "mac-studio",
    paired_systems: list[str] | None = None,
) -> tuple[set[str], dict[str, set[str]], set[str], str]:
    """Resolve all Kettu-paired HG device_ids and their covered session_ids."""
    excl = str(exclude_device or "").strip()
    paired_devs: set[str] = {excl} if excl else set()
    by_dev: dict[str, set[str]] = {}
    all_sids: set[str] = set()
    if db is None:
        return paired_devs, by_dev, all_sids, "0"

    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "kettu_host_links" not in tables or "kettu_covered_sessions" not in tables:
        return paired_devs, by_dev, all_sids, "0"

    norm_targets = {_norm_host_key(s) for s in (paired_systems or ()) if _norm_host_key(s)}
    if excl:
        row = db.execute("SELECT paired_hosts_json FROM kettu_host_links WHERE device_id = ?", (excl,)).fetchone()
        if row and row["paired_hosts_json"]:
            try:
                for p in json.loads(row["paired_hosts_json"]):
                    if isinstance(p, dict):
                        sn = _norm_host_key(str(p.get("system_name") or ""))
                        nm = _norm_host_key(str(p.get("name") or ""))
                        if sn:
                            norm_targets.add(sn)
                        if nm:
                            norm_targets.add(nm)
            except ValueError:
                pass

    for r in db.execute("SELECT device_id, system_name FROM kettu_host_links"):
        did = str(r["device_id"] or "").strip()
        sn = _norm_host_key(str(r["system_name"] or ""))
        if not did:
            continue
        if did == excl or (sn and sn in norm_targets) or _norm_host_key(did) in norm_targets:
            paired_devs.add(did)

    if paired_devs:
        ph = ",".join("?" for _ in paired_devs)
        for r in db.execute(
            f"SELECT device_id, session_id FROM kettu_covered_sessions WHERE device_id IN ({ph})",
            sorted(paired_devs),
        ):
            did = str(r["device_id"] or "")
            sid = str(r["session_id"] or "").strip()
            if not sid:
                continue
            by_dev.setdefault(did, set()).add(sid)
            all_sids.add(sid)

    h = hashlib.sha256()
    for did in sorted(paired_devs):
        sids = sorted(by_dev.get(did, ()))
        h.update(f"{did}:{len(sids)}:".encode("utf-8"))
        for sid in sids:
            h.update((sid + "\n").encode("utf-8"))
    return paired_devs, by_dev, all_sids, h.hexdigest()[:16]


def kettu_reconcile_manifest(
    exclude_device: str = "mac-studio",
    paired_systems: str = "",
) -> dict:
    """Return all session_ids covered by paired Kettu hosts so callers can retract overlaps."""
    ps_list = [x.strip() for x in (paired_systems or "").split(",") if x.strip()]
    with connect(readonly=True) as db:
        paired_devs, _by_dev, all_sids, rev = _resolve_paired_kettu_coverage(db, exclude_device, ps_list)
    return {
        "paired_devices": sorted(paired_devs),
        "covered_sessions": sorted(all_sids),
        "revision": rev,
    }


def export_for_kettu(
    ext_ts: int = 0,
    ext_key: str = "",
    gw_ts: int = 0,
    gw_id: int = 0,
    limit: int = 10000,
    exclude_device: str = "mac-studio",
    paired_systems: str = "",
) -> dict:
    """Export sanitized, deduplicated HG gateway + multi-device events for Kettu usage.db import."""
    lim = max(1, min(20000, int(limit or 10000)))
    ext_ts_cur = max(0, int(ext_ts or 0))
    ext_key_cur = str(ext_key or "")
    gw_ts_cur = max(0, int(gw_ts or 0))
    gw_id_cur = max(0, int(gw_id or 0))
    excl = str(exclude_device or "").strip()
    ps_list = [x.strip() for x in (paired_systems or "").split(",") if x.strip()]

    prices: dict = {}
    if backend.HISTORY_DB.exists():
        try:
            with insights.source(6) as pdb:
                prices, _, _ = insights._load_pricing_tables(pdb)
        except Exception:
            prices = {}
    names = insights.aliases()
    events: list[dict] = []
    ext_has_more = False
    gw_has_more = False

    with connect(readonly=True) as db:
        paired_devs, cov_by_dev, all_cov_sids, cov_rev = _resolve_paired_kettu_coverage(db, excl, ps_list)
        if db is not None:
            cols = {r[1] for r in db.execute("PRAGMA table_info(external_usage_events)")}
            tp_expr = "COALESCE(task_purpose, '')" if "task_purpose" in cols else "''"
            q = f"""
                SELECT event_key, device_id, agent, {tp_expr} AS task_purpose,
                       COALESCE(NULLIF(served_model, ''), model) AS eff_model,
                       timestamp_ms, input_tokens, output_tokens, cache_read_tokens,
                       cache_write_tokens, cost_usd, COALESCE(session_id, '') AS session_id
                FROM external_usage_events
                WHERE COALESCE(dedup_reason, '') = ''
                  AND COALESCE(origin, '') != 'app_breakdown'
                  AND (timestamp_ms > ? OR (timestamp_ms = ? AND event_key > ?))
                ORDER BY timestamp_ms ASC, event_key ASC
                LIMIT ?
            """
            # Scan bounded chunks while filtering Kettu-covered sessions cleanly.
            raw_batch_budget = lim * 3
            scanned_raw = 0
            while len(events) < lim:
                fetch_n = min(20000, max(lim, lim - len(events)) + 1)
                rows = db.execute(q, (ext_ts_cur, ext_ts_cur, ext_key_cur, fetch_n)).fetchall()
                if not rows:
                    break
                if len(rows) > fetch_n - 1:
                    ext_has_more = True
                    rows = rows[: fetch_n - 1]
                else:
                    ext_has_more = False
                for r in rows:
                    ek = str(r["event_key"] or "")
                    ts_ms = int(r["timestamp_ms"] or 0)
                    if ts_ms > ext_ts_cur or (ts_ms == ext_ts_cur and ek > ext_key_cur):
                        ext_ts_cur = ts_ms
                        ext_key_cur = ek
                    scanned_raw += 1
                    dev = str(r["device_id"] or "").strip()
                    sid = str(r["session_id"] or "").strip()
                    if dev in paired_devs and sid and sid in cov_by_dev.get(dev, ()):
                        continue
                    inp = max(0, int(r["input_tokens"] or 0))
                    out = max(0, int(r["output_tokens"] or 0))
                    cr = max(0, int(r["cache_read_tokens"] or 0))
                    cw = max(0, int(r["cache_write_tokens"] or 0))
                    if ts_ms <= 0 or inp + out + cr + cw <= 0:
                        continue
                    cm = canonical_model(r["eff_model"] or "unknown")
                    aid = _kettu_harness_for_ext_agent(str(r["agent"] or ""), cm)
                    cost = float(r["cost_usd"]) if r["cost_usd"] is not None else _estimate_model_cost(cm, inp, out, cr, cw, prices)
                    tp = str(r["task_purpose"] or "").strip()
                    proj = f"{dev} · {tp}" if (dev and tp) else (dev or tp)
                    key_digest = hashlib.sha256(ek.encode("utf-8")).hexdigest()[:32]
                    events.append({
                        "k": f"hg:ext:{key_digest}",
                        "a": aid,
                        "s": sid[:96] or None,
                        "p": proj[:128],
                        "m": cm,
                        "t": ts_ms,
                        "i": inp,
                        "o": out,
                        "cr": cr,
                        "cw": cw,
                        "c": round(cost, 8) if cost is not None else None,
                    })
                if not ext_has_more or scanned_raw >= raw_batch_budget:
                    break

    if backend.HISTORY_DB.exists():
        with insights.source(12) as hdb:
            cols = {r[1] for r in hdb.execute("PRAGMA table_info(usage_events)")}
            exprs = _hg_token_sql_exprs(cols)
            m_expr = "COALESCE(NULLIF(resolved_model, ''), model)" if "resolved_model" in cols else "model"
            path_expr = "COALESCE(path, '')" if "path" in cols else "''"
            ua_expr = "COALESCE(user_agent, '')" if "user_agent" in cols else "''"
            sid_expr = "COALESCE(session_id, '')" if "session_id" in cols else "''"
            q = f"""
                SELECT id, timestamp_ms,
                       {m_expr} AS eff_model,
                       COALESCE(api_key_hash, '') AS api_key_hash,
                       {path_expr} AS req_path,
                       {ua_expr} AS user_agent,
                       {sid_expr} AS session_id,
                       ({exprs['in']}) AS inp,
                       ({exprs['eff_out']}) AS out_tok,
                       ({exprs['cr']}) AS cr,
                       ({exprs['cw']}) AS cw
                FROM usage_events
                WHERE timestamp_ms > ? OR (timestamp_ms = ? AND id > ?)
                ORDER BY timestamp_ms ASC, id ASC
                LIMIT ?
            """
            rows = hdb.execute(q, (gw_ts_cur, gw_ts_cur, gw_id_cur, lim + 1)).fetchall()
            if len(rows) > lim:
                gw_has_more = True
                rows = rows[:lim]
            for r in rows:
                rid = int(r["id"])
                ts_ms = int(r["timestamp_ms"] or 0)
                if ts_ms > gw_ts_cur or (ts_ms == gw_ts_cur and rid > gw_id_cur):
                    gw_ts_cur = ts_ms
                    gw_id_cur = rid
                sid = str(r["session_id"] or "").strip()
                if sid and sid in all_cov_sids:
                    continue
                inp = max(0, int(r["inp"] or 0))
                out = max(0, int(r["out_tok"] or 0))
                cr = max(0, int(r["cr"] or 0))
                cw = max(0, int(r["cw"] or 0))
                if ts_ms <= 0 or inp + out + cr + cw <= 0:
                    continue
                eff_model = str(r["eff_model"] or "unknown")
                cm = canonical_model(eff_model)
                _ak, app_label, _shared, _st, _tn, _sub, _pl, _aid = _resolve_hg_consumer(
                    str(r["api_key_hash"] or ""),
                    str(r["req_path"] or ""),
                    str(r["user_agent"] or ""),
                    cm,
                    names,
                )
                aid = _kettu_harness_for_gw_client(app_label, cm)
                cost = _estimate_model_cost(eff_model, inp, out, cr, cw, prices)
                events.append({
                    "k": f"hg:gw:{rid}",
                    "a": aid,
                    "s": sid[:96] or None,
                    "p": f"HG · {app_label}"[:128],
                    "m": cm,
                    "t": ts_ms,
                    "i": inp,
                    "o": out,
                    "cr": cr,
                    "cw": cw,
                    "c": round(cost, 8) if cost is not None else None,
                })

    return {
        "events": events,
        "next": {
            "ext_ts": ext_ts_cur,
            "ext_key": ext_key_cur,
            "gw_ts": gw_ts_cur,
            "gw_id": gw_id_cur,
        },
        "has_more": bool(ext_has_more or gw_has_more),
        "coverage_revision": cov_rev,
    }


def export_prices_for_kettu() -> dict:
    """Export HG configured model pricing table (per 1M tokens) for Kettu local usage.db backfill."""
    prices: dict = {}
    if backend.HISTORY_DB.exists():
        try:
            with insights.source(6) as pdb:
                prices, _, _ = insights._load_pricing_tables(pdb)
        except Exception:
            prices = {}
    out: dict[str, list[float]] = {}
    for model, p in prices.items():
        if not isinstance(p, dict):
            continue
        if not p.get("prompt_configured") or not p.get("completion_configured"):
            continue
        inp = float(p.get("prompt_per_1m") or 0.0)
        comp = float(p.get("completion_per_1m") or 0.0)
        cr = float(p.get("cache_read_per_1m") or 0.0) if p.get("cache_read_configured") else 0.0
        cw = float(p.get("cache_creation_per_1m") or 0.0) if p.get("cache_creation_configured") else 0.0
        out[str(model)] = [inp, comp, cr, cw]
    return {"prices": out, "count": len(out)}
