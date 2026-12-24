# -*- coding: utf-8 -*-
"""**跑测试 / 编译 + 把产物收进证据目录** —— 不用人抄结论。

**什么时候跑**：测试节点（dev.test）里，按 ``review/test-scope.json`` 的建议命令
跑完测试之后；或者编译完、跑测试之前（``--compile``）。

**它做三件机械活**：

1. 跑命令（测试命令默认取自 ``review/test-scope.json``，编译命令取自
   ``review/test-targets.json`` 的 ``buildCommands`` / ``backend.build`` /
   ``frontend.build``）；
2. 把仓库里**这次跑出来的** JUnit 报告合并到
   ``review/evidence/unit-test.junit.xml``（旧报告不凑数）；
3. 算计数写 ``review/evidence/unit-test.json``；
   编译则落 ``review/evidence/compile.txt``（首行命令、末行 ``exit_code=N``）。

**跑挂如实记失败** —— 退出码、超时、零报告、点名缺失都会让本脚本非 0；
测试没过的数字照样进证据，报告里要看得见「跑了、挂了几条」。

## 用法

```bash
python hooks/run_tests.py --feature "<特性名>" [--project-dir <目录>] [--repo <仓库根>]
                          [--test-cmd "mvn -q -pl x -am test"] [--compile]
                          [--compile-cmd "mvn -q -pl x -am test-compile"] [--timeout 1800]
                          [--budget 5400] [--only-failed]
```

- ``--timeout`` —— **单条命令**的上限（秒，默认 1800）。
  想给某一条单独定超时，在 ``review/test-scope.json`` 里写成
  ``{"command": "...", "timeout": 900}``。
- ``--budget`` —— **本轮总预算**（秒，编译 + 测试加起来，**默认 5400 = 90 分钟**）。
  超了就停：已跑完的照常收证据，没跑的如实记「没跑（超出本轮预算）」。
- ``--only-failed`` —— **只重跑上一轮失败的那几条**（从已收编的 JUnit 里找）。

**测试命令分组跑**：不同构建系统之间并行（后端 maven / 前端 npm），
**同一构建系统的命令串行**（多个 maven 同时跑会抢同一个 ``target/`` 与 ``~/.m2``）。
**同形状的 maven 命令会合并成一条**（公共依赖模块只编一次、只测一次）。

**命令里的 shell 操作符会被提前拦下**（``&&`` ``|`` ``>`` ``;``）——
插件不经 shell 执行，这些符号会被当成普通参数传给程序。

跑完会写两份耗时产物：``review/timeline.json``（原始记录）与
``review/TIMELINE.md``（人读的耗时构成，按耗时从长到短排）。
**每条命令的完整输出落盘** ``review/logs/``（挂了不用重跑就能看堆栈）。

只用标准库，**要求 Python 3.7+**。
"""

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import execution_lease  # noqa: E402
from board_core.review import testexec  # noqa: E402
from board_core.review import testscope  # noqa: E402
from board_core.review import postverify  # noqa: E402
from board_core.review import process  # noqa: E402
from board_core.review import probe  # noqa: E402
from board_core.review import scan  # noqa: E402

