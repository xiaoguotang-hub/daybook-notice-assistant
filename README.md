<p align="center">
  <img src="notice_app/web/assets/daybook.png" width="76" alt="DAYBOOK">
</p>

<h1 align="center">DAYBOOK · 通知助手</h1>

<p align="center">把微信群和 QQ 群里的通知整理成待办与日程，随时回看原文。</p>

<p align="center">
  <strong><a href="https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/download/v1.2.8/Daybook-Setup-1.2.8-x64.exe">下载 Windows 安装包 · v1.2.8</a></strong>
  &nbsp; · &nbsp; <a href="https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.2.8">便携版与发布说明</a>
  &nbsp; · &nbsp; <a href="media/daybook-promo-1080x1920-60fps.mp4">看 2 分钟演示</a>
</p>

<p align="center">Windows 10 / 11 x64　·　内置 Python 和本地 OCR 模型　·　AI 解析需自备 API Key</p>

[安装与升级](#安装与升级) · [首次同步](#首次同步) · [使用指南](#使用指南) · [界面预览](#界面预览) · [常见问题](#常见问题) · [数据与隐私](#数据与隐私) · [源码运行](#源码运行)

> 群里又刷了几百条消息，我是不是忘了点啥？

比如班群发了考试通知。DAYBOOK 会把考试放进日历，你可以对照原文核实时间和教室，再点 **「提前准备」** 单独建一条复习待办。想把复习分到几个晚上，还可以开启任务排程。

![DAYBOOK 概览页的四种主题预览](assets/overview-four-themes.jpg)

### [v1.2.9 预发布版](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.2.9) · 微信历史位置核验

新版会结合消息时间、相邻文字和翻页画面，重新核对换行消息与重复回复。**在 1440×1080 桌面下，部分群仍可能触发七天补读。** 日常使用建议选择上方的 v1.2.8 正式版。试用前请退出程序并备份个人数据。详见 [试用说明](RELEASE_NOTES_1.2.9.md)。

### v1.2.8 · 微信从上次读到的位置继续

上次读过的群，为什么又要翻七天？微信缩放、文字换行或重复消息都可能让 DAYBOOK 找不到上次停下的位置。新版会重新识别同一画面，结合消息时间核对历史位置。仍无法定位时，会扩大补读范围。请保留原有群聊设置，重置定位会丢失历史位置。

在本机 10 个群的多分辨率测试中，直接匹配历史位置的比例从 32.4% 提升到 83.3%，七天补读从 35.6% 降到 2.7%。这是前 25 轮与后 15 轮的对比，实际表现受聊天内容和桌面布局影响。详见 [v1.2.8 更新说明](RELEASE_NOTES_1.2.8.md)。

### 第一次使用

- **首次使用有引导**　连接模型、添加群聊、确认同步。没有密钥时可以跳过，先手动记事。
- **七套主题**　引导随界面主题切换配色和插画。打开「设置 → 重新体验新手引导」，可以沿用现有模型和群聊。

## 安装与升级

**安装版**　运行 [Daybook-Setup-1.2.8-x64.exe](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/download/v1.2.8/Daybook-Setup-1.2.8-x64.exe)，按提示安装。安装完成后即可启动，以后从桌面或开始菜单打开 **DAYBOOK**。仅为当前用户安装，默认目录为 `%LOCALAPPDATA%\Programs\DAYBOOK`。

桌面窗口使用 Microsoft Edge WebView2 运行时。如果桌面组件加载失败，DAYBOOK 会尝试用默认浏览器打开本机页面。浏览器模式下可在「设置 → 通用设置」退出后台服务。微信读取还需要 Windows 简体中文 OCR。使用 QQ 时请另行配置本地导入器。安装包不含模型服务的账号、密钥或额度。

<details>
<summary><strong>已在使用旧版？查看升级、迁移和卸载说明</strong></summary>

先在「设置 → 数据与备份」创建备份，再右键 Windows 托盘里的蓝底三斜杠图标，选择退出。另存一份旧目录中的 `.env`、`config/`、`data/` 和自行配置的 `tools/`，直到确认新版本能正常使用。

| 使用方式 | 操作 |
| --- | --- |
| 更新安装版 | 退出旧版，运行新版安装包，沿用原安装目录。 |
| 从便携版迁入安装版 | 安装器不会自动查找其他目录。确保新旧两版都已退出，将旧目录的 `.env`、`config/` 和 `data/` 复制到新安装目录。若新目录已有个人数据，请先分别备份，避免互相覆盖。使用 QQ 的用户还需核对导入工具路径。 |
| 继续使用便携版 | 从 [v1.2.8 发布页](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.2.8) 获取 Windows x64 便携包，完整解压到有写入权限的目录。保持 `Daybook.exe` 和 `_internal/` 同级。升级时成套替换这两项，保留个人文件。 |

重启后核对监听群、任务和模型设置。卸载安装版会保留个人数据。若要彻底清除，请先确认备份，再手动处理安装目录中的个人文件。

</details>

## 首次同步

首次使用时，按引导连接模型、添加一个群，再决定是否立即同步。没有密钥也可以先跳过，使用手动录入。完成或跳过后，引导不会自动弹出。需要重看时，打开 **设置 → 重新体验新手引导**，已配置的模型和群聊可以直接沿用。

### 第一步　配置模型 API

打开「设置 → 模型 API」，选择服务商或填写兼容接口地址，输入自己的 API Key，获取模型列表或填写模型名。点 **「测试连接」**，通过后勾选「保存后设为当前供应商」并保存。更换供应商或接口地址时请重新输入对应密钥。

测试只向服务商发送固定短句，不保存表单。正式解析会发送相关消息和必要的个人档案。两者都可能产生费用。在同一页可查看今日模型用量。

可在「设置 → 用户档案」按需填写班级、课程或角色，帮助模型筛选与你有关的通知。

### 第二步　设置群聊监听

打开「群聊监听」，选一个近期有明确日期通知的群试读。**添加群不会立即读取消息。**

| 来源 | 使用前准备 | 如何添加 |
| --- | --- | --- |
| 微信 | 登录 Windows 微信，保持桌面解锁、微信主窗口可见。 | 点「添加微信群」，填写完整群名，去掉末尾的成员人数，保留群名本身的数字和符号。 |
| QQ | 按 [chatlog-keeper 中文说明](tools/chatlog-keeper/README.zh.md) 配置本机只读导入环境。 | 点「添加 QQ 群」，填写群名和群号。配置了多个账号时再填本人 QQ 号。 |

随时可以暂停、改名或删除监听群。删除只移除 DAYBOOK 中的同步来源，保留已有事项，也不会退出原群。

### 第三步　立即同步

点击 **「立即同步」**。微信读取会把客户端切到前台，自动搜索群名、核对标题并逐屏识别，可能改变消息的已读状态。

> **看到置顶提示窗时，请勿操作鼠标或键盘、切换窗口或锁屏。** 提示窗随读取结束自动关闭，后续 AI 分析期间可以正常使用电脑。如需中止，可在「群聊监听」选择「停止当前读取」。

完成后先看「群聊监听」中的「微信同步完整度」，再到「任务清单 → 待确认」核对时间、地点和适用对象。新增 0 条也可能是因为缺少可识别的发送时间、内容重复或没有符合条件的事项。重要通知和附件请回原群核实。

## 使用指南

| 想做什么 | 去哪里 |
| --- | --- |
| 记一件群聊以外的事 | 右上角「手动录入」支持自然语言。未写时间的事项会进入「待确认」。 |
| 看哪些通知有变化 | 在概览点「今日简报」或「未读简报」，还可以查看习惯建议和提醒收件箱。 |
| 看未来一周是否排得下 | 打开「日历工具」，查看七日负荷、倒计时、未定日期事项和明细月历。 |
| 为考试、面试或会议做准备 | 在日程里点「提前准备」，单独建立准备待办。无需开启排程，原日程时间保留。 |
| 整理任务 | 先选任务状态，再按日期、关键词、分类、来源或类型筛选。忽略的任务从列表、搜索和计数中隐藏，误操作可点提示中的「撤销」。 |
| 批量处理已完成任务 | 在「已完成」中选择或全选，点「一键清理」移出清单，或点「一键还原」恢复为未完成。跨页全选前先核对筛选范围。 |
| 设置提醒 | 「设置 → 到期提醒」可调整待办、日程和个人计划的提前提醒，以及每日汇总、免打扰和离线补发。修改后点「保存时间」。 |
| 调整托盘或登录后同步 | 「设置 → 通用设置 → 窗口与托盘」。启用自启动后，每次登录 Windows 自动同步一轮，此后需要手动同步。 |

<details>
<summary><strong>可选功能 · 任务排程与课表</strong></summary>

在「设置 → 通用设置」勾选「开启任务排程」。关闭后会隐藏入口，已有计划和提醒保留。

1. 先为未来七天设置可用时段，可按天调整，并留出午休或休息日。
2. 加入固定课表或其他安排。PDF 导入适配常见本科课表，请在预览中核对节次和时间，必要时逐条修改。
3. 选定今天希望结束任务的时间，对比不同排法的时间缺口和冲突。试算在本机完成，不改变原截止时间。
4. 核对后勾选确认，点「采用方案」才会写入个人计划。

</details>

## 界面预览

在「设置 → 界面主题」切换 **莱茵、轨道、月刊、蓝图、界园、潮汐、远岸**，动效可选完整、轻量或静态。

| 莱茵 · 今日焦点 | 轨道 · 倒计时与负荷 |
|:---:|:---:|
| ![莱茵概览](assets/overview-rhine.jpg) | ![轨道概览](assets/overview-orbit.jpg) |
| 月刊 · 纸质头版 | 蓝图 · 一周负荷 |
| ![月刊概览](assets/overview-folio.jpg) | ![蓝图概览](assets/overview-blue.jpg) |

喜欢山水画卷可以试试**界园**的月洞日签。**潮汐**用信号条显示每天的未完成数量，**远岸**用彩带和调频刻度串起一周安排。

<details>
<summary><strong>观看发布演示片 · 2 分 07 秒</strong></summary>

<p align="center">
  <a href="media/daybook-promo-1080x1920-60fps.mp4"><img src="assets/cover.jpg" width="320" alt="DAYBOOK 通知助手演示片封面"></a>
</p>

[打开演示视频](media/daybook-promo-1080x1920-60fps.mp4) · [演示数据说明](examples/demo_20261228/README.md) · [影片与配乐署名](media/README.md)

影片和截图展示早期版本，使用虚构的群聊和校园事项。正常启动不会加载演示数据。

</details>

## 常见问题

| 遇到的情况 | 建议操作 |
| --- | --- |
| 找不到托盘图标 | 查看 Windows 通知区域的隐藏图标和「通用设置 → 窗口与托盘」。单独运行后台服务时没有桌面托盘图标。 |
| 微信搜索结果里的长群名被省略 | 保留完整群名。「最常使用」可能包含联系人，长群名开头也可能相同。结果有歧义时请先手动核对目标群，关闭搜索框后点「读取当前群」。 |
| 提示群名找不到、标题不匹配 | 核对群名中的空格、数字、符号和同名结果，确认微信主窗口可见、系统已安装简体中文语言包与 OCR。绿色高亮文字有时会漏识别。 |
| 中途打断、翻页不连续或部分群待补读 | 在「微信同步完整度」点「仅补读失败的群」。有疑点时可点「重新识别可疑消息」，这会重新打开微信。 |
| 微信已读到消息，模型返回 401 或 403 | 到「模型 API」检查供应商、接口地址、密钥和权限，测试并保存。已有缓存时点「重新分析」，无需重置群定位。 |
| 模型返回 402、429 或超时 | 402 检查余额，429 稍后重试。超时先检查网络和接口地址，再测试连接。 |

打开「群聊监听 → 同步诊断」可查看同步错误日志、反馈记录或复制诊断信息。[提交问题](https://github.com/xiaoguotang-hub/daybook-notice-assistant/issues/new) 时请附 DAYBOOK 和微信版本、分辨率、显示缩放、复现步骤及脱敏错误码。请勿公开密钥、群名、聊天截图、数据库或完整日志。

## 数据与隐私

- 本地服务绑定 `127.0.0.1`，默认数据库为 `data/notice_assistant.sqlite3`。备份、升级时请妥善保管 `.env`、`config/`、`data/`、`logs/`、`.cache/` 和 `.runtime/`。
- 微信通过本机窗口 OCR 读取。未识别出发送时间的线索留在本机。使用外部模型进行同步或手动解析时，相关文本和必要的个人档案会发送给所选服务商。
- 在「设置 → 数据与备份」创建或恢复备份，也可导出任务 JSON。自动备份位于 `data/backups/`，恢复前会额外保存一份安全备份。备份与导出文件可能包含个人信息，请勿公开上传。

## 源码运行

<details>
<summary><strong>开发者指南 · Windows x64 与 Python 3.14</strong></summary>

开发前先退出占用同一端口的桌面版。在仓库根目录打开 PowerShell，创建虚拟环境并启动本地服务。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

if (-not (Test-Path .env)) { Copy-Item .env.example .env }
if (-not (Test-Path config\profile.json)) { Copy-Item config\profile.example.json config\profile.json }

.\.venv\Scripts\python.exe -m notice_app daemon
```

浏览器打开 **http://127.0.0.1:8765/**，也可以运行 `.\.venv\Scripts\python.exe -m notice_app open`。首次启动会在 `data/` 下创建 SQLite 数据库与备份目录。

单独调试网页时可关闭后台同步线程。

```powershell
.\.venv\Scripts\python.exe -m notice_app daemon --no-worker
```

如需终端命令 `notice-assistant` / `notice-parser`，可在激活的虚拟环境中执行 `pip install -e .`。以下示例均使用等价的 `python -m` 形式。

### 环境变量

`.env.example` 中列有常用配置项。

| 变量 | 说明 |
|---|---|
| `NOTICE_PARSER_DEEPSEEK_API_KEY` | 模型 API 密钥，可在设置里保存。也兼容 `DEEPSEEK_API_KEY`。 |
| `NOTICE_PARSER_PROVIDER` | 供应商预设 id，默认 `deepseek`，在网页保存模型设置时自动维护。 |
| `DEEPSEEK_BASE_URL` | OpenAI 兼容接口基址，默认 `https://api.deepseek.com`，自定义供应商时在网页里填写。 |
| `DEEPSEEK_MODEL` | 模型名，默认 `deepseek-flash`。 |
| `DEEPSEEK_THINKING` / `DEEPSEEK_MAX_TOKENS` / `DEEPSEEK_TIMEOUT_SECONDS` | 解析模型行为。 |
| `NOTICE_ASSISTANT_PORT` | 本地网页端口，默认 8765。 |
| `NOTICE_ASSISTANT_DB` | 可选，自定义 SQLite 路径（默认 `data/notice_assistant.sqlite3`）。 |
| `CHATLOG_KEEPER_SRC` / `CHATLOG_KEEPER_BIN` | QQ 导入工具的位置（按 `tools/chatlog-keeper` 的说明配置）。 |
| `NOTICE_SYNC_OVERLAP_SECONDS` / `NOTICE_INITIAL_LOOKBACK_SECONDS` | 同步窗口参数。 |

**不要提交 `.env`。** 它和 `data/`、`logs/`、`.cache/`、`config/profile.json` 等已在 `.gitignore` 中。

### 来源与同步命令

在 PowerShell 中将示例账号、会话 ID 和群名替换为实际值。QQ 需要先配置导入器。

```powershell
.\.venv\Scripts\python.exe -m notice_app sources --help
.\.venv\Scripts\python.exe -m notice_app sources discover
.\.venv\Scripts\python.exe -m notice_app sources add --source qq --account-id "账号" --conversation-id "会话ID" --name "显示名"
.\.venv\Scripts\python.exe -m notice_app sources add-visual --name "课程通知群"
.\.venv\Scripts\python.exe -m notice_app sources list
```

登录后自动同步需要先启用开机自启。也可以点击「立即同步」，或在后台服务未运行时手动执行一次同步。

```powershell
.\.venv\Scripts\python.exe -m notice_app sync-once
```

### 测试

修改主题源文件后先运行 `python scripts\build_themes.py`。以下命令分别检查 Python、任务排程、主题构建和浏览器交互。自动化测试无法覆盖所有微信版本、窗口布局和显示缩放组合。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -q
node --test tests\js\planner_sync.test.mjs
.\.venv\Scripts\python.exe scripts\build_themes.py --check
node tests\e2e\calendar_themes.cjs   # 需 Playwright + Edge（另装）
node tests\e2e\task_views.cjs
```

`tests/e2e/pdfdraft_ui_e2e.mjs` 是隔离临时库的 PDF 草稿冲突浏览器回归，需自行安装 Playwright 并设置 `PDFDRAFT_PYTHON`。

### 项目结构

```text
daybook-notice-assistant/
├─ notice_app/             本地网页服务、SQLite Store、同步/OCR、七主题前端
│  ├─ planner/             任务排程（约束、求解、验证、试算服务）
│  ├─ web/                 概览 / 日历 / 任务清单 / 任务排程 / 七主题
│  └─ web/themes/          主题源文件与 motion 动效层
├─ notice_parser/          模型抽取、提示词、证据/时间校验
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

</details>

## 许可与致谢

本项目供个人使用，暂未附带公开开源许可证，默认保留所有权利。复用、二次分发或商用前请联系仓库所有者。工具不提供跨设备同步。OCR 与模型可能漏读或误判，请自行核实重要事项。本项目不提供商业 SLA 或适用性保证。

- [第三方项目、版本与许可证](THIRD_PARTY_NOTICES.md) 列出开发、运行和内容制作依赖。各项目版权归各自作者所有，许可条款以对应发行物为准。
- 仓库随附本地修改版 [chatlog-keeper](tools/chatlog-keeper/README.zh.md)，用于 QQ 只读导入。Copyright © 2026 labazhou2024，保留 [MIT 许可证](tools/chatlog-keeper/LICENSE)。
- 本地 OCR 模型的来源及授权详见 [模型声明](notice_app/OCR_MODEL_LICENSES.md) 和 [Apache License 2.0](notice_app/OCR_LICENSE)。
- 发布演示片使用用户提供的 Fulton Lee《Lottery》，音乐版权归原权利人所有。详见[影片署名](media/README.md)。
- 特别感谢舍友 **lhc**、好友 **lzy** 参与测试并提出建议。

## 版本记录

- [v1.2.8](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.2.8) 改进微信历史位置匹配、群名核验和翻页衔接，减少七天补读。
- [v1.2.6](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.2.6) 修复头像干扰和年份拆分导致的微信群名误判，更新 Windows 安装包和便携版。
- [v1.2.1](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.2.1) 新增可重看的主题化新手引导，修复隐藏任务导致的备份校验失败。
- [v1.2.0](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.2.0) 新增 Windows 安装包和微信读取置顶提示，更新七套主题、群聊管理、任务清单与提醒设置。
- [v1.1.8](RELEASE_NOTES_1.1.8.md) 修复微信「最常使用」绿色群名漏识别，并在完整群聊分区查重同名群。
- [v1.1.7](RELEASE_NOTES_1.1.7.md) 修复微信「最常使用」分区绿色群名漏识别的问题。
- [v1.1.6](RELEASE_NOTES_1.1.6.md) 修复潮汐主题表盘偏移及暗色主题按钮/选中标签的对比度。
- [v1.1.5](RELEASE_NOTES_1.1.5.md) 修复任务排程滚动时「未来七天 / 任务排程」导航栏悬在屏幕中间的问题。
- [v1.1.4](RELEASE_NOTES_1.1.4.md) 新增界园、潮汐、远岸三款独立日历和主题动效，改进微信识别与手动核对流程。
- [v1.1.3](RELEASE_NOTES_1.1.3.md) 修复 Windows 托盘图标启动时未显示的问题。
- [v1.1.2](RELEASE_NOTES_1.1.2.md) 支持模型连接测试、配置即时生效、缓存重新分析和桌面托盘。
- [v1.1.1](RELEASE_NOTES_1.1.1.md) · [v1.1.0](RELEASE_NOTES_1.1.0.md) · [历史发布](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases)
