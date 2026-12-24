#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import re
import sys

# 仅需要标准库；Python 3.8+

SQL_FILE_EXTS = {
    'java', 'xml', 'kt', 'kts', 'scala', 'groovy', 'py', 'js', 'ts', 'jsx', 'tsx',
    'mjs', 'cjs', 'go', 'php', 'rb', 'c', 'cc', 'cpp', 'h', 'hpp', 'cs',
    'sql', 'ddl', 'dml',
}
CONFIG_FILE_EXTS = {'properties', 'yml', 'yaml', 'conf', 'ini', 'env'}

# MySQL 常见保留字（覆盖高频误用项）
RESERVED_WORDS = {
    'order', 'group', 'desc', 'asc', 'index', 'key', 'range', 'primary',
    'usage', 'by', 'condition', 'schema',
}
DDL_KEYWORDS = {
    'primary', 'unique', 'key', 'constraint', 'index', 'character', 'default',
    'engine', 'charset', 'collate', 'auto_increment', 'comment', 'not', 'null',
}
COL_TYPES = {
    'int', 'integer', 'tinyint', 'smallint', 'mediumint', 'bigint', 'bit',
    'decimal', 'dec', 'numeric', 'fixed', 'float', 'double', 'real', 'bool',
    'boolean', 'varchar', 'nvarchar', 'char', 'nchar', 'date', 'datetime',
    'timestamp', 'time', 'year', 'binary', 'varbinary', 'text', 'tinytext',
    'mediumtext', 'longtext', 'blob',
}

# ---------------- 正则（编译一次复用） ----------------
RE_SEL_STAR = re.compile(r"""\bselect\s+(?:distinct\s+|all\s+)?(?:[`"']?[A-Za-z0-9_$]+[`"']?\s*\.\s*)?\*""", re.I)
RE_INS_NO_COLS = re.compile(
    r"""\binsert\s+(?:ignore\s+|low_priority\s+|delayed\s+)?into\s+[`"']?[A-Za-z0-9_$]+[`"']?"""
    r"""(?:\s*\.\s*[`"']?[A-Za-z0-9_$]+[`"']?)?\s+(?:values|value|select)\b""", re.I)
RE_JOIN = re.compile(r"""\b(?:left|right|inner|cross|full|outer)?\s*join\s+[`"']?([A-Za-z0-9_$.]+)[`"']?""", re.I)
RE_FROM_TABLE = re.compile(r"""\bfrom\s+[`"']?[A-Za-z0-9_$.]*?([A-Za-z0-9_$]+)[`"']?""", re.I)
RE_VERB = re.compile(r'^(select|update|delete|insert|create|alter|drop|truncate|replace)\b', re.I)
RE_JOIN_COUNT = re.compile(r'\bjoin\b', re.I)
RE_UPD_TARGET = re.compile(r"""\bupdate\s+[`"']?([A-Za-z0-9_$]+)[`"']?""", re.I)
RE_TYPE_NUM = re.compile(r"""[`"']?([A-Za-z_][A-Za-z0-9_$]*)[`"']?\s+(?:float|double|real)\b""", re.I)
RE_TYPE_ENUM_SET = re.compile(r"""[`"']?([A-Za-z_][A-Za-z0-9_$]*)[`"']?\s+(?:enum|set)\s*\(""", re.I)
RE_TYPE_LOB = re.compile(
    r"""[`"']?([A-Za-z_][A-Za-z0-9_$]*)[`"']?\s+"""
    r"""(?:json|blob|tinyblob|mediumblob|longblob|clob|lob|nclob|tinytext|text|mediumtext|longtext)\b""", re.I)
RE_CREATE_OBJ = re.compile(
    r"""\bcreate\s+(?:(?:unique|fulltext|spatial)\s+)?(?:table|database|schema|index)\s+"""
    r"""(?:if\s+not\s+exists\s+)?[`"']?([A-Za-z_][A-Za-z0-9_$]*)[`"']?""", re.I)
