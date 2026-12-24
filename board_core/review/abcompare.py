# -*- coding: utf-8 -*-
"""**新旧版本接口差分对比的核心原语**（``dev.test`` 的版本回归测试）。

**职责边界**：这个模块只做「确定性的活」—— 读清单、打接口、比对、写产物、
管 worktree。**不**起服务、**不**拼启动命令（那是 ``hooks/ab_compare.py``
借 ``services.start`` 做的事）、**不**猜业务接口（清单没写就不跑）。

## 为什么单独一个模块

让「HTTP 探测 + 响应体归一化 + 差异定位 + 中位数」这些细节可单测、
可复用，而 CLI 只负责编排（建 worktree → 起两服务 → 跑用例 → 收尾）。

## 产物形状

``review/evidence/differential-test.json`` —— 复用仓库里已有的「差分测试」
证据通道，形状见 ``build_payload``：

- ``cases`` / ``diffs``：兼容旧口径（``diffs`` 长度 = 不一致的用例数）；
- ``comparisons``：逐接口明细（状态码、响应体差异、新旧耗时）；
- ``timing``：总耗时与新显著变慢的接口；
- ``outcome`` / ``reason``：没跑完必须写清原因。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request

from . import httpresp

# 约定文件名（相对 ``feature_dir``）
CASES_FILE = os.path.join("review", "ab-cases.json")
EVIDENCE_FILE = os.path.join("review", "evidence", "differential-test.json")

# 差异展示上限 —— 报告里不塞整份响应体
MAX_DIFF_FIELDS = 5
# 先多收一些，正文只展示 MAX_DIFF_FIELDS 条并写「还有 N 处差异」
MAX_TOTAL_DIFFS = 50
MAX_DEPTH = 12
VALUE_PREVIEW = 120
TEXT_PREVIEW = 200

# 状态词
OUTCOME_DONE = "完成"
OUTCOME_INCOMPLETE = "未完成"

# 合法的 HTTP 方法（清单里写了别的就拒绝，避免静默当 GET 打）
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")

# 写方法（会改数据的请求）。它们在清单里必须**显式声明身份**才允许执行：
# - ``mutating:true`` —— 已批准的写接口（版本回归测试会真的打出去）；
# - ``probe:true`` + ``readOnly:true`` —— 显式声明为只读查询
#   （作者说它只读；版本回归测试会执行它做新旧对比，**同时它也是早期探针的端点**）。
#
# **为什么要有第二种声明**：很多后端的查询接口就是 POST（分页/条件查询）。
# 早期探针只认「明确只读的端点」，版本回归测试只认「已批准的写接口」——
# 只允许一种声明时，同一份 ``ab-cases.json`` 没法同时满足两边，
# 结果是探针选不中端点 → ``early-probe`` 节点 failed → 单测与版本回归测试全被
# 依赖关系连带 blocked。两种声明并列，两个脚本才能读同一份清单。
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")

STRING_TYPES = (str,)


# ── 用例清单 ─────────────────────────────────────────────────────────────


def cases_path(feature_dir, path=None):
    """用例清单路径。"""
    if path:
        return path
    return os.path.join(feature_dir or "", CASES_FILE)


def evidence_path(feature_dir):
    """产物路径。"""
    return os.path.join(feature_dir or "", EVIDENCE_FILE)


# ── ``diffs`` 的形状规范化 ────────────────────────────────────────────────
#
# **插件期望的形状是「列表 + 每项带 name/detail 的对象」**：
# ``diffs: [{"name": "接口名", "detail": "差异说明"}]``。
#
# 手写产物时很容易写成字典（``{"isInTopTier": {...}}``）—— 消费方按列表
# 遍历时拿到的是 key 字符串，于是报 ``'str' object has no attribute 'get'``。
# **这里把两种形状都收下**：字典形状按「key → 明细」折成列表，
# 原始明细保留在 ``diffSummary``，不丢信息；形状真的认不出才报错。


def normalize_diffs(raw):
    """``diffs`` → ``(列表, 问题列表)``。

    列表形状原样返回（只做元素类型清洗）；字典形状按 key 折成
    ``{"name": key, "detail": ...}``；其它形状返回空列表并给一条问题。
    """
    problems = []
    if raw is None:
        return [], problems
    if isinstance(raw, list):
        items = []
        for entry in raw:
            if isinstance(entry, dict):
                items.append(entry)
                continue
            if isinstance(entry, str):
                # 列表里直接写字符串 —— 当成「只有名字」的差异项。
                if entry.strip():
                    items.append({"name": entry.strip(), "detail": ""})
                continue
            problems.append(u"diffs 里有无法识别的条目（既不是对象也不是字符串）")
        return items, problems
    if isinstance(raw, dict):
        items = []
        for key, value in raw.items():
            detail = ""
            if isinstance(value, dict):
                detail = value.get("detail") or value.get("reason") or ""
                if not detail:
                    detail = _text(value.get("message") or "")
            elif value is not None:
                detail = _text(value)
            items.append({"name": _text(key), "detail": detail})
        return items, problems
    problems.append(
        u"diffs 必须是列表（每项一个带 name 的对象）或字典，"
        u"不能是 %s" % type(raw).__name__)
    return [], problems


def read_case_file(feature_dir, path=None):
    """读清单原文 → ``(payload, error)``。

    **只做校验，不补接口** —— 清单没写 / 写坏了就报错，脚本不猜业务接口。
    """
    target = cases_path(feature_dir, path)
    if not os.path.isfile(target):
        return None, u"接口清单不存在：%s —— 先写 review/ab-cases.json（脚本不猜接口）" % target
    handle = None
    try:
        handle = io.open(target, "r", encoding="utf-8")
        payload = json.load(handle)
    except Exception as error:
        return None, u"接口清单读不出来：%s（%s）" % (target, error)
    finally:
        if handle is not None:
            handle.close()
    if not isinstance(payload, dict):
        return None, u"接口清单必须是 JSON 对象：%s" % target
    return payload, ""


def declared_read_only(item):
    """这条用例是否被作者**显式声明为只读查询**（``probe:true`` + ``readOnly:true``）。

    语义与 ``probe.py`` 的判定保持一致（同一份 ``ab-cases.json`` 两边都要能读），
    所以这里也把 ``"true"`` / ``"yes"`` / ``"1"`` 视为真，``"false"`` / ``0`` 视为假。
    """
    if not isinstance(item, dict):
        return False
    return _truthy(item.get("probe")) and _truthy(item.get("readOnly"))


def _truthy(value):
    """显式真值判定；``"false"`` / ``0`` / ``""`` 都算假。"""
    if value is True:
        return True
    return _text(value).strip().lower() in ("true", "yes", "1")


def read_cases(feature_dir, path=None):
    """读并校验用例清单 → ``(cases, error)``。

    返回的是**归一化后的用例列表**：字段缺失补默认值，类型不对就报错。

    **逐条不合规的用例不再作废整份清单** —— 它们被跳过，原因见
    :func:`read_cases_full` 的 ``skipped``；``error`` 只剩**文件级**问题。
    """
    cases, _skipped, error = read_cases_full(feature_dir, path)
    return cases, error


def read_cases_full(feature_dir, path=None):
    """读并校验用例清单 → ``(cases, skipped, error)``。

    - ``cases``：可执行的用例（已归一化）；
    - ``skipped``：``[{"index", "name", "reason"}]`` —— 逐条不合规的用例。
      **一条不合规不会连累同文件里其它合法用例**（旧口径是整份作废，
      一条写错就全军覆没）；跳过的条数与原因必须落到产物里，不许静默降级。
    - ``error``：**文件级**问题（读不到 / ``cases`` 缺失或为空 / 一条都没剩）。
    """
    payload, error = read_case_file(feature_dir, path)
    if error:
        return [], [], error
    raw = payload.get("cases")
    if not isinstance(raw, list) or not raw:
        return [], [], u"接口清单的 cases 缺失或为空 —— 没写用例就不起服务（review/ab-cases.json）"
    cases = []
    skipped = []
    seen = set()
    for index, item in enumerate(raw):
        problem = ""
        if not isinstance(item, dict):
            problem = u"不是 JSON 对象"
        name = _text(item.get("name")).strip() if isinstance(item, dict) else ""
        if not problem:
            if not name:
                problem = u"没写 name"
            elif name in seen:
                problem = u"用例名重复：%s" % name
        method = _text(item.get("method") or "GET").strip().upper() \
            if isinstance(item, dict) else ""
        if not problem:
            if method not in HTTP_METHODS:
                problem = u"method 不认识：%s" % method
            elif method in WRITE_METHODS and item.get("mutating") is not True \
                    and not declared_read_only(item):
                problem = (u"是写接口但未显式标 mutating:true，"
                           u"也没声明 probe:true + readOnly:true；"
                           u"版本回归测试不执行未批准的写接口。")
        path_value = _text(item.get("path")).strip() if isinstance(item, dict) else ""
        if not problem and not path_value:
            problem = u"没写 path"
        repeat = _to_int(item.get("repeat"), 3) if isinstance(item, dict) else 3
        if not problem and (repeat < 1 or repeat > 20):
            problem = u"repeat 要在 1–20 之间（当前 %s）" % repeat
        raw_expect_status = item.get("expectStatus") if isinstance(item, dict) else None
        expect_status = _to_int(raw_expect_status, 0)
        if not problem and raw_expect_status not in (None, "") \
                and _text(raw_expect_status).strip() and not expect_status:
            problem = u"expectStatus 不是合法状态码：%s" % raw_expect_status
        if not problem and expect_status and not 100 <= expect_status <= 599:
            problem = u"expectStatus 要在 100–599 之间（当前 %s）" % expect_status
        if problem:
            skipped.append({"index": index, "name": name or (u"第 %d 条" % (index + 1)),
                            "reason": problem})
            continue
        seen.add(name)
        if not path_value.startswith("/"):
            path_value = "/" + path_value
        ignore = item.get("ignoreFields")
        ignore_fields = []
        if isinstance(ignore, (list, tuple)):
            for value in ignore:
                text = _text(value).strip()
                if text and text not in ignore_fields:
                    ignore_fields.append(text)
        headers = item.get("headers")
        if not isinstance(headers, dict):
            headers = {}
        clean_headers = {}
        for key, value in headers.items():
            key_text = _text(key).strip()
            if key_text:
                clean_headers[key_text] = _text(value)
        cases.append({
            "name": name,
            "method": method,
            "path": path_value,
            "headers": clean_headers,
            "body": item.get("body"),
            "expectStatus": expect_status or None,
            "repeat": repeat,
            "mutating": item.get("mutating") is True,
            "declaredReadOnly": declared_read_only(item),
            "thresholdPct": _to_int(item.get("thresholdPct"), 0) or None,
            "ignoreFields": ignore_fields,
            # **这个接口本来就查不到数据**（确实没有业务数据的只读端点）
            # → 允许「空对空」不算假绿。**默认不豁免** —— 豁免要显式写。
            "allowEmptyResult": item.get("allowEmptyResult") is True,
        })
    if not cases:
        detail = u"；".join(u"%s（%s）" % (item["name"], item["reason"])
                          for item in skipped[:10])
        return [], skipped, (u"没有可执行的用例 —— %d 条都不合规：%s"
                             % (len(skipped), detail or u"清单里没有可用用例"))
    return cases, skipped, ""



# ── 起服务前的比较价值判断 ─────────────────────────────────────────────


_HEALTH_NAMES = ("health", "healthz", "healthcheck", "live", "livez",
                 "ready", "readyz", "readiness", "liveness", "ping")


def _path_only(path):
    return _text(path).split("?", 1)[0].split("#", 1)[0].rstrip("/") or "/"


def _is_health_path(path):
    """只认明确的健康/存活/就绪端点，不把业务 status 接口误判掉。"""
    segments = [item.lower() for item in _path_only(path).split("/") if item]
    if not segments:
        return False
    if any(item in ("health", "healthz", "healthcheck") for item in segments):
        return True
    if segments[-1] not in _HEALTH_NAMES:
        return False
    return len(segments) <= 2 or "actuator" in segments


def api_paths_match(left, right):
    """版本回归测试路径匹配：支持 Spring 风格的 ``{id}`` / ``{id:\\d+}`` 模板。"""
    left_parts = [item for item in _path_only(left).split("/") if item]
    right_parts = [item for item in _path_only(right).split("/") if item]
    if len(left_parts) != len(right_parts):
        return False
    for actual, expected in zip(left_parts, right_parts):
        if expected.startswith("{") and expected.endswith("}"):
            continue
        if actual != expected:
            return False
    return True


def comparison_value_block(cases, changed_apis=None, path_prefix=""):
    """返回「没有比较价值」的原因；空串表示可以继续。

    健康检查本身不能证明业务行为；只有影响分析**明确给出了非空接口清单**，
    且清单与所有版本回归测试用例都不相交时，才认定接口明显与本次无关。没有影响分析、
    接口清单为空或路径可能相交时都不猜，继续正常版本回归测试。``path_prefix`` 用于
    对齐 ``baseUrl`` 的 context-path 与影响分析里的完整接口路径。
    """
    cases = list(cases or [])
    if cases and all(_is_health_path(item.get("path")) for item in cases):
        return (u"版本回归测试清单只有健康检查/存活/就绪接口，没有可比较的业务行为；"
                u"请按 impact-analysis.json 的真实受影响接口补用例。")
    apis = [item for item in (changed_apis or [])
            if isinstance(item, dict) and _text(item.get("path")).strip()]
    if cases and apis:
        for case in cases:
            method = _text(case.get("method") or "GET").upper()
            for api in apis:
                api_method = _text(api.get("method") or "").upper()
                if api_method and api_method != method:
                    continue
                prefixed = _text(path_prefix).rstrip("/") + "/" + \
                    _text(case.get("path")).lstrip("/")
                if api_paths_match(case.get("path"), api.get("path")) \
                        or api_paths_match(prefixed, api.get("path")):
                    return ""
        return (u"版本回归测试清单接口与 impact-analysis.json 的受影响接口清单不相交，"
                u"没有比较价值；请核对清单或补充本次受影响业务接口。")
    return ""


# ── 响应体归一化与差异定位 ───────────────────────────────────────────────


def normalize_body(text, content_type=""):
    """响应体归一化 → ``(kind, value)``。

    - JSON：``json.loads`` + 递归排序 dict 的 key（list 顺序保留）；
    - 非 JSON：去首尾空白。

    ``kind`` 是 ``"json"`` / ``"text"``，供 :func:`diff_bodies` 决定比对口径。
    """
    raw = _text(text)
    kind = _text(content_type).lower()
    looks_json = ("json" in kind or not raw.strip().startswith("<"))
    if looks_json and raw.strip():
        try:
            value = json.loads(raw)
        except Exception:
            value = None
        if value is not None or raw.strip() in ("null", "0", "false", "true", '""'):
            return "json", _sort_value(value)
    return "text", raw.strip()


def _sort_value(value, depth=0):
    if depth > MAX_DEPTH:
        return value
    if isinstance(value, dict):
        return dict((key, _sort_value(value[key], depth + 1))
                    for key in sorted(value, key=lambda item: _text(item)))
    if isinstance(value, list):
        return [_sort_value(item, depth + 1) for item in value]
    return value


def _strip_ignored(value, ignore_fields, depth=0):
    """按**字段名递归剔除**易变字段（时间戳 / traceId / requestId）。"""
    ignored = set(ignore_fields or ())
    if not ignored or depth > MAX_DEPTH:
        return value
    if isinstance(value, dict):
        result = {}
        for key in value:
            if _text(key) in ignored:
                continue
            result[key] = _strip_ignored(value[key], ignored, depth + 1)
        return result
    if isinstance(value, list):
        return [_strip_ignored(item, ignored, depth + 1) for item in value]
    return value


def diff_bodies(old, new, ignore_fields=None, limit=MAX_DIFF_FIELDS):
    """逐字段定位响应体差异 → ``[{path, old, new}, ...]``。

    - ``old`` / ``new`` 是 :func:`normalize_body` 的返回值；
    - 只报告**最深的第一个差异路径**（如 ``data[0].name``），不把整份 body
      塞进报告；
    - 剔除 ``ignore_fields``；个数默认封顶 ``MAX_DIFF_FIELDS``，深度封顶
      ``MAX_DEPTH``；
    - 两边口径不同（一边 JSON 一边文本）也算一处差异。
    """
    old_kind, old_value = old if isinstance(old, tuple) else ("text", _text(old).strip())
    new_kind, new_value = new if isinstance(new, tuple) else ("text", _text(new).strip())
    if old_kind != new_kind:
        return [{"path": "(响应体格式)", "old": old_kind, "new": new_kind}]
    old_value = _strip_ignored(old_value, ignore_fields)
    new_value = _strip_ignored(new_value, ignore_fields)
    found = []
    _walk_diff(old_value, new_value, "", found, 0, ignore_fields,
               limit=max(1, int(limit)))
    return found[:max(1, int(limit))]


def _walk_diff(old, new, path, found, depth, ignore_fields, limit=MAX_DIFF_FIELDS):
    if len(found) >= limit or depth > MAX_DEPTH:
        return
    ignored = set(ignore_fields or ())
    if isinstance(old, dict) and isinstance(new, dict):
        keys = sorted(set(list(old.keys()) + list(new.keys())), key=lambda item: _text(item))
        for key in keys:
            if _text(key) in ignored:
                continue
            child = "%s.%s" % (path, key) if path else _text(key)
            if key not in old or key not in new:
                found.append({"path": child, "old": _preview(old.get(key, "<无此字段>")),
                              "new": _preview(new.get(key, "<无此字段>"))})
                continue
            _walk_diff(old[key], new[key], child, found, depth + 1,
                       ignore_fields, limit=limit)
        return
    if isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            found.append({"path": "%s[长度]" % (path or "(数组)"),
                          "old": len(old), "new": len(new)})
            return
        for index, (left, right) in enumerate(zip(old, new)):
            _walk_diff(left, right, "%s[%d]" % (path, index), found,
                       depth + 1, ignore_fields, limit=limit)
        return
    if old != new:
        # **只有整份响应体是文本时才写「文本不一致」**；
        # JSON 里的字符串叶子（如 name）仍按字段差异呈现。
        if not path and isinstance(old, str) and isinstance(new, str):
            found.append({"path": path or "(响应体)", "old": _preview_text(old),
                          "new": _preview_text(new), "kind": "text"})
        else:
            found.append({"path": path or "(响应体)", "old": _preview(old),
                          "new": _preview(new)})


def _preview(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True) \
        if isinstance(value, (dict, list)) else _text(value)
    if len(text) > VALUE_PREVIEW:
        return text[:VALUE_PREVIEW] + "…"
    return text


def _preview_text(value):
    """非 JSON 响应体预览（前 200 字）。"""
    text = _text(value)
    return text[:TEXT_PREVIEW] + (u"…" if len(text) > TEXT_PREVIEW else "")


# ── HTTP 探测与统计 ──────────────────────────────────────────────────────


def _resolve_case_headers(raw):
    """清单里的请求头 → 实际请求头（口径与探针共用）。

    返回 ``(headers, problems)``。解析不出来的问题走 ``problems``，
    **凭据值不进产物**。
    """
    try:
        from . import credentials
    except Exception as error:  # pragma: no cover - 导入失败才走这里
        return dict(raw or {}), [u"凭据解析模块导入失败：%s" % error]
    return credentials.resolve_headers(raw, allow_literal_credentials=True)


def probe(url, method, headers, body, timeout):
    """打一次请求 → ``{status, elapsedMs, bodyText, error}``。

    **非 2xx 也拿 body**（``HTTPError`` 里读）；超时 / 连接失败 →
    ``status=0`` 且 ``error`` 非空。用 ``time.time()`` 计时。
    """
    result = {"status": 0, "elapsedMs": 0, "bodyText": "", "error": ""}
    payload = None
    if body is not None:
        if isinstance(body, (dict, list)):
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            payload = _text(body).encode("utf-8")
    request = urllib.request.Request(url, data=payload, method=method or "GET")
    for key, value in (headers or {}).items():
        try:
            request.add_header(key, value)
        except Exception:
            continue
    if payload is not None and not request.has_header("Content-Type"):
        request.add_header("Content-Type", "application/json; charset=utf-8")
    started = time.time()
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
        try:
            raw = response.read()
            result["status"] = int(response.getcode() or 0)
            result["bodyText"] = raw.decode("utf-8", "replace")
            result["contentType"] = _text(response.headers.get("Content-Type"))
        finally:
            try:
                response.close()
            except Exception:
                pass
    except urllib.error.HTTPError as error:
        try:
            raw = error.read()
            result["bodyText"] = raw.decode("utf-8", "replace") if raw else ""
            result["contentType"] = _text(error.headers.get("Content-Type"))
        except Exception:
            pass
        finally:
            try:
                error.close()
            except Exception:
                pass
        result["status"] = int(error.code or 0)
    except Exception as error:
        result["error"] = _text(error)
    result["elapsedMs"] = int(round((time.time() - started) * 1000))
    return result


def median(values):
    """中位数（偶数取中间两数均值）。"""
    numbers = sorted(int(value) for value in (values or []))
    if not numbers:
        return 0
    middle = len(numbers) // 2
    if len(numbers) % 2:
        return numbers[middle]
    return int(round((numbers[middle - 1] + numbers[middle]) / 2.0))


def delta_pct(old_ms, new_ms):
    """相对变化（正数 = 变慢）。旧耗时为 0 时不编百分比。"""
    if not old_ms:
        return 0.0
    return round((float(new_ms) - float(old_ms)) / float(old_ms) * 100, 1)


def compare_case(case, old_base, new_base, repeat=None, timeout=30):
    """跑一个用例的新旧对比（**旧 → 新串行**，不并发打）。

    返回一条 comparison。单侧出错不拦其他用例，但会让整轮产物变成
    ``outcome=未完成``；``expectStatus`` 参与有效性判断，业务 body 差异
    本身不影响完成状态。
    """
    times = int(repeat or case.get("repeat") or 3)
    url_old = _join_url(old_base, case["path"])
    url_new = _join_url(new_base, case["path"])
    method = _text(case.get("method") or "GET").upper()
    if method in WRITE_METHODS and case.get("mutating") is not True \
            and not case.get("declaredReadOnly"):
        raise ValueError(u"版本回归测试不自动执行未显式批准 mutating:true 的写接口：%s" % case.get("name", ""))
    # **请求头在这里解析**（不是读清单时）—— 环境变量与凭据文件的内容
    # 都是「发请求那一刻」才确定的。
    #
    # 支持三种值（口径与探针共用，见 ``board_core/review/credentials.py``）：
    # - ``${VAR}`` → 环境变量；
    # - ``${FILE:/路径}`` → 文件内容（**动态签名走这条**：签名按 body 现算，
    #   算完落文件，清单里只写路径 —— 凭据不进清单也不进命令行）；
    # - 字面量 → 版本回归测试照用（签名每条用例都不一样，这是它天然的工作方式）。
    #
    # **以前这里是原样透传**，于是版本回归测试只能把真实凭据写进 ``ab-cases.json``，
    # 而探针那边又要求凭据必须写成引用 —— 同一份清单两边打架，
    # 只能人工分阶段来回改文件。
    headers, header_problems = _resolve_case_headers(case.get("headers"))
    if header_problems:
        raise ValueError(u"请求头有问题：%s" % u"；".join(header_problems))
    body = case.get("body")
    ignore = case.get("ignoreFields") or []
    expected = _to_int(case.get("expectStatus"), 0) or None
    old_status = new_status = 0
    old_error = new_error = ""
    old_ms, new_ms = [], []
    old_statuses, new_statuses = [], []
    old_body = new_body = None
    old_body_text = new_body_text = ""
    for _index in range(times):
        left = probe(url_old, method, headers, body, timeout)
        right = probe(url_new, method, headers, body, timeout)
        if not left["error"]:
            old_status = left["status"]
            if old_status > 0:
                old_statuses.append(old_status)
                old_ms.append(left["elapsedMs"])
            if old_body is None:
                old_body_text = left["bodyText"]
                old_body = normalize_body(left["bodyText"], left.get("contentType", ""))
            if left["status"] == 0:
                old_error = left["error"] or "旧侧没有拿到状态码"
        else:
            old_error = left["error"]
        if not right["error"]:
            new_status = right["status"]
            if new_status > 0:
                new_statuses.append(new_status)
                new_ms.append(right["elapsedMs"])
            if new_body is None:
                new_body_text = right["bodyText"]
                new_body = normalize_body(right["bodyText"], right.get("contentType", ""))
            if right["status"] == 0:
                new_error = right["error"] or "新侧没有拿到状态码"
        else:
            new_error = right["error"]

    all_diffs = []
    if old_body is not None and new_body is not None:
        # 多收一些用于点「还有 N 处」，正文只展示前 MAX_DIFF_FIELDS 条。
        all_diffs = diff_bodies(old_body, new_body, ignore,
                                limit=MAX_TOTAL_DIFFS)
    diff_fields = all_diffs[:MAX_DIFF_FIELDS]
    # **两侧都查不到数据时，「0 差异」没有任何验证价值** ——
    # 用例参数用了页面默认条件，条件命不中数据，新旧返回的都是空 VO，
    # 比较结果自然一致。这是**假绿**，必须点出来。
    old_state = httpresp.business_state(old_body_text)
    new_state = httpresp.business_state(new_body_text)
    both_empty = (old_state.get("hasData") is False
                  and new_state.get("hasData") is False)
    old_median = median(old_ms)
    new_median = median(new_ms)
    old_expected_ok = expected is None or (
        len(old_statuses) == times and all(status == expected for status in old_statuses))
    new_expected_ok = expected is None or (
        len(new_statuses) == times and all(status == expected for status in new_statuses))
    completed = (not old_error and not new_error and bool(old_statuses)
                 and bool(new_statuses) and old_expected_ok and new_expected_ok)
    return {
        "name": case["name"],
        "method": method,
        "path": case["path"],
        "mutating": bool(case.get("mutating")),
        "declaredReadOnly": bool(case.get("declaredReadOnly")),
        "thresholdPct": _to_int(case.get("thresholdPct"), 0) or None,
        "expectStatus": expected,
        "oldStatus": old_status,
        "newStatus": new_status,
        "oldStatuses": old_statuses,
        "newStatuses": new_statuses,
        "oldSuccessCount": len(old_statuses),
        "newSuccessCount": len(new_statuses),
        "oldExpectMatched": old_expected_ok,
        "newExpectMatched": new_expected_ok,
        "expectMatched": old_expected_ok and new_expected_ok,
        "completed": completed,
        "bodyEqual": not all_diffs and not old_error and not new_error,
        "bodyDiffFields": [item["path"] for item in diff_fields],
        "bodyDiffDetails": diff_fields,
        "bodyDiffTotal": len(all_diffs),
        # **两侧都没查到数据** —— 「0 差异」在这里是假绿，必须留痕。
        "bothEmpty": both_empty,
        "allowEmptyResult": bool(case.get("allowEmptyResult")),
        "oldBusinessState": old_state,
        "newBusinessState": new_state,
        "oldMs": old_ms,
        "newMs": new_ms,
        "oldMedianMs": old_median,
        "newMedianMs": new_median,
        "deltaPct": delta_pct(old_median, new_median),
        "oldError": old_error,
        "newError": new_error,
    }


# ── 产物组装 ─────────────────────────────────────────────────────────────


def build_payload(comparisons, baseline=None, current=None, outcome=OUTCOME_DONE,
                  reason="", threshold_pct=20, skipped=None, skipped_cases=None):
    """组装产物。

    ``diffs`` **只装有效的状态/body 业务差异**；请求错误、任一侧零成功请求或
    ``expectStatus`` 不符都会强制把 ``outcome`` 改成「未完成」，并写清原因。
    正常的业务 body 差异可以同时是 ``outcome=完成``。

    ``skipped_cases`` 是**逐条不合规而被跳过的用例**（含原因）——
    它们不执行，但必须留痕，不许静默少跑。
    """
    normalized = []
    incomplete = []
    for original in comparisons or []:
        item = dict(original or {})
        problems = _comparison_problems(item)
        item["validation"] = {"completed": not problems, "problems": problems}
        normalized.append(item)
        if problems:
            incomplete.append({"name": item.get("name", ""),
                               "reason": u"；".join(problems)})

    diffs = []
    for item in normalized:
        detail = _diff_detail(item)
        if detail:
            diffs.append({"name": item.get("name", ""),
                          "kind": detail["kind"], "detail": detail["text"]})
    old_total = sum(sum(item.get("oldMs") or []) for item in normalized)
    new_total = sum(sum(item.get("newMs") or []) for item in normalized)
    slower = []
    for item in normalized:
        # **用例可覆盖阈值**（未决事项按默认处理）：没写就用全局阈值。
        case_threshold = item.get("thresholdPct") or threshold_pct
        if float(item.get("deltaPct", 0) or 0) >= float(case_threshold):
            slower.append({"name": item.get("name", ""),
                           "oldMedianMs": item.get("oldMedianMs", 0),
                           "newMedianMs": item.get("newMedianMs", 0),
                           "deltaPct": item.get("deltaPct", 0),
                           "thresholdPct": float(case_threshold)})
    final_outcome = outcome if outcome else OUTCOME_INCOMPLETE
    final_reason = _text(reason)
    if incomplete:
        final_outcome = OUTCOME_INCOMPLETE
        summary = u"%d 条用例未获得完整有效对比：%s" % (
            len(incomplete), u"、".join(
                "%s（%s）" % (item["name"] or u"未命名", item["reason"])
                for item in incomplete[:10]))
        final_reason = (final_reason + u"；" + summary) if final_reason else summary
    payload = {
        "outcome": final_outcome,
        "reason": final_reason,
        "cases": len(normalized),
        "diffs": diffs,
        "comparisons": normalized,
        "incompleteCases": incomplete,
        "timing": {
            "oldTotalMs": old_total,
            "newTotalMs": new_total,
            "deltaPct": delta_pct(old_total, new_total),
            "slower": slower,
            "thresholdPct": float(threshold_pct),
        },
        "baseline": baseline or {},
        "current": current or {},
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if skipped:
        payload["skipped"] = list(skipped)
    if skipped_cases:
        payload["skippedCases"] = [dict(item) for item in skipped_cases]
    return payload


def _comparison_problems(item):
    """一条 comparison 的有效性问题；空列表才算拿到完整对比。"""
    problems = []
    old_error = _text(item.get("oldError")).strip()
    new_error = _text(item.get("newError")).strip()
    if old_error:
        problems.append(u"旧侧请求错误：%s" % old_error)
    if new_error:
        problems.append(u"新侧请求错误：%s" % new_error)
    old_count = item.get("oldSuccessCount")
    new_count = item.get("newSuccessCount")
    if old_count is None:
        old_count = (len(item.get("oldMs") or []) or 1) if item.get("oldStatus") else 0
    if new_count is None:
        new_count = (len(item.get("newMs") or []) or 1) if item.get("newStatus") else 0
    if int(old_count or 0) <= 0:
        problems.append(u"旧侧零成功请求")
    if int(new_count or 0) <= 0:
        problems.append(u"新侧零成功请求")
    expected = _to_int(item.get("expectStatus"), 0)
    if expected:
        old_statuses = item.get("oldStatuses")
        new_statuses = item.get("newStatuses")
        if old_statuses is None:
            old_statuses = [item.get("oldStatus", 0)] if item.get("oldStatus") else []
        if new_statuses is None:
            new_statuses = [item.get("newStatus", 0)] if item.get("newStatus") else []
        if item.get("oldExpectMatched") is False or (
                item.get("oldExpectMatched") is None
                and any(status != expected for status in old_statuses)):
            problems.append(u"旧侧状态 %s 不符合 expectStatus=%s" % (
                u"、".join(_text(status) for status in old_statuses) or u"无", expected))
        if item.get("newExpectMatched") is False or (
                item.get("newExpectMatched") is None
                and any(status != expected for status in new_statuses)):
            problems.append(u"新侧状态 %s 不符合 expectStatus=%s" % (
                u"、".join(_text(status) for status in new_statuses) or u"无", expected))
    # **两侧都查不到数据 → 「0 差异」是假绿** ——
    # 用例参数多半用了页面默认条件，条件命不中数据，新旧返回的都是空 VO。
    # 空对空的一致性**没有任何验证价值**，不能算「跑完了且一致」。
    # **确实没有业务数据的端点**可以显式豁免（``allowEmptyResult:true``）——
    # 豁免要自己写，不默认给。
    if item.get("bothEmpty") is True and item.get("allowEmptyResult") is not True:
        problems.append(
            u"新旧两侧的响应体都没有业务数据 —— 「0 差异」是假绿，"
            u"空对空的一致性没有验证价值；换用能查到数据的查询条件"
            u"（参数取自页面实测筛选项，不要用页面默认值）后重跑"
            u"（这个接口本来就查不到数据的，写 ``allowEmptyResult:true`` 显式豁免）")
    return problems


def _diff_detail(item):
    """一条 comparison → 业务差异明细（请求无效或没有差异时返回 None）。"""
    old_status = item.get("oldStatus", 0)
    new_status = item.get("newStatus", 0)
    if item.get("oldError") or item.get("newError") or not old_status or not new_status:
        return None
    expected = _to_int(item.get("expectStatus"), 0)
    if expected:
        old_statuses = item.get("oldStatuses")
        new_statuses = item.get("newStatuses")
        if old_statuses is None:
            old_statuses = [old_status] if old_status else []
        if new_statuses is None:
            new_statuses = [new_status] if new_status else []
        if item.get("expectMatched") is False \
                or item.get("oldExpectMatched") is False \
                or item.get("newExpectMatched") is False \
                or any(status != expected for status in old_statuses) \
                or any(status != expected for status in new_statuses):
            return None
    details = item.get("bodyDiffDetails") or []
    total = int(item.get("bodyDiffTotal") or len(details))
    if old_status != new_status:
        kind = "status"
        text = u"状态码不同：旧=%s 新=%s" % (old_status, new_status)
        if details:
            text += u"；" + _detail_fields(details, total)
        return {"kind": kind, "text": text}
    if details:
        kind = "text" if len(details) == 1 and details[0].get("kind") == "text" \
            else "body"
        return {"kind": kind, "text": _detail_fields(details, total)}
    return None


def _detail_fields(details, total=None):
    """差异字段 → 一行文案（超量时写明"还有 N 处"）。"""
    total = total if total is not None else len(details)
    parts = []
    for item in details[:MAX_DIFF_FIELDS]:
        if item.get("kind") == "text":
            parts.append(u"文本不一致（旧：%s；新：%s）"
                         % (item.get("old", ""), item.get("new", "")))
        else:
            parts.append(u"字段 %s 不同：旧=%s 新=%s"
                         % (item.get("path", "?"), _preview(item.get("old")),
                            _preview(item.get("new"))))
    text = u"；".join(parts)
    if total > len(details):
        text += u"；还有 %d 处差异" % (total - len(details))
    return text


def write_payload(feature_dir, payload):
    """原子写产物（临时文件 + ``os.replace``），与登记表同风格。"""
    target = evidence_path(feature_dir)
    directory = os.path.dirname(target)
    if directory and not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except Exception:
            return False
    temporary = target + ".tmp"
    try:
        handle = io.open(temporary, "w", encoding="utf-8")
        try:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        finally:
            handle.close()
        if hasattr(os, "replace"):
            os.replace(temporary, target)
        else:
            if os.path.exists(target):
                os.remove(target)
            os.rename(temporary, target)
        return True
    except Exception:
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
        except Exception:
            pass
        return False


# ── 工作区配置改动 ──────────────────────────────────────────────────────

#: 会改变运行行为的配置文件扩展名（白名单、签名、代理、数据源都在这些文件里）。
CONFIG_EXTENSIONS = (".yml", ".yaml", ".properties", ".conf", ".ini")


def is_config_file(path):
    """是不是配置文件 —— 只看文件名，**不按目录猜**。"""
    name = os.path.basename(_text(path).replace("\\", "/")).lower()
    if not name:
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    base, extension = os.path.splitext(name)
    if extension not in CONFIG_EXTENSIONS:
        return False
    return (base.startswith("application") or base.startswith("bootstrap")
            or "config" in base)


def uncommitted_config_changes(repo):
    """工作区里**未提交**的配置文件改动 → ``[{"file", "status"}]``。

    版本回归测试的基线是 ``git worktree add --detach HEAD``，**看不到未提交改动**。
    配置里加了白名单却还没提交时，旧实例按旧配置启动、新实例按新配置启动 ——
    401 或数据差异会被误判成代码问题。这里只**报事实**，不改基线语义
    （新旧只差代码）。
    """
    repo = os.path.abspath(repo or "")
    if not repo or not os.path.isdir(repo):
        return []
    try:
        process = subprocess.Popen(
            ["git", "-C", repo, "status", "--porcelain", "-z",
             "--untracked-files=all"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        output, _error = process.communicate(timeout=60)
    except Exception:
        try:
            from .cmdutil import kill_tree
            kill_tree(process)
        except Exception:
            pass
        return []
    if process.returncode != 0:
        return []
    tokens = output.decode("utf-8", "replace").split("\0")
    changes = []
    seen = set()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if len(token) < 4:
            continue
        status = token[:2]
        path = token[3:].replace("\\", "/")
        if status[:1] in ("R", "C") and index < len(tokens):
            index += 1  # 重命名 / 复制后面还跟着原路径
        if "D" in status:
            continue  # 删掉的文件不会进基线，也不影响运行配置
        if not is_config_file(path) or path in seen:
            continue
        seen.add(path)
        changes.append({"file": path, "status": status.strip()})
    return changes


# ── worktree 生命周期 ────────────────────────────────────────────────────


def default_worktree_dest(repo, feature):
    """默认 worktree 落点 —— **必须在 git 根之外**，否则污染 git status。"""
    git_root = os.path.abspath(repo)
    code, output, _error = _run_git(git_root, ["rev-parse", "--show-toplevel"])
    if code == 0 and output.strip():
        git_root = os.path.abspath(output.strip())
    parent = os.path.dirname(git_root)
    safe = re.sub(r"[^0-9A-Za-z_.-]+", "-", _text(feature) or "ab")[:60]
    return os.path.join(parent, ".autobiz-ab-" + (safe or "ab"))


def _run_git(repo, args, timeout=60):
    command = ["git", "-C", repo] + list(args)
    process = subprocess.Popen(command, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
    try:
        out, err = process.communicate(timeout=timeout)
    except Exception:
        try:
            from .cmdutil import kill_tree
            kill_tree(process)
        except Exception:
            pass
        return 1, "", "git 超时（%ss）：%s" % (timeout, " ".join(args))
    return (process.returncode or 0,
            out.decode("utf-8", "replace").strip(),
            err.decode("utf-8", "replace").strip())


def create_worktree(repo, base_ref, dest):
    """建基线 worktree → ``{ref, commit, worktree}`` 或抛 ``RuntimeError``。

    ``dest`` 必须在 repo 之外；已存在且是登记过的 worktree 时先清理再重建
    （连跑两次不能因为「worktree 已存在」失败）。
    """
    repo = os.path.abspath(repo or "")
    dest = os.path.abspath(dest or "")
    if not os.path.isdir(repo):
        raise RuntimeError(u"后端仓库不存在：%s" % repo)
    if dest == repo or dest.startswith(repo + os.sep):
        raise RuntimeError(
            u"基线 worktree 必须在仓库之外（放 repo 内会污染 git status）：%s" % dest)
    code, _out, err = _run_git(repo, ["rev-parse", "--short", base_ref or "HEAD"])
    if code != 0:
        raise RuntimeError(u"认不出基线引用 %s：%s" % (base_ref, err))
    commit = _out
    if os.path.exists(dest) and dest in _worktree_paths(repo):
        remove_worktree(repo, dest)
    # **先把同级残留扫掉** —— 上一轮崩在 checkout 中途留下的目录既不在
    # git 登记里、也不在这次的落点上，不扫就会每轮撞同一堵墙。
    _sweep_stale_worktrees(os.path.dirname(dest), repo, keep=dest)
    # `git worktree remove` 在 Windows 上会留下**空目录**（有些环境还禁止删
    # 目录）—— 连跑第二轮要能幂等：空目录清不掉就换后缀，绝不为「目录已存在」
    # 把整轮打掉；非空目录一律拒绝覆盖。
    dest = _reusable_dest(dest, repo)
    code, _out, err = _run_git(repo, ["worktree", "add", "--detach", dest,
                                     base_ref or "HEAD"])
    if code != 0:
        # **不留半成品 worktree** —— 建失败也要清掉登记与空壳目录。
        _run_git(repo, ["worktree", "prune"])
        if os.path.isdir(dest) and not os.listdir(dest):
            try:
                os.rmdir(dest)
            except Exception:
                pass
        raise RuntimeError(u"git worktree add 失败：%s" % (err or _out))
    return {"ref": base_ref or "HEAD", "commit": commit, "worktree": dest}


def _reusable_dest(dest, repo=None):
    """清掉残留目录；清不掉就换后缀，返回可用于 worktree add 的路径。

    **三种残留要分开处理**：

    1. **空目录** —— 上一次 ``git worktree remove`` 留下的空壳，删掉复用；
    2. **已登记的 worktree** —— 由 :func:`create_worktree` 先 remove 掉；
    3. **未登记但非空的残留** —— 上一轮版本回归测试 **崩溃/被强杀**留下的：
       git 登记已经被 prune，目录里还留着 checkout 出来的源码。
       **这一种以前直接抛错把整轮打掉**（「worktree 落点已存在但不是空目录，
       拒绝覆盖」），用户只能手工 ``git worktree prune`` + ``rm -rf``。
       现在只对**插件自己起的那个落点**（名字以 ``.autobiz-ab-`` 开头）
       且**认得出是 git worktree**（里面有 ``.git`` 文件）时才自动清理 ——
       认不出来就照旧拒绝覆盖，绝不删用户自己的目录。
    """
    if not os.path.exists(dest):
        return dest
    if not (os.path.isdir(dest) and not os.listdir(dest)):
        if _clear_stale_worktree(dest, repo):
            return dest
        raise RuntimeError(
            u"worktree 落点已存在但不是空目录，拒绝覆盖：%s" % dest)
    try:
        os.rmdir(dest)
        return dest
    except Exception:
        for suffix in range(2, 21):
            candidate = "%s-%d" % (dest, suffix)
            if not os.path.exists(candidate):
                return candidate
    raise RuntimeError(u"worktree 落点全被占：%s" % dest)


def _looks_like_checkout(path):
    """这个目录像不像一份 checkout 出来的源码（用来认残留 worktree）。

    **认不出来就不删** —— 宁可让上层拒绝覆盖，也不能删掉用户自己的目录。
    """
    markers = ("pom.xml", "build.gradle", "package.json", "src", "go.mod",
               "Cargo.toml", "pyproject.toml", "requirements.txt")
    try:
        entries = os.listdir(path)
    except OSError:
        return False
    for name in entries:
        if name in markers:
            return True
    return False


def _force_rmtree(path, attempts=3):
    """删目录 —— 遇到只读文件 / 长路径就放开权限再删，必要时重试。

    ``shutil.rmtree(ignore_errors=True)`` 遇到只读文件会**静默留下半个目录**，
    下一轮又撞「落点已存在但不是空目录」（实测踩过：连撞三次）。
    """
    import shutil
    import stat

    def _on_error(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        except Exception:
            return
        try:
            func(target)
        except Exception:
            pass

    for _index in range(max(1, attempts)):
        if not os.path.exists(path):
            return True
        try:
            shutil.rmtree(path, onerror=_on_error)
        except Exception:
            pass
        if not os.path.exists(path):
            return True
    return not os.path.exists(path)


def _clear_stale_worktree(dest, repo=None):
    """清掉「未登记但非空」的版本回归测试残留 worktree → 是否清掉了。

    **只清插件自己的落点**：目录名必须以 ``.autobiz-ab-`` 开头。

    认「是残留」的依据放宽了（实测踩过：``.git`` 文件被删掉之后，
    旧逻辑认不出来 → 抛「worktree 落点已存在但不是空目录，拒绝覆盖」，
    用户只能手工 ``rm -rf``，连续三轮都撞）：

    - 有 ``.git`` 文件（是 worktree 标记）→ 是；
    - 有 ``.git`` 目录（是一份完整 clone）→ 是；
    - 没有 ``.git``，但目录里像一份 checkout 出来的源码 → 是。

    **git 登记里还在的一律不删** —— 那是活着的 worktree。
    """
    name = os.path.basename(os.path.normpath(dest))
    if not name.startswith(".autobiz-ab-"):
        return False
    marker = os.path.join(dest, ".git")
    is_worktree_file = False
    if os.path.isfile(marker):
        try:
            with io.open(marker, "r", encoding="utf-8", errors="replace") as handle:
                content = handle.read()
        except Exception:
            content = ""
        is_worktree_file = "gitdir:" in content
    looks_like = os.path.isdir(marker) or is_worktree_file or _looks_like_checkout(dest)
    if not looks_like:
        # **认不出来就不删** —— 可能只是同名目录。
        return False
    # 先让 git 自己清掉失效登记，再删目录。
    if repo:
        _run_git(repo, ["worktree", "prune"])
    # **登记还在**说明它是活着的 worktree，不能删。
    if repo and os.path.abspath(dest) in _worktree_paths(repo):
        return False
    _force_rmtree(dest)
    return not os.path.exists(dest)


def _sweep_stale_worktrees(parent_dir, repo=None, keep=""):
    """扫掉同级目录里的 ``.autobiz-ab-*`` 残留（**只清插件自己的前缀**）。

    实测踩过：上一轮崩在 checkout 中途，留下的目录既不在 git 登记里，
    也不在当前这次的落点路径上 —— 于是每一轮都在别的落点上撞同一堵墙。
    这里在建 worktree 之前**先扫一遍同级残留**。
    """
    removed = []
    try:
        entries = sorted(os.listdir(parent_dir))
    except OSError:
        return removed
    for name in entries:
        if not name.startswith(".autobiz-ab-"):
            continue
        path = os.path.join(parent_dir, name)
        if keep and os.path.abspath(path) == os.path.abspath(keep):
            continue
        if not os.path.isdir(path):
            continue
        if _clear_stale_worktree(path, repo):
            removed.append(path)
    return removed


def _worktree_paths(repo):
    code, out, _err = _run_git(repo, ["worktree", "list", "--porcelain"])
    if code != 0:
        return []
    paths = []
    for line in out.splitlines():
        if line.startswith("worktree "):
            paths.append(os.path.abspath(line[len("worktree "):].strip()))
    return paths


def remove_worktree(repo, dest):
    """清理 worktree；失败再 ``git worktree prune``。返回是否清掉。"""
    if not repo or not dest or not os.path.exists(dest):
        return True
    code, _out, _err = _run_git(repo, ["worktree", "remove", "--force", dest])
    if code != 0:
        _run_git(repo, ["worktree", "prune"])
    # **不在这里删空目录壳** —— git 已注销登记；空壳由下次 create_worktree
    # 幂等处理（清不掉就换后缀）。这里硬删会触发平台的删除保护噪音。
    return dest not in _worktree_paths(repo)


def free_port(exclude=()):
    """让系统分配一个空闲端口（``bind(0)`` 探测）。"""
    used = set(exclude or ())
    for _attempt in range(20):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        finally:
            sock.close()
        if port not in used:
            return port
    raise RuntimeError(u"分配不到空闲端口")


# **Java 项目的版本回归测试端口区间** —— 服务只认 8080~8099，端口落在区间外就起不来。
JAVA_PORT_RANGE = (8080, 8099)


def free_port_in_range(low=None, high=None, exclude=()):
    """在指定区间里挑一个空闲端口 —— 逐个 ``bind`` 探测。

    区间内没有空闲端口就抛 ``RuntimeError``，**不越界借用**。
    """
    if low is None or high is None:
        low, high = JAVA_PORT_RANGE
    low, high = int(low), int(high)
    used = set(exclude or ())
    for port in range(low, high + 1):
        if port in used:
            continue
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
        except Exception:
            continue
        finally:
            sock.close()
        return port
    raise RuntimeError(u"%d~%d 之间没有空闲端口" % (low, high))


def in_port_range(port, low=None, high=None):
    """端口是否落在区间内。"""
    if low is None or high is None:
        low, high = JAVA_PORT_RANGE
    try:
        value = int(port)
    except Exception:
        return False
    return int(low) <= value <= int(high)


# ── 小工具 ───────────────────────────────────────────────────────────────


def _text(value):
    if value is None:
        return ""
    if isinstance(value, STRING_TYPES):
        return value
    return str(value)


def _to_int(value, default=0):
    try:
        return int(value)
    except Exception:
        try:
            return int(float(value))
        except Exception:
            return default


def _join_url(base, path):
    return _text(base).rstrip("/") + "/" + _text(path).lstrip("/")
