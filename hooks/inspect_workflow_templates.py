#!/usr/bin/env python3
"""Expose the workflow template + node catalog and closure solving for the UI.

templates mode returns both the template options and the custom-selectable node
catalog in one call; closure mode solves a node selection interactively.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.contracts import BoardConfigError, load_board_config  # noqa: E402
from board_core.review.teststage import TEST_NODE_IDS  # noqa: E402
from board_core.workflow_closure import solve_node_closure  # noqa: E402
from board_core.workflow_compiler import (  # noqa: E402
    WorkflowCompileError,
    compile_board_config,
    compile_fixed_template,
    compile_node_subset,
    configured_template_options,
    configured_workflow_templates,
    standard_skipped_nodes,
)


BOARD_CONFIG_PATH = ROOT / "board_core" / "board_config.json"
SCHEMA_VERSION = "autobizdevops.workflow.templates.v2"


def _node_catalog(base_config: dict) -> list[dict]:
    workflow = base_config.get("workflow", {})
    nodes = workflow.get("nodes", []) if isinstance(workflow, dict) else []
    nodes = list(nodes)
    baseline_ids = {node["id"] for node in nodes}
    for template in configured_workflow_templates(base_config).values():
        if template["kind"] == "fixed":
            nodes.extend(node for node in compile_fixed_template(base_config, template)["workflow"]["nodes"]
                         if node["id"] not in baseline_ids)
    catalog: list[dict] = []
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str):
            continue
        artifacts = node.get("artifacts", {})
        artifacts = artifacts if isinstance(artifacts, dict) else {}
        catalog.append({
            "id": node["id"],
            "label": node.get("label", node["id"]),
            "group": node.get("group", ""),
            "skill": node.get("skill", ""),
            "description": node.get("description", ""),
            # **Test 阶段节点** —— UI 靠它把 Test 节点摆成一组，
            # 并允许「一个都不勾」（整个 Test 阶段不启用）。
            "testStage": node.get("id") in TEST_NODE_IDS,
            "inputs": [
                {
                    "path": artifact.get("path", ""),
                    "label": artifact.get("label", ""),
                    "required": artifact.get("required", True),
                }
                for artifact in artifacts.get("inputs", [])
                if isinstance(artifact, dict)
            ],
            "outputs": [
                {
                    "path": artifact.get("path", ""),
                    "label": artifact.get("label", ""),
                }
                for artifact in artifacts.get("outputs", [])
                if isinstance(artifact, dict)
            ],
        })
    return catalog


def _closure_payload(base_config: dict, node_ids: list[str] | None, *, auto_include: bool, template: dict) -> dict:
    if "optionalNodes" in template:
        skipped = standard_skipped_nodes(base_config, template, node_ids)
        node_ids = [node["id"] for node in base_config["workflow"]["nodes"] if node["id"] not in skipped]
        effective = compile_board_config(base_config, skipped_nodes=skipped)
        result = solve_node_closure(base_config, node_ids)
    else:
        node_ids = list(node_ids or [])
        for required_id in template.get("requiredNodes", []):
            if required_id not in node_ids:
                node_ids.append(required_id)
        result = solve_node_closure(base_config, node_ids, auto_include_producers=auto_include)
        effective = compile_node_subset(base_config, list(result.nodes))
    checkpoints = effective.get("workflow", {}).get("checkpoints", {})
    return {
        "nodes": list(result.nodes),
        "added": list(result.added),
        "entryNodes": list(result.entry_nodes),
        "dropped": {node_id: list(paths) for node_id, paths in result.dropped.items()},
        "suggestions": {node_id: dict(hints) for node_id, hints in result.suggestions.items()},
        "initialCheckpoints": checkpoints.get("initial", []),
        "transitions": checkpoints.get("transitions", {}),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect workflow templates / node catalog / closure")
    parser.add_argument(
        "--mode",
        choices=("templates", "closure"),
        default="templates",
        help="templates: 模板清单 + 自定义可选节点目录（一次返回）; closure: 依赖闭包求解",
    )
    parser.add_argument(
        "--nodes",
        default=None,
        help="选中节点，逗号分隔。standard 省略时使用默认值，空字符串取消全部可选项",
    )
    parser.add_argument(
        "--auto-include",
        action="store_true",
        help="closure 模式下自动补全上游 producer（默认不补全：缺少上游的输入将被移除（dropped），并返回 suggestions 供 UI 可选添加上游节点）",
    )
    parser.add_argument(
        "--template",
        default=None,
        help="closure 模式下并集该模板的 requiredNodes（如 custom-v1 必含主干节点；Test 节点不在必含之列 —— 一个都不勾即整个 Test 阶段不启用），保证预览与创建一致",
    )
    args = parser.parse_args(argv)

    try:
        base_config = load_board_config(BOARD_CONFIG_PATH)
        payload: dict = {"schemaVersion": SCHEMA_VERSION, "mode": args.mode, "ok": True}
        if args.mode == "templates":
            payload["templates"] = configured_template_options(base_config)
            payload["nodes"] = _node_catalog(base_config)
        else:
            node_ids = None if args.nodes is None else [item.strip() for item in args.nodes.split(",") if item.strip()]
            template_spec = configured_workflow_templates(base_config).get((args.template or "").strip(), {})
            if not node_ids and not template_spec.get("requiredNodes") and "optionalNodes" not in template_spec:
                print("closure 模式需要 --nodes（或 --template 含 requiredNodes 的模板）", file=sys.stderr)
                return 2
            payload["closure"] = _closure_payload(
                base_config,
                node_ids,
                template=template_spec,
                auto_include=args.auto_include,
            )
    except (BoardConfigError, WorkflowCompileError) as exc:
        json.dump(
            {"schemaVersion": SCHEMA_VERSION, "mode": args.mode, "ok": False, "errors": [str(exc)]},
            sys.stdout,
            ensure_ascii=False,
            indent=2,
        )
        print()
        return 1

    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
