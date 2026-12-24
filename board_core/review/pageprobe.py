# -*- coding: utf-8 -*-
"""**页面实测事实与造数声明的对账** —— 「造的值」必须等于「页面实际在用的值」。

## 要解决的两个坑

1. **造的数据在前端页面没有该筛选项** —— 造数时凭印象写了字段与取值，
   页面那一栏根本没有这个条件（或者字段名不是前端请求参数名），
   造完一查就是空。
2. **造的是枚举，页面上显示中文** —— 库里存 ``"01"``，页面上显示「在职」，
   下拉框提交的是 ``"01"``。按中文去造，页面永远筛不出来。

## 事实从哪来

**登录后把页面真实发的那次请求记下来**（数据阶段做，不用等到浏览器阶段）：

- ``pageRequest`` —— 页面实际发出的请求：``path`` / ``method`` / ``params``
  （**参数值就是页面真正在用的枚举码**）；
- ``filterOptions`` —— 登录人**看得见**的筛选选项：
  ``{"status": [{"value": "01", "label": "在职"}]}``。

**「看得见的选项」就是登录人的数据范围** —— 机构下拉里只有登录人有权
看到的机构；造数据用了一个下拉里没有的机构，页面就查不到。

## 对账规则（确定性，不看模型自觉）

**先分清三套命名空间** —— 这是插件自己踩过的坑：

- **库层**（写进数据库那一行的）：``field``（库表列名，如 ``cust_group_cd``）
  与 ``value``（库里存的值，如 ``大众合计``）。造数引擎按这两个字段写行
  （见 ``dataexec.py``）。
- **页面请求层**（浏览器里那个下拉框发出的参数）：``param``（前端请求参数名，
  如 ``custGroupCd``）与可选的 ``pageValue``（页面实际提交的枚举码，
  如 ``customerGroup``）。
- **页面显示层**（页面上给人看的中文）：``label``（如「客群」）。

**库里存的值和页面上的值本来就不相等**（实测：库里 ``cust_group_cd``
存中文枚举，页面 Tab 叫「客群」，接口传英文枚举码）——
所以**拿库层 ``value`` 去比页面取值，必然报错**（实测踩过，
同一个数据项被反复点名 4 次）。规则因此改成：

- 声明了 ``frontendFilters[].param``（前端请求参数名）→ **必须在
  ``pageRequest.params`` 里出现** —— 否则就是「页面上没有这个筛选项」；
- **页面层取值** → **必须在该参数实际取值集合里**（``params`` 里的值 ∪
  ``filterOptions`` 里的 ``value``）—— 否则就是「造的值页面上筛不出来」。
  判定：声明了 ``pageValue`` 就以它为准；没声明时 ``value`` 或 ``label``
  任一命中即算对（页面确实有直接把中文当参数值传的写法）；
- 声明了 ``label``（页面显示的中文）→ **必须与 ``filterOptions`` 里该值的
  标签一致** —— 否则就是「枚举与中文对不上」；
- ``filterQuery``（带筛选条件的只读查询）→ **必须同时出现库层的该字段与
  该取值**（``field`` / ``value``）—— 否则那条查询根本没带条件，
  ``filterRows`` 说明不了任何事。

只用标准库，**要求 Python 3.7+**。
"""

import json
import os

from .safewrite import to_text

# 数据项状态里「已经有数据了」的两种 —— 这两种才需要对账
STATUS_READY = u"已造"
STATUS_LOCATED = u"已定位"


def _read_json(path):
    try:
        if not os.path.isfile(path):
            return None
        handle = open(path, "rb")
        try:
            return json.loads(handle.read().decode("utf-8", "replace"))
        finally:
            handle.close()
    except Exception:
        return None


def _review_path(feature_dir, *parts):
    return os.path.join(feature_dir, "review", *parts)


def read_data_items(feature_dir):
    """``review/test-data.json`` 的数据项 → 列表。"""
    payload = _read_json(_review_path(feature_dir, "test-data.json"))
    if not isinstance(payload, dict):
        return []
    items = payload.get("data")
    return items if isinstance(items, list) else []


def read_probe_records(feature_dir):
    """``review/evidence/data-probe.json`` 的记录 → ``{id: record}``。"""
    payload = _read_json(_review_path(feature_dir, "evidence", "data-probe.json"))
    records = {}
    raw = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(payload, list):
        raw = payload
    if not isinstance(raw, list):
        return records
    for item in raw:
        if not isinstance(item, dict):
            continue
        data_id = to_text(item.get("id") or u"").strip()
        if data_id:
            records[data_id] = item
    return records


