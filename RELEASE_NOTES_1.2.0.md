# DAYBOOK v1.2.0 · 七套主题，一屏看完今天

**Windows 10 / 11 x64 用户请下载 [Daybook-Setup-1.2.0-x64.exe](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/download/v1.2.0/Daybook-Setup-1.2.0-x64.exe)**。点击「安装」即可为当前用户安装并启动。安装包包含 Python、界面和本地 OCR 模型，桌面及开始菜单都有快捷方式。

喜欢解压运行的用户可以下载 [便携版 ZIP](https://github.com/xiaoguotang-hub/daybook-notice-assistant/releases/download/v1.2.0/daybook-1.2.0-win-x64.zip)。完整解压后双击 `Daybook.exe`，保留同目录的 `_internal`。

## 这次更新

- **微信读取**　长群名被省略时会再次搜索并核验候选项。读取期间，独立置顶窗显示进度，不显示群名和聊天内容。看到提示时请暂停操作键鼠。进入 AI 分析后即可继续使用电脑。
- **群聊与档案**　微信、QQ 群并排管理，失败原因和操作放回对应群聊。展开「同步诊断」可查看日志。进入用户档案即可编辑。
- **七套主题**　每套主题都有自己的单屏概览、日历、任务清单和读取提示窗。点概览中的简报入口查看消息，在日历工具中查看负荷和倒计时。
- **任务处理**　折叠状态也能确认、完成或稍后处理。已忽略的事项不再显示。「已完成」支持全选、批量还原和清理。
- **提醒与排程**　可以自定义提前提醒、每日汇总、免打扰和离线补发。需要排程时，在「设置 → 通用设置」中开启。考试日程仍可独立创建复习待办。
- **首次使用**　从模型设置到添加群聊逐步引导。桌面组件加载失败时，会尝试打开本机浏览器界面。

## 使用前请留意

- 模型解析需要自备 API Key，可能产生费用。与通知相关的文本和档案会发送给所选模型。微信读取需要已登录的 Windows 微信和简体中文 OCR。QQ 需单独配置导入工具。
- 升级前请先备份，在托盘菜单中彻底退出旧版。安装版默认位于 `%LOCALAPPDATA%\Programs\DAYBOOK`。旧便携版请参照 [迁移说明](https://github.com/xiaoguotang-hub/daybook-notice-assistant#安装与升级) 手动迁移资料。卸载保留个人数据。
- 程序未做代码签名，请从本仓库下载，使用同名 `.sha256` 文件核对下载结果。微信不同版本和缩放比例会影响识别，重要事项请回看原文。

[完整使用指南](https://github.com/xiaoguotang-hub/daybook-notice-assistant#首次同步) · [反馈问题](https://github.com/xiaoguotang-hub/daybook-notice-assistant/issues)
