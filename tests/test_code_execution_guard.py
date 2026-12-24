#!/usr/bin/env python3
"""Regression tests for the no-validation boundary of active Code runs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.code_execution_guard import guard  # noqa: E402


class CodeExecutionGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = self.root / "workspace"
        self.feature_dir = self.workspace / ".autobizdevops" / "features" / "alpha"
        self.code_worktree = self.root / "worktrees" / "B005"
        (self.code_worktree / "module").mkdir(parents=True)
        self._write_run(self.code_worktree, status="started")
        self.env = {
            "PLUGIN_WORKSPACE": str(self.root),
            "PROJECT_DIR": "workspace",
            "FEATURE_ID": "alpha",
        }

    def _write_run(self, code_workspace: Path, *, status: str) -> None:
        path = self.feature_dir / ".task-runs" / "T007" / "run-007.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({
                "taskId": "T007",
                "runId": "run-007",
                "parallelRunId": "cw-007",
                "batchId": "B005",
                "status": status,
                "codeWorkspace": str(code_workspace),
                "requestedCodeWorkspaces": [str(code_workspace / "module")],
                "resolvedGitRoots": [str(code_workspace)],
            }),
            encoding="utf-8",
        )

    def _write_parallel_batch(self, *, review_status: str, test_status: str, active_stage: str) -> None:
        manifest = self.feature_dir / ".parallel-runs" / "cw-007" / "manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            json.dumps({
                "runId": "cw-007",
                "batches": {
                    "B005": {
                        "worktreePath": str(self.code_worktree),
                        "activeStage": active_stage,
                        "stageStates": {
                            "review": {"status": review_status},
                            "test": {"status": test_status},
                        },
                    },
                },
            }),
            encoding="utf-8",
        )

    def _execute(self, command: str, **tool_input: str) -> str | None:
        return guard({
            "tool_name": "execute",
            "tool_input": {"command": command, **tool_input},
        })

    def test_allows_maven_compile_in_active_task_worktree(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute('cd "{}" && mvn compile -DskipTests'.format(self.code_worktree / "module"))
        self.assertIsNone(reason)

    def test_compile_guard_matches_windows_path_spellings_without_rewriting_attempt(self) -> None:
        from hooks.code_execution_guard import _repair_command_reason
        from hooks.code_shell_analysis import Analysis, Invocation

        fix_id = "fix-" + "a" * 32
        fix = {"fixId": fix_id, "featureDir": str(self.feature_dir), "status": "active"}
        run = {
            "fixId": fix_id,
            "status": "started",
            "taskId": "T001",
            "compileAttempts": [{
                "status": "prepared",
                "argv": ["mvn", "compile"],
                "executionCwd": r"D:\CODE\LU83.10_FinAppoint",
            }],
        }
        binding = {"repo": r"D:\CODE\LU83.10_FinAppoint"}
        analysis = Analysis([Invocation(
            ["mvnw.cmd", "compile"], "d:/code/lu83.10_finappoint", 1, 1, "mvnw.cmd compile",
        )])
        with (mock.patch("hooks.batch_fix._active_runs", return_value=[run]),
              mock.patch("hooks.task_run_integrity.strict_task_run_integrity_error", return_value=None),
              mock.patch("hooks.code_dialogue_ownership.fix_task_binding", return_value=binding),
              mock.patch("hooks.code_dialogue_ownership.fix_repositories",
                         return_value={"legacy": {"root": binding["repo"]}})):
            self.assertIsNone(_repair_command_reason(analysis, fix))
            run["compileAttempts"] = []
            self.assertEqual(_repair_command_reason(analysis, fix), "BATCH_FIX_COMPILE_NOT_PREPARED")

    def test_unparseable_cross_feature_command_still_selects_restriction(self) -> None:
        from hooks.path_utils import same_path

        sibling = self.workspace / ".autobizdevops" / "features" / "beta"
        sibling.mkdir(parents=True, exist_ok=True)
        fix_id = "fix-" + "b" * 32
        fix = {"fixId": fix_id, "featureDir": str(sibling), "status": "active"}
        repo = r"D:\CODE\LU83.10_FinAppoint"

        def active(feature_dir: Path, *, hydrate: bool = True):
            return fix if same_path(feature_dir, sibling) else None

        # The unmatched single quote makes analysis.invocations empty. The
        # slash/case-normalized repository spelling must still trigger the
        # sibling fix restriction.
        with (mock.patch.dict(os.environ, self.env, clear=False),
              mock.patch("hooks.code_dialogue_ownership.active_batch_fix", side_effect=active),
              mock.patch("hooks.code_dialogue_ownership.fix_repositories",
                         return_value={"legacy": {"root": repo}})):
            for command in (
                "mvn 'd:/code/lu83.10_finappoint",
                "cd /d/code/lu83.10_finappoint && mvn 'compile",
            ):
                with self.subTest(command=command):
                    reason = self._execute(command, cwd=str(self.root))
                    self.assertIn("BATCH_FIX_UNSUPPORTED_SHELL_FORM", reason or "")

    def test_compile_file_option_comparison_is_safe_and_normalized(self) -> None:
        from hooks.code_execution_guard import _repair_command_reason
        from hooks.code_shell_analysis import Analysis, Invocation

        fix_id = "fix-" + "d" * 32
        fix = {"fixId": fix_id, "featureDir": str(self.feature_dir), "status": "active"}
        binding = {"repo": r"D:\CODE\LU83.10_FinAppoint"}
        run = {
            "fixId": fix_id,
            "status": "started",
            "taskId": "T001",
            "compileAttempts": [{
                "status": "prepared",
                "argv": ["mvn", "-f", "pom.xml", "compile"],
                "executionCwd": binding["repo"],
            }],
        }
        with (mock.patch("hooks.batch_fix._active_runs", return_value=[run]),
              mock.patch("hooks.task_run_integrity.strict_task_run_integrity_error", return_value=None),
              mock.patch("hooks.code_dialogue_ownership.fix_task_binding", return_value=binding),
              mock.patch("hooks.code_dialogue_ownership.fix_repositories",
                         return_value={"legacy": {"root": binding["repo"]}})):
            mismatched = Analysis([Invocation(
                ["mvn", "-f=pom.xml", "compile", "clean"],
                "d:/code/lu83.10_finappoint", 1, 1, "mvn -f=pom.xml compile clean",
            )])
            self.assertEqual(_repair_command_reason(mismatched, fix), "BATCH_FIX_COMPILE_NOT_PREPARED")

            run["compileAttempts"][0]["argv"] = [
                "mvn", "-f=/d/code/lu83.10_finappoint/pom.xml", "compile",
            ]
            matching = Analysis([Invocation(
                ["mvnw.cmd", "-f=d:/code/lu83.10_finappoint/pom.xml", "compile"],
                "d:/code/lu83.10_finappoint", 1, 1, "mvnw.cmd -f=... compile",
            )])
            self.assertIsNone(_repair_command_reason(matching, fix))

    def test_invocation_candidates_cover_c_dash_maven_file_and_redirect(self) -> None:
        from hooks.code_execution_guard import _invocation_path_candidates
        from hooks.code_shell_analysis import Invocation
        from hooks.path_utils import path_within

        cwd = self.root / "shell"
        repo = self.root / "foreign-repo"
        cwd.mkdir()
        repo.mkdir()
        invocation = Invocation(
            ["mvn", "-C", str(repo), "-f", str(repo / "pom.xml"), "compile"],
            str(cwd), 1, 1, "mvn compile", ["logs/compile.log"],
        )
        candidates = _invocation_path_candidates(invocation)
        self.assertTrue(any(path_within(path, repo) for path in candidates))
        self.assertIn(str((cwd / "logs/compile.log").resolve()), candidates)

    def test_symlinked_redirect_into_repo_is_out_of_scope(self) -> None:
        from hooks.code_execution_guard import _repair_command_reason
        from hooks.code_shell_analysis import Analysis, Invocation

        repo = self.root / "foreign-repo"
        repo.mkdir()
        target = repo / "compile.log"
        target.write_text("", encoding="utf-8")
        link = self.root / "redirect.log"
        try:
            link.symlink_to(target)
        except OSError as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        fix = {
            "fixId": "fix-" + "c" * 32,
            "featureDir": str(self.feature_dir),
            "status": "active",
        }
        analysis = Analysis([Invocation(
            ["echo", "compile"], str(self.root), 1, 1, "echo compile", ["redirect.log"],
        )])
        with mock.patch("hooks.code_dialogue_ownership.fix_repositories",
                        return_value={"repo": {"root": str(repo)}}):
            self.assertEqual(_repair_command_reason(analysis, fix), "BATCH_FIX_SHELL_OUTPUT_OUT_OF_SCOPE")

    def test_direct_hook_imports_resolve_path_utils_from_hooks_directory(self) -> None:
        code = "import code_shell_analysis, code_execution_guard; assert code_shell_analysis.normalize_path(r'D:\\Repo') == 'd:/repo'"
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT / "hooks",
            capture_output=True, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_allows_frontend_read_only_commands_in_active_batch(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="implement")
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in ("rg -n vue-tsc package.json", "cat src/vite/Page.vue", "vite --version", "vue-tsc --help"):
                with self.subTest(command=command):
                    self.assertIsNone(self._execute(command, cwd=str(self.code_worktree)))
            self.assertIn("VALIDATION_GOALS_NOT_ALLOWED_IN_CODE", self._execute("pnpm exec vue-tsc --noEmit", cwd=str(self.code_worktree)))

    def test_blocks_unbounded_recursive_scans_in_active_code_scope(self) -> None:
        commands = [
            "find / -name '*.jar'",
            "find . -name '*.jar'",
            "rg permission",
            "grep -R permission .",
            "cd / && find .",
            "true | find .",
            "echo x | rg permission .",
            "cd .. && find .",
            "timeout 20 find / -name '*.jar' 2>/dev/null",
            "env LC_ALL=C timeout -k 2 10 find / -name '*.jar'",
            "timeout 10 /usr/bin/env -i LC_ALL=C find /",
            "rg --files /", "rg --files", "rg permission 2>/dev/null", "rg -v permission", "grep -r permission",
            "grep -R -e permission .", "ls -laR", "tree -L 6",
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    reason = self._execute(command, cwd=str(self.code_worktree))
                    self.assertIn("ROOT_RECURSIVE_SCAN_FORBIDDEN", reason)

    def test_allows_stdin_filters_files_and_bounded_scans(self) -> None:
        commands = [
            "git diff | rg permission",
            "git status | grep -R ERROR",
            "rg permission < changed.txt",
            "rg permission -", "rg --files module", "rg --files --max-depth 2",
            "ls -la", "ls -R module", "grep permission file", "grep -R permission module",
            "grep -r permission < changed.txt", "rg -g '*.java' -e foo module", "tree -L 2", "tree -L2", "rg -d2 term",
            "timeout 20 find module -name '*.jar'", "find . -maxdepth 1 -name '*.jar'",
            "rg -e permission module",
            "rg permission module/src/main.java",
            "find module -maxdepth 2 -name '*.jar'",
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIsNone(self._execute(command, cwd=str(self.code_worktree)))
            self.assertIn("ROOT_RECURSIVE_SCAN_FORBIDDEN", self._execute("rg -f - .", cwd=str(self.code_worktree)))

    def test_scan_separates_invalid_segment_and_handles_windows_ancestors(self):
        from hooks.code_shell_analysis import Token
        from hooks.code_execution_guard import _scan_commands
        tokens = [Token("echo", 0), Token(";", 4, True), Token("'", 5), Token(";", 6, True),
                  Token("find", 7), Token("/", 12)]
        with mock.patch("hooks.code_execution_guard._tokens", return_value=tokens):
            self.assertEqual(_scan_commands("echo;';find /", "/")[-1][0].argv, ["find", "/"])
        self._write_run(Path("D:/repo/project"), status="started")
        with mock.patch.dict(os.environ, self.env, clear=False):
            for cmd in ("find D:/", "cd .. && find ."):
                self.assertIn("ROOT_RECURSIVE_SCAN_FORBIDDEN", self._execute(cmd, cwd="D:/repo/project") or "")

    def test_root_scan_is_not_blocked_without_active_standard_code_run(self) -> None:
        self._write_run(self.code_worktree, status="implemented")
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIsNone(self._execute("find / -name '*.jar'", cwd=str(self.code_worktree)))

    def test_allows_windows_worktree_command_used_by_batch_agents(self) -> None:
        windows_worktree = r"D:\autobiz-test\simply\.autobizdevops\worktrees\cw-1\B005"
        run_path = self.feature_dir / ".task-runs" / "T007" / "run-007.json"
        run_path.write_text(
            json.dumps({
                "taskId": "T007",
                "runId": "run-007",
                "status": "started",
                "codeWorkspace": windows_worktree,
            }),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute(
                'cd "{}\\后台服务\\模块" && mvn compile -DskipTests -o'.format(windows_worktree)
            )
        self.assertIsNone(reason)

    def test_guard_is_registered_before_execute_commands(self) -> None:
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        commands = [
            hook.get("command")
            for registration in hooks.get("PreToolUse", [])
            if registration.get("matcher") == "execute"
            for hook in registration.get("hooks", [])
        ]
        self.assertIn("python -X utf8 hooks/code_execution_guard.py", commands)

    def test_legacy_code_compile_hook_is_removed(self) -> None:
        state_checkpoint = (ROOT / "hooks" / "state_checkpoint.py").read_text(encoding="utf-8")
        self.assertNotIn("run_code_compile", state_checkpoint)
        self.assertNotIn('"code-compile"', state_checkpoint)

    def test_blocks_build_typecheck_lint_and_test_entrypoints(self) -> None:
        commands = [
            "gradlew assemble",
            "npm run build",
            "pnpm typecheck",
            "yarn lint",
            "npx vitest run",
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    reason = self._execute(command, cwd=str(self.code_worktree / "module"))
                    self.assertIn("CODE_EXECUTION_VALIDATION_FORBIDDEN", reason)

    def test_allows_validation_in_another_worktree(self) -> None:
        utest_worktree = self.root / "worktrees" / "B001"
        utest_worktree.mkdir(parents=True)
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute('cd "{}" && mvn test'.format(utest_worktree))
        self.assertIsNone(reason)

    def test_allows_validation_after_task_run_is_finished(self) -> None:
        self._write_run(self.code_worktree, status="implemented")
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute("mvn compile", cwd=str(self.code_worktree / "module"))
        self.assertIsNone(reason)

    def test_blocks_compile_during_review_after_code_task_has_finished(self) -> None:
        self._write_run(self.code_worktree, status="implemented")
        self._write_parallel_batch(review_status="running", test_status="pending", active_stage="review")
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute("mvn compile", cwd=str(self.code_worktree / "module"))
        self.assertIn("BATCH_STAGE_VALIDATION_FORBIDDEN", reason)
        self.assertIn("cw-007:B005", reason)

    def test_allows_compile_only_while_review_passed_test_is_running(self) -> None:
        self._write_run(self.code_worktree, status="implemented")
        self._write_parallel_batch(review_status="passed", test_status="running", active_stage="test")
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute("mvn test", cwd=str(self.code_worktree / "module"))
        self.assertIsNone(reason)

    def test_allows_compile_output_forms_before_stage_registration(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="")
        module = self.code_worktree / "module"
        commands = [
            "mvn clean compile -DskipTests 2>&1 | tail -100",
            f'cd "{module}" && mvn clean compile -DskipTests -Dmaven.test.skip=true 2>&1 | tail -80',
            'mvn compile > "compile log.txt" 2>&1',
            'mvn compile 2> errors.log | head -n 5',
            'mvn compile 2>&1 | tee -a "$COMPILE_LOG" | tail -n 100',
            'set -o pipefail && mvn compile 2>&1 | tee "compile log.txt"',
            f'set -o pipefail\ncd "{module}" && mvn compile 2>&1 | tee compile.log',
            "bash -lc 'mvn clean compile -DskipTests 2>&1 | tail -100'",
            'mvn -f "pom.xml" -s "settings.xml" -P production compile -DskipTests',
            'mvn compile -Dmessage="hello world"',
            'mvn compile &> compile.log',
            'mvn compile>>compile.log 2>&1',
            'gradlew compileJava 2>&1 | tee compile.log',
            'go build ./... 2>&1 | tail -100',
            'cargo check 2>&1 | head -5',
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIsNone(self._execute(command, cwd=str(module)))

    def test_allows_compile_during_active_repair(self) -> None:
        self._write_run(self.code_worktree, status="implementation_recording")
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="implement")
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIsNone(self._execute("mvn compile 2>&1 | tee compile.log", cwd=str(self.code_worktree)))

    def test_allows_version_and_help_queries_without_active_code_run(self) -> None:
        self._write_run(self.code_worktree, status="implemented")
        self._write_parallel_batch(review_status="running", test_status="pending", active_stage="review")
        commands = [
            "mvn -v 2>&1 | head -5", "mvn --version", "mvn --help",
            "gradlew --version", "cargo --version", "which mvn 2>/dev/null",
            "command -v mvn", "type -a mvn", "where mvn",
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIsNone(self._execute(command, cwd=str(self.code_worktree)))

    def test_does_not_allow_validation_hidden_in_shell_forms(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="")
        commands = [
            'mvn compile && mvn test', 'mvn compile; mvn test',
            'mvn compile\nmvn test', 'mvn compile || mvn test',
            'mvn compile | mvn test', 'mvn compile | sh',
            'mvn compile | tee log && npm test',
            'mvn compile $(mvn test)', 'mvn compile `mvn test`',
            'mvn compile | tee >(mvn test)', 'mvn compile < <(mvn test)',
            'mvn compile &', 'nohup mvn compile',
            "mvn compile '>' test", "mvn compile '2>&1' test",
            'mvn compile >', 'mvn compile |', 'mvn compile | tail -100 test',
            'mvn compile test -DskipTests', 'mvn clean package -Dmaven.test.skip=true',
            'mvn compile verify', 'mvn compile $EXTRA_GOALS',
            'mvn -v test', 'mvn -v && mvn test', 'which mvn && mvn test',
            'command mvn test', 'gradlew compileJava test',
            'cargo check --all-targets test', 'go build && go test ./...',
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIn("BATCH_STAGE_VALIDATION_FORBIDDEN", self._execute(command, cwd=str(self.code_worktree)))

    def test_stale_active_run_cannot_allow_compile_during_review(self) -> None:
        self._write_parallel_batch(review_status="running", test_status="pending", active_stage="review")
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in ['mvn compile', 'mvn compile 2>&1 | tee compile.log']:
                self.assertIn("BATCH_STAGE_VALIDATION_FORBIDDEN", self._execute(command, cwd=str(self.code_worktree)))

    def test_review_status_blocks_compile_even_when_active_stage_missing(self) -> None:
        self._write_parallel_batch(review_status="running", test_status="pending", active_stage="")
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIn("BATCH_STAGE_VALIDATION_FORBIDDEN", self._execute("mvn compile", cwd=str(self.code_worktree)))

    def test_compile_requires_current_batch_run_binding(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="")
        path = self.feature_dir / ".task-runs" / "T007" / "run-007.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        with mock.patch.dict(os.environ, self.env, clear=False):
            for field, value, check in [
                ("parallelRunId", "old-run", "TASK_BATCH_BINDING_MISMATCH"),
                ("batchId", "B001", "TASK_BATCH_BINDING_MISMATCH"),
                ("status", "implemented", "TASK_RUN_INACTIVE"),
            ]:
                with self.subTest(field=field):
                    path.write_text(json.dumps({**original, field: value}), encoding="utf-8")
                    reason = self._execute("mvn compile", cwd=str(self.code_worktree))
                    details = json.loads(reason.split("GUARD_DIAGNOSTICS: ", 1)[1])
                    self.assertEqual(details["guardVersion"], "code-stage-v3")
                    self.assertIn(check, details["failedChecks"])
                    self.assertEqual(details["commandKind"], "production_compile")
                    self.assertEqual(details["batch"]["stage"], "none")

    def test_workspace_mismatch_diagnostic_includes_actual_task_paths(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="")
        path = self.feature_dir / ".task-runs" / "T007" / "run-007.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state.update(codeWorkspace=str(self.root / 'different'), requestedCodeWorkspaces=[], resolvedGitRoots=[])
        path.write_text(json.dumps(state), encoding="utf-8")
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute("mvn compile", cwd=str(self.code_worktree))
        details = json.loads(reason.split("GUARD_DIAGNOSTICS: ", 1)[1])
        self.assertIn("TASK_WORKSPACE_MISMATCH", details["failedChecks"])
        self.assertEqual(details["taskRuns"][0]["codeWorkspace"], str(self.root / 'different'))
        self.assertEqual(details["featureDir"], str(self.feature_dir.resolve()))

    def test_windows_utf8_bom_runtime_files_do_not_hide_code_authority(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="")
        paths = [
            self.feature_dir / '.task-runs' / 'T007' / 'run-007.json',
            self.feature_dir / '.parallel-runs' / 'cw-007' / 'manifest.json',
        ]
        for path in paths:
            source = path.read_text(encoding="utf-8")
            path.write_text(source, encoding="utf-8-sig")
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIsNone(self._execute("mvn clean compile 2>&1 | tail -100", cwd=str(self.code_worktree)))

    def test_blocked_batch_cannot_inherit_stale_active_code_authority(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="implement")
        path = self.feature_dir / '.parallel-runs' / 'cw-007' / 'manifest.json'
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest['batches']['B005']['status'] = 'blocked'
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute("mvn compile", cwd=str(self.code_worktree))
        self.assertIn("BATCH_NOT_EXECUTABLE", reason)

    def test_completed_implementation_does_not_inherit_stale_compile_authority(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            for stage in ["", "implement"]:
                for status in ["passed", "skipped", "deferred", "needs_triage"]:
                    with self.subTest(stage=stage, status=status):
                        self._write_parallel_batch(review_status="passed", test_status="pending", active_stage=stage)
                        path = self.feature_dir / ".parallel-runs" / "cw-007" / "manifest.json"
                        manifest = json.loads(path.read_text(encoding="utf-8"))
                        manifest["batches"]["B005"]["stageStates"]["implement"] = {"status": status}
                        path.write_text(json.dumps(manifest), encoding="utf-8")
                        self.assertIn("IMPLEMENTATION_ALREADY_FINISHED", self._execute("mvn compile", cwd=str(self.code_worktree)))

    def test_stale_test_status_does_not_authorize_other_stages(self) -> None:
        self._write_parallel_batch(review_status="passed", test_status="running", active_stage="review")
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIn("BATCH_STAGE_VALIDATION_FORBIDDEN", self._execute("mvn test", cwd=str(self.code_worktree)))

    def test_effective_directory_must_match_active_task(self) -> None:
        other = self.root / "worktrees" / "B001"
        other.mkdir(parents=True)
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="")
        path = self.feature_dir / ".parallel-runs" / "cw-007" / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["batches"]["B001"] = {"worktreePath": str(other), "activeStage": None}
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with mock.patch.dict(os.environ, self.env, clear=False):
            commands = [
                f'cd "{other}" && mvn compile',
                f'mvn compile -f "{self.code_worktree}/pom.xml"',
                f'mvn compile > "{self.code_worktree}/compile.log"',
            ]
            for command in commands:
                with self.subTest(command=command):
                    self.assertIn("BATCH_STAGE_VALIDATION_FORBIDDEN", self._execute(command, cwd=str(other)))
            # Explicit cd takes precedence over the tool's initial cwd.
            self.assertIn("BATCH_STAGE_VALIDATION_FORBIDDEN", self._execute(commands[0], cwd=str(self.code_worktree)))
            self.assertIsNone(self._execute('cd module && mvn compile', cwd=str(self.code_worktree)))

    def test_windows_and_git_bash_paths_identify_same_workspace(self) -> None:
        windows = r'D:\autobiz-test\工作管理\B005'
        self._write_run(Path(windows), status="started")
        commands = [
            ('mvn clean compile 2>&1 | tail -100', windows + r'\后台服务'),
            ('mvn clean compile', '/d/autobiz-test/工作管理/B005/后台服务'),
            (r'"C:\Program Files\Maven\bin\mvn.cmd" compile', windows),
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command, cwd in commands:
                with self.subTest(command=command, cwd=cwd):
                    self.assertIsNone(self._execute(command, cwd=cwd))

    def test_hook_process_reports_real_allow_and_block_exit_codes(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="")
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command, expected in [('mvn compile 2>&1 | tail -100', 0), ('mvn compile && mvn test', 2)]:
                with self.subTest(command=command):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / 'hooks' / 'code_execution_guard.py')],
                        input=json.dumps({'tool_name': 'execute', 'tool_input': {'command': command, 'cwd': str(self.code_worktree)}}),
                        text=True, capture_output=True, env=os.environ.copy(),
                    )
                    self.assertEqual(expected, result.returncode, result.stderr)
                    if expected:
                        self.assertIn('BATCH_STAGE_VALIDATION_FORBIDDEN', result.stdout)

    def test_original_compile_and_normal_status_wrappers_are_allowed(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="implement")
        commands = [
            'export MAVEN_OPTS="-Dfile.encoding=UTF-8" && set -o pipefail && mvn -q compile -o 2>&1 | tee /d/temp/ee_test/compile_t002.log; echo "EXIT=${PIPESTATUS[0]}"',
            'MAVEN_OPTS="-Dfile.encoding=UTF-8" mvn.cmd compile -o',
            'env MAVEN_OPTS="-Dfile.encoding=UTF-8" mvnw.cmd compile',
            'MODULE="module"\ncd "$MODULE" || exit "$?"\nset -o pipefail\nmvn -D file.encoding=UTF-8 --activate-profiles production -T 2 compile | tee compile.log\ncompile_status=("${PIPESTATUS[@]}")\nprintf "EXIT=%s\\n" "${compile_status[0]}"\nexit "$((compile_status[0] != 0 ? compile_status[0] : compile_status[1]))"',
            'mvn -v; mvn compile; compile_exit=${PIPESTATUS[0]}; echo "$compile_exit"; exit "$compile_exit"',
            'mvn clean compile && mvn compile',
            'bash -lc "mvn compile -o"',
            'pwd && ls -la && mvn -v && mvn compile',
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIsNone(self._execute(command, cwd=str(self.code_worktree)))

    def test_specific_reasons_and_locations_without_environment_secrets(self) -> None:
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="implement")
        cases = [
            ('export SECRET_TOKEN="private-value"\nmvn compile && mvn test', '目标', 2),
            ('mvn compile | sh', '管道程序 sh', 1),
            ('mvn compile $UNKNOWN_GOALS', 'UNKNOWN_GOALS', 1),
            ('mvn compile &', '后台执行', 1),
            ('mvn compile $(mvn test)', '命令替换', 1),
            ('mvn compile >', '重定向缺少目标', 1),
            ('cd module; mvn compile', 'cd 后必须', 1),
            ('mvn -f compile', '目标', 1),
            ('mvn compile -f', '缺少参数值', 1),
            ("echo preparing\nbash -lc 'mvn compile\nmvn test'", '目标', 3),
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command, expected, line in cases:
                with self.subTest(command=command):
                    reason = self._execute(command, cwd=str(self.code_worktree))
                    self.assertIn(expected, reason)
                    self.assertNotIn('private-value', reason)
                    details = json.loads(reason.split('GUARD_DIAGNOSTICS: ', 1)[1])
                    self.assertTrue(all(item.get('reason') for item in details['failures']))
                    self.assertTrue(any(item.get('line') == line for item in details['failures']))
                    self.assertEqual(details['guardPath'], str((ROOT / 'hooks/code_execution_guard.py').resolve()))

    def test_relative_tool_cwd_requires_explicit_workspace_root(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIsNone(self._execute('mvn compile', cwd='module', workspaceRoot=str(self.code_worktree)))
            self.assertIn('EXECUTION_CWD_UNRESOLVED', self._execute('mvn compile', cwd='module'))

    def test_build_file_cannot_compile_another_workspace(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute('mvn compile -f "../B001/pom.xml"', cwd=str(self.code_worktree))
        self.assertIn('BUILD_FILE_WORKSPACE_MISMATCH', reason)
        self.assertIn('超出当前授权工作区', reason)

    def test_echoing_maven_does_not_authorize_a_validation_command(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIsNone(self._execute('echo "mvn test"', cwd=str(self.code_worktree)))
            self.assertIn('Code 仅允许生产编译', self._execute('echo "mvn"; npm test', cwd=str(self.code_worktree)))

    def test_trusted_compile_writer_checks_its_own_argv(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            command = f'python -X utf8 "{ROOT / "hooks/task_runner.py"}" prepare-compile --task-id T007 -- mvn compile'
            self.assertIsNone(self._execute(command, cwd=str(self.code_worktree)))
            self.assertIn('Code 仅允许生产编译', self._execute(command.replace(str(ROOT), '/other/plugin'), cwd=str(self.code_worktree)))

    def test_every_existing_batch_rejection_has_a_concrete_reason(self) -> None:
        self._write_parallel_batch(review_status="running", test_status="pending", active_stage="review")
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute('mvn compile', cwd=str(self.code_worktree))
        details = json.loads(reason.split('GUARD_DIAGNOSTICS: ', 1)[1])
        self.assertTrue(all(item.get('reason') for item in details['failures']))
        self.assertIn('当前阶段为 review', reason)

    def test_failed_and_chain_cannot_hide_the_directory_of_a_later_validation(self) -> None:
        other = self.root / 'other'
        other.mkdir()
        self._write_parallel_batch(review_status="pending", test_status="pending", active_stage="implement")
        commands = [
            f'mvn compile && cd "{other}" && echo done; mvn test',
            f'MODULE="{self.code_worktree}" || MODULE="{other}"; cd "$MODULE" && mvn test',
            f'mvn compile && MODULE="{other}"; cd "$MODULE" && mvn test',
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIsNotNone(self._execute(command, cwd=str(self.code_worktree)))

    def test_word_splitting_and_arithmetic_strings_cannot_hide_extra_commands(self) -> None:
        commands = [
            'FILE="pom.xml test"; mvn compile -f $FILE',
            "STATUS='array[$(mvn test)]'; mvn compile; exit \"$((STATUS))\"",
            "STATUS='${PIPESTATUS[0]} array[$(mvn test)]'; mvn compile; exit \"$((STATUS))\"",
            "STATUS='array[$(mvn test)]'; RESULT=$((STATUS)); mvn compile",
            "STATUS='array[$(mvn test)]'; mvn compile && STATUS=0; exit \"$((STATUS))\"",
            "STATUS='array[$(mvn test)]'; mvn compile; echo \"$[STATUS]\"",
            'mvn compile -f pom*',
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIsNotNone(self._execute(command, cwd=str(self.code_worktree)))

    def test_symlink_build_file_cannot_escape_authorized_workspace(self) -> None:
        other = self.root / "outside"
        other.mkdir()
        try:
            (self.code_worktree / "linked-module").symlink_to(other, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        with mock.patch.dict(os.environ, self.env, clear=False):
            reason = self._execute('mvn compile -f linked-module/pom.xml', cwd=str(self.code_worktree))
        self.assertIn('BUILD_FILE_WORKSPACE_MISMATCH', reason)

    @unittest.skipIf(os.name == 'nt', 'POSIX case-sensitive path behavior')
    def test_posix_path_case_is_not_folded_into_another_workspace(self) -> None:
        other = self.root / "worktrees" / "b005"
        if other.exists():
            self.skipTest('filesystem is case-insensitive')
        other.mkdir()
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIsNone(self._execute('mvn test', cwd=str(other)))

    def test_case_insensitive_filesystem_alias_keeps_the_same_guard_authority(self) -> None:
        alias = self.root / "worktrees" / "b005"
        if not alias.exists():
            self.skipTest('filesystem is case-sensitive')
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIn('Code 仅允许生产编译', self._execute('mvn test', cwd=str(alias)))

    def test_executable_recognition_is_not_a_raw_substring_check(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.assertIn('Code 仅允许生产编译', self._execute("m'v'n test", cwd=str(self.code_worktree)))
            self.assertIn('Code 仅允许生产编译', self._execute('TOOL="m""v""n"; "$TOOL" test', cwd=str(self.code_worktree)))
            self.assertIsNone(self._execute("m'v'n compile", cwd=str(self.code_worktree)))


if __name__ == "__main__":
    unittest.main()
