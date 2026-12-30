# -*- coding: utf-8 -*-
"""增量重算 —— **「输入没变就别重算」**。

## 为什么

Stop hook 每个步骤都会跑一遍。没变的时候把整套前置检查、整套证据自检
与整份交付模型重算一遍是纯浪费：最贵的一步
（``board_core/review/delivery.py::build_model``）要起 6 个 git 子进程、
扫全仓 Java 文件、解析全部证据。

## 口径

**指纹必须覆盖该项检查/建模的*全部*输入** —— 少覆盖一项 =
"输入变了却判定没变" = **漏检**。所以这里的指纹一律取**保守（偏大）**的口径：
宁可多算一次，不可少算一次。

| 输入 | 指纹口径 | 为什么 |
| --- | --- | --- |
| 特性目录里的文件 | **内容哈希**（>1 MiB 的文件改用大小 + mtime_ns） | 内容合规性判的是内容，mtime 变了内容没变也会白算一次（只是慢，不会漏） |
| 仓库里的文件 | 路径 + 大小 + mtime_ns | 全仓几千个文件，内容哈希太贵 |
| git 状态 | HEAD + 改动文件清单 + **改动文件的内容哈希** | 清单能抓新增/删除/改名；内容哈希能抓"本来就改过的文件又被改了" |

## 状态文件

``<FEATURE_DIR>/review/.incremental-state.json``：``{键: {指纹, 结果}}``。

- **原子写**（先写 ``.tmp`` 再 ``os.replace``）—— 半截 JSON 会被当成
  "指纹失效"重算，不会被当成"没变"跳过；
- **解析失败一律按"指纹失效"处理（重算）**，绝不按"没变"处理；
- 状态文件本身要排除在指纹之外，否则它自己的 mtime 变化会让指纹永远变
  （那就等于没做增量）。

只用标准库，要求 Python 3.7+。
"""

import hashlib
import io
import json
import os

#: 增量状态文件名（放在 ``review/`` 下）。
STATE_NAME = ".incremental-state.json"

#: 报告刷新标记文件名（放在 ``review/`` 下）—— **事实源在这里**，
#: ``report.py`` 从这里引用，避免同一个文件名两处各写一份（改一处漏一处）。
REFRESH_MARKER_NAME = ".report-refresh.json"

#: 交付模型缓存文件名（放在 ``review/`` 下）—— 同上，事实源在这里。
DELIVERY_CACHE_NAME = ".delivery-model.json"

#: 大于这个大小的文件改用「大小 + mtime_ns」而不是内容哈希。
CONTENT_HASH_LIMIT = 1024 * 1024

#: **缓存文件** —— 完全跳过（它们自己的改动不代表输入变了）。
CACHE_NAMES = frozenset((
    STATE_NAME,
    REFRESH_MARKER_NAME,
    DELIVERY_CACHE_NAME,
    ".report.lock",
))

#: **系统产物**（相对特性目录的路径）—— 只记「在不在」，不记内容。
#:
#: 这些是本系统**自己写出来的**（报告页、交付产物、报告状态）。
#: 把它们的内容算进指纹，会出现一个死循环：
#: 「检查完 → 写产物 → 产物变了 → 指纹变了 → 下轮重查 → 又写产物……」。
#:
#: 但**存在性要记** —— 产物被人删了（``review.html`` 不见了）必须能被发现。
OUTPUT_PATHS = (
    "review.html",
    "CODE_REVIEW.md",
    "AI_DELIVERY_REPORT.md",
    "AI_DELIVERY_REPORT.json",
    "review/report-state.json",
)

#: **过程留痕**（相对特性目录的路径）—— 完全跳过，连存在性都不记。
#:
#: ``review/evidence.json`` 是证据收编过程的留痕，它在**建模型的过程中**
#: 才被写出来 —— 记它的存在性会让"建完模型"这件事本身改掉指纹，
#: 于是交付模型的缓存永远命中不了。
SKIP_RELATIVE_PATHS = ("review/evidence.json",)

