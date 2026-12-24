# -*- coding: utf-8 -*-
"""基线编译产物 —— 给「增量架构检测」用。

## 为什么要基线

CAR1001/1002/1004/1005/1006/4001 这几条算的是**全项目的快照**
（循环依赖、组件入出度、枢纽方法、公有类数量）。它们没有行号，
只按「命中文件在不在改动清单里」过滤会有两种错：

- **漏报**：只改了 `A.java`，却让 `B.java` 依赖超标 —— 命中 `B.java`，
  不在改动清单里，真问题被过滤掉；
- **误报**：`A.java` 只动了一个空行，但 A 早就有循环依赖 ——
  命中 `A.java`，在改动清单里，历史问题被当成本次引入。

**正确做法是跑两遍再相减**：

    新问题 = 当前产物的问题集 － 基线产物的问题集（按 archKey 求差集）

`ArchErrorAllLog.archKey` 就是为这个设计的（md5(类名 + 指标值)）——
指标值一变 archKey 就变，正好表示「这次变坏了」。

## worktree 与版本回归测试同源

基线不能靠 `git stash` —— 多 batch 并发时会把别人的改动一起卷进去。
这里**复用 `abcompare` 的 worktree 函数**（`create_worktree` / `remove_worktree`
/ `default_worktree_dest`），与版本回归测试同一套实现：

- **不碰工作区** —— `git worktree add --detach` 检出的是独立目录；
- **幂等** —— 残留的空壳 / 崩溃留下的 worktree 由 `_reusable_dest` 处理；
- **落点在仓库外** —— 不污染 `git status`。

## 失败必须能被看见

基线拿不到时（不是 git 仓库、编译不过、worktree 建不起来）**不假装成功**：
返回 `ok=False` + 原因，由调用方退回「文件级过滤」并在报告里写明
「未做基线对比，可能含历史问题」。**不允许静默按整仓结果报**。
"""

import io
import json
import os
import subprocess
import sys
import zipfile

#: 基线 compile 的超时（秒）—— 全量编译，比增量慢；但不能拖满整轮收口。
BASELINE_TIMEOUT = 300

#: 打包时保留的扩展名 —— 与当前产物的口径一致（见 archguard_check.pack_compile_dir）。
KEEP_SUFFIX = (".class", ".xml", ".properties")


def _text(value):
    return "" if value is None else str(value).strip()


def _run_git(repo, args):
    command = ["git", "-C", repo] + list(args)
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        out, err = process.communicate()
    except Exception as error:
        return 1, "", str(error)
    return (process.returncode or 0,
            out.decode("utf-8", "replace").strip(),
            err.decode("utf-8", "replace").strip())


def is_git_repo(repo):
    """``repo`` 是不是可用的 git 仓库。"""
    code, _out, _err = _run_git(repo, ["rev-parse", "--git-dir"])
    return code == 0


def resolve_base_ref(repo, explicit=""):
    """基线引用 —— 默认 ``HEAD``。

    与版本回归测试同一口径（`git worktree add --detach HEAD`），
    这样两个环节对「基线」的定义一致，结论能互相印证。
    """
    ref = _text(explicit) or _text(os.environ.get("ARCHGUARD_BASE_REF")) or "HEAD"
    code, out, _err = _run_git(repo, ["rev-parse", "--short", ref])
    if code != 0:
        return "", ""
    return ref, out


def _buildcache():
    """``board_core.review.buildcache`` —— 按绝对名导入。

    ``hook_scripts/`` 目录没有 ``__init__.py``（脚本由 hookbridge 按文件路径
    动态加载），所以这里不能用相对导入。导入失败不致命：退回默认编译命令。
    """
    try:
        from board_core.review import buildcache
        return buildcache
    except Exception:
        return None


def build_commands(feature_dir, backend=None):
    """基线要跑的编译命令 —— 优先取 test-targets.json 里配的，否则给默认 maven。"""
    buildcache = _buildcache()

    targets = {}
    path = os.path.join(feature_dir or "", "review", "test-targets.json")
    if path and os.path.isfile(path):
        try:
            with io.open(path, "r", encoding="utf-8-sig") as handle:
                targets = json.load(handle) or {}
        except (IOError, OSError, ValueError):
            targets = {}

    target = backend if isinstance(backend, dict) else (targets.get("backend") or {})
    if buildcache is not None:
        config = buildcache.artifact_config(target)
        if config.get("commands"):
            return config["commands"]
    return ["mvn -o -q -DskipTests compile"]


def _cmdutil():
    try:
        from board_core.review import cmdutil
        return cmdutil
    except Exception:
        return None


def _compile_argv(command, cmdutil):
    """编译命令 → argv —— 不经 shell；带 shell 操作符时才显式包一层。

    ``shell=True`` 起出来的子进程树（cmd → mvn → java）在超时后只 ``kill()``
    父进程会留下整棵 Maven/Java 树继续占 CPU。
    """
    text = _text(command)
    if cmdutil is not None and not cmdutil.shell_operators(text):
        return cmdutil.split_command(text)
    if os.name == "nt":
        return ["cmd", "/c", text]
    return ["sh", "-c", text]


