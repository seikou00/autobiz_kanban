# -*- coding: utf-8 -*-
"""ElasticSearch 开发规范（脚本规则包）。

**口径来自** ``hook_scripts/check_elasticsearch.py`` —— 团队自己的
《ElasticSearch开发规范》门禁脚本。6 条【强制】条款：

- R1 一次 bulk 请求只能写入单个索引模板；
- R2 分桶聚合规模受限（分桶数 <= 5000）；
- R3 禁止通过文档 _id 排序或聚合；
- R4 禁止使用低效的 wildcard 通配查询；
- R5 禁止每次写入 / 更新都执行 refresh；
- R6 RestHighLevelClient 禁止设置 disableAuthCaching。

**归入「云应用架构转型」维度** —— 检索与写入策略是**依赖治理**：
一次 bulk 一个索引、聚合规模受控、不逐条 refresh，都是上云扩容时必须收口的口子。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "elasticsearch-spec"
RULE_NAME = "ElasticSearch 开发规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "elasticsearch-spec", "name": "ElasticSearch 开发规范"}
APPLIES_TO = ["**/*.java", "**/*.py"]

#: 检视维度（见 ``dimensions.py``）—— 中间件依赖治理，归云应用架构转型。
DIMENSION = "cloud-transformation"

CHECKS = [
    {"id": "es-r1", "name": "一次 bulk 请求只能写入单个索引模板",
     "description": "一次 bulk 写多个索引 —— 拆成多次 bulk。"},
    {"id": "es-r2", "name": "分桶聚合规模受限（分桶数 <= 5000）",
     "description": "单次分桶数超过 5000。"},
    {"id": "es-r3", "name": "禁止通过文档 _id 排序或聚合",
     "description": "按 _id 排序或聚合无法利用索引。"},
    {"id": "es-r4", "name": "禁止使用低效的 wildcard 通配查询",
     "description": "wildcard 查询无法走前缀索引。"},
    {"id": "es-r5", "name": "禁止每次写入 / 更新都执行 refresh",
     "description": "每次写入都 refresh 会让写入路径不可用。"},
    {"id": "es-r6", "name": "RestHighLevelClient 禁止设置 disableAuthCaching",
     "description": "关闭认证缓存会让每次请求都重新鉴权。"},
]


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的 ElasticSearch 规范违规。"""
    issues = hookbridge.run_inspect("check_elasticsearch", content, file_path)
    return [hookbridge.finding_from_issue(issue, content, "es", "spec")
            for issue in issues]
