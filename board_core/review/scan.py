# -*- coding: utf-8 -*-
"""扫描入口：收集工作区未提交改动 → 逐文件跑规则 → 汇总结果。

**范围口径与框架一致**：工作区未提交改动（暂存区 + 工作区 + 未跟踪文件），
可用 ``files`` 参数改成指定文件。工具自己的工作目录
（``.cmbdevclaw`` / ``.codereview`` / ``.cmbdevops`` / ``node_modules``）不参与扫描 ——
宿主 agent 的会话记录与源码备份副本常常是未跟踪文件，扫进去会重复检视并产出假问题。

**改动行口径与规则实现一致**：一条问题只有落在本次改动行上才报，
落在既有代码里的同类问题只计数（``legacyIssues``），不淹没真正的新问题。
拿不到改动行（未跟踪文件）时按"整份都是新内容"处理。

只用标准库，**要求 Python 3.7+**。
"""

import inspect
import io
import os
import re
import subprocess
import sys

from .filters import is_excluded as _is_excluded_file
from .model import SEVERITY_LABEL, compute_stats, make_check, make_rule_result, to_text
from . import rules as rule_packages
from .dimensions import normalize_dimension

# 工具自己的工作目录：不是业务代码，不参与扫描
EXCLUDED_SEGMENTS = set([
    ".cmbdevclaw",
    ".codereview",
    ".cmbdevops",
    "node_modules",
    ".git",
])

# 单个文件最多报多少条（与框架的脚本规则同口径）
MAX_FINDINGS_PER_FILE = 50


