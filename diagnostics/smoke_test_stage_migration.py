"""End-to-end smoke check of the migrated Test stage.

Creates a throwaway workspace + feature, walks the board to ``code_done`` and
then into the Test chain, and exercises the pieces that were ported:

* the board really exposes the five Test nodes;
* ``resolve_next_skill`` routes ``code_done`` to ``/autodev-test-prepare``;
* skipping ``test.e2e`` records a reason (``workflowSkipReasons``);
* ``--enable-node`` puts the node back;
* the summary gate reports the missing node summaries.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WORK = Path(tempfile.mkdtemp(prefix="autobiz-teststage-"))
PROJECT = WORK / "P1"
FEATURE = "F-SMOKE"
FEATURE_DIR = PROJECT / ".autobizdevops" / "features" / FEATURE

ENV = {
    **os.environ,
    "PLUGIN_WORKSPACE": str(WORK),
    "PROJECT_DIR": "P1",
    "FEATURE_ID": FEATURE,
    "PYTHONUTF8": "1",
}


def run(args, *, env=None, cwd=None):
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", *args],
        cwd=str(cwd or ROOT),
        env={**ENV, **(env or {})},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def step(title):
    print("\n=== " + title)


failures = []


def check(label, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label + ((" :: " + detail) if detail and not ok else ""))
    if not ok:
        failures.append(label)


try:
    step("1) 建立工作区与特性")
    PROJECT.mkdir(parents=True, exist_ok=True)
    code, out = run(["hooks/init_workspace.py", "--mode", "createProject",
                     "--workspace", str(WORK), "--project", "P1"])
    check("createProject", code == 0, out[-400:])
    code, out = run(["hooks/init_workspace.py", "--mode", "createFeature",
                     "--workspace", str(WORK), "--project", "P1", "--feature", FEATURE,
                     "--workflow-template", "standard"])
    check("createFeature", code == 0, out[-600:])
    check("feature 目录已建", FEATURE_DIR.is_dir(), str(FEATURE_DIR))

    step("2) 看板暴露 5 个 Test 节点")
    code, out = run(["hooks/resolve_next_skill.py", "--json"])
    payload = json.loads(out[out.index("{"):]) if "{" in out else {}
    check("resolve_next_skill 可解析", bool(payload), out[-400:])
    check("起点是 biz.prd", payload.get("currentNodeId") == "biz.prd", str(payload.get("currentNodeId")))

    from board_core.contracts import load_workflow_contracts
    contracts = load_workflow_contracts(ROOT / "board_core" / "board_config.json")
    test_nodes = [n["id"] for n in contracts.nodes if n.get("group") == "Test"]
    check("Test 节点 5 个",
          test_nodes == ["test.prepare", "test.e2e", "test.review", "test.runtime", "dev.test"],
          str(test_nodes))

    step("3) 把 feature 推到 code_done，再看路由")
    state = PROJECT / ".autobizdevops" / "state.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    record = data["features"][FEATURE] if "features" in data else data[FEATURE]
    record["checkpoint"] = "code_done"
    record["stage"] = "Code 完成"
    state.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    code, out = run(["hooks/resolve_next_skill.py", "--json"])
    payload = json.loads(out[out.index("{"):]) if "{" in out else {}
    check("code_done 之后交棒 Test 准备节点",
          payload.get("nextAction", {}).get("slashSkill") == "autodev-test-prepare",
          json.dumps(payload.get("nextAction", {}), ensure_ascii=False))

    step("4) 跳过 test.e2e 并写原因")
    code, out = run(["hooks/skip_node.py", "--plugin-workspace", str(WORK),
                     "--project", "P1", "--feature", FEATURE,
                     "--skip-node", "test.e2e", "--reason", "本次没有页面改动"])
    check("skip_node 返回 0", code == 0, out[-400:])
    data = json.loads(state.read_text(encoding="utf-8"))
    record = data["features"][FEATURE] if "features" in data else data[FEATURE]
    check("跳过原因落进 workflowSkipReasons",
          (record.get("workflowSkipReasons") or {}).get("test.e2e") == "本次没有页面改动",
          json.dumps(record.get("workflowSkipReasons"), ensure_ascii=False))
    check("跳过节点落进 workflowSkippedNodes",
          "test.e2e" in (record.get("workflowSkippedNodes") or []),
          json.dumps(record.get("workflowSkippedNodes"), ensure_ascii=False))

    step("5) 重新启用 test.e2e")
    code, out = run(["hooks/skip_node.py", "--plugin-workspace", str(WORK),
                     "--project", "P1", "--feature", FEATURE,
                     "--enable-node", "test.e2e"])
    check("enable 返回 0", code == 0, out[-400:])
    data = json.loads(state.read_text(encoding="utf-8"))
    record = data["features"][FEATURE] if "features" in data else data[FEATURE]
    check("节点已从跳过列表移除",
          "test.e2e" not in (record.get("workflowSkippedNodes") or []),
          json.dumps(record.get("workflowSkippedNodes"), ensure_ascii=False))
    check("跳过原因同步清掉", not record.get("workflowSkipReasons"),
          json.dumps(record.get("workflowSkipReasons"), ensure_ascii=False))

    step("6) 锁定节点不可跳过")
    code, out = run(["hooks/skip_node.py", "--plugin-workspace", str(WORK),
                     "--project", "P1", "--feature", FEATURE,
                     "--skip-node", "test.prepare", "--reason", "试着跳过锁定节点"])
    check("test.prepare 拒绝跳过", code != 0 or "锁定" in out, out[-300:])

    step("7) 总结门禁：缺节点总结要被点名")
    code, out = run(["hooks/stop_summary_gate.py"])
    gate = {}
    try:
        gate = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except (ValueError, IndexError):
        pass
    check("总结门禁判定为 block", gate.get("decision") == "block", out[-400:])
    check("门禁点名了缺失的节点总结",
          "summaries" in str(gate.get("reason", "")) and "biz.prd" in str(gate.get("reason", "")),
          str(gate.get("reason", ""))[:300])

    step("8) 报告页 0.7 小节：Test 节点执行情况")
    from board_core.review import testnodes
    FEATURE_DIR.mkdir(parents=True, exist_ok=True)
    (FEATURE_DIR / "review").mkdir(exist_ok=True)
    rows = testnodes.node_rows(str(FEATURE_DIR), [])
    check("Test 节点行渲染出 5 行", len(rows) == 5, str([r.get("id") for r in rows]))
    check("行里有节点标签",
          [r.get("label") for r in rows] == ["测试准备", "端到端验证", "代码检视", "定向测试", "测试验收与收口"],
          str([r.get("label") for r in rows]))

    step("9) 「自定义」卡（custom-v1）：按必选集建特性")
    custom_feature = "F-CUSTOM"
    custom_dir = PROJECT / ".autobizdevops" / "features" / custom_feature
    code, out = run(["hooks/init_workspace.py", "--mode", "createFeature",
                     "--workspace", str(WORK), "--project", "P1", "--feature", custom_feature,
                     "--workflow-template", "custom-v1"])
    check("createFeature(custom-v1)", code == 0, out[-600:])
    data = json.loads(state.read_text(encoding="utf-8"))
    custom_record = data["features"][custom_feature] if "features" in data else data[custom_feature]
    check("模板记为 custom-v1", custom_record.get("workflowTemplate") == "custom-v1",
          str(custom_record.get("workflowTemplate")))
    expected_required = ["biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code",
                         "test.prepare", "dev.test", "ops.cicd", "ops.archive"]
    check("节点集合 = 主干 + test.prepare + dev.test",
          list(custom_record.get("workflowNodes") or []) == expected_required,
          str(custom_record.get("workflowNodes")))

    step("10) 自定义卡：看板只暴露必选节点")
    from board_core.workflow_compiler import load_record_effective_board_config
    effective = load_record_effective_board_config(
        ROOT / "board_core" / "board_config.json", repo_root=ROOT, workspace=PROJECT,
        record=custom_record,
    )
    node_ids = [node["id"] for node in effective["workflow"]["nodes"]]
    check("看板上没有未勾选的三个 Test 节点",
          node_ids == expected_required, str(node_ids))

    step("11) 自定义卡：没进流程的 Test 节点按「这轮不做」处理")
    from board_core.review import testselection
    selection = testselection.read(str(custom_dir))
    check("test.e2e 状态为 skipped",
          testselection.node_state(selection, "test.e2e") == "skipped",
          testselection.node_state(selection, "test.e2e"))
    check("跳过原因写明本轮流程未包含",
          "本轮流程未包含" in testselection.node_skip_reason(selection, "test.e2e"),
          testselection.node_skip_reason(selection, "test.e2e"))
    check("门禁豁免端到端相关证据类别",
          testselection.allows_skip(selection, "e2eTest")
          and testselection.allows_skip(selection, "browserTest")
          and testselection.allows_skip(selection, "abCompare"),
          str([testselection.allows_skip(selection, key)
               for key in ("e2eTest", "browserTest", "abCompare")]))
    custom_rows = dict((row["id"], row) for row in testnodes.node_rows(str(custom_dir), []))
    check("报告 0.7 里 test.e2e 是「跳过」",
          custom_rows["test.e2e"]["decision"] == "跳过", str(custom_rows["test.e2e"]))

    step("12) 自定义卡：准备阶段不再追问 Test 节点选择")
    from hooks import prepare_test
    gaps = prepare_test.collect_gaps({}, {}, {}, [], selection=selection, feature_dir=custom_dir)
    check("不再追问 test-nodes", "test-nodes" not in [gap.get("id") for gap in gaps],
          str([gap.get("id") for gap in gaps]))

    step("13) 自定义卡：勾选可选节点后进入流程")
    code, out = run(["hooks/init_workspace.py", "--mode", "createFeature",
                     "--workspace", str(WORK), "--project", "P1", "--feature", "F-CUSTOM-PICK",
                     "--workflow-template", "custom-v1",
                     "--workflow-nodes", '["test.e2e"]'])
    check("createFeature(custom-v1 + 勾选 test.e2e)", code == 0, out[-600:])
    data = json.loads(state.read_text(encoding="utf-8"))
    pick_record = data["features"]["F-CUSTOM-PICK"] if "features" in data else data["F-CUSTOM-PICK"]
    check("勾选的节点进了流程",
          "test.e2e" in (pick_record.get("workflowNodes") or []),
          str(pick_record.get("workflowNodes")))
finally:
    print("\n=== 结果")
    if failures:
        print("失败项：")
        for item in failures:
            print("  - " + item)
    else:
        print("全部通过")
    shutil.rmtree(WORK, ignore_errors=True)

sys.exit(1 if failures else 0)
