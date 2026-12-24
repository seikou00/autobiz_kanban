#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ElasticSearch 开发规范 · 代码编写门禁 Hook
================================================================
作用：把《ElasticSearch开发规范.md》中的【强制】条款转成硬约束，
      在自研 Agent 平台写入 / 编辑文件时直接拦截违规代码。

输入协议（参考 check-secret.py）：
    stdin 一行 JSON：
    {
      "tool_input": {
        "content":   "Write 工具的完整新文件内容",
        "newString": "Edit 工具的新字符串",
        "filePath":  "目标文件路径"
      }
    }
    兼容下划线写法：new_string / new_str / file_path / path / toolInput

退出码：
    0   放行
    2   拦截，拦截原因打印到 stdout（平台展示给 Agent / 用户）

覆盖规则（对应规范章节）：
    R1  §2  严禁一次 bulk 请求向多个索引模板写入
            · Java: BulkRequest.add(...) 引入第二个索引 / 集合式入参
            · Python: bulk/streaming_bulk/parallel_bulk 携带多个 _index
    R2  §3  分桶聚合规模约束：单次分桶数 <= 5000
            （数据规模 <= 1000000 属运行时约束，给出提示无法静态判定）
    R3  §4  禁止通过文档 _id 排序或聚合
    R4  §5  禁止使用低效的 wildcard 通配查询
    R5  §6  禁止每次写入/更新都执行 refresh（IMMEDIATE / "true" / ""）
    R6  §7  RestHighLevelClient 初始化禁止设置 disableAuthCaching

设计说明：
    - 只检查"本次写入的新内容"，不回溯历史存量代码（与 check-secret.py 一致）；
    - 异常一律 exit 0（fail-open），避免 hook 自身故障阻塞正常开发；
    - 注释内容先剔除，避免注释中的示例代码误报；字符串字面量保留用于识别索引名 / 字段名；
    - 通过括号配对提取实参，避免正则误伤嵌套调用；
    - 全量拦截规则集中在配置区，便于按团队实际情况调整阈值。
