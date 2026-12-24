#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 Test 节点选择（testNodes）幂等落成 ``workflowSkippedNodes``。

- 只预跳过**当前节点之后**、仍存在且被选择为 ``skipped`` 的可选节点；
- 不移动 checkpoint（预跳过未来节点，不是 mid-flight skip）；
- 重复执行幂等：已经在 ``workflowSkippedNodes`` 里的节点不重复写；
- 已经越过 / 已完成的节点不回滚（用户改口跳过往后已跑过的节点不生效）。

选择本身由 :mod:`board_core.review.testselection` 解析，本脚本只负责把
「未来可选节点跳过」落进 state.json。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.review import testselection  # noqa: E402
from board_core.workflow_compiler import normalize_workflow_skipped_nodes  # noqa: E402


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _feature_dir(workspace: Path, feature: str) -> Path:
    return workspace.resolve() / ".autobizdevops" / "features" / feature


def _workspace_from_feature_dir(feature_dir: str):
    p = Path(feature_dir).resolve()
    # <workspace>/.autobizdevops/features/<feature>
    try:
        workspace = p.parents[2]
        feature = p.name
        return workspace, feature
    except Exception:
        return None, ""


def _board_nodes():
    from board_core.contracts import load_board_config
    config = load_board_config(ROOT / "board_core" / "board_config.json")
    workflow = config.get("workflow") if isinstance(config, dict) else {}
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else []
    return [node for node in (nodes or []) if isinstance(node, dict)]


def _current_checkpoint(workspace: Path, feature: str):
    state = _read_json(workspace / ".autobizdevops" / "state.json")
    features = state.get("features") if isinstance(state, dict) else None
    record = features.get(feature) if isinstance(features, dict) else None
    if not isinstance(record, dict):
        return None, None
    return str(record.get("checkpoint") or ""), record


def future_skippable_nodes(selection, current_checkpoint: str, existing_skipped=()):
    """选择里标为 skipped、且位于当前节点之后的 Test 可选节点。"""
    if not isinstance(selection, dict) or not current_checkpoint:
        return []
    nodes = _board_nodes()
    current_idx = -1
    for idx, node in enumerate(nodes):
        checkpoints = node.get("checkpoints") or []
        if current_checkpoint in checkpoints:
            current_idx = idx
            break
    if current_idx < 0:
        return []
    index_by_id = {str(node.get("id")): idx for idx, node in enumerate(nodes)}
    existing = set(existing_skipped or ())
    result = []
    for node_id in testselection.NODE_ORDER:
        spec = testselection.node_definition(node_id) or {}
        if spec.get("policy") != "optional":
            continue
        if node_id in testselection.required_nodes(selection):
            continue
        if testselection.node_state(selection, node_id) != testselection.SKIPPED:
            continue
        idx = index_by_id.get(node_id)
        if idx is None or idx <= current_idx:
            continue
        if node_id in existing:
            continue
        result.append(node_id)
    return result


def future_enable_nodes(selection, current_checkpoint: str, existing_skipped=()):
    """之前被预跳过、现在选择为启用、且仍在当前节点之后的 Test 可选节点。"""
    if not isinstance(selection, dict) or not current_checkpoint:
        return []
    nodes = _board_nodes()
    current_idx = -1
    for idx, node in enumerate(nodes):
        if current_checkpoint in (node.get("checkpoints") or []):
            current_idx = idx
            break
    if current_idx < 0:
        return []
    index_by_id = {str(node.get("id")): idx for idx, node in enumerate(nodes)}
    existing = set(existing_skipped or ())
    result = []
    for node_id in testselection.NODE_ORDER:
        spec = testselection.node_definition(node_id) or {}
        if spec.get("policy") != "optional":
            continue
        if node_id not in existing:
            continue
        if testselection.node_state(selection, node_id) != testselection.ENABLED:
            continue
        idx = index_by_id.get(node_id)
        if idx is None or idx <= current_idx:
            continue
        result.append(node_id)
    return result


