"""时间沙盘 M1：可解释的小规模排程内核（标准库实现，只读）。

M1a 只包含纯计算；``service`` 把只读快照接到 HTTP 预览，不提供采用/撤销。
"""
from __future__ import annotations

__all__ = ["__version__"]

__version__ = "m1"
