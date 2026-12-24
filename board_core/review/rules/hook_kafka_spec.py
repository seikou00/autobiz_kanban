# -*- coding: utf-8 -*-
"""Kafka 开发规范（脚本规则包）。

**口径来自** ``hook_scripts/check_kafka.py`` —— 团队自己的《kafka开发规范》
门禁脚本。2 条【强制】条款：

- R1 重要消息设置唯一 key（禁止常量 / null）；
- R2 连接使用网关域名或全部节点地址，并配置端口。

**归入「云应用架构转型」维度** —— 中间件连接与消息语义是**依赖治理**：
连接地址外置、消息可去重，都是上云时必须收口的口子。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "kafka-spec"
RULE_NAME = "Kafka 开发规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "kafka-spec", "name": "Kafka 开发规范"}
APPLIES_TO = ["**/*.java", "**/*.py", "**/*.yaml", "**/*.yml",
              "**/*.properties", "**/*.conf", "**/*.config"]

#: 检视维度（见 ``dimensions.py``）—— 中间件依赖治理，归云应用架构转型。
DIMENSION = "cloud-transformation"

CHECKS = [
    {"id": "kafka-r1", "name": "重要消息设置唯一 key（禁止常量 / null）",
     "description": "发送消息时 key 是常量或 null —— 重要消息必须带唯一 key，"
                    "否则无法去重、无法定位。"},
    {"id": "kafka-r2", "name": "连接使用网关域名或全部节点地址，并配置端口",
     "description": "bootstrap servers 直接写死 IP 或没配端口 —— "
                    "改用网关域名或写全节点地址。"},
]


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的 Kafka 规范违规。"""
    issues = hookbridge.run_inspect("check_kafka", content, file_path)
    return [hookbridge.finding_from_issue(issue, content, "kafka", "spec")
            for issue in issues]
