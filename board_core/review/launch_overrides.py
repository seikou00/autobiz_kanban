# -*- coding: utf-8 -*-
"""**启动参数覆盖** —— 让「临时改一个变量」真的改到**应用**身上。

## 为什么要有这个模块

改一个配置（端口 / 数据库地址 / profile）最常见的写法是往启动命令后面
加 ``-Dkey=value``。**对 Spring Boot 的 Maven 启动，这多半不生效**::

    mvn spring-boot:run -Dserver.port=18091

这里的 ``-D`` 建的是 **Maven 自己的 user property**，而 spring-boot 插件
默认**把应用 fork 到另一个 JVM** 去跑 —— **Maven 命令行上的属性不会
自动传进那个 JVM**，应用照样按 ``application.yml`` 启动。

结果就是：应用起来了，但**监听的端口 / 连的库还是配置文件里那个** →
插件等 ``--wait-url`` 等不到 → agent 判定「启动失败」→ 反复重试。

## 优先级（Spring Boot 的配置来源，高 → 低）

1. **命令行参数** ``--server.port=18091``
2. **系统属性** ``-Dserver.port=18091``（JVM 启动参数）
3. 环境变量
4. ``application-{profile}.yml``
5. ``application.yml``

**系统属性已经高于配置文件** —— 用对写法就能覆盖。

## 各启动方式的正确写法（本模块就按这个翻译）

| 启动方式 | 覆盖写法 | 说明 |
|---|---|---|
| ``mvn spring-boot:run`` | ``-Dspring-boot.run.jvmArguments="-Dserver.port=18091"`` | 系统属性；fork 出去的 JVM 拿得到 |
| 同上，**但命令里已有 ``fork=false``** | ``-Dspring-boot.run.arguments="--server.port=18091"`` | **fork=false 时 jvmArguments 会被忽略**，只能走应用参数 |
| 同上（命令里已有 ``spring-boot.run.arguments``） | 合并进已有的 ``--server.port=18091`` | 命令行参数，优先级更高 |
| ``java -jar app.jar`` | ``java -Dserver.port=18091 -jar app.jar`` | ``-D`` 必须写在 ``-jar`` 之前 |
| ``java -cp ... Main`` | ``java -Dserver.port=18091 -cp ... Main`` | ``-D`` 必须写在主类之前 |
| ``npm run dev`` / ``node x.js`` | 环境变量 ``SERVER_PORT=18091`` | 进程环境变量 |

## fork=false 时 jvmArguments 会被忽略（Spring Boot 原文）

Spring Boot 2.x 的 ``AbstractRunMojo`` 对 ``spring-boot.run.jvmArguments``
的说明是：*"JVM arguments that should be associated with **the forked
process**"*。fork=false 时应用跑在 **Maven 自己的 JVM** 里，
插件会打出 *"Fork mode disabled, ignoring JVM argument(s)"* 的警告
—— **这些参数一个都进不了应用**。

所以命令里已经写了 ``-Dspring-boot.run.fork=false`` 时，覆盖必须走
``spring-boot.run.arguments``（应用参数，``--k=v``）。
写进 ``jvmArguments`` 等于**什么都没改** → 端口还是 YAML 里那个 →
插件等 ``--wait-url`` 等不到 → 看着像「启动失败」。

## 为什么默认用 ``spring-boot.run.jvmArguments`` 而不是 ``spring-boot.run.arguments``

**默认（fork 开着）** 用 ``jvmArguments``：

- ``jvmArguments`` 是**一个字符串**（多个值空格分隔），从 1.1.0 起一直稳定；
- ``arguments`` 在不同版本里类型不同（2.x 是 ``String[]``、逗号分隔；
  3.4+ 变成 ``commandlineArguments`` 这个 ``String``）—— **多个属性时
  分隔语义会变**，容易踩坑。

**但 fork=false 时反过来** —— ``jvmArguments`` 整个失效，只能用
``arguments``。本模块按命令里的 fork 状态自动选通道（见
:func:`_fork_disabled`）。

只用标准库，**要求 Python 3.7+**。
"""

import re

# 已知端口类配置键 —— 用来做「覆盖到底生效没有」的校验
PORT_KEYS = ("server.port", "port", "server.tomcat.port", "management.server.port")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return str(value)


# ── 解析用户给的覆盖 ───────────────────────────────────────────────────

