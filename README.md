<img src="notice_app/web/assets/daybook.png" width="64" alt="DAYBOOK">

# DAYBOOK · 通知助手

> 群里刷了几百条消息，我是不是又忘了点啥？

DAYBOOK 帮你从指定的微信群和 QQ 群里整理待办与日程。每条提取的事项都能回看原文。比如群里通知了下周的考试，你可以核对时间和教室，单独创建复习待办，再用「任务排程」看看这周哪几晚排得下。

**[下载 Windows x64 正式版 v1.1.8](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/download/v1.1.8/daybook-1.1.8-win-x64.zip)** · [v1.1.8 发布说明与校验文件](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.1.8) · [上一版 v1.1.7](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/tag/v1.1.7) · [全部版本](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases)

[安装与升级](#安装与升级) · [首次同步](#首次同步) · [常见问题](#常见问题) · [界面预览](#界面预览) · [使用指南](#使用指南) · [源码运行](#源码运行)

**使用前请留意**　任务和同步记录保存在本机。使用 AI 解析时，相关消息和必要的个人档案会发给你选定的模型服务商，可能产生费用。微信读取会操作前台窗口，可能改变消息的已读状态。

<p align="center">
  <a href="media/daybook-promo-1080x1920-60fps.mp4"><img src="assets/cover.jpg" width="380" alt="DAYBOOK 通知助手 发布演示封面"></a>
</p>

<p align="center"><a href="media/daybook-promo-1080x1920-60fps.mp4">观看 2 分 07 秒发布演示片</a>（1080×1920 · 60fps，含 BGM 与演示数据）</p>

## 安装与升级

1. 在 Windows 10 / 11 x64 上下载上方的 **daybook-1.1.8-win-x64.zip**。桌面版无需另装 Python。请保留系统的 Microsoft Edge WebView2 运行时。
2. 完整解压到有写入权限的英文路径，例如 `C:\DAYBOOK`。确保 `Daybook.exe` 和 `_internal` 在同一目录，双击 **Daybook.exe**。
3. 在任务栏右侧的通知区域或隐藏图标菜单里找到蓝底白色三斜杠。右键可以打开主界面、同步或退出。在「设置 → 通用设置 → 窗口与托盘」里选择关闭窗口后的行为。

**从旧版升级**　先退出旧版窗口和后台服务，备份 `.env`、`config/`、`data/` 和已有的 `tools/`。将新版解压到另一个目录，再成套替换旧目录的 `Daybook.exe` 和 `_internal`，保留原配置、数据和工具。启动后核对群聊列表和任务。

## 首次同步

### 1. 连接模型

打开「设置 → 模型 API」，选择服务商或填写兼容接口地址，输入自己的 API Key，获取模型列表或手动填写模型名。

- **测试连接**只发送固定短句，不发送聊天记录，也不会保存表单。测试会发起真实请求，可能产生少量费用。
- 测试通过后勾选「保存后设为当前供应商」，点击「保存」。已有多个配置时，可用「设为当前」切换。下一次请求就会使用新配置。
- 已保存的密钥不会回显。更换服务商或接口地址后，请重新输入对应密钥。
- 可在「用户档案」里填写与通知筛选有关的班级、课程或身份。只填写判断通知是否与你有关所需的信息。

### 2. 添加一个群

| 来源 | 准备工作 | 在「群聊监听」中操作 |
| --- | --- | --- |
| 微信 | 登录 Windows 微信，确认系统已安装简体中文 OCR，保持桌面解锁、微信主窗口可见。 | 输入完整群名，去掉末尾的成员人数，保留群名本身的数字和符号。 |
| QQ | 通用 ZIP 不含 QQ 导入器。先按 [chatlog-keeper 中文说明](tools/chatlog-keeper/README.zh.md) 准备本机只读导入环境。 | 填写群名和群号，若配置了多个账号，再填写本人 QQ 号。 |

「群聊监听」直接并排显示微信和 QQ 的群状态。展开底部「同步诊断」可查看错误日志、反馈记录和复制诊断信息。

先用一个近期有明确日期通知的群试读。暂时不看的群可以停用，长期不用的群可以从 DAYBOOK 中删除。删除来源不会退出微信或 QQ 里的群。

### 3. 核对结果

点击「立即同步」。读取微信时，程序会搜索群名、核对标题并逐屏识别消息。读取期间，微信所在屏幕底部会显示与主题配色一致的独立置顶提示窗，显示当前群序号和总数，不显示群名或消息。**这时请勿操作键鼠、切换窗口或锁屏。** 读取结束后提示窗会自动关闭，后续 AI 分析时可以正常使用电脑。 需要中止时可从「群聊监听」停止读取。

完成后先看「微信同步完整度」，再去「任务清单 → 待确认」对照原文核对时间、地点和对象。**新增 0 条不代表群里没有通知**。缺少可辨认的发送时间、消息重复或没有符合条件的事项，都可能让新增数量为零。

## 常见问题

| 遇到的情况 | 建议操作 |
| --- | --- |
| 找不到托盘图标 | 确认已双击 `Daybook.exe`，检查隐藏图标和「显示托盘图标」。单独运行 `daemon` 只启动后台服务。v1.1.3 修复了启动时图标偶尔不出现的问题。 |
| 微信搜得到群，DAYBOOK 却提示找不到群或标题不匹配 | 先核对完整群名和同名结果，再展开微信主窗口，确认群名与人数可见。搜索结果中的绿色高亮文字有时会被 OCR 漏读。请勿为了匹配而删掉群名中的编号。 |
| 搜索结果里的长群名显示为省略号 | 在 DAYBOOK 保留完整群名。程序会尝试用全名和后半段分别搜索，再核对完整标题和人数。如果无法确定唯一结果，请手动打开目标群，关闭搜索框，点「读取当前群」。 |
| 读取被中断、翻页不连续或部分群待补读 | 保持微信无遮挡，等窗口稳定后点「仅补读失败的群」。如果显示可疑消息，可用「重新识别可疑消息」复核，这会重新打开微信。 |
| 微信已读到消息，但 AI 报 401 / 403 | 到「模型 API」核对当前服务商、地址、密钥和权限，测试并保存。已有缓存时点「重新分析」，无需重新打开微信或重置群定位。 |
| 模型报 402、429 或连接超时 | 402 检查余额，429 稍后重试。超时先检查网络和接口地址，再测试连接。 |

v1.1.8 会在点选前核对两次群名与位置。在只有「最常使用」且下方可见「聊天记录」时，会尝试用本地模型复核单行绿色全名。自动打开可能改变同名联系人或群的已读状态。遇到重名或自动识别失败，请手动打开并核对群聊，再到「微信同步完整度」点击对应群的「读取当前群」。OCR 可能漏行或误读，重要通知请回群核对原文和附件。

仍有问题时，请在「设置 → 运行状态」查看错误信息。[提交问题](https://github.com/xiaoguotang-hub/daybook-notice-assistant/issues/new) 时请注明 DAYBOOK 和微信版本、分辨率、显示缩放、失败步骤和脱敏错误码。请勿上传 API Key、群名、原始聊天截图、数据库或完整日志。

## 界面预览

七套主题的**概览**各有不同的设计语言：莱茵看今日焦点、轨道看倒计时与七日负荷、月刊看头版式日程、蓝图看一周负荷；新增界园（粉青山水 · 东方志异）、潮汐（荧光几何 · 先锋工业）、远岸（暖色彩带 · 复古未来）。

| 莱茵 · 今日焦点 | 轨道 · 倒计时与负荷 |
|:---:|:---:|
| ![莱茵概览](assets/overview-rhine.jpg) | ![轨道概览](assets/overview-orbit.jpg) |
| 月刊 · 纸质头版 | 蓝图 · 一周负荷 |
| ![月刊概览](assets/overview-folio.jpg) | ![蓝图概览](assets/overview-blue.jpg) |

莱茵/轨道/月刊/蓝图四主题总览：[assets/overview-four-themes.jpg](assets/overview-four-themes.jpg)。截图来自 `examples/demo_20261228/` 的虚构演示数据。

## 使用指南

### 概览

七个主题的概览都在一屏内显示。点「今日简报」或「未读简报」打开消息中心，查看通知变更、习惯建议和提醒收件箱。在日历顶部点「日历工具」图标，可以查看明细月历、未定日期事项、倒计时和七日负荷。微信补读入口在「群聊监听 → 微信群」中。

### 日历

- 点击日期选中当天。查看全部安排时，使用日期格或当日安排附近的「展开」按钮。
- **界园**顶部画轴放置当日安排、月洞日签和重要倒计时。点月份签直接换月，支持农历的系统会在日格中显示农历。
- **潮汐**按周排列，每格信号条表示未完成安排数量，超过六条时看旁边的数字。选中日期后，侧栏列出当天安排。
- **远岸**以周为单位。调频刻度指示选中的日期，电平条对比本周每天的未完成条数。需要估算用时时，请看概览页的七日负荷。
- 点击任务可进入任务清单详情，并可「返回概览」。
- 没有具体时刻的安排在蓝图周历中单独列出。

### 任务清单

- 先选「全部」「未完成」「待确认」「已逾期」或「已完成」，再按日期或关键词查找。「筛选」里可以选分类、来源和类型。点「清除筛选」会保留当前状态。
- 忽略后，任务不再进入清单、搜索结果和计数。点提示里的「撤销」可以恢复。重复事项的「跳过本次」只影响这一次，想停止后续安排请选择「结束系列」。
- 选中多条事项可以批量完成、稍后处理或忽略，并可撤销批量操作。
- 在考试、面试或会议日程里选择「提前准备」，为复习或材料准备单独创建待办，保留原日程时间。
- 群聊以外的安排可以从右上角「手动录入」添加。

### 任务排程

排程默认关闭。在「设置 → 通用设置」勾选「开启任务排程」，主导航就会显示「任务排程」。取消勾选会隐藏入口，已有计划和提醒保留。单独创建复习待办无需开启排程。

1. 在「任务排程」中检查默认每日可用时段（08:00–23:00，可逐日修改，也可留出午休或设为休息）。
2. 打开课表/安排资源/设置地点间步行时间；安排有依赖或需独占资源的事项。
3. 在「今晚几点能收工」拖动目标时间，或看「对比与采用」里的最早收工与留余量两种策略。
4. 查看新增任务带来的冲突、缺口与排程方案；**只有勾选确认并点「采用方案」才写入个人计划**。
5. 方案比较、压力测试与收工试算都是本地计算；不修改正式截止时间。

### 主题与动效

- 在「设置 → 界面主题」中切换莱茵、轨道、月刊、蓝图、界园、潮汐或远岸，动态视觉可选完整、轻量或静态。
- 月刊随本地时间切换昼夜配色。系统开启「减少动态效果」时使用静态效果。

### 提醒、备份与恢复

- 在「设置 → 到期提醒」里，可分别设置待办和日程的两次提前提醒、个人计划的提前时间、每日汇总时间与范围、免打扰时段及离线补发。点击「保存时间」后生效。默认时间与旧版本保持一致。
- 鼠标停在带问号的设置项上可查看说明，也可直接点问号。
- 设置 → 数据与备份：立即备份、查看备份、恢复、导出任务 JSON。
- 自动备份位于 `data/backups/`；恢复前会自动再留一份安全备份，并检查 SQLite 完整性。

## 数据与隐私

- 本地服务绑定 `127.0.0.1`，默认数据库为 `data/notice_assistant.sqlite3`。备份同样可能包含敏感内容，请妥善保管。
- 微信通过本机窗口 OCR 读取。没有识别出发送时间的线索留在本机。使用 AI 抽取时，相关文字和必要档案会发送到当前配置的模型接口。
- 如果不希望向外部服务发送信息，请勿使用外部模型进行同步或手动解析。任务排程的排程试算在本机完成。
- 不要分享 `.env`、`config/profile.json`、`data/`、`logs/`、`.cache/` 或 `.runtime/`。

## 源码运行

以下命令适用于开发和调试。以下以 Windows x64 和 Python 3.14 为例，先退出占用同一端口的桌面版。

在 PowerShell 中，从仓库根目录执行：

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

if (-not (Test-Path .env)) { Copy-Item .env.example .env }
if (-not (Test-Path config\profile.json)) { Copy-Item config\profile.example.json config\profile.json }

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
| `NOTICE_PARSER_DEEPSEEK_API_KEY` | 模型 API 密钥，可在设置里保存。也兼容 `DEEPSEEK_API_KEY`。 |
| `NOTICE_PARSER_PROVIDER` | 供应商预设 id；默认 `deepseek`，在网页保存模型设置时自动维护。 |
| `DEEPSEEK_BASE_URL` | OpenAI 兼容接口基址；默认 `https://api.deepseek.com`，自定义供应商时在网页里填写。 |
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

## 演示数据与发布影片

- `examples/demo_20261228/fixture.json`：31 条**虚构**校园事项、5 个虚构群、分类规则与提前准备模板；用于截图与发布片。
- 它**不会在应用启动时自动加载**，也没有写入任何真实数据库。
- 用途说明见 [examples/demo_20261228/README.md](examples/demo_20261228/README.md)。
- `media/daybook-promo-1080x1920-60fps.mp4`：2 分 07 秒发布演示片（1080×1920、60fps、H.264 + AAC）；BGM 为 Fulton Lee — Lottery，121 BPM 对齐；BGM 署名与发布文案见 [media/README.md](media/README.md)。
- 封面与四主题（旧版）截图在 `assets/`；截图中的任务/群名都是演练数据。

## 测试

修改主题源文件后先运行 `python scripts\build_themes.py`。以下命令分别检查 Python、任务排程、主题构建和浏览器交互。自动化测试无法覆盖所有微信版本、窗口布局和显示缩放组合。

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

## 使用限制

- 目前只支持 Windows 本机个人使用，不提供跨设备云同步。模型提取的时间、地点及适用对象需要人工核对。
- PDF 课表解析按常见本科课表版式设计，导入前必须在预览中核对；默认作息的钟点可在界面逐条修改。
- 演示片使用了用户自行提供的 Fulton Lee — Lottery；发布时请保留署名并遵守平台版权规则。
- 这是一份自用工具的公开快照，不提供商业 SLA 或任何形式的适用性保证。

## 开源项目与致谢

完整清单、版本与许可证：**[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**。概览：

- **随仓库分发**：**chatlog-keeper**（QQ 只读导入，MIT，Copyright © 2026 labazhou2024）本地修改版；原许可证保留在 `tools/chatlog-keeper/LICENSE`。
- **直接运行依赖**：python-dotenv、pycryptodome、NumPy、python-zstandard、Pillow、pdfplumber、pywin32、WinRT Python 绑定（Windows OCR）；另有 ONNX Runtime 等依赖，传递依赖含 pdfminer.six、pypdfium2 等。
- **开发/测试/视频制作**：Playwright（Apache-2.0）、Node.js（MIT）、@napi-rs/canvas（MIT）、FFmpeg（按其构建许可）、Python（PSF License）、Noto Sans SC / Noto Serif SC（SIL OFL 1.1）。
- **非开源素材**：BGM 为 Fulton Lee — Lottery（版权归原权利人，片尾与 `media/README.md` 已署名；未随仓库分发音频文件）。

各项目版权归各自作者所有；许可证以对应发行物/仓库原文为准。本项目自身暂未附开源许可证。

**特别致谢**：感谢舍友 **lhc**、好友 **lzy** 在测试中提出的意见与建议。

## 许可

本项目暂未附带公开开源许可证，默认保留所有权利。若要复用、二次分发或商用，请先联系仓库所有者。

## 版本记录

- [v1.1.8](RELEASE_NOTES_1.1.8.md) 修复微信「最常使用」绿色群名漏识别，并在完整群聊分区查重同名群。
- [v1.1.7](RELEASE_NOTES_1.1.7.md) 修复微信「最常使用」分区绿色群名漏识别的问题。
- [v1.1.6](RELEASE_NOTES_1.1.6.md) 修复潮汐主题表盘偏移及暗色主题按钮/选中标签的对比度。
- [v1.1.5](RELEASE_NOTES_1.1.5.md) 修复任务排程滚动时「未来七天 / 任务排程」导航栏悬在屏幕中间的问题。
- [v1.1.4](RELEASE_NOTES_1.1.4.md) 新增界园、潮汐、远岸三款独立日历和主题动效，改进微信识别与手动核对流程。
- [v1.1.3](RELEASE_NOTES_1.1.3.md) 修复 Windows 托盘图标启动时未显示的问题。
- [v1.1.2](RELEASE_NOTES_1.1.2.md) 支持模型连接测试、配置即时生效、缓存重新分析和桌面托盘。
- [v1.1.1](RELEASE_NOTES_1.1.1.md) · [v1.1.0](RELEASE_NOTES_1.1.0.md) · [历史发布](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases)
