from __future__ import annotations

import json
import os
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hooks import batch_fix, code_execution_guard, frontend_route_write_guard, runtime_artifact_guard, task_runner
from hooks.verified_digest_guard import invalidate_if_stale
from tests import test_batch_fix_integration


class DeliveredWritesTest(unittest.TestCase):
    def test_evidence_order_carry_over_deletion_and_fix_delta(self):
        repo = batch_fix.ROOT

        def entry(evidence_id, task_id, before, final, **fix):
            record = {"evidenceId": evidence_id, "taskId": task_id, "action": "implementation",
                      "changedFiles": ["same.py", "newer.py", "deleted.py", "gone.py", "fix.py"]}
            run = {"resolvedGitRoots": [str(repo)], "snapshot": before, "finalSnapshot": final, **fix}
            return record, run

        old = entry("ev_010", "T002", {"deleted.py": "existing"},
                    {"same.py": "first", "newer.py": "old", "gone.py": "existing"})
        carried = {"same.py": "first", "newer.py": "new", "fix.py": "before-fix"}
        newer = entry("ev_001", "T001", carried, carried)
        fix = entry("ev_002", "T002", {"fix.py": "fixed"},
                    {"same.py": "inherited", "newer.py": "inherited", "fix.py": "fixed"},
                    fixId="fix", fixChangedFiles=["fix.py"])
        records = {record["evidenceId"]: record for record, _ in (old, newer, fix)}
        chains = {"T001": [newer], "T002": [fix, old]}
        bundle = SimpleNamespace(task_batches={"T001": "B001", "T002": "B002"})
        ledger = {"batches": {"B001": {"implementationEvidenceIds": {"T001": "ev_001"}},
                              "B002": {"implementationEvidenceIds": {"T002": "ev_002"}}}}
        with (patch.object(batch_fix, "_delivered", return_value=True),
              patch.object(batch_fix, "evidence_chain", side_effect=lambda _, task, *args, **kw: chains[task])):
            latest = batch_fix._latest_delivered_writes(repo, repo, bundle, ledger, records, set(old[0]["changedFiles"]))
        self.assertEqual({path: (proof["evidenceId"], proof["sha256"]) for path, proof in latest.items()}, {
            "same.py": ("ev_010", "first"),
            "newer.py": ("ev_001", "new"),
            "deleted.py": ("ev_010", None),
            "gone.py": ("ev_001", None),
            "fix.py": ("ev_002", "fixed"),
        })


