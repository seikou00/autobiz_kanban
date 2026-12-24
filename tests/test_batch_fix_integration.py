from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from hooks import (
    batch_fix, code_execution_guard, code_task_context, frontend_route_write_guard, frontend_verification,
    plan_writer, repository_snapshot, resolve_frontend_html_route, runtime_artifact_guard, task_runner,
    verified_digest_guard,
)
from hooks.candidate_digest import compute
from hooks.code_dialogue_ownership import batch_fix_binding, batch_fix_status, read_code_dialogues
from hooks.design_contract_lock import sync_design_contract_lock
from hooks.evidence_integrity_gate import check_batch_fix_history, check_code_done
from hooks.evidence_store import read_records, stream_path
from hooks.json_writer_common import atomic_write_json
from hooks.plan_json import load_plan_bundle
from hooks.verified_digest_guard import invalidate_if_stale
from scripts import package_workspace
from tests.test_artifact_sync import sync as artifact_sync
from tests.test_frontend_route_gate import base_ui_context
from tests.test_task_runner import (
    _append_compile_only_batch, _configure_frontend_without_batch_compile, _configure_review_only,
    _git, _read_batch, _refresh_parallel_pipeline, _verify_frontend, _workspace, _write_batch,
)


class BatchFixIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace, self.base, self.repo = _workspace(Path(self.temp.name).resolve())
        self.env = {
            "PLUGIN_WORKSPACE": str(self.workspace.parent),
            "PROJECT_DIR": self.workspace.name,
            "FEATURE_ID": "alpha",
        }
        self.set_checkpoint("code_in_progress")
        _configure_review_only(self.base)
        batch = _read_batch(self.base)
        batch["tasks"][0]["expectedFiles"] = ["a.py", "b.py"]
        _write_batch(self.base, batch)
        (self.base / "specs/cap").mkdir(parents=True)
        (self.base / "specs/cap/spec.md").write_text(
            "## ADDED Requirements\n### Requirement REQ-001: behavior\n"
            "The system SHALL keep behavior.\n#### Scenario SCN-001: normal\n"
            "- **WHEN** called\n- **THEN** return the result\n", encoding="utf-8")
        (self.base / "design.md").write_text(
            "# Design\n- x-auto-no-http-api: true\n- x-auto-no-sql: true\n"
            "## Change\nKeep existing behavior.\n## Technical Design\n"
            "| ID | Decision |\n|----|----------|\n| D-001 | strategy |\n"
            "## Spec Traceability\n| Requirement | Scenarios | Design Coverage | Verification |\n"
            "|---|---|---|---|\n| REQ-001 | SCN-001 | D-001 | Verify behavior. |\n", encoding="utf-8")
        self.assertTrue(sync_design_contract_lock(self.workspace, "alpha").ok)
        atomic_write_json(self.base / "UI_CONTEXT.json", base_ui_context(ui_required=False))
        root_path = self.base / "plan.json"
        root = json.loads(root_path.read_text())
        root["codeWorkspaces"] = {"default": str(self.repo)}
        root["batches"][0]["workspaceRef"] = "default"
        atomic_write_json(root_path, root)
        _refresh_parallel_pipeline(self.base)

    def set_checkpoint(self, checkpoint):
        atomic_write_json(self.base.parents[1] / "state.json", {
            "schemaVersion": "autobizdevops.state.v3", "features": {
                "alpha": {"feature": "alpha", "owner": "test", "checkpoint": checkpoint,
                          "stage": "Code", "iteration": "1", "updated_at": "2026-12-10 10:00:00"}
            },
        })

    def cli(self, module, thread, command, *arguments, exit_code=0):
        stream = io.StringIO()
        with patch.dict(os.environ, self.env), redirect_stdout(stream):
            if thread is None:
                os.environ.pop("SESSION_ID", None)
            else:
                os.environ["SESSION_ID"] = thread
            status = module.main([
                command, "--workspace", str(self.workspace), "--feature", "alpha", *arguments,
            ])
        self.assertEqual(status, exit_code, stream.getvalue())
        return json.loads(stream.getvalue())

    def deliver(self, *, more=False, compiled=False, paths=("a.py", "b.py")):
        if more:
            _append_compile_only_batch(self.base)
            path = self.base / "plans/B002/plan.json"
            batch = json.loads(path.read_text())
            batch["tasks"][0]["expectedFiles"] = ["next.py"]
            atomic_write_json(path, batch)
            root_path = self.base / "plan.json"
            root = json.loads(root_path.read_text())
            root["batches"][1]["workspaceRef"] = "default"
            atomic_write_json(root_path, root)
            _refresh_parallel_pipeline(self.base)
            second = self.base / "specs/next/spec.md"
            second.parent.mkdir(parents=True)
            second.write_text("### Requirement REQ-002: next\n#### Scenario SCN-002: next\n", encoding="utf-8")
        if compiled:
            (self.repo / "pom.xml").write_text("<project/>", encoding="utf-8")
        with patch.object(task_runner, "_code_dialogue_checkpoint"):
            self.cli(task_runner, "delivery", "next-code-batch")
            run = self.cli(task_runner, "delivery", "start", "--task-id", "T001", "--code-workspace", str(self.repo))
            for name in paths:
                (self.repo / name).write_text("value = 1\n", encoding="utf-8")
            if compiled:
                self.compile_run("delivery", run)
            self.cli(task_runner, "delivery", "finish-implementation", "--task-id", "T001",
                     "--code-workspace", str(self.repo), "--run-id", run["runId"])
            self.cli(task_runner, "delivery", "finish-code-batch", "--batch-id", "B001", "--review-summary", "Reviewed")
        if not more:
            self.set_checkpoint("code_done")

    def deliver_with_directory_scope(self):
        batch = _read_batch(self.base)
        task = batch["tasks"][0]
        task["scope"].update(paths=["src", "src/exact.txt"], workspaceRoots={"default": "."})
        task["expectedFiles"] = ["src/a.py", "src/b.py"]
        _write_batch(self.base, batch)
        _refresh_parallel_pipeline(self.base)
        (self.repo / "src").mkdir()
        for name in ("clean.py", "exact.txt", "promote.py", "staged.txt"):
            (self.repo / "src" / name).write_text("original\n", encoding="utf-8")
        _git(self.repo, "add", "src")
        _git(self.repo, "commit", "-m", "Add directory scope fixtures")
        self.deliver(paths=task["expectedFiles"])

    def dirty_directory_siblings(self):
        (self.repo / "src/unowned.py").write_text("untracked = True\n", encoding="utf-8")
        staged = self.repo / "src/staged.txt"
        original = staged.read_bytes()
        staged.write_text("index-only change\n", encoding="utf-8")
        _git(self.repo, "add", "src/staged.txt")
        staged.write_bytes(original)
        return ["src/staged.txt", "src/unowned.py"]

    def prepare_compile(self, thread, run, fix_id=None):
        binding = ("--fix-id", fix_id) if fix_id else ()
        run_id = ("--run-id", run["runId"])
        return self.cli(task_runner, thread, "prepare-compile", *binding, *run_id,
                        "--execution-cwd", str(self.repo), "--", "mvn", "compile")

    def record_compile(self, thread, run, attempt, fix_id=None):
        binding = ("--fix-id", fix_id) if fix_id else ()
        output = self.workspace.parent / "compile.log"
        output.write_text("fixture compiler output\n", encoding="utf-8")
        return self.cli(task_runner, thread, "record-compile", *binding, "--run-id", run["runId"],
                        "--attempt-id", attempt["attemptId"], "--exit-code", "0", "--log-exit-code", "0",
                        "--output-file", str(output))

    def compile_run(self, thread, run, fix_id=None):
        attempt = self.prepare_compile(thread, run, fix_id)
        self.record_compile(thread, run, attempt, fix_id)

    def begin_fix(self, *, thread="fix"):
        return self.cli(batch_fix, thread, "begin", "--batch-id", "B001")["fixId"]

    def start_fix_run(self, fix_id, *, thread="fix"):
        return self.cli(task_runner, thread, "start", "--fix-id", fix_id, "--task-id", "T001")

    def implement_fix(self, fix_id, *, value=2, compiled=False):
        run = self.start_fix_run(fix_id)
        (self.repo / "a.py").write_text(f"value = {value}\n", encoding="utf-8")
        if compiled:
            self.compile_run("fix", run, fix_id)
        self.cli(task_runner, "fix", "finish-implementation", "--fix-id", fix_id,
                 "--task-id", "T001", "--run-id", run["runId"])

    def review_args(self, fix_id, *, summary="Verified both files"):
        review = self.cli(batch_fix, "fix", "review", "--fix-id", fix_id)
        return ("--review-status", "passed", "--review-digest", review["reviewDigest"], "--review-summary", summary)

    def publish(self, fix_id):
        return self.cli(batch_fix, "fix", "finish", "--fix-id", fix_id, *self.review_args(fix_id))

    def run_write_hook(self, hook, payload, *, feature="alpha", thread="fix", exit_code=0):
        raw = json.dumps(payload, ensure_ascii=False)
        reader = (patch.object(hook, "read_stdin_text", return_value=raw) if hook is frontend_route_write_guard
                  else patch("sys.stdin", io.StringIO(raw)))
        output, errors = io.StringIO(), io.StringIO()
        with (patch.dict(os.environ, {**self.env, "FEATURE_ID": feature, "SESSION_ID": thread}), reader,
              redirect_stdout(output), redirect_stderr(errors)):
            result = hook.main()
        self.assertEqual(result, exit_code, errors.getvalue() + output.getvalue())
        return errors.getvalue() + output.getvalue()

    def assert_incremental_snapshot(self, session):
        expected = repository_snapshot.capture_file_snapshot(self.repo, exclude_feature_artifacts=True)
        with patch.object(batch_fix, "capture_file_snapshot", side_effect=AssertionError("full snapshot fallback")):
            actual = batch_fix.live_source_snapshot(session)
        self.assertEqual(actual, expected)
        self.assertEqual(task_runner._compile_source_digest({"default": actual}),
                         task_runner._compile_source_digest({"default": expected}))
        return actual

    def test_incremental_snapshot_matches_full_capture_across_git_path_states(self):
        tracked = ("分组/中文 空格.txt", "dirty.txt", "assume.txt", "skip.txt", "deleted.txt",
                   "分组/.autobizdevops/data.txt", "分组/.frontend/data.txt", ".cmbdevclaw/output.txt")
        for name in tracked:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"original\n")
        _git(self.repo, "add", "--", *tracked)
        _git(self.repo, "commit", "-m", "Add tracked snapshot fixtures")
        self.deliver()
        (self.repo / "dirty.txt").write_bytes(b"dirty when the fix begins\n")
        (self.repo / "deleted.txt").unlink()
        untracked = self.repo / "尚未跟踪.py"
        untracked.write_bytes(b"visible when the fix begins\n")
        (self.repo / "remove.py").write_bytes(b"delete this untracked file\n")
        _git(self.repo, "update-index", "--assume-unchanged", "assume.txt")
        _git(self.repo, "update-index", "--skip-worktree", "skip.txt")
        fix_id = self.begin_fix()
        session = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertIn("dirty.txt", session["baselineDirtyPaths"])
        self.assertIn("deleted.txt", session["baselineDirtyPaths"])
        self.assertIn(untracked.name, session["baselineUntrackedPaths"])
        self.assertEqual(session["baselineFlaggedPaths"], ["assume.txt", "skip.txt"])
        original = self.assert_incremental_snapshot(session)
        self.assertIsNone(original["deleted.txt"])
        self.assertTrue(set(tracked[5:]).isdisjoint(original))

        (self.repo / tracked[0]).unlink()
        (self.repo / "dirty.txt").write_bytes(b"original\n")
        (self.repo / "deleted.txt").write_bytes(b"original\n")
        (self.repo / "remove.py").unlink()
        for name in ("assume.txt", "skip.txt"):
            (self.repo / name).write_bytes(b"changed while flagged\n")
        with (self.repo / ".git/info/exclude").open("a", encoding="utf-8") as handle:
            handle.write(f"{untracked.name}\n")
        actual = self.assert_incremental_snapshot(session)
        self.assertIsNone(actual[tracked[0]])
        self.assertEqual(actual["dirty.txt"], actual["deleted.txt"])
        self.assertNotIn(untracked.name, actual)
        self.assertNotIn("remove.py", actual)

        _git(self.repo, "update-index", "--no-assume-unchanged", "assume.txt")
        _git(self.repo, "update-index", "--no-skip-worktree", "skip.txt")
        (self.repo / tracked[0]).write_bytes(b"recreated\n")
        self.assertEqual(batch_fix._identity(self.repo), session["git"])
        self.assertIsNotNone(self.assert_incremental_snapshot(session)[tracked[0]])

    def test_incremental_snapshot_finds_normalized_bytes_after_status_refresh(self):
        (self.repo / ".gitattributes").write_bytes(b"*.txt text\n")
        (self.repo / ".git/info/attributes").write_bytes(b"*.dat filter=lossy\n")
        _git(self.repo, "config", "filter.lossy.clean", r"printf 'canonical\n'")
        _git(self.repo, "config", "filter.lossy.required", "true")
        _git(self.repo, "config", "core.autocrlf", "false")
        _git(self.repo, "config", "core.safecrlf", "false")
        text_path, filtered = self.repo / "line.txt", self.repo / "binary.dat"
        text_path.write_bytes(b"first\r\nsecond\n")
        filtered.write_bytes(b"raw before\n")
        for path in (text_path, filtered):
            os.utime(path, (1_700_000_000, 1_700_000_000))
        _git(self.repo, "add", ".gitattributes", text_path.name, filtered.name)
        _git(self.repo, "commit", "-m", "Add normalized working-tree fixtures")
        self.deliver()
        session = batch_fix.read_batch_fix(self.base, self.begin_fix())
        self.assertIn(filtered.name, session["baselineFilteredPaths"])
        self.assertNotIn(text_path.name, session["baselineDirtyPaths"])

        text_path.write_bytes(b"first\nsecond\r\n")
        filtered.write_bytes(b"raw after!\n")
        for path in (text_path, filtered):
            os.utime(path, (1_700_000_010, 1_700_000_010))
        _git(self.repo, "status", "--porcelain")
        inventory = repository_snapshot.working_tree_inventory(self.repo)
        self.assertEqual(batch_fix._identity(self.repo), session["git"])
        self.assertNotIn(text_path.name, inventory.dirty)
        self.assertNotIn(filtered.name, inventory.dirty)
        self.assertNotEqual(inventory.index_stats[text_path.name], session["baselineIndexStats"][text_path.name])
        live = self.assert_incremental_snapshot(session)
        for name in (text_path.name, filtered.name):
            self.assertNotEqual(live[name], session["sourceBaseline"][name])

        # Removing the rule must not drop the begin-time filtered candidate.
        (self.repo / ".git/info/attributes").unlink()
        self.assertNotIn(filtered.name, repository_snapshot.working_tree_inventory(self.repo).filtered)
        self.assert_incremental_snapshot(session)

    def test_recent_worktree_timestamps_detect_changes_when_git_cache_matches(self):
        (self.repo / ".gitattributes").write_bytes(b"*.txt text\n")
        path = self.repo / "line.txt"
        path.write_bytes(b"first\r\nsecond\n")
        tick = (int(time.time()) + 10) * 1_000_000_000
        os.utime(path, ns=(tick, tick))
        _git(self.repo, "add", ".gitattributes", path.name)
        _git(self.repo, "commit", "-m", "Add recent index entry")
        self.deliver()
        session = batch_fix.read_batch_fix(self.base, self.begin_fix())
        inventory = repository_snapshot.working_tree_inventory(self.repo)
        self.assertIn(path.name, session["baselineRecentStats"])
        self.assertNotIn(path.name, session["baselineDirtyPaths"])
        path.write_bytes(b"first\nsecond\r\n")
        os.utime(path, ns=(tick, tick + 500_000_000))
        # Model a Git build whose stat comparison ignores fractional seconds.
        unchanged = replace(inventory, dirty=inventory.dirty - {path.name})
        with patch.object(repository_snapshot, "working_tree_inventory", return_value=unchanged):
            live = self.assert_incremental_snapshot(session)
        self.assertNotEqual(live[path.name], session["sourceBaseline"][path.name])

    def test_sidecar_commit_exposes_only_adopted_synthetic_paths(self):
        self.deliver()
        fix_id = self.begin_fix()
        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        before = batch_fix.read_batch_fix(self.base, fix_id)
        session_path, baseline_path = directory / "session.json", directory / "baseline.json"
        patch_path = self.workspace.parent / "paths.json"
        new = "新增 path.py"
        atomic_write_json(patch_path, {"T001": {"expectedFiles": ["a.py", "b.py", new]}})
        args = ("--fix-id", fix_id, "--tasks-file", str(patch_path))
        with patch.object(batch_fix, "_save_session", side_effect=OSError("interrupted before committing scope")):
            self.cli(batch_fix, "fix", "stage-docs", *args, exit_code=1)
        self.assertEqual(json.loads(baseline_path.read_bytes())["syntheticBaseline"], {new: None})
        self.assertEqual(batch_fix.read_batch_fix(self.base, fix_id), before)
        self.assertNotIn(new, json.loads(session_path.read_bytes()).get("syntheticBaselinePaths", []))
        self.cli(batch_fix, "fix", "stage-docs", *args)
        session = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertIn(new, session["sourceBaseline"])
        self.assertIsNone(session["sourceBaseline"][new])
        self.assertNotIn(new, self.assert_incremental_snapshot(session))
        (self.repo / new).write_bytes(b"new file\n")
        self.assertIn(new, self.assert_incremental_snapshot(session))

    def test_legacy_and_unavailable_inventory_fallback_and_sidecar_validation(self):
        self.deliver()
        fix_id = self.begin_fix()
        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        session = batch_fix.read_batch_fix(self.base, fix_id)
        expected = repository_snapshot.capture_file_snapshot(self.repo, exclude_feature_artifacts=True)
        with (patch.object(repository_snapshot, "_index_inventory",
                           side_effect=repository_snapshot.RepositorySnapshotError("unsupported debug format")),
              patch.object(batch_fix, "capture_file_snapshot", wraps=batch_fix.capture_file_snapshot) as full):
            self.assertEqual(batch_fix.live_source_snapshot(session), expected)
            full.assert_called_once_with(self.repo, exclude_feature_artifacts=True)

        sidecar = directory / "baseline.json"
        sidecar.write_bytes(b'{"version": 1, "sourceBaseline": []}\n')
        with self.assertRaisesRegex(ValueError, "batch_fix_invalid_baseline"):
            batch_fix.read_batch_fix(self.base, fix_id)
        sidecar.unlink()
        with self.assertRaisesRegex(ValueError, "batch_fix_invalid_baseline"):
            batch_fix.active_batch_fix(self.base)
        self.assertEqual(batch_fix_status(self.base)["fixId"], fix_id)
        session.pop("baselineVersion")
        for key in batch_fix.BASELINE_METADATA:
            session.pop(key)
        atomic_write_json(directory / "session.json", session)
        with patch.object(batch_fix, "capture_file_snapshot", wraps=batch_fix.capture_file_snapshot) as full:
            self.assertEqual(batch_fix.live_source_snapshot(batch_fix.read_batch_fix(self.base, fix_id)), expected)
            full.assert_called_once_with(self.repo, exclude_feature_artifacts=True)

    def test_preview_and_active_commands_hash_only_candidates(self):
        untouched = self.repo / "untouched"
        untouched.mkdir()
        for index in range(128):
            (untouched / f"file-{index}.txt").write_bytes(b"untouched\n")
        _git(self.repo, "add", "untouched")
        _git(self.repo, "commit", "-m", "Add untouched content")
        self.deliver(compiled=True)
        outside = untouched / "file-0.txt"
        outside.write_bytes(b"dirty outside task scope\n")
        a = self.repo / "a.py"
        oracle_hash = repository_snapshot.hash_file
        with (patch.object(repository_snapshot, "hash_file", wraps=repository_snapshot.hash_file) as hashed,
              patch.object(batch_fix, "capture_file_snapshot", wraps=batch_fix.capture_file_snapshot) as full):
            self.cli(batch_fix, "fix", "preview", "--batch-id", "B001")
            full.assert_not_called()
            self.assertEqual({call.args[0].name for call in hashed.call_args_list}, {"a.py", "b.py"})
            _git(self.repo, "add", "a.py")
            hashed.reset_mock()
            failure = self.cli(batch_fix, "fix", "preview", "--batch-id", "B001", exit_code=1)
            self.assertEqual(failure["paths"], ["a.py"])
            self.assertNotIn(a, [call.args[0] for call in hashed.call_args_list])
            _git(self.repo, "reset", "HEAD", "--", "a.py")

            outside.write_bytes(b"untouched\n")
            _git(self.repo, "status", "--porcelain")  # Refresh the fixture's restored stat record.
            hashed.reset_mock()
            fix_id = self.begin_fix()
            full.assert_called_once_with(self.repo, exclude_feature_artifacts=True)
            self.assertEqual(sum(call.args[0].parent == untouched for call in hashed.call_args_list), 128)

        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        baseline_path = directory / "baseline.json"
        baseline_bytes, baseline_mtime = baseline_path.read_bytes(), baseline_path.stat().st_mtime_ns
        self.assertNotIn("sourceBaseline", json.loads((directory / "session.json").read_bytes()))
        self.assertNotIn("baselineIndexStats", json.loads((directory / "session.json").read_bytes()))
        with (patch.object(repository_snapshot, "hash_file", wraps=repository_snapshot.hash_file) as hashed,
              patch.object(batch_fix, "capture_file_snapshot", side_effect=AssertionError("Batch Fix full capture")),
              patch.object(task_runner, "capture_file_snapshot", side_effect=AssertionError("task run full capture")),
              patch.object(batch_fix, "_save_baseline", side_effect=AssertionError("sidecar rewrite"))):
            run = self.start_fix_run(fix_id)
            payload = {"tool_name": "edit_file", "session_id": "fix", "tool_use_id": "edit",
                       "tool_input": {"file_path": str(a)}}
            hashed.reset_mock()
            self.run_write_hook(frontend_route_write_guard, payload)
            hashed.assert_not_called()
            a.write_bytes(b"value = 2\n")
            for post in (payload, {"tool_name": "execute", "session_id": "fix", "cwd": str(self.repo)}):
                self.run_write_hook(verified_digest_guard, post)
            self.compile_run("fix", run, fix_id)
            self.cli(task_runner, "fix", "finish-implementation", "--fix-id", fix_id,
                     "--task-id", "T001", "--run-id", run["runId"])
            review = self.review_args(fix_id)
            with patch.object(repository_snapshot, "hash_file", oracle_hash):
                expected = repository_snapshot.capture_file_snapshot(self.repo, exclude_feature_artifacts=True)
            session = batch_fix.read_batch_fix(self.base, fix_id)
            oracle = batch_fix._review_inputs(session, directory / "staged", expected, ["a.py"])
            self.assertEqual(review[3], oracle["reviewDigest"])
            self.cli(batch_fix, "fix", "finish", "--fix-id", fix_id, *review)
            receipt = json.loads((directory / "receipt.json").read_bytes())
            self.assertEqual(receipt["sourceDigest"], oracle["sourceDigest"])
            self.assertIn(a, [call.args[0] for call in hashed.call_args_list])
            self.assertFalse(any(call.args[0].parent == untouched for call in hashed.call_args_list))
        self.assertEqual((baseline_path.read_bytes(), baseline_path.stat().st_mtime_ns), (baseline_bytes, baseline_mtime))

        # Metadata queries and active-session discovery do not open archived baselines.
        baseline_path.unlink()
        self.assertEqual(batch_fix_status(self.base)["fixId"], fix_id)
        next_fix = self.begin_fix()
        self.assertEqual(batch_fix.active_batch_fix(self.base)["fixId"], next_fix)
        with (patch.object(repository_snapshot, "hash_file", wraps=repository_snapshot.hash_file) as hashed,
              patch.object(batch_fix, "capture_file_snapshot", side_effect=AssertionError("abort full capture"))):
            self.assertEqual(self.cli(batch_fix, "fix", "abort", "--fix-id", next_fix)["status"], "aborted")
            self.assertGreater(hashed.call_count, 0)
            self.assertFalse(any(call.args[0].parent == untouched for call in hashed.call_args_list))

    def test_first_edit_has_target_only_pre_and_reconciles_a_sibling_fix(self):
        self.deliver()
        fix_id = self.begin_fix()
        self.start_fix_run(fix_id)
        target = self.repo / "a.py"
        pre = {"tool_name": "edit_file", "session_id": "fix", "tool_use_id": "first",
               "tool_input": {"file_path": target.as_uri()}}
        other = self.repo / "b.py"
        with patch.object(batch_fix, "capture_file_snapshot", side_effect=AssertionError("full PreToolUse scan")):
            self.run_write_hook(frontend_route_write_guard, pre, feature="sibling")
            self.run_write_hook(frontend_route_write_guard, {
                "tool_name": "edit_file", "tool_use_id": "second", "tool_input": {"path": str(other)},
            }, feature="sibling", thread="new-chat")
        saved = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(saved["pendingWrites"], ["a.py", "b.py"])
        self.assertEqual(saved["pendingWriteCalls"], {"first": ["a.py"], "second": ["b.py"]})
        self.assertEqual(saved["lastWrites"], {})

        post = {"toolName": "Edit", "sessionId": "new-chat", "toolUseId": "first",
                "cwd": str(self.repo), "input": {"targetPath": "a.py"}}
        target.write_bytes(b"value = 2\n")
        other.write_bytes(b"value = 3\n")
        for payload in (dict(post, toolUseId="wrong"), dict(post, toolName="execute"),
                        {key: val for key, val in post.items() if key != "toolUseId"}):
            with self.subTest(payload=payload):
                self.run_write_hook(verified_digest_guard, payload, feature="sibling")
                self.assertEqual(batch_fix.read_batch_fix(self.base, fix_id), saved)
        self.run_write_hook(verified_digest_guard, post, feature="sibling")
        reconciled = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(reconciled["status"], "active")
        self.assertEqual(reconciled["pendingWrites"], ["b.py"])
        self.assertEqual(reconciled["pendingWriteCalls"], {"second": ["b.py"]})
        self.assertEqual(reconciled["lastWrites"], {"a.py": batch_fix._sha(target)})
        self.run_write_hook(verified_digest_guard, {"toolName": "Edit", "toolUseId": "second"},
                            feature="sibling", thread="")
        reconciled = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(reconciled["pendingWrites"], [])
        self.assertNotIn("pendingWriteCalls", reconciled)
        self.assertEqual(reconciled["lastWrites"], {"a.py": batch_fix._sha(target), "b.py": batch_fix._sha(other)})

    def test_patch_registers_all_targets_or_none_and_matches_deleted_paths(self):
        self.deliver_with_directory_scope()
        fix_id = self.begin_fix()
        self.start_fix_run(fix_id)
        old, deleted = self.repo / "src/clean.py", self.repo / "src/exact.txt"
        moved, added = self.repo / "src/移动 #.py", self.repo / "src/新增.py"
        patch_text = "\r\n".join(("*** Begin Patch", "*** Update File: clean.py",
                                   f"*** Move to: {moved.as_uri()}", "*** Delete File: exact.txt",
                                   "*** Add File: 新增.py", "*** End Patch"))
        pre = {"tool_name": "apply_patch", "tool_use_id": "patch", "cwd": str(old.parent),
               "tool_input": {"patch": patch_text}}
        invalid = {**pre, "tool_input": {"patch": patch_text + "\n*** Delete File: ../existing.txt"}}
        result = self.run_write_hook(frontend_route_write_guard, invalid, exit_code=2)
        self.assertIn("batch_fix_task_path_out_of_scope", result)
        self.assertFalse(batch_fix.read_batch_fix(self.base, fix_id).get("pendingWrites"))
        self.run_write_hook(frontend_route_write_guard, pre)
        pending = sorted(path.relative_to(self.repo).as_posix() for path in (old, moved, deleted, added))
        self.assertEqual(batch_fix.read_batch_fix(self.base, fix_id)["pendingWrites"], pending)
        result = self.run_write_hook(frontend_route_write_guard, dict(pre, tool_use_id="overlap"),
                                     thread="new-chat", exit_code=2)
        self.assertIn("batch_fix_source_write_pending", result)

        old.rename(moved)
        deleted.unlink()
        added.write_bytes(b"new = True\n")
        # The call ID still identifies the pre-authorized paths if Post has no patch body.
        self.run_write_hook(verified_digest_guard, {"toolName": "apply_patch", "toolUseId": "patch"},
                            feature="sibling", thread="new-chat")
        session = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(session["pendingWrites"], [])
        self.assertEqual(session["lastWrites"], {name: batch_fix._sha(self.repo / name) for name in pending})

        # Legacy payloads reconcile through the shared path parser, including for deletions.
        legacy_patch = f"*** Delete File: {moved.as_uri()}"
        self.run_write_hook(frontend_route_write_guard, {"tool_name": "apply_patch", "input": legacy_patch})
        moved.unlink()
        saved = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(saved["pendingWrites"], [moved.relative_to(self.repo).as_posix()])
        shell = {"tool_name": "execute", "cwd": str(self.repo), "tool_input": {"command": "git status"}}
        unknown = {"tool_name": "apply_patch", "tool_use_id": "unknown", "input": legacy_patch}
        for payload in (shell, unknown):
            self.run_write_hook(verified_digest_guard, payload, thread="new-chat")
            self.assertEqual(batch_fix.read_batch_fix(self.base, fix_id), saved)
        self.run_write_hook(verified_digest_guard, {"tool_input": {"patch": legacy_patch}}, thread="")
        session = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(session["pendingWrites"], [])
        self.assertIsNone(session["lastWrites"][moved.relative_to(self.repo).as_posix()])

    def test_conflicted_abort_keeps_worktree_index_and_retries_after_interruption(self):
        self.deliver_with_directory_scope()
        self.dirty_directory_siblings()
        fix_id = self.begin_fix(thread="old-chat")
        run = self.start_fix_run(fix_id)
        abort_args = ("--fix-id", fix_id, "--keep-worktree")
        failure = self.cli(batch_fix, "fix", "abort", *abort_args, exit_code=1)
        self.assertEqual(failure["error"], "batch_fix_keep_worktree_requires_conflict")
        target = self.repo / "src/a.py"
        target.write_bytes(b"unattributed edit\n")
        with self.assertRaisesRegex(batch_fix.BatchFixError, "batch_fix_unattributed_source"):
            invalidate_if_stale(self.workspace, "alpha")
        session = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(session["status"], "conflict")

        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        journal = directory / "journal.json"
        journal.write_text("{}", encoding="utf-8")
        failure = self.cli(batch_fix, "new-chat", "abort", *abort_args, exit_code=1)
        self.assertEqual(failure["error"], "batch_fix_publication_requires_resume")
        journal.unlink()
        batch_fix._save_session(self.base, dict(session, status="publishing"))
        failure = self.cli(batch_fix, "new-chat", "abort", *abort_args, exit_code=1)
        self.assertEqual(failure["error"], "batch_fix_publication_requires_resume")
        batch_fix._save_session(self.base, session)

        (self.repo / "existing.txt").write_bytes(b"out of scope, now staged\n")
        _git(self.repo, "add", "existing.txt")
        self.assertNotEqual(batch_fix._identity(self.repo), session["git"])
        command = f'python -X utf8 "{batch_fix.ROOT.as_posix()}/hooks/batch_fix.py" abort {" ".join(abort_args)}'
        self.run_write_hook(code_execution_guard, {
            "tool_name": "execute", "cwd": str(self.repo), "tool_input": {"command": command},
        }, thread="new-chat")

        run_path = self.base / ".task-runs/T001" / (run["runId"] + ".json")
        other_run = self.base / ".task-runs/T002/unrelated.json"
        atomic_write_json(other_run, {"status": "started", "taskId": "T002", "runId": "unrelated"})
        retained = (self.repo / ".git/index", directory / "backup/src/a.py", directory / "staged/design.md", other_run)
        before = {path: path.read_bytes() for path in retained}
        source = batch_fix.capture_file_snapshot(self.repo, exclude_feature_artifacts=True)
        save = batch_fix._save_session

        def interrupt_after_run_abort(base, value):
            if value["status"] == "aborted":
                raise OSError("interrupted before final session write")
            save(base, value)

        with (patch.object(batch_fix, "_identity", side_effect=AssertionError("Git called during keep-worktree")),
              patch.object(batch_fix, "capture_file_snapshot", side_effect=AssertionError("source read during keep-worktree"))):
            with patch.object(batch_fix, "_save_session", side_effect=interrupt_after_run_abort):
                failure = self.cli(batch_fix, "new-chat", "abort", *abort_args, exit_code=1)
            self.assertEqual(failure["error"], "interrupted before final session write")
            self.assertEqual(json.loads(run_path.read_text(encoding="utf-8"))["status"], "aborted")
            interrupted = batch_fix.read_batch_fix(self.base, fix_id)
            self.assertEqual((interrupted["status"], interrupted["abortMode"]), ("aborting", "keep_worktree"))
            failure = self.cli(batch_fix, "", "abort", "--fix-id", fix_id, exit_code=1)
            self.assertEqual(failure["error"], "batch_fix_abort_mode_mismatch")
            result = self.cli(batch_fix, "", "abort", *abort_args)
            self.assertEqual(result, self.cli(batch_fix, "new-chat", "abort", *abort_args))
        self.assertEqual((result["status"], result["abortMode"], result["conflict"]),
                         ("aborted", "keep_worktree", session["conflict"]))
        self.assertIsNone(batch_fix.active_batch_fix(self.base))
        self.assertEqual(before, {path: path.read_bytes() for path in retained})
        self.assertEqual(source, batch_fix.capture_file_snapshot(self.repo, exclude_feature_artifacts=True))

    def test_conflicted_fix_blocks_changes_until_new_conversation_resumes_after_revert(self):
        self.deliver(compiled=True)
        fix_id = self.begin_fix(thread="old-chat")
        run = self.start_fix_run(fix_id, thread="old-chat")
        self.prepare_compile("old-chat", run, fix_id)
        binding = ("--fix-id", fix_id)
        target = self.repo / "a.py"
        prior = target.read_bytes()
        target.write_bytes(b"unattributed edit\n")
        compile_call = {"tool_name": "execute", "cwd": str(self.repo), "tool_input": {"command": "mvn compile"}}
        output = self.run_write_hook(verified_digest_guard, compile_call, thread="new-chat", exit_code=2)
        self.assertIn("batch_fix_unattributed_source", output)
        state = self.cli(batch_fix, "new-chat", "status")["batchFix"]
        self.assertEqual((state["fixId"], state["status"]), (fix_id, "conflict"))
        write = {"tool_name": "Edit", "tool_input": {"path": str(target)}}
        output = self.run_write_hook(frontend_route_write_guard, write, thread="new-chat", exit_code=2)
        self.assertIn("batch_fix_source_write_unowned", output)
        design = batch_fix.batch_fix_dir(self.base, fix_id) / "staged/design.md"
        doc_write = {"tool_name": "Edit", "tool_input": {"path": str(design)}}
        output = self.run_write_hook(runtime_artifact_guard, doc_write, thread="", exit_code=2)
        self.assertIn("RUNTIME_ARTIFACT_OWNED", output)
        output = self.run_write_hook(code_execution_guard, compile_call, thread="new-chat", exit_code=2)
        self.assertIn("BATCH_FIX_COMMAND_NOT_AUTHORIZED", output)
        for command in ("review", "stage-docs"):
            failure = self.cli(batch_fix, "new-chat", command, *binding, exit_code=1)
            self.assertEqual(failure["error"], "batch_fix_session_not_active")
        failure = self.cli(batch_fix, "new-chat", "finish", *binding, "--review-summary", "Blocked", exit_code=1)
        self.assertEqual(failure["error"], "batch_fix_session_not_finishable")
        failure = self.cli(batch_fix, "new-chat", "resume", *binding, exit_code=1)
        self.assertEqual(failure["error"], "batch_fix_unattributed_source")

        target.write_bytes(prior)
        self.assertEqual(self.cli(batch_fix, "", "resume", *binding)["status"], "active")
        self.run_write_hook(runtime_artifact_guard, doc_write, thread="new-chat")
        self.run_write_hook(code_execution_guard, compile_call, thread="new-chat")

    def test_single_file_repair_preserves_history_and_hands_off_next_batch(self):
        self.deliver(more=True)
        before = (self.base / "plan.json").read_bytes()
        batch_before = (self.base / "plans/B001/plan.json").read_bytes()
        old = read_code_dialogues(self.base)["batches"]["B001"]
        evidence_before = stream_path(self.base).read_bytes()
        fix_id = self.begin_fix()
        locked = self.cli(task_runner, "next", "next-code-batch", exit_code=1)
        self.assertEqual(locked["error"], "batch_fix_paused")
        self.implement_fix(fix_id)
        self.assertEqual((self.base / "plan.json").read_bytes(), before)
        self.assertEqual((self.base / "plans/B001/plan.json").read_bytes(), batch_before)
        self.assertEqual(stream_path(self.base).read_bytes(), evidence_before)
        published = self.publish(fix_id)
        self.assertEqual(published["status"], "completed")
        self.assertIn("B002", published["impact"]["affectedBatchIds"])
        records = read_records(stream_path(self.base))
        self.assertEqual(records[-1]["changedFiles"], ["a.py", "b.py"])
        self.assertEqual(records[-1]["priorEvidenceId"], old["implementationEvidenceIds"]["T001"])
        ledger = read_code_dialogues(self.base)
        self.assertEqual(ledger["batches"]["B001"]["receiptId"], old["receiptId"])
        self.assertEqual(ledger["batches"]["B001"]["reviewSummary"], old["reviewSummary"])
        self.assertEqual(ledger["batches"]["B001"]["fixHistory"], [fix_id])
        self.assertEqual(self.cli(task_runner, "next", "next-code-batch")["batchId"], "B002")

    def test_repair_earlier_task_keeps_later_delivered_writes(self):
        self.deliver(more=True)
        shared = self.repo / "a.py"
        earlier = shared.read_text()
        later = earlier + "later = True\n"
        with patch.object(task_runner, "_code_dialogue_checkpoint"):
            self.cli(task_runner, "next", "next-code-batch")
            run = self.cli(task_runner, "next", "start", "--task-id", "T002", "--code-workspace", str(self.repo))
            shared.write_text(later)
            (self.repo / "next.py").write_text("value = 3\n")
            result = self.cli(task_runner, "next", "finish-implementation", "--task-id", "T002",
                              "--run-id", run["runId"], "--code-workspace", str(self.repo))
            self.cli(task_runner, "next", "finish-code-batch", "--batch-id", "B002", "--review-summary", "Reviewed")
        self.set_checkpoint("code_done")

        args = ("--batch-id", "B001", "--task-id", "T001")
        attribution = self.cli(batch_fix, "fix", "preview", *args)["sourceAttribution"]["a.py"]
        self.assertEqual((attribution["batchId"], attribution["taskId"], attribution["evidenceId"]),
                         ("B002", "T002", result["implementationEvidenceId"]))
        shared.write_text(earlier)
        dirty = self.cli(batch_fix, "fix", "begin", *args, exit_code=1)
        self.assertEqual((dirty["error"], dirty["paths"]), ("batch_fix_unattributed_dirty_target", ["a.py"]))
        shared.write_text(later)

        fix_id = self.cli(batch_fix, "fix", "begin", *args)["fixId"]
        self.implement_fix(fix_id)
        self.cli(batch_fix, "fix", "abort", "--fix-id", fix_id)
        self.assertEqual(shared.read_text(), later)

        fix_id = self.cli(batch_fix, "fix", "begin", *args)["fixId"]
        run = self.start_fix_run(fix_id)
        shared.write_text(later + "fixed = True\n")
        self.cli(task_runner, "fix", "finish-implementation", "--fix-id", fix_id,
                 "--task-id", "T001", "--run-id", run["runId"])
        self.assertEqual(self.publish(fix_id)["status"], "completed")
        self.assertEqual(shared.read_text(), later + "fixed = True\n")
        self.assertEqual(check_code_done(self.base), [])
        newer = self.cli(batch_fix, "fix", "preview", "--batch-id", "B002")["sourceAttribution"]["a.py"]
        self.assertEqual((newer["batchId"], newer["taskId"]), ("B001", "T001"))

    def test_cumulative_delivered_write_replaces_older_attribution(self):
        self.deliver(more=True)
        shared = self.repo / "a.py"
        earlier = shared.read_bytes()
        task = ("--task-id", "T002", "--code-workspace", str(self.repo))
        with patch.object(task_runner, "_code_dialogue_checkpoint"):
            self.cli(task_runner, "next", "next-code-batch")
            aborted = self.cli(task_runner, "next", "start", *task)
            shared.write_text("cumulative = True\n", encoding="utf-8")
            self.cli(task_runner, "next", "abort", *task, "--run-id", aborted["runId"],
                     "--force-with-changes", "--abort-why", "Keep the shared change for the next run")
            run = self.cli(task_runner, "next", "start", *task)
            (self.repo / "next.py").write_text("value = 3\n", encoding="utf-8")
            result = self.cli(task_runner, "next", "finish-implementation", *task, "--run-id", run["runId"])
            self.cli(task_runner, "next", "finish-code-batch", "--batch-id", "B002", "--review-summary", "Reviewed")
        self.set_checkpoint("code_done")

        state = json.loads((self.base / ".task-runs/T002" / (run["runId"] + ".json")).read_text())
        self.assertIn("a.py", result["changedFiles"])
        self.assertEqual(state["snapshot"]["a.py"], state["finalSnapshot"]["a.py"])
        args = ("--batch-id", "B001", "--task-id", "T001")
        for command in ("preview", "begin"):
            view = self.cli(batch_fix, "fix", command, *args)
            self.assertEqual(view["sourceAttribution"]["a.py"], {
                "batchId": "B002", "taskId": "T002", "evidenceId": result["implementationEvidenceId"],
                "sha256": state["finalSnapshot"]["a.py"],
            })
        self.cli(batch_fix, "fix", "abort", "--fix-id", view["fixId"])
        shared.write_bytes(earlier)
        for command in ("preview", "begin"):
            failure = self.cli(batch_fix, "fix", command, *args, exit_code=1)
            self.assertEqual((failure["error"], failure["paths"]), ("batch_fix_unattributed_dirty_target", ["a.py"]))

    def test_active_fix_handoff_syncs_contract_and_publishes_compiled_repair(self):
        self.deliver(compiled=True)
        fix_id = self.begin_fix(thread="old-chat")
        binding = ("--fix-id", fix_id)
        state = self.cli(batch_fix, "", "status")["batchFix"]
        self.assertEqual((state["fixId"], state["status"]), (fix_id, "active"))
        busy = self.cli(batch_fix, "new-chat", "begin", "--batch-id", "B001", exit_code=1)
        self.assertEqual((busy["error"], busy["fixId"]), ("batch_fix_checkout_busy", fix_id))
        staged = batch_fix.batch_fix_dir(self.base, fix_id) / "staged"
        design = staged / "design.md"
        spec = staged / "specs/cap/spec.md"
        self.run_write_hook(runtime_artifact_guard, {
            "tool_name": "apply_patch", "tool_input": {"patch": f"*** Update File: {design}\n*** Update File: {spec}"},
        }, thread="new-chat")
        design.write_text(design.read_text() + "\nA safer default.\n")
        spec.write_text(spec.read_text() + "\nExisting values are preserved.\n")
        patch_path = self.workspace.parent / "candidate.json"
        atomic_write_json(patch_path, {"T001": {"goal": "preserve existing values"}})
        original = read_code_dialogues(self.base)["digest"]
        self.cli(batch_fix, "new-chat", "stage-docs", *binding, "--tasks-file", str(patch_path))
        context = io.StringIO()
        with patch.dict(os.environ, {**self.env, "SESSION_ID": ""}), redirect_stdout(context):
            self.assertEqual(code_task_context.main([*binding, "--task-id", "T001"]), 0, context.getvalue())
        self.assertIn("preserve existing values", context.getvalue())
        self.assertNotIn("lastSyncedByFixId", json.loads((self.base / ".design-contract.lock.json").read_text()))
        run = self.start_fix_run(fix_id, thread="new-chat")
        target = self.repo / "a.py"
        edit = {"tool_name": "Edit", "tool_use_id": "source-change", "tool_input": {"path": str(target)}}
        self.run_write_hook(frontend_route_write_guard, edit, thread="new-chat")
        target.write_text("value = 2\n", encoding="utf-8")
        self.run_write_hook(verified_digest_guard, edit, thread="")
        saved = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(saved["pendingWrites"], [])
        self.assertEqual(saved["lastWrites"], {"a.py": batch_fix._sha(target)})
        self.assertEqual(saved["threadId"], "old-chat")

        compile_call = {"tool_name": "execute", "cwd": str(self.repo), "tool_input": {"command": "mvn compile"}}
        output = self.run_write_hook(code_execution_guard, compile_call, thread="new-chat", exit_code=2)
        self.assertIn("BATCH_FIX_COMPILE_NOT_PREPARED", output)
        attempt = self.prepare_compile("new-chat", run, fix_id)
        self.run_write_hook(code_execution_guard, compile_call, thread="")
        recorded = self.record_compile("", run, attempt, fix_id)
        self.assertTrue(recorded["passed"])
        self.cli(task_runner, "new-chat", "finish-implementation", *binding,
                 "--task-id", "T001", "--run-id", run["runId"])
        review = self.cli(batch_fix, "", "review", *binding)
        from hooks.state_checkpoint import check_stage_outputs
        with patch("hooks.state_checkpoint.check_stage_outputs", wraps=check_stage_outputs) as gate:
            result = self.cli(batch_fix, "new-chat", "finish", *binding, "--review-status", "passed",
                              "--review-digest", review["reviewDigest"], "--review-summary", "Verified repair")
            gate.assert_called_once_with(self.workspace, "alpha", "autodev-code")
        self.assertEqual(result["status"], "completed")
        lock = json.loads((self.base / ".design-contract.lock.json").read_text())
        self.assertEqual((lock["version"], lock["lockOwner"], lock["lastSyncedByFixId"]), (1, "dev.design", fix_id))
        self.assertIn("safer default", (self.base / "design.md").read_text())
        self.assertIn("Existing values", (self.base / "specs/cap/spec.md").read_text())
        plan = load_plan_bundle(self.base)
        self.assertEqual(plan.tasks[0]["goal"], "preserve existing values")
        self.assertNotEqual(plan.root["taskSetDigest"], original)
        self.assertEqual(plan.root["taskSetDigest"], read_code_dialogues(self.base)["digest"])
        self.assertEqual(check_code_done(self.base), [])

    def test_superseded_code_dialogue_can_run_only_fix_bound_commands(self):
        thread = "superseded-chat"
        with patch.object(task_runner, "_code_dialogue_checkpoint"):
            self.cli(task_runner, thread, "next-code-batch")
        self.deliver(compiled=True)
        self.assertIn(thread, read_code_dialogues(self.base)["batches"]["B001"]["previousThreadIds"])
        batch_fix_script = batch_fix.ROOT / "hooks/batch_fix.py"
        runner_script = batch_fix.ROOT / "hooks/task_runner.py"

        def shell(command, *, exit_code=0):
            return self.run_write_hook(code_execution_guard, {
                "tool_name": "execute", "cwd": str(self.repo), "tool_input": {"command": command},
            }, thread=thread, exit_code=exit_code)

        status = f'python3 -B -X utf8 "{batch_fix_script}" status'
        shell(status)
        fix_id = self.begin_fix(thread="old-chat")
        run = self.start_fix_run(fix_id, thread="old-chat")
        self.prepare_compile("old-chat", run, fix_id)
        shell(f'python3 "{runner_script}" inspect --fix-id="{fix_id}" --task-id T001')
        shell("mvn compile")
        ordinary = (
            f'python3 "{runner_script}" next-code-batch',
            f'python3 "{runner_script}" inspect --task-id T001',
            f'python3 "{runner_script}" prepare-compile -- mvn compile --fix-id {fix_id}',
            f'python3 "{runner_script}" prepare-compile mvn compile --fix-id {fix_id}',
            f'{status} && git status',
        )
        for command in ordinary:
            with self.subTest(command=command):
                self.assertIn("CODE_DIALOGUE_SUPERSEDED", shell(command, exit_code=2))

    def test_stage_docs_can_add_missing_and_clean_existing_expected_files(self):
        self.deliver()
        fix_id = self.begin_fix()
        patch_path = self.workspace.parent / "paths.json"
        expected = ["a.py", "b.py", "./new.py", "existing.txt"]
        normalized = ["a.py", "b.py", "existing.txt", "new.py"]
        atomic_write_json(patch_path, {"T001": {"expectedFiles": expected}})
        staged = self.cli(batch_fix, "fix", "stage-docs", "--fix-id", fix_id, "--tasks-file", str(patch_path))
        self.assertEqual(staged["taskPaths"]["T001"], normalized)
        session = batch_fix.read_batch_fix(self.base, fix_id)
        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        self.assertIn("new.py", session["sourceBaseline"])
        self.assertIsNone(session["sourceBaseline"]["new.py"])
        self.assertEqual((directory / "backup/existing.txt").read_bytes(), (self.repo / "existing.txt").read_bytes())
        self.assertEqual(load_plan_bundle(self.base).tasks[0]["expectedFiles"], ["a.py", "b.py"])

        run = self.start_fix_run(fix_id)
        for name, content in (("new.py", "value = 3\n"), ("existing.txt", "updated\n")):
            target = self.repo / name
            self.assertTrue(batch_fix.check_fix_source_write(self.base, target, "fix"))
            target.write_text(content, encoding="utf-8")
            invalidate_if_stale(self.workspace, "alpha", payload={
                "tool_name": "write_file", "session_id": "fix", "tool_input": {"path": str(target)},
            })
        result = self.cli(task_runner, "fix", "finish-implementation", "--fix-id", fix_id,
                          "--task-id", "T001", "--run-id", run["runId"])
        self.assertEqual(result["fixChangedFiles"], ["existing.txt", "new.py"])
        self.assertEqual(self.publish(fix_id)["status"], "completed")
        self.assertEqual(load_plan_bundle(self.base).tasks[0]["expectedFiles"], expected)
        self.assertEqual(read_records(stream_path(self.base))[-1]["changedFiles"], normalized)
        self.assertEqual(check_code_done(self.base), [])

    def test_stage_docs_rejects_unsafe_dirty_and_git_staged_scope_expansion(self):
        self.deliver()
        (self.repo / "unowned.py").write_text("untracked = True\n", encoding="utf-8")
        (self.repo / "staged.py").write_text("staged = True\n", encoding="utf-8")
        _git(self.repo, "add", "staged.py")
        tracked = self.repo / "existing.txt"
        original = tracked.read_bytes()
        tracked.write_text("index-only change\n", encoding="utf-8")
        _git(self.repo, "add", "existing.txt")
        tracked.write_bytes(original)
        fix_id = self.begin_fix()
        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        before = (directory / "staged/plans/B001/plan.json").read_bytes()
        patch_path = self.workspace.parent / "paths.json"
        for name, error in (
            ("unowned.py", "batch_fix_unattributed_dirty_target"),
            ("staged.py", "batch_fix_unattributed_dirty_target"),
            ("existing.txt", "batch_fix_unattributed_dirty_target"),
            (".git/config", "batch_fix_unsafe_path"),
        ):
            with self.subTest(name=name):
                atomic_write_json(patch_path, {"T001": {"expectedFiles": ["a.py", "b.py", name]}})
                failure = self.cli(batch_fix, "fix", "stage-docs", "--fix-id", fix_id,
                                   "--tasks-file", str(patch_path), exit_code=1)
                self.assertEqual(failure["error"], error)
                self.assertEqual((directory / "staged/plans/B001/plan.json").read_bytes(), before)
                self.assertEqual(batch_fix.read_batch_fix(self.base, fix_id)["taskPaths"]["T001"], ["a.py", "b.py"])
        self.assertEqual((self.repo / "unowned.py").read_text(), "untracked = True\n")
        self.assertEqual((self.repo / "staged.py").read_text(), "staged = True\n")

    def test_directory_only_dirty_siblings_are_blocked_lazily_and_preserved(self):
        self.deliver_with_directory_scope()
        blocked = self.dirty_directory_siblings()
        exact = self.repo / "src/exact.txt"
        exact.write_text("external\n", encoding="utf-8")
        for command in ("preview", "begin"):
            failure = self.cli(batch_fix, "fix", command, "--batch-id", "B001", exit_code=1)
            self.assertEqual((failure["error"], failure["paths"]),
                             ("batch_fix_unattributed_dirty_target", ["src/exact.txt"]))
        exact.write_text("original\n", encoding="utf-8")
        preview = self.cli(batch_fix, "fix", "preview", "--batch-id", "B001")
        self.assertEqual(preview["blockedDirtyPaths"], blocked)
        self.assertEqual(set(preview["sourceAttribution"]), {"src/a.py", "src/b.py"})
        index_and_head = batch_fix._identity(self.repo)

        for action in ("abort", "finish"):
            with self.subTest(action=action):
                begun = self.cli(batch_fix, "fix", "begin", "--batch-id", "B001")
                fix_id = begun["fixId"]
                backup = batch_fix.batch_fix_dir(self.base, fix_id) / "backup"
                self.assertEqual(begun["blockedDirtyPaths"], blocked)
                self.assertEqual(begun["taskPaths"]["T001"], ["src", "src/a.py", "src/b.py", "src/exact.txt"])
                self.assertEqual((backup / "src/exact.txt").read_bytes(), exact.read_bytes())
                self.assertFalse((backup / "src/clean.py").exists())
                run = self.start_fix_run(fix_id)
                for path in blocked:
                    with self.assertRaises(batch_fix.BatchFixError) as caught:
                        batch_fix.check_fix_source_write(self.base, self.repo / path, "fix")
                    self.assertEqual((str(caught.exception), caught.exception.details["paths"]),
                                     ("batch_fix_unattributed_dirty_target", [path]))
                    self.assertFalse((backup / path).exists())
                session = batch_fix.read_batch_fix(self.base, fix_id)
                self.assertFalse(session.get("pendingWrites"))
                self.assertEqual(batch_fix.check_source(session)[1], [])

                clean = self.repo / "src/clean.py"
                self.assertTrue(batch_fix.check_fix_source_write(self.base, clean, "fix"))
                self.assertEqual((backup / "src/clean.py").read_bytes(), b"original\n")
                clean.write_text("fixed = True\n", encoding="utf-8")
                invalidate_if_stale(self.workspace, "alpha", payload={
                    "tool_name": "edit_file", "session_id": "fix", "tool_input": {"path": str(clean)},
                })
                if action == "abort":
                    result = self.cli(batch_fix, "fix", "abort", "--fix-id", fix_id)
                    self.assertEqual((result["status"], clean.read_bytes()), ("aborted", b"original\n"))
                else:
                    implemented = self.cli(task_runner, "fix", "finish-implementation", "--fix-id", fix_id,
                                           "--task-id", "T001", "--run-id", run["runId"])
                    self.assertEqual(implemented["fixChangedFiles"], ["src/clean.py"])
                    result = self.publish(fix_id)
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(result["impact"]["changedPaths"], ["src/clean.py"])
                self.assertEqual(result["blockedDirtyPaths"], blocked)
                self.assertEqual(batch_fix._identity(self.repo), index_and_head)
                self.assertEqual((self.repo / "src/staged.txt").read_bytes(), b"original\n")
                self.assertEqual((self.repo / "src/unowned.py").read_bytes(), b"untracked = True\n")

    def test_stage_docs_checks_explicit_additions_inside_existing_directory_scope(self):
        self.deliver_with_directory_scope()
        blocked = self.dirty_directory_siblings()
        fix_id = self.begin_fix()
        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        staged_plan = directory / "staged/plans/B001/plan.json"
        session_path = directory / "session.json"
        original_plan, original_session = staged_plan.read_bytes(), session_path.read_bytes()
        patch_path = self.workspace.parent / "paths.json"
        expected = ["src/a.py", "src/b.py", "src/promote.py"]
        args = ("--fix-id", fix_id, "--tasks-file", str(patch_path))
        for path in blocked:
            with self.subTest(path=path):
                atomic_write_json(patch_path, {"T001": {"expectedFiles": expected + [path]}})
                failure = self.cli(batch_fix, "fix", "stage-docs", *args, exit_code=1)
                self.assertEqual((failure["error"], failure["paths"]),
                                 ("batch_fix_unattributed_dirty_target", [path]))
                self.assertEqual((staged_plan.read_bytes(), session_path.read_bytes()), (original_plan, original_session))
                self.assertFalse((directory / "backup/src/promote.py").exists())
                self.assertFalse((directory / "backup" / path).exists())

        run = self.start_fix_run(fix_id)
        target = self.repo / "src/clean.py"
        self.assertTrue(batch_fix.check_fix_source_write(self.base, target, "fix"))
        target.write_text("confirmed = True\n", encoding="utf-8")
        invalidate_if_stale(self.workspace, "alpha", payload={
            "tool_name": "edit_file", "session_id": "fix", "tool_input": {"path": str(target)},
        })
        self.cli(task_runner, "fix", "abort", "--fix-id", fix_id, "--task-id", "T001", "--run-id", run["runId"],
                 "--force-with-changes", "--abort-why", "Update the expected file list")
        session = json.loads(session_path.read_bytes())
        del session["taskOwnedPaths"]
        atomic_write_json(session_path, session)
        expected += ["src/clean.py", "./src/new.py"]
        atomic_write_json(patch_path, {"T001": {"expectedFiles": expected}})
        staged = self.cli(batch_fix, "fix", "stage-docs", *args)
        saved = batch_fix.read_batch_fix(self.base, fix_id)
        self.assertEqual(saved["taskOwnedPaths"]["T001"],
                         ["src/a.py", "src/b.py", "src/clean.py", "src/new.py", "src/promote.py"])
        self.assertIn("src/new.py", saved["sourceBaseline"])
        self.assertIsNone(saved["sourceBaseline"]["src/new.py"])
        self.assertEqual((directory / "backup/src/promote.py").read_bytes(), b"original\n")
        self.assertEqual(staged["sourceAttribution"], session["sourceAttribution"])
        self.assertEqual(staged["blockedDirtyPaths"], blocked)

    def test_unhooked_directory_writes_cannot_be_claimed_by_task_runner(self):
        self.deliver_with_directory_scope()
        self.dirty_directory_siblings()
        fix_id = self.begin_fix()
        run = self.start_fix_run(fix_id)
        args = ("--fix-id", fix_id, "--task-id", "T001", "--run-id", run["runId"])
        for path, error in (("src/clean.py", "batch_fix_source_backup_unavailable"),
                            ("src/unowned.py", "batch_fix_unattributed_dirty_target")):
            with self.subTest(path=path):
                target = self.repo / path
                original = target.read_bytes()
                target.write_text("external change\n", encoding="utf-8")
                try:
                    failure = self.cli(task_runner, "fix", "finish-implementation", *args, exit_code=1)
                    self.assertEqual(failure["error"], error)
                    session = batch_fix.read_batch_fix(self.base, fix_id)
                    with self.assertRaisesRegex(batch_fix.BatchFixError, error) as caught:
                        batch_fix.record_run_changes(session, "T001", [path])
                    self.assertEqual(caught.exception.details["paths"], [path])
                    self.assertEqual(batch_fix.read_batch_fix(self.base, fix_id)["lastWrites"], {})
                    if path == "src/unowned.py":
                        with self.assertRaisesRegex(batch_fix.BatchFixError, "batch_fix_unattributed_source"):
                            invalidate_if_stale(self.workspace, "alpha")
                        failure = self.cli(batch_fix, "fix", "abort", "--fix-id", fix_id, exit_code=1)
                        self.assertEqual((failure["error"], failure["paths"]), ("batch_fix_abort_source_conflict", [path]))
                finally:
                    target.write_bytes(original)
        self.assertEqual(self.cli(batch_fix, "fix", "abort", "--fix-id", fix_id)["status"], "aborted")

    def test_review_rejects_blocked_sibling_in_draft_or_fix_delta(self):
        self.deliver_with_directory_scope()
        self.dirty_directory_siblings()
        fix_id = self.begin_fix()
        run = self.start_fix_run(fix_id)
        (self.repo / "src/a.py").write_text("fixed = True\n", encoding="utf-8")
        self.cli(task_runner, "fix", "finish-implementation", "--fix-id", fix_id,
                 "--task-id", "T001", "--run-id", run["runId"])
        staged = batch_fix.batch_fix_dir(self.base, fix_id) / "staged"
        blocked = "src/unowned.py"
        draft = deepcopy(read_records(stream_path(staged))[-1])
        draft["changedFiles"].append(blocked)
        saved = json.loads((self.base / ".task-runs/T001" / (run["runId"] + ".json")).read_text())
        saved["fixChangedFiles"].append(blocked)
        saved["integritySha256"] = batch_fix.task_run_integrity_sha256(saved)

        for function, result in (("read_records", [draft]), ("_read", saved)):
            with self.subTest(function=function), patch.object(batch_fix, function, return_value=result):
                failure = self.cli(batch_fix, "fix", "review", "--fix-id", fix_id, exit_code=1)
                self.assertEqual((failure["error"], failure["paths"]),
                                 ("batch_fix_unattributed_dirty_target", [blocked]))

    def test_preview_rejects_index_change_during_scope_classification(self):
        self.deliver()
        check = batch_fix._assert_scope_clean

        def stage_during_check(*args, **kwargs):
            _git(self.repo, "add", "a.py")
            return check(*args, **kwargs)

        with patch.object(batch_fix, "_assert_scope_clean", side_effect=stage_during_check):
            failure = self.cli(batch_fix, "fix", "preview", "--batch-id", "B001", exit_code=1)
        self.assertEqual(failure["error"], "batch_fix_git_drift")

    def test_sync_waits_for_repair_and_regenerated_api_artifact(self):
        self.deliver()
        api = self.base / "FEATURE_API_DETAIL.md"
        api.write_text("# Prior API\n", encoding="utf-8")
        fix_id = self.begin_fix()
        with self.assertRaisesRegex(ValueError, f"BATCH_FIX_PAUSED: {fix_id}"):
            artifact_sync.SyncSession(self.workspace, "alpha", "P001", "012345")
        self.implement_fix(fix_id)
        self.publish(fix_id)
        self.assertFalse(api.exists())
        archived = batch_fix.batch_fix_dir(self.base, fix_id) / "archive/FEATURE_API_DETAIL.md"
        self.assertEqual(archived.read_text(), "# Prior API\n")
        session = artifact_sync.SyncSession(self.workspace, "alpha", "P001", "012345")
        self.assertEqual(session.batch_fix["fixId"], fix_id)
        with self.assertRaisesRegex(ValueError, "BATCH_FIX_ARTIFACT_REGENERATION_REQUIRED"):
            session.prepare()
        self.assertFalse((self.base / "sync-status.json").exists())
        second = self.begin_fix()
        self.implement_fix(second, value=3)
        self.publish(second)
        session = artifact_sync.SyncSession(self.workspace, "alpha", "P001", "012345")
        self.assertTrue(session.batch_fix["artifactRegenerationRequired"])
        with self.assertRaisesRegex(ValueError, "BATCH_FIX_ARTIFACT_REGENERATION_REQUIRED"):
            session.prepare()
        api.write_text("# Rebuilt API\n", encoding="utf-8")
        session = artifact_sync.SyncSession(self.workspace, "alpha", "P001", "012345")
        self.assertTrue(session.prepare())

    def test_frontend_uses_fresh_route_and_staged_verification_report(self):
        _configure_frontend_without_batch_compile(self.base)
        batch = _read_batch(self.base)
        batch["tasks"][0]["expectedFiles"] = ["app.ts"]
        _write_batch(self.base, batch)
        _refresh_parallel_pipeline(self.base)
        atomic_write_json(self.base / "UI_CONTEXT.json", base_ui_context())
        target = self.repo / "app.ts"
        module = self.repo / "module"
        module.mkdir()
        (module / "共享.ts").write_bytes(b"export const shared = 0;\n")
        _git(self.repo, "add", "module")
        _git(self.repo, "commit", "-m", "Add frontend module fixture")
        with patch.object(task_runner, "_code_dialogue_checkpoint"):
            self.cli(task_runner, "delivery", "next-code-batch")
            with patch.dict(os.environ, {**self.env, "SESSION_ID": "delivery"}), redirect_stdout(io.StringIO()):
                self.assertEqual(resolve_frontend_html_route.main([
                    "--task-id", "T001", "--start-route-run", "--json",
                ]), 0)
            run = self.cli(task_runner, "delivery", "start", "--task-id", "T001", "--code-workspace", str(self.repo))
            target.write_text("export const value = 1;\n")
            with patch.dict(os.environ, {**self.env, "SESSION_ID": "delivery"}):
                first = _verify_frontend(self.workspace, self.repo, run["runId"], "app.ts")
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            self.cli(task_runner, "delivery", "finish-implementation", "--task-id", "T001",
                     "--code-workspace", str(self.repo), "--run-id", run["runId"])
            self.cli(task_runner, "delivery", "finish-code-batch", "--batch-id", "B001", "--review-summary", "Reviewed")
        self.set_checkpoint("code_done")
        fix_id = self.begin_fix(thread="old-chat")
        original_route = (self.base / "frontend-route/T001/FRONTEND_ROUTE.json").read_bytes()
        run = self.start_fix_run(fix_id, thread="new-chat")
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "batch_fix_frontend_route_blocked"):
            batch_fix.check_fix_source_write(self.base, target, "new-chat")
        with patch.dict(os.environ, {**self.env, "SESSION_ID": "new-chat"}), redirect_stdout(io.StringIO()):
            self.assertEqual(resolve_frontend_html_route.main([
                "--task-id", "T001", "--fix-id", fix_id, "--start-route-run", "--json",
            ]), 0)
            self.assertTrue(batch_fix.check_fix_source_write(self.base, target, "new-chat"))
            target.write_text("export const value = 2;\n")
            invalidate_if_stale(self.workspace, "alpha", payload={
                "tool_name": "edit_file", "session_id": "new-chat", "tool_input": {"path": str(target)},
            })
            with (patch.dict(os.environ, {"SESSION_ID": ""}),
                  patch("sys.argv", ["frontend_verification.py", "--workspace", str(self.workspace),
                                     "--feature", "alpha", "--task-id", "T001", "--run-id", run["runId"],
                                     "--code-workspace", str(self.repo), "--target", "app.ts", "--fix-id", fix_id]),
                  patch.object(frontend_verification, "capture_file_snapshot",
                               side_effect=AssertionError("frontend full capture"))):
                self.assertEqual(frontend_verification.main(), 0)
        staged = batch_fix.batch_fix_dir(self.base, fix_id) / "staged"
        report = json.loads(frontend_verification.report_path(staged, "T001", run["runId"]).read_bytes())
        full = repository_snapshot.capture_file_snapshot(self.repo)
        route = {"route": report["binding"]["route"], "htmlSourcePaths": report["binding"]["htmlSourcePaths"]}
        self.assertEqual(report["binding"], frontend_verification.binding(self.repo, route, ["app.ts"], full))
        token = batch_fix_binding.set(batch_fix.read_batch_fix(self.base, fix_id))
        try:
            projected = frontend_verification._verification_snapshot(module, self.repo)
        finally:
            batch_fix_binding.reset(token)
        self.assertEqual(projected, repository_snapshot.capture_file_snapshot(module))
        self.assertEqual((self.base / "frontend-route/T001/FRONTEND_ROUTE.json").read_bytes(), original_route)
        self.cli(task_runner, "", "finish-implementation", "--fix-id", fix_id,
                 "--task-id", "T001", "--run-id", run["runId"])
        self.publish(fix_id)
        self.assertEqual(check_code_done(self.base), [])

    def test_code_done_compiled_repair_and_second_fix_with_publish_replay(self):
        self.deliver(compiled=True)
        preview = self.cli(batch_fix, "fix", "preview", "--batch-id", "B001")
        reference = preview["compileReferences"]["T001"]
        self.assertEqual((reference["argv"], reference["executionCwd"]), (["mvn", "compile"], str(self.repo)))
        atomic_write_json(self.base / "VERIFY_DECISION.json", {"diffDigest": compute(self.workspace, "alpha")})
        first = self.begin_fix()
        self.implement_fix(first, compiled=True)
        state = batch_fix.read_batch_fix(self.base, first)
        run_id = state["implementationRuns"]["T001"]
        run = self.cli(task_runner, "fix", "resume", "--fix-id", first, "--task-id", "T001", "--run-id", run_id)
        self.compile_run("fix", run, first)
        self.cli(task_runner, "fix", "finish-implementation", "--fix-id", first, "--task-id", "T001", "--run-id", run_id)
        with patch("hooks.verified_digest_guard.execute_stage_rollback") as rollback:
            self.assertIsNone(invalidate_if_stale(self.workspace, "alpha"))
            rollback.assert_not_called()
        self.publish(first)
        self.assertFalse((self.base / "VERIFY_DECISION.json").exists())
        self.assertTrue((batch_fix.batch_fix_dir(self.base, first) / "archive/VERIFY_DECISION.json").is_file())
        second = self.begin_fix()
        self.implement_fix(second, value=3, compiled=True)
        review = self.review_args(second, summary="Verified")

        original_apply = plan_writer.apply_batch_fix_publication
        def interrupt_after_plan(*args, **kwargs):
            original_apply(*args, **kwargs)
            raise OSError("simulated publish interruption")

        with patch.object(plan_writer, "apply_batch_fix_publication", side_effect=interrupt_after_plan):
            failed = self.cli(batch_fix, "fix", "finish", "--fix-id", second,
                              *review, exit_code=1)
        self.assertEqual(failed["error"], "simulated publish interruption")
        evidence_count = len(read_records(stream_path(self.base)))
        self.cli(batch_fix, "new-chat", "resume", "--fix-id", second)
        self.assertEqual(len(read_records(stream_path(self.base))), evidence_count)
        ledger = read_code_dialogues(self.base)
        self.assertEqual(ledger["batches"]["B001"]["fixHistory"], [first, second])
        plan = load_plan_bundle(self.base)
        self.assertEqual(plan.tasks[0]["implementationRevision"], 3)
        self.assertEqual(check_batch_fix_history(self.base, plan.batches["B001"], ledger), [])
        self.assertEqual(check_code_done(self.base), [])

    def test_fix_compile_guard_accepts_normalized_path_alias_and_maven_wrapper(self):
        self.deliver(compiled=True)
        fix_id = self.begin_fix()
        run = self.start_fix_run(fix_id)
        attempt = self.prepare_compile("fix", run, fix_id)
        session = batch_fix.read_batch_fix(self.base, fix_id)
        from hooks.code_execution_guard import _repair_command_reason
        from hooks.code_shell_analysis import Analysis, Invocation

        analysis = Analysis([Invocation(
            ["mvnw.cmd", "compile"], str(self.repo) + "/.", 1, 1, "mvnw.cmd compile",
        )])
        self.assertIsNone(_repair_command_reason(analysis, session))
        self.assertEqual(attempt["argv"], ["mvn", "compile"])
        self.assertEqual(attempt["executionCwd"], str(self.repo))

    def test_compiled_repair_requires_evidence_for_final_source_after_both_tasks(self):
        batch = _read_batch(self.base)
        second = deepcopy(batch["tasks"][0])
        second.update(id="T002", deps=["T001"], expectedFiles=["c.py"])
        second["acceptanceCriteria"][0]["id"] = "AC-T002-01"
        batch["tasks"].append(second)
        batch.update(taskIds=["T001", "T002"], taskCount=2)
        root_path = self.base / "plan.json"
        root = json.loads(root_path.read_text())
        root["batches"][0]["taskIds"].append("T002")
        group = {"id": "AG001", "rationale": "Verify both changes against the final compiled source."}
        for task in batch["tasks"]:
            task["atomicGroup"] = group
        for entry in (batch, root["batches"][0]):
            entry.update(deliveryKind="atomic_group", atomicGroupId=group["id"], batchRationale=group["rationale"])
        _write_batch(self.base, batch)
        atomic_write_json(root_path, root)
        _refresh_parallel_pipeline(self.base)
        (self.repo / "pom.xml").write_text("<project/>")

        tasks = {"T001": ("a.py", "b.py"), "T002": ("c.py",)}
        with patch.object(task_runner, "_code_dialogue_checkpoint"):
            self.cli(task_runner, "delivery", "next-code-batch")
            for task_id, paths in tasks.items():
                scope = ("--task-id", task_id, "--code-workspace", str(self.repo))
                run = self.cli(task_runner, "delivery", "start", *scope)
                for name in paths:
                    (self.repo / name).write_text("value = 1\n")
                self.compile_run("delivery", run)
                self.cli(task_runner, "delivery", "finish-implementation", *scope, "--run-id", run["runId"])
            self.cli(task_runner, "delivery", "finish-code-batch", "--batch-id", "B001", "--review-summary", "Reviewed")
        self.set_checkpoint("code_done")

        fix_id = self.begin_fix()
        runs = {}
        for task_id, paths in tasks.items():
            scope = ("--fix-id", fix_id, "--task-id", task_id)
            run = self.cli(task_runner, "fix", "start", *scope)
            runs[task_id] = run["runId"]
            (self.repo / paths[0]).write_text("value = 2\n")
            missing = self.cli(task_runner, "fix", "finish-implementation", *scope, "--run-id", run["runId"], exit_code=1)
            self.assertEqual(missing["error"], "production_compile_result_missing")
            self.compile_run("fix", run, fix_id)
            self.cli(task_runner, "fix", "finish-implementation", *scope, "--run-id", run["runId"])

        stale = self.cli(batch_fix, "fix", "review", "--fix-id", fix_id, exit_code=1)
        self.assertEqual((stale["error"], stale["taskId"]), ("batch_fix_compile_stale", "T001"))
        scope = ("--fix-id", fix_id, "--task-id", "T001", "--run-id", runs["T001"])
        recheck = self.cli(task_runner, "fix", "resume", *scope)
        self.compile_run("fix", recheck, fix_id)
        self.cli(task_runner, "fix", "finish-implementation", *scope)
        self.assertEqual(self.publish(fix_id)["status"], "completed")

    def test_review_requires_pass_and_rework_invalidates_old_digest(self):
        self.deliver(compiled=True)
        fix_id = self.begin_fix()
        fix = ("--fix-id", fix_id)
        self.implement_fix(fix_id, compiled=True)

        missing = self.cli(batch_fix, "fix", "finish", *fix, "--review-summary", "Reviewed", exit_code=1)
        self.assertEqual(missing["error"], "batch_fix_review_required")
        review = self.cli(batch_fix, "fix", "review", *fix)
        old_digest = review["reviewDigest"]
        failure = self.cli(batch_fix, "fix", "finish", *fix, "--review-status", "failed", "--review-digest", old_digest,
                           "--review-summary", "One file still needs a correction", exit_code=1)
        self.assertEqual(failure["error"], "batch_fix_review_failed")
        directory = batch_fix.batch_fix_dir(self.base, fix_id)
        self.assertFalse((directory / "journal.json").exists())

        run_id = batch_fix.read_batch_fix(self.base, fix_id)["implementationRuns"]["T001"]
        scope = (*fix, "--task-id", "T001", "--run-id", run_id)
        run = self.cli(task_runner, "fix", "resume", *scope, "--rework")
        target = self.repo / "b.py"
        self.assertTrue(batch_fix.check_fix_source_write(self.base, target, "fix"))
        target.write_text("value = 3\n")
        invalidate_if_stale(self.workspace, "alpha", payload={
            "tool_name": "edit_file", "session_id": "fix", "tool_input": {"path": str(target)},
        })
        uncompiled = self.cli(task_runner, "fix", "finish-implementation", *scope, exit_code=1)
        self.assertEqual(uncompiled["error"], "production_compile_result_missing")
        self.compile_run("fix", run, fix_id)
        implemented = self.cli(task_runner, "fix", "finish-implementation", *scope)
        self.assertEqual(implemented["fixChangedFiles"], ["a.py", "b.py"])
        stale = self.cli(batch_fix, "fix", "finish", *fix, "--review-status", "passed", "--review-digest", old_digest,
                         "--review-summary", "Reviewed", exit_code=1)
        self.assertEqual(stale["error"], "batch_fix_review_stale")

        self.assertEqual(self.publish(fix_id)["status"], "completed")
        receipt = json.loads((directory / "receipt.json").read_text())
        self.assertEqual(receipt["reviewStatus"], "passed")
        self.assertNotEqual(receipt["reviewDigest"], old_digest)


class BatchFixPackagingTest(unittest.TestCase):
    def test_zip_includes_fix_entry_and_references(self):
        protected = [package_workspace.MANIFEST, package_workspace.RELEASE_HISTORY, package_workspace.GRAY_VERSION]
        before = {path: path.read_bytes() for path in protected}
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "plugin.zip"
            package_workspace.write_package(archive, archive, json.loads(before[package_workspace.MANIFEST]))
            with ZipFile(archive) as packaged:
                for name in (
                    "hooks/batch_fix.py",
                    "skills/autobizdevops-feature-fix/SKILL.md",
                    "skills/autobizdevops-feature-fix/references/fix-workflow.md",
                ):
                    self.assertIn(name, packaged.namelist())
        self.assertEqual(before, {path: path.read_bytes() for path in protected})
