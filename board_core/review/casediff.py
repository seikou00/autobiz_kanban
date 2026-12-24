# -*- coding: utf-8 -*-
"""**逐用例差异化** —— 「多条用例共用同一段脚本 / 同一组页面入参」的机械判定。

## 为什么要有这个模块

上一轮实测（2026-12-24，行长分析报告优化）::

    8 条客群用例 → 同一张截图 → 8 条全部记「通过」

原因不在数据、也不在环境，在**执行侧把入参写死了**：

- 脚本里的 ``openPage(indicator, tabName)`` 只收两个参数，支行与对比范围
  写成了**全局常量**「深圳罗湖支行」；
- 探索阶段其实已经抓到过不同结果（愉康支行「不及预期」、科苑支行「不均衡」），
  但那些结果只写进了探索笔记，**没有进入执行入参**；
- 断言写成四选一的宽正则 ``/整体获客表现(较好|一般|不均衡|不及预期)/``，
  任何一屏都能命中；
- 于是 8 条期望不同的用例共用同一屏画面，8 条全记「通过」。

**为什么现有门禁没咬住** —— 「一图多用」按**路径**和 **sha256** 判重：
8 张图路径不同、字节也差几百字节（扫描线、光标），两道判重都放行。
插件能机械判的是**更上游**的东西：**这些用例本来就只可能产出同一张画面**。

## 这里判什么

| 编号 | 判什么 | 在哪判 |
|---|---|---|
| ① | **清单层**：页面 + 筛选入参 + 焦点完全相同，期望却不同 | 收工门禁 |
| ② | **脚本层**：两条用例的脚本体一模一样 | 注册时 + 收工门禁 |
| ③ | **脚本层**：两条用例断言的是同一批文本，期望却不同 | 注册时 + 收工门禁 |

## 豁免

用例里写 ``sharedScreenReason``（**原因必填**）→ 这两条用例放行。
理由与 ``sharedShotReason`` 不同：那个说的是「截图共用」，
这个说的是「**这两条用例本来就只能看同一屏**」（例如两条用例验的是同一屏里的
两个不同字段）。

只用标准库，**要求 Python 3.7+**。
"""

import re

#: **动作里没有实际取值的词** —— 「点查询」「确定」这类不改变画面。
GENERIC_VALUES = frozenset([
    u"查询", u"点查询", u"点击查询", u"查 询", u"确定", u"提交", u"刷新",
    u"进入", u"打开", u"等待", u"截图", u"切换",
])

#: **动作分隔符** —— ``指标类型=客群 → 分行=深圳罗湖支行 → 点查询``。
_SPLIT_RE = re.compile(r"→|->|,|，|、|;|；|\+")
#: **「字段=取值」** —— 字段名与取值都允许冒号。
_PAIR_RE = re.compile(r"^([^=：:]{1,40}?)\s*[=：:]\s*(.+)$")


def text_of(value):
    """把任意值转成去空白的字符串。"""
    if value is None:
        return u""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return u"true" if value else u"false"
    if isinstance(value, (int, float)):
        return str(value)
    return u""


def truthy(value):
    """宽松的真值判断 —— 产物里写过 ``"true"`` / ``1`` / ``true`` 都算数。"""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "y", "1")
    if isinstance(value, (int, float)):
        return bool(value)
    return False


def action_pairs(actions):
    """用例的 ``actions`` → ``[(字段, 取值)]``。

    ``actions`` 可以是列表或一整串；一整串里用 ``→`` / ``,`` / ``、`` 切段。
    **没有 ``=`` 的段不是取值**（「点查询」）→ 不进结果。
    """
    if isinstance(actions, (list, tuple)):
        parts = [text_of(item) for item in actions]
    else:
        parts = [text_of(actions)]
    pairs = []
    for part in parts:
        if not part:
            continue
        for piece in _SPLIT_RE.split(part):
            piece = piece.strip()
            if not piece:
                continue
            match = _PAIR_RE.match(piece)
            if not match:
                continue
            field = match.group(1).strip()
            value = match.group(2).strip()
            if not field or not value:
                continue
            pairs.append((field, value))
    return pairs


def action_values(actions):
    """用例的 ``actions`` 里**真正会改变画面的取值**（去掉「点查询」这类动作词）。"""
    values = set()
    for _field, value in action_pairs(actions):
        if value in GENERIC_VALUES:
            continue
        values.add(value)
    return frozenset(values)


def expected_text(case):
    """用例的「期望」文本 —— ``expected`` + ``assertion`` 归一化后拼一起。

    **归一化只去空白** —— 插件没有语义理解，不能替人判断两条期望是不是
    「其实一回事」；这里只保证**同一句话的不同写法**不会被当成不同期望。
    """
    if not isinstance(case, dict):
        return u""
    parts = [text_of(case.get("expected")), text_of(case.get("assertion"))]
    joined = u" ".join(item for item in parts if item)
    return re.sub(r"\s+", u"", joined)


