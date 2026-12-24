#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**版本回归测试：新旧版本接口对比**（起两服务 → 打同一批接口 → 落产物）。

基线 = ``git worktree add --detach <dest> HEAD``（**不含本轮未提交改动**；
工作区有未提交的配置文件改动时会提示并写进产物的
``uncommittedConfigNotInBaseline``）；
新侧 = 当前工作区。两侧用**同一条启动命令**、不同 cwd / 端口，
接口清单由 agent 先写 ``review/ab-cases.json`` —— **脚本不猜接口**。

## 用法

```bash
python "<插件根目录>/hooks/ab_compare.py" --feature "<特性名>"
```

可选：``--repo``（默认取 ``review/test-targets.json`` 的 backend.path）、
``--cases``、``--base-ref HEAD``、``--old-port`` / ``--new-port``（默认自动分配）、
``--repeat``（显式给就整轮覆盖清单里的每条 repeat）、``--timeout 30``、``--wait-timeout 600``、``--budget 1800``、
``--command "java -jar ..."``（默认取 backend.launch）、
``--keep-worktree``、``--skip-build``。

**Java / Spring Boot 的端口必须落在 8080~8099** —— 区间外的端口服务起不来。
自动分配只在区间内取；显式给了区间外的端口**直接失败**并提示改用区间内的端口
（或不传端口让脚本自动分配）。

## 退出码

- **0** = 跑完且产物已落（``outcome=完成``；正常业务差异不算失败）；
- **1** = 清单缺失/为空、无比较价值、前置冲突、任一服务没起来、超预算、
  请求/expectStatus 无效或收尾失败。除清单缺失/无比较价值外均尽量落
  ``outcome=未完成`` + ``reason``；无比较价值写 ``blockedClasses.abCompare``。

起实例前检查端口、两端 cwd、启动产物、预算与端口覆盖机制。``finally``
只停本轮新登记的进程；``start`` 异常时按启动前的登记身份补捞。检查 stop
结果后才删 worktree；停止失败会覆盖成功退出码。Ctrl+C 同样走收尾。

只用标准库，**要求 Python 3.7+**。
"""

import concurrent.futures
import io
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import abcompare  # noqa: E402
from board_core.review import buildcache  # noqa: E402
from board_core.review import execution_lease  # noqa: E402
from board_core.review import impact  # noqa: E402
from board_core.review import launch_overrides  # noqa: E402
from board_core.review import netcheck  # noqa: E402
from board_core.review import repoexplore  # noqa: E402
from board_core.review import safewrite  # noqa: E402
from board_core.review import skipped as review_skipped  # noqa: E402
from board_core.review import service_report  # noqa: E402
from board_core.review import services  # noqa: E402
from board_core.review import testexec  # noqa: E402
from board_core.review import testscope  # noqa: E402

OLD_NAME = "backend-ab-old"
NEW_NAME = "backend-ab-new"


def emit(stream, text):
    """写一行并刷出（长任务要看得见进度）。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {
        "feature": "", "project_dir": "", "repo": "", "cases": "",
        "base_ref": "HEAD", "old_port": 0, "new_port": 0,
        # repeat=0 → 用清单里每条用例自己的 repeat；显式给了就整轮覆盖。
        "repeat": 0, "timeout": 30, "wait_timeout": 600, "budget": 1800,
        "command": "", "keep_worktree": False, "skip_build": False,
        "serial_ab_start": False,
    }
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--keep-worktree":
            parsed["keep_worktree"] = True
            index += 1
            continue
        if token == "--skip-build":
            parsed["skip_build"] = True
            index += 1
            continue
        if token == "--serial-ab-start":
            parsed["serial_ab_start"] = True
            index += 1
            continue
        if token in ("--feature", "-f", "--project-dir", "--project", "--repo",
                     "--cases", "--base-ref", "--old-port", "--new-port",
                     "--repeat", "--timeout", "--wait-timeout", "--budget",
                     "--command") and index + 1 < len(argv):
            key = {
                "--feature": "feature", "-f": "feature",
                "--project-dir": "project_dir", "--project": "project_dir",
                "--repo": "repo", "--cases": "cases", "--base-ref": "base_ref",
                "--old-port": "old_port", "--new-port": "new_port",
                "--repeat": "repeat", "--timeout": "timeout",
                "--wait-timeout": "wait_timeout", "--budget": "budget",
                "--command": "command",
            }[token]
            parsed[key] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    for key in ("old_port", "new_port", "repeat", "budget"):
        try:
            parsed[key] = int(parsed[key])
        except Exception:
            parsed[key] = {"old_port": 0, "new_port": 0,
                           "repeat": 0, "budget": 1800}[key]
    for key in ("timeout", "wait_timeout"):
        try:
            parsed[key] = float(parsed[key])
        except Exception:
            parsed[key] = 600.0 if key == "wait_timeout" else 30.0
    return parsed


def resolve_project_dir(args):
    """与 ``start_service.py`` 同一口径：插件工作目录（装 .autobizdevops 的那层）。"""
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if raw:
        if os.path.isabs(raw):
            return os.path.normpath(raw)
        workspace = os.environ.get("PLUGIN_WORKSPACE")
        if workspace:
            return os.path.normpath(os.path.join(workspace, raw))
    for start in (args.get("repo") or "", os.getcwd()):
        current = start or os.getcwd()
        for _level in range(8):
            candidate = os.path.join(current, ".autobizdevops")
            if os.path.isdir(candidate):
                return current
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
    return None


def _targets(feature_dir):
    try:
        return testscope.read_targets(feature_dir)
    except Exception:
        return {}


def _default_repo(feature_dir):
    backend = _targets(feature_dir).get("backend") or {}
    value = backend.get("path") or backend.get("repoRoot") or ""
    return os.path.normpath(value) if value else ""


def _default_command(feature_dir):
    backend = _targets(feature_dir).get("backend") or {}
    value = backend.get("launch") or backend.get("command") or ""
    return value.strip() if isinstance(value, str) else ""


