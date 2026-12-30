# DAYBOOK · 通知助手

> 把群聊里的重要通知，变成排得开的时间。

DAYBOOK 是一个面向 Windows 的本地个人事务台：从启用的 QQ 群与微信群中筛选与本人相关、有明确时间的事项，保留原文证据，经用户确认后变成待办与日程；再用「时间沙盘」把截止时间、提前准备、可用时段、课程、通勤和冲突放在一起试算。

**当前版本：1.1.2（2026-12-30）** · 公开脱敏快照

<p align="center">
  <a href="media/daybook-promo-1080x1920-60fps.mp4"><img src="assets/cover.jpg" width="380" alt="DAYBOOK 通知助手 发布演示封面"></a>
</p>

<p align="center"><a href="media/daybook-promo-1080x1920-60fps.mp4">观看 2 分 07 秒发布演示片</a>（1080×1920 · 60fps，含 BGM 与演示数据）</p>

> 公开仓库只包含脱敏后的代码、测试、虚构演示数据和发布影片；不含原使用者的真实待办、群聊、截图、数据库、日志、API Key 或历史提交。演示中的任务、群聊与日期均为虚构。

> **开源项目与致谢**：DAYBOOK 使用了多个开源项目。完整清单、用途与许可证见 **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**。随仓库分发的是 **chatlog-keeper**（MIT，Copyright © 2026 labazhou2024）的本地修改版。

> **1.0.1 可用性修复（2026-12-28）**：设置拆成「可修改设置 / 运行状态」；模型 API 置顶，新增 OpenAI 兼容供应商预设和自定义 `base_url`，可填 Key → 获取模型 → 选择并保存（只存本地 `.env`，不回显）。新增网页导入用户档案。顶栏新增“添加微信群”，读取时有全页进度条与停止按钮；任务视图按“时间范围 / 快捷视图”分组，并加“当前位置”条；四主题日历整格点击只选日期、右上“展开”才看详情。修了月刊周末选中看不清、轨道日历外圈越转越偏、地点栏空白误开下拉、无待办时概览红点、禁用按钮转圈光标、窄屏顶栏溢出。详见 [1.0.1 发布说明](RELEASE_NOTES_1.0.1.md)。

> **1.0.2（2026-12-29）**：课表新增 **AI 智能识别原始文件**（PDF/TXT/CSV/XLSX/DOCX/ICS → 标准周课表，保留 `week_list`，后半学期只排对应周）；步行路网可**删除此方向 / 删除该地点全部路线 / 清空全部路线**；修正 `--no-worker` 调试启动的“立即同步”误报并加正确 `Start-Daybook.cmd`；`.env` 的 `NOTICE_ASSISTANT_PORT` 生效；新增可双击的 Windows **onedir exe**（`Daybook.exe` + `_internal`）。详见 [1.0.2 发布说明](RELEASE_NOTES_1.0.2.md)。

> **1.0.3（2026-12-29）**：`Daybook.exe` 双击改为**独立桌面窗口**（内置 Edge WebView2 / pywebview），不再打开系统浏览器；有自己的标题栏、图标和任务栏身份，无地址栏/标签页/控制台。标题栏用 DWM 跟随四套主题实时换色（莱茵/轨道/月刊/蓝图），窗口按屏幕自适应。后台仍由登录计划任务 `Daybook.exe daemon` 提供同步；关闭窗口只关界面，重新双击打开（已开则聚焦单实例）。新增 WebView2 持久存储 `data/webview`。**安装路径需为英文**（中文路径会弹提示）。`Daybook.exe open` 保留浏览器备用入口。

> **1.0.4（2026-12-29）**：微信视觉读取按**实际屏幕工作区与微信窗口**自适应：不再硬把微信窗口设成 2561×1529（小屏/高 DPI 会超出屏幕）；工作区适配后，用整窗截图 OCR 找群标题行、用全宽输入区水平边界校准消息区 content-left/top/bottom（失败回退旧比例）。窗口标题支持 微信 / WeChat / Weixin；正文 OCR 空结果自动用灰度+对比度增强重试。详见「1.0.4 微信视觉读取：窗口与分区自适应」。

> **1.0.5（2026-12-29）**：修小屏浅色主题下已显示同名群聊结果却报「已识别群聊分区标题，但没有与群名相符的候选」：① 各 OCR pass 的合并结果现在也用于匹配（此前只做失败 hint）；② 新增**常规搜索区域**的锐化灰阶 pass（宽区域锐化保留）；③ 候选行前面被 OCR 多读 1–4 个噪声字（如 `是和示例聊吧`）时，只要完整群名包含在候选里也接受（后续群名+人数 header 仍是硬门）。

> **1.0.6（2026-12-29）**：20 轮极端窗口压测发现并修复：找窗跳过 `WeChatAppEx.exe` 内置浏览器（`Chrome_WidgetWin_0` 标题也叫「微信」）；header 兜底框扩到 70%×25% 并自适应放大；`valid_title` 容忍人数括号/数字 OCR 噪声（如 `代表 0 04 ）`）；`layout_join` 不再对 checkpoint 恢复的普通 str 崩溃；滚动步长按可见行数 30% 设置（1280×720 实测 11 行→3 notch，原固定16→相邻页 shared0）。20 轮真实读取：**174/240；大窗全 12/12**，小窗/窄/超高窗口仍有失败。

## 主要功能

