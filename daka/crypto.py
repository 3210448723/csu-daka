# -*- coding: utf-8 -*-
"""接口报文加密：DES/ECB + PKCS7，密钥取 casual 的 UTF-8 前 8 字节。"""

import base64
import os

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, modes


def _pkcs7_pad(data: bytes, block: int = 8) -> bytes:
    n = block - len(data) % block
    return data + bytes([n]) * n


def des_encrypt(plain: str, key: str) -> str:
    """
    与前端 encryptDes 等价：key 取 Utf8.parse(casual) 的前 8 字节，
    ECB + PKCS7，输出小写 hex。

    注意 key 是按 UTF-8 **文本字节**截取，不是 hex 解码。所以
    des_encrypt("0123456789ABCDEF", "133457799BBCDFF1") 并不会得到标准
    DES 测试向量 85E813540F0AB405（那是把 key 当 hex 解码的结果）——
    本函数只需要和前端 CryptoJS.enc.Utf8.parse(casual) 的行为一致。
    TripleDES(key8*3) 在 K1=K2=K3 时与单 DES 完全等价，用它替代
    cryptography 50 中已移除的 algorithms.DES。
    """
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes

    key8 = key.encode("utf-8")[:8]
    if len(key8) < 8:
        key8 = key8 + b"\x00" * (8 - len(key8))
    data = _pkcs7_pad(plain.encode("utf-8"), 8)
    enc = Cipher(TripleDES(key8 * 3), modes.ECB()).encryptor()
    return (enc.update(data) + enc.finalize()).hex()
