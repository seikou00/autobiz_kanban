# -*- coding: utf-8 -*-
"""系统架构红线规范（脚本规则包）。

**口径来自** ``hook_scripts/check_architecture_redline.py`` —— 团队自己的
《系统架构红线规范》门禁脚本。4 条硬性约束：

- R1 事务中禁止发送 Kafka 消息；
- R2 事务中远程调用必须设置超时；
- R3 线程池拒绝策略禁止使用 CallerRunsPolicy；
- R4 数据库连接规范（tomcat / hikariCP / druid 的连接池参数）。

**归入「云应用架构转型」维度** —— 这四条都是**上云治理**的口子：
事务里发消息会把外部调用拖进事务边界，远程调用不设超时会拖垮线程池，
连接池参数没配全则扩容即崩。它们是硬约束（违反即不得合入），
但性质是架构与依赖治理，不是编码风格。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "system-architecture-redline"
RULE_NAME = "系统架构红线规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "system-architecture-redline", "name": "系统架构红线规范"}
APPLIES_TO = ["**/*.java", "**/*.properties", "**/*.yaml", "**/*.yml"]

#: 检视维度（见 ``dimensions.py``）—— 上云治理，归云应用架构转型。
DIMENSION = "cloud-transformation"

CHECKS = [
    {"id": "system-architecture-redline-r1", "name": "R1 事务中禁止发送 Kafka 消息",
     "description": "@Transactional 作用域内出现 kafka send —— "
                    "消息发送失败会牵连事务提交。"},
    {"id": "system-architecture-redline-r2", "name": "R2 远程调用必须设置超时",
     "description": "RestTemplate / RestTemplateBuilder / OkHttp "
                    "在事务内调用时没设置超时。"},
    {"id": "system-architecture-redline-r3", "name": "R3 线程池拒绝策略禁用 CallerRunsPolicy",
     "description": "CallerRunsPolicy 会让业务线程代跑任务，"
                    "在生产上表现为请求随机变慢。"},
    {"id": "system-architecture-redline-r4", "name": "R4 数据库连接规范",
     "description": "tomcat / hikariCP / druid 的连接池参数不合规 —— "
                    "缺探活、缺连接回收、空闲回收超时过长等。"},
]


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的架构红线违规。"""
    findings = []
    for item in hookbridge.run_architecture_redline(content, file_path):
        rule_text = str(item.get("rule") or "").strip()
        message = str(item.get("message") or "").strip()
        snippet = str(item.get("snippet") or "").strip()
        line = item.get("line")
        if not line:
            line = hookbridge.locate_line(content, snippet or message)
        check_id = "system-architecture-redline-r4"
        for number in ("r1", "r2", "r3", "r4"):
            if rule_text.lower().startswith(number):
                check_id = "system-architecture-redline-" + number
                break
        findings.append({
            "severity": "high",
            "category": "architecture",
            "checkId": check_id,
            "title": rule_text or "违反系统架构红线规范",
            "line": line,
            "evidence": snippet or message,
            "detail": message,
            "suggestion": "按《系统架构红线规范》调整：事务边界内不做外部调用、"
                          "远程调用必须设超时、连接池参数按规范配全。",
            "tags": ["architecture", "redline"],
        })
    return findings
