# -*- coding: utf-8 -*-
"""明文密码检测（Python 版）。

**移植自** ``crv`` 框架的 ``packages/rules/plaintext-password/check.mjs``（2 项检查）。

把配置行解析成 key / value，
key 命中**密码类命名**（password / pwd / passwd / secret），
value 又不是密文、不是掩码、不是变量引用时，判定为明文密码。

**本轮口径调整（2026-11-18，项目侧要求，与 JS 版不再逐条一致）：**

1. **只有密码类字段才算明文密码** —— key 必须以 ``password`` / ``pwd`` /
   ``passwd`` / ``secret`` 结尾。原来把 ``key`` / ``token`` 也算密码类，
   误报面太大（``routing.key``、``access.token`` 这类字段不是密码）；
2. **只有 ``BEE_ENC_COMMON_`` 前缀算密文** —— 这是招行框架统一的密码加密格式。
   原来的 ``ENC(...)`` / ``{cipher}`` / ``M_ENC`` / ``LSFI_ENV_COMMON`` /
   ``http://`` 等前缀一律不再算"已加密"，非该前缀的值就是明文密码；
3. **只有整行注释才不检测** —— 整行以 ``#`` 开头（yaml / properties 的注释）
   的行直接跳过；行尾注释不算注释（``password: abc # 备注`` 里 ``abc`` 照报）。

与原始 ``pwdCheck.py`` 的差异（都是框架侧的约束，**移植时照搬，不改进**）：

1. 区分"本次改动新增的行"（high）和"文件里本来就有的行"（medium）——
   审的是本次改动，但既有明文密码也不该装作没看见；
2. 值不回显，只报长度—— 报告和日志会被分享，密码不该再抄一遍出去。

只用标准库，**要求 Python 3.7+**。
"""

import re

RULE_ID = "plaintext-password"
RULE_NAME = "明文密码检测"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "plaintext-password", "name": "明文密码"}
APPLIES_TO = ["**/*.{yaml,yml,properties}"]

# 检视维度（见 ``dimensions.py``）—— 这条规则包的**整体**归属。
#
# 明文密码直接对应各项目编码公约「编码红线」表的第一条
# "禁止硬编码密码" —— **违反即不得合入**，不是普通提醒。
DIMENSION = "architecture-redline"

# 本包两项检查项同属红线，不需要逐项覆盖。

CHECKS = [
    {
        "id": "plaintext-added",
        "name": "新增配置里写了明文密码",
        "description": "本次改动新增的配置行里出现了明文密码（password / pwd / passwd / secret 字段，"
                       "且值不是 BEE_ENC_COMMON_ 密文）—— 提交进仓库就等于泄露",
    },
    {
        "id": "plaintext-existing",
        "name": "配置文件里存在明文密码",
        "description": "文件里本来就有的明文密钥，本次改动没有动它 —— 但明文密钥躺在仓库里依然等于泄露",
    },
]


# 判定为"已加密"的值前缀 —— **只有 BEE_ENC_COMMON_ 一个**。
#
# 这是招行框架统一的密码加密格式（ZA21 / BeeSm4EcbEncryptorCustomer，
# 运行时按 SM4 ECB 解密），也是各项目编码公约里写的唯一加密格式。
# 别的写法（ENC(...)、{cipher}...、M_ENC、LSFI_ENV_COMMON）一律按明文密码报。
ENCRYPTED_PREFIXES = [
    "BEE_ENC_COMMON_",
]

# 公开的 key，本来就不是秘密。
PUBLIC_ACCESS_KEYS = set([
    "publickey",
    "public-key",
    "pubkey",
    "public_key",
    "appkey",
    "access-key",
    "accesskey",
])

# 变量引用形态：$(...)、${...}、<...>、@...@。
VARIABLE_REFERENCE = [
    re.compile(r"^\$\(.*?\)$"),
    re.compile(r"^\$\{.*?\}$"),
    re.compile(r"^<.*?>$"),
    re.compile(r"^@.*?@$"),
]

# key 以这些后缀结尾，就按密码类处理 —— **只认真正的密码字段**。
#
# 不含 key / token：那两类字段名太泛（routing.key、access.token、biz.token…），
# 里面装的多半不是密码，混进来误报面太大。
SECRET_KEY_SUFFIXES = ["password", "pwd", "passwd", "secret"]

# Redis 的判定比通用规则窄一些（原始脚本的口径）—— 只留密码本身，不含 auth。
REDIS_KEY_SUFFIXES = ["password", "pass", "secret"]

# 这些 key 不是密码，跳过。
SKIPPED_KEYS = set(["topickey", "relatedkey", "related-key", "binding-routing-key"])

_PUBLIC_KEY_PATTERN = re.compile(r"^public\s+key$")
_ACCESS_KEY_PATTERN = re.compile(r"^access\s+key$")
_CONFIG_LINE_PATTERN = re.compile(r"^\s*([^=:]+)\s*[=:]\s*(.*)$")


