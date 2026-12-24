#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**配置项解密 CLI** —— ``BEE_ENC_COMMON_`` 前缀的值（**不限密码**）。

## 四个动作

```bash
# ① 解密一个值（明文打到 stdout —— 这是唯一会露出明文的地方）
python "<插件根目录>/hooks/beecrypt.py" --decrypt "BEE_ENC_COMMON_xxx"

# ② 加密一段明文（造配置 / 自测用；随机密钥，每次结果不同）
python "<插件根目录>/hooks/beecrypt.py" --encrypt "my-password"

# ③ 扫目录：哪些配置项是加密的（**只给位置与掩码，不解内容**）
#    注释里的死配置**不列**（另有几处会在末尾报「已跳过」）
python "<插件根目录>/hooks/beecrypt.py" --scan "D:\\work\\backend"

# ④ 用解密后的值当环境变量跑一条命令（**明文不进命令行、不落盘**）
python "<插件根目录>/hooks/beecrypt.py" --run --env MYSQL_PWD="BEE_ENC_COMMON_xxx" -- mysql -h db -e "select 1"
```

## 扫描只看**生效配置**

用户提过：「不要把注释的傻不拉几的也来调用」—— 被注释掉的配置不会生效，
拿它解密、当环境变量是白费功夫。所以 ``--scan`` **默认只列生效配置**，
注释里出现的那几处会在末尾报一句「另有 N 处出现在注释里（已跳过）」。

**但 ``--decrypt`` / ``--run`` 拦不住** —— 命令行里传进来的就是一个值，
没法判断它来自注释还是来自生效配置。所以**扫出来的位置要自己确认是生效配置**，
再去解密。

## 为什么第 ④ 条才是正道

明文密码写进命令行会**进进程列表**（同机器上谁都看得见），写进
``review/test-targets.json`` 会**落盘**（进了版本库就等于泄漏）。
第 ④ 条把明文放进**子进程的环境变量** —— 命令行里只有密文，
产物里什么都没有。

## 红线

- 明文**不进** ``review/`` 产物、不进报告、不进日志；
- 插件对「命令行里带密文」和「命令行里带明文密码」都会**点名**（见
  ``board_core/review/envprobe.py``）；
- 解密失败**明确报错并停下** —— 绝不把密文原文当配置传出去
  （那会连到错误的库上，比失败更糟）；
- 扫出来的位置**先确认是生效配置**再解密 —— 命令行里传进来的值
  没法自动判断它来自注释还是来自真实配置。

只用标准库，**要求 Python 3.7+**。
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def emit(stream, text):
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"action": "", "value": "", "path": "", "env": {}, "command": []}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            parsed["command"] = list(argv[index + 1:])
            break
        if token in ("--decrypt", "--encrypt") and index + 1 < len(argv):
            parsed["action"] = token[2:]
            parsed["value"] = argv[index + 1]
            index += 2
            continue
        if token == "--scan" and index + 1 < len(argv):
            parsed["action"] = "scan"
            parsed["path"] = argv[index + 1]
            index += 2
            continue
        if token == "--run":
            parsed["action"] = "run"
            index += 1
            continue
        if token == "--env" and index + 1 < len(argv):
            raw = argv[index + 1]
            name, _, value = raw.partition("=")
            if name.strip():
                parsed["env"][name.strip()] = value
            index += 2
            continue
        index += 1
    return parsed


def _decrypt_or_die(value):
    from board_core.review import beecrypt
    try:
        return beecrypt.decrypt_value(value)
    except beecrypt.DecryptError as error:
        # **失败要说清「哪种失败 + 该改什么」** —— 四种成因（脏字符 / 截断 /
        # 密钥错位 / 编码错）的处置完全不同，只报「解密失败」等于没说。
        emit(sys.stderr, "[beecrypt] 解密失败：%s\n" % error.describe())
        sys.exit(2)


def action_decrypt(args):
    from board_core.review import beecrypt
    plain = _decrypt_or_die(args["value"])
    # **明文只打这一次 stdout** —— stderr 提醒别把它带进产物。
    emit(sys.stdout, plain + "\n")
    emit(sys.stderr, "[beecrypt] 上面是明文 —— 别写进产物、别贴进报告。\n")
    return 0


def action_encrypt(args):
    from board_core.review import beecrypt
    try:
        emit(sys.stdout, beecrypt.encrypt_value(args["value"]) + "\n")
    except beecrypt.DecryptError as error:
        emit(sys.stderr, "[beecrypt] 加密失败：%s\n" % error.message)
        return 2
    return 0


def action_scan(args):
    from board_core.review import beecrypt
    root = args["path"] or os.getcwd()
    if not os.path.isdir(root):
        emit(sys.stderr, "[beecrypt] 目录不存在：%s\n" % root)
        return 2
    # include_commented=True —— 要把注释里的那几处一起拿回来，
    # 才能报一句「另有 N 处出现在注释里（已跳过）」。
    items = beecrypt.find_encrypted_values(root, include_commented=True)
    active = [item for item in items if not item["commented"]]
    skipped = len(items) - len(active)
    if not active:
        emit(sys.stdout, "[beecrypt] %s 里没找到生效的 %s 值\n"
             % (root, beecrypt.ENC_PREFIX))
        if skipped:
            emit(sys.stdout, u"另有 %d 处出现在注释里（已跳过）\n" % skipped)
        return 0
    emit(sys.stdout, u"找到 %d 处生效的加密值（**只列位置与掩码**，解密要显式动作）：\n"
         % len(active))
    for item in active:
        emit(sys.stdout, u"  %s:%d  %s  %s%s\n"
             % (item["file"], item["line"],
                (u"%s=" % item["key"]) if item["key"] else u"",
                beecrypt.ENC_PREFIX, item["masked"]))
    if skipped:
        emit(sys.stdout, u"另有 %d 处出现在注释里（已跳过）"
             u"—— 注释掉的死配置不会生效，不用解密。\n" % skipped)
    emit(sys.stderr, "[beecrypt] 解密前先确认这处是**生效配置**；"
                     "解密用 --decrypt，给命令当环境变量用 --run --env。\n")
    return 0


def action_run(args):
    from board_core.review import beecrypt
    if not args["command"]:
        emit(sys.stderr, "[beecrypt] --run 后面要跟命令（在 `--` 之后）。\n")
        return 2
    if not args["env"]:
        emit(sys.stderr, "[beecrypt] --run 至少要给一个 --env NAME=<密文>。\n")
        return 2
    environ = dict(os.environ)
    for name, raw in args["env"].items():
        # **明文只进环境变量** —— 不进 argv、不写文件。
        environ[name] = (_decrypt_or_die(raw) if beecrypt.is_encrypted(raw)
                         else raw)
    try:
        process = subprocess.Popen(args["command"], env=environ)
        return process.wait()
    except Exception as error:
        emit(sys.stderr, "[beecrypt] 命令起不来：%s\n" % error)
        return 2


def main(argv):
    args = parse_args(argv)
    action = args["action"]
    if action == "decrypt":
        return action_decrypt(args)
    if action == "encrypt":
        return action_encrypt(args)
    if action == "scan":
        return action_scan(args)
    if action == "run":
        return action_run(args)
    emit(sys.stderr,
         "[beecrypt] 用法：\n"
         "  --decrypt \"<密文>\"            解密一个值（明文打 stdout）\n"
         "  --encrypt \"<明文>\"            加密一段明文\n"
         "  --scan <目录>                 扫出哪些**生效**配置项是加密的\n"
         "  --run --env NAME=<密文> -- <命令>   用解密后的值当环境变量跑命令\n")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
