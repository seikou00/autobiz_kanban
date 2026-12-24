#!/usr/bin/env python3
# -*- coding: utf-8 -*-


import json
import os
import re
import sys

# ==================== 配置区 ====================

RULE_TITLE = {
    "R1": "【强制】禁止使用阻塞式/高耗时/高风险命令",
    "R2": "【强制】key 不包含特殊字符",
    "R3": "【强制】主从模式配置全部哨兵节点",
    "R4": "【强制】应用配置实例所有节点",
    "R5": "【强制】禁止使用 Lettuce 客户端",
}

CODE_EXT = {".java", ".py"}
CONF_EXT = {".yaml", ".yml", ".properties", ".xml", ".conf", ".config"}
TARGET_EXT = CODE_EXT | CONF_EXT

MIN_SENTINEL_NODES = 3   # 哨兵建议至少 3 个（quorum 要求奇数 >=3）
MIN_CLUSTER_NODES = 3    # Redis Cluster 至少 3 个主节点

# 裸命令字符串（用于拦截 execute_command("KEYS", ...) 这类写法）
COMMAND_LITERAL_RES = [
    (re.compile(r"\bKEYS\b", re.I), "*", "KEYS 通配范围查询", "改用 SCAN / scan_iter 增量迭代"),
    (re.compile(r"\bFLUSHALL\b", re.I), "ASYNC", "FLUSHALL 清空全部数据", "改用云服务自助清理或 FLUSHALL ASYNC / asynchronous=True"),
    (re.compile(r"\bFLUSHDB\b", re.I), "ASYNC", "FLUSHDB 清空当前库", "改用云服务自助清理或异步清空"),
    (re.compile(r"\bHGETALL\b", re.I), "", "HGETALL 全量遍历", "子 key 过多时改用 HSCAN 渐进式遍历"),
]

# Java 危险方法调用
JAVA_PATTERNS = [
    (re.compile(r"(?<![\w$])keys\s*\(", re.I), "KEYS 范围查询", "改用 SCAN 增量迭代查询，禁止线上 KEYS *"),
    (re.compile(r"\.del\s*\(", re.I), "DEL 阻塞删除", "改用 UNLINK 非阻塞删除"),
    (re.compile(r"\.(?:flushDB|flushdb)\s*\(([^)]*)\)", re.I), "FLUSHDB 清空当前库", "改用云服务自助清理或 FLUSHALL ASYNC"),
    (re.compile(r"\.(?:flushAll|flushall)\s*\(([^)]*)\)", re.I), "FLUSHALL 清空全部数据", "改用云服务自助清理或 flushAllAsync()"),
    (re.compile(r"\.(?:hgetAll|hgetall)\s*\(", re.I), "HGETALL 全量遍历", "子 key 过多时改用 HSCAN 渐进式遍历"),
]
JAVA_DELETE_RE = re.compile(
    r"\b(?:jedis|redisTemplate|stringRedisTemplate|redisOperations|redisConnection|clusterConnection|ops)\s*\.\s*delete\s*\(",
    re.I,
)
JAVA_REDIS_CTX_RE = re.compile(
    r"\b(?:jedis|RedisTemplate|StringRedisTemplate|RedisOperations|RedisConnection|springframework\.data\.redis|redis\.clients)\b",
    re.I,
)

# Python(redis-py) 危险方法调用
REDIS_CTX_RE = re.compile(
    r"(?:\bimport\s+redis\b|\bfrom\s+redis\b|\bredis\.asyncio\b|\baioredis\b|"
    r"\bRedis\s*\(|\bStrictRedis\s*\(|\bRedisCluster\s*\()",
    re.I,
)
PY_PATTERNS = [
    # dict.keys() 无参数，因此"带参数"的 .keys(...) 基本可判定为 Redis KEYS
    (re.compile(r"\.keys\s*\(\s*(?!\))", re.I), "KEYS 范围查询", "改用 SCAN / scan_iter 增量迭代，禁止线上 KEYS *"),
    (re.compile(r"\.flushdb\s*\(([^)]*)\)", re.I), "FLUSHDB 清空当前库", "改用云服务自助清理或异步清空"),
    (re.compile(r"\.flushall\s*\(([^)]*)\)", re.I), "FLUSHALL 清空全部数据", "改用云服务自助清理或 flushall(asynchronous=True)"),
    (re.compile(r"\.hgetall\s*\(", re.I), "HGETALL 全量遍历", "子 key 过多时改用 HSCAN / hscan 渐进式遍历"),
]
PY_DELETE_KEY_RE = re.compile(r"\.delete\s*\(\s*([\"'])([^\"']*:+[^\"']*)\1")
PY_RAW_COMMAND_RE = re.compile(
    r"execute_command\s*\(\s*([\"'])\s*(?:KEYS|FLUSHALL|FLUSHDB|HGETALL|DEL)\b",
    re.I,
)

