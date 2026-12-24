# -*- coding: utf-8 -*-
"""硬编码密钥（脚本规则包）。

**口径来自** ``hook_scripts/check_hardcode.py`` —— 团队自己的硬编码门禁脚本：
代码里出现 ``key = "字面量"`` 形态的密钥类字段（password / secret / pwd /
key / token），且值不是密文、不是掩码、不是变量引用时，判定为硬编码。

**与「明文密码检测」的区别**：明文密码检测查的是**配置文件**
（``*.yaml`` / ``*.properties``），按 key 后缀（password / pwd / passwd /
secret）判；本规则查的是**代码里写死的字面量**，按 key 后缀（多含 key /
token）判，且只对 ``*.java`` 生效。两者口径不同，互补。

**归入「架构红线」维度** —— 硬编码密钥进仓库即泄露，违反即不得合入。

**值不回显** —— 报告和日志会被分享，密钥不该再抄一遍出去。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "hardcode-secret"
RULE_NAME = "硬编码密钥"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "hardcode-secret", "name": "硬编码密钥"}
APPLIES_TO = ["**/*.java"]

#: 检视维度（见 ``dimensions.py``）—— 违反即不得合入，归架构红线。
DIMENSION = "architecture-redline"

CHECKS = [
    {"id": "hardcode-zookeeper", "name": "Zookeeper 凭据硬编码",
     "description": "代码里写死了 zoo server 密码。"},
    {"id": "hardcode-kafka", "name": "Kafka 凭据硬编码",
     "description": "代码里写死了 sasl.jaas.config 之类的 Kafka 凭据。"},
    {"id": "hardcode-redis", "name": "Redis 凭据硬编码",
     "description": "代码里写死了 Redis 密码 / auth / secret。"},
    {"id": "hardcode-general", "name": "通用密钥硬编码",
     "description": "代码里写死了 password / secret / pwd / key / token 的字面量值。"},
]


def _mask(value):
    """把密钥值脱敏 —— 只留长度，不回显内容。"""
    return "（值已脱敏，长度 %d）" % len(value or "")


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的硬编码密钥。"""
    findings = []
    for item in hookbridge.run_hardcode(content):
        rule = str(item.get("rule") or "").strip().lower()
        key = str(item.get("key") or "").strip()
        value = str(item.get("value") or "")
        check_id = "hardcode-%s" % (rule if rule in (
            "zookeeper", "kafka", "redis") else "general")
        findings.append({
            "severity": "high",
            "category": "security",
            "checkId": check_id,
            "title": "代码里硬编码了密钥（%s）" % (rule.upper() or "GENERAL"),
            "line": item.get("line"),
            "evidence": "%s: %s" % (key, _mask(value)),
            "detail": "代码里把 `%s` 的值写死成了字面量 —— 代码进仓库即等于泄露。"
                      % key,
            "suggestion": "调用加密技能（ZA21-encrypt）把值加密成密文，"
                          "或改成从配置 / 环境变量读取；"
                          "确需保留占位时写成引用形式。",
            "tags": ["security", "hardcode"],
        })
    return findings
