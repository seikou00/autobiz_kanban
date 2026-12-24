# -*- coding: utf-8 -*-
"""**这一轮新东西的回归护栏** —— 场景走脚本，纯逻辑走单测。

这一轮改动（节点归属分流、探针时效、凭据统一、影响分析收窄、
页面/库两套命名空间……）的验证点是**端到端场景**：要起真的本地 HTTP
服务、写真的产物文件、比对真的报告内容。逐条抄成单测只会让单测文件
越滚越大（项目规则），所以断言留在 ``diagnostics/repro_*.py`` 里，
这里用两个用例把它们挂进 ``python -m unittest discover``：

- ``diagnostics/repro_runtime_issues.py`` —— 本轮事故清单里的插件缺陷；
- ``diagnostics/repro_node_scope.py`` —— 节点越界（runtime 去补 e2e 产物）。

两个脚本失败时退出码非 0，这里直接把它的输出尾巴带进报错信息。

另外附了 ``GitStateContentTests`` —— 「仓库状态」这条逻辑既要用**真 git
仓库**跑，又得盯住耗时（曾经一个改动文件起三次 git，门禁因此要等几十秒），
单测里正好两样都能测。
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIAGNOSTICS = os.path.join(ROOT, "diagnostics")


def _run(script_name, extra_env=None):
    """跑一个复现脚本 → ``(是否通过, 输出尾巴)``。"""
    path = os.path.join(DIAGNOSTICS, script_name)
    if not os.path.exists(path):
        return False, u"复现脚本不存在：%s" % path
    env = dict(os.environ)
    env.update(extra_env or {})
    process = subprocess.run(
        [sys.executable, "-X", "utf8", path],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    output = process.stdout.decode("utf-8", "replace")
    tail = u"\n".join(output.splitlines()[-12:])
    return process.returncode == 0, tail


class RegressionScenarioTests(unittest.TestCase):
    """复现脚本当单测跑 —— 失败信息里带脚本输出。"""

    def test_runtime_issues_scenario(self):
        passed, tail = _run("repro_runtime_issues.py")
        self.assertTrue(passed, u"事故复现脚本没过：\n%s" % tail)

    def test_node_scope_scenario(self):
        # **跳过「改动前对照组」** —— 那一步是事故叙事（拿基线提交里的旧版
        # hook 跑一遍），不是回归门禁；它要跑单独跑复现脚本。
        passed, tail = _run("repro_node_scope.py",
                            {"AUTODEV_SKIP_BASELINE": "1"})
        self.assertTrue(passed, u"节点越界复现脚本没过：\n%s" % tail)


class GitStateContentTests(unittest.TestCase):
    """**「内容没变的文件不算改动」** —— 而且要算得够快。

    ``git status`` 按 stat 缓存报「可能变了」，改过时间戳、内容又改回去的
    文件也会报 M。以前插件一个文件起三个 git 子进程去核内容，
    改动文件一多，**每次 Stop 门禁都要等几十秒**；现在一次算完整仓库。
    """

    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="autodev-gitstate-")
        self._git("init")
        self._git("config", "user.email", "t@example.com")
        self._git("config", "user.name", "t")
        self._write("a.txt", "one\n")
        self._git("add", "a.txt")
        self._git("commit", "-m", "init")
        sys.path.insert(0, ROOT)
        from board_core.review import scan
        self.scan = scan

    def tearDown(self):
        shutil.rmtree(self.repo, ignore_errors=True)

    def _git(self, *args):
        subprocess.run(["git"] + list(args), cwd=self.repo,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _write(self, name, text):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_touched_but_unchanged_file_is_not_dirty(self):
        path = os.path.join(self.repo, "a.txt")
        os.utime(path, (time.time() + 60, time.time() + 60))
        state = self.scan.git_state(self.repo)
        self.assertEqual(state["dirtyFiles"], 0, u"内容没变不该算改动")
        self.assertFalse(state["dirty"])

    def test_content_change_counts_as_dirty(self):
        self._write("a.txt", "two\n")
        state = self.scan.git_state(self.repo)
        self.assertEqual(state["dirtyFiles"], 1)
        self.assertTrue(state["dirty"])

    def test_staged_change_counts_as_dirty_even_if_worktree_reverted(self):
        self._write("a.txt", "staged\n")
        self._git("add", "a.txt")
        self._write("a.txt", "one\n")
        state = self.scan.git_state(self.repo)
        self.assertEqual(state["dirtyFiles"], 1,
                         u"index 与 HEAD 不同也算未提交改动")

    def test_git_state_is_fast_on_many_dirty_files(self):
        for index in range(20):
            self._write("f%d.txt" % index, "changed %d\n" % index)
        start = time.time()
        state = self.scan.git_state(self.repo)
        elapsed = time.time() - start
        self.assertEqual(state["dirtyFiles"], 20)
        self.assertLess(elapsed, 10.0,
                        u"20 个改动文件算了 %.1fs —— 又回到「一个文件三次 git」了？" % elapsed)


if __name__ == "__main__":
    unittest.main()
