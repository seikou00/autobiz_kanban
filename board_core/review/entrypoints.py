# -*- coding: utf-8 -*-
"""受影响的入口方法（Java 服务）。

**为什么单独做这件事**：规则检出的是"**问题**"，看不出"**影响面**"。
开发人员真正想知道的是——这次改动会波及**哪些入口**：HTTP 端点、MQ 消费入口、
定时任务入口。这份清单帮他判断"要不要回归测""要不要通知下游"。

**判定口径**（宁可少列，不可乱列）：

- 只看**本次改动的文件**里声明的入口方法；
- 只认**注解声明**这一套主流写法（Spring MVC / MQ / 调度 / RPC），
  裸的 ``web.xml``、自定义调度框架、反射注册等认不出来就不列；
- 注释与字符串里的注解**不算**（先剥掉再判）。

**边界**：本清单只覆盖"**改动文件里声明的入口**"。
"改动的代码被**未改动的**入口调用"这种间接影响，由 :mod:`board_core.review.callgraph`
的反向调用链单独给出（报告第 8 章的②），本模块不负责。

只用标准库，**要求 Python 3.7+**。
"""

import io
import os
import re

# ── 入口类型与注解 ───────────────────────────────────────────────────────
#
# 顺序 = 报告里的展示顺序（先 HTTP，再消息，再调度，最后 RPC）。

ENTRY_KINDS = [
    ("http", "HTTP 端点", [
        "GetMapping", "PostMapping", "PutMapping", "DeleteMapping", "PatchMapping",
        "RequestMapping",
    ]),
    ("mq", "MQ 消费入口", [
        "RabbitListener", "KafkaListener", "JmsListener", "ActiveMQListener",
        "RocketMQMessageListener", "StreamListener", "RocketMQListener",
    ]),
    ("job", "定时任务入口", [
        "Scheduled", "XxlJob", "ElasticJob", "SchedulerJob", "JobHandler",
    ]),
    ("rpc", "RPC 服务入口", [
        "DubboService", "FeignClient", "SofaService",
    ]),
]

# 注解名 → 入口类型
_KIND_BY_ANNOTATION = {}
for _kind, _label, _annotations in ENTRY_KINDS:
    for _name in _annotations:
        _KIND_BY_ANNOTATION[_name] = (_kind, _label)

# HTTP 注解 → 方法动词（``@RequestMapping`` 的动词看参数）
_HTTP_VERB = {
    "GetMapping": "GET",
    "PostMapping": "POST",
    "PutMapping": "PUT",
    "DeleteMapping": "DELETE",
    "PatchMapping": "PATCH",
}

# 注解调用（可带参数）
_ANNOTATION = re.compile(r"@([A-Za-z_$][\w$]*)\s*(\(([^()]*)\))?")
# 方法/构造器声明：取"紧跟左括号的标识符"
_CALL = re.compile(r"([A-Za-z_$][\w$]*)\s*\(")
# 类声明
_CLASS = re.compile(r"\b(?:class|interface|enum)\s+([A-Za-z_$][\w$]*)")
# 不能当方法名的关键字
_KEYWORDS = set([
    "if", "for", "while", "switch", "catch", "return", "new", "throw", "else",
    "do", "try", "assert", "synchronized", "case", "super", "this",
])

# 一次检视里同一个 (仓库, 文件清单) 只算一次
_CACHE = {}


def _strip_comments_and_strings(text):
    """剥掉注释与字符串内容，保留行数与列宽。

    目的只有一个：**别把注释里的 ``@GetMapping`` 当成真的入口**。
    行数不变 —— 后面报行号才对得上。
    """
    out = []
    in_block = False
    in_string = False
    in_char = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        nxt = text[index + 1] if index + 1 < length else ""
        if in_block:
            if char == "*" and nxt == "/":
                in_block = False
                out.append("  ")
                index += 2
                continue
            out.append("\n" if char == "\n" else " ")
            index += 1
            continue
        if in_string or in_char:
            if char == "\\":
                out.append("  ")
                index += 2
                continue
            if in_string and char == '"':
                in_string = False
            elif in_char and char == "'":
                in_char = False
            out.append("\n" if char == "\n" else " ")
            index += 1
            continue
        if char == "/" and nxt == "/":
            while index < length and text[index] != "\n":
                out.append(" ")
                index += 1
            continue
        if char == "/" and nxt == "*":
            in_block = True
            out.append("  ")
            index += 2
            continue
        if char == '"':
            in_string = True
            out.append(" ")
            index += 1
            continue
        if char == "'":
            in_char = True
            out.append(" ")
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _read_file(repo_root, rel_path):
    full = os.path.join(repo_root, rel_path.replace("/", os.sep))
    try:
        handle = io.open(full, "r", encoding="utf-8", errors="replace")
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return ""


