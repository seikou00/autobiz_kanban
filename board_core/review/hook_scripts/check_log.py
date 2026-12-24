#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
日志打印规范 · 代码编写门禁 Hook
================================================================
作用：把《日志打印规范.md》中的【强制】条款转成硬约束，
      在自研 Agent 平台写入 / 编辑文件时直接拦截违规代码。

输入协议（参考 check-secret.py）：
    stdin 一行 JSON：
    {
      "tool_input": {
        "content":   "Write 工具的完整新文件内容",
        "newString": "Edit 工具的新字符串",
        "filePath":  "目标文件路径"
      }
    }
    兼容写法：toolInput / new_string / new_str / file_path / filepath / path

退出码：
    0   放行
    2   拦截，拦截原因打印到 stdout（平台展示给 Agent / 用户）

覆盖规则（对应规范章节，Java 规则已翻译为 Python 等价写法）：
    L1  §2  【强制】禁止使用 printStackTrace 打印异常日志
            Java : e.printStackTrace()
            Python: traceback.print_exc() / traceback.print_stack()
                    print(traceback.format_exc()) 等"把堆栈打到标准输出"的写法
            改用日志框架，并把异常对象交给框架：
            Java : log.error("出错啦", e)
            Python: logger.exception("出错啦") / logger.error("出错啦", exc_info=True)

    L2  §3  【强制】禁止直接打印未实现 toString 的对象
            Java : log.info("查询结果：{}", resultObj) 且该类未实现 toString()
            Python: logger.info("查询结果：%s", obj) / print(obj)
                    且该类未实现 __str__ / __repr__
            改用：实现 toString / __str__ / __repr__，或打印具体字段，或 JSON 序列化

设计说明：
    - 只检查"本次写入的新内容"，不回溯历史存量代码（与 check-secret.py 一致）；
    - 异常一律 exit 0（fail-open），避免 hook 自身故障阻塞正常开发；
    - 注释先剔除、字符串字面量保留，避免注释中的示例代码误报；
    - L2 为静态启发式：仅当能在本文件内确认"变量是自定义类实例，且该类未实现
      toString / __str__ / __repr__"时才拦截，避免对跨文件 / 第三方对象误报；
    - 支持 .py 与 .java，仅对这两类文件生效。