# 作为 Redis key 首参出现的方法（仅在确认 Redis 上下文时启用）
REDIS_KEY_METHODS = (
    r"(?:set|get|setex|setnx|psetex|del|unlink|exists|expire|pexpire|pttl|ttl|"
    r"incr|incrby|decr|hset|hget|hmset|hmget|hdel|hincrby|lpush|rpush|lpop|rpop|"
    r"llen|lrange|sadd|srem|smembers|sismember|zadd|zrem|zrange|zscore|mget|mset|"
    r"blpop|brpop|type|dump|restore)"
)
ARG_LIT_RE = re.compile(
    r"\b" + REDIS_KEY_METHODS + r"\s*\(\s*([\"'])((?:\\.|(?!\1).)*)\1",
    re.I | re.S,
)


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

        # XML 注释
        if ext == ".xml" and text[i:i + 4] == "<!--":
            while i < n and text[i:i + 3] != "-->":
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            i = min(i + 3, n)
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


def strip_config_comments(text, ext):
    """剔除 yaml/properties/xml 的注释行。"""
    if ext == ".xml":
        return re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    kept = []
    for line in text.splitlines(keepends=True):
        body = line.lstrip()
        if body.startswith("#") or body.startswith("!"):
            kept.append("\n" if line.endswith("\n") else "")
        else:
            kept.append(re.sub(r"\s+#.*$", "", line.rstrip("\r\n")) + ("\n" if line.endswith("\n") else ""))
    return "".join(kept)


# ==================== 违规收集 ====================

def add(issues, rule_id, hit, suggest):
    issues.append({
        "id": rule_id,
        "title": RULE_TITLE[rule_id],
        "hit": hit.strip(),
        "suggest": suggest,
    })


def check_command_literals(literals, issues):
    """拦截字符串形式的裸命令，如 execute_command("KEYS", ...) / "FLUSHALL"。"""
    for literal in literals:
        upper = literal.strip().upper()
        for regex, allowed_token, hit, suggest in COMMAND_LITERAL_RES:
            if not regex.search(upper):
                continue
            if allowed_token and allowed_token in upper:
                continue  # FLUSHALL ASYNC 属允许写法
            if hit == "KEYS 通配范围查询" and "*" not in literal:
                continue
            add(issues, "R1", f"命中裸命令字符串: {literal[:60]}", suggest)


def check_key_literals(code, literals, issues, redis_context):
    """R2：检查 key 字面量是否含空格 / 单引号 / 双引号 / 转义字符。"""
    candidates = []

    # 1) Redis 方法首参
    if redis_context:
        for match in ARG_LIT_RE.finditer(code):
            candidates.append(match.group(2))

    # 2) 形似 key 的字面量（含冒号），排除 URL / JDBC / Java 包方法引用
    for literal in literals:
        if ":" not in literal:
            continue
        low = literal.lower()
        if low.startswith(("http://", "https://", "jdbc:", "redis://", "rediss://")):
            continue
        if re.match(r"^[a-zA-Z_][\w]*(?:\.[a-zA-Z_][\w]*)+:[A-Za-z_]", literal):
            continue  # com.example:method 之类
        candidates.append(literal)

    forbidden = (" ", "'", '"', "\\")
    seen = set()
    for value in candidates:
        if value in seen:
            continue
        seen.add(value)
        if any(c in value for c in forbidden):
            add(
                issues, "R2",
                f"含特殊字符的 key: {value[:60]}",
                "key 禁止包含空格、英文单/双引号、转义字符(\\)，请使用冒号分隔的字母数字组合，如 user:1001",
            )
            break


# ==================== 分语言检查 ====================