def screen_key(case):
    """**画面标识** —— 页面 + 筛选入参 + 改动点。

    三者相同 → 两条用例**只可能产出同一张画面**。
    三者任一不同 → 画面可能不同（换页面、换筛选、滚到不同区域）→ 不判。
    """
    return (text_of(case.get("page")),
            action_values(case.get("actions")),
            text_of(case.get("focus")))


def shared_screen_waived(case):
    """用例是否显式声明「这两条用例本来就看同一屏」（理由必填）。"""
    if not isinstance(case, dict):
        return False
    return bool(text_of(case.get("sharedScreenReason")))


def _screen_candidates(cases):
    """能参与「同画面」判定的用例 —— 排除纯接口契约用例与没写期望的用例。"""
    result = []
    for case in cases or []:
        if not isinstance(case, dict):
            continue
        if truthy(case.get("dataIndependent")):
            continue
        if not expected_text(case):
            continue
        key = screen_key(case)
        if not key[1]:
            # **一条筛选入参都没有** —— 判不了「画面是否相同」，不误伤。
            continue
        result.append((key, case))
    return result


def screen_duplicate_groups(cases):
    """**清单层**：同一画面、期望不同的用例 → ``[[用例, ...], ...]``。

    **按组报，不按对报** —— 8 条用例共用一屏时，两两配对会刷出 28 条问题；
    复核的人要的是「这一组 8 条用例共用了同一张画面」这一句话。
    """
    groups = {}
    for key, case in _screen_candidates(cases):
        groups.setdefault(key, []).append(case)
    result = []
    for items in groups.values():
        by_expected = {}
        for case in items:
            by_expected.setdefault(expected_text(case), []).append(case)
        if len(by_expected) < 2:
            # **期望都一样** → 这是几条重复用例，不是「一屏多期望」，
            # 由别的规则（清单重复）去管，这里不报。
            continue
        if any(shared_screen_waived(case) for case in items):
            continue
        result.append(items)
    return result


def screen_duplicate_pairs(cases):
    """**清单层**：同一画面、期望不同的用例对 → ``[(用例甲, 用例乙)]``。"""
    pairs = []
    for items in screen_duplicate_groups(cases):
        for first in range(len(items)):
            for second in range(first + 1, len(items)):
                left = items[first]
                right = items[second]
                if expected_text(left) == expected_text(right):
                    continue
                pairs.append((left, right))
    return pairs


def data_item_values(item):
    """数据项 ``frontendFilters`` 里声明的取值（``value`` / ``pageValue`` / ``label``）。"""
    values = set()
    if not isinstance(item, dict):
        return values
    filters = item.get("frontendFilters")
    if not isinstance(filters, list):
        return values
    for entry in filters:
        if not isinstance(entry, dict):
            continue
        for key in ("value", "pageValue", "label"):
            value = text_of(entry.get(key))
            if value:
                values.add(value)
    return values


# ── 脚本解析 ──────────────────────────────────────────────────────────
#
# **自己扫一遍 ``run("用例名", async () => {...})``** —— save hook 里已有
# 一套更复杂的解析（要回溯 helper），但它绑在宿主脚本的形状上；
# 这里只需要「用例名 + 回调体」，独立实现更省耦合。


def _skip_string(text, index):
    """``text[index]`` 是引号 → 返回字符串结束后的下标。"""
    quote = text[index]
    position = index + 1
    length = len(text)
    while position < length:
        char = text[position]
        if char == "\\":
            position += 2
            continue
        if char == quote:
            return position + 1
        position += 1
    return length


def _match_pair(text, start, open_char, close_char):
    """``text[start]`` 是左括号 → 返回配对右括号的下标（跳过字符串与注释）。"""
    depth = 0
    position = start
    length = len(text)
    while position < length:
        char = text[position]
        if char in "'\"`":
            position = _skip_string(text, position)
            continue
        if char == "/" and position + 1 < length and text[position + 1] == "/":
            newline = text.find("\n", position)
            position = length if newline < 0 else newline
            continue
        if char == "/" and position + 1 < length and text[position + 1] == "*":
            closing = text.find("*/", position + 2)
            position = length if closing < 0 else closing + 2
            continue
        if char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return position
        position += 1
    return -1


def _first_string(text):
    """文本里第一个字符串字面量的内容。"""
    match = re.match(r"\s*(['\"])(.*?)\1", text or "", re.S)
    if not match:
        return u""
    return match.group(2).strip()


def mask_comments(text):
    """把注释替换成等长空格 —— 后面按括号配对时不会被注释里的括号带偏。"""
    out = []
    position = 0
    length = len(text or "")
    while position < length:
        char = text[position]
        if char in "'\"`":
            end = _skip_string(text, position)
            out.append(text[position:end])
            position = end
            continue
        if char == "/" and position + 1 < length and text[position + 1] == "/":
            newline = text.find("\n", position)
            end = length if newline < 0 else newline
            out.append(" " * (end - position))
            position = end
            continue
        if char == "/" and position + 1 < length and text[position + 1] == "*":
            closing = text.find("*/", position + 2)
            end = length if closing < 0 else closing + 2
            out.append(" " * (end - position))
            position = end
            continue
        out.append(char)
        position += 1
    return u"".join(out)


