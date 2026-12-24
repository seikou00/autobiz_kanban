#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
API 技术规范 · 代码编写门禁 Hook
================================================================
作用：把《API技术规范文档.md》中的【强制】条款转成硬约束，
      在自研 Agent 平台写入 / 编辑 Python / Java 代码文件时直接拦截违规代码。

输入协议（参考 check-secret.py）：
    stdin 一行 JSON：
    {
      "tool_input": {
        "content":   "Write 工具的完整新文件内容",
        "newString": "Edit 工具的新字符串",
        "filePath":  "目标文件路径"
      }
    }
    兼容写法：toolInput / new_string / new_str / file_path / filepath / path

退出码：
    0   放行
    2   拦截，拦截原因打印到 stdout（平台展示给 Agent / 用户）

覆盖规则（对应规范章节，两种语言采用各自等价写法）：
    A1  §2.1  路径单词统一小写，避免大小写混用
    A2  §2.2  路径单词用短横线（kebab-case），路径变量用驼峰（camelCase）
    A3  §2.8  路径不使用空格及含编码（%XX）的字符
    A4  §2.10 避免使用汉语拼音（仅拦截已知拼音词，专有名词可豁免）
    A5  §2.11 服务型资源请求统一使用 POST（拦截 GET + 动作动词路径）
    A6  §2.6  响应字段属性遵循驼峰命名法
               Java  : @JsonProperty("user_name") / @JSONField(name="user_name")
               Python: JSON / dict 字面量中的 "user_name":
    A7  §2.7  响应中的大整数 / 金额浮点使用字符串类型
               Java  : 超长 long 字面量、Double/Float 金额字段
               Python: 超长整数字面量、float 金额注解
    A8  §2.3  接口入参不能为基本数据类型
               Java  : @RequestParam long id → 用包装类型或封装 DTO
               Python: 请求体裸标量 → 用 Pydantic BaseModel
    A9  §2.5  HTTP 请求入参必须进行合法性校验
               Java  : Controller 的 DTO 参数未加 @Valid / @Validated
               Python: Flask 直接取参 request.args.get / 路由参数裸 dict
    A10 §2.4  控制请求获取的数据量和位置
               Java  : list() / findAll() 无 Pageable；SELECT * 无 LIMIT
               Python: .all() 无分页；SELECT * 无 LIMIT
    D1  §3.1/§4.1/§5.1 DTO / 实体 / PO 属性使用包装类型
               Java  : long/int/boolean → Long/Integer/Boolean
               Python: Optional[int] / int | None
               仅对 DTO/VO/DO/PO/Entity/Model/Schema/Request/Response 类生效，降低误报

不在静态检查范围（需人工评审）：
    §2.9  业务用词应直观反映业务含义 —— 语义判断，无法静态判定
    §2.12 组合实体资源通过父实体 ID 导航 —— 需领域模型知识，无法静态判定
    §2.2  路径段驼峰衍生大小写问题统一由 A1 覆盖

设计说明：
    - 只检查"本次写入的新内容"，不回溯历史存量代码（与 check-secret.py 一致）；
    - 异常一律 exit 0（fail-open），避免 hook 自身故障阻塞正常开发；
    - 注释先剔除、字符串字面量保留，避免注释中的示例代码误报；
    - 支持行内豁免：Python 用 `# noqa: api-A1`，Java 用 `// noqa: api-A1`；
      多个规则用逗号分隔，整段豁免用 `api-all`。用于专有名词、必填字段等合理例外；
    - 对 .py 与 .java 文件生效，其他文件直接放行。

