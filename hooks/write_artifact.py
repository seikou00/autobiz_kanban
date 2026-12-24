#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**把内容写进产物文件（可覆盖）** —— 绕开「不能覆盖已存在文件」的限制。

## 为什么要有它

宿主的文件写入工具**不允许覆盖已存在的文件**（报
``Cannot write to ... because it already exists``），而技能里多处要求
「补齐后再落盘」到那些**固定路径**（``review/browser-cases.json`` /
``impact-analysis.json`` / ``test-plan.md`` …）—— 准备阶段已经在那里
生成了骨架。

于是形成一个死循环：

    骨架已存在 → 只能删掉 → 骨架里的自动化内容丢失 → 重新手写

**这个脚本提供「覆盖写」** —— 内容从命令行给或从文件读，
落盘走原子替换（tmp + rename），**不会留下半个文件**。

## 用法

```bash
# ① 从文件写（先把内容写到一个临时文件，再搬过去）
python "<插件根目录>/hooks/write_artifact.py" --feature "<特性名>" \
    --path review/browser-cases.json --from /tmp/cases.json

# ② 从标准输入写
cat cases.json | python "<插件根目录>/hooks/write_artifact.py" \
    --feature "<特性名>" --path review/browser-cases.json --stdin

# ③ 直接给一小段文本
python "<插件根目录>/hooks/write_artifact.py" --feature "<特性名>" \
    --path review/test-plan.md --text "## 测什么"
```

- ``--path`` 是**相对 feature 目录**的路径（如 ``review/browser-cases.json``）；
- **默认会覆盖** —— 这正是要解决的；
- 目标不存在就**新建**（等价于普通写入）；
- JSON 文件会**先校验再自动格式化**（缩进 2、不转义中文）；空、非法或
  含 ``NaN`` / ``Infinity`` / ``-Infinity`` 的内容拒绝写入，也不会覆盖旧文件。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import evidence  # noqa: E402
from board_core.review import safewrite  # noqa: E402


def emit(stream, text):
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def emit_json(payload):
    emit(sys.stdout, json.dumps(payload, ensure_ascii=False, indent=2) + u"\n")


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "path": "", "from": "",
              "text": "", "stdin": False, "no_overwrite": False}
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
        if token == "--path" and index + 1 < len(argv):
            parsed["path"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--from" and index + 1 < len(argv):
            parsed["from"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--text" and index + 1 < len(argv):
            parsed["text"] = argv[index + 1]
            index += 2
            continue
        if token == "--stdin":
            parsed["stdin"] = True
            index += 1
            continue
        if token == "--no-overwrite":
            parsed["no_overwrite"] = True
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


def _read_source(args):
    """要写的内容 → ``(文本, 来源说明)``。"""
    if args.get("stdin"):
        try:
            data = sys.stdin.read()
        except Exception:
            data = ""
        # **去掉 BOM** —— PowerShell 管道给原生程序时可能带 BOM，
        # 留着会让 JSON 解析失败（于是没格式化）。
        if isinstance(data, str) and data.startswith(u"\ufeff"):
            data = data[1:]
        return data, u"标准输入"
    source = (args.get("from") or "").strip()
    if source:
        try:
            handle = io.open(source, "r", encoding="utf-8")
        except Exception as error:
            return None, u"读不到 %s：%s" % (source, error)
        try:
            return handle.read().lstrip(u"\ufeff"), source
        finally:
            handle.close()
    if args.get("text") is not None:
        return args["text"], u"--text"
    return None, u"没给内容"


def _reject_json_constant(value):
    """Python 默认接受这些扩展常量，但 RFC 8259 的 JSON 不允许。"""
    raise ValueError(u"JSON 含 RFC 8259 不允许的非有限数值 %s" % value)


def _format(text, path):
    """JSON 先完整解析再格式化；空、非法或非有限数值都拒绝落盘。"""
    if not path.lower().endswith(".json"):
        return text
    raw = (text or u"").lstrip(u"\ufeff")
    if not raw.strip():
        raise ValueError(u"JSON 内容为空，拒绝写入")
    try:
        payload = json.loads(raw, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as error:
        raise ValueError(u"JSON 解析失败：%s" % evidence.json_error_detail(error, raw))
    try:
        return json.dumps(payload, ensure_ascii=False, indent=2,
                          sort_keys=True, allow_nan=False) + u"\n"
    except ValueError as error:
        # 同时拦住 ``1e400`` 被 Python 解析成 inf 后再次输出成 Infinity。
        raise ValueError(u"JSON 含 NaN / Infinity / -Infinity 等非有限数值，"
                         u"不符合 RFC 8259：%s" % error)


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit_json({"ok": False,
                   "reason": u"没给 feature（--feature 或 FEATURE_ID）"})
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit_json({"ok": False,
                   "reason": u"认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）"})
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit_json({"ok": False,
                   "reason": u"feature 目录不存在：%s" % feature_dir})
        return 1

    relative = (args.get("path") or "").strip()
    if not relative:
        emit_json({"ok": False, "reason": u"没给 --path（相对 feature 目录的路径）"})
        return 1
    target = os.path.normpath(os.path.join(feature_dir, relative))
    # realpath 解开目录/文件符号链接，normcase 统一 Windows 大小写，
    # commonpath 按完整路径段比较 —— 兄弟前缀与符号链接越界都不放行。
    feature_real = os.path.normcase(os.path.realpath(feature_dir))
    target_real = os.path.normcase(os.path.realpath(target))
    try:
        contained = os.path.commonpath([feature_real, target_real]) == feature_real
    except ValueError:
        contained = False
    if not contained:
        emit_json({"ok": False,
                   "reason": u"目标路径跑到 feature 目录外面了：%s" % relative})
        return 1

    text, source = _read_source(args)
    if text is None:
        emit_json({"ok": False, "reason": source})
        return 1

    try:
        formatted = _format(text, target)
    except ValueError as error:
        emit_json({"ok": False, "reason": u"内容校验失败：%s" % error})
        return 1

    existed = os.path.isfile(target)
    if existed and args.get("no_overwrite"):
        emit_json({"ok": False,
                   "reason": u"文件已存在，且指定了 --no-overwrite：%s" % relative})
        return 1

    try:
        safewrite.atomic_write_text(target, formatted)
    except Exception as error:
        emit_json({"ok": False, "reason": u"写失败：%s" % error})
        return 1

    emit_json({"ok": True, "path": target, "relativePath": relative,
               "overwritten": existed, "source": source,
               "bytes": len(text.encode("utf-8"))})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit(sys.stderr, "[write_artifact] 出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
