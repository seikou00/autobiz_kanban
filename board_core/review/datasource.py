# -*- coding: utf-8 -*-
"""**后端数据源解析与比对** —— 「造数连的库」必须与「页面查的库」是同一个。

## 为什么要有它

上一轮实测踩过的坑是**造数连了 A 库、页面查的是 B 库**：数据确实写进去了，
造数引擎自己 verify 也过了（它查的就是 A 库），可页面上就是空的 ——
读者只会以为功能坏了。

**根因不是造数写错，是两个库被当成了同一个。** 插件此前完全没有把
「造数目标」与「被测服务实际连的数据源」放在一起看过：

- 造数目标在 ``review/test-targets.json`` 的 ``dataSources`` 里
  （``host`` / ``port`` / ``database``）；
- 被测服务连的库写在**后端仓库的配置文件**里
  （``application.yml`` 的 ``spring.datasource.url`` 等）。

两者之间**没有任何比对**，所以连错实例、连错库、连错环境都无人拦。

## 怎么比

1. 读后端仓库里的 ``application*.yml`` / ``application*.yaml`` /
   ``application*.properties`` / ``bootstrap.*``
   （只看 ``src/main/resources`` 下的主配置），
   按 **Spring 的覆盖规则**合并（bootstrap → application → 激活 profile），
   把所有 ``jdbc:*://host:port/db`` 形式的 URL 抽出来；
2. 与 ``dataSources`` 逐项比对 **主机 / 端口 / 库名**：

   - **全对上** → 通过；
   - **对不上** → **硬错误**，并把两边都列出来，让人一眼看出差在哪；
   - **抽不出后端数据源**（配置里用变量、配置不在仓库里） → **只提示不拦**
     （判不了不等于错）。

**没激活的 profile 里的库不采信** —— 应用到底激活哪个 profile 是运行时决定的
（环境变量 / 启动参数 / 配置中心都可能改），插件看不到就不猜；
猜错的代价是把「应用根本没连的库」当成它连的库，
那正是「造 A 查 B」被放过去的原因 —— **漏拦比误拦更糟**。

**ClickHouse 的 8123 与 9000 算同一个库** —— 后端走 HTTP 口、造数走原生协议，
是同一台服务器的两个口。

**变量占位符能取默认值就取默认值** —— ``${DB_HOST:127.0.0.1}`` 里的
``127.0.0.1`` 是真配置；``${DB_HOST}`` 取不到就标「取不到」，
不猜。

只用标准库，**要求 Python 3.7+**。
"""

import io
import os
import re

# ── 配置候选 ────────────────────────────────────────────────────────────
#
# **只认主资源目录** —— 测试资源里的配置不是应用真正读的那份
# （与 ``repoexplore._config_candidates`` 同一口径）。
CONFIG_PATTERNS = ("application", "bootstrap")
CONFIG_SUFFIXES = (".yml", ".yaml", ".properties")

# 配置里可能出现的数据库方言（``jdbc:`` 后面那一段）
DIALECTS = ("mysql", "mariadb", "tds", "clickhouse", "postgresql", "oracle")

# ClickHouse 原生协议端口（9000）与 HTTP 端口（8123）
# —— **同一台服务器的两个口**，不算「连错库」。
CLICKHOUSE_PORTS = (9000, 8123)

# JDBC URL —— ``jdbc:mysql://host:3306/db?params``
_JDBC_RE = re.compile(
    r"jdbc:(?P<dialect>[A-Za-z0-9_]+)://"
    r"(?:(?P<user>[^:@/]+)(?::(?P<password>[^@/]*))?@)?"
    r"(?P<host>\[[0-9A-Fa-f:.]+\]|[^:/?#]+)"
    r"(?::(?P<port>\d+))?"
    r"(?:/(?P<database>[^/?#]*))?",
    re.IGNORECASE)

# YAML 里的占位符 —— ``${NAME}`` 或 ``${NAME:default}``
_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]*))?\}")

# 常见本机别名 —— ``localhost`` 与 ``127.0.0.1`` 指的是同一台机器
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def _text(value):
    if value is None:
        return u""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return str(value)


def _read_text(path):
    try:
        handle = io.open(path, encoding="utf-8", errors="replace")
    except Exception:
        return u""
    try:
        return handle.read()
    except Exception:
        return u""
    finally:
        try:
            handle.close()
        except Exception:
            pass


