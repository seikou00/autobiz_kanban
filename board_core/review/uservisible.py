# -*- coding: utf-8 -*-
"""**后端改动会不会改变「用户看得见的东西」** —— 端到端要不要做的判据之一。

## 为什么单独一个模块

端到端测试的开关以前只看**前端仓库有没有改动** —— 这漏掉了一整类情况：
**后端生成话术 / 文案 / 提示语**，这些字符串最后会显示在页面上，但前端一行
代码都没动。于是准备阶段会得出「前端零改动 → 这次没有端到端」的结论，
紧接着前置检查又要求「有后端改动未声明 userVisibleOutput」—— 两边互相矛盾，
中间那一轮全白跑。

## 口径（**只给线索，不下结论**）

本模块只做**静态识别**，认的是「这次改动碰了会显示给人看的内容」的**迹象**：

1. **改动行里新增了中文文本字面量** —— 话术、提示语、标签文案；
2. **改动行碰了话术类字段/方法** —— ``comment`` / ``remark`` / ``desc`` /
   ``msg`` / ``tip`` / ``copy`` / ``title`` 等；
3. **改动的类/文件本身是话术生成类** —— 名字里带
   ``Comment`` / ``Remark`` / ``Copy`` / ``Words`` / ``Tips`` / ``Msg`` 等。

**认不出来就说认不出来** —— 返回 ``visible=False`` 并把理由写清楚，
**不替人下「这次不用端到端」的结论**。真正的结论由人 / agent 确认后写进
``test-targets.json`` 的 ``browser.userVisibleOutput``。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re

# 字符串类型 —— JSON 读出来的路径是 ``str``。
STRING_TYPES = (str,)

# ── 迹象 1：中文文本 ────────────────────────────────────────────────────

# **中文字符** —— 话术类改动最直接的迹象。
_CJK = re.compile(r"[\u4e00-\u9fff]")
# 中文连续 3 个字以上才算「一段文本」—— 避免把单字变量名当文案。
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{3,}")
# 字符串字面量（双引号 / 单引号 / 反引号）
_STRING_LITERAL = re.compile(r"\"([^\"\n]{2,})\"|'([^'\n]{2,})'|`([^`\n]{2,})`")

# ── 迹象 2：话术类字段 / 方法名 ──────────────────────────────────────────

# **只认明确的话术字段** —— ``name`` / ``title`` 太泛（几乎每处都有），
# 放在这里会把整仓都判成「有用户可见输出」，那比不判还糟。
_VISIBLE_FIELD = re.compile(
    r"\b(comment|remark|desc|description|msg|message|tip|tips|copy|"
    r"wording|word|text|prompt|subtitle|slogan|label)\b", re.IGNORECASE)

# ── 迹象 3：话术生成类（类名 / 文件名） ───────────────────────────────────

_VISIBLE_CLASS = re.compile(
    r"(Comment|Remark|Copy|Words?|Tips?|Msg|Message|Copywriting|Wording|"
    r"Phrase|Slogan|Desc|Prompt)", re.IGNORECASE)


def _read_text(path):
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
    except Exception:
        return ""
    try:
        return handle.read()
    finally:
        try:
            handle.close()
        except Exception:
            pass


def _changed_line_numbers(repo_root, rel_path):
    """本次改动涉及的行号（1 基）—— 拿不到 diff 就当整份文件都改了。"""
    try:
        from . import scan
        lines = scan.changed_lines(repo_root, rel_path)
    except Exception:
        lines = set()
    if lines:
        return lines
    content = _read_text(os.path.join(repo_root, rel_path.replace("/", os.sep)))
    if not content:
        return set()
    return set(range(1, len(content.split("\n")) + 1))


def _visible_strings_in_line(line):
    """这一行里的字符串字面量里有没有中文文本。"""
    for match in _STRING_LITERAL.finditer(line):
        value = match.group(1) or match.group(2) or match.group(3) or ""
        if value and _CJK_RUN.search(value):
            return value.strip()
    return ""


def detect(repo_root, changed_files):
    """后端改动里「用户可见输出」的迹象。

    返回 ``{"visible": bool, "signals": [...], "files": [...], "notes": [...]}``。

    ``visible=True`` **只代表「有迹象」** —— 结论仍要人确认后写进
    ``test-targets.json`` 的 ``browser.userVisibleOutput``。
    """
    signals = []
    notes = []
    touched = []
    if not repo_root or not os.path.isdir(repo_root):
        return {"visible": False, "signals": [], "files": [], "notes": []}

    for rel_path in changed_files or []:
        if not isinstance(rel_path, STRING_TYPES):
            continue
        rel_path = rel_path.strip().replace("\\", "/")
        if not rel_path:
            continue
        if not rel_path.lower().endswith((".java", ".kt")):
            continue
        absolute = os.path.join(repo_root, rel_path.replace("/", os.sep))
        content = _read_text(absolute)
        if not content:
            continue
        touched.append(rel_path)

        # 迹象 3：文件/类名本身就是话术生成类 —— 不用看行也能认。
        base = rel_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if _VISIBLE_CLASS.search(base):
            signals.append({
                "kind": "class",
                "file": rel_path,
                "line": 0,
                "detail": u"改动的类是话术/文案生成类（%s）" % base,
            })

        lines = content.split("\n")
        numbers = _changed_line_numbers(repo_root, rel_path)
        for number in sorted(numbers):
            if number < 1 or number > len(lines):
                continue
            line = lines[number - 1]
            if not line.strip():
                continue
            sample = _visible_strings_in_line(line)
            if sample:
                signals.append({
                    "kind": "text",
                    "file": rel_path,
                    "line": number,
                    "detail": u"改动行新增/修改了中文文本：「%s」" % sample[:60],
                })
                continue
            match = _VISIBLE_FIELD.search(line)
            if match:
                signals.append({
                    "kind": "field",
                    "file": rel_path,
                    "line": number,
                    "detail": u"改动行碰了话术类字段/方法（%s）" % match.group(0),
                })

    # **同一个文件只留一次「文件级」结论** —— 文本/字段迹象可以留多条，
    # 但文件列表要一眼看得完。
    unique_files = []
    for item in signals:
        if item["file"] not in unique_files:
            unique_files.append(item["file"])

    if not signals:
        notes.append(u"后端改动里没认出「用户可见输出」的迹象"
                     u"（没看到中文话术文本、也没碰话术类字段/类名）")
    elif len(signals) > 20:
        notes.append(u"认出 %d 处用户可见输出的迹象（列了前 20 条）" % len(signals))
    else:
        notes.append(u"认出 %d 处用户可见输出的迹象 —— "
                     u"**这是线索不是结论**，确认后写进 test-targets.json 的 "
                     u"browser.userVisibleOutput" % len(signals))

    return {
        "visible": bool(signals),
        "signals": signals[:20],
        "files": unique_files,
        "notes": notes,
    }


def from_prepare(feature_dir):
    """读取 prepare 落盘的 ``userVisibleOutput`` 判定，供 preflight 硬拦截。

    prepare 只写线索与 gaps，不能替代人在 ``test-targets.json`` 里的显式确认；
    因此这里返回原始判定，不把 ``visible`` 当成已确认。
    """
    if not feature_dir:
        return {}
    path = os.path.join(feature_dir, "review", "prepare-gaps.json")
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            payload = json.load(handle)
    except Exception:
        return {}
    result = payload.get("userVisibleOutput") if isinstance(payload, dict) else None
    if result is True:
        return {"visible": True}
    return result if isinstance(result, dict) else {}


def summarize(result):
    """人读的一段话。"""
    result = result or {}
    if not result.get("visible"):
        return u"没认出后端有用户可见输出（话术/文案）的改动"
    files = result.get("files") or []
    signals = result.get("signals") or []
    head = u"后端改动里认出用户可见输出（话术/文案）迹象：%d 处，涉及 %d 个文件" \
        % (len(signals), len(files))
    lines = [head]
    for item in signals[:8]:
        where = "%s:%s" % (item.get("file") or u"", item.get("line") or u"")
        lines.append(u"  · %s —— %s" % (where, item.get("detail") or u""))
    if len(signals) > 8:
        lines.append(u"  · …… 还有 %d 处" % (len(signals) - 8))
    return u"\n".join(lines)
