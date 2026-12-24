# -*- coding: utf-8 -*-
"""架构依赖检测（archguard 服务端规则包）。

**判定不在插件里** —— 这 8 条在 `LA64.05_archguard` 里是 ArchUnit 的
**字节码切片与组件度量**规则（`SlicesRuleDefinition` / `JavaClasses` /
archunit 1.4.1），要编译产物（`target/classes`）和发布单元元数据才能算。
用 Python 正则或 AST 复刻不出来，硬写等于「看着跑了、判定不准」的假绿。

所以本规则包只做三件事：

1. **喂参数** —— 发布单元 + 本次改动的 Java 文件 + 打包好的编译目录，
   交给 `hook_scripts/archguard_check.py`（口径以 archguard 为准）；
2. **按 CAR 编码拆成 8 条检查项** —— 报告页的分类树靠它；
3. **翻译成插件的问题格式** —— 行号、证据、修复建议。

## 8 条规则

| 编码 | 名字 | 归哪个维度 |
|---|---|---|
| CAR1001 | 类间循环依赖 | 架构复杂度 |
| CAR1002 | 类的出度超标 | 架构复杂度 |
| CAR1003 | 继承深度超标 | 架构复杂度 |
| CAR1004 | 组件的入度超标 | 架构复杂度 |
| CAR1005 | 组件的出度超标 | 架构复杂度 |
| CAR1006 | 枢纽方法 | 架构复杂度 |
| CAR4001 | 公有类过多 | 云应用架构转型 |

**不含 CAR2003（类型封装不足）** —— 服务端 `ArchCodeEnum` 里它是注释状态、
`TypeEncapsulationCheck` 未启用，属于主动停用的规则，这里不下发。

**为什么不都归架构红线**：红线是「违反即不得合入」。循环依赖、出度超标
这类是结构债 —— 该改但要排期；CAR4001（公有类泛滥）违反的是对外暴露面的
硬约束，按上云治理处理。

## 一次调用、多文件分摊

archguard 是**发布单元粒度**的检测，一次调用覆盖本轮全部 Java 改动。
若按文件逐个调，同一个发布单元会被重复分析 N 遍（每遍都是全量编译产物），
既慢又可能给出不一致的结论。

所以：**第一次 `scan()` 时发起唯一一次调用，结果按文件路径缓存**，
同一个文件的后续 `scan()` 直接读缓存。**本次改动里没有 Hit 的文件反查
源码拿行号，反查不到就留空** —— 猜一个行号比没有更糟。

只用标准库，**要求 Python 3.7+**。
"""

import os

from concurrent.futures import ThreadPoolExecutor

from .. import hookbridge
# 远端契约在 hook_scripts 里（与其它脚本规则包同一位置）。
from ..hook_scripts import archguard_check as _remote

RULE_ID = "archguard-coupling"
RULE_NAME = "架构依赖检测（archguard）"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "archguard-coupling", "name": "架构依赖检测（archguard）"}
APPLIES_TO = ["**/*.java"]

#: 规则包整体维度 —— 7 条里 6 条是架构复杂度，逐项由 `CHECK_DIMENSIONS` 覆盖。
DIMENSION = "architecture-complexity"

#: 逐条检查项的维度覆盖（见 ``rules/__init__.py`` 的 ``_checks_with_dimension``）。
CHECK_DIMENSIONS = {
    "car4001": "cloud-transformation",
}

CHECKS = [
    {"id": "car1001", "name": "CAR1001 类间循环依赖",
     "description": "多个类之间的继承/实现/依赖/关联/聚合/组合形成环路。"},
    {"id": "car1002", "name": "CAR1002 类的出度超标",
     "description": "单个类依赖的外部类数量超过阈值。"},
    {"id": "car1003", "name": "CAR1003 继承深度超标",
     "description": "继承链过深（DIT 超过阈值）。"},
    {"id": "car1004", "name": "CAR1004 组件的入度超标",
     "description": "组件被依赖的数量（Ca）超过阈值。"},
    {"id": "car1005", "name": "CAR1005 组件的出度超标",
     "description": "组件依赖外部组件的数量（Ce）超过阈值。"},
    {"id": "car1006", "name": "CAR1006 枢纽方法",
     "description": "方法被过多组件调用，成为单点枢纽。"},
    {"id": "car4001", "name": "CAR4001 公有类过多",
     "description": "组件内公有类数量超过阈值，对外暴露面过大。"},
]

#: 编码 → 检查项 id
_CHECK_OF_CODE = {
    "CAR1001": "car1001",
    "CAR1002": "car1002",
    "CAR1003": "car1003",
    "CAR1004": "car1004",
    "CAR1005": "car1005",
    "CAR1006": "car1006",
    "CAR4001": "car4001",
}