# ── 极简 YAML / properties 读取 ─────────────────────────────────────────
#
# **只取「路径 → 标量」这一层** —— 与 ``repoexplore._yaml_paths`` 同口径，
# 这里单独一份是为了不把「配置读取」和「端口探索」两件事耦在一起。


def _yaml_paths(text):
    """YAML 文本 → ``{"spring.datasource.url": "jdbc:..."}``（只收标量叶子）。"""
    result = {}
    stack = []
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        if line.lstrip().startswith("-"):
            continue
        indent = len(line) - len(line.lstrip())
        body = line.strip()
        if ":" not in body:
            continue
        key, _, value = body.partition(":")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if not value:
            stack.append((indent, key))
            continue
        path = ".".join([item[1] for item in stack] + [key])
        result[path] = value
    return result


def _properties_paths(text):
    """``key=value`` 文本 → 字典。"""
    result = {}
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("!"):
            continue
        if "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        result[key.strip()] = value.strip()
    return result


def _config_paths(path):
    """配置文件 → 键值字典（YAML 或 properties）。"""
    text = _read_text(path)
    if path.endswith(".properties"):
        return _properties_paths(text)
    return _yaml_paths(text)


# ── 占位符 ──────────────────────────────────────────────────────────────


def resolve_placeholder(value):
    """解析 ``${NAME:default}`` → ``(值, 是否完全解析)``。

    取不到默认值时返回 ``("", False)`` —— **不猜**。
    """
    text = _text(value).strip()
    if not text:
        return u"", True
    missing = []

    def _replace(match):
        default = match.group(2)
        if default is not None and default != "":
            return default
        missing.append(match.group(1))
        return u""

    resolved = _PLACEHOLDER_RE.sub(_replace, text)
    if missing:
        return u"", False
    return resolved, True


# ── URL 解析 ────────────────────────────────────────────────────────────


def parse_jdbc_url(url):
    """JDBC URL → ``{"dialect","host","port","database","user","resolved"}``。

    **解析不出来就返回 ``None``** —— 不把认识的片段硬拼成半个结论。
    """
    text = _text(url).strip()
    match = _JDBC_RE.search(text)
    if not match:
        return None
    dialect = (match.group("dialect") or "").lower()
    host = (match.group("host") or "").strip()
    database = (match.group("database") or "").strip()
    port_text = match.group("port") or ""
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    # **占位符** —— 能取默认值就用默认值，取不到就标「没解析出来」。
    host, host_ok = resolve_placeholder(host)
    database, database_ok = resolve_placeholder(database)
    port_text, port_ok = resolve_placeholder(port_text)
    resolved = host_ok and database_ok and port_ok and bool(host)
    try:
        port = int(port_text) if port_text else 0
    except (TypeError, ValueError):
        port = 0
        resolved = False
    return {
        "dialect": dialect,
        "host": host,
        "port": port,
        "database": database,
        "user": match.group("user") or u"",
        "resolved": resolved,
        "url": text,
    }


#: 方言 → 造数引擎的 kind（``dataSources[].kind``）
_KIND_DIALECTS = {"mysql": "mysql", "mariadb": "mysql", "tds": "mysql",
                  "clickhouse": "clickhouse"}


def _datasource_keys(paths):
    """配置键 → 数据源身份（只有这些键算「数据源」）。

    **认三种形状**（Spring 里都常见）：

    - ``spring.datasource.url`` —— 单数据源；
    - ``spring.datasource.dynamic.datasource.master.url`` —— 动态多数据源；
    - ``master.url`` / ``slave.url`` —— 顶层自定义名。

    **判据以「值是 jdbc URL」为主** —— 值本身就是最硬的证据；
    键名只用来排除明显不是数据源的 url（如 ``server.servlet.context-path``）。
    """
    result = []
    for key, value in (paths or {}).items():
        lowered = key.lower()
        if not lowered.endswith("url"):
            continue
        if not _text(value).strip().lower().startswith("jdbc:"):
            continue
        result.append((key, value))
    return result


