# -*- coding: utf-8 -*-
"""**收尾总结（交付总结）**的端到端冒烟。

按真实顺序把整条链跑一遍：

1. 写好四个节点的总结 → 入库；
2. 跑一次代码检视（真 git 仓库 + 真改动）→ 生成报告页；
3. 按检视的提示写收尾总结 → 入库；
4. **核对报告页**：交付总结在不在页面上、缺口消没消。

跑法::

    py -3 scripts/smoke_delivery_section.py

门禁判定分支的单测在 ``tests/test_review_gates.py``；本脚本覆盖的是
「收尾总结进报告页」这条端到端链路。
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import collect_summary  # noqa: E402
import run_review  # noqa: E402

FEATURE = "F-SMOKE"


def _write_json(path, payload):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
    finally:
        handle.close()


def _git(repo, args):
    subprocess.check_call(["git"] + args, cwd=repo,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def main():
    root = tempfile.mkdtemp()
    project_dir = os.path.join(root, "proj")
    repo = os.path.join(root, "repo")
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", FEATURE)

    # ── 一个有未提交改动的 git 仓库 ────────────────────────────────────
    os.makedirs(os.path.join(repo, "src"))
    source = os.path.join(repo, "src", "Demo.java")
    handle = io.open(source, "w", encoding="utf-8")
    try:
        handle.write("class Demo {}\n")
    finally:
        handle.close()
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "-A"])
    _git(repo, ["-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "init"])
    handle = io.open(source, "a", encoding="utf-8")
    try:
        handle.write("// 本次改动\n")
    finally:
        handle.close()

    # ── 状态：编码已完成 ───────────────────────────────────────────────
    _write_json(os.path.join(project_dir, ".autobizdevops", "state.json"),
                {"schemaVersion": 1, "pluginId": "autodev-planning-kanban",
                 "features": {FEATURE: {"checkpoint": "code_done"}}})

    def write_summary(node, headline, markdown):
        _write_json(os.path.join(feature_dir, "summaries", "%s.json" % node),
                    {"headline": headline, "markdown": markdown,
                     "keyPoints": ["要点一"], "artifacts": [],
                     "repoRoot": repo})

    for node, label in (("biz.prd", "需求清洗"), ("dev.specs", "规格生成"),
                        ("dev.plan", "任务计划"), ("dev.code", "增量编码")):
        write_summary(node, "%s完成。" % label,
                      "## 结论\n\n%s 这一步做完了。\n\n## 遗留\n\n- 无。\n" % label)

    # ── 1. 四个节点的总结入库 ──────────────────────────────────────────
    code = collect_summary.main(["--feature", FEATURE, "--project-dir", project_dir])
    print("collect（四节）退出码：%s" % code)

    # ── 2. 跑检视 ──────────────────────────────────────────────────────
    code = run_review.main(["--feature", FEATURE, "--project-dir", project_dir,
                             "--repo", repo])
    print("run_review 退出码：%s" % code)

    # ── 3. 写收尾总结并入库 ────────────────────────────────────────────
    write_summary("dev.delivery", "本次交付可以合入：功能已实现，检视无阻断问题。",
                  "## 结论\n\n本次交付可以合入。\n\n"
                  "## 交付结论\n\n- 导出功能已实现，对使用者多了一个导出入口。\n\n"
                  "## 风险与遗留\n\n- 单元测试证据未提供，需要人工确认。\n\n"
                  "## 下一步\n\n- 补齐单测后合入，由测试同学跟进。\n")
    code = collect_summary.main(["--feature", FEATURE, "--project-dir", project_dir,
                                 "--node", "dev.delivery"])
    print("collect（收尾节）退出码：%s" % code)

    # ── 4. 核对 ────────────────────────────────────────────────────────
    flow = json.load(io.open(os.path.join(feature_dir, "flow.json"), encoding="utf-8"))
    keys = [item.get("key") for item in flow.get("sections") or []]
    html = io.open(os.path.join(feature_dir, "review.html"), encoding="utf-8").read()
    print("\nflow.json 的节：%s" % "、".join(keys))
    print("requiredSections：%s" % "、".join(flow.get("requiredSections") or []))
    print("报告页里有「各阶段总结」：%s" % ("是" if "各阶段总结" in html else "否"))
    print("报告页里有收尾总结的正文：%s"
          % ("是" if "本次交付可以合入" in html else "否"))
    print("报告页里还写着缺总结：%s"
          % ("是" if "缺少" in html and "交付总结" in html else "否"))
    print("\n产物目录：%s" % feature_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
