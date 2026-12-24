#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**代码生成后的可信验证**。

在 ``code_done`` 之后、``test_done`` 之前各跑一次；不改变需求/规格/计划流程。

- ``--stage code``：质量底线 + 审查准备 + 追溯/边界/复制/发布/可观测性分析；
- ``--stage test``：增加新鲜验证与变更行覆盖率；
- ``--run``：显式自动执行编译/测试；``--http`` 跑同源联调冒烟；``--security`` 跑本机安全工具；
- ``--http-only``：服务 ready 后、正式测试前只发一条同源 GET/HEAD 或显式只读 POST 查询。

退出码：0 = 本阶段检查通过；1 = 质量底线失败、test 阶段证据不完整/失败，
或显式要求的自动执行/HTTP/安全检查未通过。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import gate  # noqa: E402
from board_core.review import postverify_actions  # noqa: E402
from board_core.review import probe  # noqa: E402
from board_core.review import testscope  # noqa: E402


def emit(stream, text):
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "repo": "",
              "stage": "test", "no_coverage": False, "run": False,
              "http": False, "http_only": False, "security": False, "repeat": 3,
              "timeout": 1800, "probe_timeout": 10, "budget": 5400}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("--feature", "--project-dir", "--project", "--repo", "--stage") \
                and index + 1 < len(argv):
            key = {"--project": "project_dir", "--project-dir": "project_dir"}.get(
                token, token[2:])
            parsed[key] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--run", "--http", "--http-only", "--security", "--no-coverage"):
            key = token[2:].replace("-", "_")
            parsed[key] = True
            index += 1
            continue
        if token in ("--repeat", "--timeout", "--probe-timeout", "--budget") \
                and index + 1 < len(argv):
            try:
                parsed[token[2:]] = int(argv[index + 1].strip())
            except Exception:
                pass
            index += 2
            continue
        index += 1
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


def resolve_repo(args, feature_dir):
    if args.get("repo"):
        return os.path.normpath(args["repo"])
    targets = testscope.read_targets(feature_dir)
    backend = targets.get("backend") or {}
    path = backend.get("path") if isinstance(backend, dict) else ""
    if isinstance(path, str) and path.strip():
        return os.path.normpath(path.strip())
    return gate.find_repo_root(feature_dir)


