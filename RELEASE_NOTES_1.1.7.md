# DAYBOOK v1.1.7 · 微信绿色群名识别修复

移植自 [Issue #12 的 C-local 完整补丁](https://github.com/xiaoguotang-hub/daybook-notice-assistant/issues/12#issuecomment-8253349989)，保留 1.1.6 的双帧核验、翻页和锚点保护。

当 Windows OCR 没给群名生成文字框时，程序会从「最常使用」和「聊天记录」之间定位单行绿色文字。两帧均须通过本地 OCR 全名和位置复核，置信度至少 0.95。打开后仍须验证完整标题和人数才能读取。

搜索结果无法排除同名联系人或同名群。自动点击可能改变已读状态。遇到同名项，请手动打开目标群并选择「读取当前群」。本版未改动跨页拼接逻辑，仍可能遇到跨页断档。

已通过离线自动化测试及模拟绿色文字的本地 OCR 测试，尚未在反馈问题的微信环境完成实机复测。

## Windows x64 升级

下载 daybook-1.1.7-win-x64.zip 并完整解压。请从托盘退出旧版，备份本地数据和配置，成套替换 Daybook.exe 和 _internal，保留 .env、config、data 和 tools。
