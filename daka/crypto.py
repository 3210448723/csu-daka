# -*- coding: utf-8 -*-
"""接口报文加密：DES/ECB + PKCS7，密钥取 casual 的 UTF-8 前 8 字节。

另外提供 CAS 统一身份认证登录页所需的 AES-CBC 密码加密，算法与学校前端
``common/encrypt.js`` 保持一致（详见 encrypt_cas_password 的说明）。
"""

import base64

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.ciphers import algorithms as _aes_algorithms

# 学校前端 encrypt.js 里的 randomString 字符表（去掉了容易混淆的 0/1/l/o 等）。
ALPHABET = "ABCDEFGHJKMNPQRSTWXYZabcdefhijkmnprstwxyz2345678"


def _pkcs7_pad(data: bytes, block: int = 8) -> bytes:
    n = block - len(data) % block
    return data + bytes([n]) * n


def _rnd(n: int) -> str:
    """生成 n 个字符的随机串，字符取自 ALPHABET（与前端 randomString 等价）。"""
    import random

    return "".join(random.choice(ALPHABET) for _ in range(n))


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
    key8 = key.encode("utf-8")[:8]
    if len(key8) < 8:
        key8 = key8 + b"\x00" * (8 - len(key8))
    data = _pkcs7_pad(plain.encode("utf-8"), 8)
    enc = Cipher(TripleDES(key8 * 3), modes.ECB()).encryptor()
    return (enc.update(data) + enc.finalize()).hex()


def encrypt_cas_password(password: str, key: str) -> str:
    """
    复刻 CAS 登录页 ``encrypt.js`` 的密码加密（AES-CBC / PKCS7 / Base64）。

    前端逻辑：

        var key  = CryptoJS.enc.Utf8.parse(salt);      // salt = #pwdEncryptSalt
        var iv   = CryptoJS.enc.Utf8.parse(randomString(16));
        var data = randomString(64) + password;
        var enc  = CryptoJS.AES.encrypt(data, key, {iv: iv, mode: CBC, padding: Pkcs7});
        return enc.toString();                          // 纯 Base64，不含 IV

    两个容易踩的坑（早期 401 的根因）：
      1. IV 是 randomString(16) 得到的 **16 个 ASCII 字符**，不是 16 个随机字节；
      2. ``toString()`` 只输出密文的 Base64，**不**把 IV 拼在前面，所以这里
         也不做任何拼接。

    ``key`` 必须是 16 个字符（页面 #pwdEncryptSalt 的值）；8 字符盐会直接抛
    ``ValueError: Invalid key size (8) for AES``——那是短信验证码登录用的
    DEFAULT_SALT，与账号密码登录无关。
    """
    key_bytes = key.encode("utf-8")
    plain = (_rnd(64) + password).encode("utf-8")
    iv = _rnd(16).encode("utf-8")
    padded = _pkcs7_pad(plain, 16)
    enc = Cipher(_aes_algorithms.AES(key_bytes), modes.CBC(iv)).encryptor()
    ciphertext = enc.update(padded) + enc.finalize()
    return base64.b64encode(ciphertext).decode("ascii")
