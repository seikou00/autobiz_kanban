# -*- coding: utf-8 -*-
"""**收工顺序门禁** —— 服务必须活到收工检查结束之后，最后才停。

## 为什么要有这个模块

上一轮测试节点被 Stop hook **拦了两次**，理由是：

    服务登记状态为 stopped，不是可用的 running

根因不是探针坏了，而是**停服务的时机错了**：

- 第一次：版本回归测试跑完就 ``stop_services.py`` —— 后面还要跑收工检查；
- 第二次：收工检查之前又停了一次。

收工检查（``preflight_check.py --finish``）会**实时复核服务是否还在跑**
（早期探针门禁要发请求），所以服务一停，收工检查必然失败 ——
于是「停服务」和「收工检查」变成互锁：**谁先做谁被拦**。

正确顺序固定为：

.. code-block:: text

    启动服务 → 跑探针 → 跑测试/版本回归测试 → 刷新探针
    → preflight_check --finish（0 处要改）→ 刷新报告 → 最后才停服务

## 本模块做什么

- :func:`write_marker` —— 收工检查跑完写 ``review/evidence/finish-check.json``；
- :func:`stop_allowed` —— **停服务前问一句**：收工检查过了吗？
  没通过就拒绝停（``--force`` 仍然是无条件停的逃生门）；
- :func:`stopped_after_finish` —— 反向判断：服务是不是**在收工检查通过之后**
  才停的？是的话，收工检查/Stop hook 就不该再因为「服务已停」报错。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import time

from .safewrite import atomic_write_json
from .safewrite import to_text

# 收工检查结果落盘位置（相对 feature 目录）
MARKER_NAME = os.path.join("review", "evidence", "finish-check.json")

# 停服务的正确顺序 —— 报错时直接把这句给用户看。
STOP_ORDER = (u"启动服务 → 跑探针 → 跑测试/版本回归测试 → 刷新探针 → "
              u"preflight_check --finish（0 处要改）→ 刷新报告 → 最后才停服务")

#: **收工检查自己的输出** —— 算指纹时排除。
#: 与 ``hooks/preflight_check.py`` 的 ``_FINISH_OUTPUT_NAMES`` 保持一致。
_FINISH_OUTPUT_NAMES = frozenset((
    "preflight-check.json", "finish-check.json",
    ".preflight-finish-cache.json",
))

#: **报告类产物** —— 收工流程里「刷新报告」是正常的一步，
#: 它改了这些文件**不代表**「收工检查过期」（否则报告一出，服务就停不掉了）。
_REPORT_OUTPUT_NAMES = frozenset((
    "review.html", "CODE_REVIEW.md", "AI_DELIVERY_REPORT.md",
    "AI_DELIVERY_REPORT.json", ".report-refresh.json",
    "review.json", "flow.json",
))


def marker_path(feature_dir):
    return os.path.join(feature_dir, MARKER_NAME)


def _read_json(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except Exception:
        return None


def _timestamp(value):
    text = to_text(value or "").strip()
    if not text:
        return None
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None


def finish_fingerprint(feature_dir):
    """**收工检查输入指纹** —— feature 目录里除「输出类文件」之外的内容。

    ## 算法与 ``hooks/preflight_check.py`` 的 ``_finish_fingerprint`` 一致

    （同样的遍历、同样的排除、同样的 ``相对路径 + 大小 + mtime`` 摘要）。
    这里另写一份而不是从 hooks 导入 —— ``preflight_check`` 反过来依赖本模块，
    从 hooks 导入会绕成循环依赖。

    ## 排除的是什么

    - 收工检查自己的输出（``finish-check.json`` 等）；
    - **报告类产物**（``review.html`` / ``review.json`` / ``flow.json`` 等）
      —— 收工流程里「刷新报告」是正常的一步，它改了这些文件不代表
      「收工检查过期」。

    指纹变了 = **收工检查看过的东西变了** → 那份结论已经不对应当前状态。
    """
    import hashlib

    digest = hashlib.sha256()
    if not feature_dir or not os.path.isdir(feature_dir):
        return ""
    for root, dirs, files in os.walk(feature_dir):
        dirs[:] = sorted(name for name in dirs if name not in (".git",))
        for name in sorted(files):
            if name in _FINISH_OUTPUT_NAMES or name in _REPORT_OUTPUT_NAMES:
                continue
            if name.endswith((".tmp", ".lock")):
                continue
            path = os.path.join(root, name)
            relative = os.path.relpath(path, feature_dir).replace("\\", "/")
            try:
                stat = os.stat(path)
            except OSError:
                continue
            digest.update(relative.encode("utf-8", "surrogateescape"))
            digest.update(("%d:%d" % (int(stat.st_size),
                                      int(stat.st_mtime_ns))).encode("ascii"))
    return digest.hexdigest()


def write_marker(feature_dir, feature="", error_count=0, warning_count=0,
                 problems=None):
    """收工检查跑完 → 写 ``finish-check.json``。

    ``passed`` = 错误级问题为 0。**警告不算** —— 警告是「可读可不读」，
    错误才是「要改」。

    **``passedAt`` 记的是「第一次通过」的时间**，不是最后一次检查的时间 ——
    ``stopped_after_finish`` 要用它判断「服务是不是在检查通过之后才停的」。
    后续再检查通过**不覆盖**它（否则服务停在前一次检查之后、又被新一轮
    检查刷成更晚的时间，顺序判断就失真了）。

    **``service`` 记的是检查通过时那个服务实例**（pid + startedAt）——
    下一轮重新起服务后 pid 会变，靠它区分「本轮那个服务」与「上一轮的旧标记」，
    免得上一轮留下的标记让这一轮的提前停服务蒙混过关。

    **``fingerprint`` 记的是检查当时的输入指纹** —— 收工检查之后又改了
    feature 目录里的东西（补了证据、换了总结），那份结论就不该再被当成
    「当前状态」，:func:`stop_allowed` 会据此拒绝停服务。
    """
    checked_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    passed = int(error_count or 0) == 0
    previous = read_marker(feature_dir)
    passed_at = checked_at
    if passed and isinstance(previous, dict) and previous.get("passed") is True:
        kept = _timestamp(previous.get("passedAt") or previous.get("checkedAt"))
        if kept is not None:
            passed_at = previous.get("passedAt") or previous.get("checkedAt")
    payload = {
        "checkedAt": checked_at,
        "passedAt": passed_at,
        "feature": to_text(feature or ""),
        "errorCount": int(error_count or 0),
        "warningCount": int(warning_count or 0),
        "passed": passed,
        "problems": list(problems or []),
        "service": _service_identity(feature_dir),
        "stopOrder": STOP_ORDER,
        # **当前特征指纹** —— 停服务前拿它和现在的指纹比。
        "fingerprint": finish_fingerprint(feature_dir),
    }
    path = marker_path(feature_dir)
    try:
        directory = os.path.dirname(path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        # **原子写** —— 以前是普通 ``io.open`` 覆写：写到一半崩了会留下
        # 一个截断的 JSON，``read_marker`` 读不出来 → ``stop_allowed``
        # 永远返回「没收工检查过」→ 服务只能等 TTL 兜底。
        atomic_write_json(path, payload)
    except Exception:
        pass
    return payload


def _service_identity(feature_dir):
    """登记里当前**在跑**的服务实例 → ``{pid, startedAt}``；认不出返回 ``{}``。

    只在内存里用一次 —— 产物里只落 pid 与启动时间，不落任何凭据。
    """
    try:
        from . import services
        registry = services.load_registry(feature_dir)
    except Exception:
        return {}
    for item in services.services_of(registry) or []:
        status = to_text(item.get("status") or "").strip().lower()
        if status not in ("running", "unhealthy"):
            continue
        return {"pid": item.get("pid"),
                "startedAt": to_text(item.get("startedAt") or "")}
    return {}


def read_marker(feature_dir):
    """读收工检查标记；没有/坏了返回 ``None``。"""
    payload = _read_json(marker_path(feature_dir))
    return payload if isinstance(payload, dict) else None


def finish_passed(feature_dir):
    """收工检查是否已通过（错误级为 0）→ ``True`` / ``False``。"""
    marker = read_marker(feature_dir)
    if not marker:
        return False
    return marker.get("passed") is True


def finish_checked_at(feature_dir):
    """收工检查**第一次通过**的时间戳（秒）；没有返回 ``None``。"""
    marker = read_marker(feature_dir)
    if not marker:
        return None
    return _timestamp(marker.get("passedAt") or marker.get("checkedAt"))


def stop_allowed(feature_dir):
    """现在能不能停服务 → ``(能不能, 理由)``。

    **收工检查没通过 → 不许停** —— 这是本模块存在的理由：
    停了服务，收工检查里的实时探活就会失败，两边互锁。

    收工检查**通过之后**才允许停；``--force`` 由调用方绕过本函数。

    ## 还要看**新鲜度**

    收工检查通过之后又改了 feature 目录里的东西（补了证据、换了总结），
    那份「通过」就不对应当前状态了 —— 标记里记着检查当时的**特征指纹**，
    与现在的指纹对不上就**不许停**，并说清「重跑 preflight_check.py --finish」。
    """
    marker = read_marker(feature_dir)
    if not marker:
        # **整个 Test 阶段都不启用 → 没有收工检查要跑** ——
        # 这一轮压根没有 Test 节点（也就没有实时探活那套收工检查），
        # 不该因为"检查没跑过"把服务永远留着（口径见 ``teststage``）。
        try:
            from . import teststage
            if teststage.test_stage_absent(feature_dir):
                return True, u"本轮未启用 Test 阶段 —— 没有收工检查要跑。"
        except Exception:
            pass
        return False, (u"收工检查（preflight_check.py --finish）还没跑过 —— "
                       u"现在停服务，收工检查里的实时探活必然失败，两边互锁。"
                       u"正确顺序：" + STOP_ORDER)
    if marker.get("passed") is not True:
        return False, (u"收工检查还有 %d 处要改 —— 先补完再停服务。"
                       u"正确顺序：" % int(marker.get("errorCount") or 0)
                       + STOP_ORDER)
    recorded = str(marker.get("fingerprint") or "").strip()
    if not recorded:
        return False, (u"收工检查标记里没有特征指纹（旧版本写的标记）—— "
                       u"请重跑 preflight_check.py --finish 再停服务。"
                       u"正确顺序：" + STOP_ORDER)
    current = finish_fingerprint(feature_dir)
    if current and recorded != current:
        return False, (u"收工检查已过期 —— 收工检查之后又改了东西，"
                       u"那份结论不对应当前状态。请重跑 preflight_check.py --finish "
                       u"再停服务。正确顺序：" + STOP_ORDER)
    return True, u"收工检查已通过，可以停服务"


def stopped_after_finish(feature_dir, service_record):
    """服务是不是**在收工检查通过之后**才停的 → ``True`` / ``False``。

    用来避免「顺序正确地停完服务，收工检查/Stop hook 又反过来报
    「服务登记状态为 stopped」」—— 服务在检查通过之后停了，
    检查本身已经拿到了结论，不该被服务状态推翻。

    **还要对得上服务实例** —— 收工检查通过时记下了那个服务的 pid 与启动
    时间；下一轮重新起服务后 pid 会变，旧标记不能让新一轮的提前停服务
    蒙混过关（对不上就不算「检查之后才停」）。
    """
    if not isinstance(service_record, dict):
        return False
    if to_text(service_record.get("status") or "").strip().lower() != "stopped":
        return False
    stopped_at = _timestamp(service_record.get("stoppedAt"))
    checked_at = finish_checked_at(feature_dir)
    if stopped_at is None or checked_at is None:
        return False
    if stopped_at < checked_at:
        return False
    marker = read_marker(feature_dir) or {}
    recorded = marker.get("service") if isinstance(marker.get("service"), dict) else {}
    if recorded:
        # **服务实例对不上** —— 是另一轮起的服务，旧标记不算数。
        if to_text(recorded.get("startedAt") or "") != to_text(
                service_record.get("startedAt") or ""):
            return False
    return True
