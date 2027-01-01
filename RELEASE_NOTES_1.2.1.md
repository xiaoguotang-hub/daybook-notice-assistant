# DAYBOOK v1.2.1 · 新手引导与备份修复

[下载 Windows x64 安装包](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/download/v1.2.1/Daybook-Setup-1.2.1-x64.exe) · [下载便携版 ZIP](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/download/v1.2.1/daybook-1.2.1-win-x64.zip)

## 第一次使用

全新安装后，跟随界面完成三步设置。

1. **连接模型**。选择服务商，填写自己的 API Key 和模型名。测试通过后再保存。没有密钥可以先跳过，用手动录入记事。
2. **选择群聊**。添加一个微信群或 QQ 群。添加时不会立即读取。
3. **确认同步**。可以立即同步，也可以稍后从首页开始。读取微信期间请暂停操作键鼠，等置顶提示消失后再继续。

引导的配色和插画随七套主题切换。完成或跳过后不会再自动弹出。已有任务、群聊或模型配置的用户可以从 **设置 → 重新体验新手引导** 打开，沿用现有配置。

## 备份修复

修复已忽略或已清理的任务导致备份校验失败的问题。备份保留这些记录，恢复检查会单独核对清单中应显示的任务。此前遇到备份失败的用户，建议升级后到「设置 → 数据与备份」确认最近一次成功备份。

## 安装和升级

- 升级前先在系统托盘彻底退出 DAYBOOK，备份原目录中的 `.env`、`config` 和 `data`。已安装的用户可直接运行新安装包，默认目录是 `%LOCALAPPDATA%\Programs\DAYBOOK`。便携版用户请按[迁移说明](https://github.com/xiaoguotang-hub/daybook-notice-assistant#安装与升级)操作。
- 无需安装 Python。安装包未做代码签名，请从本仓库下载，可用同名 `.sha256` 文件验证。桌面组件不可用时会尝试打开本地浏览器界面。
- 测试连接仅发送固定短句。同步时相关通知和必要档案会发给选定的模型服务，可能产生费用。微信需登录 Windows 客户端并配有简体中文 OCR，QQ 需单独配置本地导入工具。重要事项请核对原文。

[首次同步指南](https://github.com/xiaoguotang-hub/daybook-notice-assistant#首次同步) · [反馈问题](https://github.com/xiaoguotang-hub/daybook-notice-assistant/issues)
