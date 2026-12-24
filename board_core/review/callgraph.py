# -*- coding: utf-8 -*-
"""反向调用链 —— 从"改动的中间方法"往上找**受影响的入口**。

**为什么需要它**：改动往往不在入口上。比如改了 ``PersonService.query``，
真正被影响的是调用它的 ``GET /api/person/list`` 端点 ——
只扫"改动文件里声明的入口"是找不到它的。

**做法**（静态近似，不做类型解析）：

1. 扫全仓 Java 文件，建索引：每个文件有哪些方法、每个方法体里调用了谁、
   哪些方法是入口（HTTP / MQ / 定时任务 / RPC）；
2. 找出**本次改动真正动到的方法**（改动行落在哪个方法体里）；
3. 从改动方法**反向**走：谁调用了它 → 那个调用者是不是入口？
   不是就再往上走一层，直到找到入口或达到深度上限。

**口径与边界**（报告里会写明）：

- **按方法名匹配**（没有类型解析）。仓库里该方法名**只有一处定义** → 判"确定"；
  多处同名 → 判"可能相关"，因为静态扫分不清调用的是哪一个；
- 反射、动态代理、配置式路由、事件总线这类"运行时才决定"的调用链**认不出来**；
- 深度上限默认 3 层（入口 → 中间 → 改动），再深就不追了；
- 只覆盖 Java；跨仓库调用、跨进程的调用不在范围内；
- 仓库太大（文件数/字节数超上限）会**明说"未展开"**，不假装扫过。

只用标准库，**要求 Python 3.7+**。
"""

import io
import os
import re

from . import entrypoints
from .filters import is_excluded as _is_excluded_file
from .model import to_text
from .scan import is_excluded as _is_tool_dir

# ── 护栏（别把检视拖死） ─────────────────────────────────────────────────
# 全仓 Java 文件数上限
MAX_FILES = 4000
# 全仓 Java 总体积上限（字节）
MAX_BYTES = 40 * 1024 * 1024
# 参与链路分析的改动文件数上限
MAX_CHANGED_FILES = 100
# 反向追溯的最大层数（入口 → 中间 → 改动）
MAX_DEPTH = 3

# 遍历时直接剪掉的目录（避免走进依赖与构建产物）
SKIP_DIRS = set([
    ".git", ".idea", ".vscode", ".gradle", "node_modules", "target",
    "build", "dist", "out", "coverage", "vendor", "__pycache__",
    ".cmbdevops", ".codereview", ".cmbdevclaw", ".autobizdevops",
])

# 类 / 接口 / 枚举声明
_CLASS_DECL = re.compile(r"\b(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)")
# 调用点：标识符紧跟左括号
_CALL = re.compile(r"([A-Za-z_$][\w$]*)\s*\(")
# 不能当方法名的关键字
_KEYWORDS = set([
    "if", "for", "while", "switch", "catch", "return", "new", "throw", "else",
    "do", "try", "assert", "synchronized", "case", "super", "this", "class",
    "interface", "enum", "record", "public", "private", "protected", "static",
    "final", "abstract", "void", "int", "long", "double", "float", "boolean",
    "byte", "char", "short", "String", "List", "Map", "Set",
])


def _read_text(path):
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return ""


def _decl_name(line):
    """类体层的一行是不是方法声明？返回方法名（不是就返回空串）。"""
    stripped = line.strip()
    if not stripped or stripped.startswith("@"):
        return ""
    if stripped.startswith("return ") or stripped.startswith("new "):
        return ""
    # 字段初始化：``=`` 出现在左括号之前 → 不是方法声明
    head = stripped.split("(")[0]
    if "=" in head:
        return ""
    name = entrypoints._method_name(stripped)
    if not name or name in _KEYWORDS:
        return ""
    return name


