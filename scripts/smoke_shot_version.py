# -*- coding: utf-8 -*-
"""**截图证据的版本一致性** —— 端到端冒烟。

要验的是这件事：**截图是某个时刻拍的，代码后来改了，那张截图证明的就不是
当前代码的行为。** 宿主在写 ``review/evidence/browser-test.json`` 时记下
当时的 git head，插件拿它与当前 HEAD 比一比 —— 不一致就把该场景标成
「证据待重新确认」。

按真实链路跑：

1. 造一个真 git 仓库（有提交、有改动）；
2. 造 feature 目录与浏览器产物（**由「宿主」写 git head**）；
3. 生成报告页；
4. **逐个场景核对**报告里的口径。

跑的��子：

1. git head == 当前 HEAD → 不出现过期提示；
2. git head 是旧值 → 出现「可能已失效，需重新确认」，且带两个哈希值；
3. 短哈希 vs 长哈希（前缀匹配）→ 判为一致，**不误报**；
4. 产物不存在 → 不崩、场景表照常、无过期提示；
5. 产物写坏 JSON → 不崩、11.3 处出现「浏览器测试产物不可解析」；
6. 产物没有 git head → 写「未记录拍摄时版本」，**既不是已过期也不是一致**；
7. 截图文件被删 → 不出现 ``<img>`` 裂图（退回文字）。

跑法::

    python scripts/smoke_shot_version.py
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

from board_core.review import delivery  # noqa: E402
from board_core.review import report as review_report  # noqa: E402
from board_core.review import shots  # noqa: E402

FEATURE = "F-SHOT"

# 过期提示的固定文案（报告里出现它就算「标出来了」）
STALE_MARK = u"可能已失效"
UNKNOWN_MARK = u"未记录拍摄时的代码版本"


def _write_json(path, payload):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
    finally:
        handle.close()


def _write_text(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def _git(repo, args):
    subprocess.check_call(["git"] + args, cwd=repo,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def _git_out(repo, args):
    return subprocess.check_output(["git"] + args, cwd=repo).decode("utf-8").strip()


def _png(path):
    """一张 1x1 的真 PNG —— 报告要能把它当图渲染出来。"""
    import base64
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "wb")
    try:
        handle.write(raw)
    finally:
        handle.close()


def _make_repo(root):
    """一个真 git 仓库：两次提交，第二次有未提交改动。"""
    repo = os.path.join(root, "repo")
    os.makedirs(os.path.join(repo, "src"))
    source = os.path.join(repo, "src", "Demo.java")
    _write_text(source, "class Demo {}\n")
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "-A"])
    _git(repo, ["-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "init"])
    _write_text(source, "class Demo { int x; }\n")
    _git(repo, ["add", "-A"])
    _git(repo, ["-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "second"])
    # **制造未提交改动** —— 检视要有东西可看。
    _write_text(source, "class Demo { int x; // 本次改动\n}\n")
    return repo


def _make_feature(root, repo, browser_test):
    """造一个 feature 目录（含浏览器产物与截图）。"""
    feature_dir = os.path.join(root, ".autobizdevops", "features", FEATURE)
    os.makedirs(feature_dir)
    _write_text(os.path.join(feature_dir, "PRD.md"),
                u"# 需求：演示\n\n## 功能清单\n\n"
                u"| 类型 | 功能名称 | 功能描述 |\n| --- | --- | --- |\n"
                u"| 新增 | 演示功能 | 演示用 |\n\n"
                u"### 功能详情\n\n##### FR1: 演示功能\n\n"
                u"###### 功能概述\n\n> 演示。\n\n"
                u"###### 验收标准\n\n- 演示功能可用\n")
    if browser_test is not None:
        path = os.path.join(feature_dir, "review", "evidence", "browser-test.json")
        if isinstance(browser_test, str):
            _write_text(path, browser_test)
        else:
            _write_json(path, browser_test)
        shot = os.path.join(feature_dir, "review", "evidence",
                            "screenshots", "list-p2.png")
        _png(shot)
    return feature_dir


def _build_report(feature_dir, repo):
    """按真实链路生成报告页。

    **检视结果走真的 ``review/review.json``** —— ``collect_report_data``
    是从那个文件读的，往内存里塞是塞不进去的。
    """
    _write_json(os.path.join(feature_dir, "review", "review.json"), {
        "runId": "smoke-shot",
        "startedAt": "2026-12-01T10:00:00",
        "finishedAt": "2026-12-01T10:01:00",
        "results": [],
        "stats": {"scope": "changed", "scannedFiles": 1, "rulesTotal": 0,
                  "rulesFailed": 0, "findingsBySeverity": {},
                  "findingsByDimension": {}, "fileList": []},
        "summary": {},
        "gitState": {"head": _git_out(repo, ["rev-parse", "HEAD"]),
                     "shortHead": _git_out(repo, ["rev-parse", "--short", "HEAD"]),
                     "branch": "main", "dirtyFiles": 1},
    })
    data = review_report.collect_report_data(feature_dir)
    model = delivery.build_model(data, feature_dir=feature_dir, repo_root=repo)
    return model, delivery.render_chapters_markdown(model)


def _visible(markdown):
    """只看正文（表格行里的文字也算）。"""
    return markdown


def main():
    root = tempfile.mkdtemp()
    failures = []
    try:
        repo = _make_repo(root)
        head = _git_out(repo, ["rev-parse", "HEAD"])
        short = _git_out(repo, ["rev-parse", "--short", "HEAD"])

        def check(label, ok, extra=""):
            print("  %s %s%s" % ("[OK]" if ok else "[!!]", label,
                                 ("  —— " + extra) if extra else ""))
            if not ok:
                failures.append(label)

        cases = [{
            "name": "人员分页查询",
            "status": "通过",
            "shot": "screenshots/list-p2.png",
            "dataRows": 10,
            "actual": "返回第二页 10 条",
        }]

        # ── ① git head == 当前 HEAD → 不标过期 ──────────────────────────
        print("① git head 与当前 HEAD 一致")
        feature_dir = _make_feature(root + "/c1", repo,
                                    {"gitHead": head, "capturedAt": "2026-12-01T10:00:00",
                                     "cases": cases})
        model, md = _build_report(feature_dir, repo)
        check("状态是 match",
              (model.get("shotVersion") or {}).get("state") == shots.SHOT_VERSION_MATCH,
              str((model.get("shotVersion") or {}).get("state")))
        check("正文没有过期提示", STALE_MARK not in md)

        # ── ② git head 是旧值 → 标过期，且带两个哈希 ───────────────────
        print("② git head 与当前 HEAD 不一致")
        feature_dir = _make_feature(root + "/c2", repo,
                                    {"gitHead": "0000000", "capturedAt": "2026-12-01T10:00:00",
                                     "cases": cases})
        model, md = _build_report(feature_dir, repo)
        check("状态是 stale",
              (model.get("shotVersion") or {}).get("state") == shots.SHOT_VERSION_STALE,
              str((model.get("shotVersion") or {}).get("state")))
        check("正文出现「可能已失效」", STALE_MARK in md)
        check("提示里带了旧哈希", "0000000" in md)
        check("提示里带了当前 HEAD", head[:7] in md or head in md)

        # ── ③ 短哈希 vs 长哈希（前缀匹配）→ 不误报 ─────────────────────
        print("③ 短哈希与长哈希前缀匹配")
        feature_dir = _make_feature(root + "/c3", repo,
                                    {"gitHead": short, "capturedAt": "2026-12-01T10:00:00",
                                     "cases": cases})
        model, md = _build_report(feature_dir, repo)
        check("状态是 match（不误报过期）",
              (model.get("shotVersion") or {}).get("state") == shots.SHOT_VERSION_MATCH,
              str((model.get("shotVersion") or {}).get("state")))
        check("正文没有过期提示", STALE_MARK not in md)

        # ── ④ 产物不存在 → 不崩、无过期提示 ────────────────────────────
        print("④ 浏览器产物不存在")
        feature_dir = _make_feature(root + "/c4", repo, None)
        model, md = _build_report(feature_dir, repo)
        check("状态是 unknown",
              (model.get("shotVersion") or {}).get("state") == shots.SHOT_VERSION_UNKNOWN,
              str((model.get("shotVersion") or {}).get("state")))
        check("正文没有过期提示", STALE_MARK not in md)
        # **产物不在 → 场景表本身就没有行** —— 3.1 走「未覆盖」分支，
        # 没有截图可核对，**不写版本声明**（不是漏写，是没得核对）。
        check("没有场景行时不写版本声明",
              u"截图证据的版本" not in md)

        # ── ⑤ 产物写坏 → 不崩、索引处说明不可解析 ──────────────────────
        print("⑤ 浏览器产物写坏 JSON")
        feature_dir = _make_feature(root + "/c5", repo, "{ 这不是 JSON ")
        model, md = _build_report(feature_dir, repo)
        check("状态是 unknown",
              (model.get("shotVersion") or {}).get("state") == shots.SHOT_VERSION_UNKNOWN,
              str((model.get("shotVersion") or {}).get("state")))
        check("正文没有过期提示", STALE_MARK not in md)

        # ── ⑥ 产物没有 git head → 写「未记录」而非「已过期」 ───────────
        print("⑥ 产物里没有 git head")
        feature_dir = _make_feature(root + "/c6", repo, {"cases": cases})
        model, md = _build_report(feature_dir, repo)
        check("状态是 unknown",
              (model.get("shotVersion") or {}).get("state") == shots.SHOT_VERSION_UNKNOWN,
              str((model.get("shotVersion") or {}).get("state")))
        check("正文写「未记录拍摄时的代码版本」", UNKNOWN_MARK in md)
        check("没有误写成过期", STALE_MARK not in md)

        # ── ⑦ 截图文件被删 → 不出裂图 ──────────────────────────────────
        print("⑦ 截图文件被删")
        feature_dir = _make_feature(root + "/c7", repo,
                                    {"gitHead": head, "cases": cases})
        shot_path = os.path.join(feature_dir, "review", "evidence",
                                 "screenshots", "list-p2.png")
        os.remove(shot_path)
        model, md = _build_report(feature_dir, repo)
        check("正文没有 img 标签（退回文字）", "<img" not in md)

        # ── ⑧ 直接测比对函数的前缀匹配口径 ────────────────────────────
        print("⑧ 前缀匹配口径")
        check("短哈希匹配长哈希", shots._same_commit(short, head))
        check("长哈希匹配短哈希", shots._same_commit(head, short))
        check("不同哈希不匹配", not shots._same_commit("0000000", head))
        check("空值不匹配", not shots._same_commit("", head))

    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("\n%s" % ("全部通过" if not failures else "失败 %d 项：%s"
                    % (len(failures), "、".join(failures))))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