def find_config_files(repo_root):
    """后端仓库里的主配置文件 —— ``[(相对路径, 绝对路径)]``。

    **只看 ``src/main/resources`` 下的**（仓库根下的 ``application.yml`` 也认）。

    **带 profile 的也要**（``application-dev.yml`` / ``application-local.yml``）——
    数据源通常就写在激活的那个 profile 里；只读 ``application.yml``
    会一条都解析不出来，检查形同虚设。
    """
    results = []
    root = os.path.abspath(repo_root or "")
    if not root or not os.path.isdir(root):
        return results
    for current, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs
                   if name not in (".git", "node_modules", "target", "build",
                                   "dist", "out", ".idea", ".gradle",
                                   "__pycache__", ".venv", "venv")]
        relative_dir = os.path.relpath(current, root).replace("\\", "/")
        if relative_dir == ".":
            relative_dir = ""
        if "src/main/resources" not in relative_dir and relative_dir:
            continue
        for name in files:
            if not name.startswith(CONFIG_PATTERNS):
                continue
            if not name.endswith(CONFIG_SUFFIXES):
                continue
            absolute = os.path.join(current, name)
            relative = os.path.relpath(absolute, root).replace("\\", "/")
            results.append((relative, absolute))
    results.sort(key=lambda item: (0 if item[0].endswith(".properties") else 1,
                                   item[0]))
    return results


def _active_profiles(paths_by_file):
    """配置里声明的激活 profile → 列表。

    **只认配置里写死的** —— 环境变量 / 命令行传的 profile 插件看不到，
    那时把候选都留着（下面的合并会全部参与比对）。
    """
    profiles = []
    for paths in paths_by_file.values():
        raw = paths.get("spring.profiles.active")
        if not raw:
            continue
        for item in re.split(r"[,\s]+", _text(raw)):
            value = item.strip()
            if value and value not in profiles:
                profiles.append(value)
    return profiles


def _effective_config(config_files, profiles=None):
    """按 Spring 的覆盖规则合并配置 → ``{键: 值}``。

    **覆盖顺序**（后者盖前者）：

    1. ``bootstrap.*`` —— Spring Cloud 的引导配置（最基础）；
    2. ``application.yml`` —— 基础配置；
    3. ``application-{激活profile}.*`` —— **profile 覆盖基础**。

    **激活 profile 认不出来时，profile 文件一律不采信** ——
    只用基础配置。理由很硬：**应用到底激活了哪个 profile 是运行时决定的**
    （环境变量 / 启动参数 / 配置中心都可能改），插件看不到就不猜；
    猜错的代价是「把应用根本没连的库当成它连的库」，
    那正是「造 A 查 B」被放过去的原因 —— 漏拦比误拦更糟。

    **但运行时明确指定的 profile 要采信** —— ``profiles`` 不为空时
    以它为准（服务启动时 ``--spring.profiles.active=dev`` 就是运行时事实，
    比配置文件里写死的更权威）。

    **顺序不能按文件名字母序** —— ``application-dev.yml`` 的字母序排在
    ``application.yml`` 前面，按字母序合并会让**基础配置盖掉 profile**，
    读到的是应用根本没在用的那个库。
    """
    paths_by_file = {}
    for relative, absolute in config_files:
        paths_by_file[relative] = _config_paths(absolute)

    if profiles is None:
        profiles = _active_profiles(paths_by_file)
    else:
        profiles = [item for item in profiles if item]
    merged = {}
    for relative in sorted(paths_by_file):
        base = os.path.basename(relative)
        if base.startswith("bootstrap"):
            merged.update(paths_by_file[relative])
    for relative in sorted(paths_by_file):
        base = os.path.basename(relative)
        if base.startswith("application") and "-" not in base:
            merged.update(paths_by_file[relative])
    for relative in sorted(paths_by_file):
        base = os.path.basename(relative)
        if not base.startswith("application-"):
            continue
        profile = base[len("application-"):].split(".")[0]
        if profile not in profiles:
            continue
        merged.update(paths_by_file[relative])
    return merged