"""

import json
import os
import re
import sys

# ==================== 配置区 ====================

MAX_BUCKETS = 5000          # §3 单次聚合最大分桶数
MAX_DOC_SCALE = 1000000     # §3 聚合数据规模（仅作提示，运行时才能判定）

RULE_TITLE = {
    "R1": "【强制】一次 bulk 请求只能写入单个索引模板",
    "R2": "【强制】分桶聚合规模受限（分桶数 <= 5000）",
    "R3": "【强制】禁止通过文档 _id 排序或聚合",
    "R4": "【强制】禁止使用低效的 wildcard 通配查询",
    "R5": "【强制】禁止每次写入/更新都执行 refresh",
    "R6": "【强制】RestHighLevelClient 禁止设置 disableAuthCaching",
}

CODE_EXT = {".java", ".py"}
TARGET_EXT = CODE_EXT

# ---------- R1：bulk 多索引 ----------
BULK_VAR_RE = re.compile(r"\bBulkRequest\s+([\w$]+)\s*=\s*new\s+BulkRequest\s*\(", re.I)
NEW_BULK_RE = re.compile(r"\bnew\s+BulkRequest\s*\(", re.I)
REQUEST_NEW_RE = re.compile(
    r"\bnew\s+(?:IndexRequest|DeleteRequest|UpdateRequest)\s*\(\s*([\"'])([^\"']+)\1")
REQUEST_NEW_ANY_RE = re.compile(r"\bnew\s+(?:IndexRequest|DeleteRequest|UpdateRequest)\s*\(")
REQUEST_INDEX_CHAIN_RE = re.compile(r"\.index\s*\(\s*([\"'])([^\"']+)\1")
COLLECTION_ARG_RE = re.compile(
    r"\b(?:Arrays\s*\.\s*asList|List\s*\.of|Collections\s*\.\s*\w+|"
    r"ArrayList|List|Collection|Iterable|Iterator|stream)\b", re.I)
PY_BULK_CALL_RE = re.compile(
    r"(?:\bhelpers\s*\.\s*)?\b(?:bulk|streaming_bulk|parallel_bulk)\s*\(", re.I)
PY_INDEX_FIELD_RE = re.compile(r"[\"']_index[\"']\s*:\s*[\"']([^\"']+)[\"']")
PY_INDEX_KW_RE = re.compile(r"\bindex\s*=\s*[\"']([^\"']+)[\"']")

# ---------- R2：聚合分桶规模 ----------
AGG_BUILDER_RE = re.compile(
    r"\bAggregationBuilders\s*\.\s*(terms|composite|dateHistogram|histogram|"
    r"significantTerms|topHits|range|geoGrid)\s*\(", re.I)
AGG_VAR_RE = re.compile(
    r"\b(?:AggregationBuilder|TermsAggregationBuilder|CompositeAggregationBuilder|"
    r"ValuesSourceAggregationBuilder)\s+([\w$]+)\s*=")
SIZE_CALL_RE = re.compile(r"\.size\s*\(\s*(\d+)\s*\)")
PY_TERMS_RE = re.compile(r"[\"'](?:terms|composite|date_histogram|significant_terms)[\"']|"
                         r"\bA\s*\(\s*[\"'](?:terms|composite)[\"']", re.I)
PY_SIZE_RE = re.compile(r"[\"']size[\"']\s*[:=]\s*(\d+)|\bsize\s*=\s*(\d+)")

# ---------- R3：_id 排序 / 聚合 ----------
JAVA_ID_RES = [
    re.compile(r"\.fieldSort\s*\(\s*[\"']_id[\"']", re.I),
    re.compile(r"\.sort\s*\(\s*[\"']_id[\"']", re.I),
    re.compile(r"\.addSort\s*\(\s*[\"']_id[\"']", re.I),
    re.compile(r"\bnew\s+FieldSortBuilder\s*\(\s*[\"']_id[\"']", re.I),
    re.compile(r"\.field\s*\(\s*[\"']_id[\"']", re.I),
    re.compile(r"\.fromXContent\s*\([^)]*,\s*[\"']_id[\"']\s*\)", re.I),
]
PY_ID_RES = [
    re.compile(r"\bsort\s*=\s*\[?\s*[\"']_id[\"']", re.I),
    re.compile(r"[\"']sort[\"']\s*:\s*[\"']_id[\"']", re.I),
    re.compile(r"\.sort\s*\(\s*[\"']_id[\"']", re.I),
    re.compile(r"[\"']field[\"']\s*[:=]\s*[\"']_id[\"']", re.I),
    re.compile(r"[\"']_id[\"']\s*:\s*\{\s*[\"']order[\"']", re.I),
]

# ---------- R4：wildcard 查询 ----------
JAVA_WILDCARD_RES = [
    re.compile(r"\b(?:QueryBuilders\s*\.\s*)?wildcardQuery\s*\(", re.I),
    re.compile(r"\bnew\s+WildcardQueryBuilder\s*\(", re.I),
]
PY_WILDCARD_RES = [
    re.compile(r"\bWildcardQuery\s*\(", re.I),
    re.compile(r"\bQ\s*\(\s*[\"']wildcard[\"']", re.I),
    re.compile(r"[\"']wildcard[\"']\s*:\s*\{", re.I),
    re.compile(r"\.wildcard\s*\(\s*[\"']", re.I),
]

# ---------- R5：refresh ----------
SET_REFRESH_RE = re.compile(r"\.setRefreshPolicy\s*\(")
PY_REFRESH_RE = re.compile(
    r"\brefresh\s*=\s*(?:True|[\"']true[\"'])[\"']?|"
    r"[\"']refresh[\"']\s*:\s*(?:true|[\"']true[\"'])", re.I)

# ---------- R6：disableAuthCaching ----------
AUTH_CACHE_RE = re.compile(r"\bdisableAuthCaching\b|\bdisable_auth_caching\b", re.I)


# ==================== 输入解析 ====================

def read_input():
    """从 stdin 读取并解析工具调用输入，返回 (parts, file_path) 或 None。"""
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return None
        payload = json.loads(raw)
    except Exception:
        return None

    tool_input = payload.get("tool_input") or payload.get("toolInput")
    if not isinstance(tool_input, dict):
        return None

    parts = []
    for key in ("content", "newString", "new_string", "new_str"):
        value = tool_input.get(key)
        if value is not None:
            parts.append(str(value))

    file_path = ""
    for key in ("filePath", "file_path", "filepath", "path"):
        value = tool_input.get(key)
        if value:
            file_path = str(value)
            break

    if not file_path or not parts:
        return None
    return parts, file_path


# ==================== 源码扫描（剔除注释，保留字符串） ====================

def scan_source(text, ext):
    """返回 (code, literals)。
    code     : 注释被替换为空格（保留换行）的源码，字符串字面量原样保留；
    literals : 提取到的字符串字面量内容（不含引号）。
    """
    out = []
    literals = []
    i, n = 0, len(text)
    is_py = (ext == ".py")

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        # 行注释：Python # / Java //
        if (is_py and ch == "#") or (ch == "/" and nxt == "/"):
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # Java 块注释
        if not is_py and ch == "/" and nxt == "*":
            out.extend("  ")
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    out.extend("  ")
                    i += 2
                    break
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            continue

        # 字符串字面量（含 Python 三引号）
        if ch in ("'", '"'):
            delim = ch
            triple = is_py and text[i:i + 3] in ('"""', "'''")
            if triple:
                delim = text[i:i + 3]
                out.extend(delim)
                i += 3
            else:
                out.append(delim)
                i += 1
            buf = []
            while i < n:
                if triple and text[i:i + 3] == delim:
                    out.extend(delim)
                    i += 3
                    break
                if not triple and text[i] == delim:
                    out.append(delim)
                    i += 1
                    break
                c = text[i]
                if c == "\\" and i + 1 < n:
                    buf.append(c)
                    buf.append(text[i + 1])
                    out.append(c)
                    out.append(text[i + 1])
                    i += 2
                    continue
                buf.append(c)
                out.append(c)
                if c == "\n" and not triple:
                    i += 1
                    break
                i += 1
            literals.append("".join(buf))
            continue

        out.append(ch)
        i += 1

    return "".join(out), literals