"""

import json
import os
import re
import sys

# ==================== 配置区 ====================

RULE_TITLE = {
    "L1": "【强制】禁止使用 printStackTrace 打印异常日志",
    "L2": "【强制】禁止直接打印未实现 toString 的对象",
}

TARGET_EXT = {".py", ".java"}

# L1：把异常堆栈直接打到标准输出 / 错误输出（等价于 printStackTrace）
JAVA_PRINT_STACKTRACE_RE = re.compile(r"(?<![\w$])[\w$]+\s*\.\s*printStackTrace\s*\(")
PY_TRACEBACK_PRINT_RE = re.compile(r"\btraceback\s*\.\s*print_[A-Za-z_]+\s*\(", re.I)
PY_TRACEBACK_FORMAT_RE = re.compile(
    r"(?:\bprint\s*\(|\.write\s*\(|sys\s*\.\s*stderr[\w.]*)"
    r"[^)\n]{0,160}\btraceback\s*\.\s*(?:format_exc|format_exception|format_tb)\s*\(",
    re.I | re.S,
)

# L2：日志 / print 调用入口
PY_LOG_CALL_RE = re.compile(
    r"\b(?:logger|log|logging)\s*\.\s*(?:debug|info|warning|warn|error|critical|exception|log)\s*\(",
    re.I,
)
PY_PRINT_CALL_RE = re.compile(r"\bprint\s*\(")
JAVA_LOG_CALL_RE = re.compile(
    r"\b(?:log|logger|LOG|LOGGER|log4j)\s*\.\s*"
    r"(?:trace|debug|info|warn|warning|error|fatal)\s*\(",
)

# L2：视为"安全输出"的表达式（无需对象实现 toString）
SAFE_EXPR_RE = re.compile(
    r"^(?:"
    r"(?:str|repr|ascii|bool|int|float|len|bytes|bytearray)\s*\("
    r"|(?:json|JSON)\s*\.\s*(?:dumps|dump|toJSONString)\s*\("
    r"|(?:dataclasses\s*\.\s*)?asdict\s*\("
    r"|\w+\s*\.\s*(?:__dict__|model_dump|to_dict|toDict|json|serialize|dump)\s*\("
    r"|\w+\s*\.\s*__dict__"
    r"|\w+\s*\.\s*[A-Za-z_$][\w$]*\b"   # 具体字段访问 / getter 调用
    r"|\w+\s*\["                          # 下标访问
    r")"
)

# 已知自带 toString / __str__ 的常见类型（JDK / 标准库 / 常用第三方）
# 这些类无需在本文件定义即可视为"已实现"，避免把 StringBuilder/BigDecimal 等误报为违规。
# 注意：Object 故意不列入——规范禁止的正是"未重写、只输出 类名@哈希码"的默认实现。
KNOWN_TOSTRING_TYPES = {
    # java.lang
    "String", "StringBuilder", "StringBuffer", "Integer", "Long", "Short", "Byte",
    "Character", "Boolean", "Float", "Double", "Number", "Throwable", "Enum",
    # java.math
    "BigDecimal", "BigInteger",
    # java.util
    "Date", "Calendar", "UUID", "Locale", "TimeZone",
    "List", "ArrayList", "LinkedList", "Set", "HashSet", "LinkedHashSet", "TreeSet",
    "Map", "HashMap", "LinkedHashMap", "TreeMap", "Queue", "Deque", "ArrayDeque",
    # java.time
    "LocalDate", "LocalDateTime", "LocalTime", "Instant", "Duration", "ZonedDateTime",
    # 常见第三方
    "JSONObject", "JSONArray",
    # Python 标准库（大写命名场景）
    "Decimal", "Path",
}

# 兜底启发式：疑似对象变量名（用于 Edit 仅写片段、拿不到类定义的场景）
OBJECT_LIKE_NAME_RE = re.compile(
    r"(?:Obj$|Object$|DTO$|VO$|DO$|PO$|Entity$|Info$|Model$|Bean$|Result$|Resp(?:onse)?$|Req(?:uest)?$|Detail$)",
    re.I,
)

# 常见基础类型变量名，用于降低误报（不做强判定）
PRIMITIVE_NAMES = {
    "s", "t", "n", "i", "j", "k", "m", "x", "y", "z", "id", "name", "msg",
    "message", "text", "code", "status", "count", "num", "number", "index",
    "idx", "age", "size", "total", "amount", "price", "time", "timestamp",
    "ts", "url", "uri", "path", "key", "val", "value", "type", "kind", "level",
    "flag", "ok", "success", "enabled", "errcode", "errno", "error", "reason",
    "desc", "title", "content", "body", "row", "rows", "line", "lines",
    "version", "host", "port", "user_id", "userid", "order_id", "orderid",
}


# ==================== 输入解析（参考 check-secret.py） ====================

def read_input():
    """从 stdin 读取并解析工具调用输入，返回 (parts, file_path) 或 None。"""
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return None
        payload = json.loads(raw)
    except Exception:
        return None

    tool_input = payload.get("tool_input") or payload.get("toolInput")
    if not isinstance(tool_input, dict):
        return None

    parts = []
    for key in ("content", "newString", "new_string", "new_str"):
        value = tool_input.get(key)
        if value is not None:
            parts.append(str(value))

    file_path = ""
    for key in ("filePath", "file_path", "filepath", "path"):
        value = tool_input.get(key)
        if value:
            file_path = str(value)
            break

    if not file_path or not parts:
        return None
    return parts, file_path


# ==================== 源码扫描（剔除注释，保留字符串） ====================

def scan_source(text, ext):
    """返回注释被替换为空格的源码（字符串字面量原样保留）。"""
    out = []
    i, n = 0, len(text)
    is_py = (ext == ".py")

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        # 行注释：Python # / Java //
        if (is_py and ch == "#") or (ch == "/" and nxt == "/"):
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # Java 块注释
        if not is_py and ch == "/" and nxt == "*":
            out.extend("  ")
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    out.extend("  ")
                    i += 2
                    break
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            continue

        # 字符串字面量（含 Python 三引号）
        if ch in ("'", '"'):
            delim = ch
            triple = is_py and text[i:i + 3] in ('"""', "'''")
            if triple:
                delim = text[i:i + 3]
                out.extend(delim)
                i += 3
            else:
                out.append(delim)
                i += 1
            while i < n:
                if triple and text[i:i + 3] == delim:
                    out.extend(delim)
                    i += 3
                    break
                if not triple and text[i] == delim:
                    out.append(delim)
                    i += 1
                    break
                c = text[i]
                if c == "\\" and i + 1 < n:
                    out.append(c)
                    out.append(text[i + 1])
                    i += 2
                    continue
                out.append(c)
                i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


