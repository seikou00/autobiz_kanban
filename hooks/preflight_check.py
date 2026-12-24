#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**开跑之前的前置检查** —— 缺了什么当场补，别等跑完 3 小时才被点名。

**什么时候跑**：测试节点刚开始（``update_checkpoint.py --checkpoint test_in_progress``
之后）、**跑测试之前**。

**为什么要有它**：以前前置检查只在**收工（Stop hook）**时跑 —— 缺一份影响分析 /
端到端用例清单 / 数据前提清单，要跑完整个 test 节点才被点名，
然后这一轮白跑。这几项都是「跑之前就确定」的，
**开跑前查一遍，缺的当场补**（几分钟的事）。

**查什么**（只查「跑之前就确定」的，跑完才有意义的那些不在这里查）：

- 前端路径 / 浏览器端到端开关 ↔ 本次改动对不对得上；
- **修改影响分析**（``review/impact-analysis.json``）有没有；
- **端到端用例清单**（``review/browser-cases.json``）有没有、字段齐不齐；
- **数据前提清单**（``review/test-data.json``）有没有、查过没有。

**结果落** ``review/preflight-check.json``（只报事实，不改产物）。

## 用法

```bash
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>"
```

退出码：**0 = 前置齐了**；**1 = 有缺的**（按提示补齐再开跑）。

收工自检加 ``--finish``：改跑 ``preflight.check_all``（含「本轮必须做版本回归测试」
那条硬拦；默认不查它，因为开跑时还没产物）：:

    python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>" --finish
