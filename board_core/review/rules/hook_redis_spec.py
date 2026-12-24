# -*- coding: utf-8 -*-
"""Redis 开发规范（脚本规则包）。

**口径来自** ``hook_scripts/check_redis.py`` —— 团队自己的《Redis开发规范》
门禁脚本。5 条【强制】条款：

- R1 禁止使用阻塞式 / 高耗时 / 高风险命令；
- R2 key 不包含特殊字符；
- R3 主从模式配置全部哨兵节点；
- R4 应用配置实例所有节点；
- R5 禁止使用 Lettuce 客户端。

**归入「云应用架构转型」维度** —— 中间件怎么用是**依赖治理**：配置外置、
连接方式规范、客户端选型，都是上云时必须收口的口子。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "redis-spec"
RULE_NAME = "Redis 开发规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "redis-spec", "name": "Redis 开发规范"}
APPLIES_TO = ["**/*.java", "**/*.py", "**/*.yaml", "**/*.yml",
              "**/*.properties", "**/*.xml", "**/*.conf", "**/*.config"]

#: 检视维度（见 ``dimensions.py``）—— 中间件依赖治理，归云应用架构转型。
DIMENSION = "cloud-transformation"

CHECKS = [
    {"id": "redis-r1", "name": "禁止使用阻塞式 / 高耗时 / 高风险命令",
     "description": "KEYS、FLUSHALL、FLUSHDB 这类命令会阻塞实例 —— "
                    "改用 SCAN 增量迭代或异步清理。"},
    {"id": "redis-r2", "name": "key 不包含特殊字符",
     "description": "key 里带空格或特殊字符。"},
    {"id": "redis-r3", "name": "主从模式配置全部哨兵节点",
     "description": "哨兵节点没配全（至少 3 个，quorum 要求奇数）。"},
    {"id": "redis-r4", "name": "应用配置实例所有节点",
     "description": "Redis Cluster 至少配 3 个主节点，应用侧要写全。"},
    {"id": "redis-r5", "name": "禁止使用 Lettuce 客户端",
     "description": "统一使用 Jedis / Redisson 等客户端，不用 Lettuce。"},
]


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的 Redis 规范违规。"""
    issues = hookbridge.run_inspect("check_redis", content, file_path)
    return [hookbridge.finding_from_issue(issue, content, "redis", "spec")
            for issue in issues]