def _backend_cwd(feature_dir, repo, worktree=""):
    """把后端工程路径映射到指定 checkout，保留 git 根内的相对子目录。"""
    backend = _targets(feature_dir).get("backend") or {}
    configured = backend.get("path") or backend.get("repoRoot") or repo
    repo = os.path.abspath(repo)
    configured = os.path.abspath(configured)
    code, output, _error = abcompare._run_git(repo, ["rev-parse", "--show-toplevel"])
    git_root = os.path.abspath(output.strip()) if code == 0 and output.strip() else repo
    try:
        relative = os.path.relpath(configured, git_root)
    except ValueError:
        relative = ""
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        relative = ""
    return os.path.abspath(os.path.join(worktree or git_root, relative))


def _base_urls(cases_file, old_port, new_port):
    """从清单的 baseUrl 取协议 / 主机 / 前缀，端口换成两个实例各自的。"""
    payload, _error = abcompare.read_case_file("", cases_file)
    raw = (payload or {}).get("baseUrl") or "http://localhost:18090"
    parts = urllib.parse.urlsplit(str(raw))
    scheme = (parts.scheme or "http").lower()
    host = parts.hostname or "localhost"
    if scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise ValueError(u"ab-cases.json 的 baseUrl 必须是无用户信息的 http/https 地址")
    try:
        _unused = parts.port
    except Exception:
        raise ValueError(u"ab-cases.json 的 baseUrl 端口不合法")
    if parts.query or parts.fragment:
        raise ValueError(u"ab-cases.json 的 baseUrl 不能带查询参数或 fragment")
    if ":" in host and not host.startswith("["):
        host = "[%s]" % host
    prefix = parts.path.rstrip("/")
    return ("%s://%s:%s%s" % (scheme, host, old_port, prefix),
            "%s://%s:%s%s" % (scheme, host, new_port, prefix))


def _fail_payload(reason, baseline=None, current=None):
    return abcompare.build_payload([], baseline=baseline, current=current,
                                   outcome=abcompare.OUTCOME_INCOMPLETE,
                                   reason=reason)


def _write(feature_dir, payload, sink):
    ok = abcompare.write_payload(feature_dir, payload)
    if ok:
        emit(sink, u"[ab_compare] 产物已落：%s\n" % abcompare.evidence_path(feature_dir))
    else:
        emit(sink, u"[ab_compare] **产物写失败**：%s\n"
             % abcompare.evidence_path(feature_dir))
    return ok


def _service_failure(name, port, record, message):
    """起不来时的话：服务名 / 端口 / 根因 / 该改什么。"""
    detail = (record or {}).get("readyNote") or (record or {}).get("error") \
        or (record or {}).get("stopReason") or message or u"原因未知"
    return (u"服务「%s」（端口 %s）没起来：%s —— "
            u"看 review/logs/service-%s.log 末尾找根因；"
            u"核对 test-targets.json 的 launch / baseUrl，"
            u"必要时用 --command 换成 java -jar 形态。"
            % (name, port, detail, name))


def _text(value):
    return "" if value is None else str(value)