def parse_java(rel_path, content):
    """解析一个 Java 文件：类名、方法、调用点、入口。"""
    code = entrypoints._strip_comments_and_strings(content)
    lines = code.split("\n")

    class_name = ""
    methods = []
    calls = []
    depth = 0
    current = None

    for index, line in enumerate(lines):
        stripped = line.strip()
        line_no = index + 1
        if depth == 0 and not class_name:
            # 顶层类声明行（``public class Foo {``）本身就是 depth 0 ——
            # 等进了类体再找就永远找不到了，方法标签会退化成光秃秃的方法名。
            match = _CLASS_DECL.search(stripped)
            if match:
                class_name = match.group(1)
        if depth == 1:
            if not class_name:
                match = _CLASS_DECL.search(stripped)
                if match:
                    class_name = match.group(1)
            name = _decl_name(stripped)
            if name:
                current = {
                    "name": name,
                    "class": class_name,
                    "start": line_no,
                    "end": line_no,
                    "line": line_no,
                }
                methods.append(current)
        elif depth >= 2 and current is not None:
            for match in _CALL.finditer(stripped):
                callee = match.group(1)
                if callee in _KEYWORDS:
                    continue
                calls.append({
                    "name": callee,
                    "line": line_no,
                    "caller": current,
                })
        depth += line.count("{") - line.count("}")
        if current is not None and depth <= 1:
            current["end"] = line_no
            current = None

    entries = entrypoints.detect_in_content(rel_path, content)
    return {
        "class": class_name,
        "methods": methods,
        "calls": calls,
        "entries": entries,
    }


class RepoIndex(object):
    """全仓 Java 的方法 / 调用 / 入口索引。"""

    def __init__(self):
        self.files = {}
        self.methods_by_name = {}
        self.callers = {}
        self.entry_methods = {}
        self.truncated = False
        self.reason = ""
        self.scanned_files = 0

    def add(self, rel_path, parsed):
        self.files[rel_path] = parsed
        for method in parsed["methods"]:
            key = method["name"]
            self.methods_by_name.setdefault(key, []).append((rel_path, method))
            self.callers.setdefault(key, [])
        for call in parsed["calls"]:
            self.callers.setdefault(call["name"], []).append(
                (rel_path, call["caller"], call["line"]))
        for entry in parsed["entries"]:
            if entry.get("classLevel"):
                continue
            self.entry_methods.setdefault((rel_path, entry["method"]), entry)

    def unique_name(self, name):
        """这个名字在仓库里只有一处定义吗？"""
        return len(self.methods_by_name.get(name) or []) == 1


def _iter_java_files(repo_root):
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        for name in files:
            if not name.lower().endswith(".java"):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, repo_root).replace("\\", "/")
            if _is_tool_dir(rel) or _is_excluded_file(rel):
                continue
            yield rel, full


def _fingerprint(repo_root):
    """仓库 Java 文件的指纹（路径 + 修改时间 + 大小）。

    用来给索引做缓存 —— 一份报告要渲染好几次（Markdown / JSON / 页面），
    每次都全仓重扫太慢；但代码改了之后索引必须失效。
    """
    items = []
    for rel, full in _iter_java_files(repo_root):
        try:
            stat = os.stat(full)
        except OSError:
            continue
        items.append((rel, int(stat.st_mtime), int(stat.st_size)))
    return tuple(items)


_INDEX_CACHE = {}


def build_index(repo_root, max_files=MAX_FILES, max_bytes=MAX_BYTES):
    """扫全仓 Java，建索引。超护栏就明说"没扫完"。"""
    fingerprint = _fingerprint(repo_root)
    cached = _INDEX_CACHE.get(repo_root)
    if cached and cached[0] == fingerprint:
        return cached[1]

    index = RepoIndex()
    total_bytes = 0
    for rel, full in _iter_java_files(repo_root):
        if index.scanned_files >= max_files:
            index.truncated = True
            index.reason = "仓库里的 Java 文件超过 %d 个，未全部展开" % max_files
            break
        content = _read_text(full)
        total_bytes += len(content)
        if total_bytes > max_bytes:
            index.truncated = True
            index.reason = "仓库 Java 代码总量超过 %d 字节，未全部展开" % max_bytes
            break
        index.add(rel, parse_java(rel, content))
        index.scanned_files += 1
    _INDEX_CACHE[repo_root] = (fingerprint, index)
    return index


def clear_cache():
    """清掉索引缓存。"""
    _INDEX_CACHE.clear()


def _changed_methods(repo_root, changed_files, index):
    """本次改动真正动到的方法（改动行落在方法体里）。"""
    from .scan import changed_lines
    changed = []
    for item in changed_files or []:
        rel_path = item.get("path") if isinstance(item, dict) else to_text(item)
        status = item.get("status") if isinstance(item, dict) else ""
        if not rel_path or not rel_path.lower().endswith(".java"):
            continue
        parsed = index.files.get(rel_path)
        if not parsed:
            continue
        if status == "added":
            lines = None  # 新文件：整个方法都是新的
        else:
            lines = changed_lines(repo_root, rel_path)
        for method in parsed["methods"]:
            if lines is None:
                changed.append((rel_path, method))
                continue
            for number in range(method["start"], method["end"] + 1):
                if number in lines:
                    changed.append((rel_path, method))
                    break
    return changed