def check_java(code, literals):
    issues = []
    redis_ctx = bool(JAVA_REDIS_CTX_RE.search(code))

    for pattern, hit, suggest in JAVA_PATTERNS:
        match = pattern.search(code)
        if not match:
            continue
        # flushAllAsync() 是允许的异步写法
        if "flushall" in hit.lower() and match.lastindex:
            if "async" in (match.group(1) or "").lower():
                continue
        add(issues, "R1", hit, suggest)

    if JAVA_DELETE_RE.search(code):
        add(issues, "R1", "delete 阻塞删除", "改用 UNLINK 非阻塞删除")

    check_command_literals(literals, issues)
    check_key_literals(code, literals, issues, redis_ctx)

    # R5：Lettuce
    if re.search(r"\blettuce\b|LettuceConnectionFactory|io\.lettuce", code, re.I):
        add(issues, "R5", "代码中出现 Lettuce 客户端", "禁止使用 Lettuce，请改用 Jedis（并排除 spring-data-redis 默认 Lettuce 依赖）")

    # R3 / R4：代码内构造的连接配置
    if re.search(r"RedisSentinelConfiguration", code, re.I):
        cnt = len(re.findall(r"\.addSentinel\s*\(", code, re.I))
        if cnt == 1:
            add(issues, "R3", "仅配置 1 个哨兵节点", "配置全部哨兵节点（至少 3 个），避免单哨兵故障无法识别主从切换")
    if re.search(r"RedisClusterConfiguration", code, re.I):
        cnt = len(re.findall(r"\.(?:addClusterNode|addNode|clusterNode)\s*\(", code, re.I))
        if 0 < cnt < MIN_CLUSTER_NODES:
            add(issues, "R4", f"仅配置 {cnt} 个集群节点", "配置实例所有数据节点（至少 3 个）")

    return issues


def check_python(code, literals):
    issues = []
    redis_ctx = bool(REDIS_CTX_RE.search(code))

    for pattern, hit, suggest in PY_PATTERNS:
        match = pattern.search(code)
        if not match:
            continue
        # flushall(asynchronous=True) 属允许写法
        if "flush" in hit.lower() and match.lastindex:
            if re.search(r"asynchronous\s*=\s*True", match.group(1) or "", re.I):
                continue
        add(issues, "R1", hit, suggest)

    if PY_DELETE_KEY_RE.search(code) or (redis_ctx and re.search(r"\.delete\s*\(", code)):
        add(issues, "R1", "delete 阻塞删除", "改用 unlink 非阻塞删除")

    if PY_RAW_COMMAND_RE.search(code):
        add(issues, "R1", "execute_command 调用高风险命令", "改用 SCAN / UNLINK / HSCAN 等安全替代命令")

    check_command_literals(literals, issues)
    check_key_literals(code, literals, issues, redis_ctx)

    # R3：Sentinel([('host', port), ...])
    if re.search(r"\bSentinel\s*\(", code):
        match = re.search(r"Sentinel\s*\(\s*\[(.*?)\]", code, re.S)
        if match:
            cnt = len(re.findall(r"\(\s*[\"'][^\"']+[\"']\s*,\s*\d+", match.group(1)))
            if 0 < cnt < MIN_SENTINEL_NODES:
                add(issues, "R3", f"仅配置 {cnt} 个哨兵节点", "配置全部哨兵节点（至少 3 个）")

    # R4：RedisCluster(startup_nodes=[...])
    if re.search(r"\bRedisCluster\s*\(", code):
        match = re.search(r"startup_nodes\s*=\s*\[(.*?)\]", code, re.S)
        if match:
            cnt = len(re.findall(r"[\"'][^\"']+[\"']\s*:\s*\d+", match.group(1)))
            if 0 < cnt < MIN_CLUSTER_NODES:
                add(issues, "R4", f"仅配置 {cnt} 个集群节点", "配置实例所有数据节点（至少 3 个）")

    return issues


