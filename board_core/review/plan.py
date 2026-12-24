# -*- coding: utf-8 -*-
"""**实施计划里的文件清单** —— 解析 ``plan.md``。

**为什么要有它**：报告的「变更范围」指标以前写死
「未提供计划文件清单，无法自动判定是否存在计划外改动」——
而 ``plan.md`` 就在 feature 目录里，**计划节点自己产出的**。

**只抽不判**：本模块只负责把「计划里写了会碰哪些文件」抽成清单，
「实际改动里哪些不在计划内」这个比对由报告层做（它知道实际改了哪些）。

**抽的是模板里约定的那个段落**（见 ``skills/autodev-plan/SKILL.md``）::

    **Files likely touched:**
    - `src/path/to/file.ts`

只用标准库，**要求 Python 3.7+**。
"""

import io
import os
import re

# 计划文件名（与看板配置一致）
PLAN_NAME = "plan.md"

# 「本次会碰这些文件」的小节标题 —— 模板里就是这一行
_FILES_HEADING = re.compile(r"^\**\s*Files\s+likely\s+touched\s*:?\s*\**\s*$", re.IGNORECASE)

# 任务标题 —— 用来把文件挂到任务上
_TASK_HEADING = re.compile(r"^#{2,6}\s*(?:Task|任务)\s*([0-9]+)\s*[::]\s*(.*)$", re.IGNORECASE)

# 任务标题的**列表项写法** —— 「- [ ] Task 1: 标题」。
# 同一件事有两种写法时，两种都认（否则一半计划的文件挂不上任务）。
_TASK_ITEM = re.compile(
    r"^\s*[-*+]\s*\[[ xX]?\]\s*(?:Task|任务)\s*([0-9]+)\s*[::]\s*(.*)$",
    re.IGNORECASE)

# 列表项里的路径（反引号包裹）
_BACKTICK_PATH = re.compile(r"`([^`]+)`")

# 明显是占位符的路径（模板里的示例值，不该算成计划内文件）
_PLACEHOLDER_MARKERS = ("path/to", "...", "path\\to", "<", ">")


def plan_path(feature_dir):
    """feature 目录里的 ``plan.md`` 路径。"""
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, PLAN_NAME)


def read_plan_text(feature_dir):
    """读 ``plan.md``；读不到返回空串。"""
    path = plan_path(feature_dir)
    if not path or not os.path.isfile(path):
        return ""
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return ""


def _normalize(path):
    """统一成相对路径（正斜杠），去掉前缀斜杠。"""
    text = (path or "").strip().strip("\"'")
    text = text.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    # 连续斜杠压成一个 —— 路径里出现 "a//b" 是笔误，不是两个目录。
    while "//" in text:
        text = text.replace("//", "/")
    return text


def _is_placeholder(path):
    lowered = (path or "").lower()
    for marker in _PLACEHOLDER_MARKERS:
        if marker in lowered:
            return True
    return False


def parse_planned_files(plan_text):
    """抽出计划里的文件清单。

    返回 ``[{"path": 相对路径, "task": "Task 1 · 标题"}]``；
    抽不到返回空列表。

    **只认「Files likely touched」小节下的反引号路径** ——
    计划里其他地方提到的路径（命令、说明文字）不算「计划要改的文件」。
    """
    if not plan_text:
        return []
    rows = []
    seen = set()
    in_files = False
    current_task = ""
    for raw in (plan_text or "").split("\n"):
        line = raw.rstrip()
        stripped = line.strip()

        task_match = _TASK_HEADING.match(stripped)
        if task_match:
            current_task = "Task %s · %s" % (task_match.group(1),
                                             (task_match.group(2) or "").strip())
            in_files = False
            continue

        item_match = _TASK_ITEM.match(stripped)
        if item_match:
            current_task = "Task %s · %s" % (item_match.group(1),
                                             (item_match.group(2) or "").strip())
            in_files = False
            continue

        if _FILES_HEADING.match(stripped):
            in_files = True
            continue

        # 空行不结束小节（模板里文件列表紧跟标题），但新的标题行结束
        if stripped.startswith("#"):
            in_files = False
            continue
        if not in_files:
            continue
        if not stripped:
            continue
        if not stripped.startswith(("-", "*", "+")):
            in_files = False
            continue

        for match in _BACKTICK_PATH.finditer(stripped):
            path = _normalize(match.group(1))
            if not path or _is_placeholder(path):
                continue
            key = path
            if key in seen:
                continue
            seen.add(key)
            rows.append({"path": path, "task": current_task})
    return rows


def planned_files(feature_dir):
    """feature 目录的 ``plan.md`` 里的文件清单。"""
    return parse_planned_files(read_plan_text(feature_dir))
