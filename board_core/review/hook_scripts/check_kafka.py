#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kafka 开发规范 · 代码编写门禁 Hook
================================================================
作用：把《Kafka开发规范.md》中的【强制】条款转成硬约束，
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
    R1  §2  重要消息必须设置唯一 key —— 禁止常量 / null / None 作为 key
    R2  §3  连接配置使用网关域名或全部节点地址，并配置端口号
            · 单个域名:端口          → 允许
            · 2 个及以上 IP:端口     → 允许（逗号分隔）
            · 单个 IP / 缺端口       → 拦截

设计说明：
    - 只检查"本次写入的新内容"，不回溯历史存量代码（与 check-secret.py 一致）；
    - 异常一律 exit 0（fail-open），避免 hook 自身故障阻塞正常开发；
    - 字符串字面量与注释分开处理：注释剔除避免误报，字符串保留用于识别 key 常量；
    - 通过参数切分 + 括号配对定位 send / ProducerRecord 的 key 实参，避免正则误伤。
"""

import json
import os
import re
import sys

# ==================== 配置区 ====================

RULE_TITLE = {
    "R1": "【强制】重要消息设置唯一 key（禁止常量 / null）",
    "R2": "【强制】连接使用网关域名或全部节点地址，并配置端口",
}

CODE_EXT = {".java", ".py"}
CONF_EXT = {".yaml", ".yml", ".properties", ".conf", ".config"}
TARGET_EXT = CODE_EXT | CONF_EXT

# Java 中发送消息 / 构造消息的入口（括号配对后取 key 实参）
JAVA_SEND_PATTERNS = [
    r"\bkafkaTemplate\w*\s*\.\s*send(?:Default)?\s*\(",
    r"\b(?:kafkaProducer|producer)\s*\.\s*send\s*\(",
    r"\bProducerRecord\s*(?:<[^>]*>)?\s*\(",
]

# Python 中发送消息 / 构造消息的入口
PY_SEND_PATTERNS = [
    r"\b(?:producer|kafka_producer|kafkaProducer|aioProducer)\s*\.\s*(?:send|send_and_wait|produce)\s*\(",
    r"\bProducerRecord\s*\(",
]

# 视为"未设置唯一 key"的表达式
BAD_KEY_LITERALS = {"null", "none", "nil", "undefined", "true", "false", "''", '""'}

# 变量引用 / 占位符：配置值跳过校验（与 check-secret.py 的变量引用处理一致）
VAR_REF_RES = [
    re.compile(r"^\$\{?[^}]+\}?$"),
    re.compile(r"^<[^>]+>$"),
    re.compile(r"^@[^@]+@$"),
]

IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")

# 代码中出现 bootstrap 配置的取值（Java props.put / Kafka 客户端参数 / Python 关键字参数）
BOOTSTRAP_VALUE_RES = [
    re.compile(r'["\']bootstrap[.\-_]?servers["\']\s*,\s*["\']([^"\']+)["\']', re.I),
    re.compile(r'\bbootstrap[.\-_]?servers\b\s*[:=]\s*["\']([^"\']+)["\']', re.I),
]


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


def strip_config_comments(text):
    """剔除 yaml / properties 的注释行与行尾注释。"""
    kept = []
    for line in text.splitlines(keepends=True):
        body = line.lstrip()
        if body.startswith("#") or body.startswith("!"):
            kept.append("\n" if line.endswith("\n") else "")
        else:
            kept.append(re.sub(r"\s+#.*$", "", line.rstrip("\r\n")) + ("\n" if line.endswith("\n") else ""))
    return "".join(kept)


# ==================== 参数解析工具 ====================

def split_args(arg_str):
    """按逗号切分实参，兼容嵌套括号 / 引号 / 转义。"""
    args, buf = [], []
    depth, quote, escaped = 0, None, False
    for ch in arg_str:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if quote:
            buf.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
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
    tail = "".join(buf).strip()
    if tail:
        args.append(tail)
    return args


def find_calls(code, patterns):
    """找到所有匹配的调用，返回其实参字符串列表。"""
    results = []
    for pat in patterns:
        for m in re.finditer(pat, code):
            start = m.end()
            i, depth, quote, escaped = start, 1, None, False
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
                        break
                i += 1
            if depth == 0:
                results.append(code[start:i])
    return results


def is_bad_key(expr):
    """判断 key 实参是否为常量 / null / None（即未设置唯一 key）。"""
    e = expr.strip()
    if not e:
        return True
    if e.lower() in BAD_KEY_LITERALS:
        return True
    # 纯字符串字面量（含空串、纯字面量拼接，如 "a" + "b"）
    if re.fullmatch(r'(["\'`])[\s\S]*\1', e):
        return True
    # 纯数字字面量
    if re.fullmatch(r"-?\d+(?:\.\d+)?[fFlLdD]?", e):
        return True
    # 典型的时间戳 + 业务 ID / UUID 等表达式视为合规
    return False


def extract_key(args_str, lang):
    """从实参中提取 key 表达式；优先关键字参数 key=。"""
    args = split_args(args_str)
    if not args:
        return None
    for arg in args:
        m = re.match(r"^\s*key\s*=\s*(.*)$", arg, re.I)
        if m:
            return m.group(1).strip()
    if lang == "java":
        # send(topic, key, value) / ProducerRecord(topic, key, value[, ...])
        if len(args) >= 4:            # send(topic, partition, key, value)
            return args[2]
        if len(args) >= 2:            # send(topic, key, value)
            return args[1]
    else:
        # kafka-python: send(topic, value=None, key=None) → key 为第 3 个位置参数
        if len(args) >= 3:
            return args[2]
    return None


# ==================== 违规收集 ====================

def add(issues, rule_id, hit, suggest):
    issues.append({
        "id": rule_id,
        "title": RULE_TITLE[rule_id],
        "hit": hit.strip(),
        "suggest": suggest,
    })


# ==================== R1：唯一 key ====================

KEY_SUGGEST = (
    '使用唯一 key，例如 Java: System.currentTimeMillis() + "-" + businessId；'
    'Python: f"{int(time.time() * 1000)}-{business_id}"。禁止常量 / null / None'
)

def check_key_rule(code, patterns, lang, issues):
    for args_str in find_calls(code, patterns):
        key_expr = extract_key(args_str, lang)
        if key_expr is not None and is_bad_key(key_expr):
            add(issues, "R1", f"消息 key 为常量/空值: {key_expr[:60]}", KEY_SUGGEST)
            break


# ==================== R2：连接配置 ====================

def looks_like_ip(host):
    h = host.strip().strip("[]")
    if IPV4_RE.match(h):
        try:
            return all(0 <= int(p) <= 255 for p in h.split("."))
        except ValueError:
            return False
    # 简化的 IPv6 判断：非字母开头且含冒号
    if ":" in h and not re.match(r"^[A-Za-z]", h):
        return True
    return False


def validate_bootstrap_value(raw_value):
    """校验 bootstrap-servers 取值，返回问题描述或 None。"""
    v = raw_value.strip().strip("\"'")
    if not v:
        return None
    for pattern in VAR_REF_RES:
        if pattern.match(v):
            return None  # 变量引用 / 占位符，运行时才能确定，跳过

    nodes = [n.strip() for n in v.split(",") if n.strip()]
    if not nodes:
        return None

    # 逐节点校验 host:port
    hosts = []
    for node in nodes:
        if node.startswith("["):                       # [IPv6]:port
            m = re.match(r"^\[([^\]]+)\]:(\d+)$", node)
            if not m:
                return f"节点 '{node}' 格式错误，应为 [IPv6]:端口"
            hosts.append(m.group(1))
            continue
        if ":" not in node:
            return f"节点 '{node}' 缺少端口号，无法保证高可用"
        host, port = node.rsplit(":", 1)
        if not host or not port.isdigit() or not (0 < int(port) <= 65535):
            return f"节点 '{node}' 格式错误，应为 域名:端口 或 IP:端口"
        hosts.append(host)

    # 单节点只允许域名（非 IP），单 IP 无法保证高可用
    if len(nodes) == 1 and looks_like_ip(hosts[0]):
        return (
            f"仅配置单个 IP 节点 '{nodes[0]}'，无法保证高可用；"
            "请使用网关域名:端口，或配置 2 个及以上 IP:端口（逗号分隔）"
        )
    return None


def check_bootstrap_in_code(code, issues):
    if not re.search(r"bootstrap[.\-_]?servers", code, re.I):
        return

    candidates = []
    for pattern in BOOTSTRAP_VALUE_RES:
        for m in pattern.finditer(code):
            candidates.append(m.group(1))

    # Python 列表写法：bootstrap_servers=['host:port', 'host:port']
    for m in re.finditer(r"\bbootstrap[.\-_]?servers\b\s*[:=]\s*\[([^\]]*)\]", code, re.I):
        items = re.findall(r"[\"']([^\"']+)[\"']", m.group(1))
        if items:
            candidates.append(",".join(items))

    for candidate in candidates:
        issue = validate_bootstrap_value(candidate)
        if issue:
            add(issues, "R2", f"代码中的 bootstrap 配置 {candidate[:50]}: {issue}",
                "使用网关域名:端口（如 kafka-gateway.cmbchina.cn:9092），或 2 个及以上 IP:端口 逗号分隔，且每个节点必须带端口")
            break


def check_bootstrap_in_config(text, issues):
    for line in strip_config_comments(text).splitlines():
        stripped = line.strip()
        m = re.match(r"^\s*([^=:]+)\s*[=:]\s*(.*)$", stripped)
        if not m:
            continue
        key = m.group(1).strip().lower().replace("_", "-")
        if not re.search(r"(?:^|\.)bootstrap[-.]servers$", key):
            continue
        issue = validate_bootstrap_value(m.group(2))
        if issue:
            add(issues, "R2", f"{m.group(1).strip()}={m.group(2).strip()[:50]}: {issue}",
                "使用网关域名:端口（如 kafka-gateway.cmbchina.cn:9092），或 2 个及以上 IP:端口 逗号分隔，且每个节点必须带端口")
            break


# ==================== 分语言检查 ====================

def check_java(code, literals):
    issues = []
    check_key_rule(code, JAVA_SEND_PATTERNS, "java", issues)
    check_bootstrap_in_code(code, issues)
    return issues


def check_python(code, literals):
    issues = []
    check_key_rule(code, PY_SEND_PATTERNS, "py", issues)
    check_bootstrap_in_code(code, issues)
    return issues


def check_config(text):
    issues = []
    check_bootstrap_in_config(text, issues)
    return issues


# ==================== 主流程 ====================

def inspect(part, file_path):
    ext = os.path.splitext(file_path.lower())[1]
    if ext not in TARGET_EXT:
        return []
    if ext in CODE_EXT:
        code, literals = scan_source(part, ext)
        return check_java(code, literals) if ext == ".java" else check_python(code, literals)
    return check_config(part)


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
        "Workspace shell hook blocked this write. 违反《Kafka开发规范》硬约束，请修改后重新写入。",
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


# ==================== 自测（python check-kafka.py --selftest） ====================

def selftest():
    cases = [
        # ---- R1 Java ----
        ("Demo.java", 'kafkaTemplate.send("topics", "FIXED_KEY", message);', True, "R1 Java 常量 key"),
        ("Demo.java", 'kafkaTemplate.send("topics", null, message);', True, "R1 Java null key"),
        ("Demo.java", 'kafkaTemplate.send("topics", 0, "FIXED", message);', True, "R1 Java 分区重载常量 key"),
        ("Demo.java", 'String key = System.currentTimeMillis() + "-" + businessId; kafkaTemplate.send("topics", key, message);', False, "R1 Java 唯一 key 合规"),
        ("Demo.java", 'producer.send(new ProducerRecord<byte[], byte[]>("topics", "FIXED", message));', True, "R1 Java ProducerRecord 常量 key"),
        ("Demo.java", 'producer.send(new ProducerRecord<byte[], byte[]>("topics", key, message));', False, "R1 Java ProducerRecord 合规"),
        ("Demo.java", '// kafkaTemplate.send("topics", "FIXED_KEY", message);', False, "注释不误报"),
        # ---- R1 Python ----
        ("demo.py", "producer.send('topics', key='FIXED_KEY', value=msg)", True, "R1 Python 常量 key"),
        ("demo.py", "producer.send('topics', value=msg, key=None)", True, "R1 Python None key"),
        ("demo.py", "producer.produce('topics', value=msg, key='FIXED')", True, "R1 Python produce 常量 key"),
        ("demo.py", "producer.send('topics', msg, 'FIXED')", True, "R1 Python 位置参数常量 key"),
        ("demo.py", 'producer.send("topics", key=f"{int(time.time()*1000)}-{business_id}", value=msg)', False, "R1 Python 唯一 key 合规"),
        # ---- R2 配置 ----
        ("application.yaml", "spring:\n  kafka:\n    bootstrap-servers: kafka-gateway.cmbchina.cn:9092\n", False, "R2 单域名+端口合规"),
        (".env.properties", "bee.kafka.xxx.bootstrap-servers=55.6.70.35:6379,55.6.70.35:6380\n", False, "R2 多 IP+端口合规"),
        (".env.properties", "spring.kafka.bootstrap-servers=55.6.70.35\n", True, "R2 单 IP 无端口"),
        ("application.yaml", "spring:\n  kafka:\n    bootstrap-servers: 55.6.70.35:9092\n", True, "R2 单 IP 有端口"),
        ("application.yaml", "spring:\n  kafka:\n    bootstrap-servers: ${KAFKA_SERVERS}\n", False, "R2 变量引用跳过"),
        # ---- R2 代码内配置 ----
        ("KafkaConfig.java", 'props.put("bootstrap.servers", "55.6.70.35");', True, "R2 Java 代码单 IP 无端口"),
        ("kafka_client.py", "KafkaProducer(bootstrap_servers=['55.6.70.35:9092'])", True, "R2 Python 代码单 IP"),
        ("kafka_client.py", "KafkaProducer(bootstrap_servers='kafka-gateway.cmbchina.cn:9092')", False, "R2 Python 代码域名合规"),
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