def parse_pairs(items):
    """把 ``["server.port=18091", ...]`` 解析成 ``[(key, value), ...]``。

    也接受已经是 ``(key, value)`` 形状的列表（内部调用时用）。

    - 没有 ``=`` 的按「空值」处理（``--foo`` → ``foo=``）；
    - 空串 / ``None`` 直接跳过；
    - **后写的覆盖先写的**（同一个 key 出现两次，取最后一个）。
    """
    pairs = []
    if not items:
        return pairs
    if isinstance(items, (bytes, str)):
        items = [items]
    for item in items:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            key = _text(item[0]).strip()
            value = _text(item[1]).strip()
            if not key:
                continue
            pairs.append((key, value))
            continue
        text = _text(item).strip()
        if not text:
            continue
        if "=" in text:
            key, value = text.split("=", 1)
        else:
            key, value = text, ""
        key = key.strip()
        if not key:
            continue
        pairs.append((key, value.strip()))
    # **同 key 取最后一个** —— 顺序即优先级
    merged = []
    index = {}
    for key, value in pairs:
        if key in index:
            merged[index[key]] = (key, value)
        else:
            index[key] = len(merged)
            merged.append((key, value))
    return merged


# ── 判定启动方式 ───────────────────────────────────────────────────────

def _tokens(command):
    """粗拆命令成 token —— **只用来判类型，不用来重建命令**。"""
    text = _text(command).strip()
    if not text:
        return []
    try:
        import shlex
        return shlex.split(text, posix=False)
    except Exception:
        return text.split()


def windows_argv(command):
    """按 **Windows 命令行规则** 解析 argv —— 引号成对，引号内的空格保留。

    **为什么不能用 ``shlex.split(posix=False)``** —— 它**不做引号配对**。
    ``java -Dexec.args="java -jar foo" -jar target/app.jar`` 会被切成::

        ['java', '-Dexec.args="java', '-jar', 'foo', '-jar', 'target/app.jar']

    ``-jar`` 命中了**引号里那个**，真正的 jar 路径 ``target/app.jar`` 被丢掉，
    后面按 jar 路径找产物时就会误报「可运行 jar 不存在」—— 而 jar 明明在。

    Windows 的规则是：引号成对出现，**引号内的空格属于同一个参数**，
    引号本身不留在参数里（``"a b"`` → ``a b``）。这里就按这套规则解析。
    """
    text = _text(command)
    argv = []
    current = []
    quote = ""
    for char in text:
        if quote:
            # 引号内的内容原样保留（空格也算），引号本身丢掉。
            if char == quote:
                quote = ""
            else:
                current.append(char)
            continue
        if char in ('"', "'"):
            quote = char
            continue
        if char in " \t\r\n":
            if current:
                argv.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        argv.append("".join(current))
    return argv


def command_segments(command):
    """把一条命令按 ``&&`` / ``||`` / ``;`` 切成若干段（只切分，不改内容）。

    **为什么必须分段** —— ``mvn -q -DskipTests package && java -jar target/app.jar``
    这种命令里，**真正把应用启动起来的是最后一段**（``java -jar``），但命令的
    **第一个可执行名是 ``mvn``**。只按首个可执行名判定 → 整条命令被当成
    ``maven`` → 端口覆盖机制判成「未知」→ 版本回归测试整类作废（服务都不起）。

    引号里的 ``&&`` / ``||`` / ``;`` **不算分隔符**
    （例如 ``-Dexec.args="a && b"`` 是一整个参数）。
    """
    text = _text(command)
    segments = []
    current = []
    quote = ""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in ('"', "'"):
            quote = char
            current.append(char)
            index += 1
            continue
        pair = text[index:index + 2]
        if pair in ("&&", "||"):
            segments.append("".join(current))
            current = []
            index += 2
            continue
        if char == ";":
            segments.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    segments.append("".join(current))
    return [item.strip() for item in segments if item.strip()]


def _basename(token):
    text = _text(token).strip('"')
    text = text.replace("\\", "/")
    return text.rsplit("/", 1)[-1].lower()


