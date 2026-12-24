#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
系统架构红线规范 —— 硬性约束 Hook

把《系统架构红线规范》中的【强制】条款转化为写入前拦截的硬约束。
输入/输出协议与 check-secret.py 完全一致：
  - stdin 读取 JSON: {"tool_input": {"content": "...", "newString": "...", "filePath": "..."}}
  - exit 0 : 放行写入
  - exit 2 : 阻止写入（stdout 中的提示会回传给 agent / 用户）
  - 异常   : fail-open（exit 0），避免 hook 自身故障阻断正常开发

检查范围按 filePath 扩展名路由：
  .java                     -> R1 / R2 / R3
  .properties / .yaml / .yml -> R4
  其他                       -> 直接放行

规则清单：
  R1 事务中禁止发送 Kafka 消息（@Transactional 作用域内出现 kafka send）
  R2 事务中远程调用必须设置超时（RestTemplate / RestTemplateBuilder / OkHttp）
  R3 线程池拒绝策略禁止使用 CallerRunsPolicy
  R4 数据库连接规范（tomcat / hikariCP / druid；优先按 bee.persistence.xxx.datasource.type 判定，
      未声明 type 时按各数据源独有配置项特征推断，避免"配了 druid 项却漏检"）

设计说明：
  与 check-secret.py 一样，只检查"本次写入的内容"（content / newString），不扫描磁盘历史文件，
  因此属于增量拦截：新写入的代码/配置本身不得违规。这样既符合 hook 的写入前拦截语义，
  也不会因为仓库里已有的历史违规导致每次编辑都被阻断。
"""

import sys
import json
import os
import re


# ============================================================
# 通用工具
# ============================================================

def read_input():
    """
    从 stdin 读取并解析工具调用输入。
    返回: (parts, file_path) 或 None（表示应跳过）
    """
    try:
        input_json = sys.stdin.read().strip()
        if not input_json:
            return None
        payload = json.loads(input_json)
    except Exception:
        return None

    tool_input = payload.get('tool_input')
    if not tool_input:
        return None

    parts = []
    if tool_input.get('content') is not None:
        parts.append(str(tool_input['content']))
    if tool_input.get('newString') is not None:
        parts.append(str(tool_input['newString']))

    file_path = tool_input.get('filePath', '')
    if not file_path:
        return None

    return parts, file_path


def line_of(content, pos):
    """字符偏移量 -> 行号"""
    return content.count('\n', 0, pos) + 1


def code_part(line):
    """去掉行尾 // 注释后的代码部分"""
    return re.split(r'//', line, maxsplit=1)[0].strip()


# ============================================================
# R1 事务中禁止发送 Kafka 消息
# ============================================================

TX_ANNOTATION_RE = re.compile(r'@Transactional\b')
NON_METHOD_KEYWORDS = {'if', 'for', 'while', 'switch', 'catch', 'synchronized', 'return', 'new', 'else', 'do', 'try'}


def is_declaration_line(code):
    """判断是否为类/方法声明行（事务注解之后的那一根"入口"）"""
    s = code.strip()
    if not s or s.startswith(('@', '//', '*', '/*')):
        return False
    # 类声明
    if re.search(r'\b(class|interface|enum)\s+\w+', s):
        return True
    # 方法声明：xxx(...) {  或  xxx(...)   （以 ) 或 { 结尾）
    m = re.search(r'([A-Za-z_]\w*)\s*\([^)]*\)\s*(?:throws\s+[\w.,\s]+)?\s*\{?\s*$', s)
    if not m:
        return False
    return m.group(1) not in NON_METHOD_KEYWORDS


def is_kafka_send(line):
    """检测 Kafka 消息生产调用，如 kafkaTemplate.send("topic", data)"""
    s = code_part(line)
    # 接收者名字里含 kafka：xxxKafkaTemplate.send(
    if re.search(r'\b\w*[Kk]afka\w*\s*\.\s*send\s*\(', s):
        return True
    # 声明类型含 KafkaTemplate 且本行调用 .send(
    if re.search(r'KafkaTemplate', s, re.I) and re.search(r'\.send\s*\(', s):
        return True
    return False


