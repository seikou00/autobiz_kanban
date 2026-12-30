#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**验收判定的事实底稿** —— 把「每条验收标准关联到哪些用例、过没过」摆出来。

## 谁用它

宿主 agent（模型）写验收结论**之前**：先看这份底稿，再决定每条验收标准
到底能不能写「通过」。**不要凭空写结论** —— 插件会核对结论与证据是否一致，
对不上的会被降级并点名。

## 它是什么

**只读的**：读 PRD、测试产物、git 改动，算出确定性事实：

- 每条验收标准（从 PRD 抽）关联到哪些测试用例、这些用例过没过；
- **机器判定**：全过 = 通过 / 有失败 = 未通过 / 没关联 = 无证据；
- 本次改了哪些文件（给「需求外内容检查」用）。

**不写任何文件** —— 事实是报告渲染时现算的，这个脚本只负责把它摆给人看。

## 用法

```bash
python hooks/acceptance_facts.py --feature <feature> [--project-dir <目录>] [--repo <仓库根>]
python hooks/acceptance_facts.py --feature <feature> --json
```

**关联规则**（只认显式 id，不做关键词模糊匹配）：

1. 浏览器用例清单 ``review/browser-cases.json`` 的 ``criteria`` 字段；
2. 单测 / E2E / 浏览器用例的**用例名或类名里出现验收标准编号**
   （``FR1-1`` 与 ``FR1_1`` 都认）。

不遵守这条约定 → 那条验收标准永远是「无证据」。这是约定，不是 bug。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import acceptance as review_acceptance  # noqa: E402
from board_core.review import delivery  # noqa: E402
from board_core.review import scan  # noqa: E402


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "repo": "", "json": False}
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
        if token == "--repo" and index + 1 < len(argv):
            parsed["repo"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--json":
            parsed["json"] = True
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


def changed_files(repo_root):
    """本次改动的文件 —— 走检视侧同一套采集（``scan.collect_files``）。

    **与报告里的「变更清单」同源** —— 事实底稿与报告看到的是同一批文件。
    """
    if not repo_root:
        return []
    try:
        return scan.collect_files(repo_root)
    except Exception:
        return []


def build(feature_dir, repo_root):
    """事实底稿。"""
    prd_text = delivery.read_text_file(os.path.join(feature_dir, "PRD.md"))
    criteria = delivery.extract_acceptance_criteria(prd_text)
    facts = review_acceptance.build_facts(feature_dir, repo_root, criteria,
                                          changed_files(repo_root))
    facts["criteria"] = facts.get("criteria") or []
    facts["prdPresent"] = bool(prd_text)
    return facts


def render(facts):
    """人话版底稿。"""
    lines = []
    criteria = facts.get("criteria") or []
    if not criteria:
        lines.append("**没有验收标准** —— feature 目录里没有 PRD.md，"
                     "或 PRD 里没抽出验收标准条目。")
        lines.append("")
        lines.append("验收标准要写在 `###### 验收标准` 小节下，"
                     "逐条列成列表项或表格行。")
        lines.append("")
        return "\n".join(lines)
    lines.append("**验收判定事实底稿**（%d 条验收标准）" % len(criteria))
    lines.append("")
    lines.append("机器判定 = 插件按下面这些用例算的；结论由你确认后写进 "
                 "`review/evidence/acceptance.json`。")
    lines.append("")
    for item in criteria:
        lines.append("### %s %s" % (item.get("id") or "", item.get("text") or ""))
        lines.append("")
        lines.append("- 机器判定：**%s**（%s）" % (item.get("machineVerdict") or "",
                                                  item.get("machineReason") or ""))
        candidates = item.get("candidates") or []
        if candidates:
            lines.append("- 关联用例：")
            for case in candidates:
                lines.append("  - %s · %s · %s（关联方式：%s）" % (
                    case.get("name") or "", case.get("status") or "",
                    case.get("source") or "", case.get("matchedBy") or ""))
        else:
            lines.append("- 关联用例：**无** —— 没有用例显式关联到这条，"
                         "结论只能写「待人工确认」。")
        kind = item.get("kind") or ""
        if kind:
            lines.append("- 场景类型：**%s**" % (
                "接口 / E2E 类（2.2 的输入 / 预期 / 实际必填）" if kind == "e2e"
                else "UI 类（2.2 的三格不强制）" if kind == "browser"
                else kind))
        auto = item.get("e2eData") or {}
        if auto:
            lines.append("- **已登记的数据处理记录**（来自 `review/evidence/e2e-data.json`，"
                         "可直接沿用到 2.2）：")
            for key, label in (("input", "输入"), ("expected", "预期"),
                               ("actual", "实际")):
                lines.append("  - %s：%s" % (label, auto.get(key) or "（没写）"))
            if auto.get("source"):
                lines.append("  - 出处：%s" % auto.get("source"))
        elif kind == "e2e":
            lines.append("- **数据处理记录**：还没有 —— 接口 / E2E 类必须在 "
                         "`review/evidence/e2e-data.json` 里登记输入 / 预期 / 实际。")
        lines.append("")
    orphans = facts.get("orphanCases") or []
    if orphans:
        lines.append("**%d 个用例没关联到任何验收标准** —— "
                     "它们不会被算成任何一条的证据：" % len(orphans))
        lines.append("")
        for case in orphans:
            lines.append("- %s · %s" % (case.get("name") or "",
                                        case.get("status") or ""))
        lines.append("")
    changed = facts.get("changedFiles") or []
    if changed:
        lines.append("**本次改动的文件（%d 个）** —— 写追溯映射时用得上：" % len(changed))
        lines.append("")
        for item in changed:
            lines.append("- %s" % (item.get("path") or ""))
        lines.append("")
    lines.append("**下一步**：把结论写进 `review/evidence/acceptance.json`"
                 "（每条一个对象，`id` 对上编号，`status` 写「通过 / 未通过 / "
                 "待人工确认」；要填 2.2 的数据处理验证就补 `input` / "
                 "`expected` / `actual`）。")
    lines.append("")
    lines.append("**接口 / E2E 类的三格另有专用通道**：把用例的入参、断言与实测结果"
                 "写进 `review/evidence/e2e-data.json`"
                 "（`criteria` 写验收标准编号）—— 插件按编号自动并进报告 2.2，"
                 "人工写进 `acceptance.json` 的优先。")
    lines.append("")
    return "\n".join(lines)


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[acceptance_facts] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[acceptance_facts] 认不出项目目录"
                         "（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[acceptance_facts] feature 目录不存在：%s\n" % feature_dir)
        return 1

    repo_root = args.get("repo") or ""
    facts = build(feature_dir, repo_root)
    if args.get("json"):
        emit(sys.stdout, json.dumps(facts, ensure_ascii=False, indent=2) + "\n")
        return 0
    emit(sys.stdout, render(facts) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit(sys.stderr, "[acceptance_facts] 算事实底稿出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