# ==================== 参数解析工具 ====================

def args_after_open(code, open_idx):
    """给定左括号下标，返回配对右括号内的实参字符串。"""
    i, depth, quote, escaped = open_idx + 1, 1, None, False
    while i < len(code):
        ch = code[i]
        if escaped:
            escaped = False
        elif quote:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return code[open_idx + 1:i]
        i += 1
    return ""


def iter_call_args(code, patterns):
    """patterns 必须以 '(' 结尾，返回所有调用的实参字符串。"""
    out = []
    for pat in patterns:
        for m in re.finditer(pat, code):
            out.append(args_after_open(code, m.end() - 1))
    return out


def statement_window(code, start, limit=800):
    """从 start 起截取到语句结束（分号）或 limit 字符。"""
    end = code.find(";", start)
    if end < 0 or end > start + limit:
        end = min(len(code), start + limit)
    return code[start:end]


# ==================== 违规收集 ====================

def add(issues, rule_id, hit, suggest):
    issues.append({
        "id": rule_id,
        "title": RULE_TITLE[rule_id],
        "hit": hit.strip(),
        "suggest": suggest,
    })


# ==================== R1：bulk 单索引 ====================

R1_INDEX_SUGGEST = (
    "一次 bulk 只能写入一个索引模板：为 BulkRequest 指定单索引，"
    "或将多索引写入拆分为多次 bulk（非原生模式多租户实例依赖自动分区/限流能力）")

def check_bulk_java(code, issues):
    scopes = []  # (变量名 or None, 检查范围, 构造参数)

    for m in BULK_VAR_RE.finditer(code):
        scopes.append((m.group(1), code, args_after_open(code, m.end() - 1)))

    for m in NEW_BULK_RE.finditer(code):
        scopes.append((None, statement_window(code, m.start()), args_after_open(code, m.end() - 1)))

    seen = set()
    for var, body, ctor_args in scopes:
        key = (var, body[:100])
        if key in seen:
            continue
        seen.add(key)

        default_idx = {m.group(2) for m in re.finditer(r"([\"'])([^\"']+)\1", ctor_args)}
        indices = set(default_idx)
        unresolved = False

        add_patterns = (
            [re.compile(r"\b" + re.escape(var) + r"\s*\.\s*add\s*\(")]
            if var else [re.compile(r"\.\s*add\s*\(")]
        )
        for args in iter_call_args(body, add_patterns):
            if not args.strip():
                continue
            indices |= {m.group(2) for m in REQUEST_NEW_RE.finditer(args)}
            indices |= {m.group(2) for m in REQUEST_INDEX_CHAIN_RE.finditer(args)}
            if not REQUEST_NEW_ANY_RE.search(args) and not REQUEST_INDEX_CHAIN_RE.search(args):
                unresolved = True
            if COLLECTION_ARG_RE.search(args) and not REQUEST_NEW_ANY_RE.search(args):
                unresolved = True

        if len(indices) > 1:
            add(issues, "R1", f"同一次 bulk 写入多个索引: {', '.join(sorted(indices))}", R1_INDEX_SUGGEST)
            return
        if unresolved and not default_idx:
            add(issues, "R1", "bulk.add(...) 使用集合/变量入参，无法确认单索引写入", R1_INDEX_SUGGEST)
            return


