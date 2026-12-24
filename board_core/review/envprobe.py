# -*- coding: utf-8 -*-
"""**环境资源只读探测** —— 把「资源建好了没有」变成脚本能判的事实。

**为什么要有它**：环境资源（DDL / ES 索引 / Kafka topic…）应用账号建不了，
只能走流水线。以前这件事全靠 agent 手工查、手工写 ``env-probe.json`` ——
抄错一行状态，报告就把「没建好」说成「已就绪」。这里把探测**确定性地跑一遍**：
读清单里的 ``probe`` 定义 → 执行只读检查 → 落 ``review/evidence/env-probe.json``。

**清单里写什么**：``envResources`` 每条可以带一个 ``probe`` 字段（机器可读）::

    {
      "type": "ddl",
      "name": "t_staff_export 表",
      "howToCreate": "手工跑 DB 流水线（应用账号无 DDL 权限）",
      "check": "查 information_schema.tables 确认表存在（只读）",
      "probe": {
        "kind": "cmd",
        "cmd": ["mysql", "-h", "db", "-uroot", "-N", "-e",
                "select count(*) from information_schema.tables where table_name='t_staff_export'"],
        "expect": "contains",
        "value": "1"
      }
    }

两种探测方式：

- ``cmd`` —— 执行一条**只读**命令（不经过 shell），按 ``expect`` 判就绪；
- ``http`` —— 发一个 HTTP 请求（ES 索引探测就是 ``HEAD /<index>``）。

**密码走环境变量，不走命令行** —— 命令行会进进程列表，
``test-targets.json`` 会落盘::

    "probe": {
      "kind": "cmd",
      "cmd": ["mysql", "-h", "db", "-uroot", "-N", "-e", "select 1"],
      "env": {"MYSQL_PWD": "BEE_ENC_COMMON_xxx"},
      "expect": "exit0"
    }

``env`` 的值如果以 ``BEE_ENC_COMMON_`` 开头（配置里加密过的那些），
插件**自动解密**再放进子进程环境 —— 清单里**只写密文**。
命令行里直接写密文或明文密码，插件会**点名并拒绝执行**。

``expect`` 的取值：``contains``（输出含某段，默认）/ ``notContains`` /
``equals`` / ``exit0``（退出码为 0）。

**没写 ``probe`` 的资源不会被"猜"成已就绪** —— 它压根没法自动探测，
脚本会跳过并点名，状态仍是「未探测」（仍按未就绪算）。

**只读是硬要求** —— 探测命令会写进日志；探测只允许查，不能建。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re
import time

from . import cmdutil
from . import probe as review_probe

STRING_TYPES = (str,)

# 默认超时 —— 探测命令不该跑成构建。
DEFAULT_TIMEOUT = cmdutil.DEFAULT_TIMEOUT
# 输出留尾巴的长度 —— 报告里只需要知道「查到了没有」。
TAIL_LIMIT = cmdutil.TAIL_LIMIT


def _text(value):
    return cmdutil.to_text(value)


def _now():
    """当前时间戳（``2026-11-19T10:20:00``）—— 本地时间，不带时区尾巴。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _tail(text, limit=TAIL_LIMIT):
    return review_probe.redact_sensitive_text(cmdutil.tail(text, limit), limit)


def split_command(command):
    """把命令字符串拆成 argv —— **不经过 shell**。"""
    return cmdutil.split_command(command)


def _run_argv(argv, cwd="", timeout=DEFAULT_TIMEOUT, env=None):
    """跑一条命令 → ``{"exitCode", "output", "timedOut"}``。"""
    return cmdutil.run_argv(argv, cwd, timeout, env=env)


