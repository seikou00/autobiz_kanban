# -*- coding: utf-8 -*-
"""**配置项解密** —— 把 ``BEE_ENC_COMMON_`` 前缀的值还原成明文（**不限密码**）。

## 为什么需要它

配置里的某些值是加密的::

    spring:
      datasource:
        password: BEE_ENC_COMMON_3q2T...      # 加密值
        url: jdbc:clickhouse://BEE_ENC_COMMON_xxx@host:8123/db

对应 Java 实现 ``com.cmb.bee.encrytion.BeeSm4EcbEncryptorUtils``
（bee-encryption 1.0.0）：

- **加密**：随机密钥（``UUID`` 的 ``leastSignificantBits`` → 16 位小写 hex →
  取该字符串的 **ASCII 字节**作 SM4 密钥）→ SM4/ECB/PKCS5Padding 加密 →
  ``Base64(密钥16字节 || 密文)``，再加前缀 ``BEE_ENC_COMMON_``；
- **解密**：Base64 解码 → **前 16 字节是密钥** → SM4/ECB 解密 → 去填充 → 明文。

**这个前缀的值都可以解** —— 不只是密码：连接串里的凭据、自定义配置项同样适用。

## 为什么自带 SM4 实现（不装 ``gmssl``）

本机实测 ``import gmssl`` 失败，宿主机器同样未必装得上，而插件其它代码一律
「只用标准库」。所以这里**自带一份纯 Python 的 SM4**（S 盒取自
GB/T 32907-2016，与本机 OpenSSL 的实现逐字节一致）。

**自研密码实现必须自校验**：本模块的 SM4 用国密标准测试向量
（``key = 0123456789abcdeffedcba9876543210`` →
``681edf34d206965e86b3e94f536e4246``）核对；**装了 ``gmssl`` 时还会
交叉校验**（两条实现结果不一致就直接报错，不静默选一个）。

**交叉校验是「第二道保险」，不是「解密的前提」** —— ``gmssl`` 没装、
版本不认识、调用抛异常，一律**跳过校验**（本模块自带实现已用国密标准
向量核对过），**绝不让第三方库的形状问题把能解的值拖成失败**。

## 注释里的死配置不算数

用户提过一条很实在的诉求：「使用 beecrypt.py 脚本时，需要注意是否是注释的代码，
不要把注释的傻不拉几的也来调用」—— 注释掉的配置**不会生效**，
拿它解密、当环境变量纯属白费功夫。

所以 ``find_encrypted_values`` **会认注释**，注释里的密文默认不返回：

- 整行注释：``#`` / ``//`` / ``--`` / ``;`` / ``!`` / ``<!--``；
- 行尾注释：值后面跟的 ``# ...`` / ``// ...``；
- 跨行块注释：``/* ... */`` 与 ``<!-- ... -->``。

**不能误伤生效配置**，所以判定规则是「按文件后缀选注释语法 +
只看看值之前/值之后的代码区」：

- YAML 只认 ``#``，JS/TS 只认 ``//`` 与 ``/* */``，XML 只认 ``<!-- -->``；
- ``https://`` 里的双斜杠不是注释（协议），``abc#def`` 里的 ``#`` 也不是；
- 注释记号必须**前面是空白或行首**才生效，值内部的字符一律不参与判定。

## 红线：明文不落盘

解密出来的明文**只在内存里存在** —— 不写进 ``review/`` 任何产物、
不进命令行（进程列表可见）、不进报告、不进日志（对外只给掩码）。
唯一例外是用户**显式**跑 ``hooks/beecrypt.py --decrypt`` 时打到 stdout 的那一次。

只用标准库，**要求 Python 3.7+**。
"""

import base64
import binascii
import os
import sys
import uuid

# 加密值的前缀
ENC_PREFIX = "BEE_ENC_COMMON_"

# SM4 密钥固定 16 字节；分组 16 字节
KEY_LENGTH = 16
BLOCK_SIZE = 16

# ── SM4（GB/T 32907-2016）─────────────────────────────────────────────────

