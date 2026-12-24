#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""archguard 架构检测 —— 服务端口径的远端调用层。

**判定不写在插件里**。CAR1001/1002/1003/1004/1005/1006/2003/4001 这 8 条
在 `LA64.05_archguard` 里是 ArchUnit 的**字节码切片与组件度量**规则
（`SlicesRuleDefinition` / `JavaClasses` / archunit 1.4.1），依赖编译产物
（`target/classes`）与发布单元元数据；用 Python 正则或 AST 复刻不出来 ——
硬写只会得到「看着跑了、判定不准」的假绿，比不查更糟。

所以这里是**契约层**：把 archguard 的检测入口接成插件能调用的一个函数，
插件侧（`rules/hook_archguard_coupling.py`）只做两件事 ——
把参数喂进来、把命中翻译成插件的问题格式。**口径以 archguard 为准。**

## 参数从哪来

| 参数 | 来源 | 缺了怎么办 |
|---|---|---|
| `deployUnit` | 各节点总结的 `deployUnit`（`run_review.py` 已解析，见 `review/archguard-context.json`）；`test-context.json` 里的 `deployUnit` 也收；环境变量 `ARCHGUARD_DEPLOY_UNIT` 兜底 | 判 `missing`,**不扫** |
| `files` | 本次改动的 Java 文件（检视侧同一套 `collect_files`） | 没有 Java 改动 → 规则本次不适用 |

环境变量（都可覆盖，但默认值与插件其它地方同一口径）：

- `ARCHGUARD_CHECK_URL` —— 检测入口，默认 ``https://archguardservice.paas.cmbchina.cn/arch-ai/check``；
- `ARCHGUARD_TOKEN`   —— 鉴权令牌（服务端要求时）；
- `ARCHGUARD_TIMEOUT` —— 超时秒数，默认 120。

## 返回形状

``check(deploy_unit, files, ...)`` → 一个字典，**永远不抛异常**：

.. code-block:: python

    {
      "ok": True,                      # 远端真的返回并解析成功
      "reason": "checked",             # 失败时是 missing / unreachable / bad-response
      "passed": False,
      "failures": [{"errorCode", "errorMsg", "fileName", "className",
                    "line", "severity", "errorName", "errorExplain"}],
      "counts": {"blocking": 1, "advisory": 2},
      "blockedNote": "",               # 没查成时给人看的一句话
    }

**失败必须能被上层看见** —— `ok=False` 时规则状态是 `error`，不是 `pass`。
插件别的规则包已经吃过「失败被吞成绿灯」的亏（见 `hookbridge` 顶部说明），
这一条不能重犯。

