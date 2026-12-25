"""纯 Python AES-CBC（PKCS7），用于 leadin 短信登录的手机号加密。

官方页面用 CryptoJS 的 ``AES.encrypt(Utf8.parse(手机号), Utf8.parse(key),
{iv: Utf8.parse(iv), mode: CBC, padding: Pkcs7}).toString()``，结果是密文的
Base64。容器内没有 pycryptodome / cryptography，所以这里自带一份只做加密的
实现（128/192/256 位密钥），并用 NIST SP 800-38A 的 CBC-AES128 向量做单测。

只实现加密：官方链路只需要把手机号加密后提交，解密方向用不到。
"""
from __future__ import annotations

import base64

__all__ = ['encrypt_blocks', 'encrypt_text', 'key_size']


def _xtime(value):
    return ((value << 1) ^ 0x1B) & 0xFF if value & 0x80 else (value << 1) & 0xFF


def _mul(left, right):
    result = 0
    while right:
        if right & 1:
            result ^= left
        left = _xtime(left)
        right >>= 1
    return result & 0xFF


def _inverse(value):
    if value == 0:
        return 0
    for candidate in range(1, 256):
        if _mul(value, candidate) == 1:
            return candidate
    raise ValueError('GF(2^8) 中不存在逆元')


def _affine(value):
    result = value
    for shift in (1, 2, 3, 4):
        result ^= ((value << shift) | (value >> (8 - shift))) & 0xFF
    return result ^ 0x63


SBOX = [_affine(_inverse(index)) for index in range(256)]
RCON = [0x01]
for _ in range(13):
    RCON.append(_xtime(RCON[-1]))


def key_size(key):
    """返回密钥字节长度对应的 AES 轮数。"""
    if len(key) not in (16, 24, 32):
        raise ValueError('AES 密钥必须是 16、24 或 32 字节')
    return {16: 10, 24: 12, 32: 14}[len(key)]


def _expand_key(key):
    rounds = key_size(key)
    words_per_key = len(key) // 4
    words = [list(key[index:index + 4]) for index in range(0, len(key), 4)]
    for index in range(len(words), 4 * (rounds + 1)):
        word = list(words[index - 1])
        if index % words_per_key == 0:
            word = [SBOX[value] for value in word[1:] + word[:1]]
            word[0] ^= RCON[index // words_per_key - 1]
        elif words_per_key == 8 and index % words_per_key == 4:
            word = [SBOX[value] for value in word]
        previous = words[index - words_per_key]
        words.append([word[offset] ^ previous[offset] for offset in range(4)])
    return [sum(words[4 * round_index:4 * round_index + 4], []) for round_index in range(rounds + 1)]


def _add_round_key(state, round_key):
    return [value ^ round_key[index] for index, value in enumerate(state)]


def _sub_bytes(state):
    return [SBOX[value] for value in state]


def _shift_rows(state):
    # 第 r 行左移 r 位：new[r][c] = old[r][(c + r) % 4]（state 按列存放）
    result = [0] * 16
    for column in range(4):
        for row in range(4):
            result[column * 4 + row] = state[((column + row) % 4) * 4 + row]
    return result


def _mix_columns(state):
    result = [0] * 16
    for column in range(4):
        base = column * 4
        a0, a1, a2, a3 = state[base:base + 4]
        result[base] = _mul(a0, 2) ^ _mul(a1, 3) ^ a2 ^ a3
        result[base + 1] = a0 ^ _mul(a1, 2) ^ _mul(a2, 3) ^ a3
        result[base + 2] = a0 ^ a1 ^ _mul(a2, 2) ^ _mul(a3, 3)
        result[base + 3] = _mul(a0, 3) ^ a1 ^ a2 ^ _mul(a3, 2)
    return result


def _encrypt_block(block, round_keys):
    state = _add_round_key(list(block), round_keys[0])
    for index in range(1, len(round_keys) - 1):
        state = _add_round_key(_mix_columns(_shift_rows(_sub_bytes(state))), round_keys[index])
    state = _add_round_key(_shift_rows(_sub_bytes(state)), round_keys[-1])
    return bytes(state)


def encrypt_blocks(data, key, iv):
    """CBC 加密整块数据（不补位），返回与输入等长的密文。"""
    if len(data) % 16:
        raise ValueError('未补位的数据长度必须是 16 字节的整数倍')
    if len(iv) != 16:
        raise ValueError('CBC 初始向量必须是 16 字节')
    round_keys = _expand_key(key)
    previous = bytes(iv)
    output = bytearray()
    for offset in range(0, len(data), 16):
        block = bytes(left ^ right for left, right in zip(data[offset:offset + 16], previous))
        previous = _encrypt_block(block, round_keys)
        output += previous
    return bytes(output)


def encrypt_text(plaintext, key, iv):
    """与官方页面一致的 AES-CBC + PKCS7 + Base64。key/iv 为 UTF-8 文本。"""
    data = plaintext.encode('utf-8')
    key_bytes, iv_bytes = key.encode('utf-8'), iv.encode('utf-8')
    padding = 16 - len(data) % 16
    padded = data + bytes([padding]) * padding
    return base64.b64encode(encrypt_blocks(padded, key_bytes, iv_bytes)).decode('ascii')
