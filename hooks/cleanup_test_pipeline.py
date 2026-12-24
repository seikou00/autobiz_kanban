#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理被硬杀的中断测试管道留下的版本回归测试服务和 worktree。"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import execution_lease  # noqa: E402


def parse_args(argv):
    parsed = {"feature": "", "project_dir": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("--feature", "-f", "--project-dir", "--project") \
                and index + 1 < len(argv):
            key = "feature" if token in ("--feature", "-f") else "project_dir"
            parsed[key] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    return parsed


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    project_dir = (args.get("project_dir") or os.environ.get("PROJECT_DIR")
                   or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not feature or not project_dir:
        return 0
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        return 0
    try:
        result = execution_lease.cleanup_stale(feature_dir)
    except Exception as error:
        print("[cleanup] 清理中断测试管道失败：%s" % error)
        return 1
    print("[cleanup] %s" % json.dumps(result, ensure_ascii=False, sort_keys=True))
    # **造数残留也要看得见** —— 这个脚本只清版本回归测试服务与 worktree，
    # 造数数据留着没人知道：库里会一直堆带 marker 的垃圾行。
    try:
        from board_core.review import dataexec
        residual = dataexec.residual_runs(feature_dir)
    except Exception:
        residual = []
    for item in residual or []:
        print("[cleanup] 有未清理的造数残留：runId=%s planId=%s status=%s —— "
              "请跑 hooks/test_data.py cleanup --run-id %s（需要单独批准）"
              % (item.get("runId") or "", item.get("planId") or "",
                 item.get("status") or "", item.get("runId") or ""))
    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