自测：python check-api.py --selftest
"""

import json
import os
import re
import sys

# ==================== 配置区 ====================

RULE_TITLE = {
    "A1": "§2.1【强制】路径单词统一小写，避免大小写混用",
    "A2": "§2.2【强制】路径短横线命名，路径变量驼峰命名",
    "A3": "§2.8【强制】路径不使用空格及编码字符",
    "A4": "§2.10【强制】避免使用汉语拼音",
    "A5": "§2.11【强制】服务型资源统一使用 POST",
    "A6": "§2.6【强制】响应字段遵循驼峰命名法",
    "A7": "§2.7【强制】大整数/浮点数使用字符串类型",
    "A8": "§2.3【强制】接口入参不能为基本数据类型",
    "A9": "§2.5【强制】HTTP 请求入参必须进行合法性校验",
    "A10": "§2.4【强制】控制请求获取的数据量和位置",
    "D1": "§3.1/§4.1/§5.1【强制】DTO/实体/PO 属性使用包装类型",
}

TARGET_EXT = {".py", ".java"}

# A1/A2/A3：路由装饰器 / 注册调用
ROUTE_DECORATOR_RE = re.compile(
    r"@\s*[\w.]+\s*\.\s*(get|post|put|delete|patch|head|options|route|api_route|websocket)\s*\(",
    re.I,
)
ROUTE_ADD_RE = re.compile(r"\b[\w.]+\s*\.\s*add_api_route\s*\(", re.I)
PATH_VAR_RE = re.compile(r"\{([^{}]*)\}")
PATH_VAR_PLACEHOLDER = "\x01"

# A4：已知常见业务拼音词（整段命中才拦截；beijing/xft/cmb 等专有名词不在表中）
PINYIN_WORDS = {
    "zhaoshangyinhang", "zhaoshang", "yinhang", "xinfutong", "yonghu",
    "yonghuming", "dingdan", "dingdanhao", "zhifu", "zhanghao", "mima",
    "yanzhengma", "xiaoxi", "tongzhi", "fapiao", "hetong", "shangpin",
    "jiage", "shuliang", "riqi", "shijian", "dizhi", "gongsi", "bumen",
    "yuangong", "chaxun", "xiugai", "shanchu", "zengjia", "tianjia",
    "baocun", "queren", "geren", "xinxi", "shouji", "youxiang", "shenfen",
    "zhanghu", "jine", "dingdans", "kehuxinxi", "shanghujiaoyi",
}

# A5：服务型动作动词（GET + 这些动词视为违规）
SERVICE_VERBS = (
    "do", "batch", "send", "calc", "compute", "encrypt", "decrypt",
    "publish", "import", "export", "sync", "refresh", "execute",
    "trigger", "generate", "push", "notify", "trans", "process",
)

# A6：JSON / dict 字面量中的非驼峰 key
JSON_KEY_RE = re.compile(r"([\"'])([A-Za-z][A-Za-z0-9_-]*[_-][A-Za-z0-9_-]*)\1\s*:")

# A7
BIG_INT_RE = re.compile(r"(?<![\w.])\d{16,}[lL]?(?![\w.])")
MONEY_FIELD_FLOAT_RE = re.compile(
    r"\b\w*(?:amount|price|money|balance|fee)\w*\s*:\s*float\b", re.I
)

# A8：请求体裸标量
BODY_SCALAR_RE = re.compile(
    r"\bBody\s*\([^)]*\)\s*:\s*(?:str|int|float|bool)\b",
    re.I,
)
SCALAR_BODY_PARAM_RE = re.compile(
    r"\b\w+\s*:\s*(?:str|int|float|bool)\s*=\s*Body\s*\(", re.I
)
BARE_BODY_NAME_RE = re.compile(
    r"\b(?:body|payload|data|reqBody|requestBody)\s*:\s*(?:str|int|float|bool)\b", re.I
)

# A9
UNVALIDATED_RE = re.compile(
    r"\brequest\s*\.\s*(?:args|form|json|values|params|cookies|files)\s*\.\s*get\s*\(",
    re.I,
)
DICT_BODY_PARAM_RE = re.compile(r"\b\w+\s*:\s*dict\b(?!\s*[\[(])", re.I)

# A10
ALL_CALL_RE = re.compile(r"\.all\s*\(")
ORM_CONTEXT_RE = re.compile(
    r"\b(?:session|db|conn|query|q|objects|model|repository|\w+\.query)\b", re.I
)
PAGINATION_RE = re.compile(r"\.(?:limit|offset|paginate|slice|take|first|one)\s*\(", re.I)
SELECT_STAR_RE = re.compile(r"\bselect\s+\*", re.I)
LIMIT_RE = re.compile(r"\blimit\b", re.I)

# D1
CLASS_DEF_RE = re.compile(r"\bclass\s+([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s*:")
DTO_CLASS_NAME_RE = re.compile(
    r"(?:DTO|VO|DO|PO|Entity|Model|Schema|Request|Response)$", re.I
)
FIELD_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*:\s*(int|float|bool)\s*(?:#.*)?$", re.M | re.I)
IDENTIFIER_FIELDS = {
    "id", "userid", "orderid", "amount", "price", "balance", "status",
    "count", "age", "quantity", "num", "total", "score", "level", "fee",
}

# ==================== Java 专属正则 ====================

JAVA_PRIMITIVES = r"(?:long|int|short|byte|char|boolean|float|double)"

# 路由注解：@GetMapping("/x") / @RequestMapping(value="/x", method=RequestMethod.GET)
JAVA_ROUTE_RE = re.compile(
    r"@\s*(?:[A-Za-z_$][\w$.]*\.)?"
    r"(GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping)\s*\(",
    re.I,
)
JAVA_METHOD_BY_ANNOTATION = {
    "getmapping": "GET", "postmapping": "POST", "putmapping": "PUT",
    "deletemapping": "DELETE", "patchmapping": "PATCH",
}

# A6：Java JSON 字段名别名注解
JAVA_JSON_ALIAS_RE = re.compile(r"@(?:JsonProperty|JSONField)\s*\(([^)]*)\)", re.I)
NON_CAMEL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*[_-][A-Za-z0-9_-]*$")
JAVA_MAP_PUT_RE = re.compile(
    r"\.put\s*\(\s*([\"'])([A-Za-z][A-Za-z0-9_-]*[_-][A-Za-z0-9_-]*)\1"
)

# A7：金额类字段使用浮点类型（大小写敏感，避免把包装类型 Double 当基本类型）
JAVA_MONEY_FIELD_RE = re.compile(
    r"\b(?:private|protected|public)\s+(?:Double|Float|double|float)\s+"
    r"(\w*(?:amount|price|money|balance|fee)\w*)\b"
)

# A8：Controller 入参基本类型（大小写敏感：Long/Integer 属包装类型，合规）
JAVA_TYPED_PARAM_RE = re.compile(
    r"@(?:RequestParam|PathVariable|RequestBody)\s*\([^)]*\)\s*"
    r"(?:final\s+)?(" + JAVA_PRIMITIVES + r")\s+([A-Za-z_$][\w$]*)",
    re.S,
)
JAVA_BARE_PARAM_RE = re.compile(
    r"@(?:RequestParam|PathVariable)\s+(?:final\s+)?("
    + JAVA_PRIMITIVES + r")\s+([A-Za-z_$][\w$]*)"
)

# A9：DTO 参数未加 @Valid / @Validated
JAVA_DTO_PARAM_RE = re.compile(
    r"\b([A-Z][\w$]*(?:DTO|VO|Request|Req|Form|Query|Command))\s+([a-z][\w$]*)\b"
)
JAVA_VALID_RE = re.compile(r"@(?:Valid|Validated)\b")

# A10：无分页全量查询
JAVA_ALL_QUERY_RE = re.compile(r"\.(?:list|findAll|selectAll|queryAll|getAll)\s*\(", re.I)
JAVA_PAGE_RE = re.compile(
    r"\b(?:Pageable|PageRequest|IPage|PageHelper|startPage|RowBounds|pageNum|pageSize|limit)\b",
    re.I,
)

# D1：Java 类字段基本类型（大小写敏感：Long/Integer/Boolean 合规）
JAVA_CLASS_DEF_RE = re.compile(r"\bclass\s+([A-Za-z_$][\w$]*)[^{;]*\{", re.I)
JAVA_FIELD_RE = re.compile(
    r"^\s*(?:private|protected|public)\s+(?!static\b)(?!final\b)("
    + JAVA_PRIMITIVES + r")\s+([A-Za-z_$][\w$]*)\s*[;=]",
    re.M,
)

# noqa 豁免（同时支持 Python # 与 Java //）
NOQA_RE = re.compile(r"(?:#|//).*?\bnoqa\s*:\s*([A-Za-z0-9,\s-]+)", re.I)


# ==================== 工具函数 ====================

def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def build_noqa_map(text):
    """返回 {行号: {规则ID, ...}}，支持 # noqa: api-A1,api-A9 / # noqa: api-all"""
    result = {}
    for idx, line in enumerate(text.splitlines(), 1):
        m = NOQA_RE.search(line)
        if not m:
            continue
        ids = set()
        for token in re.split(r"[,\s]+", m.group(1)):
            t = token.strip().lower().replace("api-", "")
            if t in ("all", "*"):
                ids.add("ALL")
            elif re.fullmatch(r"(?:a\d+|d\d+)", t):
                ids.add(t.upper())
        if ids:
            result[idx] = ids
    return result


