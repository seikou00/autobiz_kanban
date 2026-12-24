# -*- coding: utf-8 -*-
"""**修改影响分析** —— 从本次改动推出「哪些接口变了」「哪些页面受影响」。

**为什么要有它**：端到端测试最难的不是跑起来，是**知道该点哪里**。
后端改了一个导出接口，前端哪个页面、哪个菜单、哪个按钮会受影响 ——
这事静态看不出来，也不该由 agent 临场猜。这里把**能确定的部分**算出来，
落成一份候选清单：

    <FEATURE_DIR>/review/impact-analysis.json

脚本给的是**候选**（``source`` 写 ``auto``）—— 菜单路径与按钮要人 / agent
补全后改成 ``agent``。**宁可少列也不列错**：定位不到就写进 ``notes``，
不编页面。

**口径**：
- 后端接口：从本次改动的 ``.java`` / ``.kt`` 里抓类级 ``@RequestMapping``
  前缀 + 方法级映射，拼出完整路径；
- 前端页面：拿这些路径去前端仓库反查调用点（``src/api`` / ``src/views``），
  再从路由配置里找对应页面的 ``path``。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import time

STRING_TYPES = (str,)

# 落点文件名（相对 ``<FEATURE_DIR>/review/``）
IMPACT_NAME = "impact-analysis.json"

# ── 扫描口径 ───────────────────────────────────────────────────────────────
#
# **只看源码** —— 构建产物与依赖目录里同名文件一堆，扫进去全是噪声。
_SKIP_DIRS = set([
    ".git", "node_modules", "dist", "build", "out", "target", "coverage",
    ".idea", ".vscode", "__pycache__", ".output", ".nuxt", ".next",
])

# 前端源码文件
_FRONTEND_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".vue", ".mjs")
# 后端接口定义所在的文件
_BACKEND_EXTENSIONS = (".java", ".kt")

# **前端「页面组件」可能待在这些目录里** ——
#
# 以前只认 ``src/views``，但很多项目的渲染入口在 ``src/pages``
# （本次实测：``src/pages/MyHomePage/PageLayout/WorkTipsEvent/BankTips/helper.js``
# 才是真正渲染话术的地方）。只认 ``src/views`` → 定位不到页面 → 报告说
# 「没有可定位的页面」，人只能自己 grep 反查。
_FRONTEND_PAGE_DIRS = (
    "src/views/", "src/view/", "src/pages/", "src/page/",
    "app/views/", "app/pages/", "src/components/", "src/component/",
)

# **路由/配置文件不算「调用了接口」** ——
# 路由表里写着 ``path: "/staff/list"``，那是**页面路径**，不是接口调用；
# 扫进去会凭空多一条「找不到对应页面」的噪音，还容易把人带偏。
_ROUTE_FILE_PREFIXES = ("src/router/", "src/routes/", "router/", "routes/")
_ROUTE_FILE_SUFFIXES = (".config.js", ".config.ts", ".config.mjs")


# ── 小工具 ───────────────────────────────────────────────────────────────


def _read_text(path):
    """读文本（UTF-8，失败返回空串）。"""
    try:
        handle = io.open(path, encoding="utf-8", errors="replace")
    except Exception:
        return ""
    try:
        return handle.read()
    except Exception:
        return ""
    finally:
        handle.close()


def _is_dir(path):
    """``os.path.isdir`` 的安全版。"""
    if not path:
        return False
    try:
        return os.path.isdir(path)
    except Exception:
        return False


def _posix(path):
    """统一成正斜杠。"""
    if not path:
        return ""
    return path.replace("\\", "/")


def _rel_files(repo_root, extensions=None):
    """仓库里的文件（相对路径，正斜杠）—— 跳过依赖与构建目录。"""
    results = []
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS]
        for name in files:
            if extensions and not name.lower().endswith(extensions):
                continue
            absolute = os.path.join(root, name)
            relative = _posix(os.path.relpath(absolute, repo_root))
            results.append(relative)
    results.sort()
    return results


def _split_args(args):
    """按顶层逗号切开注解参数（引号内、括号内的逗号不算）。"""
    parts = []
    depth = 0
    quote = ""
    current = []
    for char in args:
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in ('"', "'"):
            quote = char
            current.append(char)
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    if current:
        parts.append("".join(current))
    return parts


def _split_kv(part):
    """``"value = \"/x\""`` → ``("value", "\"/x\"")``；没有 ``=`` → ``("", part)``。"""
    depth = 0
    quote = ""
    for index, char in enumerate(part):
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in ('"', "'"):
            quote = char
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "=" and depth == 0:
            return part[:index].strip(), part[index + 1:].strip()
    return "", part.strip()


def _unquote(value):
    """去掉引号；不是字符串字面量就返回空串。"""
    if not value:
        return ""
    value = value.strip()
    if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
        return value[1:-1]
    return ""


def _annotation_args(text, name_end):
    """注解名之后的参数文本（括号内）。

    ``name_end`` 是注解名结束的位置；没有括号（``@GetMapping``）返回空串。
    """
    index = name_end
    while index < len(text) and text[index] in " \t\r\n":
        index += 1
    if index >= len(text) or text[index] != "(":
        return ""
    depth = 0
    start = index + 1
    while index < len(text):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start:index]
        index += 1
    return text[start:]


def _parse_annotation_args(args):
    """注解参数 → ``({"value": "\"/x\""}, ["裸字符串", ...])``。"""
    pairs = {}
    bare = []
    for part in _split_args(args):
        key, value = _split_kv(part)
        if key:
            pairs[key.lower()] = value
        else:
            text = part.strip()
            if text:
                bare.append(text)
    return pairs, bare


# ── 后端：抽接口 ──────────────────────────────────────────────────────────

# 类声明（Java / Kotlin 通用形状）
_CLASS_DECL = re.compile(
    r'(?m)^[ \t]*(?:(?:public|private|protected|abstract|final|static|open|'
    r'internal|sealed|data|open|abstract|annotation)[ \t]+)*class[ \t]+'
    r'[A-Za-z_$]')
# 方法级映射注解
_METHOD_MAPPING = re.compile(r'@(Get|Post|Put|Delete|Patch)Mapping')
# 类级 / 方法级的 ``@RequestMapping``
_REQUEST_MAPPING = re.compile(r'@RequestMapping')
# ``method = RequestMethod.POST``
_REQUEST_METHOD = re.compile(r'RequestMethod[ \t]*\.[ \t]*([A-Za-z]+)')

_METHOD_BY_ANNOTATION = {
    "Get": "GET",
    "Post": "POST",
    "Put": "PUT",
    "Delete": "DELETE",
    "Patch": "PATCH",
}


def _line_of(text, index):
    """1 基行号。"""
    if index < 0:
        return 0
    return text.count("\n", 0, index) + 1


def _path_from_args(pairs, bare):
    """从注解参数里取路径（``value`` / ``path`` / 裸字符串）。"""
    for key in ("value", "path"):
        raw = pairs.get(key)
        if raw is None:
            continue
        text = _unquote(raw)
        if text:
            return text
    for item in bare:
        text = _unquote(item)
        if text:
            return text
    return ""


def _join_path(prefix, path):
    """类级前缀 + 方法级路径 → 完整路径（``/staff`` + ``/export`` → ``/staff/export``）。"""
    parts = []
    for piece in (prefix, path):
        piece = (piece or "").strip().strip("/")
        if piece:
            parts.append(piece)
    if not parts:
        return ""
    return "/" + "/".join(parts)


def _class_prefix(content, class_start):
    """类级 ``@RequestMapping`` 的前缀路径。

    取类声明之前**最近的一个** ``@RequestMapping`` —— 那就是标在类上的。
    """
    search_from = 0
    prefix = ""
    while True:
        index = content.find("@RequestMapping", search_from)
        if index < 0 or index >= class_start:
            break
        after = index + len("@RequestMapping")
        if after < len(content) and (content[after].isalpha() or content[after] == "_"):
            search_from = after
            continue  # 不是 ``@RequestMapping`` 本身（是别的名字）
        args = _annotation_args(content, after)
        pairs, bare = _parse_annotation_args(args)
        prefix = _path_from_args(pairs, bare)
        search_from = after
    return prefix


def _method_apis(content, start, end, prefix):
    """一个类体里的方法级映射 → ``[{"method", "path", "line"}]``。"""
    results = []
    region = content[start:end]
    offset = start
    for match in _METHOD_MAPPING.finditer(region):
        name = match.group(1)
        args = _annotation_args(region, match.end())
        pairs, bare = _parse_annotation_args(args)
        path = _path_from_args(pairs, bare)
        full = _join_path(prefix, path)
        if not full:
            continue
        results.append({
            "method": _METHOD_BY_ANNOTATION.get(name, "GET"),
            "path": full,
            "line": _line_of(content, offset + match.start()),
        })
    for match in _REQUEST_MAPPING.finditer(region):
        args = _annotation_args(region, match.end())
        pairs, bare = _parse_annotation_args(args)
        method_raw = pairs.get("method") or ""
        method_match = _REQUEST_METHOD.search(method_raw)
        if not method_match:
            # 方法级 ``@RequestMapping`` 没写 method —— 映射到所有方法，
            # **没法落成单一 method**，不猜（不编）。
            continue
        method = method_match.group(1).upper()
        if method not in ("GET", "POST", "PUT", "DELETE", "PATCH"):
            continue
        path = _path_from_args(pairs, bare)
        full = _join_path(prefix, path)
        if not full:
            continue
        results.append({
            "method": method,
            "path": full,
            "line": _line_of(content, offset + match.start()),
        })
    return results


def extract_apis_from_source(content):
    """从一份 Java / Kotlin 源码里抽出接口 → ``[{"method", "path", "line"}]``。

    **拿不准就不给** —— 抽不出就是抽不出，不补默认方法、不补默认路径。
    """
    if not content:
        return []
    classes = [(match.start(), match.end()) for match in _CLASS_DECL.finditer(content)]
    results = []
    if not classes:
        # 没有类声明 —— 当成整个文件都是类体扫一遍。
        results.extend(_method_apis(content, 0, len(content), ""))
        return results
    for index, (_start, end) in enumerate(classes):
        stop = classes[index + 1][0] if index + 1 < len(classes) else len(content)
        prefix = _class_prefix(content, _start)
        results.extend(_method_apis(content, end, stop, prefix))
    return results


def find_changed_apis(repo_root, changed_files):
    """改动文件里的接口 → ``[{"method", "path", "file", "line"}]``。

    ``file`` 是相对仓库根的路径（正斜杠）。
    """
    results = []
    seen = set()
    for rel_path in (changed_files or []):
        rel_path = _posix(rel_path)
        if not rel_path.lower().endswith(_BACKEND_EXTENSIONS):
            continue
        absolute = os.path.join(repo_root, rel_path.replace("/", os.sep))
        content = _read_text(absolute)
        if not content:
            continue
        for item in extract_apis_from_source(content):
            key = (item["method"], item["path"], rel_path)
            if key in seen:
                continue
            seen.add(key)
            results.append({
                "method": item["method"],
                "path": item["path"],
                "file": rel_path,
                "line": item["line"],
            })
    return results


def _merge_apis(primary, extra):
    """合并直接接口与反查接口，按方法 + 路径 + 文件去重，保留直接命中。"""
    merged = []
    seen = set()
    for item in list(primary or []) + list(extra or []):
        if not isinstance(item, dict):
            continue
        key = (item.get("method"), item.get("path"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def find_apis_via_callgraph(repo_root, changed_files):
    """**改动在 service 层** → 反查受影响的入口接口。

    ## 为什么

    改动常常不在入口上 —— 改的是 ``service/`` 层（**没有方法级映射注解**），
    ``find_changed_apis`` 抽出来是 0 个接口 → 报告说「后端没抽到接口」，
    前端也就定位不到页面。

    仓库里已经有 :mod:`board_core.review.callgraph` 能反向追「谁调用了
    改动的这个方法」→ 一直追到 HTTP 入口。**把入口文件再抽一次接口**，
    就得到「这次改动波及的接口」。

    ## 口径（**不冒充确定**）

    - 静态近似：按方法名匹配，**没有类型解析**；
    - 反射 / 动态代理 / 配置式路由**认不出来**；
    - callgraph 自己给两档确定度（「确定」/「可能相关」）→ 一起带出来。

    返回 ``(接口列表, 说明列表)``。
    """
    from . import callgraph

    notes = []
    try:
        result = callgraph.analyze(repo_root, list(changed_files or []))
    except Exception as error:
        return [], [u"调用链反查失败：%s" % error]
    stats = result.get("stats") or {}
    if stats.get("truncated"):
        notes.append(u"调用链反查**没扫全**（%s）—— 受影响入口可能不全"
                     % (stats.get("reason") or u"仓库太大"))
    entries = [item for item in (result.get("entries") or [])
               if isinstance(item, dict)]
    if not entries:
        return [], notes
    apis = []
    skipped = []
    seen = set()
    for entry in entries:
        rel_path = _posix(entry.get("path") or "")
        if not rel_path:
            continue
        absolute = os.path.join(repo_root, rel_path.replace("/", os.sep))
        content = _read_text(absolute)
        if not content:
            continue
        found = extract_apis_from_source(content)
        if not found:
            # **反查到了入口，但源码里抽不出接口** —— 常见于方法级
            # ``@RequestMapping`` 没写 ``method``（插件不猜 HTTP 方法）。
            # **说清楚**，别让读的人以为「反查没跑」。
            skipped.append(rel_path)
            continue
        for item in found:
            key = (item["method"], item["path"], rel_path)
            if key in seen:
                continue
            seen.add(key)
            apis.append({
                "method": item["method"],
                "path": item["path"],
                "file": rel_path,
                "line": item["line"],
                # **来源与确定度** —— 让读的人知道这是反查出来的、不是直接命中。
                "source": "callgraph",
                "confidence": entry.get("confidence") or u"可能相关",
                "chain": entry.get("chain") or [],
            })
    if apis:
        notes.append(u"**沿调用链反查**到 %d 个受影响接口"
                     u"（静态近似、无类型解析；反射 / 动态代理 / 配置式路由认不出来）"
                     % len(apis))
    if skipped:
        notes.append(u"反查到了 %d 个入口，但源码里**抽不出接口**（%s）—— "
                     u"多半是方法级 ``@RequestMapping`` 没写 ``method``"
                     u"（插件不猜 HTTP 方法）；要接口清单请直接看该入口类"
                     % (len(skipped), u"、".join(sorted(set(skipped)))))
    return apis, notes


def find_apis_via_type_reference(repo_root, changed_files):
    """**按类型引用反查入口** —— 调用链认不出来时的确定性兜底。

    ## 为什么还要这一条

    :func:`board_core.review.callgraph` 走的是**方法名**匹配 + 深度上限，
    认不出的场景很常见：中间层用反射 / 泛型 / 工厂拿到的实例、
    改动落在 ``@Component`` 话术类上、或者链路超过深度上限。

    第二条走的是**类型引用**：改动的类叫什么名字 → 全仓哪些文件引用了
    这个类名 → 那些文件里有没有 HTTP 入口。**纯文本检索，不做类型解析**，
    但口径明确、不会漏掉「Controller 注入 service 调 service」这种常规链路。

    返回 ``(接口列表, 说明列表)``。
    """
    notes = []
    if not repo_root or not changed_files:
        return [], notes

    # 改动的类名（文件名去掉扩展名）+ 文件里声明的类名
    class_names = set()
    for rel_path in changed_files:
        rel_path = _posix(rel_path)
        if not rel_path.lower().endswith(_BACKEND_EXTENSIONS):
            continue
        base = rel_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if base:
            class_names.add(base)
        content = _read_text(os.path.join(repo_root,
                                          rel_path.replace("/", os.sep)))
        for match in _CLASS_DECL.finditer(content or ""):
            name = match.group(0)
            name = name.split()[-1]
            if name:
                class_names.add(name)
    class_names = set(item for item in class_names if len(item) > 3)
    if not class_names:
        return [], notes

    apis = []
    seen = set()
    referenced = []
    for rel_path in _rel_files(repo_root, _BACKEND_EXTENSIONS):
        if rel_path in changed_files:
            continue
        content = _read_text(os.path.join(repo_root,
                                          rel_path.replace("/", os.sep)))
        if not content:
            continue
        hit = [name for name in class_names if name in content]
        if not hit:
            continue
        referenced.append(rel_path)
        found = extract_apis_from_source(content)
        if not found:
            continue
        for item in found:
            key = (item["method"], item["path"], rel_path)
            if key in seen:
                continue
            seen.add(key)
            apis.append({
                "method": item["method"],
                "path": item["path"],
                "file": rel_path,
                "line": item["line"],
                "source": "type-reference",
                "confidence": u"类型引用匹配",
                "chain": [u"%s → %s" % (u"、".join(sorted(hit)), rel_path)],
            })
    if apis:
        notes.append(u"调用链反查没认出入口 → **按类型引用反查**到 %d 个受影响接口"
                     u"（改动的类名 %s 被这些文件引用；纯文本匹配，无类型解析）"
                     % (len(apis), u"、".join(sorted(class_names)[:5])))
    elif referenced:
        notes.append(u"按类型引用反查找到 %d 个引用了改动类的文件，"
                     u"但**它们里没有 HTTP 入口**（多半是 service 层）—— "
                     u"接口清单要人工反查" % len(referenced))
    else:
        notes.append(u"按类型引用反查也没找到引用改动类的文件 —— "
                     u"接口清单要人工反查")
    return apis, notes


# ── 前端：反查调用点 ───────────────────────────────────────────────────────

# 字符串字面量（单双引号 / 模板串）
_STRING_LITERAL = re.compile(r'["\']([^"\'\n]*)["\']')
_TEMPLATE_LITERAL = re.compile(r'`([^`\n]*)`')
# 标识符
_IDENTIFIER = re.compile(r'[A-Za-z_$][A-Za-z0-9_$]*')

# **太常见的词不做宽松匹配** —— 全仓库搜 ``export`` 会命中一切。
_LOOSE_STOPWORDS = set([
    "index", "list", "page", "detail", "data", "info", "query", "search",
    "export", "import", "update", "delete", "save", "create", "edit", "view",
    "add", "remove", "name", "type", "code", "file", "files", "item", "items",
    "order", "orders", "user", "users", "detail", "total", "count", "status",
])


def _string_literals(content):
    """文件里的所有字符串字面量。"""
    values = []
    for match in _STRING_LITERAL.finditer(content):
        values.append(match.group(1))
    for match in _TEMPLATE_LITERAL.finditer(content):
        values.append(match.group(1))
    return values


def _loose_segment_hit(content, segment):
    """宽松匹配：标识符里含最后一段路径（``exportStaff`` 命中 ``export``）。"""
    if not segment or len(segment) < 4:
        return False
    if segment.lower() in _LOOSE_STOPWORDS:
        return False
    for match in _IDENTIFIER.finditer(content):
        token = match.group(0)
        start = 0
        while True:
            index = token.find(segment, start)
            if index < 0:
                break
            before = token[index - 1] if index > 0 else ""
            after = token[index + len(segment)] if index + len(segment) < len(token) else ""
            # 驼峰边界：两侧不同时是小写字母就算命中。
            if not (before.islower() and after.islower()):
                return True
            start = index + 1
    return False


def _is_route_file(rel_path):
    """这是路由/配置文件吗（页面路径写在里头，不算调用接口）。"""
    text = _posix(rel_path)
    for prefix in _ROUTE_FILE_PREFIXES:
        if text.startswith(prefix):
            return True
    for suffix in _ROUTE_FILE_SUFFIXES:
        if text.endswith(suffix):
            return True
    return False


def find_api_usages(repo_root, api_paths, contents=None):
    """前端哪些文件调用了这些接口。

    返回 ``{相对路径: [{"api": "...", "how": "..."}]}``。

    匹配口径（从严到松）：
    1. 路径全写（带前导斜杠）出现在字符串字面量里；
    2. 路径不带前导斜杠出现在字符串字面量里；
    3. 最后一个路径段作为函数名线索（标识符里含它）。
    """
    if contents is None:
        contents = {}
    files = _rel_files(repo_root, _FRONTEND_EXTENSIONS)
    usages = {}
    for api in (api_paths or []):
        api = _posix(api)
        if not api:
            continue
        with_slash = api if api.startswith("/") else "/" + api
        without_slash = with_slash[1:]
        segment = with_slash.rstrip("/").rsplit("/", 1)[-1]
        for rel_path in files:
            if _is_route_file(rel_path):
                continue
            # **config/ 下的文件不是「接口调用点」** —— 路由配置里写着
            # ``import("@/views/analysis/report")``、代理配置里写着
            # ``'/focusone'``，宽松匹配会把它们误判成「调用了这个接口」。
            if _is_config_file(rel_path):
                continue
            if rel_path not in contents:
                contents[rel_path] = _read_text(
                    os.path.join(repo_root, rel_path.replace("/", os.sep)))
            content = contents[rel_path]
            if not content:
                continue
            how = ""
            literals = _string_literals(content)
            if any(with_slash in value for value in literals):
                how = "字符串里出现完整路径 %s" % with_slash
            elif without_slash and any(without_slash in value for value in literals):
                how = "字符串里出现路径 %s（无前导斜杠）" % without_slash
            elif _loose_segment_hit(content, segment):
                how = "宽松匹配：标识符含 %s（函数名线索，未确证）" % segment
            if how:
                bucket = usages.setdefault(rel_path, [])
                bucket.append({"api": api, "how": how})
    return usages


def _import_specifiers(rel_path):
    """一个模块可能被 import 的几种写法。"""
    stem = rel_path.rsplit(".", 1)[0]
    variants = [stem]
    if stem.startswith("src/"):
        variants.append(stem[4:])
    if stem.startswith("src/"):
        variants.append("/" + stem[4:])
    return variants


def find_importers(repo_root, target_rel, contents=None):
    """哪些文件 import 了这个模块。"""
    if contents is None:
        contents = {}
    variants = _import_specifiers(target_rel)
    files = _rel_files(repo_root, _FRONTEND_EXTENSIONS)
    hits = []
    for rel_path in files:
        if rel_path == target_rel:
            continue
        if rel_path not in contents:
            contents[rel_path] = _read_text(
                os.path.join(repo_root, rel_path.replace("/", os.sep)))
        content = contents[rel_path]
        if not content:
            continue
        for line in content.splitlines():
            if "import" not in line and "require" not in line:
                continue
            for variant in variants:
                if variant and variant in line:
                    hits.append(rel_path)
                    break
            else:
                continue
            break
    return hits


# ── 前端：路由配置 ─────────────────────────────────────────────────────────

_ROUTES_ARRAY = re.compile(r'routes[ \t\r\n]*[:=][ \t\r\n]*\[')
_ROUTE_PATH = re.compile(r'path[ \t\r\n]*:[ \t\r\n]*["\']([^"\'\n]*)["\']')
_ROUTE_NAME = re.compile(r'name[ \t\r\n]*:[ \t\r\n]*["\']([^"\'\n]*)["\']')
_ROUTE_TITLE = re.compile(r'title[ \t\r\n]*:[ \t\r\n]*["\']([^"\'\n]*)["\']')
_IMPORT_CALL = re.compile(r'import[ \t\r\n]*\([ \t\r\n]*["\']([^"\'\n]+)["\']')
_COMPONENT_KEY = re.compile(r'component[ \t\r\n]*:')


def _route_files(repo_root, contents=None):
    """可能是路由配置的文件。"""
    if contents is None:
        contents = {}
    candidates = []
    for rel_path in _rel_files(repo_root, _FRONTEND_EXTENSIONS):
        if rel_path.startswith("src/router/") or "/router/" in rel_path:
            candidates.append(rel_path)
            continue
        if rel_path not in contents:
            contents[rel_path] = _read_text(
                os.path.join(repo_root, rel_path.replace("/", os.sep)))
        if _ROUTES_ARRAY.search(contents[rel_path] or ""):
            candidates.append(rel_path)
    return candidates


def _brace_blocks(text):
    """``{...}`` 块 → ``[(起始, 结束)]``。"""
    blocks = []
    stack = []
    for index, char in enumerate(text):
        if char == "{":
            stack.append(index)
        elif char == "}" and stack:
            blocks.append((stack.pop(), index))
    blocks.sort()
    return blocks


def _direct_content(text, blocks, index):
    """把嵌套子块挖掉 —— 只看本层自己的字段。"""
    start, end = blocks[index]
    children = []
    for other in range(len(blocks)):
        if other == index:
            continue
        child_start, child_end = blocks[other]
        if child_start > start and child_end < end:
            children.append((child_start, child_end))
    if not children:
        return text[start:end]
    pieces = []
    cursor = start
    for child_start, child_end in children:
        pieces.append(text[cursor:child_start])
        cursor = child_end
    pieces.append(text[cursor:end])
    return "".join(pieces)


def _parent_map(blocks):
    parents = []
    for index in range(len(blocks)):
        start, end = blocks[index]
        parent = None
        for other in range(len(blocks)):
            if other == index:
                continue
            other_start, other_end = blocks[other]
            if other_start < start and end < other_end:
                if parent is None or other_start > blocks[parent][0]:
                    parent = other
        parents.append(parent)
    return parents


def _normalize_component(value, route_rel):
    """路由里的组件写法 → 仓库相对路径。"""
    value = (value or "").strip()
    if not value:
        return ""
    value = value.replace("\\", "/")
    if value.startswith("@/"):
        return "src/" + value[2:]
    if value.startswith("/"):
        value = value[1:]
    if value.startswith("./") or value.startswith("../"):
        base = os.path.dirname(route_rel)
        return _posix(os.path.normpath(os.path.join(base, value)))
    if value.startswith("src/"):
        return value
    return "src/" + value


def parse_route_entries(content, route_rel):
    """路由文件 → ``[{"path", "component", "name", "title", "line"}]``。

    **只认写明的**：路径写不出来、组件指不到文件，就不收。
    """
    if not content:
        return []
    blocks = _brace_blocks(content)
    parents = _parent_map(blocks)
    entries = []
    for index in range(len(blocks)):
        own = _direct_content(content, blocks, index)
        path_match = _ROUTE_PATH.search(own)
        component_match = _COMPONENT_KEY.search(own)
        if not path_match and not component_match:
            continue
        path = path_match.group(1) if path_match else ""
        component = ""
        if component_match:
            tail = own[component_match.end():]
            import_match = _IMPORT_CALL.search(tail)
            if import_match:
                component = _normalize_component(import_match.group(1), route_rel)
            else:
                literal = _STRING_LITERAL.search(tail)
                if literal:
                    candidate = literal.group(1)
                    if candidate.endswith((".vue", ".jsx", ".tsx")):
                        component = _normalize_component(candidate, route_rel)
        if not path and not component:
            continue
        full_path = path
        if path and not path.startswith("/"):
            # 子路由（``children``）的相对路径 → 接上父路径
            parent = parents[index]
            while parent is not None:
                parent_own = _direct_content(content, blocks, parent)
                parent_match = _ROUTE_PATH.search(parent_own)
                if parent_match:
                    parent_path = parent_match.group(1)
                    if parent_path.startswith("/"):
                        full_path = parent_path.rstrip("/") + "/" + path
                    break
                parent = parents[parent]
        name_match = _ROUTE_NAME.search(own)
        # **title 在 ``meta: { title: ... }`` 里 —— 那是嵌套块**，
        # 挖掉子块就看不见了。所以组件指向具体页面时，在**整块**里找。
        title_text = own
        if component:
            title_text = content[blocks[index][0]:blocks[index][1]]
        title_match = _ROUTE_TITLE.search(title_text)
        entries.append({
            "path": full_path,
            "component": component,
            "name": name_match.group(1) if name_match else "",
            "title": title_match.group(1) if title_match else "",
            "line": _line_of(content, blocks[index][0]),
        })
    return entries


def build_route_index(repo_root, contents=None):
    """路由表 → ``{"byComponent": {...}, "byName": {...}, "files": [...]}``。"""
    if contents is None:
        contents = {}
    by_component = {}
    by_name = {}
    files = []
    for rel_path in _route_files(repo_root, contents):
        if rel_path not in contents:
            contents[rel_path] = _read_text(
                os.path.join(repo_root, rel_path.replace("/", os.sep)))
        content = contents[rel_path]
        entries = parse_route_entries(content, rel_path)
        if not entries:
            continue
        files.append(rel_path)
        for entry in entries:
            entry = dict(entry)
            entry["file"] = rel_path
            component = entry.get("component") or ""
            if component and component not in by_component:
                by_component[component] = entry
            name = entry.get("name") or ""
            if name and name not in by_name:
                by_name[name] = entry
    return {"byComponent": by_component, "byName": by_name, "files": files}


def lookup_route(route_index, page_rel):
    """页面文件 → 路由条目（按组件路径精确匹配，其次按文件名唯一匹配）。"""
    entry = route_index["byComponent"].get(page_rel)
    if entry:
        return entry, "组件路径匹配"
    base = page_rel.rsplit("/", 1)[-1]
    matches = []
    for component, item in route_index["byComponent"].items():
        if component.rsplit("/", 1)[-1] == base:
            matches.append(item)
    if len(matches) == 1:
        return matches[0], "按文件名匹配（唯一）"
    return None, ""


def _menu_config_files(repo_root):
    """可能是菜单配置的文件（名字带 menu，或在 ``src/layout`` 下）。"""
    candidates = []
    for rel_path in _rel_files(repo_root):
        lower = rel_path.lower()
        base = lower.rsplit("/", 1)[-1]
        if "menu" in base and lower.endswith((".json", ".js", ".ts")):
            candidates.append(rel_path)
        elif "/layout/" in lower and lower.endswith((".js", ".ts", ".vue")):
            candidates.append(rel_path)
    return candidates


def _menu_hint(repo_root, route_entry, contents=None, candidates=None):
    """菜单候选 —— 从菜单配置里找找看，找不到就空着（**不编**）。"""
    if not route_entry:
        return ""
    path = route_entry.get("path") or ""
    if not path:
        return ""
    if contents is None:
        contents = {}
    if candidates is None:
        candidates = _menu_config_files(repo_root)
    for rel_path in candidates:
        if rel_path not in contents:
            contents[rel_path] = _read_text(
                os.path.join(repo_root, rel_path.replace("/", os.sep)))
        content = contents[rel_path] or ""
        if path in content:
            title = route_entry.get("title") or ""
            return "%s（取自 %s）" % (title or path, rel_path)
    title = route_entry.get("title") or ""
    if title:
        return "%s（取自路由 meta.title，菜单层级需人确认）" % title
    return ""


# ── 前端：角色可达性（分行 / 总行） ─────────────────────────────────────
#
# **很多页面按机构类型渲染不同内容** —— 本次实测：
# 工作面板的查询表单只在 ``userInfo.curOrgType === 'all'`` 时才渲染，
# 用分行账号打开是「暂无数据」。**用哪个角色打开是选页面的前提**，
# 认不出角色就等于把两轮探索都花在错的角色上。
_ROLE_PATTERNS = (
    ("curOrgType", u"按 curOrgType 分支渲染（总行 / 分行看到的界面不同）"),
    ("isHead", u"按 isHead 分支渲染（总行 / 分行看到的界面不同）"),
    ("orgType", u"按 orgType 分支渲染（机构类型不同看到的界面不同）"),
    ("headOffice", u"按 headOffice 分支渲染（总行专属内容）"),
    ("branchOffice", u"按 branchOffice 分支渲染（分行专属内容）"),
)


def _role_hints(repo_root, page_rel, contents=None):
    """这个页面的**角色可达性**线索 → ``[描述, …]``。

    **只给线索，不下结论** —— 到底用哪个账号能打开，要人确认。
    """
    if contents is None:
        contents = {}
    if page_rel not in contents:
        contents[page_rel] = _read_text(
            os.path.join(repo_root, page_rel.replace("/", os.sep)))
    content = contents.get(page_rel) or ""
    if not content:
        return []
    hints = []
    for token, description in _ROLE_PATTERNS:
        if token in content:
            hints.append(u"%s（源码含 %s）" % (description, token))
    return hints


# ── 前端：改动文件 → 候选页面 ─────────────────────────────────────────────


def _page_candidates_from_file(repo_root, rel_path, contents, depth=0):
    """一个非页面文件 → 它牵连到的页面文件列表。

    **页面组件的目录不只 ``src/views``** —— 见 ``_FRONTEND_PAGE_DIRS``。
    以前只认 ``src/views/``，本项目（``src/pages/...``）就定位不到页面。
    """
    pages = []
    for importer in find_importers(repo_root, rel_path, contents):
        if importer.startswith(_FRONTEND_PAGE_DIRS):
            pages.append(importer)
        elif depth < 3:
            pages.extend(_page_candidates_from_file(repo_root, importer, contents, depth + 1))
    return pages


def _api_paths_in_file(content, api_paths):
    """这个文件里写死了哪些（本次改动的）接口。"""
    if not content:
        return []
    literals = _string_literals(content)
    hits = []
    for api in (api_paths or []):
        with_slash = api if api.startswith("/") else "/" + api
        without_slash = with_slash[1:]
        for literal in literals:
            if with_slash in literal or (without_slash and without_slash in literal):
                if api not in hits:
                    hits.append(api)
                break
    return hits


def _is_config_file(rel_path):
    """是不是「配置目录」下的文件（``config/`` / ``src/config/``）。"""
    text = _posix(rel_path).lower()
    return text.startswith(("config/", "src/config/")) or "/config/" in text


def _is_proxy_config(rel_path):
    """是不是代理配置（``proxy.ts`` / ``proxy.conf.js`` …）。"""
    base = _posix(rel_path).lower().rsplit("/", 1)[-1]
    return "proxy" in base


def _proxy_prefixes(content):
    """代理配置里被转发的**路径前缀** → ``["/focusone", "/api", …]``。

    认的是「引号包起来、以 ``/`` 开头」的字面量 —— 那是代理规则的键。
    认不出就返回空列表（**不硬凑**）。

    **写法放宽**：键后面不一定紧跟冒号（``'/focusone': {…}`` 与
    ``'/focusone' {…}`` 都见过），所以只要引号里是以 ``/`` 开头的
    路径就收 —— **代理配置里以 ``/`` 开头的字面量几乎必然是转发前缀**。
    """
    import re
    prefixes = []
    for match in re.finditer(r"['\"](/[^'\"\s]*)['\"]", content or ""):
        value = match.group(1)
        # **排除 URL** —— ``'http://…'`` 不是路径前缀（不以 / 开头，天然排除）。
        if value and value not in prefixes:
            prefixes.append(value)
    return prefixes


def implementation_scope(feature_dir):
    """feature 目录 → 本轮实现范围（``backend_only`` / ``frontend_only`` /
    ``full_stack``）。

    事实源是 feature 目录下的 ``IMPLEMENTATION_SCOPE.json``
    （由 ``hooks/implementation_scope.py`` 写）。读不到 → ``full_stack``
    （旧行为，不收窄）。
    """
    if not feature_dir:
        return "full_stack"
    path = os.path.join(feature_dir, "IMPLEMENTATION_SCOPE.json")
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (IOError, OSError, ValueError):
        return "full_stack"
    if not isinstance(payload, dict):
        return "full_stack"
    value = payload.get("implementationScope")
    if isinstance(value, STRING_TYPES) and value.strip():
        return value.strip()
    return "full_stack"


#: **前端「改动文件」多到这个数，就当成整棵树被算成改动**。
#:
#: 实测踩过：前端目录没纳入 git 跟踪（挂在一个父仓下），
#: ``git status --untracked-files=all`` 把**整棵前端树**列成改动文件，
#: 于是每个页面目录下的文件都变成一条候选页 —— 283 条噪声，
#: 每条因缺 ``menu`` 被判错，人工要收敛好几轮。
_BOGUS_FRONTEND_CHANGES = 50


def analyze_frontend(repo_root, changed_files, api_paths, contents=None,
                     scope="full_stack"):
    """前端改动 + 后端接口 → ``(候选页面列表, 说明列表)``。

    候选页面：``[{"page", "menu", "buttons", "apis", "routeFile",
    "source", "note"}]``。

    ``scope`` —— 本轮实现范围。``backend_only`` 时**不把前端文件当成本次改动**
    （本次根本没改前端），候选页面只来自「后端接口 → 前端调用点」。
    """
    notes = []
    if contents is None:
        contents = {}
    pages = {}
    route_index = build_route_index(repo_root, contents)

    def _touch(page_rel, api, reason, direct=False):
        if not page_rel:
            return
        item = pages.setdefault(page_rel, {"apis": [], "reasons": [],
                                          "direct": False})
        if api and api not in item["apis"]:
            item["apis"].append(api)
        if reason and reason not in item["reasons"]:
            item["reasons"].append(reason)
        if direct:
            item["direct"] = True

    # ① 后端接口 → 前端调用点 → 页面
    usages = find_api_usages(repo_root, api_paths, contents)
    for rel_path in sorted(usages.keys()):
        for usage in usages[rel_path]:
            api = usage["api"]
            how = usage["how"]
            if rel_path.startswith(_FRONTEND_PAGE_DIRS):
                _touch(rel_path, api, "%s 里调用了 %s（%s）" % (rel_path, api, how))
                continue
            found = _page_candidates_from_file(repo_root, rel_path, contents)
            if found:
                for page_rel in found:
                    _touch(page_rel, api,
                           "%s 调用了 %s（%s）" % (rel_path, api, how))
            else:
                notes.append("找到 %s 调用了 %s，但定位不到对应页面"
                             "（%s 不在已知的页面目录下，也没找到引用它的页面）"
                             % (rel_path, api, rel_path))

    # ② 前端本次改动 → 页面
    #
    # **两个前提要先成立**，否则这里会产出几百条噪声：
    # 1. 本轮实现范围不是 ``backend_only`` —— backend_only 时前端文件
    #    本来就不是本次改动，不能据此列候选页面；
    # 2. 改动文件数不是「整棵树」—— 前端目录没纳入 git 跟踪时，
    #    ``git status --untracked-files=all`` 会把每个文件都算成改动。
    frontend_changes = list(changed_files or [])
    use_frontend_changes = True
    if scope == "backend_only":
        use_frontend_changes = False
        notes.append(
            u"本轮实现范围是 backend_only —— 前端文件不算本次改动，"
            u"候选页面只按「后端接口 → 前端调用点」定位"
            u"（前端有改动要测，另开一轮 frontend_only）。")
    if len(frontend_changes) > _BOGUS_FRONTEND_CHANGES:
        use_frontend_changes = False
        notes.append(
            u"前端有 %d 个「改动文件」—— 多半是前端目录没纳入 git 跟踪，"
            u"整棵树被算成未跟踪文件（实测踩过：283 条候选页面全是这么来的）。"
            u"这批文件不作为本次改动的证据；要按真实改动定位，"
            u"把前端仓库纳入 git 或在 test-scope.json 里只留真实改动。"
            % len(frontend_changes))
    for rel_path in (frontend_changes if use_frontend_changes else []):
        rel_path = _posix(rel_path)
        if rel_path.startswith(_FRONTEND_PAGE_DIRS):
            _touch(rel_path, "", "前端本次改动了这个页面组件", direct=True)
            continue
        if rel_path.startswith("src/api/"):
            content = contents.get(rel_path)
            if content is None:
                content = _read_text(
                    os.path.join(repo_root, rel_path.replace("/", os.sep)))
                contents[rel_path] = content
            defined = _api_paths_in_file(content, api_paths)
            found = _page_candidates_from_file(repo_root, rel_path, contents)
            if found:
                for page_rel in found:
                    for api in defined:
                        _touch(page_rel, api,
                               "前端本次改动了 %s（其中定义了 %s）"
                               % (rel_path, api), direct=True)
                    if not defined:
                        _touch(page_rel, "",
                               "前端本次改动了 %s" % rel_path, direct=True)
            else:
                notes.append("前端本次改动了 %s，但定位不到引用它的页面" % rel_path)
            if not defined and api_paths:
                notes.append("%s 里没找到本次改动的接口路径"
                             "（%s）—— 该文件可能不是接口定义"
                             % (rel_path, "、".join(api_paths)))
            continue
        if _is_config_file(rel_path):
            # **config/ 下的改动单独处理**（路由配置 / 代理配置）——
            # 见下面第 ③ 步。
            continue
        notes.append("前端本次改动了 %s —— 不在已知的页面目录（%s）或 src/api 下，"
                     "未定位到页面" % (rel_path, u"、".join(_FRONTEND_PAGE_DIRS)))
        continue

    # ③ **config/ 下的改动** —— 路由配置 / 代理配置是「全局的」，
    # 不能只说一句「不在 src/views 下」就算了。
    #
    # **前端改动不可信时不走这一步** —— 路由/代理配置也在那棵被整树算成改动的
    # 目录里，跟着算就会把整张路由表指向的页面全列成候选。
    for rel_path in (frontend_changes if use_frontend_changes else []):
        rel_path = _posix(rel_path)
        if not _is_config_file(rel_path):
            continue
        if rel_path in (route_index.get("files") or []):
            # **路由配置** → 这份路由表里指向的页面都受影响。
            hit = 0
            for component, entry in (route_index.get("byComponent") or {}).items():
                if _posix(entry.get("file") or "") != rel_path:
                    continue
                hit += 1
                _touch(component, "",
                       "前端本次改动了路由配置 %s（路由 %s）"
                       % (rel_path, entry.get("path") or entry.get("name") or "?"))
            if hit:
                notes.append("路由配置 %s 改了 %d 条路由 → 指向的页面都列为候选"
                             % (rel_path, hit))
            else:
                notes.append("路由配置 %s 改了，但没解析出指向的页面" % rel_path)
            continue
        if _is_proxy_config(rel_path):
            # **代理配置** → 找出经它转发的接口在前端哪些地方被调用。
            content = contents.get(rel_path)
            if content is None:
                content = _read_text(
                    os.path.join(repo_root, rel_path.replace("/", os.sep)))
                contents[rel_path] = content
            prefixes = _proxy_prefixes(content)
            if not prefixes:
                notes.append("代理配置 %s 改了，但没解析出转发的路径前缀"
                             % rel_path)
                continue
            usages = find_api_usages(repo_root, prefixes, contents)
            hit = 0
            for usage_file in sorted(usages.keys()):
                # **页面组件自己就是页面** —— 别再去找「引用它的页面」
                # （找不到就说「定位不到页面」，那是噪音，不是事实）。
                if usage_file.startswith(_FRONTEND_PAGE_DIRS):
                    hit += 1
                    _touch(usage_file, "",
                           "代理配置 %s 改了（转发 %s），%s 走的接口经它转发"
                           % (rel_path, u"、".join(prefixes), usage_file),
                           direct=True)
                    continue
                found = _page_candidates_from_file(repo_root, usage_file, contents)
                if found:
                    hit += len(found)
                    for page_rel in found:
                        _touch(page_rel, "",
                               "代理配置 %s 改了（转发 %s），%s 走的接口经它转发"
                               % (rel_path, u"、".join(prefixes), usage_file),
                               direct=True)
                else:
                    notes.append("代理配置 %s 改了，%s 用了经它转发的接口，"
                                 "但定位不到对应页面"
                                 % (rel_path, usage_file))
            notes.append("代理配置 %s 改了（转发 %s）→ 命中 %d 个候选页面"
                         % (rel_path, u"、".join(prefixes), hit))
            continue
        notes.append("前端本次改动了全局配置 %s —— 影响面未定位到具体页面"
                     % rel_path)

    # ③ 组装候选页面
    menu_candidates = _menu_config_files(repo_root)
    results = []
    for page_rel in sorted(pages.keys()):
        item = pages[page_rel]
        entry, how = lookup_route(route_index, page_rel)
        page_name = page_rel
        route_file = ""
        title = ""
        if entry:
            if entry.get("path"):
                page_name = entry["path"]
            route_file = entry.get("file") or ""
            title = entry.get("title") or ""
        note = "脚本候选，待确认"
        if how:
            note += "；路由依据：%s（%s）" % (how, route_file or "未定位到路由文件")
        else:
            note += "；未找到路由配置，页面暂用文件路径"
        if item["reasons"]:
            note += "；判定依据：" + "；".join(item["reasons"])
        hint = _menu_hint(repo_root, entry, contents, menu_candidates)
        if hint:
            note += "；菜单候选：" + hint
        else:
            note += "；未找到菜单配置，menu 留空待补"

        # **角色可达性** —— 分行 / 总行看到的界面可能完全不同。
        role_hints = _role_hints(repo_root, page_rel, contents)
        if role_hints:
            note += "；角色可达性需确认：" + "；".join(role_hints) \
                + "（**用哪个角色打开要人工确认**）"

        results.append({
            "page": page_name,
            "menu": "",
            "buttons": [],
            "apis": item["apis"],
            "routeFile": route_file,
            # **页面组件文件** —— 抽按钮 / label / 候选选择器要读它
            # （``browserplan`` 从这里出发去前端源码里抽控件）。
            "componentFile": page_rel,
            # **这个页面是「主展示页」还是「卡片入口」** ——
            # 同一个改动可能在两个页面都能看到（本次实测：工作面板卡片
            # 与支行分析报告页都调话术）。**谁是权威入口要看页面本身，
            # 脚本只能给线索** —— 默认 ``""``，由人 / agent 填
            # ``"main"``（主展示页）或 ``"entry"``（卡片入口）。
            "displayRole": "",
            # **角色可达性线索**（分行 / 总行…）—— 空列表表示没看出分支。
            "roleHints": role_hints,
            "roleConfirmed": False if role_hints else True,
            "impactKind": "direct" if item.get("direct") else "collateral",
            "collateral": not bool(item.get("direct")),
            "source": "auto",
            "note": note,
        })
    return results, notes


# ── 汇总 ───────────────────────────────────────────────────────────────────


def _changed_from_scope(feature_dir, key):
    """从 ``review/test-scope.json`` 读改动文件列表。

    返回 ``(files, found)`` —— ``found`` 表示这份文件里**有**这一节。

    **空列表就是「没有改动」** —— 只有文件里压根没这一节时才算读不到
    （那才退回 git status）。把「空」当成「读不到」，会把没改动的前端
    仓库说成有改动 —— 影响分析就整个是假的。
    """
    try:
        from . import testscope
    except Exception:
        return [], False
    scope = testscope.read_scope(feature_dir)
    if not scope:
        return [], False
    part = scope.get(key)
    if not isinstance(part, dict):
        return [], False
    files = part.get("changedFiles")
    if not isinstance(files, list):
        return [], True
    return [_posix(item) for item in files
            if isinstance(item, STRING_TYPES) and item.strip()], True


def _changed_from_git(repo_root):
    """仓库里本次改动的文件（``git status --porcelain`` 口径）。"""
    if not _is_dir(repo_root):
        return []
    try:
        from . import scan
        collected = scan.collect_files(repo_root)
    except Exception:
        return []
    files = []
    for item in collected or []:
        path = item.get("path")
        if not path:
            continue
        if item.get("status") == "deleted":
            continue
        files.append(_posix(path))
    return files


def _repo_paths(targets, backend_repo, frontend_repo):
    """前后端仓库路径 —— 优先 ``test-targets.json``，其次命令行给的。"""
    backend = targets.get("backend") or {}
    frontend = targets.get("frontend") or {}
    backend_root = ""
    frontend_root = ""
    if isinstance(backend.get("path"), STRING_TYPES) and backend["path"].strip():
        backend_root = backend["path"].strip()
    if isinstance(frontend.get("path"), STRING_TYPES) and frontend["path"].strip():
        frontend_root = frontend["path"].strip()
    if not backend_root and backend_repo:
        backend_root = backend_repo
    if not frontend_root and frontend_repo:
        frontend_root = frontend_repo
    return _posix(backend_root), _posix(frontend_root)


def _supplement_unknown_proxy_clues(repo_root, proxy_clues):
    """补齐 probe 不识别的非字面量 ``target: 表达式``。

    ``probe`` 只读，不在这里改它；影响分析负责把常见动态表达式显式标成
    ``unknown``，避免静态扫描 silently miss 后 prepare 以为没有代理缺口。
    """
    result = dict(proxy_clues) if isinstance(proxy_clues, dict) else {}
    items = list(result.get("items") or [])
    seen = set((item.get("file"), item.get("line")) for item in items
               if isinstance(item, dict) and item.get("kind") == "proxy-target"
               and not item.get("target"))
    if not repo_root or not _is_dir(repo_root):
        return result
    for rel_path in _rel_files(repo_root, _FRONTEND_EXTENSIONS):
        base = rel_path.rsplit("/", 1)[-1].lower()
        if not any(token in base for token in
                   ("proxy", "vite.config", "vue.config", "webpack")):
            continue
        content = _read_text(os.path.join(repo_root, rel_path.replace("/", os.sep)))
        if not content or not re.search(r"proxy|proxy_pass", content, re.I):
            continue
        for match in re.finditer(r"\btarget\s*:\s*([^,\n}]+)", content, re.I):
            expression = match.group(1).strip()
            if not expression or expression[0] in ("'", '"'):
                continue  # 字面量由 probe 收；动态字面量也已由 probe 标 unknown。
            line = _line_of(content, match.start())
            if (rel_path, line) in seen:
                continue
            before = content[max(0, match.start() - 1200):match.start()]
            keys = list(re.finditer(r"(['\"])(/[^'\"\s]+)\1\s*:", before))
            prefix = keys[-1].group(2) if keys else ""
            seen.add((rel_path, line))
            items.append({
                "kind": "proxy-target", "file": rel_path, "line": line,
                "target": "", "prefix": prefix,
                "detail": u"代理 target 是动态表达式（原值未采集），需用户确认",
                "changed": False, "confidence": "clue",
            })
            if len(items) >= 120:
                break
        if len(items) >= 120:
            break
    result["items"] = items
    result["summary"] = u"%d 条代理 target 静态线索（不是最终配置）" % len(items)
    return result


def build_impact(feature_dir, backend_repo="", frontend_repo="",
                 backend_changed=None, frontend_changed=None):
    """算影响分析（**不落盘**）→ ``{...契约形状...}``。"""
    from . import testscope

    targets = testscope.read_targets(feature_dir)
    backend_root, frontend_root = _repo_paths(targets, backend_repo, frontend_repo)

    if backend_changed is None:
        backend_changed, found = _changed_from_scope(feature_dir, "backend")
        if not found:
            backend_changed = _changed_from_git(backend_root)
    if frontend_changed is None:
        frontend_changed, found = _changed_from_scope(feature_dir, "frontend")
        if not found:
            frontend_changed = _changed_from_git(frontend_root)

    notes = []
    changed_apis = []
    if backend_root and _is_dir(backend_root):
        changed_apis = find_changed_apis(backend_root, backend_changed)
    else:
        notes.append("没有后端仓库路径（test-targets.json 里没填 backend.path）"
                     "—— 抽不出接口")
    if not backend_changed:
        notes.append("后端本次没有改动文件 —— 抽不出接口")
    else:
        # 直接 API 与 service→controller 反查是两条互补证据：同时出现时必须
        # 合并去重，不能因为改动文件里已有映射注解就跳过调用链反查。
        callgraph_apis, callgraph_notes = ([], [])
        if backend_root and _is_dir(backend_root):
            callgraph_apis, callgraph_notes = find_apis_via_callgraph(
                backend_root, backend_changed)
        notes.extend(callgraph_notes)
        changed_apis = _merge_apis(changed_apis, callgraph_apis)
        if not changed_apis:
            # **调用链也认不出 → 按类型引用再兜一层**。
            type_apis, type_notes = find_apis_via_type_reference(
                backend_root, backend_changed)
            notes.extend(type_notes)
            changed_apis = _merge_apis(changed_apis, type_apis)
        if not changed_apis:
            notes.append("后端改了 %d 个文件，但没抽到接口"
                         "（改动文件里没有方法级映射注解，"
                         "沿调用链与类型引用都没找到入口）"
                         "—— 候选页面只能依据前端改动文件得出，"
                         "不代表接口级影响"
                         % len(backend_changed))

    api_paths = []
    for item in changed_apis:
        if item["path"] not in api_paths:
            api_paths.append(item["path"])

    affected = []
    frontend_files = []
    if not frontend_root or not _is_dir(frontend_root):
        notes.append("没有前端仓库路径（test-targets.json 里没填 frontend.path）"
                     "—— 定位不到受影响页面")
    else:
        frontend_files = frontend_changed
        if not frontend_changed:
            # **前端没改代码 ≠ 前端不受影响** ——
            # 后端接口变了，前端调用的那个页面行为就变了（这正是纯后端改动
            # 也要做端到端的原因）。所以这里**只是记一笔**，**不能跳过前端分析**：
            # analyze_frontend 的第 ① 步是「后端接口 → 前端调用点 → 页面」，
            # 与前端有没有改动无关。
            notes.append("前端本次没有改动文件 —— "
                         "但仍按后端接口反查前端调用点（后端改了，前端行为也变了）")
        affected, frontend_notes = analyze_frontend(
            frontend_root, frontend_changed, api_paths,
            scope=implementation_scope(feature_dir))
        for note in frontend_notes:
            notes.append(note)
        if api_paths and not affected:
            notes.append("后端抽到接口（%s），但前端没找到调用点"
                         "—— 没有可定位的页面"
                         % "、".join(api_paths))

    if changed_apis:
        notes.append("后端抽到 %d 个接口：%s"
                     % (len(changed_apis),
                        "、".join("%s %s" % (item["method"], item["path"])
                                  for item in changed_apis[:20])))
    if affected:
        notes.append("前端定位到 %d 个候选页面（source=auto）"
                     "—— 菜单与按钮需人/agent 补全后改成 agent" % len(affected))

    # **早期认证/代理线索** —— 只读静态识别，不修改 repoexplore，也不采集凭据值。
    # 线索不是结论：请求体签名、SM3/HMAC、timestamp/nonce、密钥来源与 proxy target
    # 都要在 prepare 阶段变成待确认缺口，不能等测试跑完才发现认证方式不对。
    from . import probe
    try:
        auth_clues = probe.detect_auth_clues(backend_root, backend_changed)
    except Exception:
        auth_clues = {"checkedAt": "", "items": [], "summary": u"认证线索扫描失败",
                      "hasSignature": False, "hasTimestampNonce": False,
                      "hasKeySource": False, "boundary": u"扫描失败，不作结论"}
    try:
        proxy_clues = probe.detect_proxy_clues(frontend_root, frontend_changed)
    except Exception:
        proxy_clues = {"checkedAt": "", "items": [], "summary": u"代理线索扫描失败",
                       "boundary": u"扫描失败，不作结论"}
    proxy_clues = _supplement_unknown_proxy_clues(frontend_root, proxy_clues)
    notes.append(auth_clues.get("summary") or u"没有认证/签名静态线索")
    notes.append(proxy_clues.get("summary") or u"没有代理 target 静态线索")

    proxy_items = []
    proxy_gaps = []
    raw_proxy_items = proxy_clues.get("items") if isinstance(proxy_clues, dict) else []
    for raw_item in raw_proxy_items or []:
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item)
        if item.get("kind") == "proxy-target" and not item.get("target"):
            item["resolution"] = "unknown"
            item["requiresConfirmation"] = True
            location = u"%s:%s" % (item.get("file") or u"?", item.get("line") or u"?")
            message = u"动态/非法 proxy target 无法静态解析（%s），需确认实际转发地址与路径前缀" % location
            gap = {"id": "frontend.proxy.unknown", "kind": "proxy-target-unknown",
                   "file": item.get("file") or "", "line": item.get("line") or 0,
                   "resolution": "unknown", "message": message,
                   "source": "auto", "blocking": True}
            proxy_gaps.append(gap)
            notes.append(u"unknown：%s" % message)
        proxy_items.append(item)
    if isinstance(proxy_clues, dict):
        proxy_clues = dict(proxy_clues)
        proxy_clues["items"] = proxy_items

    return {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "backend": {
            "repoRoot": backend_root,
            "changedFiles": list(backend_changed or []),
            "changedApis": changed_apis,
            "authClues": auth_clues,
        },
        "frontend": {
            "repoRoot": frontend_root,
            "changedFiles": frontend_files,
            "affectedPages": affected,
            "proxyClues": proxy_clues,
            "proxyGaps": proxy_gaps,
        },
        "notes": notes,
    }


#: **人工填过 / 确认过的字段** —— 重算时不能冲掉。
_HUMAN_PAGE_FIELDS = ("menu", "buttons", "displayRole", "roleConfirmed",
                       "roleConfirmation")


def _page_keys(item):
    """一条页面记录的配对键（``page`` 与 ``componentFile``）。"""
    keys = []
    if isinstance(item, dict):
        for field in ("page", "componentFile"):
            value = item.get(field)
            if isinstance(value, STRING_TYPES) and value.strip():
                keys.append(value.strip())
    return keys


def merge_human_fields(previous, fresh):
    """重算影响分析时，把**人工填过 / 确认过**的字段合并回去。

    合并的是：

    - 页面上的 ``menu`` / ``buttons`` / ``displayRole`` / ``roleConfirmed``
      / ``roleConfirmation``；
    - ``source="agent"``（人工确认过的页面，别再当成脚本候选）；
    - ``proxyGaps`` 里的 ``confirmed`` / ``resolution``
      （代理转发地址是人查出来的，重算不该说「仍无法确认」）。

    **配对键要两个** —— ``page`` 的取值会在「路由 path」与「文件路径」之间
    来回变（路由解析结果一变就配不上），配不上就全丢。
    实测踩过：刷新一次影响分析，人工补的 ``menu`` / ``source=agent`` 全部消失，
    前置检查又回到「几百处要改」。所以 ``componentFile`` 作二级配对键。

    **调用方统一走这里** —— ``prepare_test.py`` 与 ``hooks/impact_analysis.py``
    共用同一份合并逻辑，别各写一份（实测踩过：单独跑
    ``impact_analysis.py`` 会**完全没有合并**，直接覆盖人工内容）。
    """
    if not isinstance(previous, dict) or not isinstance(fresh, dict):
        return fresh
    old_pages = ((previous.get("frontend") or {}).get("affectedPages") or [])
    old_by_key = {}
    for item in old_pages:
        if not isinstance(item, dict):
            continue
        for key in _page_keys(item):
            old_by_key.setdefault(key, item)
    frontend = fresh.get("frontend")
    if isinstance(frontend, dict):
        for item in frontend.get("affectedPages") or []:
            if not isinstance(item, dict):
                continue
            old = None
            for key in _page_keys(item):
                old = old_by_key.get(key)
                if old is not None:
                    break
            if not old:
                continue
            for field in _HUMAN_PAGE_FIELDS:
                if not item.get(field) and old.get(field):
                    item[field] = old[field]
            # **人工确认过的页面，来源标成 agent** —— 别再当成脚本候选。
            if old.get("source") == "agent" and item.get("menu"):
                item["source"] = "agent"
    # **proxyGaps** —— 按 (file, line) 配对，把人工确认的转发地址带回来。
    old_gaps = ((previous.get("frontend") or {}).get("proxyGaps") or [])
    old_gap_by_key = {}
    for gap in old_gaps:
        if not isinstance(gap, dict):
            continue
        key = (gap.get("file") or "", gap.get("line") or 0)
        old_gap_by_key.setdefault(key, gap)
    new_gaps = ((fresh.get("frontend") or {}).get("proxyGaps") or [])
    for gap in new_gaps:
        if not isinstance(gap, dict):
            continue
        old = old_gap_by_key.get((gap.get("file") or "", gap.get("line") or 0))
        if not old:
            continue
        if old.get("confirmed") is True:
            gap["confirmed"] = True
        if old.get("resolution") and old.get("resolution") != "unknown" \
                and gap.get("resolution") == "unknown":
            gap["resolution"] = old["resolution"]
            gap["blocking"] = False
    return fresh


def impact_path(feature_dir):
    """``<FEATURE_DIR>/review/impact-analysis.json`` 的位置。"""
    return os.path.join(feature_dir, "review", IMPACT_NAME)


def write_impact(feature_dir, payload):
    """落盘 —— 失败返回 ``None``。"""
    from . import safewrite
    try:
        safewrite.atomic_write_json(impact_path(feature_dir), payload)
    except Exception:
        return None
    return impact_path(feature_dir)


def compute_impact(feature_dir, backend_repo="", frontend_repo=""):
    """算影响分析并落盘 → ``(payload, path)``；``path`` 为 ``None`` 表示没落盘。

    **落盘前先合并人工填过的字段** —— 重算不该把人的劳动冲掉
    （实测踩过：``menu`` / ``source=agent`` / ``proxyGaps.resolution``
    刷新一次就没了，前置检查又回到「几百处要改」）。
    """
    payload = build_impact(feature_dir, backend_repo=backend_repo,
                           frontend_repo=frontend_repo)
    payload = merge_human_fields(read_impact(feature_dir), payload)
    return payload, write_impact(feature_dir, payload)


def read_impact(feature_dir):
    """读回影响分析产物。"""
    path = impact_path(feature_dir)
    if not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.load(handle)
    except Exception:
        return {}
    finally:
        handle.close()
    return payload if isinstance(payload, dict) else {}


# ── 重算缓存 ──────────────────────────────────────────────────────────────
#
# **为什么要有** —— 影响分析要对 Java 仓库做调用链反查、页面定位、
# 认证/代理线索扫描，单次实测能超过 60 秒（宿主前台默认时限，会被 kill）。
# 准备阶段与独立钩子各算一次 = 同一轮算两遍，第二遍还是超时。
#
# **缓存键 = 两个仓库的 git 指纹 + scope/targets 内容** —— 代码或口径变了
# 就自动失效；没变就直接复用上次结果（含人工填过的字段）。
def repo_state_fingerprint(repo_root):
    """仓库 HEAD + 工作区状态指纹；不是 git 仓库返回空（不缓存）。"""
    if not repo_root or not os.path.isdir(repo_root):
        return ""

    def git(args, timeout=10):
        try:
            process = subprocess.run(
                ["git", "-C", repo_root] + list(args),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=timeout, check=False)
            return process.stdout if process.returncode == 0 else b""
        except Exception:
            return b""

    head = git(["rev-parse", "HEAD"])
    if not head:
        return ""
    status = git(["status", "--porcelain", "-z", "--untracked-files=all"], 20)
    return hashlib.sha256(head + b"\0" + status).hexdigest()


def cache_key(feature_dir, backend_repo, frontend_repo):
    """影响分析缓存键 —— 仓库指纹 + scope/targets 内容。"""
    digest = hashlib.sha256()
    for label, repo in (("backend", backend_repo), ("frontend", frontend_repo)):
        digest.update(label.encode("utf-8"))
        if not repo:
            digest.update(b"none")
            continue
        digest.update(os.path.abspath(repo).encode("utf-8"))
        fingerprint = repo_state_fingerprint(repo)
        if not fingerprint:
            return ""
        digest.update(fingerprint.encode("ascii"))
    for name in ("test-scope.json", "test-targets.json"):
        path = os.path.join(feature_dir, "review", name)
        digest.update(name.encode("utf-8"))
        try:
            with io.open(path, "rb") as handle:
                digest.update(handle.read())
        except (IOError, OSError):
            digest.update(b"missing")
    return digest.hexdigest()


def _cache_path(feature_dir):
    return os.path.join(
        tempfile.gettempdir(),
        "autobizdevops-impact-%s.json" % hashlib.md5(
            os.path.abspath(feature_dir).encode("utf-8")).hexdigest()[:16])


def cached_compute_impact(feature_dir, backend_repo="", frontend_repo=""):
    """影响分析（带缓存）→ ``(payload, path)``。

    **缓存命中也要合并人工填过的字段** —— 缓存里是上次算出来的版本，
    人在这之后补的 menu / proxyGaps.resolution 不能被缓存盖掉
    （实测踩过：补完再跑一次，全没了）。
    """
    key = cache_key(feature_dir, backend_repo, frontend_repo)
    cache_path = ""
    if key:
        cache_path = _cache_path(feature_dir)
        try:
            with io.open(cache_path, encoding="utf-8") as handle:
                cached = json.load(handle)
            if (isinstance(cached, dict) and cached.get("key") == key
                    and isinstance(cached.get("payload"), dict)):
                payload = merge_human_fields(read_impact(feature_dir),
                                             cached["payload"])
                target = impact_path(feature_dir)
                try:
                    from . import safewrite
                    safewrite.atomic_write_json(target, payload)
                    return payload, target
                except Exception:
                    return payload, None
        except (IOError, OSError, ValueError):
            pass
    payload, written = compute_impact(
        feature_dir, backend_repo=backend_repo, frontend_repo=frontend_repo)
    if cache_path:
        try:
            temp = cache_path + ".tmp"
            with io.open(temp, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({"key": key, "payload": payload},
                                        ensure_ascii=False))
            os.replace(temp, cache_path)
        except (IOError, OSError, ValueError):
            pass
    return payload, written
