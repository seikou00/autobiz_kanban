# -*- coding: utf-8 -*-
"""主状态机授权后的声明式 SQL / HTTP 造数适配器。

真实写入只由调用方在授权后触发；本模块不落盘、不打印请求或响应原文。
SQL 值按方言统一编码，HTTP 复用探针的同源、禁代理和禁重定向实现。

SQL 目标分两个方言：
- ``mysql`` —— **MySQL 协议族**（MySQL / TDSQL / MariaDB 等），语法与客户端按 MySQL 走；
- ``clickhouse`` —— ClickHouse，值编码、查询输出与影响行数来源都另有一套。
"""

import hashlib
import json
import math
import os
import re
import time
import urllib.parse

from . import beecrypt, jdbcdata, probe, secrets
from .cmdutil import FULL_OUTPUT_LIMIT, run_argv

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_MYSQL_DIALECT = "mysql"
_CLICKHOUSE_DIALECT = "clickhouse"
_SQL_DIALECTS = (_MYSQL_DIALECT, _CLICKHOUSE_DIALECT)
# dataSource.kind → SQL 方言。kind=mysql 指「MySQL 协议族」（MySQL / TDSQL / MariaDB…），
# 不是「只能用 MySQL」——TDSQL 之类协议兼容库走同一套 SQL 生成逻辑。
_KIND_DIALECTS = {"mysql": _MYSQL_DIALECT, "clickhouse": _CLICKHOUSE_DIALECT}
# 通用 SQL 操作名；旧的 mysql.* 是兼容别名，等价映射到通用名。
_SQL_OPERATIONS = ("sql.insert", "sql.select", "sql.delete")
_OPERATION_ALIASES = {
    "mysql.insert": "sql.insert",
    "mysql.select": "sql.select",
    "mysql.delete": "sql.delete",
}
_ALWAYS_BLOCKED_HEADERS = {
    "host", "content-length", "transfer-encoding", "connection",
    "keep-alive", "upgrade", "trailer", "te", "expect",
}
_DANGEROUS_HEADERS = _ALWAYS_BLOCKED_HEADERS | {
    "cookie", "set-cookie", "authorization", "proxy-authorization", "x-api-key",
}


def _closed(value, keys, label):
    if not isinstance(value, dict) or set(value) - set(keys):
        raise ValueError(u"%s 结构不合法" % label)


def _identifier(value):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(u"SQL 标识符不合法")
    return "`%s`" % value