def is_exempt(noqa_map, line, rule_id):
    ids = noqa_map.get(line, set())
    return "ALL" in ids or rule_id in ids


def split_top_level(s):
    """按顶层逗号切分参数，忽略括号 / 字符串内部的逗号。"""
    args, buf = [], []
    depth, quote, esc = 0, None, False
    for ch in s:
        if quote:
            buf.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf or args:
        args.append("".join(buf).strip())
    return args


def call_args(code, open_pos):
    """给定 '(' 的位置，返回 (参数列表, 右括号位置)。"""
    depth, i = 0, open_pos
    quote, esc = None, False
    while i < len(code):
        ch = code[i]
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return split_top_level(code[open_pos + 1:i]), i
        i += 1
    return [], i


def extract_first_string(arg):
    m = re.search(r"[\"']([^\"']*)[\"']", arg)
    if not m:
        return None
    return m.group(1).replace("\\", "")


# ==================== 输入解析（参考 check-secret.py） ====================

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

        if (is_py and ch == "#") or (ch == "/" and nxt == "/"):
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue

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

        if ext == ".xml" and text[i:i + 4] == "<!--":
            while i < n and text[i:i + 3] != "-->":
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            i = min(i + 3, n)
            continue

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


def blank_string_literals(text):
    """把字符串字面量的内容替换为空格（保留引号与长度），用于区分真实数值与字符串内容。"""
    out = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            delim = ch
            triple = text[i:i + 3] in ('"""', "'''")
            if triple:
                delim = text[i:i + 3]
                out.extend(delim)
                i += 3
            else:
                out.append(delim)
                i += 1
            while i < n:
                if triple and text[i:i + 3] == delim:
                    out.extend(delim)
                    i += 3
                    break
                if not triple and text[i] == delim:
                    out.append(delim)
                    i += 1
                    break
                if text[i] == "\\" and i + 1 < n:
                    out.extend("  ")
                    i += 2
                    continue
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


