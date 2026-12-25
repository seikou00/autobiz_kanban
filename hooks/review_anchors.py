"""Small, dependency-free anchor helpers shared by review projections and renderers."""
from __future__ import annotations

import re


BEHAVIOR_TYPES = {"added", "changed", "removed"}
_FUNCTION = re.compile(
    r"(?:\b(?:public|protected|private|static|final|async|def|function|func)\b|\b(?:class|interface)\b)"
)
_CONTROL = re.compile(r"\b(?:if|else|case|when|switch|throw|raise|return|catch|except)\b", re.I)
_ANCHOR_HINTS = ("public", "protected", "private", "static", "final", "async", "def ", "function ",
                 "func ", "class ", "interface ", "if ", "if(", "else", "case ", "when ", "switch", "throw ",
                 "raise ", "return ", "catch", "except")


def anchor_needs_range(text):
    """Return whether a visible line can benefit from block-range context."""
    value = str(text or "")
    if _FUNCTION.search(value):
        return True
    return bool(_CONTROL.search(value) and ("{" in value or "}" in value))


def normalize_anchor(value=None, *, side=None, line=None):
    """Return a compact line-range anchor, or ``None`` for an absent anchor."""
    if value is None:
        if side not in ("old", "new") or type(line) is not int or line < 1:
            return None
        value = {"side": side, "startLine": line, "endLine": line}
    elif not isinstance(value, dict):
        raise ValueError("anchor 必须是对象")
    side = value.get("side", side)
    start = value.get("startLine", value.get("start", line))
    end = value.get("endLine", value.get("end", start))
    if side not in ("old", "new") or type(start) is not int or type(end) is not int:
        raise ValueError("anchor 需要 old/new 和有效行范围")
    if start < 1 or end < start:
        raise ValueError("anchor 行范围无效")
    result = {"side": side, "startLine": start, "endLine": end}
    for key in ("symbol", "role", "match"):
        if value.get(key):
            result[key] = str(value[key])[:120]
    if value.get("fallback"):
        result["fallback"] = True
    if value.get("unverified"):
        result["unverified"] = True
    return result


def _anchors(note):
    primary = normalize_anchor(note.get("anchor"), side=note.get("side"), line=note.get("line"))
    if primary is None and note.get("side") in ("old", "new") and type(note.get("line")) is int:
        primary = normalize_anchor(side=note["side"], line=note["line"])
    related = []
    for raw in note.get("relatedAnchors") or []:
        try:
            anchor = normalize_anchor(raw)
        except ValueError:
            continue
        if anchor:
            related.append(anchor)
    return primary, related


def anchor_locations(note, *, include_related=True):
    """Expand primary and optional related anchors into ``(side, line)`` pairs."""
    primary, related = _anchors(note)
    values = [primary, *(related if include_related else [])]
    result = set()
    for anchor in values:
        if not anchor:
            continue
        result.update((anchor["side"], line)
                      for line in range(anchor["startLine"], anchor["endLine"] + 1))
    return result


def covered_locations(note, info):
    """Return only anchor locations that are actual changed rows in ``info``."""
    locations = (info.get("locations", set()) if isinstance(info, dict) else
                 getattr(info, "locations", info if isinstance(info, set) else set()))
    return anchor_locations(note).intersection(locations)


def _visible_rows(rows, anchor):
    if not rows or not anchor:
        return []
    side = 0 if anchor["side"] == "old" else 1
    return [(row[side], row[2]) for row in rows
            if row and len(row) >= 3 and row[side]
            and anchor["startLine"] <= row[side] <= anchor["endLine"]]


def validate_anchor(anchor, locations, visible_rows=()):
    """Validate a primary anchor and preserve unverifiable matches for bounded inputs."""
    normalized = normalize_anchor(anchor)
    if not normalized:
        raise ValueError("需要主定位 anchor")
    covered = {(normalized["side"], line)
               for line in range(normalized["startLine"], normalized["endLine"] + 1)}
    if not covered.intersection(locations):
        raise ValueError("anchor 必须覆盖当前差异行")
    if normalized.get("match"):
        rows = _visible_rows(visible_rows, normalized)
        if rows and not any(normalized["match"] in str(text) for _, text in rows):
            raise ValueError("anchor 的 match 不在定位范围内")
        if not rows:
            normalized["unverified"] = True
    return normalized