def _label_of(index, rel_path, method):
    """方法的可读名字：``类.方法``。"""
    cls = method.get("class") or index.files.get(rel_path, {}).get("class") or ""
    if cls:
        return "%s.%s" % (cls, method["name"])
    return method["name"]


def analyze(repo_root, changed_files, max_depth=MAX_DEPTH):
    """找出"改动文件之外的、被调用链波及的入口"。

    返回 ``{"entries": [...], "changedMethods": [...], "stats": {...}}``。
    """
    result = {
        "entries": [],
        "changedMethods": [],
        "stats": {
            "scannedFiles": 0,
            "truncated": False,
            "reason": "",
            "maxDepth": max_depth,
        },
    }
    if not repo_root or not changed_files:
        return result

    index = build_index(repo_root)
    result["stats"]["scannedFiles"] = index.scanned_files
    result["stats"]["truncated"] = index.truncated
    result["stats"]["reason"] = index.reason

    changed = _changed_methods(repo_root, changed_files[:MAX_CHANGED_FILES], index)
    if not changed:
        return result
    result["changedMethods"] = [
        {"path": rel, "name": method["name"], "label": _label_of(index, rel, method),
         "line": method["line"]}
        for rel, method in changed
    ]

    # 直接受影响的入口（改动文件里声明的）不重复列
    direct = set()
    for rel, method in changed:
        direct.add((rel, method["name"]))

    # 反向追溯：改动方法 ← 谁调用了它 ← …
    # 队列里带上"从改动点到当前点的路径" —— 到时候直接倒过来就是完整链路，
    # 不用再回头拼 parent 指针（那样容易拼到别的分支上去）。
    found = {}            # (entry_rel, entry_method) → 链路信息
    frontier = []
    for rel, method in changed:
        origin = (rel, method["name"])
        frontier.append((rel, method["name"], 0, [origin]))
    visited = set()

    while frontier:
        rel_path, name, depth, path = frontier.pop(0)
        key = (rel_path, name)
        if key in visited:
            continue
        visited.add(key)
        if depth > max_depth:
            continue
        for caller_rel, caller, call_line in index.callers.get(name) or []:
            caller_key = (caller_rel, caller["name"])
            if caller_key in visited:
                continue
            entry = index.entry_methods.get(caller_key)
            if entry:
                chain_keys = path + [caller_key]
                # 路径是从改动点往上走的，报告要按"入口 → 改动处"读，反过来
                chain = [_label_of(index, item[0], {"name": item[1]})
                         for item in reversed(chain_keys)]
                record = found.get(caller_key)
                if record is None:
                    record = {
                        "kind": entry["kind"],
                        "kindLabel": entry["kindLabel"],
                        "method": entry["method"],
                        "annotationText": entry.get("annotationText") or entry["annotation"],
                        "target": entry.get("target") or "",
                        "path": entry["path"],
                        "line": entry["line"],
                        "chain": chain,
                        # 确定度：链上任一方法名在仓库里有多处定义 → 判「可能相关」
                        "confidence": _confidence(index, chain_keys),
                        "depth": depth + 1,
                    }
                    found[caller_key] = record
                    result["entries"].append(record)
                else:
                    # 同一条链更短 → 换一条更近的
                    if depth + 1 < record["depth"]:
                        record["chain"] = chain
                        record["depth"] = depth + 1
                        record["confidence"] = _confidence(index, chain_keys)
                continue
            if depth + 1 <= max_depth:
                frontier.append((caller_rel, caller["name"], depth + 1,
                                 path + [caller_key]))

    # 入口所在文件本身就是改动文件 → 属于"直接影响"，不重复
    result["entries"] = [item for item in result["entries"]
                         if (item["path"], item["method"]) not in direct]
    result["entries"].sort(key=lambda item: (item["depth"], item["path"], item["line"]))
    return result


def _confidence(index, chain_keys):
    """这条链有多可信？

    链上任一方法名在仓库里**不止一处定义**，静态扫就分不清调用的是哪一个
    → 判「可能相关」；整条链的名字都能唯一对上 → 判「确定」。
    """
    for _rel, name in chain_keys:
        if not index.unique_name(name):
            return "可能相关"
    return "确定"
