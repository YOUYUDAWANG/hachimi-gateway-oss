# HG 只读额度与恢复时间接口文档（`hg.quota.v1`）

本文档定义 Hachimi Gateway（HG）管理台提供的机器可读只读额度与恢复时间接口，面向外部自定义模型调度器与管理台复用展示。

> 边界说明：本接口**严格只读**，不执行任何模型调度、不写日历、不修改鉴权配置、不读取或回显任何密钥/Token/Cookie，也不发起计费推理请求。

---

## 1. 接口入口与鉴权

| 端点 | 适用方 | 认证方式 | PII 脱敏 |
| --- | --- | --- | --- |
| `GET /api/ingest/quotas` | 外部脚本 / 自定义模型调度器 | 复用现有 `Authorization: Bearer <ingest-token>`（与 `/api/ingest/live-flow` 同一令牌） | **强制脱敏**（邮箱打码，无原始邮箱/密钥） |
| `GET /api/quotas` | HG 管理台前端 | 复用现有管理员登录 Cookie 会话 | 默认展示已登录管理台账号标签，传 `?masked=1` 可强制脱敏 |

### 查询参数

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `provider` | string | 空（全部） | 按 `provider`、`canonical_provider` 或 `channel_name` 精确过滤（如 `grok_subscription`、`xai_api`、`trae_enterprise`、`trae-ent`、`codex`、`claude`、`aistudio`、`openrouter`、`vertex`） |
| `include_disabled` | `0 \| 1 \| true \| false` | `0` | 是否包含已停用的账号/渠道 |
| `masked` | `0 \| 1` | `/api/quotas` 默认 `0` | 仅 `/api/quotas` 生效；`/api/ingest/quotas` 始终强制脱敏 |

### 调用示例

```bash
# 机器可读全量查询（仅启用账号/渠道）
curl -sS \
  -H "Authorization: Bearer $HG_INGEST_TOKEN" \
  "https://gateway.example.org/api/ingest/quotas" | jq .

# 仅查询 Grok 消费订阅
curl -sS \
  -H "Authorization: Bearer $HG_INGEST_TOKEN" \
  "https://gateway.example.org/api/ingest/quotas?provider=grok_subscription" | jq .

# 仅查询 TRAE 企业版（含未知状态原因与模型清单）
curl -sS \
  -H "Authorization: Bearer $HG_INGEST_TOKEN" \
  "https://gateway.example.org/api/ingest/quotas?provider=trae_enterprise" | jq .
```

---

## 2. 核心语义铁律

调度器消费本接口时，以下四条不变量始终成立：

1. **四态严格区分（`data_quality` / `confidence`）**：
   - `measured`（实测）：直接来自上游官方接口/响应头/网关冷却状态且在有效期内（采样 ≤ 60 分钟且未过重置点）。
   - `inferred`（推算）：基于上游文档规则或间接特征推算（例如 OpenRouter 免费模型日额度未返回时间戳、按文档 UTC 00:00 推算；Antigravity 降级接口按重置距离推断 5h/周窗口；周期内耗尽预测 `forecast`）。
   - `stale`（过期）：采样距今超过 60 分钟、重置时间已过尚未重新采样、或账号处于 `requires_sign_in`（凭证失效）。
   - `unknown`（未知）：上游未提供只读额度/重置接口（例如 TRAE 企业版 CLI PAT 反代、Vertex AI、xAI API 未配账单管理密钥）。
2. **账期不替代额度恢复**：
   - `billing_period` 仅表示订阅账单/续费周期，其 `is_quota_reset` 固定为 `false`。
   - 各额度窗口重置时间只在 `windows[].reset.next_reset_at` 中给出；当上游未返回窗口结束时间时保持 `null`，绝不用 `billingPeriodEnd` 或续费日期替代。
3. **未返回额度绝不当作无限**：
   - `usage.unlimited` 默认 `false`、`usage.unlimited_confirmed` 默认 `false`。
   - 仅当上游接口显式返回 `unlimited: true`（如 Codex `credits.unlimited == true`）时才置为 `true`；其余缺失上限一律 `limit: null`、`data_quality: "unknown"`。
4. **Grok 消费订阅与 xAI API 严格分离**：
   - OAuth 消费订阅归类为 `canonical_provider: "grok_subscription"`（`product_type: "consumer_subscription"`）。
   - 开发者 API Key 归类为 `canonical_provider: "xai_api"`（`product_type: "developer_api"`），两者不共用账单接口与额度池。

---

## 3. 顶层与单条记录字段字典