def _anchor_index(file):
    """Index each visible side line to its own hunk and row position."""
    index = {"old": {}, "new": {}}
    for hunk in file.get("hunks", []):
        rows = {"old": [], "new": []}
        for row in hunk:
            if not row or len(row) < 3:
                continue
            for side, column in (("old", 0), ("new", 1)):
                if row[column]:
                    rows[side].append((row[column], row[2]))
        for side, values in rows.items():
            for position, (number, text) in enumerate(values):
                index[side].setdefault(number, (values, position))
    return index


def infer_anchor_range(file, line, side="new", *, indexed=None):
    """Infer a conservative block from available hunk rows only."""
    if type(line) is not int or line < 1:
        return None
    if indexed is None:
        indexed = _anchor_index(file)
    entry = indexed.get(side, {}).get(line)
    if not entry:
        return normalize_anchor(side=side, line=line)
    rows, position = entry
    text = rows[position][1]
    start = end = line
    role = "line"
    symbol = ""
    if not any(marker in text.lower() for marker in _ANCHOR_HINTS):
        result = normalize_anchor(side=side, line=line)
        result["role"] = "line"
        result["fallback"] = True
        return result
    if _FUNCTION.search(text):
        role = "method"
        signature = text
        balance = text.count("{") - text.count("}")
        next_position = position + 1
        if balance <= 0 and "{" not in text:
            for number, following in rows[position + 1:position + 9]:
                if ";" in following and "{" not in following:
                    break
                if (re.match(r"\s*(?:public|protected|private|static|def|function|func|class|interface)\b",
                             following) and "(" in following and "{" not in following):
                    break
                signature += " " + following
                end = number
                balance += following.count("{") - following.count("}")
                next_position += 1
                if balance > 0:
                    break
        symbol_match = re.search(r"(?:def|function|func)\s+([\w$]+)|\b([A-Za-z_$][\w$]*)\s*\(", signature)
        symbol = next((group for group in symbol_match.groups() if group), "") if symbol_match else ""
        if balance > 0:
            for number, following in rows[next_position:]:
                end = number
                balance += following.count("{") - following.count("}")
                if balance <= 0:
                    break
    elif _CONTROL.search(text):
        role = "branch"
        balance = text.count("{") - text.count("}")
        if balance > 0:
            for number, following in rows[position + 1:]:
                end = number
                balance += following.count("{") - following.count("}")
                if balance <= 0:
                    break
    else:
        role = "line"
    result = normalize_anchor(side=side, line=start)
    result["endLine"] = max(start, end)
    result["role"] = role
    result["fallback"] = True
    if symbol:
        result["symbol"] = symbol
    return result


def context_bounds(anchor, rows, padding=2, maximum=24):
    """Calculate a bounded display window over existing hunk rows."""
    anchor = normalize_anchor(anchor)
    if not anchor:
        return None
    side_index = 0 if anchor["side"] == "old" else 1
    numbers = [row[side_index] for row in rows if row and row[side_index]]
    if not numbers:
        return dict(startLine=anchor["startLine"], endLine=anchor["endLine"],
                    omittedBefore=0, omittedAfter=0, truncated=False)
    low, high = min(numbers), max(numbers)
    start = max(low, anchor["startLine"] - padding)
    end = min(high, anchor["endLine"] + padding)
    if end - start + 1 > maximum:
        end = start + maximum - 1
    omitted_before = max(0, start - low)
    omitted_after = max(0, high - end)
    return dict(startLine=start, endLine=end, omittedBefore=omitted_before,
                omittedAfter=omitted_after, truncated=bool(omitted_before or omitted_after))


def effective_behavior(item, file):
    """Resolve v2 behavior type and deterministic legacy file-kind fallback."""
    explicit = item.get("behaviorType")
    if explicit in BEHAVIOR_TYPES:
        return explicit
    kind = file.get("kind")
    if kind == "新增":
        return "added"
    if kind == "删除":
        return "removed"
    if kind in {"修改", "重命名"}:
        return "changed"
    if item.get("before") and item.get("after"):
        return "changed"
    if item.get("after"):
        return "added"
    if item.get("before"):
        return "removed"
    return "changed"

