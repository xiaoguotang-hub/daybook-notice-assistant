# DAYBOOK 通知助手 · 1.0.3

发布日期：2026-12-29

这一版把 `Daybook.exe` 从“启动本地服务后开浏览器”升级成**独立桌面应用窗口**：有自己的标题栏、应用图标、任务栏身份和最小化/最大化/关闭按钮，不出现浏览器地址栏、标签页或控制台黑窗。

## 独立桌面窗口（WebView2，不是网页版）

- 双击 `Daybook.exe` 打开 pywebview + 内置 Microsoft Edge WebView2 的原生窗口，不再调用系统默认浏览器，也不弹 Python 控制台。
- 登录计划任务仍是 `NoticeAssistant` → `DAYBOOK\Daybook.exe daemon`（窗口化、无控制台）。有后台服务时窗口附着；没有时由窗口在后台拉起 `Daybook.exe daemon`。
- **关闭窗口只关闭界面**，后台同步继续；再次双击可重开；窗口已存在时再次启动只激活原窗口，不重复开窗（`desktop.py` 用 `FindWindowW` 聚焦，并用健康检查避免重复服务）。
- `Daybook.exe daemon` 继续供计划任务/命令行使用；`Daybook.exe open` 保留浏览器备用入口。
- 构建改 PyInstaller `--windowed`（无控制台 bootloader）与 `--icon notice_app/web/assets/daybook.ico`；仍为 onedir，`Daybook.exe` 必须与 `_internal` 同目录。`pywebview==6.2.1`（含 pythonnet/clr_loader）加入运行 requirements。

## 标题栏美化 + 四套主题实时联动

- 原生 Windows 深色模式给的黑标题栏已去掉：启动后通过 `DwmSetWindowAttribute` 设置 caption/text/border 颜色。
- 新增 `notice_app/web/desktop-shell.js`：
  - 监听主题切换事件 `notice-theme`（由 `theme.js` 的 `NoticeTheme.apply` 派发），也监听 `pywebviewready`、DOMContentLoaded 并短暂轮询。
  - 从当前主题的 CSS 变量读取 `--masthead-bg` 与 `--masthead-ink`（蓝色主题的边框取 `--accent-strong`，其余取 `--line`），调用 `window.pywebview.api.set_titlebar_theme(...)`。
  - Python `TitlebarApi` 把 `#rrggbb` 转成 COLORREF 调 DWM，标题栏在莱茵（浅灰奶油）、轨道（深墨绿）、月刊（米纸）、蓝图（亮品牌蓝）之间与页面一起变化。
- 其它桌面化：多尺寸应用图标、Windows AppUserModelID（独立任务栏身份）、按当前屏幕自适应窗口初始尺寸（默认上限 1320×880，最小 960×620）、皮肤色边框。
- 页面初始 localStorage 来自 `data/webview` 的 WebView2 持久存储（`private_mode=False`）；与系统浏览器 storage 隔离。旧浏览器里的主题/时间沙盘草稿不会自动出现（本机迁移情况见内部记录）。

## 边界与注意

- 原生窗口依赖 pythonnet/CLR + WebView2。**安装路径含中文**时 frozen 环境下的 CLR 加载器会失败；现在启动前会检测并用中文弹窗提示把整个目录移到英文路径（如 `C:\DAYBOOK`），不会静默崩溃。
- 首次需系统有 WebView2 Runtime（Windows 11 自带）。
- 未做代码签名；SmartScreen 可能提示未知发布者。
- QQ 只读导入仍依赖 chatlog-keeper；此公开 zip 不捆绑 companion，可使用 Python 版或自行提供导出器。
- `--no-worker`、课表 AI、路线删除、`.env` 端口等 1.0.2 修复继续保留。

## 验证

- 公开快照全量 **521 tests / 97.591s OK（skipped=1）**；原项目 **524 tests / 98.729s OK**（含 1.0.3 新增 8 条 desktop 测试；公开快照比原项目少 3 条依赖私人附件的测试）。
- 原生窗口实测：无参数双击 → 独立标题栏窗口 + 后台 daemon；关闭窗口 daemon 继续；再次双击附着；窗口已开时第三次启动 1.5 秒内退出、只聚焦原窗口。生产 1.0.3 health=1.0.3 / worker=true / tasks=70 / sources=24 / exporter=exe。
- 标题栏：真实窗口里 `NoticeTheme.apply` 依次切 orbit/folio/blue/rhine，`TitlebarApi.last` 收到对应 `#111412/#faf7ef/#193bed/#f3f2ee`，截图确认轨道深色标题栏与蓝图蓝白标题栏；测试后还原莱茵。DWM 配色与四主题颜色计算有单测覆盖。