RE_COL = re.compile(r"""(^|[\n,(])\s*[`"']?([A-Za-z_][A-Za-z0-9_$]*)[`"']?\s+""", re.M)
RE_FIRST_TOK = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_$]*)')
RE_IDX = re.compile(r"""\b(?:index|key)\s+[`"']?([A-Za-z_][A-Za-z0-9_$]*)[`"']?\s*\(""", re.I)

RE_QUICK_SQL = re.compile(r'\b(?:select|insert|update|delete|join|create\s+(?:table|database|index))\b|jdbc:', re.I)
RE_QUICK_CFG = re.compile(r'datasource|jdbc:', re.I)

# 连接池探活配置（规范 §10）
POOLS = [
    {'detect': re.compile(r'druid', re.I), 'name': 'Druid',
     'required': ['time-between-eviction-runs-millis', 'keep-alive',
                  'max-evictable-idle-time-millis', 'min-evictable-idle-time-millis']},
    {'detect': re.compile(r'c3p0', re.I), 'name': 'c3p0',
     'required': ['maxIdleTime', 'idleConnectionTestPeriod',
                  'testConnectionOnCheckout', 'testConnectionOnCheckin']},
    {'detect': re.compile(r'hikari', re.I), 'name': 'Hikari',
     'required': ['max-lifetime', 'keep-alive-time']},
    {'detect': re.compile(r'tomcat', re.I), 'name': 'Tomcat JDBC',
     'required': ['time-between-eviction-runs-millis', 'test-while-idle',
                  'min-evictable-idle-time-millis']},
]
RE_JDBC = re.compile(r'jdbc:(mysql|mariadb|tdsql|acs[_-]?tdsql|ftc[_-]?tdsql)', re.I)

# 连接串必配参数（规范 §11）
URL_PARAMS_MYSQL = ['failOverReadOnly', 'secondsBeforeRetryMaster', 'queriesBeforeRetryMaster',
                    'serverTimezone', 'useUnicode', 'useSSL', 'characterEncoding',
                    'connectTimeout', 'socketTimeout']
URL_PARAMS_TDSQL = ['serverTimezone', 'useUnicode', 'useSSL', 'passwordCharacterEncoding',
                    'characterEncoding', 'connectTimeout', 'socketTimeout',
                    'tdsqlSendClientInfoEnable']
URL_PARAMS_FTC_EXTRA = ['logger']


# ---------------- 工具函数 ----------------
def make_line_map(text):
    """预存所有换行符位置，二分查找把字符偏移映射为行号"""
    starts = [0]
    for i, ch in enumerate(text):
        if ch == '\n':
            starts.append(i + 1)
    n = len(starts)

    def line_at(idx):
        lo, hi = 0, n - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid] <= idx:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    return line_at


def split_statements(text):
    """按分号切语句块，返回 [(块文本, 起始偏移, 结束偏移)]"""
    stmts = []
    start = 0
    for i, ch in enumerate(text):
        if ch == ';':
            stmts.append((text[start:i + 1], start, i + 1))
            start = i + 1
    if text[start:].strip():
        stmts.append((text[start:], start, len(text)))
    return stmts


def clean(snippet):
    return re.sub(r'\s+', ' ', snippet or '').strip()[:150]