def _run_http_only(feature_dir, args):
    """早期模式：不做代码门禁、不解析 repo、不编译、不测试、不重复请求。"""
    timeout = max(0.5, min(60.0, float(args.get("probe_timeout") or 10)))
    result = postverify_actions.run_early_http_probe(feature_dir, timeout=timeout)
    integration = result.get("integration") or {}
    emit(sys.stdout, u"早期同源只读业务探针（1 条请求，不自动重试）：\n")
    emit(sys.stdout, u"  %s\n" % (integration.get("summary") or u"未执行"))
    emit(sys.stdout, u"  接口：%s\n" % (integration.get("interface") or u"未确定"))
    emit(sys.stdout, u"  状态：%s\n" % (
        integration.get("status") if integration.get("status") is not None else u"无响应/未执行"))
    emit(sys.stdout, u"  错误：%s\n" % (
        integration.get("error") or integration.get("reason") or u"无"))
    emit(sys.stdout, u"  影响范围：%s\n" % (
        u"、".join(integration.get("impactScope") or []) or u"未确定"))
    emit(sys.stdout, u"  阻塞数：%d\n" % int(integration.get("blockedCount") or 0))
    emit(sys.stdout, u"  requiresUserFeedback：%s\n" % (
        u"true" if integration.get("requiresUserFeedback") is True else u"false"))
    if integration.get("action"):
        emit(sys.stdout, u"  明确动作：%s\n" % integration["action"])
    if integration.get("userFeedback"):
        feedback = integration["userFeedback"]
        emit(sys.stdout, u"  授权边界：%s\n" % (
            feedback.get("authorizationBoundary")
            or u"未获用户授权不得继续正式测试或修改认证/代理/签名配置"))
    emit(sys.stdout, u"  证据：%s\n" % result.get("path"))
    return 0 if integration.get("outcome") == "pass" else 1


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[post_verify] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[post_verify] 认不出项目目录\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[post_verify] feature 目录不存在：%s\n" % feature_dir)
        return 1
    stage = args.get("stage") or "test"
    if stage not in ("code", "test"):
        emit(sys.stderr, "[post_verify] --stage 只用 code 或 test\n")
        return 1
    if args.get("http_only"):
        if stage != "test":
            emit(sys.stderr, "[post_verify] --http-only 只在 --stage test 使用\n")
            return 1
        if args.get("run") or args.get("http") or args.get("security"):
            emit(sys.stderr, "[post_verify] --http-only 不能与 --run/--http/--security 同用\n")
            return 1
        return _run_http_only(feature_dir, args)

    repo_root = resolve_repo(args, feature_dir)
    if not repo_root or not os.path.isdir(repo_root):
        emit(sys.stderr, "[post_verify] 认不出代码仓库（--repo / test-targets.json / summaries）\n")
        return 1

    if stage != "test" and (args.get("run") or args.get("http") or args.get("security")):
        emit(sys.stderr, "[post_verify] --run/--http/--security 只在 --stage test 使用\n")
        return 1

    if args.get("run"):
        try:
            gate_problems = probe.early_probe_gate(feature_dir, consume=True)
            if not isinstance(gate_problems, list):
                raise ValueError(u"早期探针门禁返回了非列表结果")
        except Exception as error:
            gate_problems = [{"level": "error",
                              "message": u"早期业务探针门禁执行失败（%s）" % error}]
        for problem in gate_problems:
            if isinstance(problem, dict) and problem.get("message"):
                emit(sys.stderr if problem.get("level") == "error" else sys.stdout,
                     u"  [早期探针] %s\n" % problem["message"])
        if any(isinstance(item, dict) and item.get("level") == "error"
               for item in gate_problems):
            emit(sys.stderr, u"[post_verify] 早期业务探针阻塞，--run 未执行编译/测试。\n")
            return 1

    result = postverify_actions.run_extended_checks(
        feature_dir, repo_root, run=bool(args.get("run")),
        http=bool(args.get("http")), security=bool(args.get("security")),
        repeat=max(1, int(args.get("repeat") or 3)),
        timeout=max(1, int(args.get("timeout") or 1800)),
        budget=max(1, int(args.get("budget") or 5400)),
        stage=stage, write_coverage=not args.get("no_coverage"))
    base = result["records"]["base"]
    emit(sys.stdout, "代码后验证（%s）：\n" % stage)
    emit(sys.stdout, "  质量底线：%s\n" % base["qualityFloor"].get("summary"))
    emit(sys.stdout, "  新鲜验证：%s\n" % base["verification"].get("summary"))
    if base.get("coverage"):
        coverage = base["coverage"]
        emit(sys.stdout, "  变更行覆盖率：%d%%（%d/%d）\n"
                         % (coverage["percent"], coverage["covered"], coverage["total"]))
    else:
        emit(sys.stdout, "  变更行覆盖率：未计算（没有可匹配的 LCOV/JaCoCo/coverage-final 数据）\n")
    emit(sys.stdout, "  追溯候选：%s\n" % result["records"]["traceability"]["record"].get("summary"))
    emit(sys.stdout, "  边界测试计划：%s\n" % result["records"]["boundaryPlan"]["record"].get("summary"))
    emit(sys.stdout, "  复制候选：%s\n" % result["records"]["copyFiles"]["record"].get("summary"))
    emit(sys.stdout, "  发布记录：%s\n" % result["records"]["release"].get("summary"))
    emit(sys.stdout, "  可观测性：%s\n" % result["records"]["observability"].get("summary"))
    emit(sys.stdout, "  后续动作：%s\n" % result["records"]["nextActions"]["record"].get("summary"))
    for label, path in sorted(result["paths"].items()):
        emit(sys.stdout, "  %s：%s\n" % (label, path))
    if base["qualityFloor"].get("findings"):
        emit(sys.stdout, "\n质量底线问题：\n")
        for item in base["qualityFloor"]["findings"]:
            location = "%s:%s" % (item.get("file"), item.get("line")) \
                if item.get("line") else item.get("file")
            emit(sys.stdout, "  [%s] %s —— %s\n"
                             % (item.get("rule"), location, item.get("message")))
    failed = base["qualityFloor"].get("outcome") != "pass"
    if stage == "test" and base["verification"].get("outcome") != "pass":
        emit(sys.stdout, "\n%s\n" % (base["verification"].get("reason")
                                     or "新鲜验证证据不完整。"))
        failed = True
    if args.get("run"):
        auto = result["records"].get("autoRun") or {}
        emit(sys.stdout, "  自动验证：%s\n" % auto.get("record", {}).get("summary"))
        failed = failed or auto.get("record", {}).get("outcome") != "pass"
    if args.get("http"):
        http_result = result["records"].get("http") or {}
        emit(sys.stdout, "  HTTP 冒烟：%s\n" %
             http_result.get("integration", {}).get("summary"))
        failed = failed or http_result.get("integration", {}).get("outcome") != "pass"
    if args.get("security"):
        security_result = result["records"].get("security") or {}
        emit(sys.stdout, "  安全扫描：%s\n" %
             security_result.get("record", {}).get("summary"))
        failed = failed or security_result.get("record", {}).get("outcome") != "pass"
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit(sys.stderr, "[post_verify] 执行出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