def _run_http(spec, timeout=DEFAULT_TIMEOUT):
    """HTTP 资源探测 → 只允许 GET/HEAD，不跟随重定向，不把响应体写进产物。"""
    url = _text(spec.get("url") or "").strip()
    method = (_text(spec.get("method") or "GET").strip().upper() or "GET")
    expect_status = spec.get("expectStatus")
    result = {"exitCode": None, "output": u"", "timedOut": False,
              "httpStatus": None, "body": ""}
    if method not in ("GET", "HEAD"):
        result["output"] = u"拒绝执行非只读 HTTP 探测（只允许 GET/HEAD）"
        return result
    try:
        from urllib.request import Request, build_opener, ProxyHandler
        from urllib.error import HTTPError
        from urllib.parse import urlsplit
    except Exception as error:
        result["output"] = u"没有可用的 HTTP 库：%s" % error
        return result
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            result["output"] = u"HTTP 探测 URL 不合法（只允许 http/https）"
            return result
        if parsed.username is not None or parsed.password is not None:
            result["output"] = u"拒绝在 URL 中嵌入凭据；请改用安全认证方式"
            return result
    except Exception:
        result["output"] = u"HTTP 探测 URL 不合法"
        return result
    request = Request(url, method=method)
    opener = build_opener(ProxyHandler({}), review_probe._NoRedirect())
    try:
        handle = opener.open(request, timeout=timeout or DEFAULT_TIMEOUT)
        try:
            status = getattr(handle, "code", None) or handle.getcode()
            body = handle.read(64 * 1024 + 1)[:64 * 1024] if method != "HEAD" else b""
        finally:
            handle.close()
    except HTTPError as error:
        status = error.code
        try:
            body = error.read(64 * 1024 + 1)[:64 * 1024] if method != "HEAD" else b""
        except Exception:
            body = b""
        try:
            error.close()
        except Exception:
            pass
    except Exception as error:
        reason = getattr(error, "reason", None)
        text = _text(reason or error).lower()
        if "timed out" in text or "timeout" in text:
            result["output"] = u"请求超时（超过 %s 秒）" % timeout
            result["timedOut"] = True
        else:
            result["output"] = u"HTTP 探测失败（%s）" % type(error).__name__
        return result
    result["exitCode"] = int(status) if status is not None else None
    result["httpStatus"] = result["exitCode"]
    result["body"] = body.decode("utf-8", "replace") if isinstance(body, bytes) else _text(body)
    result["output"] = u"HTTP %s（响应体未写入产物）" % result["exitCode"]
    if expect_status is not None:
        try:
            result["expectedStatus"] = int(expect_status)
        except Exception:
            pass
    return result


def _judge(spec, run):
    """按 ``expect`` 判就绪 → ``(ready, detail)``。

    ``ready`` 只有两种取值：``True`` / ``False`` —— **没有"不知道"**；
    探测不了（命令起不来、超时）时按**未就绪**算，宁可保守。
    """
    expect = (_text(spec.get("expect") or "").strip().lower()
              or ("contains" if spec.get("value") is not None else "exit0"))
    value = _text(spec.get("value") or "").strip()
    output = _text(run.get("output") or "")
    code = run.get("exitCode")

    if run.get("timedOut"):
        return False, u"探测超时（超过 %s 秒）—— 按未就绪算" % spec.get("timeout")
    if code is None:
        return False, u"探测没跑起来：%s" % (output or "没有输出")

    http_status = run.get("httpStatus")
    if http_status is not None and spec.get("expectStatus") is not None:
        try:
            expected = int(spec.get("expectStatus"))
        except Exception:
            return False, u"expectStatus 不是整数"
        return http_status == expected, u"HTTP 状态 %s（期望 %s）" % (http_status, expected)
    if http_status is not None and expect == "exit0":
        ready = 200 <= http_status < 300
        return ready, u"HTTP 状态 %s" % http_status

    # contains/equals 只在内存中用响应体判定；产物始终只保存状态码。
    judge_text = _text(run.get("body") or "") if http_status is not None else output
    if expect == "exit0":
        ready = (code == 0)
        return ready, u"退出码 %d" % code
    if expect == "contains":
        ready = bool(value) and value in judge_text
        return ready, u"响应%s判定值（值未写入产物）" % (u"含" if ready else u"不含")
    if expect == "notContains":
        ready = value not in judge_text
        return ready, u"响应%s判定值（值未写入产物）" % (u"不含" if ready else u"含")
    if expect == "equals":
        ready = judge_text.strip() == value
        return ready, u"响应匹配" if ready else u"响应不匹配"
    # 不认识的 expect —— 不猜，按未就绪算。
    return False, u"不认识的判定方式「%s」—— 按未就绪算" % expect