def _scalar_text(value):
    if value is None:
        return u""
    if isinstance(value, bool):
        return u"true" if value else u"false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return u""


def _declared_filters(item):
    """数据项声明的 ``frontendFilters`` → 列表（字段缺失返回空）。"""
    filters = item.get("frontendFilters")
    return filters if isinstance(filters, list) else []


def observed_values(record, param):
    """某个前端参数在实测里出现过的所有取值 → ``set[str]``。"""
    values = set()
    request = record.get("pageRequest")
    if isinstance(request, dict):
        params = request.get("params")
        if isinstance(params, dict) and param in params:
            value = params.get(param)
            if isinstance(value, (list, tuple)):
                for element in value:
                    text = _scalar_text(element)
                    if text:
                        values.add(text)
            else:
                text = _scalar_text(value)
                if text:
                    values.add(text)
    options = record.get("filterOptions")
    if isinstance(options, dict):
        for entry in options.get(param) or []:
            if not isinstance(entry, dict):
                continue
            text = _scalar_text(entry.get("value"))
            if text:
                values.add(text)
    return values


def observed_labels(record, param, value):
    """某个取值对应的页面显示标签 → ``set[str]``。"""
    labels = set()
    options = record.get("filterOptions")
    if not isinstance(options, dict):
        return labels
    for entry in options.get(param) or []:
        if not isinstance(entry, dict):
            continue
        if _scalar_text(entry.get("value")) != value:
            continue
        label = _scalar_text(entry.get("label"))
        if label:
            labels.add(label)
    return labels


def request_params(record):
    """实测请求的参数名集合。"""
    request = record.get("pageRequest")
    if not isinstance(request, dict):
        return set()
    params = request.get("params")
    return set(params) if isinstance(params, dict) else set()


# ── 请求路径归一化、用例参数、按路径归组的实测事实 ──────────────────────
#
# 这一段是**共享的**：``preflight`` 用它核版本回归测试用例参数（跑之前拦假绿），
# ``probe`` 用它判断「探针返回空」与「数据阶段说有数据」是不是矛盾事实。
# 放在本模块的理由：本模块只依赖 ``json`` / ``os`` / ``safewrite``，
# ``probe`` 与 ``preflight`` 都能安全 import，不构成循环依赖。


def norm_request_path(value):
    """请求路径归一化（去查询串与锚点、去尾斜杠、忽略大小写）—— 用来配对。"""
    text = to_text(value or u"").strip()
    if not text:
        return u""
    for separator in (u"?", u"#"):
        if separator in text:
            text = text.split(separator, 1)[0]
    if len(text) > 1 and text.endswith(u"/"):
        text = text[:-1]
    return text.lower()


def case_request_params(item):
    """用例实际会打出去的参数 → ``{参数名: [值文本, ...]}``。

    只取两处：``body`` 的**顶层**字段，以及 ``path`` 上的查询串。
    嵌套结构不猜 —— 页面提交的筛选参数基本都在顶层。
    """
    params = {}
    source = item if isinstance(item, dict) else {}

    def _add(name, value):
        name = to_text(name or u"").strip()
        text = _scalar_text(value)
        if name and text:
            params.setdefault(name, []).append(text)

    body = source.get("body")
    if isinstance(body, dict):
        for key, value in body.items():
            if isinstance(value, (list, tuple)):
                for element in value:
                    _add(key, element)
            elif not isinstance(value, dict):
                _add(key, value)
    path = to_text(source.get("path") or u"")
    if u"?" in path:
        query = path.split(u"?", 1)[1].split(u"#", 1)[0]
        try:
            from urllib.parse import unquote  # Python 3
        except ImportError:  # pragma: no cover - Python 2
            from urllib import unquote  # noqa: F401
        for pair in query.split(u"&"):
            if not pair:
                continue
            name, _sep, raw = pair.partition(u"=")
            try:
                _add(unquote(name), unquote(raw))
            except Exception:
                _add(name, raw)
    return params


