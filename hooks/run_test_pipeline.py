#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按依赖并行执行 test 节点的构建、服务、探针、单测与版本回归测试阶段。"""

import collections
import hashlib
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import xml.etree.ElementTree as ElementTree

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import abcompare  # noqa: E402
from board_core.review import cmdutil  # noqa: E402
from board_core.review import buildcache  # noqa: E402
from board_core.review import execution_lease  # noqa: E402
from board_core.review import pipeline_state  # noqa: E402
from board_core.review import probe  # noqa: E402
from board_core.review import process  # noqa: E402
from board_core.review import safewrite  # noqa: E402
from board_core.review import skipped as review_skipped  # noqa: E402
from board_core.review import testexec  # noqa: E402
from board_core.review import testpipeline  # noqa: E402
from board_core.review import testscope  # noqa: E402
from board_core.review import timeline  # noqa: E402

DEFAULT_BUDGET = 5400
# 与 run_tests.py 的 TEST_TIMEOUT（1800s）对齐 —— 600s 会杀掉合法的多模块 Maven 测试。
DEFAULT_TEST_TIMEOUT = 1800
DEFAULT_TEST_BUDGET = 1800
DEFAULT_COMPILE_TIMEOUT = 1200
# 与 start_service.py / services.py 的默认等待（600s）对齐：冷启动慢的项目 300s 不够。
DEFAULT_SERVICE_TIMEOUT = 600
DEFAULT_AB_BUDGET = 900
DEFAULT_SEGMENT_SECONDS = 1800
MAX_SEGMENT_SECONDS = 1900
# 日志文件不可写时的内存兜底（字符）—— 只留尾巴，不攒全文。
LOG_TAIL_CHARS = 200000

#: 单测节点预算账的锁 —— 节点在调度线程里跑、记账在事件回调里，两边都要动它。
_TEST_BUDGET_LOCK = threading.Lock()

#: 单测证据盖章与合并的锁 —— 并发节点同时合并会互相覆盖。
_TEST_EVIDENCE_LOCK = threading.Lock()

#: 编译证据合并的锁 —— 与单测侧同一把锁即可（两边的合并不在同一临界区里）。
_BUILD_EVIDENCE_LOCK = threading.Lock()

#: **探针证据超过这个秒数就当过期** —— 门禁本身用 300 秒，
#: 这里留 60 秒余量，避免「差几秒过期」时白跑一次刷新。
PROBE_REFRESH_MAX_AGE_SECONDS = 240

#: **探针刷新的锁与状态** —— 并发的单测节点同时发现探针过期时，
#: 只让第一个去刷新，其余的直接用刷新后的证据（别起 N 次探针）。
_PROBE_REFRESH_LOCK = threading.Lock()
_PROBE_REFRESH_STATE = {"refreshed": False}


def emit(stream, text):
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {
        "feature": "", "project_dir": "", "repo": "",
        "budget": DEFAULT_BUDGET, "test_timeout": DEFAULT_TEST_TIMEOUT,
        "test_budget": DEFAULT_TEST_BUDGET,
        "compile_timeout": DEFAULT_COMPILE_TIMEOUT,
        "service_timeout": DEFAULT_SERVICE_TIMEOUT,
        "probe_timeout": 10, "ab_budget": DEFAULT_AB_BUDGET,
        "segment_seconds": DEFAULT_SEGMENT_SECONDS, "resume": False,
        "reset_budget": False,
        "compile": False, "only_failed": False, "no_ab": False,
        "no_ab_parallel": False, "serial_services": False,
        "serial_compile": False, "serial_ab_start": False,
        "serial_tests": False, "dry_run": False,
        "test_cmds": [], "compile_cmds": [],
        # **阶段** —— 看板把「编译 + 起服务」放进了测试准备节点，把
        # 「定向单测 + 版本回归测试」放进了后面的定向测试节点，于是同一套
        # 编排要能分两段跑：
        # - ``prepare``：只编译 + 起服务（产出 compile.txt / processes.json）；
        # - ``test``：只探针 + 定向单测 + 版本回归测试（复用准备阶段已起好的服务）；
        # - ``all``：老口径，一段跑完（手动入口与回退流程用）。
        "phase": "all",
    }
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("--feature", "--project-dir", "--project", "--repo") \
                and index + 1 < len(argv):
            key = {"--project": "project_dir"}.get(
                token, token[2:].replace("-", "_"))
            parsed[key] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--phase" and index + 1 < len(argv):
            phase = (argv[index + 1] or "").strip().lower()
            if phase not in ("all", "prepare", "test"):
                raise ValueError("--phase 只能是 all / prepare / test")
            parsed["phase"] = phase
            index += 2
            continue
        if token in ("--budget", "--test-timeout", "--test-budget",
                     "--compile-timeout", "--service-timeout", "--probe-timeout",
                     "--ab-budget", "--segment-seconds") and index + 1 < len(argv):
            key = token[2:].replace("-", "_")
            try:
                parsed[key] = int(argv[index + 1].strip())
            except ValueError:
                raise ValueError("%s 必须是整数" % token)
            index += 2
            continue
        if token in ("--test-cmd", "--compile-cmd") and index + 1 < len(argv):
            key = "test_cmds" if token == "--test-cmd" else "compile_cmds"
            parsed[key].append(argv[index + 1].strip())
            index += 2
            continue
        if token == "--compile":
            parsed["compile"] = True
        elif token == "--only-failed":
            parsed["only_failed"] = True
        elif token == "--no-ab":
            parsed["no_ab"] = True
        elif token == "--no-ab-parallel":
            parsed["no_ab_parallel"] = True
        elif token == "--serial-services":
            parsed["serial_services"] = True
        elif token == "--serial-compile":
            parsed["serial_compile"] = True
        elif token == "--serial-ab-start":
            parsed["serial_ab_start"] = True
        elif token == "--serial-tests":
            parsed["serial_tests"] = True
        elif token == "--resume":
            parsed["resume"] = True
        elif token == "--reset-budget":
            parsed["reset_budget"] = True
        elif token == "--dry-run":
            parsed["dry_run"] = True
        index += 1
    for key in ("budget", "test_timeout", "test_budget", "compile_timeout",
                "service_timeout", "probe_timeout", "ab_budget", "segment_seconds"):
        if parsed[key] <= 0:
            raise ValueError("--%s 必须大于 0" % key.replace("_", "-"))
    if parsed["segment_seconds"] > MAX_SEGMENT_SECONDS:
        raise ValueError("--segment-seconds 不能超过 %d" % MAX_SEGMENT_SECONDS)
    return parsed


def resolve_project_dir(args):
    raw = (args.get("project_dir") or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    return os.path.normpath(os.path.join(workspace, raw)) if workspace else None


def _read_json(path):
    try:
        with io.open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _atomic_json(path, payload):
    safewrite.atomic_write_json(path, payload)
    return path


def _log_path(feature_dir, node_id):
    directory = os.path.join(feature_dir, "review", "logs")
    try:
        os.makedirs(directory)
    except OSError:
        pass
    safe = "".join(char if char.isalnum() or char in "-_" else "-"
                   for char in node_id)
    return os.path.join(directory, "pipeline-%s.log" % safe)


def _write_log(path, text):
    if not path:
        return
    try:
        with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text or "")
    except OSError:
        pass


def _run_cli(argv, timeout, cwd="", log_path="", prefix=""):
    timeout = max(1, int(timeout or 60))
    # **实时透传子进程输出** —— 起服务等就绪可能好几分钟（默认 300 秒），
    # 不透传的话这段时间用户看不到任何反馈，像是卡死了。
    # 输出**边读边写日志**：全量攒在内存里再落盘，遇到刷屏的子进程会打满内存。
    handle = None
    if log_path:
        try:
            directory = os.path.dirname(log_path)
            if directory:
                try:
                    os.makedirs(directory)
                except OSError:
                    pass
            handle = io.open(log_path, "w", encoding="utf-8", newline="\n")
        except OSError:
            handle = None
    tail = collections.deque()
    tail_chars = [0]
    # **并发节点的输出会交错** —— 每行加 ``[节点 id]`` 前缀才归因得清。
    # 日志文件本身是**每个节点一份**（``pipeline-<节点>.log``），不加前缀。
    label = u"[%s] " % prefix if prefix else u""

    def _on_line(text):
        if not text:
            return
        line = text if text.endswith("\n") else text + "\n"
        if handle is not None:
            try:
                handle.write(line)
            except (OSError, ValueError):
                pass
        else:
            # 日志文件写不了时只留尾巴 —— 兜底用，不无限攒。
            tail.append(line)
            tail_chars[0] += len(line)
            while len(tail) > 1 and tail_chars[0] > LOG_TAIL_CHARS:
                tail_chars[0] -= len(tail.popleft())
        try:
            sys.stdout.write(label + line)
            sys.stdout.flush()
        except Exception:
            pass

    result = {}
    try:
        result = cmdutil.run_argv([sys.executable] + list(argv), cwd=cwd,
                                  timeout=timeout, full=False, on_line=_on_line)
    finally:
        if handle is not None:
            try:
                handle.flush()
                handle.close()
            except (OSError, ValueError):
                pass
    fallback = result.get("output") or ""
    if handle is None:
        _write_log(log_path, u"".join(tail) or fallback)
    else:
        # 命令没起来/一个字没输出时，run_argv 的说明也要进日志。
        try:
            if os.path.getsize(log_path) == 0 and fallback:
                _write_log(log_path, fallback)
        except OSError:
            pass
    return {
        "ok": result.get("exitCode") == 0 and not result.get("timedOut"),
        "exitCode": result.get("exitCode"),
        "timedOut": bool(result.get("timedOut")),
        "logPath": log_path or None,
    }


def _common_args(args):
    values = ["--feature", args["feature"], "--project-dir", args["project_dir"]]
    return values


# ── 失败原因回填 ────────────────────────────────────────────────────────
#
# **失败不能只剩一个退出码 + 日志路径** —— 报告页与时间线里要能直接看到
# 「为什么失败」，否则每轮都得人去翻日志。


def _reason_text(*parts):
    """把几段说明拼成一句原因（空段丢掉）。"""
    items = []
    for part in parts:
        text = str(part or "").strip()
        if text and text not in items:
            items.append(text)
    return u"；".join(items)


