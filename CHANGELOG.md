## [1.16.3] - 2026-12-25

### 修复与同步：对齐 Trae CN `3.4.44` 客户端 `version_code`、补齐 `activity_discount.data.off_peak` 峰谷时段解析与同步 CN 模型目录快照

**白话总结**：
1. **Trae CN 升级 `3.4.44` 后，三处客户端版本号彻底对齐**：之前 `trae_accounts.REALMS["cn"]` 在导入时拿了热更新后的 `ua`（`Trae CN/3.4.44`），却仍卡在旧静态 `version_code`（`20261216`），且运行期热更新漏同步它。现在启动与 60 秒热更新都会让 `trae_client`、`trae_accounts`、`trae_proxy` 三端严格保持一致（`Trae CN/3.4.44` / `20261223`）。
2. **国内版峰谷 5 折时段终于能准确识别和高亮了**：补齐 Trae CN 新版 `features.activity_discount.data.off_peak`（含多段 `time_windows`）解析。`DeepSeek-V4-Pro`（每日 `22:00-08:00`）、`DeepSeek-V4.1-Flash` / `1214`（工作日 `18:00-09:00` 与 `12:00-14:00`，周末全天）在 `/v1/models` 和看板上都会准确给出峰/谷价与当前是否低谷中；而 `Seed-2.2-Turbo` 这类常驻会员折扣不会被误标成定时低谷。
3. **同步 Trae CN `3.4.44` 模型目录快照并记录兼容性实测**：单独提交已核对脱敏的 `trae_catalog_cn.json`（新增 `kimi-k3.2-flash` `1M`/`0.13x`/多模态，`doubao-seed-2.2-turbo` 升至 `1M`/`128K`/`max_mode: true`）；实网确认 `3.4.44` 下主通道 `v5/generate`、`v3/create_agent_task`、TOS 3 步传图与超 1M 历史发图全通，旧接口 `v3/llm_utils_chat` 仍持续返回 `403 / 4011`。

**技术细节**：
1. **`trae_accounts.py` & `trae_proxy.py`（CN 客户端元数据三端对齐）**：
   - `trae_accounts.py` 启动时将 `REALMS["cn"]["version_code"]` 改为优先读取 `_CLIENT_REALMS["cn"].get("version_code")`，仅在缺失时回退 `_DEFAULT_VERSION_CODE`。
   - `trae_proxy.py` 的 `_sync_cn_realm_meta()` 在更新 `TRAE_REALMS["cn"]` 的同时同步更新 `trae_accounts.REALMS["cn"]`，覆盖运行期热更新路径。
2. **`trae_proxy.py` & `dashboard.html`（`activity_discount.data.off_peak` 完整解析）**：
   - 新增 `_tz_offset_hours()`、`_fmt_minute_hhmm()`、`off_peak_active_now_windows()`（纯标准库实现，支持 `weekdays` 1–7 与 `[start_minute, end_minute)` 左闭右开判断，无 `tzdata` 依赖，默认 UTC+8 / `Asia/Shanghai`）以及 `_summarize_off_peak_windows()`（自动合并跨午夜段并输出可读描述）。
   - `model_entry()` 在 `promotion` 为空且 `activity_discount.enable` 为真、`data.off_peak` 为 dict 时提取 `price_factor_peak` / `price_factor_valley`、`discount_factor`（`discount / 100`）、`time_windows`、`badge`、`description` 与 `off_peak_active_now`；仅含 `member`/`subsidy` 的常驻折扣不输出 `off_peak`。
   - `dashboard.html` 在 `promo.time_windows` 存在时按 `weekdays` + 分钟区间精确复算 `activeNow`，兼容旧版 `window_start`/`window_end` 逻辑。
3. **`trae_catalog_cn.json`（独立提交）**：
   - 与 Trae CN `3.4.44` `state.vscdb` 逐项核对一致（38 个模型、9 个非空分组，新增 `[]`、缺失 `[]`、字段差异 `0`），敏感扫描零命中。
4. **测试与版本同步**：
   - `trae_proxy.py` `VERSION` 与 `test_issue_solo_groups.py` 版本断言同步升至 `1.16.3`。
   - `test_cn_meta_refresh.py` 备份/恢复 `trae_accounts.REALMS["cn"]`，新增导入对齐与热更新三端同步断言。
   - 新增 `test_off_peak_discount.py`（4 项用例：跨午夜每日窗口、工作日多段 + 周末全天、纯会员折扣不误标、旧版 `promotion` 兼容）。

**实测验证结果**：
- **Trae CN `3.4.44` 实网兼容性复验**：
  - `v3/llm_utils_chat`（合法 Go schema）→ 仍返回 `HTTP 403 {"code":4011,"message":"access_rejected [U002]"}`。
  - `v5/generate`：`deepseek-v4.1-flash-1214` / `kimi-k3.2-flash` / `doubao-seed-2.2-turbo` / `Kuka-T` / `Doubao-Seed-2.1-Pro` / `minimax-m2.7` / `qwen-3.6-plus` / `qwen-3.7-plus` 全部正常返回。
  - TOS 3 步传图 + `v3/create_agent_task` 多轮看图与记忆（4 轮：`5044 → 5871 → 6713 → 6868`，零 `4000105`）及 `kimi-k3.2-flash` / `doubao-seed-2.2-turbo` / `v5` 原生看图全部正常；本地 `/v1/responses` 超 1M 历史（`raw_est=1,083,638`）发图 **HTTP 200**（`2859ms`）、工具调用 **HTTP 200**（`3062ms`）。
- **自动化回归**：`test_cn_meta_refresh` + `test_off_peak_discount` **19/19 PASS**；`test_issue_solo_groups` **27/27 PASS**；`_test_trae.py` **253/253 PASS**；`node --check dashboard-v3.js` / `test_issue_dashboard.js`（55 passed）/ `test_oauth_dashboard.js`（29 passed）/ `dashboard.html` 3 个内联 `<script>` 全通过。
- **线上探针**：三端 `REALMS['cn']` 均为 `Trae CN/3.4.44 20261223`；`/v1/models` 正确输出 `DeepSeek-V4-Pro`（`22:00-08:00`）、`DeepSeek-V4.1-Flash`/`1214`（`工作日 18:00-09:00、12:00-14:00；周末全天`）的 `5折低谷` 元数据；`GET /health` → **HTTP 200**，未登录 `GET /diagnostics/drift` → **HTTP 401**。

## [1.16.2] - 2026-12-25

### 根治修复：超长会话发图不再误报本地上下文超限（`> 1,000,000`），并修复图片回退校验顺序、多格式解析与单测账单隔离

**白话总结**：
1. **彻底解决长会话发截图被本地秒拒 `HTTP 400`（`Configured local context budget exceeded`）**：`v1.16.0` 接入官方 TOS 图片上传后，前置判断是否走托管增量通道的函数仍沿用旧逻辑（看到图片就按“未压缩全量历史”预检），导致 400+ 条消息的老会话一发 229KB 截图就在本地直接被算成 `1,127,078 > 1,000,000` 秒拒。现在只要开启原生传图且图片是可解码 `data:image/*`，就正常放行进托管通道（实际出站估算仅约 `10K`–`36K` token）。
2. **修复兜底回退顺序与图片格式漏识别**：即使遇到 `v5`/`v3_agent` 或 TOS 上传临时失败需要回退 `v3/llm_utils_chat`，现在也统一改为“先压缩历史、再校验预算”，不再被未压缩历史提前误杀，也不会漏过压缩后仍超限的请求；同时补齐带参数 data-URI（如 `;charset=utf-8;base64,`）、Anthropic `source.base64` 与裸 `mime_type + data` 图片形态解析。
3. **顺手堵住单测污染真实账单的漏洞**：修复 `test_channel_cooldown.py` 漏隔离 `USAGE_DIR` 的问题，杜绝跑单测时往真实 `usage/usage.jsonl` 写入假报错行。

**技术细节**：
1. **`trae_v5_client.py`**：
   - 新增 `can_upload_active_turn_images(payload)`：仅当 `v5_image_upload_enabled()` 为真且活跃轮次全部图片均为可解码 `data:image/*` URI 时返回 `True`（外链 `https://...` 图片仍返回 `False` 走原预检）。
   - 放宽 `_DATA_URI_IMG_RE` 支持可选 MIME 参数（如 `;charset=utf-8`）及大小写不敏感匹配（`re.S | re.I`）。
   - `_extract_image_url_from_part()` 对齐 `trae_proxy._flatten_content()`，补齐 Anthropic `source.type == "base64"`（`media_type` / `mime_type` + `data`）与裸 `mimeType` / `mime_type` + `data` 形态，确保 `payload_has_active_turn_images()`、`can_upload_active_turn_images()` 与 `_extract_active_turn_image_urls()` 口径一致。
2. **`trae_proxy.py`**：
   - `VERSION` 升至 `1.16.2`。
   - `_solo_uses_managed_context(payload)` 改为仅在 `payload_has_active_turn_images(payload) and not can_upload_active_turn_images(payload)` 时返回 `False`；真实出站增量体仍由 `_check_outbound_context()` 严格把关。
   - `_open_solo_upstream()` 在回退 `v3/llm_utils_chat` 时修正校验顺序：无活跃图片保持 raw 预算预检；含活跃图片时统一先执行 `_compact_solo_active_image_payload()`，再对实际出站的压缩体调用 `_enforce_solo_context()`。
3. **测试更新与隔离**：
   - `test_v5_client.py`：原 `test_solo_v5_active_turn_images_enforces_raw_budget_before_pool_pick` 显式固定 `TRAE_V5_IMAGE_UPLOAD="0"`；新增 data-URI 放行托管通道、外链图片仍预拦 400、TOS 上传失败先压缩后验预算、`v5`/`v3_agent` 502 回退先压缩后验预算以及压缩后仍超限返回 400 等 5 项回归测试。
   - `test_v5_image_upload.py`：新增 `can_upload_active_turn_images` 矩阵及 `;charset=utf-8` / Anthropic `source.base64` / 裸 `data` 形态测试。
   - `test_channel_cooldown.py`：补齐 `mock.patch.object(P, "USAGE_DIR", td)`，防止 `_persist_usage()` 按 `USAGE_DIR` 拼接路径写入真实 `usage/usage.jsonl`。
   - `test_issue_solo_groups.py`：版本断言同步至 `1.16.2`。

**实测验证结果**：
- **真机多轮 `v3/create_agent_task` 传图探测**（`billing_title` 锁定 `root_title`）：T1 纯文本建题 → `收到。`（`pt=5090`）；T2 `user_followup` + `image_id`（红/蓝图）→ 准确识别左红右蓝（`pt=5968`）；T3 `fresh`（`tool` `view_image`）+ `image_id` + `missing_history=True`（绿/黄图）→ 准确识别左绿右黄（`pt=5861`）。
- **本地网关端到端超 1M 历史发图实测**：构造 `RAW_ESTIMATE_TOKENS = 1,144,372`（> `1,000,000`）的长历史 + 活跃 `input_image` 直打 `POST http://127.0.0.1:8791/v1/responses` → **HTTP 200**（`3577ms`），准确回复 `这张图片的左半边是红色，右半边是蓝色。`，`usage.jsonl` 记录 `engine: "v3"`、`prompt_tokens: 35992`。
- **自动化回归**：`test_v5_client` / `test_v5_image_upload` / `test_channel_cooldown` **124/124 PASS**，`test_context_estimate_images` / `test_issue_solo_images` / `test_issue_solo_groups` / `test_session_affinity` / `test_epoch_agents_pin` / `test_protocol_drift` / `test_issue_empty_cooldown` **76/76 PASS**，`_test_trae.py` **253/253 PASS**，`scripts/check_clean_checkout.py` **PASS**。

## [1.16.1] - 2026-12-24

### 根治修复：Trae CN `v3/create_agent_task` 同一项目会话全程归并进唯一 `session_id`（告别 3 轮拆行与 `apply_patch` 误作标题），并清理双层 `session_key`

**白话总结**：
1. **彻底解决同一项目在 Trae CN 积分统计里被拆成十几行的问题**：通过逆向本机 Trae CN 桌面端（`harness.dll`）并实网压测确认，之前触发 `4000105`（missing history count exceeded）的真正原因不是服务端限死 3 轮，而是请求没回传上一轮 SSE `event:history` 下发的 `history_data`。补齐增量 `missing_history` 回传后，同一个 Codex 会话全程复用唯一 1 个确定性 `session_id`，不再每 3 轮强制拆行。
2. **彻底消除 `apply_patch {"input"` 变成项目名称**：所有请求统一固定使用真实任务目标 `root_title` 作为 `user_input` 首行标题，内部工具（如 `ExperienceRecall`）自动续跳也复用原 `session_id`，普通报错/空响应不再提前销毁 `session_id`。
3. **顺手修复 `open_upstream()` 双层 `session_key` 包装**：已由 `Handler._scoped_session_key()` 隔离过的会话键不再被重复包裹一层 `session_scope`，键结构更清晰且保持跨 API Key 严格隔离。

**技术细节**：
1. **`trae_v5_client.py`**：
   - 取消默认 3 轮强制轮换：`_v3_session_group_max_turns()` 默认返回 `0`（不限制；显式设置 `TRAE_V3_SESSION_GROUP_MAX_TURNS>0` 时仍可按上限轮换），`_alloc_v3_session_id()` 默认分配确定性 `_deterministic_oid(cache_key)`。
   - 新增 `_V3_LAST_HISTORY_DATA`（最多 `256` 个会话、单会话上限 `512 KB`）、`_get_v3_missing_history()` 与 `_set_v3_missing_history()`：在 `iter_v3_agent_deltas()` 中收集本轮 `event:history` 下发的 `history_data` 对象，并于正常结束时原子缓存；`build_v3_agent_request()` 的 `user_followup` 与 `fresh` 分支均自动附带上一轮增量 `missing_history`。
   - `billing_title` 统一固定为真实任务目标 `root_title`；`_open_v3_agent_internal_continuation()` 复用原 `conversation_id` / `session_id` 并透传 `missing_history`。
   - 故障边界收敛：普通错误、`only_loaders` 与空响应仅失效 `store` 中的 `history_id_list`，保留同一 `session_id`；若网关重启丢失内存 `missing_history` 后真实命中 `4000105` 且尚未输出内容，通过 `_make_rotate_retry_fn()`（覆盖标准、`mode_type=2` 回退与 `agent_type` 翻转分支）自动轮换 `session_id` 透明重试 1 次。
2. **`trae_proxy.py`**：
   - `VERSION` 升至 `1.16.1`。
   - `_check_outbound_context()` 在调用 `_enforce_solo_context()` 前剔除 `missing_history` 同步元数据，避免重复计入本地上下文 token 估算。
   - `open_upstream()` 在 `session_key` 已是 `(session_scope, raw)` 二元组时不再重复包裹 `session_scope`（范围不一致时仍强制重新隔离）。
3. **测试更新**：
   - `test_v5_client.py`：将原“3 轮轮换”测试更新为“同 `session_id` + 增量 `missing_history` + 固定 `root_title`”契约，新增 `4000105` 透明轮换重试与内部续跳复用 `session_id` 断言。
   - `test_session_affinity.py`：新增 `test_prescoped_session_key_is_not_double_wrapped`。
   - `test_issue_solo_groups.py`：版本断言同步至 `1.16.1`。

**实测验证结果**：
- **上游协议压测**：纯多轮 `user_followup` + 增量 `missing_history` **12/12 PASS**（零 `4000105`，第 12 轮仍精准回忆第 1 轮口令，商业账单 `cache_read_token` 命中率 **96.7%**，`66944/69238`，消耗 `0.33` 积分）；无状态带 MCP 工具调用 **8/8 PASS**（零 `4000105`，命中率 **94.9%**，`117376/123735`，消耗 `6.26` 积分）。
- **端到端网关实测**：通过本地 `/v1/responses` 连发 6 轮带 `function_call_output` 的 `DeepSeek-V4.1-Flash-1214` 请求 → **6/6 HTTP 200**，Trae 官方 `get_session_usage` 确认全部归并至同一 `session_id`，`input_token = 31458`（精确等于 6 轮之和 `5128+5184+5225+5266+5307+5348`），`cache_read_token = 28800`（命中率 **91.6%**，消耗 `0.58` 积分）。
- **自动化回归**：`unittest`（`test_v5_client` / `test_session_affinity` / `test_v5_image_upload` / `test_epoch_agents_pin` / `test_context_estimate_images` / `test_channel_cooldown` / `test_issue_solo_groups` / `test_issue_solo_images` / `test_issue_empty_cooldown` / `test_protocol_drift`）全绿，`_test_trae.py` **253/253 PASS**，`test_issue_solo.py` **52/52 PASS**。

## [1.16.0] - 2026-12-23

### 新特性与根治：接入 Trae CN 3.4.42 官方三步 TOS 图片上传，`v5/generate` 与 `v3/create_agent_task` 原生看图彻底摆脱 `v3/llm_utils_chat` `4011` 限流

**白话总结**：
1. **彻底根治 Codex 看图（`view_image` / `excel_screen_capture`）必撞 `429 / 4011` 的问题**：从 Trae CN 3.4.42 桌面端逆向并实网验证了官方新版传图协议——不再把 base64 图片塞进已经持续限流的旧接口 `v3/llm_utils_chat`，而是先通过官方 3 步接口把图片传到 Trae 图片存储拿回 `image_id`，再直接随主通道（`v5/generate` 或 `v3/create_agent_task`）发给模型。
2. **原生支持工具调用 + 看图同回合闭环 & 重复图秒命中缓存**：实测 `DeepSeek-V4.1-Flash-1214`、`DeepSeek-V4.1-Flash`、`Kuka-T` 均能准确识别图片颜色与触发 MCP 工具调用；按 `(uid, sha256)` 做内存 LRU 缓存（TTL 1 小时），同一张截图重试或续聊不会重复上传。
3. **保留安全回退与一键开关**：如遇非 data-URI 外链图片或上传失败，自动降级至原有 `v3/llm_utils_chat` 路径；可通过环境变量 `TRAE_V5_IMAGE_UPLOAD=0` 一键回滚旧行为。

**技术细节**：
1. **`trae_v5_client.py`**（零第三方依赖，纯 Python 标准库实现）：
   - 新增 `RESOURCE_UPLOAD_URL`（`https://trae-api-cn.mchost.guru/api/ide/v1/get_resource_upload_url`）、`RESOURCE_COMMIT_URL`（`https://trae-api-cn.mchost.guru/api/ide/v1/commit_resource_upload_result`）与 `v5_image_upload_enabled()`（默认开启，`TRAE_V5_IMAGE_UPLOAD=0` 关闭）。
   - 新增 `_parse_image_dimensions()`（纯 stdlib 解析 PNG / GIF / WebP / JPEG 宽高，兜底 `(0, 0)`）、`_decode_data_uri_image()`、`_extract_active_turn_image_urls()`（对齐 `payload_has_active_turn_images()`，跳过尾部 `system`/`developer` 提示）。
   - 新增 `upload_image_resource()`（官方 3 步流程：`get_resource_upload_url` → `PUT` 携带 `Authorization` / `Content-CRC32` / `Content-Type` → 含 `session_key` 时 `commit_resource_upload_result`，优先返回 `override_resource_id or store_uri`，带 256 条 / 3600s `(uid, sha256)` 内存 LRU 缓存）与 `upload_active_turn_images()`（按 SHA-256 批次去重）。
   - `build_v5_request()` / `open_v5_chat()` 与 `build_v3_agent_request()` / `open_v3_agent_chat()` 新增可选参数 `active_image_ids=None` 并贯穿全部重试分支：在 `input.user_message.messages` / `user_input.messages` 文本前前置 `{"type": "image", "image_id": ...}`；`build_v5_request()` 在带 `active_image_ids` 时跳过纯文本 `tool_results` 分支改走 `fresh`，避免工具返回的图片被静默丢弃。