def _probe_records(feature_dir):
    """``review/evidence/data-probe.json`` → ``{数据 id: 记录}``（容错读，不报问题）。

    口径与 ``preflight._read_probe_records`` 一致：``id`` 必须是非空字符串、
    **重复 id 不以后值覆盖前值**；坏记录直接跳过（问题由前置检查那边点名）。
    """
    payload = _read_json(os.path.join(feature_dir, "review", "evidence",
                                      "data-probe.json"))
    items = []
    if isinstance(payload, dict):
        items = payload.get("data")
    elif isinstance(payload, list):
        items = payload
    if not isinstance(items, list):
        return {}
    records = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        data_id = raw_id.strip()
        if data_id in records:
            continue
        records[data_id] = item
    return records


def _data_items(feature_dir):
    """``review/test-data.json`` 的数据项 → ``{数据 id: 数据项}``。"""
    payload = _read_json(os.path.join(feature_dir, "review", "test-data.json"))
    items = payload.get("data") if isinstance(payload, dict) else None
    result = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        if isinstance(raw_id, str) and raw_id.strip():
            result.setdefault(raw_id.strip(), item)
    return result


def ab_request_facts(feature_dir):
    """**按归一化路径归组的页面实测事实** → ``{path: {...}}``。

    每个桶四个键：

    ============== ==========================================================
    键             含义
    ============== ==========================================================
    ``options``    ``filterOptions`` 里的可选值（**封闭集合**，只有枚举型参数有）
    ``observed``   实测取值 = ``pageRequest.params`` 的值 ∪ ``filterOptions`` 的值
    ``declared``   数据阶段**验证过查得到数据**的取值 —— 只取「已造 / 已定位」
                   数据项的 ``frontendFilters[].param/pageValue``（页面请求层取值；
                   没声明 ``pageValue`` 时退回 ``value``）
    ``ids``        这条路径背后是哪些数据 id
    ============== ==========================================================

    **没有实测路径的记录直接跳过**（没法配对就不猜）；没有 ``data-probe.json``
    返回空字典 —— 没有事实可比时调用方应当不判。
    """
    facts = {}
    records = _probe_records(feature_dir)
    if not records:
        return facts
    items_by_id = _data_items(feature_dir)
    for data_id, record in records.items():
        request = record.get("pageRequest")
        request = request if isinstance(request, dict) else {}
        options = record.get("filterOptions")
        options = options if isinstance(options, dict) else {}
        path = norm_request_path(request.get("path"))
        if not path:
            continue
        bucket = facts.setdefault(path, {"options": {}, "observed": {},
                                         "declared": {}, "ids": []})
        bucket["ids"].append(data_id)
        for name in set(options) | request_params(record):
            bucket["observed"].setdefault(name, set()).update(
                observed_values(record, name))
        for name in options:
            values = set()
            for option in options.get(name) or []:
                if not isinstance(option, dict):
                    continue
                text = _scalar_text(option.get("value"))
                if text:
                    values.add(text)
            if values:
                bucket["options"].setdefault(name, set()).update(values)
        item = items_by_id.get(data_id) or {}
        status = to_text(item.get("status") or u"").strip()
        if status not in (STATUS_READY, STATUS_LOCATED):
            # 「不可造 / 环境无数据」那几类没有可对齐的取值。
            continue
        for entry in item.get("frontendFilters") or []:
            if not isinstance(entry, dict):
                continue
            param = to_text(entry.get("param") or u"").strip()
            # **页面层取值** —— 探针打的是页面那条请求，比的是页面提交的值，
            # 不是库里存的值（两者本来就不必相等）。
            #
            # ``label`` 是**页面显示层**（给人看的中文），不是请求值 ——
            # 它不放进 ``declared``：版本回归测试用例提交的是枚举码，拿显示中文去放行
            # 会把「用例参数与数据不匹配」放过去。
            value = _scalar_text(entry.get("pageValue")) \
                or _scalar_text(entry.get("value"))
            if param and value:
                bucket["declared"].setdefault(param, set()).add(value)
    return facts


def _query_mentions(query, field, value):
    """查询语句里有没有同时出现这个字段与这个取值。"""
    text = to_text(query or u"")
    if not text:
        return False
    if field and field not in text:
        return False
    if value:
        return value in text
    return bool(field)


