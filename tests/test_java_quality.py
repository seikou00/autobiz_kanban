"""Java pre-compile gate, host protocol, and real formatter integration."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from hooks import java_quality as checks, task_runner as runner
from hooks.java_quality_check import preflight
from tests.test_task_runner import _workspace, _start

ROOT = Path(__file__).resolve().parents[1]
POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion><groupId>demo</groupId><artifactId>java</artifactId>
<version>1</version><build><plugins><plugin><groupId>com.diffplug.spotless</groupId>
<artifactId>spotless-maven-plugin</artifactId><version>2.30.0</version>
<configuration><java><trimTrailingWhitespace/><endWithNewline/></java></configuration>
</plugin></plugins></build></project>"""


class JavaQualityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws, self.feature, self.repo = _workspace(Path(temp.name).resolve())
        self.src = self.repo / "src/main/java"
        self.src.mkdir(parents=True)
        (self.repo / "pom.xml").write_text(POM)
        self.old = self.src / "Existing.java"
        self.old.write_bytes(b"class Existing {}   ")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "fixture"], cwd=self.repo, check=True)
        self.run_id = _start(self.ws, self.repo)["runId"]
        self.target = self.src / "Demo.java"
        self.report = self.feature / "java-checks.json"
        self.command = ["python", "-X", "utf8", str(ROOT / "hooks/task_runner.py"), "prepare-compile",
                        "--task-id", "T001", "--code-workspace", str(self.repo), "--run-id", self.run_id,
                        "--execution-cwd", str(self.repo), "--", "mvn", "compile"]
        self.env = {"PLUGIN_WORKSPACE": str(self.ws.parent), "PROJECT_DIR": self.ws.name, "FEATURE_ID": "alpha"}

    def payload(self):
        return {"tool_name": "execute", "tool_input": {"command": shlex.join(self.command), "cwd": str(self.repo)}}

    def hook(self):
        proc = subprocess.run([sys.executable, "-X", "utf8", ROOT / "hooks/java_quality_check.py"],
                              env={**os.environ, **self.env}, capture_output=True, text=True,
                              input=json.dumps(self.payload()), cwd=self.repo)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout else None

    def prepare(self, **kw):
        return runner.prepare_compile(self.ws, "alpha", "T001", self.repo, self.run_id,
                                      argv=["mvn", "compile"], execution_cwd=self.repo, **kw)

    def state(self):
        return runner._load_run(self.feature, "T001", self.run_id)[1]

    def result(self):
        return json.loads(self.report.read_text(encoding="utf-8"))

    def test_packaged_hook_includes_java_tools_and_licenses(self):
        from scripts.package_workspace import write_package
        archive = self.ws / "plugin.zip"
        write_package(archive, archive, {})
        with ZipFile(archive) as bundle:
            required = {"hooks/java_quality_check.py", "hooks/java_quality.py", "tools/java_checks/checkstyle.py",
                        "tools/java_checks/spotless.py", "tools/java/checkstyle.xml", "tools/java/spotless.xml",
                        "tools/java/cmbcodestyle.eclipse.xml", "tools/java/licenses/checkstyle-9.3-sources.jar",
                        "tools/java_checks/LICENSE", "tools/java/licenses/NOTICES.txt"}
            required.update("tools/java/" + row.split()[1] for row in
                            bundle.read("tools/java/SHA256SUMS").decode("ascii").splitlines())
            self.assertFalse(required.difference(bundle.namelist()))

    def test_plugin_without_java_does_not_look_clean(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.replace("<java><trimTrailingWhitespace/><endWithNewline/></java>", ""))
        with patch("tools.java_checks.spotless.maven") as run:
            with self.assertRaisesRegex(ValueError, "no Java configuration"):
                checks.run_module(pom, [self.target])
        run.assert_not_called()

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
            self.assertEqual(call.args[:2], (pom, "spotless:apply"))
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
            self.assertEqual(run.call_args.args[:2], (pom, "spotless:apply"))
            self.assertEqual(pom.read_bytes(), original)
            self.assertFalse((self.repo / "cmbcodestyle.eclipse.xml").exists())

    def test_maven_failure_retains_configuration_and_existing_style(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.split("<build>")[0] + "</project>")
        style = self.repo / "cmbcodestyle.eclipse.xml"
        style.write_bytes(b"<!-- custom -->")
        with patch("tools.java_checks.spotless.maven", side_effect=ValueError("Maven failed")):
            with self.assertRaisesRegex(ValueError, "Maven failed"):
                checks.run_module(pom, [self.target])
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

    @unittest.skipUnless(os.environ.get("TEST_JAVA_POST_HOOK") == "1", "needs JDK")
    def test_all_checkstyle_rules_without_maven(self):
        (self.repo / "pom.xml").unlink()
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
        with self.assertRaisesRegex(runner.TaskRunnerError, "JAVA_CHECKSTYLE_REPAIR_REQUIRED"):
            self.prepare()
        result = next(iter(self.result()["repositories"].values()))
        self.assertEqual(result["spotless"]["status"], "SKIPPED")
        self.assertEqual(result["checkstyle"]["status"], "FINDINGS")
        self.assertEqual({hit["rule"] for hit in self.result()["findings"]}, {
            "UnusedImports", "UnusedLocalVariable", "RedundantImport", "MultipleVariableDeclarations",
            "OneStatementPerLine", "EmptyStatement", "EmptyCatchBlock", "StringLiteralEquality",
            "SimplifyBooleanExpression", "SimplifyBooleanReturn", "CyclomaticComplexity",
            "NestedIfDepth", "NestedForDepth", "NestedTryDepth", "MethodLength", "ParameterNumber",
        })

    @unittest.skipUnless(os.environ.get("TEST_JAVA_POST_HOOK") == "1", "needs JDK and Maven")
    def test_host_formats_blocks_then_accepts_repair_before_compiling(self):
        self.target.write_bytes(b"import java.util.List;\nclass Demo {}    ")
        response = self.hook()
        self.assertEqual(response["decision"], "block", response)
        self.assertEqual(response["reason"], "JAVA_CHECKSTYLE_REPAIR_REQUIRED", response)
        self.assertIn("UnusedImports", response["additionalContext"])
        self.assertIn("Demo.java", response["additionalContext"])
        self.assertEqual(self.target.read_bytes(), b"import java.util.List;\nclass Demo {}\n")
        self.assertEqual(self.old.read_bytes(), b"class Existing {}   ")
        self.assertNotIn("compileAttempts", self.state())
        self.target.write_bytes(b"class Demo {}    ")
        self.assertIsNone(self.hook())
        self.assertEqual(self.target.read_bytes(), b"class Demo {}\n")
        self.assertNotIn("compileAttempts", self.state())
        with patch.object(checks, "check_task", side_effect=AssertionError("duplicate scan")):
            prepared = self.prepare()
        self.assertEqual(prepared["status"], "prepared")
        self.assertEqual(prepared["sourceDigest"], self.state()["javaQuality"]["sourceDigest"])
        self.assertEqual(self.result()["status"], "CLEAN")

    @unittest.skipUnless(os.environ.get("TEST_JAVA_POST_HOOK") == "1", "needs JDK and Maven")
    def test_install_and_apply_eclipse_style(self):
        pom = self.repo / "pom.xml"
        pom.write_text(POM.split("<build>")[0] + "</project>")
        source = b"class Demo{public void f(){System.out.println(1);}}\n"
        self.target.write_bytes(source)
        self.assertEqual(self.prepare()["status"], "prepared")
        self.assertNotEqual(self.target.read_bytes(), source)
        self.assertEqual(self.old.read_bytes(), b"class Existing {}   ")
        self.assertEqual(pom.read_bytes().count(b"spotless-maven-plugin"), 1)
        self.assertTrue((self.repo / "cmbcodestyle.eclipse.xml").is_file())
        self.assertFalse(subprocess.check_output(["git", "diff", "--cached"], cwd=self.repo))

    def test_registration_and_unrelated_commands(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text(encoding="utf-8"))
        matches = [hook for group in hooks["PreToolUse"] if group["matcher"] == "execute"
                   for hook in group["hooks"] if "java_quality_check.py" in hook["command"]]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["if"], "execute(*prepare-compile*)")
        for command in ("echo prepare-compile", "python /somewhere/task_runner.py prepare-compile",
                        "python hooks/task_runner.py record-compile", "mvn compile"):
            self.assertIsNone(preflight({"tool_input": {"command": command}}))
        self.assertFalse(self.report.exists())

    def test_non_java_and_test_files_do_not_trigger_tools(self):
        (self.repo / "README.md").write_text("hello")
        tests = self.repo / "src/test/java"
        tests.mkdir(parents=True)
        (tests / "DemoTest.java").write_text("class DemoTest {}")
        with patch.object(checks, "check_task") as scan:
            self.assertIsNone(self.hook())
            self.assertEqual(self.prepare()["status"], "prepared")
            scan.assert_not_called()
        self.assertFalse(self.report.exists())

    def test_only_current_run_and_declared_workspace_files(self):
        state = {"repositories": [{"id": "service", "snapshot": {"app/Old.java": "unchanged"}},
                                  {"id": "other", "snapshot": {}}],
                 "scopeWorkspaces": [{"repository": "service", "workspacePrefix": "app"},
                                     {"repository": "other", "workspacePrefix": ""}],
                 "resolvedScopePaths": ["service:app", "other:src"]}
        snapshots = {"service": {"app/Old.java": "unchanged", "app/Changed.java": "1", "Outside.java": "2",
                                 "app/Gone.java": None, "app/src/test/java/T.java": "3"},
                     "other": {"src/New.java": "4", "src2/Skip.java": "5"}}
        self.assertEqual(runner._java_sources(state, snapshots),
                         {"service": {"app/Changed.java": "1"}, "other": {"src/New.java": "4"}})

    def test_preflight_denied_for_mismatched_run(self):
        self.target.write_bytes(b"class Demo {}   ")
        self.command[self.command.index("--run-id") + 1] = "missing"
        with patch.dict(os.environ, self.env), patch.object(checks, "run_module") as fmt:
            self.assertIsNone(preflight(self.payload()))
            fmt.assert_not_called()
        self.assertNotIn("compileAttempts", self.state())

    def test_preflight_returns_compact_findings_and_stops_repeated_failures(self):
        self.target.write_bytes(b"class Demo {}")
        hits = [("src/main/java/Demo.java", i, 1, "UnusedImports", f"import-{i}") for i in range(1, 25)]
        with patch.dict(os.environ, self.env), patch.object(checks, "run_module"), patch.object(
            checks, "checkstyle", return_value=("9.3", hits, [])
        ):
            response = preflight(self.payload())
            self.assertEqual(response["decision"], "block")
            self.assertEqual(response["additionalContext"].count("[UnusedImports]"), 20)
            self.assertEqual(len(self.result()["findings"]), 24)
            self.assertEqual(preflight(self.payload())["reason"], "JAVA_CHECKSTYLE_REPAIR_STOPPED")
        self.assertNotIn("compileAttempts", self.state())

    def test_three_repairs_and_direct_runner_fallback(self):
        self.target.write_bytes(b"class Demo {}")
        with patch.object(checks, "run_module"), patch.object(checks, "checkstyle") as scan:
            for line in range(1, 5):
                scan.return_value = ("9.3", [("Demo.java", line, 1, "UnusedImports", "unused")], [])
                with self.assertRaises(runner.TaskRunnerError) as exc:
                    self.prepare()
                self.assertEqual(exc.exception.details["requiredAction"],
                                 "repair_java_and_retry_prepare_compile" if line <= 3 else "stop_and_report")
            self.assertNotIn("compileAttempts", self.state())
            self.target.write_bytes(b"class Demo { int i; }")
            scan.return_value = ("9.3", [], [])
            self.assertEqual(self.prepare()["status"], "prepared")

    def test_tool_failure_blocks_without_consuming_repair_round(self):
        self.target.write_bytes(b"class Demo {}")
        with patch.dict(os.environ, self.env), patch.object(checks, "run_module", side_effect=ValueError("No Maven")):
            response = preflight(self.payload())
        self.assertEqual(response["reason"], "JAVA_QUALITY_BLOCKED")
        self.assertIn("No Maven", response["additionalContext"])
        self.assertEqual(self.result()["attempt"], 0)
        self.assertNotIn("compileAttempts", self.state())

    def test_changed_source_invalidates_preflight(self):
        self.target.write_bytes(b"class Demo {}")
        with patch.object(checks, "run_module"), patch.object(checks, "checkstyle") as scan:
            scan.return_value = ("9.3", [], [])
            self.prepare(quality_only=True)
            self.target.write_bytes(b"class Demo { int i; }")
            self.prepare()
            self.assertEqual(scan.call_count, 2)

    def test_concurrent_source_change_during_check_blocks(self):
        self.target.write_bytes(b"class Demo {}")

        def edit(sources):
            self.target.write_bytes(b"class Demo { int i; }")
            return "9.3", [], []

        with patch.object(checks, "run_module"), patch.object(checks, "checkstyle", side_effect=edit):
            with self.assertRaisesRegex(runner.TaskRunnerError, "JAVA_QUALITY_BLOCKED"):
                self.prepare()
        self.assertNotIn("compileAttempts", self.state())