def _service_failure_reason(feature_dir, name):
    """服务节点失败 → 从登记表里读回这条服务的根因。"""
    try:
        from board_core.review import services
        registry = services.load_registry(feature_dir)
    except Exception:
        return ""
    for item in services.services_of(registry):
        if item.get("name") != name:
            continue
        status = str(item.get("status") or "").strip()
        parts = []
        if status:
            parts.append(u"登记状态 %s" % status)
        if item.get("ready") is False:
            parts.append(u"未就绪")
        parts.append(str(item.get("error") or "").strip())
        parts.append(str(item.get("readyNote") or "").strip())
        return _reason_text(*parts)
    return ""


def _probe_failure_reason(feature_dir):
    """探针节点失败 → 早期探针证据（``integration.json``）里的说明。"""
    payload = _read_json(os.path.join(feature_dir, "review", "evidence",
                                      "integration.json"))
    if not isinstance(payload, dict) or not payload:
        return ""
    parts = [payload.get("summary"), payload.get("error"), payload.get("reason")]
    if payload.get("status") is not None:
        parts.append(u"状态 %s" % payload.get("status"))
    return _reason_text(*parts)


def _test_failure_reason(feature_dir, node_id):
    """单测节点失败 → 执行记录（``test-runs-<节点>.json``）里的说明。"""
    payload = _read_json(os.path.join(feature_dir, "review", "evidence",
                                      "test-runs-%s.json" % node_id))
    if not isinstance(payload, dict) or not payload:
        return ""
    tests = payload.get("tests") if isinstance(payload.get("tests"), dict) else {}
    parts = [tests.get("reason"), tests.get("orphanNote"),
             tests.get("silentSkipNote")]
    failed = tests.get("failedCommands") or []
    if failed:
        parts.append(u"失败命令：%s" % u"、".join(str(item) for item in failed))
    terminated = tests.get("terminated") or []
    if terminated:
        parts.append(u"被终止的命令：%s" % u"、".join(str(item) for item in terminated))
    return _reason_text(*parts)


def _ab_failure_reason(feature_dir):
    """版本回归测试节点失败 → 版本回归测试差分证据（``differential-test.json``）里的说明。"""
    payload = _read_json(os.path.join(feature_dir, "review", "evidence",
                                      "differential-test.json"))
    if not isinstance(payload, dict) or not payload:
        return ""
    parts = [payload.get("summary"), payload.get("reason"),
             payload.get("error")]
    incomplete = payload.get("incompleteCases") or []
    for item in incomplete:
        if isinstance(item, dict):
            parts.append(u"%s：%s" % (item.get("name") or u"未命名",
                                      item.get("reason") or u"未完成对比"))
    diffs = payload.get("diffs") or []
    if isinstance(diffs, list) and diffs:
        names = []
        for item in diffs:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                if name:
                    names.append(name)
        if names:
            parts.append(u"差异用例：%s" % u"、".join(names[:5]))
    return _reason_text(*parts)


def _fill_failure_reason(node, context, result):
    """节点失败 → 把根因写进结果里的 ``reason``。"""
    if not isinstance(result, dict) or result.get("ok"):
        return result
    kind = node.get("kind")
    feature_dir = context.get("feature_dir") or ""
    try:
        if kind == "service":
            reason = _service_failure_reason(
                feature_dir, (node.get("payload") or {}).get("name") or "service")
        elif kind == "probe":
            reason = _probe_failure_reason(feature_dir)
        elif kind == "test":
            reason = _test_failure_reason(feature_dir, node.get("id") or "")
        elif kind == "ab":
            reason = _ab_failure_reason(feature_dir)
        else:
            reason = ""
    except Exception:
        reason = ""
    if reason:
        result["reason"] = reason
    return result


def _target(targets, name):
    value = targets.get(name)
    return value if isinstance(value, dict) else {}


def _has_ab_cases(feature_dir):
    payload = _read_json(os.path.join(feature_dir, "review", "ab-cases.json"))
    cases = payload.get("cases") if isinstance(payload, dict) else None
    return isinstance(cases, list) and bool(cases)


def _ab_parallel_reason(feature_dir, backend, disabled=False):
    if disabled:
        return "显式关闭版本回归测试与单测并行"
    cases, skipped, error = abcompare.read_cases_full(feature_dir)
    if error:
        return "版本回归测试用例不可判定，保持串行：%s" % error
    if any(item.get("mutating") for item in cases):
        return "版本回归测试包含写接口，避免与单测争用数据，保持串行"
    config = buildcache.artifact_config(backend)
    if not config.get("artifacts") or not config.get("launchTemplate"):
        return "后端未使用构建产物启动，避免 Maven 同工作区编译，保持串行"
    return ""


def _build_groups(args, targets, repo_root):
    if args.get("compile_cmds"):
        return [{"name": "workspace", "cwd": repo_root, "target": {},
                 "commands": list(args["compile_cmds"])}]
    groups = []
    top_level = targets.get("buildCommands")
    if isinstance(top_level, str):
        top_level = [top_level]
    if isinstance(top_level, list):
        commands = [item.strip() for item in top_level
                    if isinstance(item, str) and item.strip()]
        if commands:
            groups.append({"name": "workspace", "cwd": repo_root,
                           "target": {}, "commands": commands})
    for name in ("backend", "frontend"):
        target = _target(targets, name)
        config = buildcache.artifact_config(target)
        if config["commands"]:
            groups.append({"name": name, "cwd": target.get("path") or repo_root,
                           "target": target, "commands": config["commands"]})
    return groups


def _repo_key(repo_root):
    """仓库根 → 资源名里用的稳定短键（同一个仓库必须落到同一个资源上）。"""
    text = os.path.normcase(os.path.abspath(repo_root or ""))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def _test_specs(args, scope):
    """测试命令 + 每条自己的超时与仓库根。

    ``test-scope.json`` 的 ``backend`` / ``frontend`` 段各带 ``repoRoot``，
    命令是那一段里写的 —— **按段取，别把两个仓库的命令混在一个根上跑**。
    """
    if args.get("test_cmds"):
        return [{"command": item, "timeout": None, "repoRoot": ""}
                for item in args["test_cmds"]]
    specs = []
    seen = set()
    for key in ("backend", "frontend"):
        part = (scope or {}).get(key)
        if not isinstance(part, dict):
            continue
        repo_root = (part.get("repoRoot") or "").strip()
        for spec in testexec.test_command_specs({key: part}):
            item = dict(spec)
            item["repoRoot"] = repo_root
            mark = (item["command"], repo_root)
            if mark in seen:
                continue
            seen.add(mark)
            specs.append(item)
    return specs


