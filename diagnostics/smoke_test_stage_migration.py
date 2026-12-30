"""Smoke-test standard and custom-v1 routing, Test selection and summary gates."""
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
STATE = PROJECT / ".autobizdevops" / "state.json"
TEST_NODES = ["test.prepare", "test.e2e", "test.review", "test.runtime", "dev.test"]

ENV = {
    **os.environ,
    "PLUGIN_WORKSPACE": str(WORK),
    "PROJECT_DIR": "P1",
    "FEATURE_ID": FEATURE,
    "SUMMARY_GATE_MODE": "enforce",
    "PYTHONUTF8": "1",
}


def run(args, *, env=None, cwd=None):
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", *args],
        cwd=str(cwd or ROOT),
        env={**ENV, **(env or {})},
        stdin=subprocess.DEVNULL,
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


def check_workflow(feature, template, selected, next_checkpoint, next_skill):
    from hooks.update_checkpoint import summary_required

    args = ["hooks/init_workspace.py", "--mode", "createFeature",
            "--workspace", str(WORK), "--project", "P1", "--feature", feature,
            "--workflow-template", template]
    if selected:
        args.extend(["--workflow-nodes", json.dumps(selected)])
    code, out = run(args)
    check(f"createFeature({template})", code == 0, out[-600:])
    feature_dir = PROJECT / ".autobizdevops" / "features" / feature
    check("feature 目录已建", feature_dir.is_dir(), str(feature_dir))

    expected = ["biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code",
                *selected, "ops.cicd", "ops.archive"]
    data = json.loads(STATE.read_text(encoding="utf-8"))
    record = data["features"][feature]
    check("模板已保存", record["workflowTemplate"] == template, str(record))
    if template == "custom-v1":
        check("仅保存主干及已勾选的测试节点", record.get("workflowNodes") == expected, str(record))

    code, out = run(["inspect_state.py", "--workspace", str(WORK), "--mode", "run",
                     "--project", "P1", "--feature", feature])
    board = json.loads(out)
    check("起点是 biz.prd", code == 0 and board["run"]["currentNodeId"] == "biz.prd", out[-400:])
    for key in ("workflow", "run"):
        node_ids = [node["id"] for node in board[key]["nodes"]]
        check(f"看板 {key} 节点与选择一致", node_ids == expected, str(node_ids))

    record.update(checkpoint="code_done", stage="Code 完成")
    STATE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    env = {"FEATURE_ID": feature}
    code, out = run(["hooks/resolve_next_skill.py", "--json"], env=env)
    payload = json.loads(out)
    check(f"code_done → {next_checkpoint}",
          code == 0 and payload.get("allowedNextCheckpoints") == [next_checkpoint], out[-400:])
    check(f"推荐技能与看板动作均为 /{next_skill}",
          payload.get("recommendedNextSkill") == next_skill
          and payload.get("nextAction", {}).get("slashSkill") == next_skill, out[-400:])

    required = summary_required(PROJECT, feature, "code_done")
    if selected:
        check("启用 Test 总结", required["testStage"] == "enabled", str(required))
    else:
        check("无 Test 阶段时不要求节点总结",
              required["testStage"] == "absent" and required["sections"] == [], str(required))
        code, out = run(["hooks/stop_summary_gate.py"], env=env)
        check("总结门禁放行", code == 0 and '"decision"' not in out, out[-400:])


try:
    step("1) 标准流程直接进入 CI/CD")
    PROJECT.mkdir(parents=True, exist_ok=True)
    code, out = run(["hooks/init_workspace.py", "--mode", "createProject",
                     "--workspace", str(WORK), "--project", "P1"])
    check("createProject", code == 0, out[-400:])
    check_workflow("F-STANDARD", "standard", [], "cicd_in_progress", "autoops-cicd")

    step("2) 自选测试环节默认不勾选，直接进入 CI/CD")
    check_workflow("F-CUSTOM", "custom-v1", [], "cicd_in_progress", "autoops-cicd")

    step("3) 自选测试环节全选，从测试准备开始")
    check_workflow(FEATURE, "custom-v1", TEST_NODES, "test_in_progress", "autodev-test-prepare")

    step("4) 跳过 test.e2e 并写原因")
    code, out = run(["hooks/skip_node.py", "--plugin-workspace", str(WORK),
                     "--project", "P1", "--feature", FEATURE,
                     "--skip-node", "test.e2e", "--reason", "本次没有页面改动"])
    check("skip_node 返回 0", code == 0, out[-400:])
    record = json.loads(STATE.read_text(encoding="utf-8"))["features"][FEATURE]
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
    record = json.loads(STATE.read_text(encoding="utf-8"))["features"][FEATURE]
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

    step("9) 自选测试环节只勾选代码检视")
    custom_feature = "F-CUSTOM-PICK"
    custom_dir = PROJECT / ".autobizdevops" / "features" / custom_feature
    check_workflow(custom_feature, "custom-v1", ["test.review"],
                   "test_review_in_progress", "autodev-test-review")

    step("10) 自选测试环节豁免未选节点的证据")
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

    step("11) 准备阶段不再追问 Test 节点选择")
    from hooks import prepare_test
    gaps = prepare_test.collect_gaps({}, {}, {}, [], selection=selection, feature_dir=custom_dir)
    check("不再追问 test-nodes", "test-nodes" not in [gap.get("id") for gap in gaps],
          str([gap.get("id") for gap in gaps]))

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
