#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""声明式造数引擎 CLI：plan / approve / run / verify / cleanup / status。"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import dataexec  # noqa: E402


def _emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _feature_dir(args):
    feature = (args.feature or os.environ.get("FEATURE_ID") or "").strip()
    if not feature:
        raise ValueError("需要 --feature 或 FEATURE_ID")
    if feature in (".", "..") or "/" in feature or "\\" in feature:
        raise ValueError("feature 不能包含路径分隔符")
    project = (args.project_dir or os.environ.get("PROJECT_DIR") or "").strip()
    if not project:
        raise ValueError("需要 --project-dir 或 PROJECT_DIR")
    path = os.path.join(project, ".autobizdevops", "features", feature)
    if not os.path.isdir(path):
        raise ValueError("feature 目录不存在：%s" % path)
    return os.path.realpath(path)


def _confirm(plan, approval):
    summary = {
        "planId": plan["planId"], "planHash": plan["planHash"],
        "operation": approval["operation"], "runId": approval["runId"],
        "scope": approval["scope"], "expiresAt": approval["expiresAt"],
    }
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    sys.stdout.write("输入 APPROVE %s 确认执行：" % plan["planHash"][:12])
    sys.stdout.flush()
    return sys.stdin.readline().strip() == "APPROVE %s" % plan["planHash"][:12]


def build_parser():
    parser = argparse.ArgumentParser(description="AutoBizDevOps 声明式造数引擎")
    parser.add_argument("--feature")
    parser.add_argument("--project-dir")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("plan", help="离线校验并生成计划")

    approve = sub.add_parser("approve", help="用户交互批准一轮写入")
    approve.add_argument("--plan-id", required=True)
    approve.add_argument("--operation", choices=("seed", "cleanup"), required=True)
    approve.add_argument("--run-id", default="")
    approve.add_argument("--approved-by", required=True)
    approve.add_argument("--reason", required=True)
    approve.add_argument("--expires-seconds", type=int, default=900)

    run = sub.add_parser("run", help="消费批准并执行造数")
    run.add_argument("--plan-id", required=True)
    run.add_argument("--approval-id", required=True)

    verify = sub.add_parser("verify", help="只读核验并恢复未知状态")
    verify.add_argument("--run-id", required=True)

    cleanup = sub.add_parser("cleanup", help="消费独立批准并精确清理")
    cleanup.add_argument("--run-id", required=True)
    cleanup.add_argument("--approval-id", required=True)

    sub.add_parser("status", help="查看计划、批准和执行状态")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        feature_dir = _feature_dir(args)
        if args.command == "plan":
            result = dataexec.build_plan(feature_dir)
            _emit({"ok": True, "planId": result["planId"], "planHash": result["planHash"],
                   "items": len(result["data"]), "maxRows": sum(item["limits"]["maxRows"] for item in result["data"])})
        elif args.command == "approve":
            if not sys.stdin.isatty():
                raise ValueError("approve 必须在用户终端交互执行，agent/非 TTY 调用无效")
            result = dataexec.approve(
                feature_dir, args.plan_id, args.operation, args.approved_by,
                args.reason, args.expires_seconds, args.run_id, interactive=_confirm)
            _emit({"ok": True, **{key: result[key] for key in
                                  ("approvalId", "operation", "planId", "planHash", "runId", "expiresAt")}})
        elif args.command == "run":
            result = dataexec.start_run(feature_dir, args.plan_id, args.approval_id)
            _emit({"ok": result["status"] == "succeeded", "runId": result["runId"],
                   "status": result["status"], "cleanupState": result.get("cleanupState")})
            return 0 if result["status"] == "succeeded" else 1
        elif args.command == "verify":
            result = dataexec.verify_run(feature_dir, args.run_id)
            _emit({"ok": result["status"] == "succeeded", "runId": result["runId"],
                   "status": result["status"], "cleanupState": result.get("cleanupState")})
            return 0 if result["status"] == "succeeded" else 1
        elif args.command == "cleanup":
            result = dataexec.cleanup_run(feature_dir, args.run_id, args.approval_id)
            _emit({"ok": result["status"] == "cleaned", "runId": result["runId"],
                   "status": result["status"], "cleanupState": result.get("cleanupState")})
            return 0 if result["status"] == "cleaned" else 1
        else:
            _emit({"ok": True, **dataexec.status(feature_dir)})
        return 0
    except Exception as error:
        _emit({"ok": False, "error": str(error)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
