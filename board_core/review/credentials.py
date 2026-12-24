# -*- coding: utf-8 -*-
"""**请求头里的凭据怎么解析** —— 探针与版本回归测试共用同一套口径。

## 为什么要有这个模块

实测踩过一组**互相打架**的要求（同一个 feature、同一个 ``ab-cases.json``）：

- 探针链路（``probe.py``）要求凭据头必须写成 ``${ENV}`` 引用 ——
  出现字面量直接判「凭据头 authorization 必须使用 ${ENV} 引用」；
- 版本回归测试链路（``abcompare.py``）把 ``case["headers"]`` **原样透传**，
  不做任何展开 —— 于是只能把**真实签名写进清单**才能跑通。

结果就是：为了跑版本回归测试把字面凭据写进 ``ab-cases.json``，探针那边立刻不认；
把值改回 ``${ENV}``，版本回归测试又 401。**只能人工分阶段来回改文件**。

这个模块把两边的口径统一成一份：

1. ``${VAR}`` —— 读环境变量；
2. ``${FILE:/绝对路径}`` —— 读文件内容（**动态签名**就走这条：
   签名按每条用例的 body 现算，算完落一个文件，清单里只写文件路径；
   凭据既不进命令行也不进产物）；
3. 字面量 —— 普通请求头照用；**凭据头**在探针链路拒绝（凭据不落产物），
   在版本回归测试链路允许。

## 探针与版本回归测试的差别在哪

**不是「谁能用字面量」，而是「谁必须先拿到凭据」**：

- 探针是**前置门禁**，要的是「这条只读请求现在通不通」——
  它必须用**不落产物**的引用（``${VAR}`` / ``${FILE:...}``）；
- 版本回归测试是**跑用例**，签名每条用例都不一样，字面量是它天然的工作方式。

所以探针在挑探针目标时，**跳过**那些凭据头用了字面量的用例
（见 ``probe.select_probe_target``），而不是把整份清单判死。

只用标准库，要求 Python 3.7+。
"""

import io
import os
import re

#: **凭据类请求头** —— 这些头的值不落产物。
CREDENTIAL_HEADERS = (
    "authorization", "proxy-authorization", "cookie",
    "x-auth-token", "x-api-key",
)

#: 合法请求头名。
HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

#: 环境变量引用：``${VAR}``。
ENV_REFERENCE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")

#: 文件引用：``${FILE:/绝对路径}``（也接受 ``${file:...}``）。
FILE_REFERENCE = re.compile(r"^\$\{[Ff][Ii][Ll][Ee]:(.+)\}$")

#: 禁止的方法覆盖头 —— 它们能改语义，不该由清单决定。
METHOD_OVERRIDE_HEADERS = (
    "x-http-method-override", "x-http-method", "x-method-override",
    "x-mock-*",
)

_STRING_TYPES = (str,)


def is_credential_header(header):
    """这个请求头是不是凭据类（值不落产物）。"""
    return to_text(header).strip().lower() in CREDENTIAL_HEADERS


def to_text(value):
    if isinstance(value, _STRING_TYPES):
        return value
    if value is None:
        return ""
    return str(value)


def method_override_header(header):
    """这个头是不是方法覆盖头。"""
    name = to_text(header).strip().lower()
    return any(name.startswith(prefix) for prefix in METHOD_OVERRIDE_HEADERS)


def read_secret_file(path):
    """读文件内容当凭据用（去掉首尾空白）。

    读不到返回空串 —— 调用方按「没拿到凭据」处理。
    """
    target = to_text(path).strip()
    if not target:
        return ""
    try:
        handle = io.open(target, "r", encoding="utf-8", errors="replace")
    except (IOError, OSError):
        return ""
    try:
        return handle.read(1024 * 64).strip()
    finally:
        handle.close()