def check_bulk_python(code, issues):
    for m in PY_BULK_CALL_RE.finditer(code):
        args = args_after_open(code, m.end() - 1)
        context = code[max(0, m.start() - 1500):m.start()]
        indices = set(PY_INDEX_FIELD_RE.findall(args)) | set(PY_INDEX_FIELD_RE.findall(context))
        indices |= set(PY_INDEX_KW_RE.findall(args))
        if len(indices) > 1:
            add(issues, "R1", f"同一次 bulk 写入多个 _index: {', '.join(sorted(indices))}", R1_INDEX_SUGGEST)
            return


# ==================== R2：聚合分桶规模 ====================

R2_SUGGEST = (
    f"单次聚合分桶数控制在 {MAX_BUCKETS} 以内（聚合数据规模 <= {MAX_DOC_SCALE}）；"
    "使用 composite 分批、缩小查询范围、广度优先或 cardinality 替代 terms")

def check_agg_size_java(code, issues):
    for m in AGG_BUILDER_RE.finditer(code):
        win = statement_window(code, m.start())
        for sm in SIZE_CALL_RE.finditer(win):
            value = int(sm.group(1))
            if value > MAX_BUCKETS:
                add(issues, "R2", f"{m.group(1)} 聚合分桶 size={value} 超过 {MAX_BUCKETS}", R2_SUGGEST)
                return

    for m in AGG_VAR_RE.finditer(code):
        var = m.group(1)
        for value_str in iter_call_args(code, [re.compile(r"\b" + re.escape(var) + r"\s*\.\s*size\s*\(")]):
            value_str = value_str.strip()
            if value_str.isdigit() and int(value_str) > MAX_BUCKETS:
                add(issues, "R2", f"聚合 {var}.size({value_str}) 超过 {MAX_BUCKETS}", R2_SUGGEST)
                return


def check_agg_size_python(code, issues):
    for m in PY_TERMS_RE.finditer(code):
        win = code[m.start():m.start() + 400]
        for sm in PY_SIZE_RE.finditer(win):
            value = sm.group(1) or sm.group(2)
            if value and int(value) > MAX_BUCKETS:
                add(issues, "R2", f"terms/composite 聚合 size={value} 超过 {MAX_BUCKETS}", R2_SUGGEST)
                return


# ==================== R3：_id 排序 / 聚合 ====================

R3_SUGGEST = "禁止对 _id 排序或聚合（ES 不为 _id 建 doc_values）；请定义业务 id 字段并基于该字段操作"

def check_id_sort(code, patterns, lang, issues):
    for pattern in patterns:
        m = pattern.search(code)
        if m:
            snippet = code[m.start():m.start() + 90].replace("\n", " ")
            add(issues, "R3", f"{lang} 中对 _id 排序/聚合: {snippet}", R3_SUGGEST)
            return


# ==================== R4：wildcard 查询 ====================

R4_SUGGEST = (
    "改用全文检索：短字段（身份证/姓名/邮箱）用 ngram 分词，长字段用 ik/标准/自定义分词；"
    "避免后缀与两端模糊通配查询")

def check_wildcard(code, patterns, lang, issues):
    for pattern in patterns:
        m = pattern.search(code)
        if m:
            snippet = code[m.start():m.start() + 90].replace("\n", " ")
            add(issues, "R4", f"{lang} 中使用 wildcard 查询: {snippet}", R4_SUGGEST)
            return


# ==================== R5：refresh 策略 ====================

R5_SUGGEST = "使用默认刷新策略 NONE（ES 默认 1s 生效），禁止 IMMEDIATE / \"true\" / 空串等每次写入都 refresh 的写法"