# ==================== 调用参数解析 ====================

def split_top_level(s):
    """按顶层逗号切分参数，忽略括号 / 字符串内部的逗号。"""
    args, buf = [], []
    depth, quote, esc = 0, None, False
    for ch in s:
        if quote:
            buf.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf or args:
        args.append("".join(buf).strip())
    return args


def call_args(code, open_pos):
    """给定 '(' 的位置，返回 (参数列表, 右括号位置)。"""
    depth, i = 0, open_pos
    quote, esc = None, False
    while i < len(code):
        ch = code[i]
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return split_top_level(code[open_pos + 1:i]), i
        i += 1
    return [], i


def find_calls(code, patterns):
    """找出所有日志 / print 调用的参数列表。"""
    hits = []
    for pattern in patterns:
        for m in pattern.finditer(code):
            open_pos = code.find("(", m.start())
            if open_pos == -1 or open_pos > m.end() + 4:
                continue
            args, _ = call_args(code, open_pos)
            hits.append(args)
    return hits


# ==================== 类型上下文推断（用于 L2） ====================

def stringifiable_classes(code, ext):
    """本文件内可视为"已实现 toString/__str__/__repr__"的类名集合。

    判定来源：
      1. 类体内显式重写 toString / __str__ / __repr__；
      2. Java Lombok 注解 @Data / @ToString / @Value（编译期生成 toString）；
      3. 继承链传播：父类已具备时，子类视为具备。

    注意：Object 自带的 toString 不计入——规范要禁止的恰恰是
          "未重写、只输出 类名@哈希码" 的情况。
    """
    result = set()
    parents = {}  # 子类 -> 父类

    # Lombok 注解是否等价于"实现了 toString"：
    #   @Data / @ToString 一定生成 toString；
    #   @Value 只有 Lombok 的（@lombok.Value 或已 import lombok.Value）才算，
    #   Spring 的 @Value 只是配置注入，不生成 toString。
    lombok_value = bool(re.search(r"\bimport\s+lombok\.Value\s*;", code))

    def lombok_line_ok(line):
        if re.search(r"@(?:Data|ToString)\b", line):
            return True
        if re.search(r"@lombok\.Value\b", line):
            return True
        if lombok_value and re.search(r"@Value\b", line):
            return True
        return False

    # 提取所有 class 名与其声明位置，确定精确类体边界：
    #   Java 用大括号配对（同行多类时"下一个 class 行"会串味）；
    #   Python 用缩进/下一个 class 行（Python 类没有大括号）。
    class_matches = list(re.finditer(r"\bclass\s+([A-Za-z_$][\w$]*)", code))
    spans = []  # (name, body_start, body_end, decl_start)
    for m in class_matches:
        if ext == ".py":
            nxt = re.search(r"(?m)^\s*class\s+", code[m.end():])
            end = m.end() + nxt.start() if nxt else len(code)
            spans.append((m.group(1), m.end(), end, m.start()))
            continue
        open_pos = code.find("{", m.end())
        if open_pos == -1:
            spans.append((m.group(1), m.end(), m.end(), m.start()))
            continue
        depth, i, n = 0, open_pos, len(code)
        end = n
        while i < n:
            c = code[i]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
            i += 1
        spans.append((m.group(1), open_pos + 1, end, m.start()))

    for name, body_start, body_end, decl_start in spans:
        body = code[body_start:body_end]
        # 类声明头（class 名到左大括号），用于提取 extends / 基类
        header = code[decl_start + len("class") + 1: max(body_start - 1, 0)]
        if ext == ".java":
            ext_m = re.search(r"\bextends\s+([A-Za-z_$][\w$]*)", header)
        else:
            ext_m = re.search(r"\(\s*([A-Za-z_$][\w$]*)", header)
        if ext_m:
            parents[name] = ext_m.group(1)

        if ext == ".py":
            if re.search(r"\bdef\s+(?:__str__|__repr__)\s*\(", body):
                result.add(name)
            continue

        # Java：类体内显式重写
        if re.search(r"\bString\s+toString\s*\(", body):
            result.add(name)

        # Java：紧邻 class 声明的 Lombok 注解（同行或紧邻上方连续注解块）
        lines = code[:decl_start].split("\n")
        if lombok_line_ok(lines[-1]):
            result.add(name)
        idx = len(lines) - 2
        while idx >= 0:
            line = lines[idx].strip()
            if not line:
                break
            if line.startswith("@"):
                if lombok_line_ok(line):
                    result.add(name)
                idx -= 1
            else:
                break

    # 继承传播：父类具备则子类具备（支持多级继承）
    changed = True
    while changed:
        changed = False
        for child, parent in parents.items():
            if child not in result and parent in result:
                result.add(child)
                changed = True

    return result


