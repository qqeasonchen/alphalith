"""纯 Python AES-256-CBC 解密（零第三方依赖，仅用于飞书/Lark 加密事件）。

飞书开放平台的事件加密规则：
    key = SHA256(encrypt_key)
    iv  = key[:16]
    AES-256-CBC + PKCS#7 padding，密文 Base64 编码

这里只实现解密方向（AES-256 decrypt block + CBC 链接 + PKCS#7 去填充）。
性能不是目标（事件体积很小），正确性由 tests/test_lark.py 中的 NIST / OpenSSL
固定向量保证。
"""
from __future__ import annotations

import base64

_BLOCK = 16


def _gf_mul(a: int, b: int) -> int:
    """GF(2^8) 乘法，不可约多项式 x^8 + x^4 + x^3 + x + 1 (0x11B)。"""
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _gf_inv(a: int) -> int:
    """GF(2^8) 求逆（a^254），0 的逆约定为 0。"""
    if a == 0:
        return 0
    result = 1
    base = a
    exp = 254
    while exp:
        if exp & 1:
            result = _gf_mul(result, base)
        base = _gf_mul(base, base)
        exp >>= 1
    return result


def _rotl8(x: int, n: int) -> int:
    return ((x << n) | (x >> (8 - n))) & 0xFF


def _build_sbox() -> list[int]:
    box = []
    for i in range(256):
        inv = _gf_inv(i)
        s = (
            inv
            ^ _rotl8(inv, 1)
            ^ _rotl8(inv, 2)
            ^ _rotl8(inv, 3)
            ^ _rotl8(inv, 4)
            ^ 0x63
        )
        box.append(s & 0xFF)
    return box


_SBOX = _build_sbox()
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i

_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8]


def _expand_key_256(key: bytes) -> list[int]:
    """AES-256 密钥扩展，返回 60 个 32-bit 字的扁平字节列表（240 字节）。"""
    if len(key) != 32:
        raise ValueError("AES-256 需要 32 字节密钥")
    nk = 8
    nr = 14
    words: list[list[int]] = [list(key[4 * i: 4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        temp = list(words[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]            # RotWord
            temp = [_SBOX[b] for b in temp]       # SubWord
            temp[0] ^= _RCON[i // nk - 1]
        elif i % nk == 4:
            temp = [_SBOX[b] for b in temp]       # SubWord
        words.append([words[i - nk][j] ^ temp[j] for j in range(4)])
    return [b for word in words for b in word]


def _decrypt_block(block: bytes, round_keys: list[int]) -> bytes:
    nr = 14
    s = list(block)

    def add_round_key(rnd: int) -> None:
        off = rnd * 16
        for i in range(16):
            s[i] ^= round_keys[off + i]

    def inv_shift_rows(state: list[int]) -> list[int]:
        out = [0] * 16
        for r in range(4):
            for c in range(4):
                out[r + 4 * c] = state[r + 4 * ((c - r) % 4)]
        return out

    def inv_mix_columns(state: list[int]) -> list[int]:
        out = [0] * 16
        for c in range(4):
            a0, a1, a2, a3 = state[4 * c: 4 * c + 4]
            out[4 * c] = _gf_mul(a0, 14) ^ _gf_mul(a1, 11) ^ _gf_mul(a2, 13) ^ _gf_mul(a3, 9)
            out[4 * c + 1] = _gf_mul(a0, 9) ^ _gf_mul(a1, 14) ^ _gf_mul(a2, 11) ^ _gf_mul(a3, 13)
            out[4 * c + 2] = _gf_mul(a0, 13) ^ _gf_mul(a1, 9) ^ _gf_mul(a2, 14) ^ _gf_mul(a3, 11)
            out[4 * c + 3] = _gf_mul(a0, 11) ^ _gf_mul(a1, 13) ^ _gf_mul(a2, 9) ^ _gf_mul(a3, 14)
        return out

    add_round_key(nr)
    for rnd in range(nr - 1, -1, -1):
        s = inv_shift_rows(s)
        s = [_INV_SBOX[b] for b in s]
        add_round_key(rnd)
        if rnd > 0:
            s = inv_mix_columns(s)
    return bytes(s)


def aes256_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-256-CBC 解密（不做去填充，返回原始明文块）。"""
    if len(key) != 32:
        raise ValueError("AES-256 需要 32 字节密钥")
    if len(iv) != _BLOCK:
        raise ValueError("IV 需要 16 字节")
    if not ciphertext or len(ciphertext) % _BLOCK:
        raise ValueError("密文长度必须为 16 的正整数倍")
    round_keys = _expand_key_256(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(ciphertext), _BLOCK):
        block = ciphertext[i: i + _BLOCK]
        dec = _decrypt_block(block, round_keys)
        out.extend(a ^ b for a, b in zip(dec, prev))
        prev = block
    return bytes(out)


def decrypt_event_payload(encrypt_b64: str, encrypt_key: str) -> str:
    """按飞书规则解密事件密文并去除 PKCS#7 填充，返回 UTF-8 明文。"""
    import hashlib

    if not encrypt_key:
        raise ValueError("缺少 encrypt_key")
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    try:
        ciphertext = base64.b64decode(encrypt_b64)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"密文不是合法 Base64: {e}") from e
    raw = aes256_cbc_decrypt(ciphertext, key, key[:16])
    pad = raw[-1]
    if pad < 1 or pad > _BLOCK or raw[-pad:] != bytes([pad]) * pad:
        raise ValueError("解密失败：PKCS#7 填充非法（检查 encrypt_key）")
    return raw[:-pad].decode("utf-8")
