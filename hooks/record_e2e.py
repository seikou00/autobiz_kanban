# -*- coding: utf-8 -*-
"""**给浏览器端到端阶段记耗时** —— 补上 ``TIMELINE.md`` 里缺的 ``e2e`` 阶段。

**为什么需要它**：插件不执行浏览器操作（脚本模式由宿主回放、逐步模式由宿主
agent 点击），所以 ``hooks/run_tests.py`` 只能记编译 / 测试 / 起服务的耗时，
浏览器那一段一直是「看不见的时间」。这个 hook 让 agent 在进入浏览器阶段前
打一个 ``--start``，收尾时打一个 ``--end``，把这一段写进耗时账本。

**它做两件事**：

1. ``--start`` —— 在 ``review/e2e-timer.json`` 落开始时间戳（原子写）；
2. ``--end`` —— 读回开始时间，算实际耗时，写一条 ``phase=e2e`` 的
   ``timeline.json`` 记录，重渲染 ``TIMELINE.md``，然后清掉计时文件。

**没打 start 就 end** —— 如实记一条 ``skipped / 0 秒`` 并给出 warning，
不凭空编一个耗时；**计时失败也不影响主流程**（返回 0，只报告）。

## 用法

```bash
python hooks/record_e2e.py --feature <feature> --start
# ... 打开 baseUrl / 登录 / 回放或逐步点页面 / finalize ...
python hooks/record_e2e.py --feature <feature> --end [--status ok|failed|timeout|skipped] [--detail "..."]
```

**等待用户登录 / 等人工批准时用 ``--pause`` / ``--resume``** —— 那段时间
**不计入 E2E 预算**：

```bash
python hooks/record_e2e.py --feature <feature> --pause    # 开始等待
python hooks/record_e2e.py --feature <feature> --resume   # 拿到登录态/批准，继续
```

上一轮白等约 25 分钟才拿到带 token 的登录链接，把 3600 秒预算吃掉三分之二，
后面 12 条用例「没时间跑」—— 等待不该算进执行预算。

**预算耗尽时（「停止剩余用例」变成可判定行为）**：

```bash
python hooks/record_e2e.py --feature <feature> --end \
    --skipped-case "<用例名或id>" [--skipped-case "<另一条>"] [--skipped-reason "<原因>"]
```

- 预算耗尽（``review/evidence/e2e-budget.json`` 的 ``remainingSeconds`` 到 0）时，
  传进来的 ``--skipped-case`` 会逐条登记进 ``review/evidence/skipped-tests.json``
  的 ``cases``（``{"name", "reason", "blockedBy": ["code:budget-exceeded"]}``），
  预算账本里也记下 ``skippedCases``；输出里 ``budgetExhausted`` / ``stopRequired``
  为 ``true``。
- **没登记 = 报告里看不出哪些没跑** —— 耗尽却不传 ``--skipped-case`` 会有 warning 点名。
- ``--skipped-case`` 只在预算耗尽时生效（预算没耗尽时只 warning，不写文件）。

只用标准库，**要求 Python 3.7+**：同名参数 ``--project-dir`` / ``--project``
与其他 hook 保持一致。
"""

import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import safewrite  # noqa: E402
from board_core.review import timeline  # noqa: E402

DEFAULT_STEP = u"浏览器端到端测试"
TIMER_NAME = "e2e-timer.json"
BUDGET_NAME = "e2e-budget.json"
SKIPPED_NAME = "skipped-tests.json"
DEFAULT_E2E_BUDGET_SECONDS = 3600
BUDGET_BLOCKED_BY = "code:budget-exceeded"
STATUS_ALIASES = {u"成功": timeline.STATUS_OK,
                  u"失败": timeline.STATUS_FAILED,
                  u"超时": timeline.STATUS_TIMEOUT,
                  u"未执行": timeline.STATUS_SKIPPED}
