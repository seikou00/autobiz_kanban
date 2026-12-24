# -*- coding: utf-8 -*-
"""日志打印规范（脚本规则包）。

**口径来自** ``hook_scripts/check_log.py`` —— 团队自己的《日志打印规范》
门禁脚本。两条【强制】条款：

- **L1** —— 禁止用 ``printStackTrace`` / ``traceback.print_*`` 把异常堆栈
  直接打到标准输出，改用日志框架并把异常对象交给框架；
- **L2** —— 禁止直接打印没实现 ``toString`` / ``__str__`` 的对象。

**归入「代码风格」维度** —— 都是写法层面的硬约束。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "log-spec"
RULE_NAME = "日志打印规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "log-spec", "name": "日志打印规范"}
APPLIES_TO = ["**/*.java", "**/*.py"]

#: 检视维度（见 ``dimensions.py``）—— 写法层面的硬约束，归代码风格。
DIMENSION = "code-style"

CHECKS = [
    {"id": "log-l1", "name": "§2 禁止使用 printStackTrace 打印异常日志",
     "description": "异常堆栈被直接打到标准输出 —— 改用日志框架，"
                    "并把异常对象交给框架（log.error(\"出错啦\", e)）。"},
    {"id": "log-l2", "name": "§3 禁止直接打印未实现 toString 的对象",
     "description": "日志直接打印整个对象，而该类没有实现 toString / __str__ /"
                    " __repr__ —— 改用实现 __str__、打印具体字段或 JSON 序列化。"},
]


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的日志规范违规。"""
    issues = hookbridge.run_inspect("check_log", content, file_path)
    return [hookbridge.finding_from_issue(issue, content, "log", "spec")
            for issue in issues]