# **本轮总预算（秒）** —— 默认 90 分钟。文档里一直写「建议 ≤ 90 分钟」，
# 但以前不传就等于**不限** —— 跑飞了也没人拦。现在默认就有个上限，
# 超了会如实记「未执行（超出本轮预算）」，不会继续烧时间。
DEFAULT_BUDGET = 5400


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "repo": "",
              "test_cmds": [], "compile_cmds": [],
              "compile": False, "timeout": testexec.TEST_TIMEOUT,
              "budget": DEFAULT_BUDGET, "only_failed": False, "keep_orphans": False,
              "evidence_name": "unit-test", "run_name": "", "log_prefix": "",
              "probe_run_id": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--repo" and index + 1 < len(argv):
            parsed["repo"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--test-cmd" and index + 1 < len(argv):
            parsed["test_cmds"].append(argv[index + 1].strip())
            index += 2
            continue
        if token == "--compile-cmd" and index + 1 < len(argv):
            parsed["compile_cmds"].append(argv[index + 1].strip())
            index += 2
            continue
        if token == "--compile":
            parsed["compile"] = True
            index += 1
            continue
        if token == "--timeout" and index + 1 < len(argv):
            try:
                parsed["timeout"] = int(argv[index + 1].strip())
            except Exception:
                pass
            index += 2
            continue
        # **本轮总预算（秒）** —— 编译 + 测试加起来最多花多久。
        # 超了就停：已跑完的照常收证据，没跑的如实记「未执行（超预算）」。
        if token == "--budget" and index + 1 < len(argv):
            try:
                parsed["budget"] = int(argv[index + 1].strip())
            except Exception:
                pass
            index += 2
            continue
        # **只重跑上次失败的那几条** —— 修完 bug 不用整轮重跑。
        if token == "--only-failed":
            parsed["only_failed"] = True
            index += 1
            continue
        # **逃生门** —— 保留「无对应源码」的报告（测试类由代码生成、
        # 或来自依赖模块时用）。默认是**不保留**（孤儿报告会把计数搞成假绿）。
        if token == "--keep-orphan-reports":
            parsed["keep_orphans"] = True
            index += 1
            continue
        # **证据落盘文件名** —— 并发跑多个单测节点时，编排给每个节点一个自己的
        # 名字；不给就用收编器认的 ``unit-test``。
        if token == "--evidence-name" and index + 1 < len(argv):
            parsed["evidence_name"] = argv[index + 1].strip() or "unit-test"
            index += 2
            continue
        # **执行记录与日志的文件名/前缀** —— 编排并发跑多个节点时各写各的，
        # 否则后完成的节点会把先完成的 ``test-runs.json`` 和日志覆盖掉。
        if token == "--run-name" and index + 1 < len(argv):
            parsed["run_name"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--log-prefix" and index + 1 < len(argv):
            parsed["log_prefix"] = argv[index + 1].strip()
            index += 2
            continue
        # **这一轮的标识** —— 同一轮里多个执行入口共用一次用户授权。
        if token == "--probe-run-id" and index + 1 < len(argv):
            parsed["probe_run_id"] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def resolve_repo_root(args, feature_dir):
    """代码仓库根 —— ``--repo`` 优先，其次后端那一份。"""
    if args.get("repo"):
        return os.path.normpath(args["repo"])
    targets = testscope.read_targets(feature_dir)
    backend = targets.get("backend") or {}
    root = backend.get("path")
    if isinstance(root, testscope.STRING_TYPES) and root.strip():
        return os.path.normpath(root.strip())
    return None


def describe(records):
    lines = []
    for item in records:
        code = item.get("exitCode")
        if item.get("skipped"):
            state = u"没跑（超出本轮预算）"
        elif item.get("rejected"):
            state = u"没跑（命令里有 shell 操作符）"
        elif item.get("timedOut"):
            # **被终止 ≠ 测试失败** —— 说清楚，免得报告写成「有测试挂了」。
            state = u"被终止（超时，%s）—— 不是断言失败" % (
                item.get("terminated") or u"已强杀")
        elif code is None:
            state = u"没跑起来"
        elif code == 0:
            if item.get("reportStatus") == "not-configured":
                state = u"成功（未配置测试报告，计数不可核对）"
            elif item.get("zeroTests"):
                state = u"成功但未执行任何用例"
            else:
                state = u"成功"
        else:
            state = u"退出码 %d" % code
        # **把耗时写出来** —— 「跑多久」和「跑没跑成」一样重要
        # （test 节点 3 小时，时间花在哪必须一眼可见）。
        elapsed = item.get("durationSeconds")
        suffix = (u"（%.0f 秒）" % elapsed) if elapsed is not None else u""
        lines.append(u"  · `%s` —— %s%s" % (item.get("command") or u"", state, suffix))
        output = (item.get("output") or "").strip()
        if output and (item.get("rejected") or item.get("timedOut")
                       or (code not in (0, None))):
            lines.append(u"      %s" % output.splitlines()[-1][:200])
        # **完整输出落在哪儿** —— 挂了不用重跑，去看日志。
        if item.get("logPath"):
            lines.append(u"      完整输出：%s" % item["logPath"])
    return u"\n".join(lines)


def _early_probe_gate(feature_dir, run_id=""):
    """直接调用早期业务探针门禁；检查器异常按阻塞处理，不能放行。

    ``run_id`` —— 这一轮的标识：同一轮里并发跑的多个入口共用一次用户授权。
    """
    try:
        problems = probe.early_probe_gate(feature_dir, consume=True, run_id=run_id)
        if not isinstance(problems, list):
            raise ValueError("早期探针门禁返回了非列表结果")
        if any(not isinstance(item, dict) or item.get("level") not in ("error", "warn", "note")
               for item in problems):
            raise ValueError("早期探针门禁返回了无法判定的结果")
        return problems
    except Exception as error:
        return [{"area": u"早期业务探针", "level": "error",
                 "message": u"早期业务探针门禁执行失败（%s）—— 无法确认是否阻塞，"
                            u"编译/测试均未执行。" % error,
                 "fix": u'python "<插件根目录>/hooks/post_verify.py" '
                        u'--feature "<特性名>" --http-only'}]


def _execution_failed(result):
    """执行门禁是否失败（未配置文件型报告本身不按零用例失败）。"""
    if not isinstance(result, dict):
        return True
    records = result.get("commands") or []
    if not records:
        return True
    for item in records:
        if not isinstance(item, dict):
            return True
        if (item.get("rejected") or item.get("skipped") or item.get("timedOut")
                or item.get("killed") or item.get("zeroTests")
                or item.get("exitCode") != 0):
            return True
    counts = result.get("counts")
    if isinstance(counts, dict):
        try:
            if int(counts.get("failed") or 0) > 0:
                return True
        except Exception:
            return True
    unconfigured = set(str(item) for item in result.get("reportNotConfiguredCommands") or [])
    unverifiable = [item for item in result.get("countsNotVerifiableCommands") or []
                    if str(item) not in unconfigured]
    return bool(result.get("emptyTestRun") or result.get("silentSkips")
                or result.get("noReportCommands") or result.get("zeroCaseCommands")
                or result.get("invalidReportCommands") or unverifiable)


def _touch_services(feature_dir):
    """给在跑的服务续命（失败也不影响流程）。"""
    try:
        from board_core.review import services
        touched = services.touch(feature_dir, None, u"跑完一轮测试")
        if touched:
            emit(sys.stdout, u"  已给 %d 个在跑的服务续命：%s\n"
                 % (len(touched), u"、".join([str(item) for item in touched])))
    except Exception:
        pass


def _write_timeline(feature_dir):
    """写耗时账本（``review/timeline.json`` + ``review/TIMELINE.md``）。"""
    try:
        from board_core.review import timeline
        timeline.render_markdown(feature_dir)
        line = timeline.summary_line(feature_dir)
        if line:
            emit(sys.stdout, u"  %s\n" % line)
    except Exception:
        pass


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[run_tests] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[run_tests] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[run_tests] feature 目录不存在：%s\n" % feature_dir)
        return 1
    repo_root = resolve_repo_root(args, feature_dir) or ""
    if not repo_root or not os.path.isdir(repo_root):
        emit(sys.stderr, "[run_tests] 认不出代码仓库（--repo 或 test-targets.json "
                         "里的 backend.path）\n")
        return 1
    try:
        with execution_lease.acquire(feature_dir, feature=feature,
                                     project_dir=project_dir, repo_root=repo_root):
            return _run_unleased(argv)
    except execution_lease.ExecutionLeaseBusy as error:
        emit(sys.stderr, "[run_tests] %s\n" % error)
        return 1


def _run_unleased(argv):
    args = parse_args(argv)
    run_name = args.get("run_name") or "test-runs"
    log_prefix = args.get("log_prefix") or ""
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[run_tests] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[run_tests] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[run_tests] feature 目录不存在：%s\n" % feature_dir)
        return 1

    repo_root = resolve_repo_root(args, feature_dir) or ""
    if not repo_root or not os.path.isdir(repo_root):
        emit(sys.stderr, "[run_tests] 认不出代码仓库（--repo 或 test-targets.json "
                         "里的 backend.path）\n")
        return 1

    record = {"feature": feature, "repoRoot": repo_root,
              "budgetSeconds": args.get("budget") or DEFAULT_BUDGET,
              "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "gitState": scan.git_state(repo_root),
              "codeFingerprint": postverify.workspace_fingerprint(repo_root)}

    # **早期探针是执行门禁，不是收工才查的前置建议** —— 必须在编译/测试
    # 启动前直接调用同一份 gate；未授权 401/阻塞当场非 0，一条命令都不跑。
    gate_problems = _early_probe_gate(feature_dir, args.get("probe_run_id") or "")
    record["earlyProbeGate"] = gate_problems
    for problem in gate_problems:
        if not isinstance(problem, dict):
            continue
        level = problem.get("level")
        caption = u"阻塞" if level == "error" else u"提醒"
        emit(sys.stderr if level == "error" else sys.stdout,
             u"  [%s] %s\n" % (caption, problem.get("message") or u"早期探针未通过"))
        if problem.get("fix"):
            emit(sys.stderr if level == "error" else sys.stdout,
                 u"      → %s\n" % problem["fix"])
    blocking = [item for item in gate_problems
                if isinstance(item, dict) and item.get("level") == "error"]
    if blocking:
        reason = u"早期业务探针门禁阻塞，编译/测试均未执行：%s" % u"；".join(
            item.get("message") or u"原因未写" for item in blocking)
        record["tests"] = {"commands": [], "counts": None, "reportFiles": [],
                           "written": [], "stale": [], "reason": reason}
        if args.get("compile"):
            record["compile"] = {"commands": [], "path": None, "reason": reason}
        record["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        record["finishedGitState"] = scan.git_state(repo_root)
        record["finishedCodeFingerprint"] = postverify.workspace_fingerprint(repo_root)
        record["outcome"] = "blocked"
        path = testexec.write_run_record(feature_dir, record, name=run_name)
        process.append_event(feature_dir, "tests.blocked", reason,
                             repoRoot=repo_root, earlyProbeBlocked=len(blocking))
        if path:
            emit(sys.stdout, u"\n执行记录已落盘：%s\n" % path)
        return 1

    process.append_event(feature_dir, "tests.started", "开始编译/测试",
                         repoRoot=repo_root, budgetSeconds=record["budgetSeconds"])
    # **预算有默认值** —— 以前不传 `--budget` 等于不限时间，跑飞了也没人拦。
    budget = args.get("budget") or DEFAULT_BUDGET
    emit(sys.stdout, u"本轮总预算：%d 秒（编译 + 测试加起来）\n" % budget)
    # **本轮预算从现在起算** —— 编译也算在里面（编译慢起来一样能吃掉一小时）。
    deadline = time.time() + budget if budget else None

    def _remaining():
        if not deadline:
            return None
        return max(0.0, deadline - time.time())

    compile_failed = False
    if args.get("compile"):
        remaining = _remaining()
        result = testexec.run_compile(feature_dir, repo_root,
                                      commands=args.get("compile_cmds") or None,
                                      timeout=args.get("timeout"),
                                      budget_seconds=remaining,
                                      log_prefix=log_prefix)
        record["compile"] = result
        if not result.get("commands"):
            emit(sys.stdout, u"没跑编译：%s\n"
                 % (result.get("reason") or u"没有编译命令"))
        else:
            emit(sys.stdout, u"编译：\n%s\n" % describe(result.get("commands") or []))
            if result.get("path"):
                emit(sys.stdout, u"编译证据已落盘：%s\n" % result["path"])
            if result.get("failed"):
                emit(sys.stdout, u"**编译没通过（%d 条命令失败）** —— 如实记进证据，"
                                 u"别当成没编译。\n" % result["failed"])
            compile_failed = bool(result.get("failed") or result.get("terminatedCount")
                                  or any(item.get("rejected") or item.get("skipped")
                                         or item.get("exitCode") not in (0,)
                                         for item in result.get("commands") or []))

    remaining = _remaining()
    result = testexec.run_tests(feature_dir, repo_root,
                                 commands=args.get("test_cmds") or None,
                                 timeout=args.get("timeout"),
                                 budget_seconds=remaining,
                                 only_failed=bool(args.get("only_failed")),
                                 keep_orphans=bool(args.get("keep_orphans")),
                                 evidence_name=args.get("evidence_name") or "unit-test",
                                 log_prefix=log_prefix)
    record["tests"] = result
    if result.get("onlyFailed"):
        emit(sys.stdout, u"  %s\n" % result["onlyFailed"])
    if result.get("mergedCommand"):
        emit(sys.stdout, u"  %s\n" % result["mergedCommand"])
    if not result.get("commands"):
        emit(sys.stdout, u"没跑测试：%s\n"
             % (result.get("reason") or u"没有可执行的测试命令"))
    else:
        emit(sys.stdout, u"测试：\n%s\n" % describe(result.get("commands") or []))
        if result.get("reportFiles"):
            emit(sys.stdout, u"  这次跑出来的报告 %d 个：%s\n"
                 % (len(result["reportFiles"]),
                    u"、".join(result["reportFiles"][:5])))
        elif result.get("stale"):
            emit(sys.stdout, u"  **没拿到这次跑出来的测试报告** —— "
                             u"仓库里有 %d 个旧报告（%s），但不是这次跑的，不收编。\n"
                 % (len(result["stale"]), u"、".join(result["stale"][:3])))
        else:
            emit(sys.stdout, u"  **没找到测试报告** —— 没有可收编的计数；"
                             u"报告里会如实写「未提供」，别手写数字。\n")
        # **孤儿报告（源码已经不在了）→ 不收编、不计数** ——
        # 收进来会把计数搞成假绿（总结写「1 通过」，产物是「30 通过」）。
        ignored = result.get("ignoredReports") or []
        if ignored:
            emit(sys.stdout, u"  **忽略了 %d 份无对应源码的报告**（旧报告 / 临时探针）：%s\n"
                 % (len(ignored),
                    u"、".join([os.path.basename(str(item.get("file") or ""))
                                for item in ignored][:5])))
            emit(sys.stdout, u"  这些**不计入计数**（细节见 unit-test.json 的 ignoredReports）。\n")
        if result.get("orphanNote"):
            emit(sys.stdout, u"  ⚠ %s\n" % result["orphanNote"])
        unconfigured = result.get("reportNotConfiguredCommands") or []
        if unconfigured:
            emit(sys.stdout, u"  **%d 条命令未配置文件型测试报告**：%s —— "
                             u"命令结果不等于零用例，但 JUnit 计数不可核对；"
                             u"证据结论按不完整处理。\n"
                     % (len(unconfigured), u"、".join(unconfigured[:5])))
        invalid_reports = result.get("invalidReportCommands") or []
        if invalid_reports:
            emit(sys.stdout, u"  **%d 条命令的报告无法解析**：%s —— 不把坏报告"
                             u"当成零用例，计数按不可核对处理。\n"
                     % (len(invalid_reports), u"、".join(invalid_reports[:5])))
        counts = result.get("counts")
        if counts:
            emit(sys.stdout, u"  计数：%d 通过 / %d 失败 / %d 跳过\n"
                 % (counts.get("passed") or 0, counts.get("failed") or 0,
                    counts.get("skipped") or 0))
        if result.get("emptyTestRun"):
            emit(sys.stdout, u"  **测试用例数为 0**（命令退出码为 0 也不算跑过）—— "
                             u"核对 -Dtest 类名、测试框架与 surefire provider；"
                             u"JUnit 4 需确认 Vintage/provider 可发现，"
                             u"JUnit 5 需确认 jupiter engine。"
                             u"对应证据按未验证处理，不要写通过。\n")
        # **被静默跳过的测试类** —— 计数干净不代表都跑了。
        # 本次实测：12 条单测全绿，但一个 JUnit 4 的类**一次都没执行**
        # （缺 vintage engine），表现是「成功但 0 条」。
        silent_skips = result.get("silentSkips") or []
        if silent_skips:
            emit(sys.stdout, u"  %s\n" % (result.get("silentSkipNote") or u""))
            emit(sys.stdout, u"  → 这些类**没跑** —— 对应结论按未验证处理，"
                             u"别写「通过」。\n")
        for path in result.get("written") or []:
            emit(sys.stdout, u"  证据已落盘：%s\n" % path)
        # **没跑起来的命令要点名** —— 它们对应的用例得记「未执行 + 原因」。
        rejected = [item for item in (result.get("commands") or [])
                    if item.get("rejected")]
        skipped = [item for item in (result.get("commands") or [])
                   if item.get("skipped")]
        if rejected:
            emit(sys.stdout, u"  **%d 条命令没跑**（里面有 shell 操作符）—— "
                             u"对应的用例要记「未执行 + 原因」，别当成跑过了。\n"
                     % len(rejected))
        if skipped:
            emit(sys.stdout, u"  **%d 条命令没跑**（超出本轮预算）—— "
                             u"对应的用例要记「未执行 + 原因：超出本轮预算」。\n"
                     % len(skipped))
        # **被终止（超时）单列** —— 不是断言失败，对应用例记「未执行 + 原因」。
        if result.get("terminatedCount"):
            emit(sys.stdout, u"  **%d 条命令被终止**（超时，插件先温和终止、"
                             u"不强就强杀）—— **这不是测试失败**；"
                             u"对应的用例要记「未执行 + 原因：命令超时被终止」。\n"
                     % result["terminatedCount"])

    record["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    record["finishedGitState"] = scan.git_state(repo_root)
    record["finishedCodeFingerprint"] = postverify.workspace_fingerprint(repo_root)
    tests_failed = _execution_failed(result)
    if compile_failed or tests_failed:
        record["outcome"] = "failed"
    elif (result.get("reportNotConfiguredCommands")
          or result.get("countsNotVerifiableCommands")):
        record["outcome"] = "incomplete"
    else:
        record["outcome"] = "passed"
    path = testexec.write_run_record(feature_dir, record, name=run_name)
    process.append_event(feature_dir, "tests.finished", "编译/测试结束",
                         repoRoot=repo_root,
                         unitFailed=int((record.get("tests") or {}).get("counts", {}).get("failed") or 0)
                         if isinstance((record.get("tests") or {}).get("counts"), dict) else None,
                         compileFailed=int((record.get("compile") or {}).get("failed") or 0))
    if path:
        emit(sys.stdout, u"\n执行记录已落盘：%s\n" % path)

    # **给在跑的服务续命** —— 刚跑完测试，服务「有人在用」，
    # 别让看门狗把它当成「没人管」收掉（TTL 按闲置算，不按存活时长算）。
    _touch_services(feature_dir)

    # **耗时账本** —— 这一轮的时间花在哪，写下来才算数。
    _write_timeline(feature_dir)
    tests_failed = _execution_failed(result)
    if compile_failed or tests_failed:
        emit(sys.stdout, u"\n**本轮未通过** —— 失败、超时、零报告或点名缺失"
                         u"都不能记为测试通过。\n")
    return 1 if compile_failed or tests_failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **执行异常不是成功** —— 可以结束流程，但必须给宿主非 0。
        import traceback
        emit(sys.stderr, "[run_tests] 执行出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
