# -*- coding: utf-8 -*-
"""文件过滤 —— 与 ``crv`` 框架的 ``changeset/filter.ts`` 同一份口径。

**为什么要有这一层**：检视范围不是"仓库里所有文件"，
依赖目录、构建产物、压缩过的第三方脚本、密钥文件都不该参与检视 ——
它们要么是机器生成的（报出来的"问题"全是噪音），
要么根本不该被人看见（密钥路径）。

清单与框架逐条对齐（框架那边是 ``DEFAULT_EXCLUDE_PATTERNS`` /
``SECRET_PATTERNS`` / ``SUPPORTED_EXTENSIONS``），
两边扫同一个仓库才可比。

**glob 语义**对齐 ``minimatch``：``**/`` 可以匹配零层目录，
``*`` 不跨斜杠。本模块自带一个小的 glob → 正则翻译器，
不用 ``fnmatch``（它的 ``**`` 与 ``*`` 没有区别，语义不对）。

只用标准库，**要求 Python 3.7+**。
"""

import os
import re

#: **插件自己的产物目录** —— 不参与「被测代码有没有变」的判断。
#:
#: - ``.autobizdevops`` —— 插件的工作区产物目录（``state.json`` / ``features/`` /
#:   ``logs/`` / ``review/`` …）。项目目录就是仓库根时（本插件最常见的部署方式），
#:   每写一份证据、每落一次日志，仓库里就多出未跟踪文件。
#: - ``.autobiz-ab-*`` —— 版本回归测试的临时 git worktree 落点。
PLUGIN_ARTIFACT_DIRS = (".autobizdevops",)
PLUGIN_ARTIFACT_PREFIXES = (".autobiz-ab-",)

# 内置敏感路径，优先级高于其它配置。
SECRET_PATTERNS = [
    "**/.ssh/**",
    "**/.gnupg/**",
    "**/.aws/**",
    "**/.kube/**",
    "**/id_rsa",
    "**/id_dsa",
    "**/id_ecdsa",
    "**/id_ed25519",
    "**/.netrc",
    "**/_netrc",
    "**/.npmrc",
    "**/.pypirc",
    "**/.dockercfg",
    "**/.env",
    "**/.env.*",
]

# 敏感路径的无害变体，允许检视。
SECRET_ALLOWLIST = [
    "**/.env.example",
    "**/.env.sample",
    "**/.env.template",
    "**/.env.*.example",
]

# 内置排除：依赖目录、构建产物、锁文件。
DEFAULT_EXCLUDE_PATTERNS = [
    "**/node_modules/**",
    "**/.git/**",
    "**/.idea/**",
    "**/.vscode/**",
    "**/.gradle/**",
    "**/.terraform/**",
    "**/.next/**",
    "**/.nuxt/**",
    "**/.svelte-kit/**",
    "**/dist/**",
    "**/build/**",
    "**/out/**",
    "**/output/**",
    "**/coverage/**",
    "**/vendor/**",
    "**/target/**",
    "**/__pycache__/**",
    "**/.venv/**",
    "**/venv/**",
    "**/site-packages/**",
    "**/Pods/**",
    "**/tmp/**",
    "**/*.min.js",
    "**/*.min.css",
    "**/*.map",
    "**/package-lock.json",
    "**/yarn.lock",
    "**/pnpm-lock.yaml",
    "**/Cargo.lock",
    "**/poetry.lock",
    "**/go.sum",
    "**/composer.lock",
    "**/*.snap",
    "**/__snapshots__/**",
]

# 支持检视的扩展名白名单（小写，含点）。
SUPPORTED_EXTENSIONS = [
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte",
    ".java", ".kt", ".kts", ".scala", ".groovy",
    ".go", ".rs", ".py", ".pyi", ".rb", ".php", ".cs", ".fs",
    ".c", ".h", ".cpp", ".cc", ".hpp", ".m", ".mm", ".swift",
    ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd",
    ".sql", ".html", ".htm", ".css", ".scss", ".less", ".vue",
    ".json", ".json5", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".xml", ".md", ".markdown", ".txt", ".proto", ".graphql", ".gql",
    ".tf", ".hcl", ".dockerfile", ".gradle", ".lua", ".dart",
    ".ex", ".exs", ".erl", ".hs", ".clj", ".r", ".pl", ".vim", ".properties",
]

# 无扩展名但值得检视的文件名。
SUPPORTED_BASENAMES = ["dockerfile", "makefile", "justfile", "procfile"]

