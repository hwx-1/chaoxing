# -*- coding: utf-8 -*-
"""学习通(超星) Web 接口抓取库。"""

from .client import ChaoxingClient, ChaoxingError, LoginError

__all__ = ["ChaoxingClient", "ChaoxingError", "LoginError"]
