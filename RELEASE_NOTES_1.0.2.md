# DAYBOOK 通知助手 · 1.0.2

发布日期：2026-12-29

这一版补了三类实际使用问题：课表识别太依赖固定 PDF 版式（以及后半学期才开课的课），路线没法清理，和误用 `--no-worker` 后同步入口一直失败。同时提供可直接双击的 Windows 可执行文件。

## 课表：原始文件交给 AI，生成标准周规则

- 时间沙盘 → **课表日历** 新增「AI 智能识别课表（可用原始文件）」。支持 `.pdf` / `.txt` / `.md` / `.csv` / `.tsv` / `.json` / `.ics` / `.xlsx` / `.docx`，≤5MB。
- 本机提取文件中文字（PDF 用 pdfplumber；xlsx/docx 用标准库解析），发送给当前配置的模型；模型只按严格 JSON 返回课程，服务端再校验、去重、生成与手填/PDF 相同结构的 `weekly_classes`。**先预览，点“加入本次临时课表”后才写入浏览器本地草稿，不写正式库。**
- **精确周次 / 后半学期**：`第10–16周` → `week_list=[10..16]`，只在第10周起排课；`1–8、10–16周`、单/双周都保留。AI 只有在文件明确给第1周日期时才建议 `term_start`（输入框为空时自动填入供核对）；后端原本的 `expand_timetable` 已能按 `term_start + week_list` 精确过滤。
- 文件只有节次时，AI 才使用内置默认作息（08:00–21:20）换算，并在预览标注要核对；多时段会拆成多条规则；教师、教室、节次可同行识别。
- 原「专用 PDF 课表解析」继续保留（更精确、不耗模型），AI 是通用兜底；扫描/图片型 PDF 若无文字，会提示改交可复制文字的版本。
- 预览/差异/“移除全部导入课表”现在同时覆盖 PDF 与 AI 规则（标记为导入规则，手改仍受保护）。

## 步行路线删除

- 任务与资源 → 步行路网，**直达路线详情行直接有「删除此方向」**，不用先点编辑。
- 编辑器内新增 **删除该地点全部路线**（减少错地点/孤立节点）；路网标题旁新增 **清空全部路线**。
- 都先二次确认，只改浏览器本地草稿并重算连通/估算；不改课表、任务、资源，也不会删地点在课表/任务中的名称。

## 同步线程未启动：根因提示与正确启动

- 诊断报告确认：另一台机器是以 `Start-Daybook.cmd` 带 **`--no-worker`** 启动；这只开网页，`SyncWorker` 从未创建。`--no-worker` 是调试模式，不是正常启动方式。
- 现在 `--no-worker` 时 `runtime.phase="no_worker"`；顶部显示「仅页面模式 · 同步未启用」、banner 解释怎样重开，`立即同步` 按钮禁用并带原因，不再点完才报“请用 daemon 模式运行”。
- `/api/sync`、`/api/visual/stop` 的 503 带 `code`：`worker_disabled`（带 --no-worker 的正确指引）、`config_error`（带具体配置错误）、`worker_unavailable`（启动中/其他）；`/api/health` 增加 `phase` 与 `worker_running`。
- 仓库新增正确根目录 **`Start-Daybook.cmd`**：默认 `python -m notice_app daemon` 带 worker。**若旧安装里还有未跟踪的旧 `Start-Daybook.cmd`（含 --no-worker），请用它覆盖或删除旧的。**
- 修复 `.env` 的 `NOTICE_ASSISTANT_PORT` 不生效：`main()` 现在先 `_load_environment()` 再 `build_parser()`，daemon 的 `--port` 默认值才能读到 .env。

## Windows exe（onedir）

- `daybook-1.0.2-win-x64.zip` 解压后包含 **`Daybook.exe` + `_internal\`**（务必保持同目录）以及 `.env.example`、`profile.example.json`、README、发布说明、第一次使用。
- 双击 `Daybook.exe`：无参数默认运行**完整 daemon（含 worker）**，打印地址并约 2.5 秒后自动打开 `http://127.0.0.1:8765/`。控制台窗口是本机服务，关闭=停止服务。数据/日志在 exe 同目录 `data/`、`logs/`；`.env`、`config/` 也放旁边，升级保留。
- 若已有实例在运行，再双击会先查 `/api/health` 确认是本服务，只打开本地页面并退出，不抢端口/数据库锁；计划任务可用 `daemon` 参数静默启动。
- 已做 frozen 适配：`PROJECT_ROOT`=exe 目录、资源用 `_MEIPASS`；首次可使用网页「设置 → 模型 API」写 `.env`，不必手工复制。`scripts/build_exe.ps1` + `requirements-build.txt`（PyInstaller 6.22.3）可复现。
- 采用 **onedir**：onefile 的 bootloader 在含中文的 exe 路径（例如中文目录）会报 `Could not create temporary directory!`，复制到纯 ASCII 路径才正常；onedir 无需解包临时目录，中英文路径都能启动。
- **边界**：未做代码签名，SmartScreen 可能提示未知发布者。exe 内含网页、手动录入、课表 AI、微信视觉 OCR 等；QQ 只读导入仍需 Python 版 + chatlog-keeper（或 `CHATLOG_KEEPER_BIN` 指向外部导出器），exe 不捆绑源码版导出器。

## 验证

- 公开快照：**513 tests / 100.225s OK（skipped=1）**；原项目 516 tests / 98.600s OK（新增 `tests/test_timetable_ai.py` 5 条 + test_server 的 worker 三态/health 1 条；更新 planner 静态白名单允许只读 `/api/planner/timetable/ai`）。
- Planner JS 18/18、`scripts/build_themes.py --check` → 0（1.0.1 主题 E2E 已过）。
- Playwright 102：**16/16**——拦截 AI 上传预览：`10–16周` 保留、term_start 自动填、加入后 local draft 有两条规则；路线删除此方向/清空全部/删除地点全部路线均从 local draft 移除。
- 冻结 exe：onedir 在含中文路径的隔离目录无参数启动，读取无 BOM `.env` 端口 8771；`/api/health` version=1.0.2、worker_running=true、phase=waiting_for_sources；首页 200、`planner.js` 含 AI 课表/路线删除、AI 空请求返回 400。已运行服务时再次双击 exe 只打开页面并退出。zip 的 SHA256 见与 zip 同目录的 `.sha256` 侧车文件。

## 已知边界

- 课表 AI 的结果取决于模型对原文件的读取；有歧义/未写钟点会列 warnings，加入前请核对（只写本地草稿，不自动写正式计划）。
- 课表的“第1周起始日”要正确，`week_list` 才会映射到正确日期；AI 未确认时需要手动填。
