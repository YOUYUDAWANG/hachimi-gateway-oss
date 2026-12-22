<h1 align="center"><img src="docs/media/hg.svg" alt="Hachimi Gateway · 自托管多模型 API 网关" width="100%"></h1>

<p align="center"><strong>让应用固定调用 <code>slot/chat</code>，在中文管理台切换主模型和备用模型。</strong></p>
<p align="center">
  <a href="#快速开始">快速开始</a> · <a href="#一次请求怎么走">请求示例</a> · <a href="#用量采集">用量采集</a> · <a href="https://github.com/YOUYUDAWANG/hachimi-gateway-oss/issues">反馈问题</a> · <a href="LICENSE">MIT</a>
</p>

Hachimi Gateway（HG）基于 [CLIProxyAPI v8](https://github.com/router-for-me/CLIProxyAPI)，沿用上游的协议适配和账号池，支持 OpenAI、Claude、Gemini 等接口。网关用 Go 运行，中文管理台独立启动，推理请求直接到网关。

假设编辑器、聊天客户端和定时脚本都要用模型。想给聊天换个模型，可以只改一次 `slot/chat` 的配置。代码审查继续用 `slot/review`，两个任务各自配置备用顺序。

[![浅色管理台的业务模型页，展示主模型、备用顺序、调用量和切备次数](docs/media/slots.png)](docs/media/slots.png)

*业务模型页 · 点击查看大图。本文截图使用本地演示数据，模型名称、用量与费用仅作示例。*

## 一次请求怎么走

| 你想知道 | 在 HG 里看哪里 |
| --- | --- |
| 换掉某个模型会影响哪些任务？ | **业务模型** 显示哪些槽位把它设为主用或备用。 |
| 这次会选哪个账号？ | **调度试排** 预览候选账号和路由决策。运行时的额度和冷却状态可能变化。 |
| 最后到底用了哪个模型？ | 查看响应头 `X-HG-Resolved-Model`。发生切备时，再看 `X-HG-Fallback-From`。 |
| 哪个应用在消耗额度？ | 给不同应用设置 `/app/<标签>/v1` 入口，启用采集后按来源查看用量。 |

例如，给阅读器设置 `/app/reader/v1`，让它调用名为 `slot/chat` 的槽位。这里的 `reader` 用于归因，仍需有效的客户端密钥。

```sh
# 先按下方步骤接入上游，并在「业务模型」创建 slot/chat
curl -i http://127.0.0.1:8317/app/reader/v1/chat/completions \
  -H "Authorization: Bearer $(cat .hg-local/client-key)" \
  -H 'Content-Type: application/json' \
  -d '{"model":"slot/chat","messages":[{"role":"user","content":"用一句话解释缓存命中。"}]}'
```

> 这条请求会实际调用上游，可能产生费用。只想验证网关能否启动，可以先用下面的模型列表请求。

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

打开 [本机管理台](http://127.0.0.1:28401)，用 `.hg-local/admin-password` 中的密码登录。从 **工作台 → 添加账号** 接入自己的上游，再到 **业务模型 → 新建槽位** 选择可用的主模型和备用模型。网关与管理台共享 `.hg-local/model-slots.json`，修改槽位后无需重启网关。

> [!WARNING]
> `.hg-local/` 含客户端密钥、管理密钥、初始密码和账号数据，请勿分享或提交。默认仅监听本机，请保持管理接口私有。排查问题时请先移除截图和日志中的密钥、邮箱及请求内容。

<details>
<summary>自定义配置、OAuth 与系统依赖</summary>

- [配置模板](config.example.yaml)列出了更多选项。使用前替换示例密钥，并确认监听地址。
- 使用 Antigravity OAuth 前，请为网关进程设置自己的 `HG_ANTIGRAVITY_CLIENT_ID` 和 `HG_ANTIGRAVITY_CLIENT_SECRET`。
- WebAuthn 用于通行密钥，密码登录可独立使用。管理台会在后台检查价格、插件更新和已配置账号的配额。部分主机监控功能依赖 macOS。

</details>

## 用量采集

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

这个公开快照包含网关、管理台和采集器。个人部署配置、账号映射和私有同步服务未随附。

社区友链 · [LINUX DO](https://linux.do/)　｜　[提交问题或建议](https://github.com/YOUYUDAWANG/hachimi-gateway-oss/issues)