def check_refresh_java(code, issues):
    for args in iter_call_args(code, [SET_REFRESH_RE]):
        a = args.strip()
        immediate = bool(re.search(r"\bIMMEDIATE\b", a, re.I))
        literal_true = bool(re.fullmatch(r"[\"']\s*true\s*[\"']", a, re.I))
        empty_literal = bool(re.fullmatch(r"[\"']\s*[\"']", a))
        if immediate or literal_true or empty_literal:
            add(issues, "R5", f"setRefreshPolicy({a})", R5_SUGGEST)
            return


def check_refresh_python(code, issues):
    m = PY_REFRESH_RE.search(code)
    if m:
        add(issues, "R5", f"refresh 参数: {code[m.start():m.start() + 60].replace(chr(10), ' ')}", R5_SUGGEST)


# ==================== R6：disableAuthCaching ====================

R6_SUGGEST = "初始化 RestHighLevelClient 时删除 disableAuthCaching 配置，保留认证缓存，避免每次请求 401 后重试"

def check_auth_caching(code, issues):
    m = AUTH_CACHE_RE.search(code)
    if m:
        add(issues, "R6", "客户端配置中设置了 disableAuthCaching", R6_SUGGEST)


# ==================== 分语言检查 ====================

def check_java(code, literals):
    issues = []
    check_bulk_java(code, issues)
    check_agg_size_java(code, issues)
    check_id_sort(code, JAVA_ID_RES, "Java", issues)
    check_wildcard(code, JAVA_WILDCARD_RES, "Java", issues)
    check_refresh_java(code, issues)
    check_auth_caching(code, issues)
    return issues


def check_python(code, literals):
    issues = []
    check_bulk_python(code, issues)
    check_agg_size_python(code, issues)
    check_id_sort(code, PY_ID_RES, "Python", issues)
    check_wildcard(code, PY_WILDCARD_RES, "Python", issues)
    check_refresh_python(code, issues)
    check_auth_caching(code, issues)
    return issues


# ==================== 主流程 ====================

def inspect(part, file_path):
    ext = os.path.splitext(file_path.lower())[1]
    if ext not in TARGET_EXT:
        return []
    code, literals = scan_source(part, ext)
    return check_java(code, literals) if ext == ".java" else check_python(code, literals)


def main():
    result = read_input()
    if result is None:
        sys.exit(0)

    parts, file_path = result
    issues = []
    for part in parts:
        issues.extend(inspect(part, file_path))
        if issues:
            break

    if not issues:
        sys.exit(0)

    lines = [
        "Workspace shell hook blocked this write. 违反《ElasticSearch开发规范》硬约束，请修改后重新写入。",
        f"  文件: {file_path}",
    ]
    for issue in issues[:3]:
        lines.append(f"  规则: {issue['id']} {issue['title']}")
        lines.append(f"  命中: {issue['hit']}")
        lines.append(f"  建议: {issue['suggest']}")
    if len(issues) > 3:
        lines.append(f"  ... 另有 {len(issues) - 3} 处违规，请一并修正")

    print("\n".join(lines))
    sys.exit(2)


# ==================== 自测（python check-elasticsearch.py --selftest） ====================