def class_instances(code, ext):
    """本文件内可推断为"自定义类实例"的变量 -> 类名。"""
    result = {}
    if ext == ".py":
        # user = User(...) / user: User = ... / def f(user: User) / User 类型注解
        for m in re.finditer(r"\b([a-zA-Z_]\w*)\s*:\s*([A-Za-z_]\w*)\b", code):
            result[m.group(1)] = m.group(2)
        for m in re.finditer(r"\b([a-zA-Z_]\w*)\s*=\s*([A-Z]\w*)\s*\(", code):
            result[m.group(1)] = m.group(2)
    else:
        # User user = new User(...) / user = new User(...)
        for m in re.finditer(
            r"\b([A-Za-z_$][\w$]*)\s+([a-zA-Z_$][\w$]*)\s*=\s*new\s+([A-Za-z_$][\w$]*)\s*\(",
            code,
        ):
            result[m.group(2)] = m.group(3)
        for m in re.finditer(r"\b([a-zA-Z_$][\w$]*)\s*=\s*new\s+([A-Za-z_$][\w$]*)\s*\(", code):
            result[m.group(1)] = m.group(2)
    return result


def classify_arg(arg, instances, str_classes):
    """判断日志参数是否为"直接打印的未实现 toString 的对象"。

    返回 None 表示安全；否则返回 (变量名, 类名) 作为命中信息。
    """
    a = arg.strip()
    if not a:
        return None

    # f-string（支持 f / rf / fr / F 等前缀组合）：逐个检查插值表达式
    if re.match(r"^[rRbBuUfF]*[fF][rRbBuUfF]*[\"']", a):
        for field in re.findall(r"\{([^{}!:]+)", a):
            hit = classify_arg(field.strip(), instances, str_classes)
            if hit:
                return hit
        return None

    # 字面量：字符串 / 数字 / 布尔
    if re.fullmatch(r"[rbuRBF]{0,2}[\"'][\s\S]*[\"']", a):
        return None
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", a):
        return None
    if a in ("True", "False", "None", "true", "false", "null"):
        return None

    # 安全的转换 / 字段访问 / 下标访问
    if SAFE_EXPR_RE.match(a):
        return None

    # % 格式化：形如 "user=%s" % user / fmt % (a, b) / "%d" % count
    # 关键：取最后一个 % 的右侧作为被格式化的值；左侧 ANSI 字面量必须跳过，
    # 否则 "user=%s" % user 会因以引号开头被误判为纯字面量而放行。
    if "%" in a:
        pct_pos = a.rfind("%")
        rhs = a[pct_pos + 1:].strip()
        if rhs:
            if rhs.startswith("(") and rhs.endswith(")"):
                for sub in split_top_level(rhs[1:-1]):
                    hit = classify_arg(sub, instances, str_classes)
                    if hit:
                        return hit
                return None
            return classify_arg(rhs, instances, str_classes)

    fmt = re.search(r"\.format\s*\((.*)\)\s*$", a, re.S)
    if fmt:
        for sub in split_top_level(fmt.group(1)):
            hit = classify_arg(sub, instances, str_classes)
            if hit:
                return hit
        return None

    # 字符串拼接："xxx" + obj
    if re.search(r"\s\+\s", a):
        for part in re.split(r"\s\+\s", a):
            hit = classify_arg(part.strip(), instances, str_classes)
            if hit:
                return hit
        return None

    # 裸变量：本文件内确认为类实例且未实现 toString 时拦截
    m = re.fullmatch(r"([A-Za-z_$][\w$]*)", a)
    if m:
        name = m.group(1)
        cls = instances.get(name)
        if cls and cls not in str_classes and cls not in KNOWN_TOSTRING_TYPES:
            return (name, cls)
        # 兜底：Edit 仅写入片段、拿不到类定义时，用变量命名特征识别"疑似对象"
        # 覆盖 resultObj / userInfo / orderDTO / respVO 等常见命名，降低片段写入漏检
        if cls is None and OBJECT_LIKE_NAME_RE.search(name) and name not in PRIMITIVE_NAMES:
            return (name, "疑似对象（命名特征）")
        return None

    # 内联构造：logger.info("%s", new User()) / logger.info("%s", User())
    m = re.match(r"([A-Za-z_$][\w$]*)\s*\(", a)
    if m:
        cls = m.group(1)
        if cls not in str_classes and cls not in KNOWN_TOSTRING_TYPES:
            return (f"<{cls} 实例>", cls)

    return None