- **群消息到待办**：QQ（`chatlog-keeper` 只读导入）与微信群（本机窗口 OCR）的增量读取；只整理启用的群。
- **可核对的结构化任务**：每条事项带标题、动作、步骤、截止/开始时间、分类、原文证据与来源；不确定的信息进入「待确认」。
- **个人简报**：按紧急、变更、待核对、新增汇总，点开可跳回任务详情。
- **四页导航**：概览、日历、任务清单、时间沙盘；刷新回到概览。
- **时间沙盘**：结合可用时间、课程、已排计划、资源、前置依赖、通勤、截止时间与收工时间，试算「今晚几点能收工」和未来七天安排；先预览/对比，确认后才进入个人计划。
- **七日负荷**：用「任务天气」看每天有多忙，找到需要提前安排的日子。
- **提前准备**：从考试、面试、会议等日程生成准备步骤，准备完成后原日程仍留在日历。
- **重复任务 / 习惯**：每周、每月、每天重复；识别重复的手动记录并提议设为习惯。
- **课表**：本地 PDF 课表预览导入（常见本科课表版式，导入前可逐项修改）与 ICS 导入。
- **资源与通勤**：任务间步行时间、独占资源、前置依赖与压力测试。
- **搜索 / 筛选 / 批量操作 / 撤销**：按文字、来源、状态、时间筛选；多选完成、稍后、忽略，可撤销。
- **提醒与备份**：到期提醒、收件箱、自动/手动备份、恢复、任务 JSON 导出。
- **四套界面主题**：莱茵、轨道、月刊、蓝图；概览与日历各有配套主视觉。
- **动态插画**：设置 → 界面主题 → 动态视觉可选「完整 / 轻量 / 静态」，尊重系统「减少动态效果」；月刊可选昼夜配色。

## 界面预览

四套主题的**概览**各有不同的设计语言：莱茵看今日焦点、轨道看倒计时与七日负荷、月刊看头版式日程、蓝图看一周负荷。

| 莱茵 · 今日焦点 | 轨道 · 倒计时与负荷 |
|:---:|:---:|
| ![莱茵概览](assets/overview-rhine.jpg) | ![轨道概览](assets/overview-orbit.jpg) |
| 月刊 · 纸质头版 | 蓝图 · 一周负荷 |
| ![月刊概览](assets/overview-folio.jpg) | ![蓝图概览](assets/overview-blue.jpg) |

四主题总览：[assets/overview-four-themes.jpg](assets/overview-four-themes.jpg)。截图来自 `examples/demo_20261228/` 的虚构演示数据。

## 快速开始

### 前置条件

- Windows 10/11；Python 3.11+。
- 一个可用的模型 API Key（用于消息与手动录入的 AI 解析）：支持 DeepSeek，也支持 OpenAI 兼容供应商，可在网页「设置 → 模型 API」里选择并填写。没有 Key 时仍可打开界面和运行纯计算/测试，但无法进行模型抽取。
- 微信群 OCR 需要已登录的 Windows 微信、中文 OCR 语言包和未锁屏的桌面。
- QQ 导入依赖随仓库附带的 [tools/chatlog-keeper](tools/chatlog-keeper/)；其说明见该目录的 README。

### 安装与启动

在 PowerShell 中，从仓库根目录执行：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

Copy-Item .env.example .env
# 编辑 .env，至少填写 NOTICE_PARSER_DEEPSEEK_API_KEY；也可启动后在设置→模型 API 里填

Copy-Item config\profile.example.json config\profile.json
# 按自己的情况编辑 config\profile.json（可选但推荐；也可启动后从设置→用户档案导入）

.\.venv\Scripts\python.exe -m notice_app daemon
```

浏览器打开 **http://127.0.0.1:8765/**；或运行 `.\.venv\Scripts\python.exe -m notice_app open`。首次启动会在 `data/` 下创建 SQLite 数据库与备份目录。

只启动网页、不启用后台同步线程（调试用）：

```powershell
.\.venv\Scripts\python.exe -m notice_app daemon --no-worker
```

如需终端命令 `notice-assistant` / `notice-parser`，可在激活的虚拟环境中执行 `pip install -e .`；以下示例均使用等价的 `python -m` 形式。

### 环境变量

`.env.example` 已带注释，常用项：

| 变量 | 说明 |
|---|---|
| `NOTICE_PARSER_DEEPSEEK_API_KEY` | 必填。自己的 DeepSeek API Key；不会写进仓库。也兼容 `DEEPSEEK_API_KEY`。 |
| `NOTICE_PARSER_PROVIDER` | 供应商预设 id；默认 `deepseek`，在网页保存模型设置时自动维护。 |
| `DEEPSEEK_BASE_URL` | OpenAI 兼容接口基址；默认 `https://api.deepseek.com`，自定义供应商时在网页里填写。 |
| `DEEPSEEK_MODEL` | 模型名，默认 `deepseek-flash`。 |
| `DEEPSEEK_THINKING` / `DEEPSEEK_MAX_TOKENS` / `DEEPSEEK_TIMEOUT_SECONDS` | 解析模型行为。 |
| `NOTICE_ASSISTANT_PORT` | 本地网页端口，默认 8765。 |
| `NOTICE_ASSISTANT_DB` | 可选，自定义 SQLite 路径（默认 `data/notice_assistant.sqlite3`）。 |
| `CHATLOG_KEEPER_SRC` / `CHATLOG_KEEPER_BIN` | QQ 导入工具的位置（按 `tools/chatlog-keeper` 的说明配置）。 |
| `NOTICE_SYNC_OVERLAP_SECONDS` / `NOTICE_INITIAL_LOOKBACK_SECONDS` | 同步窗口参数。 |

