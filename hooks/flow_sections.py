#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**读流程记录 flow.json 的各节** —— 别再手写 `python -c` 猜结构。

**为什么有它**：``flow.json`` 的 ``sections`` 是**数组**（每节一个对象），
不是「节名 → 对象」的对象。当成对象遍历会报
``AttributeError: 'list' object has no attribute 'items'`` ——
这是结构用错，不是数据坏了。想知道「已经写了哪几节、还差哪几节」，
直接跑这个脚本。

**用法**::

    python "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"

输出（stdout）是 JSON：每节的 key / label / 入库时间 / 当时的 gitHead /
标题摘要，外加「该有哪几节」与「还差哪几节」。退出码 0 = 读到了流程记录；
1 = 没找到流程记录（feature 目录或 flow.json 不存在）。
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import run as review_run  # noqa: E402


def emit(stream, text):
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": ""}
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
        index += 1
    return parsed


def resolve_project_dir(args):
    """项目目录：显式参数 → ``PROJECT_DIR`` → ``PLUGIN_WORKSPACE``。"""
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


def _section_view(section):
    """一节摘要 —— 字段名以实际落盘结构为准（key/label/headline/markdown…）。"""
    return {
        "key": section.get("key") or "",
        "label": section.get("label") or "",
        "storedAt": section.get("storedAt") or "",
        "gitHead": section.get("gitHead") or "",
        "headline": section.get("headline") or "",
        "markdownChars": len(section.get("markdown") or ""),
        "keyPoints": section.get("keyPoints") or [],
        "artifacts": section.get("artifacts") or [],
    }


def flow_payload(feature_dir):
    """流程记录摘要（``sections`` 按数组处理）。"""
    flow = review_run.load_flow(feature_dir)
    sections = [item for item in (flow.get("sections") or []) if isinstance(item, dict)]
    stored_keys = [str(item.get("key") or "") for item in sections if item.get("key")]
    required = [key for key in (flow.get("requiredSections") or []) if key]
    labels = flow.get("requiredSectionLabels")
    review = flow.get("review") if isinstance(flow.get("review"), dict) else {}
    return {
        "schemaVersion": "autobizdevops.flow.sections.v1",
        "flowPath": review_run.flow_path(feature_dir),
        "sections": [_section_view(item) for item in sections],
        "storedKeys": stored_keys,
        "requiredSections": required,
        "requiredSectionLabels": labels if isinstance(labels, dict) else {},
        "missingSections": [key for key in required if key not in stored_keys],
        "hasReview": bool(review.get("results") is not None and review),
        "updatedAt": flow.get("updatedAt") or "",
    }


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[flow_sections] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[flow_sections] 认不出项目目录（--project-dir / PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[flow_sections] feature 目录不存在：%s\n" % feature_dir)
        return 1
    if not os.path.isfile(review_run.flow_path(feature_dir)):
        emit(sys.stderr, "[flow_sections] 流程记录不存在：%s\n" % review_run.flow_path(feature_dir))
        return 1
    emit(sys.stdout, json.dumps(flow_payload(feature_dir), ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
