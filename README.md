# Trae2API-Hub Plus — 国际版、国内版双区多账号网关中枢（v5/generate 深度重构版）

<p align="center">
  <img src="https://img.shields.io/badge/Release-v1.13.4_(Fork)-2496ED?style=flat-square" alt="Version 1.13.4">
  <img src="https://img.shields.io/badge/Upstream-v1.11.0-64748B?style=flat-square" alt="Upstream v1.11.0">
  <img src="https://img.shields.io/badge/Python-3.11+-blue.svg?style=flat-square" alt="Python">
  <img src="https://img.shields.io/badge/API-OpenAI_Compatible-412991?style=flat-square" alt="OpenAI API">
  <img src="https://img.shields.io/badge/Dual_Realm-CN_%26_Intl-0DBD8B?style=flat-square" alt="Dual Realm">
  <img src="https://img.shields.io/badge/Docker-amd64_%7C_arm64-2496ED?style=flat-square" alt="Docker">
  <img src="https://img.shields.io/badge/License-MIT-green.svg?style=flat-square" alt="License">
  <img src="https://img.shields.io/badge/Zero-Dependency-ff69b4?style=flat-square" alt="Zero Dependency">
</p>

**Trae2API-Hub** 把 Trae **国际版**与**国内版**的原生模型服务封装成标准 **OpenAI 兼容 API**，支持 Chat Completions、Responses（Codex / Claude Code）与 Anthropic Messages。项目提供双区账号池、自动换区、模型目录、流式推理、工具调用，以及一套完整的 Web 监控看板。