#: 修复建议 —— 按编码给，服务端不返回提示时用它。
_SUGGESTIONS = {
    "CAR1001": "打破循环依赖：把共用部分提取成独立类，或改用事件 / 消息解耦；"
               "确认不是把双向关联当成便捷写法。",
    "CAR1002": "减少该类的直接依赖：按职责拆分，把只被个别方法用到的依赖下移到"
               "具体实现里，或抽一层门面。",
    "CAR1003": "压平继承层次：用组合替代继承，把可变行为收敛到策略实现。",
    "CAR1004": "降低组件被依赖度：把公共能力下沉到更底层组件，或按调用方拆分接口。",
    "CAR1005": "收敛组件的外部依赖：把跨组件调用集中到适配层，避免组件编排散落。",
    "CAR1006": "拆分枢纽方法：把编排逻辑上移，方法本身只保留单一职责。",
    "CAR4001": "收敛公有类数量：把实现类降为包内可见，对外只暴露必要接口。",
}

#: 单次运行内的缓存 —— 每次检视一个进程，键是发布单元。
_RUN_CACHE = {}


def _text(value):
    return "" if value is None else str(value).strip()


def _java_files(files, all_files=None):
    """本轮改动的 Java 文件（仓库相对路径）。"""
    pool = files if files is not None else (all_files or [])
    names = []
    for item in pool:
        text = str(item)
        if text.lower().endswith(".java") and text not in names:
            names.append(text.replace("\\", "/"))
    return names


def _all_java(repo_root):
    """兜底：调用方没给文件清单时，从仓库里收集 Java 文件（有上限）。"""
    found = []
    for current, dirs, names in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in (
            ".git", "target", "build", "node_modules", ".idea", "out")]
        for name in names:
            if not name.endswith(".java"):
                continue
            full = os.path.join(current, name)
            found.append(os.path.relpath(full, repo_root).replace(os.sep, "/"))
            if len(found) >= 2000:
                return found
    return found


def _run_remote(repo_root, batch):
    """发起（或复用）唯一一次 archguard 调用。

    远端是**发布单元粒度**的全量分析：一次调用覆盖本轮全部 Java 改动。
    按文件逐个调会把同一个发布单元重复分析 N 遍，既慢、又可能给出
    不一致的结论。所以结果在这里缓存，同一个文件的后续 ``scan()`` 直接读。

    **缓存键不看文件名清单** —— 清单是同一个仓库、同一批改动的派生结果，
    不同文件进来时清单本来就一样；写进键里反而会因为清单细节不同而重复调用。
    """
    deploy_unit = _remote.resolve_deploy_unit(_remote.load_context())
    compile_dir = _remote.resolve_compile_dir()
    cache_key = (os.path.abspath(repo_root), deploy_unit or "")
    if cache_key in _RUN_CACHE:
        return _RUN_CACHE[cache_key]

    # **基线编译与当前产物打包并行** —— 两件事互不相干：
    # 基线要跑一次全量 `mvn compile`（几十秒），当前产物只是打包已有目录（几秒）。
    # 串行做等于让打包白等一次编译。
    with ThreadPoolExecutor(max_workers=2) as pool:
        baseline_future = pool.submit(_baseline_artifact, repo_root, batch)
        pack_future = pool.submit(_pack_current, compile_dir)
        baseline_zip, baseline_note = baseline_future.result()
        artifact, pack_error = pack_future.result()

    if pack_error:
        result = _remote.failure("missing", pack_error)
        result["baselineNote"] = baseline_note
        _RUN_CACHE[cache_key] = result
        return result

    result = _remote.check(
        deploy_unit,
        list(batch),
        compile_dir=compile_dir,
        endpoint=_remote.resolve_endpoint(),
        baseline_zip=baseline_zip,
        baseline_note=baseline_note,
        artifact=artifact,
    )
    result["baselineNote"] = baseline_note
    _RUN_CACHE[cache_key] = result
    return result


def _pack_current(compile_dir):
    """打包当前产物 —— 与基线构建并行，抽出来便于并发调用。"""
    return _remote.pack_compile_dir(compile_dir)


