# -*- coding: utf-8 -*-
"""**版本回归测试启动方式判定 / 启动产物判定** 的单测 —— 只测判定，不测端到端流程。

**这个文件为什么存在**：插件在真实项目上跑出过两起**确定性误判**（不是被测
工程的问题，是插件自身的问题）：

1. **启动方式只取首个可执行名** —— ``mvn -q -DskipTests package && java -jar
   target/app.jar`` 被判成 ``maven`` → 版本回归测试认为「启动方式的端口覆盖机制
   未知」→ **整类作废、服务一个都不起**；
2. **jar 产物判定被引号参数打乱** —— ``java -Dexec.args="java -jar foo" -jar
   target/app.jar`` 里的引号没配对，``-jar`` 命中**引号里那个**，jar 路径
   取成 ``foo`` → 误报「可运行 jar 不存在」，而 jar 实际存在。

**跑法**::

    py -3 -m unittest tests.test_ab_launch_judge -v

不依赖网络、不依赖真实项目目录、不往仓库里写文件（临时目录用 ``tempfile``）。
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import launch_overrides  # noqa: E402


def _load_ab_compare_module():
    """``hooks/ab_compare.py`` 不是包里的模块，按文件路径加载。"""
    path = os.path.join(PLUGIN_ROOT, "hooks", "ab_compare.py")
    spec = importlib.util.spec_from_file_location("ab_compare_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestClassify(unittest.TestCase):
    """``launch_overrides.classify`` —— 分段判定，别退回单 token。"""

    def test_maven_then_java_jar_is_not_maven(self):
        kind = launch_overrides.classify(
            "mvn -q -DskipTests package && java -jar target/app.jar")
        self.assertNotEqual(kind, "maven")
        self.assertEqual(kind, "java-jar")

    def test_single_jar_command_unchanged(self):
        """回归：单段命令的判定结果不能变。"""
        self.assertEqual(
            launch_overrides.classify("java -jar target/app.jar"), "java-jar")

    def test_spring_boot_mvn_unchanged(self):
        """回归：``mvn spring-boot:run`` 仍判成 spring-boot-mvn。"""
        self.assertEqual(
            launch_overrides.classify("mvn spring-boot:run"), "spring-boot-mvn")

    def test_plain_maven_unchanged(self):
        self.assertEqual(launch_overrides.classify("mvn clean package"), "maven")

    def test_node_unchanged(self):
        self.assertEqual(launch_overrides.classify("npm run dev"), "node")

    def test_semicolon_segment(self):
        self.assertEqual(
            launch_overrides.classify("mvn package; java -jar target/app.jar"),
            "java-jar")

    def test_or_segment(self):
        self.assertEqual(
            launch_overrides.classify("mvn package || java -jar target/app.jar"),
            "java-jar")

    def test_quoted_separator_is_not_a_separator(self):
        """引号里的 ``&&`` 不是分段符 —— 整条命令仍按一段判。"""
        self.assertEqual(
            launch_overrides.classify(
                'java -Dexec.args="a && b" -jar target/app.jar'),
            "java-jar")

    def test_last_java_segment_wins(self):
        self.assertEqual(
            launch_overrides.classify(
                "java -jar first.jar && java -jar target/app.jar"),
            "java-jar")

    def test_command_segments_keeps_order(self):
        self.assertEqual(
            launch_overrides.command_segments("mvn package && java -jar a.jar"),
            ["mvn package", "java -jar a.jar"])


class TestCommandTokens(unittest.TestCase):
    """``ab_compare._command_tokens`` —— 引号必须成对。"""

    def setUp(self):
        self.module = _load_ab_compare_module()

    def test_quoted_d_argument_does_not_break_tokens(self):
        tokens = self.module._command_tokens(
            'java -Dexec.args="java -jar foo" -jar target/app.jar')
        self.assertIn("target/app.jar", tokens)
        self.assertIn("-jar", tokens)
        # 引号里的 -jar 不是独立 token（否则会抢走真正的 -jar）
        self.assertNotIn("foo", tokens)

    def test_jar_path_takes_the_real_jar(self):
        tokens = self.module._command_tokens(
            'java -Dexec.args="java -jar foo" -jar target/app.jar')
        self.assertEqual(self.module._jar_path(tokens), "target/app.jar")

    def test_quoted_jar_path_keeps_spaces(self):
        tokens = self.module._command_tokens(
            'java -jar "target/my apps/app.jar"')
        self.assertEqual(self.module._jar_path(tokens), "target/my apps/app.jar")


class TestClasspathSplit(unittest.TestCase):
    """``ab_compare._split_classpath`` —— ``;`` 与 ``:`` 都算分隔符。"""

    def setUp(self):
        self.module = _load_ab_compare_module()

    def test_semicolon_and_colon_both_split(self):
        self.assertEqual(self.module._split_classpath("a;b"), ["a", "b"])
        self.assertEqual(self.module._split_classpath("a:b"), ["a", "b"])

    def test_windows_drive_is_protected(self):
        self.assertEqual(
            self.module._split_classpath("C:\\libs\\a.jar;D:\\libs\\b.jar"),
            ["C:\\libs\\a.jar", "D:\\libs\\b.jar"])


class TestArtifactProblem(unittest.TestCase):
    """``ab_compare._artifact_problem`` —— 产物存在性判定。"""

    def setUp(self):
        self.module = _load_ab_compare_module()
        self.cwd = tempfile.mkdtemp(prefix="ab-launch-judge-")
        self.addCleanup(shutil.rmtree, self.cwd, True)
        os.makedirs(os.path.join(self.cwd, "target", "classes"))
        with open(os.path.join(self.cwd, "target", "app.jar"), "wb") as handle:
            handle.write(b"stub")

    def test_quoted_d_argument_does_not_report_missing_jar(self):
        problem = self.module._artifact_problem(
            'java -Dexec.args="java -jar foo" -jar target/app.jar',
            self.cwd, u"基线")
        self.assertEqual(problem, "")

    def test_missing_jar_reports_the_real_path(self):
        problem = self.module._artifact_problem(
            'java -Dexec.args="java -jar foo" -jar target/missing.jar',
            self.cwd, u"基线")
        self.assertIn("missing.jar", problem)
        self.assertNotIn("foo", problem)

    def test_classpath_with_colon_separator_found(self):
        problem = self.module._artifact_problem(
            'java -cp "target/classes:lib/*" com.example.Main',
            self.cwd, u"新实例")
        self.assertEqual(problem, "")

    def test_classpath_with_semicolon_separator_found(self):
        problem = self.module._artifact_problem(
            'java -cp "target/classes;lib/*" com.example.Main',
            self.cwd, u"新实例")
        self.assertEqual(problem, "")

    def test_classpath_without_artifact_mentions_baseline_build(self):
        problem = self.module._artifact_problem(
            'java -cp "target/missing:lib/*" com.example.Main',
            self.cwd, u"基线")
        self.assertIn(u"构建产物", problem)


if __name__ == "__main__":
    unittest.main()