2. **`trae_proxy.py`**：
   - `VERSION` 升至 `1.16.0`。
   - `_open_solo_upstream()` 在当前回合含内联图片且开启 `TRAE_V5_IMAGE_UPLOAD` 时优先上传拿到 `active_image_ids` 并保持 `use_v5=True` 走 `v5/generate` / `v3/create_agent_task`；上传失败则记 `WARN` 并平滑回退 `v3/llm_utils_chat`。
3. **`test_v5_image_upload.py` / `test_channel_cooldown.py` / `test_issue_solo_groups.py`**：
   - 新增 6 项 TDD 回归单测（尺寸解析、data-URI 解码、3 步上传与 SHA-256 缓存、工具批去重、前置 `image_id` 与强制 `fresh`、旧通道冷却期间绕过成功与失败回退）。
   - `test_channel_cooldown.py` 中 3 项旧通道回退单测显式固定 `TRAE_V5_IMAGE_UPLOAD=0`；`test_issue_solo_groups.py` 版本断言同步至 `1.16.0`。

**实测验证结果**：
- **官方接口实网探针（Codex 空闲期间）**：
  - `get_resource_upload_url` → `PUT` → `commit_resource_upload_result` → `get_resource_url` 全链路 **HTTP 200**。
  - `v5/generate` + `image_id`：`deepseek-v4.1-flash` (`2375ms`) → `左半部分是绿色，右半部分是蓝色。`；`deepseek-v4.1-flash-1214` (`1858ms`) → `左半边是亮黄色，右半边是品红色（洋红/亮紫粉）。`
  - `v3/create_agent_task` + `image_id`：`deepseek-v4.1-flash-1214` (`1718ms`) → `左半边是青色（cyan），右半边是橙色（orange）。`；带 MCP 工具 (`3813ms`) → 正确发起 `run_mcp {"args":{"left":"#00FFFF","right":"#FFA500"}}`；`Kuka-T` → `左边是红色，右边是蓝色。`
- **端到端网关实测（模拟 Codex Desktop `/v1/responses` + `view_image`）**：
  - `POST http://127.0.0.1:8791/v1/responses`（`DeepSeek-V4.1-Flash-1214` + `function_call_output` 内联紫/绿 PNG + `tools`）→ **HTTP 200**（`3282ms`），回复 `左半是紫色，右半是亮绿色。`，`usage.jsonl` 确认 `engine: "v3"`（完全绕过 `v3_llm_utils`）。
- **自动化回归**：
  - `py -3 -m unittest test_v5_image_upload test_epoch_agents_pin test_context_estimate_images test_channel_cooldown test_v5_client test_issue_solo_groups test_issue_solo_images test_issue_empty_cooldown test_protocol_drift`：**188/188 PASS**（`29.796s`）
  - `py -3 _test_trae.py`：**253/253 PASS**（`1.1s`）
  - `py -3 test_issue_solo.py`：**52/52 PASS**
- **实机重启探针**：`GET http://127.0.0.1:8791/health` → **HTTP 200**（`version="1.16.0"`, `accounts=1`, `accounts_ready=1`）；未登录 `GET /diagnostics/drift` → **HTTP 401**

## [1.15.5] - 2026-12-23

### 修复：epoch 压缩时永久置顶保留 `AGENTS.md` / `<INSTRUCTIONS>`，解决长会话丢失 `:codex-file-citation` 等全局规范

**白话总结**：
1. **查清为什么 `01a2a1f1`（上海退休年龄测算表）已生成 `.xlsx` 却仍输出不可点击的 `computer:///`**：会话开头 `L9` 确实注入了全局 `AGENTS.md`，模型在压缩前（`L143`）也明确记得要使用 `:codex-file-citation` 卡片；但在 `16:39:20` 触发 `v3/create_agent_task` 的 epoch 压缩后（`prompt_tokens` `73,909 → 55,185`），网关把 `# AGENTS.md instructions` 当作 boilerplate 过滤掉了，导致模型收尾时丢失规则退回训练默认协议。
2. **修复后不再“压缩一次就忘规矩”**：在 epoch 压缩跳转 `anchor` 后，`_pinned_user_block()` 会紧跟用户主目标与近期实质追问之后，去重并置顶保留 `# AGENTS.md instructions` / `<INSTRUCTIONS>` 片段（动态上限 `min(12000, max(1200, max_chars // 4))`），且压缩前（`anchor=0`）前缀字节级完全不变，不伤 KV-Cache 命中。

**技术细节**：
1. **`trae_v5_client.py`**：
   - 新增 `_is_agents_instruction_user_text(raw_txt)`，精确识别 `# AGENTS.md instructions for ` 与 `<INSTRUCTIONS>` 包装消息（不含 `<environment_context>` 等运行环境噪声）。
   - `_format_history_epoch()` 将其独立归入 `agents_users`，并在 `_pinned_user_block(start_idx)` 中于真实用户目标与近期实质追问之后去重保留最近最多 2 份（总预算封顶 `min(12000, max(1200, max_chars // 4))`）。
2. **`trae_proxy.py`**：`VERSION` 升至 `1.15.5`。
3. **`test_epoch_agents_pin.py` / `test_issue_solo_groups.py`**：新增 2 项 TDD 回归单测并同步版本断言至 `1.15.5`。

**实测验证结果**：
- **TDD 先红后绿**：修复前 2 项测试均复现 `AGENTS.md` 被裁剪；修复后 **2/2 PASS**（`0.001s`）。
- **自动化回归**：
  - `py -3 -m unittest test_epoch_agents_pin test_v5_client test_context_estimate_images test_channel_cooldown test_issue_solo_groups test_issue_solo_images test_issue_empty_cooldown test_protocol_drift`：**182/182 PASS**（`30.310s`）
  - `py -3 _test_trae.py`：**253/253 PASS**（`1.2s`）
- **实机重启探针**：`GET http://127.0.0.1:8791/health` → **HTTP 200**（`version="1.15.5"`, `accounts=1`, `accounts_ready=1`）；未登录 `GET /diagnostics/drift` → **HTTP 401**

## [1.15.4] - 2026-12-23

### 修复：`estimate_context_tokens()` 剥离内联 base64 图片，消除看图回合误报本地上下文超限（`1175742 > 1000000`）

**白话总结**：
1. **修掉看图时“明明才 7 万 token 却报错超过 1M”的误拦 Bug**：此前在 Codex 里调用 `view_image` 查看 4 张 Excel 截图时，网关本地估算把 263 万个 base64 图片字符直接当成纯文本按 `×0.3` 计算，凭空虚增了约 **79 万 token**，把只有 7.1 万真实上下文的会话误判为 `1,175,742 > 1,000,000` 并直接本地返回 HTTP `400`。
2. **修复方式无副作用**：估算前把 `data:image/...;base64,...`（含嵌入字符串）和 Anthropic `{"type":"base64","media_type":"image/..."}` 图片块替换为固定占位符，每张图按保守的 `1,600` 视觉 token 估算；不改动发往上游的真实请求体，纯文本超限拦截契约保持 100% 不变。

**技术细节**：
1. **`trae_proxy.py`**：
   - `VERSION` 升至 `1.15.4`。
   - 新增 `_INLINE_IMAGE_DATA_URI_RE`、`_INLINE_IMAGE_EST_TOKENS = 1600` 与非破坏式递归剥离函数 `_strip_inline_media_for_estimate(obj)`（同时覆盖 `data:image/...;base64,...` URI 与 Anthropic base64 图片 dict 形状）。
   - `estimate_context_tokens()` 改为先剥离内联 base64 图片再序列化计数，避免复制/转义数 MB 的 base64 字符串并按 `image_count * 1600` 累加固定视觉 token 估算。
   - 保留 `test_solo_v5_active_turn_images_enforces_raw_budget_before_pool_pick` 原有契约：真实纯文本超限仍会在 `POOL.pick` 之前返回 HTTP `400`。
2. **`test_context_estimate_images.py` / `test_issue_solo_groups.py`**：新增 6 项回归单测并同步版本断言至 `1.15.4`。

**实测验证结果**：
- **TDD 先红后绿**：修复前 4 张模拟 PNG 的 base64 估算为 `790,082` tokens（与故障会话实测吻合）；修复后降至 `~6,400` 视觉 tokens。
- **自动化回归**：
  - `py -3 -m unittest test_context_estimate_images test_channel_cooldown test_v5_client test_issue_solo_groups test_issue_solo_images test_issue_empty_cooldown test_protocol_drift`：**180/180 PASS**（`31.383s`）
  - `py -3 _test_trae.py`：**253/253 PASS**
  - `py -3 test_issue_solo.py`：**52/52 PASS**
- **实机重启探针**：`GET http://127.0.0.1:8791/health` → **HTTP 200**（`version="1.15.4"`, `accounts=1`, `accounts_ready=1`）；未登录 `GET /diagnostics/drift` → **HTTP 401**

## [1.15.3] - 2026-12-23

### 修复与观测增强：隔离 `v3/llm_utils_chat` 通道冷却、补齐 `4011` 的 `Retry-After`、延迟销毁会话与增强错误日志

**白话总结**：
1. **彻底查清 `01a2a1af`（上海退休金测算表）和分支重跑 `01a2a1d0` 的 `429` 根因**：不是上下文太长，也不是单个模型抽风，而是 **Trae 官方旧接口 `v3/llm_utils_chat` 目前对所有模型、纯文本和图片请求统一返回 `Trae 4011` 限流**；与此同时，主通道 `v3/create_agent_task` 一直 100% 健康（同一会话连续 53 轮纯文本/工具调用 0 错误）。
2. **不让看图/旧通道限流拖死纯文本对话**：以前只要带图回合撞上 `v3/llm_utils_chat` 的 `4011`，网关就会把整个模型锁死 60 秒，连健康的纯文本回合一起拒掉；现在改为**按通道独立冷却**，看图通道限流不再误杀主文本通道。
3. **补齐 `Retry-After` 响应头并停止“没成功就提前清会话”**：此前 `4011` 返回的 HTTP `429` 缺少 `Retry-After`，导致 Codex 间隔十几毫秒就疯狂重发大 PNG 并迅速撞光重试次数；同时也不会在带图请求失败前白白销毁健康会话状态。
4. **错误日志和看板提示更透明**：新增失败记录会写入 `engine` / `provider_code` / `has_images` / `image_bytes`，看板「上下文设置」旁明确标注**不影响上游 `429` / 频控限制**，防止被误解为调大到 `1M` 就能缓解限流。

**技术细节**：
1. **`trae_accounts.py`**：
   - 新增 `channel_cooldown_key(model, channel)`（归一化小写 `"{model}::channel:{channel}"`，仍归属运行期不落盘的 `model_cooldowns`），以及 `Account.channel_cooldown_left()` / `Account.is_channel_cooled()`。
   - `Account.note_error(..., channel=None)` 与 `note_success(..., channel=None)` 在指定通道且非账号级致命/配额/风控码（`4008`/`4015`/`4019`/`1001`/`401`/`403`）时仅读写通道复合键，不污染裸 `model` 键。
2. **`trae_proxy.py`**：
   - `VERSION` 升至 `1.15.3`。
   - `ProviderRateLimit` 支持可选 `detail` / `channel` / `retry_after`，在 `channel == "v3_llm_utils"` 时返回明确提示（指明旧带图/回退通道限流，健康主通道未受冷却）。
   - `record_error()` 支持可选关键字 `engine`、`provider_code`、`has_images`、`image_bytes`（旧调用不传时不新增键，保持向后兼容），并在 `/v1/responses`、`/v1/chat/completions`、`/v1/messages` 与 SOLO 流式/非流式路径透传。
   - `_open_solo_upstream()` 为返回值挂载 `_trae_channel`（`v5` / `v3_agent` / `v3_llm_utils`），在调用 `v3/llm_utils_chat` 前先检查通道冷却并快速返回带 `retry_after` 的 `ProviderRateLimit`；将 `invalidate_v5_session()` 延迟至 `_trae_invalidate_cb`，仅在 `_solo_deltas()` 收到首个非错误内容/工具帧后执行一次。
   - `_solo_deltas()` 与 `iter_inner_sse()` 抛出 `TerminalProviderError` 时保留 `_trae_channel`；`_note_provider_terminal()` 与 `_handle_envelope_account_cooldown()` 透传 `channel`。
   - 新增 `Handler._terminal_provider_json()`：所有 HTTP `429` `TerminalProviderError`（含 `4011`）统一补齐 `Retry-After` 响应头与 `error.retry_after` 字段。
3. **`dashboard.html`**：在 4 处「本地 UTF-8 保守预算」文案中明确补充不影响上游 `429` / 频控限制。
4. **`test_channel_cooldown.py` / `test_issue_solo_groups.py`**：新增 5 项回归单测并同步版本断言至 `1.15.3`。

**实测验证结果**：
- **Phase 0 实网单次探针（Codex 空闲期间）**：
  - `v3/llm_utils_chat`：`deepseek-v4.1-flash-1214` 纯文本 (`563ms`)、32×32 PNG (`311ms`)、`deepseek-v4.1-flash` 32×32 PNG (`375ms`)、`MiniMax-M4` 纯文本 (`468ms`) 全部返回 HTTP 200 + `event:error {"code":4011}`。
  - `v3/create_agent_task`：`deepseek-v4.1-flash-1214` 纯文本紧接其后 **1 秒**返回 `HTTP 200 task_created` (`1717ms`)。
- **自动化回归与实机验证**：
  - `py -3 -m unittest test_channel_cooldown`：**6/6 PASS**（`TemporaryDirectory` 隔离，未污染真实 `accounts/` 目录）
  - `py -3 -m unittest test_v5_client test_issue_solo_groups test_issue_solo_images test_issue_empty_cooldown test_protocol_drift`：**168/168 PASS**
  - `py -3 _test_trae.py`：**253/253 PASS**
  - `node --check dashboard-v3.js`：**OK**；`node test_issue_dashboard.js`：**55/55 PASS**；`node test_oauth_dashboard.js`：**29/29 PASS**
  - 实机重启探针：`GET http://127.0.0.1:8791/health` → **HTTP 200**（`version="1.15.3"`, `accounts=1`, `accounts_ready=1`）；未登录 `GET /diagnostics/drift` → **HTTP 401**

## [1.15.2] - 2026-12-23

### 优化与修复：修复 `v3` 长任务截断失忆、统一首→次轮缓存前缀、补充商业缓存对账与图片路由回归验证

**白话总结**：
1. **解决长任务“反复重读文档、忘掉刚读过的内容、漏掉文件卡片”**：此前 `v3/create_agent_task` 的上下文上限偏小（`120KB`），且工具输出只保留 `8,000` 字符、甚至连用户提示词也会被一刀砍断。Codex 读取 40KB 的插件文档时反复被截断、陷入重读死循环，还错过了末尾的原生可点击文件卡片指令 `:codex-file-citation{...}`（退化成不可点击的 `computer:///` 链接）。本次将 Max 模式上下文跑道扩至 `260KB`、工具输出上限扩至 `20KB`（截断时会明确告知已展示字符数），并不再截断用户提示词。
2. **修复首轮 → 次轮缓存前缀不一致**：单条 `user` 的首轮请求也统一走 `## Conversation Transcript` 追加格式，与次轮保持字节级一致，稳住 Trae CN 商业 KV-Cache 前缀命中。
3. **消除“缓存命中 0%”的界面误导**：Trae CN SSE 固定将 `cache_read_input_tokens` 屏蔽为 `0`，真正缓存命中只在官方商业账单接口 `/api/v1/commercial/get_session_usage` 返回。本次在看板副标题明确标注说明，并新增只读对账辅助函数 `fetch_commercial_session_usage()`。
4. **实测确认带图轮次路由边界**：实网验证 `v3/create_agent_task` 会忽略内联图片（模型明确回复看不到图片），因此带图轮次（如 `view_image`）继续走 `v3/llm_utils_chat` 是必要的；同时补测确认旁路失效逻辑不会清空 `v3` 的 Epoch 锚点。

**技术细节**：
1. **`trae_v5_client.py`**：
   - `v3_context_max_chars(use_max_mode=True)` 默认值由 `120000` 调整为 `260000`（支持 `TRAE_V3_CONTEXT_MAX_CHARS` 覆盖，范围 `16000..400000`；非 Max 保持 `52000`）。
   - 新增 `v3_tool_cap(use_max_mode=False)`（支持 `TRAE_V3_TOOL_CAP` 覆盖，范围 `4000..48000`；默认 Max `20000`、标准 `12000`），替代 `build_v3_agent_request()` 内硬编码 `tool_cap=8000`。
   - `_format_single_turn_stable()` 新增可选 `user_cap=None`（默认不截断 `user` 消息）；工具/助手输出截断文案明确标注 `(%d/%d chars shown — request a narrower line range/filter if you need the rest)`。
   - `build_v3_agent_request()` 单条 `user` 首轮统一经 `_format_history_epoch()` 包装，消除 Turn 1 → Turn 2 前缀差异。
   - 新增 `V3_COMMERCIAL_USAGE_URL` 与只读 `fetch_commercial_session_usage(account, session_id, timeout=10, client_meta=None)`。
2. **`dashboard-v3.js`**：缓存命中构成卡片副标题补充 `（CN SSE 常屏蔽为 0，真实缓存见商业账单）`。
3. **`trae_proxy.py` / `test_issue_solo_groups.py`**：`VERSION` 升至 `1.15.2` 并同步版本断言。
4. **`test_v5_client.py`**：新增 4 项回归测试（单条 `user` 首→次轮前缀一致与防截断、Max `tool_cap`/预算防截断、160KB 无 Epoch Jump、`view_image` 旁路保留 `_V3_EPOCH_ANCHORS`）；对齐 `test_build_v3_agent_request_schema_and_mcp_tools` 断言至统一前缀契约。

**实测验证结果**：
- `py -3 -m unittest test_v5_client`：**104/104 PASS**
- `py -3 -m unittest test_issue_solo_groups test_issue_solo_images test_protocol_drift`：**55/55 PASS**
- `py -3 _test_trae.py`：**253/253 PASS**
- `node --check dashboard-v3.js`：**OK**；`node test_issue_dashboard.js`：**55/55 PASS**；`node test_oauth_dashboard.js`：**29/29 PASS**
- 实网验证 `fetch_commercial_session_usage()`（2 轮探针）：`input_token=14674`、`cache_read_token=9088`（61.9%）、`credits_float=0.47`
- 实网验证 `v3/create_agent_task` 内联红块 PNG：模型明确回复看不到图片，确认保留 `v3/llm_utils_chat` 图片路由正确

## [1.15.1] - 2026-12-22

### 新增与修复：开放 4 个实测可用 CN 模型并拦截虚假 `max_mode` 引发的 `__max` 502 报错

**白话总结**：
1. **之前提示“没有已知推理通道”的 4 个模型，其实都能用**：`Seed-2.1-Pro`（`Doubao-Seed-2.1-Pro`）、`MiniMax-M2.7`（`minimax-m2.7`）、`Qwen3.6-Plus`（`qwen-3.6-plus`）、`Qwen3.7-Plus`（`qwen-3.7-plus`）之前只是因为归属在 `agent` / `solo_coder` 分组，被默认过滤拦在门外。这次逐个跑完纯对话 + 两轮自定义工具（`tool_call -> tool_results`）闭环实测后确认全部跑在各自真实模型、无静默回退，现已正式开放进 `/v1/models` 与 Codex / OpenCode 路由（真正未知的新模型依然严格隔离为 `catalog_only`）。
2. **顺手抓出并修好一个导致 `Qwen3.6-Plus` 报 `502` 的隐蔽坑**：部分旧模型在客户端快照里标了 `max_mode: true`，但实际上根本没有比常规窗口更大的 `max` 档位（例如 `Qwen3.6-Plus` 只有 `dev=200000`、`MiniMax-M2.7` 的 `dev` 和 `max` 都是 `200000`）。以前网关会照发 `mode_type=2`，导致 `Qwen3.6-Plus` 上游报 `4001 strategy: &{__max}`（502），也让 `MiniMax-M2.7` 多吐出 `<think>`。现在只有在确实存在 `max > dev` 的更大窗口时才会启用 Max 模式，一并规避 `qwen-3.5` 等同类旧模型的同类问题。