def _read_json(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            payload = json.load(handle)
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _write_blocked(feature_dir, reason, sink):
    """合并写 blockedClasses.abCompare，保留其它未执行类别与用例。

    **版本回归测试不是门禁必需类** —— 它只要求写清「本轮为什么没做」，
    不需要 ``blockedBy``（门禁那套可核对的豁免依据只对门禁类别要求）。
    """
    path = os.path.join(feature_dir, "review", "evidence", "skipped-tests.json")
    payload = _read_json(path)
    cases = payload.get("cases")
    payload["cases"] = cases if isinstance(cases, list) else []
    blocked = payload.get("blockedClasses")
    blocked = dict(blocked) if isinstance(blocked, dict) else {}
    previous = blocked.get(review_skipped.AB_COMPARE_CLASS)
    record = dict(previous) if isinstance(previous, dict) else {}
    record["reason"] = reason
    blocked[review_skipped.AB_COMPARE_CLASS] = record
    payload["blockedClasses"] = blocked
    try:
        safewrite.atomic_write_json(path, payload)
    except Exception as error:
        emit(sink, u"[ab_compare] **阻塞原因写失败**：%s（%s）\n" % (path, error))
        return False
    emit(sink, u"[ab_compare] 无比较价值，已写 blockedClasses.abCompare：%s\n" % path)
    return True


def _budget_problem(started, budget):
    if budget <= 0:
        return u"版本回归测试预算必须大于 0（当前 %s 秒）。" % budget
    remaining = float(budget) - (time.time() - started)
    if remaining < 1:
        return u"版本回归测试剩余预算不足 1 秒（预算 %s 秒），未起服务。" % budget
    return ""


def _registered_service_problem(feature_dir, name):
    """版本回归测试不复用同名残留，也不自动停别人的服务；冲突让调用方先处理。"""
    try:
        record = services.find_service(services.load_registry(feature_dir), name)
    except Exception:
        return ""
    if record and record.get("status") in services.ACTIVE_SERVICE_STATUSES:
        try:
            alive = services.is_alive(record.get("pid"))
        except Exception:
            alive = True
        if alive:
            return (u"版本回归测试服务名「%s」仍有登记的活跃进程（pid %s，状态 %s）；"
                    u"为避免复用或误停，请先确认并用 stop_services.py 显式停止。"
                    % (name, record.get("pid") or 0, record.get("status")))
    return ""


def _port_problem(feature_dir, name, base_url):
    """TCP 占用检查：不等 HTTP，更不会把外部实例误当本轮实例。"""
    occupied = False
    try:
        occupied = netcheck.probe(base_url) == "in-use"
    except Exception:
        pass
    if not occupied:
        try:
            port = urllib.parse.urlsplit(base_url).port
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind(("0.0.0.0", int(port)))
            finally:
                sock.close()
        except Exception:
            occupied = True
    if not occupied:
        return ""
    return (u"服务「%s」的版本回归测试端口已被占用（%s）；冲突立即停止，"
            u"不自动停止外部或残留进程。请确认来源后换 --old-port/--new-port，"
            u"或先用 stop_services.py 显式停止对应登记服务。"
            % (name, base_url))


def _node_command_text(command, cwd):
    """收集 Node 脚本与少量入口源码，确认应用实际读取哪个端口环境变量。"""
    text = command
    package = os.path.join(cwd, "package.json")
    try:
        if os.path.isfile(package):
            with io.open(package, "r", encoding="utf-8-sig") as handle:
                payload = json.load(handle)
            scripts = payload.get("scripts") if isinstance(payload, dict) else {}
            if isinstance(scripts, dict):
                text += "\n" + "\n".join(_text(value) for value in scripts.values())
    except Exception:
        pass
    skipped = set([".git", "node_modules", "target", "build", "dist", "out",
                   "coverage", "__pycache__"])
    scanned = 0
    try:
        for root, dirs, files in os.walk(cwd):
            dirs[:] = [name for name in dirs if name not in skipped]
            for name in files:
                if not name.lower().endswith((".js", ".mjs", ".cjs", ".ts")):
                    continue
                path = os.path.join(root, name)
                try:
                    if os.path.getsize(path) > 512 * 1024:
                        continue
                    with io.open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
                        text += "\n" + handle.read(512 * 1024)
                except Exception:
                    continue
                scanned += 1
                if scanned >= 200:
                    return text
    except Exception:
        pass
    return text


def _java_segment_kind(command):
    """分段后真正的 java 启动方式（``java-jar`` / ``java-cp``），取最后一段。

    **为什么要单独再判一次** —— ``mvn -q -DskipTests package && java -jar x.jar``
    这种命令的**第一个可执行名是 ``mvn``**，只看首个可执行名会判成 ``maven`` →
    端口覆盖机制判成「未知」→ **版本回归测试整类作废、服务一个都不起**。
    真正把应用启动起来的是**最后一段**的 ``java``。
    """
    kinds = []
    for segment in launch_overrides.command_segments(command):
        kind = launch_overrides.classify(segment)
        if kind in ("java-jar", "java-cp"):
            kinds.append(kind)
    return kinds[-1] if kinds else ""


def _launch_plan(command, cwd):
    """返回 ``(端口键, capability, 错误)``；未知机制不盲目等 600 秒。"""
    capability = repoexplore.detect_port_capability(command, cwd)
    kind = launch_overrides.classify(command)
    if kind == "maven":
        # **maven 段后面可能才是真正的启动动作** —— 先按分段再判一次 java，
        # 确认不了才落到「机制未知」，别白白作废整类版本回归测试。
        java_kind = _java_segment_kind(command)
        if java_kind:
            kind = java_kind
    if kind == "container" or capability.get("kind") == "container":
        if capability.get("status") != "supported":
            return "", capability, (
                u"自定义容器的端口覆盖机制未知，版本回归测试不起服务、不盲等 --wait-url；"
                u"请确认镜像入口、容器内监听参数与 -p 映射，或改用 "
                u"java -jar ... --server.port=<端口> 的标准 Spring Boot 启动方式。")
    if kind == "spring-boot-mvn" or kind in ("java-jar", "java-cp"):
        if capability.get("status") != "supported":
            return "", capability, (
                u"Java/Spring 启动方式的端口覆盖机制未确认，版本回归测试不起服务、不盲等 --wait-url；"
                u"自定义 web 容器请改用 java -jar ... --server.port=<端口>，"
                u"或先确认应用实际读取的端口参数。")
        application_args = command
        if kind == "spring-boot-mvn":
            # launch_overrides 会合并/替换这两个值里已有的 server.port；
            # 只有落在应用参数区的固定 --server.port 才会压过 JVM 属性。
            application_args = re.sub(
                r"-Dspring-boot\.run\.(?:arguments|jvmArguments)="
                r"(?:\"[^\"]*\"|'[^']*'|\S+)", "", command)
        if re.search(r"--server\.port(?:=|\s+)\d+", application_args):
            return "", capability, (
                u"启动命令写死了 --server.port，双实例会落到同一端口；"
                u"请去掉固定端口参数后由版本回归测试分别覆盖。")
        return "server.port", capability, ""
    if kind == "node":
        text = _node_command_text(command, cwd)
        if re.search(r"--port(?:=|\s+)\d+", text) \
                or re.search(r"(?:^|[\s;&])[\"']?(?:PORT|SERVER_PORT)=\d+"
                             r"[\"']?(?:\s|$)", text):
            return "", capability, (
                u"Node 启动命令/脚本写死了端口，环境变量无法可靠覆盖；"
                u"请改成读取 PORT 或 SERVER_PORT 的启动方式。")
        key = "server.port" if re.search(r"\bSERVER_PORT\b", text) else "port"
        return key, capability, ""
    return "", capability, (
        u"启动方式的端口覆盖机制未知（%s），版本回归测试不起服务、不盲等 --wait-url；"
        u"请给出标准 Spring Boot/Java 或读取 PORT/SERVER_PORT 的 Node 启动命令。"
        % (kind or "unknown"))


# **Java 项目的版本回归测试端口区间** —— 服务只认 8080~8099，落在区间外就起不来。
JAVA_PORT_RANGE = abcompare.JAVA_PORT_RANGE


def _is_java_start(command, capability):
    """是不是 Java / Spring Boot 启动 —— 决定端口要不要落在 8080~8099。"""
    kind = launch_overrides.classify(command or u"")
    if kind in ("spring-boot-mvn", "java-jar", "java-cp", "maven"):
        return True
    return (capability or {}).get("kind") in ("spring-boot", "java-jar", "java-cp")


def _java_ports(old_port, new_port):
    """Java 的版本回归测试端口必须落在 8080~8099。

    - **显式给了区间外的端口 → 抛 ``ValueError``** —— 上层直接失败，不静默改写；
    - **没给的端口 → 在区间内分配**。

    返回 ``(旧端口, 新端口)``；区间内没有空位抛 ``RuntimeError``。
    """
    low, high = JAVA_PORT_RANGE
    for label, port in ((u"旧实例", old_port), (u"新实例", new_port)):
        if port and not abcompare.in_port_range(port, low, high):
            raise ValueError(u"%s端口 %s 不在允许的 %d~%d 区间"
                             % (label, port, low, high))
    reserved = [port for port in (old_port, new_port) if port]
    picked = {"old": old_port, "new": new_port}
    for key in ("old", "new"):
        if not picked[key]:
            picked[key] = abcompare.free_port_in_range(low, high, exclude=reserved)
            reserved.append(picked[key])
    return picked["old"], picked["new"]


def _command_tokens(command):
    """按 **Windows 规则** 拆命令成 token（引号成对，引号内空格保留）。

    **为什么不用 ``shlex.split(posix=False)``** —— 它**不做引号配对**：
    ``java -Dexec.args="java -jar foo" -jar target/app.jar`` 会被切成
    ``['java', '-Dexec.args="java', '-jar', 'foo', '-jar', 'target/app.jar']``，
    ``-jar`` 命中了**引号里那个**，jar 路径取成 ``foo`` → 误报
    「可运行 jar 不存在」，而 jar 实际是存在的。
    """
    return [token.strip('"').strip("'")
            for token in launch_overrides.windows_argv(command)]


def _jar_path(tokens):
    """``-jar`` 后面的 jar 路径 —— 取**最后一个**合法的 ``-jar``。

    ``java -Dexec.args="java -jar foo" -jar target/app.jar`` 里，引号中的那个
    ``-jar`` **不是启动参数**（Windows 解析后它属于前一个 ``-D`` 参数的内容），
    真正的 ``-jar`` 紧跟其后、jar 路径就在它的下一个 token。
    """
    fallback = ""
    for index in range(len(tokens) - 1, -1, -1):
        if tokens[index] != "-jar":
            continue
        if index + 1 >= len(tokens):
            continue
        candidate = tokens[index + 1]
        if not candidate:
            continue
        if candidate.lower().endswith(".jar"):
            return candidate
        if not fallback:
            fallback = candidate
    return fallback


def _split_classpath(classpath):
    """classpath 串 → 条目列表；**``;`` 与 ``:`` 都算分隔符**。

    **为什么两种分隔符都要认** —— Windows 上 ``os.pathsep`` 是 ``;``，
    但用户手写 classpath 时常常用 POSIX 风格的 ``:``
    （例如 ``target/classes:lib/*``）。只认 ``;`` 会把整串当成一个路径 →
    永远判「classpath 里没有可运行产物」。

    **盘符要保护** —— ``C:\\libs\\a.jar`` 里的冒号不是分隔符，
    所以先把 ``盘符:`` 换成带占位符的形式，切完再还原。
    """
    text = _text(classpath)
    protected = re.sub(r"(?i)([A-Za-z]):(?=[\\/])", "\\1\x00", text)
    entries = re.split(r"[;:]", protected)
    return [item.replace("\x00", ":").strip() for item in entries if item.strip()]


def _inside(path, directory):
    try:
        left = os.path.normcase(os.path.abspath(path))
        right = os.path.normcase(os.path.abspath(directory))
        return os.path.commonpath([left, right]) == right
    except Exception:
        return False


def _artifact_problem(command, cwd, label):
    """确认该 cwd 下确有对应启动入口；--skip-build 不豁免产物检查。"""
    kind = launch_overrides.classify(command)
    if kind in ("spring-boot-mvn", "maven"):
        marker = os.path.join(cwd, "pom.xml")
        if not os.path.isfile(marker):
            return u"%s启动目录缺少 pom.xml：%s" % (label, marker)
        return ""
    if kind == "node":
        marker = os.path.join(cwd, "package.json")
        if not os.path.isfile(marker):
            return u"%s启动目录缺少 package.json：%s" % (label, marker)
        return ""
    if kind == "java-jar":
        tokens = _command_tokens(command)
        jar = _jar_path(tokens)
        if not jar:
            return u"%s java -jar 命令缺少 jar 路径" % label
        absolute = jar if os.path.isabs(jar) else os.path.join(cwd, jar)
        if not _inside(absolute, cwd):
            return (u"%s jar 必须位于各自启动 cwd 内，不能共用 cwd 外的同一个产物：%s"
                    % (label, jar))
        if not os.path.isfile(absolute):
            return (u"%s可运行 jar 不存在：%s —— 请先在基线 worktree/当前工程构建，"
                    u"或用相对路径的 java -jar 启动命令" % (label, absolute))
        return ""
    if kind == "java-cp":
        tokens = _command_tokens(command)
        classpath = ""
        for index, token in enumerate(tokens[:-1]):
            if token in ("-cp", "-classpath"):
                classpath = tokens[index + 1]
                break
        if not classpath:
            return u"%s java -cp 命令缺少可检查的 classpath" % label
        found = False
        for entry in _split_classpath(classpath):
            if "*" in entry:
                entry = entry.split("*", 1)[0].rstrip("/\\") or "."
            absolute = entry if os.path.isabs(entry) else os.path.join(cwd, entry)
            if _inside(absolute, cwd) and os.path.exists(absolute):
                found = True
                break
        if not found:
            return (u"%s classpath 中没有 cwd 内可运行的产物：%s —— "
                    u"**基线 worktree 与当前工程都要先构建产物**"
                    u"（版本回归测试两侧是各自独立的目录，产物不会互相共享）；"
                    u"classpath 里的路径是相对各自 cwd 解析的"
                    % (label, classpath))
    return ""


def _ensure_build_artifacts(feature_dir, cwd, backend, label, timeout,
                            skip_build, sink):
    """恢复缓存；未命中且允许构建时，构建并登记基线/当前产物。"""
    config = buildcache.artifact_config(backend)
    if not config.get("artifacts"):
        return True
    try:
        if buildcache.restore(feature_dir, "backend", cwd, backend):
            emit(sink, u"[ab_compare] %s已从构建缓存恢复产物。\n" % label)
            return True
    except Exception as error:
        emit(sink, u"[ab_compare] %s构建缓存恢复失败：%s\n" % (label, error))
    if all(_inside(os.path.join(cwd, path), cwd)
           and os.path.isfile(os.path.join(cwd, path))
           for path in config["artifacts"]):
        try:
            buildcache.record(feature_dir, "backend", cwd, backend,
                              build_command="；".join(config["commands"]))
            emit(sink, u"[ab_compare] %s已有产物，已登记构建缓存。\n" % label)
            return True
        except ValueError as error:
            emit(sink, u"[ab_compare] %s产物不可用：%s\n" % (label, error))
            return False
        except Exception as error:
            emit(sink, u"[ab_compare] %s产物登记失败，继续使用现有产物：%s\n"
                 % (label, error))
            return True
    if skip_build:
        emit(sink, u"[ab_compare] %s缓存未命中，--skip-build 拒绝构建。\n" % label)
        return False
    if not config.get("commands"):
        emit(sink, u"[ab_compare] %s缓存未命中且没有构建命令。\n" % label)
        return False
    result = testexec.run_compile(
        feature_dir, cwd, commands=config["commands"], timeout=timeout,
        budget_seconds=timeout, write_evidence=False)
    commands = result.get("commands") or []
    ok = bool(commands) and not result.get("failed") \
        and not result.get("terminatedCount") \
        and all(item.get("exitCode") == 0 and not item.get("timedOut")
                for item in commands)
    if not ok:
        emit(sink, u"[ab_compare] %s构建失败，未启动服务。\n" % label)
        return False
    try:
        buildcache.record(feature_dir, "backend", cwd, backend,
                          build_command="；".join(config["commands"]))
    except ValueError as error:
        emit(sink, u"[ab_compare] %s构建成功但产物不可用：%s\n" % (label, error))
        return False
    except Exception as error:
        emit(sink, u"[ab_compare] %s构建成功但产物登记失败，继续启动：%s\n"
             % (label, error))
        return True
    emit(sink, u"[ab_compare] %s构建完成并登记缓存。\n" % label)
    return True


def _current_info(command, current_cwd, old_port, new_port, capability=None):
    return {"port": new_port, "oldPort": old_port, "newPort": new_port,
            "command": command, "cwd": current_cwd,
            "portCapability": capability or {},
            "portRange": list(JAVA_PORT_RANGE)}


def _registered_service(feature_dir, name):
    try:
        return services.find_service(services.load_registry(feature_dir), name)
    except Exception:
        return None


def _service_registration_identity(record):
    """只比启动身份，不把等待期间的 lastUsedAt / ready 回写误判成新服务。"""
    record = record if isinstance(record, dict) else {}
    return tuple(_text(record.get(key)) for key in ("pid", "token", "startedAt"))


def _stop_succeeded(result):
    """services.stop 的返回不只看调用成功，还要看它是否真的停掉。"""
    if not isinstance(result, tuple) or len(result) != 2:
        return False
    text = _text(result[1])
    # 失败标记优先于计数：一次 stop 可能包含多条记录，不能因有成功的就忽略失败。
    if any(word in text for word in ("没停掉", "stop-failed", "锁没抢到")):
        return False
    try:
        if int(result[0] or 0) > 0:
            return True
    except Exception:
        return False
    return "没有需要停的服务" in text


def _recover_round_services(feature_dir, started_services, start_registrations):
    """补捞 start 已登记但返回前抛错的本轮进程，绝不碰启动前原登记。"""
    for name in (OLD_NAME, NEW_NAME):
        if name in started_services or name not in start_registrations:
            continue
        record = _registered_service(feature_dir, name)
        if not record:
            continue
        try:
            pid = int(record.get("pid") or 0)
        except Exception:
            pid = 0
        if pid > 0 and _service_registration_identity(record) \
                != start_registrations[name]:
            started_services.append(name)


def _cleanup_services(feature_dir, names, sink):
    failures = []
    for name in reversed(names):
        try:
            result = services.stop(feature_dir, name=name,
                                   reason="版本回归测试结束", force=True)
            if _stop_succeeded(result):
                emit(sink, u"[ab_compare] 已停服务 %s\n" % name)
            else:
                detail = _text(result[1]) if isinstance(result, tuple) else _text(result)
                message = u"停止服务 %s 失败：%s" % (name, detail or u"stop 未确认结果")
                failures.append(message)
                emit(sink, u"[ab_compare] **%s**；请用 stop_services.py --name %s --force 处理。\n"
                     % (message, name))
        except Exception as error:
            message = u"停止服务 %s 异常：%s" % (name, error)
            failures.append(message)
            emit(sink, u"[ab_compare] **%s**；请用 stop_services.py --name %s --force 处理。\n"
                 % (message, name))
    return failures


def run(feature_dir, options, sink=None):
    """编排整轮版本回归测试 → 退出码。``options`` 见 :func:`parse_args`。"""
    sink = sink or sys.stdout
    feature = options.get("feature") or os.path.basename(os.path.normpath(feature_dir))
    project_dir = options.get("project_dir") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(feature_dir))))
    repo = options.get("repo") or _default_repo(feature_dir)
    try:
        with execution_lease.acquire(feature_dir, feature=feature,
                                     project_dir=project_dir, repo_root=repo):
            return _run_unleased(feature_dir, options, sink)
    except execution_lease.ExecutionLeaseBusy as error:
        emit(sink, u"[ab_compare] 没跑：%s\n" % error)
        _write(feature_dir, _fail_payload(str(error)), sink)
        return 1


