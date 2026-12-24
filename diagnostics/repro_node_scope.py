# -*- coding: utf-8 -*-
"""**越界复现 · 最小可跑现场** —— runtime 与 e2e 两个会话同时在跑。

复现的正是实测那件事：

1. ``test.e2e`` 会话正在写 ``review/evidence/browser-test.json``
   （写到一半：用例状态还是「无法判定」，截图刚落盘）；
2. ``test.runtime`` 会话收工 → Stop 门禁**按全局 checkpoint** 判定
   「已经进测试阶段」，于是把**整套 e2e 检查**跑了一遍；
3. 拦下文案点名 ``review/browser-cases.json`` / ``review/test-data.json`` ……
   模型于是去「补齐」e2e 的产物 —— **改了另一个节点正在生成的文件**。

改完之后要验的三件事：

- **分阶段门禁**：runtime 这一轮只查 runtime 的口径，e2e 的缺项**不拦**；
- **归属文案**：跨节点的缺项写成「这属于 test.e2e 节点，本节点不补」，
  **不喂补齐步骤**；
- **产物归属守卫**：runtime 直接写 e2e 的产物 → **拦**；写自己的 → 放行。

用法::

    python -X utf8 diagnostics/repro_node_scope.py
"""

import io
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, "diagnostics", "_repro_workspace")
PROJECT = os.path.join(WORK, "proj")
FEATURE = "20261218"
FEATURE_DIR = os.path.join(PROJECT, ".autobizdevops", "features", FEATURE)

RUNTIME_SESSION = "sess-runtime-0001"
E2E_SESSION = "sess-e2e-0001"

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print("%s %s%s" % ("[PASS]" if ok else "[FAIL]", name,
                       ("  → " + detail) if detail else ""))


def write_json(path, payload):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with io.open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2))


def write_text(path, text):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with io.open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def build_workspace():
    """搭现场：一个 feature，checkpoint 已被 e2e 会话推到 e2e 阶段。"""
    if os.path.isdir(WORK):
        shutil.rmtree(WORK)
    os.makedirs(WORK)

    # ── 流程状态（**feature 全局的一份**，e2e 会话刚推进过） ──────────
    write_json(os.path.join(PROJECT, ".autobizdevops", "state.json"), {
        "features": {
            FEATURE: {
                "checkpoint": "test_e2e_in_progress",
                "updatedAt": "2026-12-18 10:00:00",
            }
        }
    })

    # ── 会话 → 节点绑定（PreSkillUse hook 记的） ─────────────────────
    write_json(os.path.join(FEATURE_DIR, ".runtime", "session-nodes.json"), {
        RUNTIME_SESSION: "test.runtime",
        E2E_SESSION: "test.e2e",
    })

    # ── 已经完成节点的总结（免得被「缺总结」那条门禁盖住） ─────────────
    done_nodes = ["biz.prd", "dev.specs", "dev.design", "dev.plan",
                  "dev.code", "test.prepare", "test.runtime"]
    for node_id in done_nodes:
        write_json(os.path.join(FEATURE_DIR, "summaries", "%s.json" % node_id), {
            "headline": "%s 已完成（复现现场的占位总结）" % node_id,
            "markdown": "## 结论\n复现现场的占位总结。\n",
            "keyPoints": ["占位"],
        })

    # ── runtime 自己的产物（齐全） ──────────────────────────────────
    write_json(os.path.join(FEATURE_DIR, "review", "processes.json"), {
        "services": [
            {"name": "backend", "port": 8080, "managed": True},
            {"name": "frontend", "port": 8000, "managed": True},
        ]
    })
    write_json(os.path.join(FEATURE_DIR, "review", "evidence", "unit-test.json"), {
        "total": 4, "passed": 4, "failed": 0, "skipped": 0,
    })
    write_json(os.path.join(FEATURE_DIR, "review", "evidence", "compile.txt"), {})
    write_json(os.path.join(FEATURE_DIR, "review", "evidence", "differential-test.json"), {
        "cases": [], "diffs": [], "comparisons": [],
    })
    write_json(os.path.join(FEATURE_DIR, "review", "evidence", "skipped-tests.json"), {
        "blockedClasses": {},
    })

    # ── e2e **正在写**的半成品（就是事故现场） ───────────────────────
    cases = []
    for index in range(1, 6):
        case_id = "C%d" % index
        cases.append({
            "id": case_id,
            "name": "场景 %d" % index,
            "menu": "人员管理 > 人员列表",
            "page": "/staff/list",
            "actions": ["点击导出"],
            "expected": "提示超出上限",
            "data": "D1",
            "status": "无法判定",
            "shot": "screenshots/%s.png" % case_id,
        })
    write_json(os.path.join(FEATURE_DIR, "review", "evidence", "browser-test.json"), {
        "cases": cases, "mode": "stepwise",
    })
    shots = os.path.join(FEATURE_DIR, "review", "evidence", "screenshots")
    os.makedirs(shots)
    for index in range(1, 6):
        write_text(os.path.join(shots, "C%d.png" % index), "fake-png")