def check_item(item, record, require_query=False, check_status=True):
    """一条数据项 ↔ 它的实测记录 → 问题列表（``{"level","message","fix"}``）。

    **只对账「已经有数据」的状态** —— 没造出来的数据本来就不该有实测值。

    ``require_query`` —— 是否要求 ``filterQuery`` 也带上筛选条件。
    **造数前（plan 阶段）不要求** —— 那时数据还没造、带条件的查询还没跑；
    **收尾（前置检查）要求** —— 那时 ``filterRows`` 得证明「页面上筛得到」。

    ``check_status`` —— 是否只查「已造 / 已定位」的数据项。
    **plan 阶段传 False** —— 那时数据还没造、状态还是空的，
    但**声明本身就该先对账**（否则错误口径会一路带到写入）。
    """
    problems = []
    data_id = to_text(item.get("id") or u"").strip() or u"(未命名)"
    status = to_text(item.get("status") or u"").strip()
    if check_status and status not in (STATUS_READY, STATUS_LOCATED):
        return problems
    filters = _declared_filters(item)
    if not filters:
        return problems

    if not isinstance(record, dict):
        problems.append({
            "level": u"error",
            "message": u"数据 %s 声明了前端筛选项，却没有实测记录 —— "
                       u"「页面上到底有哪些筛选项、实际提交的值是什么」"
                       u"必须先登录看一次并记下来。" % data_id,
            "fix": u"在 review/evidence/data-probe.json 里给 %s 补 pageRequest "
                   u"（页面实际发出的请求与参数）与 filterOptions"
                   u"（登录人看得见的选项）。" % data_id,
        })
        return problems

    has_request = isinstance(record.get("pageRequest"), dict)
    has_options = isinstance(record.get("filterOptions"), dict)
    if not has_request and not has_options:
        problems.append({
            "level": u"error",
            "message": u"数据 %s 的实测记录里既没有 pageRequest 也没有 filterOptions —— "
                       u"没有实测事实就无法核对「造的值页面上筛不筛得出来」。" % data_id,
            "fix": u"在 review/evidence/data-probe.json 里给 %s 补 pageRequest 与 "
                   u"filterOptions（登录后打开页面、提交一次筛选，把请求参数与"
                   u"看得见的选项记下来）。" % data_id,
        })
        return problems

    params = request_params(record)
    query = to_text(record.get("filterQuery") or u"").strip()

    for entry in filters:
        if not isinstance(entry, dict):
            continue
        field = to_text(entry.get("field") or u"").strip()
        param = to_text(entry.get("param") or u"").strip()
        value = _scalar_text(entry.get("value"))
        label = to_text(entry.get("label") or u"").strip()
        #: **页面实际提交的那个值** —— 与库层的 ``value`` 不是一回事。
        page_value = _scalar_text(entry.get("pageValue"))

        if not param:
            problems.append({
                "level": u"warn",
                "message": u"数据 %s 的筛选项「%s」没写 param（前端请求参数名）—— "
                           u"没法核对页面上到底传的是哪个字段。" % (data_id, field),
                "fix": u"给 frontendFilters 的这一项补 param：页面请求里那个参数的"
                       u"名字（如 status）。",
            })
            continue

        if has_request and param not in params:
            problems.append({
                "level": u"error",
                "message": u"数据 %s 声明的筛选项 param「%s」在页面实测请求里**没出现过**"
                           u"（实测参数：%s）—— 页面上就没有这个筛选项，"
                           u"按它造的数据页面筛不出来。"
                           % (data_id, param,
                              u"、".join(sorted(params)) or u"（空）"),
                "fix": u"改成页面上真实存在的筛选项；或者登录后打开页面、"
                       u"提交一次筛选，把真实请求参数记进 pageRequest.params。",
            })
            continue

        observed = observed_values(record, param)
        # **三套命名空间，不能混着比**：
        #
        # - ``field`` / ``value`` —— **库层**：表列名与库里存的值；
        # - ``param`` / ``pageValue`` —— **页面请求层**：前端参数名与实际提交的值；
        # - ``label`` —— **页面显示层**：页面上给人看的中文。
        #
        # 实测取值（``observed``）来自请求参数与选项的 ``value`` —— 属于
        # **页面请求层**。所以对齐时先认 ``pageValue``（页面实际提交的枚举码）；
        # 没声明 ``pageValue`` 时，``value`` 与 ``label`` 任一命中也算数
        # （页面确实有直接把中文当参数值的写法）。
        #
        # **为什么不能直接拿库层 value 比**：库里存中文枚举、页面显示另一个中文、
        # 接口传英文枚举码 —— 三者本来就不相等（实测：同一个数据项因此被
        # 前置检查反复点名 4 次，agent 只能把映射写进 SQL 注释硬凑）。
        page_candidates = ([page_value] if page_value
                           else [text for text in (value, label) if text])
        matched_value = ""
        for candidate in page_candidates:
            if candidate in observed:
                matched_value = candidate
                break
        checked_value = matched_value
        if observed and page_candidates and not matched_value:
            if page_value:
                problems.append({
                    "level": u"error",
                    "message": u"数据 %s 的筛选项 %s=%s 不在页面实测取值里"
                               u"（实测取值：%s）—— 页面上筛不出这条数据。"
                               % (data_id, param, page_value,
                                  u"、".join(sorted(observed)) or u"（空）"),
                    "fix": u"用页面实际提交的值（``pageValue``）或页面上显示的中文"
                           u"（``label``）来对齐；``value`` 写的是**库里存的值**，"
                           u"它和页面取值本来就不必相等。",
                })
            else:
                problems.append({
                    "level": u"error",
                    "message": u"数据 %s 的筛选项 %s=%s 不在页面实测取值里"
                               u"（实测取值：%s）—— 库里存的值页面筛不出来。"
                               % (data_id, param,
                                  u"、".join(page_candidates),
                                  u"、".join(sorted(observed)) or u"（空）"),
                    "fix": u"用页面实际提交的值造数（实测取值里的那个）；"
                           u"页面显示中文时用中文标签 + 对应枚举码一起声明；"
                           u"也可以补 ``pageValue``（页面实际提交的值）。",
                })
            continue

        if label:
            # **用页面层取值去查实测标签** —— 库里存的值与页面取值不必相等。
            labels = observed_labels(record, param, checked_value)
            if labels and label not in labels:
                problems.append({
                    "level": u"error",
                    "message": u"数据 %s 的筛选项 %s 的标签「%s」与页面上显示的"
                               u"「%s」对不上 —— 枚举码与中文描述没对上。"
                               % (data_id, param, label,
                                  u"、".join(sorted(labels))),
                    "fix": u"按页面上显示的中文写 label；``value`` 写库里存的值，"
                           u"页面实际提交的那个枚举码写 ``pageValue``。",
                })

        if field and value and query and require_query \
                and not _query_mentions(query, field, value):
            problems.append({
                "level": u"error",
                "message": u"数据 %s 的 filterQuery 里没同时出现库层字段 %s 与库层取值 %s —— "
                           u"那条查询根本没带这个条件，filterRows 说明不了"
                           u"「页面上筛得到」。" % (data_id, field, value),
                "fix": u"filterQuery 写成带上**库层**该字段与取值的那次查询"
                       u"（如 select count(*) from staff where status='01'）；"
                       u"``field``/``value`` 是库表列名与库里存的值，"
                       u"不是页面的参数名与页面显示的中文。",
            })
    return problems