def _text_value(value, label, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(u"%s 不合法" % label)
    if "\x00" in value or "\r" in value or "\n" in value:
        raise ValueError(u"%s 含非法控制字符" % label)
    return value


def operation_action(kind):
    """把 operation kind 归一到通用 SQL 操作名；不是 SQL 操作返回空串。

    旧的 ``mysql.insert/select/delete`` 是兼容别名，等价映射到 ``sql.*``。
    """
    if not isinstance(kind, str):
        return ""
    canonical = _OPERATION_ALIASES.get(kind, kind)
    return canonical if canonical in _SQL_OPERATIONS else ""


def resolve_dialect(target):
    """由 dataSource.kind 推导 SQL 方言。

    省略 ``dialect`` 时按 kind 推导；显式写错（kind=mysql 却写 dialect=clickhouse）
    直接报错 —— 不猜，否则生成的 SQL 会打到错的库上。
    """
    kind = target.get("kind")
    explicit = target.get("dialect")
    if kind == "http":
        if explicit:
            raise ValueError(u"http 目标不支持 dialect 字段")
        return ""
    expected = _KIND_DIALECTS.get(kind)
    if expected is None:
        raise ValueError(u"dataSource kind 只支持 mysql/clickhouse/http")
    if explicit is not None:
        if explicit not in _SQL_DIALECTS:
            raise ValueError(u"dialect 只支持 mysql/clickhouse")
        if explicit != expected:
            raise ValueError(u"dialect 与 kind 不匹配：kind=%s 只能配 dialect=%s" % (
                kind, expected))
    return expected






def resolve_secret(ref):
    """解析环境变量或 BEE 密文引用；失败消息不携带秘密。"""
    return secrets.resolve_ref(ref)


def _clickhouse_literal(text):
    """ClickHouse 字符串字面量：反斜杠转义单引号。

    不能用 MySQL 的 ``CONVERT(0x..)`` —— ClickHouse 没有这个函数。
    """
    escaped = []
    for char in text:
        if char == "\\":
            escaped.append("\\\\")
        elif char == "'":
            escaped.append("\\'")
        elif char == "\n":
            escaped.append("\\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        elif char == "\x00":
            escaped.append("\\0")
        elif ord(char) < 32 or ord(char) == 127:
            escaped.append("\\x%02X" % ord(char))
        else:
            escaped.append(char)
    return "'" + "".join(escaped) + "'"


def _sql_value(value, dialect=_MYSQL_DIALECT):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(u"SQL 浮点数必须是有限数值")
        return repr(value)
    if isinstance(value, str):
        if dialect == _CLICKHOUSE_DIALECT:
            return _clickhouse_literal(value)
        # MySQL 协议族用十六进制字面量 —— 不受引号/字符集规则影响。
        return "CONVERT(0x%s USING utf8mb4)" % value.encode("utf-8").hex()
    raise ValueError(u"SQL 值只允许标量")


def _where_sql(where, dialect=_MYSQL_DIALECT, required=False):
    if where is None and not required:
        return ""
    if not isinstance(where, dict):
        raise ValueError(u"where 必须是等值条件对象")
    if required and not where:
        raise ValueError(u"删除操作必须指定等值 where 条件")
    parts = []
    for column, condition in where.items():
        if not isinstance(condition, dict) or set(condition) != {"eq"}:
            raise ValueError(u"where 仅支持 eq 等值条件")
        value_sql = _sql_value(condition["eq"], dialect)
        if isinstance(condition["eq"], str) and dialect == _MYSQL_DIALECT:
            # MySQL 协议族按字节比较，避免排序规则把大小写不同的 marker 混成一条；
            # ClickHouse 的 String 比较本来就是按字节的，不需要 BINARY。
            parts.append("BINARY %s = BINARY %s" % (_identifier(column), value_sql))
        else:
            parts.append("%s = %s" % (_identifier(column), value_sql))
    return (" WHERE " + " AND ".join(parts)) if parts else ""




def _check_table(target, table):
    identifier = _identifier(table)
    allowed = target.get("allowTables")
    if not isinstance(allowed, list) or table not in allowed:
        raise ValueError(u"数据表不在 allowTables 白名单")
    return identifier


def _sql_insert(dialect, target, operation):
    _closed(operation, ("kind", "table", "columns", "values"), "sql.insert")
    table = _check_table(target, operation.get("table"))
    columns = operation.get("columns")
    values = operation.get("values")
    if not isinstance(columns, list) or not columns or not isinstance(values, list) or not values:
        raise ValueError(u"insert columns/values 不能为空")
    column_sql = ", ".join(_identifier(item) for item in columns)
    rows = []
    for row in values:
        if not isinstance(row, list) or len(row) != len(columns):
            raise ValueError(u"insert 每行值数量必须与 columns 一致")
        rows.append("(%s)" % ", ".join(_sql_value(item, dialect) for item in row))
    return "INSERT INTO %s (%s) VALUES %s;" % (table, column_sql, ", ".join(rows))


def _mysql_insert(target, operation):
    """兼容旧调用点：MySQL 协议族的 insert 生成。"""
    return _sql_insert(_MYSQL_DIALECT, target, operation)


def _aggregate_sql(item):
    if not isinstance(item, dict):
        raise ValueError(u"aggregate 结构不合法")
    function = item.get("function") or item.get("fn")
    column = item.get("column")
    alias = item.get("as")
    if not isinstance(function, str) or function.upper() not in ("COUNT", "MIN", "MAX"):
        raise ValueError(u"聚合只允许 COUNT/MIN/MAX")
    argument = "*" if column == "*" else _identifier(column)
    if function.upper() != "COUNT" and argument == "*":
        raise ValueError(u"MIN/MAX 聚合列必须是标识符")
    return "%s(%s)" % (function.upper(), argument), _identifier(alias)


def _sql_select(dialect, target, operation):
    _closed(operation, ("kind", "table", "columns", "aggregates", "where", "limit", "assertions"),
            "sql.select")
    table = _check_table(target, operation.get("table"))
    columns = operation.get("columns") or []
    aggregates = operation.get("aggregates") or []
    if not isinstance(columns, list) or not isinstance(aggregates, list):
        raise ValueError(u"columns/aggregates 必须是列表")
    names = []
    expressions = []
    for column in columns:
        names.append(column)
        expressions.append(_identifier(column))
    for aggregate in aggregates:
        _closed(aggregate, ("function", "fn", "column", "as"), "aggregate")
        expression, alias = _aggregate_sql(aggregate)
        names.append(aggregate["as"])
        expressions.append(expression)
    if not expressions:
        raise ValueError(u"select 至少需要一个列或聚合")
    if dialect == _CLICKHOUSE_DIALECT:
        # ClickHouse 没有 JSON_OBJECT —— 用普通列投影，列顺序与请求一致，
        # 客户端按 TabSeparated 输出，逐行分列解析。
        projections = ["%s AS %s" % (expression, _identifier(name))
                       for name, expression in zip(names, expressions)]
        sql = "SELECT %s FROM %s" % (", ".join(projections), table)
    else:
        pairs = []
        for name, expression in zip(names, expressions):
            literal = "'%s'" % name.replace("'", "''")
            pairs.append("%s, %s" % (literal, expression))
        sql = "SELECT JSON_OBJECT(%s) FROM %s" % (", ".join(pairs), table)
    sql += _where_sql(operation.get("where"), dialect)
    limit = operation.get("limit")
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError(u"limit 必须是正整数")
        sql += " LIMIT %d" % limit
    return sql + ";", names


def _mysql_select(target, operation):
    """兼容旧调用点：MySQL 协议族的 select 生成。"""
    return _sql_select(_MYSQL_DIALECT, target, operation)


def _sql_delete(dialect, target, operation):
    _closed(operation, ("kind", "table", "where"), "sql.delete")
    table = _check_table(target, operation.get("table"))
    return "DELETE FROM %s%s;" % (table, _where_sql(operation.get("where"), dialect, required=True))


def _mysql_delete(target, operation):
    """兼容旧调用点：MySQL 协议族的 delete 生成。"""
    return _sql_delete(_MYSQL_DIALECT, target, operation)






_TSV_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "\\": "\\", "'": "'",
                "0": "\x00", "b": "\b", "f": "\f"}
















def _execute_sql(target, operation, action, timeout):
    if target.get("kind") == "http":
        raise ValueError(u"目标类型不是 SQL 目标")
    dialect = resolve_dialect(target)
    table = _check_table(target, operation.get("table"))
    params = []
    if action == "sql.insert":
        columns = operation.get("columns") or []
        rows = operation.get("values") or []
        placeholders = "(%s)" % ", ".join("?" for _ in columns)
        sql = "INSERT INTO %s (%s) VALUES %s" % (
            table, ", ".join(_identifier(name) for name in columns),
            ", ".join(placeholders for _ in rows))
        for row in rows:
            params.extend(row)
        result = jdbcdata.execute(target, dialect, sql, params, timeout)
        return {"kind": operation.get("kind"), "affectedRows": result.get("count", 0)}
    where, where_params = _bound_where(operation.get("where"), dialect,
                                       required=action == "sql.delete")
    if action == "sql.delete":
        sql = "DELETE FROM %s%s" % (table, where)
        result = jdbcdata.execute(target, dialect, sql, where_params, timeout)
        return {"kind": operation.get("kind"), "affectedRows": result.get("count", 0)}
    names, expressions = [], []
    for column in operation.get("columns") or []:
        names.append(column)
        expressions.append(_identifier(column))
    for aggregate in operation.get("aggregates") or []:
        expression, alias = _aggregate_sql(aggregate)
        names.append(aggregate.get("as"))
        expressions.append(expression)
    sql = "SELECT %s FROM %s%s" % (
        ", ".join("%s AS %s" % (expression, _identifier(name))
                  for name, expression in zip(names, expressions)),
        table, where)
    limit = operation.get("limit")
    if limit is not None:
        sql += " LIMIT %d" % limit
    result = jdbcdata.execute(target, dialect, sql, where_params, timeout)
    rows = []
    for values in result.get("rows") or []:
        if len(values) != len(names):
            raise ValueError(u"SQL 查询列与结果不一致")
        rows.append(dict(zip(names, values)))
    return {"kind": operation.get("kind"), "rows": rows}


def _bound_where(where, dialect, required=False):
    if where is None and not required:
        return "", []
    if not isinstance(where, dict) or (required and not where):
        raise ValueError(u"where 必须是非空等值条件对象")
    clauses, params = [], []
    for column, condition in where.items():
        if not isinstance(condition, dict) or set(condition) != {"eq"}:
            raise ValueError(u"where 仅支持 eq 等值条件")
        expression = _identifier(column) + " = ?"
        if isinstance(condition["eq"], str) and dialect == _MYSQL_DIALECT:
            expression = "BINARY %s = BINARY ?" % _identifier(column)
        clauses.append(expression)
        params.append(condition["eq"])
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _safe_path(path):
    path = _text_value(path, "path")
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        raise ValueError(u"HTTP path 不合法")
    if any(ord(char) < 32 for char in path) or "#" in path or "?" in path:
        raise ValueError(u"HTTP path 不合法")
    parsed = urllib.parse.urlsplit(path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError(u"HTTP path 不合法")
    decoded = urllib.parse.unquote(parsed.path)
    if "\\" in decoded or "%2f" in path.lower() or "%5c" in path.lower():
        raise ValueError(u"HTTP path 不合法")
    if any(part in (".", "..") for part in decoded.split("/")):
        raise ValueError(u"HTTP path 不合法")
    return path


def _http_headers(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(u"headers 必须是对象")
    headers = {}
    for name, ref in raw.items():
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
            raise ValueError(u"HTTP header 名称不合法")
        normalized = name.lower().replace("_", "-")
        if normalized in _ALWAYS_BLOCKED_HEADERS or probe._method_override_header(name):
            raise ValueError(u"拒绝危险 HTTP header")
        value = ref if isinstance(ref, str) else resolve_secret(ref)
        if "\r" in value or "\n" in value or "\x00" in value:
            raise ValueError(u"HTTP header 秘密值含非法控制字符")
        headers[name] = value
    return headers


def _query_string(query):
    if query is None:
        return ""
    if not isinstance(query, dict):
        raise ValueError(u"query 必须是对象")
    pairs = []
    for key, value in query.items():
        if not isinstance(key, str) or isinstance(value, (dict, list)):
            raise ValueError(u"query 只支持标量键值")
        if value is None or isinstance(value, (str, int, float, bool)):
            pairs.append((key, "" if value is None else
                          ("true" if value is True else "false" if value is False else str(value))))
        else:
            raise ValueError(u"query 只支持标量键值")
    return urllib.parse.urlencode(pairs)


def _extract_path(document, path):
    if not path:
        return None
    if not isinstance(path, str):
        raise ValueError(u"JSON 提取路径不合法")
    current = document
    if path.startswith("/"):
        parts = [urllib.parse.unquote(part).replace("~1", "/").replace("~0", "~")
                 for part in path.split("/")[1:]]
    else:
        path = re.sub(r"\[(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1\]", r".\2", path)
        path = re.sub(r"\[([0-9]+)\]", r".\1", path)
        parts = path.strip(".").split(".")
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _resource_id(document, path):
    if not path:
        return ""
    value = _extract_path(document, path)
    if value is None:
        return ""
    if isinstance(value, bool) or isinstance(value, (dict, list)):
        raise ValueError(u"resourceId 必须是标量")
    return str(value)


def _response_json(body, truncated, required):
    if truncated:
        if required:
            raise ValueError(u"HTTP 响应超过上限，无法解析完整 JSON")
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        if required:
            raise ValueError(u"HTTP 响应不是合法 JSON") from None
        return None


def _execute_http(target, operation, timeout):
    _closed(operation, ("kind", "method", "path", "query", "headers", "body",
                        "expectStatus", "pathTemplate", "resourceIdPath",
                        "countPath", "assertions", "successOnly"), "http.request")
    if target.get("kind") != "http":
        raise ValueError(u"目标类型不是 http")
    base = _text_value(target.get("baseUrl"), "baseUrl")
    base = secrets.resolve_text(base, u"HTTP baseUrl")
    if not probe.valid_base_url(base):
        raise ValueError(u"HTTP baseUrl 不合法")
    method = operation.get("method")
    if method not in ("POST", "GET", "DELETE"):
        raise ValueError(u"HTTP method 只允许 POST/GET/DELETE")
    path = _safe_path(operation.get("path"))
    url = base.rstrip("/") + path
    query = _query_string(operation.get("query"))
    if query:
        url += "?" + query
    if not probe.same_origin(base, url):
        raise ValueError(u"HTTP 请求必须与 baseUrl 同源")
    headers = _http_headers(operation.get("headers"))
    try:
        json.dumps(operation.get("body"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError(u"HTTP body 不是合法 JSON") from None
    expected = operation.get("expectStatus", 200)
    if isinstance(expected, bool) or not isinstance(expected, int) or not 100 <= expected <= 599:
        raise ValueError(u"expectStatus 不合法")
    try:
        response = probe._request_once(url, method, headers, timeout, operation.get("body"))
    except Exception:
        raise ValueError(u"HTTP 请求失败") from None
    status = int(response.get("status") or 0)
    if operation.get("successOnly"):
        if not 200 <= status < 300:
            raise ValueError(u"HTTP 状态码不匹配：%d" % status)
    elif status != expected:
        raise ValueError(u"HTTP 状态码不匹配：%d" % status)
    if response.get("networkError") or response.get("timedOut"):
        raise ValueError(u"HTTP 请求失败或超时")
    body = response.get("body") or b""
    truncated = bool(response.get("bodyTruncated"))
    document = _response_json(body, truncated, required=method == "GET")
    result = {
        "kind": "http.request", "status": status,
        "bodyBytes": len(body), "bodySha256": hashlib.sha256(body).hexdigest(),
        "json": document,
    }
    if method in ("POST", "GET"):
        result["resourceId"] = _resource_id(
            document, operation.get("resourceIdPath")) if method == "POST" else None
    return result


def execute(target, operation, marker, timeout):
    """执行一条已校验操作；marker 仅用于调用方关联，不进入 SQL 或 HTTP。"""
    if not isinstance(marker, str):
        raise ValueError(u"marker 必须是字符串")
    if not isinstance(operation, dict):
        raise ValueError(u"operation 必须是对象")
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        raise ValueError(u"timeout 不合法") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(u"timeout 不合法")
    kind = operation.get("kind")
    action = operation_action(kind)
    if action:
        return _execute_sql(target, operation, action, timeout)
    if kind == "http.request":
        return _execute_http(target, operation, timeout)
    raise ValueError(u"不支持的 operation kind")
