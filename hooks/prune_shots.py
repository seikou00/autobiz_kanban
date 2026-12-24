#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**清理不符合要求的截图** —— 核对不过 / 未被任何用例引用的截图不保留。

**什么时候跑**：核对完每张端到端截图（在 browser-test.json 里为每条用例写
``shotReview``）之后、跑收工检查（``preflight_check.py --finish``）之前。

**删什么**：

1. ``shotReview.matchesScenario=false`` 的用例截图 —— 与场景不符，必须重拍；
2. ``review/evidence/screenshots/`` 下**已被 shotReview 决策过、却没被任何保留
   用例引用**的孤儿截图；
3. ``review/evidence/explore/`` 下的探索截图（探索截图不是证据，默认一并清掉；
   加 ``--keep-explore`` 保留）。

**不删什么 —— 「未决策」的孤儿图**：

既没被任何结果引用、**也没有任何 ``shotReview`` 提到它**的截图，
**只列进 ``pendingDecision``，不删**。

**为什么** —— 「未被引用」有两种含义：「本来就没引用」与「引用被清空了」。
上一轮分不出来：agent 先清空 ``browser-test.json`` 的引用再跑本脚本，
4 张「环境无数据」的现场记录图被当成孤儿删掉，**要重新登录浏览器才能重拍**。
现在这类图只报告，由人决定去留；确需删除时显式加 ``--force``。

**不做什么**：不改 ``browser-test.json`` —— 删掉被引用但判定不符的图后，
收工检查仍会点名「截图找不到」，促使重拍或把用例改成未执行 + 原因。
只删 feature 的 ``review/evidence/`` 目录内图片，不越界。

## 用法