# S 盒 —— 与本机 OpenSSL / 国密标准实现逐字节一致
SBOX = (
    0xD6, 0x90, 0xE9, 0xFE, 0xCC, 0xE1, 0x3D, 0xB7,
    0x16, 0xB6, 0x14, 0xC2, 0x28, 0xFB, 0x2C, 0x05,
    0x2B, 0x67, 0x9A, 0x76, 0x2A, 0xBE, 0x04, 0xC3,
    0xAA, 0x44, 0x13, 0x26, 0x49, 0x86, 0x06, 0x99,
    0x9C, 0x42, 0x50, 0xF4, 0x91, 0xEF, 0x98, 0x7A,
    0x33, 0x54, 0x0B, 0x43, 0xED, 0xCF, 0xAC, 0x62,
    0xE4, 0xB3, 0x1C, 0xA9, 0xC9, 0x08, 0xE8, 0x95,
    0x80, 0xDF, 0x94, 0xFA, 0x75, 0x8F, 0x3F, 0xA6,
    0x47, 0x07, 0xA7, 0xFC, 0xF3, 0x73, 0x17, 0xBA,
    0x83, 0x59, 0x3C, 0x19, 0xE6, 0x85, 0x4F, 0xA8,
    0x68, 0x6B, 0x81, 0xB2, 0x71, 0x64, 0xDA, 0x8B,
    0xF8, 0xEB, 0x0F, 0x4B, 0x70, 0x56, 0x9D, 0x35,
    0x1E, 0x24, 0x0E, 0x5E, 0x63, 0x58, 0xD1, 0xA2,
    0x25, 0x22, 0x7C, 0x3B, 0x01, 0x21, 0x78, 0x87,
    0xD4, 0x00, 0x46, 0x57, 0x9F, 0xD3, 0x27, 0x52,
    0x4C, 0x36, 0x02, 0xE7, 0xA0, 0xC4, 0xC8, 0x9E,
    0xEA, 0xBF, 0x8A, 0xD2, 0x40, 0xC7, 0x38, 0xB5,
    0xA3, 0xF7, 0xF2, 0xCE, 0xF9, 0x61, 0x15, 0xA1,
    0xE0, 0xAE, 0x5D, 0xA4, 0x9B, 0x34, 0x1A, 0x55,
    0xAD, 0x93, 0x32, 0x30, 0xF5, 0x8C, 0xB1, 0xE3,
    0x1D, 0xF6, 0xE2, 0x2E, 0x82, 0x66, 0xCA, 0x60,
    0xC0, 0x29, 0x23, 0xAB, 0x0D, 0x53, 0x4E, 0x6F,
    0xD5, 0xDB, 0x37, 0x45, 0xDE, 0xFD, 0x8E, 0x2F,
    0x03, 0xFF, 0x6A, 0x72, 0x6D, 0x6C, 0x5B, 0x51,
    0x8D, 0x1B, 0xAF, 0x92, 0xBB, 0xDD, 0xBC, 0x7F,
    0x11, 0xD9, 0x5C, 0x41, 0x1F, 0x10, 0x5A, 0xD8,
    0x0A, 0xC1, 0x31, 0x88, 0xA5, 0xCD, 0x7B, 0xBD,
    0x2D, 0x74, 0xD0, 0x12, 0xB8, 0xE5, 0xB4, 0xB0,
    0x89, 0x69, 0x97, 0x4A, 0x0C, 0x96, 0x77, 0x7E,
    0x65, 0xB9, 0xF1, 0x09, 0xC5, 0x6E, 0xC6, 0x84,
    0x18, 0xF0, 0x7D, 0xEC, 0x3A, 0xDC, 0x4D, 0x20,
    0x79, 0xEE, 0x5F, 0x3E, 0xD7, 0xCB, 0x39, 0x48,
)

# 系统参数 FK
FK = (0xA3B1BAC6, 0x56AA3350, 0x677D9197, 0xB27022DC)

# 固定参数 CK —— 第 k 个字的四个字节是 (28k, 28k+7, 28k+14, 28k+21)（模 256），
# 这样**按公式生成**，比手抄 32 个常量更不容易抄错（抄错一位整条链就废了）。
CK = tuple(
    ((28 * k) << 24) | (((28 * k + 7) & 0xFF) << 16)
    | (((28 * k + 14) & 0xFF) << 8) | ((28 * k + 21) & 0xFF)
    for k in range(32)
)

_MASK32 = 0xFFFFFFFF