**不要提交 `.env`。** 它和 `data/`、`logs/`、`.cache/`、`config/profile.json` 等已在 `.gitignore` 中。

### 模型 API、供应商与用户档案（1.0.1）

- 右上「设置」顶部有 **可修改设置** 与 **运行状态** 两个页签；每次打开都回到「可修改设置」顶部。同步状态、监听群、用量、备份列表、诊断在「运行状态」里。
- **设置 → 可修改设置 → 模型 API**：供应商可选 DeepSeek 官方、OpenAI、通义千问（阿里云百炼）、Kimi（月之暗面）、智谱 GLM、硅基流动 SiliconFlow、OpenRouter，或“自定义 OpenAI 兼容接口”。预设会填只读 Base URL；自定义时可自己填写 `base_url`。
- 填该供应商的 API Key 后点 **获取模型** → 从返回模型下拉选一个（也可手动填模型名）→ **保存并应用**。当前同步与手动录入立即使用新设置，不用重启。接口不提供 `/models` 或网络失败时会提示，仍可手填模型。
- Key 只保存在本机 `.env`；页面、`/api/state`、诊断不回显。旧的手动 `.env` 配置方式仍有效。
- **设置 → 可修改设置 → 用户档案 → 导入用户档案 JSON**：至少要有非空 `name`，`groups` 必须为对象。成功后原子写入 `config/profile.json`，旧档备份为 `config/profile.json.bak`，页面档案名立即更新。仍可手动使用 `config/profile.example.json`。

> **1.0.7（2026-12-29）**：动态视觉设置去掉「月刊插画随本地时间切换晨昏与昼夜」复选框——昼夜交替只有月刊有，现改为**固定自动开启**；旧存储 `notice-assistant.folio-daylight=0` 被忽略。其它三主题不设置昼夜 data 属性；动态视觉三档（完整/轻量/静态）保留。

> **1.0.8（2026-12-29）**：**模型 API 设置改为多供应商管理**——设置页只显示已添加的供应商卡片（当前高亮、余额、编辑/设为当前），点「添加供应商」打开独立弹窗配置；支持多供应商切换、编辑、删除，余额按供应商查询（DeepSeek 等）；API Key 不在页面回显。旧单供应商设置自动迁成第一张卡片。

> **1.0.9（2026-12-29）**：供应商弹窗选择预设后显示 **平台创建 API Key 跳转链接**；API Key 右侧**显示/隐藏小眼睛**；模型字段与“获取到的模型”合并为**单个可下拉/手填的模型输入**；用户档案可在应用内直接填写（姓名/班级/学院/专业/角色/组织/课程/兴趣/备注），不再必须做 JSON 上传；JSON 导入保留为高级入口。

> **1.0.10（2026-12-29）**：**群聊管理支持 微信群 / QQ 群 双平台**，两种群都能**删除**（停用并移出同步名单，保留任务、证据与同步进度；重新添加同一账号+群号或微信完整群名会恢复原记录，不会退出群聊）；QQ 群按「本人 QQ 号 + QQ 群号」添加。微信读取同步改进标题区域多缩放校准、长标题临时加宽窗口、翻页步长按正文高度、像素重合辅助核验。

## 1.0.10 群聊管理（微信 / QQ + 删除）与微信读取稳定性

- **群聊管理**：入口改名「群聊管理」，弹窗顶部切换「微信群 / QQ 群」。QQ 添加需要本人 QQ 号 + QQ 群号（只有一个已配置 QQ 账号时可留空账号）；QQ 可改名、启停、删除；微信群也有「删除」按钮。
- **删除不是退出群**：`archive_group` 只停用 source 并写 `removed_group:<id>` 从同步名单隐藏；保留 source ID、任务、证据与同步进度。重新添加同一账号+群号（QQ）或微信完整群名会恢复原 source 并重新启用，不会退出群聊。
- **后台**：新 `/api/qq/group/add|rename|toggle|delete`；`serialize_source` 给 QQ 群返回 `group_number`；`store.list_sources` 过滤归档；`Store.archive_group`；同步过程中仍禁止修改名单，添加/暂停/改名不会唤醒读取。
- **微信读取**：`header_is_group` 不再接受长群名的后缀匹配；标题区域按 DPI/标题带多缩放识别；长标题失败后临时加宽窗口读取，`_restore_read_width` 在下次/结束时恢复；`_page_step` 按正文可用高度限步长；`remember_pane` + `pixel_overlap` 辅助核验稀疏页面；换行变化时 `resume_index` 允许整段唯一完整匹配；`bridge` 带 remaining 计数不再回到原点；标题帧不稳定时多等一次再判定。
- **验证**：原仓库 **550 tests /102.680s OK**；公开快照 **547 tests /104.028s OK(skipped=1)**。1.0.10 记录称历史 26 张标题失败截图有 14 张可直接恢复识别；余下 12 张长标题已在截图中截断，需真实微信窗口重新展开验证；未修改实际群聊。

## 1.0.9：配置体验（供应商链接/眼睛/模型合一）+ 应用内用户档案