def check_kafka_in_transaction(content):
    """
    状态机扫描 @Transactional 作用域：
      pending -> 见到 @Transactional，等待紧随其后的类/方法声明
      in_tx   -> 已进入事务块，用大括号深度判断块结束
    返回 [(行号, 描述, 代码片段)]
    """
    issues = []
    depth = 0
    pending = False
    in_tx = False
    tx_depth = 0

    for lineno, raw in enumerate(content.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        code = code_part(line)

        # 1) 事务块内出现 kafka send -> 违规
        if in_tx and is_kafka_send(line):
            issues.append((lineno, "事务中发送 Kafka 消息（@Transactional 作用域内调用 kafka send）", line))

        # 2) 记录事务注解
        if TX_ANNOTATION_RE.search(code):
            pending = True

        # 3) 进入事务块（类级或方法级）
        if pending and not in_tx and is_declaration_line(code):
            in_tx = True
            tx_depth = depth
            pending = False

        # 4) 更新括号深度并判断是否退出事务块
        depth += code.count('{') - code.count('}')
        if in_tx and depth <= tx_depth:
            in_tx = False
            pending = False

    return issues


# ============================================================
# R2 远程调用必须设置超时
# ============================================================

def check_remote_call_timeout(content):
    """检测 RestTemplate / RestTemplateBuilder / OkHttp 是否配置了连接与读取超时"""
    issues = []

    # ---- OkHttp: Builder 链式配置 ----
    for m in re.finditer(r'new\s+OkHttpClient\s*\.\s*Builder\s*\(\s*\)', content):
        tail = content[m.end():]
        bm = re.search(r'\.build\s*\(\s*\)', tail)
        block = tail[:bm.start()] if bm else tail[:2000]
        missing = []
        if not re.search(r'\.connectTimeout\s*\(', block):
            missing.append('connectTimeout')
        if not re.search(r'\.readTimeout\s*\(', block):
            missing.append('readTimeout')
        if missing:
            issues.append((line_of(content, m.start()),
                           "OkHttp 远程调用未设置超时：" + "、".join(missing),
                           m.group(0)))

    # ---- OkHttp: 无参构造（无法设置超时） ----
    for m in re.finditer(r'new\s+OkHttpClient\s*\(\s*\)', content):
        issues.append((line_of(content, m.start()),
                       "OkHttpClient 无参构造无法设置超时，须使用 Builder 配置 connectTimeout / readTimeout",
                       m.group(0)))

    # ---- RestTemplate ----
    for m in re.finditer(r'new\s+RestTemplate\s*\(([^)]*)\)', content):
        arg = m.group(1).strip()
        line_no = line_of(content, m.start())
        if not arg:
            issues.append((line_no, "RestTemplate 无参构造未设置超时，须传入已配置超时的请求工厂", m.group(0)))
            continue
        identifiers = re.findall(r'[A-Za-z_]\w*', arg)
        var = identifiers[-1] if identifiers else ''
        # 内联 new XxxHttpRequestFactory()：没有变量可挂载超时设置
        if var in ('SimpleClientHttpRequestFactory', 'HttpComponentsClientHttpRequestFactory',
                   'ClientHttpRequestFactory'):
            issues.append((line_no,
                           "RestTemplate 内联请求工厂未设置超时，请先定义工厂变量并调用 setConnectTimeout / setReadTimeout",
                           m.group(0)))
            continue
        if var:
            missing = []
            if not re.search(r'\b' + re.escape(var) + r'\s*\.\s*setConnectTimeout\s*\(', content):
                missing.append('setConnectTimeout')
            if not re.search(r'\b' + re.escape(var) + r'\s*\.\s*setReadTimeout\s*\(', content):
                missing.append('setReadTimeout')
            if missing:
                issues.append((line_no, "RestTemplate 请求工厂 [%s] 未设置：%s" % (var, "、".join(missing)), m.group(0)))

    # ---- RestTemplateBuilder ----
    for m in re.finditer(r'new\s+RestTemplateBuilder\s*\(\s*\)', content):
        tail = content[m.end():]
        bm = re.search(r'\.build\s*\(\s*\)', tail)
        block = tail[:bm.start()] if bm else tail[:2000]
        missing = []
        if not re.search(r'\.(?:set)?[Cc]onnect[Tt]imeout\s*\(', block):
            missing.append('connectTimeout')
        if not re.search(r'\.(?:set)?[Rr]ead[Tt]imeout\s*\(', block):
            missing.append('readTimeout')
        if missing:
            issues.append((line_of(content, m.start()),
                           "RestTemplateBuilder 未设置超时：" + "、".join(missing), m.group(0)))

    return issues


# ============================================================
# R3 线程池拒绝策略禁用 CallerRunsPolicy
# ============================================================

def check_caller_runs_policy(content):
    issues = []
    for lineno, raw in enumerate(content.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith(('//', '*', '/*')):
            continue
        code = code_part(s)
        if not code:
            continue
        if re.search(r'\bCallerRunsPolicy\b', code):
            issues.append((lineno,
                           "线程池拒绝策略禁止使用 CallerRunsPolicy，请改用 AbortPolicy / DiscardPolicy / DiscardOldestPolicy",
                           code))
    return issues


# ============================================================
# R4 数据库连接规范
# ============================================================

def parse_kv(content):
    """解析 properties 风格的 key=value / key: value"""
    result = {}
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith(('#', '!', '//')):
            continue
        m = re.match(r'^([^=:]+)\s*[=:]\s*(.*?)\s*$', line)
        if not m:
            continue
        key = m.group(1).strip()
        val = re.split(r'\s+#|\s+!', m.group(2).strip(), maxsplit=1)[0].strip()
        result[key.lower()] = val
    return result


def parse_yaml_config(content):
    """把简单 YAML 的缩进结构展开为点号 key（支持 bee.persistence.xxx.datasource.xxx）"""
    result = {}
    stack = []  # [(indent, key)]
    for raw in content.splitlines():
        if not raw.strip() or raw.strip().startswith('#'):
            continue
        indent = len(raw) - len(raw.lstrip(' '))
        line = raw.strip()
        if line.startswith('- '):
            continue
        m = re.match(r'^([^:]+):\s*(.*?)\s*$', line)
        if not m:
            continue
        key = m.group(1).strip()
        val = m.group(2).strip()
        while stack and stack[-1][0] >= indent:
            stack.pop()
        full_key = '.'.join([k for _, k in stack] + [key])
        if val == '':
            stack.append((indent, key))
        else:
            result[full_key.lower()] = val.strip('"\'')
    return result


DS_KEY_RE = re.compile(r'^bee\.persistence\.([^.]+)\.datasource\.(.+)$', re.I)


def group_datasources(cfg):
    groups = {}
    for key, val in cfg.items():
        m = DS_KEY_RE.match(key)
        if not m:
            continue
        alias = m.group(1).lower()
        prop = m.group(2).lower()
        g = groups.setdefault(alias, {'type': '', 'props': {}})
        if prop == 'type':
            g['type'] = val
        else:
            g['props'][prop] = val
    return groups


# 各数据源的"独有配置项特征"——只出现在该类型中，用于未声明 type 时推断类型。
# 注意：timeBetweenEvictionRunsMillis / testWhileIdle 是 tomcat 与 druid 共有的，不能作为特征。
DS_FEATURE_PROPS = {
    'druid':  {'keepalivebetweentimemillis'},          # druid 独有：keepAliveBetweenTimeMillis
    'hikari': {'keepalivetime', 'maxlifetime'},         # hikariCP 独有
    'tomcat': {'validationinterval'},                   # tomcat 独有：validationInterval
}


def resolve_ds_type(type_val, props=None):
    """
    判定数据源类型，返回 (类型, 来源说明)：
      1) 显式声明 type（含 druid/hikari/tomcat 关键字）优先 —— 遵循规范语义；
      2) 未声明/无法识别时，按独有配置项特征推断（命中数最多者，平局按 druid>hikari>tomcat）；
      3) 无任何特征时回退默认 tomcat（与规范"未配置默认 tomcat"一致）。
    """
    t = (type_val or '').lower()
    if 'druid' in t:
        return 'druid', '显式 type'
    if 'hikari' in t:
        return 'hikari', '显式 type'
    if 'tomcat' in t:
        return 'tomcat', '显式 type'

    props = props or {}
    keys = set(props.keys())
    scores = {ds: len(keys & feats) for ds, feats in DS_FEATURE_PROPS.items()}
    best_score = max(scores.values()) if scores else 0
    if best_score > 0:
        # 平局时按 druid > hikari > tomcat 的优先顺序
        for ds in ('druid', 'hikari', 'tomcat'):
            if scores[ds] == best_score:
                return ds, '配置项特征推断'
    return 'tomcat', '默认（规范未配置视作 tomcat）'


def as_int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def as_bool(value):
    return str(value).strip().lower() in ('true', '1', 'yes', 'on')


def check_datasource_config(cfg):
    issues = []
    for alias, g in group_datasources(cfg).items():
        ds_type, type_source = resolve_ds_type(g['type'], g['props'])
        props = g['props']
        prefix = 'bee.persistence.%s.datasource' % alias
        label = '%s（%s）' % (ds_type, type_source)  # 提示中标注判定来源，便于解释

        if ds_type == 'tomcat':
            # 需要开启的两项：若显式配置为 false 则违规
            for p in ('testonborrow', 'testwhileidle'):
                if p in props and not as_bool(props[p]):
                    issues.append("[%s/%s] %s.%s 必须为 true（当前值: %s）" % (label, alias, prefix, p, props[p]))
            # timeBetweenEvictionRunsMillis + validationInterval <= 210000
            t = as_int(props.get('timebetweenevictionrunsmillis'), 5000)
            v = as_int(props.get('validationinterval'), 3000)
            if t is None or v is None:
                issues.append("[%s/%s] timeBetweenEvictionRunsMillis / validationInterval 必须为数字" % (label, alias))
            elif t + v > 210000:
                issues.append("[%s/%s] timeBetweenEvictionRunsMillis(%s) + validationInterval(%s) = %s > 210000"
                              % (label, alias, t, v, t + v))

        elif ds_type == 'hikari':
            # 30000 <= keepaliveTime <= 210000 && keepaliveTime <= maxLifetime
            k = as_int(props.get('keepalivetime'), 210000)
            ml = as_int(props.get('maxlifetime'), 1800000)
            if k is None:
                issues.append("[%s/%s] keepaliveTime 必须为数字" % (label, alias))
            else:
                if k < 30000 or k > 210000:
                    issues.append("[%s/%s] keepaliveTime(%s) 须满足 30000 <= x <= 210000" % (label, alias, k))
                if ml is not None and k > ml:
                    issues.append("[%s/%s] keepaliveTime(%s) 不得大于 maxLifetime(%s)" % (label, alias, k, ml))
            if ml is not None and ml < 30000:
                issues.append("[%s/%s] maxLifetime(%s) 不得小于 30000" % (label, alias, ml))

        elif ds_type == 'druid':
            for p in ('keepalive', 'testwhileidle'):
                if p in props and not as_bool(props[p]):
                    issues.append("[%s/%s] %s.%s 必须为 true（当前值: %s）" % (label, alias, prefix, p, props[p]))
            # timeBetweenEvictionRunsMillis + keepAliveBetweenTimeMillis <= 210000
            t = as_int(props.get('timebetweenevictionrunsmillis'), 60000)
            k = as_int(props.get('keepalivebetweentimemillis'), 120000)
            if t is None or k is None:
                issues.append("[%s/%s] timeBetweenEvictionRunsMillis / keepAliveBetweenTimeMillis 必须为数字" % (label, alias))
            elif t + k > 210000:
                issues.append("[%s/%s] timeBetweenEvictionRunsMillis(%s) + keepAliveBetweenTimeMillis(%s) = %s > 210000"
                              % (label, alias, t, k, t + k))

    return issues


# ============================================================
# 主流程
# ============================================================

def main():
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

    result = read_input()
    if result is None:
        sys.exit(0)
    parts, file_path = result

    _, ext = os.path.splitext(file_path.lower())
    issues = []  # [(规则, 行号, 描述, 片段)]

    if ext == '.java':
        for part in parts:
            for lineno, msg, snippet in check_kafka_in_transaction(part):
                issues.append(("R1 事务中禁止发送 Kafka 消息", lineno, msg, snippet))
            for lineno, msg, snippet in check_remote_call_timeout(part):
                issues.append(("R2 远程调用必须设置超时", lineno, msg, snippet))
            for lineno, msg, snippet in check_caller_runs_policy(part):
                issues.append(("R3 线程池拒绝策略禁用 CallerRunsPolicy", lineno, msg, snippet))
    elif ext in ('.properties', '.yaml', '.yml'):
        for part in parts:
            cfg = parse_kv(part) if ext == '.properties' else parse_yaml_config(part)
            for msg in check_datasource_config(cfg):
                issues.append(("R4 数据库连接规范", 0, msg, ''))

    if issues:
        out = ["Workspace shell hook blocked this write. 违反《系统架构红线规范》，请修正后重新写入：",
               "  文件: %s" % file_path]
        for rule, lineno, msg, snippet in issues[:10]:
            loc = "第%d行" % lineno if lineno else "配置"
            out.append("  [%s] %s: %s" % (rule, loc, msg))
            if snippet:
                out.append("      代码片段: %s" % snippet[:120])
        if len(issues) > 10:
            out.append("  ... 另有 %d 处问题未展示" % (len(issues) - 10))
        print('\n'.join(out))
        sys.exit(2)

    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # fail-open：hook 自身异常不阻断写入
        sys.exit(0)