def run_hook(script, payload, extra_env=None):
    env = dict(os.environ)
    env["PLUGIN_WORKSPACE"] = WORK
    env["PROJECT_DIR"] = "proj"
    env["FEATURE_ID"] = FEATURE
    env["PYTHONPATH"] = ROOT
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "hooks", script)],
        input=json.dumps(payload).encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=ROOT)
    return proc


def stop_payload(session_id):
    return {
        "hook_event_name": "Stop",
        "session_id": session_id,
        "feature_id": FEATURE,
        "project_dir": PROJECT,
        "project_code": "proj",
        "plugin_workspace": WORK,
        "workspace_path": ROOT,
        "stop_context": {"usedSkills": ["autodev-test-runtime"]},
    }


#: **对照组用的基线提交** —— 改动前的 ``hooks/require_summary.py``。
#:
#: **不能用 ``HEAD``** —— 一旦把这次改动提交上去，``HEAD`` 就是新版，
#: 对照组会变成「新版 vs 新版」，那条断言必然翻脸。基线钉死在提交上。
BASELINE_COMMIT = "e7488e2"


def check_old_behaviour():
    """**改动前对照** —— 同一现场，跑改动前的 Stop 门禁（从基线提交取旧版）。

    这一步是**事故叙事**，不是回归门禁 —— 所以单测里默认跳过
    （环境变量 ``AUTODEV_SKIP_BASELINE=1``），单独跑本脚本时才做对照。
    """
    if os.environ.get("AUTODEV_SKIP_BASELINE") == "1":
        print("[SKIP] 改动前对照组（AUTODEV_SKIP_BASELINE=1）")
        return
    old = os.path.join(ROOT, "diagnostics", "_old_require_summary.py")
    proc = subprocess.run(
        ["git", "show", "%s:hooks/require_summary.py" % BASELINE_COMMIT],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0 or not proc.stdout:
        record("能取到改动前的 require_summary.py（对照组）", False,
               proc.stderr.decode("utf-8", "replace")[:200])
        return
    with io.open(old, "wb") as fh:
        fh.write(proc.stdout)
    env = dict(os.environ)
    env["PLUGIN_WORKSPACE"] = WORK
    env["PROJECT_DIR"] = "proj"
    env["FEATURE_ID"] = FEATURE
    env["PYTHONPATH"] = ROOT
    payload = stop_payload(RUNTIME_SESSION)
    old_run = subprocess.run(
        [sys.executable, "-X", "utf8", old],
        input=json.dumps(payload).encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=ROOT)
    stdout = old_run.stdout.decode("utf-8", "replace")
    reason = ""
    if "block" in stdout:
        try:
            reason = json.loads(stdout).get("reason") or ""
        except ValueError:
            reason = stdout
    mentions_e2e = ("browser-cases.json" in reason
                    or "test-data.json" in reason
                    or "browser-test.json" in reason)
    record("改动前：runtime 收工会被 e2e 的缺项拦下（这就是事故现场）",
           "block" in stdout and mentions_e2e,
           (reason[:180] if reason else stdout[:180]))


def check_summary_gate_still_works():
    """「缺总结」那条门禁**没被削弱**。"""
    summary = os.path.join(FEATURE_DIR, "summaries", "dev.code.json")
    backup = summary + ".bak"
    os.rename(summary, backup)
    try:
        payload = stop_payload("sess-summary-gate-0001")
        payload["stop_context"] = {"usedSkills": ["autodev-test-runtime"]}
        proc = run_hook("require_summary.py", payload)
        stdout = proc.stdout.decode("utf-8", "replace")
        reason = ""
        if "block" in stdout:
            try:
                reason = json.loads(stdout).get("reason") or ""
            except ValueError:
                reason = stdout
        record("缺总结仍然会被拦下（总结门禁没被削弱）",
               "block" in stdout and "还没有这个文件" in reason,
               reason[:180] if reason else stdout[:180])
    finally:
        os.rename(backup, summary)


def check_ownership_text():
    """**归属文案** —— 跨节点的缺项要写明归属，且不喂补齐步骤。"""
    write_json(os.path.join(FEATURE_DIR, "review", "test-targets.json"), {
        "browser": {"enabled": True, "userVisibleOutput": True},
    })
    write_json(os.path.join(FEATURE_DIR, "review", "test-context.json"), {
        "depth": "standard",
        "testNodes": {
            "test.e2e": {"state": "enabled"},
            "options": {"test.e2e": {"required": True}},
        },
    })
    binding = os.path.join(FEATURE_DIR, ".runtime", "session-nodes.json")
    records = {}
    with io.open(binding, encoding="utf-8") as fh:
        records = json.load(fh)
    records["sess-prepare-0001"] = "test.prepare"
    write_json(binding, records)

    payload = stop_payload("sess-prepare-0001")
    payload["stop_context"] = {"usedSkills": ["autodev-test-prepare"]}
    proc = run_hook("require_summary.py", payload)
    stdout = proc.stdout.decode("utf-8", "replace")
    reason = ""
    if "block" in stdout:
        try:
            reason = json.loads(stdout).get("reason") or ""
        except ValueError:
            reason = stdout
    foreign_lines = [line for line in reason.splitlines() if "本节点不补" in line]
    record("跨节点缺项写成「这属于 test.e2e 节点，本节点不补」",
           "这属于 test.e2e" in reason and "本节点不补" in reason,
           (foreign_lines[0] if foreign_lines else reason[:300]))
    record("跨节点缺项不喂补齐步骤（没有让本节点去写 e2e 产物）",
           "用例清单写在" not in reason and "把要命中的字段" not in reason,
           "")


def check_evidence_gate_scope():
    """**证据门禁**（PostSkillUse）也要按节点分组。"""
    sys.path.insert(0, ROOT)
    from board_core.review import gate

    # 一个「有 E2E 入口」的假仓库 —— 不然门禁不会要求 E2E 那类证据。
    fake_repo = os.path.join(WORK, "fake-repo")
    write_json(os.path.join(fake_repo, "package.json"), {
        "name": "fake-repo",
        "scripts": {"e2e": "playwright test", "build": "tsc"},
    })
    full = gate.check(FEATURE_DIR, fake_repo)
    runtime = gate.check(FEATURE_DIR, fake_repo, node_id="test.runtime")
    e2e = gate.check(FEATURE_DIR, fake_repo, node_id="test.e2e")
    full_keys = [item["key"] for item in full.get("missing") or []]
    runtime_keys = [item["key"] for item in runtime.get("missing") or []]
    e2e_keys = [item["key"] for item in e2e.get("missing") or []]
    record("全量口径仍然要求 E2E 那一类证据（旧行为面没变）",
           "e2eTest" in full_keys, "缺：%s" % ",".join(full_keys))
    record("runtime 的证据门禁不再要求 E2E / 浏览器端到端",
           "e2eTest" not in runtime_keys and "browserTest" not in runtime_keys,
           "缺：%s" % ",".join(runtime_keys))
    record("e2e 的证据门禁仍然要求自己那几类",
           "e2eTest" in e2e_keys or "browserTest" in e2e_keys,
           "缺：%s" % ",".join(e2e_keys))

    # 端到端跑一次 PostSkillUse 门禁（runtime 会话）。
    payload = {
        "hook_event_name": "PostSkillUse",
        "session_id": RUNTIME_SESSION,
        "skill_name": "autodev-test-runtime",
        "feature_id": FEATURE,
        "project_dir": PROJECT,
        "plugin_workspace": WORK,
        "workspace_path": fake_repo,
    }
    proc = run_hook("require_evidence.py", payload)
    stdout = proc.stdout.decode("utf-8", "replace")
    record("runtime 的证据门禁拦下文案里没有 E2E 那一类",
           "E2E" not in stdout and "浏览器端到端" not in stdout,
           stdout[:200])


def check_preflight_scopes():
    """分阶段口径：runtime 不该看到 e2e 的缺项；e2e 该看到。"""
    sys.path.insert(0, ROOT)
    from board_core.review import preflight
    all_errors = preflight.errors_only(preflight.check_all(FEATURE_DIR))
    runtime_errors = preflight.errors_only(
        preflight.check_for_node(FEATURE_DIR, "test.runtime"))
    e2e_errors = preflight.errors_only(
        preflight.check_for_node(FEATURE_DIR, "test.e2e"))
    record("旧口径 check_all 仍然能看到 e2e 的缺项（行为面没变）",
           len(all_errors) > 0, "共 %d 项" % len(all_errors))
    record("runtime 口径看不到 e2e 的缺项",
           len(runtime_errors) == 0,
           "runtime %d 项 / e2e %d 项" % (len(runtime_errors), len(e2e_errors)))
    record("e2e 口径能看到自己的缺项", len(e2e_errors) > 0,
           "共 %d 项" % len(e2e_errors))
    return all_errors, runtime_errors, e2e_errors


def check_stop_gate():
    """Stop 门禁：runtime 那一轮**不能**被 e2e 的缺项拦下。"""
    proc = run_hook("require_summary.py", stop_payload(RUNTIME_SESSION))
    stdout = proc.stdout.decode("utf-8", "replace")
    blocked = "decision" in stdout and "block" in stdout
    reason = ""
    if blocked:
        try:
            reason = json.loads(stdout).get("reason") or ""
        except ValueError:
            reason = stdout
    mentions_e2e = ("browser-cases.json" in reason
                    or "test-data.json" in reason
                    or "browser-test.json" in reason)
    record("runtime 会话收工没有被 e2e 缺项拦下",
           not (blocked and mentions_e2e),
           ("被拦了，理由提到 e2e 产物" if blocked and mentions_e2e
            else ("被拦（理由：%s）" % reason[:160] if blocked else "放行")))
    record("runtime 的拦下文案里没有 e2e 的补齐步骤",
           "属于 test.e2e" not in reason or "本节点不补" in reason,
           "")

    proc2 = run_hook("require_summary.py", stop_payload(E2E_SESSION))
    stdout2 = proc2.stdout.decode("utf-8", "replace")
    blocked2 = "block" in stdout2
    record("e2e 会话收工仍会被自己的缺项拦下（门禁没被削弱）",
           blocked2,
           stdout2[:200] if blocked2 else "未拦：%s" % proc2.stderr.decode("utf-8", "replace")[:200])

    # **服务不能被提前停掉** —— 收工标记按「全量口径」写：
    # 整个 feature 还没收工（e2e 没跑完）→ 不落标记 → stop_services 留着服务。
    from board_core.review import finishgate
    allowed, why = finishgate.stop_allowed(FEATURE_DIR)
    record("整个 feature 没收工 → 不允许停服务（服务留给 e2e 用）",
           not allowed, why[:160])
    return stdout, stdout2


def check_guard():
    """产物归属守卫。"""
    e2e_artifact = os.path.join(
        FEATURE_DIR, "review", "evidence", "browser-test.json")
    own_artifact = os.path.join(
        FEATURE_DIR, "review", "evidence", "unit-test.json")

    def guard(tool_name, tool_input, session_id):
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": tool_name,
            "tool_input": tool_input,
            "session_id": session_id,
            "feature_id": FEATURE,
            "project_dir": "proj",
            "plugin_workspace": WORK,
        }
        proc = run_hook("runtime_artifact_guard.py", payload,
                        {"SESSION_ID": session_id})
        out = proc.stdout.decode("utf-8", "replace").strip()
        return proc.returncode, out

    code, out = guard("write_file", {"filePath": e2e_artifact}, RUNTIME_SESSION)
    record("runtime 直接写 e2e 的 browser-test.json → 拦",
           code != 0 and "test.e2e" in out, out[:200])

    code, out = guard("write_file", {"filePath": own_artifact}, RUNTIME_SESSION)
    record("runtime 写自己的 unit-test.json → 放行",
           code == 0, out[:160])

    code, out = guard("write_file", {"filePath": e2e_artifact}, E2E_SESSION)
    record("e2e 写自己的 browser-test.json → 放行",
           code == 0, out[:160])

    code, out = guard("execute", {"command": "cat %s" % e2e_artifact}, RUNTIME_SESSION)
    record("runtime 只读 e2e 的产物 → 放行", code == 0, out[:160])

    code, out = guard(
        "execute",
        {"command": "python -X utf8 -c \"open(r'%s','w').write('x')\"" % e2e_artifact},
        RUNTIME_SESSION)
    record("runtime 用命令改写 e2e 的产物 → 拦",
           code != 0 and "test.e2e" in out, out[:200])

    code, out = guard(
        "execute", {"command": "python -X utf8 hooks/prune_shots.py --feature %s" % FEATURE},
        RUNTIME_SESSION)
    record("runtime 跑 prune_shots.py（删 e2e 截图）→ 拦",
           code != 0 and "test.e2e" in out, out[:200])

    code, out = guard(
        "execute", {"command": "python -X utf8 hooks/prepare_e2e.py --feature %s" % FEATURE},
        RUNTIME_SESSION)
    record("runtime 跑 e2e 节点的产物写入脚本 → 拦",
           code != 0 and "test.e2e" in out, out[:200])

    code, out = guard(
        "execute", {"command": "python -X utf8 hooks/prepare_e2e.py --feature %s" % FEATURE},
        E2E_SESSION)
    record("e2e 跑自己的产物写入脚本 → 放行", code == 0, out[:160])

    code, out = guard("write_file", {"filePath": e2e_artifact}, "sess-unknown")
    record("认不出归属的会话 → 放行（宁可少拦不可误伤）",
           code == 0, out[:160])


