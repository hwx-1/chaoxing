# -*- coding: utf-8 -*-
"""学习通登录加密算法。

学习通 Web 端登录接口 ``passport2.chaoxing.com/fanyalogin`` 对提交字段有加密要求，
服务端目前同时接受两套方案（按出现时间排序）：

1. DES 方案（历史方案，移动端兼容）：DES-ECB / PKCS5 填充，密钥 ``u2oh6Vu^``，
   输出 hex。仅密码加密，账号(uname)明文提交。
2. AES 方案（当前 Web 端）：AES-128-CBC / PKCS7 填充，密钥与 IV 均为
   ``u2oh6Vu^HWe4_AES``，输出 base64。账号与密码都要加密。

登录时先尝试 AES（当前主流），失败再回退 DES。
"""

import base64

from Crypto.Cipher import AES, DES
from Crypto.Util.Padding import pad

# 当前 Web 端 AES-CBC 密钥（同时作为 IV）
AES_KEY = b"u2oh6Vu^HWe4_AES"
# 历史方案 DES-ECB 密钥
DES_KEY = b"u2oh6Vu^"


def aes_encrypt(text: str) -> str:
    """AES-128-CBC(PKCS7) 加密，base64 输出。当前 Web 端方案，账号密码均需加密。"""
    cipher = AES.new(AES_KEY, AES.MODE_CBC, AES_KEY)
    data = pad(text.encode("utf-8"), AES.block_size)
    return base64.b64encode(cipher.encrypt(data)).decode("ascii")


def des_encrypt(text: str) -> str:
    """DES-ECB(PKCS5) 加密，hex 输出。历史兼容方案，仅密码加密。"""
    cipher = DES.new(DES_KEY, DES.MODE_ECB)
    data = pad(text.encode("utf-8"), DES.block_size)
    return cipher.encrypt(data).hex()