# ==================== 路由解析 ====================

def function_body(code, start):
    """从签名结束位置往后，取到下一个顶层 def/class/装饰器之前。"""
    m = re.search(r"(?m)^\s*(?:@|def\s|async\s+def\s|class\s)", code[start:])
    return code[start:start + m.start()] if m else code[start:]


def parse_routes(code):
    """解析路由装饰器 / add_api_route 调用，返回路由信息列表。"""
    routes = []
    matches = [(m, m.group(1).upper()) for m in ROUTE_DECORATOR_RE.finditer(code)]
    matches += [(m, None) for m in ROUTE_ADD_RE.finditer(code)]

    for m, decorator_method in matches:
        open_pos = m.end() - 1
        args, close = call_args(code, open_pos)
        if not args:
            continue
        path = extract_first_string(args[0])
        if path is None:
            continue

        method = decorator_method or ""
        for arg in args[1:]:
            mm = re.search(r"methods\s*=\s*\[([^\]]*)\]", arg, re.I | re.S)
            if mm:
                first = re.search(r"['\"](GET|POST|PUT|DELETE|PATCH)['\"]", mm.group(1), re.I)
                if first:
                    method = first.group(1).upper()
                    break

        sig, body = "", ""
        tail = code[close:close + 400]
        dm = re.search(r"\b(?:async\s+)?def\s+\w+\s*\(", tail)
        if dm:
            dopen = close + dm.end() - 1
            sig_args, dclose = call_args(code, dopen)
            sig = ", ".join(sig_args)
            body = function_body(code, dclose)

        routes.append({
            "path": path,
            "method": method,
            "sig": sig,
            "body": body,
            "line": line_of(code, m.start()),
            "pos": m.start(),
        })
    return routes


def brace_block(code, open_pos):
    """返回 {...} 块内容（不含外层括号）与右括号后一位，跳过字符串 / 字符字面量。"""
    depth = 0
    i = open_pos
    quote = None
    esc = False
    while i < len(code):
        ch = code[i]
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return code[open_pos + 1:i], i + 1
        i += 1
    return code[open_pos + 1:], len(code)


def parse_java_routes(code):
    """解析 Spring MVC 路由注解，返回与 parse_routes 同结构的路由列表。"""
    routes = []
    for m in JAVA_ROUTE_RE.finditer(code):
        annotation = m.group(1).lower()
        args, close = call_args(code, m.end() - 1)

        path = None
        for arg in args:
            candidate = extract_first_string(arg)
            if candidate is not None:
                path = candidate
                break
        if path is None:
            continue

        method = JAVA_METHOD_BY_ANNOTATION.get(annotation, "")
        if annotation == "requestmapping":
            for arg in args:
                found = re.findall(r"RequestMethod\s*\.\s*(GET|POST|PUT|DELETE|PATCH)", arg, re.I)
                if found:
                    method = ",".join(x.upper() for x in found)
                    break

        sig, body = "", ""
        tail = code[close:close + 600]
        dm = re.search(r"\b(\w+)\s*\(", tail)
        if dm:
            dopen = close + dm.end() - 1
            sig_args, dclose = call_args(code, dopen)
            sig = ", ".join(sig_args)
            brace_pos = code.find("{", dclose)
            if 0 <= brace_pos - dclose < 300:
                body, _ = brace_block(code, brace_pos)

        routes.append({
            "path": path,
            "method": method,
            "sig": sig,
            "body": body,
            "line": line_of(code, m.start()),
            "pos": m.start(),
        })
    return routes


# ==================== 违规收集 ====================

def add(issues, rule_id, hit, suggest, code="", pos=0):
    issues.append({
        "id": rule_id,
        "title": RULE_TITLE[rule_id],
        "hit": hit.strip(),
        "suggest": suggest,
        "_line": line_of(code, pos) if code else 1,
    })