def apply(
    *,
    workspace: Path | str | None = None,
    feature: str = "",
    feature_dir: str | Path | None = None,
    selection=None,
    dry_run: bool = False,
) -> dict:
    if feature_dir is None and workspace is not None and feature:
        feature_dir = _feature_dir(Path(workspace), feature)
    if feature_dir is not None and (workspace is None or not feature):
        inferred_workspace, inferred_feature = _workspace_from_feature_dir(str(feature_dir))
        workspace = workspace or inferred_workspace
        feature = feature or inferred_feature
    feature_dir = str(feature_dir) if feature_dir is not None else ""
    if selection is None and feature_dir:
        selection = testselection.read(feature_dir)
    result = {
        "ok": True,
        "feature": feature,
        "selection": testselection.summary(selection) if isinstance(selection, dict) else "",
        "skippedNodes": [],
        "enabledNodes": [],
        "alreadySkipped": [],
        "ignored": [],
        "errors": [],
        "checkpoint": "",
    }
    if workspace is None or not feature:
        result["ok"] = False
        result["errors"].append("无法定位 workspace / feature")
        return result
    workspace = Path(workspace).resolve()
    checkpoint, record = _current_checkpoint(workspace, feature)
    result["checkpoint"] = checkpoint or ""
    if not checkpoint or not isinstance(record, dict):
        # 没有 state / feature 时静默跳过（旧手动流程 / 单测夹具没有 workspace）。
        return result
    existing = []
    try:
        existing = list(normalize_workflow_skipped_nodes(record.get("workflowSkippedNodes")))
    except Exception:
        existing = []
    result["alreadySkipped"] = [item for item in testselection.skipped_nodes(selection)
                                if item in existing]
    to_enable = future_enable_nodes(selection, checkpoint, existing)
    if to_enable and not dry_run:
        try:
            from hooks.update_checkpoint import prepare_enable_update
            enable_update = prepare_enable_update(
                workspace=workspace, feature=feature, enable_nodes=to_enable,
            )
        except Exception as exc:  # pragma: no cover - 防御
            enable_update = None
            result["ok"] = False
            result["errors"].append(str(exc))
        if enable_update is not None:
            if not enable_update.ok:
                result["ok"] = False
                result["errors"].extend(enable_update.errors)
            else:
                from board_core.state_store import write_state_records_preserving_raw
                write_state_records_preserving_raw(
                    workspace, enable_update.records,
                    raw_records=enable_update.raw_records,
                )
                result["enabledNodes"] = to_enable
                existing = [item for item in existing if item not in set(to_enable)]
    elif to_enable and dry_run:
        result["enabledNodes"] = to_enable
    if not result["ok"]:
        return result
    wanted = future_skippable_nodes(selection, checkpoint, existing)
    if not wanted:
        # 记录被忽略的已越过/当前节点，便于解释。
        nodes = _board_nodes()
        cur_idx = -1
        for idx, node in enumerate(nodes):
            if checkpoint in (node.get("checkpoints") or []):
                cur_idx = idx
                break
        index_by_id = {str(node.get("id")): idx for idx, node in enumerate(nodes)}
        for node_id in testselection.skipped_nodes(selection):
            idx = index_by_id.get(node_id)
            if idx is not None and idx <= cur_idx:
                result["ignored"].append(node_id)
        return result
    if dry_run:
        result["skippedNodes"] = wanted
        return result
    try:
        from hooks.update_checkpoint import prepare_skip_update
        # **预跳过也要带原因** —— 选择里写了 reason 就落进 workflowSkipReasons，
        # 否则运行时跳过记录里没有原因，报告只能写「未做」。
        skip_reasons = {}
        for node_id in wanted:
            reason = testselection.node_skip_reason(selection, node_id)
            if reason:
                skip_reasons[node_id] = reason
        update = prepare_skip_update(
            workspace=workspace, feature=feature, skip_nodes=wanted,
            skip_reasons=skip_reasons or None,
        )
    except Exception as exc:  # pragma: no cover - 防御
        result["ok"] = False
        result["errors"].append(str(exc))
        return result
    if not update.ok:
        result["ok"] = False
        result["errors"] = list(update.errors)
        return result
    from board_core.state_store import write_state_records_preserving_raw
    write_state_records_preserving_raw(
        workspace, update.records, raw_records=update.raw_records,
    )
    result["skippedNodes"] = wanted
    result["checkpoint"] = update.new_checkpoint or checkpoint
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="按 test-scope.json.testNodes 预跳过未来可选节点（幂等）",
        allow_abbrev=False,
    )
    parser.add_argument("--plugin-workspace", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--feature", "-f", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true", default=True)
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    from hooks.paths import get_plugin_output_workspace
    try:
        workspace = get_plugin_output_workspace(env={
            "PLUGIN_WORKSPACE": args.plugin_workspace,
            "PROJECT_DIR": args.project,
        })
    except ValueError as exc:
        print(f"apply_test_selection 失败: {exc}", file=sys.stderr)
        return 1
    payload = apply(
        workspace=workspace, feature=args.feature.strip(),
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if payload["ok"]:
            print("test selection applied: skipped=%s" % ",".join(payload["skippedNodes"]))
        else:
            print("test selection failed: " + "; ".join(payload["errors"]), file=sys.stderr)
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
