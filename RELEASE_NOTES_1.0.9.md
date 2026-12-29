# DAYBOOK 通知助手 · 1.0.9

发布日期：2026-12-29

## 配置体验

- **供应商弹窗平台链接**：预设增加 `api_key_url`（DeepSeek / OpenAI / 通义百炼 / Kimi / 智谱 / 硅基流动 / OpenRouter；custom 无）。选中预设后显示「前往 XX 创建 API Key ↗」，新标签页打开对应平台 API Key 页面。
- **API Key 小眼睛**：API Key 输入右侧「显示/隐藏」按钮切换 password/text，值不变。
- **模型字段合并**：去掉单独的“获取到的模型”select；模型输入框使用 `<datalist>`，点「获取模型」后填选项，可下拉选择也可手填。
- **应用内用户档案**：设置→用户档案新增「编辑个人档案」弹窗，直接填写姓名/年级/学院/专业/班级/别名/角色/组织/课程/已报名活动/兴趣/备注；`POST /api/profile/fields` 保存，保留原 profile.json 的 groups 与未知字段。原「导入用户档案 JSON」保留为高级入口。
- 说明：公开 config 实际只有 `profile.example.json` 一个示例（未找到第二个），未删除唯一被引用的示例；原仓库真实 `profile.json` 未动。AI 主动从聊天学习身份关键词的功能本次未实现（先做了应用内表单）。

## 验证

- 原项目全量 **545 tests /102.679s OK**；公开快照 **542 tests /101.829s OK（skipped=1）**。
- Playwright 隔离服务：链接 href（DeepSeek→platform.deepseek.com/api_keys，OpenAI→api.openai.com/api-keys）；眼睛 password↔text；模型 datalist 获取2个模型并自动填首个；档案保存后 state 当前档案更新、列表字段正确、notes 留字符串、groups 保留。