def build_plan(args, feature_dir, targets, scope):
    nodes = []
    resources = {}
    backend = _target(targets, "backend")
    frontend = _target(targets, "frontend")
    repo_root = args.get("repo") or backend.get("path") or frontend.get("path") or ""
    segment_seconds = args["segment_seconds"]
    node_cap = max(1, segment_seconds - 5)
    # **阶段裁剪** —— 看板把编译与服务托管划给了「测试准备」节点，
    # 把定向单测与版本回归测试划给了「定向测试」节点，同一套编排分两段跑：
    # - ``prepare``：编译 + 起服务（端到端验证紧跟其后，要用这里起好的服务）；
    # - ``test``：探针 + 定向单测 + 版本回归测试（服务已在准备阶段起好，这里只复用）；
    # - ``all``：老口径，一段跑完。
    phase = (args.get("phase") or "all").strip().lower()
    run_services = phase in ("all", "prepare")
    run_tests = phase in ("all", "test")
    # **准备阶段一定要编译** —— 编译产物是「测试准备」节点的交付物之一。
    want_build = bool(args.get("compile")) or phase == "prepare"
    build_groups = _build_groups(args, targets, repo_root) if want_build else []
    build_items = []
    for group in build_groups:
        if buildcache.artifact_config(group.get("target") or {}).get("artifacts"):
            build_items.append(group)
            continue
        for command in group.get("commands") or []:
            item = dict(group)
            item["commands"] = [command]
            build_items.append(item)
    build_ids = []
    # **编译节点 → 归属哪一侧**（后端 / 前端 / 工作区）—— 起服务只依赖自己那一侧。
    build_side = {}
    for index, group in enumerate(build_items):
        commands = group.get("commands") or []
        system = testexec.build_system_of(commands[0]) if commands else "workspace"
        # **资源键按「仓库」分** —— 以前只按构建系统分：
        # 不同仓库的两个 maven 编译被强制串行（白等），
        # 而同一仓库里的两个编译又可能并行（同一个 ``target/`` 抢写）。
        build_cwd = group.get("cwd") or repo_root
        resource = ("build" if args.get("serial_compile")
                    else "build-%s-%s" % (system, _repo_key(build_cwd)))
        resources[resource] = 1
        node_id = "build" if index == 0 else "build-%d" % (index + 1)
        build_ids.append(node_id)
        build_side[node_id] = group.get("name") or "workspace"
        nodes.append({
            "id": node_id,
            "kind": "build",
            "dependsOn": [],
            "resource": resource,
            "timeoutSeconds": min(args["compile_timeout"], node_cap),
            "payload": {"builds": [group], "repoRoot": repo_root,
                        "parallel": not args.get("serial_compile"),
                        "buildCommandCount": len(build_items)},
        })

    def _build_deps(side):
        """起某个服务要等哪些编译节点。

        - **后端等后端的、前端等前端的** —— 前端的 ``npm run build``
          不该拖住后端起服务（起服务是最长的一步）；
        - **工作区级编译（``workspace``）两边都等** —— 它不属于任何一侧，
          产物可能是两边都要用的；
        - **前端没有对应的编译节点就不造依赖** —— 凭空加一条依赖只会让
          计划看起来严谨，实际什么也没等。
        """
        return [node_id for node_id in build_ids
                if build_side.get(node_id) in (side, "workspace")]

    service_ids = []
    for name, target in (("backend", backend), ("frontend", frontend)):
        launch = buildcache.launch_command(target)
        base_url = target.get("baseUrl") or ""
        path = target.get("path") or ""
        if not launch and not base_url:
            continue
        if not launch or not base_url or not path:
            raise ValueError("%s 需要同时配置 path、launch 和 baseUrl" % name)
        # **测试阶段不再起服务** —— 服务已在「测试准备」节点起好并登记在
        # ``review/processes.json``，这里只复用；重复起会撞端口。
        if not run_services:
            continue
        node_id = "start-%s" % name
        nodes.append({
            "id": node_id,
            "kind": "service",
            "dependsOn": _build_deps(name),
            "resource": "service",
            "timeoutSeconds": min(args["service_timeout"], node_cap),
            "payload": {
                "name": name, "cwd": path, "waitUrl": base_url,
                "command": buildcache.launch_command(target),
            },
        })
        service_ids.append(node_id)

    probe_id = ""
    # **探针节点的两个来源** —— 本段自己起的后端（all 段），
    # 或者「测试准备」节点已经起好的后端（test 阶段复用）。
    #
    # **准备阶段不要探针** —— 探针是「正式测试前的授权」，准备阶段还不跑测试，
    # 发了探针也只是白等一次有效期（探针证据 5 分钟内有效，隔着端到端与检视
    # 两个节点早就过期了）。
    backend_ready = bool(backend.get("path")) and bool(backend.get("baseUrl"))
    if phase != "prepare" and (("start-backend" in service_ids)
                               or (phase == "test" and backend_ready)):
        probe_id = "early-probe"
        nodes.append({
            "id": probe_id,
            "kind": "probe",
            "dependsOn": ["start-backend"] if "start-backend" in service_ids else [],
            "resource": "probe",
            "timeoutSeconds": min(max(30, args["service_timeout"]), node_cap),
            "payload": {},
        })

    # **每条命令用它自己那个仓库的根** —— scope 的 backend / frontend 段各带
    # ``repoRoot``；以前所有节点共用一个根，前端命令会跑在后端仓库里。
    test_specs = _test_specs(args, scope) if run_tests else []
    test_groups = [test_specs] if args.get("only_failed") else [
        [spec] for spec in test_specs]
    test_ids = []
    for index, specs in enumerate(test_groups):
        node_id = "unit-tests" if index == 0 else "unit-tests-%d" % (index + 1)
        test_ids.append(node_id)
        commands = [spec["command"] for spec in specs]
        declared = [int(spec["timeout"]) for spec in specs if spec.get("timeout")]
        command_timeout = (args["test_timeout"] if args.get("only_failed")
                           else (min(declared) if declared else args["test_timeout"]))
        node_repo = specs[0].get("repoRoot") or repo_root
        # **同一个仓库里的单测节点一律串行** —— 并发跑在同一个仓库里时，两边
        # 都会把对方刚写的 JUnit 报告认成自己的（报告快照是按仓库扫的）。
        # 不同仓库（后端 maven / 前端 npm）才并行。
        #
        # **资源键只按仓库分** —— 以前还带构建系统（``test-<系统>-<仓库>``），
        # 于是**同一个仓库里的 maven 与 npm 会并行**：两边都按仓库扫报告，
        # 各自的报告会互相认领，合并时重复计数或丢计数。
        resource = ("test" if args.get("serial_tests")
                    else "test-%s" % _repo_key(node_repo))
        resources[resource] = 1
        nodes.append({
            "id": node_id,
            "kind": "test",
            "dependsOn": [probe_id] if probe_id else [],
            "resource": resource,
            "timeoutSeconds": min(args["test_budget"], node_cap)
            if args.get("only_failed") else min(command_timeout, node_cap),
            "payload": {
                "repoRoot": node_repo,
                "commands": commands,
                "onlyFailed": bool(args.get("only_failed")),
                "commandTimeoutSeconds": min(command_timeout, node_cap),
                "testBudgetSeconds": args["test_budget"],
                "testCommandIndex": index,
                "testCommandCount": len(test_groups),
                # **证据各落各的文件** —— 并发节点写同一个 unit-test.json 会互相
                # 抹掉；每个节点写自己的，编排再合并回收编器认的那一份。
                "evidenceName": "unit-test-%s" % node_id,
            },
        })

    # **版本回归测试节点只在跑测试的阶段出现** —— 准备阶段不跑测试，也就不跑版本回归测试。
    if (phase != "prepare" and not args.get("no_ab")
            and ("start-backend" in service_ids
                 or (phase == "test" and backend_ready))
            and _has_ab_cases(feature_dir)):
        parallel_reason = _ab_parallel_reason(
            feature_dir, backend, bool(args.get("no_ab_parallel")))
        parallel_with_tests = bool(test_ids and probe_id and not parallel_reason)
        depends_on = [probe_id] if parallel_with_tests else (
            list(test_ids) if test_ids else (
                ["start-backend"] if "start-backend" in service_ids
                else ([probe_id] if probe_id else [])))
        nodes.append({
            "id": "ab-compare",
            "kind": "ab",
            "dependsOn": depends_on,
            "resource": "ab",
            "timeoutSeconds": min(args["ab_budget"], node_cap),
            "payload": {"repoRoot": repo_root,
                        "serialAbStart": bool(args.get("serial_ab_start")),
                        "parallelWithTests": parallel_with_tests,
                        "parallelReason": parallel_reason},
        })

    if not nodes:
        raise ValueError("没有可执行的构建、服务、测试或版本回归测试节点")
    resources.update({
        "service": 1 if args.get("serial_services") else 2,
        "probe": 1,
        "ab": 1,
    })
    return {
        "schemaVersion": 1,
        "feature": args["feature"],
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "budgetSeconds": args["budget"],
        "options": {
            "testBudgetSeconds": args["test_budget"],
            "commandTimeoutSeconds": args["test_timeout"],
            "segmentSeconds": segment_seconds,
            "parallelCompile": not args.get("serial_compile"),
            "parallelAbStart": not args.get("serial_ab_start"),
            "parallelAbWithTests": not args.get("no_ab_parallel"),
        },
        "resources": resources,
        "nodes": nodes,
    }


def _effective_timeout(node):
    value = node.get("effectiveTimeoutSeconds")
    try:
        return max(1, int(float(value)))
    except (TypeError, ValueError):
        return 60


def _compile_exit_ok(text):
    """留档文本里的退出码是不是 0（最后一行 ``exit_code=N``）。"""
    matches = re.findall(r"^\s*exit_code\s*=\s*(-?\d+)\s*$", text or "",
                          re.MULTILINE)
    if not matches:
        return False
    try:
        return int(matches[-1]) == 0
    except ValueError:
        return False


def _finalize_build_evidence(feature_dir, build_ids, results):
    """把各编译节点的输出合并回 ``review/evidence/compile.txt``。

    合并的是**各节点留档的原文** —— 编译输出要能核对，不能只留一个退出码。
    末行是聚合退出码：只要有一个节点失败、或者有节点没跑到，就不能是 0
    （原来只统计「成功的节点」，编译失败的节点会被悄悄丢掉）。
    """
    build_ids = list(build_ids or [])
    if not build_ids:
        return None
    directory = _evidence_dir(feature_dir)
    sections = []
    missing = []
    ok = True
    for node_id in build_ids:
        archived = os.path.join(directory, "compile-%s.txt" % node_id)
        text = _read_text(archived) if os.path.isfile(archived) else ""
        if text.strip():
            sections.append(text.rstrip())
            if not _compile_exit_ok(text):
                ok = False
            continue
        result = (results or {}).get(node_id) or {}
        commands = result.get("commands") or []
        cached = [item for item in (result.get("builds") or [])
                  if item.get("cached")]
        if cached and not commands:
            # 构建缓存命中 —— 本轮没重新编译，但要说清楚，别当成跑过编译。
            text_commands = []
            for item in cached:
                text_commands.extend(item.get("commands") or [])
            sections.append(u"%s\n（构建缓存命中，本轮未重新编译）\nexit_code=0\n"
                            % u"；".join(text_commands) if text_commands
                            else u"（构建缓存命中，本轮未重新编译）\nexit_code=0\n")
            continue
        missing.append(node_id)
        ok = False
    body = u"\n".join(sections)
    if missing:
        body += u"\n（缺少编译节点 %s 的证据，本轮编译没跑完）\n" \
            % u"、".join(missing)
    body += u"\nexit_code=%d\n" % (0 if ok and not missing else 1)
    path = os.path.join(directory, "compile.txt")
    try:
        safewrite.atomic_write_text(path, body)
    except Exception:
        return None
    return path


def _repo_unavailable_result(path, what):
    """这个仓库路径**在本机不存在** → 节点如实记「阻塞」，别去跑命令。

    **为什么要有这一层** —— 被测项目不在本机时，命令会直接失败
    （「目录不存在」/「不是 git 仓库」），看上去像「代码编译不过」，
    真实原因却是**这台机器上没有那个仓库**。两者必须分开记：
    前者是失败（要修），后者是阻塞（要在报告里如实写「未执行」）。

    ``blockedBy`` 用 ``code:repo-unavailable`` —— 编排原因，不是代码缺口。
    """
    return {
        "ok": False,
        "skipped": True,
        "blocked": True,
        "blockedBy": ["code:%s" % review_skipped.REPO_UNAVAILABLE],
        "reason": (u"%s未执行 —— **被测项目不在本机**：%s"
                   u"（本机没有这个目录，本轮无法构建/起服务；"
                   u"如需在本机跑，请先把仓库放好或改用远端执行通道）"
                   % (what, path or u"(未提供路径)")),
    }


def _repo_missing(path):
    """路径是不是「填了但本机没有」。

    **空路径不算缺失** —— 没填是「用户还没给」，那是准备阶段的缺口，
    不是「给了但找不到」。
    """
    text = (path or "").strip()
    if not text:
        return False
    return not os.path.isdir(text)


