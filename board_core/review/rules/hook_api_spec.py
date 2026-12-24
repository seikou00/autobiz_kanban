# -*- coding: utf-8 -*-
"""API 技术规范（脚本规则包）。

**口径来自** ``hook_scripts/check_api.py`` —— 那是团队自己的《API技术规范》
门禁脚本，判定逻辑（哪些写法算违规、怎么豁免）**不在插件里重写**，
这里只负责把它的判定翻译成插件的问题格式。

覆盖的检查项对应规范章节：路径规范（§2.1/§2.2/§2.8/§2.10/§2.11）、
响应字段（§2.6/§2.7）、入参（§2.3/§2.4/§2.5）、包装类型（§3.1/§4.1/§5.1）。

**归入「代码风格」维度** —— 这些都是写法层面的硬约束（命名 / 路径形态 /
参数形态），不涉及架构决策；违反即不得合入由脚本自己的【强制】口径承担。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "api-spec"
RULE_NAME = "API 技术规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "api-spec", "name": "API 技术规范"}
APPLIES_TO = ["**/*.java", "**/*.py"]

#: 检视维度（见 ``dimensions.py``）—— 写法层面的硬约束，归代码风格。
DIMENSION = "code-style"

CHECKS = [
    {"id": "api-a1", "name": "§2.1 路径单词统一小写",
     "description": "路径段里出现大写字母 —— 路径单词统一小写，避免大小写混用。"},
    {"id": "api-a2", "name": "§2.2 路径短横线命名，路径变量驼峰命名",
     "description": "路径段用下划线分隔 —— 路径单词用短横线（kebab-case），"
                    "路径变量用驼峰（camelCase）。"},
    {"id": "api-a3", "name": "§2.8 路径不使用空格及编码字符",
     "description": "路径段含空格或 %XX 编码字符。"},
    {"id": "api-a4", "name": "§2.10 避免使用汉语拼音",
     "description": "路径段命中已知业务拼音词（专有名词可豁免）。"},
    {"id": "api-a5", "name": "§2.11 服务型资源统一使用 POST",
     "description": "GET 请求配了服务型动作动词 —— 服务型资源请求统一使用 POST。"},
    {"id": "api-a6", "name": "§2.6 响应字段遵循驼峰命名法",
     "description": "响应体里的字段名带下划线等非驼峰写法。"},
    {"id": "api-a7", "name": "§2.7 大整数 / 浮点数使用字符串类型",
     "description": "响应里出现超长整数字面量，或金额字段用了浮点类型。"},
    {"id": "api-a8", "name": "§2.3 接口入参不能为基本数据类型",
     "description": "请求体裸标量 —— 改用 DTO / Pydantic 模型承接。"},
    {"id": "api-a9", "name": "§2.5 HTTP 请求入参必须进行合法性校验",
     "description": "Controller 的 DTO 参数没加 @Valid / @Validated，"
                    "或框架里直接取参不做校验。"},
    {"id": "api-a10", "name": "§2.4 控制请求获取的数据量和位置",
     "description": "查询没做分页 / 限量（无 Pageable、SELECT * 无 LIMIT）。"},
    {"id": "api-d1", "name": "§3.1/§4.1/§5.1 DTO / 实体属性使用包装类型",
     "description": "DTO / VO / DO / PO 里的属性用了基本类型（long / int / boolean）。"},
]


def scan(file_path, content, changed_lines=None):
    """检查一个文件里的 API 规范违规。"""
    issues = hookbridge.run_inspect("check_api", content, file_path)
    return [hookbridge.finding_from_issue(issue, content, "api", "spec")
            for issue in issues]