def _classify_segment(command):
    """判定**单段**命令的启动方式（不分段的老逻辑）。"""
    tokens = _tokens(command)
    if not tokens:
        return "generic"
    names = [_basename(token) for token in tokens]
    # **mvn spring-boot:run** —— 目标名在 token 里（``-pl`` / ``-f`` 都会跳过）
    joined = " ".join(names)
    if "mvn" in names or "mvn.cmd" in names or "mvnw" in names:
        if "spring-boot:run" in joined or "spring-boot:start" in joined:
            return "spring-boot-mvn"
        return "maven"
    for name in names:
        if name.startswith("java"):
            if "-jar" in tokens:
                return "java-jar"
            if "-cp" in tokens or "-classpath" in tokens:
                return "java-cp"
            return "java-cp"
    if "npm" in names or "npx" in names or "node" in names or "yarn" in names \
            or "pnpm" in names:
        return "node"
    return "generic"


def classify(command):
    """判定启动方式 —— 决定覆盖参数该翻译成什么形态。

    返回：``spring-boot-mvn`` / ``java-jar`` / ``java-cp`` / ``maven`` /
    ``node`` / ``generic``。

    **按 ``&&`` / ``||`` / ``;`` 分段后再判定**（见 :func:`command_segments`）：
    真正启动应用的往往是**最后一段**（``mvn package && java -jar x.jar``），
    只取首个可执行名会把启动动作遮住 —— 那正是版本回归测试整类作废的根因。

    **单段命令的判定结果与以前完全一致**（``java -jar`` → ``java-jar``、
    ``mvn spring-boot:run`` → ``spring-boot-mvn``、``npm ...`` → ``node``）。
    """
    segments = command_segments(command)
    if not segments:
        return "generic"
    kinds = [_classify_segment(segment) for segment in segments]
    # **从后往前找** —— 启动动作通常写在最后（先构建、后启动）。
    for kind in reversed(kinds):
        if kind in ("java-jar", "java-cp", "spring-boot-mvn"):
            return kind
    if len(kinds) == 1:
        return kinds[0]
    # 多段但没有 java / spring-boot 启动段 → 退回整条命令的老判定（保持兼容）。
    return _classify_segment(command)


# ── 键 → 环境变量名 ────────────────────────────────────────────────────

def env_name(key):
    """配置键 → 环境变量名（``server.port`` → ``SERVER_PORT``）。"""
    text = _text(key).strip()
    text = re.sub(r"[^0-9a-zA-Z]+", "_", text)
    return text.upper().lstrip("_")


# ── 命令改写 ───────────────────────────────────────────────────────────

def _replace_existing(command, pattern, new_value):
    """命令里已经有 ``pattern``（例如 ``-Dserver.port=``）→ 换成新值。"""
    return re.sub(pattern, new_value, command, count=1)


def _has_spring_arguments(command):
    return "spring-boot.run.arguments" in command


def _has_spring_jvm_arguments(command):
    return "spring-boot.run.jvmArguments" in command


def _fork_disabled(command):
    """命令里是不是**已经关掉了 fork**（``-Dspring-boot.run.fork=false``）。

    **这是覆盖翻译的关键前提** —— ``spring-boot.run.jvmArguments`` 是
    「**fork 出去的那个 JVM**」的启动参数（Spring Boot 2.x 的
    ``AbstractRunMojo`` 原文：*"JVM arguments that should be associated
    with the forked process"*）。fork=false 时应用跑在 **Maven 自己的 JVM**
    里，**jvmArguments 会被直接忽略**（插件自己会打
    *"Fork mode disabled, ignoring JVM argument(s)"* 的警告）。

    所以命令里已经写了 ``fork=false`` 时，覆盖**必须**走
    ``spring-boot.run.arguments``（应用参数，优先级最高），
    写进 jvmArguments 等于**什么都没改** —— 端口不动，
    插件等 ``--wait-url`` 等不到，看着像「启动失败」。

    **只认 Maven 层的属性** —— 嵌套在引号里的 ``jvmArguments`` 字符串
    里出现 ``fork`` 字样不算数。
    """
    try:
        import shlex
        argv = shlex.split(_text(command).strip(), posix=False)
    except Exception:
        argv = _text(command).strip().split()
    tokens = [token[1:-1] if len(token) >= 2 and token[0] == token[-1]
              and token[0] in "\"'"
              else token
              for token in argv]
    for index, token in enumerate(tokens):
        if token == "-Dspring-boot.run.fork" and index + 1 < len(tokens):
            if tokens[index + 1].strip().lower() == "false":
                return True
            continue
        if token.startswith("-Dspring-boot.run.fork="):
            if token.split("=", 1)[1].strip().lower() == "false":
                return True
            continue
        if token == "--define" and index + 1 < len(tokens):
            value = tokens[index + 1]
            if value.startswith("spring-boot.run.fork="):
                if value.split("=", 1)[1].strip().lower() == "false":
                    return True
    return False