# ── 失败分类 ────────────────────────────────────────────────────────────
#
# **每种失败有不同的说法，也有不同的处置** —— 调用方据此决定
# 「改配置 / 重新复制密文 / 取完整的那份密文 / 检查文件编码」，
# 而不是一律报一句「解密失败」让人自己猜。
#
# ``kind``              成因                        该改什么
# ``not-encrypted``     值压根不是加密值            改配置
# ``bad-base64``        密文里有非法字符（脏字符）  重新从源文件复制密文
# ``truncated``         密文被截断（长度不对）      取完整的那一份密文
# ``bad-key``           密钥段长度不对              密文格式不对
# ``key-mismatch``      密钥段与密文不是一对        确认密文与密钥配对
# ``bad-utf8``          明文不是合法 UTF-8          检查文件编码
# ``cross-check``       两套 SM4 实现结果不一致     实现有问题，别硬解
# ``bad-input``         输入本身不合法              改调用方

#: ``kind`` → **该改什么**（给调用方与弹窗用的一句话）
REMEDIES = {
    "not-encrypted": u"改配置：这个值不是 %s 加密值，别拿它去解密。" % ENC_PREFIX,
    "bad-base64": u"重新从源文件复制这份密文 —— 里面混进了换行、空格或全角字符，"
                  u"粘的时候别带空白。",
    "truncated": u"取完整的那一份密文 —— 现在这份是截断的（长度对不上），"
                u"从源文件重新取，别手工截。",
    "bad-key": u"这份密文的格式不对 —— 前 16 字节应当是密钥，重新取完整密文。",
    "bad-length": u"这份密文的格式不对 —— 数据长度不是 16 的倍数，重新取完整密文。",
    "key-mismatch": u"确认密文与它的密钥是同一次加密产生的那一对 —— "
                   u"密钥段（前 16 字节）被换掉或密文被改过。",
    "bad-utf8": u"检查这个配置项的文件编码 —— 解密出来不是合法的 UTF-8，"
               u"多半是 GBK / UTF-16 存的；也可能这串值根本不是这个密钥加密的。",
    "cross-check": u"两套 SM4 实现解出的结果不一致 —— 别硬解，把这条报给插件维护者。",
    "bad-input": u"改调用方：传进来的值不合法。",
}


def remedy(kind):
    """这个失败 kind **该改什么** —— 认不出返回空串。"""
    return REMEDIES.get(kind, u"")


class DecryptError(Exception):
    """解密失败 —— **每种失败有不同的说法**，别都叫「解密失败」。

    调用方据此区分「压根不是加密值」「密文不完整」「密文坏了」
    「明文编码不对」，因为对应的处置完全不同
    （改配置 / 找完整的密文 / 重新取密文 / 检查文件编码）。

    ``kind`` 是**机器可判**的分类（见 :data:`REMEDIES`），
    ``message`` 是给人看的一句话，``remedy`` 是**该改什么**。
    """

    def __init__(self, kind, message):
        Exception.__init__(self, message)
        self.kind = kind
        self.message = message
        self.remedy = REMEDIES.get(kind, u"")

    def describe(self):
        """失败的一句话描述（含「该改什么」）—— 给 CLI 与弹窗用。"""
        if self.remedy:
            return u"%s（%s）—— %s" % (self.message, self.kind, self.remedy)
        return u"%s（%s）" % (self.message, self.kind)


def _rotl(value, bits):
    return ((value << bits) | (value >> (32 - bits))) & _MASK32


def _tau(value):
    """非线性变换 τ —— S 盒逐字节替换。"""
    return ((SBOX[(value >> 24) & 0xFF] << 24)
            | (SBOX[(value >> 16) & 0xFF] << 16)
            | (SBOX[(value >> 8) & 0xFF] << 8)
            | SBOX[value & 0xFF])


def _t(value):
    """轮函数 T —— 扩散变换 L。"""
    temp = _tau(value)
    return temp ^ _rotl(temp, 2) ^ _rotl(temp, 10) ^ _rotl(temp, 18) ^ _rotl(temp, 24)


def _t_prime(value):
    """密钥扩展用的 T' —— 扩散变换 L'。"""
    temp = _tau(value)
    return temp ^ _rotl(temp, 13) ^ _rotl(temp, 23)


def _words(data):
    """字节串 → 4 个大端 32 位字。"""
    return [int.from_bytes(data[index:index + 4], "big")
            for index in range(0, len(data), 4)]


def expand_key(key):
    """密钥扩展 → 32 个轮密钥。"""
    if len(key) != KEY_LENGTH:
        raise DecryptError("bad-key", "SM4 密钥必须是 %d 字节，实际 %d 字节"
                           % (KEY_LENGTH, len(key)))
    words = _words(key)
    keys = [words[index] ^ FK[index] for index in range(4)]
    for index in range(32):
        value = (keys[index + 1] ^ keys[index + 2] ^ keys[index + 3] ^ CK[index])
        keys.append(keys[index] ^ _t_prime(value))
    return keys[4:]