def run_compile(cwd, commands, timeout=BASELINE_TIMEOUT):
    """在 ``cwd`` 里跑编译，返回 ``(成功, 说明)``。"""
    cmdutil = _cmdutil()
    for command in commands or []:
        try:
            process = subprocess.Popen(
                _compile_argv(command, cmdutil), cwd=cwd, shell=False,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except Exception as error:
            return False, "编译命令启动失败（%s）：%s" % (command, error)
        try:
            output, _ = process.communicate(timeout=timeout)
        except Exception:
            try:
                if cmdutil is not None:
                    cmdutil.kill_tree(process)
                else:
                    process.kill()
            except Exception:
                pass
            try:
                process.wait(timeout=5)
            except Exception:
                pass
            return False, "编译超时（%ss）：%s" % (timeout, command)
        if process.returncode != 0:
            tail = (output or b"").decode("utf-8", "replace").strip().split("\n")[-8:]
            return False, "编译失败（退出码 %s）：%s\n%s" % (
                process.returncode, command, "\n".join(tail))
    return True, ""


def detect_compile_dir(root):
    """在 worktree 里找编译产物目录 —— 与当前产物同一套候选。"""
    for relative in ("BOOT-INF/classes", os.path.join("target", "classes"),
                     os.path.join("build", "classes", "java", "main"), "classes"):
        full = os.path.join(root, relative)
        if os.path.isdir(full):
            return full
    return ""


def pack(dir_path):
    """把编译目录打成内存 zip；没有 class 文件时返回 ``(None, 原因)``。"""
    root = _text(dir_path)
    if not root or not os.path.isdir(root):
        return None, "编译目录不存在：%s" % (root or "（未提供）")
    total = 0
    buffer = io.BytesIO()
    try:
        archive = zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED)
        try:
            for current, _dirs, files in os.walk(root):
                for name in files:
                    if not name.lower().endswith(KEEP_SUFFIX):
                        continue
                    full = os.path.join(current, name)
                    try:
                        archive.write(full, os.path.relpath(full, root).replace(os.sep, "/"))
                    except (IOError, OSError):
                        continue
                    total += 1
        finally:
            archive.close()
    except Exception as error:
        return None, "打包失败：%s" % error
    if total == 0:
        return None, "编译目录里没有 .class 文件（%s）" % root
    return buffer.getvalue(), ""


def _abcompare():
    """``board_core.review.abcompare`` —— worktree 与版本回归测试同一套实现。"""
    try:
        from board_core.review import abcompare
        return abcompare
    except Exception:
        return None


def build_baseline(repo, feature, base_ref="", compile_dir_hint="",
                   commands=None, timeout=BASELINE_TIMEOUT):
    """建基线 worktree → 编译 → 打包，返回:

    .. code-block:: python

        {"ok": True, "ref": "HEAD", "commit": "abc1234",
         "zip": b"...", "compileDir": "...", "reason": ""}

    失败时 ``ok=False`` + ``reason``，**调用方据此降级并在报告里写明**。
    """
    abcompare = _abcompare()
    if abcompare is None:
        return {"ok": False, "reason": "无法加载 abcompare（worktree 工具不可用）"}

    repo = os.path.abspath(repo or "")
    if not os.path.isdir(repo):
        return {"ok": False, "reason": "仓库不存在：%s" % repo}
    if not is_git_repo(repo):
        return {"ok": False, "reason": "不是可用的 git 仓库，无法建基线：%s" % repo}

    ref, commit = resolve_base_ref(repo, base_ref)
    if not ref:
        return {"ok": False, "reason": "认不出基线引用 %s" % (base_ref or "HEAD")}

    dest = abcompare.default_worktree_dest(repo, feature or "archguard")
    try:
        info = abcompare.create_worktree(repo, ref, dest)
    except Exception as error:
        return {"ok": False, "reason": "基线 worktree 创建失败：%s" % error}

    worktree = info.get("worktree") or dest
    try:
        # **编译目录按 worktree 根重新探测** —— 不能沿用当前产物的绝对路径。
        ok, error_text = run_compile(worktree, commands or build_commands(""), timeout)
        if not ok:
            return {"ok": False, "reason": error_text,
                    "ref": ref, "commit": info.get("commit") or ""}

        compile_dir = detect_compile_dir(worktree) or compile_dir_hint
        artifact, pack_error = pack(compile_dir)
        if pack_error:
            return {"ok": False, "reason": pack_error,
                    "ref": ref, "commit": info.get("commit") or ""}
        return {"ok": True, "ref": ref, "commit": info.get("commit") or "",
                "zip": artifact, "compileDir": compile_dir, "reason": ""}
    finally:
        # **用完即删** —— 基线产物只在本次检视里有意义，留着白占磁盘。
        try:
            abcompare.remove_worktree(repo, worktree)
        except Exception:
            pass


def evidence_path(feature_dir):
    return os.path.join(feature_dir or "", "review", "evidence", "archguard-baseline.json")


def write_evidence(feature_dir, payload):
    """把基线构建结果落成证据 —— **失败也要落盘**，报告里要写清楚为什么没对比。"""
    target = evidence_path(feature_dir)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with io.open(target, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        return target
    except Exception as error:
        sys.stderr.write("[archguard] 基线证据写入失败：%s\n" % error)
        return ""
