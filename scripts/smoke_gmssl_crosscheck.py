# -*- coding: utf-8 -*-
"""**真跑** beecrypt 的交叉校验路径 —— 不跑单测，只跑**真代码**。

覆盖七条路径（用桩替换 ``gmssl``，不要求本机装 gmssl）：

1. **没装 gmssl** → 跳过交叉校验，照样能解；
2. **gmssl 3.x 语义**（``crypt_ecb`` 解密时**自动去填充**）→ 必须能解
   —— 这正是 2026-12-03 修的那个 bug：旧代码把 gmssl 的返回值又去了一次
   填充，把「两套实现其实一致」误判成「交叉校验失败」；
3. **gmssl 3.2.1 语义**（``CryptSM4(mode)`` 无 ``padding_mode``，靠
   ``one_round`` 取原始密文体）→ 必须能解；
4. **gmssl 3.2.2 语义**（``padding_mode=-1``）→ 必须能解；
5. **gmssl 返回垃圾数据**（两套实现真的不一致）→ 必须报错 cross-check；
6. **gmssl 调用抛异常**（第三方库形状不对）→ 必须**跳过校验**并解出来
   —— 交叉校验是可选的第二道保险，不能把能解的值拖成失败；
7. **本机真装的 gmssl**（若有）→ 必须能解。

跑法：``py -3 scripts/smoke_gmssl_crosscheck.py``
"""

import base64
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import beecrypt  # noqa: E402

CIPHER = u"BEE_ENC_COMMON_OWQ5NTgyZGE2NGUwMjY3N2Y+RkGJB4UkeON0r9DiPM8="
EXPECTED = u"Qzmp123!@#"

PASSED = []
FAILED = []


def check(name, ok, detail=u""):
    (PASSED if ok else FAILED).append(name)
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                         (u"\n       " + detail) if detail else u""))


# ── 桩 gmssl ────────────────────────────────────────────────────────────
#
# 桩必须**按各版本的真实形状**来：3.2.2 的 ``CryptSM4(mode, padding_mode)``
# 与 3.2.1 的 ``CryptSM4(mode)`` 签名不同；3.x 的 ``crypt_ecb`` 解密时
# 自动去填充。桩里的解密本身借用自带实现（它已被国密标准向量核对过），
# 这里要验的是**调用路径与失败语义**，不是密码学本身。

SM4_ENCRYPT = 0
SM4_DECRYPT = 2


class _Base(object):
    def __init__(self, mode=SM4_ENCRYPT):
        self.mode = mode
        self._key = b""

    def set_key(self, key, mode=SM4_ENCRYPT):
        self._key = bytes(key)
        self.mode = mode

    def _raw(self, body):
        return beecrypt.sm4_ecb(self._key, bytes(body), decrypt=True)


class StripCryptSM4(_Base):
    """gmssl 3.x：``crypt_ecb`` 解密时**自动去填充**，返回明文。"""

    def crypt_ecb(self, input_data):
        raw = self._raw(input_data)
        return raw[:len(raw) - raw[-1]]


class StripOldCryptSM4(_Base):
    """gmssl 3.2.1：``CryptSM4(mode)`` 没有 ``padding_mode``，但有
    ``sk`` / ``one_round``。"""

    @property
    def sk(self):
        return [0] * 32

    def one_round(self, sk, in_put):
        raw = beecrypt.sm4_ecb(self._key, bytes(bytearray(in_put)),
                               decrypt=True)
        return list(bytearray(raw))

    def crypt_ecb(self, input_data):
        raw = self._raw(input_data)
        return raw[:len(raw) - raw[-1]]


class RawCryptSM4(StripCryptSM4):
    """gmssl 3.2.2：``CryptSM4(mode, padding_mode)``，``padding_mode=-1``
    即不填充 → ``crypt_ecb`` 给回**原始密文体**。"""

    def __init__(self, mode=SM4_ENCRYPT, padding_mode=0):
        _Base.__init__(self, mode)
        self.padding_mode = padding_mode

    def crypt_ecb(self, input_data):
        return self._raw(input_data)