**技术细节**：
1. **放行 `solo_coder` 通道与 4 个已验证 CN 模型映射（`trae_v5_client.py` / `trae_catalog.py` / `trae_proxy.py`）**：
   - `trae_v5_client.py`：新增 `_V5_ALLOWED_AGENT_TYPES = frozenset(("solo_agent_lite", "solo_agent_remote", "solo_coder"))` 与 `_V5_MODEL_AGENT_TYPE_DEFAULTS`（`minimax-m2.7` / `qwen-3.6-plus` → `solo_coder`；`Doubao-Seed-2.1-Pro` / `qwen-3.7-plus` → `solo_agent_lite`），更新 `resolve_v5_agent_type()` 与 `_remember_v5_agent_type()`；
   - `trae_catalog.py`：新增 `CN_VERIFIED_EXTRA_CHAT_KEYS`，在 `models_for_realm("cn")` 中显式纳入上述 4 个已验证 `upstream_key`，不改动 `trae_catalog_cn.json` 快照，且不改变未知远端模型在 `_merge_dynamic()` 中的 `catalog_only=True` 隔离不变量；
   - `trae_proxy.py`：`SOLO_MODEL_ALIASES` 补齐 `Seed-2.1-Pro`、`MiniMax-M2.7`、`Qwen3.6-Plus`、`Qwen3.7-Plus`（保留原有 `Seed-2.1-Pro-0915`），并在 `_sync_dynamic_solo_models()` 纳入 `CN_VERIFIED_EXTRA_CHAT_KEYS`（不误加入 `SOLO_AGENT_ONLY`）。
2. **修复 CN 虚假 `max_mode` 误发 `mode_type=2`（`trae_proxy.py`）**：
   - 新增 `_cn_supports_max_mode(meta)`：仅当 `meta["max_mode"]` 为真且若存在 `context_window_tokens` 字典时满足 `max > 0` 且（`dev <= 0` 或 `max > dev`）才返回 `True`；替换 `_open_solo_upstream()` 中原有的 `bool(_cn_meta.get("max_mode"))`，保留全部 1M 真 Max 模型（`max=1000000 > dev`）行为不变，排除 `qwen-3.6-plus`、`qwen-3.5`、`minimax-m2.7` 等 11 个无真 Max 档位的旧模型。
3. **测试与基线（`test_v5_client.py` / `_test_trae.py`）**：
   - `test_v5_client.py` 新增 `test_cn_verified_extra_builder_models_enabled_and_unknown_isolated`，覆盖 4 模型 `agent_type` 默认映射、`solo_coder` 缓存白名单、`_routed_solo_key()` 与 `SOLO_AGENT_ONLY` 隔离、`_merge_dynamic()` 中已验证放行 vs 未知模型 `catalog_only=True` 隔离，以及 `_cn_supports_max_mode()` 边界用例；
   - `_test_trae.py` 将硬编码 `("cn", 24)` 改为 `len(models_for("cn"))`（断言 `>= 24` 且与 `catalog_payload()` 严格一致），兼容新增模型及离线快照变化。

**验证**：
- 单元测试：`test_v5_client.py`（**100/100 PASS**）、`test_live_catalog.py` + `test_protocol_drift.py` + `test_issue_solo_groups.py` + `test_v5_client.py`（**156/156 PASS**）、`test_issue_solo.py`（**52/52 PASS**）、`_test_trae.py`（**253/253 PASS**）、`test_model_refresh.py` + `test_agent_opencode.py`（**23/23 PASS**）、`scripts/check_clean_checkout.py` **PASS**；
- 上游直连闭环实测（`V5SessionStore` + `build_v5_request` + `iter_v5_deltas`）：4/4 模型均通过纯对话与 `get_weather` 两轮 `tool_call -> tool_results` 续接，`metadata.model` 确认为各自真实模型（`*__dev`），无静默回退；顺带确认 4 组 Turn 1 / Turn 2 原始 `token_usage` 中 `cache_read_input_tokens` 均由上游返回 `0`；
- 线上网关冒烟（`http://127.0.0.1:8791`）：`GET /health` → `200 OK`、`GET /diagnostics/drift`（未登录）→ `401`、`GET /v1/models` → `200 OK`（共 `29` 个模型）；`POST /v1/chat/completions` 对 `Seed-2.1-Pro`（`2.39s`）、`MiniMax-M2.7`（`7.13s`，无 `<think>` 泄漏）、`Qwen3.6-Plus`（`1.58s`）、`Qwen3.7-Plus`（`2.57s`）均返回 `HTTP 200`；`Qwen3.6-Plus` 两轮工具闭环 `Turn 1 tool_calls -> Turn 2 stop` 准确回复 `17 °C` / `Sunny（晴）`。

## [1.15.0] - 2026-12-22

### 升级：全链路人民币计价修复、Codex/OpenCode 配置兼容根治、CN 指纹零网络热更新与协议漂移只读巡检

**白话总结**：
这次是一次把日常使用中最影响体验的 4 大块痛点一次性打通的综合升级：
1. **看懂真实人民币参考花销**：以前看板里“等效花费”全都是 `0`（计价代码断链了），而且只按美元显示。现在彻底接通，统一用 **人民币（`¥`）** 做主显示；你还可以直接在 `usage/pricing-overrides.json` 里填国产模型官方人民币挂牌价，没填的自动按 OpenRouter 公开价 × 参考汇率（默认 `7.1`）折算，查不到的老实标“未定价”，绝不瞎猜。历史 `usage.jsonl` 原件一个字节都不改，看板统计时只读重算就能立刻看到曲线。
2. **修好 Codex / OpenCode 一键配置的两个隐蔽大坑**：以前用面板配置 Codex 时，遇到带引号的 `[model_providers."trae2api-hub"]` 表头会写出重复表头把 `config.toml` 写坏，还会覆盖重试参数；以前智能体配置页的 `GET /agents/models` 一直返回空数组，OpenCode 也对不上本机 `opencode.jsonc`。现在全部修好，兼容 OpenCode 官方 V1/V2 字段与带注释的 `.jsonc`，同时统一了全链路缓存读字段，还补上了 CDP 桥接用量记账和每条请求的 `engine` 引擎标识。
3. **Trae 客户端后台升级后网关免重启自动跟进**：以前网关只在启动时读一次 Trae CN 的 `product.json`，客户端自动升级后请求头指纹还停在旧版本。现在 60 秒后台巡检会零网络盯住 `product.json`，一变就热更新内存版本号，顺带把代码里残留的旧默认值 `3.4.3 / 20260212` 全部清零。
4. **上游变了提前知道，不再误报噪声**：接入了低频只读远端目录变化检测（默认 12 小时一次，新模型仍严格隔离不乱进推理）和协议漂移只读巡检接口 `GET /diagnostics/drift`。它会自动过滤“没号可用 / 429 忙”这类噪声，并把 `979` 内容审核拒绝单独归类——**不会误报成协议变动**；看板顶部只在真正检测到疑似协议漂移、缓存连续为 0 或远端目录变化时才会弹出轻量提示。

**技术细节**：
1. **P0 — 人民币（CNY / `¥`）等效计价全链路修复（`trae_pricing.py` / `trae_proxy.py` / `trae_stats.py` / `dashboard.html` / `dashboard-v3.js` / `i18n/en.json` / `_refresh_pricing.py`）**：
   - `trae_pricing.py` 新增 `get_usd_cny()`（优先级：`TRAE_USD_CNY` 环境变量 → `usage/pricing-overrides.json` `_meta.usd_cny` → `pricing/trae_pricing.json` `meta.usd_cny` → 默认 `7.1`）、mtime 感知缓存读取 `pricing/trae_pricing.json`（支持 `flat` + `bands` 长上下文阶梯价）、CNY/USD 双币种覆盖价（`load_overrides()` 与旧版 USD 口径 `price_for()` / `cost_of()` 严格折算对齐，大小写无关匹配）；
   - 补齐 `entry_for()`、`compute_row()`、`summary_for_models()` 缺失接口；严格拒绝 `bool`/`None`/`NaN`/`Inf`/负数单价及非有限 token；损坏 JSON 使用 PID+线程隔离临时文件原子备份 `.corrupted` 并按 `(mtime_ns, size)` 缓存告警，杜绝 Windows 并发 `[WinError 32]/[WinError 5]`；
   - `trae_proxy.py`：`record_usage()` 传入 `usage_dir=USAGE_DIR` 并记录 `WARN` 日志（不再静默吞错）；`model_entry()` 透传人民币主字段与 `bands` 阶梯价；`GET /pricing` 保持面板鉴权并返回 `{ok, currency: "CNY", usd_cny, meta, table, overrides, unpriced, prices}`；
   - `trae_stats.py`：聚合层（`usage_snapshot()` / `usage_daily()` / `compute_usage_analytics()`）对 `priced is not True` 的历史行执行只读重算回退并标 `cost_recomputed: true`，绝不改写 `usage/usage.jsonl` 原件；移除未使用的顶层 `import trae_pricing`；
   - `dashboard.html` / `dashboard-v3.js` / `i18n/en.json`：切为 `¥` 主显示（`chartCost`、`sparkline`、`loadInsights()`），拆分汇率与提示文案节点以修复英文 i18n 精确匹配与 `{0}` 模板替换；`_refresh_pricing.py` 新增 `--usd-cny` 并改用原子写入。
2. **P1 — Codex / OpenCode 配置兼容、缓存键统一与 CDP/`engine` 补丁（`trae_agents.py` / `trae_proxy.py` / `trae_anthropic.py`）**：
   - `trae_agents.py`：`_read_text()` 改用 `utf-8-sig` 透明兼容 UTF-8 BOM；重写 `_TOML_TABLE_RE`、`toml_upsert_top_key()`、`toml_upsert_table()` 支持带双/单引号表头（如 `[model_providers."trae2api-hub"]`），保留原引号风格与 CRLF/LF 换行符，消除重复声明表头导致的 `tomllib.loads()` 崩溃；`_apply_codex()` 保留用户自定义 `stream_max_retries` / `request_max_retries`，不强写 `env_key`；
   - OpenCode 支持自动探测优先复用 `opencode.jsonc`（纯标准库 `_strip_jsonc()` 剥离 `//`、`/* */` 注释与尾逗号且不误伤字符串内 URL），按官方 V1/V2 双兼容结构生成配置（顶层 `"provider"`、`npm`/`package`、`options`/`settings`、`models.<id>.{name, modelID, limit, modalities}`），补齐多模态 `modalities.input` 的 `"image"` 并防御非法数值限额；`fetch_models_from_gateway()` 保留完整能力与倍率元数据；
   - `trae_proxy.py`：修复 `gateway_models_for_agents()` 解包 `fetch_models_merged()` 的 `(mid, meta, region)` 三元组并复用 `dedupe_model_entries()`；`/agents/apply` 为 `opencode` 补齐本地模型预填；
   - 统一缓存读字段四键集合（`cache_read_input_tokens`、`prompt_cache_hit_tokens`、`cached_tokens`、`cache_read_input_tokens_total`）至 `trae_proxy.py`（`_extract_usage` / `_responses_usage`）与 `trae_anthropic.py`；
   - 为 `_handle_agent_ui()`（CDP 桥接）补齐 `record_usage(..., engine="cdp")` 与 SSE 流式断连/写入异常保护（`499`/`502`，头发出后不调 `_error()`）；`record_usage()` 新增 `engine` 字段（`v5`/`v3`/`solo`/`raw`/`cdp`）并在 `aggregate_with_envelope_retry()` 中透传 `usage_ctx`。
3. **P1 — Trae CN 客户端版本/指纹统一与零网络热更新（`trae_client.py` / `trae_accounts.py` / `trae_fingerprint.py` / `trae_proxy.py`）**：
   - `trae_client.py` 新增线程安全 `cn_product_json_candidates()`、`cn_product_json_path()`、`refresh_cn_client_meta()`，按 `(path, mtime_ns, size)` 热更新 `REALMS["cn"]`（使用单次 `os.stat` + `stat.S_ISREG`；环境变量最高优先；整体替换 `_CN_LAST_PROD` 防跨版本/跨文件混拼；空 `{}` 不污染路径；兼容 `date` 前导空格）；
   - 清除 `trae_client.py`、`trae_accounts.py`、`trae_proxy.py`（`TRAE_REALMS` 等）生产代码中的 `20260212` 与 `Trae CN/3.4.3` 残留；`trae_fingerprint.py` 复用统一路径发现；
   - `trae_proxy.py` 新增 `_CN_REALM_LOCK` 防多线程交错回滚 `TRAE_REALMS["cn"]`，并将零网络 `refresh_cn_client_meta()` 挂入 60s 周期 `_CatalogAutoSyncWatcher._sync_once()`。
4. **P2 — 远端目录低频变化检测与协议漂移只读巡检（`trae_tasks.py` / `trae_stats.py` / `trae_proxy.py` / `dashboard-v3.js` / `dashboard-v3.css` / `i18n/en.json`）**：
   - `trae_tasks.py`：在 `task_catalog_refresh()` 中接入受 `TRAE_REMOTE_CATALOG_POLL_HOURS`（默认 `12`，`0` 禁用，校验 `math.isfinite`）控制的只读 `fetch_remote_models()`（跳过 `intl`），通过 `tempfile.NamedTemporaryFile` + `fsync` + `os.replace` 原子写入 `usage/catalog_drift.json`；失败保留上次成功 `fetched_at` 并以 `last_attempt_at` 控制冷却，完整 JWT 脱敏，快照异常不误报 `added`，`catalog_only` 严格隔离不入推理；
   - `trae_stats.py`：新增 `compute_protocol_drift()`（带 `JsonResultCache`，显式校验 `math.isfinite(window_hours)`），剔除 `no usable account` 与 `429 busy` 噪声；`979` / `input sensitive content` / 截断 `finish=input_sens` 独立归入 `content_moderation` 且不触发 `drift_detected`；先判 `4027` 避免内嵌 `invalid params` 双重计入 `param_or_model_errors`；收紧 `502`/TLB 匹配排除网关通用 502 包装的应用错误与 `id=502`；检测 `cached_reported=True` & `prompt_tokens >= 10000` 连续 `>= 10` 次 `cached_tokens == 0`；
   - `trae_proxy.py`：新增受面板鉴权保护的 `GET /diagnostics/drift`（返回前 `dict()` 浅拷贝防污染缓存）；丰富 `_CATALOG_DISCOVERY_STATUS` 与 `GET /models/discovery` 的 `added`/`removed`/`rate_changed`/`fetched_at`/`last_attempt_at` 字段；
   - `dashboard-v3.js` / `dashboard-v3.css` / `i18n/en.json`：重写静默请求 `getQuiet()`（401 不触发 `panelNeedsLogin` 弹窗），点亮 `d.added`/`d.rate_changed` 并按需渲染轻量只读告警横幅；补齐 `i18n/en.json` `"patterns"` 与 `"fragments"` 词条。

**验证**：
- 新增 3 套专项回归测试：`test_pricing.py`（16/16）、`test_cn_meta_refresh.py`（14/14）、`test_protocol_drift.py`（22/22），并扩展 `test_agent_opencode.py`（含 `tomllib.loads()` 引号表头校验、JSONC 与 BOM/CRLF 回归）；
- 回归通过：`test_model_refresh` + `test_pricing` + `test_agent_opencode` + `test_cn_meta_refresh` + `test_v5_client` + `test_issue_solo_groups`（**179/179 PASS**）、`test_issue_stream_usage` + `test_http_body_parsing`（**45/45 PASS**）、`_test_trae.py`（**253/253 PASS**）、`node --check dashboard-v3.js` + `node test_issue_dashboard.js`（**55/55 PASS**）、`i18n/en.json` 解析与 Node DOM/i18n 桩验证通过；
- 真实只读核验：`usage/usage.jsonl`（5,394 行）SHA 不变，聚合层重算 `cost_usd=11.590279` / `cost_cny=82.291` / `cost_recomputed=True`；720h 漂移回放准确收敛至 `param_or_model_errors=4`、`history_errors=4`、`empty_stream=28`、`upstream_502_or_tool=102`（76 真实 502/TLB + 26 真实 4027）、`content_moderation=31`（不触发漂移）；
- 脱钩重启线上网关 `/health` 返回 `200 OK`（`/pricing`、`/diagnostics/drift`、`/agents/models` 未登录均正常返回 `401`）。

## [1.14.11] - 2026-12-20

### 修复：Trae CN 内容安全拒绝（`979` / `input sensitive content`）不再误判 502 与无效重试

**白话总结**：
以前在 Trae CN `v3` 接口触发内容审核被拦时，上游返回的是错误码 `979` 和带空格的提示 `input sensitive content`。网关之前只认下划线写法 `input_sensitive_content`，不认识空格写法，也不认识 `979` 这个错误码，结果把它当成“网络瞬时抖动（502）”在同一账号上连着白重试 3 次，既白等了将近 9 秒，又反复撞上游风控。现在网关已经补齐了空格写法和 `979` 精确识别（包括嵌套在 JSON 里的 `error.code: 979` 以及不带敏感词文本的纯错误码响应），遇到这种确定性拒绝会立刻以 HTTP `400` 返回明确中文提示，0 重试、0 回退、0 换号、也不冷却账号，同时保护原有会话不被误销毁。

**技术细节**：
1. **统一补齐空格写法与 `979` 错误码映射（`trae_v5_client.py` / `trae_proxy.py`）**：
   - `_CONTENT_POLICY_TOKENS`（`trae_v5_client.py`）、`_CLIENT_FAULT_MARKERS` 与 `_CONTENT_POLICY_MARKERS`（`trae_proxy.py`）新增 `input sensitive content`、`output sensitive content`、`sensitive content`；
   - `trae_proxy.py` 的 `TRAE_ERROR_MAP` 新增 `979: (400, "content_policy_rejected")`（单一真相来源），`trae_v5_client.py` 新增 `_CONTENT_POLICY_CODES = (979,)`；
   - `friendly_upstream_error()` 的中文提示同步补充 `979`。
2. **有界 JSON 错误体与精确错误码解析（防 `9790` / `bool` 误判与嵌套码屏蔽）**：
   - `trae_v5_client.py` 新增 `is_content_policy_code()`、`_extract_error_code()` 与 `is_content_policy_http_body(raw, max_bytes=65536)`；
   - `trae_proxy.py` 新增 `_parse_trae_error_code()`、`_is_content_policy_code()` 与 `_is_content_policy_http_body(raw, max_bytes=64 * 1024)`（兼容 UTF-8 BOM、显式拒绝 `bool` 与 `9790`/`979ms` 等子串误判）；
   - 修复 `_solo_deltas`、`trae_error_status`、`trae_exc_code_detail`、`iter_v5_deltas`、`iter_v3_agent_deltas` 中顶层 `code: 0 / "0" / 5000` 或 `bool` 屏蔽嵌套 `error.code: 979`，以及 `trae_exc_code_detail` 遗漏字符串 `"979"` 与嵌套整数码的问题。
3. **全链路 HTTP 错误分支接入 0 重试 / 0 回退 / 会话保护**：
   - `open_v5_chat`、`open_v3_agent_chat`（含 `_V5_STALE_RETRY_CODES` 覆盖的 `500/502/503/504` 分支，防止 `user_followup` 误失效会话并重发）、`_open_solo_upstream`（3 处 `HTTPError` 分支）、`trae_solo_chat`、`open_upstream` 与 `_handle_agent_solo`（读取上限扩至 `65537` 字节并补标 `content_policy_rejected:`）全部接入 `is_content_policy_http_body()` / `_is_content_policy_http_body()`。