_REGEX_CACHE = {}


def _glob_to_regex(pattern):
    """把 glob 翻译成正则（语义对齐 minimatch）。

    - ``**/`` → 匹配零层或多层目录；
    - ``**`` → 匹配任意字符（含斜杠）；
    - ``*`` → 匹配任意字符，但**不跨斜杠**；
    - ``?`` → 单个非斜杠字符；
    - ``{a,b}`` → 二选一；
    - ``[...]`` → 字符类（原样保留）。
    """
    out = ["^"]
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if pattern.startswith("**/", index):
                out.append("(?:.*/)?")
                index += 3
                continue
            if pattern.startswith("**", index):
                out.append(".*")
                index += 2
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        if char == "{":
            end = pattern.find("}", index)
            if end > index:
                options = pattern[index + 1:end].split(",")
                out.append("(?:%s)" % "|".join(
                    _glob_to_regex_body(option) for option in options))
                index = end + 1
                continue
        if char == "[":
            end = pattern.find("]", index)
            if end > index:
                body = pattern[index + 1:end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[%s]" % body)
                index = end + 1
                continue
        out.append(re.escape(char))
        index += 1
    out.append("$")
    return "".join(out)


def _glob_to_regex_body(pattern):
    """把一段 glob 翻成正则的**片段**（不带锚点，用于 ``{a,b}`` 展开）。"""
    out = []
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if pattern.startswith("**/", index):
                out.append("(?:.*/)?")
                index += 3
                continue
            if pattern.startswith("**", index):
                out.append(".*")
                index += 2
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        out.append(re.escape(char))
        index += 1
    return "".join(out)


def matches_glob(rel_path, pattern):
    """单个 glob 是否命中该路径。"""
    if not pattern:
        return False
    normalized = rel_path.replace("\\", "/")
    key = pattern
    compiled = _REGEX_CACHE.get(key)
    if compiled is None:
        try:
            compiled = re.compile(_glob_to_regex(pattern))
        except re.error:
            compiled = re.compile(re.escape(pattern))
        _REGEX_CACHE[key] = compiled
    return compiled.match(normalized) is not None


def matches_any_glob(rel_path, patterns):
    """命中列表里任意一个模式即为真。

    支持 ``!`` 取反模式：命中即排除。
    """
    matched = False
    for pattern in patterns or []:
        if not pattern:
            continue
        if pattern.startswith("!"):
            if matches_glob(rel_path, pattern[1:]):
                return True
            continue
        if matches_glob(rel_path, pattern):
            matched = True
    return matched


def is_secret_path(rel_path):
    """是否命中内置敏感路径保护。"""
    if matches_any_glob(rel_path, SECRET_ALLOWLIST):
        return False
    return matches_any_glob(rel_path, SECRET_PATTERNS)


def is_supported_file(rel_path):
    """扩展名 / 文件名是否在支持清单里。"""
    base = os.path.basename(rel_path.replace("\\", "/")).lower()
    if base in SUPPORTED_BASENAMES:
        return True
    _, ext = os.path.splitext(base)
    if not ext:
        return False
    return ext in SUPPORTED_EXTENSIONS


def is_plugin_artifact_path(rel_path):
    """这个路径是不是**插件自己的产物**（不该参与代码指纹）。

    **为什么要有这一层** —— 代码指纹回答的是「被测代码有没有变」。插件产物
    不是被测代码：它落在仓库里（项目目录=仓库根、或临时 worktree 落在仓库内）
    只会让指纹平白变化，于是「验证之后代码又变了」这条提示每条命令都报一遍，
    把真信号淹掉。

    **按任意层级判断** —— 这些目录名是插件专属的，出现在路径哪一层都属于
    插件产物。
    """
    normalized = (rel_path or "").replace("\\", "/")
    for part in normalized.split("/"):
        if not part or part == ".":
            continue
        if part in PLUGIN_ARTIFACT_DIRS:
            return True
        for prefix in PLUGIN_ARTIFACT_PREFIXES:
            if part.startswith(prefix):
                return True
    return False


def is_excluded(rel_path):
    """这个文件该不该被排除在检视范围之外。

    顺序与框架一致：敏感路径 → 内置排除 → 扩展名白名单。
    """
    normalized = rel_path.replace("\\", "/")
    if is_secret_path(normalized):
        return True
    if matches_any_glob(normalized, DEFAULT_EXCLUDE_PATTERNS):
        return True
    if not is_supported_file(normalized):
        return True
    return False
