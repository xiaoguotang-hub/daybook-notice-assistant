# DAYBOOK 通知助手 · 1.0.6

发布日期：2026-12-29

这一版来自 **20 轮极端窗口分辨率实机压测**：每轮改微信窗口 client 尺寸，再逐群真实读取 12 个启用的微信群（16:9 / 16:10 / 4:3 及 5:4、3:4、10:3、9:16）。

## 20 轮结果

- 总成功 **174/240（72.5%）**；实际尝试 229 次、成功 174（76.0%）；累计 2239 秒。
- **大窗全部 12/12**：16:9 2560×1440、3200×1800；16:10 1920×1200、2560×1600；4:3 1920×1440、2400×1800（16:9 1920×1080 为 11/12）。
- 小窗/窄/超高窗口仍不稳定：title_mismatch 26、anchor_missing 16、page_gap 12、interrupted 1。
- 微信最小窗口高度为 666：请求 1024×576 实际 1024×666；请求 1600×480 实际 1600×666。
- R17 900×1200：第 1 个群 1.26 秒就“窗口切换”中止，attempted=1，未重试。
- 成功数与宽/高不呈简单单调：16:9 1024×666 仅 3/12，而 10:3 1600×666 有 11/12；1080×1920 竖长 5/12；4:3 1024×768 4/12。**该版本只是降低失败率，不等于极端窗口全通过。**

## 测试方法

每轮 `SetWindowPos` 改 client 尺寸（新建 `WeChatScreen` 并把 `_ensure_main_geometry` 设 no-op 以保留目标尺寸），逐群调用 `SyncService.capture_visual_source`（真实搜索/标题校验/滚动/OCR），**不提交 anchor、不调用 AI**。每轮开始清 test-only 的 `visual_read_checkpoint:*`；标题 mismatch 记录 `would_abort` 但继续测完全部群；Interrupted 才中止本轮。测试前备份 DB、测试后恢复窗口 2561×1529 与 DB 快照、重启 daemon/GUI。

## 测试中发现并修复的缺陷

1. **WeChatAppEx 内置浏览器抢占主窗**：`find_main_window` 在 1.0.4 去掉 Qt 类过滤后，会选中 `WeChatAppEx.exe` 的 `Chrome_WidgetWin_0`（标题也「微信」，可能 2577×1414）。主窗被缩到 1280×720 后它面积更大，`_prepare` Ctrl+F 打在网页上 → `visual_search_unavailable`。修：枚举跳过 `Chrome_WidgetWin_*`，排序优先 Qt 主窗；测试加 3000×2000 Chrome 同名诱饵。
2. **header 兜底框太矮**：`_header_ok_wide` 旧 top 0–12% + scale1.0 在 1280×720 读不到标题（真实标题 y73–94=10–13% 高，crop 到86截断）→ 所有群 title_mismatch。修：box(0,0,0.70,0.25)+`_ocr_scale_for_box`；1280 实测 (0,0,.60,.20) auto2.75 能读到标题及人数。
3. **人数括号 OCR 容错**：真实 header 的人数值被 OCR 为 `… 0 04 ）` → `valid_title` 拒绝。修：严格匹配之外，群名前缀精确的前提下允许“可选括号 + 1–5位数字/OoIl| + 可选括号（至少一侧括号+至少一真数字）”；带额外群名的、无括号、空括号仍拒绝。
4. **checkpoint 恢复后 layout_join 崩溃**：page_gap 留下的 checkpoint JSON 化后 ScreenText 的 `.top/.left` 丢失；下一轮恢复后 `layout_join` 抛 `AttributeError: 'str' object has no attribute 'top'`。修：previous 无坐标时返回 None，走 merge_page；加测试。
5. **固定 16-notch 滚动步长在小窗过大**：1280×720 内容高度405px 时相邻页 shared0–1→page_gap。probe（11行）：step5→shared0，step4→2，step3→6，step2→5，step1→7。修：`latest()` 按可见行数×0.3 设 `_step`（clamp 2–16，11行→3）、`bridge()` 降步×0.7；1280 轮 pass 4→7/12，仍非全解。
6. harness 侧：先停 daemon 释放 Store 单实例锁；用 `service.log.trace` 捕获异常时 report；保存 `_last_header_lines`/header/两页截图证据；每轮清 checkpoint。

## 边界

- 只测了 12 个本机启用微信群，测试时微信为深色主题；未单独拖动“功能栏”宽度（窗口宽高变时功能栏随微信重排）。
- `capture_visual_source` 没有提交 anchor、不调用 AI，所以测试后数据库和原 anchor 均未改变。
- R17 900×1200 interruption 原因未查；也没有重试。小窗的大量 title_mismatch 说明 header OCR 在窄宽度仍会被部分群读到缺字/噪声；page_gap/anchor_missing 在部分群仍存在。
- 1.0.6 是压测中真实发现与修复的记录，不代表已保证任何极端比例都可用。

## 验证

- 公开快照全量 **537 tests / 96.909s OK（skipped=1）**；原项目 **540 tests / 97.953s OK**。
- 20 轮原始结果与汇总保留在测试机的 `.runtime/wechat-20rounds/` 中，不随公开仓库分发。