def _crypt_block(block, round_keys):
    """一个分组的 SM4（加密与解密同一套轮密钥，只是轮序反过来）。"""
    x = list(_words(block))
    for index in range(32):
        value = (x[index + 1] ^ x[index + 2] ^ x[index + 3]
                 ^ round_keys[index])
        x.append(x[index] ^ _t(value))
    return b"".join(x[index].to_bytes(4, "big") for index in (35, 34, 33, 32))


def sm4_ecb(key, data, decrypt=False):
    """SM4/ECB（**不带填充处理**）→ 字节串。

    ``decrypt=True`` 时用**逆轮序**的轮密钥 —— SM4 的解密就是把 32 个轮密钥
    倒过来用。
    """
    round_keys = expand_key(key)
    if decrypt:
        round_keys = list(reversed(round_keys))
    if len(data) % BLOCK_SIZE:
        raise DecryptError("bad-length", "SM4 数据长度必须是 %d 的倍数，实际 %d"
                           % (BLOCK_SIZE, len(data)))
    out = []
    for index in range(0, len(data), BLOCK_SIZE):
        out.append(_crypt_block(data[index:index + BLOCK_SIZE], round_keys))
    return b"".join(out)


def _pad(data):
    """PKCS7 / PKCS5Padding（块长 16 时两者等价）→ 补齐到 16 的倍数。"""
    size = BLOCK_SIZE
    padding = size - (len(data) % size)
    return data + bytes([padding]) * padding


def _unpad(data):
    """去 PKCS7 填充 —— **填充不合法直接失败**（不静默截断）。

    **填充不合法 = 密钥与密文不是一对**（``key-mismatch``）——
    不是「密文不完整」也不是「文件编码不对」。这三个成因的处置完全不同，
    所以必须分开报，不能都叫「密文与密钥对不上」。
    """
    if not data:
        raise DecryptError("truncated", "解密结果是空的 —— 密文没有正文")
    padding = data[-1]
    if padding < 1 or padding > BLOCK_SIZE or padding > len(data):
        raise DecryptError("key-mismatch",
                           "解密结果的填充字节不合法（%r）—— 密钥段与密文不是一对"
                           % (padding,))
    if data[-padding:] != bytes([padding]) * padding:
        raise DecryptError("key-mismatch",
                           "解密结果的填充字节不合法 —— 密钥段与密文不是一对")
    return data[:-padding]


def _random_key():
    """随机密钥 —— 模拟 Java 端 ``DigestUtils.a(long)``。

    ``UUID`` 的 ``leastSignificantBits``（64 位无符号）→ 16 位小写 hex 字符串
    → **该字符串的 ASCII 字节（16 字节）**即 SM4 密钥。
    """
    least_significant_bits = uuid.uuid4().int & ((1 << 64) - 1)
    return ("%016x" % least_significant_bits).encode("ascii")


def is_encrypted(value):
    """这个值是不是 ``BEE_ENC_COMMON_`` 加密值。"""
    if value is None:
        return False
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except Exception:
            return False
    if not isinstance(value, str):
        return False
    return value.strip().startswith(ENC_PREFIX)


#: Base64 字母表（外加补位 ``=``）—— 用来**逐字符**核对密文。
_B64_ALPHABET = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")


def _dirty_chars(payload):
    """密文里的**非法字符**（不在 Base64 字母表里）→ ``[(位置, 字符), ...]``。

    **为什么不用 ``b64decode(validate=False)``** —— 那会把非法字符
    **静默丢掉**，然后解出一堆垃圾，最后报「密文与密钥对不上」。
    **真正的原因（密文里混进了脏字符）就这么被掩盖了**，
    调用方会去查密钥，而该做的是重新复制一份干净的密文。

    所以这里**先逐字符核对**，把脏字符**当独立成因**报出来。
    """
    dirty = []
    for index, char in enumerate(payload):
        if char in _B64_ALPHABET or char == "=":
            continue
        dirty.append((index, char))
        if len(dirty) >= 3:
            break
    return dirty


