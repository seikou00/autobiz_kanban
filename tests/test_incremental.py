# -*- coding: utf-8 -*-
"""**增量重算** —— 「输入没变就别重算」的回归。

覆盖四件事：

1. 指纹命中 → 复用上次的结果（不重算）；
2. 输入变了 → 必须重算（**不能漏检**）；
3. 状态文件坏了 / 指纹判不出来 → 一律重算；
4. 交付模型的缓存：输入没变就复用，变了就重建。

只用标准库，要求 Python 3.7+。
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.review import incremental  # noqa: E402


class _Feature(object):
    """一个空的特性目录（只要有 ``review/`` 就够）。"""

    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.feature_dir = os.path.join(self.root, "features", "F")
        os.makedirs(os.path.join(self.feature_dir, "review"), exist_ok=True)

    def write(self, rel, content):
        path = os.path.join(self.feature_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with io.open(path, "w", encoding="utf-8") as handle:
            handle.write(content)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)

    def test_文件变了指纹就变(self):
        """**大小不变**地改内容，指纹也必须变。

        只靠「大小 + mtime_ns」会漏检：同一刻钟内改内容且大小不变时，
        两次写入可能落在**同一个** mtime 粒度里 → 指纹纹丝不动 → 门禁被绕过。
        （实测踩过：``{"v":1}`` 改成 ``{"v":2}``，同样 8 字节。）
        """
        self.f.write("review/evidence/a.json", '{"v":1}')
        before = incremental.feature_fingerprint(self.f.feature_dir)
        self.f.write("review/evidence/a.json", '{"v":2}')  # 同样 8 字节
        after = incremental.feature_fingerprint(self.f.feature_dir)
        self.assertNotEqual(before, after)

    def test_系统产物只记存在性(self):
        """报告页被重写**不该**让指纹变（否则每轮都重算）。"""
        self.f.write("review/evidence/a.json", '{"v":1}')
        before = incremental.feature_fingerprint(self.f.feature_dir)
        self.f.write("review.html", "<html>第一次</html>")
        created = incremental.feature_fingerprint(self.f.feature_dir)
        self.f.write("review.html", "<html>第二次</html>")
        rewritten = incremental.feature_fingerprint(self.f.feature_dir)
        # 内容变了不影响指纹 —— 但**第一次出现**（存在性变了）要影响。
        self.assertEqual(created, rewritten)
        self.assertNotEqual(before, created)

    def test_系统产物被删了指纹要变(self):
        self.f.write("review.html", "<html></html>")
        before = incremental.feature_fingerprint(self.f.feature_dir)
        os.remove(os.path.join(self.f.feature_dir, "review.html"))
        self.assertNotEqual(before, incremental.feature_fingerprint(self.f.feature_dir))

    def test_缓存文件不影响指纹(self):
        self.f.write("review/evidence/a.json", '{"v":1}')
        before = incremental.feature_fingerprint(self.f.feature_dir)
        self.f.write("review/.incremental-state.json", '{"x":1}')
        self.assertEqual(before, incremental.feature_fingerprint(self.f.feature_dir))


class CachedTests(unittest.TestCase):
    def setUp(self):
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)

    def test_指纹命中就复用(self):
        calls = []

        def builder():
            calls.append(1)
            return {"n": len(calls)}

        value, reused = incremental.cached(
            self.f.feature_dir, "k", "fp-1", builder)
        self.assertFalse(reused)
        value, reused = incremental.cached(
            self.f.feature_dir, "k", "fp-1", builder)
        self.assertTrue(reused)
        self.assertEqual(value, {"n": 1})
        self.assertEqual(len(calls), 1)

    def test_指纹变了就重算(self):
        calls = []

        def builder():
            calls.append(1)
            return {"n": len(calls)}

        incremental.cached(self.f.feature_dir, "k", "fp-1", builder)
        value, reused = incremental.cached(
            self.f.feature_dir, "k", "fp-2", builder)
        self.assertFalse(reused)
        self.assertEqual(value, {"n": 2})

    def test_状态文件坏了按指纹失效处理(self):
        calls = []

        def builder():
            calls.append(1)
            return {"n": len(calls)}

        incremental.cached(self.f.feature_dir, "k", "fp-1", builder)
        self.f.write("review/.incremental-state.json", "{ 这不是 JSON")
        value, reused = incremental.cached(
            self.f.feature_dir, "k", "fp-1", builder)
        self.assertFalse(reused)
        self.assertEqual(value, {"n": 2})

    def test_指纹为空一律重算(self):
        calls = []

        def builder():
            calls.append(1)
            return {"n": len(calls)}

        value, reused = incremental.cached(self.f.feature_dir, "k", "", builder)
        self.assertFalse(reused)
        self.assertEqual(value, {"n": 1})
        value, reused = incremental.cached(self.f.feature_dir, "k", "", builder)
        self.assertFalse(reused)
        self.assertEqual(value, {"n": 2})


class DeliveryModelCacheTests(unittest.TestCase):
    """交付模型的缓存：输入没变就复用，变了就重建。"""

    def setUp(self):
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)
        self.f.write("review/review.json", json.dumps({"results": []}))
        self.f.write("summaries/dev.code.json", json.dumps({
            "headline": "h", "markdown": "m", "keyPoints": []}))

    def _model(self):
        from board_core.review import report
        data = report.collect_report_data(self.f.feature_dir)
        return report._delivery_model(self.f.feature_dir, data)

    def test_输入没变就复用(self):
        _model, reused = self._model()
        self.assertFalse(reused)
        model, reused = self._model()
        self.assertTrue(reused)
        self.assertTrue(model.get("reusedFromCache"))

    def test_输入变了就重建(self):
        self._model()
        self.f.write("summaries/dev.code.json", json.dumps({
            "headline": "h2", "markdown": "m2", "keyPoints": []}))
        model, reused = self._model()
        self.assertFalse(reused)
        self.assertFalse(model.get("reusedFromCache"))


if __name__ == "__main__":
    unittest.main()
