"""Exercise checkpoint persistence and Java checks with isolated plans and Git repos."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from board_core.state_store import load_state_json_records, write_state_records
from hooks.init_workspace import create_feature, init_workspace
from hooks import code_done_java_checks as checks, update_checkpoint

ROOT = Path(__file__).resolve().parents[1]
POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion><groupId>demo</groupId><artifactId>java</artifactId>
<version>1</version><build><plugins><plugin><groupId>com.diffplug.spotless</groupId>
<artifactId>spotless-maven-plugin</artifactId><version>2.30.0</version>
<configuration><java><trimTrailingWhitespace/><endWithNewline/></java></configuration>
</plugin></plugins></build></project>"""


class JavaPostHook(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.ws = root / "artifacts"
        self.ws.mkdir()
        init_workspace(self.ws)
        create_feature(self.ws, "alpha")
        self.env = {"PLUGIN_WORKSPACE": str(root), "PROJECT_DIR": self.ws.name, "FEATURE_ID": "alpha"}
        self.repo = root / "business code"
        self.src = self.repo / "src/main/java"
        self.src.mkdir(parents=True)
        self.git("init", "-q")
        (self.repo / "pom.xml").write_text(POM)
        self.commit()
        self.feature = self.ws / ".autobizdevops/features/alpha"
        self.report = self.feature / "java-checks.json"
        self.plan = self.feature / "plan.json"
        self.plan.write_text(json.dumps({"codeWorkspaces": {"app": str(self.repo)}}))
        self.set_checkpoint("plan_done")

    def set_checkpoint(self, checkpoint):
        records, _, _ = load_state_json_records(self.ws)
        records["alpha"]["checkpoint"] = checkpoint
        write_state_records(self.ws, records)

    def last_event(self):
        return json.loads((self.feature / "hooks.ndjson").read_text(encoding="utf-8").splitlines()[-1])

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c",
                                        "user.email=example@example.invalid", *args], cwd=self.repo)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "example")

    def advance(self, target, *args, rejected=False):
        output = io.StringIO()
        # Isolate the lifecycle gate from the real state transition and post-hook.
        with patch.dict(os.environ, self.env), redirect_stdout(output), patch.object(
            update_checkpoint, "validate_lifecycle", return_value=["gate failed"] if rejected else []
        ):
            result = update_checkpoint.main(["--json", "--checkpoint", target, *args])
        self.assertEqual(result, int(rejected), output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["ok"], not rejected)

    def result(self):
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["errors"], [])
        return report["repositories"][str(self.repo)]

    def test_packaged_hook_includes_java_tools_and_licenses(self):
        from scripts.package_workspace import write_package
        archive = self.ws / "plugin.zip"
        write_package(archive, archive, {})
        with ZipFile(archive) as bundle:
            required = {"hooks/code_done_java_checks.py", "tools/java_checks/checkstyle.py",
                        "tools/java_checks/spotless.py", "tools/java/checkstyle.xml", "tools/java/spotless.xml",
                        "tools/java/cmbcodestyle.eclipse.xml", "tools/java/licenses/checkstyle-9.3-sources.jar",
                        "tools/java_checks/LICENSE", "tools/java/licenses/NOTICES.txt"}
            required.update("tools/java/" + row.split()[1] for row in
                            bundle.read("tools/java/SHA256SUMS").decode("ascii").splitlines())
            self.assertFalse(required.difference(bundle.namelist()))

    def test_no_change_and_dry_run(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.split("<build>")[0] + "</project>")
        original = pom.read_bytes()
        self.advance("code_in_progress", "--dry-run")
        self.assertFalse(self.report.exists())
        (self.src / "Existing.java").write_text("class Existing {}\n")
        self.advance("code_in_progress")
        before = self.report.read_bytes()
        self.advance("code_done", "--dry-run")
        self.assertEqual(self.report.read_bytes(), before)
        self.advance("code_done")
        self.assertEqual(self.result()["files"], {})
        self.assertEqual(self.result()["checkstyle"]["status"], "SKIPPED")
        self.assertEqual(self.result()["spotless"]["status"], "SKIPPED")
        self.assertEqual(pom.read_bytes(), original)
        self.assertFalse((self.repo / "cmbcodestyle.eclipse.xml").exists())

    def test_duplicate_entry_preserves_baseline(self):
        self.advance("code_in_progress")
        before = self.report.read_bytes()
        (self.src / "New.java").write_text("class New {}")
        self.advance("code_in_progress")
        self.assertEqual(self.report.read_bytes(), before)

    def test_runner_timeout_only_recovered_after_persistence(self):
        from hooks.task_runner import _code_dialogue_checkpoint
        self.set_checkpoint("code_in_progress")
        with patch("hooks.task_runner.subprocess.run", side_effect=subprocess.TimeoutExpired("checkpoint", 600)):
            with self.assertRaises(subprocess.TimeoutExpired):
                _code_dialogue_checkpoint(self.ws, "alpha", "code_done")
            with patch("board_core.state.load_state_rows", side_effect=[
                {"alpha": "code_in_progress"}, {"alpha": "code_done"}
            ]):
                _code_dialogue_checkpoint(self.ws, "alpha", "code_done")
        self.assertEqual(self.last_event()["eventStatus"], "warning")

    def test_multiple_commits_and_dirty_at_entry(self):
        old = self.src / "Old.java"
        old.write_text("class Old {}\n")
        self.advance("code_in_progress")
        (self.src / "First.java").write_text("class First {}\n")
        self.commit()
        (self.src / "Second.java").write_text("class Second {}\n")
        self.commit()
        (self.src / "New.java").write_text("class New {}\n")
        baseline = self.result()
        files = checks.sources(self.repo, {Path(".")}, baseline["base"], baseline["dirty"])
        self.assertEqual({Path(k).name for k in files}, {"First.java", "Second.java", "New.java"})
        self.assertNotIn("src/main/java/Old.java", files)

    def test_independent_failures(self):
        with patch.object(checks, "checkstyle", side_effect=ValueError("No Java")), \
             patch.object(checks, "run_module", return_value=["format mismatch"]):
            result = checks.scan(self.repo, {"src/main/java/F.java": "test"})
        self.assertEqual(result["checkstyle"]["status"], "BLOCKED")
        self.assertEqual(result["spotless"]["status"], "FINDINGS")
        with patch.object(checks, "checkstyle", return_value=("9.3", [], [])), \
             patch.object(checks, "run_module", side_effect=ValueError("No Maven")):
            result = checks.scan(self.repo, {"src/main/java/F.java": "test"})
        self.assertEqual(result["checkstyle"]["status"], "CLEAN")
        self.assertEqual(result["spotless"]["status"], "BLOCKED")

    def test_missing_workspaces_does_not_look_clean(self):
        self.plan.write_text("{}")
        self.advance("code_in_progress")
        self.advance("code_done")
        self.assertIn("Missing codeWorkspaces", self.report.read_text(encoding="utf-8"))
        self.assertEqual(self.last_event()["eventStatus"], "warning")

    def test_rejected_transition_does_not_run_checks(self):
        self.advance("code_in_progress")
        before = self.report.read_bytes()
        self.advance("code_done", rejected=True)
        self.assertEqual(self.report.read_bytes(), before)

    def test_multiple_workspaces_and_nested_module_scope(self):
        second = self.ws.parent / "second"
        second.mkdir()
        subprocess.run(["git", "clone", "-q", self.repo, second], check=True)
        self.plan.write_text(json.dumps({"codeWorkspaces": {"app": str(self.src), "other": str(second)}}))
        self.advance("code_in_progress")
        (self.repo / "Outside.java").write_text("class Outside {}")
        (self.src / "Inside.java").write_text("class Inside {}")
        (second / "New.java").write_text("class New {}")
        with patch.object(checks, "checkstyle", return_value=("9.3", [], [])), patch.object(
            checks, "run_module", return_value=[]
        ):
            self.advance("code_done")
        repos = json.loads(self.report.read_text(encoding="utf-8"))["repositories"]
        self.assertEqual(list(repos[str(self.repo)]["files"]), ["src/main/java/Inside.java"])
        self.assertEqual(list(repos[str(second)]["files"]), ["New.java"])

    def test_scan_failure_keeps_committed_state_and_json(self):
        self.advance("code_in_progress")
        with patch.object(checks, "after_checkpoint", side_effect=OSError("scan failed")):
            self.advance("code_done")
        self.assertEqual(load_state_json_records(self.ws)[0]["alpha"]["checkpoint"], "code_done")
        self.assertEqual(self.last_event()["eventId"], "java-checks")
        self.assertEqual(self.last_event()["eventStatus"], "warning")

    def test_plugin_without_java_does_not_look_clean(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.replace("<java><trimTrailingWhitespace/><endWithNewline/></java>", ""))
        with patch("tools.java_checks.spotless.maven") as run:
            result = checks.scan_spotless(self.repo, ["src/main/java/Demo.java"])
        run.assert_not_called()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("no Java configuration", result["errors"][0]["error"])

    def test_config_is_persistent_and_idempotent(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.split("<build>")[0] + "</project>")
        style = self.repo / "cmbcodestyle.eclipse.xml"
        target = self.src / "Demo.java"
        target.write_bytes(b"class Demo {}")
        with patch("tools.java_checks.spotless.maven", return_value="") as run:
            checks.run_module(pom, [target])
            installed = pom.read_bytes()
            self.assertEqual(style.read_bytes(), (ROOT / "tools/java" / style.name).read_bytes())
            style.write_text("<!-- local customization -->")
            checks.run_module(pom, [target])
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.args[:2], (pom, "spotless:check"))
            self.assertTrue(call.args[2].startswith("-DspotlessFiles="))
        self.assertEqual(pom.read_bytes(), installed)
        self.assertEqual(installed.count(b"spotless-maven-plugin"), 1)
        self.assertEqual(style.read_text(), "<!-- local customization -->")
        self.assertFalse(list(self.repo.glob(".kanban-spotless-*.xml")))

    def test_insert_keeps_comments_namespaces_and_newlines(self):
        pom = self.repo / "pom.xml"
        for section in ("<build />", "<build><plugins/></build>",
                        "<build><plugins><plugin><artifactId>existing</artifactId></plugin></plugins></build>"):
            with self.subTest(section=section):
                head = ('<?xml version="1.0" encoding="UTF-8"?>\r\n'
                        '<project xmlns="http://maven.apache.org/POM/4.0.0">\r\n'
                        '  <!-- 保留注释和 </plugins> -->\r\n'
                        '  <name><![CDATA[a & b]]></name>\r\n').encode()
                pom.write_bytes(head + b"  " + section.encode() + b"\r\n</project>\r\n")
                with patch("tools.java_checks.spotless.maven", return_value=""):
                    checks.run_module(pom, [self.src / "Demo.java"])
                written = pom.read_bytes()
                self.assertTrue(written.startswith(head))
                self.assertNotIn(b"\n", written.replace(b"\r\n", b""))
                self.assertNotIn(b"ns0:", written)
                plugins = ET.fromstring(written).findall("{*}build/{*}plugins/{*}plugin")
                expected = ["existing"] if "existing" in section else []
                self.assertEqual([p.findtext("{*}artifactId") for p in plugins],
                                 expected + ["spotless-maven-plugin"])

    def test_existing_and_inherited_config_is_not_duplicated(self):
        pom = self.repo / "pom.xml"
        child = POM.split("<build>")[0] + "<parent/></project>"

        def invoke(path, goal, arg):
            if goal.endswith(":effective-pom"):
                Path(arg.split("=", 1)[1]).write_text(POM)
            return ""

        for contents in (POM, child):
            pom.write_text(contents)
            original = pom.read_bytes()
            with patch("tools.java_checks.spotless.maven", side_effect=invoke) as run:
                checks.run_module(pom, [self.src / "Demo.java"])
            self.assertEqual(run.call_args.args[:2], (pom, "spotless:check"))
            self.assertEqual(pom.read_bytes(), original)
            self.assertFalse((self.repo / "cmbcodestyle.eclipse.xml").exists())

    def test_maven_failure_retains_configuration_and_existing_style(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.split("<build>")[0] + "</project>")
        style = self.repo / "cmbcodestyle.eclipse.xml"
        style.write_bytes(b"<!-- custom -->")
        with patch("tools.java_checks.spotless.maven", side_effect=ValueError("Maven failed")):
            result = checks.scan_spotless(self.repo, ["src/main/java/Demo.java"])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn(b"spotless-maven-plugin", pom.read_bytes())
        self.assertEqual(style.read_bytes(), b"<!-- custom -->")

    def test_concurrent_edit_is_kept(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.split("<build>")[0] + "</project>")
        edited = pom.read_bytes() + b"\n<!-- concurrent edit -->"
        def edit_during_resolution(path, project):
            path.write_bytes(edited)

        with patch("tools.java_checks.spotless.existing_plugin", side_effect=edit_during_resolution):
            with self.assertRaisesRegex(ValueError, "Concurrent change"):
                checks.run_module(pom, [self.src / "Demo.java"])
        self.assertEqual(pom.read_bytes(), edited)
        self.assertFalse((self.repo / "cmbcodestyle.eclipse.xml").exists())

    def test_missing_baseline_is_not_clean(self):
        self.set_checkpoint("code_in_progress")
        self.advance("code_done")
        self.assertIn("Missing baseline", self.report.read_text(encoding="utf-8"))
        self.assertEqual(self.last_event()["eventStatus"], "warning")

    def test_corrupt_baseline_is_replaced_with_warning(self):
        self.advance("code_in_progress")
        self.report.write_text("{")
        self.advance("code_done")
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["checkpoint"], "code_done")
        self.assertIn("Missing baseline", report["errors"][0])
        self.assertEqual(self.last_event()["eventStatus"], "warning")

    @unittest.skipUnless(os.environ.get("TEST_JAVA_POST_HOOK") == "1", "needs JDK")
    def test_all_checkstyle_rules_without_maven(self):
        (self.repo / "pom.xml").unlink()
        self.advance("code_in_progress")
        code = """import java.lang.String;
import java.util.List;
class Sample {
    boolean logic(String s, boolean a) {
        int x = 0, y = 3;
        x++; y++;
        if (a);
        if (s == "ok") {
            if (a) {
                if (a == true) { x++; }
            }
        }
        try {
            try { x++; } catch (Exception e) {}
        } catch (Exception e) {}
        for (;;) {
            for (;;) {
                for (;;) { break; }
                break;
            }
            break;
        }
        if (a) { return true; } else { return false; }
    }
    void big(int a, int b, int c, int d, int e, int f, int g, int h) {
        int unused = 5;
""" + "        if (a > 0) { a--; }\n" * 60 + "    }\n}\n"
        (self.src / "Sample.java").write_text(code)
        self.advance("code_done")
        result = self.result()
        self.assertEqual(result["spotless"]["status"], "SKIPPED")
        self.assertEqual(result["checkstyle"]["status"], "FINDINGS")
        self.assertEqual({hit["rule"] for hit in result["checkstyle"]["findings"]}, {
            "UnusedImports", "UnusedLocalVariable", "RedundantImport", "MultipleVariableDeclarations",
            "OneStatementPerLine", "EmptyStatement", "EmptyCatchBlock", "StringLiteralEquality",
            "SimplifyBooleanExpression", "SimplifyBooleanReturn", "CyclomaticComplexity",
            "NestedIfDepth", "NestedForDepth", "NestedTryDepth", "MethodLength", "ParameterNumber",
        })

    @unittest.skipUnless(os.environ.get("TEST_JAVA_POST_HOOK") == "1", "needs JDK and Maven")
    def test_real_check_installs_plugin_without_changing_source(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.split("<build>")[0] + "</project>")
        self.advance("code_in_progress")
        path = self.src / "Demo.java"
        source = b"class Demo{public void f(){int a=1;}}\n"
        path.write_bytes(source)
        self.advance("code_done")
        result = self.result()["spotless"]
        self.assertEqual(result["status"], "FINDINGS", result)
        self.assertIn("Demo.java", result["findings"][0]["details"])
        self.assertEqual(path.read_bytes(), source)
        installed = pom.read_bytes()
        self.assertEqual(installed.count(b"spotless-maven-plugin"), 1)
        self.assertTrue((self.repo / "cmbcodestyle.eclipse.xml").is_file())
        self.assertTrue(checks.run_module(pom, [path]))
        self.assertEqual(pom.read_bytes(), installed)
        self.assertEqual(path.read_bytes(), source)
        self.assertFalse(self.git("diff", "--cached"))
        self.assertFalse(list(self.repo.glob(".kanban-spotless-*.xml")))

    @unittest.skipUnless(os.environ.get("TEST_JAVA_POST_HOOK") == "1", "needs JDK and Maven")
    def test_real_tools_read_only(self):
        self.advance("code_in_progress")
        path = self.src / "Demo.java"
        path.write_bytes(b"import java.util.List;\nclass Demo {}    ")
        self.commit()
        before = path.read_bytes()
        self.advance("code_done")
        result = self.result()
        self.assertEqual(result["checkstyle"]["findings"][0]["rule"], "UnusedImports")
        self.assertEqual(result["spotless"]["status"], "FINDINGS", result)
        self.assertIn("Demo.java", result["spotless"]["findings"][0]["details"])
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.git("diff", "--cached"))
        self.assertEqual(self.last_event()["eventStatus"], "warning")

    @unittest.skipUnless(os.environ.get("TEST_JAVA_POST_HOOK") == "1", "needs JDK and Maven")
    def test_real_clean(self):
        # A pre-existing violation in the same module must stay outside both scans.
        (self.src / "Old.java").write_bytes(b"import java.util.List;\nclass Old {}    ")
        self.advance("code_in_progress")
        (self.src / "Ok.java").write_bytes(b"class Ok {}\n")
        self.advance("code_done")
        result = self.result()
        for tool in ("checkstyle", "spotless"):
            self.assertEqual(result[tool]["status"], "CLEAN", result)