def _merge_into_spring_arguments(command, pairs):
    """把覆盖合并进命令里**已有的** ``spring-boot.run.arguments``。

    命令行参数的优先级比系统属性还高 —— 用户已经写了这个形式就尊重它。
    """
    pattern = re.compile(
        r"(-Dspring-boot\.run\.arguments=)(\"[^\"]*\"|'[^']*'|\S*)")
    match = pattern.search(command)
    if not match:
        return command, []
    raw = match.group(2)
    quoted = raw[:1] in ('"', "'")
    inner = raw[1:-1] if quoted else raw
    pieces = [item for item in inner.split() if item]
    added = []
    for key, value in pairs:
        arg = "--%s=%s" % (key, value)
        replaced = False
        for index, piece in enumerate(pieces):
            if piece.startswith("--%s=" % key):
                pieces[index] = arg
                replaced = True
                break
        if not replaced:
            pieces.append(arg)
            added.append(arg)
    joined = " ".join(pieces)
    if quoted:
        new_raw = '"%s"' % joined
    else:
        new_raw = joined
    new_command = command[:match.start(2)] + new_raw + command[match.end(2):]
    notes = []
    if added:
        notes.append("覆盖已合并进命令里已有的 "
                     "-Dspring-boot.run.arguments（命令行参数，优先级最高）：%s"
                     % " ".join(added))
    else:
        notes.append("命令里已有的 -Dspring-boot.run.arguments 已就地更新")
    return new_command, notes


def _add_spring_arguments(command, pairs, extra=None):
    """命令里**没有** ``spring-boot.run.arguments`` → 追加一份。

    **用应用参数（``--k=v``）而不是 JVM 参数（``-Dk=v``）** ——
    应用参数的优先级高于系统属性，且**不受 fork 影响**
    （fork=false 时 jvmArguments 会被直接忽略）。

    ``extra`` —— 从别处救回来的应用参数（例如 ``jvmArguments`` 里被
    fork=false 忽略掉的内容）。**``pairs`` 优先**（覆盖优先级更高）。
    """
    pieces = list(extra or [])
    for key, value in pairs:
        argument = "--%s=%s" % (key, value)
        replaced = False
        for index, piece in enumerate(pieces):
            if piece.startswith("--%s=" % key):
                pieces[index] = argument
                replaced = True
                break
        if not replaced:
            pieces.append(argument)
    arguments = " ".join(pieces)
    new_command = command + ' -Dspring-boot.run.arguments="%s"' % arguments
    notes = [
        "覆盖已加为 -Dspring-boot.run.arguments=\"%s\""
        "（应用参数，优先级最高，且 fork=false 时也生效）" % arguments,
    ]
    return new_command, notes


def _merge_into_spring_jvm_arguments(command, pairs):
    """把覆盖合并进命令里**已有的** ``spring-boot.run.jvmArguments``。"""
    pattern = re.compile(
        r"(-Dspring-boot\.run\.jvmArguments=)(\"[^\"]*\"|'[^']*'|\S*)")
    match = pattern.search(command)
    if not match:
        return command, []
    raw = match.group(2)
    quoted = raw[:1] in ('"', "'")
    inner = raw[1:-1] if quoted else raw
    pieces = [item for item in inner.split() if item]
    added = []
    for key, value in pairs:
        arg = "-D%s=%s" % (key, value)
        replaced = False
        for index, piece in enumerate(pieces):
            if piece.startswith("-D%s=" % key):
                pieces[index] = arg
                replaced = True
                break
        if not replaced:
            pieces.append(arg)
            added.append(arg)
    joined = " ".join(pieces)
    new_raw = ('"%s"' % joined) if quoted else joined
    new_command = command[:match.start(2)] + new_raw + command[match.end(2):]
    notes = []
    if added:
        notes.append("覆盖已合并进命令里已有的 "
                     "-Dspring-boot.run.jvmArguments：%s" % " ".join(added))
    else:
        notes.append("命令里已有的 -Dspring-boot.run.jvmArguments 已就地更新")
    return new_command, notes