def probe_spec(entry):
    """一条资源清单里的机器可读探测定义 —— 没有就返回 ``None``。"""
    if not isinstance(entry, dict):
        return None
    spec = entry.get("probe")
    if not isinstance(spec, dict):
        return None
    kind = (_text(spec.get("kind") or "cmd").strip().lower() or "cmd")
    if kind not in ("cmd", "http"):
        return None
    return spec


def _secret_env(spec):
    """``probe.env`` → ``(环境变量字典, 说明列表)``。

    ## 为什么要有它

    密码写在命令行里会**进进程列表**（同机器上谁都看得见），写进
    ``review/test-targets.json`` 会**落盘**。所以探测命令要用环境变量传密码。

    ## 加密值怎么办

    值的开头是 ``BEE_ENC_COMMON_``（配置里加密过的那些）→ 插件**自动解密**
    再放进环境变量 —— ``test-targets.json`` 里**只写密文**，明文只在
    子进程的环境里存在，不落盘、不进命令行。

    返回 ``(None, 说明)`` 表示**解不开** —— 调用方要**停下来**，不能把密文
    原文当密码传出去（那会连到错误的库上，比失败更糟）。
    """
    from . import beecrypt

    raw = spec.get("env")
    if not isinstance(raw, dict):
        return {}, []
    environ = {}
    notes = []
    for name, value in raw.items():
        key = _text(name).strip()
        if not key:
            continue
        text = _text(value)
        if beecrypt.is_encrypted(text):
            try:
                plain = beecrypt.decrypt_value(text)
            except beecrypt.DecryptError as error:
                return None, [u"环境变量 %s 的加密值解不开：%s"
                              % (key, error.describe())]
            environ[key] = plain
            notes.append(u"%s 已解密（%s）" % (key, beecrypt.masked(plain)))
        else:
            environ[key] = text
    return environ, notes


def _argv_secret_problems(argv):
    """命令行里的密文 / 明文密码 → 问题列表（**空列表 = 没问题**）。

    - **密文进 argv**（``BEE_ENC_COMMON_`` 开头）→ 客户端根本连不上；
    - **明文密码进 argv**（``-pXXX`` / ``--password=XXX``）→ 进进程列表，
      而且要写进 ``test-targets.json``（落盘）。
    两种都点名，并给出可抄的正确写法。
    """
    from . import beecrypt

    problems = []
    secret_options = ("--password", "--passwd", "--pwd", "--token", "--secret",
                      "--api-key", "--apikey", "--access-key", "--private-key",
                      "--authorization", "--cookie")
    for index, item in enumerate(argv or []):
        text = _text(item)
        if beecrypt.is_encrypted(text):
            problems.append(u"命令第 %d 个参数是 %s 加密值 —— 客户端解不开，"
                            u"连不上；改用 `probe.env` 传 "
                            u"`MYSQL_PWD` / `CLICKHOUSE_PASSWORD`（插件会自动解密）"
                            % (index + 1, beecrypt.ENC_PREFIX))
            continue
        option = text.lower().split("=", 1)[0]
        if option in secret_options and (("=" in text and len(text) > len(option) + 1)
                                         or index + 1 < len(argv or [])):
            problems.append(u"命令第 %d 个参数带明文凭据（%s…）—— "
                            u"它会进进程列表，还要写进 test-targets.json；"
                            u"改用 `probe.env`" % (index + 1, option))
            continue
        if re.search(r"https?://[^/\s:]+:[^/\s@]+@", text, re.I):
            problems.append(u"命令第 %d 个参数的 URL 内嵌用户信息/密码 —— "
                            u"请改用 probe.env 或安全认证方式" % (index + 1))
            continue
        if (text.startswith("-p") and len(text) > 2 and not text[2:].isdigit()
                and not text.startswith("--")):
            problems.append(u"命令第 %d 个参数带明文密码（-p…）—— "
                            u"它会进进程列表，还要写进 test-targets.json；"
                            u"改用 `probe.env`" % (index + 1))
    return problems


