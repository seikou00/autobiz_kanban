# -*- coding: utf-8 -*-
"""声明式造数引擎：计划、批准、执行、核验、清理与审计。"""

import copy
import datetime
import hashlib
import json
import math
import os
import re
import time
import uuid

from . import dataadapters, datasource, evidence, httpdata, jdbcdata, pageprobe, probe, safewrite, secrets

SCHEMA_VERSION = 1
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_BUDGET = {"maxItems": 10, "maxTotalRows": 100, "totalSeconds": 300}
DEFAULT_LIMITS = {"maxRows": 1, "maxAttempts": 2, "timeoutSeconds": 30}
ACTIVE_STATES = ("running", "unknown", "cleanup_pending", "cleaning", "cleanup_failed")

#: **重建计划时**哪些状态还锁着流程。
#:
#: 只有「正在跑」锁 —— **结果不确定（unknown）、清理到一半（cleaning）、
#: 清理失败（cleanup_failed）不再锁死流程**：这些旧 run 保留在
#: ``data-runs/`` 里，可以按 runId 逐个清理（清理按 **run 自带的计划快照**
#: 走，不依赖当前的 ``data-plan.json``，所以新计划不会把旧数据锁在库里）。
PLAN_BLOCKING_STATES = ("running",)

#: **允许批准清理的 run 状态**。
#:
#: 清理是**按 marker 的幂等精确删除**（先查 marker 命中几行 → 只删这些行
#: → 再查确认归零），所以「结果不确定」「清理到一半」「跑失败」这些状态
#: 清理起来同样安全 —— 不放开它们，异常中断之后就再也清不掉，数据永久留库。
CLEANUP_ALLOWED_STATES = (
    "succeeded", "cleanup_failed", "unknown", "cleaning", "failed",
)

#: 已经清理干净、不算残留的 run 状态。
CLEANED_STATES = ("cleaned",)



def _now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _paths(feature_dir):
    review = os.path.join(feature_dir, "review")
    evidence_dir = os.path.join(review, "evidence")
    return {
        "targets": os.path.join(review, "test-targets.json"),
        "data": os.path.join(review, "test-data.json"),
        "probe": os.path.join(evidence_dir, "data-probe.json"),
        "plan": os.path.join(evidence_dir, "data-plan.json"),
        "approval": os.path.join(evidence_dir, "data-approval.json"),
        "execution": os.path.join(evidence_dir, "data-execution.json"),
        "runs": os.path.join(evidence_dir, "data-runs"),
        "lock": os.path.join(evidence_dir, "data-engine.lock"),
    }


def _read(path):
    result = evidence.read_json(path)
    if result.get("status") == "missing":
        return None
    if result.get("status") != "ok":
        raise ValueError(u"无法读取 JSON：%s（%s）" % (path, result.get("reason")))
    return result.get("payload")


def _write(path, payload):
    safewrite.atomic_write_json(path, payload)