"""

import hashlib
import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import finishgate  # noqa: E402
from board_core.review import preflight  # noqa: E402


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "finish": False, "stage": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--finish":
            parsed["finish"] = True
            index += 1
            continue
        if token == "--stage" and index + 1 < len(argv):
            parsed["stage"] = (argv[index + 1] or "").strip().lower()
            index += 2
            continue
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    """项目目录。"""
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


_FINISH_OUTPUT_NAMES = frozenset((
    "preflight-check.json", "finish-check.json",
    ".preflight-finish-cache.json",
))


def _finish_fingerprint(feature_dir):
    """收工检查输入指纹 —— 排除检查自己的输出文件与锁/临时文件。"""
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(feature_dir):
        dirs[:] = sorted(name for name in dirs if name not in (".git",))
        for name in sorted(files):
            if name in _FINISH_OUTPUT_NAMES or name.endswith((".tmp", ".lock")):
                continue
            path = os.path.join(root, name)
            relative = os.path.relpath(path, feature_dir).replace("\\", "/")
            try:
                stat = os.stat(path)
            except OSError:
                continue
            digest.update(relative.encode("utf-8", "surrogateescape"))
            digest.update(("%d:%d" % (int(stat.st_size), int(stat.st_mtime_ns))).encode("ascii"))
    return digest.hexdigest()


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[preflight_check] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[preflight_check] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[preflight_check] feature 目录不存在：%s\n" % feature_dir)
        return 1

    # **默认查「开跑前」；--finish 查「收工」**（含版本回归测试硬拦）。
    finishing = bool(args.get("finish"))
    finish_cache_path = os.path.join(feature_dir, "review", "evidence",
                                     ".preflight-finish-cache.json")
    problems = None
    finish_cache_hit = False
    if finishing:
        try:
            with io.open(finish_cache_path, encoding="utf-8") as handle:
                marker = json.load(handle)
            if (isinstance(marker, dict)
                    and marker.get("fingerprint") == _finish_fingerprint(feature_dir)
                    and isinstance(marker.get("problems"), list)):
                problems = marker["problems"]
                finish_cache_hit = True
        except (IOError, OSError, ValueError):
            pass
    scope_stage = (not finishing) and args.get("stage") == "scope"
    if problems is None:
        if finishing:
            problems = preflight.check_all(feature_dir)
        elif scope_stage:
            problems = preflight.check_scope(feature_dir)
        else:
            problems = preflight.check_before_run(feature_dir)
    errors = preflight.errors_only(problems)
    feedback = [item.get("userFeedback") for item in problems
                if item.get("requiresUserFeedback") is True
                and isinstance(item.get("userFeedback"), dict)]
    warnings = [item for item in problems
                if isinstance(item, dict) and item.get("level") == "warn"]
    # **收工检查要落标记** —— 停服务的顺序门禁靠它判断「检查过了没」。
    if finishing:
        finishgate.write_marker(
            feature_dir, feature=feature, error_count=len(errors),
            warning_count=len(warnings), problems=errors)

    payload = {
        "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "feature": feature,
        # **两次检查写同一个文件** —— 记清这一份是开跑前还是收工的，
        # 报告页才知道屏幕上这份结果是哪一轮的（不然读者会以为开跑前就齐了）。
        "runKind": "finish" if finishing else ("scope" if scope_stage else "before-run"),
        "problems": problems,
        "requiresUserFeedback": bool(feedback),
        "userFeedback": feedback,
    }
    path = os.path.join(feature_dir, "review", "preflight-check.json")
    try:
        from board_core.review import safewrite
        safewrite.atomic_write_json(path, payload)
    except Exception:
        path = ""
    if finishing and not finish_cache_hit:
        try:
            temp = finish_cache_path + ".tmp"
            with io.open(temp, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "fingerprint": _finish_fingerprint(feature_dir),
                    "problems": problems,
                }, ensure_ascii=False))
            os.replace(temp, finish_cache_path)
        except (IOError, OSError, ValueError):
            pass

    emit(sys.stdout, (u"收工前置检查（含版本回归测试硬拦）：\n" if finishing
                      else (u"scope 阶段前置检查（只查范围级，不要求尚未生成的 E2E 产物）：\n"
                            if scope_stage else
                            u"开跑前的前置检查（跑测试之前就该查）：\n")))
    emit(sys.stdout, preflight.summarize(problems) + u"\n")
    if path:
        emit(sys.stdout, u"结果已落盘：%s\n" % path)
    for item in feedback:
        emit(sys.stdout, u"\n**需要用户反馈（requiresUserFeedback=true）**：\n")
        emit(sys.stdout, u"  · 接口：%s\n" % (item.get("interface") or u"未确定"))
        emit(sys.stdout, u"  · 状态：%s\n" % (
            item.get("status") if item.get("status") is not None else u"无响应/未执行"))
        emit(sys.stdout, u"  · 错误：%s\n" % (item.get("error") or u"未提供"))
        emit(sys.stdout, u"  · 影响范围：%s\n" % (
            u"、".join(item.get("impactScope") or []) or u"未确定"))
        emit(sys.stdout, u"  · 阻塞数：%d\n" % int(item.get("blockedCount") or 0))
        emit(sys.stdout, u"  · 明确动作：%s\n" % (item.get("action") or u"等待用户确认"))
        emit(sys.stdout, u"  · 授权边界：%s\n" % (
            item.get("authorizationBoundary")
            or u"未获用户授权不得继续正式测试或修改认证/代理/签名配置"))
    if errors:
        emit(sys.stdout, u"\n**%d 处要补** —— 现在补几分钟就好；等跑完 3 小时"
                         u"才被点名，这一轮就白跑了。\n" % len(errors))
        emit(sys.stdout, u"补齐清单：\n")
        for item in errors:
            emit(sys.stdout, u"  · %s\n" % (item.get("message") or u""))
            # **「照着改」的片段一起给** —— 只给结论的话，agent 每次都要
            # 回头翻文档猜字段该写在哪一段（试了才知道是 browser 段内）。
            if item.get("fix"):
                emit(sys.stdout, u"      → %s\n" % item["fix"])
        return 1
    emit(sys.stdout, u"前置齐了 —— 可以开跑。\n")
    if finishing:
        emit(sys.stdout, u"（收工检查已记录；现在可以刷新报告，"
                         u"**报告出完最后才停服务**。）\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **检查跑不起来不能放行** —— 无法证明前置齐备时按阻塞处理。
        import traceback
        emit(sys.stderr, "[preflight_check] 检查出错（未放行）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