**验证**：
- `test_v5_client.py` 新增及增强回归测试（**99/99 PASS**），覆盖：空格形式 `input sensitive content`、纯 JSON `code: 979`（无文本）、外层 `0 / "0" / 5000` 包裹嵌套 `979`、字符串 `"979"`、`bool` 防御、`9790`/`979ms` 负例，以及 `v5/generate`、`v3/create_agent_task`（`max_mode=True`）、`user_followup`、`trae_solo_chat`、`_handle_agent_solo`、`open_upstream` 均 0 重试 / 0 回退 / 0 换号 / 0 冷却；
- 全量测试套件：`test_*.py` **472/476 PASS**（仅保留 4 项既有的 `test_issue_risk.py` 冷却字段断言不一致，与本次改动无关）；
- `scripts/check_clean_checkout.py` 通过。

## [1.14.10] - 2026-12-20

### 修复：解决 `DeepSeek-V4.1-Flash-1214` / `Qwen3.8-Flash` 等模型在 Codex 下“工具调用不可用”死循环

**白话总结**：
以前在 Codex 里切到 `DeepSeek-V4.1-Flash-1214` 等新模型时，模型会反复卡在调用 `ToolSearch`，最后提示“工具调用不可用”（`unsupported call: ToolSearch`），完全没法跑命令或改文件。这次查实是 Trae CN 上游把这类仅在 `solo_agent_remote` 分组的模型在 `v5` 接口里关进了只能看 `ToolSearch` 的沙箱；而官方的 `v3` 接口其实能正常调工具，只是它把工具调用包了一层叫 `run_mcp` 的“信封”，旧版网关不认识就给当成内部工具吞掉了。现在网关会直接把这类带工具的请求切到 `v3`，拆开 `run_mcp` 信封还原给 Codex，同时把死循环的 `ToolSearch` 挡在网关外面不再漏到客户端。

**技术细节**：
1. **`SOLO_AGENT_ONLY` 带工具请求直连 `v3/create_agent_task`（`trae_proxy.py`）**：
   - 实测 Trae CN `v5/generate` 的 `solo_agent_remote` 运行时固定返回 `metadata: {"allowed_tool_names":["ToolSearch"],"allowed_deferred_tool_names":[]}`，无论是否传 `defer_loading: false`、`TOOL_ROUTING.md` 或自定义 `custom_tools` 均无法挂载外部 MCP 工具；而 `deepseek-v4.1-flash-1214` 在 `solo_agent_lite` 上直接返回 HTTP 500 `V5 request failed`（`v3` 返 `config item is empty`）。
   - 在 `_open_solo_upstream()` 中，当请求携带 `tools`、未开启 `TRAE_V5_STRICT=1` 且 `resolve_v5_agent_type(model_key, remote_agent_models=SOLO_AGENT_ONLY) == "solo_agent_remote"` 时，直接绕开 `v5/generate` 走 `/api/agent/v3/create_agent_task`。
2. **解包 `v3` / `v5` 的 `run_mcp` 工具调用信封（`trae_v5_client.py`）**：
   - `deepseek-v4.1-flash-1214` 与 `qwen3.8-flash` 在 `v3/create_agent_task`（`solo_agent_remote`）上会输出 `tool_name="run_mcp"`、`arguments={"server_name":"codex","tool_name":"exec_command","args":{"cmd":"..."}}`。
   - 新增 `_unwrap_run_mcp_tool_call()`：安全解包为已声明的原始工具名与 JSON 参数字符串（兼容 `mcp_codex_` 前缀、`args`/`arguments` 的 `dict` 或 JSON `str`、缺失参数兜底 `{}`；若调用方自身声明了同名 `run_mcp` 工具或指向未声明的外部 server 则原样保留不解包）。
   - 新增 `_slot_is_declared_or_run_mcp()`，防止 `iter_v5_deltas()` / `iter_v3_agent_deltas()` 把合法 `run_mcp` 调用误判为 Trae 内部工具而触发续跳丢弃。
3. **`ToolSearch` / `DeferExecuteTool` 失败快断与防泄漏屏障（`trae_v5_client.py`）**：
   - 新增 `_only_deferred_tool_loaders()`；在 `iter_v5_deltas()` 中解析 SSE `metadata` 事件的 `allowed_tool_names` 与 `allowed_deferred_tool_names`。
   - 若上游确认未挂载任何调用方声明的 MCP 工具且模型仅调用 `ToolSearch` / `DeferExecuteTool`，立即清理会话并抛 HTTP `502`（避免浪费内部续跳次数与额度）；若内部续跳（`_internal_hops >= 2`）耗尽后仍仅剩此类加载器，同样 fail-closed 抛 HTTP `502`，严禁透传至 Codex 触发 `unsupported call: ToolSearch`。
4. **同步 CN 模型目录费率快照（`trae_catalog_cn.json`）**：
   - 随本机 `state.vscdb`（`2026-12-20T19:17:18`）自动同步最新费率（`DeepSeek-V4-Pro-Official` 错峰折扣结束 `0.36x -> 0.72x`，`DeepSeek-V4-Flash` `0.1x -> 0.2x`，`DeepSeek-V4-Pro` `0.36x -> 0.72x`）。

**验证**：
- 新增 5 条回归单测（`test_v5_client.py`）：覆盖 `run_mcp` 解包与边界条件、`ToolSearch` metadata 快断与耗尽防泄漏、`SOLO_AGENT_ONLY` 带工具直连 `v3/create_agent_task`；
- 端到端 `/v1/responses` 实测：`DeepSeek-V4.1-Flash-1214`（Turn 1 调 `exec_command` + Turn 2 回传结果总结）、`Qwen3.8-Flash`、`MiniMax-M4` 全部通过；
- `test_v5_client` + `test_issue_solo_groups` + `test_model_refresh` + `test_http_body_parsing`（163/163 PASS）+ `scripts/check_clean_checkout.py` 通过。

## [1.14.9] - 2026-12-20

### 更新：对齐 Trae CN Desktop 3.4.38 客户端指纹默认值 + 刷新 CN 模型目录快照

1. **客户端指纹兜底对齐 `Trae CN 3.4.38`（`version_code: 20261216`）**：
   - 将 `trae_client.py`、`trae_fingerprint.py`、`trae_proxy.py`、`trae_v5_client.py` 中的默认兜底版本号从 `3.4.36` / `20261124` 更新为 `3.4.38` / `20261216`（与本机实装 Trae CN 3.4.38 `product.json` 一致；已安装客户端环境仍优先自动探测本机 `product.json`）。
2. **刷新 CN 官方模型目录快照（`trae_catalog_cn.json`）**：
   - 同步 2026-12-20 最新 `state.vscdb` 费率与模型快照（全量 37 条 / chat 面 24 条；更新 `Coze-2.2-Turbo` 费率 `0.22x` 及 `DeepSeek-V4-Flash` / `DeepSeek-V4-Pro` 费率数据）。

**验证**：
- `test_v5_client` + `test_model_refresh` + `test_issue_solo_groups` + `test_http_body_parsing`（158/158 PASS）+ `_test_trae.py`（253/253 PASS）+ `scripts/check_clean_checkout.py` 全部通过。

## [1.14.8] - 2026-12-17

### 修复：模型目录自动同步与手动刷新全链路修复 + 同步最新 CN 官方模型快照

**根因**：
1. `trae_proxy.py` 在 `POST /models/refresh`（托盘右键「刷新模型」）和后台 `_CatalogAutoSyncWatcher` 中调用了 `_refresh_catalog.refresh_from_db()`，但 `_refresh_catalog.py` 缺失该函数，且外层裸 `except Exception: pass` 将 `AttributeError` 静默吞掉，导致手动刷新与自动同步均未实际落盘；
2. `_CatalogAutoSyncWatcher._sync_once()` 启动首轮（`prev is None`）只记录了 `state.vscdb` 的 `mtime` 却跳过同步，若 Trae 客户端在网关启动前已更新模型列表，后续不再改动数据库则永远漏同步；
3. 看板「刷新目录」按钮仅调用只读的 `POST /models/discover`，未先触发 `POST /models/refresh` 刷新本地快照与 Codex 目录。

**修复与更新**：
1. **`_refresh_catalog.py`**：新增 `snapshot_path(realm)` 与 `refresh_from_db(realm, write=True)` 编程接口；`write_snapshot()` 升级为 `.tmp` + `os.replace()` 原子写入，并在模型内容无实质变化时跳过冗余覆写。
2. **`trae_proxy.py`**：
   - 抽取 `refresh_local_catalogs()` 供 `POST /models/refresh` 调用，返回 `refreshed_realms`、`changed_realms`、`codex_catalog` 与显式 `errors`，异常记录日志不再静默吞错；
   - 修复 `_CatalogAutoSyncWatcher._sync_once()` 启动首轮逻辑：若快照缺失或 `state.vscdb` 比快照更新，立刻触发刷新、重载 `trae_catalog`、同步 SOLO 路由与 Codex 目录。
3. **`dashboard-v3.js`**：看板「刷新目录」按钮先调用 `POST /models/refresh`（`sync_codex: true`）再调 `POST /models/discover`，并在提示中明确反馈本地快照更新与 Codex 同步状态。
4. **`trae_catalog_cn.json`**：同步 2026-12-17 CN 官方最新模型目录（新增 `DeepSeek-V4.1-Flash-1214`、`Seed-2.2-Turbo`；`Kuka-T` 更名为 `Coze-2.2-Turbo`；更新 `MiniMax-M4` 费率 `0x -> 0.37x` 等；移除已下线的 `Seed-Evolving`）。

**验证**：
- 新增 `test_model_refresh.py`（3/3 PASS），覆盖 `refresh_from_db` 原子写入与幂等跳过、`_CatalogAutoSyncWatcher` 启动首轮自动同步、`refresh_local_catalogs` 契约；
- `test_http_body_parsing` + `test_issue_solo` + `test_issue_solo_groups`（66/66）+ `test_issue_http.py`（0 failed）+ `_test_trae.py`（253/253）+ `scripts/check_clean_checkout.py` 全部通过。

## [1.14.7] - 2026-12-16

### 修复：大体积多模态请求体低内存 JSON 解析，且 `MemoryError` 不再误报为 400 `invalid JSON body`

**根因**：当 Codex 长多模态会话（携带多张高分辨率 base64 图片 + 中文/Emoji）单次 POST 达 ~50MB（`cl=50001777`）且宿主机 Windows 虚拟内存提交余量紧张时：
1. 原 `_read_exact()` 在 `bytearray` 读完后再 `bytes(buf)` 复制一份（+50MB），随后 `raw.decode("utf-8-sig")` 因含 4 字节 Emoji 触发 Python PEP 393 UCS-4 膨胀（~200MB 连续缓冲），解析期间与 `raw`、输出 dict 共存导致单请求峰值飙升至 ~330–450MB，进而触发 `MemoryError`；
2. 原 `_read_payload()` 的兜底 `except Exception` 将 `MemoryError` 误包装成 `BadJSON("json parse error: MemoryError")` 并返回不可重试的 **HTTP 400 `invalid JSON body`**，直接终止 Codex 当前轮次。

**修复**：
1. **入站零拷贝与大请求体低内存解析**（`trae_proxy.py`）：
   - `_read_exact()` / `_read_chunked_body()` 与 5 处 `_decompress_*` 直接返回 `bytearray`，省去整份 50MB `bytes()` 拷贝；
   - `_read_payload()` 用 O(1) 零拷贝 `_is_blank_bytes()` 替代 `raw.strip()`（消除每请求白白复制 50MB 的隐藏峰值）；
   - 新增 `_parse_json_bytes()`：对 `>= 1MB` 请求体优先使用可选 C/Rust UTF-8 字节解析器（`orjson` / `ujson`，无硬依赖）直接解析字节流，避免保留 200MB UCS-4 Python `str`；回退标准库 `json.loads` 时在解码后立即 `raw.clear()` 释放原始字节缓冲。
2. **上游出站低内存序列化**（`trae_v5_client.py`）：
   - 新增 `_encode_json_body()`（`ensure_ascii=True` 纯 ASCII 序列化），将 48MB 含图+Emoji 上游请求序列化峰值从 **384MB 降至 96MB**（减少 4 倍）；
   - `_open_v3_agent_internal_continuation()` 改用浅拷贝替代整包 `json.loads(json.dumps(orig_body))` 深拷贝。
3. **全链路 `MemoryError` 语义纠正为可重试 503**（`trae_proxy.py`）：
   - `_decompress_zstd()` / `_decompress_brotli()` / `_read_payload()` 全部显式透传 `MemoryError`，不再被兜底 `except Exception` 吞成 `BadJSON`（400）；
   - `_payload_or_error()` 与顶层 `Handler.do_POST()` 均捕获 `MemoryError`，立即执行 `gc.collect()`、关闭连接、写入 `[http] 503 out of memory` 告警，并返回 **HTTP `503 Service Unavailable`**（`server_error`），让 Codex 客户端可自动重试而非误判语法错误。

**验证**：
- `test_http_body_parsing.py` 新增 7 项单测（39/39 PASS），涵盖读取/解压/解析/`do_POST` 全链路 `MemoryError` → 503、零拷贝 `_is_blank_bytes`、>1MB 含 BOM+中文+Emoji 低内存解析及非法大 JSON 仍返 400；
- `test_v5_client.py`（89/89）+ `test_issue_solo_groups.py` + `_test_trae.py`（253/253）+ `scripts/check_clean_checkout.py` 全部通过。

## [1.14.6] - 2026-12-16

### 修复：完整支持 HTTP 压缩请求体（zstd/gzip/deflate/br）与分块传输，根治 Codex 开启请求压缩时触发 400 `invalid JSON body` 及 6 处 HTTP 协议层隐患

**背景**：Codex Desktop 默认开启 `feature.enable_request_compression: true`，当长会话请求体触发压缩编码（如 `Content-Encoding: zstd` / `gzip`）发往本地 `/v1/responses` 时，网关原 `_read_payload()` 仅按 `Content-Length` 裸读并直接 UTF-8 解码，导致二进制压缩流直接触发 `UnicodeDecodeError` 并被吞掉返回 `400 invalid JSON body`，强行中断正在进行的任务。

**全面修复**：

1. **完整 HTTP 请求体解码与防炸弹保护**（`trae_proxy.py`）：
   - 重构 `_read_payload()` 与 `_payload_or_error()`：完整支持 `Content-Encoding`（`identity` / `gzip` / `x-gzip` / `deflate` 含 zlib 与 raw 双回退 / `zstd` 兼容 Py3.14 stdlib、`zstandard`、`pyzstd` / `br`）、`Transfer-Encoding: chunked`（含 chunk extensions、trailer 消费及 EOF/超长/超数校验）与 `utf-8-sig` 透明去 BOM；
   - 支持 RFC 1952 多成员拼接 `gzip` 流循环解压，并在解压前后双阶段强制执行 `MAX_PAYLOAD_BYTES` 上限保护，防止压缩炸弹 OOM；
   - 拦截 `zstandard.stream_reader` 在截断 zstd 帧下静默返回空字节被误判为 `{}` 的隐患，显式校验 EOF 并在截断时抛 `BadJSON`。
2. **修复 HTTP 响应帧污染与 Keep-Alive 帧失步隐患**（`trae_proxy.py`）：
   - 修复 `POST /models/refresh` 原 `self._payload_or_error() or {}` 在收到非法 JSON 时写出双重 HTTP 响应（先 400 再 200）并继续刷新的缺陷；
   - 当 `Transfer-Encoding` 与 `Content-Length` 并存（RFC 9112 §6.3）、解析失败、或任意方法（含 `GET`/`OPTIONS`）存在未消费请求体时，强制 `close_connection = True` 并在 `_json()` / `_rate_limited()` 补发 `Connection: close`，杜绝 Keep-Alive 连接帧失步。
3. **可观测性增强**（`trae_proxy.py`）：
   - 对 400 / 413 / 415 写入脱敏 `[http]` 诊断日志（含方法、路径、`cl`/`te`/`ce`、字节数、前 8 字节 magic hex 与具体原因），彻底消除解析报错盲区。

**验证**：
- 新增 `test_http_body_parsing.py`（32 项单测与端到端 HTTP 集成测试全绿）；
- `_test_trae.py`（253/253）+ `test_v5_client`（89/89）+ `test_issue_solo`（52/52）+ 其余 18 个测试模块全绿，`py_compile`、`scripts/check_clean_checkout.py` 及活体网关真实 `zstd`/`gzip` 压缩请求端到端探测全部通过。

## [1.14.5] - 2026-12-16

### 修复：根治全链路“仅思考无正文/无工具调用”伪装成正常完成导致 Codex 长任务静默提前结单

**背景**：在真实 Codex 长任务中，上游偶发仅输出思考链（`reasoning`）便提前结束流且未产出任何正文或工具调用；网关原先将 `reasoning_tail` 思考原文直接复制为正式 `content` 并以 `finish_reason="stop"` 返回，导致 Codex 误判模型已交卷而直接触发 `task_complete` 静默终止长任务。

**全链路修复（4 条传输链路 + 4 层协议转换/清洗层）**：

1. **核心上游传输层统一 fail-closed**（`trae_v5_client.py` / `trae_proxy.py`）：
   - `v5/generate`（`iter_v5_deltas`）、`v3/create_agent_task`（`iter_v3_agent_deltas`）、`v3/llm_utils_chat`（`_solo_deltas`）、`llm_raw_chat`（`iter_inner_sse`，含正常 `done` 帧与缺 `done` 帧提前断流）：
   - 彻底移除 `reasoning_tail` 伪装正文逻辑，并过滤纯空白正文假阳性（`strip()` 为空不计有效正文）；
   - 遇 reasoning-only 且 `finish_reason` 非 `length`/`max_tokens` 时，先主动失效本次脏会话状态（防止脏 `history_id_list` 污染重试），再按内容安全（HTTP 400）或瞬时异常（HTTP 502）抛出带 `returned empty content (reasoning only; ...)` 标记的 `UpstreamStatus`（**0 账号冷却**，不影响其他并发会话）；
   - 保留 `finish_reason in ("length", "max_tokens")` 的思考达上限中文提示与 `length` 终态。
2. **协议转换、回声清洗与聚合层兜底守卫**（`trae_proxy.py` / `trae_anthropic.py`）：
   - `_recover_leaked_tool_calls_inner()`：修复“先思考 + 协议回声被 issue #9/#11 吞掉”或“同帧纯空白正文 + `stop`”时 Chat Completions / Anthropic 流式仍放出 `finish_reason="stop"` / `stop_reason="end_turn"` 的隐蔽漏洞；
   - `aggregate_stream()` 与 `stream_responses_events()`：增加 reasoning-only fail-closed 兜底，确保 Codex 收到 `sequence_number` 严格单调递增的 `response.failed` 而非误结单；
   - `friendly_upstream_error()` 与 `_handle_agent_solo()`：新增 reasoning-only 专属中文诊断文案，并确保非流式 SOLO 同样归类为 `upstream_empty_response`（保持 `trae_solo_chat()` 既有 `RuntimeError` 契约）；
   - `trae_anthropic._STOP_REASON` 与 `chat_to_response()` / `stream_responses_events()`：补齐 `finish_reason="max_tokens"` 到 Anthropic `max_tokens` 与 Responses `incomplete (max_output_tokens)` 的完整映射。

**验证**：
- `test_v5_client.py` 新增端到端与边界回归用例（含 `Handler._handle_responses` 真实 SSE 序列号单调性与 0 冷却、吞回声后 reasoning-only 拦截、Chat/Responses/Anthropic 流式与非流式全覆盖）；
- `_test_trae.py`（253/253）+ 18 个单元测试模块（392/392）合计 **645 项全部 PASS**，`py_compile` 与 `scripts/check_clean_checkout.py` 通过。

## [1.14.4] - 2026-12-16

### 优化与修复：看图轮次历史智能压缩防 5.6x Token 尖峰、`v5/generate` 补齐思考强度/Max 1M 与 `reasoning_tokens`、长会话实质指令锚定防被“继续”挤出

**本轮深度体检（`01a27a19` 全量 8 份 rollout + `usage.jsonl`）发现并彻底修复的 5 项问题**：