- 供应商预设加 `api_key_url`（DeepSeek/OpenAI/通义/Kimi/智谱/硅基流动/OpenRouter），弹窗显示“前往……创建 API Key ↗”；API Key 旁「显示/隐藏」按钮切换 type 并保留值。
- 模型字段加 datalist；删除单独“获取到的模型”select；获取模型后填充 datalist 并自动选首个。
- 用户档案新增 `#profile-dialog` 表单、`POST /api/profile/fields`（保留原 groups/未知键）、state `settings.profile_fields`；原 JSON 导入保留为高级入口。
- 公开 config 实际只有 `profile.example.json` 一个示例；未找到第二个。AI 主动从对话学习关键词未做（先做应用内表单）。
- 验证：原 545 tests OK，公开 542 tests OK(skipped=1)；Playwright 验证链接、眼睛、datalist、档案保存。

## 1.0.8：模型 API 多供应商卡片 + 独立配置弹窗 + 余额

- 设置→模型 API 以卡片展示已添加供应商（显示名、模型、Base URL 域、当前使用徽章、余额、设为当前/编辑）；顶部「刷新余额」「＋ 添加供应商」。
- 新增/编辑在独立 `#llm-provider-dialog`：预设自动带出名称/URL、API Key、模型+获取模型、保存后设为当前、删除（当前不可删）。
- 后端 `notice_app/provider_profiles.py`：`app_meta.llm_provider_profiles` 存本地多供应商（含密钥，仅本机、不回传/不回显）；首次从旧单供应商自动迁移为 default 卡片；当前仍写 .env 保持旧调用路径兼容；旧 `/api/settings/model` 保留。
- 新路由 `POST /api/settings/providers/save|activate|delete|balance`；`/provider/models` 支持 profile_id 复用已存 Key。
- 余额 `fetch_provider_balance`：DeepSeek /user/balance、OpenRouter /credits、SiliconFlow /user/info、Kimi /users/me/balance；其它显示暂不支持。
- 验证：原 544 tests OK；Playwright（隔离8766）：1卡→添加OpenAI→2卡且自动当前→编辑DeepSeek名→切回；余额显示/不支持都正常。

## 1.0.7：动态视觉自动昼夜（移除复选框）

- `themes/motion.js` 不再读取/写入 `notice-assistant.folio-daylight`，移除 `cycle()` API；`updateSky()` 对月刊插画始终按本地时间计算 `dawn/day/sunset/night`（仍受 `document.hidden` 与 `prefers-reduced-motion` 等原逻辑约束）。
- `app.js` 移除 `#folio-daylight` checkbox 与标签；设置只保留动态视觉三档与当前模式说明。`themes/motion.css` 清理 `.motion-daylight` 控件样式；新增1条静态回归测试。
- Playwright：预置旧 `folio-daylight=0` → reload；rhine/orbit/blue 无 `data-daylight`，folio 为 `day`；设置 checkbox=0、动态按钮=3、旧文案不存在。

## 1.0.6：极端窗口 20 轮压测修复

- 20 个 16:9 / 16:10 / 4:3 及 5:4、3:4、10:3、9:16 窗口，每轮改微信 client 尺寸（跳过自动 fit）、逐群真实读取（不改 anchor、不调 AI）。
- 结果 174/240（72.5%）；大窗 2560×1440/3200×1800、1920×1200/2560×1600、1920×1440/2400×1800 全 12/12；小窗仍会 title_mismatch / page_gap / anchor_missing。微信最小高度 666，1024×576→1024×666，1600×480→1600×666。R17 900×1200 第一群1.26s窗口切换中止。
- 修：`find_main_window` 排除 Chrome_WidgetWin_*（WeChatAppEx 内置浏览器）并优先 Qt；`_header_ok_wide` 改 box(0,0,0.70,0.25)+自适应缩放；`valid_title` 容忍人数括号/数字 OCR 噪声；`layout_join` checkpoint 普通str安全返回None；滚动步长按可见行数×0.3（11→3 notch）+bridge×0.7。

## 1.0.5：微信搜索跨 OCR pass 合并匹配

- 实机录屏现象：小屏 1.0.4 搜群聊后分区已显示同名群，却报“已识别群聊分区标题，但没有与群名相符的候选”。
- 复现视频帧 OCR 发现不是“视角识别精度低/复杂字单个原因”：复杂字群名的绿色候选在彩色/灰度 pass 读不出，**常规搜索 box 的锐化灰阶**能读对（宽区域在 1918 屏上只放大 1.74x 不够）；常用字群名的候选则被 OCR 多读出 2 个前缀噪声字（如 `是和示例聊吧`、`过是示例聊吧`），旧 matcher 只认整行相等/前缀而拒掉。
- 修：新增常规搜索区域的 sharp pass；6 个 pass 的 OCR 行合并后再调用 `group_result_from_ocr`；`_result_name_matches` 允许“完整群名包含在候选里且额外噪声≤4字”（≥4字群名）。坐标均为原屏幕坐标可直接点击，header 群名+人数仍是硬门；旧的单 pass 成功路径优先，4 条新回归测试。

## 1.0.4：微信视觉读取窗口与分区自适应

- 旧逻辑把微信主窗口设成固定 2561×1529 客户端（开发机大屏校准），并按 `.185/.075/.865` 裁剪；对 1920×1080 / 1366×768 / 高 DPI 用户会窗口超出屏幕、裁剪比例错位。现改为：
  - `find_main_window()` 用 Win32 `EnumWindows` 找窗口（无需 OCR），标题支持 `微信` / `WeChat` / `Weixin`，不再强依赖 `Qt` 类名；仍按可见+面积取最大主窗口。
  - `fit_client_to_work_area()` 按微信所在显示器的 work area 取 `min(2561×1529, 可用区域)` 并居中（留边距/边框）；本机大屏仍 2561×1529，1920×1040 工作区会得到 1842×973。尺寸已适配且在屏内时不移动窗口。
  - 群标题通过硬校验后，`_header_anchor_box()` 用 OCR 标题行框校准 `content_left/content_top`；`detect_message_bottom_ratio()` 用整窗灰度行梯度找全宽输入区上边线作为 `content_bottom`。任一步不合理/失败就保留原比例。
  - `page()` 正常 OCR 返回空文本时，自动用灰度+autocontrast+1.25x 再识别一次；已有增强模式不变。
