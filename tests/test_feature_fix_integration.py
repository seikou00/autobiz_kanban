"""Feature Fix v2 exercises real Code dialogue and Lite delivery fixtures."""
from __future__ import annotations

import json
import os
import io
import shlex
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from hooks import (
    batch_fix, code_execution_guard, feature_fix_transaction, frontend_route_write_guard, frontend_verification,
    human_gate_design_done, lite_delivery, resolve_frontend_html_route, rollback_stage, route_checkpoint, runtime_artifact_guard,
    state_checkpoint, task_runner, verified_digest_guard,
)
from hooks.code_dialogue_ownership import read_code_dialogues
from hooks.evidence_integrity_gate import check_code_done
from hooks.evidence_store import stream_path
from hooks.json_writer_common import atomic_write_json
from tests import test_batch_fix_integration as standard
from tests import test_lite_workflow as lite


class FeatureFixStandardTest(unittest.TestCase):
    def setUp(self):
        self.fixture = standard.BatchFixIntegrationTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.base = self.fixture.base
        self.workspace = self.fixture.workspace
        self.repo = self.fixture.repo
        self.other = self.repo.parent / "other-repo"
        self.other.mkdir()
        standard._git(self.other, "init", "-q")
        (self.other / "a.py").write_text("value = 0\n")
        standard._git(self.other, "add", "a.py")
        standard._git(self.other, "-c", "user.name=Fix", "-c", "user.email=fix@test", "commit", "-qm", "initial")

    def cli(self, command, *args, fail=False):
        return self.fixture.cli(batch_fix, "fix", command, *args, exit_code=int(fail))

    def deliver(self, *, same_repo=False):
        standard._append_compile_only_batch(self.base)
        checkout = self.repo / "frontend" if same_repo else self.other
        if same_repo:
            checkout.mkdir()
        (self.base / "PRD.md").write_text("# Checkout\n\n## 外部资料与实现约束\n无\n")
        (self.base / "proposal.md").write_text("## Capabilities\n\n- cap: main\n- next: next\n")
        (self.base / "specs/next").mkdir()
        (self.base / "specs/next/spec.md").write_text(
            "### Requirement REQ-002: next\nThe system SHALL keep next behavior.\n"
            "#### Scenario SCN-002: next\n- **WHEN** called\n- **THEN** return response\n")
        design = self.base / "design.md"
        design.write_text(design.read_text() + "| REQ-002 | SCN-002 | D-001 | Verify behavior. |\n")
        self.assertTrue(standard.sync_design_contract_lock(self.workspace, "alpha").ok)
        root = batch_fix._read(self.base / "plan.json")
        root["codeWorkspaces"]["frontend"] = str(checkout)
        root["batches"][1]["workspaceRef"] = "frontend"
        atomic_write_json(self.base / "plan.json", root)
        path = self.base / "plans/B002/plan.json"
        batch = batch_fix._read(path)
        batch["workspaceRef"] = "frontend"
        task = batch["tasks"][0]
        task["workspaceRef"] = "frontend"
        second_path = "frontend/a.py" if same_repo else "a.py"
        task["expectedFiles"] = [second_path]
        task["scope"].update(workspaceRoots={"frontend": "frontend" if same_repo else "."},
                             paths=["frontend:a.py"])
        atomic_write_json(path, batch)
        standard._refresh_parallel_pipeline(self.base)

        for index, (working, names) in enumerate(((self.repo, ["a.py", "b.py"]), (checkout, ["a.py"])), 1):
            thread, batch_id, task_id = f"deliver{index}", f"B{index:03}", f"T{index:03}"
            with patch.object(task_runner, "_code_dialogue_checkpoint"):
                self.fixture.cli(task_runner, thread, "next-code-batch")
                run = self.fixture.cli(task_runner, thread, "start", "--task-id", task_id,
                                       "--code-workspace", str(working))
                for name in names:
                    (working / name).write_text(f"value = {index}\n")
                self.fixture.cli(task_runner, thread, "finish-implementation", "--task-id", task_id,
                                 "--run-id", run["runId"], "--code-workspace", str(working))
                self.fixture.cli(task_runner, thread, "finish-code-batch", "--batch-id", batch_id,
                                 "--review-summary", "Delivered")
        self.fixture.set_checkpoint("code_done")
        return checkout

    def implement(self, fix_id, task, path, value):
        run = self.fixture.cli(task_runner, "fix", "start", "--fix-id", fix_id, "--task-id", task)
        payload = {"tool_name": "edit_file", "tool_call_id": task, "tool_input": {"path": str(path)}}
        self.fixture.run_write_hook(frontend_route_write_guard, payload)
        path.write_text(f"value = {value}\n")
        with patch.dict(os.environ, self.fixture.env):
            verified_digest_guard.invalidate_if_stale(self.workspace, "alpha", payload=payload)
        self.fixture.cli(task_runner, "fix", "finish-implementation", "--fix-id", fix_id,
                         "--task-id", task, "--run-id", run["runId"])

    def open_fix(self):
        selectors = ("--target", "B001:T001", "--target", "B002:T002")
        preview = self.cli("preview", *selectors)
        return self.cli("begin", *selectors, "--selection-digest", preview["selectionDigest"])

    def test_cross_repo_publish_and_resume_then_legacy_successor(self):
        self.deliver()
        fix = self.open_fix()
        fix_id = fix["fixId"]
        binding = ("--fix-id", fix_id)
        self.assertEqual(set(fix["repoIds"]), {"R01", "R02"})
        self.assertEqual(self.cli("status")["batchFix"]["batchIds"], ["B001", "B002"])
        staged = batch_fix.batch_fix_dir(self.base, fix_id) / "staged"
        (staged / "PRD.md").write_text((staged / "PRD.md").read_text() + "\n## 修复\n修复行为。\n")
        patches = staged / "patches.json"
        atomic_write_json(patches, {"T001": {"goal": "Repair main behavior"}, "T002": {"goal": "Repair next behavior"}})
        self.cli("stage-docs", *binding, "--tasks-file", str(patches))
        self.implement(fix_id, "T001", self.repo / "a.py", 101)
        self.implement(fix_id, "T002", self.other / "a.py", 102)
        review = self.cli("review", *binding)
        self.assertEqual(review["changedPaths"], {"R01": ["a.py"], "R02": ["a.py"]})
        self.assertIn("PRD.md", review["documentDiffs"])
        before = stream_path(self.base).read_bytes()
        finish = ("--review-status", "passed", "--review-digest", review["reviewDigest"], "--review-summary", "Reviewed")
        self.assertTrue(self.cli("finish", *binding, *finish, "--dry-run")["dryRun"])
        self.assertEqual(stream_path(self.base).read_bytes(), before)
        apply = batch_fix.apply_publication_files
        for index, stopped in enumerate(("documents", "logs", "evidence", "plan", "metadata", "receipt")):
            def interrupt(base, publication, *, group):
                result = apply(base, publication, group=group)
                if base == self.base and group == stopped:
                    raise OSError(f"interrupted after {group}")
                return result

            with patch.object(batch_fix, "apply_publication_files", side_effect=interrupt):
                failure = self.cli("finish", *binding, *finish, fail=True) if index == 0 else self.cli(
                    "resume", *binding, fail=True)
                self.assertEqual(failure["error"], f"interrupted after {stopped}")
                self.assertEqual(self.cli("status")["batchFix"]["status"], "publishing")
        self.assertEqual(self.cli("resume", *binding)["status"], "completed")
        self.assertEqual(self.cli("resume", *binding)["status"], "completed")
        self.assertEqual(check_code_done(self.base), [])
        self.assertTrue(stream_path(self.base).read_bytes().startswith(before))
        ledger = read_code_dialogues(self.base)
        self.assertEqual(ledger["batches"]["B001"]["fixHistory"], [fix_id])
        self.assertEqual(ledger["batches"]["B002"]["fixHistory"], [fix_id])
        self.assertIn("修复行为", (self.base / "PRD.md").read_text())
        successor = self.fixture.begin_fix()
        self.fixture.implement_fix(successor, value=6)
        self.assertEqual(self.fixture.publish(successor)["status"], "completed")
        self.assertEqual(check_code_done(self.base), [])

    def test_abort_restores_both_repos_and_preserves_external_conflict(self):
        self.deliver()
        result = self.open_fix()
        fix_id = result["fixId"]
        first, second = self.repo / "a.py", self.other / "a.py"
        old = first.read_bytes(), second.read_bytes()
        self.implement(fix_id, "T001", first, 101)
        self.implement(fix_id, "T002", second, 102)
        repaired = second.read_bytes()
        second.write_text("external edit\n")
        self.assertEqual(self.cli("abort", "--fix-id", fix_id, fail=True)["error"], "batch_fix_abort_source_conflict")
        self.assertEqual(first.read_text(), "value = 101\n")
        self.assertEqual(second.read_text(), "external edit\n")
        second.write_bytes(repaired)
        restore = feature_fix_transaction._write_source

        def interrupt(path, content, mode):
            if path == second:
                raise OSError("interrupted between repositories")
            restore(path, content, mode)

        with patch.object(feature_fix_transaction, "_write_source", side_effect=interrupt):
            self.assertEqual(self.cli("abort", "--fix-id", fix_id, fail=True)["error"],
                             "interrupted between repositories")
        self.assertEqual(first.read_bytes(), old[0])
        self.assertEqual(second.read_bytes(), repaired)
        for _ in range(2):
            self.assertEqual(self.cli("abort", "--fix-id", fix_id)["status"], "aborted")
        self.assertEqual((first.read_bytes(), second.read_bytes()), old)

    def test_shared_git_root_keeps_workspace_ref_and_checkout_per_task(self):
        checkout = self.deliver(same_repo=True)
        self.assertIn("frontend/a.py", (self.base / "review-guide/INDEX.md").read_text(encoding="utf-8"))
        result = self.open_fix()
        self.assertEqual(result["repoIds"], ["R01"])
        self.assertEqual(result["batches"]["B002"]["checkout"], str(checkout))
        self.assertEqual(result["batches"]["B002"]["workspaceRef"], "frontend")
        self.implement(result["fixId"], "T002", checkout / "a.py", 4)
        self.cli("abort", "--fix-id", result["fixId"])
        self.assertEqual((checkout / "a.py").read_text(), "value = 2\n")


    def test_candidate_respects_dropped_prd_specs_and_design_nodes(self):
        self.deliver()
        from board_core.state_store import load_state_json_records_result, write_state_records

        records = load_state_json_records_result(self.workspace).records
        records["alpha"].update(workflowTemplate="custom", workflowNodes=["dev.code", "ops.archive"])
        write_state_records(self.workspace, records)
        for name in ("PRD.md", "proposal.md", ".design-contract.lock.json"):
            (self.base / name).unlink()
        self.assertEqual(state_checkpoint.validate_batch_fix_candidate(self.workspace, "alpha", self.base), [])

    def test_frontend_route_and_verification_use_canonical_checkout(self):
        standard._configure_frontend_without_batch_compile(self.base)
        batch = standard._read_batch(self.base)
        batch["tasks"][0]["expectedFiles"] = ["app.ts"]
        standard._write_batch(self.base, batch)
        standard._refresh_parallel_pipeline(self.base)
        atomic_write_json(self.base / "UI_CONTEXT.json", standard.base_ui_context())
        (self.base / "PRD.md").write_text("# Frontend\n## 外部资料与实现约束\n无\n")
        (self.base / "proposal.md").write_text("## Capabilities\n- cap: frontend\n")
        target = self.repo / "app.ts"
        with patch.object(task_runner, "_code_dialogue_checkpoint"):
            self.fixture.cli(task_runner, "delivery", "next-code-batch")
            with patch.dict(os.environ, {**self.fixture.env, "SESSION_ID": "delivery"}), redirect_stdout(io.StringIO()):
                self.assertEqual(resolve_frontend_html_route.main(["--task-id", "T001", "--start-route-run", "--json"]), 0)
            run = self.fixture.cli(task_runner, "delivery", "start", "--task-id", "T001", "--code-workspace", str(self.repo))
            target.write_text("export const value = 1;\n")
            with patch.dict(os.environ, {**self.fixture.env, "SESSION_ID": "delivery"}):
                original = standard._verify_frontend(self.workspace, self.repo, run["runId"], "app.ts")
            self.assertEqual(original.returncode, 0, original.stdout + original.stderr)
            self.fixture.cli(task_runner, "delivery", "finish-implementation", "--task-id", "T001",
                             "--code-workspace", str(self.repo), "--run-id", run["runId"])
            self.fixture.cli(task_runner, "delivery", "finish-code-batch", "--batch-id", "B001", "--review-summary", "Delivered")
        self.fixture.set_checkpoint("code_done")
        fix_id = self.cli("begin", "--target", "B001")["fixId"]
        binding = ("--fix-id", fix_id)
        run = self.fixture.start_fix_run(fix_id)
        with patch.dict(os.environ, self.fixture.env), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "batch_fix_frontend_route_blocked"):
                batch_fix.check_fix_source_write(self.base, target)
            self.assertEqual(resolve_frontend_html_route.main(
                ["--task-id", "T001", *binding, "--start-route-run", "--json"]), 0)
            self.assertTrue(batch_fix.check_fix_source_write(self.base, target))
            target.write_text("export const value = 2;\n")
            verified_digest_guard.invalidate_if_stale(self.workspace, "alpha", payload={
                "tool_name": "edit_file", "tool_input": {"path": str(target)},
            })
            with patch.object(sys, "argv", ["frontend_verification.py", "--workspace", str(self.workspace),
                                             "--feature", "alpha", "--task-id", "T001", "--run-id", run["runId"],
                                             "--code-workspace", str(self.repo), "--target", "app.ts", *binding]):
                self.assertEqual(frontend_verification.main(), 0)
        self.fixture.cli(task_runner, "fix", "finish-implementation", "--task-id", "T001", "--run-id", run["runId"], *binding)
        review = self.cli("review", *binding)
        self.assertEqual(self.cli("finish", *binding, "--review-status", "passed", "--review-digest", review["reviewDigest"],
                                  "--review-summary", "Verified frontend")["status"], "completed")
        self.assertEqual(check_code_done(self.base), [])

    def test_restage_requires_fresh_task_evidence(self):
        self.deliver()
        fix_id = self.open_fix()["fixId"]
        self.implement(fix_id, "T001", self.repo / "a.py", 3)
        self.implement(fix_id, "T002", self.other / "a.py", 4)
        binding = ("--fix-id", fix_id)
        first = self.cli("review", *binding)
        staged = batch_fix.batch_fix_dir(self.base, fix_id) / "staged"
        proposal = staged / "proposal.md"
        proposal.write_text(proposal.read_text() + "\n## Review notes\nClarified downstream behavior.\n")
        self.cli("stage-docs", *binding)
        self.assertEqual(self.cli("review", *binding, fail=True)["error"], "batch_fix_task_candidate_stale")
        for task, run in first["runIds"].items():
            args = (*binding, "--task-id", task, "--run-id", run)
            self.fixture.cli(task_runner, "fix", "resume", *args)
            self.fixture.cli(task_runner, "fix", "finish-implementation", *args)
        self.assertNotEqual(self.cli("review", *binding)["reviewDigest"], first["reviewDigest"])
        self.cli("abort", *binding)

    def test_locator_ranks_same_path_by_repo_and_reports_parallel_ineligibility(self):
        self.deliver()
        result = self.cli("locate", "--file", "frontend:a.py")
        tasks = [row for row in result["candidates"][0]["matches"] if row["kind"] == "task"]
        self.assertEqual([task["taskId"] for task in tasks], ["T002"])
        self.assertTrue(tasks[0]["eligible"])
        self.assertTrue(tasks[0]["evidenceIds"])
        self.assertIn("PRD.md", {item["path"] for item in result["candidates"][0]["linkedArtifacts"]})
        root = batch_fix._read(self.base / "plan.json")
        batch_path = self.base / "plans/B002/plan.json"
        batch = batch_fix._read(batch_path)
        commit = batch_fix._git(self.other, "rev-parse", "HEAD").decode().strip()
        root["batches"][1]["mergeCommitSha"] = commit
        batch["mergeCommitSha"] = commit
        atomic_write_json(self.base / "plan.json", root)
        atomic_write_json(batch_path, batch)
        result = self.cli("locate", "--file", "frontend:a.py")
        task = next(row for row in result["candidates"][0]["matches"] if row["kind"] == "task")
        self.assertFalse(task["eligible"])
        self.assertEqual(task["reason"], "batch_fix_unsupported_delivery:parallel_worktree")
        self.assertEqual(self.cli("preview", "--target", "B002", fail=True)["deliveryKind"], "parallel_worktree")