def _first_string(text):
    """取第一个引号里的内容（URL / 队列名 / cron 表达式）。"""
    match = re.search(r"\"([^\"]*)\"", text or "")
    return match.group(1) if match else ""


def _method_name(line):
    """从一行里取方法名（取紧跟左括号的标识符，跳过关键字与调用）。"""
    best = ""
    for match in _CALL.finditer(line):
        name = match.group(1)
        if name in _KEYWORDS:
            continue
        # ``foo.bar(`` 是调用，不是声明
        prefix = line[:match.start()].rstrip()
        if prefix.endswith("."):
            continue
        best = name
        break
    return best


def detect_in_content(rel_path, content):
    """一段 Java 源码里的入口方法（内容已在手时用这个，别再读一遍文件）。"""
    if not content or not rel_path.lower().endswith(".java"):
        return []
    code = _strip_comments_and_strings(content)
    lines = code.split("\n")
    raw_lines = content.split("\n")

    entries = []
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        match = _ANNOTATION.search(line)
        if not match:
            index += 1
            continue
        name = match.group(1)
        kind_info = _KIND_BY_ANNOTATION.get(name)
        if not kind_info:
            index += 1
            continue
        kind, label = kind_info
        # 注解参数从**原文**里取 —— 剥字符串时引号内容被替换成空格了，
        # 位置仍然一一对应，所以按同样的下标切原文即可拿到 URL / 队列名。
        raw_line = raw_lines[index] if index < len(raw_lines) else ""
        raw_slice = raw_line[match.start():match.end()]
        args = _first_string(raw_slice)
        verb = ""
        if kind == "http":
            verb = _HTTP_VERB.get(name, "")
            if not verb:
                verb_match = re.search(r"RequestMethod\.([A-Z]+)", raw_slice)
                if verb_match:
                    verb = verb_match.group(1)
            if verb:
                label = "%s（%s）" % (label, verb)

        # 注解后面几行内找方法（或类）声明
        method = ""
        signature = ""
        class_name = ""
        line_no = index + 1
        for offset in range(index + 1, min(index + 8, total)):
            candidate = lines[offset].strip()
            if not candidate or candidate.startswith("@"):
                continue
            if candidate.startswith("}") or candidate.startswith("{"):
                break
            class_match = _CLASS.search(candidate)
            if class_match:
                class_name = class_match.group(1)
                line_no = offset + 1
                break
            found = _method_name(candidate)
            if found:
                method = found
                signature = candidate
                line_no = offset + 1
                break

        if class_name:
            # 类级注解（如 ``@RequestMapping("/api")`` 标在类上）
            entries.append({
                "kind": kind,
                "kindLabel": label,
                "method": class_name,
                "signature": "class %s" % class_name,
                "annotation": "@%s" % name,
                "annotationText": raw_slice.strip(),
                "verb": verb,
                "target": args,
                "path": rel_path,
                "line": line_no,
                "classLevel": True,
            })
            index += 1
            continue
        if not method:
            index += 1
            continue

        entries.append({
            "kind": kind,
            "kindLabel": label,
            "method": method,
            "signature": signature,
            "annotation": "@%s" % name,
            "annotationText": raw_slice.strip(),
            "verb": verb,
            "target": args,
            "path": rel_path,
            "line": line_no,
            "classLevel": False,
        })
        index += 1
    return entries


def detect_in_file(repo_root, rel_path):
    """一个 Java 文件里的入口方法。"""
    if not rel_path.lower().endswith(".java"):
        return []
    content = _read_file(repo_root, rel_path)
    if not content:
        return []
    return detect_in_content(rel_path, content)


def detect(repo_root, file_paths):
    """改动文件里的入口方法（按类型 → 文件 → 行号排序）。"""
    if not repo_root or not file_paths:
        return []
    repo_root = os.path.abspath(repo_root)
    key = (repo_root, tuple(sorted(set(file_paths))))
    if key in _CACHE:
        return _CACHE[key]
    entries = []
    for rel_path in key[1]:
        entries.extend(detect_in_file(repo_root, rel_path))
    order = dict((kind, index) for index, (kind, _label, _names)
                 in enumerate(ENTRY_KINDS))
    entries.sort(key=lambda item: (order.get(item["kind"], 99), item["path"],
                                   item["line"]))
    _CACHE[key] = entries
    return entries


def clear_cache():
    """清掉缓存（仓库内容变了要重扫时用）。"""
    _CACHE.clear()
