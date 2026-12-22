# Hachimi Gateway

**你的 Claude 和 Codex 订阅，折合多少美金的 API？** 登录账号就能看到 5 小时和 7 天额度各值多少、还剩多少，以及额度被谁用掉了。

不需要反代，也不用改任何工具的设置。数据都存在你自己的电脑上。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/quota-dark.png">
  <img src="docs/media/quota.png" alt="首页显示三个账号的 5 小时和 7 天额度，各自折合多少美金、还剩多少">
</picture>

*截图里的账号和数字都是虚构的。*

[快速开始](#快速开始) · [和原版 CPA 的区别](#和原版-cpa-有什么不同) · [美金是怎么算的](#美金是怎么算的) · [当网关用](#也可以当网关用) · [反馈问题](https://github.com/YOUYUDAWANG/hachimi-gateway-oss/issues)

## 额度被谁用了，是谁提供的

同一份用量可以从两头看：**谁在用**按工具列，**谁提供**按平台列，点进平台能看到具体账号。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/who-dark.png">
  <img src="docs/media/who.png" alt="对照表：每一行是一个工具，每一列是一个提供额度的平台，底色越重用得越多">
</picture>

| 用量来自 | 要做什么 |
| --- | --- |
| 本机的 Claude Code、Claude 桌面版里的 Code、Codex | 不用做，启动管理台后每分钟自动读一次 |
| 经过本网关的请求 | 启动[用量采集器](#记录网关请求) |

读本机日志时，只取时间、模型、Token 数和会话编号，不保存对话内容。不想让它读，启动前设 `HGE_LOCAL_USAGE_INTERVAL=0`。

## 和原版 CPA 有什么不同

HG 基于 [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI)（CPA）v8.1.35。原版的接口、登录方式和多账号轮换都保留，下面是 HG 加上的部分：

| | 原版 CPA | HG |
| --- | --- | --- |
| **额度值多少钱** | 能查剩余百分比 | 折合成 API 美金，给出满额和剩余 |
| **没走网关的用量** | 看不到 | 自动读取本机 Claude Code 和 Codex 的日志 |
| **用量统计** | v6.10 起不再内置，要另装项目 | 自带，能看谁在用、谁提供、花费、首字延迟和缓存命中 |
| **换模型** | 可设别名；同一兼容渠道内能组模型池 | 应用只认 `slot/chat`，在管理台改一次就行，主备可以跨平台 |
| **分清是哪个应用** | 按密钥区分 | 同一把密钥也行，入口写成 `/app/<名字>/v1` |
| **这次会选哪个账号** | 发请求后看日志 | **调度试排**先预览，不发请求 |
| **偶发报错** | 有些会让正常账号也进入冷却 | 内容被拒、连接中断不算账号的错；原因不明的 403 和短时限流最多停 15 秒 |
| **Codex 有没有被换模** | 不检测 | 用 24 个小问题比对模型特征，疑似换模会标出来 |

另外，管理台支持通行密钥登录，改错配置可以回退，模型单价和本地备份都会自动更新。

> [!NOTE]
> **Codex 换模检测默认开启。** 每个 Codex 账号约 6 小时测一次，每次发 24 个一词问答，会用掉少量额度。连续两次确认换模后，该账号会被限制为只生图，恢复正常后自动解除。不需要的话，启动管理台前设 `HGE_CODEX_GUARD_INTERVAL=0`，仍可在账号详情里手动测。

## 美金是怎么算的

> 满额 ≈ 这段时间花掉的 Token 按 API 官方单价算出的美金 ÷ 额度下降的百分比

例如 5 小时额度从 100% 降到 80%，这期间的用量按 API 单价值 $11，满额就约 $55。

- 额度百分比每 10 分钟向官方查一次，查询本身不发推理请求。
- 一个周期内用掉 5% 以上才开始估算，多个周期取加权平均。
- 网页版和其他电脑上的用量它看不到，这时算出来的满额会**偏低**。
- 能折算美金的目前是 Claude 和 Codex 订阅。Antigravity、Grok、Kimi 等可以看剩余百分比。
- 这是估算，不是账单。

## 快速开始

需要 **macOS 或 Linux、Go 1.26.10+、Python 3.11+**。以下命令都在仓库根目录执行。

### 1. 启动网关

```sh
git clone https://github.com/YOUYUDAWANG/hachimi-gateway-oss.git
cd hachimi-gateway-oss
go build -o bin/hachimi-gateway ./cmd/server
python3 scripts/init-local.py  # 仅首次运行
HG_SLOTS_FILE="$PWD/.hg-local/model-slots.json" \
  ./bin/hachimi-gateway -local-model -config .hg-local/config.yaml
```

另开终端进入仓库目录。下面的请求返回 HTTP 200 即表示网关和客户端鉴权正常。初始账号池为空，模型列表可以为空。

```sh
curl -i http://127.0.0.1:8317/v1/models \
  -H "Authorization: Bearer $(cat .hg-local/client-key)"
```

### 2. 启动中文管理台

```sh
python3 -m venv .venv
.venv/bin/python -m pip install webauthn==3.1.0
export HGE_DATA="$PWD/.hg-local" HGE_DATA_DIR="$PWD/.hg-local"
export HG_MANAGEMENT_KEY_FILE="$PWD/.hg-local/management-key"
.venv/bin/python admin-ui/server.py
```

打开 [本机管理台](http://127.0.0.1:28401)，用 `.hg-local/admin-password` 中的密码登录。点 **工作台 → 添加账号** 登录 Claude 或 Codex，额度和用量就会出现在首页。美金要等额度用掉 5% 以上才会显示。

只看额度的话，到这里就够了。两个程序都要开着：登录和查询额度由网关完成。要当网关用，再到 **业务模型 → 新建槽位** 选择主模型和备用模型。网关与管理台共享 `.hg-local/model-slots.json`，修改槽位后无需重启网关。

> [!WARNING]
> `.hg-local/` 含客户端密钥、管理密钥、初始密码和账号数据，请勿分享或提交。默认仅监听本机，请保持管理接口私有。排查问题时请先移除截图和日志中的密钥、邮箱及请求内容。

<details>
<summary>自定义配置、OAuth 与系统依赖</summary>

- [配置模板](config.example.yaml)列出了更多选项。使用前替换示例密钥，并确认监听地址。
- 改过 `auth-dir` 的话，启动管理台前把 `HGE_AUTH_DIR` 设成同一个文件夹，否则 Codex 换模检测和凭证备份读不到账号。
- “今日”和每日统计按管理台所在电脑的时区算。装在其他时区的服务器上时，启动前设 `TZ`，例如 `TZ=Asia/Shanghai`。
- 使用 Antigravity OAuth 前，请为网关进程设置自己的 `HG_ANTIGRAVITY_CLIENT_ID` 和 `HG_ANTIGRAVITY_CLIENT_SECRET`。
- WebAuthn 用于通行密钥，密码登录可独立使用。管理台会在后台检查价格、插件更新和已配置账号的配额。部分主机监控功能依赖 macOS。

</details>

## 也可以当网关用

HG 支持 OpenAI、Claude、Gemini 等接口。应用固定调用 `slot/chat` 这样的名字，要换模型时只在管理台改一次。

![slot/chat 指向主模型，主模型不可用时切到备用模型](docs/media/hg.svg)

[![业务模型页，展示主模型、备用顺序、调用量和切备次数](docs/media/slots.png)](docs/media/slots.png)

### 一次请求怎么走

| 你想知道 | 在 HG 里看哪里 |
| --- | --- |
| 换掉某个模型会影响哪些任务？ | **业务模型** 显示哪些槽位把它设为主用或备用。 |
| 这次会选哪个账号？ | **调度试排** 预览候选账号和路由决策。运行时的额度和冷却状态可能变化。 |
| 最后到底用了哪个模型？ | 查看响应头 `X-HG-Resolved-Model`。发生切备时，再看 `X-HG-Fallback-From`。 |
| 哪个应用在消耗额度？ | 给不同应用设置 `/app/<标签>/v1` 入口，启用采集后按来源查看用量。 |

例如，给阅读器设置 `/app/reader/v1`，让它调用名为 `slot/chat` 的槽位。这里的 `reader` 用于归因，仍需有效的客户端密钥。

```sh
# 先按快速开始接入上游，并在「业务模型」创建 slot/chat
curl -i http://127.0.0.1:8317/app/reader/v1/chat/completions \
  -H "Authorization: Bearer $(cat .hg-local/client-key)" \
  -H 'Content-Type: application/json' \
  -d '{"model":"slot/chat","messages":[{"role":"user","content":"用一句话解释缓存命中。"}]}'
```

> 这条请求会实际调用上游，可能产生费用。只想验证网关能否启动，可以用快速开始里的模型列表请求。

### 记录网关请求

[![深色实时监测页，展示来源、实际模型、首字延迟、速度和缓存命中率](docs/media/stream.png)](docs/media/stream.png)

*实时监测页 · 演示数据。排查慢请求时，可以先比较首字等待时间和生成速度。*

需要保存网关调用记录时，在第三个终端启动[用量采集器](admin-ui/collector/README.md)。以下示例使用默认本机端口 8317。

```sh
(cd admin-ui/collector && go build -o ../hge-subscriber .)
export HGE_DATA="$PWD/.hg-local" HG_MANAGEMENT_KEY_FILE="$PWD/.hg-local/management-key"
.venv/bin/python admin-ui/collect_usage.py
```

采集器把事件写入本机 SQLite。网关重启或订阅积压时可能丢失事件，统计适合排查使用情况，精确结算请以供应商账单为准。

<details>
<summary>开发与测试</summary>

```sh
python3 scripts/smoke-local.py
sh scripts/test-contract.sh
sh scripts/test-channels.sh
(cd admin-ui/collector && go test ./...)
(cd admin-ui && ../.venv/bin/python -m unittest discover)
```

</details>

## 致谢与社区

HG 是 [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) 的独立分支，保留上游 Go 模块路径和 [MIT 许可证](LICENSE)。详见[上游说明](README_UPSTREAM.md)、[采集器组件许可](admin-ui/collector/LICENSE.manager-parser)及 Apache ECharts 的[许可](admin-ui/vendor/LICENSE.echarts)与[声明](admin-ui/vendor/NOTICE.echarts)。

管理台里的 Claude 和 Codex 图标来自 [Lobe Icons](https://github.com/lobehub/lobe-icons)（MIT）。本项目与 Anthropic、OpenAI 没有关系。

社区友链 · [LINUX DO](https://linux.do/)　｜　[提交问题或建议](https://github.com/YOUYUDAWANG/hachimi-gateway-oss/issues)
