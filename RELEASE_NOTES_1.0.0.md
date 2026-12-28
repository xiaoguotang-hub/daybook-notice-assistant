# DAYBOOK 通知助手 · 1.0.0

发布日期：2026-12-28

> 把群聊里的重要通知，变成排得开的时间。

这是 DAYBOOK 通知助手的首个正式公开快照。仓库已脱敏：真实待办、群聊、数据库、截图、日志、API Key 和个人文件均不包含；原开发历史未带入公开仓库。

## 本版包含

- **四页导航**：概览 → 日历 → 任务清单 → 时间沙盘；刷新回概览，切页保留草稿。
- **四套界面主题**：莱茵、轨道、月刊、蓝图；概览、日历、任务清单与时间沙盘同主题。主题偏好保存在当前浏览器。
- **四主题概览**：莱茵爆炸轴测／今日焦点；轨道点阵行星／倒计时与七日负荷；月刊海岬灯塔头版；蓝图线织波浪／一周负荷。主视觉下保留完整「简报与详情」。
- **动态插画**：完整、轻量、静态三档（系统减少动态效果时自动静态）；月刊可选昼夜配色。
- **事务能力**：QQ/微信群消息同步、个人简报、原文证据、人工核对、手动录入、重复任务、筛选与批量操作、重大事项星标、提前准备、月历当日安排、七日负荷、课表 PDF/ICS、任务资源与步行通勤、方案对比与采用、完成撤销、提醒与备份。
- **时间沙盘**：按可用时段、课程、通勤与冲突试算未来七天；预览确认后才进入个人计划。

## 演示资料

- 发布演示片：`media/daybook-promo-1080x1920-60fps.mp4`（1080×1920 · 60fps · 2:06.96 · H.264 + AAC）
- 封面：`assets/cover.jpg`
- 四主题截图：`assets/overview-{rhine,orbit,folio,blue}.jpg`
- 演示数据：`examples/demo_20261228/fixture.json`（31条虚构校园事项，不入正式库）
- 片尾及视频说明保留 BGM 署名：**Fulton Lee — Lottery**。发布至视频号等平台时请留意平台版权识别规则。

## 验证（公开脱敏快照）

- Python：**495 tests OK（skipped=1）**
- 时间沙盘 JS：**18/18**
- 主题构建：`python scripts/build_themes.py --check` → 0
- 浏览器：四主题 E2E 通过（含 Eight motion scenes and preferences passed）

公开快照移除了 3 条依赖私人 PDF/旧交接文件的测试，并把涉及真实校名/班级/群名/姓名的测试样例改成了中性示例。

## 已知边界

- 主要面向 Windows 的本地个人工具，通过 `http://127.0.0.1:8765` 使用；数据在本机 SQLite。不是上架云服务，没有账号、多端云同步或移动端。
- 消息解析需要自己的 DeepSeek API Key；被选中的群消息与相关档案会发送给 DeepSeek 做抽取。
- 微信群视觉读取依赖已登录微信、屏幕 OCR 与前台窗口；可能改变已读状态，OCR 也有错字/漏行风险。
- PDF 课表解析按常见本科课表版式设计，导入前应在预览里核对。

详细说明见 [README.md](README.md)。

## 开源项目

本项目使用的开源项目、用途与许可证已完整列在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)：随仓库的 chatlog-keeper 为 MIT（Copyright © 2026 labazhou2024）本地修改版；运行依赖包含 python-dotenv、pycryptodome、NumPy、zstandard、Pillow、pdfplumber、pywin32、WinRT OCR 绑定等。