#: 后缀层面要跳过的（临时文件与锁 —— 存在与否每次都不一样）。
SKIP_SUFFIXES = (".tmp", ".lock")

#: 进程内的指纹记忆：一轮收工里多处要用同一个指纹，只算一次。
_REPO_FINGERPRINT_MEMO = {}
_CHECKS_FINGERPRINT_MEMO = {}


def _skip_name(name):
    if name in CACHE_NAMES:
        return True
    return name.endswith(SKIP_SUFFIXES)


def _iter_files(root):
    """目录下的全部文件（相对路径排序）—— 跳过缓存、锁与临时文件。"""
    if not root or not os.path.isdir(root):
        return
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name != ".git")
        for name in sorted(files):
            if _skip_name(name):
                continue
            path = os.path.join(current, name)
            relative = os.path.relpath(path, root).replace("\\", "/")
            if relative in OUTPUT_PATHS or relative in SKIP_RELATIVE_PATHS:
                continue
            yield relative, path


def _output_markers(root):
    """系统产物的**存在性**标记（内容不算，存在性要算）。"""
    markers = []
    for relative in OUTPUT_PATHS:
        markers.append((relative, os.path.exists(os.path.join(root, relative))))
    return markers


def _hash_file(path):
    """文件内容哈希；读不到就记一个占位（**当成变了**，不静默跳过）。"""
    digest = hashlib.sha256()
    try:
        with io.open(path, "rb") as handle:
            while True:
                chunk = handle.read(128 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except (IOError, OSError):
        return "<unreadable>"
    return digest.hexdigest()


def _stat_of(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (int(stat.st_size), int(getattr(stat, "st_mtime_ns",
                                           stat.st_mtime * 1000000000)))


def _file_fingerprint(path):
    """单个文件的指纹 —— **小文件读内容，大文件只看大小与 mtime**。

    **为什么小文件必须读内容**：只看「大小 + mtime_ns」会漏检 ——
    同一刻钟内改内容且**大小不变**（改一个字、改一个数字）时，
    两次写入可能落在**同一个** mtime 粒度里，指针不变 → 门禁被绕过。
    实测踩到过：``{"v":1}`` 改成 ``{"v":2}``（同样 8 字节）指纹纹丝不动。

    **为什么大文件不看内容**：截图动辄几 MB，每轮全读一遍比检查本身还贵。
    大文件的内容不会在同一刻钟内被悄悄改掉（改了必然改 mtime）。
    """
    stat = _stat_of(path)
    if stat is None:
        return b"<missing>"
    if stat[0] <= CONTENT_HASH_LIMIT:
        return _hash_file(path).encode("ascii")
    return ("%d:%d" % stat).encode("ascii")


def feature_fingerprint(feature_dir):
    """特性目录的**指纹** —— 小文件内容哈希 + 大文件大小与 mtime_ns。

    **漏检比慢严重**：判"输入没变"的前提是指纹覆盖了全部输入，
    所以这里取保守口径 —— 小文件直接读内容（见 ``_file_fingerprint``）。

    目录里的产物不少（还有截图），全量读内容太贵，所以大文件退化为
    「大小 + mtime_ns」（``CONTENT_HASH_LIMIT`` = 1 MiB）。
    """
    if not feature_dir:
        return ""
    digest = hashlib.sha256()
    for name, present in _output_markers(feature_dir):
        digest.update(("output:%s=%d" % (name, 1 if present else 0)).encode("utf-8"))
        digest.update(b"\0")
    for relative, path in _iter_files(feature_dir):
        digest.update(relative.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
        digest.update(_file_fingerprint(path))
        digest.update(b"\0")
    return digest.hexdigest()


def delivery_feature_fingerprint(feature_dir):
    """交付模型的**特性侧输入指纹** —— 内容哈希（产物集不大，逐个读内容）。

    覆盖的是**交付模型真正读的那批文件**（节点总结、流程记录、检视结果、
    证据目录、PRD）—— 少覆盖一个 = 报告里可能少一块。
    """
    if not feature_dir:
        return ""
    digest = hashlib.sha256()
    for name, present in _output_markers(feature_dir):
        digest.update(("output:%s=%d" % (name, 1 if present else 0)).encode("utf-8"))
        digest.update(b"\0")
    for relative, path in _delivery_inputs(feature_dir):
        digest.update(relative.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
        stat = _stat_of(path)
        if stat is None:
            digest.update(b"<missing>")
        else:
            digest.update(_hash_file(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _delivery_inputs(feature_dir):
    """交付模型读的那批文件（相对路径 + 绝对路径），排序后返回。"""
    wanted = []
    for relative in ("PRD.md", "flow.json"):
        wanted.append(relative)
    summaries = os.path.join(feature_dir, "summaries")
    if os.path.isdir(summaries):
        for name in sorted(os.listdir(summaries)):
            if name.endswith(".json"):
                wanted.append("summaries/%s" % name)
    review_dir = os.path.join(feature_dir, "review")
    if os.path.isdir(review_dir):
        for current, dirs, files in os.walk(review_dir):
            dirs[:] = sorted(dirs)
            for name in sorted(files):
                if _skip_name(name):
                    continue
                relative = os.path.relpath(os.path.join(current, name),
                                           feature_dir).replace("\\", "/")
                if relative in OUTPUT_PATHS or relative in SKIP_RELATIVE_PATHS:
                    continue
                wanted.append(relative)
    rows = []
    for relative in sorted(set(wanted)):
        path = os.path.join(feature_dir, relative.replace("/", os.sep))
        if os.path.isfile(path):
            rows.append((relative, path))
    return rows


def _run_git(repo_root, args, timeout=30):
    """跑一条 git 命令（拿不到就返回空 —— 调用方按"变了"处理）。"""
    try:
        from . import scan
        code, out = scan._run_git(repo_root, list(args), timeout=timeout)
        return out if code == 0 else ""
    except Exception:
        return ""


def _git_status_entries(repo_root):
    """``git status`` 的改动条目 → ``[(状态, 路径)]``（保留给需要旧格式的调用方）。"""
    _head, _branch, entries = _git_status(repo_root)
    return entries


def _git_status(repo_root):
    """一条 git 命令拿到 **HEAD + 分支 + 改动文件清单**。

    用 ``--porcelain=v2 --branch``：头几行里就带着 ``branch.oid``（HEAD）
    与 ``branch.head``（分支），**一次 git 调用**就够了 —— 每次起一个
    git 子进程在 Windows 上要 20~30ms，一轮收工起三个就白花 60ms。
    """
    out = _run_git(repo_root, ["status", "--porcelain=v2", "-z", "--branch",
                                "--untracked-files=all"], timeout=60)
    if not out:
        return "", "", []
    head = ""
    branch = ""
    entries = []
    tokens = out.split("\0")
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if token.startswith("# branch.oid "):
            head = token[len("# branch.oid "):].strip()
            continue
        if token.startswith("# branch.head "):
            branch = token[len("# branch.head "):].strip()
            continue
        if token.startswith("#"):
            continue
        if token.startswith("? "):
            entries.append(("??", token[2:].replace("\\", "/")))
            continue
        if token.startswith("! "):
            continue
        if token.startswith("2 "):
            # 重命名/复制：``<路径>`` 与 ``<原路径>`` 用 NUL 分开，
            # 原路径在下一个 token 里 —— 跳过它。
            parts = token.split(" ", 9)
            if len(parts) >= 10:
                entries.append((parts[1], parts[9].replace("\\", "/")))
            index += 1
            continue
        if token.startswith("1 "):
            parts = token.split(" ", 8)
            if len(parts) >= 9:
                entries.append((parts[1], parts[8].replace("\\", "/")))
            continue
    return head, branch, entries


def repo_fingerprint(repo_root):
    """仓库状态指纹：HEAD + 分支 + 改动文件清单 + 改动文件的内容哈希。

    **拿不到就返回空串** —— 调用方看到空串必须**重算**（不能拿空串当"没变"）。

    **一轮里只算一次** —— 指纹按进程记忆：同一轮收工里 preflight、节点口径、
    证据自检都要它，重复起 git 子进程是白花的（实测每次 ~30ms）。
    """
    if not repo_root or not os.path.isdir(repo_root):
        return ""
    key = os.path.abspath(repo_root)
    if key in _REPO_FINGERPRINT_MEMO:
        return _REPO_FINGERPRINT_MEMO[key]
    value = _compute_repo_fingerprint(repo_root)
    _REPO_FINGERPRINT_MEMO[key] = value
    return value


def _compute_repo_fingerprint(repo_root):
    head, branch, entries = _git_status(repo_root)
    if not head:
        return ""
    digest = hashlib.sha256()
    digest.update(head.encode("ascii", "replace"))
    digest.update(b"\0")
    digest.update(branch.encode("utf-8", "replace"))
    digest.update(b"\0")
    for code, path in sorted(entries):
        digest.update(code.encode("ascii", "replace"))
        digest.update(b" ")
        digest.update(path.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
        absolute = os.path.join(repo_root, path.replace("/", os.sep))
        stat = _stat_of(absolute)
        if stat is None:
            digest.update(b"<missing>")
        elif stat[0] <= CONTENT_HASH_LIMIT:
            digest.update(_hash_file(absolute).encode("ascii"))
        else:
            digest.update(("%d:%d" % stat).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def checks_fingerprint(feature_dir, repo_root=""):
    """检查类（前置 / 证据自检）的**输入指纹** —— 特性目录 + 仓库状态。

    **判不出输入有没有变时返回空串** —— 空串意味着"必须重算"
    （跳过 = 用旧结论 = 漏检）。
    """
    feature_part = feature_fingerprint(feature_dir)
    if not feature_part:
        return ""
    if not repo_root:
        try:
            from . import gate as review_gate
            repo_root = review_gate.find_repo_root(feature_dir)
        except Exception:
            repo_root = ""
    key = (os.path.abspath(feature_dir), repo_root or "")
    if key in _CHECKS_FINGERPRINT_MEMO:
        return _CHECKS_FINGERPRINT_MEMO[key]
    repo_part = repo_fingerprint(repo_root) if repo_root else ""
    value = "%s:%s" % (feature_part, repo_part or "-")
    _CHECKS_FINGERPRINT_MEMO[key] = value
    return value


# ── 状态文件 ──────────────────────────────────────────────────────────────

def state_path(feature_dir):
    return os.path.join(feature_dir, "review", STATE_NAME)


def read_state(feature_dir):
    """读增量状态；读不到/坏了都返回 ``{}``（**坏了 = 全部重算**）。"""
    try:
        with io.open(state_path(feature_dir), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (IOError, OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_state(feature_dir, payload):
    """写增量状态（**原子写**；写不出去也不影响主流程）。"""
    target = state_path(feature_dir)
    try:
        parent = os.path.dirname(target)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        temp = target + ".tmp"
        with io.open(temp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload or {}, ensure_ascii=False, indent=2))
        os.replace(temp, target)
    except (IOError, OSError, ValueError):
        pass


def cached(feature_dir, key, fingerprint, builder, state=None):
    """指纹命中就复用上次的结果，否则重算并记下。

    ``builder`` —— 没有缓存时执行的 callable（返回要缓存的结果）。

    返回 ``(结果, 是否复用了缓存)``。

    **指纹为空一律重算** —— 空指纹代表"判不出输入有没有变"，
    那就不能跳过（跳过 = 漏检）。
    """
    if not fingerprint:
        value = builder()
        return value, False
    store = state if state is not None else read_state(feature_dir)
    entry = store.get(key)
    if isinstance(entry, dict) and entry.get("fingerprint") == fingerprint \
            and "value" in entry:
        return entry.get("value"), True
    value = builder()
    store[key] = {"fingerprint": fingerprint, "value": value}
    try:
        write_state(feature_dir, store)
    except Exception:
        pass
    return value, False