def selftest():
    cases = [
        # ---- R1 bulk 单索引 ----
        ("Demo.java",
         'BulkRequest bulkRequest = new BulkRequest();\n'
         'bulkRequest.add(new IndexRequest("idx_a").source(json));\n'
         'bulkRequest.add(new IndexRequest("idx_b").source(json));',
         True, "R1 Java 一次 bulk 写两个索引"),
        ("Demo.java",
         'BulkRequest bulkRequest = new BulkRequest();\n'
         'bulkRequest.add(new IndexRequest("idx_a").source(x));\n'
         'bulkRequest.add(new IndexRequest("idx_a").source(y));',
         False, "R1 Java 同索引多次 add 合规"),
        ("Demo.java",
         'BulkRequest bulkRequest = new BulkRequest("idx_a");\n'
         'bulkRequest.add(requests);',
         False, "R1 Java 构造器指定单索引 + 集合入参合规"),
        ("Demo.java",
         'BulkRequest bulkRequest = new BulkRequest();\n'
         'bulkRequest.add(requests);',
         True, "R1 Java 集合入参且无默认索引"),
        ("Demo.java",
         'new BulkRequest().add(new IndexRequest("a").source(x)).add(new IndexRequest("b").source(y));',
         True, "R1 Java 链式 add 双索引"),
        ("demo.py",
         "helpers.bulk(es, [{'_index': 'idx_a', '_source': x}, {'_index': 'idx_b', '_source': y}])",
         True, "R1 Python bulk 多 _index"),
        ("demo.py",
         "helpers.bulk(es, actions, index='idx_a')",
         False, "R1 Python 单 index 合规"),

        # ---- R2 聚合分桶 ----
        ("Demo.java", 'AggregationBuilders.terms("by_user").field("userId").size(10000);',
         True, "R2 Java terms size 超限"),
        ("Demo.java", 'AggregationBuilders.terms("by_user").field("userId").size(1000);',
         False, "R2 Java terms size 合规"),
        ("Demo.java", 'AggregationBuilders.composite("page", sources).size(6000);',
         True, "R2 Java composite size 超限"),
        ("demo.py", 'body = {"aggs": {"by_user": {"terms": {"field": "userId", "size": 10000}}}}',
         True, "R2 Python terms size 超限"),

        # ---- R3 _id 排序 / 聚合 ----
        ("Demo.java", 'searchSourceBuilder.sort("_id", SortOrder.ASC);',
         True, "R3 Java sort _id"),
        ("Demo.java", 'SortBuilders.fieldSort("_id");',
         True, "R3 Java fieldSort _id"),
        ("Demo.java", 'AggregationBuilders.terms("t").field("_id");',
         True, "R3 Java 聚合 field _id"),
        ("Demo.java", 'searchSourceBuilder.sort("businessId", SortOrder.ASC);',
         False, "R3 Java 业务 id 合规"),
        ("demo.py", 'es.search(index="idx", sort=["_id"])',
         True, "R3 Python sort _id"),
        ("Demo.java", '// searchSourceBuilder.sort("_id", SortOrder.ASC);',
         False, "R3 注释不误报"),

        # ---- R4 wildcard ----
        ("Demo.java", 'QueryBuilders.wildcardQuery("name", "*tom*");',
         True, "R4 Java QueryBuilders.wildcardQuery"),
        ("Demo.java", 'new WildcardQueryBuilder("name", "tom*");',
         True, "R4 Java new WildcardQueryBuilder"),
        ("Demo.java", 'QueryBuilders.matchQuery("name", "tom");',
         False, "R4 Java matchQuery 合规"),
        ("demo.py", 'Q("wildcard", name={"value": "*x*"})',
         True, "R4 Python wildcard query"),

        # ---- R5 refresh ----
        ("Demo.java", 'request.setRefreshPolicy(WriteRequest.RefreshPolicy.IMMEDIATE);',
         True, "R5 Java IMMEDIATE"),
        ("Demo.java", 'request.setRefreshPolicy("true");',
         True, "R5 Java 字符串 true"),
        ("Demo.java", 'request.setRefreshPolicy(WriteRequest.RefreshPolicy.NONE);',
         False, "R5 Java NONE 合规"),
        ("demo.py", 'es.index(index="idx", body=doc, refresh=True)',
         True, "R5 Python refresh=True"),
        ("demo.py", 'es.index(index="idx", body=doc, refresh=False)',
         False, "R5 Python refresh=False 合规"),

        # ---- R6 disableAuthCaching ----
        ("Demo.java",
         'RestHighLevelClient client = new RestHighLevelClient('
         'RestClient.builder(HttpHost.create(url)).configuration(esConfig -> esConfig.disableAuthCaching(true)));',
         True, "R6 Java disableAuthCaching"),
        ("Demo.java", 'RestHighLevelClient client = buildClient();',
         False, "R6 Java 无 disableAuthCaching 合规"),
    ]
    passed = 0
    for path, content, expect_block, label in cases:
        issues = inspect(content, path)
        blocked = bool(issues)
        ok = blocked == expect_block
        passed += int(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {label} -> {'拦截' if blocked else '放行'}"
              + (f" ({issues[0]['id']})" if issues else ""))
    print(f"\n{passed}/{len(cases)} passed")
    sys.exit(0 if passed == len(cases) else 1)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        try:
            main()
        except Exception:
            sys.exit(0)  # fail-open：hook 自身异常不阻塞开发