1. **`view_image` 看图轮次 5.6 倍 `prompt_tokens` 尖峰（`57K → 323K`）与上下文断连**（`trae_proxy.py` / `trae_v5_client.py`）：
   - 新增 `_compact_solo_active_image_payload()`：活跃图片轮次走 `v3/llm_utils_chat` 时按预算自动压缩中间历史，严格保留前置连续 `system`、截断保底保留首条根 `user` 任务、按消息级预算限额截断多段列表文本，完整保留当前轮图片与并行工具组；
   - 新增 `invalidate_v5_session(..., payload=payload)`：看图轮次绕过 `v5` 时同步清理陈旧 `v5` 会话（含无 `session_key` 的 `ephem::` 临时会话），避免切回 `v5` 时命中过期 `context_id`。
2. **`v5/generate` 补齐 `reasoning_effort` 与 Max 1M 上下文模式（`mode_type: 2`）**（`trae_v5_client.py`）：
   - `build_v5_request()` 对齐 `build_v3_agent_request()`，透传 `reasoning_effort` / `reasoning_effort_level` 与 `mode_type: 2`；
   - `open_v5_chat()` 抽取公共 400 降级重试 `_retry_fresh_on_400()`，让首轮 `fresh` 与 `403 (5100013)` / `404` / `5xx` 续聊恢复后的 `force_fresh` 共享 `mode_type=2 -> standard -> alt_agent` 自动降级（遇内容安全拦截立即透传不误重试）。
3. **补齐 `reasoning_tokens` 与全键名缓存字段提取**（`trae_v5_client.py`）：
   - 统一提取 `completion_tokens_details.reasoning_tokens` 及全部已知缓存读取字段名；经真实 Trae CN `v5/generate` 连续 4 轮实测验证，`context_id`、`mode_type: 2`、`history_id_list`、`reasoning_tokens` 均正常工作（同时确认当前上游 `v5/generate` 字面返回 `cache_read_input_tokens: 0`，本地已做好全键名兼容）。
4. **防短催促词（`"继续"` / `"continue"` / `"ok"` 等）挤出真实任务与风格约束**（`trae_v5_client.py` / `trae_proxy.py`）：
   - `_format_history_epoch()` 与 `_compact_solo_active_image_payload()` 在顶部锚定历史跟进用户指令时跳过无实质语义的短催促词，优先保留最新最多 3 条实质性用户指令，同时保持同 epoch 内 KV-Cache 前缀 100% 字节级稳定。
5. **超大并行工具组紧邻活跃图片轮次时不再清空全部近期上下文**（`trae_proxy.py`）：
   - 当紧邻 `view_image` 的最新并行工具组（`len(grp) > 1`）单组超过剩余预算时，按剩余空间原子重算 `per_msg_cap` 紧缩保留，兼顾原子配对、预算硬上限与近期上下文存活。

**验证**：
- 真实 Trae CN `v5/generate` 连续 4 轮实测通过；离线全量回归 **518/518 PASS** + `scripts/check_clean_checkout.py` 通过。

## [1.14.3] - 2026-12-16

### 修复：根治 `v5/generate` 长历史失忆、SOLO 上下文预算死锁与全链路内容安全审核拦截（0 重试 / 0 冷却 / 400 秒返）

**三大根因与全链路同类问题排查**：

1. **`v5/generate` 长历史失忆（`raw_rules` 被服务端静默丢弃）**：
   - `build_v5_request()` 新建/重建上下文时此前将历史与工具输出塞进 `raw_rules/CONVERSATION_HISTORY.md`（上限 120KB），Trae CN 服务端会静默丢弃超大 `raw_rules`，导致 `prompt_tokens` 骤降至 ~19K、模型完全失忆并幻觉错误 `session_id`；
   - 现改为与 `v3/create_agent_task` 一致的架构：通过 `_format_history_epoch()` 直接内联到 `input.user_message.messages[0].text_content`，不再写入 `CONVERSATION_HISTORY.md`，兼顾不丢历史与 KV-Cache 前缀稳定性。
2. **SOLO 托管上下文预算死锁与多入口吞掉 `UpstreamStatus(400)`**：
   - 此前对已由 `v5/generate` / `v3/create_agent_task` 压缩托管的长会话仍用压缩前的原始全量历史触发 `enforce_model_context` 400 死锁（连 `/compact` 也被拒）；现为 `open_v5_chat()` / `open_v3_agent_chat()` 全部出站分支增加 `before_send(body)` 回调，按**实际发往上游的压缩/增量体**校验预算（绕过 v5 的图片/关闭场景仍保持选号前校验）；
   - 排查并补齐 `_handle_agent_solo`、Anthropic `/v1/messages`（`_handle_anthropic`）、`/v1/chat/completions`（`do_POST`）缺失 `except UpstreamStatus` 导致 400 被吞成 502 的同类 Bug。
3. **全链路内容安全审核拦截（`input_sensitive_content` / `content_filter` / `content_policy_rejected`）统一 0 重试、0 账号冷却、0 换号轮换、400 秒返**：
   - 覆盖 `v5/generate`、`v3/create_agent_task`、`v3/llm_utils_chat`、`llm_raw_chat` 全部 4 条上游传输链路及流式/非流式 `/v1/chat/completions`、`/v1/messages`、`/v1/responses`、`/v1/agent/solo` 全部入口；
   - 修复 `trae_error_status()`、`trae_client._http_error()`、`trae_exc_code_detail()` 丢弃 `input_sensitive_content` 标签、`iter_inner_sse()` 静默吞无 `event: error` 头的错误帧、`open_v3_agent_chat()` Max 降级重试仍翻转 `alt_agent`、以及 `v3/llm_utils_chat` HTTP 400 泄漏为 502 等 6 处同类漏网缺陷，统一 2048 字节响应嗅探窗口。

**验证**：
- `test_v5_client.py` 扩展至 71 项专项回归；全量离线回归 **507/507 PASS** + `check_clean_checkout.py` 通过。

## [1.14.2] - 2026-12-15

### 修复：全链路工具调用参数流式合并与并行槽位防串台（彻底根治命令前半段截断 / 丢 `cmd`）

**现象**：当 Trae CN 主端点 `/api/agent/v5/generate` 从 502 恢复后，网关切回 `v5/generate`，工具调用命令前半段被截断（如仅剩 `4444555566667777`、`anc\.codex\sessions`），甚至后续块为 `{"tty": true, "yield_time_ms": 3000}` 时整个 `cmd` 字段丢失。

**根因与同类问题全链路审计**：

1. **`v5/generate` 多 JSON 对象增量合并缺失**：`v5/generate` 的 `tool_call_delta` 与 `v3/create_agent_task` 一样按多个独立 JSON 对象流式推送（如 `{"cmd":"cd C:\\de"}` + `{"cmd":"anc"}` + `{"tty":true}`）；旧 `_normalize_tool_args()` 对拼接后的 `Extra data` 报错后直接回退 `last_chunk`，静默丢弃前面所有分块；
2. **截断前缀 + 局部增量静默丢字段风险**：若前段 JSON 截断且尾块是非空局部字段增量（如 `{"tty": true}`），宽松的 `last_chunk` 兜底仍会静默丢失被截断的 `cmd`；
3. **并行工具调用槽位串台（`v5/generate` 与 `v3/llm_utils_chat`）**：当并行工具调用省略 `index` 或固定返回 `index: 0` 但 `tool_call_id`/`id` 不同时，旧逻辑直接复用槽位 0 导致覆盖串台；
4. **`v3/llm_utils_chat` 空白参数绕过**：`_solo_tool_calls` 仅判 `if not arguments:`，空白串会落入解析变成空 `{}` 而非 fail-closed；
5. **测试账号路径防泄漏**（`af486eb`）：`Account.__init__` 仅传 `path` 未传 `directory` 时自动从 `path` 推导 `self.directory`，杜绝单测假账号写入真实 `accounts/` 目录。

**修复**（`trae_v5_client.py` / `trae_proxy.py` / `trae_accounts.py`）：

- **统一多 JSON 对象流式解析 `parse_tool_args_dict()`**：使用 `json.JSONDecoder().raw_decode()` + `_merge_v3_tool_args()`（深拷贝防共享引用污染），统一覆盖 `v5/generate`、`v3/create_agent_task`、`v3/llm_utils_chat` 三条 SOLO 路径；
- **收紧 `_normalize_tool_args()` 严格 fail-closed**：仅当尾块 `last` 字面覆盖被截断前缀（`text.endswith(last)` 且 `last.startswith(prefix)`）时才视为完整快照；其余截断 + 局部增量/空 `{}` 一律抛 `ValueError`（上层转为 `InvalidToolArguments`），绝不静默丢参数；
- **统一并行槽位解析 `resolve_tool_slot_index()`**：优先按 `tool_call_id`/`id` 路由，遇 `index` 冲突或省略自动分配新槽位，`iter_v5_deltas` 与 `_solo_deltas` 共用；
- **`_solo_tool_calls` 空白参数拦截**：改为 `arguments.strip()` 判空；
- 新增全链路专项回归测试（`test_v5_client.py` 扩展至 55 项，全量回归 376/376 通过）。

## [1.14.1] - 2026-12-15

### 修复：上游空返回（内容审核静默拦截）连坐冻结账号，误报 `503 no usable account`

**现象**：某个会话的请求被 Trae CN 上游内容审核静默拦截（HTTP 200，但流里没有任何正文/思考/工具调用）后，Codex 报 `503 Service Unavailable: no usable account for realm 'cn': all are disabled, cooling down, or expired`；同一时间段其他正常会话也一起报 503。

**根因（全链路审计）**：

1. 空流抛出 `502 returned empty content` 后进入 `_handle_envelope_account_cooldown()` 的兜底分支，固定冷却 **15s**——超过 `ERROR_COOLDOWN_WAIT_MAX = 10s` 自动等待上限，单号池直接无号可用；
2. 该兜底分支调用 `note_error()` 时**没有传 `model`**，冷却的是**整个账号的所有模型**，而不只是出错的那个模型；
3. 流内重开逻辑先冷却账号再重开，单号池下重开必然失败，真实原因被 `no usable account` 掩盖；Codex 自身的重试和其他并发会话在这 15s 里全部被拒。

**修复**（`trae_proxy.py` / `trae_v5_client.py`）：

- **空返回不再冷却账号**：识别 `returned empty content`（v5 / v3 / solo 三条链路），按单请求内容问题处理（和 `InvalidToolArguments` 一样），不伤账号、不连坐其他会话；
- **空返回最多重开 1 次**（`EMPTY_CONTENT_MAX_RETRIES`）：偶发空流还能自愈，审核拦截是确定性的，重试多了只会白白浪费时间和积分；
- **兜底冷却对齐单号池口径**：`_envelope_fallback_cooldown()` 单号池 3s / 多号池 15s，并且只冷却当前 `model`，不再冻结整个账号；
- **错误提示讲清楚**：新增 `upstream_empty_response` 错误类型，中文说明可能是审核拦截、账号没有被冷却、可以直接重试或改写内容；
- **空流诊断证据**：错误详情附带本次收到的 SSE 事件名和 `finish_reason`（例如 `content_filter`），方便区分审核拦截和上游故障；
- 新增回归 `test_issue_empty_cooldown.py`（8 项）。

## [1.14.0] - 2026-12-15

### 里程碑稳定版：全链路边界审计加固（消除潜在 4000105 / 长会话锚点偏移 / 遥测缺失）

本版本汇总 `v1.13.13` ~ `v1.13.22` 的核心架构升级（官方 3.4.36 `v3/create_agent_task` 引擎、商业 KV-Cache 97%+ 命中、3 轮账单同项目归组、1:1 官方思考档位与默认 Max 1M 上下文），并在发布前完成了全链路边界审计，彻底修复 4 处隐蔽技术债：

- **纯文本多轮 `user_followup` 纳入 3 轮同会话门禁**（`trae_v5_client.py`）：
  - 新增 `_try_reuse_v3_session_id()`，修复 `Case 1 (user_followup)` 此前未计入 `_V3_SESSION_GROUPS` 导致纯聊天第 4 轮（或工具第 3 轮后紧跟用户追问）误触 Trae `4000105: missing history count exceeded` 的隐患；满 3 轮后无缝轮转至新 `session_id` 并保持 KV-Cache 前缀连续。
- **长会话 Epoch 压缩锚点跳过 `<environment_context>` 模板**（`trae_v5_client.py`）：
  - 修复 `_format_history_epoch()` 在超长会话触发锚点重基时，将 Codex 注入的 `<environment_context>` 当成 `first_user_line` 钉在顶部的隐患，确保压缩后始终钉住首条真实用户任务目标。
- **`force_fresh` 轮转与 Max 模式 400 自愈解耦**（`trae_v5_client.py`）：
  - `_alloc_v3_session_id(..., force_fresh=True)` 同步覆写分组记录，避免残留旧计数器；
  - `open_v3_agent_chat()` 在开启 `mode_type=2` 遇 HTTP 400 时，先保留原 `agent_type` 降级去掉 `mode_type` 重试，再决定是否翻转 `agent_type`，避免误缓存错误 `agent_type`。
- **补全 SOLO / Codex 路径 `usage.jsonl` 思考强度记录**（`trae_proxy.py`）：
  - 修复 `usage_ctx["effort"]` 仅读取 `body_obj["parameters"]` 导致 SOLO 路径 `reasoning_effort` 留空的问题，现已准确记录 `light / high / extra_high`。

### 验证

- 全部 5 套回归测试 **342/342 PASS**：`test_v5_client`（44/44 OK）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.22] - 2026-12-15

### 根治大写入命令截断误判 + 支持 Max 更大上下文模型默认显式开启

- **彻底修复历史参数 `arg_cap=2000` 静默截断导致的 30 万字/7 分钟思考死循环**（`trae_v5_client.py`）：
  - 排查真实长会话发现：模型在执行 5KB~8KB 写文件 `exec_command` 并成功后，旧版 `_format_single_turn_stable()` 在历史转录中将 `tool_call.arguments` 静默硬截断于 `2,000` 字符且无任何说明，导致下一轮模型误判自己的写文件命令中途被截断，进而陷入 300K 字符 / 7 分 47 秒的自我纠错与重写推演；
  - 将 `arg_cap` 提升至 `6,000` 字符（保持前缀确定性、不破坏 KV-Cache），并在超限时追加明确提示 `...[arguments abbreviated in transcript (6000/N chars shown); full command was already sent and executed — rely on Tool() exit code/output below, do NOT assume it was truncated]...`。
- **支持 `max_mode: true` 的模型默认显式开启 Trae 官方 Max 更大上下文模式**（`trae_v5_client.py`、`trae_proxy.py`）：
  - 实网探测确认 Trae CN `v3/create_agent_task` 传入 `mode_type: 2` 即切换至官方 `__max`（1M 上下文）路由，且商业 KV-Cache 同样稳定命中 **97.8%**；
  - `_open_solo_upstream()` 按目录元数据 `catalog_meta.get("max_mode")` 自动为支持的 22 个模型开启 `use_max_mode=True`（可通过环境变量 `TRAE_V3_MAX_MODE=0` 随时关闭），同时将 Max 模型默认 Epoch 上下文预算由 `52KB` 扩展至 `120KB`（支持约 30~40 轮纯追加高缓存对话）；不支持 Max 的模型（如 `Seed-Code`、`Seed-2.1-Turbo`）自动不下发 `mode_type`。

### 验证

- `test_v5_client`（42/42 OK）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.21] - 2026-12-15

### 账单归组、项目标题净化与首轮→次轮 100% 缓存前缀对齐

- **Trae CN 消耗明细 3 轮同项目归组 + 自动轮转**（`trae_v5_client.py`）：
  - 实测确认 Trae CN 消耗明细的父级 `[+]` 项目行按 `session_id` 分组，且单个 `session_id` 在 `v3/create_agent_task` 下可稳定承接 **3 轮**连续调用（第 4 轮触发服务端 `4000105: missing history count exceeded` 门禁）；
  - 新增 `_V3_SESSION_GROUPS` / `_alloc_v3_session_id()`（默认 `TRAE_V3_SESSION_GROUP_MAX_TURNS=3`）：同一 Codex 会话每 3 轮共享同一个 `session_id`，将官方账单中的顶层项目行数直接压降 **3×（减少 67%）**，并在第 4 轮前自动无感轮转避开 `4000105`；若遇异常错误（如 `4000105`），`iter_v3_agent_deltas()` 会立即失效该分组，重试直接换新 `session_id`；
  - 归组内第 1 轮（父行 `[+]`）固定使用净化后的真实项目/任务标题，第 2~3 轮（下挂子行）自动提取本轮实际执行的命令或步骤摘要（`_latest_command_preview()`），呈现与官方一致的「项目名下挂命令」层级结构。
- **彻底修复 `<environment_context` 污染账单项目名**（`trae_v5_client.py`）：
  - 升级 `_first_user_preview()`，自动跳过 Codex / CLI 注入的模板包装消息（`<environment_context`、`<permissions instructions`、`<collaboration_mode`、`<INSTRUCTIONS>`、`<user_instructions>`、`<system-reminder>`、`# AGENTS.md instructions for `），精准提取首条真实用户任务作为账单项目名称。
- **统一首轮（Turn 1 user）与次轮（Turn 2 tool）的 `user_input` 前缀标题**（`trae_v5_client.py`）：
  - 将 `build_v3_agent_request()` 多轮路径统一为 `## Conversation Transcript\n\n` + `_format_history_epoch(turns)`，消除 Turn 1 与 Turn 2 之间的标题差异，使首轮到次轮连同用户首条 prompt 的 ~400 tokens 也实现字节级 100% KV-Cache 前缀命中。

### 验证

- `test_v5_client`（40/40 OK）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.20] - 2026-12-15

### 重大缓存突破与积分压降（实测商业缓存命中率 99.6%，单轮积分直降 17.5×）

- **破解 Trae CN 商业 KV-Cache 计费机制并重构为「Epoch 锚定追加模式（Prefix-Stable Append-Only）」**（`trae_v5_client.py`）：
  - **实测发现**：
    1. Trae CN 的 SSE `token_usage` 永远隐藏 `cache_read_input_tokens: 0`，但真实商业计费接口 `/api/v1/commercial/get_session_usage` 实际按**前缀精确匹配**计算 `cache_read_token`，且**跨 `conversation_id` 同样生效**；
    2. 同为 `21,200` 输入 token 的实测对比：前缀稳定追加模式命中 `cache_read_token = 21,120`（**99.6% 命中**），仅扣 **`0.04` 积分**；一旦滑动窗口把前缀偏移哪怕 200 字符，`cache_read_token` 暴跌至 `4,096`，单轮扣费飙升至 **`0.70` 积分（17.5 倍！）**；
    3. 此前 `_format_history_bootstrap()` 的尾部滑动截断 + `recent_window` 回溯截断每轮都在改写前缀，导致商业 KV-Cache 几乎 100% 失效。
  - **重构落地**：新增 `_format_single_turn_stable()` 与 `_format_history_epoch()`：
    - 每条历史消息按固定上限（工具输出 `8,000` 字符、工具参数 `2,000` 字符）做确定性格式化，**永不回溯改写前文**；
    - 维护按会话隔离的 Epoch 锚点 `_V3_EPOCH_ANCHORS`：在达到 `52KB` 上限前，每轮新对话/工具结果**严格仅在尾部追加**，确保前后两轮前缀字节级 100% 一致；仅在超出上限时一次性跳变锚点至 `45%` 留出约 10~15 轮纯追加缓存跑道。

### 验证

- `test_v5_client`（39/39 OK，新增 `test_v3_agent_prefix_stable_append_only_epoch_for_kv_cache`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。
- 实网调用 `/api/v1/commercial/get_session_usage` 验证连续多轮工具调用命中 >95% 商业缓存。

## [1.13.19] - 2026-12-15

### 优化与修复