END_STATUSES = (timeline.STATUS_OK, timeline.STATUS_FAILED,
                timeline.STATUS_TIMEOUT, timeline.STATUS_SKIPPED)


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def emit_json(payload):
    emit(sys.stdout, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "start": False, "end": False,
              "pause": False, "resume": False,
              "status": timeline.STATUS_OK, "detail": "", "step": DEFAULT_STEP,
              "skipped_cases": [], "skipped_reason": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--start":
            parsed["start"] = True
            index += 1
            continue
        if token == "--end":
            parsed["end"] = True
            index += 1
            continue
        if token == "--pause":
            parsed["pause"] = True
            index += 1
            continue
        if token == "--resume":
            parsed["resume"] = True
            index += 1
            continue
        if token == "--skipped-case" and index + 1 < len(argv):
            name = argv[index + 1].strip()
            if name:
                parsed["skipped_cases"].append(name)
            index += 2
            continue
        if token == "--skipped-reason" and index + 1 < len(argv):
            parsed["skipped_reason"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--status" and index + 1 < len(argv):
            parsed["status"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--detail" and index + 1 < len(argv):
            parsed["detail"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--step" and index + 1 < len(argv):
            parsed["step"] = argv[index + 1].strip() or DEFAULT_STEP
            index += 2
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


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(epoch))


def read_text(path):
    handle = io.open(path, encoding="utf-8")
    try:
        return handle.read()
    finally:
        handle.close()


def read_state(path):
    """计时文件 → ``{"startedEpoch", "startedAt"}``；坏了就当没有。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        payload = json.loads(read_text(path))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    epoch = payload.get("startedEpoch")
    if not isinstance(epoch, (int, float)):
        return None
    return {"startedEpoch": float(epoch),
            "startedAt": safewrite.to_text(payload.get("startedAt") or _iso(epoch)),
            # **暂停信息** —— 等待用户登录 / 等待人工批准期间不计入预算。
            "pausedSeconds": float(payload.get("pausedSeconds") or 0.0),
            "pausedAt": payload.get("pausedAt")}


def _write_timer(path, state):
    """计时文件原子写。"""
    try:
        safewrite.atomic_write_json(path, state)
        return True
    except Exception:
        return False


def _pause(feature_dir, state_path):
    """**暂停计时** —— 等用户登录 / 等人工批准时用。

    **为什么要有** —— 上一轮白等了约 25 分钟才拿到带 token 的登录链接，
    而 E2E 阶段预算 3600 秒 —— 等待把预算吃掉三分之二，
    后面 12 条用例「没时间跑」。

    暂停期间不计入耗时与预算；``--resume`` 后继续计时。
    """
    state = read_state(state_path)
    if not state:
        emit_json({"ok": False, "reason": "没找到 --start 标记，无法暂停"})
        return 1
    if state.get("pausedAt"):
        # **重复暂停不叠加** —— 幂等。
        emit_json({"ok": True, "action": "pause", "alreadyPaused": True,
                   "pausedSeconds": state.get("pausedSeconds") or 0.0,
                   "warnings": [u"已经在暂停状态，不重复计时"]})
        return 0
    state["pausedAt"] = time.time()
    if not _write_timer(state_path, state):
        emit_json({"ok": False, "reason": "写计时文件失败"})
        return 1
    emit_json({"ok": True, "action": "pause",
               "pausedAt": state["pausedAt"],
               "pausedSeconds": state.get("pausedSeconds") or 0.0,
               "warnings": [u"已暂停计时：这段等待不计入 E2E 预算"]})
    return 0


def _resume(feature_dir, state_path):
    """**恢复计时** —— 把本次暂停时长并进累计暂停秒数。"""
    state = read_state(state_path)
    if not state:
        emit_json({"ok": False, "reason": "没找到 --start 标记，无法恢复"})
        return 1
    paused_at = state.get("pausedAt")
    if not paused_at:
        emit_json({"ok": True, "action": "resume", "resumed": False,
                   "pausedSeconds": state.get("pausedSeconds") or 0.0,
                   "warnings": [u"当前不在暂停状态，无需恢复"]})
        return 0
    try:
        paused_at = float(paused_at)
    except (TypeError, ValueError):
        paused_at = time.time()
    total = float(state.get("pausedSeconds") or 0.0) + max(0.0, time.time() - paused_at)
    state["pausedSeconds"] = total
    state["pausedAt"] = None
    if not _write_timer(state_path, state):
        emit_json({"ok": False, "reason": "写计时文件失败"})
        return 1
    emit_json({"ok": True, "action": "resume", "pausedSeconds": total,
               "warnings": [u"已恢复计时：累计暂停 %.0f 秒不计入预算" % total]})
    return 0


def _budget_seconds():
    raw = os.environ.get("AUTOBIZ_E2E_BUDGET_SECONDS")
    if raw is not None and raw.strip():
        try:
            return max(0, int(raw.strip()))
        except ValueError:
            pass
    return DEFAULT_E2E_BUDGET_SECONDS


def _update_budget(feature_dir, elapsed_seconds):
    """把本段 E2E 耗时累计进阶段预算账本 → ``{"budgetSeconds", "elapsedSeconds", "remainingSeconds"}``。

    ``record_e2e.py`` 是浏览器阶段（宿主回放/逐步操作）的计时入口；
    ``run_e2e_command.py`` 走 Playwright runner 时也写同一份账本。
    """
    path = os.path.join(feature_dir, "review", "evidence", BUDGET_NAME)
    existing = {}
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            existing = loaded
    except (IOError, OSError, ValueError):
        existing = {}
    budget = _budget_seconds()
    if budget <= 0:
        stored = existing.get("budgetSeconds")
        budget = int(stored) if isinstance(stored, (int, float)) and stored > 0 else 0
    used = existing.get("elapsedSeconds")
    used = float(used) if isinstance(used, (int, float)) and used > 0 else 0.0
    used = round(used + max(0.0, float(elapsed_seconds)), 3)
    runs = existing.get("runs") if isinstance(existing.get("runs"), list) else []
    runs = (runs + [{"elapsedSeconds": round(max(0.0, float(elapsed_seconds)), 3),
                     "at": _iso(time.time())}])[-50:]
    payload = {
        "schemaVersion": 1,
        "budgetSeconds": budget,
        "elapsedSeconds": used,
        "remainingSeconds": None if budget <= 0 else max(0.0, budget - used),
        "runs": runs,
        "updatedAt": _iso(time.time()),
    }
    if budget > 0 and used >= budget:
        payload["exhaustedAt"] = payload["updatedAt"]
        payload["exhaustedNote"] = "E2E_STAGE_BUDGET_EXHAUSTED: 累计耗时已超过阶段预算"
    elif existing.get("exhaustedAt"):
        payload["exhaustedAt"] = existing["exhaustedAt"]
        payload["exhaustedNote"] = existing.get("exhaustedNote") or ""
    try:
        safewrite.atomic_write_json(path, payload)
    except Exception:
        pass
    return payload


def _read_json_file(path):
    """读 JSON 文件 → dict（读不到 / 坏了就当空 dict）。"""
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (IOError, OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _read_budget(feature_dir):
    """读本轮 E2E 阶段预算账本（没跑过就是空 dict）。"""
    return _read_json_file(os.path.join(
        feature_dir, "review", "evidence", BUDGET_NAME))


def _budget_exhausted(budget):
    """预算是否已耗尽 —— 剩余秒数到 0 就算耗尽（没有预算上限时不算）。"""
    if not isinstance(budget, dict):
        return False
    seconds = budget.get("budgetSeconds")
    remaining = budget.get("remainingSeconds")
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return False
    if isinstance(remaining, (int, float)):
        return remaining <= 0
    return False


def _record_skipped_cases(feature_dir, names, reason):
    """把「因预算耗尽没跑的用例」登记进 ``review/evidence/skipped-tests.json``。

    **格式沿用现成约定**：``cases`` 数组，每条 ``{"name", "reason", "blockedBy"}``；
    ``blockedBy`` 用合法的 ``code:budget-exceeded``。已登记过的同名用例不重复写，
    别的产物原样保留。
    """
    names = [str(item).strip() for item in (names or []) if str(item).strip()]
    if not names:
        return []
    path = os.path.join(feature_dir, "review", "evidence", SKIPPED_NAME)
    payload = _read_json_file(path)
    cases = payload.get("cases")
    cases = list(cases) if isinstance(cases, list) else []
    known = set()
    for item in cases:
        if isinstance(item, dict):
            known.add((item.get("name") or "").strip())
    added = []
    for name in names:
        if name in known:
            continue
        known.add(name)
        cases.append({"name": name, "reason": reason,
                      "blockedBy": [BUDGET_BLOCKED_BY]})
        added.append(name)
    if not added:
        return []
    payload["cases"] = cases
    try:
        safewrite.atomic_write_json(path, payload)
    except Exception:
        return []
    return added


def _mark_budget_skipped(feature_dir, names):
    """预算账本里记下「哪些用例因预算耗尽没跑」—— 机器可判的依据。"""
    names = [str(item).strip() for item in (names or []) if str(item).strip()]
    if not names:
        return
    path = os.path.join(feature_dir, "review", "evidence", BUDGET_NAME)
    payload = _read_json_file(path)
    if not payload:
        return
    existing = payload.get("skippedCases")
    existing = list(existing) if isinstance(existing, list) else []
    for name in names:
        if name not in existing:
            existing.append(name)
    payload["skippedCases"] = existing
    try:
        safewrite.atomic_write_json(path, payload)
    except Exception:
        pass


def main(argv):
    args = parse_args(argv)
    # **四个动作里选一个** —— --start / --end / --pause / --resume。
    chosen = [args["start"], args["end"], args["pause"], args["resume"]]
    if sum(1 for item in chosen if item) != 1:
        emit_json({"ok": False,
                   "reason": "必须在 --start / --end / --pause / --resume 里选一个"
                             "（不能都不选或选多个）"})
        return 1
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit_json({"ok": False, "reason": "没给 feature（--feature 或 FEATURE_ID）"})
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit_json({"ok": False,
                   "reason": "认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）"})
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit_json({"ok": False, "reason": "feature 目录不存在：%s" % feature_dir})
        return 1

    state_path = os.path.join(feature_dir, "review", TIMER_NAME)
    step = args.get("step") or DEFAULT_STEP

    if args["start"]:
        epoch = time.time()
        state = {"feature": feature, "step": step,
                 "startedEpoch": epoch, "startedAt": _iso(epoch)}
        try:
            safewrite.atomic_write_json(state_path, state)
        except Exception as error:
            emit_json({"ok": False, "reason": "写计时文件失败：%s" % error})
            return 0
        budget_state = _read_budget(feature_dir)
        exhausted = _budget_exhausted(budget_state)
        start_warnings = []
        if exhausted:
            start_warnings.append(
                u"E2E 阶段预算已耗尽（已耗时 %.0fs / 预算 %.0fs）："
                u"不要再执行剩余用例，把它们登记成未执行（--skipped-case）。"
                % (budget_state.get("elapsedSeconds") or 0.0,
                   budget_state.get("budgetSeconds") or 0.0))
        emit_json({"ok": True, "action": "start", "statePath": state_path,
                   "startedAt": state["startedAt"], "step": step,
                   "budget": budget_state, "budgetExhausted": exhausted,
                   "stopRequired": exhausted, "warnings": start_warnings})
        return 0

    # ── 暂停 / 恢复 ──────────────────────────────────────────────────
    #
    # **等待用户登录、等人工批准期间不计入预算** —— 上一轮白等约 25 分钟
    # 拿到登录链接，把 3600 秒预算吃掉三分之二，后面 12 条用例「没时间跑」。
    if args["pause"]:
        return _pause(feature_dir, state_path)
    if args["resume"]:
        return _resume(feature_dir, state_path)

    status = STATUS_ALIASES.get(args.get("status"), args.get("status"))
    if status not in END_STATUSES:
        emit_json({"ok": False,
                   "reason": "--status 只能是 ok / failed / timeout / skipped"})
        return 1

    detail = args.get("detail") or u""
    started = read_state(state_path)
    ended = time.time()
    warnings = []
    if started:
        # **暂停段不算** —— 等待用户登录 / 等人工批准的时间不计入预算。
        paused = float(started.get("pausedSeconds") or 0.0)
        if started.get("pausedAt"):
            # **结束计时时仍处于暂停状态** —— 把这次暂停也算进去。
            try:
                paused += max(0.0, ended - float(started["pausedAt"]))
            except (TypeError, ValueError):
                pass
        seconds = max(0.0, ended - started["startedEpoch"] - paused)
        record_detail = detail or u"浏览器端到端（宿主回放 / 逐步操作）"
        extra = {"startedAt": started["startedAt"], "endedAt": _iso(ended)}
        if paused > 0:
            extra["pausedSeconds"] = round(paused, 3)
            record_detail += u"（其中暂停 %.0f 秒不计入预算）" % paused
    else:
        status = timeline.STATUS_SKIPPED
        seconds = 0.0
        record_detail = u"没找到 --start 标记（未计时）"
        if detail:
            record_detail += u"；" + detail
        extra = {}
        warnings.append(u"没找到 --start 标记，记 0 秒，不编造耗时")

    item = timeline.record(feature_dir, step, phase="e2e", status=status,
                           duration_seconds=seconds, detail=record_detail,
                           extra=extra)
    budget = _update_budget(feature_dir, seconds)
    exhausted = _budget_exhausted(budget)
    recorded = []
    if exhausted:
        default_reason = (u"E2E 阶段预算耗尽（已耗时 %.0fs / 预算 %.0fs），"
                          u"剩余用例未执行"
                          % (budget.get("elapsedSeconds") or 0.0,
                             budget.get("budgetSeconds") or 0.0))
        reason = args.get("skipped_reason") or default_reason
        recorded = _record_skipped_cases(feature_dir,
                                         args.get("skipped_cases"), reason)
        _mark_budget_skipped(feature_dir, recorded)
        warnings.append(u"E2E 阶段预算已耗尽（已耗时 %.0fs / 预算 %.0fs）：停止剩余用例并写入 skipped-tests.json"
                        % (budget.get("elapsedSeconds") or 0.0,
                           budget.get("budgetSeconds") or 0.0))
        if recorded:
            warnings.append(u"已登记 %d 条因预算耗尽未执行的用例到 review/evidence/skipped-tests.json：%s"
                            % (len(recorded), u"、".join(recorded)))
        else:
            warnings.append(u"预算已耗尽但没有登记被跳过的用例：用 --skipped-case \"<用例名>\" 逐条登记，否则报告里看不出哪些没跑")
    elif args.get("skipped_cases"):
        warnings.append(u"--skipped-case 只在预算耗尽时生效（本次预算未耗尽），未写入 skipped-tests.json")
    try:
        os.remove(state_path)
    except OSError:
        pass
    summary = timeline.summary_line(feature_dir)
    render = timeline.render_markdown(feature_dir)
    emit_json({"ok": True, "action": "end", "record": item,
               "durationSeconds": (item or {}).get("durationSeconds"),
               "budget": budget,
               "budgetExhausted": exhausted, "stopRequired": exhausted,
               "skippedCases": recorded,
               "summary": summary, "warnings": warnings,
               "timelineRendered": bool(render)})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit_json({"ok": False, "reason": "记 e2e 耗时出错：%s" % error})
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
