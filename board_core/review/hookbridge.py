# -*- coding: utf-8 -*-
"""把 hook 检查脚本接成插件的规则包。

**为什么要有这一层**：插件的规则包统一是"给一份文件内容，返回问题列表"；
而 ``hook_scripts/`` 里的脚本是**写入门禁**形态 —— 从 stdin 读一段
``{"tool_input": {"content": ..., "filePath": ...}}``，命中违规就
``exit 2`` 拦住这次写入。

这里**不改脚本本体**，只做三件事：

1. **按文件名加载脚本** —— 脚本文件名带连字符 / 中文目录，不能直接 ``import``；
2. **喂内容、收问题** —— 调用脚本自己的检查函数，拿到脚本自己的判定口径；
3. **翻译成插件的问题格式** —— ``severity`` / ``checkId`` / ``title`` /
   ``line`` / ``evidence`` / ``detail`` / ``suggestion`` / ``tags``。

**判定口径以脚本为准** —— 脚本怎么判，报告里就怎么写。这里不重写判定逻辑，
只做格式翻译与行号定位（脚本大多只报"哪条规则 + 命中了什么"，没有行号；
行号由本模块按命中片段回查原文定位，定位不到就留空 —— 留空比猜一个行号诚实）。

**脚本来源**：``D:/workspace/auto/20261207/hook`` 下的 9 个检查脚本，
2026-12-09 原样复制进 ``board_core/review/hook_scripts/``。
脚本里没改判定逻辑；只有 ``performance_checker.py`` 依赖的 ``paths`` 模块
在插件里补了个同名垫片（``hook_scripts/paths.py``）—— 它只用其中两个名字，
且插件侧不需要真的解析工作区参数。

只用标准库，**要求 Python 3.7+**。
"""

import contextlib
import importlib.util
import io
import os
import re
import sys

#: 脚本目录 —— 与本文件同级的 ``hook_scripts/``。
SCRIPT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hook_scripts")

#: 已加载的脚本模块 —— 按文件名缓存，避免每个文件都重新 exec 一遍。
_MODULE_CACHE = {}


class HookScriptError(RuntimeError):
    """脚本自己抛错了 —— 由调用方决定怎么处理。"""


def script_path(name):
    """脚本的绝对路径。"""
    return os.path.join(SCRIPT_DIR, name + ".py")


def load_script(name):
    """按脚本文件名加载模块（缓存）。

    这里有三件事都是必须的，少一件就有一个脚本加载不了：

    1. **脚本目录要临时挂到 ``sys.path`` 上** —— ``performance_checker.py``
       里有 ``from paths import ...``，找不到 ``paths`` 就整个模块 import 失败；
    2. **模块要在 exec 期间就注册进 ``sys.modules``** —— 脚本里有
       ``@dataclass(frozen=True)``，``dataclasses`` 会按 ``cls.__module__``
       去 ``sys.modules`` 里取模块查注解；取不到就是 ``None``，紧接着
       ``. __dict__`` 抛 ``AttributeError``。**只建模块不注册** 时脚本必然
       加载失败 —— 而失败被 ``run_rules`` 的文件级 ``except`` 兜住，
       表现成"规则跑了、没问题"的**假绿**，比报错更难发现；
    3. **失败要把半成品摘掉** —— 否则 ``sys.modules`` 里留下一个只执行了
       一半的模块，下次有人 ``import`` 同一个名字会拿到这个残骸。
    """
    if name in _MODULE_CACHE:
        return _MODULE_CACHE[name]
    path = script_path(name)
    if not os.path.exists(path):
        raise HookScriptError("脚本不存在：%s" % path)
    module_name = "autobiz_hook_" + name
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise HookScriptError("脚本加载不了：%s" % path)
    module = importlib.util.module_from_spec(spec)
    saved_path = list(sys.path)
    sys.path.insert(0, SCRIPT_DIR)
    # 执行前先占位 —— dataclasses / typing 的自省依赖 sys.modules 里有这个名字。
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        # 加载失败不留残骸：脚本可能只注册了一半的类/常量。
        sys.modules.pop(module_name, None)
        raise
    finally:
        sys.path[:] = saved_path
    _MODULE_CACHE[name] = module
    return module


@contextlib.contextmanager
def quiet_stderr():
    """把 ``sys.stderr`` 临时换成空缓冲。

    **有些脚本会往 stderr 打调试输出**（``check-hardcode.py`` 每行都打），
    插件跑规则时这些噪音会混进检视日志。
    """
    original = sys.stderr
    sys.stderr = io.StringIO()
    try:
        yield
    finally:
        sys.stderr = original


# ── 行号定位 ─────────────────────────────────────────────────────────────

#: 命中片段里像样的 token —— 至少 4 个字符、以字母开头。
_TOKEN_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_./\-]{3,}")


def locate_line(content, hint, skip=()):
    """按命中片段回查原文，找它在哪一行。

    ``hint`` 是脚本报出来的命中内容（可能是 ``"路径段含大写字母: /User/Info"``）。
    做法是从里面挑出像代码的 token，逐个在原文里找**第一次出现**的位置。

    **找不到就返回 ``None``** —— 行号会进报告与定位链接，猜一个比没有更糟。
    """
    lines = (content or "").split("\n")
    if not lines:
        return None
    skip_set = set(skip or ())
    for token in _TOKEN_PATTERN.findall(hint or ""):
        if token in skip_set:
            continue
        for index, line in enumerate(lines, 1):
            if token in line:
                return index
    return None


def line_of_offset(content, offset):
    """字符偏移 → 行号（1 基）。"""
    if offset is None or offset < 0:
        return None
    head = (content or "")[:offset]
    return head.count("\n") + 1