# ==================== A1~A5：路径规范 ====================

def check_route_path(route, code, issues):
    path = route["path"]
    pos = route["pos"]
    line = route["line"]

    for seg in path.strip("/").split("/"):
        if not seg:
            continue
        exploded = PATH_VAR_RE.sub(lambda m: PATH_VAR_PLACEHOLDER * len(m.group(0)), seg)

        # A1：路径单词（非变量部分）出现大写
        if re.search(r"[A-Z]", exploded):
            add(issues, "A1", f"路径段含大写字母: /{seg}",
                "路径单词统一使用小写字母，避免大小写混用", code, pos)

        # A2：路径段下划线
        if "_" in exploded:
            add(issues, "A2", f"路径段含下划线: /{seg}",
                "路径单词使用短横线命名法（kebab-case），如 home-address", code, pos)

        # A3：空格 / %XX 编码
        if " " in seg or re.search(r"%[0-9a-fA-F]{2}", seg):
            add(issues, "A3", f"路径含空格或编码字符: /{seg}",
                "路径中不使用空格及含编码（%XX）的字符", code, pos)

        # A4：已知拼音词
        plain = re.sub(r"[-_]", "", seg).lower()
        if plain in PINYIN_WORDS:
            add(issues, "A4", f"路径段疑似汉语拼音: /{seg}",
                "避免使用汉语拼音，改用英文名称或简称（专有名词可加 # noqa: api-A4 豁免）",
                code, pos)

        # A2：路径变量驼峰
        for var in PATH_VAR_RE.findall(seg):
            if not re.fullmatch(r"[a-z][a-zA-Z0-9]*", var):
                add(issues, "A2", f"路径变量非驼峰: {{{var}}}",
                    "路径变量使用驼峰命名法，如 {userId}，禁止 {user_id} / {user-id}",
                    code, pos)

    # A3：整路径层面的空格 / 编码
    if " " in path or re.search(r"%[0-9a-fA-F]{2}", path):
        add(issues, "A3", f"路径含空格或编码字符: {path}",
            "路径中不使用空格及含编码（%XX）的字符", code, pos)

    # A5：服务型资源应使用 POST
    if route["method"] == "GET":
        segs = [s.lower() for s in path.strip("/").split("/") if s]
        for seg in segs:
            head = re.split(r"[-_]", seg)[0]
            if head in SERVICE_VERBS or seg in SERVICE_VERBS:
                add(issues, "A5", f"GET 请求命中服务型动作路径: {path}",
                    "服务型资源请求统一使用 POST，如 POST /batch-publish-msg", code, pos)
                break


# ==================== A6~A7：响应规范 ====================

def check_response(code, literals, issues):
    # A6 在 code 上匹配：字符串字面量（含引号）保留在 code 中，literals 已剥离引号
    for m in JSON_KEY_RE.finditer(code):
        key = m.group(2)
        add(issues, "A6", f"响应字段非驼峰: {key}",
            "响应字段使用驼峰命名法（camelCase），如 returnCode / accessNo；"
            "Pydantic 模型可配置 alias_generator=to_camel", code, m.start())
        break

    # A7 大整数只在"非字符串字面量"区域匹配，避免误伤 "12345678901234567890" 这类合规字符串
    code_values = blank_string_literals(code)
    for m in BIG_INT_RE.finditer(code_values):
        value = m.group(0)
        add(issues, "A7", f"响应中出现超长整数字面量: {value[:24]}...",
            "大整数用字符串类型返回，避免 JS / JSON 序列化精度丢失", code, m.start())
        break

    for m in MONEY_FIELD_FLOAT_RE.finditer(code):
        add(issues, "A7", f"金额类字段使用 float: {m.group(0)}",
            "金额 / 浮点字段使用 str 或 decimal.Decimal，避免精度丢失", code, m.start())
        break


# ==================== A8~A10：入参与数据量 ====================