# ── fork=false 时把 jvmArguments 的内容救回来 ──────────────────────────


def _jvm_arguments_tokens(command):
    """命令里 ``spring-boot.run.jvmArguments`` 的值 → token 列表。"""
    pattern = re.compile(
        r"-Dspring-boot\.run\.jvmArguments=(\"[^\"]*\"|'[^']*'|\S*)")
    match = pattern.search(command)
    if not match:
        return []
    raw = match.group(1)
    quoted = raw[:1] in ('"', "'")
    inner = raw[1:-1] if quoted else raw
    return [item for item in inner.split() if item]


def jvm_arguments_to_app_arguments(command):
    """``jvmArguments`` 里的内容 → 应用参数（``--k=v``）与丢弃项。

    ## 为什么必须转

    **fork=false 时 ``spring-boot.run.jvmArguments`` 整段被 Spring Boot
    忽略**（它会打印 *"Fork mode disabled, ignoring JVM argument(s)"*）——
    不只是端口，**profile 也一起丢**。

    丢掉 profile 的后果很隐蔽：应用按**默认 profile** 启动 → 连的是
    **另一个库** → 造数写进 A 库、页面查 B 库 → 页面必然是空的。
    这正是「执行过程没按启动时的配置办事」的典型形态。

    ## 怎么转

    - ``-Dkey=value`` → ``--key=value``（Spring Boot 的**应用参数**，
      优先级高于配置文件，fork 与否都生效）；
    - **不是** ``-D`` 开头的（``-Xmx512m`` 这类纯 JVM 参数）→ **转不了**，
      返回在 ``dropped`` 里，由调用方**如实告诉用户**（不能默默丢）。

    返回 ``(应用参数列表, 丢弃项列表)``。
    """
    app_arguments = []
    dropped = []
    for token in _jvm_arguments_tokens(command):
        if token.startswith("-D") and len(token) > 2:
            body = token[2:]
            if "=" not in body:
                # ``-Dfoo``（只有键没有值）—— 转成 ``--foo``
                app_arguments.append("--%s" % body)
                continue
            key, value = body.split("=", 1)
            if not key:
                continue
            app_arguments.append("--%s=%s" % (key, value))
            continue
        dropped.append(token)
    return app_arguments, dropped


def _java_insert(command, pairs, notes):
    """把 ``-Dk=v`` 插到 ``java`` 之后（= JVM 参数区）。

    JVM 参数必须写在 ``-jar`` / 主类之前 —— 写在后面会被当成应用参数。

    **在原串上定位插入**，不 split/join 重拼 ——
    重拼会把 ``"C:\\Program Files\\java.exe"`` 这种带空格的引号路径弄坏。
    """
    tokens = list(re.finditer(r'"[^"]*"|\S+', command))
    index = None
    for position, match in enumerate(tokens):
        if _basename(match.group(0)).startswith("java"):
            index = position
            break
    if index is None:
        return command, notes
    args = []
    for key, value in pairs:
        arg = "-D%s=%s" % (key, value)
        # **已有的同 key 参数就地替换**（不要出现两个 server.port）
        pattern = re.compile(r"-D%s=" % re.escape(key))
        found = pattern.search(command)
        if found:
            end = command.find("=", found.start())
            # 值的结束：下一个空格或行尾
            tail = command.find(" ", end)
            if tail < 0:
                tail = len(command)
            command = command[:found.start()] + arg + command[tail:]
        else:
            args.append(arg)
    if not args:
        notes.append("命令里已经有同名的 -D 参数，已就地替换")
        return command, notes
    insert_at = tokens[index].end()
    command = command[:insert_at] + " " + " ".join(args) + command[insert_at:]
    notes.append("覆盖已作为 JVM 系统属性插入（写在 -jar / 主类之前）：%s"
                 % " ".join(args))
    return command, notes


def _node_prefix(command, pairs, windows, notes):
    """node / npm → **环境变量**。

    Windows 用 ``set "K=V" && ...``，POSIX 用 ``K=V ...``。
    """
    exports = []
    for key, value in pairs:
        exports.append("%s=%s" % (env_name(key), value))
    if not exports:
        return command, notes
    if windows:
        prefix = "".join('set "%s" && ' % item for item in exports)
    else:
        prefix = "".join("%s " % item for item in exports)
    notes.append("覆盖已转成环境变量（node 进程读环境变量）：%s"
                 % " ".join(exports))
    return prefix + command, notes


