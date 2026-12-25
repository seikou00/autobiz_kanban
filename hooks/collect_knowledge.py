#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扫描知识库 Markdown 头信息，按发布单元生成 systemPrompt 和 fileLists。

--knowledgePath DIR 与以下模式之一配合使用
  --listDeployUnits           按文件顺序列出不重复的发布单元，不访问网络
  --deployUnit ID             收集单个单元，允许用 --workspace DIR 回退
  --batch ID [ID ...]         会话一次扫描多个单元，各单元独立报告失败

只依赖标准库。安装了 PyYAML 时可额外支持复杂 YAML。
"""

import argparse
from http.client import HTTPException
from itertools import islice
import json
import math
import os
from pathlib import Path
import re
import sys
from time import monotonic
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import yaml
except ImportError:
    yaml = None

ANALYSIS_INFO_API = 'http://archguardservice.paas.cmbchina.cn/cowork/get-analysis-info-v2'
SESSION_TIMEOUT_SECONDS = 60
LIST_TIMEOUT_SECONDS = 5
HTTP_TIMEOUT_SECONDS = 30
CONCURRENCY = 64


class KnowledgeCollectorError(RuntimeError):
    """知识库无法扫描或收集预算已耗尽。"""


def positive_seconds(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("超时时间必须是大于 0 的有限秒数")
    return value


def _remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise KnowledgeCollectorError('知识收集已超时')
    return seconds


def collect_markdown_files(directory, deadline):
    """固定遍历顺序，跳过隐藏目录、依赖和指向库外或形成循环的软链接。"""
    _remaining(deadline)
    with os.scandir(directory) as entries:
        children = sorted(entries, key=lambda item: item.name)
    _remaining(deadline)
    for entry in children:
        if entry.is_dir(follow_symlinks=False):
            if not entry.name.startswith('.') and entry.name != 'node_modules':
                try:
                    yield from collect_markdown_files(entry.path, deadline)
                except OSError as exc:
                    print(f'[WARN] 无法读取 {entry.path}: {exc}', file=sys.stderr)
        elif entry.name.endswith('.md') and entry.is_file(follow_symlinks=False):
            yield Path(entry.path)


def split_items(value):
    """只在引号和嵌套集合外拆分行内列表。"""
    start = depth = 0
    quote = ''
    escaped = False
    for i, char in enumerate(value):
        if escaped:
            escaped = False
        elif quote:
            if char == quote:
                quote = ''
            elif quote == '"' and char == '\\':
                escaped = True
        elif char in ('"', "'"):
            quote = char
        elif char in '[{':
            depth += 1
        elif char in ']}':
            depth -= 1
        elif char == ',' and depth == 0:
            yield value[start:i].strip()
            start = i + 1
    if quote or depth:
        raise ValueError(f'列表不完整: {value}')
    if value[start:].strip():
        yield value[start:].strip()


def strip_comment(value):
    """保留引号中的井号，去除行尾注释。"""
    if '#' not in value:
        return value.strip()
    quoted = ''
    for i, char in enumerate(value):
        if quoted:
            if char == quoted and value[i - 1] != '\\':
                quoted = ''
        elif char in ('"', "'"):
            quoted = char
        elif char == '#' and (not i or value[i - 1].isspace()):
            return value[:i].strip()
    return value.strip()


def scalar(value):
    value = value.strip()
    if value.startswith(('"', "'")):
        if len(value) < 2 or value[-1] != value[0]:
            raise ValueError(f'引号不完整: {value}')
        return json.loads(value) if value[0] == '"' else value[1:-1].replace("''", "'")
    if value.startswith('['):
        if not value.endswith(']'):
            raise ValueError(f'列表不完整: {value}')
        return [scalar(item) for item in split_items(value[1:-1])]
    if value.startswith('{') or re.match(r'^[^:]+:\s', value):
        return {}
    if value.lower() in ('true', 'false'):
        return value.lower() == 'true'
    if value.lower() in ('null', '~'):
        return None
    if re.fullmatch(r'[-+]?\d+(?:\.\d+)?', value):
        return float(value) if '.' in value else int(value)
    return value


def parse_simple_header(block):
    """标准库回退，支持扁平字段、列表和常见的多行描述。"""
    data = {}
    lines = block.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match = re.match(r'^([\w-]+)\s*:\s*(.*)$', line)
        if not match:
            continue
        key, raw = match.groups()
        if key == 'deploy_unit' and key in data:
            raise ValueError('重复的 deploy_unit')
        raw = strip_comment(raw)
        if raw in ('|', '>', '|-', '>-'):
            parts = []
            while i < len(lines) and (not lines[i].strip() or lines[i][:1].isspace()):
                parts.append(lines[i].strip())
                i += 1
            data[key] = ('\n' if raw.startswith('|') else ' ').join(parts)
        elif not raw:
            items = []
            while i < len(lines):
                item = lines[i].strip()
                if item.startswith('- '):
                    items.append(scalar(strip_comment(item[2:])))
                elif item and not item.startswith('#'):
                    break
                i += 1
            data[key] = items or ''
        elif key in ('deploy_unit', 'tags') or raw.startswith(('"', "'")):
            data[key] = scalar(raw)
        else:
            data[key] = raw
    return data


def normalize_deploy_units(value, path):
    """列表查询和正文匹配共用校验。混合列表只跳过无效项。"""
    items = value if isinstance(value, list) else [value]
    units = {}
    if not items:
        print(f'[WARN] {path} deploy_unit=[]，发布单元数组为空', file=sys.stderr)
    for i, item in enumerate(items):
        if isinstance(item, str) and item.strip():
            units[item.strip()] = None
        else:
            field = f'deploy_unit[{i}]' if isinstance(value, list) else 'deploy_unit'
            print(f'[WARN] {path} {field}={item!r}，已跳过非字符串或空值', file=sys.stderr)
    return list(units)


def parse_markdown_header(path):
    """按行读取至结束标记，支持 BOM、CRLF 和超过 1 KB 的头信息。"""
    lines = []
    try:
        with path.open(encoding='utf-8-sig', errors='replace') as stream:
            if stream.readline().rstrip() != '---':
                return None
            for line in stream:
                if line.rstrip() == '---':
                    break
                lines.append(line)
            else:
                raise ValueError('缺少头信息结束标记')
        block = ''.join(lines)
        # 常见单层字段直接解析，避免对每份文档运行完整 YAML 加载器。
        if yaml is not None and re.search(r'(?m)^\s+\S|:\s*[\[{|>]|^deploy_unit:\s*$', block):
            try:
                data = yaml.safe_load(block)
            except yaml.YAMLError as exc:
                raise ValueError(str(exc)) from exc
        else:
            data = parse_simple_header(block)
        if not isinstance(data, dict):
            return None
        data['deploy_unit'] = (normalize_deploy_units(data['deploy_unit'], path)
                               if 'deploy_unit' in data else [])
        return data
    except (ValueError, OSError, RecursionError) as exc:
        print(f'[WARN] {path} 头信息解析失败，已跳过文件 {exc}', file=sys.stderr)
        return None


def scan(knowledge_dir, deadline):
    """分批读取文件头，在目录和批次之间检查同一个截止时间。"""
    headers = {}
    units = {}
    try:
        files = collect_markdown_files(knowledge_dir, deadline)
        with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            while batch := list(islice(files, CONCURRENCY * 4)):
                _remaining(deadline)
                for path, header in zip(batch, pool.map(parse_markdown_header, batch)):
                    if header:
                        headers[path] = header
                        for uid in header['deploy_unit']:
                            units.setdefault(uid, path.parent)
            _remaining(deadline)
    except (OSError, ValueError, RecursionError) as exc:
        raise KnowledgeCollectorError(f'无法读取知识库 {knowledge_dir}: {exc}') from exc
    return headers, units


def list_supported_deploy_units(knowledge_path, *, timeout=LIST_TIMEOUT_SECONDS):
    """仅扫描文档头，不调用应用类型接口。"""
    _, units = scan(Path(knowledge_path).absolute(), monotonic() + timeout)
    return list(units)


def get_app_type_info(deploy_unit, timeout):
    url = ANALYSIS_INFO_API + '?' + urllib.parse.urlencode({'deployUnit': deploy_unit})
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            data = json.load(response)
    except (OSError, HTTPException, ValueError) as exc:
        raise ValueError(f'获取应用类型信息失败: {exc}') from exc
    if not isinstance(data, dict):
        raise ValueError('应用类型接口响应不是对象')
    body = data.get('body')
    if data.get('returnCode') != 'SUC0000' or not isinstance(body, dict):
        raise ValueError(data.get('errorMsg') or '应用类型接口响应无效')
    return 'frontend' if 'node' in str(body.get('buildEngineName', '')).lower() else 'backend'


def extract_chinese_name(path):
    name = re.sub(r'^local[_-]', '', path.stem, flags=re.IGNORECASE)
    match = re.search(r'[\u4e00-\u9fa5]+', name)
    return match.group(0) if match else re.sub(r'[-_]', ' ', name)


def build_result(documents):
    files, blocks = [], []
    for path, header in documents:
        tags = header.get('tags')
        if isinstance(tags, str):
            tags = [tag.strip() for tag in tags.split(',') if tag.strip()]
        if not isinstance(tags, list):
            tags = []
        files.append(str(path))
        blocks.append(
            '<knowledge>\n'
            f'path: {path}\n'
            f'type: {header.get("type") or ""}\n'
            f'title: {header.get("title") or extract_chinese_name(path)}\n'
            f'description: {header.get("description") or ""}\n'
            f'tags: {json.dumps(tags, ensure_ascii=False, separators=(",", ":"), default=str)}\n'
            '</knowledge>\n\n'
        )
    return {'systemPrompt': ''.join(blocks), 'fileLists': files}


def _collect_unit(uid, directory, knowledge_dir, headers, deadline, pending_count):
    while not (directory / 'AGENTS.md').is_file():
        if directory == knowledge_dir:
            raise ValueError(f'{knowledge_dir} 内未找到 AGENTS.md')
        directory = directory.parent

    # 在发起请求前分配剩余时间，未用完的时间留给后续单元。
    share = _remaining(deadline) / pending_count
    app_type = get_app_type_info(uid, min(HTTP_TIMEOUT_SECONDS, share))
    allowed = ['Product Knowledge', 'Service Knowledge', 'Reference']
    if app_type == 'frontend':
        allowed.append('Component Reference')
    return build_result(
        (path, header) for path, header in headers.items()
        if directory in path.parents and header.get('type') in allowed
        and (header['type'] == 'Product Knowledge' or uid in header['deploy_unit'])
    )


def collect_session(selected, *, knowledge_path, timeout=SESSION_TIMEOUT_SECONDS):
    """所有选中单元共用一次扫描和一个截止时间。返回有序 ID 和每个单元的结果。"""
    if not selected:
        return [], {}
    deadline = monotonic() + timeout
    root = Path(knowledge_path).absolute()
    headers, units = scan(root, deadline)
    results = {}
    pending = [uid for uid in dict.fromkeys(selected) if uid in units]
    for i, uid in enumerate(pending):
        try:
            results[uid] = _collect_unit(uid, units[uid], root, headers, deadline, len(pending) - i)
        except (KnowledgeCollectorError, OSError, ValueError) as exc:
            results[uid] = {'error': str(exc)}
    return list(units), results


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--knowledgePath', type=Path, required=True)
    parser.add_argument('--workspace', type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--listDeployUnits', action='store_true')
    mode.add_argument('--deployUnit')
    mode.add_argument('--batch', nargs='+')
    parser.add_argument('--timeout', type=positive_seconds,
                        help='扫描与应用类型查询的共享预算（秒）')
    args = parser.parse_args(argv)
    root = args.knowledgePath.absolute()
    if not root.is_dir():
        parser.error(f'知识地址不存在: {root}')
    try:
        if args.listDeployUnits:
            result = list_supported_deploy_units(root, timeout=args.timeout or LIST_TIMEOUT_SECONDS)
        else:
            ids, results = collect_session(
                args.batch or [args.deployUnit], knowledge_path=root,
                timeout=args.timeout or SESSION_TIMEOUT_SECONDS,
            )
            if args.batch:
                result = {'deployUnits': ids, 'results': results}
            else:
                result = results.get(args.deployUnit)
                if not result or 'error' in result:
                    reason = result['error'] if result else f'未匹配发布单元 {args.deployUnit}'
                    print(f'[WARN] {reason}', file=sys.stderr)
                    result = []
                    if args.workspace:
                        path = args.workspace.absolute() / 'AGENTS.md'
                        if path.is_file():
                            content = path.read_text(encoding='utf-8-sig', errors='replace')
                            result = build_result([(path, {'description': content})])
    except (KnowledgeCollectorError, OSError) as exc:
        parser.exit(1, f'读取知识库失败: {exc}\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    cli()
