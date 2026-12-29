# DAYBOOK 通知助手 · 1.0.7

发布日期：2026-12-29

动态视觉设置：去掉「月刊插画随本地时间切换晨昏与昼夜」复选框，**固定自动开启**。

## 为什么

- 代码里昼夜 `data-daylight` 的 CSS 全部是 `.folio-*`（`.folio-sky`、`.folio-sun`、`.folio-star`、`.folio-terrain`…）；JS 也只在 `active.art.matches(".fh-print,.fo-print")`（月刊）时才设置 `data-daylight`。其它三套主题没有昼夜插画。
- 因此这个复选框只对月刊有意义，且在别的主题下仍显示会误导。现在无需选择，直接默认开启。

## 改动

- `themes/motion.js`：移除 `notice-assistant.folio-daylight` 的读取/写入、`cycle()` API 与 `daylight` 状态。`updateSky()` 对月刊插画始终按本地时间计算 `dawn / day / sunset / night`（仍受 `document.hidden` 与 `prefers-reduced-motion` 等原逻辑约束）。
- `app.js`：`motionOptions` 移除 `#folio-daylight` checkbox 与标签，`updateMotionOptions` 不再回填 `motion.daylight`。设置只保留“动态视觉”完整/轻量/静态三档与当前模式说明。
- `themes/motion.css`：清理 `.motion-daylight` 控件样式。
- 旧 `localStorage` 的 `notice-assistant.folio-daylight=0` 被直接忽略（无需迁移）。午夜/清晨/白天/傍晚仍按本地小时：0–4 night、5–7 dawn、8–15 day、16–18 sunset、19–23 night。
- `scripts/build_themes.py` 重新生成的 `theme.js` / `theme.css` 已 `--check` 通过。

## 验证

- `tests/test_theme_web.py` 新增静态回归：UI 与生成 asset 不再含 `folio-daylight` / `motion-daylight` / `NoticeMotion.cycle` / `motion.daylight`；不再有旧标签文案；月刊 updateSky 条件无 daylight 变量。
- Playwright（隔离服务）：预置旧 `folio-daylight=0` 后 reload；rhine/orbit/blue 无 `data-daylight`，folio 为 `day`；设置中 checkbox=0、动态按钮=3、旧文案不存在。
- 公开快照 **538 tests / 97.445s OK（skipped=1）**；原项目 **541 tests / 97.729s OK**。