def apply(command, pairs, windows=None):
    """把覆盖翻译进启动命令。

    返回 ``(新命令, 说明列表)``。**说明列表要说清覆盖是怎么加进去的** ——
    agent 与用户都要能看见「这个变量到底以什么形式传进去的」，
    否则「改了没生效」根本无从查起。
    """
    command = _text(command).strip()
    notes = []
    if not command:
        return command, notes
    pairs = parse_pairs(pairs)
    if not pairs:
        return command, notes
    if windows is None:
        import os
        windows = (os.name == "nt")

    kind = classify(command)

    if kind == "spring-boot-mvn":
        # **fork=false 时 jvmArguments 会被忽略** —— 覆盖必须走应用参数。
        # 这一条是「改了端口没生效、看着像启动失败」的根因。
        fork_off = _fork_disabled(command)
        if _has_spring_arguments(command):
            new_command, notes = _merge_into_spring_arguments(command, pairs)
        elif fork_off:
            # **命令里原有的 jvmArguments 在 fork=false 下会被整段忽略** ——
            # 不只是端口，profile 也会丢（应用改用默认 profile → 连另一个库）。
            # 这里把它们**救回应用参数**，转不了的（如 -Xmx）如实说出来。
            rescued, dropped = jvm_arguments_to_app_arguments(command)
            new_command, notes = _add_spring_arguments(command, pairs,
                                                       extra=rescued)
            if rescued:
                notes.append("命令里原有的 -Dspring-boot.run.jvmArguments "
                             "在 fork=false 下会被忽略，已转成应用参数保住：%s"
                             % " ".join(rescued))
            if dropped:
                notes.append("这些 JVM 参数在 fork=false 下**没有对应通道**"
                             "、已失效（fork=false 时应用跑在 Maven 自己的 JVM 里）："
                             "%s" % " ".join(dropped))
            notes.append("注意：命令里已经用 -Dspring-boot.run.fork=false 关掉了 fork —— "
                         "此时 spring-boot.run.jvmArguments 会被 Spring Boot 直接忽略"
                         "（应用跑在 Maven 自己的 JVM 里），所以覆盖改用 "
                         "spring-boot.run.arguments（应用参数）")
        elif _has_spring_jvm_arguments(command):
            new_command, notes = _merge_into_spring_jvm_arguments(command, pairs)
        else:
            args = " ".join("-D%s=%s" % (key, value) for key, value in pairs)
            new_command = command + ' -Dspring-boot.run.jvmArguments="%s"' % args
            notes.append(
                "覆盖已加为 -Dspring-boot.run.jvmArguments=\"%s\""
                "（fork 出去的 JVM 才拿得到；系统属性优先级高于 "
                "application.yml）" % args)
            notes.append("注意：不能写成 -Dserver.port=xxx —— "
                         "那是 Maven 自己的 user property，fork 出去的应用拿不到")
        return new_command, notes

    if kind in ("java-jar", "java-cp"):
        new_command, notes = _java_insert(command, pairs, notes)
        return new_command, notes

    if kind == "node":
        new_command, notes = _node_prefix(command, pairs, windows, notes)
        return new_command, notes

    if kind == "maven":
        args = " ".join("-D%s=%s" % (key, value) for key, value in pairs)
        new_command = command + " " + args
        notes.append("覆盖已加为 Maven user property：%s" % args)
        notes.append("提醒：普通 Maven 目标不会把 user property 传给 "
                     "fork 出去的应用 —— 若是 spring-boot:run 请改用 "
                     "-Dspring-boot.run.jvmArguments")
        return new_command, notes

    args = " ".join("-D%s=%s" % (key, value) for key, value in pairs)
    new_command = command + " " + args
    notes.append("启动方式认不出来，覆盖已追加到命令尾部：%s（可能不生效）"
                 % args)
    return new_command, notes


# ── 校验用：覆盖里的端口 ───────────────────────────────────────────────

def port_of_pairs(pairs):
    """覆盖里指定的端口（认不出来返回空串）。"""
    pairs = parse_pairs(pairs)
    for key, value in pairs:
        if key in PORT_KEYS:
            text = _text(value).strip()
            if text.isdigit():
                return text
    return ""