### 顶层结构

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schema_version` | string | 固定 `"hg.quota.v1"` |
| `generated_at` / `generated_at_ms` | string / int | 响应生成时间（UTC ISO-8601 / 毫秒时间戳） |
| `timezone` | string | 管理台所在电脑的时区，如 `"Asia/Shanghai"` |
| `filters` | object | 本次生效的过滤条件 `{provider, include_disabled}` |
| `summary` | object | `{total_entries, by_provider[]}`，按 `canonical_provider` 汇总各状态计数与最早重置时间 |
| `entries` | array | 每个已接入账号或渠道一条详细记录（按优先级排序：Grok → TRAE → 其他订阅 → API 渠道） |

### `entries[]` 字段说明

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `entry_id` | string | 不透明稳定账号/渠道 ID |
| `source` | object | 来源标识：`provider`、`canonical_provider`、`product_type`、`auth_kind`、`edition`、`channel_name`、`endpoint_kind` |
| `account` | object | `{id, label, note, enabled, organization, team}`（脱敏模式下 `label` 强制脱敏邮箱且省略自由文本 `note`） |
| `plan` | object | `{tier, name, billing_mode, verified, source, note}` |
| `status` | object | `{state, quota_blocked, requires_sign_in, disabled, reason}`；`state` 枚举：`available \| warning \| exhausted \| rate_limited \| overloaded \| auth_required \| disabled \| unknown`（注：仅单模型冷却且主窗口仍可用时账号级标 `warning`，具体模型退避在 `rate_limit_backoffs` 与 `model_availability` 列出） |
| `models` | array \| null | 渠道显式配置的模型别名列表（若可知） |
| `billing_period` | object | 独立账单/续费周期：`{start_at, start_at_ms, end_at, end_at_ms, confidence, source, is_quota_reset: false, note}` |
| `windows[]` | array | 按「作用域（模型或共享池）× 窗口」拆分，见下表 |
| `credits` | object \| null | 额外余额/按需上限/预付余额（Codex Credits、Grok on-demand/prepaid、Claude extra_usage、OpenRouter 周期消费统计） |
| `model_availability[]` | array | 逐模型可用性（Codex `model_usage` 与 CPA 逐模型冷却合并） |
| `rate_limit_backoffs[]` | array | CPA 实时临时限流/过载退避列表：`{scope, model_key, kind, http_status, reason, retry_at, retry_at_ms, seconds_remaining, confidence, source}` |
| `next_recovery` | object | 账号级调度恢复摘要：`{status, earliest_reset_at, earliest_reset_at_ms, seconds_until_earliest_reset, estimated_recovery_at, estimated_recovery_at_ms, seconds_until_recovery, confidence, basis, note}` |
| `sampled_at` / `sampled_at_ms` | string \| null / int \| null | 该条目最新一次采样时间 |
| `data_quality` | string | `measured \| inferred \| stale \| unknown` |
| `refresh_supported` | bool | 是否支持 HG 只读轮询/手动刷新 |
| `collection_source` | array | 本条目已采集到的来源方法列表（如 `["api_query"]`、`["plugin_quota"]`、`["response_header"]`） |
| `collection_notes` | array | 采集边界或异常说明 |

### `windows[]` 字段说明

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `window_id` | string | 稳定窗口标识 |
| `scope_type` | string | `shared_pool \| model \| feature \| account_budget` |
| `scope` | string | 共享池/模型/功能名（如 `shared_pool`、`google_gemini`、`code_review`、`free_models`、`key_budget`） |
| `models` | array \| null | 该窗口覆盖的模型清单（已知时填充） |
| `window` | string | 标准化窗口名：`five_hour \| hourly \| daily \| weekly \| seven_day \| monthly \| billing \| total_budget \| unknown`（部分插件/Kimi 自定义窗口如 `30m` 按实测保留） |
| `window_seconds` | int \| null | 窗口时长（秒），如 `18000`（5h）、`86400`（1d）、`604800`（7d） |
| `window_start_at` / `window_start_at_ms` | string \| null / int \| null | 当前窗口起始时间（上游提供时，如 Grok `currentPeriod.start`） |
| `data_quality` | string | `measured \| inferred \| stale \| unknown` |
| `availability` | string | `available \| warning \| exhausted \| limited \| stale \| unknown` |
| `usage` | object | `{used, remaining, limit, unit, used_percent, remaining_percent, unlimited, unlimited_confirmed}`；`unit` 如 `percent`、`requests`、`usd`、`models` |
| `reset` | object | `{next_reset_at, next_reset_at_ms, seconds_until_reset, estimated_recovery_at, estimated_recovery_at_ms, seconds_until_recovery, basis, confidence, note}` |
| `sampled_at` / `sampled_at_ms` | string \| null / int \| null | 该窗口采样时间 |
| `stale` / `stale_reason` | bool / string \| null | 是否过期及原因（`observation_expired` / `reset_time_passed` / `account_requires_sign_in`） |
| `source` | object | `{method, endpoint, provider_field}` |
| `breakdown` | array（可选） | 子项消耗占比（如 Grok `productUsage`: `GrokBuild` / `GrokChat` / `GrokVoice`） |
| `forecast` | object（可选） | 周期内按近期消耗速率推算的耗尽时间（显式标注 `confidence: "inferred"`） |

---

## 4. 各提供方已核实字段矩阵

| 提供方 (`canonical_provider`) | 接入方式 | 实际核验接口 / 来源 | 可实测字段 | 未知/边界说明 |
| --- | --- | --- | --- | --- |
| **Grok 消费订阅** (`grok_subscription`) | OAuth (`xai`) | `GET cli-chat-proxy.grok.com/v1/billing?format=credits` + `GET .../v1/user?include=subscription` | 套餐（如 `SuperGrokPro`）、周期类型（`weekly`）、窗口起止（`currentPeriod.start/end`）、百分比用量（含 proto3 省略 0% 修正）、分产品占比（`GrokBuild`/`GrokChat`/`GrokVoice`）、按需上限/预付余额、独立 `billing_period` | 若未返回 `currentPeriod.end` 不拿 `billingPeriodEnd` 冒充 |
| **xAI API** (`xai_api`) | API Key (`xai`) | 与消费订阅彻底分离 | 渠道配置状态、配置模型清单 | 开发者 API Key 无只读账单余量接口（需独立 Management Key），且 CPA `/config/api-keys` 不返回 API-Key 运行时冷却，标 `unknown` 非无限 |
| **TRAE 企业版** (`trae_enterprise`) | OpenAI 兼容反代 (`trae-ent` → `api.enterprise.trae.cn`) | `trae-enterprise-proxy` 源码与官方 `docs.trae.cn` 核验 | 渠道配置状态、配置模型清单 | 现有授权仅为个人 CLI PAT（`ExchangeToken` → `Cloud-IDE-JWT`），上游与反代均不返回套餐档位（团队版/旗舰版）、账期与额度，且 CPA `/config/api-keys` 不返回 API-Key 运行时冷却；官方 `/openapi/v1/*` 用量管理接口仅旗舰版管理员凭 `app_id + app_secret` 可用，当前诚实标 `unknown` |
| **Codex** (`codex`) | OAuth | `GET chatgpt.com/backend-api/wham/usage` + `X-Codex-*` 响应头 + CPA 冷却 | 套餐（`plus`/`team`）、5h/7d 窗口用量与 `reset_at`、`code_review` 与 `additional_rate_limits`、逐模型 `model_usage`、额外 `credits` 余额与估算消息数、可用重置卡数、实时退避 | 订阅主窗口耗尽且有额外 Credits 时状态标 `warning` 并保留主窗口重置时间 |
| **Claude** (`claude`) | OAuth | `GET api.anthropic.com/api/oauth/usage` + `Anthropic-Ratelimit-Unified-*` 响应头 + CPA 凭证元数据 | `organization_type` / `rate_limit_tier`、5h/7d 及模型细分窗口用量与 `resets_at`、`extra_usage` | 当凭证需重授权（401 / `requires_sign_in`）时标 `auth_required`，历史读数标 `stale` |
| **Google AI Studio** (`aistudio`) | CPA 插件 OAuth (`aistudio2api`) | `GET /v8/management/plugins/aistudio2api/quota` + CPA 冷却 | 订阅档位（如 `Ultra`）、可用模型占比（如 `44/45`）、每日重置时间（如 `08:00:00Z`）、逐模型 429 冷却与恢复时间 | Google 官方不公布单模型精确剩余次数，以插件实测可用模型比 + 逐模型 429 退避为准 |
| **OpenRouter** (`openrouter`) | API Key（经 CPA `$TOKEN$` 代理，不读密钥） | `GET openrouter.ai/api/v1/key` | `is_free_tier`、免费模型日次数（`used/remaining/limit`）、Key USD 预算上限/已用/剩余、日/周/月消费、Key 过期时间 | `free_model_daily_requests` 无上游时间戳，按文档 UTC 00:00 推算并显式标 `inferred`；无周期重置的累计预算 `next_reset_at: null`、`basis: "none"` |
| **Antigravity** (`antigravity`) | OAuth | `POST cloudcode-pa.../v1internal:retrieveUserQuotaSummary`（兜底 `fetchAvailableModels`） | Google 共享池 5h/weekly 余量与 `resetTime`、非 Google 分组摘要（仅 `/api/ingest/quotas` 与 `/api/quotas` 透出，管理台 `/api/state` 按用户决定只展示谷歌双池） | 降级走 `fetchAvailableModels` 时窗口归类显式标 `inferred` |
| **Kimi** (`kimi`) | OAuth | `GET api.kimi.com|ai/coding/v1/usages` | 套餐等级、多窗口次数上限/剩余/重置时间、月度用量比 | — |
| **Vertex** (`vertex`) | API Key (`vertex-1`/`vertex-2`) | 网关配置与渠道定义 | 渠道配置状态、配置模型清单 | 云按量计费无只读剩余额度/重置时间接口，且 CPA `/config/api-keys` 不返回 API-Key 运行时冷却，标 `unknown`（绝不当无限） |

---

## 5. 脱敏响应示例

```json
{
  "schema_version": "hg.quota.v1",
  "generated_at": "2026-12-05T05:10:00Z",
  "generated_at_ms": 1796447400000,
  "timezone": "Asia/Shanghai",
  "filters": {"provider": null, "include_disabled": false},
  "summary": {
    "total_entries": 4,
    "by_provider": [
      {
        "canonical_provider": "grok_subscription",
        "provider": "xai",
        "product_type": "consumer_subscription",
        "total_entries": 1,
        "available": 1,
        "warning": 0,
        "exhausted": 0,
        "rate_limited": 0,
        "overloaded": 0,
        "auth_required": 0,
        "disabled": 0,
        "unknown": 0,
        "earliest_reset_at": "2026-12-07T13:34:03.374Z",
        "earliest_reset_at_ms": 1796650443374
      }
    ]
  },
  "entries": [
    {
      "entry_id": "e814d82784ffa219",
      "source": {
        "provider": "xai",
        "canonical_provider": "grok_subscription",
        "product_type": "consumer_subscription",
        "auth_kind": "oauth",
        "edition": "grok_cli_oauth",
        "channel_name": null,
        "endpoint_kind": "official_oauth_proxy"
      },
      "account": {
        "id": "e814d82784ffa219",
        "label": "ab…@example.com",
        "note": null,
        "enabled": true,
        "organization": {"present": true, "type": null},
        "team": {"present": true, "role": null}
      },
      "plan": {
        "tier": "SuperGrokPro",
        "name": "SuperGrokPro",
        "billing_mode": "unified_subscription_credits",
        "verified": true,
        "source": "grok_user_subscription",
        "note": null
      },
      "status": {
        "state": "available",
        "quota_blocked": false,
        "requires_sign_in": false,
        "disabled": false,
        "reason": null
      },
      "billing_period": {
        "start_at": "2026-11-30T13:34:03.374Z",
        "start_at_ms": 1796045643374,
        "end_at": "2026-12-07T13:34:03.374Z",
        "end_at_ms": 1796650443374,
        "confidence": "measured",
        "source": "https://cli-chat-proxy.grok.com/v1/billing?format=credits",
        "is_quota_reset": false,
        "note": "账单/续费周期起止时间；不可直接等同于各模型/窗口额度恢复时间"
      },
      "windows": [
        {
          "window_id": "b1f2c3d4e5f60708",
          "scope_type": "shared_pool",
          "scope": "shared_pool",
          "models": null,
          "window": "weekly",
          "window_seconds": 604800,
          "window_start_at": "2026-11-30T13:34:03.374Z",
          "window_start_at_ms": 1796045643374,
          "data_quality": "measured",
          "availability": "available",
          "usage": {
            "used": 22.0,
            "remaining": 78.0,
            "limit": 100.0,
            "unit": "percent",
            "used_percent": 22.0,
            "remaining_percent": 78.0,
            "unlimited": false,
            "unlimited_confirmed": false
          },
          "reset": {
            "next_reset_at": "2026-12-07T13:34:03.374Z",
            "next_reset_at_ms": 1796650443374,
            "seconds_until_reset": 203044,
            "estimated_recovery_at": null,
            "estimated_recovery_at_ms": null,
            "seconds_until_recovery": null,
            "basis": "upstream_window_reset",
            "confidence": "measured",
            "note": null
          },
          "sampled_at": "2026-12-05T05:09:12Z",
          "sampled_at_ms": 1796447352000,
          "stale": false,
          "stale_reason": null,
          "source": {
            "method": "api_query",
            "endpoint": "https://cli-chat-proxy.grok.com/v1/billing?format=credits",
            "provider_field": "config.creditUsagePercent"
          },
          "breakdown": [
            {"product": "GrokBuild", "used_percent": 19.0, "omitted_zero": false},
            {"product": "GrokChat", "used_percent": 3.0, "omitted_zero": false},
            {"product": "GrokVoice", "used_percent": 0.0, "omitted_zero": true}
          ]
        }
      ],
      "credits": {
        "has_credits": false,
        "prepaid_balance": 0.0,
        "on_demand_cap": 0.0,
        "on_demand_used": 0.0,
        "top_up_method": "TOP_UP_METHOD_SAVED_PAYMENT_METHOD",
        "unlimited": false,
        "unlimited_confirmed": false,
        "source": "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
      },
      "model_availability": [],
      "rate_limit_backoffs": [],
      "next_recovery": {
        "status": "available",
        "earliest_reset_at": "2026-12-07T13:34:03.374Z",
        "earliest_reset_at_ms": 1796650443374,
        "seconds_until_earliest_reset": 203044,
        "estimated_recovery_at": null,
        "estimated_recovery_at_ms": null,
        "seconds_until_recovery": null,
        "confidence": "measured",
        "basis": "already_available",
        "note": null
      },
      "sampled_at": "2026-12-05T05:09:12Z",
      "sampled_at_ms": 1796447352000,
      "data_quality": "measured",
      "refresh_supported": true,
      "collection_source": ["api_query"],
      "collection_notes": []
    },
    {
      "entry_id": "0afb7a78eaa67171",
      "source": {
        "provider": "trae",
        "canonical_provider": "trae_enterprise",
        "product_type": "enterprise_proxy",
        "auth_kind": "api_key_proxy",
        "edition": "enterprise_cn",
        "channel_name": "trae-ent",
        "endpoint_kind": "local_bridge"
      },
      "account": {
        "id": "0afb7a78eaa67171",
        "label": "trae-ent · API Key",
        "note": null,
        "enabled": true,
        "organization": null,
        "team": null
      },
      "plan": {
        "tier": null,
        "name": "TRAE 企业版（国内）",
        "billing_mode": "enterprise_seat_or_pool",
        "verified": false,
        "source": "channel_configuration",
        "note": "当前经个人 CLI PAT 反代接入（api.enterprise.trae.cn），上游不返回具体企业版档位（团队版/旗舰版）、账期与剩余额度；需旗舰版管理员 OpenAPI 授权方可实测"
      },
      "status": {
        "state": "unknown",
        "quota_blocked": false,
        "requires_sign_in": false,
        "disabled": false,
        "reason": "当前经个人 CLI PAT 反代接入（api.enterprise.trae.cn），上游不返回具体企业版档位（团队版/旗舰版）、账期与剩余额度；需旗舰版管理员 OpenAPI 授权方可实测"
      },
      "models": [
        "trae-ent-glm-5.4",
        "trae-ent-deepseek-v4.1-flash-1017",
        "trae-ent-doubao-seed-2.1-pro",
        "trae-ent-minimax-m3"
      ],
      "billing_period": {
        "start_at": null,
        "start_at_ms": null,
        "end_at": null,
        "end_at_ms": null,
        "confidence": "unknown",
        "source": null,
        "is_quota_reset": false,
        "note": "上游接口未返回订阅续费账期"
      },
      "windows": [],
      "credits": null,
      "model_availability": [],
      "rate_limit_backoffs": [],
      "next_recovery": {
        "status": "unknown",
        "earliest_reset_at": null,
        "earliest_reset_at_ms": null,
        "seconds_until_earliest_reset": null,
        "estimated_recovery_at": null,
        "estimated_recovery_at_ms": null,
        "seconds_until_recovery": null,
        "confidence": "unknown",
        "basis": "unknown",
        "note": null
      },
      "sampled_at": null,
      "sampled_at_ms": null,
      "data_quality": "unknown",
      "refresh_supported": false,
      "collection_source": [],
      "collection_notes": [
        "当前经个人 CLI PAT 反代接入（api.enterprise.trae.cn），上游不返回具体企业版档位（团队版/旗舰版）、账期与剩余额度；需旗舰版管理员 OpenAPI 授权方可实测"
      ]
    }
  ]
}
```