def iter_run_cases(script_text):
    """脚本里的每条 ``run("用例名", async () => {...})`` → ``[(用例名, 回调体)]``。"""
    results = []
    text = script_text or ""
    for match in re.finditer(r"\brun\s*\(", text):
        open_paren = text.find("(", match.start())
        if open_paren < 0:
            continue
        close_paren = _match_pair(text, open_paren, "(", ")")
        if close_paren < 0:
            continue
        arguments = text[open_paren + 1:close_paren]
        name = _first_string(arguments)
        if not name:
            continue
        body = u""
        arrow = arguments.find("=>")
        if arrow >= 0:
            brace = arguments.find("{", arrow)
            if brace >= 0:
                absolute = open_paren + 1 + brace
                end = _match_pair(text, absolute, "{", "}")
                body = text[absolute:end] if end > 0 else text[absolute:]
        results.append((name, body))
    return results


def string_literals(text):
    """文本里的字符串字面量集合（跳过注释里的字面量）。"""
    masked = mask_comments(text or "")
    values = set()
    for match in re.finditer(r"(['\"])(.*?)\1", masked, re.S):
        value = match.group(2).strip()
        if value:
            values.add(value)
    return values


def normalize_body(body):
    """回调体的归一化文本 —— 去注释、去空白。"""
    return re.sub(r"\s+", u"", mask_comments(body or ""))


def script_duplicate_groups(bodies, cases_by_name):
    """**脚本层**：共用同一段脚本体 / 共用同一批断言文本的用例组。

    ``bodies`` —— ``[(用例名, 回调体)]``；
    ``cases_by_name`` —— ``{用例名: 用例}``（拿期望做对比）。

    返回 ``[{"reason": "same-body" | "same-assertion",
    "names": [用例名, ...]}]`` —— **按组报，不按对报**：
    8 条用例共用一段脚本时，两两配对会刷出 28 条问题。
    """
    by_name = {}
    for name, body in bodies or []:
        by_name.setdefault(name, []).append(body)
    names = list(by_name)

    def _waived(name):
        return shared_screen_waived((cases_by_name or {}).get(name) or {})

    def _expected_variants(member_names, source):
        """这组用例的**期望文本有几种** —— 只有一种说明它们期望相同。"""
        variants = set()
        for name in member_names:
            value = expected_text((source or {}).get(name) or {})
            if value:
                variants.add(value)
        return variants

    groups = []
    # ① **脚本体完全一样** —— 一条用例被复制成了多条。
    by_normal = {}
    for name in names:
        key = tuple(sorted(set(normalize_body(body) for body in by_name[name])))
        by_normal.setdefault(key, []).append(name)
    for members in by_normal.values():
        members = [name for name in members if not _waived(name)]
        if len(members) < 2:
            continue
        # **期望也一样 → 不是「一屏多期望」的假绿** —— 那只是两条重复用例，
        # 由清单层的重复规则去管；这里只管「同一段脚本判出了不同期望」。
        if len(_expected_variants(members, cases_by_name)) < 2:
            continue
        groups.append({"reason": "same-body", "names": members})
    # ② **断言的是同一批文本，期望却不同** —— 断言过宽，一张画面全通过。
    covered = [set(item["names"]) for item in groups
               if item["reason"] == "same-body"]
    by_literals = {}
    for name in names:
        literals = set()
        for body in by_name[name]:
            literals |= string_literals(body)
        by_literals.setdefault(frozenset(literals), []).append(name)
    for literals, members in by_literals.items():
        if not literals:
            continue
        members = [name for name in members if not _waived(name)]
        if len(members) < 2:
            continue
        if any(set(members) <= group for group in covered):
            continue  # 已经被「脚本体一样」点名过，不重复报
        expected_set = set()
        for name in members:
            case = (cases_by_name or {}).get(name) or {}
            value = expected_text(case)
            if value:
                expected_set.add(value)
        if len(expected_set) < 2:
            continue  # 期望都一样 → 是重复用例，交给别的规则
        groups.append({"reason": "same-assertion", "names": members})
    return groups


def script_duplicate_pairs(bodies, cases_by_name):
    """**脚本层**：共用同一段脚本体 / 共用同一批断言文本的用例对。

    返回 ``[(用例甲, 用例乙, 原因码)]``（成对展开，便于逐对断言）。
    """
    pairs = []
    for group in script_duplicate_groups(bodies, cases_by_name):
        names = group["names"]
        for first in range(len(names)):
            for second in range(first + 1, len(names)):
                left = ((cases_by_name or {}).get(names[first]) or {})
                right = ((cases_by_name or {}).get(names[second]) or {})
                pairs.append((left, right, group["reason"]))
    return pairs