def _canonical(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _hash(payload):
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _closed(value, keys, label):
    if not isinstance(value, dict):
        raise ValueError(u"%s 必须是对象" % label)
    unknown = set(value) - set(keys)
    if unknown:
        raise ValueError(u"%s 含不支持的字段：%s" % (label, ", ".join(sorted(unknown))))


def _identifier(value, label="SQL 标识符"):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(u"%s不合法" % label)
    return value


def _text(value, label, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(u"%s不合法" % label)
    if "\x00" in value or "\r" in value or "\n" in value:
        raise ValueError(u"%s含非法控制字符" % label)
    return value


def _integer(value, label, minimum=1, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(u"%s不合法" % label)
    if maximum is not None and value > maximum:
        raise ValueError(u"%s超出上限" % label)
    return value


def _secret_ref(value, label="秘密引用"):
    if not isinstance(value, dict) or len(value) != 1:
        raise ValueError(u"%s必须是 env 或 bee 引用" % label)
    if "env" in value:
        if not isinstance(value["env"], str) or not ENV_NAME.fullmatch(value["env"]):
            raise ValueError(u"%s环境变量名不合法" % label)
        return copy.deepcopy(value)
    if "bee" in value:
        if not isinstance(value["bee"], str) or not value["bee"].startswith("BEE_ENC_COMMON_"):
            raise ValueError(u"%sBEE 密文不合法" % label)
        return copy.deepcopy(value)
    raise ValueError(u"%s只能是 env 或 bee 引用" % label)


def _resolve_value(value, marker):
    if isinstance(value, dict):
        if set(value) == {"ref"}:
            if value["ref"] != "marker":
                raise ValueError(u"只支持 marker 引用")
            return marker
        if set(value) == {"env"}:
            return dataadapters.resolve_secret(value)
        return {key: _resolve_value(item, marker) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_value(item, marker) for item in value]
    if isinstance(value, str) and secrets.beecrypt.ENC_PREFIX in value:
        return secrets.resolve_text(value)
    return value


def _validate_scalar(value):
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    raise ValueError(u"只支持有限的 JSON 标量")


def _validate_where(where, marker_column, label, required=False):
    if where is None and not required:
        return
    if not isinstance(where, dict) or (required and not where):
        raise ValueError(u"%s必须是非空等值条件对象" % label)
    for column, condition in where.items():
        _identifier(column, "where 列名")
        if not isinstance(condition, dict) or set(condition) != {"eq"}:
            raise ValueError(u"%s只支持 eq 等值条件" % label)
        value = condition["eq"]
        if isinstance(value, dict):
            if set(value) not in ({"ref"}, {"env"}):
                raise ValueError(u"%s值引用不合法" % label)
            if set(value) == {"ref"} and value["ref"] != "marker":
                raise ValueError(u"%s只支持 marker 引用" % label)
            if set(value) == {"env"}:
                _secret_ref(value)
        else:
            _validate_scalar(value)
    if required and set(where) != {marker_column}:
        raise ValueError(u"%s只能使用 marker 列" % label)
    if required and where.get(marker_column) != {"eq": {"ref": "marker"}}:
        raise ValueError(u"%s必须使用本轮 marker 引用" % label)


SQL_KINDS = ("mysql", "clickhouse")
_SQL_OPERATION_FIELDS = {
    "sql.insert": ("kind", "table", "columns", "values"),
    "sql.select": ("kind", "table", "columns", "aggregates", "where", "limit", "assertions"),
    "sql.delete": ("kind", "table", "where"),
}


def _validate_sql_operation(operation, kind, target, marker_column):
    """校验一条 SQL 操作。

    旧的 ``mysql.insert/select/delete`` 是兼容别名，等价于通用 ``sql.*``；
    具体差异（值编码、比较方式、影响行数来源）由方言层处理。
    """
    action = dataadapters.operation_action(kind)
    if action not in _SQL_OPERATION_FIELDS:
        raise ValueError(u"不支持的 SQL operation kind")
    _closed(operation, _SQL_OPERATION_FIELDS[action], action)
    if dataadapters.operation_action(operation.get("kind")) != action:
        raise ValueError(u"%s 操作阶段与 operation kind 不匹配" % action)
    table = _identifier(operation.get("table"), "表名")
    if table not in target.get("allowTables", []):
        raise ValueError(u"表 %s 不在 allowTables 白名单" % table)
    if action == "sql.insert":
        columns = operation.get("columns")
        values = operation.get("values")
        if not isinstance(columns, list) or not columns or not isinstance(values, list) or not values:
            raise ValueError(u"insert columns/values 不能为空")
        for column in columns:
            _identifier(column, "insert 列名")
        if len(set(columns)) != len(columns) or marker_column not in columns:
            raise ValueError(u"insert 列必须唯一且包含 marker 列")
        for row in values:
            if not isinstance(row, list) or len(row) != len(columns):
                raise ValueError(u"insert 每行值数量必须与 columns 一致")
            for value in row:
                if isinstance(value, dict):
                    if set(value) not in ({"ref"}, {"env"}):
                        raise ValueError(u"insert 值引用不合法")
                    if set(value) == {"ref"} and value["ref"] != "marker":
                        raise ValueError(u"insert 只支持 marker 引用")
                    if set(value) == {"env"}:
                        _secret_ref(value)
                else:
                    _validate_scalar(value)
        return
    if action == "sql.select":
        columns = operation.get("columns") or []
        aggregates = operation.get("aggregates") or []
        if not isinstance(columns, list) or not isinstance(aggregates, list):
            raise ValueError(u"select columns/aggregates 必须是列表")
        names = []
        for column in columns:
            names.append(_identifier(column, "select 列名"))
        for aggregate in aggregates:
            _closed(aggregate, ("function", "column", "as"), "aggregate")
            function = aggregate.get("function")
            if function not in ("COUNT", "MIN", "MAX"):
                raise ValueError(u"aggregate 只允许 COUNT/MIN/MAX")
            column = aggregate.get("column")
            if column != "*":
                _identifier(column, "aggregate 列名")
            elif function != "COUNT":
                raise ValueError(u"MIN/MAX 不能使用 *")
            names.append(_identifier(aggregate.get("as"), "aggregate 别名"))
        if not names or len(set(names)) != len(names):
            raise ValueError(u"select 列/别名必须非空且唯一")
        _validate_where(operation.get("where"), marker_column, "select where")
        limit = operation.get("limit")
        if limit is not None:
            _integer(limit, "select limit", maximum=1000)
        assertions = operation.get("assertions") or []
        if not isinstance(assertions, list):
            raise ValueError(u"assertions 必须是列表")
        for assertion in assertions:
            _closed(assertion, ("column", "equals"), "assertion")
            _identifier(assertion.get("column"), "assertion column")
            if "equals" not in assertion:
                raise ValueError(u"assertion 缺少 equals")
            _validate_scalar(assertion["equals"])
        return
    _validate_where(operation.get("where"), marker_column, "delete where", required=True)


def _validate_http_path(path, target, label):
    path = _text(path, label)
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        raise ValueError(u"%s不合法" % label)
    if any(ord(char) < 32 for char in path) or "#" in path or "?" in path:
        raise ValueError(u"%s不合法" % label)
    if "%2f" in path.lower() or "%5c" in path.lower():
        raise ValueError(u"%s不能包含编码分隔符" % label)
    parts = [part for part in path.split("/") if part]
    if any(part in (".", "..") for part in parts):
        raise ValueError(u"%s不能穿越目录" % label)
    allowed = target.get("allowPaths")
    if not isinstance(allowed, list) or path not in allowed:
        raise ValueError(u"%s不在 allowPaths 白名单" % label)
    return path


def _validate_http_operation(operation, method, target):
    _closed(operation, ("kind", "method", "path", "query", "headers", "body",
                        "expectStatus", "pathTemplate", "resourceIdPath",
                        "countPath", "assertions"), "http.request")
    if operation.get("kind") != "http.request" or operation.get("method") != method:
        raise ValueError(u"HTTP 操作阶段方法不匹配")
    template = operation.get("pathTemplate")
    if template is not None:
        _validate_http_path(template, target, "HTTP pathTemplate")
        if "{resourceId}" not in template:
            raise ValueError(u"HTTP pathTemplate 必须包含 {resourceId}")
    else:
        _validate_http_path(operation.get("path"), target, "HTTP path")
    query = operation.get("query") or {}
    if not isinstance(query, dict):
        raise ValueError(u"HTTP query 必须是对象")
    for key, value in query.items():
        if not isinstance(key, str):
            raise ValueError(u"HTTP query 键不合法")
        if isinstance(value, dict):
            if set(value) not in ({"ref"}, {"env"}):
                raise ValueError(u"HTTP query 值引用不合法")
            if set(value) == {"ref"} and value["ref"] != "marker":
                raise ValueError(u"HTTP query 只支持 marker 引用")
            if set(value) == {"env"}:
                _secret_ref(value)
        else:
            _validate_scalar(value)
    headers = operation.get("headers") or {}
    if not isinstance(headers, dict):
        raise ValueError(u"HTTP headers 必须是对象")
    for name, ref in headers.items():
        if not isinstance(name, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
            raise ValueError(u"HTTP header 名不合法")
        normalized = name.lower().replace("_", "-")
        if normalized in dataadapters._ALWAYS_BLOCKED_HEADERS or probe._method_override_header(name):
            raise ValueError(u"拒绝危险 HTTP header")
        _secret_ref(ref, "HTTP header 秘密引用")
    body = operation.get("body")
    if body is not None:
        try:
            json.dumps(body, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError(u"HTTP body 不是有限 JSON") from None
    expected = operation.get("expectStatus", 200)
    _integer(expected, "expectStatus", 100, 599)
    for field in ("resourceIdPath", "countPath"):
        value = operation.get(field)
        if value is not None:
            _text(value, field)
    assertions = operation.get("assertions") or []
    if not isinstance(assertions, list):
        raise ValueError(u"assertions 必须是列表")
    for assertion in assertions:
        _closed(assertion, ("path", "equals"), "assertion")
        _text(assertion.get("path"), "assertion path")
        if "equals" not in assertion:
            raise ValueError(u"assertion 缺少 equals")
        _validate_scalar(assertion["equals"])


def _validate_target(raw):
    _closed(raw, ("id", "kind", "envName", "clientPath", "projectDir", "jdbcUrl",
                  "host", "port", "user", "database", "passwordRef", "allowTables",
                  "connectTimeoutSeconds", "baseUrl", "allowPaths", "allowMethods",
                  "headersFromEnv", "dialect"), "dataSource")
    target = copy.deepcopy(raw)
    target.pop("clientPath", None)
    target["id"] = _text(target.get("id"), "dataSource id")
    target["envName"] = _text(target.get("envName"), "envName")
    kind = target.get("kind")
    if kind in SQL_KINDS:
        # dialect 可省略（按 kind 推导）；写错直接报错，不猜。
        dialect = dataadapters.resolve_dialect(target)
        if target.get("projectDir") is not None:
            _text(target.get("projectDir"), "SQL 目标 projectDir")
        if target.get("jdbcUrl") is None:
            for field in ("host", "user", "database"):
                _text(target.get(field), "SQL 目标 %s" % field)
            _integer(target.get("port"), "SQL 目标 port", 1, 65535)
        else:
            _text(target.get("jdbcUrl"), "SQL 目标 jdbcUrl")
        if target.get("passwordRef") is not None:
            _secret_ref(target.get("passwordRef"), "SQL 目标 passwordRef")
        tables = target.get("allowTables")
        if not isinstance(tables, list) or not tables:
            raise ValueError(u"SQL 目标 allowTables 不能为空")
        for table in tables:
            _identifier(table, "allowTables 表名")
        timeout = target.get("connectTimeoutSeconds", 10)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(u"connectTimeoutSeconds 不合法")
        target["dialect"] = dialect
    elif kind == "http":
        base = secrets.resolve_text(_text(target.get("baseUrl"), "baseUrl"), u"HTTP baseUrl")
        if not probe.valid_base_url(base):
            raise ValueError(u"HTTP baseUrl 不合法")
        paths = target.get("allowPaths")
        if paths is not None:
            if not isinstance(paths, list) or not paths:
                raise ValueError(u"HTTP allowPaths 不能为空")
            for path in paths:
                _validate_http_path(path, {"allowPaths": paths}, "allowPaths")
        methods = target.get("allowMethods")
        if methods is None:
            target["allowMethods"] = ["GET", "POST", "DELETE"]
        elif not isinstance(methods, list) or not set(methods).issubset({"POST", "GET", "DELETE"}):
            raise ValueError(u"HTTP allowMethods 只允许 POST/GET/DELETE")
        headers = target.get("headersFromEnv") or {}
        if not isinstance(headers, dict):
            raise ValueError(u"headersFromEnv 必须是对象")
        for name, ref in headers.items():
            if not isinstance(name, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
                raise ValueError(u"headersFromEnv 名称不合法")
            normalized = name.lower().replace("_", "-")
            if normalized in dataadapters._ALWAYS_BLOCKED_HEADERS or probe._method_override_header(name):
                raise ValueError(u"headersFromEnv 拒绝危险 header")
            _secret_ref(ref, "headersFromEnv 秘密引用")
    else:
        raise ValueError(u"dataSource kind 只支持 mysql/clickhouse/http")
    return target


def _fingerprint(target):
    sensitive = {"passwordRef", "headersFromEnv"}
    return _hash({key: value for key, value in target.items() if key not in sensitive} |
                 {"secretRefs": {key: value for key, value in target.items() if key in sensitive}})


# ── 前端筛选项对齐 ───────────────────────────────────────────────────────
#
# **造出来的数据必须能被页面的筛选条件查到** —— 前端有「状态 = A、部门 = 10」
# 这样的筛选项时，造一行 status=B 的数据在页面上一筛就没了，
# 截图拍到的是空列表，读者以为功能坏了。
#
# 所以数据项要声明 ``frontendFilters``（这个页面要命中的筛选项），
# 引擎在 **plan 阶段**就核对：声明的字段必须真的写进了那一行，
# 且取值一致 —— 声明了却写不进去，当场报错，别等跑浏览器才发现。


def _scalar(value):
    """标量取值（能直接比较的）；``{"ref": ...}`` 这类引用返回 ``None``。"""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, str)):
        return value
    return None


def _write_columns(write):
    """写入操作 → {字段: 取值}（SQL 取第一行；HTTP 取 body）。"""
    result = {}
    if not isinstance(write, dict):
        return result
    columns = write.get("columns")
    values = write.get("values")
    if isinstance(columns, list) and isinstance(values, list) and values:
        first = values[0]
        if isinstance(first, list):
            for index, column in enumerate(columns):
                if index < len(first):
                    result[column] = first[index]
        return result
    body = write.get("body")
    if isinstance(body, dict):
        result.update(body)
    return result


def _validate_frontend_filters(item, write):
    """数据项声明的前端筛选项 → 校验；返回归一化后的筛选项列表。

    **不声明不报错** —— 强制「先看前端筛选项」是前置门禁（``preflight``）的事；
    引擎这里只管「声明了就要写得进去」，不自相矛盾。

    **每一项可带**：

    - ``field`` —— 后端列名（写入的那一列）；
    - ``param`` —— **前端请求参数名**（页面实际提交的那个参数）；
    - ``value`` —— **库里存的值**（枚举码）；
    - ``label`` —— **页面显示的中文**（如「在职」）；
    - ``op`` —— 比较方式，默认 ``eq``；
    - ``pageStep`` —— **页面上怎么点这个筛选项**（如「分行=深圳罗湖支行」）——
      库层字段只有代码看得懂，页面操作序列才看得懂。
    """
    filters = item.get("frontendFilters")
    if filters is None:
        return []
    if not isinstance(filters, list):
        raise ValueError(u"数据 %s 的 frontendFilters 必须是列表" % item.get("id"))
    if not filters:
        return []
    written = _write_columns(write)
    normalized = []
    for entry in filters:
        if not isinstance(entry, dict):
            raise ValueError(u"数据 %s 的 frontendFilters 每项必须是对象" % item.get("id"))
        field = entry.get("field")
        if not isinstance(field, str) or not field.strip():
            raise ValueError(u"数据 %s 的 frontendFilters 有一项没写 field" % item.get("id"))
        field = _text(field.strip(), "frontendFilters.field")
        value = entry.get("value")
        op = (_text(entry.get("op") or "eq", "frontendFilters.op",
                     allow_empty=True) or "eq").lower()
        if field not in written:
            raise ValueError(
                u"数据 %s 声明的前端筛选项「%s」不在写入的字段里 —— "
                u"页面按这个条件筛，造出来的行根本筛不出来（写入字段：%s）"
                % (item.get("id"), field, u"、".join(sorted(written)) or u"（空）"))
        if op == "eq":
            actual = _scalar(written.get(field))
            expected = _scalar(value)
            if expected is not None and actual is not None and actual != expected:
                raise ValueError(
                    u"数据 %s 声明的前端筛选项「%s = %s」与实际写入的值「%s」不一致 —— "
                    u"前端按这个条件筛就查不到这条数据"
                    % (item.get("id"), field, value, written.get(field)))
        # **前端请求参数名与页面显示的中文** —— 枚举码与中文描述要对得上。
        param = entry.get("param")
        if param is not None:
            param = _text(param.strip(), "frontendFilters.param")
        label = entry.get("label")
        if label is not None:
            label = _text(label.strip(), "frontendFilters.label")
        # **页面实际提交的值**（页面层）—— 与库层的 ``value`` 不是一回事：
        # 库里存中文枚举、页面传英文枚举码是常态，两者不必相等。
        page_value = entry.get("pageValue")
        if page_value is not None:
            page_value = _scalar(page_value)
        # **页面操作序列** —— 「页面上该点哪几个下拉框」。
        # 库层字段（field/param/value）只有代码看得懂；阶段之间靠磁盘产物
        # 传递时，下一个阶段要能照着点出同一组条件 —— 否则就会拿页面默认值
        # 去查（默认条件命不中数据，页面全是「暂无数据」）。
        page_step = entry.get("pageStep")
        if page_step is not None:
            page_step = _text(page_step.strip(), "frontendFilters.pageStep")
        normalized.append({"field": field, "op": op, "value": value,
                           "param": param, "label": label,
                           "pageValue": page_value,
                           "pageStep": page_step})
    return normalized


def _validate_item(raw, targets, budget):
    if not isinstance(raw, dict):
        raise ValueError(u"data item 必须是对象")
    item = copy.deepcopy(raw)
    item["id"] = _text(item.get("id"), "data id")
    item["name"] = _text(item.get("name"), "data name")
    item["how"] = _text(item.get("how"), "data how")
    execution = item.get("execution")
    _closed(execution, ("schemaVersion", "managedBy", "target", "marker", "uniqueKey",
                        "locate", "write", "verify", "cleanup", "limits", "request"),
            "execution")
    if execution.get("schemaVersion") != SCHEMA_VERSION or execution.get("managedBy") != "engine":
        raise ValueError(u"execution schemaVersion/managedBy 不合法")
    target_id = _text(execution.get("target"), "execution target")
    if target_id not in targets:
        raise ValueError(u"execution 引用了不存在的 target：%s" % target_id)
    target = targets[target_id]
    marker_spec = execution.get("marker")
    _closed(marker_spec, ("column", "prefix"), "marker")
    marker_column = _identifier(marker_spec.get("column"), "marker column")
    _text(marker_spec.get("prefix"), "marker prefix")
    limits = dict(DEFAULT_LIMITS)
    limits.update(execution.get("limits") or {})
    _closed(execution.get("limits") or {}, ("maxRows", "maxAttempts", "timeoutSeconds"), "limits")
    _integer(limits["maxRows"], "maxRows", maximum=budget["maxTotalRows"])
    _integer(limits["maxAttempts"], "maxAttempts", 1, 2)
    timeout = limits["timeoutSeconds"]
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0 or timeout > 300:
        raise ValueError(u"timeoutSeconds 不合法")
    if execution.get("request") is not None:
        if target["kind"] != "http":
            raise ValueError(u"execution.request 只能用于 HTTP 目标")
        if limits["maxRows"] != 1:
            raise ValueError(u"HTTP 直接造数每项只允许一个资源")
        request = httpdata.validate(target, execution["request"], "POST")
        verify = execution.get("verify")
        cleanup = execution.get("cleanup")
        if verify is not None:
            httpdata.validate(target, verify, "GET")
            if not verify.get("countPath"):
                raise ValueError(u"HTTP 核验必须声明 countPath")
        if cleanup is not None:
            httpdata.validate(target, cleanup, "DELETE")
            if verify is None:
                raise ValueError(u"HTTP 清理必须同时声明核验请求")
        return {
            "id": item["id"], "name": item["name"], "how": item["how"],
            "source": item.get("source") or target_id,
            "target": target_id, "targetFingerprint": _fingerprint(target),
            "marker": None, "markerColumn": marker_column,
            "markerPrefix": marker_spec["prefix"], "mode": "request",
            "request": request, "verifyRequest": verify, "cleanupRequest": cleanup,
            "frontendPage": _text(item.get("frontendPage") or "", "frontendPage", allow_empty=True),
            "frontendFilters": [], "limits": limits,
        }
    locate = copy.deepcopy(execution.get("locate"))
    write = copy.deepcopy(execution.get("write"))
    verify = copy.deepcopy(execution.get("verify"))
    cleanup = copy.deepcopy(execution.get("cleanup"))
    locate_min = locate.pop("minCount", 1)
    verify_count = verify.pop("expectCount", limits["maxRows"])
    if target["kind"] in SQL_KINDS:
        unique_key = execution.get("uniqueKey")
        if not isinstance(unique_key, list) or not unique_key or marker_column not in unique_key:
            raise ValueError(u"SQL uniqueKey 必须包含 marker 列")
        for column in unique_key:
            _identifier(column, "uniqueKey 列名")
        _validate_sql_operation(locate, "sql.select", target, marker_column)
        _validate_sql_operation(write, "sql.insert", target, marker_column)
        _validate_sql_operation(verify, "sql.select", target, marker_column)
        _validate_sql_operation(cleanup, "sql.delete", target, marker_column)
        if len(write["values"]) != limits["maxRows"]:
            raise ValueError(u"maxRows 必须等于 insert 行数")
        if not verify.get("where") or set(verify["where"]) != {marker_column}:
            raise ValueError(u"verify 必须按 marker 查询")
        if verify["where"].get(marker_column) != {"eq": {"ref": "marker"}}:
            raise ValueError(u"verify 必须使用本轮 marker 引用")
    else:
        _validate_http_operation(locate, "GET", target)
        _validate_http_operation(write, "POST", target)
        _validate_http_operation(verify, "GET", target)
        _validate_http_operation(cleanup, "DELETE", target)
        if not write.get("resourceIdPath"):
            raise ValueError(u"HTTP POST 必须声明 resourceIdPath 以便精确清理")
        if "POST" not in target["allowMethods"] or "GET" not in target["allowMethods"] or "DELETE" not in target["allowMethods"]:
            raise ValueError(u"HTTP target 必须允许 POST/GET/DELETE")
        if limits["maxRows"] != 1:
            raise ValueError(u"HTTP 首期每项只允许造一个资源")
    locate["_minCount"] = locate_min
    _integer(locate["_minCount"], "locate minCount", maximum=limits["maxRows"])
    verify["_expectCount"] = verify_count
    _integer(verify["_expectCount"], "verify expectCount", 0, limits["maxRows"])
    # **前端筛选项** —— 声明了就要真的写得进去（造完在页面上一筛能查到）。
    frontend_filters = _validate_frontend_filters(item, write)
    return {
        "id": item["id"], "name": item["name"], "how": item["how"],
        "source": item.get("source") or target_id,
        "target": target_id, "targetFingerprint": _fingerprint(target),
        "markerColumn": marker_column, "markerPrefix": marker_spec["prefix"],
        "uniqueKey": execution.get("uniqueKey") or [],
        "frontendPage": _text(item.get("frontendPage") or "", "frontendPage", allow_empty=True),
        "frontendFilters": frontend_filters,
        "locate": locate, "write": write, "verify": verify, "cleanup": cleanup,
        "limits": limits,
    }


def _check_datasource_alignment(feature_dir, targets_payload, raw_targets):
    """造数目标 ↔ 后端**运行时生效**的数据源 —— 对不上就报错。

    **「造 A 查 B」是本轮实测踩到的坑**：数据写进去了、引擎 verify 也过了，
    可页面查的是另一个库，页面必然是空的。

    **基准是运行时产物**（``review/evidence/runtime-config.json``）——
    那是服务**实际**连的库（激活 profile、启动覆盖都算进去了）；
    产物没有才回退到仓库配置文件。

    **判不出来不拦** —— 后端配置不在仓库里、用变量取不到值时，
    插件没有事实可比对，不猜。
    """
    from . import runtimeconfig

    backend = (targets_payload or {}).get("backend")
    repo_root = ""
    if isinstance(backend, dict):
        repo_root = (backend.get("path") or "").strip()
    backend_sources, origin = runtimeconfig.runtime_sources(feature_dir,
                                                            repo_root)
    if not backend_sources:
        return
    result = datasource.compare_data_sources(raw_targets, backend_sources)
    for item in result.get("mismatched") or []:
        source = item.get("source") or {}
        candidates = u"、".join(
            datasource._describe(candidate) for candidate in item.get("candidates") or [])
        raise ValueError(
            u"造数目标「%s」与%s里的数据源对不上 —— 后端实际连的是 %s。"
            u"数据写进了 A 库、页面查的是 B 库，页面必然是空的。"
            u"请把 dataSources 的 host/port/database 改成后端实际连的那一份。"
            % (datasource._describe(source), origin, candidates or u"（未知）"))


def build_plan(feature_dir):
    paths = _paths(feature_dir)
    targets_payload = _read(paths["targets"])
    data_payload = _read(paths["data"])
    if not isinstance(targets_payload, dict) or not isinstance(data_payload, dict):
        raise ValueError(u"需要 test-targets.json 与 test-data.json 对象")
    raw_targets = targets_payload.get("dataSources") or []
    if not isinstance(raw_targets, list):
        raise ValueError(u"dataSources 必须是列表")
    targets = {}
    for raw in raw_targets:
        target = _validate_target(raw)
        if target["id"] in targets:
            raise ValueError(u"dataSource id 重复：%s" % target["id"])
        targets[target["id"]] = target
    raw_items = data_payload.get("data")
    if not isinstance(raw_items, list):
        raise ValueError(u"test-data.json 的 data 必须是列表")
    budget = dict(DEFAULT_BUDGET)
    budget.update(data_payload.get("executionBudget") or {})
    _closed(data_payload.get("executionBudget") or {}, tuple(DEFAULT_BUDGET), "executionBudget")
    for key in DEFAULT_BUDGET:
        _integer(budget[key], "executionBudget.%s" % key)
    engine_items = [item for item in raw_items if isinstance(item, dict) and item.get("execution")]
    if not engine_items:
        raise ValueError(u"没有 managedBy=engine 的造数计划")
    if len(engine_items) > budget["maxItems"]:
        raise ValueError(u"造数项数超过 executionBudget.maxItems")
    nonce = uuid.uuid4().hex[:12]
    feature = os.path.basename(feature_dir)
    items = []
    seen = set()
    total_rows = 0
    for raw in engine_items:
        item = _validate_item(raw, targets, budget)
        if item["id"] in seen:
            raise ValueError(u"data id 重复：%s" % item["id"])
        seen.add(item["id"])
        total_rows += item["limits"]["maxRows"]
        safe_feature = re.sub(r"[^A-Za-z0-9_-]", "-", feature)[:40]
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "-", item["id"])[:40]
        item["marker"] = "AUTODEV-%s-%s-%s-%s" % (
            safe_feature, safe_id, item["markerPrefix"], nonce)
        items.append(item)
    if total_rows > budget["maxTotalRows"]:
        raise ValueError(u"总行数超过 executionBudget.maxTotalRows")
    # **造数的库必须与页面查的库是同一个** —— 写进 A 库、页面查 B 库，
    # 造得再对也是空的。判得出来就当场报错，判不出来不猜。
    _check_datasource_alignment(feature_dir, targets_payload, raw_targets)
    # **造的值必须等于页面实际在用的值** —— 页面实测记录与声明对不上，
    # 数据造进去也筛不出来。plan 阶段拦住比造完再清理便宜。
    # **用原始数据项去对账** —— 引擎归一化后的条目里没有 ``status``，
    # 也丢掉了 agent 写的原文（``param`` / ``label`` 才是对账的依据）。
    pageprobe.validate_for_plan(engine_items,
                                 pageprobe.read_probe_records(feature_dir))
    plan = {
        "schemaVersion": SCHEMA_VERSION, "planId": "dataplan-%s" % nonce,
        "feature": feature, "createdAt": _now(), "targets": targets,
        "budget": budget, "data": items,
    }
    plan["planHash"] = _hash(plan)
    with safewrite.file_lock(paths["lock"], timeout=5):
        execution = _read(paths["execution"]) or {}
        if execution.get("status") in PLAN_BLOCKING_STATES:
            raise ValueError(u"已有正在执行的造数 run，不能重建计划")
        old = _read(paths["plan"])
        _write(paths["plan"], plan)
        approval_path = paths["approval"]
        approval = _read(approval_path)
        if isinstance(approval, dict):
            for record in approval.get("approvals", []):
                if not record.get("consumedAt") and not record.get("invalidatedAt"):
                    record["invalidatedAt"] = _now()
                    record["invalidatedReason"] = "new-plan"
            _write(approval_path, approval)
        elif old is not None:
            _write(approval_path, {"approvals": []})
    return plan


def load_plan(feature_dir, plan_id=None):
    plan = _read(_paths(feature_dir)["plan"])
    if not isinstance(plan, dict):
        raise ValueError(u"尚未生成造数计划，请先运行 plan")
    if plan_id and plan.get("planId") != plan_id:
        raise ValueError(u"planId 不匹配")
    unsigned = {key: value for key, value in plan.items() if key != "planHash"}
    if plan.get("planHash") != _hash(unsigned):
        raise ValueError(u"造数计划哈希不匹配，文件可能被修改")
    return plan


def _approval_payload(feature_dir):
    payload = _read(_paths(feature_dir)["approval"])
    if payload is None:
        return {"approvals": []}
    if not isinstance(payload, dict) or not isinstance(payload.get("approvals"), list):
        raise ValueError(u"data-approval.json 结构不合法")
    return payload


def _plan_for_run(feature_dir, run):
    """这个 run 要用的计划 —— **优先用 run 自带的计划快照**。

    **为什么不用当前的 ``data-plan.json``**：改一下 ``test-data.json`` 就会
    重建计划，新计划的 ``planHash`` 变了，旧 run 的清理路径就被锁死 ——
    旧数据永久留在库里，清不掉。快照里带着当轮的 marker 与目标配置，
    清理按它走才对得上「数据当初写进哪个库」。

    旧 run（没有快照）回退到当前计划文件，并要求哈希对得上。
    """
    snapshot = run.get("planSnapshot")
    if isinstance(snapshot, dict):
        unsigned = {key: value for key, value in snapshot.items()
                    if key != "planHash"}
        if snapshot.get("planHash") != _hash(unsigned):
            raise ValueError(u"造数 run 里的计划快照与哈希不一致，文件可能被修改")
        if run.get("planHash") and snapshot.get("planHash") != run.get("planHash"):
            raise ValueError(u"造数 run 里的计划快照与 run 记录不一致")
        return snapshot
    plan = load_plan(feature_dir)
    if run.get("planHash") != plan.get("planHash"):
        raise ValueError(u"当前计划与 run 不匹配")
    return plan


def approve(feature_dir, plan_id, operation, approved_by, reason, expires_seconds=900,
            run_id="", interactive=None):
    if operation not in ("seed", "cleanup"):
        raise ValueError(u"approval operation 只支持 seed/cleanup")
    approved_by = _text(approved_by, "approvedBy")
    if approved_by.lower() in ("agent", "plugin", "autobiz", "autobizdevops"):
        raise ValueError(u"agent/plugin 自批无效")
    _text(reason, "批准原因")
    _integer(expires_seconds, "expiresSeconds", 60, 3600)
    run = None
    if operation == "cleanup":
        # **清理按 run 自带的计划快照走** —— 不看当前 data-plan.json。
        run = _load_run(feature_dir, run_id)
        plan = _plan_for_run(feature_dir, run)
        if plan_id and plan_id != plan.get("planId"):
            raise ValueError(
                u"清理批准与造数 run 不匹配：本次清理对应的是 planId=%s（runId=%s）"
                % (plan.get("planId") or u"", run_id))
        if run.get("status") not in CLEANUP_ALLOWED_STATES:
            raise ValueError(u"当前 run 状态不能清理：%s" % (run.get("status") or u"未知"))
    else:
        plan = load_plan(feature_dir, plan_id)
    target_details = []
    for item in plan["data"]:
        target = plan["targets"][item["target"]]
        detail = {"id": target["id"], "kind": target["kind"], "envName": target["envName"]}
        if target["kind"] in SQL_KINDS:
            detail.update({"host": target.get("host"), "port": target.get("port"),
                           "database": target.get("database"), "allowTables": target["allowTables"],
                           "dialect": target.get("dialect", "mysql")})
        else:
            detail.update({"baseUrl": target["baseUrl"], "allowPaths": target.get("allowPaths"),
                           "allowMethods": target.get("allowMethods")})
        if detail not in target_details:
            target_details.append(detail)
    scope = {
        "envNames": sorted({plan["targets"][item["target"]]["envName"] for item in plan["data"]}),
        "targets": sorted({item["targetFingerprint"] for item in plan["data"]}),
        "targetDetails": target_details,
        "operations": [operation],
        "markers": [item["marker"] for item in plan["data"]],
        "maxRows": sum(item["limits"]["maxRows"] for item in plan["data"]),
        "maxAttempts": max(item["limits"]["maxAttempts"] for item in plan["data"]),
        "budgetSeconds": plan["budget"]["totalSeconds"],
    }
    record = {
        "approvalId": "dataapproval-" + uuid.uuid4().hex[:16],
        "operation": operation, "planId": plan["planId"], "planHash": plan["planHash"],
        "runId": run_id if run else "", "scope": scope, "scopeHash": _hash(scope),
        "authorized": True, "approvedBy": approved_by, "approvedAt": _now(),
        "reason": reason, "expiresAt": (datetime.datetime.now().astimezone() +
                                        datetime.timedelta(seconds=expires_seconds)).isoformat(timespec="seconds"),
        "consumedAt": "", "consumedFor": "", "invalidatedAt": "",
    }
    if interactive is not None and not interactive(plan, record):
        raise ValueError(u"用户未确认，未生成批准")
    paths = _paths(feature_dir)
    with safewrite.file_lock(paths["lock"], timeout=5):
        payload = _approval_payload(feature_dir)
        payload["approvals"].append(record)
        _write(paths["approval"], payload)
    return record


def _parse_time(value):
    try:
        return datetime.datetime.fromisoformat(value)
    except Exception:
        return None


def _consume_approval_locked(feature_dir, approval_id, operation, plan, run_id=""):
    payload = _approval_payload(feature_dir)
    for record in payload.get("approvals", []):
        if record.get("approvalId") != approval_id:
            continue
        if record.get("authorized") is not True or record.get("consumedAt") or record.get("invalidatedAt"):
            raise ValueError(u"批准已消费或失效")
        if record.get("operation") != operation or record.get("planId") != plan["planId"] or record.get("planHash") != plan["planHash"]:
            raise ValueError(u"批准与计划/操作不匹配")
        if record.get("runId") != run_id:
            raise ValueError(u"批准与 runId 不匹配")
        expires = _parse_time(record.get("expiresAt") or "")
        if expires is None or expires < datetime.datetime.now().astimezone():
            raise ValueError(u"批准已过期")
        if record.get("scopeHash") != _hash(record.get("scope")):
            raise ValueError(u"批准范围哈希不匹配")
        record["consumedAt"] = _now()
        record["consumedFor"] = run_id or plan["planId"]
        _write(_paths(feature_dir)["approval"], payload)
        return copy.deepcopy(record)
    raise ValueError(u"找不到有效批准")


def _consume_approval(feature_dir, approval_id, operation, plan, run_id=""):
    paths = _paths(feature_dir)
    with safewrite.file_lock(paths["lock"], timeout=5):
        return _consume_approval_locked(feature_dir, approval_id, operation, plan, run_id)


def _run_path(feature_dir, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError(u"runId 不合法")
    return os.path.join(_paths(feature_dir)["runs"], run_id + ".json")


def _load_run(feature_dir, run_id):
    run = _read(_run_path(feature_dir, run_id))
    if not isinstance(run, dict):
        raise ValueError(u"找不到造数 run：%s" % run_id)
    return run


def _save_run(feature_dir, run):
    _write(_run_path(feature_dir, run["runId"]), run)
    execution = _read(_paths(feature_dir)["execution"]) or {}
    if execution.get("runId") and execution.get("runId") != run["runId"]:
        # **清理历史 run 不该盖掉当前 run 的执行记录** —— 否则「当前这次造数
        # 跑到哪了」会被一次旧数据的清理抹掉。
        return
    execution.update({"runId": run["runId"], "planId": run["planId"],
                      "planHash": run["planHash"], "status": run["status"],
                      "cleanupState": run.get("cleanupState", ""),
                      "updatedAt": run.get("updatedAt", _now())})
    _write(_paths(feature_dir)["execution"], execution)


def _event(run, event, **fields):
    entry = {"at": _now(), "event": event}
    entry.update(fields)
    run.setdefault("events", []).append(entry)
    run["updatedAt"] = _now()


def _validate_current_targets(feature_dir, plan):
    payload = _read(_paths(feature_dir)["targets"])
    if not isinstance(payload, dict) or not isinstance(payload.get("dataSources"), list):
        raise ValueError(u"当前 test-targets.json 缺少 dataSources")
    current = {}
    for raw in payload["dataSources"]:
        target = _validate_target(raw)
        current[target["id"]] = _fingerprint(target)
    for target_id, target in plan["targets"].items():
        if current.get(target_id) != _fingerprint(target):
            raise ValueError(u"目标配置已在计划批准后变化：%s" % target_id)


def _target(plan, item):
    target = plan["targets"][item["target"]]
    if _fingerprint(target) != item["targetFingerprint"]:
        raise ValueError(u"目标配置指纹与计划不一致")
    return target


def _operation(item, stage):
    operation = copy.deepcopy(item[stage])
    operation.pop("_minCount", None)
    operation.pop("_expectCount", None)
    return operation


def _count_rows(result, operation, http=False):
    if not http:
        return len(result.get("rows") or [])
    document = result.get("json")
    path = operation.get("countPath")
    if path:
        current = document
        for part in path.strip("/").split("/"):
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
                current = current[int(part)]
            else:
                raise ValueError(u"HTTP countPath 不存在")
        try:
            return int(current)
        except (TypeError, ValueError):
            raise ValueError(u"HTTP countPath 不是整数") from None
    if isinstance(document, list):
        return len(document)
    if isinstance(document, dict):
        for key in ("total", "count"):
            if key in document:
                try:
                    return int(document[key])
                except (TypeError, ValueError):
                    raise ValueError(u"HTTP 计数字段不是整数") from None
        for key in ("data", "records", "list", "rows"):
            if isinstance(document.get(key), list):
                return len(document[key])
    raise ValueError(u"HTTP 响应无法确定行数，请声明 countPath")


def _assert_row(row, assertions):
    for assertion in assertions:
        if row.get(assertion["column"]) != assertion["equals"]:
            raise ValueError(u"SQL 核验断言不匹配：%s" % assertion["column"])


def _assert_json(document, assertions):
    def extract(path):
        current = document
        for part in path.strip("/").split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
                current = current[int(part)]
            else:
                raise ValueError(u"HTTP 断言路径不存在：%s" % path)
        return current
    for assertion in assertions:
        if extract(assertion["path"]) != assertion["equals"]:
            raise ValueError(u"HTTP 核验断言不匹配：%s" % assertion["path"])


def _evaluate(plan, item, stage, result):
    operation = item[stage]
    if plan["targets"][item["target"]]["kind"] in SQL_KINDS:
        rows = result.get("rows") or []
        expected = operation.get("_expectCount", operation.get("_minCount", 1))
        if len(rows) != expected:
            raise ValueError(u"SQL 核验行数不匹配：期望 %d，实际 %d" % (expected, len(rows)))
        for row in rows:
            _assert_row(row, operation.get("assertions") or [])
        return {"count": len(rows), "rows": rows}
    count = _count_rows(result, operation, http=True)
    expected = operation.get("_expectCount", operation.get("_minCount", 1))
    if count != expected:
        raise ValueError(u"HTTP 核验行数不匹配：期望 %d，实际 %d" % (expected, count))
    _assert_json(result.get("json"), operation.get("assertions") or [])
    return {"count": count, "resourceId": result.get("resourceId") or ""}


def _execute(plan, item, stage, marker, timeout=None):
    target = _target(plan, item)
    operation = _operation(item, stage)
    resolved = _resolve_value(operation, marker)
    if target["kind"] == "http":
        headers = dict(target.get("headersFromEnv") or {})
        headers.update(resolved.get("headers") or {})
        resolved["headers"] = headers
        if stage == "cleanup" and resolved.get("pathTemplate"):
            resource_id = item.get("resourceId")
            if not resource_id:
                raise ValueError(u"HTTP cleanup 缺少 resourceId")
            import urllib.parse
            resolved["path"] = resolved["pathTemplate"].replace(
                "{resourceId}", urllib.parse.quote(resource_id, safe=""))
    effective_timeout = item["limits"]["timeoutSeconds"] if timeout is None else min(
        item["limits"]["timeoutSeconds"], float(timeout))
    if effective_timeout <= 0:
        raise ValueError(u"造数总预算已耗尽")
    return dataadapters.execute(target, resolved, marker, effective_timeout)


def _projection(feature_dir, plan, run):
    paths = _paths(feature_dir)
    data_payload = _read(paths["data"])
    probe_payload = _read(paths["probe"])
    if isinstance(probe_payload, list):
        probe_items = probe_payload
        probe_shape = "list"
    elif isinstance(probe_payload, dict):
        probe_items = probe_payload.setdefault("data", [])
        probe_shape = "object"
    else:
        probe_items = []
        probe_shape = "object"
    if not isinstance(data_payload, dict) or not isinstance(data_payload.get("data"), list):
        return
    probe_by_id = {item.get("id"): item for item in probe_items if isinstance(item, dict)}
    for data_item in data_payload["data"]:
        if not isinstance(data_item, dict) or not data_item.get("execution"):
            continue
        data_id = data_item.get("id")
        plan_item = next((item for item in plan["data"] if item["id"] == data_id), None)
        run_item = (run.get("items") or {}).get(data_id)
        if not plan_item or not run_item:
            continue
        state = run_item.get("state")
        if state == "skipped":
            data_item["status"] = "已跳过"
            data_item["reason"] = run_item.get("reason", u"缺少运行环境，跳过造数")
            continue
        if state not in ("verified", "located", "cleaned"):
            continue
        data_item["status"] = "已定位" if state == "located" else "已造"
        data_item["reason"] = ""
        record = probe_by_id.get(data_id)
        if record is None:
            record = {"id": data_id}
            probe_items.append(record)
            probe_by_id[data_id] = record
        if plan_item.get("mode") == "request":
            record["query"] = (plan_item.get("verifyRequest") or {}).get("url", "")
            record["seed"] = "POST %s" % plan_item["request"]["url"]
            record["cleanup"] = ("DELETE %s" % plan_item["cleanupRequest"]["url"]
                                 if plan_item.get("cleanupRequest") else "保留数据")
        else:
            record["query"] = _summary(plan_item["locate"])
            record["seed"] = _summary(plan_item["write"])
            record["cleanup"] = _summary(plan_item["cleanup"])
        record["rows"] = run_item.get("verifyRows", run_item.get("locateRows", 0))
        record["marker"] = plan_item["marker"]
        record["anchor"] = json.dumps(run_item.get("verifyRowsData") or {}, ensure_ascii=False, sort_keys=True)
        record["tried"] = run_item.get("error", "")
        record["engine"] = {
            "planId": plan["planId"], "planHash": plan["planHash"], "runId": run["runId"],
            "state": state, "verifiedAt": run_item.get("verifiedAt", ""),
            "verifyRows": run_item.get("verifyRows", 0),
            "cleanupState": run_item.get("cleanupState", ""),
        }
    if probe_shape == "object":
        _write(paths["probe"], {"data": probe_items} if probe_payload is None else probe_payload)
    else:
        _write(paths["probe"], probe_items)
    _write(paths["data"], data_payload)


def _summary(operation):
    kind = operation.get("kind")
    action = dataadapters.operation_action(kind)
    if action == "sql.insert":
        return "INSERT INTO %s (%s) VALUES /* %d rows */" % (
            operation.get("table"), ", ".join(operation.get("columns") or []), len(operation.get("values") or []))
    if action == "sql.select":
        return "SELECT %s FROM %s WHERE %s" % (
            ", ".join((operation.get("columns") or []) + [a.get("as", "") for a in operation.get("aggregates") or []]),
            operation.get("table"), json.dumps(operation.get("where") or {}, ensure_ascii=False, sort_keys=True))
    if action == "sql.delete":
        return "DELETE FROM %s WHERE %s" % (operation.get("table"), json.dumps(operation.get("where") or {}, ensure_ascii=False, sort_keys=True))
    if kind == "http.request":
        return "%s %s" % (operation.get("method"), operation.get("pathTemplate") or operation.get("path"))
    return kind or ""


def start_run(feature_dir, plan_id, approval_id):
    plan = load_plan(feature_dir, plan_id)
    _validate_current_targets(feature_dir, plan)
    paths = _paths(feature_dir)
    with safewrite.file_lock(paths["lock"], timeout=5):
        execution = _read(paths["execution"]) or {}
        if execution.get("status") in ACTIVE_STATES:
            raise ValueError(u"已有未完成的造数 run，请先 status/verify/cleanup")
        approval = _consume_approval_locked(feature_dir, approval_id, "seed", plan)
        run_id = "datarun-" + uuid.uuid4().hex[:16]
        run = {
            "runId": run_id, "planId": plan["planId"], "planHash": plan["planHash"],
            "approvalId": approval["approvalId"], "status": "running",
            "cleanupState": "pending", "startedAt": _now(), "updatedAt": _now(),
            "sealed": False, "items": {}, "events": [],
            # **计划快照** —— 清理 / 核验按它走，不依赖当前的 data-plan.json。
            # 没有它，改一次 test-data.json 就会把旧 run 的清理路径锁死。
            "planSnapshot": plan,
        }
        _event(run, "run_started")
        _save_run(feature_dir, run)
    deadline = time.monotonic() + plan["budget"]["totalSeconds"]
    for plan_item in plan["data"]:
        def execute_stage(stage):
            return _execute(plan, plan_item, stage, plan_item["marker"],
                            timeout=deadline - time.monotonic())
        run = _load_run(feature_dir, run_id)
        item_state = {"state": "planned", "attempts": 0, "resourceId": ""}
        run["items"][plan_item["id"]] = item_state
        _event(run, "item_started", itemId=plan_item["id"])
        _save_run(feature_dir, run)
        try:
            target = plan["targets"][plan_item["target"]]
            if target["kind"] in SQL_KINDS and not jdbcdata.available():
                item_state.update({"state": "skipped", "cleanupState": "not-needed",
                                   "reason": u"当前环境缺少 Java（需要 java 与 javac），跳过数据库造数"})
                _event(run, "item_skipped", itemId=plan_item["id"], reason="no_java")
                _save_run(feature_dir, run)
                _projection(feature_dir, plan, run)
                continue
            if plan_item.get("mode") == "request":
                target = plan["targets"][plan_item["target"]]
                write_result = httpdata.execute(
                    target, plan_item["request"], plan_item["marker"],
                    plan_item["limits"]["timeoutSeconds"])
                item_state["writeObserved"] = {
                    key: value for key, value in write_result.items() if key != "json"}
                if plan_item.get("verifyRequest"):
                    verify_result = httpdata.execute(
                        target, plan_item["verifyRequest"], plan_item["marker"],
                        plan_item["limits"]["timeoutSeconds"], "GET")
                    count = _count_rows(verify_result, plan_item["verifyRequest"], http=True)
                    if count != 1:
                        raise ValueError(u"HTTP 核验命中数不匹配：期望 1，实际 %d" % count)
                item_state.update({
                    "state": "verified", "verifyRows": 1, "verifyRowsData": {"count": 1},
                    "verifiedAt": _now(),
                    "cleanupState": "pending" if plan_item.get("cleanupRequest") else "retained"})
                _event(run, "item_verified", itemId=plan_item["id"], rows=1)
                _save_run(feature_dir, run)
                _projection(feature_dir, plan, run)
                continue
            marker_result = execute_stage("verify")
            marker_count = _count_rows(marker_result, plan_item["verify"],
                                       http=plan["targets"][plan_item["target"]]["kind"] == "http")
            if marker_count:
                marker_eval = _evaluate(plan, plan_item, "verify", marker_result)
                item_state.update({"state": "verified", "verifyRows": marker_eval["count"],
                                   "verifyRowsData": marker_eval, "verifiedAt": _now(),
                                   "cleanupState": "pending"})
                _event(run, "existing_marker_verified", itemId=plan_item["id"])
            else:
                locate_result = execute_stage("locate")
                locate_count = _count_rows(locate_result, plan_item["locate"],
                                           http=plan["targets"][plan_item["target"]]["kind"] == "http")
                if locate_count:
                    locate_eval = _evaluate(plan, plan_item, "locate", locate_result)
                    item_state.update({"state": "located", "locateRows": locate_eval["count"],
                                       "verifyRows": locate_eval["count"], "verifyRowsData": locate_eval,
                                       "verifiedAt": _now(), "cleanupState": "not-needed"})
                    _event(run, "existing_data_located", itemId=plan_item["id"], rows=locate_eval["count"])
                else:
                    item_state["state"] = "write_intent"
                    item_state["attempts"] = 1
                    _event(run, "write_intent", itemId=plan_item["id"], attempt=1,
                           operationId=uuid.uuid4().hex, marker=plan_item["marker"])
                    _save_run(feature_dir, run)
                    write_result = execute_stage("write")
                    item_state["writeObserved"] = {key: value for key, value in write_result.items() if key != "json"}
                    if write_result.get("resourceId"):
                        item_state["resourceId"] = write_result["resourceId"]
                    _event(run, "write_observed", itemId=plan_item["id"])
                    _save_run(feature_dir, run)
                    verify_result = execute_stage("verify")
                    verify_eval = _evaluate(plan, plan_item, "verify", verify_result)
                    item_state.update({"state": "verified", "verifyRows": verify_eval["count"],
                                       "verifyRowsData": verify_eval, "verifiedAt": _now(),
                                       "cleanupState": "pending"})
                    _event(run, "item_verified", itemId=plan_item["id"], rows=verify_eval["count"])
        except Exception as error:
            wrote = item_state.get("state") in ("write_intent", "unknown") or item_state.get("writeObserved")
            item_state.update({"state": "unknown" if wrote else "failed",
                               "error": u"写入结果不确定：%s" % error if wrote else str(error)})
            _event(run, "write_unknown" if wrote else "item_failed", itemId=plan_item["id"])
            _save_run(feature_dir, run)
            _fail_run(feature_dir, run, unknown=wrote)
            return run
        _save_run(feature_dir, run)
        _projection(feature_dir, plan, run)
    run = _load_run(feature_dir, run_id)
    skipped = sorted(key for key, value in run["items"].items() if value.get("state") == "skipped")
    run["skippedItems"] = skipped
    if skipped and len(skipped) == len(run["items"]):
        run["status"] = "skipped"
        run["cleanupState"] = "not-needed"
        _event(run, "run_skipped")
    else:
        run["status"] = "succeeded"
        run["cleanupState"] = "pending"
        _event(run, "run_succeeded")
    run["sealed"] = True
    _save_run(feature_dir, run)
    _projection(feature_dir, plan, run)
    return run


def _fail_run(feature_dir, run, unknown=False):
    run["status"] = "unknown" if unknown else "failed"
    run["sealed"] = not unknown
    _event(run, "run_unknown" if unknown else "run_failed")
    _save_run(feature_dir, run)


def verify_run(feature_dir, run_id):
    run = _load_run(feature_dir, run_id)
    plan = _plan_for_run(feature_dir, run)
    if run.get("status") == "cleaned":
        return run
    for plan_item in plan["data"]:
        item = (run.get("items") or {}).get(plan_item["id"])
        if not item or item.get("state") not in ("unknown", "verified", "write_intent"):
            continue
        try:
            result = _execute(plan, plan_item, "verify", plan_item["marker"])
            evaluated = _evaluate(plan, plan_item, "verify", result)
            item.update({"state": "verified", "verifyRows": evaluated["count"],
                         "verifyRowsData": evaluated, "verifiedAt": _now(),
                         "cleanupState": "pending", "error": ""})
            _event(run, "item_reverified", itemId=plan_item["id"])
        except Exception as error:
            item.update({"state": "unknown", "error": u"核验仍未通过：%s" % error})
            _event(run, "item_still_unknown", itemId=plan_item["id"])
    states = [item.get("state") for item in run.get("items", {}).values()]
    if states and all(state in ("verified", "located") for state in states):
        run["status"] = "succeeded"
        run["cleanupState"] = "pending"
        run["sealed"] = True
        _event(run, "run_reverified")
    else:
        run["status"] = "unknown"
        run["sealed"] = False
    _save_run(feature_dir, run)
    _projection(feature_dir, plan, run)
    return run


def cleanup_run(feature_dir, run_id, approval_id):
    run = _load_run(feature_dir, run_id)
    # **清理按 run 自带的计划快照走** —— 当前 data-plan.json 换了也不影响。
    plan = _plan_for_run(feature_dir, run)
    _consume_approval(feature_dir, approval_id, "cleanup", plan, run_id)
    if run.get("status") == "cleaning":
        # **从 cleaning 状态续跑** —— 上一次清理中途断了（会话中断 / 进程被杀）。
        # 清理本身是幂等的（按 marker 复查 → 删除 → 再复查），续跑天然安全。
        _event(run, "cleanup_resumed")
    else:
        run["status"] = "cleaning"
        run["cleanupState"] = "cleaning"
        run["sealed"] = False
        _event(run, "cleanup_started")
    _save_run(feature_dir, run)
    for plan_item in plan["data"]:
        item = (run.get("items") or {}).get(plan_item["id"])
        if not item or item.get("state") in ("located", "skipped"):
            continue
        cleanup_record = item.get("cleanup")
        if item.get("state") == "cleaned" and isinstance(cleanup_record, dict) \
                and cleanup_record.get("remainingRows") == 0:
            # **已经清干净了** —— 续跑时不用再查一遍。
            continue
        if plan_item.get("mode") == "request":
            target = plan["targets"][plan_item["target"]]
            if not plan_item.get("cleanupRequest"):
                item.update({"cleanupState": "retained", "retained": True})
                _save_run(feature_dir, run)
                continue
            try:
                pre = httpdata.execute(target, plan_item["verifyRequest"], plan_item["marker"],
                                       plan_item["limits"]["timeoutSeconds"], "GET")
                pre_count = _count_rows(pre, plan_item["verifyRequest"], http=True)
                if pre_count > 1:
                    raise ValueError(u"清理前 marker 命中数超过批准范围")
                deleted = 0
                if pre_count:
                    result = httpdata.execute(target, plan_item["cleanupRequest"], plan_item["marker"],
                                              plan_item["limits"]["timeoutSeconds"], "DELETE")
                    deleted = 1 if result.get("status") else 0
                remaining = httpdata.execute(target, plan_item["verifyRequest"], plan_item["marker"],
                                             plan_item["limits"]["timeoutSeconds"], "GET")
                if _count_rows(remaining, plan_item["verifyRequest"], http=True) != 0:
                    raise ValueError(u"清理后仍有匹配数据")
                item.update({"state": "cleaned", "cleanupState": "cleaned",
                             "cleanup": {"preCount": pre_count, "deletedRows": deleted, "remainingRows": 0}})
            except Exception as error:
                item.update({"state": "cleanup_failed", "cleanupState": "cleanup_failed",
                             "cleanupError": str(error)})
                run.update({"status": "cleanup_failed", "cleanupState": "cleanup_failed", "sealed": False})
                _save_run(feature_dir, run)
                _projection(feature_dir, plan, run)
                return run
            _save_run(feature_dir, run)
            continue
        try:
            pre_result = _execute(plan, plan_item, "verify", plan_item["marker"])
            pre_count = _count_rows(pre_result, plan_item["verify"],
                                    http=plan["targets"][plan_item["target"]]["kind"] == "http")
            if pre_count > plan_item["limits"]["maxRows"]:
                raise ValueError(u"清理前 marker 行数超过批准范围")
            deleted = 0
            if pre_count:
                _event(run, "cleanup_intent", itemId=plan_item["id"], preCount=pre_count)
                _save_run(feature_dir, run)
                result = _execute(plan, plan_item, "cleanup", plan_item["marker"])
                deleted = int(result.get("affectedRows", 1 if result.get("status") else 0))
            remaining_result = _execute(plan, plan_item, "verify", plan_item["marker"])
            remaining = _count_rows(remaining_result, plan_item["verify"],
                                    http=plan["targets"][plan_item["target"]]["kind"] == "http")
            if remaining != 0:
                raise ValueError(u"清理后仍有 %d 行" % remaining)
            item.update({"state": "cleaned", "cleanupState": "cleaned",
                         "cleanup": {"preCount": pre_count, "deletedRows": deleted, "remainingRows": 0}})
            _event(run, "item_cleaned", itemId=plan_item["id"], **item["cleanup"])
        except Exception as error:
            item.update({"state": "cleanup_failed", "cleanupState": "cleanup_failed",
                         "cleanupError": str(error)})
            _event(run, "cleanup_failed", itemId=plan_item["id"])
            _save_run(feature_dir, run)
            run["status"] = "cleanup_failed"
            run["cleanupState"] = "cleanup_failed"
            run["sealed"] = False
            _save_run(feature_dir, run)
            _projection(feature_dir, plan, run)
            return run
        _save_run(feature_dir, run)
    retained = any(item.get("cleanupState") == "retained" for item in run["items"].values())
    run["status"] = "retained" if retained else "cleaned"
    run["cleanupState"] = "retained" if retained else "cleaned"
    run["sealed"] = True
    _event(run, "run_retained" if retained else "run_cleaned")
    _save_run(feature_dir, run)
    _projection(feature_dir, plan, run)
    return run


def list_runs(feature_dir, only_residual=False):
    """列出本 feature 下所有造数 run（按开始时间排序）。

    **「残留」= 数据可能还留在库里** —— ``succeeded``（造完待清理）、
    ``unknown``（结果不确定）、``cleaning``（清理到一半）、``cleanup_failed``
    （清理失败）都算；``cleaned``（清干净了）与 ``failed``（压根没写进去）
    不算。

    宿主侧想知道「这次测试有没有留下垃圾数据」，查这个就行 ——
    **不用碰数据库**。
    """
    directory = _paths(feature_dir)["runs"]
    if not os.path.isdir(directory):
        return []
    runs = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    for name in names:
        if not name.endswith(".json"):
            continue
        payload = _read(os.path.join(directory, name))
        if not isinstance(payload, dict):
            continue
        status = payload.get("status") or ""
        items = payload.get("items") or {}
        nothing_written = bool(items) and all(
            item.get("state") == "skipped" for item in items.values())
        runs.append({
            "runId": payload.get("runId") or name[:-5],
            "planId": payload.get("planId") or "",
            "status": status,
            "cleanupState": payload.get("cleanupState") or "",
            "startedAt": payload.get("startedAt") or "",
            "updatedAt": payload.get("updatedAt") or "",
            "items": len(payload.get("items") or {}),
            "residual": (status not in CLEANED_STATES and status not in ("failed", "skipped")
                         and not nothing_written),
            "skipped": sum(1 for item in items.values() if item.get("state") == "skipped"),
        })
    runs.sort(key=lambda item: item.get("startedAt") or "")
    if only_residual:
        runs = [item for item in runs if item.get("residual")]
    return runs


def residual_runs(feature_dir):
    """**造数残留** —— 还没清干净的 run（数据可能还留在库里）。"""
    return list_runs(feature_dir, only_residual=True)


def status(feature_dir):
    paths = _paths(feature_dir)
    plan = _read(paths["plan"])
    execution = _read(paths["execution"]) or {}
    approvals = _approval_payload(feature_dir).get("approvals", [])
    runs = list_runs(feature_dir)
    residual = [item for item in runs if item.get("residual")]
    return {
        "planId": plan.get("planId") if isinstance(plan, dict) else "",
        "planHash": plan.get("planHash") if isinstance(plan, dict) else "",
        "execution": execution,
        "approvals": [{key: record.get(key) for key in
                       ("approvalId", "operation", "planId", "runId", "approvedAt", "expiresAt", "consumedAt", "invalidatedAt")}
                      for record in approvals],
        # **新增字段**：本 feature 下的造数 run 与其中的残留（数据可能还在库里）。
        "runs": runs,
        "residualRuns": [item.get("runId") for item in residual],
    }