# ==================== 分语言检查 ====================

def add(issues, rule_id, hit, suggest):
    issues.append({
        "id": rule_id,
        "title": RULE_TITLE[rule_id],
        "hit": hit.strip(),
        "suggest": suggest,
    })


def check_python(code):
    issues = []

    # L1
    if PY_TRACEBACK_PRINT_RE.search(code):
        add(issues, "L1", "调用 traceback.print_* 打印异常堆栈",
            "改用日志框架：logger.exception(\"出错啦\") 或 logger.error(\"出错啦\", exc_info=True)")
    elif PY_TRACEBACK_FORMAT_RE.search(code):
        add(issues, "L1", "将 traceback.format_exc() 直接打印到标准输出",
            "改用日志框架：logger.exception(\"出错啦\") 或 logger.error(\"出错啦\", exc_info=True)")

    # L2
    str_classes = stringifiable_classes(code, ".py")
    instances = class_instances(code, ".py")
    for args in find_calls(code, (PY_LOG_CALL_RE, PY_PRINT_CALL_RE)):
        for arg in args:
            hit = classify_arg(arg, instances, str_classes)
            if hit:
                name, cls = hit
                add(issues, "L2", f"日志/print 直接打印对象 {name}（类型 {cls} 未实现 __str__/__repr__）",
                    "为该类实现 __str__/__repr__，或打印具体字段，或使用 json.dumps(...) 输出")
                break
        if issues and issues[-1]["id"] == "L2":
            break

    return issues