- **Codex 桌面端思考档位显示与 Trae CN 官方 1:1 严格对齐**（`trae_agents.py`、`trae_v5_client.py`）：
  - 移除 `build_codex_desktop_catalog()` 写死的 4 档（`low/medium/high/xhigh`）与固定默认 `medium`，改为实时按 Trae CN 官方 `/v1/models` 返回的 `reasoning_efforts`、`reasoning_default_effort`、`reasoning_can_disable` 生成：
    - 3 档模型（`DeepSeek-V4.1-Flash`、`GLM-5.4`、`MiniMax-M4` 等）：仅显示官方真实支持的 `low (light)` / `high` / `xhigh (extra_high)`，默认档与官方一致（如 `MiniMax-M4` 默认 `xhigh`、`DeepSeek-V4.1-Flash` 默认 `high`）；
    - 2 档模型（`Seed-Code`、`Step-5`、`Seed-2.1-*`）：仅显示 `low (light)` / `high`；
    - 仅开关型模型（`Kuka-T`、`MiMo-*`、`MiniMax-M3`、`Seed-Evolving`）：仅显示 `none (关闭思考)` / `high (开启思考)`。
  - 同步将 `extract_normalized_effort()` 中的 `low` 归一为 Trae 原生档位名 `"light"`。
- **大幅降低 `v3/create_agent_task` 单轮积分消耗（每轮省 >50% 无缓存输入 token）**：
  - 排查 `usage.jsonl` 发现：由于 `v3/create_agent_task` 每次工具续传新开 `conversation_id` 无 KV-cache 命中（`cached_tokens=0`），`v1.13.17` 将内联上下文设到 `120KB` 导致每轮单次请求高达 ~`76,000` 无缓存 prompt tokens（197 轮累计 907 万 tokens）。
  - 优化：`v3/create_agent_task` 默认内联预算精调至 `52KB`（`recent_tool_max=10000`, `recent_window=8`，支持 `TRAE_V3_CONTEXT_MAX_CHARS` 按需调节），在保证根任务目标与近期 10KB 读文件不截断、不重读的前提下，将单轮无缓存输入从 ~`76K` 压降至 ~`32K` tokens。

### 验证

- `test_v5_client`（38/38 OK，新增 2 项官方档位对齐与预算控制单测）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.18] - 2026-12-15

### 同类问题全链路对齐与思考档位透传

- **打通 Codex 思考强度（`low / medium / high / xhigh`）向 `v3/create_agent_task` 透传**：
  - 根因：此前 `trae_v5_client.py` 未提取和下发 `payload.get("reasoning_effort")`，导致在 Codex 桌面端切换「低/中/高/极高」思考档位时实际上全部回落为 Trae 服务端默认档位。
  - 修复：新增 `extract_normalized_effort()`（将 Codex `xhigh/ultra/max` 归一为 `extra_high`、`low/medium/high/none` 标准映射），并同步写入 `CreateAgentTaskRequest.reasoning_effort` 与 `reasoning_effort_level`（已通过服务端 Go 类型校验实测确认）。
- **三路传输统一 `4031` 额度解析**（`v5/generate`、`v3/create_agent_task`、`v3/llm_utils_chat`）：
  - 抽取公共 `format_upstream_error_message()`，确保无论走哪条上游链路，遇到 Trae `4031`（空 `message` + `extra` JSON）均统一映射为 HTTP 429 并展示中文配额规则与预计重置时间。
- **`v3/create_agent_task` 补齐 Trae 内置工具透明拦截续传（如 `ExperienceRecall`）**：
  - 与 `iter_v5_deltas()` 1:1 对齐：当 `Kuka-T` / `solo_agent_remote` 仅调用未暴露给 Codex 的 Trae 内置工具时，`iter_v3_agent_deltas()` 最多自动透明续传 2 跳并引导模型改调用户 MCP 工具，防止向 Codex 泄漏未知工具名导致报错。
- **`v5/generate` 无状态恢复同步升级至 120KB 预算与 16KB 近期工具输出保留**：
  - `build_v5_request()` 的无状态引导同步使用 `max_chars=120000, recent_tool_max=16000, recent_window=12`，避免 `v5/generate` 节点切换或重启恢复后同样触发「重读文件/丢失根目标」。

### 验证

- `test_v5_client`（36/36 OK，新增 4 项全链路对齐与思考档位透传单测）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.17] - 2026-12-15

### 修复与优化

- **修复 `v3/create_agent_task` 多轮读代码时「金鱼记忆 / 反复重读同一文件」问题**：
  - 根因：排查 `DeepSeek-V4.1-Flash` 长线程发现，`_format_history_bootstrap()` 此前将每条 `Tool(...)` 输出硬截断在 `2,000` 字符（导致 6KB~11KB 的代码读取结果在下一轮全部被腰斩），且 `v3/create_agent_task` 内联上下文上限仅 `28,000` 字符并在 `raw_rules` 中重复塞入了一份 `48KB` 的 `CONVERSATION_HISTORY.md`，造成模型每轮以为刚接手任务而反复重读相同文件。
  - 修复：
    - `_format_history_bootstrap()` 区分近期工作窗口（最近 12 条消息）：单条工具输出保留上限由 `2,000` 提升至 `16,000` 字符、工具参数保留至 `2,400` 字符，早期历史保持紧凑（`1,500` 字符）；
    - `build_v3_agent_request()` 将内联上下文预算由 `28,000` 提升至 `120,000` 字符，移除 `raw_rules` 中冗余重复的 `CONVERSATION_HISTORY.md`（节省大量无效输入 token），并在续传提示中明确要求直接基于最新工具输出推进、禁止重读已完整展示的未改文件。

### 验证

- `test_v5_client`（32/32 OK，新增 `test_v3_agent_preserves_full_recent_tool_outputs_without_duplicate_raw_rules`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.16] - 2026-12-15

### 修复

- **彻底修复 `v3/create_agent_task` 多参数工具调用丢失参数（如 `exec_command` 报 `missing field cmd`、仅剩最后一个参数 `{"max_output_tokens": 4000}`）**：
  - 根因：实测抓取 `v3/create_agent_task` 原始 SSE 发现，上游将同一 `toolcall_id` 的参数拆分成多个**按键增量的 JSON 对象帧**流式下发（例如依次下发 `{}` → `{"cmd":"echo line1"}` → `{"cmd":" && echo line2"}` → `{"workdir":"D:/Codex/colab"}` → `{"workdir":"/rwr-3d"}` → `{"max_output_tokens":4000}`）；此前 `iter_v3_agent_deltas()` 直接覆写 `slot["args"]`，导致前面所有参数与字符串前半段被最后一帧覆盖丢失。
  - 修复：在 `trae_v5_client.py` 新增 `_merge_v3_tool_args()`，对同一 `toolcall_id` 的所有 JSON 增量帧执行字段级合并（同键字符串顺序拼接、列表追加、嵌套字典递归合并、标量/新键写入），100% 完整还原 `exec_command`、`apply_patch` 等所有多参数及长文本工具调用。

### 验证

- `test_v5_client`（31/31 OK，新增 `test_iter_v3_agent_deltas_merges_chunked_multikey_tool_call_arguments`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.15] - 2026-12-15

### 修复与增强

- **修复超长会话在 `v3/create_agent_task` 工具续传时丢失原始任务目标与最新工具输出（导致模型回复「没有看到可继续的具体任务」）**：
  - 根因：超长会话（如 10 小时开发线程）下，`_format_history_bootstrap()` 此前仅做尾部切片 `joined[-60000:]` 会裁掉第一条原始任务目标；且 `v3/create_agent_task` 仅把历史放在 `raw_rules` 中，而 `render_context.variables.user_input` 仅传 `"Continue based on the latest tool outputs above."`，当服务端对超长 `raw_rules` 做截断/降权时，模型会看不到前文任务与工具输出。
  - 修复：
    - `_format_history_bootstrap()` 改为 **首尾锚定截断**（始终保留根任务首条用户目标 + 最新上下文/工具输出，仅裁减中段冗余）；
    - `build_v3_agent_request()` 将精简后的根任务 + 近期对话与最新工具输出直接内联进 `render_context.variables["user_input"]`，同时 `user_input.messages[0].text_content` 保持干净的真实任务标题供 Trae CN 消耗明细展示。

### 验证

- `test_v5_client`（30/30 OK，新增 `test_v3_agent_long_thread_preserves_root_goal_and_inlines_tool_outputs`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.14] - 2026-12-15

### 修复

- **根治 `v3/create_agent_task` 连续工具调用触发 `4000105: missing history count exceeded for session ...`**：
  - 根因：在未携带 `history_id_list` 的无状态/工具结果续传回合，`build_v3_agent_request()` 仍复用了基于 `session_key` 的固定 `conversation_id`，导致同一 `conversation_id` 在服务端累积大量未关联的历史条目，超过阈值后被服务端以 `4000105` 拒绝。
  - 修复：所有非 `history_id_list` 续聊的新开/工具结果回合统一生成全新随机 24 位 `conversation_id`（仍保留 `TRAE_V5_CONVERSATION_ID` 调试覆写），彻底杜绝 `4000105` 报错。
- **精准识别 Trae `4031`（模型免费活动日/周期额度上限）为 HTTP 429 并输出可读重置时间**：
  - 根因：`4031` 报错的 `message` 为空且配额详情位于 `extra` JSON 中，此前未被 `TRAE_ERROR_MAP` 收录而被误报为 `HTTP 502`（`v3 agent error 4031: v3 agent error`）并反复无意义重试。
  - 修复：在 `TRAE_ERROR_MAP` 注册 `4031 -> (429, "activity_quota_exceeded")`，并在 `iter_v3_agent_deltas()` 中自动解析 `extra` 的 `hit_rule`、`activity_id` 与 `next_flash` 重置时间，给出清晰中文提示（不影响同账号其他模型继续使用）。

### 验证

- `test_v5_client`（29/29 OK，新增 `test_v3_agent_tool_turns_use_fresh_conversation_id_preventing_4000105`、`test_v3_agent_4031_maps_to_429_with_readable_quota_message`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.13] - 2026-12-15

### 核心突破与修复

- **接入官方 Trae CN Desktop 3.4.36 原生 Agent 引擎 `POST /api/agent/v3/create_agent_task`，彻底根治 `v5/generate` 集群 502 期间账单「项目名称空白 / 模型 `—`」问题**：
  - 根因定位：抓包实测发现 Trae CN 上游 `/api/agent/v5/*` 集群在 502 Bad Gateway（TLB）期间不可用，而官方 Trae CN Desktop 3.4.36 客户端实际走的是 `https://api5-normal.mchost.guru/api/agent/v3/create_agent_task`；此前 `v5/generate` 遇 502 后直接回退到无状态 `v3/llm_utils_chat`，导致 Trae CN 消耗明细中项目名空白、模型显示 `—`。
  - 协议落地：在 `trae_v5_client.py` 新增完整 `v3/create_agent_task` 引擎（`build_v3_agent_headers`、`build_v3_agent_request`、`open_v3_agent_chat`、`V3AgentStreamResponse`、`iter_v3_agent_deltas`）：
    - 完整对齐官方 3.4.36 协议：`enable_decouple_model_extra_config: true`、`agent_version: "v3"`、`plugin_channel: "stable_cn"`、`user_input.messages` 与 `render_context.variables` JSON 载荷、默认 `ver_code: "20261124"`；
    - 原生支持 Codex MCP 工具调用（`available_tool_list` + `mcp_tool_name` + `mcp_tool_list`，`tool_call` 事件按 `toolcall_id` 去重替换参数，双向映射还原工具名）、原生 `history_id_list` 多轮续聊、思考链 + 正文流式解析、排队提醒、reasoning-only 优雅收尾与 HTTP 400 `agent_type` 双向自愈缓存。
  - 三级智能路由与 5xx 熔断冷却：`_open_solo_upstream()` 升级为 **`v5/generate`（遇 5xx 自动 120s 冷却避免重复撞墙）→ `v3/create_agent_task`（官方 Agent 协议，保真账单项目名与模型名 + MCP 工具调用）→ `v3/llm_utils_chat`（仅活跃轮内联图片或前两级均失败且非 `TRAE_V5_STRICT=1` 时兜底）**。

### 验证

- 全量 5 套回归测试 100% 通过：`test_v5_client`（27/27 OK，新增 4 项 `v3/create_agent_task` 协议/工具/冷却/自愈单测）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。
- 实网端到端验证：通过本机网关 `127.0.0.1:8791/v1/responses` 完成纯文本与 2 轮 MCP 工具调用闭环实测。

## [1.13.12] - 2026-12-15

### 修复

- **修复长周期多图 Codex 会话触发 `413 Payload Too Large (56216868 bytes > 52428800 limit)`**：
  - 根因：长时间视觉校验会话（如 Three.js 场景渲染连续 3+ 小时、`view_image` 累计 30+ 张截图）在 Codex Desktop 侧会将全量历史 base64 图片随每次 `/v1/responses` 请求一同发往本机网关，原始 JSON 体积突破 `50MB`（52,428,800 字节），导致请求在 `_read_payload()` 入口即被 `413` 拦截，来不及进入 `responses_to_chat()` 中的 `_prune_historical_inline_images()` 自动裁剪流程。
  - 修复：将 `trae_proxy.py` 默认 `MAX_PAYLOAD_BYTES` 由 `50MB` 提升至 `256MB`（仍支持 `TRAE_MAX_PAYLOAD_BYTES` 环境变量覆写），并将 `_read_payload()` 的上限参数改为调用期动态读取 `MAX_PAYLOAD_BYTES`，确保超长多图会话先顺利入站再经 `_prune_historical_inline_images()` 自动压缩至上游 10MB 预算内转发。

### 验证

- `test_v5_client`（23/23 OK，新增 `test_large_codex_payload_limit_above_50mb_and_dynamic_bound`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.11] - 2026-12-15

### 修复与增强

- **根治带历史截图的长会话被永久踢出 `v5/generate` 导致账单「项目名称空白 / 模型 `—`」**：
  - 根因：旧版 `_open_solo_upstream()` 使用 `payload_has_inline_images(payload)` 扫描整条会话历史，一旦 Codex 线程在任意历史轮次调用过一次 `view_image`，余下数百轮纯文本/普通工具回合全被强制跳过 `v5/generate` 直落 `v3/llm_utils_chat`，导致 Trae CN 官网消耗明细持续出现空白项目名与 `—` 模型。
  - 修复：`trae_v5_client.py` 新增 `payload_has_active_turn_images(payload)`，仅检查当前最新一轮（末尾 `user` 或末尾连续 `tool` 回执，忽略 `<image_resize_notice>` 等尾部 `system`/`developer` 通知）是否新带内联图片；历史轮次的旧图在引导上下文中保留 `[image attached]` 占位符，不再阻碍走 `v5/generate`。
- **动态模型分组感知 + HTTP 400 `agent_type` 双向自动自愈（彻底防后续模型变化复发）**：
  - 移除 `trae_v5_client.py` 仅硬编码 `Kuka-T` 的限制：新增 `resolve_v5_agent_type(model_key, remote_agent_models=...)` 实时读取由 `_sync_dynamic_solo_models()` 同步的动态 `SOLO_AGENT_ONLY` 目录与运行时自愈缓存 `_V5_AGENT_TYPE_CACHE`。
  - 在 `open_v5_chat()` 中新增 HTTP 400 双向自愈：当未来 Trae 新增模型或调整某模型在 `solo_agent_lite` / `solo_agent_remote` 间的分组时，遇 400 自动翻转 `agent_type` 重试 `v5/generate` 并持久化缓存到内存，后续请求直接命中，零改代码即可免疫模型池变更。
  - 解除 `trae_proxy.py` 对 `Kuka-T` 的特判，统一泛化至动态 `SOLO_AGENT_ONLY`。
- **传输路由透明日志与可选 `TRAE_V5_STRICT=1` 防滑入开关**：
  - 记录明确路由原因日志（如当前轮带图切 v3 / v5 5xx 降级 v3）；新增 `TRAE_V5_STRICT=1`（默认 `0` 保证上游 v5 集群 TLB 502 期间不断流；开启后严格禁止静默滑入 `v3/llm_utils_chat`）。

### 验证

- `test_v5_client`（22/22 OK，新增 `test_active_turn_image_detection_ignores_historical_images`、`test_dynamic_agent_type_and_400_self_healing_cache`、`test_v5_strict_blocks_silent_v3_fallback_on_5xx`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.10] - 2026-12-15

### 修复

- **修复长思考耗尽输出上限导致 `502 solo returned empty content` 与 Codex 目标停滞**：
  - 根因：在 `MiniMax-M4` 等推理模型长思考回合（如连续思考 6 分钟 `362s`）中，模型持续输出 `reasoning_content` 后因触及单轮输出上限（`finish_reason="length"`）或仅输出思考块未吐 `response` 正文；旧版 `_solo_deltas()` 与 `iter_v5_deltas()` 未区分「真实思考后无正文」与「上游纯空流」，直接抛 `UpstreamStatus(502, "solo returned empty content")`，又因流内已吐出思考内容无法重开，导致整轮报错并卡死 Codex 目标。
  - 修复：`trae_proxy.py` 的 `_solo_deltas()` 与 `trae_v5_client.py` 的 `iter_v5_deltas()` 新增 `has_reasoning` 与 `reasoning_tail` 跟踪（不计入合成排队提示）；当流内已有真实推理内容但无 `response`/`tool_calls` 时，优雅输出兜底正文（`finish_reason="length"` 时明确提示思考已达单轮上限可发送“继续”，否则回落推理尾段）并正常完成流；真正的纯空流仍保持 `502` 以触发网关自动重开重试。
- **支持 Codex 多智能体 `agent_message` 输入项**：
  - `trae_proxy.py` 的 `responses_to_chat()` 新增 `itype == "agent_message"` 分支，保留 `author`/`recipient`/`content` 上下文，消除多智能体会话中的大量 `unhandled input item type='agent_message'` 告警。

### 验证

- `test_v5_client`（19/19 OK，新增 `test_solo_deltas_reasoning_only_completes_gracefully_instead_of_502` 与 `test_responses_to_chat_handles_agent_message`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.9] - 2026-12-15

### 修复

- **彻底修复 Windows 11 系统托盘右键菜单无法正常弹出/点击失效与 401 鉴权报错**：
  - `tools/tray/Trae2APIHubTray.cs`：遵循微软 KB135788 / Win32 托盘规范，将 `_notifyIcon.ContextMenuStrip` 置空并改由 `_notifyIcon.MouseUp`（`MouseButtons.Right`）显式调用 `SetForegroundWindow(this.Handle)` → `_menu.Show(Cursor.Position)` → `PostMessage(this.Handle, WM_NULL, ...)`，彻底解决 Win11 下 `WS_EX_NOACTIVATE` 隐形窗体导致托盘右键菜单无法获焦、弹不出或点击外部不消失的问题。
  - **本机回环托盘令牌鉴权（`X-Tray-Token`）**：`trae_proxy.py` 启动时在 `data/.tray-token`（已在 `.gitignore` 中）原子生成 32 字节随机令牌，`_panel_ok()` 仅对本机回环（`127.0.0.1`）且常量时间匹配 `X-Tray-Token` 的托盘管理请求放行；`Trae2APIHubTray.cs` 自动携带 `X-Tray-Token`，彻底解决开启看板密码后右键「刷新积分 (校准)」「刷新模型池 (同步 Codex)」返回 `401 Unauthorized` 的问题。
  - 修复 `OnRefreshModels()` 直接调用 `POST /models/refresh`（`{"sync_codex":true}`），移除旧版用硬编码 `"trae-hub-local"` 调用 `/agents/apply` 的冗余逻辑，并为桌面启动动作补充错误气泡提示。

### 验证

- 重新编译 `data\Trae2APIHubTray.exe` 并热重启网关（`v1.13.9`）与托盘进程，实测本机 `data\.tray-token`（64 hex）携带 `X-Tray-Token` 调用 `POST /models/refresh` 返回 `200 OK`。
- `test_v5_client`（17/17 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.8] - 2026-12-15

### 修复

