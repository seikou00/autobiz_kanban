"""Bounded read-only comparisons shared by the two review-guide adapters."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from hooks import lite_delivery as lite
from hooks.evidence_kernel import _redact_output
from hooks.git_runtime import git_command
from hooks.review_anchors import _anchor_index, infer_anchor_range

MAX_FILE = 256 * 1024
MAX_TOTAL = 4 * 1024 * 1024
MAX_ROWS = 4500
SENSITIVE = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|\.git|\.autobizdevops|\.ssh|\.npmrc|\.netrc|id_rsa|id_ed25519|"
    r"(?:.*[-_.])?(?:secrets?|credentials?|keystore)(?:[-_.].*)?|.*\.(?:pem|key|jks|p12|pfx|log|der|crt))($|/)"
)
HIDDEN = re.compile(r"(?i)(?:^|/)(?:dist|node_modules|vendor|build|target|coverage|\.frontend|\.cmbdevclaw)(/|$)|\.(?:min\.js|map)$")
PRIVATE = re.compile(
    r"(?i)(?:\b(?:[\w.-]*(?:password|passwd|secret|token|api[-_]?key|access[-_]?key|private[-_]?key)|pwd|authorization)"
    r"['\"]?\s*[:=]|\bbearer\s+\S+|://[^/\s]+:[^/\s]+@|-----BEGIN .*PRIVATE KEY|\b(?:sk-|gh[opsu]_|AKIA)[\w-]{12,})"
)
RULES = (
    (0, "访问权限", r"auth(?:ori[stz]|(?!or))|permission|isadmin|roles?\b|\brole|tenant|rbac|鉴权|权限|租户", "无权限或跨租户请求会走哪条分支？"),
    (0, "资金处理", r"amount|payment|refund|balance|decimal|金额|支付|退款", "金额精度、边界值与重复请求如何处理？"),
    (0, "写入与一致性", r"delete|truncate|\bdrop\b|transaction|rollback|commit\b|idempoten|migration|幂等|事务|删除", "中途失败或重复执行时，数据能否保持一致？"),
    (0, "放行条件", r"bypass|skip|approv|exempt|豁免|审批|跳过", "哪些输入现在可以通过，原先的限制是否仍适用？"),
    (1, "异常恢复", r"retry|timeout|catch\b|except\b|throw\b|raise\b|fallback|超时|重试", "超时和失败分支会向调用方返回什么？"),
    (1, "接口契约", r"endpoint|request|response|/api/|mapping\b|@pathvariable|\brequired\b|fetch\(|axios|\.route\(|export\s|接口", "已有调用方是否兼容新的输入和返回值？"),
    (1, "状态变化", r"state|status|transition|cache|状态|缓存", "更新失败或乱序到达时，状态是否可恢复？"),
    (1, "业务分支", r"\b(if|else|return|case|when|switch)\b|=>", "新旧条件下，边界输入的结果是否符合验收标准？"),
)
RULES = tuple((p, label, re.compile(regex, re.I), question) for p, label, regex, question in RULES)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def clean(text, limit=280):
    value = str(text)
    if PRIVATE.search(value):
        return "〔已隐藏可能含凭证的内容〕"
    return _redact_output(" ".join(value.split()))[0][:limit]


def _body(data):
    if b"\0" in data:
        raise ValueError("二进制文件")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError("非 UTF-8 文件") from None
    if PRIVATE.search(text):
        raise ValueError("可能含凭证，未展示正文")
    lines = text.splitlines()
    if len(lines) > 6500 or any(len(line) > 1200 for line in lines):
        raise ValueError("超出文本预览限制")
    return lines


def _blobs(root, head, paths):
    """Two Git processes per repo, without external diff drivers or filters."""
    if not paths or not re.fullmatch(r"[a-fA-F0-9]{40,64}", head or ""):
        return {}

    def batch(mode, lines):
        return subprocess.run(git_command("--no-optional-locks", "-C", str(root), "cat-file", mode),
                              input="".join(line + "\n" for line in lines).encode(),
                              capture_output=True, env=lite._git_env(), timeout=12, check=True).stdout

    headers = batch("--batch-check", [head + ":" + p for p in paths]).splitlines()
    result, selected = {}, {}
    budget = MAX_TOTAL
    for name, line in zip(paths, headers):
        if line.endswith(b" missing"):
            result[name] = None
            continue
        oid, kind, size = line.split()
        if kind == b"blob" and int(size) <= min(budget, MAX_FILE):
            selected[name] = oid.decode()
            budget -= int(size)
    if selected:
        data = batch("--batch", selected.values())
        offset = 0
        for name, oid in selected.items():
            end = data.index(b"\n", offset)
            actual, kind, size = data[offset:end].split()
            if actual.decode() != oid or kind != b"blob":
                raise ValueError("无法确认比较版本")
            offset = end + 1
            result[name] = data[offset:offset + int(size)]
            offset += int(size) + 1
    return result


def _hunks(before, after, budget):
    hunks = []
    matcher = difflib.SequenceMatcher(None, before, after)
    for group in matcher.get_grouped_opcodes(3):
        rows = []
        for op, i, j, k, m in group:
            if op in {"equal", "delete", "replace"}:
                for idx in range(i, min(j, i + budget[0])):
                    rows.append([idx+1, k+idx-i+1 if op == "equal" else 0, before[idx]])
                    budget[0] -= 1
            if op in {"insert", "replace"}:
                for idx in range(k, min(m, k + budget[0])):
                    rows.append([0, idx+1, after[idx]])
                    budget[0] -= 1
        if rows:
            hunks.append(rows)
        if budget[0] <= 0:
            break
    return hunks


_C_STYLE = {".java", ".kt", ".js", ".jsx", ".ts", ".tsx", ".go", ".cs", ".c", ".cpp", ".h", ""}
_CONTROL = re.compile(r"\b(?:if|unless|when|case|return|throw|raise|where|delete|drop|truncate|alter|update|insert)\b", re.I)
_CONTRACT = re.compile(
    r"@(?:enumerated|column|json|entity|convert|pathvariable|request|response)|serializ|deserializ|\b(?:ordinal|"
    r"endpoint|api|unique|default|constraint|references|cascade|grant|revoke|privilege|alter|rename|drop|truncate|"
    r"delete|update|replace|permission|tenant|role|rbac|security|enabled|disabled|config|feature|policy)\b|"
    r"not\s+null|持久化|接口|权限|兼容", re.I)
_SQL_CHANGE = re.compile(r"^(?:modify|change)\b|\b(?:primary|foreign)\s+key\b|\bcheck\s*\(", re.I)
_SQL_VALUES = re.compile(r"^(?:insert\b|values\b|\()", re.I)
_SQL_PLACEHOLDER = re.compile(r"([,(])\s*default\b(?=\s*[,)]|\s*$)", re.I)
_SQL_ADDITION = re.compile(
    r'(?:alter\s+table\s+[\w."`]+\s+add\s+(?:column\s+)?)?'
    r'(?P<column>[\w"`]+\s+\w+(?:\([\d, ]+\))?)\s+'
    r"(?:null|(?:not\s+null\s+)?default\s+(?:'[^']*'|[+-]?\d+(?:\.\d+)?|true|false))\s*[,;]?", re.I)
_ENUM = re.compile(r"\benum\s+[a-zA-Z_$]")


def _sql_contract(code, removed):
    """Only exempt literal value slots and simple, added column definitions."""
    if _SQL_CHANGE.search(code):
        return True
    if _SQL_VALUES.match(code):
        # Both sides of an INSERT may use DEFAULT for an auto-generated id.
        code = _SQL_PLACEHOLDER.sub(r"\1", code)
    elif not removed and (addition := _SQL_ADDITION.fullmatch(code)):
        # Retain sensitive column names. Removed definitions and non-literal
        # defaults still need review, as do any extra clauses or statements.
        code = addition["column"]
    return bool(_CONTRACT.search(code))


@dataclass
class _Analysis:
    # All fields are scoped to the current file and build. No source is added to JSON.
    lines: list = field(default_factory=list)
    ranges: dict = field(default_factory=lambda: {"new": [], "old": []})
    locations: set = field(default_factory=set)
    hits: dict = field(default_factory=dict)
    anchors: dict = field(default_factory=dict)
    anchor_candidates: object = None
    anchor_index: object = None
    source_file: object = None
    contract: bool = False
    enum: bool = False
    complex_enum: bool = False


class _Hunks(list):
    """JSON still sees just the original rows. Replacing hunks drops the analysis."""
    __slots__ = ("analysis",)


def _syntax(suffix):
    if suffix in _C_STYLE:
        return "//", "/*", "*/"
    if suffix == ".sql":
        return "--", "/*", "*/"
    if suffix in {".html", ".htm", ".xml", ".vue"}:
        return "", "<!--", "-->"
    if suffix in {".py", ".yaml", ".yml", ".sh", ".rb"}:
        return "#", "", ""
    return "", "", ""


def _code_line(line, syntax, blocked):
    """Scan literal delimiters, respecting quoted strings and inline block endings."""
    single, start, end = syntax
    if not blocked and not ((single and single in line) or (start and start in line) or (end and end in line)):
        return line, False
    parts = []
    pos = begin = 0
    quote = ""
    while pos < len(line):
        if blocked:
            close = line.find(end, pos)
            if close < 0:
                return " ".join(parts), True
            begin = pos = close + len(end)
            blocked = False
        elif quote:
            if line[pos] == "\\":
                pos += 2
                continue
            if line[pos] == quote:
                quote = ""
            pos += 1
        elif line[pos] in ("'", '"', chr(96)):
            quote = line[pos]
            pos += 1
        elif single and line.startswith(single, pos):
            break
        elif start and line.startswith(start, pos):
            parts.append(line[begin:pos])
            pos += len(start)
            blocked = True
        elif end and line.startswith(end, pos):
            # The opening delimiter may have been outside the preview.
            begin = pos = pos + len(end)
        else:
            pos += 1
    if not blocked:
        parts.append(line[begin:pos])
    return " ".join(parts), blocked


def _reviewable_lines(file):
    suffix = PurePosixPath(file.get("path", "")).suffix.lower()
    syntax = _syntax(suffix)
    for hunk in file.get("hunks", []):
        # A gap can hide a closing delimiter. Never carry a guess across hunks.
        old_block = new_block = False
        for old, new, raw in hunk:
            if suffix == ".properties":
                code = "" if raw.lstrip().startswith(("#", "!")) else raw
            else:
                if old and new and old_block == new_block:
                    _, old_block = _code_line(raw, syntax, old_block)
                    new_block = old_block
                    continue
                if old:
                    code, old_block = _code_line(raw, syntax, old_block)
                if new:
                    code, new_block = _code_line(raw, syntax, new_block)
            if bool(old) == bool(new):
                continue
            code = code.strip()
            if syntax[1] == "/*" and code.startswith(("* ", "*\t", "*@")):
                code = ""
            if code.lower().startswith(("copyright ", "unless required by applicable law")):
                code = ""
            yield old, new, code
        yield None  # Preserve hunk boundaries for literal two-line guards.


def _analyze_file(file):
    result = _Analysis()
    result.source_file = file
    sql = file.get("path", "").lower().endswith(".sql")
    for row in _reviewable_lines(file):
        if row is None:
            result.lines.append(None)
            continue
        old, new, code = row
        side, number = ("new", new) if new else ("old", old)
        result.locations.add((side, number))
        spans = result.ranges[side]
        if spans and spans[-1][1] + 1 == number:
            spans[-1][1] = number
        else:
            spans.append([number, number])
        result.lines.append(row)
        if not code:
            continue
        if not result.contract:
            result.contract = _sql_contract(code, old) if sql else bool(_CONTRACT.search(code))
        result.enum |= bool(_ENUM.search(code))
        result.complex_enum |= "(" in code or "@" in code or bool(old)
        score = (2 if _CONTROL.search(code) else 1 if "(" in code else 0, bool(new))
        for rank, (_, _, regex, _) in enumerate(RULES):
            if regex.search(code):
                result.hits.setdefault(rank, []).append((score, side, number))
    return result


def analysis_for(file):
    hunks = file.get("hunks")
    return hunks.analysis if isinstance(hunks, _Hunks) else _analyze_file(file)


def analyzed_hunks(file):
    """Legacy input dictionaries can share the same scan without mutating the caller."""
    if isinstance(file.get("hunks"), _Hunks):
        return file["hunks"]
    hunks = _Hunks(file.get("hunks", []))
    hunks.analysis = _analyze_file(file)
    return hunks


def anchor_candidates_for(file, limit=64):
    """Compute bounded anchor metadata only for an explicit anchor request."""
    analysis = analysis_for(file)
    if analysis.anchor_candidates is not None:
        return analysis.anchor_candidates[:limit]
    if analysis.anchor_index is None:
        analysis.anchor_index = _anchor_index(file)
    candidates, seen = [], set()
    for rows in analysis.hits.values():
        if len(candidates) >= limit:
            break
        for _, side, number in rows:
            if len(candidates) >= limit:
                break
            if (side, number) in seen:
                continue
            seen.add((side, number))
            anchor = analysis.anchors.get((side, number))
            if anchor is None:
                anchor = infer_anchor_range(file, number, side, indexed=analysis.anchor_index)
                if anchor:
                    analysis.anchors[side, number] = anchor
            if anchor:
                candidates.append(anchor)
    analysis.anchor_candidates = candidates
    return candidates[:limit]


def rule_hits(analysis, covered=()):
    """Pick the strongest still-unexplained location per category, preferring new ties."""
    for rank, (level, label, _, question) in enumerate(RULES):
        if rank not in analysis.hits:
            continue
        candidates = (hit for hit in analysis.hits[rank] if hit[1:] not in covered)
        best = max(candidates, key=lambda hit: hit[0], default=None)
        if best:
            _, side, number = best
            hit = dict(level=level, label=label, question=question, line=number, side=side)
            anchor = analysis.anchors.get((side, number))
            if anchor is None and analysis.source_file is not None:
                if analysis.anchor_index is None:
                    analysis.anchor_index = _anchor_index(analysis.source_file)
                anchor = infer_anchor_range(analysis.source_file, number, side, indexed=analysis.anchor_index)
                if anchor:
                    analysis.anchors[side, number] = anchor
            if anchor:
                hit["anchor"] = dict(anchor)
            yield hit


def _focus(file):
    """Share one bounded lexical scan with note validation, clues and CLI locators."""
    file["hunks"] = analyzed_hunks(file)
    hits = list(rule_hits(analysis_for(file)))
    file.pop("additional", None)
    if hits:
        file.update(hits[0])
        file["additional"] = [hit for hit in hits[1:] if hit["level"] == 0]
    else:
        file.update(level=2, label="其他改动", question="这处变化对应哪条验收标准？", line=0, side="new")


def collect(root: Path, repo: str, head: str, paths: dict, budget: list, *,
            before=None, expected=None) -> list[dict]:
    """before/expected are working-tree SHA256s for standard tasks only."""
    files, candidates, live = [], {}, {}
    for name, units in sorted(paths.items()):
        item = dict(repo=repo, path=name, units=sorted(units), kind="变更", hunks=[], reason="",
                    version=digest([repo, name, (expected or {}).get(name)]))
        files.append(item)
        if SENSITIVE.search(name) or HIDDEN.search(name):
            item["reason"] = "敏感或生成文件，仅列路径"
            continue
        if len(candidates) >= 400:
            item["reason"] = "超出文件预览上限"
            continue
        try:
            if not name or re.search(r"[\x00-\x1f\\:]", name) or name.startswith("/") or ".." in name.split("/"):
                raise ValueError
            path = lite._safe_path(root, lite._relative_path(name))
            data = None
            if path.exists():
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > min(budget[1], MAX_FILE):
                    item["reason"] = "大文件或非常规文件"
                    continue
                with path.open("rb") as handle:
                    data = handle.read(MAX_FILE+1)
                budget[1] -= len(data)
            sha = hashlib.sha256(data).hexdigest() if data is not None else None
            item["version"] = digest([repo, name, sha])
            if expected is not None and name in expected and expected[name] != sha:
                item["reason"] = "登记后源码已变化，定位过期"
                item["stale"] = True
                continue
            if before is not None and before.get(name) == sha:
                files.pop()
                continue
            candidates[name] = item
            live[name] = data
        except (ValueError, OSError):
            item["reason"] = "路径不可安全读取"
    try:
        blobs = _blobs(root, head, list(candidates))
    except (OSError, ValueError, subprocess.SubprocessError):
        blobs = {}
    deleted = {}
    for name, item in candidates.items():
        if name not in blobs:
            item["reason"] = "缺少写前版本或文件过大"
            continue
        old, new = blobs[name], live[name]
        if before is not None:
            hashes = {hashlib.sha256(b).hexdigest() for b in
                      (old, old.replace(b"\n", b"\r\n"))} if old is not None else {None}
            if before.get(name) not in hashes:
                item["reason"] = "已有本地改动，缺少可核实的写前版本"
                continue
        if new is None and old is not None:
            deleted.setdefault(old.replace(b"\r\n", b"\n"), []).append(name)
        item["kind"] = "删除" if new is None else "新增" if old is None else "修改"
    for name, item in candidates.items():
        normalized = (live[name] or b"").replace(b"\r\n", b"\n")
        if item["kind"] == "新增" and normalized and deleted.get(normalized):
            source = deleted[normalized].pop()
            item.update(kind="重命名", oldPath=source, units=sorted(set(item["units"]+paths[source])))
            files.remove(candidates[source])
    for item in files:
        name = item["path"]
        if not item["reason"] and item["kind"] != "重命名":
            try:
                old, new = _body(blobs[name] or b""), _body(live[name] or b"")
                item["hunks"] = _hunks(old, new, budget)
                if budget[0] <= 0:
                    item["reason"] = "差异过长，预览可能不完整"
                elif not item["hunks"]:
                    item["reason"] = "没有可显示的行差异（空文件、换行或属性变化）"
            except ValueError as exc:
                item["reason"] = str(exc)
        _focus(item)
    return files
