# -*- coding: utf-8 -*-
"""TDSQL & MySQL 开发规范（脚本规则包）。

**口径来自** ``hook_scripts/tdsql_mysql_lint.py`` —— 团队自己的
《TDSQL & MySQL 开发规范》门禁脚本。覆盖 SQL 写法与连接池配置两类：

- SQL 侧 —— 禁 SELECT *、INSERT 必须给字段列表、JOIN 必须有关联条件、
  禁不带条件的 UPDATE / DELETE / SELECT、禁 FLOAT / DOUBLE / ENUM / LOB 类型、
  禁复杂 JOIN（表数 > 3）、命名规范等；
- 配置侧 —— 连接池必备参数（探活、连接回收、空闲回收）缺失即报。

**归入「云应用架构转型」维度** —— SQL 与连接池配置是**依赖治理 + 配置外置**：
一次全表扫、缺探活的连接池，都是上云扩容时最先爆的口子。

只用标准库，**要求 Python 3.7+**。
"""

import re

from .. import hookbridge

RULE_ID = "tdsql-mysql-spec"
RULE_NAME = "TDSQL & MySQL 开发规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "tdsql-mysql-spec", "name": "TDSQL & MySQL 开发规范"}
APPLIES_TO = ["**/*.java", "**/*.xml", "**/*.kt", "**/*.kts", "**/*.scala",
              "**/*.groovy", "**/*.py", "**/*.js", "**/*.ts", "**/*.jsx",
              "**/*.tsx", "**/*.mjs", "**/*.cjs", "**/*.go", "**/*.php",
              "**/*.rb", "**/*.c", "**/*.cc", "**/*.cpp", "**/*.h", "**/*.hpp",
              "**/*.cs", "**/*.sql", "**/*.ddl", "**/*.dml",
              "**/*.properties", "**/*.yml", "**/*.yaml", "**/*.conf",
              "**/*.ini", "**/*.env"]

#: 检视维度（见 ``dimensions.py``）—— 依赖治理 + 配置外置，归云应用架构转型。
DIMENSION = "cloud-transformation"

#: 脚本的规则名里带规范条款号 —— 用它做稳定的检查项 id。
_SECTION_PATTERN = re.compile(r"规范\s*§\s*(\d+)")

CHECKS = [
    {"id": "tdsql-mysql-s2", "name": "§2 字段类型：禁 FLOAT / DOUBLE / ENUM / LOB",
     "description": "带小数的数值用 DECIMAL；状态用 TINYINT + 字典表；"
                    "大对象落对象存储，库里只存引用。"},
    {"id": "tdsql-mysql-s3", "name": "§3 禁止使用 SELECT *",
     "description": "SELECT * 解析开销大、无法利用索引优化，存在全表扫描风险。"},
    {"id": "tdsql-mysql-s4", "name": "§4 命名规范",
     "description": "表名 / 字段名小写下划线、长度受限、避开保留字。"},
    {"id": "tdsql-mysql-s5", "name": "§5 UPDATE 子查询禁止操作同一张表",
     "description": "UPDATE 的子查询与 UPDATE 操作同一张表。"},
    {"id": "tdsql-mysql-s6", "name": "§6 JOIN 表数量不超过 3 张",
     "description": "批处理中禁止超过 3 张表的复杂 JOIN，联机程序也应谨慎使用。"},
    {"id": "tdsql-mysql-s7", "name": "§7 JOIN 必须有关联条件",
     "description": "无关联条件的 JOIN 会产生笛卡尔积，严重影响 SQL 执行效率。"},
    {"id": "tdsql-mysql-s8", "name": "§8 INSERT 必须给出字段列表",
     "description": "不指定字段列表时，表结构变更后会直接报错拒绝插入。"},
    {"id": "tdsql-mysql-s9", "name": "§9 禁止不带条件的 SELECT / UPDATE / DELETE",
     "description": "不带 WHERE 条件的语句会全表扫描或全表更新 / 清空。"},
    {"id": "tdsql-mysql-s10", "name": "§10 连接池必备参数",
     "description": "Druid / c3p0 / HikariCP / Tomcat JDBC 的连接池缺少"
                    "探活、连接回收、空闲回收等必备参数。"},
    {"id": "tdsql-mysql-s11", "name": "§11 MYSQL 连接串必配参数",
     "description": "连接串 / 配置里缺少规范要求的必配参数"
                    "（如 useUnicode、characterEncoding、零时区等）。"},
]


def _check_id(rule_text):
    """规则名 → 检查项 id —— 用规范条款号，条款号变了才是规则变了。"""
    match = _SECTION_PATTERN.search(rule_text or "")
    if match:
        return "tdsql-mysql-s%s" % match.group(1)
    return "tdsql-mysql-spec"


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的 SQL / 连接池规范违规。"""
    findings = []
    for item in hookbridge.run_tdsql(content, file_path):
        rule_text = str(item.get("rule") or "").strip()
        reason = str(item.get("reason") or "").strip()
        fix = str(item.get("fix") or "").strip()
        snippet = str(item.get("snippet") or "").strip()
        line = item.get("line")
        if line is None:
            line = hookbridge.locate_line(content, snippet)
        findings.append({
            "severity": "high",
            "category": "spec",
            "checkId": _check_id(rule_text),
            "title": rule_text or "违反 TDSQL & MySQL 开发规范",
            "line": line,
            "evidence": snippet,
            "detail": reason,
            "suggestion": fix,
            "tags": ["tdsql", "mysql", "sql"],
        })
    return findings
