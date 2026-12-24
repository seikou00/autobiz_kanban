#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**停掉这一轮起过的服务** —— 登记里还活着的，按登记停。

## 什么时候跑

- **Stop hook 自动跑**（``hooks/hooks.json``）—— 每一轮收工都会执行，
  正常结束、被门禁拦下继续下一轮、用户中途打断，走的都是这一条路径；
- **测试节点跑完时**由 agent 显式跑一次（收尾更干净）；
- **随时手动跑** —— ``--name`` 指定某个服务，或不给（全停）。

## 停的口径（重要）

**默认不是「一律停」** —— 那是踩过坑之后改掉的：

早先的口径是「每轮收工就停」，结果 **agent 起服务的那一轮结束时，
Stop 就把服务停了** —— 用户下一轮「前端起好了准备测试」时发现后端已经没了
（服务日志完全正常，所以看着像「服务自己没起来」）。

现在按**阶段**判定：

| 情况 | 动作 |
|---|---|
| 测试阶段（dev.test）**已完成** **且收工检查已过** | 停 —— 这一轮的验证做完了 |
| 测试阶段**还没完成** | **保留** —— 服务要活过这一轮（用户可能正在手动登录、下一轮还要接着测） |
| **收工检查还没过** | **保留** —— 收工检查（`preflight_check.py --finish`）要实时复核服务是否还活着；先停服务，收工检查必然失败，两边互锁 |
| 服务已存活超过 **60 分钟** | 停 —— 测试卡住时的兜底，不让端口一直被占 |
| 显式 ``--force`` | 无条件停（**唯一的逃生门**；``--reason`` 只是说明为什么停，不构成无条件停的授权） |

## 用法

```bash
# 全停（按阶段判定）
python "<插件根目录>/hooks/stop_services.py" --feature F1

# 无条件停（不管到哪一步了）
python "<插件根目录>/hooks/stop_services.py" --feature F1 --force

# 只停后端
python "<插件根目录>/hooks/stop_services.py" --feature F1 --name backend
```

## 它保证什么

- **停的是自己起的** —— 只按 ``review/processes.json`` 的登记停，
  不扫系统、不按端口乱杀；
- **停的时机对** —— 收工检查（``preflight_check.py --finish``）没过时**不停**：
  收工检查要实时复核服务是否还活着，先停服务会让收工检查失败、
  再被 Stop hook 反过来拦（实测拦了两次）。正确顺序：
  ``启动服务 → 跑探针 → 跑测试/版本回归测试 → 刷新探针 → preflight_check --finish
  （0 处要改）→ 刷新报告 → 最后才停服务``；
- **连子进程一起停** —— Windows 杀进程树、POSIX 杀进程组，
  不会留下 java / node 孤儿；
- **停不掉就如实说** —— 状态写成 ``stop-failed``，并在输出里点名；
  ``--name`` / ``--force`` / ``--reason`` 的显式停止失败返回非零；
  不带显式停止参数的自动 Stop 仍保持 best-effort（返回 0）。
  **被收工门禁挡下（而不是停失败）时返回 0** —— 那是「按顺序留着」，不是出错。

只用标准库，**要求 Python 3.7+**。
"""

import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import finishgate  # noqa: E402
from board_core.review import services  # noqa: E402


def emit(stream, text):
    try:
        stream.write(text)
        return
    except UnicodeEncodeError:
        pass
    except Exception:
        return
    try:
        stream.write(text.encode("utf-8"))
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "name": "", "reason": "",
              "force": False, "ttl_minutes": services.DEFAULT_TTL_MINUTES}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("--feature", "-f") and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--name" and index + 1 < len(argv):
            parsed["name"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--reason" and index + 1 < len(argv):
            parsed["reason"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--ttl-minutes" and index + 1 < len(argv):
            try:
                parsed["ttl_minutes"] = float(argv[index + 1])
            except ValueError:
                pass
            index += 2
            continue
        if token == "--force":
            parsed["force"] = True
            index += 1
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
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


def resolve_feature(args):
    return (args.get("feature") or os.environ.get("FEATURE_ID") or "").strip()


def main(argv):
    args = parse_args(argv)
    # **显式意图优先** —— 给了 ``--force`` 就无条件停；
    # 都没给（Stop hook 自动跑）→ 按阶段判定。
    # ``--reason`` 只是**说明为什么停**，不是「无条件停」的授权 ——
    # 上一轮就是「版本回归测试跑完就带 reason 停了一次、收工检查前又停了一次」。
    # **只有 ``--force`` 是逃生门。**
    force = bool(args.get("force"))
    explicit = bool(args.get("reason")) or force
    # ``--name`` 也是调用方明确点名的停止请求；失败必须可见。
    explicit_request = explicit or bool(args.get("name"))
    feature = resolve_feature(args)
    if not feature:
        emit(sys.stderr, "[stop_services] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1 if explicit_request else 0
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[stop_services] 认不出项目目录，本次不处理。\n")
        return 1 if explicit_request else 0
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[stop_services] feature 目录不存在，本次不处理。\n")
        return 1 if explicit_request else 0

    reason = args.get("reason") or "收工停止"
    stage_done = services.test_stage_done(project_dir, feature)
    # **停服务前先问一句「收工检查过了吗」** ——
    # 收工检查（preflight_check.py --finish）会实时复核服务是否还活着；
    # 先停服务，收工检查必然失败，两边互锁（实测被 Stop hook 拦了两次）。
    # ``--force`` 是逃生门：显式无条件停。
    allowed, why = finishgate.stop_allowed(feature_dir)
    if not allowed and not force:
        emit(sys.stdout, u"收工检查还没过 —— 服务先留着。\n")
        emit(sys.stdout, u"%s\n" % why)
        emit(sys.stdout, u"（真要现在停，加 --force。）\n")
    stopped, message = services.stop(
        feature_dir, args.get("name") or None, reason,
        force=force,
        stage_done=stage_done,
        ttl_minutes=args.get("ttl_minutes"),
        finish_checked=allowed)
    failed = [item for item in services.services_of(services.load_registry(feature_dir))
              if item.get("status") == "stop-failed"
              and (not args.get("name") or item.get("name") == args.get("name"))]
    operation_failed = bool(failed) or "没停掉" in message
    if stopped:
        emit(sys.stdout, "已停 %d 个服务：%s\n" % (stopped, message))
    else:
        emit(sys.stdout, "%s\n" % message)
        if not explicit and not operation_failed:
            emit(sys.stdout,
                 "（测试阶段还没完成 —— 服务留着给下一轮用；"
                 "要现在就停，加 --force。）\n")
    # **自动 Stop 不阻断宿主**；显式请求停不掉时必须返回非零。
    lock_failed = "锁没抢到" in message
    return 1 if explicit_request and (operation_failed or lock_failed) else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **停服务失败不该把流程卡死** —— 说清楚原因，放行。
        import traceback
        explicit_request = any(token in ("--force", "--reason", "--name")
                               for token in sys.argv[1:])
        emit(sys.stderr, "[stop_services] 出错（%s）：%s\n"
             % (u"显式停止失败" if explicit_request else u"已放行", error))
        emit(sys.stderr, traceback.format_exc())
        sys.exit(1 if explicit_request else 0)