def check_data_items(feature_dir, require_query=True):
    """全部数据项 ↔ 实测记录 → 问题列表。"""
    problems = []
    records = read_probe_records(feature_dir)
    for item in read_data_items(feature_dir):
        if not isinstance(item, dict):
            continue
        data_id = to_text(item.get("id") or u"").strip()
        problems.extend(check_item(item, records.get(data_id),
                                   require_query=require_query))
    return problems


def validate_for_plan(items, records):
    """造数引擎 plan 阶段的硬校验 → 抛 ``ValueError``。

    **plan 阶段就该拦住** —— 数据已经造进去再发现筛不出来，清理成本更高。

    **plan 阶段不要求 ``filterQuery``** —— 那时数据还没造，
    带筛选条件的查询还没跑（收尾的前置检查才要求）。

    **plan 阶段不看数据项状态** —— 那时状态还是空的，
    但**声明本身就该先对账**（否则错误口径会一路带到写入）。
    """
    for item in items or []:
        if not isinstance(item, dict):
            continue
        data_id = to_text(item.get("id") or u"").strip()
        problems = check_item(item, (records or {}).get(data_id),
                              require_query=False, check_status=False)
        errors = [problem for problem in problems
                  if problem.get("level") == u"error"]
        if errors:
            raise ValueError(errors[0].get("message") or u"造数声明与页面实测对不上")
