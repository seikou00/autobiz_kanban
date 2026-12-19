"""Bounded read-only comparisons shared by the two review-guide adapters."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import stat
import subprocess
from pathlib import Path

from hooks import lite_delivery as lite
from hooks.evidence_kernel import _redact_output
from hooks.git_runtime import git_command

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
    (0, "访问权限", r"\bauth\w*|permission|isadmin|role[s]?\b|tenant|鉴权|权限|租户", "无权限或跨租户请求会走哪条分支？"),
    (0, "资金处理", r"amount|payment|refund|balance|decimal|金额|支付|退款", "金额精度、边界值与重复请求如何处理？"),
    (0, "写入与一致性", r"delete|truncate|drop\s+table|transaction|rollback|commit\b|idempoten|migration|幂等|事务|删除", "中途失败或重复执行时，数据能否保持一致？"),
    (0, "放行条件", r"bypass|skip|approved?|requir(?:e|ed)|豁免|审批|跳过", "哪些输入现在可以通过，原先的限制是否仍适用？"),
    (1, "异常恢复", r"retry|timeout|catch\b|except\b|throw\b|raise\b|fallback|超时|重试", "超时和失败分支会向调用方返回什么？"),
    (1, "接口契约", r"endpoint|request|response|/api/|@.*mapping|fetch\(|axios|\.route\(|export\s+|接口", "已有调用方是否兼容新的输入和返回值？"),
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


def _focus(file):
    """Keep distinct high-impact categories, without a warning per matching line."""
    hits = {}
    for rows in file["hunks"]:
        for old, new, line in rows:
            if old and new:
                continue
            for rank, (level, label, regex, question) in enumerate(RULES):
                if regex.search(line):
                    if rank not in hits or (new and hits[rank]["side"] == "old"):
                        hits[rank] = dict(level=level, label=label, question=question, line=new or old,
                                          side="new" if new else "old")
    if hits:
        primary = min(hits)
        file.update(hits.pop(primary))
        file["additional"] = [hit for hit in hits.values() if hit["level"] == 0]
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