def _run_unleased(feature_dir, options, sink=None):
    sink = sink or sys.stdout
    started = time.time()
    cases_file = options.get("cases") or abcompare.cases_path(feature_dir)
    cases, skipped_cases, error = abcompare.read_cases_full(feature_dir, cases_file)
    if error:
        emit(sink, u"[ab_compare] 没跑：%s\n" % error)
        return 1
    emit(sink, u"[ab_compare] 用例清单：%s（%d 条）\n" % (cases_file, len(cases)))
    if skipped_cases:
        # **逐条不合规的用例：跳过并留痕**，不连累同文件里其它合法用例。
        for item in skipped_cases:
            emit(sink, u"[ab_compare] 跳过用例「%s」：%s\n"
                 % (item.get("name") or "", item.get("reason") or "不合规"))
        emit(sink, u"[ab_compare] %d 条用例不合规已跳过，其余 %d 条照跑。\n"
             % (len(skipped_cases), len(cases)))

    # 无价值清单必须在要求 repo/command、建 worktree、起服务之前短路。
    impact_payload = impact.read_impact(feature_dir)
    impact_backend = impact_payload.get("backend") if isinstance(impact_payload, dict) else None
    changed_apis = impact_backend.get("changedApis") \
        if isinstance(impact_backend, dict) else []
    case_payload, _case_error = abcompare.read_case_file(feature_dir, cases_file)
    try:
        path_prefix = urllib.parse.urlsplit(
            _text((case_payload or {}).get("baseUrl") or "")).path.rstrip("/")
    except Exception:
        path_prefix = ""
    value_reason = abcompare.comparison_value_block(cases, changed_apis, path_prefix)
    if value_reason:
        emit(sink, u"[ab_compare] 没跑：%s\n" % value_reason)
        _write_blocked(feature_dir, value_reason, sink)
        return 1

    repo = options.get("repo") or _default_repo(feature_dir)
    targets = _targets(feature_dir)
    backend = targets.get("backend") if isinstance(targets, dict) else {}
    backend = backend if isinstance(backend, dict) else {}
    explicit_command = options.get("command") or ""
    command = explicit_command or _default_command(feature_dir)
    if not explicit_command:
        command = buildcache.launch_command(backend) or command
    if not repo or not command:
        missing = []
        if not repo:
            missing.append(u"--repo（或 review/test-targets.json 的 backend.path）")
        if not command:
            missing.append(u"--command（或 backend.launch）")
        reason = u"没给 %s —— 脚本不猜仓库和启动命令。" % u" / ".join(missing)
        emit(sink, u"[ab_compare] 没跑：%s\n" % reason)
        _write(feature_dir, _fail_payload(reason), sink)
        return 1

    # **基线从 HEAD 建，看不到未提交的配置改动** —— 先把事实说出来，别让 401 /
    # 数据差异被误判成代码问题。不改基线语义（新旧只差代码）。
    uncommitted_configs = abcompare.uncommitted_config_changes(repo)
    if uncommitted_configs:
        emit(sink, u"[ab_compare] **工作区有未提交的配置改动，基线（%s）里没有它们**：%s\n"
             % (options.get("base_ref") or "HEAD",
                u"、".join(item["file"] for item in uncommitted_configs)))
        emit(sink, u"[ab_compare] 新旧两侧会按不同配置启动：需要两侧都生效就先提交，"
                     u"或用启动覆盖参数；本次写进 differential-test.json 的 "
                     u"uncommittedConfigNotInBaseline。\n")

    def _annotate(payload):
        """把「未提交配置没进基线」这件事写进产物（所有出口都带上）。"""
        if uncommitted_configs:
            payload["uncommittedConfigNotInBaseline"] = [
                dict(item) for item in uncommitted_configs]
        return payload

    def preflight_failure(reason, current=None):
        emit(sink, u"[ab_compare] 没跑：%s\n" % reason)
        _write(feature_dir, _annotate(_fail_payload(reason, current=current)), sink)
        return 1

    try:
        old_port = int(options.get("old_port") or 0)
        new_port = int(options.get("new_port") or 0)
        budget = float(options.get("budget", 1800))
        wait_timeout = float(options.get("wait_timeout", 600))
        request_timeout = float(options.get("timeout", 30))
    except Exception:
        return preflight_failure(u"端口、预算或超时参数不是合法数字。")
    if wait_timeout <= 0 or request_timeout <= 0:
        return preflight_failure(u"--wait-timeout 与 --timeout 必须大于 0。")
    budget_reason = _budget_problem(started, budget)
    if budget_reason:
        return preflight_failure(budget_reason)

    current_cwd = _backend_cwd(feature_dir, repo)
    if not os.path.isdir(current_cwd):
        reason = u"后端工程目录不存在：%s —— 核对 backend.path 与 --repo。" % current_cwd
        return preflight_failure(reason)
    if not explicit_command and buildcache.artifact_config(backend).get("artifacts"):
        remaining = max(1, int(budget - (time.time() - started)))
        if not _ensure_build_artifacts(
                feature_dir, current_cwd, backend, u"当前工程", remaining,
                bool(options.get("skip_build")), sink):
            return preflight_failure(u"当前工程构建产物不可用，详见上方原因。")
    # **端口策略要先定** —— 启动方式判定出 Java 时，端口必须落在 8080~8099。
    port_key, capability, launch_error = _launch_plan(command, current_cwd)
    if _is_java_start(command, capability):
        try:
            old_port, new_port = _java_ports(old_port, new_port)
        except ValueError as error:
            return preflight_failure(
                u"Java 项目的版本回归测试端口必须在 %d~%d 之间：%s。"
                u"区间外的端口服务起不来 —— 请改用区间内的端口，"
                u"或不传 --old-port/--new-port 让脚本在区间内自动分配。"
                % (JAVA_PORT_RANGE[0], JAVA_PORT_RANGE[1], _text(error)))
        except RuntimeError as error:
            return preflight_failure(
                u"Java 项目的版本回归测试端口必须在 %d~%d 之间：%s"
                % (JAVA_PORT_RANGE[0], JAVA_PORT_RANGE[1], _text(error)))
    elif not old_port or not new_port:
        reserved = [port for port in (old_port, new_port) if port]
        for port in (old_port, new_port):
            if not port:
                allocated = abcompare.free_port(exclude=reserved)
                reserved.append(allocated)
                if not old_port:
                    old_port = allocated
                else:
                    new_port = allocated
    if old_port == new_port:
        return preflight_failure(u"新旧端口不能相同（%s）。" % old_port)
    if any(port < 1 or port > 65535 for port in (old_port, new_port)):
        return preflight_failure(u"版本回归测试端口必须在 1–65535 之间（旧=%s，新=%s）。"
                                 % (old_port, new_port))
    try:
        old_base, new_base = _base_urls(cases_file, old_port, new_port)
    except Exception as error:
        return preflight_failure(_text(error))

    current_info = _current_info(command, current_cwd, old_port, new_port, capability)
    if launch_error:
        return preflight_failure(launch_error, current_info)
    artifact_error = _artifact_problem(command, current_cwd, u"当前工程")
    if artifact_error:
        return preflight_failure(artifact_error, current_info)
    for name, base in ((OLD_NAME, old_base), (NEW_NAME, new_base)):
        conflict = _registered_service_problem(feature_dir, name) or _port_problem(
            feature_dir, name, base)
        if conflict:
            return preflight_failure(conflict, current_info)

    baseline = {}
    baseline_cwd = ""
    started_services = []
    start_registrations = {}
    worktree = ""
    payload = None
    exit_code = 1
    try:
        emit(sink, u"[ab_compare] 建基线 worktree：%s @ %s\n"
             % (repo, options.get("base_ref") or "HEAD"))
        baseline = abcompare.create_worktree(
            repo, options.get("base_ref") or "HEAD",
            abcompare.default_worktree_dest(repo, options.get("feature") or "ab"))
        worktree = baseline["worktree"]
        execution_lease.update_manifest(
            feature_dir, worktree=worktree,
            repoRoot=os.path.abspath(repo) if repo else "")
        baseline_cwd = _backend_cwd(feature_dir, repo, worktree)
        if not os.path.isdir(baseline_cwd):
            raise RuntimeError(
                u"基线 worktree 里找不到后端工程目录：%s —— "
                u"git 仓库根与 backend.path 不是同一层；核对相对子路径。"
                % baseline_cwd)
        if os.path.normcase(os.path.abspath(baseline_cwd)) \
                == os.path.normcase(os.path.abspath(current_cwd)):
            raise RuntimeError(u"新旧实例 cwd 相同，无法形成独立版本对比：%s" % current_cwd)
        if not explicit_command and buildcache.artifact_config(backend).get("artifacts"):
            remaining = max(1, int(budget - (time.time() - started)))
            if not _ensure_build_artifacts(
                    feature_dir, baseline_cwd, backend, u"基线 worktree", remaining,
                    bool(options.get("skip_build")), sink):
                raise RuntimeError(u"基线 worktree 构建产物不可用，详见上方原因。")
        baseline_key, baseline_capability, baseline_launch_error = _launch_plan(
            command, baseline_cwd)
        if baseline_launch_error:
            raise RuntimeError(baseline_launch_error)
        if baseline_key != port_key:
            raise RuntimeError(u"新旧工程的端口覆盖机制不一致，拒绝起服务。")
        current_info["baselineCwd"] = baseline_cwd
        current_info["portOverrideKey"] = port_key
        current_info["baselinePortCapability"] = baseline_capability
        artifact_error = _artifact_problem(command, baseline_cwd, u"基线 worktree")
        if artifact_error:
            raise RuntimeError(artifact_error)
        emit(sink, u"[ab_compare] 基线就绪：%s（%s），启动 cwd=%s\n"
             % (baseline["commit"], worktree, baseline_cwd))
        if options.get("skip_build"):
            emit(sink, u"[ab_compare] 基线按 --skip-build 处理；仍会检查启动入口/产物存在。\n")

        for name, _cwd, _port, base in (
                (OLD_NAME, baseline_cwd, old_port, old_base),
                (NEW_NAME, current_cwd, new_port, new_base)):
            start_registrations[name] = _service_registration_identity(
                _registered_service(feature_dir, name))
            conflict = _port_problem(feature_dir, name, base)
            if conflict:
                raise RuntimeError(conflict)

        output_lock = threading.Lock()

        def _progress(name, seconds):
            with output_lock:
                emit(sink, u"[ab_compare]   %s 还在等（%s 秒）…\n"
                     % (name, seconds))

        def _start_one(name, cwd, port, base):
            budget_reason = _budget_problem(started, budget)
            if budget_reason:
                return {"name": name,
                        "record": {"pid": 0, "status": "failed",
                                   "error": budget_reason},
                        "message": budget_reason}
            remaining = max(0.1, budget - (time.time() - started))
            with output_lock:
                emit(sink, u"[ab_compare] 起服务 %s：端口 %s，cwd=%s，覆盖 %s=%s\n"
                     % (name, port, cwd, port_key, port))
            try:
                record, message = services.start(
                    feature_dir, name, command, cwd=cwd,
                    wait_url=base,
                    wait_timeout=min(wait_timeout, remaining),
                    overrides=[(port_key, str(port))],
                    on_progress=lambda seconds, _name=name: _progress(_name, seconds),
                    show_popup=False)
            except Exception as error:
                record = {"pid": 0, "status": "failed", "error": str(error)}
                message = str(error)
            return {"name": name, "record": record or {}, "message": message}

        starts = ((OLD_NAME, baseline_cwd, old_port, old_base),
                  (NEW_NAME, current_cwd, new_port, new_base))
        if options.get("serial_ab_start"):
            start_results = []
            for item in starts:
                result = _start_one(*item)
                start_results.append(result)
                if not result["record"].get("ready"):
                    break
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(_start_one, *item) for item in starts]
                start_results = [future.result() for future in futures]

        for item in start_results:
            try:
                pid = int(item["record"].get("pid") or 0)
            except Exception:
                pid = 0
            if pid > 0:
                started_services.append(item["name"])

        failure_reason = ""
        for item in start_results:
            name = item["name"]
            cwd = baseline_cwd if name == OLD_NAME else current_cwd
            port = old_port if name == OLD_NAME else new_port
            record = item["record"]
            message = item["message"]
            if not record.get("ready"):
                failure_reason = _service_failure(name, port, record, message)
                break
            record_cwd = record.get("cwd")
            record_port = record.get("port")
            if record_cwd and os.path.normcase(os.path.abspath(record_cwd)) \
                    != os.path.normcase(os.path.abspath(cwd)):
                failure_reason = (u"服务「%s」返回的 cwd=%s 与本轮 %s 不一致，"
                                  u"拒绝比对。" % (name, record_cwd, cwd))
                break
            if record_port and _text(record_port) != _text(port):
                failure_reason = (u"服务「%s」返回的端口=%s 与本轮 %s 不一致，"
                                  u"拒绝比对。" % (name, record_port, port))
                break
            emit(sink, u"[ab_compare] 服务 %s 就绪（等了 %s 秒）\n"
                 % (name, record.get("waitedSeconds", 0)))

        if failure_reason:
            emit(sink, u"[ab_compare] **%s**\n" % failure_reason)
            payload = _fail_payload(failure_reason, baseline=baseline,
                                    current=current_info)
        else:
            comparisons = []
            skipped = []
            reason = ""
            for index, case in enumerate(cases):
                remaining = budget - (time.time() - started)
                if remaining < 1:
                    skipped = [item["name"] for item in cases[index:]]
                    reason = (u"整轮预算 %s 秒用尽，%d 条用例没跑（%s）。"
                              % (int(budget), len(skipped), u"、".join(skipped)))
                    emit(sink, u"[ab_compare] **%s**\n" % reason)
                    break
                repeat = int(options.get("repeat") or case["repeat"])
                emit(sink, u"[ab_compare] 用例 %d/%d：%s（%s %s，旧 → 新各 %d 次）\n"
                     % (index + 1, len(cases), case["name"], case["method"],
                        case["path"], repeat))
                comparison = abcompare.compare_case(
                    case, old_base, new_base, repeat=repeat,
                    timeout=min(request_timeout, max(0.1, remaining)))
                comparisons.append(comparison)
                if comparison["oldError"] or comparison["newError"] \
                        or not comparison.get("expectMatched", True):
                    emit(sink, u"[ab_compare]   请求无效：旧=%s 新=%s；本轮将判未完成。\n"
                         % (comparison["oldError"] or comparison.get("oldExpectMatched"),
                            comparison["newError"] or comparison.get("newExpectMatched")))
            if time.time() - started > budget:
                reason = (reason + u"；" if reason else "") + \
                    u"整轮实际耗时超出 %s 秒预算。" % int(budget)
            payload = abcompare.build_payload(
                comparisons, baseline=baseline, current=current_info,
                outcome=abcompare.OUTCOME_INCOMPLETE if reason else abcompare.OUTCOME_DONE,
                reason=reason, skipped=skipped, skipped_cases=skipped_cases)
            diffs = len(payload["diffs"])
            slower = len(payload["timing"]["slower"])
            emit(sink, u"[ab_compare] 比对完成：%d 条中 %d 条不一致，%d 条明显变慢\n"
                 % (len(comparisons), diffs, slower))
            exit_code = 0 if payload["outcome"] == abcompare.OUTCOME_DONE else 1
    except KeyboardInterrupt:
        emit(sink, u"[ab_compare] 被中断，正在收尾（只清理本轮登记进程 / worktree）。\n")
        payload = _fail_payload(u"用户中断版本回归测试。", baseline=baseline,
                                current=current_info)
        exit_code = 1
    except Exception as error:
        emit(sink, u"[ab_compare] 跑挂了：%s\n" % error)
        payload = _fail_payload(u"版本回归测试执行异常：%s" % error, baseline=baseline,
                                current=current_info)
        exit_code = 1
    finally:
        _recover_round_services(feature_dir, started_services, start_registrations)
        cleanup_failures = _cleanup_services(feature_dir, started_services, sink)
        service_report.write_service_log(feature_dir)
        if worktree and not options.get("keep_worktree") and not cleanup_failures:
            try:
                removed = abcompare.remove_worktree(repo, worktree)
                if removed:
                    execution_lease.update_manifest(feature_dir, worktree="")
                    emit(sink, u"[ab_compare] 已清理 worktree：%s\n" % worktree)
                else:
                    cleanup_failures.append(u"清理 worktree 失败：%s" % worktree)
                    emit(sink, u"[ab_compare] **清理 worktree 失败**：%s\n" % worktree)
            except Exception as error:
                cleanup_failures.append(u"清理 worktree 异常：%s" % error)
                emit(sink, u"[ab_compare] **清理 worktree 失败**：%s\n" % error)
        if cleanup_failures:
            if payload is None:
                payload = _fail_payload(u"；".join(cleanup_failures), baseline=baseline,
                                        current=current_info)
            payload["outcome"] = abcompare.OUTCOME_INCOMPLETE
            cleanup_reason = u"收尾未完成：%s" % u"；".join(cleanup_failures)
            payload["reason"] = (payload.get("reason") + u"；" + cleanup_reason) \
                if payload.get("reason") else cleanup_reason
            execution_lease.update_manifest(feature_dir, status="cleanup_pending")
            exit_code = 1

    if payload is None:
        payload = _fail_payload(u"版本回归测试未执行。", baseline=baseline, current=current_info)
        exit_code = 1
    if not _write(feature_dir, _annotate(payload), sink):
        exit_code = 1
    return exit_code


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[ab_compare] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature) \
        if project_dir else ""
    if not feature_dir or not os.path.isdir(feature_dir):
        emit(sys.stderr, "[ab_compare] 认不出 feature 目录（%s）—— "
                         "给 --project-dir 或 PROJECT_DIR。\n" % feature_dir)
        return 1
    args["feature"] = feature
    return run(feature_dir, args)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        emit(sys.stderr, "[ab_compare] 脚本出错：%s\n" % error)
        raise SystemExit(1)