def decrypt_value(value):
    """解密一个 ``BEE_ENC_COMMON_`` 值 → 明文字符串。

    **明文只在返回值里** —— 调用方自己决定怎么用（内存 / 环境变量），
    本模块**不写任何文件**。

    **四种成因分开报**（别都叫「密文与密钥对不上」）：

    1. **脏字符** —— 密文里混进了换行 / 空格 / 全角字符；
    2. **截断** —— 密文长度不是 16 的倍数（少了一截）；
    3. **密钥错位** —— 密钥段与密文不是一对；
    4. **编码错** —— 解开了，但明文不是合法 UTF-8。
    """
    if value is None:
        raise DecryptError("not-encrypted", "没有值可解密")
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    text = value.strip()
    if not text:
        raise DecryptError("not-encrypted", "值是空的")
    if not text.startswith(ENC_PREFIX):
        raise DecryptError("not-encrypted",
                           "这个值不是 %s 加密值（开头是 %r）"
                           % (ENC_PREFIX, text[:len(ENC_PREFIX) + 4]))
    payload = text[len(ENC_PREFIX):].strip()
    if not payload:
        raise DecryptError("not-encrypted", "加密值里没有密文（只有前缀）")

    # ── 成因 ①：脏字符 ────────────────────────────────────────────
    dirty = _dirty_chars(payload)
    if dirty:
        detail = u"、".join(u"第 %d 个是 %r" % (index + 1, char)
                           for index, char in dirty)
        raise DecryptError("bad-base64",
                           u"密文里有非法字符（%s）—— 不是合法的 Base64" % detail)

    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as error:
        # **Base64 层的报错也要分流** —— 「补位不对」是**截断**，
        # 「多挂了字符」是**脏字符**，别一股脑报成「不是合法 Base64」。
        text = str(error)
        if "padding" in text.lower() and "excess" in text.lower():
            raise DecryptError("bad-base64",
                               u"密文末尾多挂了补位符（%s）—— 不是合法的 Base64"
                               % text)
        if "padding" in text.lower() or "multiple of 4" in text.lower():
            raise DecryptError("truncated",
                               u"密文的补位对不上（%s）—— 密文被截断了，"
                               u"取完整的那一份" % text)
        raise DecryptError("bad-base64", "密文不是合法的 Base64：%s" % text)

    if len(raw) <= KEY_LENGTH:
        raise DecryptError("truncated",
                           "密文太短（%d 字节）—— 至少要有 16 字节密钥 + 16 字节密文"
                           % len(raw))
    key = raw[:KEY_LENGTH]
    body = raw[KEY_LENGTH:]

    # ── 成因 ②：截断 ──────────────────────────────────────────────
    # **密文体必须是 16 的倍数** —— 不是就是被截掉了（少了几块）。
    # 这一步**在解密之前**判，所以「截断」不会被误报成「密钥对不上」。
    if len(body) % BLOCK_SIZE:
        raise DecryptError(
            "truncated",
            u"密文被截断了（密文体 %d 字节，不是 %d 的倍数，差 %d 字节）"
            u"—— 少了整块的数据" % (len(body), BLOCK_SIZE,
                                     BLOCK_SIZE - len(body) % BLOCK_SIZE))

    # ── 成因 ③：密钥错位 ──────────────────────────────────────────
    plain = _unpad(sm4_ecb(key, body, decrypt=True))

    # ── 成因 ④：编码错 ────────────────────────────────────────────
    try:
        text_out = plain.decode("utf-8")
    except UnicodeDecodeError:
        raise DecryptError("bad-utf8",
                           u"解密成功了，但结果不是合法的 UTF-8 —— "
                           u"多半是这个配置项的文件不是 UTF-8 编码")
    return _cross_check(key, body, text_out)


def _as_bytes(value):
    """gmssl 某些版本返回 ``bytes``、某些返回 ``str`` —— 统一成字节串。"""
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    raise DecryptError("cross-check",
                       "gmssl 返回了意料之外的类型：%s" % type(value).__name__)