# ---------------- SQL 检查 ----------------
def check_sql(text, add):
    line_at = make_line_map(text)

    def flag(rule, line, snippet, reason, fix, span=None):
        add({
            'rule': rule, 'line': line, 'snippet': clean(snippet),
            'reason': reason, 'fix': fix,
            'stmtStart': span[0] if span else line,
            'stmtEnd': span[1] if span else line,
        })

    # ---- 规则 3: 禁止 SELECT * ----
    for m in RE_SEL_STAR.finditer(text):
        ctx = text[m.start():m.start() + 200]
        if not re.search(r'\bfrom\b', ctx, re.I):
            continue
        flag('禁止使用 SELECT *（规范 §3）', line_at(m.start()), text[m.start():m.start() + 80],
             'SELECT * 解析开销大、无法利用索引优化，存在全表扫描风险',
             '明确写出所需字段，如 SELECT id, name, age FROM ...')

    # ---- 规则 8: INSERT 必须给出字段列表 ----
    for m in RE_INS_NO_COLS.finditer(text):
        flag('INSERT 必须给出字段列表（规范 §8）', line_at(m.start()), text[m.start():m.start() + 80],
             '不指定字段列表时，表结构变更后会直接报错拒绝插入',
             '明确指定字段列表，如 INSERT INTO user (id, name, age) VALUES (...)')

    # ---- 规则 7: JOIN 必须有关联条件 ----
    for m in RE_JOIN.finditer(text):
        rest = text[m.end():m.end() + 120].lstrip(';, \t\r\n')
        rest = re.sub(r'^as\s+[A-Za-z0-9_$]+', '', rest, flags=re.I).strip()
        ok = bool(re.match(r'^on\b', rest, re.I) or re.match(r'^using\s*\(', rest, re.I))
        if not ok:
            stripped = re.sub(r'^[`"\']?[A-Za-z0-9_$]+[`"\']?', '', rest).lstrip()
            ok = bool(re.match(r'^on\b', stripped, re.I) or re.match(r'^using\s*\(', stripped, re.I))
        if not ok:
            flag('JOIN 必须有关联条件（规范 §7）', line_at(m.start()), text[m.start():m.start() + 80],
                 '无关联条件的 JOIN 会产生笛卡尔积，严重影响 SQL 执行效率',
                 '为 JOIN 补充 ON 关联条件，如 JOIN b ON a.id = b.aid')

    # ---- 逐语句检查: 规则 5/6/9/4/2 ----
    for st_text, st_start, st_end in split_statements(text):
        head = st_text.lstrip()
        mv = RE_VERB.match(head)
        if not mv:
            continue
        verb = mv.group(1).lower()
        # 语句块可能以换行开头，按首个非空白字符定位真实行号
        first_non_ws = len(st_text) - len(st_text.lstrip())
        stmt_line = line_at(st_start + first_non_ws)
        span = (stmt_line, line_at(st_end))
        snip = st_text[:100]
        has_where = re.search(r'\bwhere\b', st_text, re.I) is not None

        # ---- 规则 9: 禁止不带条件的 SELECT/UPDATE/DELETE ----
        if verb == 'update' and not has_where:
            flag('禁止不带条件的 UPDATE（规范 §9）', stmt_line, snip,
                 '不带 WHERE 条件的 UPDATE 会全表更新，可能导致大面积数据误改',
                 "补充 WHERE 条件，如 UPDATE user SET name = 'x' WHERE id = 1", span)
        if verb == 'delete' and not has_where:
            flag('禁止不带条件的 DELETE（规范 §9）', stmt_line, snip,
                 '不带 WHERE 条件的 DELETE 会清空全表数据',
                 '补充 WHERE 条件，如 DELETE FROM user WHERE id = 1', span)
        if verb == 'select' and re.search(r'\bfrom\b', st_text, re.I) and not has_where:
            flag('禁止不带条件的 SELECT（规范 §9）', stmt_line, snip,
                 '不带 WHERE 条件的查询存在全表扫描风险',
                 '补充 WHERE 查询条件', span)

        # ---- 规则 5: UPDATE 子查询不能与 UPDATE 同表 ----
        if verb == 'update':
            um = RE_UPD_TARGET.match(head)
            if um:
                target = um.group(1).lower()
                for fm in RE_FROM_TABLE.finditer(st_text):
                    if fm.group(1).lower() == target:
                        flag('UPDATE 子查询禁止操作同一张表（规范 §5）',
                             line_at(st_start + fm.start()), snip,
                             'UPDATE 的子查询与 UPDATE 操作同一张表（%s），且应尽量避免子查询与关联表操作' % target,
                             '改写为直接 WHERE 条件，或将子查询拆分为独立语句', span)
                        break

        # ---- 规则 6: 批处理禁止超过 3 张表的复杂 JOIN ----
        if verb in ('select', 'update', 'delete'):
            join_count = len(RE_JOIN_COUNT.findall(st_text))
            if join_count + 1 > 3:
                flag('JOIN 表数量超过 3 张（规范 §6）', stmt_line, snip,
                     'JOIN 涉及 %d 张表，批处理中禁止超过 3 张表的复杂 JOIN，联机程序也应谨慎使用'
                     % (join_count + 1),
                     '控制 JOIN 在 3 张表（含）以内，或拆分为多次查询', span)

        # ---- 规则 2/4: DDL 字段类型与命名 ----
        if verb == 'create':
            cs = st_text

            type_checks = [
                (RE_TYPE_NUM, '禁止 FLOAT/DOUBLE 类型（规范 §2）',
                 '带小数的数值必须用 DECIMAL，如 price DECIMAL(18,2)'),
                (RE_TYPE_ENUM_SET, '禁止 ENUM/SET 类型（规范 §2）',
                 '改用 TINYINT + 字典表或 CHAR/VARCHAR 表达状态'),
                (RE_TYPE_LOB, '禁止 JSON/LOB/BLOB/CLOB 类型（规范 §2）',
                 '大对象内容请落对象存储，库内仅存引用；结构化内容改用 VARCHAR 拆字段'),
            ]
            for rx, rule, fix in type_checks:
                for tm in rx.finditer(cs):
                    ident = tm.group(1).lower()
                    if ident in DDL_KEYWORDS:
                        continue
                    bad = re.sub(r'^.*?\s+', '', tm.group(0))
                    flag(rule, line_at(st_start + tm.start()),
                         text[st_start + tm.start():st_start + tm.start() + 60],
                         '字段 %s 使用了禁用类型: %s' % (tm.group(1), bad), fix, span)

            # 命名规范: 小写 + 下划线、<=32 字符、禁用保留字
            name_checks = []
            for nm in RE_CREATE_OBJ.finditer(cs):
                name_checks.append(nm.group(1))
            for cm in RE_COL.finditer(cs):
                after = cs[cm.end():cm.end() + 40]
                first_tok = RE_FIRST_TOK.match(after)
                if first_tok and first_tok.group(1).lower() in COL_TYPES:
                    name_checks.append(cm.group(2))
            for im in RE_IDX.finditer(cs):
                name_checks.append(im.group(1))

            seen = set()
            for name in name_checks:
                low = name.lower()
                if low in seen:
                    continue
                seen.add(low)
                if re.search(r'[A-Z]', name):
                    flag('库名/表名/字段/索引必须小写+下划线（规范 §4）', stmt_line, name,
                         '标识符 %s 存在大写字母，违反统一小写规范' % name,
                         '改为小写 + 下划线，如 user_order', span)
                if len(name) > 32:
                    flag('标识符长度不得超过 32 字符（规范 §4）', stmt_line, name,
                         '标识符 %s 长度 %d 超过 32 字符限制' % (name, len(name)),
                         '缩短标识符至 32 字符以内', span)
                if low in RESERVED_WORDS:
                    flag('禁止使用 MySQL 关键字/保留字命名（规范 §4）', stmt_line, name,
                         '标识符 %s 是 MySQL 保留字' % name,
                         '换用非保留字命名，或加下划线前缀如 %s_info' % low, span)