class BatchFixTest(unittest.TestCase):
    setUp = test_batch_fix_integration.BatchFixIntegrationTest.setUp
    set_checkpoint = test_batch_fix_integration.BatchFixIntegrationTest.set_checkpoint
    cli = test_batch_fix_integration.BatchFixIntegrationTest.cli
    deliver = test_batch_fix_integration.BatchFixIntegrationTest.deliver
    begin_fix = test_batch_fix_integration.BatchFixIntegrationTest.begin_fix
    start_fix_run = test_batch_fix_integration.BatchFixIntegrationTest.start_fix_run

    def test_legacy_checkpoint_or_worktree_delivery_is_rejected(self):
        self.deliver()
        self.set_checkpoint("utest_done")
        legacy = self.cli(batch_fix, "fix", "list", exit_code=1)
        self.assertEqual(legacy["error"], "batch_fix_unsupported_checkpoint")
        self.set_checkpoint("code_done")
        (self.base / ".task-runs/code-dialogues.json").unlink()
        legacy = self.cli(batch_fix, "fix", "preview", "--batch-id", "B001", exit_code=1)
        self.assertEqual(legacy["error"], "batch_fix_unsupported_delivery")

    def test_cross_conversation_abort_preserves_compare_and_swap(self):
        self.deliver()
        target = self.repo / "a.py"
        target.write_text("external = True\n")
        dirty = self.cli(batch_fix, "fix", "begin", "--batch-id", "B001", exit_code=1)
        self.assertEqual(dirty["error"], "batch_fix_unattributed_dirty_target")
        target.write_text("value = 1\n")
        fix_id = self.begin_fix()
        self.start_fix_run(fix_id, thread="new-chat")
        with self.assertRaisesRegex(ValueError, "batch_fix_task_path_out_of_scope"):
            batch_fix.check_fix_source_write(self.base, self.repo / "existing.txt", "fix")
        self.assertTrue(batch_fix.check_fix_source_write(self.base, target, "new-chat"))
        target.write_text("fixed = True\n")
        payload = {"tool_name": "edit_file", "session_id": "new-chat", "tool_input": {"path": str(target)}}
        invalidate_if_stale(self.workspace, "alpha", payload=payload)
        target.write_text("external_after_edit = True\n")
        clash = self.cli(batch_fix, "new-chat", "abort", "--fix-id", fix_id, exit_code=1)
        self.assertEqual(clash["error"], "batch_fix_abort_source_conflict")
        self.assertEqual(target.read_text(), "external_after_edit = True\n")
        target.write_text("fixed = True\n")
        self.assertEqual(self.cli(batch_fix, "", "abort", "--fix-id", fix_id)["status"], "aborted")
        self.assertEqual(target.read_text(), "value = 1\n")

    def test_begin_records_only_valid_audit_thread(self):
        self.deliver()
        for thread, audit in ((None, None), ("", None), ("   ", None),
                              ("a" * 129, None), ("a" * 128, "a" * 128)):
            with self.subTest(thread=thread):
                fix_id = self.begin_fix(thread=thread)
                self.assertEqual(batch_fix.read_batch_fix(self.base, fix_id)["threadId"], audit)
                self.assertEqual(self.cli(batch_fix, "new-chat", "abort", "--fix-id", fix_id)["status"], "aborted")

    def test_file_and_shell_guard_scope(self):
        self.deliver()
        fix_id = self.begin_fix()
        folder = batch_fix.batch_fix_dir(self.base, fix_id)
        with patch.dict(os.environ, {**self.env, "SESSION_ID": "", "FEATURE_ID": "sibling"}):
            def file_guard(*paths, thread="new-chat"):
                changes = "\n".join(f"*** Update File: {path}" for path in paths)
                return runtime_artifact_guard.guard({"tool_name": "apply_patch", "session_id": thread,
                                                    "tool_input": {"patch": changes}})
            self.assertIsNone(file_guard(folder / "staged/design.md", folder / "staged/specs/cap/spec.md"))
            self.assertIsNone(file_guard(folder / "staged/design.md", thread=""))
            for protected in (folder / "receipt.json", folder / "session.json", folder / "baseline.json",
                              folder / "staged/plan.json", folder / "staged/specs/cap/notes.json",
                              folder / "staged/other.md",
                              self.base / "plan.json", self.base / "design.md", self.base / "specs/cap/spec.md",
                              self.base / ".design-contract.lock.json", self.base / "FEATURE_API_DETAIL.md"):
                self.assertIn("RUNTIME_ARTIFACT_OWNED", file_guard(folder / "staged/design.md", protected))
            self.assertIn("RUNTIME_ARTIFACT_OWNED", runtime_artifact_guard.guard({
                "tool_name": "execute", "tool_input": {"command": f'rm "{(folder / "baseline.json").as_posix()}"'},
            }))
            self.assertIn("BATCH_FIX", code_execution_guard.guard({
                "tool_name": "execute", "cwd": str(self.repo), "tool_input": {"command": "mvn test"},
            }))
            self.assertIsNone(code_execution_guard.guard({
                "tool_name": "execute", "cwd": str(self.repo), "tool_input": {"command": "git status --short"},
            }))

    def test_scope_drift_freezes_repair(self):
        self.deliver()
        fix_id = self.begin_fix()
        (self.repo / "existing.txt").write_text("external\n")
        with self.assertRaisesRegex(ValueError, "batch_fix_out_of_scope_source"):
            invalidate_if_stale(self.workspace, "alpha")
        saved = self.cli(batch_fix, "fix", "status", "--fix-id", fix_id)
        self.assertEqual(saved["status"], "conflict")

    def test_write_hooks_register_the_same_tools_and_pre_budget(self):
        config = json.loads((batch_fix.ROOT / "hooks/hooks.json").read_text(encoding="utf-8"))
        for event, script, timeout in (("PreToolUse", "frontend_route_write_guard.py", 60),
                                       ("PostToolUse", "verified_digest_guard.py", 300)):
            registrations = [(set(entry["matcher"].split("|")), hook["timeout"])
                             for entry in config[event] for hook in entry["hooks"]
                             if hook["command"].endswith(script) and entry["matcher"] != "execute"]
            self.assertEqual(registrations, [(runtime_artifact_guard.FILE_WRITE_TOOLS, timeout)])

    def test_tool_write_paths_normalizes_only_the_actual_write_targets(self):
        relative = os.path.relpath(self.repo)
        target = self.repo / "中文 #.py"
        paths = runtime_artifact_guard.tool_write_paths({
            "toolName": "Write", "cwd": relative,
            "input": {"filePath": [target.as_uri(), "中文 #.py"], "content": "*** Delete File: unrelated.py"},
        })
        self.assertEqual(paths, [target])
        self.assertEqual(runtime_artifact_guard.tool_write_paths({
            "toolName": "edit_file", "workspaceRoot": str(self.repo), "cwd": "sub",
            "input": {"relativePath": "../中文 #.py"},
        }), [target])
        if os.name == "nt":
            alias = str(self.repo)[0].swapcase() + str(self.repo)[1:]
            paths = runtime_artifact_guard.tool_write_paths({
                "tool_name": "edit_file", "cwd": alias, "tool_input": {"targetPath": r"sub\中文.py"},
            })
            self.assertEqual(paths, [self.repo / "sub" / "中文.py"])
            unc = r"\\server\share\中文.py"
            with patch.object(type(self.repo), "resolve", autospec=True, side_effect=lambda path, **kw: path):
                paths = runtime_artifact_guard.tool_write_paths({
                    "tool_name": "Edit", "tool_input": {"path": ["file://server/share/%E4%B8%AD%E6%96%87.py", unc]},
                })
            self.assertEqual([str(path) for path in paths], [unc])
        else:
            paths = runtime_artifact_guard.tool_write_paths({
                "tool_name": "Edit", "cwd": relative, "tool_input": {"path": ["Code.py", "code.py"]},
            })
            self.assertEqual(paths, [self.repo / "Code.py", self.repo / "code.py"])

    def test_pre_blocks_git_and_lock_failures_without_recording_pending_writes(self):
        self.deliver()
        fix_id = self.begin_fix()
        self.start_fix_run(fix_id)
        payload = {"tool_name": "edit_file", "tool_input": {"path": str(self.repo / "a.py")}}
        failures = (
            ("_identity", subprocess.TimeoutExpired("git", 15), "batch_fix_git_identity_timeout"),
            ("_identity", subprocess.CalledProcessError(1, "git"), "batch_fix_git_drift"),
            ("FileLock", TimeoutError("file_lock_timeout"), "file_lock_timeout"),
        )
        with patch.dict(os.environ, {**self.env, "SESSION_ID": "fix"}):
            for name, error, reason in failures:
                with (self.subTest(reason=reason), patch.object(batch_fix, name, side_effect=error) as failed,
                      patch.object(frontend_route_write_guard, "read_stdin_text", return_value=json.dumps(payload)),
                      patch.object(frontend_route_write_guard, "block", return_value=2) as block):
                    self.assertEqual(frontend_route_write_guard.main(), 2)
                    self.assertIn(reason, block.call_args.args[0])
                    self.assertGreater(failed.call_args.kwargs["timeout"], 0)
                    self.assertLess(failed.call_args.kwargs["timeout"], 60)
        self.assertFalse(batch_fix.read_batch_fix(self.base, fix_id).get("pendingWrites"))
