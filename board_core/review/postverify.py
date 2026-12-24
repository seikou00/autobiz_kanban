# -*- coding: utf-8 -*-
"""**代码生成后的可信验证** —— 不改变前置流程，只增强 code_done 之后的检查。

这里提供四类确定性能力：

1. **独立审查包**：把需求/规格/计划、diff/SHA、规则结果和现有证据打包，
   交给没有作者上下文的 reviewer；插件不代替模型做语义判断。
2. **质量底线**：扫描本次 diff，点名跳过/删除测试、移除断言、抑制检查、
   空实现和降低阈值等“为了变绿而降低标准”的动作。
3. **新鲜验证**：把测试命令、日志、退出码和代码版本指纹绑定，代码在验证后
   又变化时，旧证据不能继续冒充本次结果。
4. **变更行覆盖率**：全仓发现 LCOV / JaCoCo（含多模块与 Gradle 路径）/
   Cobertura / coverage-final 报告，只统计本次变更且被报告认定为“可执行行”
   的行，避免把全量覆盖率冒充变更行覆盖率。报告只认**这一轮跑出来的**，
   上一轮留下的旧报告不能拿来充数。

测试有效性抽查与运行时检查由宿主按契约落 ``test-effectiveness.json`` /
``runtime-check.json``；插件只校验形状与结论，不自动修改业务代码。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import subprocess
import time
from datetime import datetime

from . import filters
from . import safewrite
from .safewrite import to_text

QUALITY_FLOOR_FILE = "quality-floor.json"
VERIFICATION_FILE = "verification.json"
CHANGED_COVERAGE_FILE = "changed-line-coverage.json"
REVIEW_PACKAGE_FILE = "independent-review-package.json"
REVIEW_DIFF_FILE = "independent-review-diff.patch"
REVIEW_TEMPLATE_FILE = "independent-review.template.json"

_TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__)(/|$)|"
    r"(^|/)[^/]*(?:test|spec|it)[^/]*\.[^/]+$|"
    r"(^|/)[^/]*(?:Test|Tests|IT)\.[^/]+$",
    re.IGNORECASE,
)
_SKIP_RE = re.compile(
    r"\.(?:skip|todo)\s*\(|\b(?:xit|xdescribe)\s*\(|"
    r"@pytest\.mark\.skip|@unittest\.skip|\b(?:it|test|describe)\.skip\b",
    re.IGNORECASE,
)
_SUPPRESSION_RE = re.compile(
    r"@ts-ignore|@ts-nocheck|eslint-disable|biome-ignore|#\s*noqa|"
    r"#\s*type:\s*ignore|istanbul ignore|Stryker disable|nosemgrep|gitleaks:allow",
    re.IGNORECASE,
)
_ASSERT_RE = re.compile(r"\b(?:assert|expect|should)\b")
_STUB_RE = re.compile(
    r"throw new (?:Error|NotImplemented).*not implemented|"
    r"catch\s*\([^)]*\)\s*\{\s*\}|catch\s*\{\s*\}|"
    r"\bTODO\b|\bpass\s*#\s*stub",
    re.IGNORECASE,
)
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,(\d+)?)? @@")
_CODE_SUFFIXES = (
    ".py", ".java", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".cs",
    ".kt", ".kts", ".scala", ".sh", ".yml", ".yaml", ".json", ".xml",
    ".properties", ".toml", ".ini", ".cfg",
)
_STRING_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')


def _is_code_file(path):
    return to_text(path).lower().endswith(_CODE_SUFFIXES)


def _mask_strings(text):
    """遮掉单行字符串字面量，避免测试数据/文档示例被当成真实代码。"""
    return _STRING_RE.sub(lambda match: " " * len(match.group(0)), to_text(text))


def _suppression_hit(text):
    masked = _mask_strings(text)
    if not _SUPPRESSION_RE.search(masked):
        return False
    # 项目惯用法：调整 sys.path 后的导入用 # noqa: E402，不是关闭检查。
    noqa_codes = re.findall(r"#\s*noqa(?::\s*([A-Za-z0-9_, -]+))?", masked,
                            re.IGNORECASE)
    if noqa_codes and all(code.strip().upper() == "E402" for code in noqa_codes):
        without_noqa = re.sub(r"#\s*noqa(?::\s*[A-Za-z0-9_, -]+)?", "", masked,
                              flags=re.IGNORECASE)
        return bool(_SUPPRESSION_RE.search(without_noqa))
    return True


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _read_json(path):
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def _read_text(path):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except Exception:
        return ""


def _write_json(path, payload):
    safewrite.atomic_write_json(path, payload)
    return path


def _evidence_path(feature_dir, name):
    return os.path.join(feature_dir, "review", "evidence", name)


def _run_git(repo_root, args, timeout=60):
    proc = None
    try:
        proc = subprocess.Popen(
            ["git"] + list(args), cwd=repo_root,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, _err = proc.communicate(timeout=timeout)
    except Exception:
        if proc is not None:
            try:
                from .cmdutil import kill_tree
                kill_tree(proc)
            except Exception:
                pass
        return 1, ""
    if not isinstance(out, str):
        out = out.decode("utf-8", "replace")
    return proc.returncode, out


def _git_state(repo_root):
    from . import scan
    return scan.git_state(repo_root)


def workspace_fingerprint(repo_root):
    """当前工作区**内容**指纹 —— 只看文件内容，不看 HEAD 与 git 状态。

    只用于判断“验证之后代码是否又动过”，不是安全哈希，也不替代 git commit。

    **为什么不把 HEAD 和 git 状态算进去** —— 那样算出来的是「仓库状态」，
    不是「代码内容」：跑完测试再 ``git commit`` 一次（**文件字节一个没变**），
    指纹就变了，证据被判「过期」，于是每轮都要手工绕过。
    实测踩过：同样内容提交一次，验证结论就从「通过」翻成「不完整」。

    **现在的口径**：按**工作区文件内容**算 —— git 跟踪的文件按内容哈希，
    未跟踪的新文件也按内容哈希。提交与否都不影响它；
    真正改了代码内容，指纹才会变，证据才该过期。
    """
    digest = hashlib.sha256()
    files = _workspace_content_files(repo_root)
    if not files:
        # **认不出仓库时退回旧口径** —— 宁可保守判过期，也不要放过。
        from . import scan
        state = _git_state(repo_root)
        digest.update(to_text(state.get("head")).encode("utf-8"))
        for item in scan.collect_files(repo_root):
            path = to_text(item.get("path")).replace("\\", "/")
            if filters.is_plugin_artifact_path(path):
                continue
            digest.update(("\0%s\0" % path).encode("utf-8"))
            absolute = os.path.join(repo_root, path.replace("/", os.sep))
            digest.update(_file_digest(absolute))
        return digest.hexdigest()
    for path in files:
        digest.update(("\0%s\0" % path).encode("utf-8"))
        absolute = os.path.join(repo_root, path.replace("/", os.sep))
        digest.update(_file_digest(absolute))
    return digest.hexdigest()


def _file_digest(absolute):
    """单个文件的内容摘要（读不到就写一个固定标记）。"""
    try:
        with io.open(absolute, "rb") as handle:
            return hashlib.sha256(handle.read()).digest()
    except Exception:
        return b"<unreadable>"


def _workspace_content_files(repo_root):
    """工作区里参与指纹的文件（相对路径，已排序）。

    **跟踪文件 + 未跟踪的新文件** —— 忽略构建产物与依赖目录
    （``target/`` / ``node_modules/`` 之类，内容变来变去，与代码无关）。

    **插件自己的产物目录也不参与**（``.autobizdevops/`` / ``.autobiz-ab-*``，
    口径见 ``filters.is_plugin_artifact_path``）—— 项目目录就是仓库根时
    （本插件最常见的部署方式），每写一份证据、每落一次日志，仓库里就多出
    未跟踪文件，指纹每次都变，于是「验证之后代码又变了」这条提示会
    **每条命令都报一遍**，把真信号淹掉。插件产物不是被测代码，
    不该参与「代码有没有变」的判断。
    """
    if not repo_root or not os.path.isdir(repo_root):
        return []
    tracked = []
    code, out = _run_git(repo_root, ["ls-files", "-z"])
    if code == 0 and out:
        tracked = [item for item in out.split("\0") if item]
    untracked = []
    code, out = _run_git(repo_root,
                         ["ls-files", "-z", "--others", "--exclude-standard"])
    if code == 0 and out:
        untracked = [item for item in out.split("\0") if item]
    files = []
    for path in sorted(set(tracked) | set(untracked)):
        normalized = path.replace("\\", "/")
        if not normalized or normalized.startswith(".git/"):
            continue
        if filters.is_plugin_artifact_path(normalized):
            continue
        files.append(normalized)
    return files


def _parse_diff(diff):
    """unified=0 diff → 新增/删除行与删除文件。"""
    added = []
    removed = []
    deleted = set()
    current_file = ""
    old_file = ""
    in_header = False
    new_line = 0
    old_line = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            in_header = True
            continue
        match = _HUNK_RE.match(raw)
        if match:
            in_header = False
            old_line = int(match.group(1))
            new_line = int(match.group(2))
            continue
        if in_header:
            if raw.startswith("+++ "):
                value = raw[4:].strip()
                if value == "/dev/null":
                    current_file = old_file
                    if old_file:
                        deleted.add(old_file)
                else:
                    current_file = value[2:] if value.startswith("b/") else value
            elif raw.startswith("--- "):
                value = raw[4:].strip()
                old_file = "" if value == "/dev/null" else (
                    value[2:] if value.startswith("a/") else value)
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            added.append({"file": current_file, "line": new_line, "text": raw[1:]})
            new_line += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            removed.append({"file": old_file or current_file,
                            "line": old_line, "text": raw[1:]})
            old_line += 1
        elif raw.startswith(" "):
            new_line += 1
            old_line += 1
    return added, removed, deleted


def collect_diff(repo_root, base=None):
    """收集本次 diff；base 为空时与 HEAD 比，包含未跟踪文件。"""
    from . import scan
    state = _git_state(repo_root)
    args = ["diff", "--unified=0", "--no-ext-diff"]
    if base:
        args.append(base)
    else:
        args.append("HEAD")
    args.append("--")
    code, diff = _run_git(repo_root, args)
    if code != 0:
        diff = ""
    added, removed, deleted = _parse_diff(diff)
    untracked = []
    code, out = _run_git(repo_root, ["ls-files", "--others", "--exclude-standard", "-z"])
    if code == 0:
        untracked = [item.replace("\\", "/") for item in out.split("\0") if item]
    for path in untracked:
        if scan.is_excluded(path):
            continue
        text = _read_text(os.path.join(repo_root, path.replace("/", os.sep)))
        lines = text.splitlines()
        for index, line in enumerate(lines, 1):
            added.append({"file": path, "line": index, "text": line})
        if lines:
            diff += ("\ndiff --git a/%s b/%s\nnew file mode 100644\n"
                     "--- /dev/null\n+++ b/%s\n@@ -0,0 +1,%d @@\n%s\n"
                     % (path, path, path, len(lines),
                        "\n".join("+" + line for line in lines)))
    # status 能看到重命名/删除；diff 的 /dev/null 已覆盖大多数删除。
    for item in scan.collect_files(repo_root):
        if item.get("status") == "deleted":
            deleted.add(to_text(item.get("path")))
    return {
        "base": to_text(base or state.get("head") or "HEAD"),
        "head": to_text(state.get("head")),
        "branch": to_text(state.get("branch")),
        "dirty": bool(state.get("dirty")),
        "diff": diff,
        "added": added,
        "removed": removed,
        "deleted": sorted(deleted),
        "untracked": untracked,
    }


def _is_test(path):
    return bool(_TEST_PATH_RE.search(to_text(path).replace("\\", "/")))


def _constraint_key(text):
    value = to_text(text).strip()
    if value.startswith("|"):
        cells = [cell.strip() for cell in value.split("|") if cell.strip()]
        return cells[0] if cells else ""
    if value.startswith("- ") or value.startswith("* "):
        return value[2:].split(":", 1)[0].strip()
    return ""


def _is_exception_row(text):
    return bool(re.match(r"^\|\s*(?:W|E)\d+\s*\|", to_text(text).strip()))


def _thresholds(text):
    value = to_text(text)
    result = []
    for match in re.finditer(r"\d+(?:\.\d+)?", value):
        before = value[max(0, match.start() - 32):match.start()].lower()
        after = value[match.end():match.end() + 42].lower()
        direction = None
        if re.search(r"(?:>=|≥|at least|minimum|must not fall|must not drop)\s*$", before) \
                or re.match(r"^\s*\S*\s*(?:or more|or higher|must not fall|must not drop)", after):
            direction = "min"
        elif re.search(r"(?:<=|≤|at most|maximum|must not grow|must not exceed)\s*$", before) \
                or re.match(r"^\s*\S*\s*(?:or less|or lower|must not grow|must not exceed)", after):
            direction = "max"
        result.append((float(match.group(0)), direction))
    return result


def _constraint_findings(added, removed):
    findings = []
    removed_rules = {}
    added_rules = {}
    for item in removed:
        if not item["file"].endswith("CONSTRAINTS.md"):
            continue
        key = _constraint_key(item["text"])
        if key:
            removed_rules.setdefault(key, []).append(item)
    for item in added:
        if not item["file"].endswith("CONSTRAINTS.md"):
            continue
        if _is_exception_row(item["text"]):
            findings.append({
                "rule": "new-exception", "severity": "medium",
                "file": item["file"], "line": item["line"],
                "message": "CONSTRAINTS.md 新增豁免；必须有负责人和过期时间",
            })
        key = _constraint_key(item["text"])
        if key:
            added_rules.setdefault(key, []).append(item)
    for key, old_items in removed_rules.items():
        old = old_items[0]
        new_items = added_rules.get(key) or []
        if _is_exception_row(old["text"]):
            continue
        if not new_items:
            findings.append({
                "rule": "rule-removed", "severity": "high",
                "file": old["file"], "line": old["line"],
                "message": "质量约束「%s」被删除" % key,
            })
            continue
        new = new_items[0]
        before = _thresholds(old["text"])
        after = _thresholds(new["text"])
        verdict = ""
        for index, (number, direction) in enumerate(before):
            if index >= len(after):
                verdict = "threshold-removed"
                break
            current, new_direction = after[index]
            if current == number:
                continue
            if direction == "min" and current < number:
                verdict = "threshold-loosened"
                break
            if direction == "max" and current > number:
                verdict = "threshold-loosened"
                break
            if direction is None or new_direction != direction:
                verdict = "threshold-changed"
                break
        if verdict:
            findings.append({
                "rule": verdict, "severity": "high" if verdict != "threshold-changed" else "medium",
                "file": old["file"], "line": old["line"],
                "message": "质量约束「%s」的阈值被降低或改变" % key,
            })
    return findings


def check_quality_floor(repo_root, base=None):
    """diff 级质量底线 → 结构化结果。"""
    from . import scan
    if not scan.git_repo_ok(repo_root):
        return {
            "checkedAt": _now(), "base": to_text(base), "head": "", "branch": "",
            "dirty": False, "changedFiles": 0, "findings": [],
            "outcome": "incomplete",
            "summary": "无法确定 diff（不是 git 仓库或 git 不可用）",
        }
    change = collect_diff(repo_root, base)
    findings = []
    for item in change["added"]:
        text = item["text"]
        file = item["file"]
        code_text = _mask_strings(text)
        if _is_code_file(file) and _is_test(file) and _SKIP_RE.search(code_text):
            findings.append({
                "rule": "test-skipped", "severity": "high", "file": file,
                "line": item["line"], "message": "新增跳过/忽略测试",
            })
        if _is_code_file(file) and _suppression_hit(text):
            findings.append({
                "rule": "checker-silenced", "severity": "high", "file": file,
                "line": item["line"], "message": "新增检查抑制注释",
            })
        if _is_code_file(file) and _STUB_RE.search(code_text):
            findings.append({
                "rule": "unfinished-work", "severity": "high", "file": file,
                "line": item["line"], "message": "新增空实现、空 catch 或 TODO",
            })
    for file in change["deleted"]:
        if _is_test(file):
            findings.append({
                "rule": "test-deleted", "severity": "high", "file": file,
                "line": "", "message": "删除了测试文件",
            })
    deleted = set(change["deleted"])
    for item in change["removed"]:
        if item["file"] in deleted or not _is_test(item["file"]):
            continue
        if _ASSERT_RE.search(_mask_strings(item["text"])):
            findings.append({
                "rule": "assertion-removed", "severity": "high", "file": item["file"],
                "line": item["line"], "message": "从现有测试中移除了断言",
            })
    findings.extend(_constraint_findings(change["added"], change["removed"]))
    return {
        "checkedAt": _now(),
        "base": change["base"],
        "head": change["head"],
        "branch": change["branch"],
        "dirty": change["dirty"],
        "changedFiles": len(set(item["file"] for item in change["added"]
                                + change["removed"] if item.get("file"))),
        "findings": findings,
        "outcome": "fail" if findings else "pass",
        "summary": "通过" if not findings else "未通过（%d 处）" % len(findings),
    }


def _normalize_source_path(path, repo_root):
    value = to_text(path).replace("\\", "/")
    if not value:
        return ""
    if os.path.isabs(value):
        try:
            value = os.path.relpath(value, repo_root).replace("\\", "/")
        except Exception:
            pass
    return value.lstrip("./")


def _parse_lcov(path, repo_root):
    result = {}
    current = ""
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                line = raw.strip()
                if line.startswith("SF:"):
                    current = _normalize_source_path(line[3:], repo_root)
                    result.setdefault(current, {})
                elif line.startswith("DA:") and current:
                    parts = line[3:].split(",")
                    if len(parts) >= 2:
                        try:
                            number = int(parts[0])
                            count = int(parts[1])
                        except Exception:
                            continue
                        result[current][number] = count
                elif line == "end_of_record":
                    current = ""
    except Exception:
        return {}
    return result


def _parse_jacoco_lines(path, repo_root):
    import xml.etree.ElementTree as ET
    result = {}
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return result
    for package in root.iter():
        if (package.tag or "").split("}")[-1] != "package":
            continue
        package_name = to_text(package.get("name")).replace(".", "/")
        for source in package:
            if (source.tag or "").split("}")[-1] != "sourcefile":
                continue
            name = to_text(source.get("name"))
            source_path = "%s/%s" % (package_name, name) if package_name else name
            lines = {}
            for child in source:
                if (child.tag or "").split("}")[-1] != "line":
                    continue
                try:
                    number = int(child.get("nr"))
                except Exception:
                    continue
                covered = int(child.get("ci") or 0)
                missed = int(child.get("mi") or 0)
                if covered or missed:
                    lines[number] = covered
            result[_normalize_source_path(source_path, repo_root)] = lines
    return result


def _parse_coverage_final(path, repo_root):
    payload = _read_json(path)
    if not isinstance(payload, dict):
        return {}
    result = {}
    for raw_path, data in payload.items():
        if not isinstance(data, dict):
            continue
        statements = data.get("statementMap") or {}
        counts = data.get("s") or {}
        lines = {}
        for key, info in statements.items():
            if not isinstance(info, dict):
                continue
            start = info.get("start") or {}
            try:
                number = int(start.get("line"))
                count = int(counts.get(key) or 0)
            except Exception:
                continue
            lines[number] = max(lines.get(number, 0), count)
        result[_normalize_source_path(raw_path, repo_root)] = lines
    return result


def _parse_cobertura_lines(path, repo_root):
    """Cobertura / coverage.py 的 ``coverage.xml`` → ``{源文件: {行号: 命中数}}``。"""
    import xml.etree.ElementTree as ET
    result = {}
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return result
    for node in root.iter():
        if (node.tag or "").split("}")[-1] not in ("class", "file"):
            continue
        name = to_text(node.get("filename") or "")
        if not name:
            continue
        lines = result.setdefault(_normalize_source_path(name, repo_root), {})
        for child in node.iter():
            if (child.tag or "").split("}")[-1] != "line":
                continue
            try:
                number = int(child.get("number"))
                hits = int(child.get("hits") or 0)
            except Exception:
                continue
            lines[number] = max(lines.get(number, 0), hits)
    return result


#: 覆盖率报告 → 解析器。**按全仓发现**：多模块 Maven 的 JaCoCo 在
#: ``模块/target/site/jacoco/jacoco.xml``，Gradle 在 ``build/reports/jacoco/...``，
#: Python / Cobertura 是 ``coverage.xml`` —— 只认仓库根的几个固定路径会整类漏掉。
_COVERAGE_REPORTS = {
    "lcov.info": _parse_lcov,
    "coverage.info": _parse_lcov,
    "jacoco.xml": _parse_jacoco_lines,
    "jacocotestreport.xml": _parse_jacoco_lines,
    "coverage.xml": _parse_cobertura_lines,
    "coverage-final.json": _parse_coverage_final,
}
_COVERAGE_SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__",
                       ".tox", ".idea"}

#: 覆盖率报告的新鲜度容差（秒）—— 与 JUnit 报告认归属同一个口径：
#: 文件系统时间戳精度有限，卡在同一秒里的报告不该被判成过期。
_COVERAGE_FRESHNESS_TOLERANCE = 1


def _discover_coverage_reports(repo_root):
    """全仓找已知的覆盖率报告 → ``[(相对路径, 绝对路径, 解析器, mtime), …]``。

    ``mtime`` 用来判断报告的新旧 —— 同一份文件可能同时存在上一轮的报告和
    本轮的报告，只看「有没有」会把旧报告当成新证据。
    """
    reports = []
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = sorted(name for name in dirs if name not in _COVERAGE_SKIP_DIRS)
        for name in sorted(files):
            parser = _COVERAGE_REPORTS.get(name.lower())
            if not parser:
                continue
            path = os.path.join(root, name)
            relative = os.path.relpath(path, repo_root).replace(os.sep, "/")
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            reports.append((relative, path, parser, mtime))
    return reports


def _coverage_cutoff(feature_dir):
    """覆盖率报告的全局新鲜度基线（epoch 秒）；拿不到返回 ``None``（不设限）。

    基线取**本轮开始的时刻**：

    - ``runtime-state.json`` 的 ``startedAt`` —— 测试管道这一轮从哪一刻开始；
    - ``test-runs.json`` 的 ``startedAt`` —— 没走管道、手动跑测试的那一轮。

    比基线还旧的报告**不是这一轮跑出来的** —— 它测的是上一版代码，
    混进来只会把变更行覆盖率算虚高。拿不到轮次记录就不设限（不猜）。
    """
    if not feature_dir:
        return None
    for name in ("runtime-state.json", "test-runs.json"):
        payload = _read_json(_evidence_path(feature_dir, name))
        if not isinstance(payload, dict):
            continue
        stamp = _epoch(payload.get("startedAt"))
        if stamp:
            return stamp
        tests = payload.get("tests")
        if isinstance(tests, dict):
            stamp = _epoch(tests.get("startedAt"))
            if stamp:
                return stamp
    return None


def _source_mtime(repo_root, relative):
    """某个源文件的修改时间（epoch 秒）；读不到返回 ``None``。"""
    try:
        return os.path.getmtime(
            os.path.join(repo_root, str(relative).replace("/", os.sep)))
    except OSError:
        return None


def _coverage_for_file(maps, changed_path):
    direct = maps.get(changed_path)
    if direct is not None:
        return direct
    name = changed_path.rsplit("/", 1)[-1]
    matches = []
    for path, lines in maps.items():
        if path == changed_path or path.endswith("/" + changed_path) \
                or changed_path.endswith("/" + path) \
                or (path.rsplit("/", 1)[-1] == name and "/" not in changed_path):
            matches.append(lines)
    if len(matches) == 1:
        return matches[0]
    return {}


def _coverage_lines_for_file(reports, changed_path, source_mtime=None):
    """这份文件该采信哪份报告 → ``(行数据, 报告相对路径)``。

    两条规则：

    1. **报告不能比它测的代码旧** —— 代码改了以后生成的老报告，测的是上一版；
    2. 同一份文件有多份报告时取**最新的那份** —— 旧报告说「这行覆盖了」、
       新报告说「没覆盖」时采信旧的，覆盖率就虚高了。
    """
    for report in reports:
        if source_mtime is not None \
                and report["mtime"] < source_mtime - _COVERAGE_FRESHNESS_TOLERANCE:
            continue
        candidate = _coverage_for_file(report["lines"], changed_path)
        if candidate:
            return candidate, report["relative"]
    return {}, ""


def compute_changed_line_coverage(repo_root, base=None, feature_dir=""):
    """变更行覆盖率；没有可匹配的可执行行时返回 None，不猜。

    **只认这一轮的报告** —— 旧报告（上一轮构建留下的、仓库里签入的）说
    「这行覆盖了」，本轮报告说「没覆盖」时，采信旧的就把覆盖率算虚高。
    """
    change = collect_diff(repo_root, base)
    by_file = {}
    for item in change["added"]:
        if item.get("file"):
            by_file.setdefault(item["file"], set()).add(int(item["line"]))
    if not by_file:
        return None

    cutoff = _coverage_cutoff(feature_dir)
    reports = []
    stale = []
    for relative, path, parser, mtime in _discover_coverage_reports(repo_root):
        if cutoff is not None and mtime < cutoff - _COVERAGE_FRESHNESS_TOLERANCE:
            stale.append(relative)
            continue
        parsed = parser(path, repo_root)
        if not parsed:
            continue
        reports.append({"mtime": mtime, "relative": relative, "lines": parsed})
    if not reports:
        return None
    # **同一份文件有新旧两份报告时取新的那份** —— 不是把两份合并。
    reports.sort(key=lambda item: item["mtime"], reverse=True)

    total = covered = 0
    files = []
    used = []
    for path, changed_lines in sorted(by_file.items()):
        lines, source = _coverage_lines_for_file(
            reports, path, _source_mtime(repo_root, path))
        matched = sorted(number for number in changed_lines if number in lines)
        if not matched:
            continue
        file_covered = sum(1 for number in matched if lines[number] > 0)
        total += len(matched)
        covered += file_covered
        if source not in used:
            used.append(source)
        files.append({"file": path, "total": len(matched),
                      "covered": file_covered, "missed": len(matched) - file_covered,
                      "report": source})
    if total <= 0:
        return None
    return {
        "checkedAt": _now(),
        "base": change["base"], "head": change["head"],
        "total": total, "covered": covered, "missed": total - covered,
        "percent": int(round(100.0 * covered / total)),
        "files": files, "method": used[0] if used else "",
        "evidence": used[0] if used else "",
        "reports": used,
        "staleReports": stale,
        "since": cutoff,
        "sinceAt": time.strftime("%Y-%m-%dT%H:%M:%S",
                                 time.localtime(cutoff)) if cutoff else "",
        "scope": "changed",
    }


def _contract_paths(feature_dir):
    paths = []
    for name in ("PRD.md", "plan.md", "proposal.md", "design.md"):
        path = os.path.join(feature_dir, name)
        if os.path.isfile(path):
            paths.append(name)
    specs = os.path.join(feature_dir, "specs")
    if os.path.isdir(specs):
        for root, dirs, files in os.walk(specs):
            dirs[:] = sorted(item for item in dirs if item != "__pycache__")
            for name in sorted(files):
                if name.lower().endswith(".md"):
                    paths.append(os.path.relpath(os.path.join(root, name), feature_dir)
                                 .replace("\\", "/"))
    return paths


def build_independent_review_package(feature_dir, repo_root, review=None, base=None):
    """生成独立审查包与 diff；不覆盖 reviewer 已写的结果。"""
    change = collect_diff(repo_root, base)
    review_dir = os.path.join(feature_dir, "review")
    diff_path = os.path.join(review_dir, REVIEW_DIFF_FILE)
    safewrite.atomic_write_text(diff_path, change["diff"])

    findings = []
    if isinstance(review, dict):
        try:
            from . import run as review_run
            findings = review_run.collect_findings(review.get("results") or [])
        except Exception:
            findings = []
    evidence_summary = {}
    try:
        from . import evidence as review_evidence
        collected, _trace = review_evidence.collect_evidence(feature_dir, repo_root)
        evidence_summary = dict((key, value.get("status") if isinstance(value, dict)
                                 else to_text(value))
                                for key, value in collected.items())
    except Exception:
        evidence_summary = {}

    package = {
        "createdAt": _now(),
        "repoRoot": os.path.abspath(repo_root),
        "base": change["base"], "head": change["head"],
        "branch": change["branch"], "dirty": change["dirty"],
        "codeFingerprint": workspace_fingerprint(repo_root),
        "diffPath": REVIEW_DIFF_FILE,
        "contracts": _contract_paths(feature_dir),
        "ruleFindings": findings,
        "evidence": evidence_summary,
        "reviewInstructions": [
            "只读审查，不修改工作区、索引或 HEAD。",
            "先判断规格/计划是否被满足，再判断代码质量。",
            "检查遗漏、额外实现、误解、边界、错误路径、并发、兼容性、安全与性能。",
            "测试必须验证真实行为；不能只看测试是否存在。",
            "规范没写但合理用户会期待的行为也要审查。",
            "无法从 diff 判断的项目单列 cannotVerify，不静默丢弃。",
        ],
        "outputContract": {
            "path": "review/evidence/independent-review.json",
            "verdict": "pass | needs_fixes | blocked",
            "codeFingerprint": "审查时的工作区指纹（模板已填，不要改）",
            "findings": "severity/file/line/message/suggestion",
            "cannotVerify": ["无法从 diff 判断的行为及建议补充的验证"],
        },
    }
    package_path = _write_json(os.path.join(review_dir, REVIEW_PACKAGE_FILE), package)

    template_path = os.path.join(review_dir, REVIEW_TEMPLATE_FILE)
    if not os.path.exists(template_path):
        _write_json(template_path, {
            "verdict": "needs_fixes",
            "reviewer": "",
            "reviewedAt": "",
            "base": change["base"],
            "head": change["head"],
            "codeFingerprint": workspace_fingerprint(repo_root),
            "strengths": [],
            "findings": [],
            "cannotVerify": [],
            "note": "把本文件复制到 review/evidence/independent-review.json 并填写；模板本身不是证据。",
        })
    return {"package": package_path, "diff": diff_path,
            "template": template_path, "packageData": package}


def _epoch(value):
    text = to_text(value).strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S").timestamp()
    except Exception:
        try:
            return float(text)
        except Exception:
            return None


def _resolve_log(feature_dir, value):
    path = to_text(value).strip()
    if not path:
        return ""
    if not os.path.isabs(path):
        path = os.path.join(feature_dir, path)
    return os.path.normpath(path)


def check_fresh_verification(feature_dir, repo_root, stage="test"):
    """判断现有测试证据是否仍对应当前代码版本。

    **唯一事实源 = ``review/evidence/test-runs.json``** ——
    记录里跑过的命令、退出码、日志路径、当时的代码指纹都写在那里；
    本函数产出的 ``review/evidence/verification.json`` 是**结论**，
    **不参与**新鲜度判断（别把它当第二个事实源 —— 两份文件各说各话，
    读的人会以为看的是它，其实真正说了算的是 test-runs.json）。
    """
    current = _git_state(repo_root)
    current_fingerprint = workspace_fingerprint(repo_root)
    result = {
        "checkedAt": _now(), "stage": stage,
        "codeRef": current, "codeFingerprint": current_fingerprint,
        "commands": [], "outcome": "incomplete", "summary": "未验证",
    }
    if stage == "code":
        result["outcome"] = "pending"
        result["summary"] = "待测试阶段验证"
        result["reason"] = "code_done 只生成审查包与质量底线；新鲜测试证据由 test_done 前生成。"
        return result
    if not current.get("head"):
        result["outcome"] = "incomplete"
        result["summary"] = "无法绑定代码版本"
        result["reason"] = "当前目录不是可用的 git 仓库，不能证明证据对应当前代码。"
        return result

    runs_path = _evidence_path(feature_dir, "test-runs.json")
    runs = _read_json(runs_path)
    if not isinstance(runs, dict):
        result["reason"] = "没有 review/evidence/test-runs.json，无法证明命令在当前代码上运行过。"
        return result
    recorded_fingerprint = to_text(runs.get("finishedCodeFingerprint")
                                   or runs.get("codeFingerprint"))
    version_ok = bool(recorded_fingerprint) and recorded_fingerprint == current_fingerprint
    started = _epoch(runs.get("startedAt")) or _epoch((runs.get("tests") or {}).get("startedAt"))
    if started is None:
        try:
            started = os.path.getmtime(runs_path)
        except Exception:
            started = None

    records = []
    for phase in ("compile", "tests"):
        group = runs.get(phase) or {}
        for item in group.get("commands") or []:
            if isinstance(item, dict):
                records.append((phase, item))
    executed_tests = 0
    failed = False
    incomplete = not version_ok
    reasons = []
    if not version_ok:
        reasons.append("验证记录的工作区指纹与当前代码不一致")
        # **说清是哪些文件变了** —— 只报「指纹不一致」的话，人只能自己猜：
        # 是业务代码被改了（该重跑），还是验证过程自己加的测试脚手架
        # （证据仍然对得上代码）。这一条列表就是给人判断用的。
        changed = []
        try:
            from . import scan
            for item in scan.collect_files(repo_root):
                path = to_text(item.get("path")).replace("\\", "/")
                if path:
                    changed.append(path)
        except Exception:
            changed = []
        result["changedFiles"] = changed
        if changed:
            reasons.append(u"当前工作区有 %d 个改动文件（验证后动过的）：%s"
                           % (len(changed), u"、".join(changed[:20])))
    for phase, item in records:
        command = to_text(item.get("command"))
        exit_code = item.get("exitCode")
        skipped = bool(item.get("skipped") or item.get("rejected"))
        timed_out = bool(item.get("timedOut"))
        log_path = _resolve_log(feature_dir, item.get("logPath"))
        log_fresh = bool(log_path and os.path.isfile(log_path))
        if log_fresh and started is not None:
            try:
                log_fresh = os.path.getmtime(log_path) >= started - 2
            except Exception:
                log_fresh = False
        fresh = bool(not skipped and not timed_out and exit_code is not None
                     and log_fresh and version_ok)
        if phase == "tests" and fresh:
            executed_tests += 1
        if timed_out or skipped or exit_code not in (None, 0):
            failed = True
        if not fresh:
            incomplete = True
        result["commands"].append({
            "phase": phase, "command": command, "exitCode": exit_code,
            "timedOut": timed_out, "skipped": skipped,
            "logPath": to_text(item.get("logPath")), "fresh": fresh,
        })
    if not executed_tests:
        incomplete = True
        reasons.append("没有在当前代码版本上成功执行并留下日志的测试命令")
    counts = _read_json(_evidence_path(feature_dir, "unit-test.json"))
    if not isinstance(counts, dict) or int(counts.get("total") or 0) <= 0:
        incomplete = True
        reasons.append("没有有效的单元测试计数")
    if failed:
        result["outcome"] = "fail"
        result["summary"] = "未通过（存在失败、超时或未执行命令）"
    elif incomplete:
        result["outcome"] = "incomplete"
        result["summary"] = "证据不完整或已过期"
    else:
        result["outcome"] = "pass"
        result["summary"] = "通过（命令、日志与当前代码版本一致）"
    if reasons:
        result["reason"] = "；".join(reasons)
    return result


def run_checks(feature_dir, repo_root, stage="test", write_coverage=True):
    """生成质量底线、新鲜验证与变更行覆盖率产物。"""
    quality = check_quality_floor(repo_root)
    fresh = check_fresh_verification(feature_dir, repo_root, stage)
    paths = {
        "qualityFloor": _write_json(_evidence_path(feature_dir, QUALITY_FLOOR_FILE), quality),
        "verification": _write_json(_evidence_path(feature_dir, VERIFICATION_FILE), fresh),
    }
    coverage = None
    coverage_path = _evidence_path(feature_dir, CHANGED_COVERAGE_FILE)
    if write_coverage:
        coverage = compute_changed_line_coverage(repo_root, feature_dir=feature_dir)
        if coverage:
            paths["coverage"] = _write_json(coverage_path, coverage)
        elif os.path.isfile(coverage_path):
            # 这是本脚本生成的产物；当前没有可匹配数据时不能沿用旧覆盖率。
            try:
                os.remove(coverage_path)
            except OSError:
                pass
    return {"qualityFloor": quality, "verification": fresh,
            "coverage": coverage, "paths": paths}