# ---------------- 配置文件检查 ----------------
def norm_keys(text):
    """归一化: 小写 + 去掉 -/_，兼容 maxIdleTime 与 max-idle-time"""
    return text.lower().replace('-', '').replace('_', '')


def has_key(norm_text, key):
    return key.lower().replace('-', '').replace('_', '') in norm_text


def check_config(text, add):
    def flag(rule, reason, fix):
        add({'rule': rule, 'line': 1, 'snippet': '(配置文件整体检测)',
             'reason': reason, 'fix': fix,
             'stmtStart': 1, 'stmtEnd': text.count('\n') + 1})

    if not RE_QUICK_CFG.search(text):
        return

    # ---- 规则 10: 连接池探活配置 ----
    norm = norm_keys(text)
    for p in POOLS:
        if not p['detect'].search(text):
            continue
        missing = [k for k in p['required'] if not has_key(norm, k)]
        if missing:
            flag('连接池探活配置不完整（规范 §10）',
                 '检测到使用 %s 连接池，但缺少探活配置: %s' % (p['name'], ', '.join(missing)),
                 '按规范补充 %s 探活参数（spring.datasource.* 或 bee.persistence.*.datasource.* 前缀）'
                 % p['name'])

    # ---- 规则 11: 连接串必配参数 ----
    url_m = RE_JDBC.search(text)
    if not url_m:
        return
    kind = url_m.group(1).lower()
    if kind in ('mysql', 'mariadb'):
        label, required = 'MYSQL', list(URL_PARAMS_MYSQL)
    elif 'ftc' in kind:
        label, required = 'FTC-TDSQL', URL_PARAMS_TDSQL + URL_PARAMS_FTC_EXTRA
    else:
        label, required = 'ACS-TDSQL', list(URL_PARAMS_TDSQL)

    missing = [k for k in required if not has_key(norm, k)]
    if missing:
        flag('%s 连接串配置不完整（规范 §11）' % label,
             '检测到 %s 连接串，但缺少必配参数: %s' % (label, ', '.join(missing)),
             '在连接串或配置中补齐上述必配参数（可参考规范 §11 的标准取值）')