def collect_backend_datasources(repo_root, profiles=None):
    """后端配置里的数据源 → ``[{"key","file","dialect","host","port","database","resolved"}]``。

    **按方言分组返回**（``mysql`` 与 ``clickhouse`` 分开）——
    造数引擎的 ``kind`` 也是这个口径。

    **按 Spring 的覆盖规则合并配置** —— 激活 profile 里的值盖掉基础配置，
    读到的才是应用真正连的那个库。

    **``profiles``** —— 运行时明确指定的激活 profile（启动参数 /
    环境变量 / 启动覆盖）。给了就以它为准，**不再采信配置文件里写死的**
    —— 运行时事实比配置文件权威。
    """
    config_files = find_config_files(repo_root)
    merged = _effective_config(config_files, profiles=profiles)
    sources = {}
    for relative, absolute in config_files:
        paths = _config_paths(absolute)
        for key, value in _datasource_keys(paths):
            if key not in merged or merged.get(key) != value:
                # **被别的文件覆盖了** —— 用生效的那一份，别用被盖掉的。
                continue
            parsed = parse_jdbc_url(value)
            if not parsed:
                continue
            sources["%s|%s" % (key, value)] = {
                "key": key,
                "file": relative,
                "dialect": parsed["dialect"],
                "kind": _KIND_DIALECTS.get(parsed["dialect"], parsed["dialect"]),
                "host": parsed["host"],
                "port": parsed["port"],
                "database": parsed["database"],
                "resolved": parsed["resolved"],
            }
    return list(sources.values())


# ── 比对 ────────────────────────────────────────────────────────────────


def _same_host(left, right):
    """主机是不是同一个 —— 本机别名互认。"""
    first = _text(left).strip().lower()
    second = _text(right).strip().lower()
    if not first or not second:
        return False
    if first == second:
        return True
    local = set(_LOCAL_HOSTS)
    return first in local and second in local


def _same_target(left, right):
    """一个造数目标与一个后端数据源是不是同一个库。"""
    if left.get("kind") != right.get("kind"):
        return False
    if not _same_host(left.get("host"), right.get("host")):
        return False
    left_port = left.get("port") or 0
    right_port = right.get("port") or 0
    if left_port and right_port and left_port != right_port:
        # **ClickHouse 的 8123 与 9000 是同一台服务器的两个口** ——
        # 后端用 HTTP 口（8123）、造数用原生协议（9000），是同一个库。
        if not (left.get("kind") == "clickhouse"
                and left_port in CLICKHOUSE_PORTS
                and right_port in CLICKHOUSE_PORTS):
            return False
    left_db = _text(left.get("database")).strip().lower()
    right_db = _text(right.get("database")).strip().lower()
    if left_db and right_db and left_db != right_db:
        return False
    return True


def _describe(item):
    """一个目标/数据源 → 人能读的地址。"""
    host = _text(item.get("host")).strip() or u"(主机未知)"
    port = item.get("port") or 0
    database = _text(item.get("database")).strip() or u"(库名未知)"
    return u"%s:%s/%s" % (host, port or u"-", database)


def compare_data_sources(data_sources, backend_sources):
    """造数目标 × 后端数据源 → 比对结论。

    返回 ``{"matched": [...], "mismatched": [...], "unknown": [...],
    "backendFound": bool}``：

    - ``matched`` —— 造数目标与某个后端数据源对得上；
    - ``mismatched`` —— 后端数据源抽出来了，但**没有一条对得上**
      —— **这是「造 A 查 B」的形态，硬错误**；
    - ``unknown`` —— 后端数据源抽不出来 / 没解析出来 —— **判不了，不拦**。

    ``data_sources`` 是 ``dataSources[]`` 里的项（``kind`` / ``host`` /
    ``port`` / ``database``），``backend_sources`` 是
    :func:`collect_backend_datasources` 的结果。

    ## ``kind=http`` 不参与比对

    **HTTP 造数目标压根不是「后端的一个库」** —— 它是一个内部接口地址，
    而后端配置里抽出来的只有 jdbc 数据源。于是每个 http 目标都会落进
    ``unknown``，报一句「造数目标在运行时生效配置里找不到同类数据源」——
    **这是误报**：运行时配置里本来就不登记 http 目标。

    上一轮实测就撞了这个：声明了一个 ``kind: http`` 的内部接口数据源，
    preflight 提醒「造数目标（主机未知）在运行时生效配置里找不到同类数据源」，
    而这条提醒**对不上任何真实缺口**。现在 http 目标直接跳过 jdbc 比对。
    """
    matched = []
    mismatched = []
    unknown = []
    resolved_backend = [item for item in (backend_sources or [])
                        if item.get("resolved")]
    for source in data_sources or []:
        kind = source.get("kind")
        # **http 目标不参与 jdbc 比对** —— 它不是库，比了也是误报。
        if kind == "http":
            continue
        candidates = [item for item in resolved_backend if item.get("kind") == kind]
        if not candidates:
            unknown.append({"source": source,
                            "reason": u"后端配置里没解析出 %s 数据源" % kind})
            continue
        hit = None
        for item in candidates:
            if _same_target(source, item):
                hit = item
                break
        if hit is None:
            mismatched.append({"source": source, "candidates": candidates})
        else:
            matched.append({"source": source, "backend": hit})
    return {
        "matched": matched,
        "mismatched": mismatched,
        "unknown": unknown,
        "backendFound": bool(resolved_backend),
    }