- 新增 9 条测试覆盖：工作区自适应、标题别名、header 锚点（整行/拆行）、全宽输入线检测与 fallback、真实截图校准、空 OCR 自动增强。

## 1.0.3：独立桌面窗口（WebView2，非浏览器）

- **双击 `Daybook.exe` = 独立应用窗口**：pywebview + Windows 内置 Edge WebView2，自带标题栏（应用图标 + 「DAYBOOK 通知助手」）和最小化/最大化/关闭；没有浏览器地址栏、标签页、收藏夹，也没有控制台黑窗。系统默认浏览器不会被调用。
- **后台服务不变**：登录计划任务 `NoticeAssistant` 仍运行 `DAYBOOK\Daybook.exe daemon`。窗口附着到已运行的服务；服务没运行时会在后台启动 `Daybook.exe daemon`。**关闭窗口时可选择最小化到托盘或退出应用**，可在设置中更改选择；再次双击重新打开；窗口已开时只激活原窗口（单实例窗口）。
- **标题栏美化 + 四主题联动**：原 Windows 深色模式黑色标题栏已去掉——启动时通过 DWM 设置为与页面一致的颜色，并由 `notice_app/web/desktop-shell.js` 监听 `notice-theme`、读取 `--masthead-bg` / `--masthead-ink` / `--line`，调用 pywebview JS API 实时重设标题栏底色/文字/边框。莱茵（浅灰奶油）、轨道（深墨绿）、月刊（纸色）、蓝图（品牌蓝）各有配色；另有应用图标（多尺寸 .ico）、Windows AppUserModelID（独立任务栏身份）与按屏幕自适应初始尺寸（1320×880 上限，最小 960×620）。
- **独立存储**：WebView2 持久存储位于 `data/webview`（`private_mode=False`），保存主题、动效、月历密度、方案核对记录与时间沙盘草稿；它与系统浏览器 localStorage 不互通、不自动迁移。
- **边界**：原生窗口的 pythonnet/WebView2 组件在**含中文的安装路径**无法加载；已加检测并在中文路径下弹窗提示把整个目录移到英文路径（如 `C:\DAYBOOK`），不会静默崩溃。`Daybook.exe open` 仍可用浏览器备用界面。
- **构建**：`pywebview==6.2.1` 加入运行依赖；`scripts/build_exe.ps1` 改为 PyInstaller `--windowed` + `--icon notice_app/web/assets/daybook.ico`，仍 onedir（`Daybook.exe` + `_internal`）。`Daybook.exe daemon` 继续可用作无控制台后台服务与计划任务。

## 1.0.2：课表 AI、路线删除、no-worker 与 Windows exe

> 注：1.0.3 起 `Daybook.exe` 双击改为独立 WebView2 桌面窗口，不再打开浏览器；本节保留 1.0.2 发布历史。

### 课表 AI 原始文件识别

- 进入 **时间沙盘 → 课表日历**，在「AI 智能识别课表（可用原始文件）」选文件：**PDF / TXT / MD / CSV / TSV / JSON / ICS / XLSX / DOCX**，≤5MB。本机提取文字后发送给当前配置的模型（不发送 API Key），由服务端严格校验、去重成与手填/PDF 同样结构的 `weekly_classes`。
- **精确周次**：`第10–16周` → `week_list=[10..16]`，只在第10周起排课；`1–8、10–16周`、单/双周也都保留。AI 只在文件明确时建议 `term_start`（第1周起始日）；输入框空时自动填入供核对。原后端 `expand_timetable` 按 `term_start + week_list` 精确筛周，解决“只有后半学期上课”的课。
- 有多个时段会拆多条；教师、教室、节次可一起识别。只有源文件只有节次时才用内置默认作息（08:00–21:20）；预览会提示核对。扫描/图片型 PDF 若提不出文字，会提示改用可复制文字的版本。
- 预览确认后点「加入本次临时课表」→ 如有差异再勾确认；**只写浏览器本地草稿，不写正式库**。原有专用 PDF 解析（不耗模型）和 ICS 导入仍在；AI 是通用兜底。预览/差异/移除现在同时覆盖 PDF 与 AI 导入课表。

### 路线删除

时间沙盘 → 任务与资源 → 步行路网：直达路线详情行有 **删除此方向**；编辑路线里可以 **删除该地点全部路线**（清理错地点/孤立节点）；路网标题旁 **清空全部路线**。都需确认、只改本地草稿并重算连通与估算。

### `--no-worker` 诊断与启动脚本