def check_route_inputs(routes, code, issues):
    for route in routes:
        sig = route["sig"]
        body = route["body"]
        method = route["method"]
        pos = route["pos"]

        # A8：请求体裸标量
        if SCALAR_BODY_PARAM_RE.search(sig) or BARE_BODY_NAME_RE.search(sig):
            add(issues, "A8", f"请求体入参为基本数据类型: {sig[:100]}",
                "接口入参不能为基本数据类型，封装为 Pydantic BaseModel / dataclass",
                code, pos)
        elif method in ("POST", "PUT", "PATCH") and BODY_SCALAR_RE.search(sig):
            add(issues, "A8", f"Body 声明为基本数据类型: {sig[:100]}",
                "请求体使用 Pydantic 模型，如 def f(payload: OrderDTO = Body(...))",
                code, pos)

        # A9：未校验直接取参
        m = UNVALIDATED_RE.search(body)
        if m:
            add(issues, "A9", f"未经校验直接读取请求参数: {m.group(0)}",
                "HTTP 入参必须校验，改用 Pydantic 模型 / Field(gt=..., max_length=...) 声明约束",
                code, pos)
        else:
            m = DICT_BODY_PARAM_RE.search(sig)
            if m:
                add(issues, "A9", f"路由参数使用无校验的裸 dict: {m.group(0)}",
                    "将裸 dict 替换为 Pydantic BaseModel，声明类型 / 长度 / 范围约束",
                    code, pos)

        # A10：无分页全量查询
        for call in ALL_CALL_RE.finditer(body):
            prefix = body[max(0, call.start() - 200):call.start()]
            if not ORM_CONTEXT_RE.search(prefix) or PAGINATION_RE.search(prefix):
                continue
            add(issues, "A10", "全量查询 .all() 未见分页 / 限制",
                "控制请求数据量与位置，提供分页参数（currentPage/pageSize）或使用 limit()",
                code, pos)
            break
        else:
            m = SELECT_STAR_RE.search(body)
            if m and not LIMIT_RE.search(body):
                add(issues, "A10", "SELECT * 未见 LIMIT 限制",
                    "避免全量查询，显式指定字段并增加 LIMIT / 分页参数", code, pos)


# ==================== D1：包装类型（Python 等价） ====================

def check_wrapper_types(code, issues):
    marks = list(CLASS_DEF_RE.finditer(code))
    for idx, m in enumerate(marks):
        name = m.group(1)
        bases = m.group(2) or ""
        end = marks[idx + 1].start() if idx + 1 < len(marks) else len(code)
        if not (DTO_CLASS_NAME_RE.search(name) or "BaseModel" in bases):
            continue
        body = code[m.end():end]
        for fm in FIELD_RE.finditer(body):
            field = fm.group(1)
            if field.lower() not in IDENTIFIER_FIELDS:
                continue
            pos = m.end() + fm.start()
            add(issues, "D1", f"{name}.{field}: {fm.group(2)} 使用裸基本类型",
                "DTO/实体/PO 属性须能表达空值：改用 Optional[int] / int | None，"
                "或 Field(default=None)（确为必填可加 # noqa: api-D1）",
                code, pos)
            break


# ==================== Java 检查 ====================

def check_java(code):
    issues = []
    routes = parse_java_routes(code)

    # A1~A5：路径规范（与 Python 共用同一检查器）
    for route in routes:
        check_route_path(route, code, issues)

    # A6：响应字段驼峰
    for m in JAVA_JSON_ALIAS_RE.finditer(code):
        value = extract_first_string(m.group(1))
        if value and NON_CAMEL_NAME_RE.match(value):
            add(issues, "A6", f"JSON 字段名非驼峰: {value}",
                "响应字段使用驼峰命名法（camelCase），如 returnCode / accessNo",
                code, m.start())
            break
    else:
        m = JAVA_MAP_PUT_RE.search(code)
        if m:
            add(issues, "A6", f"响应 Map key 非驼峰: {m.group(2)}",
                "响应字段使用驼峰命名法，避免 user_name / return-code 等写法",
                code, m.start())

    # A7：大整数 / 金额浮点
    code_values = blank_string_literals(code)
    m = BIG_INT_RE.search(code_values)
    if m:
        add(issues, "A7", f"响应中出现超长整数字面量: {m.group(0)[:24]}...",
            "大整数用字符串返回，避免 JSON 序列化精度丢失", code, m.start())
    else:
        m = JAVA_MONEY_FIELD_RE.search(code)
        if m:
            add(issues, "A7", f"金额字段 {m.group(1)} 使用浮点类型",
                "金额字段改用 String（或 BigDecimal + ToStringSerializer）避免精度丢失",
                code, m.start())

    # A8 / A9 / A10：Controller 入参与数据量
    for route in routes:
        sig = route["sig"]
        body = route["body"]
        pos = route["pos"]

        m = JAVA_TYPED_PARAM_RE.search(sig) or JAVA_BARE_PARAM_RE.search(sig)
        if m:
            add(issues, "A8", f"Controller 入参为基本类型: {m.group(1)} {m.group(2)}",
                "接口入参不能为基本数据类型，改用包装类型（Long/Integer/Boolean）或封装 DTO",
                code, pos)

        m = JAVA_DTO_PARAM_RE.search(sig)
        if m and not JAVA_VALID_RE.search(sig):
            add(issues, "A9", f"DTO 入参 {m.group(1)} 未标注 @Valid",
                "HTTP 入参必须校验，在参数前加 @Valid / @Validated，"
                "并在 DTO 字段声明 @NotNull / @Size / @Pattern 等约束", code, pos)

        for call in JAVA_ALL_QUERY_RE.finditer(body):
            if JAVA_PAGE_RE.search(body):
                continue
            add(issues, "A10", f"全量查询 {call.group(0)} 未见分页",
                "控制请求数据量与位置，引入 Pageable / PageHelper 分页参数", code, pos)
            break
        else:
            m = SELECT_STAR_RE.search(body)
            if m and not LIMIT_RE.search(body):
                add(issues, "A10", "SELECT * 未见 LIMIT 限制",
                    "避免全量查询，显式指定字段并增加 LIMIT / 分页参数", code, pos)

    # D1：DTO / 实体 / PO 字段必须使用包装类型
    for m in JAVA_CLASS_DEF_RE.finditer(code):
        name = m.group(1)
        if not DTO_CLASS_NAME_RE.search(name):
            continue
        class_body, _ = brace_block(code, m.end() - 1)
        fm = JAVA_FIELD_RE.search(class_body)
        if fm:
            add(issues, "D1", f"{name}.{fm.group(2)}: {fm.group(1)} 使用基本类型",
                "DTO/实体/PO 属性必须使用包装类型：Long / Integer / Boolean / Double",
                code, m.start())
            break

    return issues