def _gmssl_raw_decrypt(key, body, CryptSM4, SM4_DECRYPT):
    """gmssl 解出的**原始密文体**（**不去填充**）→ 字节串；取不到返回 ``None``。

    **为什么要原始密文体** —— 各版本 ``crypt_ecb`` 的填充语义不一样：

    - gmssl 3.2.1 / 3.2.2：解密时**自动去掉 PKCS7 填充**，返回的已是明文；
    - 更早的版本：``crypt_ecb(data, padding=True)`` 默认也去填充，
      ``padding=False`` 才给回带填充的密文块。

    拿到的结果「要么是明文、要么是带填充的密文块」，不能假定是哪一种。
    早先版本不管拿到哪种都再 ``_unpad`` 一次 —— 拿到明文时等于把明文
    当密文块去解，必然报「填充字节不合法（明文最后一个字节）」，
    把「两套实现其实一致」误判成「交叉校验失败」。

    取原始密文体有两条路，**优先走公开 API**：

    1. **公开 API**（gmssl 3.2.2+）：``CryptSM4(mode, padding_mode)``，
       ``padding_mode=-1`` 即「不填充」→ ``crypt_ecb`` 直接给回原始密文体；
    2. **老版本**（3.2.1 只有 ``CryptSM4(mode)``）：逐块调 ``one_round``。

    两条都取不到 → 返回 ``None``（调用方降级为「不校验」）。
    """
    # ① 公开 API：padding_mode=-1（不填充）
    try:
        crypt = CryptSM4(SM4_DECRYPT, -1)
        crypt.set_key(key, SM4_DECRYPT)
        return _as_bytes(crypt.crypt_ecb(body))
    except Exception:
        pass
    # ② 老版本：one_round + sk 逐块变换
    try:
        crypt = CryptSM4()
        crypt.set_key(key, SM4_DECRYPT)
        sk = getattr(crypt, "sk", None)
        one_round = getattr(crypt, "one_round", None)
        if sk is None or one_round is None:
            return None
        out = []
        for index in range(0, len(body), BLOCK_SIZE):
            block = body[index:index + BLOCK_SIZE]
            out += one_round(sk, list(block))
        return _as_bytes(bytes(bytearray(out)))
    except Exception:
        return None


def _gmssl_plain_decrypt(key, body, CryptSM4, SM4_DECRYPT):
    """gmssl 解出的**明文**（各版本都会自动去填充）→ 字节串；取不到返回 ``None``。"""
    try:
        crypt = CryptSM4()
        crypt.set_key(key, SM4_DECRYPT)
        return _as_bytes(crypt.crypt_ecb(body))
    except Exception:
        return None


def _cross_check(key, body, plain_text):
    """装了 ``gmssl`` 就**交叉校验** —— 两条实现不一致直接失败。

    不装就**不校验**（本模块自带实现已用国密标准向量核对过）。

    **只比同形态** —— 优先比**原始密文体**（不带填充，两者逐字节可比）；
    取不到原始密文体才比**明文**。这样「谁多去了一次填充」不会造成误判。

    **``gmssl`` 不可用（没装 / 版本不认识 / 调用抛异常）→ 跳过校验**，
    不判失败 —— 交叉校验是**可选的第二道保险**，本模块自带实现已用国密
    标准向量核对过；让第三方库的形状问题把能解的值拖成失败是本末倒置。
    """
    try:
        from gmssl.sm4 import CryptSM4, SM4_DECRYPT
    except Exception:
        return plain_text
    ours_raw = sm4_ecb(key, body, decrypt=True)

    gmssl_raw = _gmssl_raw_decrypt(key, body, CryptSM4, SM4_DECRYPT)
    if gmssl_raw is not None and len(gmssl_raw) == len(ours_raw):
        if gmssl_raw == ours_raw:
            return plain_text
        raise DecryptError("cross-check",
                           "两套 SM4 实现解出的结果不一致 —— 密钥或密文有问题")
    # 原始密文体取不到（或长度对不上 → 某个版本把 -1 解释成了别的填充）
    # → 退回比明文。
    gmssl_plain = _gmssl_plain_decrypt(key, body, CryptSM4, SM4_DECRYPT)
    if gmssl_plain is None:
        return plain_text
    if gmssl_plain != _unpad(ours_raw):
        raise DecryptError("cross-check",
                           "两套 SM4 实现解出的结果不一致 —— 密钥或密文有问题")
    return plain_text


def encrypt_value(plain_text, key=None):
    """明文 → ``BEE_ENC_COMMON_...``（自测与造配置用）。

    默认用**随机密钥**（与 Java 端一致：每次结果都不同）。
    """
    if plain_text is None:
        raise DecryptError("bad-input", "没有明文可加密")
    if isinstance(plain_text, bytes):
        data = plain_text
    else:
        data = str(plain_text).encode("utf-8")
    if key is None:
        key = _random_key()
    if len(key) != KEY_LENGTH:
        raise DecryptError("bad-key", "SM4 密钥必须是 %d 字节" % KEY_LENGTH)
    body = sm4_ecb(key, _pad(data))
    return ENC_PREFIX + base64.b64encode(key + body).decode("ascii")