def check_java(code):
    issues = []

    # L1
    if JAVA_PRINT_STACKTRACE_RE.search(code):
        add(issues, "L1", "调用 e.printStackTrace() 打印异常堆栈",
            "改用日志框架：log.error(\"出错啦\", e)，异常对象作为最后一个参数传入")

    # L2
    str_classes = stringifiable_classes(code, ".java")
    instances = class_instances(code, ".java")
    for args in find_calls(code, (JAVA_LOG_CALL_RE,)):
        for arg in args:
            hit = classify_arg(arg, instances, str_classes)
            if hit:
                name, cls = hit
                add(issues, "L2", f"日志直接打印对象 {name}（类型 {cls} 未实现 toString）",
                    "为该类实现 toString()，或打印具体字段，或 JSON.toJSONString(...) 输出")
                break
        if issues and issues[-1]["id"] == "L2":
            break

    return issues


# ==================== 主流程 ====================

def inspect(part, file_path):
    ext = os.path.splitext(file_path.lower())[1]
    if ext not in TARGET_EXT:
        return []
    code = scan_source(part, ext)
    return check_python(code) if ext == ".py" else check_java(code)


def main():
    result = read_input()
    if result is None:
        sys.exit(0)

    parts, file_path = result
    issues = []
    for part in parts:
        issues.extend(inspect(part, file_path))
        if issues:
            break

    if not issues:
        sys.exit(0)

    lines = [
        "Workspace shell hook blocked this write. 违反《日志打印规范》硬约束，请修改后重新写入。",
        f"  文件: {file_path}",
    ]
    for issue in issues[:3]:
        lines.append(f"  规则: {issue['id']} {issue['title']}")
        lines.append(f"  命中: {issue['hit']}")
        lines.append(f"  建议: {issue['suggest']}")
    if len(issues) > 3:
        lines.append(f"  ... 另有 {len(issues) - 3} 处违规，请一并修正")

    print("\n".join(lines))
    sys.exit(2)


# ==================== 自测（python check-log.py --selftest） ====================