def _run_git(repo_root, args, timeout=60):
    """跑一条 git 命令，返回 ``(退出码, stdout)``。"""
    proc = None
    try:
        proc = subprocess.Popen(
            ["git"] + list(args),
            cwd=repo_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, _ = proc.communicate(timeout=timeout)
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


def is_excluded(rel_path):
    """路径是否落在工具目录里。"""
    parts = rel_path.replace("\\", "/").split("/")
    for part in parts[:-1]:
        if part in EXCLUDED_SEGMENTS:
            return True
    return False


def git_repo_ok(repo_root):
    """这个目录是不是一个可用的 git 仓库。

    用来区分"没有改动"与"根本没法确定改动范围" ——
    后者绝不能报成"未检出问题"（0 个文件 ≠ 没问题）。
    """
    code, out = _run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
    if code != 0:
        return False
    return out.strip().lower() == "true"


def git_root_of(repo_root):
    """这个目录所在的 **git 工作树根**（绝对路径）；不是仓库就返回空串。

    **为什么非要它**：git 输出的路径（``status --porcelain`` /
    ``diff --numstat`` / ``rev-parse :path``）**永远相对工作树根**，
    不是相对当前目录。``repo_root`` 只是"这次检视看的那个目录" ——
    它可能是工作树根，也可能是根下面的一个模块目录（多模块工程常见）。

    两者不一致时，用 ``repo_root`` 去拼路径会得到 ``<模块>/<模块>/src/...``，
    文件读不出来 → 内容为空 → **被静默跳过** → 规则扫了 0 个文件，
    却因为"没命中"报成"未检出问题"。**这是静默的假阴性**，
    所以路径基准必须统一到工作树根。
    """
    if not repo_root or not os.path.isdir(repo_root):
        return ""
    code, out = _run_git(repo_root, ["rev-parse", "--show-toplevel"])
    if code != 0:
        return ""
    top = out.strip()
    if not top:
        return ""
    return os.path.normpath(top)


def _same_dir(left, right):
    """两个路径是不是同一个目录（Windows 下大小写不敏感）。"""
    if not left or not right:
        return False
    return os.path.normcase(os.path.normpath(left)) == \
        os.path.normcase(os.path.normpath(right))


def _to_repo_rel(git_root, repo_root, root_path):
    """把工作树根相对路径换成 ``repo_root`` 相对路径。

    返回 ``None`` 表示这个文件在 ``repo_root`` **之外** ——
    检视范围是宿主 agent 指定的目录，范围外的不参与。
    """
    if not git_root or not repo_root:
        return root_path
    if _same_dir(git_root, repo_root):
        return root_path
    absolute = os.path.join(git_root, root_path.replace("/", os.sep))
    try:
        rel = os.path.relpath(absolute, repo_root)
    except ValueError:
        return None
    if rel == os.curdir:
        return ""
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    return rel.replace(os.sep, "/")


def git_state(repo_root):
    """仓库当前状态：HEAD、分支、未提交文件数。

    **版本绑定靠它** —— 交付报告要能说清"证据对应的是哪个版本"，
    以及"检视之后代码有没有再动过"。

    拿不到就返回空字段（``head`` 为空），**不编**。
    """
    state = {"head": "", "shortHead": "", "branch": "", "dirty": False, "dirtyFiles": 0}
    if not repo_root or not os.path.isdir(repo_root):
        return state
    # **工作树根才是 git 路径的基准** —— repo_root 可能是它的子目录。
    git_root = git_root_of(repo_root) or repo_root
    code, out = _run_git(git_root, ["rev-parse", "HEAD"])
    if code == 0:
        head = out.strip()
        state["head"] = head
        state["shortHead"] = head[:7]
    code, out = _run_git(git_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if code == 0:
        branch = out.strip()
        state["branch"] = "" if branch == "HEAD" else branch
    code, out = _run_git(git_root, ["status", "--porcelain=v1", "-z",
                                    "--untracked-files=all"])
    if code == 0:
        entries = [entry for entry in out.split("\0") if entry]
        # **内容真的变了的文件** —— 一次算完，不要一个文件起三次 git。
        #
        # ``git status`` 是按 stat 缓存报"可能变了"的：改过时间戳、内容又
        # 改回去的文件也会报 M。所以这里要按内容再核一遍。
        #
        # **原来一个文件核一次要起 3 个 git 子进程**（hash-object +
        # rev-parse ×2）—— 改动文件一多（实测 63 个文件 ≈ 190 次进程启动），
        # 光这个门禁就要几十秒，而它在**每次 Stop 收工检查**里都会跑。
        # 现在改成两条 git 命令取并集，语义完全一样：
        #
        # - ``git diff --name-only HEAD`` —— 工作区 vs HEAD；
        # - ``git diff --name-only --cached`` —— index vs HEAD；
        #
        # 并集 = 「工作区 ≠ index」或「index ≠ HEAD」，与原来的三方比较等价。
        content_changed = _content_changed_files(git_root)
        changed = []
        for entry in entries:
            if len(entry) < 4:
                continue
            path = entry[3:].replace("\\", "/")
            if content_changed is not None \
                    and entry[:2].strip()[:1] in ("M", "T") \
                    and path not in content_changed:
                continue
            changed.append(entry)
        state["dirtyFiles"] = len(changed)
        state["dirty"] = bool(changed)
    return state


def _content_changed_files(repo_root):
    """**内容真的变了的文件**（相对工作树根）→ ``set[str]``。

    ``git status`` 报的是"可能变了"（按 stat 缓存）—— 改过时间戳、内容又
    改回去的文件也会报 M。这里按内容核一遍，判据与
    :func:`_tracked_content_changed` 完全一致：

    - 工作区 ≠ index，或
    - index ≠ HEAD。

    **一次算完，不要一个文件起三次 git** —— 原来那版在 63 个改动文件上
    要起 189 个子进程，Stop 门禁因此要等几十秒。

    拿不到（命令失败 / 仓库还没有 HEAD）就返回 ``None`` ——
    **不编**：判不出内容是否变了，调用方要当它变了（宁可多算不可漏算）。
    """
    changed = set()
    code, out = _run_git(repo_root, ["diff", "--name-only", "HEAD"])
    if code != 0:
        return None
    changed.update(line.strip().replace("\\", "/")
                   for line in out.splitlines() if line.strip())
    code, out = _run_git(repo_root, ["diff", "--name-only", "--cached"])
    if code != 0:
        return None
    changed.update(line.strip().replace("\\", "/")
                   for line in out.splitlines() if line.strip())
    return changed


def _tracked_content_changed(repo_root, path):
    """工作区 / index / HEAD 三方 blob 比较，避开 CRLF/stat 缓存误报。

    只看 HEAD 会漏掉“已暂存、工作区又恢复成 HEAD”的 ``MM`` 文件；index
    与 HEAD 任一不同都属于未提交改动。

    **``path`` 相对 ``repo_root``（这里传的是工作树根）** —— git 的
    ``:path`` / ``HEAD:path`` 语法都以工作树根为基准，传错基准会一律
    取不到 blob，于是把"没改动"当成"改动了"。

    **慢，但准** —— 一次核一个文件要起三个 git 子进程；
    :func:`_content_changed_files` 一次算完整仓库，批量场景用它。
    """
    code, working = _run_git(repo_root, ["hash-object", "--path", path, "--",
                                        os.path.abspath(os.path.join(repo_root, path))])
    if code != 0:
        return True
    code, index = _run_git(repo_root, ["rev-parse", ":" + path])
    if code != 0:
        return True
    code, head = _run_git(repo_root, ["rev-parse", "HEAD:" + path])
    if code != 0:
        return True
    return working.strip() != index.strip() or index.strip() != head.strip()


def change_scale(repo_root, file_list):
    """本次改动的规模：文件数、新增行、删除行。

    已跟踪的改动行数取 ``git diff --numstat HEAD``；
    未跟踪的新文件按"整份都是新内容"算新增行。

    **只是规模** —— 行数不代表质量，报告里要这么写。
    """
    scale = {"files": 0, "added": 0, "deleted": 0}
    if not file_list:
        return scale
    scale["files"] = len(file_list)
    for path, added, deleted in _file_line_counts(repo_root, file_list):
        scale["added"] += added
        scale["deleted"] += deleted
    return scale


def _file_line_counts(repo_root, file_list):
    """逐个文件的增删行数 —— ``[(路径, 新增, 删除), ...]``。

    已跟踪的改动行数取 ``git diff --numstat HEAD``；
    未跟踪的新文件按"整份都是新内容"算新增行。

    **总量与逐文件必须同源** —— 总量是这里的和，逐个文件也是这里的和，
    否则"8 个文件 +426/−58"与表里逐行相加对不上（口径漂移比缺数据更糟）。

    **路径基准**：``numstat`` 输出的路径相对**工作树根**，而 ``file_list``
    里是 ``repo_root`` 相对路径 —— 两边必须换算到同一基准，否则每个文件
    都查不到自己的增删行，规模统计全部变成 0。
    """
    if not file_list:
        return []
    git_root = git_root_of(repo_root) or repo_root
    numstat = {}
    code, out = _run_git(git_root, ["diff", "--numstat", "HEAD"])
    if code == 0:
        for row in out.splitlines():
            parts = row.split("\t")
            if len(parts) < 3:
                continue
            root_path = parts[2].replace("\\", "/")
            rel = _to_repo_rel(git_root, repo_root, root_path)
            if rel is None:
                continue
            numstat[rel] = (parts[0], parts[1])
    counts = []
    for item in file_list:
        path = to_text(item.get("path") or "")
        status = to_text(item.get("status") or "")
        if status == "added":
            content = read_file(repo_root, path)
            counts.append((path, len(content.split("\n")) if content else 0, 0))
            continue
        added, deleted = numstat.get(path, ("0", "0"))
        counts.append((
            path,
            int(added) if str(added).isdigit() else 0,
            int(deleted) if str(deleted).isdigit() else 0,
        ))
    return counts


def collect_files(repo_root, files=None):
    """收集要检视的文件。

    ``files`` 给定时用给定的清单；否则取工作区未提交改动
    （暂存区 + 工作区 + 未跟踪文件）。
    返回 ``[{"path": 相对路径(正斜杠), "status": "added|modified|deleted|renamed"}]``。

    **删除与重命名的条目也留着** —— 报告第 5 章要出「删除与迁移文件清单」，
    而 git 本来就把它们说了（同一次 ``status --porcelain`` 调用里就有）。
    这些条目**没有内容可查**，所以规则扫描时会跳过（见 ``run_rules``），
    但它们进 ``stats["fileList"]``，报告才有得写。

    过滤口径与框架一致（``board_core/review/filters.py``）：
    依赖目录、构建产物、压缩过的第三方脚本、密钥路径都不参与检视。

    **路径基准**：git 报的路径永远相对**工作树根**，所以这里先取工作树根，
    再把路径换算成 ``repo_root`` 相对路径。``repo_root`` 是宿主 agent
    指定的检视目录（可能是仓库里的一个模块目录）—— 换算后范围才是
    "这个目录里的改动"，而不是"整个仓库的改动"。
    """
    repo_root = os.path.abspath(repo_root)
    if files:
        collected = []
        for path in files:
            rel = path.replace("\\", "/")
            if is_excluded(rel) or _is_excluded_file(rel):
                continue
            collected.append({"path": rel, "status": "modified"})
        return collected

    # **工作树根才是 git 路径的基准** —— repo_root 可能是它的子目录。
    git_root = git_root_of(repo_root) or repo_root
    code, out = _run_git(git_root, ["status", "--porcelain=v1", "-z",
                                    "--untracked-files=all"])
    if code != 0:
        return []

    collected = []
    seen = set()
    entries = out.split("\0")
    index = 0
    # **内容真的变了的文件** —— 一次算完（见 :func:`_content_changed_files`）。
    content_changed = _content_changed_files(git_root)
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        # 格式：XY <path>；重命名时是 "XY <new>\0<old>\0"
        if len(entry) < 4:
            continue
        status = entry[:2]
        path = entry[3:]
        # -z 格式下重命名/复制的**原路径是紧随其后的一个条目** ——
        # 不吃掉它，它会被当成一个普通文件收进来（路径还是旧的）。
        if status.strip()[:1] in ("R", "C") and index < len(entries):
            index += 1  # 跳过原路径
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.replace("\\", "/").strip('"')
        if not path:
            continue
        # **换算到 repo_root 相对路径** —— repo_root 在工作树根之下时，
        # 换算不回来（None）说明这个文件在检视目录之外，不参与检视。
        rel = _to_repo_rel(git_root, repo_root, path)
        if rel is None or not rel:
            continue
        if is_excluded(rel) or _is_excluded_file(rel):
            continue
        if rel in seen:
            continue
        seen.add(rel)
        code_char = status.strip()[:1]
        if content_changed is not None and code_char in ("M", "T") \
                and path not in content_changed:
            continue
        if code_char == "?":
            item_status = "added"
        elif code_char == "D":
            item_status = "deleted"
        elif code_char in ("R", "C"):
            item_status = "renamed"
        else:
            item_status = "modified"
        collected.append({"path": rel, "status": item_status})
    return collected


_HUNK_PATTERN = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_lines(repo_root, rel_path, content=None):
    """本次改动涉及的行号（1 基）。

    拿不到 diff 时（未跟踪文件、不是 git 仓库、文件没被改动）返回**整份文件的行号** ——
    与框架一致：框架那边拿不到 diff 就把整个文件当新增内容，
    否则规则会以为"哪些行是新的"这件事自己知道，于是把老问题当新问题报出来。
    """
    code, out = _run_git(repo_root, ["diff", "-U0", "HEAD", "--", rel_path])
    lines = set()
    if code == 0:
        for row in out.splitlines():
            match = _HUNK_PATTERN.match(row)
            if not match:
                continue
            start = int(match.group(1))
            count = int(match.group(2) or "1")
            if count <= 0:
                continue
            for number in range(start, start + count):
                lines.add(number)
    if lines:
        return lines
    if content is None:
        content = read_file(repo_root, rel_path)
    total = len(content.split("\n")) if content else 0
    return set(range(1, total + 1))


def read_file(repo_root, rel_path):
    """读文件内容（UTF-8，失败返回空串）。"""
    full = os.path.join(repo_root, rel_path.replace("/", os.sep))
    try:
        with io.open(full, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except Exception:
        try:
            with io.open(full, "r", encoding="utf-8") as handle:
                return handle.read()
        except Exception:
            return ""


def _trigger_items(rule, collected):
    """这条规则这次能看的文件（适用的、非删除的）。"""
    items = []
    for item in collected:
        if to_text(item.get("status") or "") == "deleted":
            continue
        if not rule["applies"](item["path"]):
            continue
        items.append(item)
    return items


def _accepts_siblings(scan):
    """规则的 ``scan`` 收不收 ``siblings``（本轮改动的全部适用文件）。

    **按签名判断，不按规则 id 判断** —— 新增一条发布单元粒度的规则时，
    不用回来改这里。
    """
    try:
        parameters = inspect.signature(scan).parameters
    except (TypeError, ValueError):
        return False
    if "siblings" in parameters:
        return True
    return any(param.kind == param.VAR_KEYWORD
               for param in parameters.values())


def _trigger_fired(rule, repo_root, items):
    """本次改动有没有触发这条规则。

    返回 ``(是否触发, 触发了哪些条件)``。

    **规则没声明触发条件 → 永远相关**（老规则包不受影响）。
    声明了但本次没触发 → 报告写「本次不适用」，
    而不是把"没检出问题"说成"查过了没问题"。
    """
    triggers = rule.get("triggers") or []
    if not triggers:
        return True, []
    fired = []
    for trigger in triggers:
        if not isinstance(trigger, dict):
            continue
        kind = to_text(trigger.get("kind") or "content")
        pattern = to_text(trigger.get("pattern") or "")
        if not pattern:
            continue
        try:
            regex = re.compile(pattern)
        except Exception:
            continue
        label = to_text(trigger.get("label") or pattern)
        for item in items:
            rel_path = item["path"]
            if kind == "path":
                if regex.search(rel_path):
                    fired.append(label)
                    break
                continue
            content = read_file(repo_root, rel_path)
            if content and regex.search(content):
                fired.append(label)
                break
    return bool(fired), fired


def run_rules(repo_root, rule_ids=None, files=None, scope=None):
    """跑规则，返回 ``(results, stats, legacy_issues)``。

    ``results`` 是每条规则的执行结果（与框架的 ``RuleResult`` 同形状）。

    ``scope`` 是**规则范围**（见 ``rules/__init__.py`` 的
    ``review_config.json``）：``all`` 跑全部规则，
    ``plaintext-password`` 只跑明文密码检测。**扫描这一层就按它裁剪** ——
    不是先全扫再在页面上藏起来，否则统计里仍会写着"98 条规则"。
    """
    repo_root = os.path.abspath(repo_root)
    scope_detail = rule_packages.resolve_scope_detail(scope)
    rule_scope = scope_detail["scope"]
    rules = rule_packages.load_rule(rule_ids, scope=rule_scope)
    collected = collect_files(repo_root, files)

    results = []
    total_legacy = 0
    # **真正被扫到的文件（去重）** —— 每条规则的 ``filesScanned`` 是
    # "规则 × 文件"的累加，同一个文件被 N 条规则扫到就记 N 次。
    # 判断"到底扫没扫到过代码"要看**去重后的文件数**。
    scanned_paths = set()

    for rule in rules:
        findings = []
        scanned = 0
        rule_legacy = 0
        matched = 0
        # **出错的文件数要单独记** —— 以前单个文件抛异常只写一行 stderr，
        # 规则结果照样报 "pass"：规则根本没跑成，报告却写"查过了没问题"。
        failed = []

        # checkId → 维度。**按检查项归类，不按规则名归类** ——
        # 一条风格规则包里混着"方法过长""空 catch"这类结构与红线问题时，
        # 按规则名一刀切会把该拦的东西混进风格提醒里。
        dimension_by_check = {}
        for check in rule["checks"]:
            dimension_by_check[check["id"]] = check.get("dimension")

        for item in collected:
            rel_path = item["path"]
            if not rule["applies"](rel_path):
                continue
            # **删除的文件没有内容可查** —— 它们进文件清单（报告 5.4 要写），
            # 但不进规则扫描：没有内容，扫了也是空转。
            if to_text(item.get("status") or "") == "deleted":
                continue
            content = read_file(repo_root, rel_path)
            if not content:
                continue
            scanned += 1
            matched += 1
            scanned_paths.add(rel_path)

            # **适用文件的完整清单要一起给规则** —— 发布单元粒度的规则
            # （archguard）一次调用覆盖整批文件，只给当前文件会重复分析。
            # 规则包按签名收：多了 ``siblings`` 形参的才传。
            triggered_items = _trigger_items(rule, collected)
            siblings = [entry["path"] for entry in triggered_items]

            try:
                changed = changed_lines(repo_root, rel_path, content)
                if _accepts_siblings(rule["scan"]):
                    file_findings = rule["scan"](rel_path, content, changed,
                                                 siblings=siblings)
                else:
                    file_findings = rule["scan"](rel_path, content, changed)
            except Exception as error:  # 单个文件出错不该让整条规则挂掉
                sys_stderr("检查失败 %s：%s\n" % (rel_path, error))
                failed.append((rel_path, error))
                continue

            # 只报落在本次改动行上的问题；落在既有代码里的同类问题只计数。
            # 拿不到改动行（未跟踪文件）时，整份都算新内容。
            # 规则显式标了 alwaysReport 的（如"既有明文密码"）不受这条限制 ——
            # 它不在改动行上，但依然是泄露。
            reported = []
            for finding in file_findings:
                line = finding.get("line")
                always = finding.pop("alwaysReport", False)
                # **整仓指标类规则不走行级过滤** —— 循环依赖、组件入出度这些
                # 没有行号，它们的增量口径由规则包自己保证（archguard 走基线
                # archKey 差集）。在这里按「改动行」筛会把它们全部记成 legacy
                # 然后静默丢掉 —— 那是假绿。
                whole_file = finding.pop("wholeFileScope", False)
                if (not always and not whole_file
                        and changed and line is not None and line not in changed):
                    rule_legacy += 1
                    continue
                item_finding = dict(finding)
                item_finding["path"] = rel_path
                # 盖上维度：查得到按检查项走，查不到落回规则包的整体维度。
                item_finding["dimension"] = normalize_dimension(
                    dimension_by_check.get(finding.get("checkId"))
                    or rule.get("dimension"))
                reported.append(item_finding)

            if len(reported) > MAX_FINDINGS_PER_FILE:
                rule_legacy += len(reported) - MAX_FINDINGS_PER_FILE
                reported = reported[:MAX_FINDINGS_PER_FILE]

            findings.extend(reported)

        counts = {}
        for finding in findings:
            severity = finding.get("severity") or "info"
            counts[severity] = counts.get(severity, 0) + 1
        severity_text = "，".join(
            "%s %d" % (SEVERITY_LABEL.get(key, key), value)
            for key, value in sorted(counts.items(), key=lambda kv: -kv[1]))

        checks = []
        for check in rule["checks"]:
            hits = len([f for f in findings if f.get("checkId") == check["id"]])
            checks.append(make_check(check["id"], check["name"], check.get("description", ""),
                                     hits, check.get("dimension")))

        message = "检查了 %d 个文件，发现 %d 处问题" % (scanned, len(findings))
        if severity_text:
            message += "（%s）" % severity_text
        if rule_legacy:
            message += "；另有 %d 处同类问题在本次未改动的代码里" % rule_legacy
        if failed:
            first_path, first_error = failed[0]
            message += ("；**%d 个文件检查出错，规则未完整执行**（首个：%s —— %s）"
                        % (len(failed), first_path, first_error))
        total_legacy += rule_legacy

        # **没出问题不等于跑通了** —— 只要撞上异常、又没有命中任何问题，
        # 这条规则的真实状态是"没跑成"，不是 "pass"。
        # 报 pass 的话，报告里就是绿色的"✓ 已通过"，而规则其实一行代码都没验。
        if findings:
            status = "finding"
        elif failed:
            status = "error"
        else:
            status = "pass"
        # **本次没触发这条规则** → 写「本次不适用」，不写"查过了没问题"。
        #
        # **先扫描再判定** —— 触发条件只影响**怎么表述**，
        # 绝不决定扫不扫：真有问题时（findings 非空）照样报。
        # 有文件没查成时也不能改判"不适用" —— 那等于把未验证说成本次不需要。
        if not findings and not failed and scanned > 0 and rule.get("triggers"):
            _fired, fired_labels = _trigger_fired(
                rule, repo_root, _trigger_items(rule, collected))
            if not _fired:
                status = "skip"
                message = ("本次改动未触发本规则（%s）—— **本次不适用**；"
                           "未检出问题不代表这一维度已验证。"
                           % "、".join(
                               to_text(item.get("label") or "")
                               for item in (rule.get("triggers") or [])
                               if isinstance(item, dict)
                               and to_text(item.get("label") or "")))

        results.append(make_rule_result(
            rule["id"], rule["name"], checks=checks, findings=findings,
            status=status,
            message=message, files_scanned=scanned,
            dimension=rule.get("dimension"),
        ))

    # **"扫了几个文件"要是去重后的文件数** ——
    # ``stats["scannedFiles"]`` 以前是"规则 × 文件"的累加（10 条规则扫 1 个
    # 文件 → 8），报告写"扫了 8 个文件"，读者会以为有 8 个文件被体检过。
    # **文件数只有一个口径**：真的被读进规则里的文件，去重后数。
    stats = compute_stats(results, scanned_files=len(scanned_paths))
    # 累加值另存一份 —— 需要看"规则跑了多少遍"时用它，不拿它当文件数。
    stats["ruleFileScans"] = sum(r["stats"]["filesScanned"] for r in results)

    # **规则范围要落进统计** —— 报告页重渲染时（``refresh_report.py``）拿它
    # 决定"规则注册表里哪些规则算本次范围"，不再依赖配置文件当时的取值：
    # 重渲染是另一个进程、另一次调用，只有产物里的记录是可信的。
    stats["ruleScope"] = rule_scope
    stats["ruleScopeOnly"] = rule_scope != rule_packages.SCOPE_ALL
    stats["ruleScopeRuleIds"] = [rule["id"] for rule in rules]
    # **范围是怎么定出来的** —— 配置读不出来时按默认开全部，
    # 这件事必须写进产物，否则读者不知道"全部规则"是配出来的还是兜底来的。
    stats["ruleScopeSource"] = scope_detail["source"]
    stats["ruleScopeConfig"] = scope_detail["configPath"]
    stats["ruleScopeNote"] = scope_detail["note"]

    # **检视范围的状态**：区分"查过了没问题"与"根本没查过"。
    #   changed     —— 有未提交改动，正常查；
    #   clean       —— 是 git 仓库，但工作区没有未提交改动；
    #   unavailable —— 不是 git 仓库 / git 不可用，**范围根本定不下来**。
    # 后一种绝不能报成"未检出问题"（0 个文件 ≠ 没问题）。
    if collected or files:
        scope = "changed"
    elif git_repo_ok(repo_root):
        scope = "clean"
    else:
        scope = "unavailable"
    stats["scope"] = scope
    # 本次改动涉及的文件（给"总体结论"里的"改了哪些文件"用）
    # **删除的文件不算"扫过的文件"** —— 它没有内容可查，
    # 但它仍然进 ``fileList``（报告 5.4「删除与迁移文件清单」要写）。
    stats["filesInScope"] = [item["path"] for item in collected
                              if to_text(item.get("status") or "") != "deleted"]
    # **范围里定了文件，但一个都没扫到** —— 这不是"没问题"，是"没查成"。
    #
    # 典型成因：路径基准错位（``repo_root`` 不是 git 工作树根）时，
    # 文件读不出来 → 内容为空 → 被静默跳过 → 每条规则都"扫了 0 个文件、
    # 没命中"。**这种静默的假阴性必须显式挑出来**，
    # 否则报告会写成"11 条规则全过、0 个问题"，读的人以为查过了。
    stats["filesInScopeCount"] = len(stats["filesInScope"])
    stats["scannedFileCount"] = len(scanned_paths)
    stats["scannedFilePaths"] = sorted(scanned_paths)
    stats["scanBlocked"] = bool(
        stats["filesInScopeCount"] > 0 and stats["scannedFileCount"] == 0)
    stats["scanBlockedNote"] = (
        "本次改动定出了 %d 个文件，但**一个都没真正扫到**"
        "（文件读不出内容，规则全部空转）—— "
        "未检出不代表没问题，需要真的扫过才能下结论。"
        % stats["filesInScopeCount"]) if stats["scanBlocked"] else ""
    # 逐个文件的状态（新增/修改/删除/重命名）—— 交付报告的"变更与影响范围"要用
    # 逐文件的增删行数也一并带上（页面上的变更表要显示 "+86 / −0"）。
    line_counts = dict((path, (added, deleted))
                        for path, added, deleted in _file_line_counts(repo_root, collected))
    stats["fileList"] = [{"path": item["path"], "status": item["status"],
                          "added": line_counts.get(item["path"], (0, 0))[0],
                          "deleted": line_counts.get(item["path"], (0, 0))[1]}
                         for item in collected]
    # 删除与迁移的文件（单独一份，报告 5.4 用来出清单）
    stats["removedFiles"] = [{"path": item["path"], "status": item["status"],
                              "deleted": line_counts.get(item["path"], (0, 0))[1]}
                             for item in collected
                             if to_text(item.get("status") or "") in ("deleted", "renamed")]
    # 变更规模（文件数、增删行）—— 只说明规模，不代表质量
    stats["changeScale"] = change_scale(repo_root, collected)

    return results, stats, total_legacy


def sys_stderr(text):
    """往 stderr 写一行。"""
    try:
        sys.stderr.write(text)
    except Exception:
        try:
            sys.stderr.write(text.encode("utf-8"))
        except Exception:
            pass