- `--no-worker` 只是“只开网页”的调试模式，不会创建同步线程。现在 `runtime.phase="no_worker"`，顶部/横幅明确说明“后台同步未启用”，**立即同步**按钮禁用并带原因；不再点完才误报“请用 daemon 模式运行”。
- `/api/sync`、`/api/visual/stop` 的 503 带 `code`：`worker_disabled` / `config_error` / `worker_unavailable`；`/api/health` 增加 `phase`、`worker_running`。
- 仓库新增正确的根目录 **`Start-Daybook.cmd`**：默认 `python -m notice_app daemon`（带 worker）。旧安装里未跟踪的旧 `Start-Daybook.cmd` 如果含 `--no-worker`，请直接用新文件覆盖或删除旧文件。
- 修了 `.env` 的 `NOTICE_ASSISTANT_PORT` 不生效：`main()` 先加载 .env 再构造 argparse 默认值。

### Windows 可执行文件（onedir）

- 公开发布包 `daybook-1.0.2-win-x64.zip`：解压后 `Daybook.exe` 与 `_internal\` 必须放同一目录（不要只搬 exe）。双击 `Daybook.exe` 无参数默认运行完整 daemon（含 worker），打印地址，约 2.5 秒后自动打开 `http://127.0.0.1:8765/`。黑色控制台是本机服务窗口，关闭=停止服务。
- 如果计划任务/已有进程已在运行，再双击 `Daybook.exe` 会先查 `/api/health` 确认是本服务，直接打开本地页面并退出，不再抢端口或数据库锁。计划任务可用 `Daybook.exe daemon` 参数静默启动，不自动打开浏览器。
- 数据在 exe 同目录 `data/`，`.env`/`config/` 也放旁边；升级时保留它们。首次可只开网页，在「设置 → 模型 API」填 Key→获取模型→保存，不必手改 `.env`。
- 未做代码签名，SmartScreen 可能提示未知发布者。exe 内包含网页、手动录入、课表 AI、微信视觉 OCR 等；**QQ 只读导入**需要 Python 版 + chatlog-keeper（或 `CHATLOG_KEEPER_BIN` 指向外部导出器），该 exe 不捆绑源码导出器。
- 复现：`pip install -r requirements-build.txt`（PyInstaller 6.22.3）后运行 `powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1`，入口 `scripts/daybook_exe.py`，输出 `dist\daybook-<version>-win-x64\`。用 **onedir** 而非 onefile：onefile bootloader 在含中文的 exe 路径会报 `Could not create temporary directory!`，onedir 已验证中英文路径都能启动。

## 接入消息来源

### QQ 群

1. 按 [tools/chatlog-keeper](tools/chatlog-keeper/) 的 README 在本机准备好只读聊天导入环境。
2. 可用以下命令查看帮助、发现本机会话并添加来源：

```powershell
.\.venv\Scripts\python.exe -m notice_app sources --help
.\.venv\Scripts\python.exe -m notice_app sources discover
.\.venv\Scripts\python.exe -m notice_app sources add --source qq --account-id <账号> --conversation-id <会话> --name <显示名>
.\.venv\Scripts\python.exe -m notice_app sources list
```

也可以在网页的「管理微信群 / 来源管理」中查看并启停已配置来源。

### 微信群（本机窗口 OCR）

```powershell
.\.venv\Scripts\python.exe -m notice_app sources add-visual --name "课程通知群"
```

- 只读取白名单中的完整群名（不含末尾人数）；可在网页中启用、停用、改名。
- 读取时会把微信主窗口切到前台、打开指定群并逐屏向上 OCR；**可能改变消息已读状态；读取期间请不要操作鼠标键盘**。
- 仅适用于已登录、未锁屏且保持登录的微信窗口；没有可见时间的文字不会拿来冒充发送时间。
- 不发送消息、不点链接、不读取私聊。OCR 可能识别错字/少行；不确定时进入待确认或报错。

### 同步触发

默认**登录 Windows 后自动执行一轮**，之后只由用户在网页点击「立即同步」或命令手动触发；没有定时轮询。手动触发一次（后台 daemon 没运行时）：

```powershell
.\.venv\Scripts\python.exe -m notice_app sync-once
```

网页每 3 秒只刷新本地状态，不触发采集；提醒线程只读本地数据库，不联网。

## 使用指南

### 概览

打开/刷新默认进入概览。顶部看今日安排、个人简报、重大事项倒计时、七日负荷；各主题概览分别强调不同的今日焦点。概览下方的「简报与详情」保留完整列表、同步详情与明细日历入口。点击概览上的日期可回到今天（即使之前翻过其他月份）。

### 日历

- 月历 / 周历 / 分时视图随主题不同。**点格子任意空白只选中日期**，每格右上角 **展开** 才查看当日全部安排（四主题一致）。
- 点击任务可进入任务清单详情，并可「返回概览」。
- 没有具体时刻的安排在蓝图周历中单独列出。

### 任务清单

- 顶部按两组查看：「时间范围」今天 / 近 7 天 / 全部日期；「快捷视图」待确认 / 仅日程 / 已完成·历史。顶栏下有“当前位置”和“← 回到概览”。
- 可按关键词、来源、状态、时间筛选；多选后批量完成/稍后/忽略，可统一撤销。
- 卡片支持编辑标题、动作、步骤，用自然语言改时间/重复；查看原文与修改记录。
- 「提前准备」会为考试/面试/会议等日程生成准备清单。
- 手动录入入口在右上角；无法解析时仍会把原文保留为待确认，不丢内容。

### 时间沙盘

1. 在「时间沙盘」中检查默认每日可用时段（08:00–23:00，可逐日修改，也可留出午休或设为休息）。
2. 打开课表/安排资源/设置地点间步行时间；安排有依赖或需独占资源的事项。
3. 在「今晚几点能收工」拖动目标时间，或看「对比与采用」里的最早收工与留余量两种策略。
4. 查看新增任务带来的冲突、缺口与排程方案；**只有勾选确认并点「采用方案」才写入个人计划**。
5. 方案比较、压力测试与收工试算都是本地计算；不修改正式截止时间。

### 主题与动效

- 设置 → 可修改设置 → 界面主题：**莱茵 / 轨道 / 月刊 / 蓝图**。
- 设置 → 可修改设置 → 动态视觉：**完整 / 轻量 / 静态**；系统开启「减少动态效果」时自动使用静态。
- 月刊可单独启用昼夜配色（晨光 / 白昼 / 日落 / 夜景）。
- 偏好只保存在当前浏览器；修改主题源文件后运行 `python scripts/build_themes.py`，并用 `--check` 校验。

### 提醒、备份与恢复

- 设置里可开关到期提醒，查看收件箱与通知记录。
- 设置 → 数据与备份：立即备份、查看备份、恢复、导出任务 JSON。
- 自动备份位于 `data/backups/`；恢复前会自动再留一份安全备份，并检查 SQLite 完整性。

## 演示数据与发布影片

- `examples/demo_20261228/fixture.json`：31 条**虚构**校园事项、5 个虚构群、分类规则与提前准备模板；用于截图与发布片。
- 它**不会在应用启动时自动加载**，也没有写入任何真实数据库。
- 用途说明见 [examples/demo_20261228/README.md](examples/demo_20261228/README.md)。
- `media/daybook-promo-1080x1920-60fps.mp4`：2 分 07 秒发布演示片（1080×1920、60fps、H.264 + AAC）；BGM 为 Fulton Lee — Lottery，121 BPM 对齐；BGM 署名与发布文案见 [media/README.md](media/README.md)。
- 封面与四主题截图在 `assets/`；截图中的任务/群名都是演练数据。

## 数据与隐私

- 数据保存在本机 `data/notice_assistant.sqlite3`；服务只绑定 `127.0.0.1`。
- **被请求分析的相关消息与必要档案会发送给 DeepSeek** 用于 AI 抽取；API Key 只读取自本机 `.env`。如果不想发送到外部模型，请不要启用同步/手动解析。
- 微信群 OCR 截屏不保存到磁盘；识别出的文字才进入本地消息库并在需要时送模型。
- `data/`、`logs/`、`.env`、`.cache/`、`config/profile.json`、`out/`、`.runtime/` 等都被 `.gitignore` 排除，切勿外传。
- 分享或反馈问题前，请用「诊断 → 复制诊断信息」或在设置里导出前自行检查是否包含敏感文字；不要直接贴数据库、原始聊天或 `.env`。
- 本仓库是脱敏快照：不包含原有个人数据库/日志/截图，旧 Git 历史也未带入（只做新的公开快照提交）。

## 测试

公开快照当前已通过：

- Python：**547 tests OK（skipped=1）**（`unittest discover -s tests -q`；公开快照移除了 3 条依赖私人 PDF/旧交接文件的测试；1.0.1 新增 10 条档案/模型 API/供应商测试与 2 条短群名 OCR 测试；1.0.2 新增 5 条 AI 课表测试 + 1 条 worker 诊断测试；1.0.3 新增 8 条桌面窗口测试；1.0.4 新增 9 条微信视觉自适应测试；1.0.5 新增 4 条微信搜索 OCR 容错测试；1.0.6 新增 3 条窗口/header/滚动与 checkpoint 回归测试；1.0.7 新增 1 条“动态视觉无切换复选框”回归测试；1.0.8 新增 3 条多供应商/余额 API 测试；1.0.9 新增 1 条应用内档案字段测试；1.0.10 新增 1 条群聊生命周期 + 4 条微信标题/翻页/像素回归测试）。
- 时间沙盘 JS：**18/18**（`node --test tests\js\planner_sync.test.mjs`）。
- 主题构建检查：`python scripts\build_themes.py --check` → 0。
- 浏览器 E2E：`node tests\e2e\calendar_themes.cjs` → 四主题 + 动效/偏好通过。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -q
node --test tests\js\planner_sync.test.mjs
.\.venv\Scripts\python.exe scripts\build_themes.py --check
node tests\e2e\calendar_themes.cjs   # 需 Playwright + Edge（另装）
```

