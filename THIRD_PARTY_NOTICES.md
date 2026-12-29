# 开源项目与第三方组件

DAYBOOK 通知助手 1.0.0 使用了以下开源项目与第三方组件。各项目的版权归其各自作者所有，许可证以各自发行物 / 仓库中的原文为准。本仓库仅列为便于查阅；发布、再分发前请一并检查对应项目的完整许可文本。

## 随仓库分发

| 项目 | 用途 | 许可证 |
|---|---|---|
| [chatlog-keeper](tools/chatlog-keeper/) v1.0.0（本地修改版）— labazhou2024 | QQ 只读聊天导入 | **MIT License**（Copyright © 2026 labazhou2024；原文见 [tools/chatlog-keeper/LICENSE](tools/chatlog-keeper/LICENSE)） |

`tools/chatlog-keeper/` 是从上游 v1.0.0 引入的本地修改版（包括对无发送者 gtip 系统提示的处理）。MIT 许可证允许修改与再分发，原有版权与许可声明已保留。

## 直接运行依赖（requirements.txt / pyproject.toml）

| 项目 | 用途 | 许可证 |
|---|---|---|
| [python-dotenv](https://github.com/theskumar/python-dotenv) | 读取 `.env` | BSD-3-Clause |
| [pycryptodome](https://github.com/Legrandin/pycryptodome) | 本地加密/解密支持 | BSD-2-Clause、Unlicense、MIT（按文件；见发行包） |
| [NumPy](https://github.com/numpy/numpy) | 数值处理 | BSD-3-Clause |
| [python-zstandard](https://github.com/indygreg/python-zstandard) | QQ 数据解压 | BSD-3-Clause |
| [Pillow](https://github.com/python-pillow/Pillow) | 图片处理、视频素材 | MIT-CMU |
| [pdfplumber](https://github.com/jsvine/pdfplumber) | PDF 课表解析 | MIT |
| [pywin32](https://github.com/mhammond/pywin32) | Windows 窗口/通知/桌面 API | PSF License |
| [WinRT Python 绑定](https://github.com/pywinrt/pywinrt)（`winrt-runtime` 与 `winrt-Windows.*`） | Windows 中文 OCR | MIT |

`pip install -r requirements.txt` 还会按发行包元数据拉入传递依赖，例如 **pdfminer.six（MIT）**、**pypdfium2（BSD-3-Clause / Apache-2.0 及随附组件许可）**、charset-normalizer、cryptography、cffi、pycparser、typing-extensions 等。实际安装后可在各 `.dist-info` 目录中查看对应 LICENSE；本文件不替代这些许可证。

## 开发、测试与发布制作工具（非运行依赖 / 未随仓库分发代码）

| 项目 | 用途 | 许可证 |
|---|---|---|
| [Playwright](https://github.com/microsoft/playwright) | 四主题 / PDF 草稿浏览器回归 | Apache-2.0 |
| [Node.js](https://github.com/nodejs/node) | JS 测试与演示片合成 | MIT |
| [@napi-rs/canvas](https://github.com/Brooooooklyn/canvas) | 逐帧绘制发布演示片 | MIT |
| [FFmpeg](https://ffmpeg.org/)（本机构建含 libx264 等组件） | 演示片编码、音频混流 | 以该构建的许可证为准（含 GPL 系组件）；未随仓库分发二进制 |
| [Noto Sans SC / Noto Serif SC](https://github.com/notofonts/noto-cjk) | 界面字体与演示片字形 | SIL Open Font License 1.1 |
| [Python](https://www.python.org/) 3.11+ | 运行环境 | PSF License |

- 演示片由本机安装的 FFmpeg 做 H.264/AAC 编码后混流；仓库只包含成片，不包含 FFmpeg 二进制。
- 字体文件未放入仓库；视频与截图中的字形由本机 Noto Sans SC 渲染。
- 背景音乐 **Fulton Lee — Lottery** 不是开源项目，也不是随仓库分发的文件；版权归原权利人，片尾与说明中已署名。

## 本项目自身

本仓库目前**没有附带适用于项目自身代码的开源许可证**，默认保留所有权利。第三方组件的原有许可证仅适用于对应组件本身。

## PaddleOCR PP-OCRv6 small recognition

Unmodified ONNX model from RapidOCR 3.10.1. See notice_app/OCR_LICENSE and notice_app/OCR_MODEL_LICENSES.md. ONNX Runtime is licensed under MIT.