def check_node_config(text, kind, issues):
    """从 yaml / properties 中解析 sentinel.nodes 或 cluster.nodes 并校验节点数量。"""
    lines = text.splitlines()
    minimum = MIN_SENTINEL_NODES if kind == "sentinel" else MIN_CLUSTER_NODES
    rule_id = "R3" if kind == "sentinel" else "R4"
    full_key = "哨兵节点" if kind == "sentinel" else "集群数据节点"

    for idx, line in enumerate(lines):
        stripped = line.strip()
        match = re.match(r"^(?:[\w.\-]+\.)?nodes\s*[:=]\s*(.*)$", stripped, re.I)
        if not match:
            continue
        context = "\n".join(lines[max(0, idx - 6):idx + 1]).lower()
        if kind not in context:
            continue

        value = match.group(1).strip()
        entries = []
        if value:
            entries = re.findall(r"[\w.\-]+:\d+", value)
        else:
            # yaml 列表形式：nodes:\n  - host:port
            base_indent = len(line) - len(line.lstrip())
            for follow in lines[idx + 1:]:
                if not follow.strip():
                    continue
                indent = len(follow) - len(follow.lstrip())
                item = follow.strip()
                if indent <= base_indent and not item.startswith("-"):
                    break
                if item.startswith("-"):
                    entries.extend(re.findall(r"[\w.\-]+:\d+", item))

        if 0 < len(entries) < minimum:
            add(
                issues, rule_id,
                f"{full_key}仅配置 {len(entries)} 个",
                f"配置实例全部{full_key}（至少 {minimum} 个），避免单节点故障导致无法识别切换",
            )
        break


def check_config(text, ext):
    issues = []
    clean = strip_config_comments(text, ext)

    # R5：Lettuce（pom.xml 的 lettuce-core、yaml 的 spring.redis.lettuce 等）
    if re.search(r"\blettuce\b", clean, re.I):
        add(issues, "R5", "配置/依赖中出现 Lettuce", "禁止使用 Lettuce，请改用 Jedis（排除 spring-data-redis 默认 Lettuce 依赖）")

    check_node_config(clean, "sentinel", issues)
    check_node_config(clean, "cluster", issues)
    return issues


# ==================== 主流程 ====================

def inspect(part, file_path):
    ext = os.path.splitext(file_path.lower())[1]
    if ext not in TARGET_EXT:
        return []
    if ext == ".java":
        code, literals = scan_source(part, ext)
        return check_java(code, literals)
    if ext == ".py":
        code, literals = scan_source(part, ext)
        return check_python(code, literals)
    return check_config(part, ext)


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
        "Workspace shell hook blocked this write. 违反《Redis开发规范》硬约束，请修改后重新写入。",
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


# ==================== 自测（python check-redis.py --selftest） ====================

def selftest():
    cases = [
        ("Demo.java", 'jedis.keys("user:*");', True, "R1 Java KEYS"),
        ("Demo.java", 'ScanParams p = new ScanParams().match("user:*");', False, "R1 Java SCAN 合规"),
        ("Demo.java", 'jedis.del("user:1001");', True, "R1 Java DEL"),
        ("Demo.java", 'jedis.unlink("user:1001");', False, "R1 Java UNLINK 合规"),
        ("Demo.java", 'jedis.hgetAll("hash:big");', True, "R1 Java HGETALL"),
        ("Demo.java", 'jedis.flushAllAsync();', False, "R1 Java 异步清理合规"),
        ("Demo.java", 'redisTemplate.opsForValue().set("user name:1001", "v");', True, "R2 key 含空格"),
        ("Demo.java", "redisTemplate.opsForValue().set('user\"name:1001', \"v\");", True, "R2 key 含双引号"),
        ("Demo.java", '// jedis.keys("user:*") 仅注释', False, "注释不误报"),
        ("Demo.java", 'import io.lettuce.core.RedisClient;', True, "R5 Lettuce"),
        ("demo.py", "r.keys('user:*')", True, "R1 Python KEYS"),
        ("demo.py", "d.keys()", False, "R1 Python dict.keys 不误报"),
        ("demo.py", "r.delete('user:1001')", True, "R1 Python delete"),
        ("demo.py", "r.hgetall('hash:big')", True, "R1 Python HGETALL"),
        ("demo.py", "r.flushall()", True, "R1 Python FLUSHALL"),
        ("demo.py", "r.flushall(asynchronous=True)", False, "R1 Python 异步清理合规"),
        ("demo.py", "r.set('user name:1001', 'v')", True, "R2 Python key 含空格"),
        (".env.yaml", "spring:\n  redis:\n    cluster:\n      nodes: 55.6.70.1:6379\n", True, "R4 单集群节点"),
        (".env.yaml", "spring:\n  redis:\n    sentinel:\n      nodes: 1.1.1.1:26379,2.2.2.2:26379,3.3.3.3:26379\n", False, "R3 全哨兵节点合规"),
        ("pom.xml", "<artifactId>lettuce-core</artifactId>", True, "R5 pom Lettuce"),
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
