# -*- coding: utf-8 -*-
"""**能直接执行的命令** —— 插件自己算自己的绝对路径。

## 为什么要有这个模块

实测踩过（同一台机器上一整轮 Test 阶段卡在这里）：

```
Command forbidden: unsupported or dynamic shell syntax — cannot verify Git operations safely; use explicit commands
```

宿主在执行前会**校验命令形态**：含环境变量展开（``$PLUGIN_ROOT`` /
``$FEATURE_ID``）、引号内路径、参数值里带反斜杠的命令，**一律被拒**。

而插件自己的报错文案此前就在教这种写法 ——

```
fix: python "$PLUGIN_ROOT/hooks/post_verify.py" --feature "$FEATURE_ID" --http-only
```

agent 照抄 → 被拒 → 换个写法再试 → 再被拒。**光这一条就烧掉了大量时间。**

## 这个模块做什么

插件**知道自己装在哪**（``__file__`` 往上三层就是插件根目录），
也**知道当前特性的名字**（feature 目录名）。所以它能直接生成一条
**字面绝对路径 + 正斜杠 + 裸参数**的命令 —— agent 复制就能跑：

```python
from . import cmdline
cmdline.script_command("post_verify.py", feature_dir, ["--http-only"])
# → python C:/Users/x/.plugins/AutobizDevOps_Plugin_Kanban_fullstack/hooks/post_verify.py --feature 特性名 --http-only
```

**特性名里带空格时才加引号** —— 别的宿主校验对「引号内路径」敏感，
但引号包一个**值**（不是路径）是必须的，否则命令根本跑不起来。

只用标准库，要求 Python 3.7+。
"""

import io
import os
import sys

#: **插件根目录** —— 本文件在 ``<插件根>/board_core/review/cmdline.py``。
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def plugin_root():
    """插件根目录的绝对路径（正斜杠）。"""
    return PLUGIN_ROOT.replace("\\", "/")


def feature_name(feature_dir):
    """feature 目录 → 特性名（目录名）。"""
    if not feature_dir:
        return ""
    return os.path.basename(os.path.normpath(feature_dir))


def _quote(value):
    """参数值要不要加引号 —— **只在含空格时**加。

    宿主对「引号内路径」敏感，但对含空格的**值**不加引号就跑不起来。
    """
    text = "" if value is None else str(value)
    if not text:
        return '""'
    if any(char in text for char in " \t"):
        return '"%s"' % text
    return text


def script_path(script):
    """脚本文件名 → 绝对路径（正斜杠）。"""
    name = (script or "").strip()
    if not name:
        return ""
    if not name.lower().endswith(".py"):
        name += ".py"
    return "%s/hooks/%s" % (plugin_root(), name.replace("\\", "/"))


def script_command(script, feature="", args=None, python="python"):
    """生成一条**可以直接执行**的插件脚本命令。

    ``feature`` 可以是特性名，也可以是 feature 目录（会自动取目录名）。
    """
    path = script_path(script)
    if not path:
        return ""
    if feature and os.path.isdir(str(feature)):
        feature = feature_name(feature)
    parts = [python or "python", "-X", "utf8", path]
    if feature:
        parts.extend(["--feature", _quote(feature)])
    for item in (args or []):
        text = "" if item is None else str(item)
        if text.startswith("--"):
            parts.append(text)
        else:
            parts.append(_quote(text))
    return " ".join(parts)


def script_args(python="python"):
    """``sys.executable`` 优先 —— 装了别的 python 时用它更稳。"""
    executable = os.path.basename(sys.executable or "")
    if executable.lower().startswith("python"):
        return python
    return python