```bash
python "<插件根目录>/hooks/prune_shots.py" --feature "<特性名>" [--dry-run] [--keep-explore] [--force]
```
"""

import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")


def emit_json(payload):
    try:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "dry_run": False,
              "keep_explore": False, "force": False}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--dry-run":
            parsed["dry_run"] = True
            index += 1
            continue
        if token == "--keep-explore":
            parsed["keep_explore"] = True
            index += 1
            continue
        if token == "--force":
            # **连未决策的孤儿图一起删** —— 默认不删，
            # 确需删除现场记录时才显式加这个参数。
            parsed["force"] = True
            index += 1
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def read_json(path):
    if not os.path.isfile(path):
        return None
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def _is_image(path):
    return path.lower().endswith(IMAGE_EXTS)


def _real(path):
    return os.path.normcase(os.path.realpath(path))


def _shot_candidates(feature_dir, shot):
    name = str(shot or "").strip().replace("\\", "/")
    if not name or name.startswith("/") or ":" in name.split("/")[0]:
        return []
    if ".." in name.split("/"):
        return []
    parts = name.split("/")
    return [
        os.path.join(feature_dir, "review", "evidence", *parts),
        os.path.join(feature_dir, *parts),
        os.path.join(feature_dir, "review", "evidence", "screenshots", *parts),
    ]


def _resolve_shot(feature_dir, shot):
    for path in _shot_candidates(feature_dir, shot):
        if os.path.isfile(path):
            return path
    return ""


def _walk_images(root):
    found = []
    if not os.path.isdir(root):
        return found
    for current, _dirs, files in os.walk(root):
        for file_name in files:
            path = os.path.join(current, file_name)
            if _is_image(path):
                found.append(path)
    return sorted(found)


def plan_prune(feature_dir, keep_explore=False, force=False):
    """算出要删哪些图。

    **孤儿图分两类** —— 这是本轮新增的关键区分：

    - **已决策**（有 ``shotReview.matchesScenario == false``）→ 删；
    - **未决策**（压根没有任何 ``shotReview`` 提到它）→ **只报告，不删**。

    ## 为什么「未决策」不能直接删

    上一轮出过一次事：agent 先把 ``browser-test.json`` 的引用清空，
    再跑 ``prune_shots`` —— 4 张「环境无数据」的**现场记录图**当场被当成
    孤儿删掉，**要重新登录浏览器才能重拍**。

    根因是「未被引用」有两种含义：**没被引用** 与 **引用被清空了**，
    脚本分不出来。把两者混为一谈，清理动作就会毁掉还没来得及归档的证据。

    **现在未决策的图只进 ``pendingDecision``**，由人/agent 决定去留；
    确需删除时显式 ``--force``。
    """
    evidence_dir = os.path.join(feature_dir, "review", "evidence")
    evidence_real = _real(evidence_dir)
    payload = read_json(os.path.join(evidence_dir, "browser-test.json"))
    cases = payload.get("cases") if isinstance(payload, dict) else None
    cases = cases if isinstance(cases, list) else []

    rejected = []
    kept_refs = set()
    # **被 shotReview 提到过的图** —— 无论结论是 true 还是 false，
    # 都算「已经决策过」。
    decided_refs = set()
    for case in cases:
        if not isinstance(case, dict):
            continue
        shot = case.get("shot") or case.get("evidence") or ""
        if not str(shot).strip():
            continue
        resolved = _resolve_shot(feature_dir, shot)
        review = case.get("shotReview")
        if isinstance(review, dict) and review.get("matchesScenario") is False:
            if resolved:
                rejected.append(resolved)
            continue
        if resolved:
            kept_refs.add(_real(resolved))
        if isinstance(review, dict) and resolved:
            decided_refs.add(_real(resolved))

    screenshots_dir = os.path.join(evidence_dir, "screenshots")
    orphans = []
    pending = []
    for path in _walk_images(screenshots_dir):
        real = _real(path)
        if real in kept_refs:
            continue
        if real in {_real(item) for item in rejected}:
            continue
        # **没被任何结果引用、也没有 shotReview 决策** —— 未决策。
        if real not in decided_refs:
            pending.append(path)
            continue
        orphans.append(path)

    explore = []
    if not keep_explore:
        explore = [path for path in _walk_images(os.path.join(evidence_dir, "explore"))
                   if _real(path) not in kept_refs]

    # **未决策的图默认不删** —— 除非显式 --force。
    if force:
        orphans = orphans + pending
        pending = []

    remove = []
    seen = set()
    for path in rejected + orphans + explore:
        key = _real(path)
        if key in seen:
            continue
        seen.add(key)
        if not key.startswith(evidence_real + os.sep):
            continue
        remove.append(path)

    kept = []
    for root in (screenshots_dir,):
        for path in _walk_images(root):
            if _real(path) not in seen:
                kept.append(path)

    def _rel(path):
        return os.path.relpath(path, evidence_dir).replace(os.sep, "/")

    return {
        "evidenceDir": evidence_dir.replace("\\", "/"),
        "remove": sorted(_rel(path) for path in remove),
        "removePaths": sorted(remove),
        "kept": sorted(_rel(path) for path in kept),
        "pendingDecision": sorted(_rel(path) for path in pending),
    }


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        sys.stderr.write("[prune_shots] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        sys.stderr.write("[prune_shots] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        sys.stderr.write("[prune_shots] feature 目录不存在：%s\n" % feature_dir)
        return 1

    plan = plan_prune(feature_dir, keep_explore=bool(args.get("keep_explore")),
                      force=bool(args.get("force")))
    removed = []
    if not args.get("dry_run"):
        for path in plan["removePaths"]:
            try:
                os.remove(path)
                removed.append(os.path.relpath(
                    path, plan["evidenceDir"]).replace(os.sep, "/"))
            except Exception:
                pass
    pending = plan.get("pendingDecision") or []
    if args.get("dry_run"):
        output = {"dryRun": True, "wouldRemove": plan["remove"],
                  "kept": plan["kept"], "pendingDecision": pending}
    else:
        output = {"dryRun": False, "removed": sorted(removed),
                  "kept": plan["kept"], "pendingDecision": pending}
    if pending:
        output["warnings"] = [
            u"有 %d 张截图既没被任何结果引用、也没有 shotReview 决策 —— "
            u"**默认不删**（删了要重新登录才能重拍）。"
            u"确认要删再加 --force；先给它们补上引用或 shotReview。" % len(pending)]
    emit_json(output)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
