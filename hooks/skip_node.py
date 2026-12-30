#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""UI 专用：以参数方式定位并跳过工作流节点（不依赖环境变量）。

看板 UI 在对话/skill 上下文之外触发节点跳过，没有 PLUGIN_WORKSPACE /
PROJECT_DIR / FEATURE_ID 环境变量，因此通过 --plugin-workspace / --project /
--feature 三个参数显式定位（分别镜像那三个环境变量）。底层跳过逻辑与状态写入
复用 update_checkpoint.py 的现成函数，本脚本只负责参数式入口。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.paths import get_plugin_output_workspace  # noqa: E402
from hooks.update_checkpoint import (  # noqa: E402
    prepare_enable_update,
    prepare_skip_update,
    summary_required,
    write_enable_hook_logs,
    write_result_json,
    write_skip_hook_logs,
)
from board_core.state_store import write_state_records  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="UI 直调：跳过工作流节点（参数式定位，不依赖环境变量）",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--plugin-workspace",
        required=True,
        help="项目集合工作区路径（对应 PLUGIN_WORKSPACE 环境变量）",
    )
    parser.add_argument(
        "--project",
        required=True,
        help="项目目录名（对应 PROJECT_DIR 环境变量）",
    )
    parser.add_argument(
        "--feature",
        "-f",
        required=True,
        help="feature slug（对应 FEATURE_ID 环境变量）",
    )
    parser.add_argument(
        "--skip-node",
        action="append",
        default=[],
        help="要跳过的工作流节点 id（如 test.e2e）；可重复",
    )
    parser.add_argument(
        "--enable-node",
        action="append",
        default=[],
        help="重新启用之前跳过、尚未开始的节点 id（如 test.e2e）；可重复",
    )
    parser.add_argument(
        "--reason",
        dest="reason",
        default="",
        help=("跳过原因（会写进 feature 记录的 workflowSkipReasons）。"
              "跳过 test.review / test.e2e 这类节点必须说清为什么 —— "
              "没有原因时报告只能写「未做」，读者分不清是主动跳过还是没扫到文件。"
              "本参数对本次跳过的所有节点生效。"),
    )
    parser.add_argument("--dry-run", action="store_true", help="只校验不写入")
    parser.add_argument(
        "--json",
        dest="json",
        action="store_true",
        default=True,
        help="输出 JSON 结果（默认开启，前端直调使用）",
    )
    parser.add_argument(
        "--no-json",
        dest="json",
        action="store_false",
        help="改为输出人类可读文本（默认 JSON）",
    )
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if bool(args.skip_node) == bool(args.enable_node):
        print("skip 失败: 必须且只能提供 --skip-node 或 --enable-node 之一", file=sys.stderr)
        return 0
    enabling = bool(args.enable_node)
    target_nodes = args.enable_node if enabling else args.skip_node

    try:
        workspace = get_plugin_output_workspace(
            env={
                "PLUGIN_WORKSPACE": args.plugin_workspace,
                "PROJECT_DIR": args.project,
            }
        )
    except ValueError as exc:
        print(f"skip 失败: {exc}", file=sys.stderr)
        return 0

    feature = args.feature.strip()
    if not feature:
        print("skip 失败: --feature 不能为空", file=sys.stderr)
        return 0

    from hooks.evidence_kernel import FileLock
    from hooks.state_checkpoint import batch_fix_checkpoint_pause

    with FileLock(workspace / ".autobizdevops" / ".batch-fix-state.lock"):
        if pause := batch_fix_checkpoint_pause(workspace, feature):
            print(f'batch_fix_paused: {pause["fixId"]}', file=sys.stderr)
            return 1
        if enabling:
            result = prepare_enable_update(
                workspace=workspace,
                feature=feature,
                enable_nodes=args.enable_node,
            )
        else:
            skip_reasons = {}
            reason_text = str(args.reason or "").strip()
            if reason_text:
                for node_id in args.skip_node:
                    skip_reasons[node_id] = reason_text
            result = prepare_skip_update(
                workspace=workspace,
                feature=feature,
                skip_nodes=args.skip_node,
                skip_reasons=skip_reasons or None,
            )

        if args.json:
            write_result_json(
                result,
                feature=feature,
                checkpoint=result.new_checkpoint or "",
                dry_run=args.dry_run,
                skip_nodes=None if enabling else args.skip_node,
                enable_nodes=args.enable_node if enabling else None,
                errors_as_message=True,
                # 「该交哪节」也跟着变（跳过的节点可能影响收尾节）—— 口径同源。
                required=summary_required(
                    workspace, feature, result.new_checkpoint or "",
                    record=(result.records or {}).get(feature)
                    if isinstance(result.records, dict) else None)
                if result.ok else None,
            )
        elif not result.ok:
            print("skip 失败:", file=sys.stderr)
            for error in result.errors:
                print(f"  - {error}", file=sys.stderr)
        elif args.dry_run:
            print(
                f"DRY_RUN {'enable' if enabling else 'skip'}: feature={feature} "
                f"nodes={','.join(target_nodes)} checkpoint={result.new_checkpoint}"
            )
        else:
            print(
                f"workflow nodes {'enabled' if enabling else 'skipped'}: feature={feature} "
                f"nodes={','.join(target_nodes)} checkpoint={result.new_checkpoint}"
            )

        if not result.ok:
            if not args.dry_run:
                if enabling:
                    write_enable_hook_logs(result, workspace=workspace, feature=feature, enable_nodes=args.enable_node)
                else:
                    write_skip_hook_logs(result, workspace=workspace, feature=feature, skip_nodes=args.skip_node)
            return 0
        if not args.dry_run:
            write_state_records(workspace, result.records)
            if enabling:
                write_enable_hook_logs(result, workspace=workspace, feature=feature, enable_nodes=args.enable_node)
            else:
                write_skip_hook_logs(result, workspace=workspace, feature=feature, skip_nodes=args.skip_node)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