class GarbageCryptSM4(_Base):
    """gmssl 返回垃圾数据 —— 模拟两套实现**真的**不一致。"""

    def crypt_ecb(self, input_data):
        return b"\x00" * len(input_data)


class BoomCryptSM4(_Base):
    """gmssl 调用直接抛异常 —— 模拟第三方库形状不对。"""

    def crypt_ecb(self, input_data):
        raise Exception("stub: gmssl 解不开")


def install_stub(crypt_class):
    """把桩 gmssl 装进 ``sys.modules``（``beecrypt`` 是延迟 import 的）。"""
    module = types.ModuleType("gmssl")
    sm4 = types.ModuleType("gmssl.sm4")
    sm4.CryptSM4 = crypt_class
    sm4.SM4_ENCRYPT = SM4_ENCRYPT
    sm4.SM4_DECRYPT = SM4_DECRYPT
    module.sm4 = sm4
    sys.modules["gmssl"] = module
    sys.modules["gmssl.sm4"] = sm4


def uninstall_stub():
    sys.modules.pop("gmssl", None)
    sys.modules.pop("gmssl.sm4", None)


def try_decrypt(cipher=CIPHER):
    """→ (明文, 错误) —— 错误为 None 表示解成功。"""
    try:
        return beecrypt.decrypt_value(cipher), None
    except beecrypt.DecryptError as error:
        return None, error


def main():
    # ① 没装 gmssl → 跳过校验
    uninstall_stub()
    text, error = try_decrypt()
    check(u"① 没装 gmssl → 跳过校验，照样能解", text == EXPECTED,
          u"明文=%r 错误=%s" % (text, error))

    # ② gmssl 3.x 语义（自动去填充）—— 本次 bug 的回归点
    install_stub(StripCryptSM4)
    text, error = try_decrypt()
    check(u"② gmssl 3.x（自动去填充）→ 能解", text == EXPECTED,
          u"明文=%r 错误=%s" % (text, error))

    # ③ gmssl 3.2.1 语义（one_round 取原始密文体）
    install_stub(StripOldCryptSM4)
    text, error = try_decrypt()
    check(u"③ gmssl 3.2.1（one_round）→ 能解", text == EXPECTED,
          u"明文=%r 错误=%s" % (text, error))

    # ④ gmssl 3.2.2 语义（padding_mode=-1 取原始密文体）
    install_stub(RawCryptSM4)
    text, error = try_decrypt()
    check(u"④ gmssl 3.2.2（padding_mode=-1）→ 能解", text == EXPECTED,
          u"明文=%r 错误=%s" % (text, error))

    # ⑤ 两套实现真的不一致 → 必须报错
    install_stub(GarbageCryptSM4)
    text, error = try_decrypt()
    check(u"⑤ gmssl 返回垃圾数据 → 必须报 cross-check 失败",
          text is None and error is not None
          and error.kind == "cross-check",
          u"kind=%s" % (error.kind if error else None))

    # ⑥ gmssl 抛异常 → 跳过校验，不能把能解的值拖成失败
    install_stub(BoomCryptSM4)
    text, error = try_decrypt()
    check(u"⑥ gmssl 抛异常 → 跳过校验，仍能解", text == EXPECTED,
          u"明文=%r 错误=%s" % (text, error))
    uninstall_stub()

    # ⑦ 真装了的 gmssl（若有）也必须过
    try:
        import gmssl  # noqa: F401
        has_gmssl = True
    except Exception:
        has_gmssl = False
    if has_gmssl:
        text, error = try_decrypt()
        check(u"⑦ 本机真装的 gmssl → 能解", text == EXPECTED,
              u"明文=%r 错误=%s" % (text, error))
    else:
        print(u"[SKIP] 本机没装 gmssl —— 第 ⑦ 项跳过")

    print(u"\n通过 %d 项，失败 %d 项" % (len(PASSED), len(FAILED)))
    if FAILED:
        print(u"失败项：" + u"、".join(FAILED))
        return 1
    print(u"全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