# ---------------- 主流程 ----------------
def read_input():
    """
    从 stdin 读取并解析工具调用输入（与 check-secret.py 取数方式一致）
    返回: (parts, file_path) 或 None（表示应跳过）
    """
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return None
        payload = json.loads(raw)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None

    ti = payload.get('tool_input')
    if not isinstance(ti, dict) or not ti:
        return None

    parts = []
    if ti.get('content') is not None:
        parts.append(str(ti['content']))
    if ti.get('newString') is not None:
        parts.append(str(ti['newString']))
    # 兼容其它平台的字段命名
    if ti.get('new_string') is not None:
        parts.append(str(ti['new_string']))
    if isinstance(ti.get('edits'), list):
        for ed in ti['edits']:
            if not isinstance(ed, dict):
                continue
            v = ed.get('newString') if ed.get('newString') is not None else ed.get('new_string')
            if v is not None:
                parts.append(str(v))

    file_path = ti.get('filePath') or ti.get('file_path') or ''
    if not file_path:
        return None
    return parts, str(file_path)


def main():
    result = read_input()
    if result is None:
        return 0
    parts, file_path = result

    ext = os.path.splitext(file_path.lower())[1].lstrip('.')
    is_config = ext in CONFIG_FILE_EXTS
    is_sql = ext in SQL_FILE_EXTS
    if not is_config and not is_sql:
        return 0

    quick = RE_QUICK_CFG if is_config else RE_QUICK_SQL
    violations = []
    for part in parts:
        if not part or not quick.search(part):
            continue
        try:
            if is_config:
                check_config(part, violations.append)
            else:
                check_sql(part, violations.append)
        except Exception:
            continue  # 单个片段异常不影响其它片段，也不阻塞写入

    if not violations:
        return 0

    lines = ['[TDSQL & MySQL 开发规范 Hook] 检测到 %d 处【强制】规范违规，已拦截本次写入：\n'
             % len(violations)]
    for i, v in enumerate(violations, 1):
        lines.append(
            '%d. 【强制】%s\n   位置: 第 %d 行\n   代码: %s\n   问题: %s\n   修复: %s\n'
            % (i, v['rule'], v['line'], v['snippet'], v['reason'], v['fix'])
        )
    lines.append('请修复以上全部违规后，重新提交本次修改。')

    sys.stderr.write('\n'.join(lines))
    return 2


if __name__ == '__main__':
    # Windows 控制台默认编码可能不是 UTF-8，显式重配避免中文输出报错
    for stream in (sys.stdin, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)  # 兜底放行