def _mask_argv(argv):
    """命令行 → **掩码后**的展示串（明文密码/凭据不出现在产物里）。"""
    from . import beecrypt

    parts = []
    secret_options = ("--password", "--passwd", "--pwd", "--token", "--secret",
                      "--api-key", "--apikey", "--access-key", "--private-key",
                      "--authorization", "--cookie")
    items = [_text(item) for item in argv or []]
    index = 0
    while index < len(items):
        text = items[index]
        if beecrypt.is_encrypted(text):
            parts.append(beecrypt.ENC_PREFIX + beecrypt.masked(
                text[len(beecrypt.ENC_PREFIX):]))
        elif text.startswith("--password=") or any(
                text.lower().startswith(option + "=") for option in secret_options):
            parts.append(text.split("=", 1)[0] + "=***")
        elif text.lower() in secret_options:
            parts.append(text + " ***")
            index += 1
        elif (text.startswith("-p") and len(text) > 2
              and not text[2:].isdigit() and not text.startswith("--")):
            parts.append(text[:2] + "***")
        else:
            parts.append(review_probe.redact_sensitive_text(text, 500))
        index += 1
    return review_probe.redact_sensitive_text(u" ".join(parts), 2000)


def probe_entry(entry, repo_root=""):
    """探测一条资源 → ``{"name", "type", "ready", "method", "detail"}``。

    **没探测定义就不返回结果** —— 调用方要能区分「探测了没就绪」
    与「压根没法自动探测」。
    """
    spec = probe_spec(entry)
    if spec is None:
        return None
    name = _text(entry.get("name") or "").strip()
    kind = (_text(entry.get("type") or "").strip())
    timeout = spec.get("timeout")
    try:
        timeout = int(timeout)
    except Exception:
        timeout = DEFAULT_TIMEOUT

    cwd = ""
    relative = _text(spec.get("cwd") or "").strip()
    if relative and repo_root:
        cwd = os.path.join(repo_root, relative)

    kind_name = (_text(spec.get("kind") or "cmd").strip().lower() or "cmd")
    if kind_name == "http":
        run = _run_http(spec, timeout)
        method = u"HTTP %s %s" % (
            _text(spec.get("method") or "GET").strip().upper(),
            review_probe.safe_url_display(spec.get("url") or "") or u"<url未采集>")
    else:
        argv = spec.get("cmd")
        if isinstance(argv, STRING_TYPES):
            argv = split_command(argv)
        elif not isinstance(argv, list):
            argv = []
        argv = [_text(item) for item in argv if _text(item).strip()]

        # **环境变量里的密文 → 自动解密**（不进 argv、不落盘）。
        environ, env_notes = _secret_env(spec)
        if environ is None:
            result = {"name": name, "ready": False,
                      "method": u"命令 `%s`" % _mask_argv(argv),
                      "detail": u"；".join(env_notes)}
            if kind:
                result["type"] = kind
            return result

        # **命令行里带密文 / 明文密码 → 明确报错**，不闷头跑。
        problems = _argv_secret_problems(argv)
        if problems:
            result = {"name": name, "ready": False,
                      "method": u"命令 `%s`" % _mask_argv(argv),
                      "detail": u"；".join(problems)}
            if kind:
                result["type"] = kind
            return result

        run = _run_argv(argv, cwd, timeout, env=environ or None)
        method = u"命令 `%s`" % _mask_argv(argv)
        if env_notes:
            method = method + u"（%s）" % u"、".join(env_notes)

    ready, detail = _judge(spec, run)
    result = {"name": name, "ready": bool(ready), "method": method,
              "detail": detail}
    if kind:
        result["type"] = kind
    output = _text(run.get("output") or "").strip()
    if output:
        result["output"] = _tail(output, 400)
    return result