# ==================== 主流程 ====================

def check_python(code, literals):
    issues = []
    routes = parse_routes(code)

    for route in routes:
        check_route_path(route, code, issues)
    check_response(code, literals, issues)
    check_route_inputs(routes, code, issues)
    check_wrapper_types(code, issues)
    return issues


def inspect(part, file_path):
    ext = os.path.splitext(file_path.lower())[1]
    if ext not in TARGET_EXT:
        return []
    noqa_map = build_noqa_map(part)
    code, literals = scan_source(part, ext)
    issues = check_java(code) if ext == ".java" else check_python(code, literals)
    return [i for i in issues if not is_exempt(noqa_map, i["_line"], i["id"])]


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
        "Workspace shell hook blocked this write. 违反《API技术规范》硬约束，请修改后重新写入。",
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


# ==================== 自测（python check-api.py --selftest） ====================

def selftest():
    cases = [
        # ---- A1 / A2 / A3 / A4 / A5 ----
        ("api.py", '@app.get("/xft/users/{userId}/home-address")', False, "路径规范合规"),
        ("api.py", '@app.get("/Users/{userId}/getUserDetail")', True, "A1 路径含大写"),
        ("api.py", '@app.get("/users/{user_id}/home_address")', True, "A2 下划线与变量非驼峰"),
        ("api.py", '@app.get("/users/{userId}/home-address")', False, "A2 kebab + 驼峰合规"),
        ("api.py", '@app.get("/v1/%E2%83%A6%BC/123")', True, "A3 编码字符"),
        ("api.py", '@app.get("/user info")', True, "A3 空格"),
        ("api.py", '@app.get("/zhaoshangyinhang/info")', True, "A4 汉语拼音"),
        ("api.py", '@app.get("/xft/info")', False, "A4 专有名词合规"),
        ("api.py", '@app.get("/do-encrypt-data")', True, "A5 GET 服务型路径"),
        ("api.py", '@app.get("/batch-publish-msg")', True, "A5 GET 批量服务"),
        ("api.py", '@app.post("/batch-publish-msg")', False, "A5 POST 服务型合规"),
        # ---- A6 / A7 ----
        ("api.py", 'resp = {"user_name": "tom", "id_list": []}', True, "A6 响应字段非驼峰"),
        ("api.py", 'resp = {"returnCode": "SUC0000", "accessNo": "123"}', False, "A6 驼峰合规"),
        ("api.py", '{"id": 12345678901234567890}', True, "A7 超长整数"),
        ("api.py", 'amount: float = 1.23', True, "A7 金额 float"),
        ("api.py", '{"id": "12345678901234567890", "amount": "88.88"}', False, "A7 字符串合规"),
        # ---- A8 / A9 ----
        ("api.py", '@app.post("/orders")\ndef f(payload: str = Body(...)):', True, "A8 请求体裸标量"),
        ("api.py", '@app.post("/orders")\ndef f(payload: OrderDTO = Body(...)):', False, "A8 模型入参合规"),
        ("api.py", '@app.get("/users")\ndef f():\n    return request.args.get("id")', True, "A9 Flask 直接取参"),
        ("api.py", '@app.post("/orders")\ndef f(body: dict):', True, "A9 裸 dict 入参"),
        ("api.py", '@app.post("/orders")\ndef f(body: OrderDTO):', False, "A9 模型入参合规"),
        # ---- A10 ----
        ("api.py", '@app.get("/users")\ndef f():\n    return session.query(User).all()', True, "A10 全量查询"),
        ("api.py", '@app.get("/users")\ndef f():\n    return session.query(User).limit(10).all()', False, "A10 分页合规"),
        ("api.py", '@app.get("/users")\ndef f():\n    return db.execute("SELECT * FROM users")', True, "A10 SELECT * 无 LIMIT"),
        # ---- D1 ----
        ("api.py", 'class UserDTO(BaseModel):\n    id: int\n    age: int', True, "D1 裸基本类型字段"),
        ("api.py", 'class UserDTO(BaseModel):\n    id: Optional[int] = None', False, "D1 Optional 合规"),
        ("api.py", 'class Plain:\n    id: int', False, "D1 非 DTO 类不检查"),
        # ---- Java：A1~A5 路径规范 ----
        ("UserController.java", '@GetMapping("/xft/users/{userId}/home-address")', False, "Java 路径合规"),
        ("UserController.java", '@GetMapping("/Users/{userId}/getUserDetail")', True, "Java A1 路径大写"),
        ("UserController.java", '@GetMapping("/users/{user_id}/home_address")', True, "Java A2 下划线与非驼峰变量"),
        ("UserController.java", '@RequestMapping(value = "/do-encrypt-data", method = RequestMethod.GET)', True, "Java A5 GET 服务型路径"),
        ("UserController.java", '@PostMapping("/batch-publish-msg")', False, "Java POST 服务型合规"),
        # ---- Java：A6 / A7 / A8 / A9 / A10 / D1 ----
        ("UserDTO.java", 'public class UserDTO {\n    @JsonProperty("user_name")\n    private String userName;\n}', True, "Java A6 字段别名非驼峰"),
        ("UserDTO.java", 'public class UserDTO {\n    @JsonProperty("userName")\n    private String userName;\n}', False, "Java A6 驼峰合规"),
        ("Plain.java", 'public class Plain {\n    void f() { long x = 12345678901234567890L; }\n}', True, "Java A7 超长 long 字面量"),
        ("UserDTO.java", 'public class UserDTO {\n    private String id = "12345678901234567890";\n}', False, "Java A7 字符串合规"),
        ("UserController.java", '@GetMapping("/users")\npublic UserDTO get(@RequestParam long userId) { return null; }', True, "Java A8 基本类型入参"),
        ("UserController.java", '@GetMapping("/users")\npublic UserDTO get(@RequestParam Long userId) { return null; }', False, "Java A8 包装类型合规"),
        ("UserController.java", '@PostMapping("/orders")\npublic void create(@RequestBody OrderDTO orderDTO) { }', True, "Java A9 DTO 未校验"),
        ("UserController.java", '@PostMapping("/orders")\npublic void create(@RequestBody @Valid OrderDTO orderDTO) { }', False, "Java A9 @Valid 合规"),
        ("UserController.java", '@GetMapping("/users")\npublic List<User> list() {\n    return userMapper.findAll();\n}', True, "Java A10 无分页全量查询"),
        ("UserController.java", '@GetMapping("/users")\npublic Page<User> list(Pageable pageable) {\n    return repo.findAll(pageable);\n}', False, "Java A10 Pageable 合规"),
        ("UserDTO.java", 'public class UserDTO {\n    private long id;\n    private int status;\n}', True, "Java D1 基本类型字段"),
        ("UserDTO.java", 'public class UserDTO {\n    private Long id;\n    private Integer status;\n}', False, "Java D1 包装类型合规"),
        # ---- 注释 / noqa / 文件类型 ----
        ("UserController.java", '// @GetMapping("/Users/x")\npublic class Plain {}', False, "Java 注释不误报"),
        ("UserController.java", '@GetMapping("/Users/x") // noqa: api-A1', False, "Java // noqa 豁免"),
        ("api.py", '# @app.get("/Users/x")\npass', False, "注释不误报"),
        ("api.py", '@app.get("/Users/x")  # noqa: api-A1', False, "noqa 豁免"),
        ("api.py", '{"user_name": "x"}  # noqa: api-all', False, "noqa all 豁免"),
        ("config.yaml", '{"user_name": "x"}', False, "非目标文件不检查"),
    ]
    passed = 0
    for path, content, expect_block, label in cases:
        issues = inspect(content, path)
        blocked = bool(issues)
        ok = blocked == expect_block
        passed += int(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {label} -> {'拦截' if blocked else '放行'}"
              + (f" ({','.join(sorted({i['id'] for i in issues}))})" if issues else ""))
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
