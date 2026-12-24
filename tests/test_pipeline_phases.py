# -*- coding: utf-8 -*-
"""**两段编排** —— 准备阶段编译起服务，测试阶段只跑单测与版本回归测试。

看板把「编译 + 起服务」划给了测试准备节点、把「定向单测 + 版本回归测试」划给了后面的
定向测试节点，于是同一套编排要能分两段跑：

- ``--phase prepare``：只编译 + 起服务（产出 compile.txt / processes.json）；
- ``--phase test``：只探针 + 定向单测 + 版本回归测试（复用准备阶段起好的服务）。

这里只测**计划怎么裁**与**归档名单怎么分**（不真起服务 —— 真跑见
``diagnostics/repro_node_reorder.py``）。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
HOOKS = os.path.join(ROOT, "hooks")
if HOOKS not in sys.path:
    sys.path.insert(0, HOOKS)

import run_test_pipeline as pipeline  # noqa: E402


def _args(**overrides):
    parsed = pipeline.parse_args([])
    parsed.update({
        "feature": "F1",
        "budget": 600,
        "segment_seconds": 300,
        "test_budget": 300,
        "test_timeout": 120,
        "compile_timeout": 300,
        "service_timeout": 120,
        "ab_budget": 300,
    })
    parsed.update(overrides)
    return parsed


TARGETS = {
    "backend": {
        "path": "/tmp/fake-backend",
        "baseUrl": "http://127.0.0.1:18080",
        "launch": "python serve.py",
        "build": "python build.py",
    },
    "browser": {"enabled": False},
}

SCOPE = {
    "backend": {"repoRoot": "/tmp/fake-backend", "commands": ["python -m pytest"]},
    "frontend": {"repoRoot": "/tmp/fake-backend", "commands": []},
}


class PhasePlanTests(unittest.TestCase):
    def test_prepare_phase_only_compiles_and_starts_services(self):
        args = _args(phase="prepare")
        plan = pipeline.build_plan(args, "/tmp/feature", TARGETS, SCOPE)
        kinds = [node.get("kind") for node in plan["nodes"]]
        self.assertIn("build", kinds)
        self.assertIn("service", kinds)
        self.assertNotIn("test", kinds)
        self.assertNotIn("ab", kinds)
        # **准备阶段不发探针** —— 探针是「正式测试前的授权」。
        self.assertNotIn("probe", kinds)

    def test_test_phase_reuses_services_without_build(self):
        args = _args(phase="test", no_ab=True)
        plan = pipeline.build_plan(args, "/tmp/feature", TARGETS, SCOPE)
        kinds = [node.get("kind") for node in plan["nodes"]]
        self.assertIn("test", kinds)
        self.assertIn("probe", kinds)
        # **服务与编译都在准备节点做完了** —— 这里不能再有。
        self.assertNotIn("build", kinds)
        self.assertNotIn("service", kinds)
        # 探针不依赖「本段起的服务」（本段没有服务节点）。
        for node in plan["nodes"]:
            if node.get("kind") == "probe":
                self.assertNotIn("start-backend", node.get("dependsOn") or [])

    def test_all_phase_keeps_old_behaviour(self):
        args = _args(phase="all", compile=True, no_ab=True)
        plan = pipeline.build_plan(args, "/tmp/feature", TARGETS, SCOPE)
        kinds = [node.get("kind") for node in plan["nodes"]]
        for kind in ("build", "service", "probe", "test"):
            self.assertIn(kind, kinds)

    def test_invalid_phase_is_rejected(self):
        self.assertRaises(ValueError, pipeline.parse_args, ["--phase", "wrong"])


class PhaseArchiveTests(unittest.TestCase):
    """**分段跑时不能把别的节点的产物搬走**。"""

    def test_test_phase_does_not_archive_compile_evidence(self):
        self.assertNotIn("compile.txt", pipeline.RESET_ARCHIVE_NAMES["test"])
        self.assertNotIn("compile-build", pipeline.RESET_ARCHIVE_PREFIXES["test"])
        self.assertIn("unit-test.json", pipeline.RESET_ARCHIVE_NAMES["test"])

    def test_prepare_phase_only_archives_compile_evidence(self):
        self.assertIn("compile.txt", pipeline.RESET_ARCHIVE_NAMES["prepare"])
        self.assertNotIn("unit-test.json", pipeline.RESET_ARCHIVE_NAMES["prepare"])
        self.assertNotIn("differential-test.json",
                         pipeline.RESET_ARCHIVE_NAMES["prepare"])


if __name__ == "__main__":
    unittest.main()
