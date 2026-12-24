# -*- coding: utf-8 -*-
"""``performance_checker.py`` 的本地依赖垫片。

原脚本是 skill hook，依赖同目录下的 ``paths`` 模块做工作区参数解析。
插件侧只用它的 7 条检测函数（``run_check``），不需要真的解析工作区参数 ——
所以这里给出同名最小实现，让脚本能**原样**被 import，不改脚本本体。

**保持同名同义** —— 将来脚本升级时，这里要跟着对齐。
"""

#: 缺少工作区参数时的错误说明。
STATE_SCRIPTS_WORKSPACE_ARGUMENT_ERROR = "缺少工作区参数"


def contains_workspace_argument(*args, **kwargs):
    """命令行里有没有工作区参数 —— 插件侧不需要，返回 False。"""
    return False