def check_session_binding():
    """PreSkillUse 绑定 hook：skill 名 → 节点 id。"""
    payload = {
        "hook_event_name": "PreSkillUse",
        "session_id": "sess-bind-0001",
        "skill_name": "autodev-test-runtime",
        "feature_id": FEATURE,
        "project_dir": PROJECT,
        "plugin_workspace": WORK,
    }
    proc = run_hook("bind_session_node.py", payload)
    path = os.path.join(FEATURE_DIR, ".runtime", "session-nodes.json")
    records = {}
    if os.path.isfile(path):
        with io.open(path, encoding="utf-8") as fh:
            records = json.load(fh)
    record("PreSkillUse 能把会话绑到节点",
           records.get("sess-bind-0001") == "test.runtime",
           json.dumps(records, ensure_ascii=False))


def main():
    build_workspace()
    check_session_binding()
    check_preflight_scopes()
    check_old_behaviour()
    check_stop_gate()
    check_summary_gate_still_works()
    check_ownership_text()
    check_evidence_gate_scope()
    check_guard()
    failed = [name for name, ok, _ in RESULTS if not ok]
    print("\n%d/%d 项通过" % (len(RESULTS) - len(failed), len(RESULTS)))
    if failed:
        print("失败项：")
        for name in failed:
            print("  - " + name)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