def _baseline_artifact(repo_root, batch):
    """建基线产物 → ``(zip 字节 | None, 原因说明)``。

    **拿不到基线不是错误** —— 退回文件级过滤继续查，但把原因写清楚，
    报告里要能看出「这一轮没做基线对比，可能含历史问题」。

    走 ``git worktree``（与版本回归测试同一套实现），不碰工作区，
    多 batch 并发安全。
    """
    try:
        from ..hook_scripts import archguard_baseline as baseline
    except Exception as error:
        return None, "基线模块不可用（%s）" % error

    feature_dir = _text(os.environ.get("FEATURE_DIR"))
    try:
        built = baseline.build_baseline(
            repo_root,
            feature_dir or "archguard",
            base_ref=_text(os.environ.get("ARCHGUARD_BASE_REF")),
            commands=baseline.build_commands(feature_dir),
        )
    except Exception as error:
        return None, "基线构建异常（%s）" % error

    if feature_dir:
        baseline.write_evidence(feature_dir, {
            "ok": bool(built.get("ok")),
            "ref": built.get("ref") or "",
            "commit": built.get("commit") or "",
            "reason": built.get("reason") or "",
            "compileDir": built.get("compileDir") or "",
            "fileCount": len(batch or []),
        })

    if not built.get("ok"):
        return None, built.get("reason") or "基线构建失败"
    return built.get("zip"), ""


def _repo_root():
    """被检视仓库的根目录 —— **上下文 → 环境变量 → 当前目录**。

    **为什么是这个顺序** —— 上下文里的 ``repoRoot`` 是这次检视**真正**的仓库根
    （``review/archguard-context.json`` 由检视入口写）；以前只认
    ``ARCHGUARD_REPO_ROOT``（全插件没有一处设置它）与 ``os.getcwd()``，
    取到的永远是宿主 shell 的当前目录 —— 基线 worktree 位置、兜底文件清单
    跟着跑偏，报出来的问题也就对不上这次改动。
    """
    try:
        context = _remote.load_context()
    except Exception:
        context = {}
    resolved = _remote.resolve_repo_root(context) if context else ""
    if resolved:
        return resolved
    return os.environ.get("ARCHGUARD_REPO_ROOT") or os.getcwd()


def scan(file_path, content, changed_lines=None, siblings=None):
    """检查一个文件里的架构依赖问题。

    ``siblings`` 是**本轮改动的全部文件**（来自 ``scan.py``）—— 远端检测是
    发布单元粒度，要把整批文件一次性交给 archguard；只给当前文件的话，
    每次调用都会重新分析整个编译产物。
    """
    # **仓库根的取值顺序：上下文 → 环境变量 → 当前目录** ——
    # 以前只认 ``ARCHGUARD_REPO_ROOT``（全插件没有一处设置它）与
    # ``os.getcwd()``，实际取到的永远是宿主 shell 的当前目录，
    # 于是基线 worktree 位置、兜底文件清单全都跑偏。
    repo_root = _repo_root()
    batch = _java_files(siblings) or _java_files(None, _all_java(repo_root))
    result = _run_remote(repo_root, batch)

    # **没查成要能被看见** —— 抛出去由 `scan.py` 记成 `error`，
    # 不能吞成"没检出问题"（那就是假绿，插件已为此吃过亏）。
    if not result.get("ok"):
        raise hookbridge.HookScriptError(result.get("blockedNote")
                                         or "archguard 检测未完成")

    compared = bool(result.get("baselineCompared"))
    targets = set(batch)
    current = str(file_path).replace("\\", "/")
    findings = []
    for item in result.get("failures") or []:
        target = item.get("fileName") or ""
        # **只交给自己那一份** —— 远端一次调用覆盖整批文件，命中要按文件
        # 分摊回各自的 ``scan()``，否则同一处问题会被报 N 遍。
        if not target or target != current:
            continue
        # **没做基线对比时才按文件归属过滤**。
        #
        # 有基线时**不能**再按文件过滤：本次改动让别处的指标变坏
        # （改了 A，B 的入度超标）是**真问题**，而它命中的是 B ——
        # 按文件过滤会把它丢掉。基线差集已经保证只剩「本次变坏的」。
        if not compared and targets and target not in targets:
            continue
        code = item.get("errorCode")
        check_id = _CHECK_OF_CODE.get(code)
        if not check_id:
            continue
        message = item.get("errorMsg") or ""
        severity = item.get("severity") or "medium"
        headline = "%s %s" % (code, _remote.RULE_NAMES.get(code, ""))
        if item.get("errorName"):
            headline += "：" + item["errorName"]
        findings.append({
            "severity": severity,
            "category": "architecture",
            "checkId": check_id,
            "title": headline.strip(),
            "line": item.get("line") or hookbridge.locate_line(content, message),
            "evidence": message,
            "detail": message if compared
                      else (message + "（未做基线对比，可能是既有问题）"),
            "suggestion": item.get("errorExplain")
                          or _SUGGESTIONS.get(code, "按架构规范调整依赖关系。"),
            "tags": ["architecture", code.lower()],
            # 整仓指标类问题没有「改动行」概念，跳过 scan.py 的行级过滤
            # （增量口径已由基线 archKey 差集保证）。
            "wholeFileScope": True,
        })
    return findings