def check_data_sources(feature_dir, targets_payload):
    """前置检查：造数目标 ↔ 后端数据源 → 问题列表。

    **对不上是硬错误**（页面查的库和造数写的库不是同一个，后面全白做）；
    **判不了只提示**（后端配置不在仓库里、用变量取不到值 —— 不猜）。

    ## 比对的基准是「**运行时生效的数据源**」

    服务起来后，插件把「它实际用的那份配置」记在
    ``review/evidence/runtime-config.json`` 里（profile / 端口 / 数据源）——
    **那才是后端真正连的库**。仓库里的 ``application.yml`` 只是**候选**：
    激活的 profile 可能来自启动参数、配置可能来自配置中心、启动命令还可能
    带覆盖。

    所以这里**优先读运行时产物**；产物没有才回退到仓库配置文件，
    并在提示里说清「这是回退来的，运行时没确认过」。
    """
    from .safewrite import to_text
    # **运行时优先** —— 本地导入避免与 runtimeconfig 循环引用。
    from . import runtimeconfig

    problems = []
    data_sources = (targets_payload or {}).get("dataSources")
    if not isinstance(data_sources, list) or not data_sources:
        return problems
    backend = (targets_payload or {}).get("backend")
    repo_root = u""
    if isinstance(backend, dict):
        repo_root = to_text(backend.get("path") or u"").strip()

    backend_sources, origin = runtimeconfig.runtime_sources(feature_dir,
                                                            repo_root)
    if not backend_sources:
        if not repo_root or not os.path.isdir(repo_root):
            problems.append({
                "area": u"测试数据",
                "level": u"warn",
                "message": u"造数目标有 %d 个，但既没有运行时生效配置、"
                           u"后端仓库路径也取不到 —— "
                           u"没法核对「造数的库」与「页面查的库」是不是同一个。"
                           % len(data_sources),
                "fix": u"先起一次后端服务（插件会把运行时生效配置记到 "
                       u"review/evidence/runtime-config.json），"
                       u"或在 review/test-targets.json 的 backend.path "
                       u"写后端仓库绝对路径。",
            })
            return problems
        problems.append({
            "area": u"测试数据",
            "level": u"warn",
            "message": u"后端仓库里没解析出任何 jdbc 数据源 —— "
                       u"「造数的库」与「页面查的库」是否同一个**判不了**。",
            "fix": u"确认后端配置里有 spring.datasource.url 之类的键；"
                   u"若配置在配置中心（不在仓库里），在总结里写明「数据源一致性未核对」。",
        })
        return problems

    result = compare_data_sources(data_sources, backend_sources)
    for item in result["mismatched"]:
        source = item["source"]
        candidates = u"、".join(
            u"%s（%s）" % (_describe(candidate), candidate.get("file"))
            for candidate in item["candidates"])
        problems.append({
            "area": u"测试数据",
            "level": u"error",
            "message": u"造数目标「%s」与%s里的数据源**对不上** —— "
                       u"后端实际连的是 %s。数据写进了 A 库，页面查的是 B 库，"
                       u"页面必然是空的。"
                       % (_describe(source), origin, candidates),
            "fix": u"把 review/test-targets.json 里 dataSources 的 host/port/database "
                   u"改成后端实际连的那一份（%s）；若页面确实该查另一个库，"
                   u"先确认后端该连哪个库。" % candidates,
        })
    for item in result["unknown"]:
        source = item["source"]
        problems.append({
            "area": u"测试数据",
            "level": u"warn",
            "message": u"造数目标「%s」在%s里找不到同类数据源 —— %s。"
                       % (_describe(source), origin, item.get("reason") or u"判不了"),
            "fix": u"核对后端数据源的方言与 dataSources[].kind 是否一致。",
        })
    return problems