def strip_quotes(value):
    """去掉两端成对的引号（yaml 里 ``password: "abc"`` 常见）。"""
    if len(value) >= 2:
        first = value[0]
        last = value[-1]
        if (first == '"' and last == '"') or (first == "'" and last == "'"):
            return value[1:-1]
    return value


def is_encrypted_value(value):
    """值是不是已加密的密文。"""
    for prefix in ENCRYPTED_PREFIXES:
        if value.startswith(prefix):
            return True
    return False


def is_variable_reference(value):
    """值是不是变量引用（真正的密钥在别处）。"""
    for pattern in VARIABLE_REFERENCE:
        if pattern.match(value):
            return True
    return False


def is_masked_value(value):
    """值是不是掩码（全是星号）。"""
    return len(value) >= 1 and value.replace("*", "") == ""


def should_skip_key(key):
    """这个 key 本身就不用查。"""
    k = key.lower().strip()
    if k in PUBLIC_ACCESS_KEYS:
        return True
    if _PUBLIC_KEY_PATTERN.match(k) or _ACCESS_KEY_PATTERN.match(k):
        return True
    if k in SKIPPED_KEYS or "relatedkey" in k:
        return True
    if "poseidon" in k:
        return True
    if k == "ignoretoken" or k == "bee.microservice.token":
        return True
    return False


def classify_key(key):
    """判断 key 命中哪一类密码规则。

    返回规则名；不命中返回 ``None``。
    """
    k = key.lower().strip()
    if "zoo_server_passwords" in k or "zoo.server.passwords" in k:
        return "Zookeeper"
    if "sasl.jaas.config" in k:
        return "Kafka"
    if "redis" in k:
        for suffix in REDIS_KEY_SUFFIXES:
            if k.endswith(suffix):
                return "Redis"
    for suffix in SECRET_KEY_SUFFIXES:
        if k.endswith(suffix):
            return "通用"
    return None


def check_line(line):
    """解析一行配置。

    返回 ``{"rule", "key", "value"}`` 或 ``None``。
    """
    trimmed = line.strip()
    if not trimmed:
        return None
    # 整行注释不检测 —— yaml / properties 的注释就是整行以 # 开头。
    # 行尾注释不算注释（`password: abc # 备注` 里的 abc 仍然要报）。
    if trimmed.startswith("#"):
        return None

    match = _CONFIG_LINE_PATTERN.match(trimmed)
    if not match:
        return None

    key = match.group(1).strip()
    value = strip_quotes(match.group(2).strip())
    if not value:
        return None

    lower_key = key.lower().strip()
    if should_skip_key(lower_key):
        return None

    rule = classify_key(lower_key)
    if not rule:
        return None

    if is_encrypted_value(value):
        return None
    if is_masked_value(value):
        return None
    if is_variable_reference(value):
        return None

    return {"rule": rule, "key": key, "value": value}


def mask_value(value):
    """把密码值脱敏：只留长度，不回显内容。"""
    return "（值已脱敏，长度 %d）" % len(value)


def scan(file_path, content, changed_lines=None):
    """检查一个配置文件里的明文密码。

    ``changed_lines`` 是本次改动新增的行号集合；为空时按"整份都是既有内容"处理
    （与框架一致 —— 拿不到 diff 就不假设哪一行是新的）。
    """
    findings = []
    changed = set(changed_lines or [])

    for index, raw_line in enumerate(content.split("\n")):
        hit = check_line(raw_line)
        if not hit:
            continue

        line_number = index + 1
        is_new = line_number in changed

        findings.append({
            "severity": "high" if is_new else "medium",
            "category": "security",
            "checkId": "plaintext-added" if is_new else "plaintext-existing",
            "title": ("新增配置里写了明文密码（%s）" % hit["rule"]) if is_new
                     else ("配置文件里存在明文密码（%s，本次改动未新增）" % hit["rule"]),
            "line": line_number,
            "evidence": "%s: %s" % (hit["key"], mask_value(hit["value"])),
            "detail": ("配置项 `%s` 的值是一段明文密钥。" % hit["key"]) +
                      ("本次改动新增了这段明文，提交进仓库后任何拿到代码的人都能看到。" if is_new
                       else "这行不是本次改动引入的，但明文密钥在仓库里依然等于泄露。"),
            "suggestion": "改用环境变量或密钥管理服务注入；"
                          "确需保留占位时写成 `password: ${PASSWORD}` 或 `password: ******` 这类引用/掩码形式。",
            "tags": ["security", hit["rule"].lower()],
            # 既有明文密码不在本次改动行上，但依然是泄露 —— 不受"只报改动行"的过滤。
            "alwaysReport": True,
        })

    return findings
