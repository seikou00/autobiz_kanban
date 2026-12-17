#!/usr/bin/env python3.7
"""Exercise the Kanban plugin's public CLIs in disposable projects."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
OUTPUT = ROOT / "outputs" / "verify-autobiz-kanban"
PROJECT = "shop"
FEATURE = "order-export"
INIT = "hooks/init_workspace.py"
READ = "read_state_json.py"
UPDATE = "hooks/update_checkpoint.py"
UI = "hooks/ui_context_writer.py"
BIZ = "skills/autobiz/hooks/biz_validate.py"
INSPECT = "inspect_state.py"
ROUTE = "hooks/resolve_next_skill.py"
SKIP = "hooks/skip_node.py"
ROLLBACK = "hooks/rollback_stage.py"
TEMPLATES = "hooks/inspect_workflow_templates.py"


def check(actual, expected, field):
    if actual != expected:
        raise ValueError("{} 应为 {!r}，实际为 {!r}".format(field, expected, actual))


def command(script, *args):
    return [sys.executable, "-B", "-X", "utf8", str(ROOT / script), *args]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def doctor():
    check(sys.version_info[:3], (3, 7, 3), "请切换 Python 解释器，版本")
    plugin = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
    check(plugin["name"], "AutobizDevOps_Plugin_Kanban_latest", "plugin.json 的 name")
    for script in (INIT, READ, UPDATE, UI, BIZ, INSPECT, ROUTE, SKIP, ROLLBACK, TEMPLATES):
        if not (ROOT / script).is_file():
            raise FileNotFoundError("请补齐插件入口 " + str(ROOT / script))
    result = subprocess.run(command(TEMPLATES, "--mode", "templates"), cwd=str(ROOT),
                            env={"PATH": os.environ.get("PATH", os.defpath)},
                            capture_output=True, encoding="utf-8", timeout=30)
    if result.returncode:
        raise ValueError(result.stderr or result.stdout)
    catalog = json.loads(result.stdout)
    check(catalog["ok"], True, "工作流目录")
    templates = {item["id"]: item["nodes"] for item in catalog["templates"]}
    check(templates["standard"][0], "biz.prd", "标准入口")
    check(templates["lean"], ["dev.specs", "dev.code", "ops.archive"], "精简路线")
    return {"root": str(ROOT), "plugin": plugin["name"], "version": plugin["version"],
            "python": sys.version.split()[0], "templates": templates,
            "boardSha256": digest(ROOT / "board_core" / "board_config.json")}


def snapshot(root):
    return {path.relative_to(root).as_posix(): [digest(path), path.stat().st_mtime_ns]
            if path.is_file() else "directory" for path in sorted(root.rglob("*"))}


class Session:
    def __init__(self, workspace, proof):
        self.workspace = workspace
        self.project = workspace / PROJECT
        self.project.mkdir()
        self.data = self.project / ".autobizdevops"
        self.trace = proof / "trace.jsonl"
        self.location = ("--workspace", str(workspace), "--project", PROJECT)
        self.step = "launch"
        self.checkpoints = {}
        self.previews = []

    def record(self, **event):
        with self.trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(step=self.step, **event), ensure_ascii=False) + "\n")

    def call(self, step, script, *args, feature=FEATURE, code=0, ok=True, unchanged=False):
        self.step = step
        context = {}
        if script not in (INIT, INSPECT, SKIP):
            context = dict(PLUGIN_WORKSPACE=str(self.workspace), PROJECT_DIR=PROJECT, FEATURE_ID=feature)
        env = dict(context, PATH=os.environ.get("PATH", os.defpath), HOME=str(self.workspace),
                   TMPDIR=str(self.workspace), PYTHONDONTWRITEBYTECODE="1")
        argv = command(script, *args)
        observe = unchanged or "--dry-run" in args
        before = snapshot(self.workspace) if observe else None
        try:
            result = subprocess.run(argv, cwd=str(self.project), env=env, capture_output=True,
                                    encoding="utf-8", timeout=30)
        except subprocess.TimeoutExpired as exc:
            self.record(command=argv, cwd=str(self.project), context=context, timeout=exc.timeout,
                        stdout=(exc.stdout or b"").decode("utf-8", "replace"),
                        stderr=(exc.stderr or b"").decode("utf-8", "replace"))
            raise
        after = snapshot(self.workspace) if observe else None
        self.record(command=argv, cwd=str(self.project), context=context, exitCode=result.returncode,
                    stdout=result.stdout, stderr=result.stderr, before=before, after=after)
        check(result.returncode, code, "退出码")
        if observe:
            check(after, before, "工作区快照")
        if script == INIT or (script == READ and args):
            return (result.stderr if code else result.stdout).strip()
        payload = json.loads(result.stdout)
        if script != INSPECT:
            check(payload["ok"], ok, "ok")
        if "--dry-run" in args:
            self.previews.append(step)
        return payload

    def seed(self):
        self.call("create-project", INIT, *self.location, "--mode", "createProject")
        check((self.data / "PROJECT.md").is_file(), True, "项目说明")
        empty = self.call("empty", READ, unchanged=True)
        check(empty["workspace"], str(self.project), "项目目录")
        check(empty["records"], {}, "初始记录")
        self.call("create-feature", INIT, *self.location, "--mode", "createFeature", "--feature", FEATURE)
        check((self.data / "features" / FEATURE).is_dir(), True, "Feature 目录")
        self.state("prd_in_progress", "biz.prd", "autobiz-requirement-discuss")

    def state(self, checkpoint, node, skill, feature=FEATURE):
        current = self.call("checkpoint", READ, "--feature", feature, feature=feature, unchanged=True)
        check(current, checkpoint, feature)
        self.checkpoints.setdefault(feature, []).append(current)
        view = (self.data / "STATE.md").read_text(encoding="utf-8")
        rows = [row for row in view.splitlines() if row.startswith("| " + feature + " |")]
        check(len(rows), 1, "STATE.md 中的 " + feature)
        check(rows[0].split("|")[3].strip(), current, "STATE.md checkpoint")
        route = self.call("route", ROUTE, "--json", feature=feature, unchanged=True)
        check((route["feature"], route["checkpoint"], route["currentNodeId"], route["nextAction"]["slashSkill"]),
              (feature, checkpoint, node, skill), "Feature、checkpoint、节点与继续操作")
        return route

    def detail(self, node, status, feature=FEATURE):
        run = self.call("detail", INSPECT, *self.location, "--mode", "run", "--feature", feature)["run"]
        check((run["featureId"], run["currentNodeId"]), (feature, node), "看板详情")
        nodes = {item["id"]: item for item in run["nodes"]}
        check(nodes[node]["nodeStatus"], status, "节点状态")
        return nodes

    def document(self, name, content):
        self.step = "write-" + name
        path = self.data / "features" / FEATURE / name
        self.record(path=str(path), content=content)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(content)


def workspace(s):
    s.call("reopen", INIT, *s.location, "--mode", "createProject", unchanged=True)
    error = s.call("duplicate", INIT, *s.location, "--mode", "createFeature", "--feature", FEATURE,
                   code=1, unchanged=True)
    check("已存在" in error and FEATURE in error, True, "重复创建提示")
    records = s.call("records", READ, unchanged=True)["records"]
    check(list(records), [FEATURE], "Feature 列表")
    check(records[FEATURE]["workflowTemplate"], "standard", "默认模板")
    check(records[FEATURE]["checkpoint"], "prd_in_progress", "重开后状态")


def board(s):
    lean = "order-fix"
    s.call("create-lean", INIT, *s.location, "--mode", "createFeature", "--feature", lean,
           "--workflow-template", "lean")
    runs = s.call("overview", INSPECT, "--workspace", str(s.workspace), "--mode", "project",
                  "--projects", PROJECT)["projects"][PROJECT]["runs"]
    check(sorted(row["featureId"] for row in runs), sorted([FEATURE, lean]), "项目列表")
    for row in runs:
        feature = row["featureId"]
        checkpoint, node, skill, template = (
            ("specs_in_progress", "dev.specs", "autodev-specs", "lean") if feature == lean else
            ("prd_in_progress", "biz.prd", "autobiz-requirement-discuss", "standard"))
        check((row["currentNodeId"], row["currentNodeStatus"]), (node, "in_progress"), "项目概览")
        nodes = s.detail(node, "in_progress", feature)
        check(list(nodes), row["nodeIds"], "详情与概览节点顺序")
        route = s.state(checkpoint, node, skill, feature)
        check(route["workflowTemplate"], template, "路由模板")
        if feature == lean:
            check(list(nodes), ["dev.specs", "dev.code", "ops.archive"], "精简看板")


def handoff(s):
    target = ("--checkpoint", "prd_done", "--json")
    blocked = s.call("missing", UPDATE, *target, "--dry-run", code=1, ok=False)
    for name in ("PRD.md", "UI_CONTEXT.json"):
        check(name in " ".join(blocked["errors"]), True, "缺件提示 " + name)
    s.document("PRD.md", "# 订单导出\n\n## 当前实现范围\nbackend_only\n\n"
               "## 验收标准\n管理员导出订单时，接口返回含订单号和金额的 CSV。\n\n"
               "## 外部资料与实现约束\n无\n")
    validate = ("prd", "--feature", FEATURE, "--json")
    draft = s.call("draft", BIZ, *validate, "--draft")
    check(draft.get("skipped", False), False, "草稿校验跳过")
    reason = "仅提供订单导出接口"
    s.call("scope", UI, "set-ui-required", "false", "--reason", reason)
    s.call("confirm", UI, "confirm", "--decision-source", "user_confirmed")
    folder = s.data / "features" / FEATURE
    scope = json.loads((folder / "UI_CONTEXT.json").read_text(encoding="utf-8"))
    check((scope["featureId"], scope["uiRequired"], scope["decisionStatus"], scope["notApplicableReason"]),
          (FEATURE, False, "confirmed", reason), "后端范围")
    check(reason in (folder / "UI_CONTEXT.md").read_text(encoding="utf-8"), True, "范围视图")
    for preview in (True, False):
        result = s.call("preview" if preview else "complete", UPDATE, *target,
                        *(["--dry-run"] if preview else []))
        check((result["dry_run"], result["old_checkpoint"], result["new_checkpoint"]),
              (preview, "prd_in_progress", "prd_done"), "PRD 交接")
    route = s.state("prd_done", "biz.prd", "autodev-specs")
    check(route["allowedNextCheckpoints"], ["specs_in_progress"], "下一步")
    final = s.call("validate", BIZ, *validate)
    check((final.get("skipped", False), final["warnings"]), (False, []), "正式校验")
    artifacts = s.detail("biz.prd", "done")["biz.prd"]["artifacts"]
    statuses = {item["id"]: item["artifactStatus"] for item in artifacts}
    check([statuses["prd"], statuses["ui_context_json"]], ["generated"] * 2, "看板产物")
    s.call("enter-specs", UPDATE, "--checkpoint", "specs_in_progress", "--json")
    s.state("specs_in_progress", "dev.specs", "autodev-specs")
    s.detail("dev.specs", "in_progress")


def skip(s):
    for entry, script in (("board", SKIP), ("session", UPDATE)):
        feature = FEATURE if script == SKIP else "order-sync"
        if script == UPDATE:
            s.call("create-second", INIT, *s.location, "--mode", "createFeature", "--feature", feature)
        route = s.state("prd_in_progress", "biz.prd", "autobiz-requirement-discuss", feature)
        check("biz.prd" in route["skippableNodes"], True, "可跳过节点")
        args = ["--json", "--skip-node"]
        if script == SKIP:
            args = ["--plugin-workspace", str(s.workspace), "--project", PROJECT, "--feature", feature] + args
        invalid = s.call(entry + "-unknown", script, *args, "dev.invalid", "--dry-run",
                         feature=feature, code=0 if script == SKIP else 1, ok=False)
        message = invalid["message"] if script == SKIP else " ".join(invalid["errors"])
        check("dev.invalid" in message, True, "未知节点提示")
        for preview in (True, False):
            result = s.call(entry + ("-preview" if preview else "-skip"), script, *args, "biz.prd",
                            *(["--dry-run"] if preview else []), feature=feature)
            check((result["feature"], result["dry_run"], result["new_checkpoint"]),
                  (feature, preview, "specs_in_progress"), "跳过结果")
        route = s.state("specs_in_progress", "dev.specs", "autodev-specs", feature)
        check(route["workflowSkippedNodes"], ["biz.prd"], "跳过记录")
        nodes = s.detail("dev.specs", "in_progress", feature)
        check(nodes["biz.prd"]["nodeStatus"], "skipped", "看板 PRD 状态")
        log = s.data / "features" / feature / "hooks.ndjson"
        event = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
        check((event["eventId"], event["featureId"], event["eventStatus"]),
              ("node-skip", feature, "success"), "跳过日志")


def rollback_preview(s):
    handoff(s)
    s.document("proposal.md", "# 订单导出\n\n为管理员增加 CSV 导出接口，返回订单号和金额。\n")
    options = {"target_in_progress": "specs_in_progress", "previous_done": "prd_done"}
    for mode in (None, *options):
        extra = ["--state-mode", mode] if mode else []
        plan = s.call(mode or "choices", ROLLBACK, "--feature", FEATURE, "--to-stage", "dev.specs",
                      "--code-source", "keep", "--dry-run", "--json", *extra)
        check({opt["mode"]: opt["checkpoint"] for opt in plan["stateOptions"]}, options, "可选落点")
        check((plan["confirmationRequired"], plan["stateMode"], plan["oldCheckpoint"], plan["newCheckpoint"]),
              (mode is None, mode, "specs_in_progress", options.get(mode)), "回退预览")
        check((plan["dryRun"], plan["deletedArtifacts"], plan["plannedSourceFiles"]), (True, [], []), "预览范围")
        check(sorted(plan["plannedArtifacts"]), ["hooks.ndjson", "proposal.md"], "待清理产物")
    s.state("specs_in_progress", "dev.specs", "autodev-specs")


CASES = {"workspace": workspace, "board": board, "handoff": handoff, "skip": skip,
         "rollback-preview": rollback_preview}


def run_case(name, proof):
    proof.mkdir()
    result = {"case": name, "ok": False}
    session = None
    scratch = None
    try:
        with tempfile.TemporaryDirectory(prefix="verify-kanban-") as folder:
            scratch = Path(folder).resolve()
            result["workspace"] = str(scratch)
            session = Session(scratch, proof)
            try:
                session.seed()
                CASES[name](session)
            finally:
                result["checkpoints"] = session.checkpoints
                result["unchangedPreviews"] = session.previews
                if session.data.is_dir():
                    shutil.copytree(str(session.data), str(proof / "artifacts"), symlinks=True)
        check(session.trace.stat().st_size > 0 and (proof / "artifacts" / "STATE.md").is_file(),
              True, "清理后证据")
        result["ok"] = True
    except Exception as error:
        result["step"] = session.step if session else "launch"
        result["error"] = "{}: {}".format(type(error).__name__, error)
        result["repair"] = "对照功能地图和 trace.jsonl 的失败步骤，修复输入或对应入口后重跑 " + name
    result["cleaned"] = scratch is None or not scratch.exists()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["doctor", "all"] + list(CASES))
    action = parser.parse_args().action
    build = doctor()
    if action == "doctor":
        print(json.dumps(dict(ok=True, **build), ensure_ascii=False))
        return 0
    OUTPUT.mkdir(parents=True, exist_ok=True)
    proof = Path(tempfile.mkdtemp(prefix="run-", dir=str(OUTPUT)))
    print("evidence=" + str(proof), flush=True)
    results = [run_case(name, proof / name) for name in (CASES if action == "all" else [action])]
    ok = all(item["ok"] and item["cleaned"] for item in results)
    summary = json.dumps(dict(ok=ok, build=build, results=results), ensure_ascii=False, indent=2)
    (proof / "summary.json").write_text(summary + "\n", encoding="utf-8")
    print(summary)
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("验证失败：{}。请检查 Python 3.7.3、插件文件和 outputs 写权限后重试。".format(exc), file=sys.stderr)
        sys.exit(1)