def _run_build(node, context):
    payload = node.get("payload") or {}
    timeout = _effective_timeout(node)
    builds = payload.get("builds") or []
    # **先看仓库在不在本机** —— 全都不在就别跑命令了，如实记阻塞。
    missing = [item.get("cwd") or "" for item in builds
               if _repo_missing(item.get("cwd") or "")]
    if builds and len(missing) == len(builds):
        return _repo_unavailable_result(missing[0], u"编译")
    pending = []
    cached = {}
    for build in builds:
        target = build.get("target") or {}
        entry = None
        if buildcache.artifact_config(target).get("artifacts"):
            try:
                entry = buildcache.find_valid(
                    context["feature_dir"], build.get("name") or "workspace",
                    build.get("cwd") or context["repo_root"], target)
            except Exception:
                entry = None
        if entry:
            try:
                restored = buildcache.restore(
                    context["feature_dir"], build.get("name") or "workspace",
                    build.get("cwd") or context["repo_root"], target)
            except Exception:
                restored = None
            if restored:
                cached[build.get("name") or "workspace"] = restored
                continue
        for command in build.get("commands") or []:
            pending.append({"command": command,
                            "cwd": build.get("cwd") or context["repo_root"]})

    result = {"commands": [], "path": None, "failed": 0,
              "terminatedCount": 0}
    if pending:
        result = testexec.run_compile(
            context["feature_dir"], payload.get("repoRoot") or context["repo_root"],
            commands=pending, timeout=timeout, budget_seconds=timeout,
            write_evidence=True, parallel=bool(payload.get("parallel", True)),
            evidence_name="compile-%s" % node["id"], log_prefix=node["id"])

    records = []
    for item in result.get("commands") or []:
        records.append({
            "command": item.get("command"),
            "cwd": item.get("cwd"),
            "exitCode": item.get("exitCode"),
            "timedOut": bool(item.get("timedOut")),
            "durationSeconds": item.get("durationSeconds"),
            "logPath": item.get("logPath"),
        })

    artifacts = []
    build_states = []
    for build in builds:
        name = build.get("name") or "workspace"
        if name in cached:
            build_states.append({"name": name, "cached": True, "ok": True,
                                 "commands": list(build.get("commands") or [])})
            artifacts.append(cached[name])
            continue
        matching = [item for item in records
                    if item.get("command") in (build.get("commands") or [])
                    and item.get("cwd") == (build.get("cwd") or context["repo_root"])]
        ok = bool(matching) and all(
            item.get("exitCode") == 0 and not item.get("timedOut")
            for item in matching)
        build_states.append({"name": name, "cached": False, "ok": ok})
        if ok:
            try:
                entry = buildcache.record(
                    context["feature_dir"], name,
                    build.get("cwd") or context["repo_root"],
                    build.get("target") or {},
                    build_command="；".join(build.get("commands") or []))
                if entry:
                    artifacts.append(entry)
            except ValueError as error:
                ok = False
                build_states[-1]["ok"] = False
                build_states[-1]["reason"] = str(error)
            except Exception as error:
                build_states[-1]["cacheWarning"] = str(error)

    ok = bool(build_states) and all(item.get("ok") for item in build_states)
    # 每个编译节点各写 ``compile-<节点>.txt``；并发节点共写 compile.txt 会互相覆盖。
    evidence_path = result.get("path")
    node_result = {
        "ok": ok,
        "exitCode": 0 if ok else 1,
        "commands": records,
        "builds": build_states,
        "artifacts": artifacts,
        "evidencePath": evidence_path,
    }
    if not ok:
        failed = [item.get("name") for item in build_states
                  if not item.get("ok")]
        node_result["reason"] = u"编译失败：%s" % u"、".join(
            str(name) for name in failed if name) if failed else u"编译失败"
    # **段中不合并** —— 合并推迟到段末统一做一次（见 _run_pipeline）。
    # 以前每跑完一个编译节点就合并一次：并发编译期间 ``nodeResults`` 还是空的，
    # ``compile.txt`` 会被写成「失败」，管道中途被杀时磁盘上就留下错误结论。
    return node_result


def _run_service(node, context):
    payload = node.get("payload") or {}
    # **服务要在哪个目录起** —— 目录不在本机就别起，如实记阻塞。
    if _repo_missing(payload.get("cwd") or ""):
        return _repo_unavailable_result(payload.get("cwd") or "", u"起服务")
    argv = [os.path.join(ROOT, "hooks", "start_service.py")]
    argv += _common_args(context["args"])
    argv += ["--name", payload.get("name") or "service",
             "--cwd", payload.get("cwd") or "",
             "--wait-url", payload.get("waitUrl") or "",
             "--wait-timeout", str(_effective_timeout(node)),
             "--command", payload.get("command") or ""]
    # **超时余量 +60**（与版本回归测试节点同口径）—— 服务其实已经起来了、
    # 只是等待就绪刚好卡在边界上时，别把「起来了」判成「超时」。
    result = _run_cli(argv, _effective_timeout(node) + 60,
                      log_path=_log_path(context["feature_dir"], node["id"]),
                      prefix=node.get("id") or "")
    return _fill_failure_reason(node, context, result)


def _probe_argv(context, timeout):
    """早期探针的执行命令 —— **探针节点与「探针刷新」共用同一套调用方式**。

    run_id / 授权语义不变：刷新只产生新的探针证据，授权仍然由单测节点的
    执行入口（``run_tests.py --probe-run-id``）消费。
    """
    argv = [os.path.join(ROOT, "hooks", "post_verify.py")]
    argv += _common_args(context["args"])
    argv += ["--http-only", "--probe-timeout",
             str(min(context["args"]["probe_timeout"], timeout))]
    return argv


