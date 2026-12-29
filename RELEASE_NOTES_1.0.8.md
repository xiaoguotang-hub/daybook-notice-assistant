# DAYBOOK 通知助手 · 1.0.8

发布日期：2026-12-29

## 模型 API：多供应商卡片、独立配置弹窗、余额

**设置→模型 API** 不再是一张大表单，只显示**已添加的供应商卡片**：

- 每张卡片：显示名称、模型、Base URL 域、**当前使用**徽章、余额、`设为当前`、`编辑`。
- 顶部：`刷新余额`、`＋ 添加供应商`。
- 点 `添加供应商` / `编辑` 打开独立弹窗：供应商预设、显示名称、Base URL、API Key、模型 + `获取模型`、`保存后设为当前`、删除（当前供应商不可删）。
- 当前供应商高亮；切换后同步更新 `ctx.settings`、worker/supervisor service settings 以及 `.env` 当前配置，旧模型调用路径不变。
- 旧版单供应商设置会在首次使用时自动迁移成 `default` 卡片，不丢 Key/模型。
- API Key 不回显；多供应商记录（含密钥）只存本机 `app_meta`，当前供应商仍写 `.env` 以兼容原 Settings。

### 后端

- 新模块 `notice_app/provider_profiles.py`：app_meta `llm_provider_profiles` 存列表；提供 directory/save/activate/remove/remember_active_settings。
- 新路由：`POST /api/settings/providers/save`、`/activate`、`/delete`、`/balance`；`/api/settings/provider/models` 支持 `profile_id` 复用已存 Key。
- 余额 helper `notice_parser.providers.fetch_provider_balance`：DeepSeek `/user/balance`、OpenRouter `/credits`、SiliconFlow `/user/info`、Kimi `/users/me/balance`；其它供应商返回“该供应商暂不支持余额查询”。
- 真实 DeepSeek 余额已测：`¥39.09`（HTTP200）。
- `/api/state` 的 `settings` 新增 `provider_profiles`、`active_provider_profile`，不含 api_key。

### 前端

- `app.js` `modelSettingsSection` 改为卡片列表；新增 provider 编辑弹窗及保存/获取模型/切换/删除/余额刷新函数。
- `index.html` 新增 `#llm-provider-dialog`；app.css 新增 provider 卡片、余额、弹窗样式（四主题变量）。

### 验证

- 新 API 测试 3 条：多供应商新增/激活/编辑/删除且密钥不回显、profile_id 复用已存 Key、余额 supported/unsupported/error。
- 原项目全量 **544 tests / 100.816s OK**；公开快照见 README。
- Playwright 8766 隔离服务：初始 1 卡 → 添加 OpenAI 后 2 卡且 OpenAI 当前 → 编辑 DeepSeek 名称 → 切回；余额 mock 正常显示。
- 未独立实现第三方余额接口：仅上述有公开余额接口的供应商；其余明确显示暂不支持。