def selftest():
    cases = [
        # ---- L1 Python ----
        ("demo.py", "import traceback\ntry:\n    pass\nexcept Exception:\n    traceback.print_exc()", True, "L1 Python traceback.print_exc"),
        ("demo.py", "traceback.print_stack()", True, "L1 Python traceback.print_stack"),
        ("demo.py", "print(traceback.format_exc())", True, "L1 Python print(format_exc)"),
        ("demo.py", "logger.exception('执行失败')", False, "L1 Python logger.exception 合规"),
        ("demo.py", "logger.error('执行失败', exc_info=True)", False, "L1 Python exc_info 合规"),
        # ---- L1 Java ----
        ("Demo.java", "try {} catch (Exception e) { e.printStackTrace(); }", True, "L1 Java printStackTrace"),
        ("Demo.java", "log.error(\"出错啦\", e);", False, "L1 Java log.error 合规"),
        # ---- L2 Python ----
        ("demo.py", "class Demo:\n    pass\nuser = Demo()\nlogger.info('查询结果：%s', user)", True, "L2 Python 打印无 __str__ 对象"),
        ("demo.py", "class Demo:\n    def __str__(self):\n        return 'demo'\nuser = Demo()\nlogger.info('查询结果：%s', user)", False, "L2 Python 实现 __str__ 合规"),
        ("demo.py", "class Demo:\n    pass\nuser = Demo()\nlogger.info('name=%s', user.name)", False, "L2 Python 打印具体字段合规"),
        ("demo.py", "class Demo:\n    pass\nuser = Demo()\nlogger.info('user=%s', json.dumps(user))", False, "L2 Python JSON 序列化合规"),
        ("demo.py", "class Demo:\n    pass\nuser = Demo()\nprint(f'查询结果：{user}')", True, "L2 Python f-string 打印对象"),
        ("demo.py", "class Demo:\n    pass\nuser = Demo()\nlogger.info('user=%s' % user)", True, "L2 Python % 格式化打印对象"),
        ("demo.py", "class Demo:\n    pass\nuser = Demo()\nlogger.info(rf'user={user}')", True, "L2 Python rf-string 打印对象"),
        # ---- L2 Java ----
        ("Demo.java", "class Demo {}\nDemo resultObj = new Demo();\nlog.info(\"查询结果：{}\", resultObj);", True, "L2 Java 打印无 toString 对象"),
        ("Demo.java", "class Demo { public String toString() { return \"demo\"; } }\nDemo resultObj = new Demo();\nlog.info(\"查询结果：{}\", resultObj);", False, "L2 Java 实现 toString 合规"),
        ("Demo.java", "@Data\nclass Demo { private String name; }\nDemo resultObj = new Demo();\nlog.info(\"查询结果：{}\", resultObj);", False, "L2 Java Lombok @Data 合规"),
        ("Demo.java", "@ToString\nclass Demo { private String name; }\nDemo resultObj = new Demo();\nlog.info(\"查询结果：{}\", resultObj);", False, "L2 Java Lombok @ToString 合规"),
        ("Demo.java", "class Base { public String toString(){ return \"base\"; } }\nclass Demo extends Base { private String name; }\nDemo resultObj = new Demo();\nlog.info(\"查询结果：{}\", resultObj);", False, "L2 Java 继承 toString 合规"),
        ("Demo.java", "class Demo {}\nDemo resultObj = new Demo();\nlog.info(\"name={}, age={}\", resultObj.getName(), resultObj.getAge());", False, "L2 Java 打印具体字段合规"),
        ("Demo.java", "StringBuilder sb = new StringBuilder();\nlog.info(\"sb={}\", sb);", False, "L2 Java JDK类 StringBuilder 合规"),
        ("Demo.java", "BigDecimal amt = new BigDecimal(\"1\");\nlog.info(\"amt={}\", amt);", False, "L2 Java JDK类 BigDecimal 合规"),
        ("Demo.java", "class A {} class B { public String toString(){ return \"b\"; } }\nA a = new A();\nlog.info(\"{}\", a);", True, "L2 Java 同行多类不串味"),
        ("Demo.java", "@Value(\"${x}\")\nclass Demo {}\nDemo d = new Demo();\nlog.info(\"{}\", d);", True, "L2 Java Spring @Value 不算实现"),
        ("Demo.java", "import lombok.Value;\n@Value\nclass Demo { String name; }\nDemo d = new Demo();\nlog.info(\"{}\", d);", False, "L2 Java Lombok @Value 合规"),
        ("Demo.java", "@lombok.Value\nclass Demo { String name; }\nDemo d = new Demo();\nlog.info(\"{}\", d);", False, "L2 Java 全限定 @lombok.Value 合规"),
        # ---- 注释 / 文件类型 ----
        ("demo.py", "# traceback.print_exc()  # 仅注释", False, "注释不误报"),
        ("Demo.java", "// e.printStackTrace(); 仅注释", False, "Java 注释不误报"),
        ("config.yaml", "e.printStackTrace()", False, "非目标文件不检查"),
    ]

    passed = 0
    for path, content, expect_block, label in cases:
        issues = inspect(content, path)
        blocked = bool(issues)
        ok = blocked == expect_block
        passed += int(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {label} -> {'拦截' if blocked else '放行'}"
              + (f" ({issues[0]['id']})" if issues else ""))
    print(f"\n{passed}/{len(cases)} passed")
    sys.exit(0 if passed == len(cases) else 1)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        try:
            main()
        except Exception:
            sys.exit(0)  # fail-open：hook 自身异常不阻塞开发