def _probe_evidence_age(feature_dir):
    """探针证据的年龄（秒）；没有证据或时间认不出 → ``None``。"""
    payload = _read_json(os.path.join(feature_dir, "review", "evidence",
                                      "integration.json"))
    if not isinstance(payload, dict) or not payload:
        return None
    checked_at = str(payload.get("checkedAt") or "").strip()
    if not checked_at:
        return None
    try:
        stamp = time.mktime(time.strptime(checked_at, "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None
    return max(0.0, time.time() - stamp)


def _probe_gate_blocking(feature_dir, run_id=""):
    """早期探针门禁当前的**阻塞项**（只读，不消费用户授权）。"""
    try:
        problems = probe.early_probe_gate(feature_dir, consume=False, run_id=run_id)
    except Exception as error:
        return [u"早期探针门禁执行失败：%s" % error]
    if not isinstance(problems, list):
        return []
    return [str(item.get("message") or u"") for item in problems
            if isinstance(item, dict) and item.get("level") == "error"]


def _preflight_failure_reason(feature_dir):
    """前置检查失败 → ``review/preflight-check.json`` 里的问题说明。"""
    payload = _read_json(os.path.join(feature_dir, "review", "preflight-check.json"))
    if not isinstance(payload, dict) or not payload:
        return ""
    parts = []
    for item in payload.get("problems") or []:
        if not isinstance(item, dict):
            continue
        if item.get("level") != "error":
            continue
        parts.append(str(item.get("message") or "").strip())
    return _reason_text(*parts)


def _run_probe(node, context):
    timeout = _effective_timeout(node)
    deadline = time.time() + timeout
    result = _run_cli(_probe_argv(context, timeout),
                      max(1, int(deadline - time.time())),
                      log_path=_log_path(context["feature_dir"], node["id"]),
                      prefix=node.get("id") or "")
    if not result.get("ok"):
        reason = _probe_failure_reason(context["feature_dir"])
        if reason:
            result["reason"] = reason
        return result
    remaining = max(1, int(deadline - time.time()))
    argv = [os.path.join(ROOT, "hooks", "preflight_check.py")]
    argv += _common_args(context["args"])
    checked = _run_cli(argv, remaining,
                       log_path=_log_path(context["feature_dir"], node["id"] + "-preflight"),
                       prefix=node.get("id") or "")
    if not checked.get("ok"):
        reason = _preflight_failure_reason(context["feature_dir"])
        if reason:
            checked["reason"] = reason
        return checked
    return result


def _evidence_dir(feature_dir):
    return os.path.join(feature_dir, "review", "evidence")


def _test_evidence_paths(feature_dir, name="unit-test"):
    directory = _evidence_dir(feature_dir)
    return (os.path.join(directory, "%s.json" % name),
            os.path.join(directory, "%s.junit.xml" % name))


def _read_text(path):
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return ""


def _node_order(node_id):
    """节点按计划顺序排（``build`` → 1，``build-2`` → 2）。"""
    digits = ""
    for char in reversed(node_id or ""):
        if char.isdigit():
            digits = char + digits
        else:
            break
    try:
        number = int(digits) if digits else 1
    except ValueError:
        number = 1
    return (number, node_id or "")


def _test_node_ids(plan_by_id):
    """计划里所有单测节点的 id（按计划顺序）。"""
    items = [(node_id, node) for node_id, node in (plan_by_id or {}).items()
             if (node or {}).get("kind") == "test"]
    items.sort(key=lambda item: _node_order(item[0]))
    return [item[0] for item in items]


#: **按阶段归档的证据文件** —— 编译产物归「测试准备」节点，定向单测与版本回归测试
#: 证据归「定向测试」节点。分两段跑时**不能把对方的产物搬走**：
#: 测试阶段如果把 ``compile.txt`` 归档了，准备节点的交付物就凭空消失。
RESET_ARCHIVE_NAMES = {
    "all": ("unit-test.json", "unit-test.junit.xml", "compile.txt",
            "test-runs.json", "differential-test.json",
            "test-effectiveness.json", "skipped-tests.json"),
    "prepare": ("compile.txt",),
    "test": ("unit-test.json", "unit-test.junit.xml", "test-runs.json",
             "differential-test.json", "test-effectiveness.json",
             "skipped-tests.json"),
}

#: 按阶段的归档文件名前缀（并发节点的证据各写各的文件名）。
RESET_ARCHIVE_PREFIXES = {
    "all": ("unit-test-unit-tests", "test-runs-", "compile-build"),
    "prepare": ("compile-build",),
    "test": ("unit-test-unit-tests", "test-runs-"),
}


def _reset_run_evidence(feature_dir, phase="all"):
    """新的一轮开始 —— 把上一轮证据**移进历史目录**，不删。

    原来这里直接删 ``unit-test.json`` / ``unit-test.junit.xml`` / ``compile.txt``
    以及各节点的归档副本。新一轮要是中途暂停或失败，新证据还没生成、旧证据
    已经被删了，复核时磁盘上什么都不剩。移进 ``evidence/history/<时间戳>/``
    既保证本轮从干净状态开始，又不丢上一轮的东西。

    **只归档本阶段该管的证据**（见 :data:`RESET_ARCHIVE_NAMES`）—— 编译与
    单测分属两个节点，分段跑时不能互相搬走对方的产物。

    **返回归档目录** —— 本轮失败时用它把上一轮成功的证据放回原位
    （见 :func:`_restore_archived_success`）。
    """
    directory = _evidence_dir(feature_dir)
    if not os.path.isdir(directory):
        return ""
    phase = (phase or "all").strip().lower()
    if phase not in RESET_ARCHIVE_NAMES:
        phase = "all"
    exact = set(RESET_ARCHIVE_NAMES[phase])
    prefixes = tuple(RESET_ARCHIVE_PREFIXES[phase])
    names = []
    for name in os.listdir(directory):
        if name in exact or name.startswith(prefixes):
            names.append(name)
    if names:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = os.path.join(directory, "history", stamp)
        index = 1
        while os.path.isdir(target):
            target = os.path.join(directory, "history",
                                  "%s-%d" % (stamp, index))
            index += 1
        try:
            os.makedirs(target)
        except OSError:
            return ""
        for name in names:
            try:
                shutil.move(os.path.join(directory, name),
                           os.path.join(target, name))
            except (OSError, IOError):
                pass
    try:
        os.remove(pipeline_state.state_path(feature_dir))
    except OSError:
        pass
    return target if names else ""


def _archived_evidence_is_successful(name, path):
    """归档里的这份证据**是不是成功**的。

    只认能**明确判定成功**的：

    - ``compile.txt`` —— 最后一行是 ``exit_code=0``；
    - 证据 JSON —— ``outcome`` 字段是成功值。

    判不出来 → 不算成功（宁可少恢复，也不要拿一份不明真相的证据顶上去）。
    """
    try:
        if name.endswith(".txt"):
            with io.open(path, "r", encoding="utf-8", errors="replace") as handle:
                lines = [line.strip() for line in handle.read().split("\n") if line.strip()]
            if not lines:
                return False
            return lines[-1].endswith("exit_code=0")
        if not name.endswith(".json"):
            return False
        payload = _read_json(path)
        if not isinstance(payload, dict):
            return False
        outcome = str(payload.get("outcome") or "").strip().lower()
        return outcome in ("pass", "passed", "ok", "success", "完成", "通过")
    except (OSError, IOError, ValueError):
        return False


def _restore_archived_success(feature_dir, archive_dir):
    """本轮**没跑成** → 把上一轮成功的证据放回原位。

    实测踩过：单测与版本回归测试都跑通了，又跑了一轮 pipeline（想补齐节点状态）——
    新一轮开头把旧证据归档进 ``evidence/history/``，随后中途失败，
    于是 ``unit-test.json`` / ``compile.txt`` / ``differential-test.json``
    **全都不在原位**，门禁报「缺证据」，明明上一轮已经验过 —— 白跑一轮。

    这里把归档里**成功**的那几份放回原位。

    **本轮已经产出过同名文件的，不动它** —— 哪怕它是失败态：
    用旧的成功结果盖掉本轮的真实失败就是「假绿」。
    """
    if not archive_dir or not os.path.isdir(archive_dir):
        return []
    directory = _evidence_dir(feature_dir)
    if not os.path.isdir(directory):
        return []
    restored = []
    try:
        names = sorted(os.listdir(archive_dir))
    except OSError:
        return []
    for name in names:
        source = os.path.join(archive_dir, name)
        target = os.path.join(directory, name)
        if os.path.exists(target) or not os.path.isfile(source):
            continue
        if not _archived_evidence_is_successful(name, source):
            continue
        try:
            shutil.copy2(source, target)
            restored.append(name)
        except (OSError, IOError):
            pass
    return restored


def _archive_node_id(name):
    """归档文件名 → 节点名（``unit-test-unit-tests-2.json`` → ``unit-tests-2``）。"""
    if name.startswith("unit-test-"):
        name = name[len("unit-test-"):]
    if name.endswith(".json"):
        name = name[:-len(".json")]
    return name


def _test_evidence_archives(feature_dir):
    """各单测节点留档的 JSON（``unit-test-<节点名>.json``）。"""
    directory = _evidence_dir(feature_dir)
    if not os.path.isdir(directory):
        return []
    names = [name for name in os.listdir(directory)
             if name.startswith("unit-test-unit-tests") and name.endswith(".json")]

    def _order(name):
        if name == "unit-test-unit-tests.json":
            return (0, 0, name)
        try:
            return (1, int(name[len("unit-test-unit-tests-"):-len(".json")]), name)
        except ValueError:
            return (2, 0, name)

    return [os.path.join(directory, name) for name in sorted(names, key=_order)]


def _stamp_test_evidence(feature_dir, node_id, expected_nodes):
    """给本轮单测记录盖上「覆盖了哪些节点」的戳。

    收编器据此判断这轮是不是**跑完了所有单测节点** —— 只跑了一部分却报
    「通过」，比没有证据更危险。

    盖的是**这个节点自己的证据文件**（并发节点各写各的，不能去动别人的）。
    """
    json_path, _xml_path = _test_evidence_paths(
        feature_dir, "unit-test-%s" % node_id)
    if not os.path.isfile(json_path):
        return None
    payload = _read_json(json_path)
    if not isinstance(payload, dict) or not payload:
        return None
    payload["expectedNodes"] = list(expected_nodes or [node_id])
    payload["coveredNodes"] = [node_id]
    _atomic_json(json_path, payload)
    return json_path


def _finalize_test_evidence(feature_dir, expected_nodes=None):
    """把各单测节点的留档合并回 ``review/evidence/unit-test.json``。

    合并出来的结论必须**如实反映每个节点**：某个节点失败就是失败，
    某个节点有静默跳过就保留 ``silentSkips``，没跑到的节点写进
    ``missingNodes`` —— 不能把没跑的部分当成通过了。
    """
    json_files = _test_evidence_archives(feature_dir)
    if not json_files:
        return None
    commands = []
    report_files = []
    totals = {"passed": 0, "failed": 0, "skipped": 0, "total": 0}
    outcome = "passed"
    silent_skips = []
    ignored_reports = []
    empty_test_run = False
    zero_case_commands = []
    no_report_commands = []
    report_not_configured_commands = []
    counts_not_verifiable_commands = []
    verifiable = True
    covered = []
    counted_reports = set()
    for path in json_files:
        payload = _read_json(path)
        covered.append(_archive_node_id(os.path.basename(path)))
        payload_commands = payload.get("commands") or []
        commands.extend(payload_commands)
        node_reports = []
        for command in payload_commands:
            for report in command.get("reportFiles") or []:
                if not os.path.isfile(report):
                    continue
                if report not in report_files:
                    report_files.append(report)
                if report not in counted_reports:
                    node_reports.append(report)
        if node_reports:
            # 有报告的节点按自己的报告重算 —— 不能因为别的节点有报告，
            # 就把这个节点的计数丢掉（混合节点时总分会少算）。
            try:
                counted = testexec.counts_from_junit(node_reports) or {}
            except Exception:
                counted = {}
            for key in totals:
                totals[key] += int(counted.get(key) or 0)
            counted_reports.update(node_reports)
        elif not any(os.path.isfile(report)
                     for command in payload_commands
                     for report in command.get("reportFiles") or []):
            # 没有可用报告的节点（未配置 / 报告被当孤儿过滤）→ 用它的执行计数。
            # 有报告但已计过（同仓库共享报告目录）→ 不重复计。
            for key in totals:
                totals[key] += int(payload.get(key) or 0)
        for item in payload.get("silentSkips") or []:
            silent_skips.append(item)
        for item in payload.get("ignoredReports") or []:
            ignored_reports.append(item)
        if payload.get("emptyTestRun"):
            empty_test_run = True
        zero_case_commands.extend(payload.get("zeroCaseCommands") or [])
        no_report_commands.extend(payload.get("noReportCommands") or [])
        report_not_configured_commands.extend(
            payload.get("reportNotConfiguredCommands") or [])
        counts_not_verifiable_commands.extend(
            payload.get("countsNotVerifiableCommands") or [])
        if payload.get("countsVerifiable") is False:
            verifiable = False
        if payload.get("outcome") == "failed" or payload.get("failed"):
            outcome = "failed"
        elif payload.get("outcome") == "incomplete" and outcome != "failed":
            outcome = "incomplete"
    expected = list(expected_nodes or covered)
    missing = [node_id for node_id in expected if node_id not in covered]
    if missing and outcome != "failed":
        outcome = "incomplete"
    merged = {
        "schemaVersion": 1,
        "commands": commands,
        "countsVerifiable": bool(verifiable) and not missing and not silent_skips,
        "outcome": outcome,
        "passed": totals["passed"],
        "failed": totals["failed"],
        "skipped": totals["skipped"],
        "total": totals["total"],
        "expectedNodes": expected,
        "coveredNodes": covered,
    }
    if missing:
        merged["missingNodes"] = missing
    if silent_skips:
        merged["silentSkips"] = silent_skips
    if ignored_reports:
        merged["ignoredReports"] = ignored_reports
    if empty_test_run:
        merged["emptyTestRun"] = True
    if zero_case_commands:
        merged["zeroCaseCommands"] = zero_case_commands
    if no_report_commands:
        merged["noReportCommands"] = no_report_commands
    if report_not_configured_commands:
        merged["reportNotConfiguredCommands"] = report_not_configured_commands
    if counts_not_verifiable_commands:
        merged["countsNotVerifiableCommands"] = counts_not_verifiable_commands
    json_path, xml_path = _test_evidence_paths(feature_dir)
    _atomic_json(json_path, merged)
    root = ElementTree.Element("testsuites")
    xml_sources = report_files or [path[:-5] + ".junit.xml" for path in json_files]
    for xml_file in xml_sources:
        if not os.path.isfile(xml_file):
            continue
        try:
            item = ElementTree.parse(xml_file).getroot()
        except (OSError, ElementTree.ParseError):
            continue
        if item.tag == "testsuites":
            for child in list(item):
                root.append(child)
        else:
            root.append(item)
    if len(root):
        ElementTree.ElementTree(root).write(xml_path, encoding="utf-8",
                                            xml_declaration=True)
    return json_path


_RUN_LIST_FIELDS = ("commands", "written", "stale", "reportFiles", "silentSkips",
                    "zeroCaseCommands", "noReportCommands",
                    "reportNotConfiguredCommands", "countsNotVerifiableCommands",
                    "invalidReportCommands", "terminated", "failedCommands",
                    "ignoredReports", "collectedFiles")
_RUN_TEXT_FIELDS = ("silentSkipNote", "orphanNote", "mergedCommand", "onlyFailed",
                    "reason")
_RUN_OUTCOMES = {0: "passed", 1: "blocked", 2: "incomplete", 3: "failed"}


def _run_record_node_id(name):
    base = os.path.basename(name)
    if base.startswith("test-runs-"):
        base = base[len("test-runs-"):]
    if base.endswith(".json"):
        base = base[:-len(".json")]
    return base


def _run_record_archives(feature_dir):
    """各单测节点留档的执行记录（``test-runs-<节点名>.json``）。"""
    directory = _evidence_dir(feature_dir)
    if not os.path.isdir(directory):
        return []
    names = [name for name in os.listdir(directory)
             if name.startswith("test-runs-") and name.endswith(".json")]
    return [os.path.join(directory, name)
            for name in sorted(names, key=lambda item:
                               (_node_order(_run_record_node_id(item))[0], item))]


def _run_outcome_rank(value):
    text = str(value or "").strip().lower()
    return {"passed": 0, "pass": 0, "blocked": 1, "incomplete": 2,
            "pending": 2, "failed": 3, "fail": 3}.get(text, 2)


def _finalize_run_records(feature_dir, expected_nodes=None):
    """把各单测节点的执行记录合并回 ``review/evidence/test-runs.json``。

    并发节点各写 ``test-runs-<节点>.json``；不合并的话，后完成的节点会把
    先完成的记录覆盖掉，``post_verify`` 的新鲜验证就只能看到一个节点。
    """
    files = _run_record_archives(feature_dir)
    if not files:
        return None
    merged_tests = {key: [] for key in _RUN_LIST_FIELDS}
    counts_total = None
    started = []
    finished = []
    fingerprints = []
    budget = 0
    rank = 0
    covered = []
    texts = {key: [] for key in _RUN_TEXT_FIELDS}
    compile_groups = []
    early_probe = []
    repo_root = ""
    for path in files:
        payload = _read_json(path)
        if not isinstance(payload, dict) or not payload:
            continue
        covered.append(_run_record_node_id(path))
        tests = payload.get("tests") if isinstance(payload.get("tests"), dict) else {}
        for key in _RUN_LIST_FIELDS:
            merged_tests[key].extend(tests.get(key) or [])
        counts = tests.get("counts")
        if isinstance(counts, dict):
            if counts_total is None:
                counts_total = {"passed": 0, "failed": 0, "skipped": 0, "total": 0}
            for key in counts_total:
                try:
                    counts_total[key] += int(counts.get(key) or 0)
                except (TypeError, ValueError):
                    pass
        if tests.get("emptyTestRun"):
            merged_tests["emptyTestRun"] = True
        for key in _RUN_TEXT_FIELDS:
            value = str(tests.get(key) or "").strip()
            if value:
                texts[key].append(value)
        if isinstance(payload.get("compile"), dict) \
                and (payload["compile"].get("commands") or []):
            compile_groups.append(payload["compile"])
        if payload.get("earlyProbeGate"):
            early_probe.extend(payload.get("earlyProbeGate") or [])
        rank = max(rank, _run_outcome_rank(payload.get("outcome")))
        for key, bucket in (("startedAt", started), ("finishedAt", finished)):
            value = str(payload.get(key) or tests.get(key) or "").strip()
            if value:
                bucket.append(value)
        fingerprint = str(payload.get("finishedCodeFingerprint")
                          or payload.get("codeFingerprint") or "").strip()
        if fingerprint:
            fingerprints.append(fingerprint)
        try:
            budget += int(payload.get("budgetSeconds")
                          or tests.get("budgetSeconds") or 0)
        except (TypeError, ValueError):
            pass
        if not repo_root:
            repo_root = str(payload.get("repoRoot") or "")
    expected = list(expected_nodes or covered)
    missing = [node_id for node_id in expected if node_id not in covered]
    if missing:
        rank = max(rank, 2)
    merged_tests["counts"] = counts_total
    for key in _RUN_TEXT_FIELDS:
        if texts[key]:
            merged_tests[key] = u"；".join(texts[key])
    merged = {
        "schemaVersion": 1,
        "repoRoot": repo_root,
        "startedAt": min(started) if started else "",
        "finishedAt": max(finished) if finished else "",
        "budgetSeconds": budget,
        "outcome": _RUN_OUTCOMES[rank],
        "coveredNodes": covered,
        "expectedNodes": expected,
        "tests": merged_tests,
    }
    if missing:
        merged["missingNodes"] = missing
    if compile_groups:
        merged["compile"] = {
            "commands": [item for group in compile_groups
                         for item in (group.get("commands") or [])],
            "failed": sum(int(group.get("failed") or 0) for group in compile_groups),
            "terminatedCount": sum(int(group.get("terminatedCount") or 0)
                                   for group in compile_groups),
        }
    if early_probe:
        merged["earlyProbeGate"] = early_probe
    unique = sorted(set(fingerprints))
    if len(unique) == 1:
        merged["finishedCodeFingerprint"] = unique[0]
    elif unique:
        # 节点之间代码指纹不一致 —— 不能宣称证据对应当前代码。
        merged["finishedCodeFingerprint"] = ""
        merged["fingerprints"] = unique
    path = os.path.join(_evidence_dir(feature_dir), "test-runs.json")
    _atomic_json(path, merged)
    return path


def _test_budget_used(context):
    """本轮已经花在单测节点上的秒数（跨段累计）。

    ``state["completedNodes"]`` 要等 ``run_plan`` 返回才回写，**段内已跑完的
    单测节点在里面看不到** —— 只读它，同一段里每个节点都以为预算还没动，
    合计能超出 ``--test-budget``。段内跑完的节点由 :func:`_account_test_budget`
    现算现加。
    """
    plan_by_id = context.get("plan_by_id") or {}
    used = 0.0
    state = context.get("state") or {}
    # ``nodeResults`` 是 ``completedNodes`` 的超集（失败的节点也留痕）——
    # 失败的单测节点一样烧掉了预算，不能只算成功的。
    recorded = state.get("nodeResults") or state.get("completedNodes") or {}
    for node_id, result in recorded.items():
        if (plan_by_id.get(node_id) or {}).get("kind") == "test":
            used += float(result.get("durationSeconds") or 0)
    with _TEST_BUDGET_LOCK:
        used += float(context.get("test_budget_used") or 0)
    return used


def _account_test_budget(context, node_id, result):
    """一个单测节点跑完了 —— 把它的耗时记进本段的预算账。"""
    if ((context.get("plan_by_id") or {}).get(node_id) or {}).get("kind") != "test":
        return
    with _TEST_BUDGET_LOCK:
        context["test_budget_used"] = (float(context.get("test_budget_used") or 0)
                                       + float(result.get("durationSeconds") or 0))


def _ensure_fresh_probe(context):
    """单测节点开跑前 —— **探针证据过期就先刷新一次**。

    ## 为什么要有这一步

    ``--resume`` 跨段时，已经跑完的节点（含 ``early-probe``）会被剔出本段
    计划（见 :func:`_invocation_plan`）—— 于是本段开跑时，探针证据早就过了
    门禁的 5 分钟有效期，**整条单测节点必然被门禁拦死**。

    ## 口径

    - 门禁本来就过 → 不用刷新；
    - 门禁没过、但证据还新鲜（≤ 240 秒）→ 拦的是别的原因（服务没起来之类），
      刷新也没用 → 不刷新；
    - 门禁没过、证据已过期（或压根没有）→ 刷新一次。

    返回 ``None``（不需要刷新）或**刷新失败的结果字典**（调用方按失败路径走）。
    """
    feature_dir = context.get("feature_dir") or ""
    blocking = _probe_gate_blocking(feature_dir, context.get("probe_run_id") or "")
    if not blocking:
        return None
    age = _probe_evidence_age(feature_dir)
    if age is not None and age <= PROBE_REFRESH_MAX_AGE_SECONDS:
        return None
    timeout = max(5, int(context["args"].get("probe_timeout") or 10) + 10)
    with _PROBE_REFRESH_LOCK:
        if _PROBE_REFRESH_STATE.get("refreshed"):
            # **本进程已经刷新过一次** —— 别的节点直接用刷新后的证据。
            return None
        result = _run_cli(
            _probe_argv(context, context["args"].get("probe_timeout") or 10),
            timeout,
            log_path=_log_path(feature_dir, "probe-refresh"),
            prefix="probe-refresh")
        if result.get("ok"):
            _PROBE_REFRESH_STATE["refreshed"] = True
            return None
    result["reason"] = _reason_text(
        u"探针刷新失败（原有证据已过期，单测节点不能开跑）",
        u"门禁原因：%s" % u"；".join(item for item in blocking if item),
        _probe_failure_reason(feature_dir),
        u"日志：%s" % (result.get("logPath") or u"无"))
    return result


def _run_test(node, context):
    payload = node.get("payload") or {}
    # **仓库不在本机 → 这一类单测没跑** —— 如实记阻塞，别把
    # 「目录不存在」当成「用例失败」。
    if _repo_missing(payload.get("repoRoot") or ""):
        return _repo_unavailable_result(payload.get("repoRoot") or "", u"单测")
    used = _test_budget_used(context)
    remaining = float(payload.get("testBudgetSeconds")
                      or context["args"]["test_budget"]) - used
    if remaining <= 0:
        return {"ok": False, "skipped": True, "durationSeconds": 0,
                "reason": "单测节点总预算已用尽"}
    # **探针证据过期 → 先刷新** —— 否则本段开跑就被门禁拦死（见 _ensure_fresh_probe）。
    stale = _ensure_fresh_probe(context)
    if stale is not None:
        return stale
    budget = max(1, min(_effective_timeout(node), int(remaining)))
    command_timeout = min(payload.get("commandTimeoutSeconds")
                          or context["args"]["test_timeout"], budget)
    argv = [os.path.join(ROOT, "hooks", "run_tests.py")]
    argv += _common_args(context["args"])
    argv += ["--repo", payload.get("repoRoot") or context["repo_root"],
             "--timeout", str(command_timeout), "--budget", str(budget)]
    for command in payload.get("commands") or []:
        argv += ["--test-cmd", command]
    if payload.get("onlyFailed"):
        argv.append("--only-failed")
    # **每个节点写自己的证据文件** —— 并发节点写同一个 unit-test.json 会互相抹掉。
    argv += ["--evidence-name",
             payload.get("evidenceName") or ("unit-test-%s" % node["id"])]
    # 执行记录与日志同样隔离：``test-runs.json`` 只有一份，并发节点会互相覆盖。
    argv += ["--run-name", "test-runs-%s" % node["id"],
             "--log-prefix", node["id"]]
    if context.get("probe_run_id"):
        argv += ["--probe-run-id", context["probe_run_id"]]
    result = _run_cli(argv, budget + 10,
                      log_path=_log_path(context["feature_dir"], node["id"]),
                      prefix=node.get("id") or "")
    # 证据生命周期：**先盖章留档，再合并回收编器认的位置**。
    # 每跑完一个单测节点就合并一次 —— 这样即使后面暂停或失败，
    # 磁盘上也一直有一份说清「跑到哪、覆盖了哪些节点」的记录。
    # **盖章与合并必须串行** —— 并发节点同时合并会互相覆盖。
    expected = _test_node_ids(context.get("plan_by_id") or {})
    with _TEST_EVIDENCE_LOCK:
        _stamp_test_evidence(context["feature_dir"], node["id"], expected)
        try:
            _finalize_test_evidence(context["feature_dir"], expected)
            _finalize_run_records(context["feature_dir"], expected)
        except Exception as error:
            emit(sys.stderr, "[pipeline] 合并单测证据失败：%s\n" % error)
    return _fill_failure_reason(node, context, result)


def _run_ab(node, context):
    timeout = _effective_timeout(node)
    payload = node.get("payload") or {}
    # **版本回归测试要在仓库里建基线 worktree** —— 仓库不在本机就做不了，如实记阻塞。
    if _repo_missing(context.get("repo_root") or ""):
        return _repo_unavailable_result(context.get("repo_root") or "", u"版本回归测试")
    argv = [os.path.join(ROOT, "hooks", "ab_compare.py")]
    argv += _common_args(context["args"])
    argv += ["--repo", context["repo_root"],
             "--budget", str(timeout),
             "--wait-timeout", str(context["args"]["service_timeout"])]
    if payload.get("serialAbStart") or context["args"].get("serial_ab_start"):
        argv.append("--serial-ab-start")
    result = _run_cli(argv, timeout + 60,
                      log_path=_log_path(context["feature_dir"], node["id"]),
                      prefix=node.get("id") or "")
    return _fill_failure_reason(node, context, result)


def run_node(node, context):
    kind = node.get("kind")
    if kind == "build":
        return _run_build(node, context)
    if kind == "service":
        return _run_service(node, context)
    if kind == "probe":
        return _run_probe(node, context)
    if kind == "test":
        return _run_test(node, context)
    if kind == "ab":
        return _run_ab(node, context)
    return {"ok": False, "reason": "不支持的节点类型：%s" % kind}


def _phase(kind):
    return {"build": "compile", "service": "service", "probe": "api",
            "test": "unit", "ab": "ab"}.get(kind, kind or "test")


def _on_event(context, event):
    name = event.get("event") or ""
    node_id = event.get("id") or ""
    if name == "node.started":
        emit(sys.stdout, "[pipeline] 开始 %s\n" % node_id)
    elif name == "node.finished":
        result = event.get("result") or {}
        _account_test_budget(context, node_id, result)
        emit(sys.stdout, "[pipeline] 完成 %s：%s（%.1f 秒）\n" % (
            node_id, event.get("status"), result.get("durationSeconds") or 0.0))
        try:
            timeline.record(
                context["feature_dir"], u"运行时 · %s" % node_id,
                phase=_phase((context["plan_by_id"].get(node_id) or {}).get("kind")),
                status=timeline.STATUS_OK if event.get("status") == "succeeded"
                else timeline.STATUS_FAILED,
                duration_seconds=result.get("durationSeconds") or 0.0,
                detail=result.get("reason") or "")
            timeline.render_markdown(context["feature_dir"])
        except Exception:
            pass
    else:
        emit(sys.stdout, "[pipeline] %s %s%s\n" % (
            name, node_id,
            ("：" + event.get("reason")) if event.get("reason") else ""))


def _safe_result(value):
    if isinstance(value, dict):
        return {key: _safe_result(item) for key, item in value.items()
                if key not in ("output", "stdout", "stderr")}
    if isinstance(value, list):
        return [_safe_result(item) for item in value]
    return value


def _record_skipped_nodes(feature_dir, result):
    path = os.path.join(feature_dir, "review", "evidence", "skipped-tests.json")
    payload = _read_json(path)
    if not isinstance(payload, dict):
        payload = {}
    cases = payload.get("cases")
    if not isinstance(cases, list):
        cases = []
    blocked = payload.get("blockedClasses")
    if not isinstance(blocked, dict):
        blocked = {}
    # **类别名用规范证据类别** —— 门禁只认这些（早先写的 runtime /
    # integration 门禁认不出，这次豁免会落空）。
    class_for_kind = {"build": "compile", "service": "runtimeCheck",
                      "probe": "runtimeCheck", "test": "unitTest",
                      "ab": "abCompare"}
    changed = False
    for node in result.get("nodes") or []:
        node_result = node.get("result") or {}
        status = node.get("status")
        if status not in ("skipped", "blocked"):
            # **超时不算「未执行」** —— 节点跑过了，是失败；
            # 失败的原因在编译/测试产物与时间线里，写成整类豁免
            # 会把这次失败盖掉。
            continue
        reason = node_result.get("reason") or "运行时节点未执行"
        key = review_skipped.canonical_class(
            class_for_kind.get(node.get("kind"), "runtimeCheck"))
        previous = blocked.get(key) if isinstance(blocked.get(key), dict) else {}
        old_reason = previous.get("reason") or ""
        combined = old_reason
        for item in (old_reason, reason):
            if item and item not in combined.split("；"):
                combined = (combined + "；" + item) if combined else item
        record = dict(previous)
        record["reason"] = combined
        # **豁免依据（blockedBy）** —— 门禁要拿它核对，不能只写一句原因。
        # 「依赖节点失败」与「超出本轮预算」是编排原因，用 code: 前缀。
        raw_refs = record.get("blockedBy")
        refs = []
        if isinstance(raw_refs, list):
            for item in raw_refs:
                if isinstance(item, str) and item.strip() and item not in refs:
                    refs.append(item)
        ref = ("code:%s" % review_skipped.DEPENDENCY_FAILED
               if status == "blocked"
               else "code:%s" % review_skipped.BUDGET_EXCEEDED)
        # **节点自己给出的豁免依据优先** —— 「被测项目不在本机」
        # （code:repo-unavailable）与「依赖节点失败」不是一回事，
        # 一律记成依赖失败会让报告里的原因说错。
        own_refs = node_result.get("blockedBy")
        if isinstance(own_refs, list) and own_refs:
            for item in own_refs:
                if isinstance(item, str) and item.strip() and item not in refs:
                    refs.append(item)
        elif ref not in refs:
            refs.append(ref)
        record["blockedBy"] = refs
        blocked[key] = record
        changed = True
    if changed:
        payload["cases"] = cases
        payload["blockedClasses"] = blocked
        _atomic_json(path, payload)
    return path if changed else None


def _invocation_plan(plan, state, segment_budget, defer):
    completed = state.get("completedNodes") or {}
    pending = []
    for node in plan.get("nodes") or []:
        if node["id"] in completed:
            continue
        current = dict(node)
        current["dependsOn"] = [item for item in current.get("dependsOn") or []
                                if item not in completed]
        pending.append(current)
    invocation = dict(plan)
    invocation["nodes"] = pending
    invocation["budgetSeconds"] = segment_budget
    invocation["options"] = dict(plan.get("options") or {}, deferIfNotFit=defer)
    return invocation


def _merged_result(plan, state, current, segment_duration):
    completed = state.get("completedNodes") or {}
    current_by_id = {item.get("id"): item for item in current.get("nodes") or []}
    nodes = []
    for node in plan.get("nodes") or []:
        node_id = node["id"]
        if node_id in completed:
            result = dict(completed[node_id])
            result["status"] = "succeeded"
            nodes.append({"id": node_id, "kind": node.get("kind"),
                          "resource": node.get("resource"),
                          "dependsOn": list(node.get("dependsOn") or []),
                          "status": "succeeded", "result": result})
        elif node_id in current_by_id:
            nodes.append(current_by_id[node_id])
        else:
            nodes.append({"id": node_id, "kind": node.get("kind"),
                          "resource": node.get("resource"),
                          "dependsOn": list(node.get("dependsOn") or []),
                          "status": "pending", "result": {}})
    statuses = ("succeeded", "failed", "blocked", "skipped", "pending")
    counts = {status: sum(1 for item in nodes if item.get("status") == status)
              for status in statuses}
    outcome = current.get("outcome") or "failed"
    if outcome == "paused" and counts["pending"] == 0:
        outcome = "passed"
    ok = outcome == "passed" and counts["pending"] == 0
    merged = {
        "schemaVersion": 1,
        "feature": plan.get("feature"),
        "outcome": outcome,
        "ok": ok,
        "counts": counts,
        "nodes": nodes,
        "durationSeconds": float(state.get("elapsedSeconds") or 0),
        "segmentDurationSeconds": segment_duration,
        "segmentCount": int(state.get("segmentCount") or 0),
        "budgetExceeded": bool(current.get("budgetExceeded")),
    }
    if current.get("error"):
        merged["error"] = current["error"]
    return merged


def _run_pipeline(args, feature, feature_dir, plan_path, result_path):
    try:
        targets = testscope.read_targets(feature_dir)
        scope = testscope.read_scope(feature_dir)
        plan = build_plan(args, feature_dir, targets, scope)
        testpipeline.validate_plan(plan)
    except Exception as error:
        emit(sys.stderr, "[pipeline] 生成运行时计划失败：%s\n" % error)
        return 1
    _atomic_json(plan_path, plan)

    if args.get("dry_run"):
        emit(sys.stdout, json.dumps(plan, ensure_ascii=False, indent=2))
        emit(sys.stdout, "\n运行时计划：%s\n" % plan_path)
        return 0

    fingerprint = pipeline_state.plan_hash(plan)
    existing = pipeline_state.load(feature_dir)
    #: 上一轮证据被归档到的目录 —— 本轮失败时用它把成功的证据放回原位。
    archive_dir = ""
    if args.get("resume"):
        state = existing if existing and existing.get("planHash") == fingerprint else {}
        if not state:
            emit(sys.stderr, "[pipeline] 没有匹配的分段状态，不能 --resume\n")
            _atomic_json(result_path, {"schemaVersion": 1, "ok": False,
                                       "outcome": "blocked",
                                       "reason": "分段状态缺失或计划已变化"})
            return 1
    else:
        archive_dir = _reset_run_evidence(feature_dir, args.get("phase") or "all")
        # **重复运行继承已耗预算** —— 以前的 elapsedSeconds 随新 state 归零，
        # 反复重跑等于可以无限烧时间。只有显式 ``--reset-budget`` 才清零。
        inherited = 0.0
        if (not args.get("reset_budget") and existing
                and existing.get("planHash") == fingerprint):
            try:
                inherited = max(0.0, float(existing.get("elapsedSeconds") or 0))
            except (TypeError, ValueError):
                inherited = 0.0
        state = pipeline_state.create(feature, fingerprint)
        if inherited > 0:
            state["elapsedSeconds"] = round(inherited, 6)
            state["budgetInheritedSeconds"] = round(inherited, 6)

    # **前置检查也计入预算** —— 每次重跑前先跑一次 preflight，不计时就是白烧。
    if not (args.get("resume") and state.get("completedNodes")):
        preflight_started = time.time()
        preflight_argv = [os.path.join(ROOT, "hooks", "preflight_check.py")] \
            + _common_args(args)
        # **分段跑时只查范围级** —— 两个原因：
        # 1. 端到端用例清单这时可能还没生成（端到端节点在准备节点之后才跑），
        #    拿「开跑前」口径去查会凭空多一条「要做端到端却没有用例清单」，
        #    把编译与起服务挡在门外；
        # 2. 测试阶段的服务是**准备阶段起好的**，「服务已 ready 但缺 5 分钟内的
        #    探针」这条必然命中 —— 而探针恰恰是本编排自己下一个节点要跑的，
        #    等它跑完再查才对。
        # 探针授权与新鲜度由**本编排的探针节点**和收工检查（check_all）兜着。
        if (args.get("phase") or "all") in ("prepare", "test"):
            preflight_argv += ["--stage", "scope"]
        preflight = _run_cli(
            preflight_argv,
            60, log_path=_log_path(feature_dir, "preflight"), prefix="preflight")
        preflight_seconds = max(0.0, time.time() - preflight_started)
        if preflight_seconds > 0:
            state["elapsedSeconds"] = round(
                float(state.get("elapsedSeconds") or 0) + preflight_seconds, 6)
            pipeline_state.save(feature_dir, state)
        if not preflight.get("ok"):
            emit(sys.stderr, "[pipeline] 前置检查未通过，未执行任何节点。日志：%s\n"
                 % preflight.get("logPath"))
            _atomic_json(result_path, {"schemaVersion": 1, "ok": False,
                                       "outcome": "blocked", "preflight": preflight})
            return 1

    elapsed = float(state.get("elapsedSeconds") or 0)
    overall_remaining = float(args["budget"]) - elapsed
    if overall_remaining <= 0:
        state["status"] = "failed"
        pipeline_state.save(feature_dir, state)
        result = _merged_result(plan, state, {
            "outcome": "budget_exceeded", "budgetExceeded": True, "nodes": []}, 0)
        _atomic_json(result_path, _safe_result(result))
        return 1
    segment_budget = min(float(args["segment_seconds"]), overall_remaining)
    defer = overall_remaining >= float(args["segment_seconds"])
    invocation = _invocation_plan(plan, state, segment_budget, defer)
    if not invocation["nodes"]:
        test_ids = [node["id"] for node in plan["nodes"] if node.get("kind") == "test"]
        if test_ids:
            _finalize_test_evidence(feature_dir, test_ids)
            _finalize_run_records(feature_dir, test_ids)
        build_ids = [node["id"] for node in plan["nodes"] if node.get("kind") == "build"]
        if build_ids:
            with _BUILD_EVIDENCE_LOCK:
                _finalize_build_evidence(feature_dir, build_ids,
                                         state.get("nodeResults") or {})
        state["status"] = "completed"
        pipeline_state.save(feature_dir, state)
        result = _merged_result(plan, state, {
            "outcome": "passed", "nodes": []}, 0)
        _atomic_json(result_path, _safe_result(result))
        return 0

    repo_root = (args.get("repo") or _target(targets, "backend").get("path")
                 or _target(targets, "frontend").get("path") or "")
    execution_lease.update_manifest(
        feature_dir, repoRoot=os.path.abspath(repo_root) if repo_root else "")
    context = {
        "args": args, "feature_dir": feature_dir, "repo_root": repo_root,
        "state": state,
        "plan_by_id": {node["id"]: node for node in plan["nodes"]},
        # **这一轮的标识** —— 并发的单测节点共用同一次用户授权。
        # 用「计划指纹 + 本轮开始时间」：resume 跨段不变，重跑一轮就变了。
        "probe_run_id": "%s@%s" % (fingerprint[:12], state.get("startedAt") or ""),
    }
    state["segmentCount"] = int(state.get("segmentCount") or 0) + 1
    process.append_event(feature_dir, "pipeline.started", "test 运行时编排开始",
                         budgetSeconds=args["budget"], nodes=len(invocation["nodes"]),
                         resumed=bool(args.get("resume")),
                         segment=state["segmentCount"])
    started = time.time()
    try:
        current = testpipeline.run_plan(
            invocation, lambda node: run_node(node, context),
            on_event=lambda event: _on_event(context, event))
    except Exception as error:
        current = {"schemaVersion": 1, "ok": False, "outcome": "failed",
                   "error": str(error), "nodes": []}
    segment_duration = max(0.0, time.time() - started)
    for item in current.get("nodes") or []:
        pipeline_state.record_result(state, item.get("id"), item.get("status"),
                                     item.get("result") or {})
    state["elapsedSeconds"] = round(
        float(state.get("elapsedSeconds") or 0) + segment_duration, 6)

    completed = state.get("completedNodes") or {}
    test_ids = [node["id"] for node in plan["nodes"] if node.get("kind") == "test"]
    if test_ids:
        # 不管这轮跑完没有，都合并一次 —— 没跑到的节点写进 missingNodes，
        # 收编器据此判「本轮没跑完」，而不是把上一轮的旧结果当成这轮的。
        _finalize_test_evidence(feature_dir, test_ids)
        _finalize_run_records(feature_dir, test_ids)
    build_ids = [node["id"] for node in plan["nodes"] if node.get("kind") == "build"]
    if build_ids:
        # **段末统一合并一次** —— 编译节点各写各的 ``compile-<节点>.txt``，
        # 合并放进锁里（并发编译时不会互相覆盖）。
        with _BUILD_EVIDENCE_LOCK:
            _finalize_build_evidence(feature_dir, build_ids,
                                     state.get("nodeResults") or {})
    all_completed = all(node["id"] in completed for node in plan["nodes"])
    if current.get("outcome") == "paused" and not all_completed:
        state["status"] = "paused"
    elif all_completed:
        state["status"] = "completed"
    else:
        state["status"] = "failed"
    pipeline_state.save(feature_dir, state)

    result = _merged_result(plan, state, current, segment_duration)
    result["planPath"] = plan_path
    result["statePath"] = pipeline_state.state_path(feature_dir)
    # **本轮没跑成 → 把上一轮成功的证据放回原位** ——
    # 否则门禁只会说「缺证据」，明明上一轮已经验过（白跑一轮）。
    if not result.get("ok") and archive_dir:
        restored = _restore_archived_success(feature_dir, archive_dir)
        if restored:
            emit(sys.stdout, "[pipeline] 本轮未通过，已把上一轮成功的证据放回原位：%s\n"
                             % u"、".join(restored))
    skipped_path = _record_skipped_nodes(feature_dir, result)
    if skipped_path:
        result["skippedTestsPath"] = skipped_path
    _atomic_json(result_path, _safe_result(result))
    if result["outcome"] == "paused":
        execution_lease.update_manifest(feature_dir, status="paused")
    process.append_event(feature_dir, "pipeline.finished", "test 运行时编排结束",
                         outcome=result["outcome"],
                         durationSeconds=result["durationSeconds"])
    if result["outcome"] == "paused":
        emit(sys.stdout, "[pipeline] 本段完成，使用 --resume 继续：%s\n" % result_path)
        return 2
    emit(sys.stdout, "[pipeline] %s：%s\n" % (
        "通过" if result.get("ok") else "未通过", result_path))
    return 0 if result.get("ok") else 1


def main(argv):
    try:
        args = parse_args(argv)
    except ValueError as error:
        emit(sys.stderr, "[pipeline] 参数错误：%s\n" % error)
        return 1
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[pipeline] 没给 feature\n")
        return 1
    args["feature"] = feature
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[pipeline] 认不出项目目录\n")
        return 1
    args["project_dir"] = project_dir
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[pipeline] feature 目录不存在：%s\n" % feature_dir)
        return 1
    evidence_dir = os.path.join(feature_dir, "review", "evidence")
    try:
        os.makedirs(evidence_dir)
    except OSError:
        pass
    plan_path = os.path.join(evidence_dir, "runtime-plan.json")
    result_path = os.path.join(evidence_dir, "runtime-result.json")
    try:
        with execution_lease.acquire(feature_dir, feature=feature,
                                     project_dir=project_dir,
                                     repo_root=args.get("repo") or ""):
            return _run_pipeline(args, feature, feature_dir, plan_path, result_path)
    except execution_lease.ExecutionLeaseBusy as error:
        emit(sys.stderr, "[pipeline] %s\n" % error)
        _atomic_json(result_path, {"schemaVersion": 1, "ok": False,
                                   "outcome": "blocked", "reason": str(error)})
        return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit(sys.stderr, "[pipeline] 执行出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