> **本 Fork 仓库（[`deancyl/trae2api-hub-plus`](https://github.com/deancyl/trae2api-hub-plus)，v1.12.0 → v1.13.4）基于上游 [`shuishuipingan/trae2api-hub`](https://github.com/shuishuipingan/trae2api-hub) `v1.11.0` 深度重构演进：**
> 重点围绕 **原生纯 HTTP `v5/generate` 引擎（彻底解决账单消耗明细项目/模型空白 + 100% 保留 Codex 工具链 + `Kuka-T` 0x 免费全功能工具调用与零排队直连）、多会话高并发排队等槽与模型级冷却隔离、Codex Desktop 完整接入与倍率目录、零硬编码本机真实指纹防封加固、低风控惰性积分校准、以及 Windows 无黑框桌面快捷方式 + 原生状态栏托盘** 做了系统性改造。详见下方 [🔥 Fork 演进说明（v1.12.0 → v1.13.4）](#-fork-演进说明v1120--v1134架构思路对比与-todo)。
>
> **1.1.5 的核心变化：模型状态更准确。** 官方客户端可用、但网关 raw_chat 未接入的模型标为「仅 App」，不再误显示为「不可用」；同 Key 模型行自动去重。 看板现在直接读取 Trae v2 entitlement 的 usage_summary，并同时展示国内版与国际版账号。 看板检测到新版本后会显示顶部徽标与「一键更新」按钮，点击即可下载、备份、替换并自动重启。
>
> **1.0.0 的基础：国际版不再需要 Trae 桌面版。**  
> 修复了旧版本头导致的 `4015` 和错误鉴权方案导致的 `4023`，国际版现在使用当前客户端版本头 + `Authorization: Bearer <access_token>` 直接调用官方 `llm_raw_chat`。**Docker / Linux 无桌面环境可以直接运行**，不需要启动 Trae、调试端口或 `websocket-client`。

---

## 🖼️ 看板预览

**网关总览** — 双区状态、账号池、调度器与实时请求：

![网关总览](docs/img/dashboard.png)

**模型库** — 双区模型、上下文/最大输出/思考档位、Free / 升级标记：

![模型库](docs/img/models.png)

**API Key 用量** — 按 Key 的 Token 趋势、模型分布、延迟、日配额与最近请求：

![Key 用量](docs/img/key-usage.png)

**设置** — API Key、模型白名单、日配额、自动降级、配置备份：

![设置](docs/img/settings.png)

---

## ✨ 功能矩阵

### 双区与直连

- 🌐 **国际版**：`core-normal.traeapi.us`，直接 HTTP，不依赖桌面版
- 🇨🇳 **国内版**：`api.trae.com.cn`，沿用成熟链路
- 🔁 **自动换区**：按模型归属自动路由，显式 `?realm=` / `X-Realm` 永远优先
- 🧠 **模型目录**：`/v1/models` 使用同区快照和本网关可用性，保持客户端模型 ID 稳定。面板会话可通过 `/models/available` 查看账号实时目录；异常时回落同区快照，目录独有模型仅供诊断。
- 🔒 **升级模型标记**：Claude Opus/Sonnet、GPT-6/GPT-5.5 等返回 `upgrade_required=true`，不会伪装成“风控”

### 账号与稳定性

**支持范围：国内版/国际版个人账号。Trae Enterprise/SaaS 尚未接入**，不是选择 `intl` 即可使用的同一协议；显式企业登录态会在导入、刷新和请求前报 `unsupported_enterprise_account`，不回退个人版主机。详见 [企业版支持说明](docs/ENTERPRISE.md)。

- **浏览器 OAuth 登录**：在「添加账号」选择国内版/国际版，打开官方授权页；支持本机自动回调、远程浏览器粘贴回调、取消与超时处理，详见 [OAuth 登录说明](docs/OAUTH.md)。
- 多账号池、权重、启停、冷却、失败重试与自动轮换
- 双区独立选号，Key 可绑定固定出口
- 会话亲和：同一对话优先固定账号，提升上游 prompt cache 命中
- 额度快照：解析 `notify_usage`，提供 `/quota`、`/v1/quota`
- **额度预警 + 自动降级**：额度耗尽或模型需升级时，自动切到备用模型/出口，响应头 `X-Trae-Degraded`

### API Key 治理

- 多 Key、独立出口、启停、随机生成、掩码展示
- **模型白名单**：`Gemini-*`、`Kimi-*` 等 fnmatch 通配
- **Key 级日配额**：`daily_requests` / `daily_tokens`，0 = 不限制
- 超限 429，模型不匹配 400，均带中文可执行说明
- 按 Key 的用量透视：请求、Token、缓存、平均延迟、模型分布、最近请求

### 协议与客户端

- OpenAI **Chat Completions**：`/v1/chat/completions`
- OpenAI **Responses**：`/v1/responses`（Codex / Claude Code）
- **Anthropic Messages**：`/v1/messages`
- 流式 SSE、`reasoning_content`、工具调用、DSML 回退解析
- 兼容 Cursor、Continue、Cline、Codex、Claude Code、OpenAI SDK 等

### 运维与部署

- 7×24 定时任务：Token 保活、用量刷新、签到、模型探测
- 配置备份 / 恢复：`GET /config/export`、`POST /config/restore`
- 单进程、标准库实现，CN/INTL 推理链路零 pip 依赖
- Docker Compose / GHCR 多架构镜像（amd64 + arm64）
- 玻璃拟态看板：桌面 / 移动端自适应，8 个页签

---

## 🚀 快速开始

### 方式一：本机直接运行（推荐先试）

Windows（**v1.12.1+ 推荐：无黑框统一启动 + 原生系统托盘 + 无插件独立看板**）：

```powershell
# 一键生成桌面快捷方式（可选 -EnableAutoStart 同时加入开机自启）
powershell -ExecutionPolicy Bypass -File .\install-desktop-shortcut.ps1

# 或直接双击 launch-gui.vbs（无黑框后台常驻网关 + 右下角状态栏托盘 + 干净看板窗口）
# 停止服务与托盘：
powershell -ExecutionPolicy Bypass -File .\stop-trae2api-hub.ps1
```

Windows（传统终端启动）：

`§bat
start-trae2api-hub.bat
`§

Linux / macOS：

`§bash
chmod +x start-trae2api-hub.sh
./start-trae2api-hub.sh
`§

- API Base：`http://127.0.0.1:8791/v1`
- 看板：`http://127.0.0.1:8791/`
- 面板默认密码：`admin`（登录后请立即修改）

### 方式二：Docker Compose

`§bash
git clone https://github.com/shuishuipingan/trae2api-hub.git
cd trae2api-hub
docker compose up -d --build
docker compose logs -f
`§

- 端口：`8791`
- 持久化：`./accounts`（凭证 / 设置）、`./usage`（用量流水）
- 首次以 LAN 模式启动会生成随机 API Key，打印在日志：

`§bash
docker compose logs trae2api-hub | grep -i "api key"
`§

### 方式三：GHCR 预构建镜像

`§bash
docker pull ghcr.io/shuishuipingan/trae2api-hub:latest

docker run -d --name trae2api-hub --restart unless-stopped \
  -p 8791:8791 \
  -v $(pwd)/accounts:/app/accounts \
  -v $(pwd)/usage:/app/usage \
  -e TZ=Asia/Shanghai \
  ghcr.io/shuishuipingan/trae2api-hub:latest
`§

- 包页面：[GHCR Packages](https://github.com/shuishuipingan/trae2api-hub/pkgs/container/trae2api-hub)
- 版本记录：[Releases](https://github.com/shuishuipingan/trae2api-hub/releases)

---

## 📡 调用示例

### Chat Completions

`§bash
curl http://127.0.0.1:8791/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -d '{
    "model": "Gemini-3.1-Pro-Preview",
    "messages": [{"role": "user", "content": "用三句话介绍 Trae"}],
    "stream": true
  }'
`§

### OpenAI Python SDK

`§python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8791/v1",
    api_key="YOUR_API_KEY",
)

resp = client.chat.completions.create(
    model="Doubao-1.5-pro",
    messages=[{"role": "user", "content": "你好"}],
)
print(resp.choices[0].message.content)
`§

### 模型列表

`§bash
curl "http://127.0.0.1:8791/v1/models?realm=intl"
curl "http://127.0.0.1:8791/v1/models?realm=cn"
`§

---

## 🔀 Qoder CN 中转（可选）

除 Trae 双区外，网关还可以把 **Qoder CN** 当作第三个上游，与 Trae 并列共用
`/v1/chat/completions`。配置完整凭据后才可用；未配置时不读取桌面登录态、不访问 Qoder 上游。当前仅支持 Chat Completions，不支持 Qoder 的 Responses / Anthropic Messages。

### 模型命名

Qoder 的模型 id 一律带 `qoder/` 前缀。两家都有 GLM-5.3 / Kimi-K3，裸名会选到错的那一家：

| id | 模型 | id | 模型 |
|---|---|---|---|
| `qoder/auto` | Auto | `qoder/gmodel` | GLM-5.3 |
| `qoder/qmodel_latest` | Qwen4-Max-Preview | `qoder/gfmodel` | GLM-5.3-Flash |
| `qoder/qmodel_38max` | Qwen3.8-Max | `qoder/kmodel_latest` | Kimi-K3.1-Pro |
| `qoder/qfmodel` | Qwen3.8-Flash | `qoder/kmodel` | Kimi-K2.8-Preview |
| `qoder/dmodel` | DeepSeek-V4-Pro | `qoder/jmodel` | Step-5-Preview |
| `qoder/dfmodel` | DeepSeek-Flash | `qoder/mmodel` | MiniMax-M3.1-Flash |

**仅接受 `qoder/<key>`**。裸 key / 显示名不选择 Qoder，避免抢占 Trae 路由；以上为示例，实际可用模型以配置账号的 `/v1/models` 目录为准。Qoder 归属 CN：绑定国际出口的 Key 不可调用；既有模型白名单、封禁、日配额与本地上下文预算同样生效。`tool_choice` 仅支持省略或 `auto`，其他取值明确报错。

```bash
curl http://127.0.0.1:8791/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"qoder/gmodel","messages":[{"role":"user","content":"hi"}],"stream":false}'
```

### 凭据

推荐通过以下三个**必填**环境变量配置；任一认证变量存在即使用 env 模式，缺项明确失败，不从个人文件补齐。核心网络协议只用标准库。Windows 桌面导入默认关闭，须显式设置 `QODER_DESKTOP_IMPORT=1`；此可选路径使用 DPAPI，并额外需要 `pycryptodome`（`python -m pip install pycryptodome`），不包含在默认镜像中。

| 变量 | 用途 |
|---|---|
| `QODER_CN_TOKEN` | `dt-` 开头的访问令牌（给了就不读桌面端） |
| `QODER_CN_UID` | 账号 uid |
| `QODER_CN_MACHINE_ID` | 必填机器标识；env 模式不回退个人缓存 |
| `QODER_DESKTOP_IMPORT` | `1` 显式开启 Windows 桌面只读导入；默认关闭 |
| `QODER_CN_DATA_DIR` | 覆盖桌面端数据目录 |
| `QODER_DISABLE` | 设为 `1` 整体关闭 Qoder 通道 |

自检：`python trae_qoder.py`（打印凭据、模型列表，并跑一次对话）。

> 思考型模型（如 `qoder/kmodel_latest`）会先吐大量 `reasoning_content`，
> `max_tokens` 给小了会只拿到思考、`content` 为空。正文在 `message.content`，
> 思考过程在 `message.reasoning_content`。

---

## 🧭 国际版模型与额度

国际版 `/v1/models` 当前目录 10 个，其中 6 个 Free 可用：

| 模型 | 状态 |
|---|---|
| Gemini-3.1-Pro-Preview | ✅ Free |
| Gemini-3-Flash-Preview | ✅ Free |
| Gemini-2.5-Pro | ✅ Free |
| Gemini-2.5-Flash | ✅ Free |
| Kimi-K2-0905 | ✅ Free |
| Grok-4 | ✅ Free |
| Claude-Opus-4.7 | ⬆️ 需升级 |
| Claude-Sonnet-4.6 | ⬆️ 需升级 |
| GPT-5.5 | ⬆️ 需升级 |
| GPT-6-Astra | ⬆️ 需升级 |

官方免费额度用尽时返回 `4008 quota exceeded`，网关统一转成 **HTTP 429** + `Retry-After: 60`，不会冷却账号，也不会伪装成 4015 风控。

`§http
HTTP/1.1 429 Too Many Requests
Retry-After: 60

{
  "error": {
    "type": "quota_exceeded",
    "message": "Trae 免费额度已用尽（4008 quota exceeded）..."
  }
}
`§

查看剩余额度：

`§bash
curl -H "X-Panel-Token: $PANEL_TOKEN" http://127.0.0.1:8791/quota
`§

---

## 🛡️ API Key 配额与模型白名单

设置页「API Key 与出口绑定」每个 Key 支持：

`§json
{
  "name": "Cursor",
  "realm": "intl",
  "models": ["Gemini-*", "Kimi-*"],
  "daily_requests": 200,
  "daily_tokens": 2000000
}
`§

- `models`：大小写不敏感，支持 `*` 通配；空 = 不限制
- `daily_requests`：当日成功请求数；0 = 不限制
- `daily_tokens`：当日成功请求 token；0 = 不限制
- 计数来源：`usage.jsonl`，10 秒缓存，不增加上游调用

---

## 🪂 额度预警与自动降级

设置页可配置：

`§json
{
  "enabled": true,
  "fallback_model": "Doubao-1.5-pro",
  "fallback_realm": "cn",
  "on_quota": true,
  "on_upgrade": true,
  "warn_below": 10
}
`§

触发后自动换模型/出口：

`§http
X-Trae-Degraded: Gemini-3.1-Pro-Preview -> Doubao-1.5-pro (quota)
`§

- 面板顶部显示国际版额度告警
- 账号行显示 `INTL 额度已用尽`
- 自动降级默认关闭，可在设置页显式开启

---

## 💾 配置备份 / 恢复

设置页「配置备份 / 恢复」：

- 一键导出 `settings`（面板密码、API Key、limits、auto_degrade）+ 双区账号凭证
- 恢复前自动写 `accounts/config-backup-<时间>.json`
- 恢复后面板可能需要重新登录

接口：

`§http
GET  /config/export?download=1
POST /config/restore
`§

两者都需要 **面板 token**，不接受普通 API Key。

---

## 🔄 版本检测与一键更新

- 看板加载时强制检查 GitHub 最新 Release；有更新时顶部出现「有新版本 → 一键更新」。
- 设置 → 运行信息也会显示当前版本、最新版本与「一键更新」按钮。
- 点击后自动：下载 release tarball → 安全解压 → 备份到 `update-backups/` → 替换代码 → 重启网关。
- 页面轮询 `/health`，检测到新版本后自动刷新；进度与错误写入 `update.log`。
- 更新过程不会覆盖 `accounts/`、`usage/`、`.git/`、`update-backups/`。

回滚：停止网关，解压最近的 `update-backups/update-*.tar.gz` 覆盖项目目录，再重新启动。

> Docker 部署不支持容器内自更新（重建后文件会丢失）。请使用 `docker compose pull && docker compose up -d`。

## 🐳 Docker 说明

- 镜像内监听 `0.0.0.0:8791`
- 必须挂载 `/app/accounts` 和 `/app/usage`
- `HOST` / `PORT` / `API_KEY` / `TZ` 环境变量可覆盖
- 健康检查：`GET /ping`
- 数据目录 **不要提交到 Git**；`.gitignore` 已排除

---

## 🧱 项目结构

`§text
trae2api-hub/
├── trae_proxy.py          # HTTP 网关、路由、看板 API、SSE
├── trae_client.py         # CN / INTL 上游协议与流式解析
├── trae_accounts.py       # 账号池、凭证、冷却、导出
├── trae_catalog.py        # 双区模型目录与元数据
├── trae_anthropic.py      # Anthropic Messages 适配
├── trae_pricing.py        # 成本估算
├── trae_scheduler.py      # 定时任务
├── trae_tasks.py          # 签到 / 保活 / 刷新
├── dashboard.html         # 看板（8 页签）
├── dashboard-v3.js/.css   # 看板交互与玻璃拟态主题
├── dashboard-charts.js    # 零依赖 Canvas 图表
├── Dockerfile
├── docker-compose.yml
├── docs/img/              # 看板截图
└── .github/workflows/     # 测试 + GHCR 多架构构建
`§

---

## 🧪 自检

`§bash
python _test_trae.py
`§

当前基线：

`§text
PASS=204  FAIL=0  SKIP=0
`§

诊断：

`§bash
python _diag_gateway.py --chat
`§

---

## 🔐 数据与安全

- `accounts/` 内含 token、refresh token、面板密码哈希、API Key；**绝不要提交**
- `usage/` 含请求流水；同样不要提交
- 配置导出文件包含密钥，妥善保管
- 建议生产环境修改默认面板密码、启用 API Key、限制网络入口

---

## 🗺️ Roadmap

### 上游原有 Roadmap
- [x] 国际版直连（无桌面 / Docker）
- [x] 双区账号池 / 自动换区
- [x] 模型目录与升级标记
- [x] 额度预警与自动降级
- [x] API Key 日配额 / 模型白名单
- [x] 按 Key 图形化用量页
- [x] 配置一键备份 / 恢复
- [x] 版本检测与一键自动更新
- [ ] 定时配置备份与保留策略
- [ ] Webhook / 飞书 / Telegram 告警
- [ ] 智能成本-延迟路由
- [ ] 多租户账单与预算

---

## 🔥 Fork 演进说明（v1.12.0 → v1.13.4）：架构思路、对比与 TODO

本分支基于上游 `v1.11.0` 围绕 **原生 `v5/generate` 协议破局、Codex Desktop 深度兼容、低风控防检测、高可靠 Windows 桌面常驻运维** 完成了 10 个连续迭代：

| 版本 | 核心演进内容 |
| :--- | :--- |
| **v1.12.0** | 低风控积分实时感知与 30 分钟活跃号惰性校准；官方接入 Codex Desktop（自动生成带倍率的 `trae2api-hub-catalog.json`）；动态 CN SOLO 模型池发现（24 个模型，补全 `MiniMax-M4` / `GLM-5.4` / `Kimi-K3.1-Pro` / `Qwen4-Max` 等）与全链路倍率展示；清除第三方 UA/旧版本头硬编码并自动读取本机 `product.json` |
| **v1.12.1** | 统一无黑框桌面启动器（纯 ASCII 无 BOM `launch-gui.vbs` / `launch-silent.vbs`）、桌面快捷方式安装器（`install-desktop-shortcut.ps1`）、优雅停服脚本（`stop-trae2api-hub.ps1`）与私有隔离 `--user-data-dir` 独立看板窗口 |
| **v1.12.2** | Windows 原生零依赖系统托盘（`tools/tray/Trae2APIHubTray.cs` + `build_tray.ps1`），内置 Win32 顶级无父消息窗体、`TaskbarCreated` 与电源唤醒重注册、实时状态圆点图标及右键全功能运维菜单 |
| **v1.12.3** | 独立看板窗口追加 `--disable-extensions` 等参数彻底禁止加载浏览器扩展插件；升级 `trae_ui_agent.mjs` 快速诊断 `no_editor` 与官方排队提示透传 |
| **v1.12.4** | `trae_fingerprint.py` 实现零硬编码本机真实身份解密（`storage.json` + `aha/TinyStorage` + `workspaceStorage`），彻底打通 `ahaIpc`（实测 `code=0`）；新增纯 Python 标准库 `trae_cdp_bridge.py`；落地**策略 1 双轨自动分流**与 `not payload.get("tools")` 门禁，100% 保留 Codex 自带 harness；托盘新增一键启动 9335 调试桥接入口 |
| **v1.13.0** | **重大协议跃迁**：新增 `trae_v5_client.py` 全面接入官方原生 **`POST /api/agent/v5/generate`**（`X-Harness: true` + `X-Trae-Request-ID`）纯 HTTP 引擎：① 彻底解决 Trae CN 账单「消耗明细」项目名称空白与模型 `—` 问题；② 通过 `solo_agent_lite` + `capabilities.mcp_tools`（`defer_loading: false`）+ `raw_rules` + LRU `context_id`/`history_id_list`/`tool_results` 会话续接，**100% 保留 Codex Desktop 原生工具链**；③ **纯 HTTP 直连解锁 `Kuka-T`**（`solo_agent`），不再强依赖 9335 桥接；④ 修复 Codex `view_image` 在 `role: "tool"` 返回图片触发 `SOLO images are supported only in user messages` 的问题；保留 `v3/llm_utils_chat` 自动降级与 `TRAE_V5_ENABLED=0` 一键回滚 |
| **v1.13.1** | 修复看板「智能体配置 → 本机客户端」展开「检测依据与配置位置」时因 `overview()` 缺失 `evidence`/`config_paths` 字段导致误显示“未检测到安装痕迹”的原版遗留缺陷；为 `sync_codex_desktop_catalog()` 与 `_apply_codex()` 增加防空模型目录覆写保护，彻底杜绝 Codex Desktop 报 `must contain at least one model` |
| **v1.13.2** | **彻底破局 `Kuka-T` 外部工具调用**：`trae_v5_client.py` 将 `Kuka-T` 切换至 `agent_type: "solo_agent_remote"` 并开放 `capabilities.mcp_tools`，实测 **零排队秒出** 且直接放行 `mcp_codex_*` 原生工具调用；解除 `trae_proxy.py` 对 `Kuka-T` 带 `tools` 请求的硬拦截，**Codex Desktop 现已支持直接选用 `Kuka-T [0x 免费]` 执行完整 `exec_command` / `apply_patch` 工具流** |
| **v1.13.3** | **修复单号池并发/瞬时失败误触发全局 `503 cooling down`**：`trae_accounts.py` 将带 `model` 参数的瞬时错误/限流（`429`、`4011`、`502`/超时等）改为**模型级冷却隔离**（`model_cooldowns[model]`），不再冻结全局 `cooldown_until`（单个模型抖动绝不影响其他模型）；`trae_proxy.py` 将单号池瞬时 5xx/4xx 冷却压至 `3s`（落入自动等待重试窗口内），避免中断 Codex 多轮任务 |
| **v1.13.4** | **彻底支持 Codex 多会话并发**：`trae_accounts.py` 将默认单号并发上限 `TRAE_MAX_INFLIGHT` 从 `2` 提升至 `6`（对齐 Trae CN 官方 `sub_agent_concurrency.limit=5` + 主会话 = `6`，环境变量仍可覆盖）；`trae_proxy.py` 新增饱和等槽机制（`SLOT_WAIT_MAX=15s`，支持 `TRAE_SLOT_WAIT_MAX` 覆盖），当健康账号仅因并发满载无空闲时自动轮询等槽释放，超时返回明确的 `429 busy` 供客户端退避重试，不再 40ms 秒抛误导性的 `503 cooling down` |

### 一、核心变动思路详解

1. **低风控积分刷新机制（零轮询 + 活跃惰性校准）**
   - **设计原因**：官方客户端不会无故高频轮询账单接口，高频定时刷 `/entitlement` 反而容易暴露异常流量。
   - **实现方式**：看板与系统托盘默认只读 `/credits/summary`（纯内存/本地账本汇总，**0 次上游请求**）；新号导入（OAuth / PAT）时同步校准 1 次；正常使用期间仅在 `record_usage()` 记账后且距上次校准 ≥ 30 分钟（`TRAE_CREDIT_CALIBRATE_INTERVAL=1800`）时，才在后台顺带校准 1 次。空闲账号 0 请求。

2. **Codex Desktop 完整接入与动态倍率模型池**
   - **设计原因**：Codex Desktop 依赖 `/v1/responses` 与自由格式 `custom` (`apply_patch`) 工具调用，同时用户需要直观看到每个模型的积分倍率（如 `0x 免费`、`0.78x`）以及哪些模型不支持外部工具。
   - **实现方式**：`trae_proxy.py` 新增 `_sync_dynamic_solo_models()` 与 `POST /models/refresh`，动态合并最新 24 个 CN SOLO 模型并统一输出 `consumption_rate` / `rate_label`；`trae_agents.py` 新增 `build_codex_desktop_catalog()`，接入 Codex 时自动写入 `config.toml`（含 `supports_websockets = false`）并生成带倍率徽章的 `trae2api-hub-catalog.json`，其中 `Kuka-T` 显式标为 `[仅纯对话/9335]` 防止误选。

3. **零硬编码真实身份采集 + 策略 1 双轨自动分流（核心防封架构）**
   - **实测根因**：
     - 底层 `POST /api/agent/v3/llm_utils_chat` 本身是 Trae 无会话辅助接口，协议不含 `project_id`/`workspace_id`，落库时账单必然显示“项目空 / 模型 `—`”；而正式带 `项目名 | 模型名` 的账单由本地 `harness.dll` 经 v5 会话协议族发出。
     - 但 Codex Desktop 的 `apply_patch` / 多轮本地工具流必须由外部 harness 主导，无法塞入 `harness.dll` 的封闭 Agent 循环。
   - **实现方式**：
     - **零硬编码身份**：`trae_fingerprint.read_local_trae_identity()` 复用 `decrypt_icube_blob()` 实时解密本机 `storage.json`、`aha/TinyStorage`、`workspaceStorage` 与 `product.json`，动态获取真实 `user_id`、`token`、`uid_fusion_info`、`device_id`、`machine_id` 与目标 `demo` 项目的 `workspace_id`，彻底替代失效的静态 `aha_packet.json`。
     - **策略 1 双轨自动分流**：
       - **Track 2（主通道：加固版 HTTP SOLO）**：所有常规 SOLO 模型与全部带 `tools`（如 Codex `apply_patch`）的请求一律直走 Track 2，**100% 保留 Codex 自带 harness**；同时对齐真实 `device_id`/`machine_id`/`X-App-Version`，采用确定性 24 位 hex `session_id` 在同任务内复用，并加入单号防突发平滑节流（`TRAE_SOLO_HTTP_MIN_GAP_MS`）。
       - **Track 1（降级 / 独占通道：纯 Python `trae_cdp_bridge.py`）**：基于标准库 WebSocket 直连本机 `9335` 端口，优先走 `ahaIpc`（`create_chat_session` 绑定 `demo` + `send_message`），异常时自动降级 `cdp-dom`。仅在请求无 `tools` 的 `Kuka-T`、HTTP SOLO 返回 `4001` 降级、或显式指定 `X-Trae-Bridge: aha` / `TRAE_BRIDGE_MODE=aha` 时自动切入。

4. **Windows 桌面级无黑框常驻与状态栏托盘**
   - `launch-gui.vbs` / `launch-silent.vbs` 严格纯 ASCII 无 BOM，使用 8.3 短路径与 HTTP `/health` 探活自愈；独立看板窗口使用隔离 `--user-data-dir` 并强制 `--disable-extensions` 杜绝加载第三方插件。
   - `tools/tray/Trae2APIHubTray.cs` 通过系统内置 .NET 4.x `csc.exe` 按需编译至 `.gitignore` 忽略目录 `data/`，无第三方依赖；遵循 Win32 顶级无父消息窗体与 `TaskbarCreated` / 唤醒重注册规范，提供绿/琥珀/红实时状态圆点、双击开看板、启停重启、手动校准积分、刷新模型池、开机自启开关及一键拉起 9335 调试桥接。

---

### 二、原版（v1.11.0）与本 Fork 版（v1.13.4）利弊对比

| 维度 | 原版（v1.11.0） | 本 Fork 版（v1.13.4） |
| :--- | :--- | :--- |
| **跨平台与轻量度** | **优势**：纯 Python 跨平台，Docker/Linux/macOS 开箱即用，代码改动面小 | **取舍**：核心网关依然 100% 跨平台，但新增的托盘伴侣与 VBS 启动器面向 **Windows 桌面端深度定制** |
| **防检测与指纹一致性** | **劣势**：SOLO 头硬编码 `antigravity-cockpit-tools`、`Trae/0.1.61`、`X-App-Version: default`，与本机客户端指纹严重冲突 | **优势**：清除第三方标识，自动同步本机 `product.json` 与 `TinyStorage` / `storage.json` 真实设备指纹，同任务复用 24 位 hex `session_id` 并带并发节流 |
| **Codex Desktop 体验** | **劣势**：仅提供基础 `/v1/responses` 兼容，无倍率目录、未标注 `Kuka-T` 边界，开启 9335 时带 `tools` 请求会被误截胡 | **优势**：一键生成 24 模型带倍率 Codex Catalog，`not payload.get("tools")` 硬门禁 100% 保护 Codex 自带 harness |
| **`ahaIpc` / `Kuka-T` 与账单归因** | **劣势**：`v3/llm_utils_chat` 账单全为空白与 `—`；`Kuka-T` 报 `4001`；`aha_packet.json` 硬编码异主身份必报 `500` | **优势**：默认升级至官方原生纯 HTTP **`v5/generate`**，账单完整显示任务名称、`限免` 与精确模型名，**免开 9335 纯 HTTP 直连 `Kuka-T`**，且 100% 保留 Codex `mcp_tools` + `tool_results` 工具链 |
| **积分刷新与模型池** | **劣势**：缺少活跃惰性校准策略；CN 快照停留在 20 模型，缺失 `MiniMax-M4` 且未透出倍率 | **优势**：零上游本地汇总 + 30 分钟活跃惰性校准；完整覆盖 24 个 CN SOLO 模型并在 API/看板/Codex 全链路展示倍率 |
| **桌面常驻与运维体验** | **劣势**：批处理启动留有黑框终端，浏览器易加载个人插件，无状态栏快捷入口 | **优势**：零黑框静默常驻 + 原生系统托盘一键运维 + 无插件独立看板窗口 |

---

### 三、致敬上游，但这些槽点实在不吐不快（极客踩坑实录）

> 先说一句 **Respect**：上游 `shuishuipingan/trae2api-hub` 用纯 Python 零第三方依赖把国际/国内双区网关、看板、多协议适配（Chat / Responses / Messages）全搓了出来，骨架非常干净，绝对是社区神作。
>
> 但正因为我们拿它当 **主力 Codex Desktop 生产力底座** 高强度实测了一整晚，也踩出了原版 v1.11.0 里一堆让人血压飙升又忍不住笑出声的“极客名场面”。以下全部附实测证据，绝不口嗨：

1. **防封伪装界的“自爆卡车”**
   原版 `trae_proxy.py` 在 SOLO 请求头里堂而皇之写死 `User-Agent: Trae/0.1.61 antigravity-cockpit-tools`、`X-Ide-Version: 0.1.61`、`X-App-Version: default` 与 `X-Device-Brand: 83DG`。好家伙，本机开着最新版 Trae CN，隔壁发着上古 0.1.61 版本还自带第三方工具大名——这哪是伪装客户端，这是拿着大喇叭在风控服务器门口喊“快来查我”。
2. **把作者自己的“身份证”硬编码传上了 GitHub**
   原版 `tools/aha_packet.json` 直接写死了某台神秘开发机的 `user_id`、`device_id`、`machine_id`、`workspace_id`，还顺手漏掉了 `uid_fusion_info`。结果任何路人拉下代码一跑 `ahaIpc.connect("ai-agent")`，`harness.dll` 看一眼身份不符当场回敬 `500: request identity processing failed`；更绝的是，没找到输入框时脚本还能原地死等整整 60 秒才超时，主打一个“只要我等得够久，DOM 总会自己长出来”。
3. **`v3/llm_utils_chat` 的“幽灵账单”与 `session_id` 失踪案**
   原版死磕无会话辅助接口 `v3/llm_utils_chat`，打出来的官方消耗明细清一色 **项目名空白、模型栏一条孤零零的 `—`**，在账单列表里鹤立鸡群；而且 `_solo_body()` 压根没塞 `session_id`，一叫 `MiniMax-M4` 上游秒甩 `solo error 2001: missing new user promo request identity`。最后我们直接拆了 `harness.dll` 协议、纯 HTTP 切进原生 `v5/generate` 才把账单和 `Kuka-T` 彻底救活。
4. **开启 9335 桥接直接把 Codex 工具链“一锅端”**
   原版 `TRAE_BRIDGE_MODE=auto` 时路由只看 9335 开没开，压根不管请求里有没有 `payload.get("tools")`。于是 Codex Desktop 辛辛苦苦拼好的 `apply_patch` / `exec_command` 工具请求，被它一把塞进了纯文本 UI 桥接里，Codex 自己的 harness 直接原地蒸发。
5. **看板里的“薛定谔客户端探测”**
   打开看板「智能体配置 → 本机客户端」，卡片右上角赫然挂着绿色徽章 **「已检测到」**；满怀期待点开「检测依据与配置位置」，里面冷冰冰甩出一行：**「未检测到安装痕迹；不执行程序，不读取凭据。」**——翻源码一看，`overview()` 只算了布尔值，压根没把 `evidence` 和 `config_paths` 返回给前端。主打一个“我知道你装了，但我偏不说在哪”。
6. **“一人咳嗽，全村封控”的全局连坐冷却 + 40ms 秒拒并发闸门**
   - 原本单账号池里只要某个冷门模型偶发一个 `502` 或 `429`，`note_error()` 反手就把整个账号的全局 `cooldown_until` 锁死，哪怕你想切去别的健康模型也吃 `503 cooling down`；
   - 更离谱的是默认 `TRAE_MAX_INFLIGHT = 2` 且没有任何等槽排队：Codex 里刚并发开到第 3 个会话，网关连 1 秒都不肯等，**39ms 当场秒抛 `503: all are disabled, cooling down, or expired`**——看报错还以为账号挂了，查完日志才发现账号好好的，纯粹是门卫只放俩人进门还不让排队。
7. **停留在过去的模型快照 + Windows 黑框全家桶**
   CN 快照停留在 20 个模型，新出的 `MiniMax-M4`、`GLM-5.4` 查无此人，所有模型也不标积分倍率（用户全凭盲猜哪个 0x 免费）；Windows 下只给个 `.bat` 黑框窗口，开个看板还顺手把你个人 Edge 里的几十个浏览器扩展全加载一遍。

> 以上 7 条槽点，现已在 **v1.12.0 → v1.13.4** 逐一连根拔起（全部附离线回归与真机实测验证）。欢迎同样爱折腾的极客提 Issue / PR 一起把这台“零依赖引擎”打磨到极致。

---

### 四、我们的后续 TODO

- [x] **原生 `v5/generate` 纯 HTTP 引擎与账单完整归因**（v1.13.0 已完成：解决账单项目/模型空白、100% 保留 Codex 工具链、纯 HTTP 解锁 `Kuka-T`）
- [x] **Codex `view_image` 工具返回图片兼容**（v1.13.0 已完成：`role: "tool"` 内图片自动提升至尾部 `user` 消息）
- [ ] **V5 原生内联图片上传支持**：接入 Trae CN 图片上传接口获取 `image_id`，让含内联图片的请求也直接走 `v5/generate` 而无需回退 `v3`
- [ ] **看板可观测性增强**：在 `usage.jsonl` 与看板「统计 / 最近请求」中显式展示 `transport`（`v5_generate` / `v3_solo` / `aha_ipc` / `http_raw`）分布与 KV Cache 命中率
- [ ] **多账号隔离与主/小号分流策略**：在看板「账号」与「路由编排」中支持为账号打标签，按任务类型自动分流
- [ ] **跨平台托盘与文档补全**：为 macOS / Linux 桌面用户提供可选的轻量状态栏伴侣脚本，并持续同步上游 `shuishuipingan/trae2api-hub` 的安全补丁与新模型适配


---

## Agent 通道（SOLO，1.4.3）

CN 的 SOLO/Agent 模型通过纯 HTTP 通道执行：

    POST https://trae-api-cn.mchost.guru/api/agent/v3/llm_utils_chat
    function = solo_agent_remote  # Seed-Code (Doubao-Seed-Code), Qwen3.8-Flash (qwen3.8-flash)
    function = solo_work_lite     # 其余已接入的 SOLO 模型

这条通道只需要：

    Authorization: Cloud-IDE-JWT <accessToken>
    X-Cloudide-Token / X-Ide-Token / X-Uid
    X-Machine-Id / X-Device-Id

不需要 SQLCipher、不需要 AHA、不需要本机 Trae CN 进程。

### 已接入

    /v1/chat/completions  -> 自动识别 20 个 SOLO 模型
    /v1/responses         -> 同一批国内版模型，支持 JSON 回复和流式 SSE
    /v1/agent/chat        -> 显式 Agent 入口

三个入口均支持上述两个 Agent 专有模型的目录别名，也接受这些名称加 `-solo` 后缀。

Codex 的自定义提供商可将 `base_url` 指向网关的 `/v1`，使用 `wire_api = "responses"` 和 `supports_websockets = false`。流式请求会逐段返回正文。函数工具和自由格式工具由客户端执行，工具结果使用同一个 `call_id` 回传。多轮请求需要把历史放在 `input` 中。

支持视觉的 SOLO 模型可在 `user` 消息中接收 `image_url`，其中 `image_url.url`
必须是 `data:image/png;base64,...` 等内联图片（PNG、JPEG、WebP 或 GIF）。
默认按 Base64 解码后的字节数计限：单图 5 MiB、整次请求 10 MiB（含历史消息中的图片）。图片过大时可以在发送端压缩或移除旧图；自管网关也可以在启动前通过环境变量调整：

```dotenv
TRAE_SOLO_MAX_IMAGE_BYTES=10485760
TRAE_SOLO_MAX_TOTAL_IMAGE_BYTES=25165824
```

上例分别设为 10 MiB 和 24 MiB。两个配置均须为正整数字节数，单图上限不能大于请求合计上限。使用本仓库 Compose 时，可把配置写入同目录的 `.env`，然后执行 `docker compose up -d --build trae2api-hub`。自定义 Compose 文件需在服务的 `environment` 中显式传入配置。JSON 请求体另受 `TRAE_MAX_PAYLOAD_BYTES` 限制（默认 50 MiB，按编码后大小，Base64 约增加三分之一）；提高网关上限不会改变上游模型的图片限制。SOLO 不接收远程图片 URL；这些请求会返回 400，而非静默丢图。

示例：

    curl -X POST http://127.0.0.1:8791/v1/chat/completions \
      -H "Content-Type: application/json" \
      -d "{\"model\":\"deepseek-v4.1-flash\",\"messages\":[{\"role\":\"user\",\"content\":\"只回答好\"}]}"

### 跨设备 / 跨账号

每个账号需要自己有效的 accessToken，以及该账号登录设备的：

    machine_id
    device_id

网关优先从账号 extra 的 machine_id/device_id 读取，其次读环境变量：

    TRAE_DEVICE_ID
    TRAE_MACHINE_ID

因此换设备时把该设备的 device_id/machine_id 写进账号或环境变量即可；换账号时导入该账号自己的 accessToken。不会再依赖本机 App 或 SQLCipher。

### 兼容层

旧的 UI/AHA 桥还保留在 tools/trae_ui_agent.mjs，只有在设置：

    TRAE_AGENT_UI_FALLBACK=1

且本机 Trae CN 以 CDP 9335 启动时才作为 fallback 使用。

### 边界

没有有效 CN accessToken，或 device_id/machine_id 与该账号设备不匹配时，SOLO 通道会被上游拒绝。这不是无账号方案。

---

## 📄 License

[MIT](LICENSE)

> Trae 是其所属公司的商标。本项目为个人学习与自托管网关实践，与官方无隶属关系；请遵守你所在地法律及官方服务条款，仅使用你拥有合法访问权的账号。