def mask(value):
    """掩码 —— **对外输出明文前的默认动作**。

    短值全掩码，长值保留头尾各两个字符。
    """
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    text = str(value)
    if len(text) <= 8:
        return "*" * len(text)
    return "%s%s%s" % (text[:2], "*" * 6, text[-2:])


def masked(value):
    """这个值是不是加密值 → 返回掩码后的密文；不是 → 返回原值掩码。"""
    if is_encrypted(value):
        text = str(value).strip()
        return mask(text[len(ENC_PREFIX):])
    return mask(value)


# ── 注释识别 ──────────────────────────────────────────────────────────
# 用户明确要求：「使用 beecrypt.py 脚本时，需要注意是否是注释的代码，
# 不要把注释的傻不拉几的也来调用」—— 注释掉的死配置不会生效，
# 拿它解密、当环境变量都是白费功夫，所以扫描阶段就要挡掉。
#
# **按文件后缀** 决定注释语法 —— 不能一刀切：
# YAML 里只有 ``#`` 是注释（``//`` 不是），JS 里 ``//`` 是注释，
# 但 ``https://`` 里的双斜杠是协议不是注释；XML 只有 ``<!-- -->``。
_COMMENT_SYNTAX = {
    ".yml": (("#",), ()),
    ".yaml": (("#",), ()),
    ".properties": (("#", "!"), ()),
    ".json": (("//",), (("/*", "*/"),)),
    ".xml": ((), (("<!--", "-->"),)),
    ".conf": (("#",), ()),
    ".cfg": (("#", ";"), ()),
    ".ini": (("#", ";"), ()),
    ".env": (("#",), ()),
    ".txt": (("#",), ()),
    ".sh": (("#",), ()),
    ".bash": (("#",), ()),
    ".js": (("//",), (("/*", "*/"),)),
    ".jsx": (("//",), (("/*", "*/"),)),
    ".ts": (("//",), (("/*", "*/"),)),
    ".tsx": (("//",), (("/*", "*/"),)),
    ".mjs": (("//",), (("/*", "*/"),)),
    ".cjs": (("//",), (("/*", "*/"),)),
    ".sql": (("--",), ()),
    ".lua": (("--",), ()),
}

# 未知后缀的兜底 —— 只认 ``#``（宁可漏判，也别误杀生效配置）
_DEFAULT_SYNTAX = (("#",), ())

# 引号前允许出现「字符串开始」的位置 —— 否则 ``it's`` 的撇号会被
# 当成字符串开头，整行后面的注释就都识别不出来了
_QUOTE_PRECEDERS = " \t=:,([{"


def _line_comment_token(line, index, tokens):
    """这个位置是不是行注释的开始 —— 是则返回注释记号，否则返回 ``None``。

    判定只看**记号前面的字符**（值内部的字符不参与判定）：
    ``abc#def`` 的 ``#`` 紧跟在字符后面 → 不是注释；
    ``abc # def`` 前面是空白 → 是注释。
    """
    for token in tokens:
        if not line.startswith(token, index):
            continue
        if token == "!":
            # properties 的 ``!`` 注释只在行首（否则 ``a!b`` 是值的一部分）
            if line[:index].strip():
                continue
            return token
        before = line[index - 1] if index else ""
        if token == "//" and before == ":":
            # ``https://`` —— 协议里的双斜杠不是注释
            continue
        if before and not before.isspace():
            # 紧跟在别的字符后面 → 不是注释（如 ``abc#def``、``a;b``）
            continue
        return token
    return None


def _can_open_quote(line, index):
    """这个引号是不是字符串的开始 —— ``it's`` 这种撇号不算。"""
    if index == 0:
        return True
    before = line[index - 1]
    return before.isspace() or before in _QUOTE_PRECEDERS


def _comment_spans(line, syntax, in_block):
    """算出这一行的注释区间 ``[(start, end)]`` 与行末的块注释状态。

    ``in_block`` 是上一行延续下来的块注释状态（跨行注释必须带下来）。
    """
    line_tokens, block_pairs = syntax
    spans = []
    index = 0
    length = len(line)
    quote = None
    while index < length:
        char = line[index]
        if in_block:
            closer = in_block
            stop = line.find(closer, index)
            if stop < 0:
                spans.append((index, length))
                return spans, closer
            spans.append((index, stop + len(closer)))
            index = stop + len(closer)
            in_block = None
            continue
        if quote:
            # 字符串内部的 ``#`` / ``//`` 不是注释
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        opened = None
        for opener, closer in block_pairs:
            if line.startswith(opener, index):
                opened = (opener, closer)
                break
        if opened:
            in_block = opened[1]
            index += len(opened[0])
            continue
        if _line_comment_token(line, index, line_tokens):
            spans.append((index, length))
            return spans, None
        if char in ("'", '"') and _can_open_quote(line, index):
            quote = char
        index += 1
    return spans, in_block