class FeatureFixLiteTest(unittest.TestCase):
    def setUp(self):
        self.fixture = lite.LiteWorkflowTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.base = self.fixture.base
        self.fixture.start_code()
        for repo_id, root in zip(("R01", "R02"), self.fixture.repos):
            (root / "state.txt").write_text("ok delivered\n")
            self.fixture.verify(repo_id)
        self.fixture.delivery("summarize", "--review", "Original delivery")
        self.fixture.advance("lite_code_done")

    def cli(self, *args, fail=False):
        result = self.fixture.cli("hooks/batch_fix.py", *args, check=not fail)
        self.assertEqual(result.returncode, int(fail), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_write_gate_rejects_redirected_nested_and_ignored_paths(self):
        self.cli("begin", "--repo", "R01")
        root = self.fixture.repos[0]
        target = self.fixture.root / "external.txt"
        target.write_text("outside checkout\n")
        linked = root / "linked.txt"
        linked.symlink_to(target)
        nested = root / "nested"
        nested.mkdir()
        self.fixture.git(nested, "init", "-q")
        with (root / ".git/info/exclude").open("a", encoding="utf-8") as exclude:
            exclude.write("\nignored.txt\n")

        for path, reason in ((linked, "batch_fix_unsafe_path"), (nested / "state.txt", "嵌套 Git"),
                             (root / "ignored.txt", "batch_fix_ignored_source_path")):
            with self.subTest(path=path):
                response = self.fixture.cli("hooks/frontend_route_write_guard.py", check=False, payload={
                    "tool_name": "edit_file", "tool_input": {"path": str(path)},
                })
                self.assertEqual(response.returncode, 2, response.stderr)
                self.assertIn(reason, response.stderr)
        self.assertEqual(target.read_text(), "outside checkout\n")

    def test_mixed_repo_delivery_spec_gate_and_publication(self):
        root, other = self.fixture.repos
        self.fixture.advance("cicd_in_progress", "--allow-create")
        self.fixture.git(root, "add", "state.txt")
        self.fixture.git(root, "-c", "user.name=Lite", "-c", "user.email=lite@example.test", "commit", "-qm", "delivery")
        initial = lite_delivery.read_runtime(self.base)
        selectors = ("--repo", "R01", "--repo", "R02")
        preview = self.cli("preview", *selectors)
        fix = self.cli("begin", *selectors, "--selection-digest", preview["selectionDigest"])
        fix_id = fix["fixId"]
        binding = ("--fix-id", fix_id)
        route, _ = route_checkpoint.resolve_route(self.fixture.project, "alpha")
        self.assertEqual(route["batchFix"]["fixId"], fix_id)
        self.assertEqual(route["nextAction"]["slashSkill"], "autobizdevops-feature-fix")
        next_skill = self.fixture.cli("hooks/resolve_next_skill.py", "--json", check=False)
        self.assertEqual(next_skill.returncode, 1)
        self.assertIn("/autobizdevops-feature-fix", json.loads(next_skill.stdout)["errors"][0])
        for repo_id, checkout in zip(("R01", "R02"), (root, other)):
            source = checkout / "state.txt"
            payload = {"tool_name": "edit_file", "tool_call_id": repo_id, "tool_input": {"path": str(source)}}
            self.fixture.cli("hooks/frontend_route_write_guard.py", payload=payload)
            source.write_text("ok repaired\n")
            self.fixture.cli("hooks/verified_digest_guard.py", payload=payload)
        staged = batch_fix.batch_fix_dir(self.base, fix_id) / "staged"
        self.assertIsNone(runtime_artifact_guard.guard({"tool_name": "Write", "tool_input": {"path": str(staged / "LITE_SPEC.md")}}))
        self.assertIn("RUNTIME_ARTIFACT_OWNED", runtime_artifact_guard.guard(
            {"tool_name": "Write", "tool_input": {"path": str(self.base / "LITE_SPEC.md")}}))
        (staged / "LITE_SPEC.md").write_text(lite.SPEC_TEXT + "\n- AC2 修复跨仓行为。\n")
        approval = self.cli("stage-docs", *binding)
        self.assertTrue(approval["liteSpecChanged"])
        for key in ("R01", "R02"):
            command = shlex.join(["python3", str(lite.ROOT / "hooks/batch_fix.py"), "verify", *binding,
                                  "--repo", key, "--", *lite.VERIFY])
            with patch.dict(os.environ, self.fixture.env, clear=True):
                self.assertIsNone(code_execution_guard.guard(
                    {"tool_name": "execute", "tool_input": {"command": command, "cwd": str(root)}}))
            self.assertEqual(self.cli("verify", *binding, "--repo", key, "--", *lite.VERIFY)["exitCode"], 0)
        review = self.cli("review", *binding)
        finish = ("finish", *binding, "--review-status", "passed", "--review-digest", review["reviewDigest"],
                  "--review-summary", "Reviewed Lite change")
        self.assertEqual(self.cli(*finish, fail=True)["error"], "batch_fix_lite_plan_approval_required")
        self.assertEqual(self.cli(*finish, "--expected-lite-plan-sha256", "0" * 64, fail=True)["error"],
                         "batch_fix_lite_plan_approval_mismatch")
        approved_finish = (*finish, "--expected-lite-plan-sha256", approval["litePlanSha256"])
        with patch.dict(os.environ, self.fixture.env, clear=True):
            command = shlex.join(["python3", str(lite.ROOT / "hooks/batch_fix.py"), *approved_finish])
            self.assertTrue(human_gate_design_done.lite_fix_approval(command))
            wrapped = f'digest={approval["litePlanSha256"]}; env PYTHONUTF8=1 {command.rsplit(" ", 1)[0]} "$digest"'
            self.assertTrue(human_gate_design_done.lite_fix_approval(wrapped))
        publish = feature_fix_transaction._publish_state

        def interrupt(*args):
            publish(*args)
            raise OSError("interrupted after state")

        output = io.StringIO()
        with patch.dict(os.environ, self.fixture.env, clear=True), redirect_stdout(output):
            with patch.object(feature_fix_transaction, "_publish_state", side_effect=interrupt):
                self.assertEqual(batch_fix.main(list(approved_finish)), 1)
        self.assertEqual(json.loads(output.getvalue())["error"], "interrupted after state")
        self.assertEqual(self.cli("resume", *binding)["status"], "completed")
        page = (self.base / "review-guide/index.html").read_text(encoding="utf-8")
        self.assertIn(fix_id, page)
        self.assertIn("ok repaired", page)
        runtime = lite_delivery.read_runtime(self.base)
        self.assertEqual(runtime["baselines"], initial["baselines"])
        self.assertEqual(runtime["receipts"], initial["receipts"])
        self.assertEqual(runtime["fixHistory"][-1]["repos"]["R01"]["baselineKind"], "committed")
        self.assertEqual(runtime["fixHistory"][-1]["repos"]["R02"]["baselineKind"], "delivery")
        record = self.fixture.records()["alpha"]
        self.assertEqual(record["checkpoint"], "cicd_in_progress")
        self.assertEqual(record["litePlanSha256"], approval["litePlanSha256"])
        self.assertIn("AC2", (self.base / "LITE_SPEC.md").read_text())
        self.assertIn("- 发布单元 web, web-alias", (self.base / "DELIVERY_SUMMARY.md").read_text())
        lite_delivery.validate_delivery(self.base, record)

        plan = rollback_stage.prepare_stage_rollback(workspace=self.fixture.project, feature="alpha", stage="lite.code",
                                                     state_mode="target_in_progress")
        result = rollback_stage.execute_stage_rollback(plan)
        self.assertTrue(result.ok, result.errors)
        self.fixture.delivery("begin")
        for repo_id in ("R01", "R02"):
            self.assertTrue(self.fixture.verify(repo_id)["ok"])
        self.fixture.delivery("summarize", "--review", "Reviewed after rollback")
        self.fixture.advance("lite_code_done")
        self.assertEqual((self.base / "DELIVERY_SUMMARY.md").read_text().count("- 改动 `state.txt`"), 2)

    def test_missing_post_hook_blocks_review_and_abort_preserves_bytes(self):
        fix_id = self.cli("begin", "--repo", "R01")["fixId"]
        target = self.fixture.repos[0] / "state.txt"
        payload = {
            "tool_name": "edit_file", "tool_call_id": "missing", "tool_input": {"path": str(target)},
        }
        self.fixture.cli("hooks/frontend_route_write_guard.py", payload=payload)
        self.assertEqual(self.cli("resume", "--fix-id", fix_id)["status"], "active")
        self.fixture.cli("hooks/frontend_route_write_guard.py", payload={**payload, "tool_call_id": "retry"})
        target.write_text("ok uncertain\n")
        for command in ("review", "abort"):
            self.assertEqual(self.cli(command, "--fix-id", fix_id, fail=True)["error"], "batch_fix_source_write_pending")
        self.assertEqual(target.read_text(), "ok uncertain\n")


if __name__ == "__main__":
    unittest.main()