def resolve_value(text, missing, label):
    """把一个请求头的**值**解析成实际字符串。

    - ``${VAR}`` → 环境变量；
    - ``${FILE:/path}`` → 文件内容；
    - 其余 → 原样返回（调用方决定要不要接受字面量）。

    解析不出来就往 ``missing`` 里记一条原因，**返回空串**。
    """
    raw = to_text(text).strip()
    match = ENV_REFERENCE.match(raw)
    if match:
        variable = match.group(1)
        value = os.environ.get(variable, "")
        if not value:
            missing.append(u"%s：环境变量 %s 未设置" % (label, variable))
            return ""
        if "\r" in value or "\n" in value:
            missing.append(u"%s：环境变量 %s 的值含非法换行" % (label, variable))
            return ""
        return value
    match = FILE_REFERENCE.match(raw)
    if match:
        target = match.group(1).strip()
        value = read_secret_file(target)
        if not value:
            missing.append(u"%s：读不到凭据文件 %s" % (label, target))
            return ""
        if "\r" in value or "\n" in value:
            missing.append(u"%s：凭据文件 %s 的内容含非法换行" % (label, target))
            return ""
        return value
    return raw


def resolve_headers(raw, allow_literal_credentials=False, limit=20):
    """清单里的请求头 → 实际请求头。

    返回 ``(headers, missing)``：

    - ``headers`` —— 能用的请求头；
    - ``missing`` —— 用不了的原因（每条一句话）。

    ``allow_literal_credentials=False``（**探针用**）时，凭据头必须是
    ``${VAR}`` 或 ``${FILE:/path}``；写了字面量就记一条原因并**丢掉该头** ——
    凭据不落产物是硬要求。

    ``allow_literal_credentials=True``（**版本回归测试用**）时字面量照用，
    但 ``${VAR}`` / ``${FILE:/path}`` 照样会展开 —— 这样一份清单两边都能用。
    """
    headers = {}
    missing = []
    if not isinstance(raw, dict):
        return headers, missing
    for name, value in list(raw.items())[:limit]:
        header = to_text(name).strip()
        if not HEADER_NAME.match(header):
            missing.append(u"非法请求头：%s" % header)
            continue
        if method_override_header(header):
            missing.append(u"拒绝方法覆盖头：%s" % header)
            continue
        raw_text = to_text(value).strip()
        is_credential = is_credential_header(header)
        is_reference = bool(ENV_REFERENCE.match(raw_text)
                            or FILE_REFERENCE.match(raw_text))
        if is_credential and not is_reference and not allow_literal_credentials:
            missing.append(
                u"凭据头 %s 必须用 ${VAR} 或 ${FILE:/路径} 引用（凭据不落产物）" % header)
            continue
        text = resolve_value(raw_text, missing, u"请求头 %s" % header)
        if not text:
            continue
        headers[header] = text
    return headers, missing


def credential_header_names(headers):
    """返回这些请求头里**凭据类**的头名（不返回值本身）。"""
    names = []
    for name in (headers or {}):
        if is_credential_header(name):
            names.append(name)
    return names


def literal_credential_headers(raw):
    """这些请求头里，**凭据类且写了字面量**的头名。

    探针挑目标时用它把这类用例**跳过**（而不是把整份清单判死）——
    版本回归测试可以用字面量签名，探针不行。
    """
    names = []
    if not isinstance(raw, dict):
        return names
    for name, value in raw.items():
        header = to_text(name).strip()
        if not is_credential_header(header):
            continue
        text = to_text(value).strip()
        if ENV_REFERENCE.match(text) or FILE_REFERENCE.match(text):
            continue
        names.append(header)
    return names


def resolve_file_headers(raw, limit=20):
    """``{"authorization": "C:/path/token.txt"}`` → 凭据请求头。

    **凭据只走环境变量不够用** —— 宿主进程的环境块不会刷新，
    ``setx`` 设了变量当前会话也读不到（实测踩过）。
    读文件是绕开这个死结的办法：**值不落产物、不进命令行**。

    返回 ``(headers, missing, names)``，与 ``probe._credential_headers``
    的返回形状一致。
    """
    headers = {}
    missing = []
    names = []
    if not isinstance(raw, dict):
        return headers, missing, names
    for name, path in list(raw.items())[:limit]:
        header = to_text(name).strip()
        if not HEADER_NAME.match(header):
            missing.append(u"非法凭据头名：%s" % header)
            continue
        if method_override_header(header):
            missing.append(u"拒绝方法覆盖头：%s" % header)
            continue
        value = read_secret_file(to_text(path))
        if not value:
            missing.append(u"凭据头 %s：读不到凭据文件 %s" % (header, to_text(path)))
            continue
        if "\r" in value or "\n" in value:
            missing.append(u"凭据头 %s：凭据文件内容含非法换行" % header)
            continue
        headers[header] = value
        names.append(header)
    return headers, missing, names
