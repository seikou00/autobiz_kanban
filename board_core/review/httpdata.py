# -*- coding: utf-8 -*-
"""HTTP 直接造数：地址与会话数据足够创建，可选查询和删除参与核验清理。"""

import json
import urllib.parse

from . import secrets

_FIELDS = {"url", "body", "headers"}

#: **核验 / 清理请求允许多带一个 ``countPath``** —— 它是「怎么数命中行」的说明。
#:
#: **为什么单独放行** —— 执行期确实读它（``dataexec._count_rows`` 按 ``countPath``
#: 从响应里取计数），而 ``dataexec._validate_item`` 又要求核验必须声明它。
#: 之前这里只放行 ``url/body/headers``，于是**带核验的 HTTP 直接声明形式
#: 在 plan 阶段必然被拒**（带 countPath 报「含不支持的字段」，
#: 不带又报「核验必须声明 countPath」）—— 文档里的示例直接跑不通。
#: 清理前的复查也走同一个核验请求，所以 DELETE 同样放行。
_COUNT_FIELDS = {"countPath"}

#: 各方法允许的字段全集。
_METHOD_FIELDS = {
    "POST": _FIELDS,
    "GET": _FIELDS | _COUNT_FIELDS,
    "DELETE": _FIELDS | _COUNT_FIELDS,
}


def _closed(value, fields):
    if not isinstance(value, dict) or set(value) - set(fields):
        raise ValueError(u"HTTP 请求含不支持的字段")


def validate(target, raw, method="POST"):
    _closed(raw, _METHOD_FIELDS.get(method) or _FIELDS)
    if target.get("kind") != "http":
        raise ValueError(u"HTTP 请求目标类型不匹配")
    if method not in ("GET", "POST", "DELETE"):
        raise ValueError(u"HTTP method 不合法")
    if method not in (target.get("allowMethods") or []):
        raise ValueError(u"HTTP 目标未允许 %s 请求" % method)
    url = raw.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ValueError(u"HTTP 请求地址不能为空")
    base = urllib.parse.urlsplit(secrets.resolve_text(target.get("baseUrl") or "", u"HTTP baseUrl"))
    parsed = urllib.parse.urlsplit(url)
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError(u"HTTP 请求地址不合法")
    if parsed.scheme or parsed.netloc:
        if (parsed.scheme.lower(), parsed.netloc.lower()) != (base.scheme.lower(), base.netloc.lower()):
            raise ValueError(u"HTTP 请求地址不在目标服务范围内")
    elif not url.startswith("/") or url.startswith("//"):
        raise ValueError(u"HTTP 请求地址必须是目标服务内的绝对路径")
    headers = raw.get("headers") or {}
    if not isinstance(headers, dict):
        raise ValueError(u"HTTP headers 必须是对象")
    for name, value in headers.items():
        if not isinstance(name, str) or not name or (not isinstance(value, str) and not isinstance(value, dict)):
            raise ValueError(u"HTTP header 不合法")
    if raw.get("body") is not None:
        try:
            json.dumps(raw["body"], ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError(u"HTTP body 不是有限 JSON") from None
    return raw


def _fill(value, marker):
    if isinstance(value, str):
        return value.replace("{{marker}}", marker)
    if isinstance(value, list):
        return [_fill(item, marker) for item in value]
    if isinstance(value, dict):
        return {key: _fill(item, marker) for key, item in value.items()}
    return value


def execute(target, request, marker, timeout, method="POST"):
    from . import dataadapters
    data = _fill(secrets.resolve_value(request), marker)
    parsed = urllib.parse.urlsplit(data["url"])
    operation = {
        "kind": "http.request", "method": method, "path": parsed.path or "/",
        "query": dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)),
        "headers": data.get("headers") or {}, "successOnly": True,
    }
    if method != "GET" and data.get("body") is not None:
        operation["body"] = data["body"]
    return dataadapters._execute_http(target, operation, timeout)