def _preserved_entries(feature_dir, names):
    """之前手工探测过、这次脚本探测不了的资源 —— **原样保留**。

    脚本只覆盖自己能判的那几条；人真的查过的结论不冲掉。
    """
    if not names:
        return []
    path = os.path.join(feature_dir, "review", "evidence", "env-probe.json")
    if not os.path.isfile(path):
        return []
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return []
    try:
        payload = json.load(handle)
    except Exception:
        return []
    finally:
        handle.close()
    wanted = set(names)
    kept = []
    for item in (payload or {}).get("resources") or []:
        if not isinstance(item, dict):
            continue
        if _text(item.get("name") or "").strip() not in wanted:
            continue
        kept.append(item)
    return kept


def unprobeable_resources(feature_dir):
    """清单里**没法自动探测**的资源 → ``[{"name", "type", "why", "check"}]``。

    没有机器可读的 ``probe`` 定义就探不了 —— **不猜**，点名让人处理。
    """
    from . import testscope as review_testscope
    targets = review_testscope._read_targets_payload(feature_dir)
    resources = targets.get("envResources")
    resources = resources if isinstance(resources, list) else []
    skipped = []
    for entry in resources:
        if not isinstance(entry, dict):
            continue
        name = _text(entry.get("name") or "").strip()
        if not name:
            continue
        if probe_spec(entry) is not None:
            continue
        skipped.append({
            "name": name,
            "type": _text(entry.get("type") or "").strip(),
            "why": u"清单里没有机器可读的 probe 定义（只有文字说明），没法自动探测",
            "check": _text(entry.get("check") or "").strip(),
        })
    return skipped


def probe_resources(feature_dir, repo_root=""):
    """探测清单里的全部资源 → ``({"checkedAt", "resources"}, path)``。

    落盘 ``review/evidence/env-probe.json`` —— **就绪状态的唯一来源**。
    **探测不了的资源不写进去**（宁可留着"未探测"，也不谎报"探测了没建好"）。
    """
    from . import safewrite
    from . import testscope as review_testscope

    targets = review_testscope._read_targets_payload(feature_dir)
    resources = targets.get("envResources")
    resources = resources if isinstance(resources, list) else []

    results = []
    skipped = []
    skipped_names = []
    for entry in resources:
        if not isinstance(entry, dict):
            continue
        name = _text(entry.get("name") or "").strip()
        if not name:
            continue
        record = probe_entry(entry, repo_root)
        if record is None:
            skipped.append({
                "name": name,
                "type": _text(entry.get("type") or "").strip(),
                "why": (u"清单里没有机器可读的 probe 定义（只有文字说明），"
                        u"没法自动探测"),
                "check": _text(entry.get("check") or "").strip(),
            })
            skipped_names.append(name)
            continue
        results.append(record)

    # **没法自动探测的资源，别把之前手工写的结论冲掉** ——
    # 那是人真的查过的结果，脚本没资格覆盖它。
    results.extend(_preserved_entries(feature_dir, skipped_names))

    payload = {"checkedAt": _now(), "resources": results}
    path = os.path.join(feature_dir, "review", "evidence", "env-probe.json")
    try:
        safewrite.atomic_write_json(path, payload)
    except Exception:
        return payload, None
    return payload, path


def summarize(payload, skipped=None):
    """探测结果 → 给人看的一段话。"""
    lines = []
    resources = (payload or {}).get("resources") or []
    ready = [item for item in resources if item.get("ready") is True]
    not_ready = [item for item in resources if item.get("ready") is not True]
    lines.append(u"探测了 %d 项 —— 就绪 %d 项，未就绪 %d 项"
                 % (len(resources), len(ready), len(not_ready)))
    for item in ready:
        lines.append(u"  · %s —— 已就绪（%s）"
                     % (item.get("name") or u"", item.get("detail") or u""))
    for item in not_ready:
        lines.append(u"  · %s —— 未就绪（%s）"
                     % (item.get("name") or u"", item.get("detail") or u""))
    for item in skipped or []:
        lines.append(u"  · %s —— **没法自动探测**（%s）"
                     % (item.get("name") or u"", item.get("why") or u""))
    return u"\n".join(lines)
