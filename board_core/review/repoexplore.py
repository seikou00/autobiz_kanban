# -*- coding: utf-8 -*-
"""**仓库只读探索** —— 探出「怎么起服务、端口是多少、context-path 是什么」。

**为什么要有它**：测试节点一开始要问用户「后端怎么启动 / 访问地址是什么」，
但这些答案**大部分写在仓库里** —— ``application.yml`` 里的 ``server.port``、
``package.json`` 里的 ``scripts.dev``、``docker-compose.yml`` 里的端口映射。
插件能自己读出来的东西，不该让用户手打一遍。

**只读，不执行** —— 这里**绝不跑测试、不跑编译、不起服务**。
探索阶段碰一下构建系统就是「准备阶段把时间烧光了」。

**探出来的是候选，不是结论** —— 启动命令、端口都标 ``source: "detected"``，
等用户确认后才算数。探不到就写进 ``notes``，**不编**。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import tempfile
import zipfile

from . import launch_overrides

# 字符串类型 —— JSON 读出来的路径是 ``str``。
STRING_TYPES = (str,)

# ── 探索深度 ────────────────────────────────────────────────────────────
#
# **只看浅层** —— 深目录里也有 ``application.yml``（子模块自己的配置），
# 但那多半不是本次要起的主服务。深度限制让结果稳定、可预期。
#
# **5 层是刚够** —— Spring Boot 的主配置在
# ``<模块>/src/main/resources/application.yml``（第 4 层），剪到 3 层
# 就永远探不到端口 —— 实测踩过。
MAX_DEPTH = 5

# 忽略的目录 —— 扫仓库时跳过。
_SKIP_DIRS = (".git", "node_modules", "target", "build", "dist", "out",
              ".idea", ".gradle", "__pycache__", ".venv", "venv", ".mvn")

# 启动脚本的优先级 —— 从上到下，先命中先用。
_NODE_START_SCRIPTS = ("dev", "serve", "start", "develop", "dev:local")

# Spring Boot 的端口 / 上下文路径配置键（不同版本位置不同）。
_PORT_KEYS = ("server.port", "server.tomcat.port", "port")
_CONTEXT_KEYS = ("server.servlet.context-path",
                 "spring.webflux.base-path",
                 "server.context-path")


def to_text(value):
    """转成文本（``bytes`` 按 UTF-8 解，其余走 ``str``）。"""
    if value is None:
        return u""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return str(value)


def _read_text(path):
    """读文本文件 —— 读不了就返回空串（不抛）。"""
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


def _walk(root, max_depth=MAX_DEPTH):
    """浅层遍历仓库 —— 产出 ``(相对路径, 绝对路径)``。"""
    results = []
    root = os.path.abspath(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    for current, dirs, files in os.walk(root):
        depth = current.count(os.sep) - base_depth
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS]
        for name in files:
            absolute = os.path.join(current, name)
            relative = os.path.relpath(absolute, root).replace("\\", "/")
            results.append((relative, absolute))
    return results


def _find(root, names, max_depth=MAX_DEPTH):
    """找出浅层里指定名字的文件 —— ``[(相对路径, 绝对路径)]``。"""
    wanted = set(names)
    return [item for item in _walk(root, max_depth)
            if os.path.basename(item[0]) in wanted]


# ── 极简 YAML 读取 ──────────────────────────────────────────────────────
#
# **只取「路径 → 标量」这一层**（``server.port`` / ``server.servlet.context-path``）。
# 不引第三方 YAML 库 —— 插件只用标准库，而且这里只需要几个键。


def _yaml_paths(text):
    """YAML 文本 → ``{"server.port": "8080"}``（只收标量叶子）。

    支持两种写法：嵌套（``server:\\n  port: 8080``）与点号扁平
    （``server.port: 8080``）。列表、锚点、多行块一律跳过。
    """
    result = {}
    stack = []  # [(缩进, 键)]
    for raw in text.splitlines():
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
            # 这是一个父节点 —— 往下钻
            stack.append((indent, key))
            continue
        path = ".".join([item[1] for item in stack] + [key])
        result[path] = value
    return result


def _first_value(paths, keys):
    """按优先级取第一个命中的键 —— ``(值, 来源说明)``。"""
    for key in keys:
        value = paths.get(key)
        if value:
            return value, key
    return u"", u""


def _maven_coordinates(text):
    """pom 文本 → 本工程的 ``artifactId`` / ``version`` / ``finalName``。

    **必须先摘掉 ``<parent>`` 块** —— 父 POM 的 ``artifactId``
    （如 ``bee-starter-parent``）不是本工程的产物名。旧实现直接取**第一个**
    ``<artifactId>``，父 POM 在前就取成了父的，于是启动候选给出
    ``target/bee-starter-parent.jar``，而真实产物是
    ``target/focusone-0.0.1-SNAPSHOT.jar`` —— 服务起不来就是这么来的。

    ``finalName`` 优先（Maven 打包就按它命名），其次
    ``artifactId-version``，最后才退回 ``artifactId``。
    """
    body = re.sub(r"<parent>.*?</parent>", u"", text or u"",
                  flags=re.S | re.I)

    def _tag(name):
        match = re.search(r"<%s>\s*([^<]+?)\s*</%s>" % (name, name), body,
                          flags=re.S | re.I)
        return match.group(1).strip() if match else u""

    artifact = _tag("artifactId")
    version = _tag("version")
    final_name = u""
    build = re.search(r"<build>(.*?)</build>", body, flags=re.S | re.I)
    if build:
        match = re.search(r"<finalName>\s*([^<]+?)\s*</finalName>",
                          build.group(1), flags=re.S | re.I)
        if match:
            final_name = match.group(1).strip()
    if final_name:
        jar = u"%s.jar" % final_name
    elif artifact and version:
        jar = u"%s-%s.jar" % (artifact, version)
    else:
        jar = u"%s.jar" % artifact if artifact else u""
    return {"artifactId": artifact, "version": version,
            "finalName": final_name, "jarName": jar}


def _as_port(value):
    """文本 → 端口号 —— 不是合法端口就返回 0。"""
    try:
        port = int(str(value).strip())
    except Exception:
        return 0
    if 1 <= port <= 65535:
        return port
    return 0


# ── Java / Maven ───────────────────────────────────────────────────────


def _explore_maven(repo_root, files, evidence, notes):
    """Maven 仓库 —— 启动方式、端口、context-path。

    返回 ``(stack, launch, port, contextPath)``。
    """
    launch = []
    stack = "java"
    port = 0
    context = u""
    context_found = u""

    poms = [item for item in files if item[0].endswith("pom.xml")]
    if not poms:
        return stack, launch, port, context

    boot_modules = []
    for relative, absolute in poms:
        text = _read_text(absolute)
        if "spring-boot-maven-plugin" not in text:
            continue
        module = relative.rsplit("/", 1)[0] if "/" in relative else u""
        module = module.split("/")[-1] if module else u""
        coordinates = _maven_coordinates(text)
        artifact = coordinates.get("artifactId") or u""
        boot_modules.append({"module": module, "artifact": artifact,
                             "jarName": coordinates.get("jarName") or u"",
                             "pom": relative})

    if not boot_modules:
        notes.append(u"Maven 仓库里没找到 spring-boot-maven-plugin —— "
                     u"启动方式要问用户。")

    for item in boot_modules:
        module = item["module"]
        artifact = item["artifact"]
        jar_name = item.get("jarName") or u""
        # **java -jar 优先** —— 依赖多的 Spring Boot 项目用
        # ``mvn spring-boot:run`` 容易撞 Windows 命令行上限（error 206）。
        if jar_name:
            launch.append({
                "command": u"mvn -q -DskipTests package && java -jar target/%s"
                           % jar_name,
                "why": u"jar 启动避开 Windows classpath 超长（error 206）；"
                       u"产物名按 pom 的 artifactId/finalName 推的，"
                       u"起服务前对一下 target/ 里真实的 jar 名",
                "source": "detected"})
        elif artifact:
            launch.append({
                "command": u"mvn -q -DskipTests package && java -jar target/%s.jar"
                           % artifact,
                "why": u"jar 启动避开 Windows classpath 超长（error 206）；"
                       u"**pom 里没认出版本号**，产物名要自己核对",
                "source": "detected"})
        launch.append({
            "command": u"mvn -pl %s spring-boot:run" % module if module
                       else u"mvn spring-boot:run",
            "why": u"spring-boot-maven-plugin 在 %s" % item["pom"],
            "source": "detected"})

    # 端口 / context-path —— 找主配置（profile 优先，再退回基础配置）
    for relative, absolute, base in _config_candidates(files):
        paths = _yaml_paths(_read_text(absolute))
        if base.endswith(".properties"):
            paths = {}
            for line in _read_text(absolute).splitlines():
                stripped = line.strip()
                if "=" in stripped and not stripped.startswith("#"):
                    key, _, value = stripped.partition("=")
                    paths[key.strip()] = value.strip()
        port_text, port_key = _first_value(paths, _PORT_KEYS)
        context, context_key = _first_value(paths, _CONTEXT_KEYS)
        # **端口与 context-path 各自独立取** —— 一份配置里可能只有端口、
        # 另一份里才有 context-path，不能因为先找到端口就收工。
        if port_text and not port:
            port = _as_port(port_text)
            evidence.append({"file": relative,
                             "what": u"%s=%s" % (port_key, port_text)})
        if context and not context_found:
            context_found = context
            evidence.append({"file": relative,
                             "what": u"%s=%s" % (context_key, context)})
        if port and context_found:
            break
    context = context_found
    return stack, launch, port, context


def _config_candidates(files):
    """配置文件候选 —— 按「主配置优先」排序。

    ``application-{profile}.yml`` 覆盖 ``application.yml``，
    所以**先看激活的那个 profile**，再退回基础配置。
    """
    configs = []
    for relative, absolute in files:
        base = os.path.basename(relative)
        if not base.startswith("application"):
            continue
        if not (base.endswith(".yml") or base.endswith(".yaml")
                or base.endswith(".properties")):
            continue
        if "src/main/resources" not in relative and "/" in relative:
            # 只认主资源目录 —— 测试资源里的配置不是应用真正读的那份
            # （仓库根下的 ``application.yml`` 也认）
            continue
        configs.append((relative, absolute, base))
    if not configs:
        return []

    def _paths_of(item):
        relative, absolute, base = item
        if base.endswith(".properties"):
            values = {}
            for line in _read_text(absolute).splitlines():
                stripped = line.strip()
                if "=" in stripped and not stripped.startswith("#"):
                    key, _, value = stripped.partition("=")
                    values[key.strip()] = value.strip()
            return values
        return _yaml_paths(_read_text(absolute))

    # 激活的 profile —— 从基础配置里读
    active = u""
    for item in configs:
        if item[2] in ("application.yml", "application.yaml"):
            active = _first_value(_paths_of(item), ("spring.profiles.active",))[0]
            break

    def _rank(item):
        relative, absolute, base = item
        if active and base == "application-%s.yml" % active:
            return (0, relative)
        if base in ("application.yml", "application.yaml"):
            return (1, relative)
        return (2, relative)

    return sorted(configs, key=_rank)


# ── Node / 前端 ────────────────────────────────────────────────────────


def _port_from_script(script):
    """从 npm 脚本里抠端口 —— ``--port 3000`` / ``-p 3000`` / ``PORT=3000``。"""
    if not script:
        return 0
    match = re.search(r"--port[= ]+(\d+)", script)
    if match:
        return _as_port(match.group(1))
    match = re.search(r"(?:^|\s)-p[= ]+(\d+)(?:\s|$)", script)
    if match:
        return _as_port(match.group(1))
    match = re.search(r"\bPORT[=:]\s*(\d+)", script)
    if match:
        return _as_port(match.group(1))
    return 0


def _explore_node(repo_root, files, evidence, notes):
    """Node 仓库 —— 启动脚本与端口。

    返回 ``(stack, launch, port)``。
    """
    launch = []
    port = 0
    packages = [item for item in files if os.path.basename(item[0]) == "package.json"]
    if not packages:
        return "node", launch, port

    package = packages[0]
    try:
        payload = json.loads(_read_text(package[1]) or u"{}")
    except Exception:
        payload = {}
    scripts = payload.get("scripts") if isinstance(payload, dict) else None
    scripts = scripts if isinstance(scripts, dict) else {}

    chosen = u""
    for name in _NODE_START_SCRIPTS:
        if name in scripts:
            chosen = name
            break
    if not chosen:
        notes.append(u"package.json 里没找到 dev/serve/start 脚本 —— "
                     u"启动方式要问用户。")
    else:
        launch.append({"command": u"npm run %s" % chosen,
                       "why": u"package.json 的 scripts.%s" % chosen,
                       "source": "detected"})

    port = _port_from_script(scripts.get(chosen) or u"")
    if port:
        evidence.append({"file": package[0],
                         "what": u"scripts.%s 里的端口 %d" % (chosen, port)})

    # 配置文件里的端口 —— vite / vue / nuxt
    if not port:
        for relative, absolute in files:
            base = os.path.basename(relative)
            if base not in ("vite.config.js", "vite.config.ts",
                            "vite.config.mjs", "vue.config.js",
                            "vue.config.ts", "nuxt.config.js",
                            "nuxt.config.ts"):
                continue
            paths = _yaml_paths(_read_text(absolute))
            port_text, port_key = _first_value(paths, ("server.port", "port"))
            if not port_text:
                match = re.search(r"port\s*[:=]\s*(\d+)",
                                  _read_text(absolute))
                port_text = match.group(1) if match else u""
                port_key = "port"
            if port_text:
                port = _as_port(port_text)
                if port:
                    evidence.append({"file": relative,
                                     "what": u"%s=%s" % (port_key, port_text)})
                break
    return "node", launch, port


# ── Python ─────────────────────────────────────────────────────────────


def _explore_python(repo_root, files, evidence, notes):
    """Python 仓库 —— 只认栈与测试入口；端口一般从环境变量来，不猜。"""
    markers = ("pyproject.toml", "requirements.txt", "setup.py", "manage.py")
    found = [item for item in files if os.path.basename(item[0]) in markers]
    if not found:
        return "", []
    notes.append(u"Python 项目 —— 端口/地址通常来自环境变量，探不出来，要问用户。")
    return "python", []


# ── docker-compose ─────────────────────────────────────────────────────


def _explore_compose(files, evidence, notes):
    """docker-compose 的端口映射 —— 给端口候选。"""
    ports = []
    for relative, absolute in files:
        if os.path.basename(relative) not in ("docker-compose.yml",
                                              "docker-compose.yaml"):
            continue
        text = _read_text(absolute)
        for match in re.finditer(r"(\d+):(\d+)", text):
            host = _as_port(match.group(1))
            if host:
                ports.append({"port": host,
                              "file": relative,
                              "mapping": match.group(0)})
                evidence.append({"file": relative,
                                 "what": u"端口映射 %s" % match.group(0)})
                break
    return ports


# ── 端口覆盖能力 ───────────────────────────────────────────────────────
#
# **「探得到端口」不等于「--set server.port 一定生效」**。这里只认有把握的
# 标准机制；自定义 main / 容器镜像一律留 unknown，绝不据此阻止启动。

_SPRING_MAIN_MARKERS = ("@SpringBootApplication", "SpringApplication.run",
                        "new SpringApplicationBuilder")
_CUSTOM_WEB_MARKERS = ("ServerSocket", "com.sun.net.httpserver.HttpServer",
                       "org.eclipse.jetty", "org.apache.catalina",
                       "io.undertow", "WebServer", "HttpServlet")
_CUSTOM_ENTRY_MARKERS = ("InforsuiteWebServer", "new InforsuiteWebServer")


def _command_argv(command):
    """只用于识别命令类型；保留引号内的空格，不执行命令。"""
    try:
        argv = shlex.split(to_text(command).strip(), posix=False)
    except Exception:
        return []
    return [token[1:-1] if len(token) >= 2 and token[0] == token[-1]
            and token[0] in ('"', "'") else token for token in argv]


def _name_of(token):
    return to_text(token).replace("\\", "/").rsplit("/", 1)[-1].lower()


def _skip_prefix_options(tokens, value_options=(), flag_options=()):
    """吃掉包装命令的选项；遇到不认识的选项就放弃识别（宁可 unknown）。"""
    tokens = list(tokens)
    while tokens and tokens[0].startswith("-") and tokens[0] != "-":
        token = tokens.pop(0)
        if token == "--":
            break
        if token in value_options:
            if tokens:
                tokens.pop(0)
            continue
        if token in flag_options or token.startswith("--"):
            continue
        if len(token) > 2 and token[:2] in value_options:
            # ``sudo -uroot`` / ``env -uNAME``。
            continue
        if len(token) > 2 and all(("-" + char) in flag_options
                                  for char in token[1:]):
            continue
        return []
    return tokens


def _unwrap_command_prefixes(argv):
    """定位实际命令，解开环境变量、sudo/call 与 Windows ``cmd /c`` 前缀。"""
    tokens = list(argv or [])
    while tokens:
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            tokens.pop(0)
        if not tokens:
            return []
        name = _name_of(tokens[0])
        if name == "call":
            tokens = tokens[1:]
            continue
        if name == "env":
            tokens = _skip_prefix_options(
                tokens[1:],
                ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"),
                ("-i", "--ignore-environment", "-0", "--null", "-v", "--debug"))
            continue
        if name in ("sudo", "doas"):
            tokens = _skip_prefix_options(
                tokens[1:],
                ("-u", "--user", "-g", "--group", "-h", "--host",
                 "-p", "--prompt", "-C", "--close-from", "-T",
                 "--command-timeout", "-R", "--chroot", "-D", "--chdir",
                 "-r", "--role", "-t", "--type"),
                ("-b", "--background", "-E", "--preserve-env", "-H",
                 "--set-home", "-k", "--reset-timestamp", "-K",
                 "--remove-timestamp", "-n", "--non-interactive", "-S",
                 "--stdin", "-i", "--login"))
            continue
        if name in ("command", "exec", "nohup"):
            tokens = tokens[1:]
            if name == "command" and tokens and tokens[0] in ("-v", "-V"):
                return []  # 只查询命令，不执行。
            value_options = ("-a",) if name == "exec" else ()
            flag_options = ("-p",) if name == "command" else (
                ("-c", "-l") if name == "exec" else ())
            tokens = _skip_prefix_options(tokens, value_options, flag_options)
            continue
        if name in ("cmd", "cmd.exe"):
            for position, token in enumerate(tokens[1:], 1):
                if token.lower() == "/c":
                    inner = tokens[position + 1:]
                    # posix=False 会保留并去掉外层引号；引号内可能是一整段命令。
                    if len(inner) == 1 and re.search(r"\s", inner[0]):
                        inner = _command_argv(inner[0])
                    tokens = inner
                    break
                if not token.startswith("/"):
                    return tokens
            else:
                return tokens
            continue
        return tokens
    return []


def _executable_commands(command):
    """返回各 shell 段解开包装前缀后的 argv，不执行命令。"""
    results = []

    def _visit(argv):
        tokens = _unwrap_command_prefixes(argv)
        if not any(token in ("&&", ";", "||") for token in tokens):
            if tokens:
                results.append(tokens)
            return
        segment = []
        for token in tokens:
            if token in ("&&", ";", "||"):
                if segment:
                    _visit(segment)
                segment = []
            else:
                segment.append(token)
        if segment:
            _visit(segment)

    _visit(_command_argv(command))
    return results


def _java_command_kind(command):
    """识别直接或 ``&&`` 后的 java 启动段，避免 Maven 段遮住 java -jar。"""
    for argv in _executable_commands(command):
        if not argv or _name_of(argv[0]) not in ("java", "java.exe"):
            continue
        if "-jar" in argv[1:]:
            return "java-jar"
        return "java-cp"
    return ""


def _is_container_command(command):
    return any(
        argv and _name_of(argv[0]) in (
            "docker", "docker.exe", "docker-compose", "docker-compose.exe",
            "podman", "podman.exe", "podman-compose", "podman-compose.exe")
        for argv in _executable_commands(command))


def _java_code(text):
    """去掉 Java 注释与字符串字面量，避免注释里的入口标记造成误判。"""
    return re.sub(
        r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
        u" ", text or u"", flags=re.S)


def _project_web_kind(repo_root, files=None):
    """从 pom / Java 入口保守识别标准 Spring Boot 或自定义 web server。"""
    if not repo_root or not os.path.isdir(repo_root):
        return "unknown", ""
    candidates = list(files or [])
    seen = set(relative for relative, _absolute in candidates)
    for item in _walk(repo_root, 8):
        if item[0] not in seen:
            candidates.append(item)
            seen.add(item[0])
    for relative, absolute in candidates:
        if not relative.lower().endswith(".java"):
            continue
        code = _java_code(_read_text(absolute))
        if not code:
            continue
        spring_run = bool(re.search(
            r"\bSpringApplication\s*\.\s*run\s*\(", code))
        spring_run = spring_run or bool(re.search(
            r"\bnew\s+SpringApplicationBuilder\s*\(", code))
        if spring_run:
            continue
        if any(marker in code for marker in _CUSTOM_ENTRY_MARKERS):
            return "custom-web-server", relative
        # 插件和 @SpringBootApplication 都不能掩盖实际自建 Socket 的 main。
        if (re.search(r"\bvoid\s+main\s*\(\s*(?:final\s+)?String\b", code)
                and re.search(r"\bnew\s+(?:[A-Za-z_$][\w$]*\.)*"
                              r"ServerSocket\s*\(", code)):
            return "custom-web-server", relative
    for relative, absolute in candidates:
        if os.path.basename(relative) != "pom.xml":
            continue
        text = re.sub(r"<!--.*?-->", u"", _read_text(absolute), flags=re.S)
        active_plugins = re.sub(r"<pluginManagement>.*?</pluginManagement>", u"",
                                text, flags=re.S)
        if ("spring-boot-maven-plugin" in active_plugins
                or "spring-boot-starter-parent" in text):
            return "spring-boot", relative
    spring_source = ""
    custom_source = ""
    for relative, absolute in candidates:
        if not relative.lower().endswith(".java"):
            continue
        text = _java_code(_read_text(absolute))
        if not spring_source and any(marker in text for marker in _SPRING_MAIN_MARKERS):
            spring_source = relative
        if not custom_source and any(marker in text for marker in _CUSTOM_WEB_MARKERS):
            custom_source = relative
        if spring_source:
            break
    if spring_source:
        return "spring-boot", spring_source
    if custom_source:
        return "custom-web-server", custom_source
    return "unknown", ""


def _jar_is_spring_boot(command, repo_root):
    """只读已有 jar 的 manifest；打包前没有 jar 时返回 False。"""
    for argv in _executable_commands(command):
        if (not argv or _name_of(argv[0]) not in ("java", "java.exe")
                or "-jar" not in argv[1:]):
            continue
        index = argv.index("-jar") + 1
        if index >= len(argv) or not repo_root:
            continue
        jar = argv[index]
        if not os.path.isabs(jar):
            jar = os.path.join(repo_root, jar)
        try:
            with zipfile.ZipFile(jar) as archive:
                manifest = archive.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
        except Exception:
            continue
        if ("org.springframework.boot.loader." in manifest
                or "Spring-Boot-Classes" in manifest):
            return True, jar
    return False, ""


def detect_port_capability(command, repo_root="", files=None):
    """识别**端口覆盖能力**，返回 ``status / kind / mechanism / source / note``。

    ``status`` 只有 ``supported`` 与 ``unknown``：没有证据时宁可 unknown，
    不能把普通 ``java -jar`` 或自定义容器误判成支持 ``server.port``。
    """
    kind = launch_overrides.classify(command or u"")
    if kind == "generic":
        # ``cmd /c "mvn ..."`` 等整体引号命令要先解开包装前缀再分类。
        for argv in _executable_commands(command or u""):
            detected = launch_overrides.classify(u" ".join(argv))
            if detected != "generic":
                kind = detected
                break
    java_kind = _java_command_kind(command or u"")
    if java_kind:
        kind = java_kind
    source = "command"
    note = u""
    if _is_container_command(command or u""):
        kind = "container"
        note = (u"自定义容器的镜像入口、容器内端口参数与映射未知；"
                u"先确认 -p 宿主机端口:容器端口，不能只靠 --set 推断。")
    elif kind == "spring-boot-mvn":
        project_kind, project_source = _project_web_kind(repo_root, files)
        if project_kind == "custom-web-server":
            return {"status": "unknown", "kind": "custom-web-server",
                    "mechanism": u"未知：自定义 web 容器未确认读取 server.port",
                    "source": project_source,
                    "note": u"项目使用 Spring Boot 插件，但入口是自定义 web server；"
                            u"server.port 覆盖可能不生效，请用默认端口或确认程序参数。"}
        return {"status": "supported", "kind": "spring-boot",
                "mechanism": u"Maven -Dspring-boot.run.jvmArguments=\"-Dserver.port=...\"",
                "source": source, "note": u"标准 spring-boot:run 覆盖机制"}
    elif kind in ("java-jar", "java-cp"):
        boot_jar, jar_path = _jar_is_spring_boot(command, repo_root)
        project_kind, project_source = _project_web_kind(repo_root, files)
        if boot_jar:
            kind, source = "spring-boot", jar_path
        elif project_kind == "spring-boot":
            kind, source = "spring-boot", project_source
        elif project_kind == "custom-web-server":
            kind, source = "custom-web-server", project_source
            note = (u"自定义 web server 未确认读取 server.port / SERVER_PORT；"
                    u"先确认 main 的端口参数或环境变量，--set 可能不生效。")
        elif kind == "java-jar":
            note = (u"java -jar 本身不代表应用读取 server.port；"
                    u"需要 jar manifest 或项目入口证明它是标准 Spring Boot。")
        else:
            note = u"自定义 Java 入口的端口覆盖机制未知。"
    elif kind == "generic":
        project_kind, project_source = _project_web_kind(repo_root, files)
        if project_kind != "unknown":
            kind, source = project_kind, project_source
            note = u"自定义启动命令的端口覆盖机制未知，需确认应用实际读取的参数。"

    if kind == "spring-boot":
        mechanism = (u"JVM -Dserver.port=...（位于 -jar / 主类之前）"
                     if java_kind
                     else u"Maven -Dspring-boot.run.jvmArguments=\"-Dserver.port=...\"")
        return {"status": "supported", "kind": kind,
                "mechanism": mechanism, "source": source,
                "note": u"已识别标准 Spring Boot 入口"}
    return {"status": "unknown", "kind": kind,
            "mechanism": u"未知：需确认应用读取的端口参数/环境变量及容器映射",
            "source": source, "note": note or u"没有足够证据，不推断覆盖机制"}


def port_override_warning(capability):
    """自定义容器/Java web server + unknown 时的启动前建议。"""
    capability = capability or {}
    if capability.get("status") != "unknown" or capability.get("kind") not in (
            "container", "custom-web-server"):
        return u""
    if capability.get("kind") == "custom-web-server":
        return (u"**端口覆盖机制未知**：项目入口使用自定义 web server，"
                u"`--set server.port` 可能不生效。请改用配置中的默认端口，"
                u"或确认容器实际读取的程序参数/环境变量后再覆盖；"
                u"不要按未确认的端口盲等 `--wait-url`。")
    return (u"**端口覆盖机制未知**：这是自定义容器，镜像入口、容器内监听参数"
            u"与端口映射尚未确认。建议先确认容器实际读取的端口参数，并用 "
            u"`-p 宿主机端口:容器端口` 做映射；只有确认应用读取 `SERVER_PORT` "
            u"或 `server.port` 后才使用 `--set`。未确认前不按覆盖端口启动，"
            u"避免盲等 `--wait-url`。")


# ── 入口 ───────────────────────────────────────────────────────────────


def _repo_fingerprint(repo_root):
    """仓库 HEAD + 工作区状态指纹；不是 git 仓库返回空（不缓存）。"""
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


def _explore_cache_path(repo_root):
    key = hashlib.md5(os.path.abspath(repo_root).encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), "autobizdevops-explore-%s.json" % key)


def explore_repo(repo_root, kind=""):
    """探索一个仓库 → 候选启动方式 / 端口 / context-path。

    返回 ``{"repoRoot", "kind", "stack", "launch", "port", "contextPath",
    "baseUrl", "portCapability", "evidence", "notes"}``。

    **只读** —— 不执行任何命令。**探不到就留空**，绝不编。
    结果按仓库指纹缓存在临时目录（准备阶段多次调用不重复走仓库）。
    """
    result = {"repoRoot": u"", "kind": kind or u"", "stack": u"",
              "launch": [], "port": 0, "contextPath": u"", "baseUrl": u"",
              "portCapability": {"status": "unknown", "kind": "unknown",
                                 "mechanism": u"未知", "source": "",
                                 "note": u"仓库路径不存在，不推断端口能力"},
              "evidence": [], "notes": []}
    if not repo_root or not os.path.isdir(repo_root):
        result["notes"].append(u"仓库路径不存在或不是目录：%s" % to_text(repo_root))
        return result

    repo_root = os.path.abspath(repo_root)
    fingerprint = _repo_fingerprint(repo_root)
    cache_path = _explore_cache_path(repo_root) if fingerprint else ""
    if cache_path:
        try:
            with io.open(cache_path, encoding="utf-8") as handle:
                cached = json.load(handle)
            if (isinstance(cached, dict) and cached.get("fingerprint") == fingerprint
                    and cached.get("kind") == (kind or "")
                    and isinstance(cached.get("payload"), dict)):
                return cached["payload"]
        except (IOError, OSError, ValueError):
            pass
    result["repoRoot"] = repo_root
    files = _walk(repo_root)
    evidence = result["evidence"]
    notes = result["notes"]

    port = 0
    context = u""

    if any(os.path.basename(item[0]) == "pom.xml" for item in files):
        stack, launch, port, context = _explore_maven(repo_root, files,
                                                       evidence, notes)
        result["stack"] = stack
        result["launch"] = launch
    elif any(os.path.basename(item[0]) == "package.json" for item in files):
        stack, launch, port = _explore_node(repo_root, files, evidence, notes)
        result["stack"] = stack
        result["launch"] = launch
    else:
        stack, launch = _explore_python(repo_root, files, evidence, notes)
        result["stack"] = stack
        result["launch"] = launch

    # compose 的端口只作候选 —— 应用自己的配置优先
    compose = []
    if not port:
        compose = _explore_compose(files, evidence, notes)
        if compose:
            port = compose[0]["port"]
            notes.append(u"端口取自 docker-compose 映射 —— "
                         u"确认一下是不是应用真正监听的端口。")

    # **端口覆盖能力与端口候选分开** —— 有端口证据不代表 --set 能生效。
    capabilities = []
    for item in result["launch"]:
        capability = detect_port_capability(item.get("command"), repo_root, files)
        item["portCapability"] = capability
        capabilities.append(capability)
    capability = next((item for item in capabilities
                       if item.get("status") == "supported"), None)
    if capability is None and capabilities:
        capability = next((item for item in capabilities
                           if item.get("kind") != "unknown"), capabilities[0])
    if capability is None:
        has_container = bool(compose) or any(
            os.path.basename(relative) in ("Dockerfile", "Containerfile")
            for relative, _absolute in files)
        if has_container:
            capability = detect_port_capability("docker compose up", repo_root, files)
        else:
            project_kind, project_source = _project_web_kind(repo_root, files)
            capability = {"status": "unknown", "kind": project_kind,
                          "mechanism": u"未知：需确认应用读取的端口参数/环境变量",
                          "source": project_source,
                          "note": u"没有可识别的启动入口，不推断覆盖机制"}
    result["portCapability"] = capability
    if capability.get("status") == "supported":
        notes.append(u"端口覆盖能力：supported —— %s" % capability.get("mechanism"))
    else:
        notes.append(u"端口覆盖能力：unknown（%s）—— %s；不据此阻止启动。"
                     % (capability.get("kind") or "unknown",
                        capability.get("note") or u"需向用户确认"))

    result["port"] = port
    result["contextPath"] = context
    if port:
        result["baseUrl"] = u"http://localhost:%d%s" % (port, context)
    if cache_path:
        try:
            temp = cache_path + ".tmp"
            with io.open(temp, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "fingerprint": fingerprint,
                    "kind": kind or "",
                    "payload": result,
                }, ensure_ascii=False))
            os.replace(temp, cache_path)
        except (IOError, OSError, ValueError):
            pass
    return result


def summarize(explored):
    """探索结果 → 给人看的几行。"""
    explored = explored or {}
    lines = []
    repo = explored.get("repoRoot") or u"（没路径）"
    lines.append(u"仓库：%s" % repo)
    if explored.get("stack"):
        lines.append(u"  技术栈：%s" % explored["stack"])
    for item in explored.get("launch") or []:
        lines.append(u"  启动候选：`%s` —— %s"
                     % (item.get("command") or u"", item.get("why") or u""))
    capability = explored.get("portCapability") or {}
    lines.append(u"  端口覆盖能力：%s（%s）—— %s"
                 % (capability.get("status") or "unknown",
                    capability.get("kind") or "unknown",
                    capability.get("mechanism") or "未知"))
    if explored.get("port"):
        context = explored.get("contextPath") or u""
        lines.append(u"  端口：%d%s" % (explored["port"],
                                        (u"（context-path：%s）" % context) if context else u""))
        lines.append(u"  baseUrl 候选：%s" % (explored.get("baseUrl") or u""))
    else:
        lines.append(u"  端口：探不到 —— 要问用户")
    for item in explored.get("evidence") or []:
        lines.append(u"  依据：%s —— %s" % (item.get("file") or u"",
                                            item.get("what") or u""))
    for note in explored.get("notes") or []:
        lines.append(u"  · %s" % note)
    return u"\n".join(lines)
