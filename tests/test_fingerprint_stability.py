# -*- coding: utf-8 -*-
"""**代码指纹的行为** —— 内容变了要过期，提交了不该过期。

**为什么要有这些用例** —— 旧指纹把 ``HEAD`` 和 ``git status`` 也算进去，
于是「跑完测试再提交一次」（文件字节一个没变）指纹就变了，
证据被判「过期」，每轮都要手工绕过。现在指纹只看**文件内容**。

**跑法**::

    python -m unittest tests.test_fingerprint_stability -v
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import filters  # noqa: E402
from board_core.review import postverify  # noqa: E402


def _git(repo, args):
    process = subprocess.run(["git", "-C", repo] + list(args),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return process.stdout.decode("utf-8", "replace")


class FingerprintStabilityTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        _git(self.repo, ["init", "-q"])
        _git(self.repo, ["config", "user.email", "t@example.com"])
        _git(self.repo, ["config", "user.name", "tester"])
        self._write("a.txt", "hello\n")
        _git(self.repo, ["add", "."])
        _git(self.repo, ["commit", "-qm", "init"])

    def _write(self, name, text):
        path = os.path.join(self.repo, name)
        folder = os.path.dirname(path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_fingerprint_is_stable_after_commit(self):
        before = postverify.workspace_fingerprint(self.repo)
        _git(self.repo, ["add", "."])
        _git(self.repo, ["commit", "-qm", "second"])
        after = postverify.workspace_fingerprint(self.repo)
        self.assertEqual(before, after,
                         u"提交一次（内容没变）不该让指纹变化")

    def test_fingerprint_changes_when_content_changes(self):
        before = postverify.workspace_fingerprint(self.repo)
        self._write("a.txt", "changed\n")
        after = postverify.workspace_fingerprint(self.repo)
        self.assertNotEqual(before, after,
                            u"代码内容变了，指纹必须变")

    def test_fingerprint_changes_when_new_file_added(self):
        before = postverify.workspace_fingerprint(self.repo)
        self._write("b.txt", "new\n")
        after = postverify.workspace_fingerprint(self.repo)
        self.assertNotEqual(before, after)

    def test_fingerprint_is_stable_across_repeated_calls(self):
        first = postverify.workspace_fingerprint(self.repo)
        second = postverify.workspace_fingerprint(self.repo)
        self.assertEqual(first, second)

    def test_plugin_artifacts_do_not_change_fingerprint(self):
        """插件自己的产物目录不该参与「代码有没有变」的判断。

        **为什么要有这条** —— 项目目录就是仓库根时，每写一份证据、每落一次
        日志，仓库里就多出未跟踪文件，指纹每次都变，于是「验证之后代码又变了」
        这条提示会每条命令都报一遍，把真信号淹掉。
        """
        before = postverify.workspace_fingerprint(self.repo)
        self._write(".autobizdevops/features/F1/review/evidence/verification.json",
                    "{}\n")
        after = postverify.workspace_fingerprint(self.repo)
        self.assertEqual(before, after,
                         u"插件产物落进仓库不该让指纹变化")

    def test_plugin_artifact_paths_are_excluded(self):
        """``.autobizdevops/`` 与 ``.autobiz-ab-*`` 落在任意层级都算插件产物。"""
        cases = (
            ".autobizdevops/state.json",
            ".autobizdevops/features/F1/review/evidence/verification.json",
            "backend/.autobizdevops/logs/x.log",
            ".autobiz-ab-F1/src/main/java/A.java",
            "backend/.autobiz-ab-F1/pom.xml",
        )
        for path in cases:
            self.assertTrue(filters.is_plugin_artifact_path(path),
                            u"%s 该算插件产物" % path)
        for path in ("src/main/java/A.java", "app/autobizdevops/A.java",
                     "backend/.autobiz-abx/A.java"):
            self.assertFalse(filters.is_plugin_artifact_path(path),
                             u"%s 不该算插件产物" % path)

    def test_ab_worktree_does_not_change_fingerprint(self):
        """版本回归测试的临时 worktree 落在仓库里也不该改指纹。"""
        before = postverify.workspace_fingerprint(self.repo)
        self._write(".autobiz-ab-F1/pom.xml", "<project/>\n")
        after = postverify.workspace_fingerprint(self.repo)
        self.assertEqual(before, after,
                         u"临时 worktree 落进仓库不该让指纹变化")


if __name__ == "__main__":
    unittest.main()