# ── 通用：inspect 形态的脚本 ──────────────────────────────────────────────
#
# api / log / elasticsearch / kafka / redis 五个脚本都是同一个形状：
# ``inspect(part, file_path)`` → ``[{"id", "title", "hit", "suggest", "_line"?}]``。


def run_inspect(script_name, content, file_path):
    """调用脚本的 ``inspect(part, file_path)``，返回它自己的 issue 列表。"""
    module = load_script(script_name)
    inspect = getattr(module, "inspect", None)
    if inspect is None:
        raise HookScriptError("脚本没有 inspect 入口：%s" % script_name)
    with quiet_stderr():
        issues = inspect(content, file_path) or []
    return list(issues)


def finding_from_issue(issue, content, prefix, category, severity="high"):
    """把脚本的一条 issue 翻译成插件的问题。

    ``prefix`` 是检查项 id 前缀 —— 同一个脚本里的规则 id 可能是 ``A1``、
    ``R1``、``L1``，加上前缀才不会撞车（``api-a1`` / ``es-r1``）。
    """
    rule_id = str(issue.get("id") or "").strip()
    hit = str(issue.get("hit") or "").strip()
    title = str(issue.get("title") or "").strip()
    suggest = str(issue.get("suggest") or "").strip()
    line = issue.get("_line")
    if line is None:
        line = locate_line(content, hit)
    return {
        "severity": severity,
        "category": category,
        "checkId": ("%s-%s" % (prefix, rule_id.lower())) if rule_id else prefix,
        "title": title or ("违反 %s" % (prefix,)),
        "line": line,
        "evidence": hit,
        "detail": title,
        "suggestion": suggest,
        "tags": [prefix, rule_id.lower()] if rule_id else [prefix],
    }


# ── 硬编码密钥（check-hardcode.py） ──────────────────────────────────────


def run_hardcode(content):
    """逐行跑 ``check_line``，返回 ``[{"line", "rule", "key", "value"}]``。

    **值不回显** —— 报告和日志会被分享，密码不该再抄一遍出去，
    与明文密码检测同一口径。
    """
    module = load_script("check_hardcode")
    check_line = getattr(module, "check_line", None)
    if check_line is None:
        raise HookScriptError("脚本没有 check_line 入口：check_hardcode")
    hits = []
    with quiet_stderr():
        for index, raw in enumerate((content or "").split("\n"), 1):
            line = raw.strip().replace("\r", "").replace("\n", "")
            result = check_line(line)
            if not result:
                continue
            _flag, rule, key, value = result
            hits.append({
                "line": index,
                "rule": str(rule or ""),
                "key": str(key or ""),
                "value": str(value or ""),
            })
    return hits


# ── TDSQL & MySQL（tdsql_mysql_lint.py） ──────────────────────────────────


def run_tdsql(content, file_path):
    """跑 SQL / 配置规范检查，返回脚本自己的 violation 列表。

    **路由照脚本的原意** —— ``.properties`` / ``.yml`` / ``.conf`` 这类配置文件
    查连接池配置，代码与 ``.sql`` 文件查 SQL 写法。
    """
    module = load_script("tdsql_mysql_lint")
    ext = os.path.splitext(str(file_path or "").lower())[1].lstrip(".")
    config_exts = getattr(module, "CONFIG_FILE_EXTS", set())
    sql_exts = getattr(module, "SQL_FILE_EXTS", set())
    violations = []
    with quiet_stderr():
        if ext in config_exts:
            module.check_config(content, violations.append)
        elif ext in sql_exts:
            module.check_sql(content, violations.append)
    return violations


# ── 系统架构红线（check_architecture_redline.py） ─────────────────────────


def run_architecture_redline(content, file_path):
    """跑架构红线检查，返回 ``[{"rule", "line", "message", "snippet"}]``。

    **路由照脚本的原意** —— ``.java`` 查 R1/R2/R3，
    ``.properties`` / ``.yaml`` / ``.yml`` 查 R4 数据源配置。
    """
    module = load_script("check_architecture_redline")
    ext = os.path.splitext(str(file_path or "").lower())[1]
    hits = []
    with quiet_stderr():
        if ext == ".java":
            for line, message, snippet in module.check_kafka_in_transaction(content):
                hits.append({"rule": "R1 事务中禁止发送 Kafka 消息",
                             "line": line, "message": message, "snippet": snippet})
            for line, message, snippet in module.check_remote_call_timeout(content):
                hits.append({"rule": "R2 远程调用必须设置超时",
                             "line": line, "message": message, "snippet": snippet})
            for line, message, snippet in module.check_caller_runs_policy(content):
                hits.append({"rule": "R3 线程池拒绝策略禁用 CallerRunsPolicy",
                             "line": line, "message": message, "snippet": snippet})
        elif ext in (".properties", ".yaml", ".yml"):
            config = (module.parse_kv(content) if ext == ".properties"
                      else module.parse_yaml_config(content))
            for message in module.check_datasource_config(config):
                hits.append({"rule": "R4 数据库连接规范",
                             "line": None, "message": message, "snippet": ""})
    return hits


# ── 前端性能与资源（performance_checker.py） ─────────────────────────────


def run_frontend(content):
    """跑前端 7 条性能 / 资源规则，返回脚本自己的 finding 列表。"""
    module = load_script("performance_checker")
    run_check = getattr(module, "run_check", None)
    if run_check is None:
        raise HookScriptError("脚本没有 run_check 入口：performance_checker")
    with quiet_stderr():
        findings = run_check(content) or []
    return list(findings)