`tests/e2e/pdfdraft_ui_e2e.mjs` 是隔离临时库的 PDF 草稿冲突浏览器回归；需自行安装 Playwright 并设置 `PDFDRAFT_PYTHON`。

## 项目结构

```text
daybook-notice-assistant/
├─ notice_app/             本地网页服务、SQLite Store、同步/OCR、四主题前端
│  ├─ planner/             时间沙盘（约束、求解、验证、试算服务）
│  ├─ web/                 概览 / 日历 / 任务清单 / 时间沙盘 / 四主题
│  └─ web/themes/          主题源文件与 motion 动效层
├─ notice_parser/          DeepSeek 抽取、提示词、证据/时间校验
├─ tools/chatlog-keeper/   QQ 只读导入器（其自身 LICENSE）
├─ examples/demo_20261228/ 纯虚构演示快照
├─ assets/                 演示截图与封面
├─ media/                  发布演示片与媒体说明
├─ THIRD_PARTY_NOTICES.md  开源项目、版本、用途与许可证
├─ tests/                  离线 Python/JS/浏览器测试
├─ scripts/                主题构建与 Windows 自启动脚本
├─ config/profile.example.json
├─ .env.example
├─ requirements.txt
└─ pyproject.toml
```

## 已知边界

- 面向 Windows 的本地个人工具；没有云端账号、同步、移动端或多人权限系统。**不是上架的云服务**。
- 消息抽取依赖 DeepSeek，网络与模型输出都可能出错；所有结论请以原文证据和人工确认为准。
- 微信视觉读取会被窗口遮挡/锁屏/键鼠操作中断，OCR 也可能错字或漏行；不能保证读到群里的全部历史。
- PDF 课表解析按常见本科课表版式设计，导入前必须在预览中核对；默认作息的钟点可在界面逐条修改。
- 演示片使用了用户自行提供的 Fulton Lee — Lottery；发布时请保留署名并遵守平台版权规则。
- 这是一份自用工具的公开快照，不提供商业 SLA 或任何形式的适用性保证。

