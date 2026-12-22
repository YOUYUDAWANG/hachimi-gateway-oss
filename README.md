# Hachimi Gateway (HG)

面向个人自托管的多模型 API 网关。基于 [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) v8，保留上游协议适配和账号池，加入中文管理台、模型槽位、路由预览、配额监控和用量归因。

- **网关** 在同一入口接入 OpenAI、Claude、Gemini 等协议。可用稳定的槽位名称切换模型和备用模型。
- **管理台** 在 [admin-ui](admin-ui/) 查看账号状态、配额和路由决策。推理请求直接进入网关，无需经过管理台。
- **用量采集** 由[独立订阅器](admin-ui/collector/)处理。需要历史统计时另行配置。

## 本地启动

在 macOS 或 Linux 上准备 Go 1.26.10+ 和 Python 3.11+。从仓库根目录执行以下命令，首次启动会创建随机密钥，以后跳过初始化步骤。

```sh
go build -o bin/hachimi-gateway ./cmd/server
python3 scripts/init-local.py
HG_SLOTS_FILE="$PWD/.hg-local/model-slots.json" ./bin/hachimi-gateway -local-model -config .hg-local/config.yaml
```

在另一个终端进入同一目录，检查 API 鉴权。初始账号池为空，添加自己的上游账号后才可推理。

```sh
curl -fsS -H "Authorization: Bearer $(cat .hg-local/client-key)" http://127.0.0.1:8317/v1/models
```

使用 Antigravity OAuth 时，请在启动网关前设置自己的 `HG_ANTIGRAVITY_CLIENT_ID` 和 `HG_ANTIGRAVITY_CLIENT_SECRET` 环境变量。公开版不内置这组凭据。

## 启动管理台

```sh
python3 -m venv .venv
.venv/bin/python -m pip install webauthn==3.1.0
export HGE_DATA="$PWD/.hg-local" HGE_DATA_DIR="$PWD/.hg-local"
export HG_MANAGEMENT_KEY_FILE="$PWD/.hg-local/management-key"
.venv/bin/python admin-ui/server.py
```

访问 <http://127.0.0.1:28401>，使用本机 `.hg-local/admin-password` 文件里的密码登录。WebAuthn 用于通行密钥，密码登录可独立使用。管理台会在后台检查价格、插件更新和已配置账号的配额。部分主机监控功能依赖 macOS。

**请勿分享或提交 `.hg-local/`**。该目录含明文密钥、初始密码及账号数据。示例只监听本机，请保持管理接口私有。自定义配置可参考 [完整模板](config.example.yaml)，使用前务必替换示例密钥并核对监听地址。

## 验证

```sh
python3 scripts/smoke-local.py
sh scripts/test-contract.sh
sh scripts/test-channels.sh
(cd admin-ui/collector && go test ./...)
(cd admin-ui && ../.venv/bin/python -m unittest discover)
```

## 来源和许可

这是独立维护的公开源码快照，保留上游 Go 模块路径和 [MIT 许可证](LICENSE)。[上游说明](README_UPSTREAM.md)介绍通用配置。个人部署、账号映射和私有同步服务未随附，示例应用和账号仅供演示。

The gateway is a fork of CLIProxyAPI v8. See the [collector attribution](admin-ui/collector/LICENSE.manager-parser) and Apache ECharts [license](admin-ui/vendor/LICENSE.echarts) and [notice](admin-ui/vendor/NOTICE.echarts) for third-party components.
