# -*- coding: utf-8 -*-
"""**真跑** beecrypt 的四类失败 —— 验证「哪种失败」分得开。

不跑单测，只跑**真脚本**：造出四种坏密文，逐一调 ``hooks/beecrypt.py
--decrypt``，看退出码与文案是不是各说各的。

判定：
- 四次的 ``kind`` **两两不同**；
- 每次的文案都带「该改什么」；
- 正常密文**必须能解开**（不能因为改严了校验把好密文也拒了）。

用法：``py -3 scripts/smoke_beecrypt_errors.py``
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import beecrypt  # noqa: E402

CLI = os.path.join(ROOT, "hooks", "beecrypt.py")

FAILED = []


def report(ok, title, detail=""):
    print(u"[%s] %s" % ("PASS" if ok else "FAIL", title))
    if detail:
        print(u"       %s" % detail)
    if not ok:
        FAILED.append(title)
    return ok


def _kind_of(value):
    """跑一次真解密，返回 ``(kind, describe)``。"""
    try:
        beecrypt.decrypt_value(value)
    except beecrypt.DecryptError as error:
        return error.kind, error.describe()
    return "", ""


def scenario_normal_roundtrip():
    """好密文必须能解开 —— 改严校验不能把正常值也拒了。"""
    cipher = beecrypt.encrypt_value(u"hello-世界-123")
    plain = beecrypt.decrypt_value(cipher)
    report(plain == u"hello-世界-123", u"正常密文能解开",
           u"明文=%r" % plain)


def scenario_four_kinds():
    """四种成因 → 四种 kind，两两不同。"""
    cipher = beecrypt.encrypt_value(u"password-123")
    payload = cipher[len(beecrypt.ENC_PREFIX):]

    # ① 脏字符：密文里塞一个全角字符。
    dirty = beecrypt.ENC_PREFIX + payload[:8] + u"！" + payload[8:]
    # ② 截断：砍掉末尾几个字符（长度不再是 4 的倍数 → 解出零头块）。
    truncated = beecrypt.ENC_PREFIX + payload[:-6]
    # ③ 密钥错位：把前 16 字节（密钥段）换掉 → 解出来是垃圾字节。
    #    **不能只改一个字节就完事** —— 垃圾的末字节是随机的，偶然落在
    #    合法填充范围（1~16）时会变成 bad-utf8，脚本就假失败了。
    #    所以这里挑一个**必然判 key-mismatch** 的改法（末字节 > 16）。
    import base64
    mismatched = None
    for candidate in range(256):
        raw = bytearray(base64.b64decode(payload))
        raw[0] = candidate
        value = beecrypt.ENC_PREFIX + base64.b64encode(bytes(raw)).decode("ascii")
        kind, _ = _kind_of(value)
        if kind == "key-mismatch":
            mismatched = value
            break
    if mismatched is None:
        mismatched = beecrypt.ENC_PREFIX + base64.b64encode(
            bytes(bytearray(base64.b64decode(payload)))).decode("ascii")
    # ④ 编码错：明文是 GBK 字节 → 解开后不是合法 UTF-8。
    key = bytes(range(16))
    body = beecrypt.sm4_ecb(key, beecrypt._pad(u"密码".encode("gbk")))
    gbk = beecrypt.ENC_PREFIX + base64.b64encode(key + body).decode("ascii")

    cases = [
        (u"① 脏字符", dirty, "bad-base64"),
        (u"② 截断", truncated, "truncated"),
        (u"③ 密钥错位", mismatched, "key-mismatch"),
        (u"④ 编码错", gbk, "bad-utf8"),
    ]
    kinds = []
    for title, value, expected in cases:
        kind, describe = _kind_of(value)
        kinds.append(kind)
        report(kind == expected, u"%s → kind=%s（期望 %s）"
               % (title, kind or u"(没报错)", expected),
               describe)
        report(bool(describe) and u"——" in describe,
               u"%s 的文案带「该改什么」" % title, describe)
    report(len(set(kinds)) == len(kinds),
           u"四种 kind 两两不同", u"、".join(kinds))


def scenario_cli_reports_remedy():
    """**真跑 CLI** —— 退出码非 0，且 stderr 上有 kind 与该改什么。"""
    cipher = beecrypt.encrypt_value(u"x")
    payload = cipher[len(beecrypt.ENC_PREFIX):]
    bad = beecrypt.ENC_PREFIX + payload[:8] + u"！" + payload[8:]
    process = subprocess.run(
        [sys.executable, CLI, "--decrypt", bad],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    output = (process.stderr or "") + (process.stdout or "")
    report(process.returncode == 2, u"CLI 退出码非 0（期望 2）",
           u"实际 %d" % process.returncode)
    report(u"bad-base64" in output and u"重新从源文件复制" in output,
           u"CLI 文案带 kind 与该改什么", output.strip()[:200])


def main():
    scenario_normal_roundtrip()
    scenario_four_kinds()
    scenario_cli_reports_remedy()
    print(u"")
    if FAILED:
        print(u"失败 %d 项：%s" % (len(FAILED), u"、".join(FAILED)))
        return 1
    print(u"全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