def _position_in_spans(spans, position):
    """这个位置是不是落在某个注释区间里。"""
    for start, end in spans:
        if start <= position < end:
            return True
    return False


def find_encrypted_values(root, suffixes=None, max_bytes=2 * 1024 * 1024,
                          include_commented=False):
    """扫目录 → 所有带前缀的值 → ``[{"file", "line", "key", "masked", "commented"}]``。

    **只找位置，不解内容** —— 解密要显式动作（``--decrypt`` / ``--run``）。

    **注释里的死配置默认不返回** —— 注释掉的值不会生效，
    拿它解密/当环境变量是白费功夫（用户明确提过这个诉求）。
    ``include_commented=True`` 时一并返回（``commented=True``），
    供 CLI 报一句「另有 N 处出现在注释里（已跳过）」。
    """
    import re

    pattern = re.compile(re.escape(ENC_PREFIX) + r"[A-Za-z0-9+/=]{8,}")
    key_pattern = re.compile(r"([A-Za-z0-9_.\-]+)\s*[:=]\s*$")
    allowed = tuple(suffix.lower() for suffix in
                    (suffixes or (".yml", ".yaml", ".properties", ".xml",
                                  ".json", ".conf", ".cfg", ".ini", ".env",
                                  ".txt", ".sh", ".bash", ".js", ".jsx",
                                  ".ts", ".tsx", ".mjs", ".cjs", ".sql",
                                  ".lua")))
    found = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [item for item in dirs
                   if item not in (".git", "target", "node_modules", "dist",
                                   "build", "__pycache__", ".idea")]
        for name in files:
            if allowed and not name.lower().endswith(allowed):
                continue
            path = os.path.join(current, name)
            try:
                if os.path.getsize(path) > max_bytes:
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    lines = handle.readlines()
            except Exception:
                continue
            suffix = os.path.splitext(name)[1].lower()
            syntax = _COMMENT_SYNTAX.get(suffix, _DEFAULT_SYNTAX)
            in_block = None
            for number, line in enumerate(lines, 1):
                # 注释区间**每行都要算** —— 块注释状态要跨行传递，
                # 所以不能因为这行没有密文就跳过
                spans, in_block = _comment_spans(line, syntax, in_block)
                if ENC_PREFIX not in line:
                    continue
                for match in pattern.finditer(line):
                    commented = _position_in_spans(spans, match.start())
                    if commented and not include_commented:
                        continue
                    key_match = key_pattern.search(line[:match.start()])
                    found.append({
                        "file": path,
                        "line": number,
                        "key": key_match.group(1) if key_match else "",
                        "masked": mask(match.group(0)[len(ENC_PREFIX):]),
                        "commented": commented,
                    })
    return found


def self_test():
    """国密标准向量自校验；实现被误改时 import 直接失败。"""
    key = bytes.fromhex("0123456789abcdeffedcba9876543210")
    plain = bytes.fromhex("0123456789abcdeffedcba9876543210")
    expected = bytes.fromhex("681edf34d206965e86b3e94f536e4246")
    return sm4_ecb(key, plain) == expected and sm4_ecb(key, expected, decrypt=True) == plain


if not self_test():
    raise DecryptError("self-test", "SM4 国密标准向量自校验失败")


if __name__ == "__main__":
    # 这个模块是**库**，没有命令行入口。直接跑它会「静默成功」（exit 0、无任何输出），
    # 用的人会据此以为「脚本没有解密能力 / 找错了文件」。
    # 所以这里明确报错，并指向真正的命令行入口：hooks/beecrypt.py。
    sys.stderr.write(
        u"[beecrypt] 这是库模块，没有命令行入口（直接跑它不会有任何输出）。\n"
        u"[beecrypt] 解密 / 加密 / 扫描请用插件根目录下的 hooks/beecrypt.py：\n"
        u"[beecrypt]   python \"<插件根目录>/hooks/beecrypt.py\" --decrypt \"BEE_ENC_COMMON_xxx\"\n"
        u"[beecrypt]   python \"<插件根目录>/hooks/beecrypt.py\" --scan \"<项目目录>\"\n")
    sys.exit(2)
