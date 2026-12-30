"""End-to-end plugin contracts for the Lite Biz/Dev + existing Ops chain."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unicodedata
from pathlib import Path
from unittest.mock import patch

import inspect_state
from board_core.contracts import load_record_workflow_contracts
from board_core.state_store import check_or_fix_state_sync, load_state_json_records_result, write_state_records
from hooks import batch_fix, code_execution_guard, frontend_route_write_guard, human_gate_design_done, lite_delivery
from hooks import rollback_stage, route_checkpoint, runtime_artifact_guard, state_checkpoint
from hooks.init_workspace import create_feature, init_workspace
from hooks.render_session_context import render
from hooks.stage_gate import validate_stage
from hooks.update_checkpoint import prepare_checkpoint_update, prepare_skip_update


ROOT = Path(__file__).resolve().parents[1]
LITE_NODES = ["lite.plan", "lite.code", "ops.cicd", "ops.archive"]
FULL_NODES = ["biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code", "ops.cicd", "ops.archive"]
TEST_NODES = ["test.prepare", "test.e2e", "test.review", "test.runtime", "dev.test"]
SPEC_TEXT = "# 小需求\n\n## 目标\n交付两个仓库。\n\n## 验收标准\n- AC1 各仓正常。\n\n## 仓库与计划\n- R01 实现。\n- R02 实现。\n"
COMPONENT_A = "后台服务/企业经营/LF39.05_bcentpaiskill"
COMPONENT_B = "后台服务/B"
COMPONENT_C = "后台服务/C"
VERIFY = [sys.executable, "-m", "unittest", "-q"]


class LiteWorkflowTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        init_workspace(self.project)
        self.repos = [self.root / "app with spaces", self.root / "api"]
        for repo in self.repos:
            repo.mkdir()
            self.git(repo, "init", "-q")
            (repo / "test_scope.py").write_text(
                "from pathlib import Path\nimport unittest\n\n"
                "class TestScope(unittest.TestCase):\n"
                "    def test_state(self):\n        self.assertTrue(Path('state.txt').read_text().startswith('ok'))\n",
                encoding="utf-8",
            )
            (repo / "state.txt").write_text("ok\n", encoding="utf-8")
            (repo / "unrelated.txt").write_text("original\n", encoding="utf-8")
            self.git(repo, "add", ".")
            self.git(repo, "-c", "user.name=Lite", "-c", "user.email=lite@example.test", "commit", "-qm", "initial")
        self.base = self.project / ".autobizdevops/features/alpha"
        self.env = {**os.environ, "PLUGIN_WORKSPACE": str(self.root), "PROJECT_DIR": "project", "PROJECT_CODE": "project", "FEATURE_ID": "alpha",
                    "WORKSPACE_PATH": str(self.repos[0]), "PYTHONDONTWRITEBYTECODE": "1"}

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    def cli(self, path, *args, check=True, payload=None):
        result = subprocess.run([sys.executable, "-X", "utf8", "-B", str(ROOT / path), *args], cwd=self.repos[0],
                                env=self.env, input=json.dumps(payload) if payload is not None else None,
                                check=False, capture_output=True, encoding="utf-8", timeout=30)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def delivery(self, *args, check=True):
        return json.loads(self.cli("hooks/lite_delivery.py", *args, check=check).stdout)

    def create(self, *, deferred=False, selection=None):
        defaults = [
            {"deployUnitId": "web", "localRepoPath": str(self.repos[0])},
            {"deployUnitId": "web-alias", "localRepoPath": str(self.repos[0])},
            {"deployUnitId": "api", "localRepoPath": str(self.repos[1])},
        ]
        if selection is None:
            selection = [] if deferred else defaults
        create_feature(self.project, "alpha", workflow_template="lite-v1", selected_deploy_units=json.dumps(selection))

    def monorepo(self):
        root = self.repos[0]
        for name in (COMPONENT_A, COMPONENT_B, COMPONENT_C):
            directory = root / name
            directory.mkdir(parents=True)
            (directory / "test_scope.py").write_bytes((root / "test_scope.py").read_bytes())
            (directory / "state.txt").write_text("ok\n", encoding="utf-8")
            (directory / "已有改动.txt").write_text("original\n", encoding="utf-8")
        self.git(root, "add", ".")
        self.git(root, "-c", "user.name=Lite", "-c", "user.email=lite@example.test", "commit", "-qm", "monorepo")
        return root

    def select(self, *locations):
        return [{"deployUnitId": f"unit-{index}", "localRepoPath": str(path)} for index, path in enumerate(locations)]

    def approve(self, *scope):
        (self.base / lite_delivery.SPEC).write_text(SPEC_TEXT, encoding="utf-8")
        digest = self.delivery("plan", *scope)["litePlanSha256"]
        self.advance("lite_plan_done", "--expected-lite-plan-sha256", digest)
        self.advance("lite_code_in_progress")
        self.delivery("begin")

    def write_guard(self, path, **payload):
        return self.cli("hooks/frontend_route_write_guard.py", check=False, payload={
            "tool_name": "write_file", "tool_input": {"path": str(path), **payload},
        })

    def plan(self):
        (self.base / lite_delivery.SPEC).write_text(SPEC_TEXT, encoding="utf-8")
        return self.delivery("plan", "--repo", "R01", "--repo", "R02")["litePlanSha256"]

    def advance(self, checkpoint, *options, check=True):
        return json.loads(self.cli("hooks/update_checkpoint.py", "--checkpoint", checkpoint, "--json", *options, check=check).stdout)

    def records(self):
        return load_state_json_records_result(self.project).records

    def start_code(self):
        self.create()
        digest = self.plan()
        self.advance("lite_plan_done", "--expected-lite-plan-sha256", digest)
        self.advance("lite_code_in_progress")
        self.delivery("begin")

    def verify(self, repo, *flags, check=True):
        return self.delivery("verify", "--repo", repo, *flags, "--", *VERIFY, check=check)

    def board(self, mode):
        args = ["--feature", "alpha", "--project", "project"] if mode == "run" else ["--projects", "project"]
        return json.loads(self.cli("inspect_state.py", "--workspace", str(self.root), "--mode", mode, *args).stdout)

    def test_template_full_baseline_and_project_catalog(self):
        config = inspect_state._load_board_config()
        full = load_record_workflow_contracts(ROOT, {"workflowTemplate": "standard"})
        lite = load_record_workflow_contracts(ROOT, {"workflowTemplate": "lite-v1"})
        self.assertEqual([node["id"] for node in full.nodes], FULL_NODES)
        self.assertTrue(full.known_checkpoints.isdisjoint(
            cp for node in config["workflow"]["nodes"] if node["group"] == "Test" for cp in node["checkpoints"]
        ))
        self.assertEqual([node["id"] for node in lite.nodes], LITE_NODES)
        self.assertEqual(lite.initial_checkpoints, {"lite_plan_in_progress"})
        self.assertEqual(full.contract_for_skill("autoops-cicd").required_inputs, ("evidence/EVIDENCE.jsonl",))
        self.assertEqual(lite.contract_for_skill("autoops-cicd").required_inputs, (lite_delivery.SUMMARY,))
        self.assertEqual(lite.contract_for_skill("autoops-archive"), full.contract_for_skill("autoops-archive"))
        create_feature(self.project, "full")
        self.assertEqual([node["id"] for node in self.board("project")["workflow"]["nodes"]], FULL_NODES)
        self.create()
        snapshot = self.board("project")
        self.assertEqual([node["id"] for node in snapshot["workflow"]["nodes"]], FULL_NODES + LITE_NODES[:2])
        self.assertEqual([run["nodeIds"] for run in snapshot["projects"]["project"]["runs"]], [LITE_NODES, FULL_NODES])
        discover = json.loads(self.cli("hooks/inspect_workflow_templates.py", "--mode", "templates").stdout)
        self.assertEqual([template["id"] for template in discover["templates"]], ["standard", "custom-v1", "lite-v1"])
        self.assertEqual([node["id"] for node in discover["nodes"]],
                         FULL_NODES[:-2] + TEST_NODES + FULL_NODES[-2:] + LITE_NODES[:2])
        create_feature(self.project, "custom", workflow_template="custom-v1", workflow_nodes=["test.review"])
        mixed = self.board("project")
        selected = FULL_NODES[:-2] + ["test.review"] + FULL_NODES[-2:]
        self.assertEqual([node["id"] for node in mixed["workflow"]["nodes"]], selected + LITE_NODES[:2])
        self.assertEqual([run["nodeIds"] for run in mixed["projects"]["project"]["runs"]],
                         [LITE_NODES, selected, FULL_NODES])
        records = self.records()
        # 标准流程直接进入 CI/CD，仍要求 Code 批次交付证据。
        records["full"]["checkpoint"] = "code_done"
        write_state_records(self.project, records)
        result = prepare_checkpoint_update(workspace=self.project, feature="full", checkpoint="cicd_in_progress")
        self.assertFalse(result.ok)
        self.assertIn("evidence/EVIDENCE.jsonl", " ".join(result.errors))

    def test_deferred_binding_and_markdown_recovery(self):
        self.create(deferred=True)
        runtime = self.delivery("inspect")
        self.assertEqual((runtime["bindingMode"], runtime["candidateRepos"]), ("deferred", []))
        nested_path = self.repos[0] / "service"
        nested_path.mkdir()
        self.env["WORKSPACE_PATH"] = str(nested_path)
        binding = self.delivery("bind")
        self.assertEqual(binding["version"], 2)
        self.assertEqual(binding["candidateRepos"][0]["repoRoot"], str(self.repos[0]))
        self.assertEqual(binding["candidateRepos"][0]["components"], {"service": []})
        self.assertFalse(self.delivery("bind", "--path", str(self.repos[1]), check=False)["ok"])
        path = self.project / ".autobizdevops/state.json"
        markdown = path.with_name("STATE.md")
        self.assertIn("workflowTemplate", markdown.read_text())
        records, errors = state_checkpoint.parse_state_record_table(markdown.read_text())
        self.assertEqual(records["alpha"]["checkpoint"], "lite_plan_in_progress")
        self.assertFalse(errors)
        for checkpoint in ("lite_plan_in_progress", "cicd_in_progress", "archived"):
            with self.subTest(checkpoint=checkpoint):
                records = self.records()
                records["alpha"]["checkpoint"] = checkpoint
                write_state_records(self.project, records)
                saved = path.read_bytes()
                path.unlink()
                result = check_or_fix_state_sync(self.project)
                self.assertFalse(result.ok)
                self.assertIn("从备份恢复", " ".join(result.errors))
                self.assertEqual(result.records["alpha"]["workflowTemplate"], "lite-v1")
                with self.assertRaisesRegex(ValueError, "从备份恢复"):
                    init_workspace(self.project)
                self.assertFalse(path.exists())
                path.write_bytes(saved)

    def test_cli_directory_creation_binds_explicit_git_root(self):
        self.cli("hooks/init_workspace.py", "--mode", "createFeature", "--workspace", str(self.root), "--project",
                 "project", "--feature", "alpha", "--workflow-template", "lite-v1", "--session-workspace-path",
                 str(self.repos[1]))
        runtime = self.delivery("inspect")
        self.assertEqual(runtime["bindingMode"], "bound")
        self.assertEqual(runtime["version"], 1)
        self.assertEqual(runtime["candidateRepos"][0]["repoRoot"], str(self.repos[1]))

    def test_cli_creates_reported_chinese_monorepo_component_and_verifies_in_it(self):
        root = self.monorepo()
        self.cli("hooks/init_workspace.py", "--mode", "createFeature", "--workspace", str(self.root), "--project",
                 "project", "--feature", "alpha", "--workflow-template", "lite-v1", "--selected-deployUnit",
                 json.dumps([{"deployUnitIdMapping": "bbbed54d-45bf-4681-8a72-21d8ed2deff3",
                              "deployUnitId": "LF39.05_bcentpaiskill", "localRepoPath": str(root / COMPONENT_A),
                              "description": "基础客户经营子系统下bcentpaiskill的OAM发布单元"}], ensure_ascii=False))
        binding = self.delivery("inspect")
        self.assertEqual(binding["version"], 2)
        self.assertEqual(binding["candidateRepos"], [{"repoId": "R01", "repoRoot": str(root),
                         "deployUnitIds": ["LF39.05_bcentpaiskill"], "components": {COMPONENT_A: ["LF39.05_bcentpaiskill"]}}])
        self.approve("--repo", "R01")
        self.assertEqual(self.verify("R01")["subdir"], COMPONENT_A)
        self.assertEqual(self.verify("R01", "--subdir", f"./{COMPONENT_A}/")["subdir"], COMPONENT_A)
        self.assertEqual(len(self.delivery("inspect")["receipts"]), 1)
        for rejected in (".", COMPONENT_B, f"{COMPONENT_A}/../B", ""):
            with self.subTest(subdir=rejected):
                self.assertFalse(self.verify("R01", "--subdir", rejected, check=False)["ok"])
        payload = {"tool_name": "execute", "tool_input": {"cwd": str(root)}}
        with patch.dict(os.environ, self.env, clear=True):
            wrapper = f'python -X utf8 "{ROOT / "hooks/lite_delivery.py"}" verify --repo R01'
            payload["tool_input"]["command"] = wrapper + " -- python -m unittest"
            self.assertIsNone(code_execution_guard.guard(payload))
            payload["tool_input"]["command"] = wrapper + " --subdir . -- python -m unittest"
            self.assertIn("验证目录不在批准组件内", code_execution_guard.guard(payload) or "")
        for argv in (["npm", "run", "test", "--prefix", f"{root / COMPONENT_B}"],
                     ["npm", "run", "test", f"--cwd={root}"], ["mvn", "-f/other/pom.xml", "test"],
                     ["cargo", "test", f"-C{root}"], ["npm", "run", "test", "--prefix"]):
            with self.subTest(argv=argv), self.assertRaises(lite_delivery.LiteError):
                lite_delivery.verification_target(self.delivery("inspect"), "R01", None, argv)
        _, _, cwd = lite_delivery.verification_target(self.delivery("inspect"), "R01", None,
                                                       ["mvn", "-f", "pom.xml", "test"])
        self.assertEqual(cwd, root / COMPONENT_A)
        (cwd / "nested").mkdir()
        _, _, nested = lite_delivery.verification_target(self.delivery("inspect"), "R01", f"{COMPONENT_A}/nested",
                                                          ["mvn", "-f../pom.xml", "test"])
        self.assertEqual(nested, cwd / "nested")

    def test_session_component_binding_and_deploy_unit_precedence(self):
        root = self.monorepo()
        self.cli("hooks/init_workspace.py", "--mode", "createFeature", "--workspace", str(self.root), "--project",
                 "project", "--feature", "alpha", "--workflow-template", "lite-v1", "--session-workspace-path",
                 str(root / COMPONENT_B))
        self.assertEqual(self.delivery("inspect")["candidateRepos"][0]["components"], {COMPONENT_B: []})
        selection = json.dumps(self.select(root / COMPONENT_A))
        self.assertEqual(lite_delivery.initial_binding(selection, str(root))["candidateRepos"][0]["components"],
                         {COMPONENT_A: ["unit-0"]})

    def test_mixed_repository_scope_and_per_component_receipts(self):
        root = self.monorepo()
        self.create(selection=self.select(root / COMPONENT_A, root / COMPONENT_B, root / COMPONENT_A, self.repos[1]))
        binding = self.delivery("inspect")
        self.assertEqual(binding["candidateRepos"][0]["components"], {COMPONENT_A: ["unit-0", "unit-2"], COMPONENT_B: ["unit-1"]})
        self.assertEqual(binding["candidateRepos"][1]["components"], {".": ["unit-3"]})
        (self.base / lite_delivery.SPEC).write_text(SPEC_TEXT, encoding="utf-8")
        for args in (("--repo", "R01", "--verify-only", f"R01:{COMPONENT_B}"),
                     ("--repo", "R01:"), ("--repo", f"R01:{COMPONENT_C}"),
                     ("--repo", f"R01:{COMPONENT_A}/.."), ("--verify-only", "R01")):
            with self.subTest(args=args):
                self.assertFalse(self.delivery("plan", *args, check=False)["ok"])
        selector = f"R01:./{COMPONENT_A}/"
        if os.name == "nt":
            selector = selector.replace("/", "\\")
        self.approve("--repo", selector, "--verify-only", f"R01:{COMPONENT_B}", "--repo", "R02")
        self.assertEqual(self.delivery("inspect")["scope"], {"R01": {COMPONENT_A: "edit", COMPONENT_B: "verify"},
                                                               "R02": {".": "edit"}})
        self.assertNotEqual(self.write_guard(root / COMPONENT_B / "state.txt").returncode, 0)
        self.assertFalse(self.verify("R01", check=False)["ok"])
        self.assertTrue(self.verify("R01", "--subdir", COMPONENT_A)["ok"])
        self.assertTrue(self.verify("R02", "--subdir", ".")["ok"])
        self.assertFalse(self.delivery("summarize", "--review", "已复核", check=False)["ok"])
        state_b = root / COMPONENT_B / "state.txt"
        state_b.write_text("ok modified\n", encoding="utf-8")
        self.assertFalse(self.verify("R01", "--subdir", COMPONENT_B, check=False)["ok"])
        state_b.write_text("ok\n", encoding="utf-8")
        self.assertTrue(self.verify("R01", "--subdir", COMPONENT_B)["ok"])
        self.delivery("summarize", "--review", "已复核")
        summary = (self.base / lite_delivery.SUMMARY).read_text(encoding="utf-8")
        self.assertIn(f"组件 `{COMPONENT_B}`（仅验证", summary)
        self.assertEqual(summary.count("## R01"), 1)

    def test_full_root_and_component_scopes_collapse_with_same_mode(self):
        root = self.monorepo()
        self.create(selection=self.select(root, root / COMPONENT_A))
        (self.base / lite_delivery.SPEC).write_text(SPEC_TEXT, encoding="utf-8")
        self.assertFalse(self.delivery("plan", "--repo", "R01:.", "--verify-only", f"R01:{COMPONENT_A}", check=False)["ok"])
        self.approve("--repo", "R01", "--repo", f"R01:{COMPONENT_A}")
        self.assertEqual(self.delivery("inspect")["scope"], {"R01": {".": "edit"}})
        self.assertEqual(self.verify("R01")["subdir"], ".")

    def test_aliases_above_scope_are_allowed_but_in_scope_redirects_are_denied(self):
        root = self.monorepo()
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"directory symlinks unavailable: {exc}")
        aliased_repo = alias / root.name
        self.create(selection=self.select(aliased_repo / COMPONENT_A))
        self.assertEqual(self.write_guard(alias / self.base.relative_to(self.root) / lite_delivery.SPEC).returncode, 0)
        context = alias / self.project.relative_to(self.root) / ".autobizdevops/CONTEXT.md"
        self.assertEqual(self.write_guard(context.as_uri()).returncode, 0)
        self.approve("--repo", "R01")
        scope = root / COMPONENT_A
        self.assertEqual(self.write_guard("state.txt", workspaceRoot=str(aliased_repo), cwd=COMPONENT_A).returncode, 0)
        self.assertNotEqual(self.write_guard(alias / self.base.relative_to(self.root) / lite_delivery.SPEC).returncode, 0)
        (root / COMPONENT_B / "to-a").symlink_to(scope, target_is_directory=True)
        (scope / "to-b").symlink_to(root / COMPONENT_B, target_is_directory=True)
        (self.root / "outside-to-a").symlink_to(scope, target_is_directory=True)
        (self.root / "outside-to-root").symlink_to(root, target_is_directory=True)
        for denied in (root / COMPONENT_B / "to-a/state.txt", scope / "to-b/state.txt",
                       self.root / "outside-to-a/state.txt", self.root / "outside-to-root" / COMPONENT_A / "state.txt",
                       scope / "sub/../state.txt"):
            with self.subTest(denied=denied):
                self.assertNotEqual(self.write_guard(denied).returncode, 0)
        move = f"*** Begin Patch\n*** Update File: {scope / 'state.txt'}\n*** Move to: {root / COMPONENT_B / 'new.txt'}\n*** End Patch\n"
        self.assertNotEqual(self.cli("hooks/frontend_route_write_guard.py", check=False,
                            payload={"tool_name": "apply_patch", "tool_input": {"patch": move}}).returncode, 0)
        with self.assertRaises(lite_delivery.LiteError):
            lite_delivery.initial_binding(json.dumps(self.select(root / COMPONENT_B / "to-a")), "")

    def test_nested_repo_and_uninitialized_gitlink_do_not_inherit_outer_scope(self):
        root = self.monorepo()
        nested = root / COMPONENT_A / "nested"
        nested.mkdir()
        self.git(nested, "init", "-q")
        self.assertEqual(lite_delivery.initial_binding(json.dumps(self.select(nested)), "")["candidateRepos"][0]["repoRoot"],
                         str(nested))
        with self.assertRaisesRegex(lite_delivery.LiteError, "候选 Git 根不可相互嵌套"):
            lite_delivery.initial_binding(json.dumps(self.select(root / COMPONENT_A, nested)), "")
        gitlink = Path(COMPONENT_A) / "submodule"
        oid = self.git(root, "rev-parse", "HEAD").stdout.decode().strip()
        self.git(root, "update-index", "--add", "--cacheinfo", f"160000,{oid},{gitlink.as_posix()}")
        (root / gitlink).mkdir()
        with self.assertRaisesRegex(lite_delivery.LiteError, "Git 子模块"):
            self.create(selection=self.select(root / gitlink))
        self.assertFalse(self.base.exists())
        self.assertNotIn("alpha", self.records())
        self.create(selection=self.select(root / COMPONENT_A))
        self.approve("--repo", "R01")
        for inside in (nested, root / gitlink):
            self.assertNotEqual(self.write_guard(inside / "new.txt").returncode, 0)
            self.assertFalse(self.verify("R01", "--subdir", inside.relative_to(root).as_posix(), check=False)["ok"])

    def test_dirty_sibling_isolation_and_protection_for_preexisting_deletion(self):
        root = self.monorepo()
        preexisting = root / COMPONENT_C / "已有改动.txt"
        preexisting.write_text("user edit\n", encoding="utf-8")
        deleted = root / COMPONENT_A / "已有改动.txt"
        deleted.unlink()
        self.create(selection=self.select(root / COMPONENT_A))
        self.approve("--repo", "R01")
        self.assertNotEqual(self.write_guard(deleted).returncode, 0)
        (root / COMPONENT_A / "state.txt").write_text("ok changed\n", encoding="utf-8")
        self.assertTrue(self.verify("R01")["ok"])
        self.delivery("summarize", "--review", "已复核")
        summary = (self.base / lite_delivery.SUMMARY).read_text(encoding="utf-8")
        self.assertIn(f"- 改动 `{COMPONENT_A}/state.txt`", summary)
        self.assertNotIn(COMPONENT_C, summary)
        self.assertNotIn("已有改动.txt", summary)
        sibling = root / COMPONENT_C / "state.txt"
        sibling.write_text("ok external\n", encoding="utf-8")
        self.assertIn("超出已批准的实现组件", self.verify("R01", check=False)["error"])
        sibling.write_text("ok\n", encoding="utf-8")
        preexisting.write_text("different external edit\n", encoding="utf-8")
        self.assertIn("已有用户改动", self.delivery("summarize", "--review", "已复核", check=False)["error"])
        preexisting.write_text("user edit\n", encoding="utf-8")
        (root / COMPONENT_A / "test_scope.py").rename(root / COMPONENT_C / "moved.py")
        self.assertFalse(self.verify("R01", check=False)["ok"])

    @unittest.skipUnless(sys.platform == "darwin", "requires native macOS Unicode path matching")
    def test_mac_unicode_alias_and_deleted_name_protection(self):
        root = self.monorepo()
        composed = root / "café"
        decomposed = root / unicodedata.normalize("NFD", composed.name)
        composed.mkdir()
        if not decomposed.is_dir():
            self.skipTest("test volume distinguishes Unicode normalization")
        self.git(root, "config", "core.precomposeUnicode", "true")
        filename = "déjà.txt"
        (composed / filename).write_text("user file\n", encoding="utf-8")
        (composed / "test_scope.py").write_bytes((root / "test_scope.py").read_bytes())
        (composed / "state.txt").write_text("ok\n", encoding="utf-8")
        self.git(root, "add", ".")
        self.git(root, "-c", "user.name=Lite", "-c", "user.email=lite@example.test", "commit", "-qm", "Unicode")
        (composed / filename).unlink()
        self.create(selection=self.select(composed, decomposed))
        components = self.delivery("inspect")["candidateRepos"][0]["components"]
        self.assertEqual(list(components.values()), [["unit-0", "unit-1"]])
        self.approve("--repo", "R01")
        for directory in (composed, decomposed):
            self.assertNotEqual(self.write_guard(directory / unicodedata.normalize("NFD", filename)).returncode, 0)
            self.assertEqual(self.write_guard(directory / "new.txt").returncode, 0)
            self.assertEqual(self.verify("R01", "--subdir", directory.name)["subdir"], next(iter(components)))
        self.assertEqual(len(self.delivery("inspect")["receipts"]), 1)

    @unittest.skipUnless(os.name == "nt", "requires native Windows junctions and path matching")
    def test_windows_junction_and_case_insensitive_deleted_name(self):
        root = self.monorepo()
        component = root / COMPONENT_A
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(component / "junction"),
                                 str(root / COMPONENT_B)], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        (component / "state.txt").unlink()
        self.create(selection=self.select(component))
        self.approve("--repo", "R01")
        self.assertNotEqual(self.write_guard(component / "junction" / "state.txt").returncode, 0)
        self.assertNotEqual(self.write_guard(component / "STATE.TXT").returncode, 0)
        self.assertNotEqual(self.write_guard(r"\state.txt").returncode, 0)

    def test_same_root_edits_have_one_diff_and_survive_rollback(self):
        root = self.monorepo()
        self.create(selection=self.select(root / COMPONENT_A, root / COMPONENT_B))
        self.approve("--repo", "R01")
        for component in (COMPONENT_A, COMPONENT_B):
            (root / component / "state.txt").write_text("ok changed\n", encoding="utf-8")
        self.assertTrue(self.verify("R01", "--subdir", COMPONENT_A)["ok"])
        self.assertTrue(self.verify("R01", "--subdir", COMPONENT_B)["ok"])
        self.delivery("summarize", "--review", "已复核")
        summary = (self.base / lite_delivery.SUMMARY).read_text(encoding="utf-8")
        self.assertEqual(summary.count("## R01"), 1)
        for component in (COMPONENT_A, COMPONENT_B):
            self.assertEqual(summary.count(f"- 改动 `{component}/state.txt`"), 1)
        approved = self.delivery("inspect")
        plan = rollback_stage.prepare_stage_rollback(workspace=self.project, feature="alpha", stage="lite.plan",
                                                     state_mode="target_in_progress")
        result = rollback_stage.execute_stage_rollback(plan)
        self.assertTrue(result.ok, result.errors or plan.errors)
        rolled_back = self.delivery("inspect")
        self.assertEqual(rolled_back["candidateRepos"], approved["candidateRepos"])
        self.assertEqual(rolled_back["baselines"], approved["baselines"])
        self.assertFalse({"scope", "receipts", "summarySha256"} & rolled_back.keys())
        self.approve("--repo", "R01")
        self.assertTrue(self.verify("R01", "--subdir", COMPONENT_A)["ok"])
        self.assertTrue(self.verify("R01", "--subdir", COMPONENT_B)["ok"])
        self.delivery("summarize", "--review", "回退后重新验证")
        self.assertIn(f"- 改动 `{COMPONENT_B}/state.txt`", (self.base / lite_delivery.SUMMARY).read_text(encoding="utf-8"))

    def test_verify_durably_replaces_receipts_and_invalidates_only_drifting_roots(self):
        root = self.monorepo()
        self.create(selection=self.select(root / COMPONENT_A, root / COMPONENT_B, self.repos[1]))
        self.approve("--repo", "R01", "--repo", "R02")
        self.assertTrue(self.verify("R02")["ok"])
        standalone = next(iter(self.delivery("inspect")["receipts"].values()))
        real_run, real_changes = subprocess.run, lite_delivery._changes
        for failure, exit_code in (("timeout", 124), ("launch", 126), ("drift", 1), ("snapshot", 1)):
            with self.subTest(failure=failure):
                self.assertTrue(self.verify("R01", "--subdir", COMPONENT_A)["ok"])
                self.assertTrue(self.verify("R01", "--subdir", COMPONENT_B)["ok"])
                self.delivery("summarize", "--review", "已复核")
                launched = False
                probed = []

                def run(argv, **kwargs):
                    nonlocal launched
                    if argv != VERIFY:
                        return real_run(argv, **kwargs)
                    snapshot = lite_delivery.read_runtime(self.base)
                    pending = [item for item in snapshot["receipts"].values() if item["subdir"] == COMPONENT_A]
                    self.assertEqual([item["exitCode"] for item in pending], [1])
                    self.assertNotIn("summarySha256", snapshot)
                    launched = True
                    if failure == "timeout":
                        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
                    if failure == "launch":
                        raise FileNotFoundError("missing verification executable")
                    if failure == "drift":
                        (root / COMPONENT_A / "state.txt").write_text("ok changed\n", encoding="utf-8")
                    return subprocess.CompletedProcess(argv, 0)

                def changes(base, runtime, repo_id, repo):
                    if launched:
                        probed.append(repo_id)
                        if failure == "snapshot" and repo_id == "R01":
                            raise OSError("cannot read worktree")
                    return real_changes(base, runtime, repo_id, repo)

                with patch.object(lite_delivery.subprocess, "run", side_effect=run), patch.object(
                    lite_delivery, "_changes", side_effect=changes,
                ), lite_delivery.runtime_lock(self.project, "alpha"):
                    outcome = lite_delivery._verify(self.base, lite_delivery.read_runtime(self.base),
                                                    "R01", COMPONENT_A, VERIFY)
                self.assertEqual(outcome["exitCode"], exit_code)
                self.assertCountEqual(probed, ["R01", "R02"])
                after = list(self.delivery("inspect")["receipts"].values())
                self.assertIn(standalone, after)
                self.assertEqual([item["exitCode"] for item in after if item["subdir"] == COMPONENT_A], [exit_code])
                self.assertEqual(any(item["subdir"] == COMPONENT_B for item in after), failure in {"timeout", "launch"})
                self.assertFalse(self.delivery("summarize", "--review", "已复核", check=False)["ok"])

    def test_v1_approval_digest_and_legacy_verification_alias_remain_compatible(self):
        self.start_code()
        runtime = self.delivery("inspect")
        self.assertEqual(runtime["version"], 1)
        selected = {repo["repoId"]: {**repo, "mode": runtime["scope"][repo["repoId"]]}
                    for repo in runtime["candidateRepos"]}
        spec_sha = hashlib.sha256((self.base / lite_delivery.SPEC).read_bytes()).hexdigest()
        legacy_sha = hashlib.sha256(json.dumps([spec_sha, selected], sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        self.assertEqual(self.records()["alpha"]["litePlanSha256"], legacy_sha)
        self.verify("R01")
        self.verify("R02")
        self.delivery("summarize", "--review", "已复核")
        runtime = self.delivery("inspect")
        key = next(key for key, receipt in runtime["receipts"].items() if receipt["repoId"] == "R01")
        runtime["receipts"]["legacy"] = {**runtime["receipts"].pop(key), "subdir": "./"}
        lite_delivery.write_runtime(self.base, runtime)
        lite_delivery.validate_delivery(self.base, self.records()["alpha"])
        self.assertTrue(self.verify("R01", "--subdir", ".")["ok"])
        receipts = self.delivery("inspect")["receipts"]
        self.assertEqual([item["subdir"] for item in receipts.values() if item["repoId"] == "R01"], ["."])
        self.assertIn(key, receipts)

    def test_gate_rejection_and_stale_confirmation(self):
        self.create()
        self.assertEqual(self.delivery("inspect")["candidateRepos"][0]["deployUnitIds"], ["web", "web-alias"])
        digest = self.plan()
        command = "python hooks/update_checkpoint.py --checkpoint lite_plan_done --expected-lite-plan-sha256 " + digest
        pending = self.cli("hooks/human_gate_design_done.py", payload={"tool_name": "execute", "tool_input": {"command": command}})
        self.assertEqual(json.loads(pending.stdout)["decision"], "human_gate")
        # The host leaves the gated command unexecuted on rejection.
        self.assertEqual(self.records()["alpha"]["checkpoint"], "lite_plan_in_progress")
        self.assertIsNone(human_gate_design_done.approval_checkpoint(command + " --dry-run"))
        for suffix in ("; echo --dry-run", " # --dry-run", "\necho --dry-run"):
            self.assertEqual(human_gate_design_done.approval_checkpoint(command + suffix), "lite_plan_done")
        (self.base / lite_delivery.SPEC).write_text(SPEC_TEXT + "另一项验收。\n", encoding="utf-8")
        self.assertFalse(self.advance("lite_plan_done", "--expected-lite-plan-sha256", digest, check=False)["ok"])
        digest = self.plan()
        self.assertTrue(self.advance("lite_plan_done", "--expected-lite-plan-sha256", digest)["ok"])
        self.assertEqual(self.records()["alpha"]["litePlanSha256"], digest)
        self.assertEqual(route_checkpoint.resolve_route(self.project, "alpha")[0]["recommendedNextSkill"], "autobizdevops-lite-code")
        context = render([], plugin_workspace=str(self.root), project="project", feature="alpha")
        self.assertEqual(context["agentConfig"]["agentMode"], "solo")
        self.assertFalse(context["agentConfig"]["toolConfig"]["task"]["enabled"])

    def test_multi_repo_partial_failure_ops_and_archive_interruption(self):
        self.start_code()
        (self.repos[0] / "state.txt").write_text("ok changed\n", encoding="utf-8")
        (self.repos[1] / "state.txt").write_text("broken\n", encoding="utf-8")
        self.assertTrue(self.verify("R01")["ok"])
        self.assertFalse(self.verify("R02", check=False)["ok"])
        self.assertFalse(self.delivery("summarize", "--review", "已复核接口", check=False)["ok"])
        self.assertFalse(self.advance("lite_code_done", check=False)["ok"])
        (self.repos[1] / "state.txt").write_text("ok api\n", encoding="utf-8")
        self.assertTrue(self.verify("R02")["ok"])
        self.delivery("summarize", "--review", "已复核接口")
        self.assertTrue(validate_stage(workspace=self.project, feature="alpha", stage="lite.code").ok)
        self.advance("lite_code_done")
        summary = self.base / lite_delivery.SUMMARY
        content = summary.read_bytes()
        summary.unlink()
        result = self.advance("cicd_in_progress", check=False)
        self.assertFalse(result["ok"])
        self.assertIn(lite_delivery.SUMMARY, " ".join(result["errors"]))
        summary.write_bytes(content)
        detail = self.board("run")
        self.assertEqual([node["id"] for node in detail["workflow"]["nodes"]], LITE_NODES)
        self.assertEqual(detail["run"]["checkpoint"], "lite_code_done")
        self.assertIn("git -C", detail["workflow"]["nodes"][1]["states"][-1]["nextAction"]["userMessage"])
        self.advance("cicd_in_progress", "--allow-create")
        (self.base / "CICD_CHECKLIST.md").write_text("# 检查清单\n通过\n")
        self.advance("cicd_done")
        with self.assertRaises(batch_fix.BatchFixError):
            batch_fix._checkpoint(self.project, "alpha")
        sync = self.cli("skills/autobizdevops-artifact-sync/scripts/sync_artifacts.py", "--feature", "alpha",
                        "--employee-id", "10001", "--check", check=False)
        self.assertNotEqual(sync.returncode, 0)
        self.assertIn("lite-v1", sync.stdout + sync.stderr)
        self.advance("archived", "--iteration", "1")
        interrupted = self.board("run")
        self.assertEqual(interrupted["run"]["nodes"][-1]["nodeStatusLabel"], "归档待完成")
        self.assertEqual(interrupted["workflow"]["nodes"][-1]["states"][-1]["nextAction"]["slashSkill"], "autoops-archive")
        self.assertEqual(self.board("project")["projects"]["project"]["runs"][0]["currentNodeStatus"], "in_progress")
        events = [json.loads(line) for line in (self.base / "hooks.ndjson").read_text().splitlines()]
        self.assertEqual({event["nodeId"] for event in events}, set(LITE_NODES))
        self.base.rename(self.project / ".autobizdevops/archive/alpha-iter1")
        self.assertEqual(self.board("run")["run"]["nodes"][-1]["nodeStatus"], "archived")
        with patch.dict(os.environ, self.env, clear=True):
            self.assertIsNone(code_execution_guard.guard({"tool_name": "execute", "tool_input": {
                "command": f'git -C "{self.repos[1]}" status', "cwd": str(self.repos[0])}}))

    def test_write_scope_dirty_files_and_git_execution(self):
        self.create()
        dirty = self.repos[0] / "unrelated.txt"
        dirty.write_text("keep my edits\n", encoding="utf-8")
        helper = "hooks/frontend_route_write_guard.py"

        def write(path):
            return self.cli(helper, check=False, payload={"tool_name": "write_file", "tool_input": {"path": str(path)}})

        self.assertEqual(write(self.base / lite_delivery.SPEC).returncode, 0)
        self.assertEqual(write(self.project / ".autobizdevops/CONTEXT.md").returncode, 0)
        self.assertNotEqual(write(self.repos[0] / "state.txt").returncode, 0)
        digest = self.plan()
        self.advance("lite_plan_done", "--expected-lite-plan-sha256", digest)
        self.advance("lite_code_in_progress")
        self.delivery("begin")
        self.assertEqual(write(self.repos[1] / "state.txt").returncode, 0)
        self.assertNotEqual(write(dirty).returncode, 0)
        outside = self.root / "outside.txt"
        outside.write_text("outside\n")
        (self.repos[1] / "linked.txt").symlink_to(outside)
        self.assertNotEqual(write(self.repos[1] / "linked.txt").returncode, 0)
        patch_payload = {"tool_name": "apply_patch", "tool_input": {"patch": (
            f"*** Begin Patch\n*** Update File: {self.repos[0] / 'state.txt'}\n*** Update File: {outside}\n*** End Patch\n")}}
        self.assertNotEqual(self.cli(helper, payload=patch_payload, check=False).returncode, 0)
        self.assertTrue(runtime_artifact_guard.protected_path(str(self.base / lite_delivery.RUNTIME)))
        with patch.dict(os.environ, self.env, clear=True):
            for command in ("git commit -m change", "git -C '../api' push", "npm test"):
                decision = code_execution_guard.guard({"tool_name": "execute", "tool_input": {
                    "command": command, "cwd": str(self.repos[0])}})
                self.assertIn("LITE_", decision or "")
            invoke = f'python -X utf8 "{ROOT}/hooks/lite_delivery.py" verify --repo {{repo}} -- python3 -m unittest'
            payload = {"tool_name": "execute", "tool_input": {"cwd": str(self.repos[0])}}
            payload["tool_input"]["command"] = invoke.format(repo="R02")
            self.assertIsNone(code_execution_guard.guard(payload))
            payload["tool_input"]["command"] = invoke.format(repo="R99")
            self.assertIn("验证仓库不在批准范围内", code_execution_guard.guard(payload) or "")
        self.assertFalse(self.delivery("verify", "--repo", "R02", "--subdir", "..", "--", "python3", "-m", "unittest", check=False)["ok"])

    def test_rollback_and_skip(self):
        self.start_code()
        for repo in self.repos:
            (repo / "state.txt").write_text("ok preserved\n", encoding="utf-8")
        self.assertTrue(self.verify("R01")["ok"])
        self.assertFalse(prepare_skip_update(workspace=self.project, feature="alpha", skip_nodes=["lite.code"]).ok)
        restore = rollback_stage.prepare_stage_rollback(workspace=self.project, feature="alpha", stage="lite.code", code_source="restore")
        self.assertFalse(restore.ok)
        self.assertIn("keep", " ".join(restore.errors))
        approved = self.records()["alpha"]["litePlanSha256"]
        plan = rollback_stage.prepare_stage_rollback(workspace=self.project, feature="alpha", stage="lite.code")
        result = rollback_stage.execute_stage_rollback(plan)
        self.assertTrue(result.ok, result.errors or plan.errors)
        self.assertEqual(self.records()["alpha"]["litePlanSha256"], approved)
        self.assertNotIn("receipts", self.delivery("inspect"))
        plan = rollback_stage.prepare_stage_rollback(workspace=self.project, feature="alpha", stage="lite.plan",
                                                     state_mode="target_in_progress")
        result = rollback_stage.execute_stage_rollback(plan)
        self.assertTrue(result.ok, result.errors or plan.errors)
        self.assertNotIn("litePlanSha256", self.records()["alpha"])
        self.assertNotIn("scope", self.delivery("inspect"))
        digest = self.plan()
        self.advance("lite_plan_done", "--expected-lite-plan-sha256", digest)
        self.advance("lite_code_in_progress")
        self.assertEqual(self.delivery("begin")["preExistingChanges"], {"R01": [], "R02": []})
        for repo in ("R01", "R02"):
            self.assertTrue(self.verify(repo)["ok"])
        self.delivery("summarize", "--review", "已复核保留的两仓改动")
        self.assertEqual((self.base / lite_delivery.SUMMARY).read_text().count("- 改动 `state.txt`"), 2)


if __name__ == "__main__":
    unittest.main()