- **彻底修复 Codex 在并行 `view_image` 间插入 `<image_resize_notice>` 触发 `invalid params, tool call result does not follow tool call (2013)`**：
  - 根因：当 Codex Desktop 对单轮并行多张 `view_image` 的图片执行缩放时，会在每条 `function_call_output` 后立刻插入一条 `developer`（映射为 `system`）的 `<image_resize_notice>` 消息，把 3 次并发工具调用拆成 `assistant -> tool#1 -> system -> tool#2 -> system -> tool#3 -> system`，触发 MiniMax-M4 严格相邻校验报 2013 错误。
  - 修复：`trae_proxy.py` 新增 `_normalize_tool_call_adjacency()` 并在 `responses_to_chat()` 与 `_solo_messages()` 中统一调用；在单个 `assistant(tool_calls)` 回合内自动将穿插在并行 `tool` 回执之间的非 `tool` 通知消息（如 `<image_resize_notice>`）延后至该回合全部匹配 `tool_call_id` 输出完毕后再顺次发出，确保 `assistant(tool_calls) -> tool* -> user(images) -> system(notices)` 严格合规。

### 验证

- 对真实 614 条事件的停滞会话执行全量顺序审计：`Violations found: 0`（修复前为 2 处 2013 违规）。
- `test_v5_client`（17/17 OK，新增 `test_interleaved_developer_notice_between_parallel_tool_outputs_reordered`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.7] - 2026-12-15

### 新增 / 修复

- **`Kuka-T` 上游 v5 集群 5xx 自动降级 `v3/llm_utils_chat` 兜底**：
  - 当 Trae CN `/api/agent/v5/*` 后端集群出现全局 TLB `502/503/504` 时，`trae_proxy.py` 的 `_open_solo_upstream()` 对 `Kuka-T` 自动放开降级至 `v3/llm_utils_chat`（v5 正常时仍优先走 `v5/generate`，非 5xx 如 401/429 仍保留真实 HTTP 状态码精准走鉴权/限流分支）。
- **Codex Desktop 实时「排队提醒」机制（对齐官方客户端体验）**：
  - `trae_proxy.py` 的 `_solo_deltas()` 与 `trae_v5_client.py` 的 `iter_v5_deltas()` 新增上游排队事件（`request_wait_in_queue` / `position`）解析，以节流方式（首帧立即推送，后续仅在名次变化且间隔 ≥8s 时更新）通过 `reasoning_content` 推送「`⏳ 当前模型请求量较高，已进入上游排队队列（第 N 位），正在等待处理…`」到 Codex 思考区；既不污染正文与工具调用，又能实时展示排队进度并保持长连接心跳不断流。
- **Codex 模型目录全自动、零风控动态同步**：
  - `trae_agents.py` 的 `sync_codex_desktop_catalog()` 新增 `only_if_exists=True` 与内容变更比对（无变化零写盘，空列表绝不覆写，100% 保护既有 24 模型与倍率配置）。
  - `trae_proxy.py` 新增 `_CatalogAutoSyncWatcher`（仅监控本机 Trae CN `state.vscdb` 的 `mtime`，**零上游网络请求、0 封号风险**），网关启动时自动对齐一次并在后台每 60s 感知模型/倍率变化，自动热重载模型池并同步写入 `trae2api-hub-catalog.json`。

### 验证

- `test_v5_client`（16/16 OK，新增 `Kuka-T` 502 降级 v3、排队提醒 `reasoning_content` 透传、Codex 自动同步 `only_if_exists`/变更比对专项单测）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.6] - 2026-12-15

### 修复

- **修复并行 `view_image` 工具调用触发 `invalid params, tool call result does not follow tool call (2013)`**：
  - `trae_proxy.py` 的 `_solo_messages()` 改为按**连续 `role == "tool"` 批次聚合** `pending_tool_images`，直到遇到下一个非 `tool` 消息（若为 `user` 则合并前置，避免连续 `user` 消息）或消息末尾再统一刷出，彻底保证 `assistant(tool_calls) -> tool -> tool -> ...` 严格相邻，不再在多张并行 `view_image` 之间插入 `user` 消息打断工具序列。
- **修复长会话累计图片超 10MB 触发 `SOLO image size limit exceeded (request total)` 导致会话永久卡死**：
  - `trae_proxy.py` 新增 `_inline_image_decoded_size()` 与 `_prune_historical_inline_images()`，按**最新优先（newest-first）**策略在 `responses_to_chat()`（全部 Codex `/v1/responses` 会话）与 `_solo_messages()`（`role == "tool"` 历史截图）中自动裁剪超出 10MB 总预算或 5MB 单图上限的早期历史图片并替换为简明文本占位符，保留最新截图不中断长会话，同时保持 `/v1/chat/completions` 显式单次 `user` 超限校验不变。
- **恢复 `/v1/chat/completions` 严格 `image_url` 校验**：`_solo_inline_image()` 仅接受标准 `type == "image_url"` 结构（Responses API 的 `input_image` 由 `responses_to_chat()` 统一转换），确保 `test_issue_solo_images` 全量通过。

### 验证

- `test_v5_client`（14/14 OK，新增 `test_solo_messages_parallel_tool_images_keep_tools_contiguous` 与 `test_responses_historical_images_pruned_newest_first`）、`test_issue_solo_images`（6/6 OK）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.5] - 2026-12-15

### 修复

- **v5 长会话失效 Pod 自动重建（彻底修复 `Kuka-T` 持续 `HTTP 502 Bad Gateway (TLB)`）**：
  - `trae_v5_client.py` 新增 `V5SessionStore.invalidate()` 与 `build_v5_request(..., force_fresh=True)`；当多轮工具续接（`tool_results` / `user_followup`）命中已回收/失效的远端 `solo_agent_remote` 实例返回 `400/404/410/500/502/503/504` 时，自动驱逐失效的 `context_id` 与 `pending_tool_calls`，生成全新随机 `conversation_id`（避开 TLB 粘性路由回到死节点），并以 `CONVERSATION_HISTORY.md` 上下文引导无缝重建会话并重试，长任务（如 18 分钟多轮 `Kuka-T`）不再陷入死循环 502。
  - `_open_v5_internal_continuation()`（内置 `ExperienceRecall` 自动续接）增加瞬时 5xx 退避重试（最多 2 次，1s/2s）；`iter_v5_deltas()` 收到流内 `error` 事件时同步驱逐脏会话缓存。
- **精准保留 `Kuka-T` HTTP 状态码并清理 HTML 噪音**：
  - `trae_proxy.py` 的 `_open_solo_upstream()` 对 `Kuka-T` 改抛 `UpstreamStatus(exc.code, ...)`，并在 `trae_exc_code_detail()` 中优先读取 `exc.detail`，确保 `429`/`401`/`502`/`503` 走各自精准处理路径而非误归类；新增 `_summarize_http_detail()` 自动剥离 TLB/Nginx HTML 错误页标签，客户端报错更清晰。

### 验证

- `test_v5_client`（12/12 OK，含 `test_v5_stale_continuation_502_invalidates_and_recovers_fresh` 与 `test_v5_kuka_http_error_preserves_status_and_strips_html`）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.4] - 2026-12-15

### 新增 / 修复

- **彻底支持 Codex 多会话并发**：`trae_accounts.py` 将默认单号并发上限 `TRAE_MAX_INFLIGHT` 从 `2` 提升至 `6`（对齐 Trae CN 官方 `context_config` 下发的 `sub_agent_concurrency.limit = 5` + 主会话 = `6`），保留 `TRAE_MAX_INFLIGHT` 环境变量与构造参数覆盖（`0` 保持不限语义）。
- **并发满载自动等槽机制**：`trae_proxy.py` 在 `open_upstream()` 中新增 `_has_saturated_ready_account()` 与轮询等槽逻辑（`SLOT_WAIT_MAX = 15s`，支持 `TRAE_SLOT_WAIT_MAX` 覆盖）；当健康账号仅因并发满载无空闲时自动等待槽位释放并续上请求，超过上限返回明确的 `429 busy (max_inflight=...)` 供客户端退避重试，不再 40ms 秒抛误导性的 `503 cooling down`。

### 验证

- `test_v5_client`（10/10 OK，含默认并发上限、等槽成功恢复与超时 429 专项回归）、`test_issue_desktop`（12/12 OK）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.3] - 2026-12-14

### 修复

- **模型级冷却隔离**：`trae_accounts.py` 的 `Account.note_error()` 将带 `model` 参数的瞬时错误/限流（`429`、`4011`、`502`/超时等）改为仅写入 `model_cooldowns[model]`，不再冻结全局 `cooldown_until`（账号级致命错误 `1001`/`401`/`403`/`4008`/`4015`/`4019` 仍触发全局冷却）。
- **单号池短冷却压低**：`trae_proxy.py` 将单号池（`total <= 1`）瞬时 5xx/4xx 冷却压至 `3s`（落入自动等待重试窗口内），避免单次上游抖动中断 Codex 多轮会话。

### 验证

- `test_v5_client`（9/9 OK，含 `test_per_model_cooldown_isolation`）、`test_issue_solo_groups`（27/27 OK）、`_test_trae`（253/253 PASS）。

## [1.13.2] - 2026-12-14

### 新增 / 修复

- **彻底破局 `Kuka-T [0x 免费]` 外部工具调用**：`trae_v5_client.py` 将 `Kuka-T` 切换至 `agent_type: "solo_agent_remote"` 并开放 `capabilities.mcp_tools`，注入 `TOOL_ROUTING.md` 跳过内置 `ExperienceRecall`，并新增 `_open_v5_internal_continuation()` 对内置工具调用透明自动续接。
- **解除 Codex 工具流拦截**：`trae_proxy.py` 在 `TRAE_V5_ENABLED=1` 时放行 `Kuka-T` 的 `tools` 请求；`trae_agents.py` 移除 `Kuka-T` 目录徽章的纯对话限制标注。

### 验证

- 实测真机 `/v1/responses` 两轮流式工具闭环（`Kuka-T` → `exec_command` → `function_call_output` → 最终答复）零排队通过；离线回归全绿。

## [1.13.1] - 2026-12-14

### 修复

- **修复看板「本机客户端」检测依据误报**：`trae_agents.overview()` 新增 `_probe_details()` 返回 `evidence` 与 `config_paths`，修复已检测到的客户端展开详情时误显示“未检测到安装痕迹”的原版缺陷。
- **Codex 空模型目录覆写保护**：`trae_agents.sync_codex_desktop_catalog()` 与 `_apply_codex()` 拒绝用空列表覆盖 `trae2api-hub-catalog.json`，防止 Codex Desktop 启动报 `must contain at least one model`。

### 验证

- `test_v5_client` 新增 `test_agents_overview_evidence_and_empty_catalog_guard` 离线回归，全套回归通过。

## [1.13.0] - 2026-12-14

### 新增

- **原生纯 HTTP `v5/generate` 引擎**：新增 `trae_v5_client.py`，直接对接官方 `POST https://trae-api-cn.mchost.guru/api/agent/v5/generate`（`X-Harness: true` + `X-Trae-Request-ID`），彻底解决 Trae CN 账单「消耗明细」项目名称空白与模型显示 `—` 的问题。
- **100% 保留 Codex 工具链**：通过 `solo_agent_lite` + `capabilities.mcp_tools`（`defer_loading: False` 与 `mcp_codex_<name>` 双射）+ `raw_rules` 系统提示注入 + 线程安全 LRU `V5SessionStore`（`context_id` / `history_id_list` / `input.tool_results` 续接与无状态历史引导）完整支持 Codex `exec_command` / `apply_patch` 多轮流式工具调用。
- **纯 HTTP 直连 `Kuka-T`**：无需开启本机 9335 调试桥接即可直接调用 `Kuka-T`。
- **平滑降级与一键回滚**：`_open_solo_upstream()` 支持内联图片或非终止异常自动回退 `v3/llm_utils_chat`，并保留 `TRAE_V5_ENABLED=0` 一键回滚开关。

### 修复

- **Codex `view_image` 兼容**：`_solo_inline_image()` 支持 `input_image` 与字符串形式 `image_url`，`_solo_messages()` 自动将 `role: "tool"` 中返回的图片提升至尾部 `user` 消息，解决 `SOLO images are supported only in user messages` 报错。

### 验证

- 新增 `test_v5_client.py` 单元测试，真机实测 `MiniMax-M4` 两轮 `/v1/responses` 工具闭环与 Trae CN 账单归因显示正常；全量回归通过。

## [1.12.4] - 2026-12-14

> 汇总 Fork 初始里程碑 **v1.12.0 → v1.12.4** 五轮连续迭代。

### 新增

- **Codex Desktop 完整接入与 24 模型动态倍率池（v1.12.0）**：动态补全 24 个 CN SOLO 模型（含 `MiniMax-M4`、`MiniMax-M4-Highspeed`、`GLM-5.4`、`Kimi-K3.1-Pro`、`Qwen4-Max` 等），全链路展示消费倍率；接入 Codex 时自动生成带倍率徽章的 `trae2api-hub-catalog.json` 与 `config.toml`；新增 `POST /models/refresh`。
- **低风控惰性积分校准（v1.12.0）**：看板与托盘只读 `/credits/summary`（零上游请求），日常仅在记账后且距上次校准 ≥ 30 分钟时后台惰性校准，空闲号零请求。
- **Windows 无黑框启动器与原生状态栏托盘（v1.12.1–v1.12.3）**：新增纯 ASCII 无 BOM `launch-gui.vbs` / `launch-silent.vbs`、`install-desktop-shortcut.ps1`、`stop-trae2api-hub.ps1`；独立看板窗口使用私有 `--user-data-dir` 并强制 `--disable-extensions` 禁载扩展；新增零依赖 WinForms 托盘 `tools/tray/Trae2APIHubTray.cs`（Win32 顶级无父消息窗体 + `TaskbarCreated` 重注册 + 实时状态圆点 + 全功能右键菜单）。
- **零硬编码真实指纹采集与纯 Python CDP 桥接（v1.12.4）**：`trae_fingerprint.py` 实时解密本机 `storage.json`、`aha/TinyStorage`、`workspaceStorage` 与 `product.json`；新增标准库 `trae_cdp_bridge.py`；落地策略 1 双轨自动分流与 `not payload.get("tools")` 硬门禁保护 Codex harness。

### 修复

- 清除 `antigravity-cockpit-tools` / `Trae/0.1.61` / `X-App-Version: default` 硬编码第三方指纹；为 `_solo_body()` 补充确定性 24 位 hex `session_id` 修复 `MiniMax-M4` 报 `solo error 2001`；加入单号并发节流（`TRAE_SOLO_HTTP_MIN_GAP_MS`）。

## [1.11.0] - 2026-12-14

### 修复

- #32 / #33：上游业务码 4011（限流）映射为 HTTP 429 `rate_limited`，不再兜底成 502；4011 与 4008 命中后冷却命中账号（60 秒 / 30 分钟），不再把持续撞墙的账号继续发往上游。终止类错误仍不换号、不重试。
- #24：本地上下文预算改为按 token 估算（CJK 0.6、非 CJK 0.3 token/字符），不再拿 UTF-8 字节数与 token 上限比较——中文场景此前约严 5 倍。
- #25：账号「测试」从目录选取真实可用模型，国内 SOLO 模型走 SOLO 通道；不再硬编码已下线的模型名导致所有账号恒 400。
- #23：SOLO 缓冲回放的流式 delta 补上 `reasoning_content`；SOLO 用量行记录请求档位与实际下发档位；`usage_ctx` 同时读取 `reasoning_effort_level`（内置模型）与 `reasoning_effort`。
- 风险记账对轻量账号对象安全：记账异常只记日志，不再中断响应。
- #31：批量签到的旧 1 秒间隔钳到 25 秒安全下限；单账号领取在上游静默丢单或状态滞后时等待后补领一次，不再把「接口 success」当成已签到。
- #29：OpenCode 一键配置的 `models` 改为按模型 ID 索引的对象映射（并带 `limit`），此前数组形式被 OpenCode 忽略，配置不生效。

### 验证

- 本地完整回归（核心 253、单元 316、用量 64、HTTP 112、SOLO 52、打包 67、面板 55/29）与 Python 3.11 / 3.13 / 3.14 CI 通过；限流冷却、预算估算与账号测试探针均有离线回归。

## [1.10.0] - 2026-12-14

### 新增

- #26：`/v1/chat/completions` 的 SOLO 模型改为增量流式，正文分片到达即下发，空闲期间发送心跳，客户端断连关闭上游；显式 `/v1/agent/chat` 仍走聚合回放。
- #22：SOLO 请求在提供显式会话 ID 时复用同一账号，并透传上游提示缓存读取量，区分「未上报」与「明确为 0」。

### 修复

- 增量流式在首个上游分片前不发送 SSE 响应头：首帧失败保留 HTTP 状态与业务码（4015/4019 → 403，4008 → 429）。
- 流中失败以错误帧加 `[DONE]` 结束；客户端断连按已产出的上游用量记一行，不重复记账。
- 帧顺序恢复为 OpenAI 约定：结束帧在前，用量帧（`choices: []`）作为最后一个数据帧。
- 会话亲和按 API Key 隔离（含重开路径），两个 Key 不会因相同会话 ID 或相同消息前缀被固定到同一上游账号。
- 提示缓存计数只读取提示侧字段；畸形 `metadata` 不再让会话键提取抛错。

### 验证

- 本地完整回归、Python 3.11 / 3.13 / 3.14 CI 与 Node 面板回归通过；增量流式、首帧状态、断连记账、亲和隔离与缓存计数均用本地 HTTP 与模拟上游验证。

## [1.9.0] - 2026-12-07

### 新增

- #21：`/v1/responses` 将国内 SOLO 模型路由到 SOLO 上游，替代会返回 4023 的 IDE raw 通道。支持 JSON 与流式 SSE、函数工具与自由格式工具，工具结果可用原 `call_id` 回传；多轮历史放在 `input` 中，`previous_response_id` 明确返回 400。
- SOLO 流式响应先发送首个文本分片；工具参数完整聚合并通过 JSON 校验后才下发，截断或非法参数以失败终态结束，不产生可执行的空调用。

### 修复

- SOLO 图片限额改为服务端配置：默认单图 5 MiB、整次请求 10 MiB（按 Base64 解码后字节计），可通过 `TRAE_SOLO_MAX_IMAGE_BYTES` / `TRAE_SOLO_MAX_TOTAL_IMAGE_BYTES` 调整；错误信息区分单图与累计超限，Compose 默认透传这两个变量。
- SOLO Chat 与 `/v1/responses` 统一执行 CN 区服绑定：绑定国际出口的 Key 调用任何 SOLO 模型都会返回 400，不再静默走 CN 传输。上游 `4008` / `4015` / `4019` 保留业务码，分别返回 429 与 403，而非笼统 502。
- 上游用量的畸形字段不再中断 SOLO 流：按缺失记账，正文与终态事件照常完成。
- 启动端口探测只把本网关的 `/health` 认作已有实例。此前同机其它反代（如 wb-proxy）也带 `accounts` 字段，会被误报「已在运行」或导致绑定失败退出 1；现在明确报告占用端口的程序并给出排查命令。
- Windows 启动器显示并回传真实退出码，附带 `faulthandler`；控制台关闭/注销/关机与 Ctrl+C 会记录停止原因。

### 验证

- 本地完整回归、Python 3.11 / 3.13 / 3.14 CI 与 Node 面板回归通过。SOLO Responses 路由、工具回传、图片限额、端口探测均用本地 HTTP 与模拟上游验证；未用生产账号做端到端联调。

## [1.8.0] - 2026-12-05

### 修复

- #15 / #17：停用仍签到开关持久化，手动与定时签到遵守账号例外。停用账号不会恢复推理和其他维护任务资格。
- #16 / #17：签到徽标与上游确认状态一致；按服务端日期判断，重启可恢复，跨日不会把历史记录显示成今天已签到。

### 实时目录（#18 / #19）