只用标准库，**要求 Python 3.7+**。
"""

import json
import os
import uuid
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "https://archguardservice.paas.cmbchina.cn/arch-ai/check"
DEFAULT_TIMEOUT = 120

#: 单次上传的硬上限（字节）—— 服务端 multipart 配的是 2048MB，
#: 这里留出余量取 1GB，**超了要自己报错**，不能让网关返回 413 后
#: 被上层误判成「连不上 archguard」。
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024

#: multipart 的 part 名 —— 与服务端 @RequestPart 的名字一一对应，改名必须两边一起改。
PART_META = "meta"
PART_CURRENT = "current"
PART_BASELINE = "baseline"

#: 本规则包认的 7 条 CAR 规则 —— **顺序即报告里的展示顺序**。
#: 规则名与等级（`ArchErrorList.errorLevel`：1 阻断 / 其它 建议）以服务端为准，
#: 这里只是插件侧的兜底映射（服务端没给名字 / 查不到规则表时用）。
#:
#: **不含 CAR2003** —— 服务端 `ArchCodeEnum` 里它是注释状态、`TypeEncapsulationCheck`
#: 也没有启用，属于主动停用的规则。这里不下发它，免得报告里出现一条永远为空的检查项。
RULE_NAMES = {
    "CAR1001": "类间循环依赖",
    "CAR1002": "类的出度超标",
    "CAR1003": "继承深度超标",
    "CAR1004": "组件的入度超标",
    "CAR1005": "组件的出度超标",
    "CAR1006": "枢纽方法",
    "CAR4001": "公有类过多",
}

#: 兜底等级 —— 服务端给了 `errorLevel` 就用服务端的。
BLOCKING_CODES = frozenset(["CAR1001", "CAR4001"])

SUPPORTED_CODES = tuple(RULE_NAMES.keys())


# ── 小工具 ───────────────────────────────────────────────────────────────


def _text(value):
    return "" if value is None else str(value).strip()


def _join(*values):
    """把若干候选值拼成一段（兼容服务端返回 ``["A", "B"]`` 的数组形态）。"""
    parts = []
    for value in values:
        if isinstance(value, (list, tuple)):
            parts.extend(_text(item) for item in value if _text(item))
        else:
            text = _text(value)
            if text:
                parts.append(text)
    return " ".join(parts)


def _first(*values):
    for value in values:
        text = _text(value)
        if text:
            return text
    return ""


def _timeout():
    text = _text(os.environ.get("ARCHGUARD_TIMEOUT"))
    if not text:
        return DEFAULT_TIMEOUT
    try:
        number = int(float(text))
    except ValueError:
        return DEFAULT_TIMEOUT
    return number if number > 0 else DEFAULT_TIMEOUT


def _severity(error_level, code):
    """`errorLevel` → 插件严重级；服务端没给就按兜底表推。"""
    try:
        level = int(error_level)
    except (TypeError, ValueError):
        level = None
    if level == 1:
        return "high"
    if level == 2:
        return "medium"
    if level is not None:
        return "low"
    return "high" if code in BLOCKING_CODES else "medium"


def failure(code, reason, note=""):
    """失败结果 —— **形状与成功一致**，上层不用分支。"""
    return {
        "ok": False,
        "reason": reason,
        "passed": False,
        "failures": [],
        "counts": {"blocking": 0, "advisory": 0},
        "baselineCompared": False,
        "baselineTotal": 0,
        "blockedNote": note or "archguard 检测未完成（%s）" % reason,
    }


# ── 编译上下文（发布单元 + 编译目录） ────────────────────────────────────


def context_path():
    """上下文文件的绝对路径（`run_review.py` 写、规则包读）。

    **环境变量有两个名字** —— 看板注入的是 ``AUTOBIZ_EXECUTION_FEATURE_DIR``，
    早先只认 ``FEATURE_DIR``，于是上下文**根本找不到**（读出来是空字典），
    后面「编译目录不存在：（未提供）」就是这么来的。两个都认，谁有算谁。
    """
    env = _text(os.environ.get("ARCHGUARD_CONTEXT_PATH"))
    if env:
        return env
    base = _text(os.environ.get("AUTOBIZ_EXECUTION_FEATURE_DIR")
                 or os.environ.get("FEATURE_DIR"))
    if not base:
        return ""
    return os.path.join(base, "review", "archguard-context.json")


def load_context():
    """读编译上下文，**读不到就是空字典**（不猜）。"""
    target = context_path()
    if not target or not os.path.exists(target):
        return {}
    try:
        with open(target, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (IOError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def resolve_deploy_unit(context=None):
    """发布单元编码 —— 上下文 → 环境变量，**都没有就返回空串**。

    **绝不编默认值**：编一个不存在的发布单元去查，archguard 会按另一个
    服务的元数据判，结论对不上这次改动。查不到就报 `missing`，让上层写缺口。
    """
    data = context if isinstance(context, dict) else load_context()
    return _first(data.get("deployUnit"), data.get("deploy_unit"),
                  os.environ.get("ARCHGUARD_DEPLOY_UNIT"))


def resolve_compile_dir(context=None):
    """编译产物目录（含 `BOOT-INF/classes` 的打包目录，或 `target/classes`）。"""
    data = context if isinstance(context, dict) else load_context()
    return _first(data.get("compileDir"), data.get("compile_dir"),
                  os.environ.get("ARCHGUARD_COMPILE_DIR"))


def resolve_repo_root(context=None):
    """被检视仓库的根目录 —— 上下文 → 环境变量 → 空串。

    **上下文里的 ``repoRoot`` 优先** —— 规则包以前只认
    ``ARCHGUARD_REPO_ROOT``（全插件没有一处设置它）与 ``os.getcwd()``，
    实际取到的永远是宿主 shell 的当前目录，于是基线 worktree 位置、
    兜底文件清单全都跑偏。
    """
    data = context if isinstance(context, dict) else load_context()
    return _first(data.get("repoRoot"), data.get("repo_root"),
                  os.environ.get("ARCHGUARD_REPO_ROOT"))


def resolve_endpoint(context=None):
    """检测入口地址。"""
    data = context if isinstance(context, dict) else load_context()
    return _first(os.environ.get("ARCHGUARD_CHECK_URL"),
                  data.get("checkUrl"), data.get("check_url"), DEFAULT_URL)


# ── 打包编译产物 ─────────────────────────────────────────────────────────


def pack_compile_dir(compile_dir):
    """把编译目录打成内存里的 zip，返回 ``(bytes, 错误说明)``。

    **只收 .class / .xml / .properties** —— 其余资源（jar、字体、图片、
    dll/so、ttf）既不影响字节码分析，又会让包大到传不动。这与 archguard
    自己那边打包命令里的排除清单同一口径。

    编译目录不存在 / 没有 class 文件时返回 ``(None, 原因)`` —— 上层把它
    判成 `missing`，而不是"查过了没问题"。
    """
    import io
    import zipfile

    root = _text(compile_dir)
    if not root or not os.path.isdir(root):
        return None, "编译目录不存在：%s" % (root or "（未提供）")
    keep = (".class", ".xml", ".properties")
    total = 0
    buffer = io.BytesIO()
    try:
        archive = zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED)
        try:
            for current, _dirs, files in os.walk(root):
                for name in files:
                    if not name.lower().endswith(keep):
                        continue
                    full = os.path.join(current, name)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    try:
                        archive.write(full, rel)
                    except (IOError, OSError):
                        continue
                    total += 1
        finally:
            archive.close()
    except Exception as error:  # 打包失败不该抛给规则层
        return None, "编译目录打包失败：%s" % error
    if total == 0:
        return None, "编译目录里没有 .class 文件（%s）" % root
    return buffer.getvalue(), ""


# ── 远端调用 ─────────────────────────────────────────────────────────────


def _normalize(raw):
    """远端结果归一成插件形状。

    认三种返回：``{"data": {...}}`` / ``{"failures": [...]}`` / 直接是数组。
    **每条命中都要带 `errorCode`** —— 认不出编码的条目直接丢弃，
    不塞进任何一条规则（塞错规则比不报更容易误导）。
    """
    payload = raw
    # **服务端明确说没查成** —— `{"ok": false, "message": "..."}`。
    # 这是检测未完成，不是「0 个问题」，必须原样把原因带回去。
    ok_flag = True
    server_message = ""
    if isinstance(payload, dict):
        ok_flag = payload.get("ok")
        ok_flag = True if ok_flag is None else bool(ok_flag)
        server_message = _join(payload.get("message"), payload.get("msg"))
        # 命中清单直接在顶层（ArchCheckResultVO.failures）；
        # ``data`` 是另一种包装，两种都要认。
        if "failures" in payload or "queue" in payload:
            payload = payload.get("failures") or payload.get("queue") or []
        else:
            payload = payload.get("data")
            if isinstance(payload, dict):
                payload = payload.get("failures") or payload.get("queue") or payload
    if isinstance(payload, dict):
        payload = list(payload.values())
    if not isinstance(payload, list):
        payload = []

    failures = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        code = _first(item.get("errorCode"), item.get("error_code"),
                      item.get("code")).upper()
        if code not in RULE_NAMES:
            continue
        failures.append({
            "errorCode": code,
            "errorMsg": _join(item.get("errorMsg"), item.get("error_msg"),
                              item.get("message")),
            "fileName": _first(item.get("fileName"), item.get("file_name"),
                               item.get("path")).replace("\\", "/"),
            "className": _first(item.get("className"), item.get("class_name")),
            "line": item.get("line") or item.get("lineNumber") or None,
            "severity": _severity(item.get("errorLevel"), code),
            "errorName": _join(item.get("errorName"), item.get("error_name")),
            "errorExplain": _join(item.get("errorExplain"),
                                  item.get("error_explain")),
        })

    if not ok_flag:
        result = failure("server-error",
                         server_message or "archguard 报告检测未完成")
        result["failures"] = failures
        return result

    counts = {"blocking": 0, "advisory": 0}
    for item in failures:
        key = "blocking" if item["severity"] == "high" else "advisory"
        counts[key] += 1
    return failures, counts


def _size(count):
    """字节数 → 人看的单位（KB / MB）—— 小文件也该显示得出来。"""
    value = float(count or 0)
    if value >= 1048576.0:
        return "%.1f MB" % (value / 1048576.0)
    if value >= 1024.0:
        return "%.1f KB" % (value / 1024.0)
    return "%d B" % int(value)


def _multipart(meta, current_zip, baseline_zip=None):
    """拼 multipart/form-data 请求体 → ``(bytes, Content-Type)``。

    **为什么不用 base64**：base64 让体积膨胀 33%、收发两端峰值内存翻倍
    （编码前一份、编码后一份），而这里一次要传两份产物（当前 + 基线）。
    文件原件上传还能让服务端边收边写盘。

    三个 part 与服务端的 ``@RequestPart`` 一一对应：

    - ``meta``     —— JSON 元数据（deployUnit / files / errorCodes）；
    - ``current``  —— 当前编译产物 zip；
    - ``baseline`` —— 基线产物 zip（可选）。

    只用标准库，手写 boundary —— ``urllib`` 没有 multipart 编码器。
    """
    boundary = "----archguard" + uuid.uuid4().hex
    mark = ("--" + boundary).encode("ascii")
    chunks = []

    chunks.append(mark + b"\r\n")
    chunks.append(
        ('Content-Disposition: form-data; name="%s"\r\n' % PART_META).encode("utf-8"))
    chunks.append(b"Content-Type: application/json; charset=UTF-8\r\n\r\n")
    chunks.append(json.dumps(meta, ensure_ascii=False).encode("utf-8"))
    chunks.append(b"\r\n")

    for name, blob in ((PART_CURRENT, current_zip), (PART_BASELINE, baseline_zip)):
        if not blob:
            continue
        chunks.append(mark + b"\r\n")
        chunks.append(
            ('Content-Disposition: form-data; name="%s"; filename="%s.zip"\r\n'
             % (name, name)).encode("utf-8"))
        chunks.append(b"Content-Type: application/zip\r\n\r\n")
        chunks.append(blob)
        chunks.append(b"\r\n")

    chunks.append(mark + b"--\r\n")
    return b"".join(chunks), "multipart/form-data; boundary=" + boundary


def check(deploy_unit, files, compile_dir="", endpoint="", token="",
          baseline_zip=None, baseline_note="", artifact=None):
    """跑一次 archguard 增量检测，**永远返回字典、永不抛异常**。

    ``files`` 是本次改动的 Java 文件（仓库相对路径）；为空时不发起调用
    （没有 Java 改动，这 7 条规则本次不适用）。

    ``baseline_zip`` 是**基线产物的 zip 字节**（HEAD 的编译产物）。给了它，
    服务端会跑两遍求 archKey 差集，只返回「本次变坏的」：

    - 改了 A 让 B 依赖超标 → **B 也会被报出来**（文件级过滤会漏）；
    - A 只动了空行但早有循环依赖 → **不报**（文件级过滤会误报）。

    拿不到基线时传 ``None``，服务端退回文件级过滤；结果里的
    ``baselineCompared=False`` 会让上层知道「可能含历史问题」。
    ``baseline_note`` 写清为什么没有基线（进证据，不进结果）。

    ``artifact`` 是**已打包好的当前产物 zip 字节**。调用方在主线程里先打包
    （可与基线构建并行），避免这里重复打包一遍。
    """
    unit = _text(deploy_unit)
    if not unit:
        return failure(
            "missing",
            "本项目没有发布单元编码（deployUnit）—— archguard 按发布单元的"
            "编译上下文判定这 7 条规则，没有就查不了")

    java_files = [str(item).replace("\\", "/")
                  for item in (files or []) if _text(item)]
    if not java_files:
        return failure("no-java", "本次改动没有 Java 文件，无需做架构依赖检测")

    if artifact is None:
        artifact, pack_error = pack_compile_dir(compile_dir)
        if pack_error:
            return failure("missing", pack_error)

    url = _text(endpoint) or DEFAULT_URL
    meta = {
        "deployUnit": unit,
        "files": java_files,
        "errorCodes": list(SUPPORTED_CODES),
    }
    if _text(baseline_note):
        meta["baselineNote"] = _text(baseline_note)

    # **原件上传，不做 base64** —— base64 会让体积膨胀 33%、峰值内存翻倍，
    # 而这里一次要传两份产物（当前 + 基线），更经不起这个开销。
    total = len(artifact) + len(baseline_zip or b"")
    if total > MAX_UPLOAD_BYTES:
        detail = "当前产物 %s" % _size(len(artifact))
        if baseline_zip:
            detail += "，基线产物 %s" % _size(len(baseline_zip))
        return failure(
            "too-large",
            "编译产物过大（合计 %s，上限 %s）—— %s。"
            "请确认 compileDir 指向 target/classes 而不是整个 target 目录。"
            % (_size(total), _size(MAX_UPLOAD_BYTES), detail))

    payload, content_type = _multipart(meta, artifact, baseline_zip)
    headers = {"Content-Type": content_type, "Accept": "application/json"}
    auth = _text(token) or _text(os.environ.get("ARCHGUARD_TOKEN"))
    if auth:
        headers["Authorization"] = "Bearer " + auth

    request = urllib.request.Request(
        url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            text = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return failure("bad-response",
                       "archguard 返回 HTTP %s（%s）" % (error.code, url))
    except urllib.error.URLError as error:
        return failure("unreachable",
                       "连不上 archguard（%s）：%s" % (url, error.reason))
    except Exception as error:
        return failure("unreachable", "调用 archguard 失败（%s）：%s" % (url, error))

    try:
        raw = json.loads(text) if text.strip() else {}
    except ValueError:
        return failure("bad-response", "archguard 返回的不是合法 JSON")

    normalized = _normalize(raw)
    if isinstance(normalized, dict):
        # 服务端说没查成（ok=false）—— 原样带回，不能当成「0 个问题」。
        return normalized
    failures, counts = normalized
    # **是否真的做了基线对比** —— 上层据此在报告里区分
    # 「本次引入」与「可能含历史问题」。服务端没给就当没做。
    compared = bool(raw.get("baselineCompared")) if isinstance(raw, dict) else False
    return {
        "ok": True,
        "reason": "checked",
        "passed": bool(raw.get("passed")) if isinstance(raw, dict) else False,
        "failures": failures,
        "counts": counts,
        "baselineCompared": compared,
        "baselineTotal": (raw.get("baselineTotal") or 0) if isinstance(raw, dict) else 0,
        "blockedNote": "",
    }