## 开源项目与致谢

完整清单、版本与许可证：**[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**。概览：

- **随仓库分发**：**chatlog-keeper**（QQ 只读导入，MIT，Copyright © 2026 labazhou2024）本地修改版；原许可证保留在 `tools/chatlog-keeper/LICENSE`。
- **直接运行依赖**：python-dotenv、pycryptodome、NumPy、python-zstandard、Pillow、pdfplumber、pywin32、WinRT Python 绑定（Windows OCR）；传递依赖含 pdfminer.six、pypdfium2 等。
- **开发/测试/视频制作**：Playwright（Apache-2.0）、Node.js（MIT）、@napi-rs/canvas（MIT）、FFmpeg（按其构建许可）、Python（PSF License）、Noto Sans SC / Noto Serif SC（SIL OFL 1.1）。
- **非开源素材**：BGM 为 Fulton Lee — Lottery（版权归原权利人，片尾与 `media/README.md` 已署名；未随仓库分发音频文件）。

各项目版权归各自作者所有；许可证以对应发行物/仓库原文为准。本项目自身暂未附开源许可证。

**特别致谢**：感谢舍友 **lhc**、好友 **lzy** 在测试中提出的意见与建议。

## 许可

本项目暂未附带公开开源许可证，默认保留所有权利。若要复用、二次分发或商用，请先联系仓库所有者。

## 版本

- **1.0.0** — 2026-12-28：四页导航、四主题概览/日历、动态插画、四主题概览重设计、时间沙盘与发布演示片。详见 [RELEASE_NOTES_1.0.0.md](RELEASE_NOTES_1.0.0.md)。
- **1.0.1** — 2026-12-28：设置分区与模型 API 供应商/获取模型、用户档案导入、微信入口与全局进度条、OCR 自适应与短群名容错、任务视图分组、当前位置条、四主题日历整格选日/右上展开、月刊周末对比度、轨道外盘中心、地点栏误触、红点与禁用光标等可用性修复。详见 [RELEASE_NOTES_1.0.1.md](RELEASE_NOTES_1.0.1.md)。
- **1.0.2** — 2026-12-29：课表 AI 原始文件识别与精确周次（后半学期）、路线删除、`--no-worker` 明确诊断与正确启动脚本、`.env` 端口生效与 Windows onedir exe。详见 [RELEASE_NOTES_1.0.2.md](RELEASE_NOTES_1.0.2.md)。
- **1.0.3** — 2026-12-29：独立 WebView2 原生桌面窗口（非浏览器）、四主题联动标题栏、自适应窗口/图标/任务栏身份、WebView2 持久存储。详见 [RELEASE_NOTES_1.0.3.md](RELEASE_NOTES_1.0.3.md)。
- **1.0.4** — 2026-12-29：微信视觉读取的显示器工作区自适应、整窗 OCR 标题/输入区边界校准、WeChat/Weixin 标题识别与正文 OCR 自动增强。详见 [RELEASE_NOTES_1.0.4.md](RELEASE_NOTES_1.0.4.md)。
- **1.0.5** — 2026-12-29：小屏高亮搜索结果的跨 OCR pass 合并匹配（normal/灰度/宽区域/锐化），修复“已识别群聊分区标题但无相符候选”。详见 [RELEASE_NOTES_1.0.5.md](RELEASE_NOTES_1.0.5.md)。
- **1.0.6** — 2026-12-29：20 轮极端窗口压测；排除 WeChatAppEx 内置浏览器、header 兜底、人数括号OCR容错、checkpoint layout guard、可见行数滚动步长。详见 [RELEASE_NOTES_1.0.6.md](RELEASE_NOTES_1.0.6.md)。
- **1.0.7** — 2026-12-29：动态视觉去掉月刊昼夜切换复选框，改为固定自动开启；移除旧 daylight localStorage 开关。详见 [RELEASE_NOTES_1.0.7.md](RELEASE_NOTES_1.0.7.md)。
- **1.0.8** — 2026-12-29：模型 API 多供应商卡片、独立配置弹窗、切换/编辑/删除与余额查询。详见 [RELEASE_NOTES_1.0.8.md](RELEASE_NOTES_1.0.8.md)。
- **1.0.9** — 2026-12-29：供应商弹窗平台链接、API Key 眼睛、模型 datalist 合并；应用内编辑用户档案。详见 [RELEASE_NOTES_1.0.9.md](RELEASE_NOTES_1.0.9.md)。
- **1.0.10** — 2026-12-29：群聊管理支持微信群/QQ群切换与删除（归档保留进度）；微信标题识别/翻页稳定性增强。详见 [RELEASE_NOTES_1.0.10.md](RELEASE_NOTES_1.0.10.md)。