- `/v1/models` 默认提供本区域的已知网关模型（快照与本地可用性），不读取上游账号目录、不改变推理路由。
- 面板模型库读取同区域官方实时目录，仅供诊断：新增模型标为 `catalog_only`；分组遗漏不代表模型下线，畸形或空目录回退本区域快照。实时结果按账号凭据隔离且不落盘。
- `?include_unavailable=1` 与 `/models/available` 需要面板会话。实时请求只使用该区域明确允许的 HTTPS 主机，不跟随重定向。

## [1.7.2] - 2026-11-23

### 修复

- #13 / #12：SOLO 流式响应在结束帧与 `[DONE]` 之间发送真实上游用量；未报告用量时不伪造。
- #14：SOLO 保留 `user` 消息中的内联 Base64 图片。限 PNG、JPEG、WebP、GIF，单图解码后 5 MiB、每请求 10 MiB；外链和不支持的格式返回 400。
- 两组 SOLO 流式用量及图片转发用本地 HTTP 和模拟上游验证，新增回归纳入 CI。

## [1.7.1] - 2026-11-21

### 修复

- SOLO 通道按模型所属分组选择 `function`。上游 `llm_utils_chat` 的 `solo_work_remote`（18 个）与 `solo_agent_remote`（20 个）模型集合不通用，`Doubao-Seed-Code`（显示名 Seed-Code）和 `qwen3.8-flash` 只在 agent 组。旧实现对所有模型统一发 `solo_work_lite`，这两个模型必被上游拒绝：`4001: We're sorry, the param is invalid`——错误文案容易被误判成 `max_tokens` / `messages` 问题，实际是模型与 function 不匹配。
- #10 补齐上述两个模型的目录别名和 `-solo` 入口，保留 Key 白名单规则，并检查模型封禁、上下文与出口绑定。
- #11 Trae 上游明确返回业务码 4015 / 4019 时终止本次请求，不再刷新凭据、换号或重开流；仅按对应冷却策略记录命中账号，普通 401 / 403 的处理保持不变。
- 上游配额耗尽（4008）不再误回 HTTP 502 或在 SSE 中反复重开。未发响应头时返回 429，已建 SSE 时发对应协议的错误终态；不冷却或换号。
- 新增 SOLO、风控与上游配额离线回归，纳入 CI；未使用真实账号触发风控。

## [1.7.0] - 2026-11-18

### 新增

- 合并经修复复审的 Qoder CN 第三上游（PR #8），仅通过显式 `qoder/<key>` 路由 Chat Completions，不抢占既有 Trae 模型。目录支持单区/合并视图，遵守 Key 与模型策略；Responses / Messages 明确返回不支持。
- 默认无配置时不读取桌面状态、不访问新上游。env 模式要求 TOKEN / UID / MACHINE_ID 三项完整；Windows 桌面只读导入须显式 QODER_DESKTOP_IMPORT=1，AES-GCM 路径额外需要可选 pycryptodome，核心 env 协议仍仅用标准库。

### 修复

- 接入统一模型封禁、Key 白名单、CN 出口约束、日配额与本地上下文预算；禁用开关覆盖显式请求，不因禁用或失败回落 Trae。
- 修复通用 Key 日配额读取10秒看板缓存导致连续请求超限仍放行：配额判断改为读取最新本地用量。
- 规范 Qoder 成功/错误记账为 canonical model + provider + CN realm + key/request id；保留真实流式用量，失败不再计成功。
- 流式首帧前错误保留 HTTP 状态，截断/空/非法 SSE 明确失败，客户端断连关闭上游；聚合分片工具调用并验证完整参数，截断不伪造可执行调用。
- 限制上游响应大小、脱敏错误，模型缓存按凭据指纹隔离；移除 fork 专用同步脚本，补 CI 与镜像资源自检。

### 验证与边界

- 新增适配器与真实本地 HTTP 隔离回归；不读取真实账号、不访问实际提供方。上游实时模型可用性以配置账号目录为准，不宣称已做真实账号端到端登录。
- #9 企业版仍缺少实际数据，继续保持开放；本版不虚构 Enterprise/SaaS 支持，保留 v1.6.1 的个人协议隔离。

## [1.6.1] - 2026-11-16

### 问题修复与支持范围

- 针对 #9，明确 Enterprise/SaaS 与个人 CN/INTL 为独立协议；增加账号类型识别及导入、加载、刷新、OAuth、raw/SOLO 的个人协议隔离。已知企业凭据不会回落到个人版默认主机，不会写入个人账号池。
- 修复 refreshToken 管理入口把未知/企业 realm 默认为 cn，以及鉴权头异常被内置 fallback 吞掉的问题。
- OAuth 授权页隐藏企业登录；面板、README 和 [企业版说明](docs/ENTERPRISE.md) 明确当前未实现企业租户代理。#9 的完整企业支持需求仍保留开放，不能把本次隔离修复视为企业端到端验收。
- 新增纯标准库账号类型辅助模块与企业隔离回归，保留协议客户端不可导入时的个人账号内置 fallback；镜像打包自检与 CI 同步覆盖。

### PR 审查

- PR #8（Qoder 第三上游）经隔离 AST/mock 复现存在模型/配额预检绕过、禁用开关失效、同名路由抢占、流式错误/成功重复记账、用量丢失及非流式工具调用丢失；已提交 changes requested，本次不合并、不打包未验收通道。

## [1.6.0] - 2026-11-12

### ✨ 新增功能

#### 浏览器 OAuth 登录

- 新增浏览器 native_ide + S256 PKCE 授权登录（CN / INTL），本机随机端口回调、面板会话绑定、一次性授权码交换、取消、过期及脱敏状态查询。
- 新增远程浏览器/容器部署的回调地址粘贴完成入口；移除旧设备授权探测，保留桌面、JSON 和 refreshToken 导入。
- OAuth 凭证先原子落盘再报告成功；重新登录保留账号启停、权重及路由配置；登录设备密钥与设备标识随账号持久化并用于后续请求。
- 新增隔离 OAuth 协议、真实本地 HTTP 和前端状态机回归，无真实账号登录；说明见 [docs/OAUTH.md](docs/OAUTH.md)。
- 安全约束：`state`/`login_trace_id` 双重绑定且单次消费，回调仅接受对应会话的 `127.0.0.1` 回环监听，交换与用户信息仅允许各区域官方主机，公共状态接口不返回任何令牌、PKCE verifier 或私钥。

## [1.5.1] - 2026-11-11

### 问题修复

- 修复添加账号读取不存在的 OAuth state 导致断连；不支持的设备授权返回 501 JSON，面板提供桌面凭证、JSON 和 refreshToken 三种真实导入入口（#2）。
- 修复桌面/JSON 导入返回结构不匹配、显式路径被忽略、macOS/Linux 凭证路径不正确及扫描结果被前端误过滤（#5）。
- 修复成功请求缺失 usage 时漏记、SOLO 未记账、未知缓存命中被算成 0%，以及用量统计日期窗口和日志路径不一致（#6）。
- 模型上下文配置实现持久化、读取/清除和模型列表回显，并在 raw/SOLO 入口实施本地 UTF-8 保守预算准入；不截断历史，不伪造上游窗口参数（#6）。
- 管理 POST 在执行前检查面板会话；SOLO 不再回退使用禁用账号，补齐成功/失败记账及配置预算检查。
- 修复所有 5 个 shell 启动/防火墙脚本的 Git 执行位；镜像增加脚本 chmod 和运行资源完整性检查（#4）。

### 运行参数与回归

- 每号默认并发由 8 调整为 2；后台签到默认错峰 45~120 秒，定时窗口增加 0~25 分钟抖动，保留手动同步接口短间隔兼容。
- 新增账号导入、上下文、用量、HTTP、SOLO、调度、前端和打包回归；CI 覆盖 Python 3.11 / 3.13 / 3.14。
- 本机离线回归：基线 240 项、上下文/桌面/调度 84 项、用量 64 项、HTTP 95 项、SOLO 52 项、前端 53 项、打包 63 项通过；Windows 下 5 项 POSIX 文件执行位检查跳过。

## [1.5.0] - 2026-11-09

### ✨ 新增功能

- **全新看板 UI 重构**：移植自包含单页 CPAMC 动效系统与仪表盘，支持流式吞吐监控、折线/柱状图表实时渲染。
- **路由与算力编排工作台**：新增账号编排优先层（Tiers）、调度策略（轮询 / 加权轮询 / 优先填满）、会话亲和性管理及模型决策实时命中预览。
- **深度用量统计分析**：单次日志扫描计算 6 大核心 KPI、Top 账号/提供商/模型贡献排行、近 24 小时缓存命中走势与 365 天活跃热力图。
- **多语言（i18n）动态切换**：新增国际化包结构，支持中/英双语无刷新即时切换。
- **Trae 业务深度适配**：完美融合国际版额度预警与自动降级至国内版备用模型，以及网关配置快照一键备份与恢复。

## [1.4.3] - 2026-11-05

### 问题修复
- SOLO 通道 device_id / machine_id 缺省值改为按账号 UID 派生，避免多个部署共用同一硬编码设备导致 4017 风控。
- 账号级 extra.device_id / machine_id 仍然优先。
- 版本号升级到 **1.4.3**。

## [1.4.2] - 2026-11-05

### 🐛 问题修复

- SOLO 通道（Agent 模型）遇到上游 `progress_notice` 的字符串 data 帧时抛
  `AttributeError: 'str' object has no attribute 'get'`，请求 502（实测 kimi-k3 连续 8 次失败 4 次）。
- 带 `tools` 的请求统一回 4001：上游 `FunctionDefinition.tools[].function.parameters` 要 string，
  网关直接送 OpenAI 的 dict。

### ✨ 新增功能

- SOLO 通道支持工具调用：上游 `tool_calls` 增量帧按 index 聚合，回填标准 OpenAI
  `tool_calls`（非流式）与 `delta.tool_calls`（流式），`finish_reason` 相应改为 `tool_calls`。
- SOLO 通道支持多轮工具往返：保留 `assistant.tool_calls` 消息，并给 `tool` 回执补上
  `tool_call_id` + `name`（name 由历史 `assistant.tool_calls` 的 id→name 映射）。
  修复第二轮回灌时报 `4027 tool_call_id is not found ... tool name: ''`。
- 工具调用严格校验：`arguments` 必须是**完整 JSON 对象**（截断/畸形直接报错，不自动修复）；
  上游 `finish_reason` 不是 `stop`（如 `length` 截断）时不再包装成可执行的 `tool_calls`。

### ✅ 测试

- `_test_trae.py` 新增 [6] SOLO 通道分组：非对象 data 帧、tools.parameters 归一、
  tool_calls 聚合、工具消息保留与各类缺字段报错，共 26 项断言。

- 版本号升级到 **1.4.2**。

## [1.4.1] - 2026-10-23

### 问题修复
- 账号测试不再使用非法 model=auto，CN/INTL 分别选择合法 raw 模型。
- 账号池装载时清理已过期冷却，避免 no usable account。
- 统计页补齐卡片、图表和热力图动效；日期区间可交互切换。
- 版本号升级到 1.4.1。

## [1.4.0] - 2026-10-23

### 新增功能
- 接入 Trae SOLO 纯 HTTP 通道：/api/agent/v3/llm_utils_chat。
- /v1/chat/completions 自动识别 20 个 SOLO/Agent 模型。
- 新增 /v1/agent/chat 显式入口，支持流式与非流式。
- 新增统计概览：KPI、Top 账号/提供商、365 天热力图、缓存窗口和趋势图。
- 版本号升级到 1.4.0。

## [1.1.5] - 2026-10-22

### ✨ 新增功能

- 模型页区分「网关可用」与「仅 App」：官方客户端目录存在、但 raw_chat model_list 未返回的模型不再标成「不可用」。
- 模型页统计改为「网关可用 N 个 · 仅 App M 个」。
- 前端按 upstream_key/id 去重，避免同一模型出现两行。
- 工具提示明确说明：官方 App 可见、网关 raw_chat 未接入、直接请求会 4023。

### 🐛 问题修复

- 修复国内版账号可在 App 使用、但看板显示「不可用」的误导。
- 修复 DeepSeek-V4-Flash / V4.1-Flash 等目录模型的状态文案不准确。
- 修复模型目录与动态清单叠加时可能出现重复行的问题。

### 🎨 体验优化

- 「仅 App」模型不再整体变灰，保留完整参数/价格/能力信息。
- 模型页统计更贴近真实：5 个网关可用 + 20 个仅 App。

### ⚠️ 其他变更

- 版本号升级到 **1.1.5**。
- 网关仍只支持 raw_chat 模型；仅 App 模型需要 Agent 通道，当前未接入。
## [1.1.4] - 2026-10-22

### ✨ 新增功能

- 账号页标题旁新增「总可用积分 899.61」，一眼可见。
- 积分汇总保留两位小数，不再把 899.61 截断为 899。

### 🐛 问题修复

- 修复账号页只有单个账号行显示积分、没有汇总入口的问题。
- 修复 `/credits/summary` 的 `by_realm` / `totals` 使用整数截断的问题。

### 🎨 体验优化

- 账号池始终展示国内版 + 国际版，区域徽标区分。
- 总积分、签到积分、套餐三个信息分层显示。

### ⚠️ 其他变更

- 版本号升级到 **1.1.4**。
## [1.1.3] - 2026-10-22

### ✨ 新增功能

- 账号行显示「总积分」：直接读取 Trae v2 `ide_user_ent_usage` 的 `usage_summary`。
- 总积分 = `total_amount - consumed_amount`（当前实测 900 - 0.39 = 899.61）。
- 保留签到积分与套餐展示，不再把签到积分误当总积分。
- 账号池同时显示国内版与国际版账号，不再只显示当前区域。

### 🐛 问题修复

- 修复只读取本地 entitlement、看不到 Trae 总可用积分的问题。
- 修复国内版使用 v1 entitlement 缺少 `usage_summary` 的问题；CN 改用 v2。
- 修复积分汇总把 899.61 截断成 899 的问题，保留两位小数。
- 修复账号池被当前视图过滤、国际版账号不显示的问题。

### 🎨 体验优化

- 账号行格式：`总积分 899.61 · 签到 100 · 免费`。
- 刷新权益覆盖双区全部账号。

### ⚠️ 其他变更

- 版本号升级到 **1.1.3**。
## [1.1.2] - 2026-10-22

### ✨ 新增功能

- 账号积分真实刷新：`/accounts/credits/fetch` 现在调用 Trae `fetch_usage` / `fetch_entitlement` 与国内版签到状态。
- 账号行显示签到积分、套餐、剩余/上限/已用额度。
- `/credits/summary` 增加 `checkin` / `checkin_at` 字段。

### 🐛 问题修复

- 修复「刷新权益」实际调用签到任务、从未刷新积分的错误。
- 修复 `Account.fetch_credits()` 只读本地快照、不请求上游的问题。
- 修复账号页 `credits` 字段缺失，导致积分显示不出来的问题。
- 修复刷新后上游 entitlement 未写回账号、重启后又变回旧值的问题。

### 🎨 体验优化

- 刷新按钮显示成功/失败账号数量与首个错误原因。
- 国际版无签到接口时仍展示套餐/额度，不误报失败。

### ⚠️ 其他变更

- 版本号升级到 **1.1.2**。

## [1.1.1] - 2026-10-20

### ✨ 新增功能

- 更新检测改为页面加载强制刷新，避免 6 小时缓存挡住新 Release。
- 后端检查缓存缩短为 5 分钟；顶部徽标与设置页会更快出现更新提示。

### 🐛 问题修复

- 修复 1.1.0 中自动检查命中旧缓存、发布新版本后不能立即提示的问题。

### 🎨 体验优化

- 更新提示与一键更新流程保持同一入口，减少等待。

### ⚠️ 其他变更

- 版本号升级到 **1.1.1**。

## [1.1.0] - 2026-10-20

### ✨ 新增功能

- 看板自动检测 GitHub 最新 Release，有更新时顶部显示「有新版本 → 一键更新」。
- 设置页「运行信息」增加一键更新按钮，展示当前版本与目标版本。
- 一键更新流程：下载 release tarball → 安全解压 → 自动备份 → 替换代码 → 自动重启网关。
- 更新完成后页面自动轮询 `/health`，版本一致后自动刷新。
- 更新失败时保留 `update.log` 与 `update-backups/update-*.tar.gz`，可手动回滚。
- Docker 部署检测：容器内拒绝自更新，提示使用 `docker compose pull`。

### 🐛 问题修复

- 修复 GitHub tarball 下载 `415 Unsupported Media Type`：改用 `application/vnd.github+json`。
- 修复更新检查没有返回 `tarball_url`，导致无法一键下载的问题。
- 修复看板顶部更新徽标只能跳 Releases、不能直接更新的问题。

### 🎨 体验优化

- 更新按钮显示目标版本号；下载、重启、完成都有状态提示。
- 更新包解压排除 `accounts/`、`usage/`、`.git/`、`update-backups/`，不会碰账号数据。
- 更新前自动生成 tar.gz 备份，更新日志写入 `update.log`。

### ⚠️ 其他变更

- 版本号升级到 **1.1.0**。
- 更新源固定为 `shuishuipingan/trae2api-hub` 的 GitHub Release。

# Changelog

所有重要变更都记录在这里。版本号遵循 [Semantic Versioning](https://semver.org/)。

## [1.0.0] - 2026-10-19

### ✨ 新增功能

- 国际版直连：使用当前客户端版本头 + `Authorization: Bearer`，不再依赖 Trae 桌面版、调试端口或 Agent 桥。
- 双区账号池：国内版 / 国际版独立选号、权重、冷却、会话亲和与自动换区。
- 模型目录：国内 25 个 / 国际 10 个，保留官方展示名、上下文、最大输出、思考档位与 Free / 升级标记。
- API Key 治理：模型白名单、每日请求上限、每日 Token 上限，超限返回 429。
- 额度预警：`/quota` / `/v1/quota` 暴露 `notify_usage` 剩余额度，面板顶部与账号行告警。
- 自动降级：额度耗尽或模型需升级时自动切换备用模型/出口，响应头 `X-Trae-Degraded`。
- 按 Key 图形化用量页：Token 趋势、模型分布、缓存命中率、平均延迟、日配额进度与最近请求。
- 配置备份 / 恢复：`/config/export` 与 `/config/restore`，恢复前自动写回滚备份。
- Docker / GHCR：多架构镜像（linux/amd64 + linux/arm64），Compose 一键部署。
- 8 页签玻璃拟态看板：总览、账号池、模型库、数据指标、Key 用量、维护任务、运行日志、设置。

### 🐛 问题修复

- 修复国际版旧版本头导致的 `4015`。
- 修复国际版使用 `Cloud-IDE-JWT` 导致的 `4023 model_unknown`。
- 修复 `4008 quota exceeded` 被误判为上游瞬态故障的问题；现在映射为 429 + `Retry-After: 60`，不冷却账号。
- 修复额度错误导致账号被错误冷却、模型被误标不可用的问题。
- 修复国际版免费额度耗尽后无法区分“风控”和“额度”的问题。
- 修复配置恢复时先写 settings、后校验账号可能导致半恢复的问题。
- 修复 API Key 编辑保存时模型白名单被静默丢弃的问题。

### 🎨 体验优化

- 看板新增额度告警条与 Key 用量页，移动端导航支持 8 个页签。
- 模型表增加「升级 / 目录」徽标与官方禁用原因。
- API Key 编辑行增加模型白名单、每日请求、每日 Token 三个可视化字段。
- 账号行显示国际版剩余额度与「额度已用尽」状态。
- README 重构，补充看板预览、Docker、模型状态、Key 配额与自动降级文档。
- 增加 `tests` 与 `docker-publish` GitHub Actions。

### ⚠️ 其他变更

- 项目版本从内部迭代版本统一为 **1.0.0**。
- 国际版 Agent 桥保留为可选排障 fallback，默认关闭。
- 免费额度、模型可用性与升级策略以 Trae 官方实时返回为准。
- 使用本项目即表示你理解并遵守 Trae 官方服务条款及所在地法律。
