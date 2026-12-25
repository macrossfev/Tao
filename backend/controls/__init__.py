"""backend.controls — Tao 通用控件操作库（tao-control-1224 #1 立）.

分层（contract.md：通用核心与页面选择器分离）：
  protocol  submit(driver, expected, text, journal) 验收协议流程（驱动无关）
  selectors Tao 模板：真实 DOM 定位符与身份读取（frontend/index.html 实名）
  web       WebDriver — 真实网页端（CDP + 浏览器原生输入，只读 eval）
  offline   OfflineDriver — 可注入离线端（内存页，供离线自测）
  journal   持久互斥 journal（按键前排他落账；跨进程同请求不得再发）
  cdp       CDP 传输（HTTP /json + WebSocket，回环直连不走代理）
"""

from __future__ import annotations

from .protocol import submit
from .journal import Journal
from .offline import OfflineDriver, OfflineElement, OfflinePage
from .selectors import TAO_TEMPLATE
from .web import WebDriver

__all__ = [
    "submit",
    "Journal",
    "OfflineDriver",
    "OfflineElement",
    "OfflinePage",
    "WebDriver",
    "TAO_TEMPLATE",
    "STATUSES",
]

# 提交状态（contract.md：submit 返回 dict 含 status；点击异常/回执不明 → unknown）
STATUSES = ("confirmed", "stopped", "unknown")
