"""Tests for skipping production compilation on non-compiled backend stacks."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks import task_runner as runner  # noqa: E402
from hooks.backend_compile_policy import assess_backend_compile_requirement  # noqa: E402
from hooks.compile_coverage import compile_coverage  # noqa: E402
from hooks.evidence_integrity_gate import check_integrity  # noqa: E402
from hooks.evidence_store import read_records, stream_path  # noqa: E402
from hooks.parallel_batch_scheduler import create_run, mark_batch  # noqa: E402
from hooks.parallel_runtime import acquire_lease  # noqa: E402
from hooks.runtime_guidance import bound_operations  # noqa: E402
from hooks.task_run_integrity import task_run_integrity_sha256  # noqa: E402
from hooks.workflow_remediation import _assert_no_live_writers_or_git_locks  # noqa: E402
from hooks.worktree_manager import provision_parallel_worktree  # noqa: E402
from tests.test_task_runner import (  # noqa: E402
    _configure_defer_to_test_stages,
    _git,
    _read_batch,
    _refresh_parallel_pipeline,
    _run,
    _start,
    _workspace,
    _write_batch,
)


class BackendCompilePolicyTest(unittest.TestCase):
    def _init_repo_files(self, code: Path, files: dict[str, str]) -> None:
        for rel, content in files.items():
            target = code / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        _git(code, "add", ".")
        _git(code, "commit", "-m", "add stack fixtures")

    def _set_scope_paths(self, feature_dir: Path, paths: list[str]) -> None:
        batch = _read_batch(feature_dir)
        scope = batch["tasks"][0].setdefault("scope", {})
        scope["workspaceRoots"] = {"default": "."}
        scope["paths"] = paths
        _write_batch(feature_dir, batch)
        _refresh_parallel_pipeline(feature_dir)

    def test_pure_python_backend_skips_compile_and_handles_prepare_compile_gracefully(self) -> None:
        with tempfile.TemporaryDirectory(prefix="py-backend-") as tmp:
            workspace, feature_dir, code = _workspace(Path(tmp))
            self._init_repo_files(code, {
                "pyproject.toml": "[project]\nname = 'svc'\nversion = '0.1.0'\n",
                "app/main.py": "def run():\n    return 'ok'\n",
            })
            state = _start(workspace, code)
            self.assertFalse(state["productionCompileRequired"])
            self.assertEqual(state["productionCompilePolicy"]["stack"], "python")
            self.assertEqual(state["productionCompilePolicy"]["reason"], "non_compiled_backend")

            inspected = _run("inspect", "--workspace", str(workspace), "--feature", "alpha", "--task-id", "T001", "--code-workspace", str(code), "--run-id", state["runId"])
            self.assertEqual(inspected.returncode, 0, inspected.stdout + inspected.stderr)
            run_info = json.loads(inspected.stdout)["run"]
            self.assertFalse(run_info["productionCompileRequired"])
            self.assertEqual(run_info["compileSummary"]["status"], "not_required")
            self.assertEqual(run_info["compileSummary"]["detectedStack"], "python")

            for argv in (["python", "-m", "compileall", "."], ["python", "-m", "py_compile", "app/main.py"]):
                prepared = _run(
                    "prepare-compile",
                    "--workspace", str(workspace),
                    "--feature", "alpha",
                    "--task-id", "T001",
                    "--code-workspace", str(code),
                    "--run-id", state["runId"],
                    "--execution-cwd", str(code),
                    "--", *argv,
                )
                self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
                payload = json.loads(prepared.stdout)
                self.assertTrue(payload["ok"])
                self.assertTrue(payload["skipped"])
                self.assertEqual(payload["status"], "skipped")
                self.assertFalse(payload["productionCompileRequired"])
                self.assertEqual(payload["detectedStack"], "python")
                self.assertEqual(payload["nextAction"], "finish_implementation")

            after_prepare = json.loads(
                _run("inspect", "--workspace", str(workspace), "--feature", "alpha", "--task-id", "T001", "--code-workspace", str(code), "--run-id", state["runId"]).stdout
            )["run"]
            self.assertEqual(after_prepare.get("compileAttempts", []), [])

            (code / "app/main.py").write_text("def run():\n    return 'updated'\n", encoding="utf-8")
            ok, finished = runner.finish_implementation(
                workspace, "alpha", "T001", code, state["runId"],
                no_code_change_why=None, supporting_files=[],
            )
            self.assertTrue(ok)
            self.assertEqual(finished["status"], "implemented")
            impl_record = next(
                r for r in read_records(stream_path(feature_dir))
                if r.get("action") == "implementation" and r.get("runId") == state["runId"]
            )
            self.assertTrue(impl_record.get("productionCompileSkipped"))
            self.assertEqual(impl_record["productionCompilePolicy"]["stack"], "python")
            self.assertEqual(check_integrity(feature_dir), [])

    def test_greenfield_python_backend_created_during_task_skips_compile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="py-greenfield-") as tmp:
            workspace, _, code = _workspace(Path(tmp))
            state = _start(workspace, code)
            self.assertTrue(state["productionCompileRequired"])

            (code / "requirements.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
            (code / "server.py").write_text("app = object()\n", encoding="utf-8")

            skipped = runner.prepare_compile(
                workspace, "alpha", "T001", code, state["runId"],
                argv=["python", "-m", "compileall", "."], execution_cwd=code,
            )
            self.assertEqual(skipped["status"], "skipped")
            self.assertTrue(skipped["skipped"])

            ok, finished = runner.finish_implementation(
                workspace, "alpha", "T001", code, state["runId"],
                no_code_change_why=None, supporting_files=[],
            )
            self.assertTrue(ok)
            self.assertFalse(finished["productionCompileRequired"])

    def test_other_interpreted_backends_skip_compile(self) -> None:
        cases = [
            ("ruby", {"Gemfile": "source 'https://rubygems.org'\n", "app.rb": "puts 'ok'\n"}),
            ("php", {"composer.json": "{}\n", "index.php": "<?php echo 'ok';\n"}),
            ("javascript", {"package.json": "{\"name\":\"svc\"}\n", "server.js": "console.log('ok');\n"}),
        ]
        for expected_stack, files in cases:
            with self.subTest(stack=expected_stack):
                with tempfile.TemporaryDirectory(prefix=f"{expected_stack}-backend-") as tmp:
                    workspace, _, code = _workspace(Path(tmp))
                    self._init_repo_files(code, files)
                    state = _start(workspace, code)
                    self.assertFalse(state["productionCompileRequired"])
                    self.assertEqual(state["productionCompilePolicy"]["stack"], expected_stack)
                    (code / "extra.txt").write_text("change\n", encoding="utf-8")
                    ok, _ = runner.finish_implementation(
                        workspace, "alpha", "T001", code, state["runId"],
                        no_code_change_why=None, supporting_files=[],
                    )
                    self.assertTrue(ok)

    def test_compiled_backend_with_python_script_still_requires_compile_and_cannot_bypass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="java-with-py-") as tmp:
            workspace, _, code = _workspace(Path(tmp))
            self._init_repo_files(code, {
                "pom.xml": "<project/>\n",
                "src/main/java/App.java": "public class App {}\n",
                "scripts/helper.py": "print('helper')\n",
            })
            state = _start(workspace, code)
            self.assertTrue(state["productionCompileRequired"])
            self.assertEqual(state["productionCompilePolicy"]["reason"], "compiled_backend_detected")

            with self.assertRaisesRegex(runner.TaskRunnerError, "compile_command_not_production_only"):
                runner.prepare_compile(
                    workspace, "alpha", "T001", code, state["runId"],
                    argv=["python", "-m", "compileall", "."], execution_cwd=code,
                )
            (code / "src/main/java/App.java").write_text("public class App { int x = 1; }\n", encoding="utf-8")
            with self.assertRaisesRegex(runner.TaskRunnerError, "production_compile_result_missing"):
                runner.finish_implementation(
                    workspace, "alpha", "T001", code, state["runId"],
                    no_code_change_why=None, supporting_files=[],
                )

    def test_adding_compiled_files_in_python_repo_forces_compile_at_finish(self) -> None:
        with tempfile.TemporaryDirectory(prefix="py-to-compiled-") as tmp:
            workspace, _, code = _workspace(Path(tmp))
            self._init_repo_files(code, {
                "requirements.txt": "uvicorn\n",
                "app.py": "print('ok')\n",
            })
            state = _start(workspace, code)
            self.assertFalse(state["productionCompileRequired"])

            (code / "pom.xml").write_text("<project/>\n", encoding="utf-8")
            (code / "Main.java").write_text("public class Main {}\n", encoding="utf-8")
            with self.assertRaisesRegex(runner.TaskRunnerError, "production_compile_result_missing"):
                runner.finish_implementation(
                    workspace, "alpha", "T001", code, state["runId"],
                    no_code_change_why=None, supporting_files=[],
                )

    def test_typescript_and_test_only_python_remain_fail_closed_compile_required(self) -> None:
        for name, files, reason in (
            ("typescript", {"tsconfig.json": "{}\n", "src/server.ts": "export const port = 8080;\n",
                            "scripts/helper.py": "port = 8080\n"}, "compiled_backend_detected"),
            ("test_only_py", {"tests/test_sample.py": "def test_ok():\n    assert True\n",
                              "tests/requirements.txt": "pytest\n"}, "default_backend_compile_required"),
        ):
            with self.subTest(case=name):
                with tempfile.TemporaryDirectory(prefix=f"{name}-") as tmp:
                    workspace, _, code = _workspace(Path(tmp))
                    self._init_repo_files(code, files)
                    state = _start(workspace, code)
                    self.assertTrue(state["productionCompileRequired"])
                    self.assertEqual(state["productionCompilePolicy"]["reason"], reason)

    def test_colocated_fullstack_and_multi_backend_monorepo(self) -> None:
        with tempfile.TemporaryDirectory(prefix="colocated-fullstack-") as tmp:
            workspace, feature_dir, code = _workspace(Path(tmp))
            self._init_repo_files(code, {
                "frontend/tsconfig.json": "{}\n",
                "frontend/src/App.tsx": "export const App = () => null;\n",
                "backend/requirements.txt": "flask\n",
                "backend/app.py": "app = object()\n",
            })
            state = _start(workspace, code)
            self.assertTrue(state["productionCompileRequired"])
            runner.abort_task(workspace, "alpha", "T001", code, state["runId"],
                              force_with_changes=False, abort_why="switch subproject")
            backend = code / "backend"
            state = _start(workspace, backend)
            self.assertFalse(state["productionCompileRequired"])
            runner.abort_task(workspace, "alpha", "T001", backend, state["runId"],
                              force_with_changes=False, abort_why="use declared scope")
            self._set_scope_paths(feature_dir, ["backend/app.py"])
            state = _start(workspace, code)
            self.assertFalse(state["productionCompileRequired"])
            self.assertEqual(state["productionCompilePolicy"]["stack"], "python")

        with tempfile.TemporaryDirectory(prefix="monorepo-backends-") as tmp:
            workspace, feature_dir, code = _workspace(Path(tmp))
            self._init_repo_files(code, {
                "services/java-svc/pom.xml": "<project/>\n",
                "services/java-svc/src/App.java": "public class App {}\n",
                "services/py-svc/pyproject.toml": "[project]\nname='py'\n",
                "services/py-svc/app.py": "x = 1\n",
            })
            py_state = _start(workspace, code / "services/py-svc")
            self.assertFalse(py_state["productionCompileRequired"])
            self.assertEqual(py_state["productionCompilePolicy"]["stack"], "python")
            runner.abort_task(workspace, "alpha", "T001", code / "services/py-svc", py_state["runId"], force_with_changes=False, abort_why="switch subproject")

            java_state = _start(workspace, code / "services/java-svc")
            self.assertTrue(java_state["productionCompileRequired"])
            runner.abort_task(workspace, "alpha", "T001", code / "services/java-svc", java_state["runId"], force_with_changes=False, abort_why="switch subproject")

            self._set_scope_paths(feature_dir, ["services/py-svc"])
            scoped_py = _start(workspace, code)
            self.assertFalse(scoped_py["productionCompileRequired"])
            self.assertEqual(scoped_py["productionCompilePolicy"]["stack"], "python")
            (code / "services/py-svc/app.py").write_text("x = 2\n", encoding="utf-8")
            outside = code / "services/java-svc/README.md"
            outside.write_text("another project\n", encoding="utf-8")
            with self.assertRaisesRegex(runner.TaskRunnerError, "production_compile_result_missing"):
                runner.finish_implementation(workspace, "alpha", "T001", code, scoped_py["runId"],
                                             no_code_change_why=None, supporting_files=[])
            outside.unlink()
            ok, finished = runner.finish_implementation(
                workspace, "alpha", "T001", code, scoped_py["runId"],
                no_code_change_why=None, supporting_files=[],
            )
            self.assertTrue(ok)
            self.assertFalse(finished["productionCompileRequired"])

    def test_helper_edits_without_a_project_boundary_keep_compile_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, _, code = _workspace(Path(tmp))
            self._init_repo_files(code, {"src/App.java": "class App {}\n", "scripts/helper.py": "x = 1\n"})
            state = _start(workspace, code)
            self.assertTrue(state["productionCompileRequired"])
            (code / "scripts/helper.py").write_text("x = 2\n", encoding="utf-8")
            with self.assertRaisesRegex(runner.TaskRunnerError, "production_compile_result_missing"):
                runner.finish_implementation(workspace, "alpha", "T001", code, state["runId"],
                                             no_code_change_why=None, supporting_files=[])

    def test_compiled_native_source_within_the_project_prevents_narrowing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, feature_dir, code = _workspace(Path(tmp))
            self._init_repo_files(code, {
                "backend-py/pyproject.toml": "[project]\nname='native-python'\n",
                "backend-py/src/app.py": "x = 1\n",
                "backend-py/native/ext.c": "int answer(void) { return 42; }\n",
            })
            self._set_scope_paths(feature_dir, ["backend-py/src/app.py"])
            state = _start(workspace, code)
            self.assertTrue(state["productionCompileRequired"])
            (code / "backend-py/src/app.py").write_text("x = 2\n", encoding="utf-8")
            with self.assertRaisesRegex(runner.TaskRunnerError, "production_compile_result_missing"):
                runner.finish_implementation(workspace, "alpha", "T001", code, state["runId"],
                                             no_code_change_why=None, supporting_files=[])

    def test_python_build_declarations_and_typescript_config_apply_to_descendants(self) -> None:
        cases = [
            ("pyproject.toml", f'[build-system]\nrequires = [\n    "{tool}",\n]\n', True)
            for tool in ("Cython>=3", "maturin", "scikit-build-core", "setuptools-rust", "meson-python")
        ] + [
            ("pyproject.toml", '[project]\ndependencies = ["maturin"]\n', False),
            ("setup.py", "from setuptools import Extension\nmodules = [Extension('native', ['native.py'])]\n", True),
            ("setup.py", "extensions = cythonize(['native.py'])\n", True),
            ("setup.py", "# Legacy cythonize() example\nfrom setuptools import setup\nsetup()\n", False),
            ("tsconfig.json", "{}\n", True),
        ]
        for name, content, expected in cases:
            with self.subTest(name=name, content=content), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                (repo / name).write_text(content, encoding="utf-8")
                options = dict(task={}, execution_mode="code", repositories={"repo": repo},
                               snapshots={"repo": {name: "live", "src/app.py": "live"}})
                for prefix in ("", "src"):
                    policy = assess_backend_compile_requirement(
                        **options, scope_workspaces=[{"repository": "repo", "workspacePrefix": prefix}],
                    )
                    self.assertEqual(policy["required"], expected)
                (repo / name).unlink()
                options["snapshots"]["repo"][name] = None
                policy = assess_backend_compile_requirement(**options, scope_workspaces=None)
                self.assertFalse(policy["required"])

    def test_test_assets_do_not_count_as_production_markers(self) -> None:
        for filenames, expected in (
            (["backend/app.py", "backend/tests/fixtures/sample.c", "backend/tests/pom.xml"], "python"),
            (["backend/server.js", "backend/tests/foo.test.ts", "backend/vitest.config.ts"], "javascript"),
        ):
            for prefix in ("", "backend"):
                with self.subTest(filenames=filenames, prefix=prefix):
                    policy = assess_backend_compile_requirement(
                        task={}, execution_mode="code", snapshots={"repo": dict.fromkeys(filenames, "live")},
                        scope_workspaces=[{"repository": "repo", "workspacePrefix": prefix}],
                    )
                    self.assertFalse(policy["required"])
                    self.assertEqual(policy["stack"], expected)
        policy = assess_backend_compile_requirement(
            task={}, execution_mode="code", snapshots={"repo": {"backend/app.py": "live", "backend/e2e/driver.ts": "live"}},
            scope_workspaces=[{"repository": "repo", "workspacePrefix": "backend"}],
        )
        self.assertFalse(policy["required"])

    def test_windows_case_insensitive_scope_and_ancestor_paths(self) -> None:
        for compiled_path in ("Services/Backend/src/App.java", "Services/TSConfig.JSON"):
            options = dict(task={}, execution_mode="code",
                           snapshots={"repo": {"services/backend/app.py": "live", compiled_path: "live"}},
                           scope_workspaces=[{"repository": "repo", "workspacePrefix": "services/backend"}])
            with self.subTest(compiled=compiled_path):
                self.assertTrue(assess_backend_compile_requirement(**options, case_insensitive=True)["required"])
                self.assertFalse(assess_backend_compile_requirement(**options, case_insensitive=False)["required"])

    def test_inferred_prepare_skips_only_supported_argv_and_supersedes_pending_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, feature_dir, code = _workspace(Path(tmp))
            self._init_repo_files(code, {"app.py": "x = 1\n"})
            plan_path = feature_dir / "plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            plan["codeWorkspaces"] = {"default": str(code)}
            plan["batches"][0]["workspaceRef"] = "default"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            _refresh_parallel_pipeline(feature_dir)
            (workspace / ".autobizdevops" / "state.json").write_text(json.dumps({
                "alpha": {"feature": "alpha", "owner": "test", "checkpoint": "code_in_progress",
                          "stage": "", "iteration": "1", "updated_at": "2026-06-29 12:00:00"},
            }), encoding="utf-8")
            common = ["--workspace", str(workspace), "--feature", "alpha"]
            with patch.dict(os.environ, {"SESSION_ID": "python-dialogue"}):
                assigned = _run("next-code-batch", *common)
                self.assertEqual(assigned.returncode, 0, assigned.stdout + assigned.stderr)
                state = _start(workspace, code)
                self.assertFalse(state["productionCompileRequired"])
                run_args = [*common, "--run-id", state["runId"]]
                invalid = _run("prepare-compile", *run_args, "--execution-cwd", str(code / "missing"),
                               "--", "python", "-m", "compileall")
                self.assertEqual(json.loads(invalid.stdout)["error"], "compile_workspace_mismatch")
                prepare_args = [*run_args, "--execution-cwd", str(code), "--"]
                attempts = [json.loads(_run("prepare-compile", *prepare_args, "mvn", "compile").stdout)
                            for _ in range(2)]
                self.assertTrue(all(attempt["status"] == "prepared" for attempt in attempts))
                for argv in (["pytest"], ["jest"], ["vitest"], ["mvn", "test"], ["gradle", "test"],
                             ["go", "test"], ["cargo", "test"], ["python", "-m", "compileall", "$TARGET"]):
                    with self.subTest(argv=argv):
                        blocked = _run("prepare-compile", *prepare_args, *argv)
                        self.assertNotEqual(blocked.returncode, 0)
                        self.assertEqual(json.loads(blocked.stdout)["error"], "compile_command_not_production_only")
                for argv in ([], ["python3", "-m", "compileall", "."]):
                    skipped = _run("prepare-compile", *prepare_args, *argv)
                    self.assertEqual(skipped.returncode, 0, skipped.stdout + skipped.stderr)
                    self.assertEqual(json.loads(skipped.stdout)["status"], "skipped")
                recorded = _run("record-compile", *run_args, "--attempt-id", attempts[-1]["attemptId"],
                                "--exit-code", "0", "--log-exit-code", "0", "--output-file", str(code / "app.py"))
                self.assertEqual(json.loads(recorded.stdout)["error"], "compile_attempt_not_current")
                result = _run("inspect", *run_args, "--task-id", "T001", "--code-workspace", str(code))
                state = json.loads(result.stdout)["run"]
                self.assertNotIn("latestCompileAttemptId", state)
                self.assertEqual([attempt["status"] for attempt in state["compileAttempts"]], ["superseded_not_required"] * 2)
                self.assertEqual(state["compileSummary"]["status"], "not_required")
                self.assertEqual(state["integritySha256"], task_run_integrity_sha256(state))

                (code / "app.py").write_text("x = 2\n", encoding="utf-8")
                prepared = _run("prepare-compile", *prepare_args, "mvn", "compile")
                self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
                output = Path(tmp) / "compile.log"
                output.write_text("BUILD SUCCESS\n", encoding="utf-8")
                recorded = _run("record-compile", *run_args, "--attempt-id", json.loads(prepared.stdout)["attemptId"],
                                "--exit-code", "0", "--log-exit-code", "0", "--output-file", str(output))
                self.assertEqual(recorded.returncode, 0, recorded.stdout + recorded.stderr)
                result = _run("finish-implementation", *run_args, "--task-id", "T001", "--code-workspace", str(code))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                impl = next(row for row in read_records(stream_path(feature_dir)) if row.get("action") == "implementation")
                self.assertTrue(impl["productionCompileSkipped"])
                self.assertNotIn("productionCompileEvidenceId", impl)

    def test_runtime_guidance_and_compile_coverage_for_python_backend(self) -> None:
        with tempfile.TemporaryDirectory(prefix="py-guidance-") as tmp:
            workspace, feature_dir, code = _workspace(Path(tmp))
            self._init_repo_files(code, {
                "pyproject.toml": "[project]\nname='py-svc'\n",
                "service.py": "def ok():\n    return True\n",
            })
            _configure_defer_to_test_stages(feature_dir)
            created = create_run(
                workspace, "alpha", max_parallel=1, timeout_seconds=60,
                code_workspaces=[str(code)], task_card_id="Z990692-294",
            )
            parallel_id = created["runId"]
            worktree = Path(provision_parallel_worktree(workspace, "alpha", parallel_id, "B001")["worktreePath"])
            token = acquire_lease(workspace, "alpha", parallel_id, "B001", ttl_seconds=60)["ownerToken"]
            mark_batch(workspace, "alpha", parallel_id, "B001", "running", worktreePath=str(worktree))

            state = runner.start_task(
                workspace, "alpha", "T001", worktree,
                parallel_run_id=parallel_id, lease_token=token, workspace_ref="default",
            )
            self.assertFalse(state["productionCompileRequired"])
            context = {
                "workspace": workspace,
                "feature": "alpha",
                "runId": parallel_id,
                "batchId": "B001",
                "root": worktree,
                "stage": "code",
                "tasks": [{"id": "T001", "status": "in_progress", "workspaceRef": "default"}],
            }
            ops = bound_operations(context, token)
            self.assertFalse(any(op["action"] == "prepare_compile" for op in ops))
            finish_op = next(op for op in ops if op["action"] == "finish_implementation")
            self.assertEqual(finish_op["requires"], "current_sources_implemented")

            pom = worktree / "pom.xml"
            pom.write_text("<project/>\n", encoding="utf-8")
            inspection = runner._compile_inspection(state, {"id": "T001"})
            self.assertFalse(inspection["productionCompileRequired"])
            self.assertTrue(inspection["compileSummary"]["livePolicy"]["required"])
            self.assertEqual(inspection["integritySha256"], task_run_integrity_sha256(inspection))
            self.assertTrue(any(op["action"] == "prepare_compile" for op in bound_operations(context, token)))
            pom.unlink()

            (worktree / "service.py").write_text("def ok():\n    return False\n", encoding="utf-8")
            binding = dict(parallel_run_id=parallel_id, lease_token=token, workspace_ref="default")
            attempt = runner.prepare_compile(workspace, "alpha", "T001", worktree, state["runId"],
                                             argv=["mvn", "compile"], execution_cwd=worktree, **binding)
            output = Path(tmp) / "compile.log"
            output.write_text("BUILD SUCCESS\n", encoding="utf-8")
            runner.record_compile(workspace, "alpha", "T001", worktree, state["runId"], attempt_id=attempt["attemptId"],
                                  exit_code=0, log_exit_code=0, output_file=output, **binding)
            pending = runner.prepare_compile(workspace, "alpha", "T001", worktree, state["runId"],
                                             argv=["mvn", "compile"], execution_cwd=worktree, **binding)
            ok, finished = runner.finish_implementation(
                workspace, "alpha", "T001", worktree, state["runId"],
                no_code_change_why=None, supporting_files=[], **binding,
            )
            self.assertTrue(ok)
            self.assertNotIn("latestCompileAttemptId", finished)
            self.assertEqual(finished["compileAttempts"][-1]["attemptId"], pending["attemptId"])
            self.assertEqual(finished["compileAttempts"][-1]["status"], "superseded_not_required")
            self.assertEqual(finished["integritySha256"], task_run_integrity_sha256(finished))
            _assert_no_live_writers_or_git_locks(workspace, "alpha", parallel_id, "B001", worktree)
            coverage = compile_coverage(feature_dir, parallel_id, "B001", {"id": "T001"}, worktree)
            self.assertEqual(coverage["additionalCompile"], "not_required")
            self.assertEqual(coverage["compileSkippedReason"], "non_compiled_backend")
            self.assertEqual(coverage["detectedBackendStack"], "python")

            records = read_records(stream_path(feature_dir))
            implementation = next(row for row in records if row.get("evidenceId") == finished["implementationEvidenceId"])
            self.assertNotIn("productionCompileEvidenceId", implementation)
            for altered in ({"productionCompileSkipped": False}, {"taskId": "T002"}, {"runId": "another-run"}):
                without_skip = tuple({**row, **altered} if row is implementation else row for row in records)
                with patch("hooks.evidence_store.read_records", return_value=without_skip):
                    fallback = compile_coverage(feature_dir, parallel_id, "B001", {"id": "T001"}, worktree)
                self.assertEqual(fallback["additionalCompile"], "assess_if_needed")

            pom.write_text("<project/>\n", encoding="utf-8")
            fallback = compile_coverage(feature_dir, parallel_id, "B001", {"id": "T001"}, worktree)
            self.assertEqual(fallback["additionalCompile"], "assess_if_needed")
