# -*- coding: utf-8 -*-
"""早期认证线索与单条同源只读业务探针。

准备阶段只做静态线索识别：proxy target、请求体签名、SM3/HMAC、
timestamp/nonce、密钥来源。线索不是认证结论，也不记录源码中的凭据值。

服务 ready 后、正式测试前用 ``post_verify.py --http-only`` 执行**一条**
GET/HEAD 请求，或一条显式标记 ``probe:true`` 且 ``readOnly:true`` 的 POST 查询。
只从 ``ab-cases.json``、既有 ``integration.json`` 或影响分析中选择明确只读端点；
不执行 mutating、未标记的写方法或重试。401 一律阻塞，签名错误使用
``env:auth:signature``，并要求用户反馈后才可继续。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from . import cmdline
from . import httpresp
from .safewrite import to_text

INTEGRATION_NAME = "integration.json"
AUTHORIZATION_NAME = "probe-authorization.json"
EARLY_MODE = "early-http-only"
READ_METHODS = ("GET", "HEAD")
MAX_BODY_BYTES = 64 * 1024
MAX_SCAN_FILES = 300
MAX_SCAN_BYTES = 1024 * 1024
# **早期探针不是永久通行证**：同一服务超过 5 分钟也必须重新跑 --http-only。
PROBE_MAX_AGE_SECONDS = 5 * 60
SERVICE_HEALTH_TIMEOUT = 5.0

_SKIP_DIRS = set([
    ".git", ".idea", ".vscode", "node_modules", "target", "build", "dist",
    "out", "coverage", "vendor", "__pycache__", ".gradle", ".venv", "venv",
])
_SOURCE_EXTENSIONS = (
    ".java", ".kt", ".py", ".js", ".jsx", ".ts", ".tsx", ".vue",
    ".yml", ".yaml", ".properties", ".xml", ".json", ".conf",
)
_WRITE_SEGMENTS = set([
    "create", "add", "new", "update", "edit", "delete", "remove", "save",
    "submit", "execute", "run", "import", "upload", "export", "generate",
    "send", "publish", "toggle", "enable", "disable", "reset", "clear",
    "purge", "drop", "truncate", "insert", "action",
])
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


def _method_override_header(name):
    """识别常见方法覆盖头；大小写、连字符和下划线差异都视为等价。"""
    normalized = re.sub(r"[-_]", "", to_text(name).strip().lower())
    return normalized in (
        "xhttpmethodoverride", "xmethodoverride", "httpmethodoverride",
        "methodoverride", "xhttpmethod", "xoriginalmethod",
        "xoverridemethod", "xmethod", "method",
    )


_SIGN_WORD = re.compile(
    r"signature|apisign|signvalue|sign_data|\bsign\b|签名|验签|加签", re.I)
_BODY_WORD = re.compile(
    r"@requestbody|requestbody|\bbody\b|\bpayload\b|\bparams\b|\bdata\b|"
    r"jsonobject|hashmap", re.I)
_AUTH_WORD = re.compile(
    r"authorization|bearer|cookie|token|credential|auth|认证|鉴权|权限", re.I)
_SM3_WORD = re.compile(r"\bsm3\b|sm3withsm2|sm3[-_/ ]?hmac", re.I)
_HMAC_WORD = re.compile(r"\bhmac(?:[-_ ]?sha(?:1|256|384|512))?\b|hmacsha\d+", re.I)
_NONCE_WORD = re.compile(r"\bnonce(?:str)?\b|randomnonce", re.I)
_TIMESTAMP_WORD = re.compile(r"timestamp|time_stamp|requesttime|reqtime", re.I)
_ERROR_WORD = re.compile(
    r"invalid|error|fail(?:ed|ure)?|mismatch|expired|denied|拒绝|错误|失败|"
    r"无效|不一致|过期|异常|不通过", re.I)
_KEY_SOURCE_PATTERNS = (
    (re.compile(r"system\.getenv|os\.environ|process\.env|getenv\s*\(", re.I),
     u"环境变量"),
    (re.compile(r"@value\s*\(|\$\{[^}]*\}", re.I), u"配置占位符/@Value"),
    (re.compile(r"apollo|nacos|configserver|consul|vault|kms|keystore", re.I),
     u"配置中心/密钥服务"),
)
_HARDCODED_KEY = re.compile(
    r"(?:secret[_-]?key|app[_-]?secret|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|sign[_-]?key)\s*[:=]\s*['\"][^'\"]+['\"]", re.I)
_AUTH_HEADER = re.compile(
    r"authorization|bearer\s+|set-cookie|x-auth-token|x-api-key", re.I)


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _read_json(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except Exception:
        return None


def _review_path(feature_dir, *parts):
    return os.path.join(feature_dir or "", "review", *parts)


def _evidence_path(feature_dir, name):
    return os.path.join(feature_dir or "", "review", "evidence", name)


def _rel(path, root):
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except Exception:
        return to_text(path).replace("\\", "/")


def _candidate_files(repo_root, changed_files=None):
    """静态扫描文件：改动优先，认证/代理配置补充；有数量与大小上限。"""
    if not repo_root or not os.path.isdir(repo_root):
        return []
    changed = set(item.replace("\\", "/") for item in (changed_files or [])
                  if isinstance(item, str))
    selected = []
    seen = set()

    def add(relative):
        relative = relative.replace("\\", "/").lstrip("./")
        if relative in seen or not relative.lower().endswith(_SOURCE_EXTENSIONS):
            return
        absolute = os.path.join(repo_root, relative.replace("/", os.sep))
        if not os.path.isfile(absolute):
            return
        try:
            if os.path.getsize(absolute) > MAX_SCAN_BYTES:
                return
        except OSError:
            return
        seen.add(relative)
        selected.append((relative, absolute))

    for relative in sorted(changed):
        add(relative)
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = sorted(name for name in dirs if name not in _SKIP_DIRS)
        for name in sorted(files):
            lower = name.lower()
            likely = any(token in lower for token in (
                "auth", "sign", "interceptor", "filter", "gateway", "security",
                "proxy", "vite.config", "vue.config", "webpack", "nginx",
            ))
            if not likely:
                continue
            add(_rel(os.path.join(root, name), repo_root))
            if len(selected) >= MAX_SCAN_FILES:
                break
        if len(selected) >= MAX_SCAN_FILES:
            break
    return selected[:MAX_SCAN_FILES]


def _read_source(path):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(MAX_SCAN_BYTES)
    except Exception:
        return ""


def detect_auth_clues(repo_root, changed_files=None):
    """保守识别认证/签名线索；只落文件、行号与分类，不落源码或凭据值。"""
    clues = []
    seen = set()
    changed = set(item.replace("\\", "/") for item in (changed_files or [])
                  if isinstance(item, str))
    for relative, absolute in _candidate_files(repo_root, changed_files):
        lines = _read_source(absolute).splitlines()
        lowered = [line.lower() for line in lines]
        for index, line in enumerate(lines):
            context = "\n".join(lowered[max(0, index - 3):index + 4])
            low = line.lower()
            found = []

            if _SIGN_WORD.search(context) and _BODY_WORD.search(context):
                found.append(("body-signature", u"请求体/参数附近出现签名线索"))
            if _SM3_WORD.search(line):
                found.append(("sm3", u"出现 SM3 算法线索"))
            if _HMAC_WORD.search(line):
                found.append(("hmac", u"出现 HMAC 算法线索"))
            if _NONCE_WORD.search(line):
                found.append(("nonce", u"出现 nonce 防重放线索"))
            if _TIMESTAMP_WORD.search(line) and (
                    _SIGN_WORD.search(context) or _AUTH_WORD.search(context)):
                found.append(("timestamp", u"认证/签名上下文出现 timestamp 线索"))
            if _HARDCODED_KEY.search(line):
                found.append(("hardcoded-key", u"疑似硬编码密钥（值未采集，需改环境/密钥服务）"))
            else:
                for pattern, label in _KEY_SOURCE_PATTERNS:
                    if pattern.search(line) and (
                            _SIGN_WORD.search(context) or _AUTH_WORD.search(context)
                            or re.search(r"secret|private[_-]?key|api[_-]?key|"
                                         r"access[_-]?key|sign[_-]?key", context)):
                        found.append(("key-source", u"疑似密钥来源：%s（值未采集）" % label))
                        break
            if _AUTH_HEADER.search(line):
                found.append(("auth-header", u"出现 Authorization/Cookie/API key 头线索"))

            for kind, detail in found:
                key = (relative, kind)
                if key in seen:
                    continue
                seen.add(key)
                clues.append({
                    "kind": kind, "file": relative, "line": index + 1,
                    "detail": detail, "changed": relative in changed,
                    "confidence": "clue",
                })
            if len(clues) >= 120:
                break
        if len(clues) >= 120:
            break

    kinds = set(item["kind"] for item in clues)
    return {
        "checkedAt": _now(), "items": clues,
        "hasSignature": bool(kinds.intersection(("body-signature", "sm3", "hmac"))),
        "hasTimestampNonce": bool(kinds.intersection(("timestamp", "nonce"))),
        "hasKeySource": "key-source" in kinds,
        "summary": u"%d 条认证/签名静态线索（不是认证结论）" % len(clues),
        "boundary": u"只识别改动文件与少量认证/代理配置文件；不解析运行时配置，不采集凭据值",
    }


def safe_url_display(url):
    """URL 的安全展示串：去用户信息、查询与 fragment。"""
    try:
        parsed = urllib.parse.urlsplit(to_text(url).strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return ""
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = "[%s]" % host
        port = parsed.port
        netloc = host + ((":%d" % port) if port else "")
        return urllib.parse.urlunsplit((parsed.scheme.lower(), netloc,
                                        parsed.path or "", "", ""))
    except Exception:
        return ""


def redact_sensitive_text(value, limit=400):
    """错误/说明文本脱敏；不把 token、cookie、密码、密钥或 URL 查询写进产物。"""
    text = to_text(value).replace("\x00", " ")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)

    def hide_url(match):
        return safe_url_display(match.group(0)) or u"<url已脱敏>"

    text = re.sub(r"https?://[^\s<>'\"]+", hide_url, text, flags=re.I)
    text = re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]+=*", u"Bearer <redacted>", text)
    text = re.sub(r"(?i)\b(authorization|cookie|set-cookie)\s*[:=]\s*[^;\n,]+",
                  u"\\1=<redacted>", text)
    text = re.sub(
        r"(?i)([\"']?(?:password|passwd|pwd|secret(?:key)?|token|access[_-]?token|"
        r"refresh[_-]?token|access[_-]?key|client[_-]?secret|api[_-]?key|app[_-]?secret|"
        r"private[_-]?key|signature|sign|session[_-]?id|jsessionid|credential)[\"']?\s*[:=]\s*)"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)", u"\\1<redacted>", text)
    text = re.sub(r"\bBEE_ENC_COMMON_[A-Za-z0-9_=-]+", u"<encrypted-value-redacted>", text,
                  flags=re.I)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
                  u"<jwt-redacted>", text)
    text = re.sub(r"\b[0-9a-fA-F]{32,}\b", u"<hex-redacted>", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def sanitize_auth(value):
    """读取认证说明时去掉凭据值；只保留获取方式/算法/环境变量名等元数据。"""
    if isinstance(value, str):
        return redact_sensitive_text(value, 500)
    if isinstance(value, list):
        return [sanitize_auth(item) for item in value[:50]]
    if not isinstance(value, dict):
        return value
    result = {}
    sensitive = ("password", "passwd", "pwd", "secret", "token", "credential",
                 "privatekey", "private_key", "apikey", "api_key",
                 "accesskey", "access_key", "authorization", "cookie", "clientsecret",
                 "client_secret")
    for key, item in value.items():
        name = to_text(key)
        lower = name.lower().replace("-", "_")
        if lower in ("headersfromenv", "header_env") and isinstance(item, dict):
            # header 名 → 环境变量名；这里只可能出现变量名，不可能出现凭据值。
            # 方法覆盖头保留为空值标记，让执行入口明确拒绝，不能被静默过滤后误发请求。
            result[name] = {
                to_text(header): (u"" if _method_override_header(header) else to_text(variable))
                for header, variable in list(item.items())[:20]
                if _HEADER_NAME.match(to_text(header).strip())
                and (_method_override_header(header)
                     or re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", to_text(variable).strip()))
            }
            continue
        if lower in ("keyenv", "key_env", "keysource", "key_source") \
                and isinstance(item, (dict, list)):
            result[name] = sanitize_auth(item)
            continue
        if any(token in lower for token in sensitive) and not lower.endswith(
                ("env", "source", "envname", "env_name")):
            result[name] = u"<redacted>"
        else:
            result[name] = sanitize_auth(item)
    return result


def detect_proxy_clues(repo_root, changed_files=None):
    """从前端代理配置提取 target 线索；动态 target 只记“需确认”。"""
    clues = []
    seen = set()
    changed = set(item.replace("\\", "/") for item in (changed_files or [])
                  if isinstance(item, str))
    for relative, absolute in _candidate_files(repo_root, changed):
        lower_name = relative.lower()
        if not any(token in lower_name for token in (
                "proxy", "vite.config", "vue.config", "webpack", "nginx")):
            continue
        content = _read_source(absolute)
        if not content or not re.search(r"proxy|proxy_pass", content, re.I):
            continue
        matches = []
        for match in re.finditer(r"\btarget\s*:\s*(['\"])(.*?)\1", content,
                                 flags=re.I | re.S):
            matches.append((match.start(2), match.group(2), "target"))
        for match in re.finditer(r"\bproxy_pass\s+([^;\s]+)\s*;", content,
                                 flags=re.I):
            matches.append((match.start(1), match.group(1), "proxy_pass"))
        for offset, raw, kind in matches:
            line = content.count("\n", 0, offset) + 1
            target = safe_url_display(raw)
            prefix = ""
            before = content[max(0, offset - 1200):offset]
            keys = list(re.finditer(r"(['\"])(/[^'\"\s]+)\1\s*:", before))
            if keys:
                prefix = keys[-1].group(2)
            else:
                # **nginx 的 location 不是 "key": 写法** —— 没有它，
                # ``location /focusone { proxy_pass ...; }`` 的前缀会丢成空串，
                # 端口对齐时就没法判断这条代理到底指向哪条路由。
                locations = list(re.finditer(
                    r"\blocation\s+(?:=\s*)?([^\s{]+)", before, re.I))
                if locations:
                    candidate = locations[-1].group(1).strip()
                    if candidate.startswith("/"):
                        prefix = candidate
            if not target:
                detail = u"代理 target 是动态/非法值（原值未采集），需用户确认"
            else:
                detail = u"代理 target 线索：%s%s（静态候选，需确认）" % (
                    target, (u"（前缀 %s）" % prefix) if prefix else u"")
            key = (relative, line, target, prefix)
            if key in seen:
                continue
            seen.add(key)
            clues.append({
                "kind": "proxy-target", "file": relative, "line": line,
                "target": target, "prefix": prefix, "detail": detail,
                "changed": relative in changed, "confidence": "clue",
            })
            if len(clues) >= 60:
                break
        if len(clues) >= 60:
            break
    return {
        "checkedAt": _now(), "items": clues,
        "summary": u"%d 条代理 target 静态线索（不是最终配置）" % len(clues),
        "boundary": u"只读常见 JS/TS 与 nginx 代理配置；环境变量展开、网关与 context-path 需用户确认",
    }


def _origin(url):
    try:
        parsed = urllib.parse.urlsplit(to_text(url).strip())
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        return (parsed.scheme.lower(), parsed.hostname.lower(), port)
    except Exception:
        return None


def valid_base_url(url):
    try:
        parsed = urllib.parse.urlsplit(to_text(url).strip())
        return bool(_origin(url) and not parsed.query and not parsed.fragment
                    and not parsed.username and not parsed.password)
    except Exception:
        return False


def same_origin(base, target):
    return bool(_origin(base) and _origin(base) == _origin(target))


def _safe_case_path(value):
    path = to_text(value).strip()
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return ""
    if any(ord(char) < 32 for char in path) or "#" in path or "?" in path:
        return ""
    try:
        parsed = urllib.parse.urlsplit(path)
    except Exception:
        return ""
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return ""
    decoded = urllib.parse.unquote(parsed.path)
    if "\\" in decoded or "%2f" in path.lower() or "%5c" in path.lower():
        return ""
    segments = [item.lower() for item in decoded.split("/") if item]
    if any(item in (".", "..") for item in segments):
        return ""
    if any(item in _WRITE_SEGMENTS for item in segments):
        return ""
    return path


def _expected_status(value):
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return status if 100 <= status <= 599 else None


def _truthy(value):
    return value is True or to_text(value).strip().lower() in ("true", "yes", "1")


def _normalize_case(item, source, index):
    if not isinstance(item, dict):
        return None
    method = to_text(item.get("method") or "GET").strip().upper()
    if method not in READ_METHODS + ("POST",):
        return None
    mutating = item.get("mutating")
    if _truthy(mutating):
        return None
    read_only = item.get("readOnly")
    if read_only is False or to_text(read_only).strip().lower() in ("false", "no", "0"):
        return None
    explicit_probe = _truthy(item.get("probe"))
    body = item.get("body")
    if method == "POST" and not (explicit_probe and _truthy(read_only)):
        return None
    if method in READ_METHODS and body not in (None, "", {}, []):
        return None
    path = _safe_case_path(item.get("path"))
    if not path:
        return None
    expected = _expected_status(item.get("expectStatus"))
    if expected is not None and not 200 <= expected < 300:
        return None
    return {
        "name": to_text(item.get("name") or path).strip()[:160],
        "method": method, "path": path,
        "expectedStatus": expected,
        "source": source, "index": index,
        "body": body if method == "POST" else None,
        "headers": item.get("headers") if isinstance(item.get("headers"), dict) else {},
    }


def select_probe_target(feature_dir, base_url):
    """只选一条明确只读端点；优先级 ab-cases → integration → 影响分析。"""
    skipped = []
    sources = [
        (_review_path(feature_dir, "ab-cases.json"), "ab-cases.json"),
        (_evidence_path(feature_dir, INTEGRATION_NAME), INTEGRATION_NAME),
        (_review_path(feature_dir, "impact-analysis.json"), "impact-analysis.json"),
    ]
    for path, source in sources:
        payload = _read_json(path)
        if not isinstance(payload, dict):
            continue
        raw_cases = payload.get("cases")
        if source == "impact-analysis.json":
            backend = payload.get("backend")
            raw_cases = backend.get("changedApis") if isinstance(backend, dict) else None
        if not isinstance(raw_cases, list):
            continue
        for index, item in enumerate(raw_cases):
            case = _normalize_case(item, source, index)
            if case is None:
                if isinstance(item, dict):
                    skipped.append({
                        "source": source, "index": index,
                        "name": to_text(item.get("name") or item.get("path") or "")[:120],
                        "reason": u"非 GET/HEAD 或显式只读 POST、mutating、路径不明确，已跳过",
                    })
                continue
            url = base_url.rstrip("/") + case["path"]
            if not same_origin(base_url, url):
                skipped.append({"source": source, "index": index,
                                "name": case["name"], "reason": u"与 baseUrl 不同源，已拒绝"})
                continue
            # **凭据头写了字面量的用例，探针不用它** ——
            # 凭据不落产物是硬要求。版本回归测试可以用字面量签名，探针是前置门禁，不行。
            # **跳过这一条**，别把整份清单判死（实测踩过：为了让版本回归测试跑通把真实
            # 签名写进 ab-cases.json，探针这边就再也挑不出目标）。
            try:
                from . import credentials
                literal = credentials.literal_credential_headers(case.get("headers"))
            except Exception:
                literal = []
            if literal:
                skipped.append({
                    "source": source, "index": index, "name": case["name"],
                    "reason": u"凭据头 %s 用了字面值，探针不接（凭据不落产物）；"
                              u"改成 ${VAR} 或 ${FILE:/路径} 引用即可"
                              % u"、".join(literal)})
                continue
            case["url"] = url
            return {"case": case, "skipped": skipped}
    return {"case": None, "skipped": skipped,
            "reason": u"没有找到明确的同源 GET/HEAD 或显式只读 POST 端点；请先补 ab-cases.json 或影响分析"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request_once(url, method, headers, timeout, body=None):
    started = time.time()
    for name in headers or {}:
        if _method_override_header(name):
            raise ValueError(u"拒绝方法覆盖头：%s" % to_text(name))
    request_headers = {
        "User-Agent": "AutoBizDevOps-EarlyProbe/1.0",
        "Accept": "application/json, text/plain, */*",
    }
    request_headers.update(headers)
    payload = None
    if body is not None and method != "HEAD":
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if not any(key.lower() == "content-type" for key in request_headers):
            request_headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(url, data=payload, method=method,
                                     headers=request_headers)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=max(0.1, float(timeout))) as response:
            status = int(getattr(response, "status", 0) or response.getcode() or 0)
            raw_body = response.read(MAX_BODY_BYTES + 1) if method != "HEAD" else b""
            return {"status": status, "body": raw_body[:MAX_BODY_BYTES],
                    "bodyTruncated": len(raw_body) > MAX_BODY_BYTES,
                    "durationMs": round((time.time() - started) * 1000, 2),
                    "networkError": "", "timedOut": False}
    except urllib.error.HTTPError as error:
        try:
            raw_body = error.read(MAX_BODY_BYTES + 1) \
                if method != "HEAD" else b""
        except Exception:
            raw_body = b""
        try:
            error.close()
        except Exception:
            pass
        return {"status": int(error.code), "body": raw_body[:MAX_BODY_BYTES],
                "bodyTruncated": len(raw_body) > MAX_BODY_BYTES,
                "durationMs": round((time.time() - started) * 1000, 2),
                "networkError": "", "timedOut": False}
    except Exception as error:
        reason = getattr(error, "reason", None)
        text = to_text(reason or error).lower()
        timed_out = isinstance(error, socket.timeout) or isinstance(reason, socket.timeout) \
            or "timed out" in text or "timeout" in text
        if timed_out:
            network_error = u"请求超时（%.1f 秒）" % float(timeout)
        elif isinstance(error, ssl.SSLError) or isinstance(reason, ssl.SSLError):
            network_error = u"TLS 连接失败"
        elif isinstance(error, ConnectionRefusedError) or isinstance(reason, ConnectionRefusedError) \
                or "refused" in text:
            network_error = u"连接被拒绝（服务未监听或已退出）"
        else:
            network_error = u"网络请求失败（%s）" % type(error).__name__
        return {"status": 0, "body": b"", "bodyTruncated": False,
                "durationMs": round((time.time() - started) * 1000, 2),
                "networkError": network_error, "timedOut": timed_out}


def _decode_body(body):
    if isinstance(body, bytes):
        return body.decode("utf-8", "replace")
    return to_text(body)


def signature_fingerprint(body):
    """401 响应体里的签名错误指纹；避免把普通“signature 字段存在”当错误。"""
    text = _decode_body(body)
    low = text.lower()
    tags = []
    sign = bool(_SIGN_WORD.search(text))
    if sign and _ERROR_WORD.search(text):
        tags.append("signature-error")
    if re.search(r"(?:invalid|err(?:or)?[_-]?)[_-]?signature|signature[_-]?(?:invalid|error|failed)",
                 low):
        tags.append("signature-error-code")
    replay_word = bool(_TIMESTAMP_WORD.search(text) or _NONCE_WORD.search(text))
    if replay_word and _ERROR_WORD.search(text):
        tags.append("timestamp-nonce-error")
    if (_SM3_WORD.search(text) or _HMAC_WORD.search(text)) and _ERROR_WORD.search(text):
        tags.append("sm3-hmac-error")
    return sorted(set(tags))


def _json_error_fields(body):
    try:
        payload = json.loads(_decode_body(body))
    except Exception:
        return []
    fields = []
    wanted = ("code", "errorcode", "error", "message", "msg", "reason", "detail")

    def walk(value, depth=0):
        if depth > 3:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if to_text(key).lower() in wanted and isinstance(item, (str, int, float)):
                    fields.append("%s=%s" % (key, redact_sensitive_text(item, 160)))
                elif isinstance(item, (dict, list)):
                    walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value[:10]:
                walk(item, depth + 1)

    walk(payload)
    return fields[:6]


def error_detail(status, body, network_error=""):
    if network_error:
        return redact_sensitive_text(network_error, 300)
    fields = _json_error_fields(body)
    if fields:
        return redact_sensitive_text(u"HTTP %d；%s" % (status, u"；".join(fields)), 400)
    # 非 JSON 响应只保存可识别的错误短语，不落原始 body（HTML/堆栈可能回显凭据）。
    text = _decode_body(body).strip()
    known = re.search(
        r"签名(?:校验|验证|验签)?(?:失败|错误|无效|不匹配|异常|不通过)|验签失败|无效签名|"
        r"invalid signature|signature (?:error|invalid|mismatch)|unauthorized|"
        r"forbidden|not found|internal server error|timestamp (?:expired|invalid)|"
        r"nonce (?:expired|invalid|reused)", text, re.I)
    if known:
        return redact_sensitive_text(u"HTTP %d；%s" % (status, known.group(0)), 300)
    reason = {401: u"未授权", 403: u"禁止访问", 404: u"接口不存在",
              500: u"服务器内部错误"}.get(status, u"HTTP 错误")
    return u"HTTP %d；%s（响应体未作为证据保存）" % (status, reason)


def _affected_cases(feature_dir, case):
    path = case["path"]
    payload = _read_json(_review_path(feature_dir, "ab-cases.json"))
    raw = payload.get("cases") if isinstance(payload, dict) else None
    affected = []
    seen = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        candidate_path = _safe_case_path(item.get("path"))
        if candidate_path != path:
            continue
        name = to_text(item.get("name") or path).strip() or path
        key = (name, to_text(item.get("method") or "GET").upper())
        if key in seen:
            continue
        seen.add(key)
        affected.append({
            "name": name, "method": key[1], "path": path,
            "status": u"无法判定", "reason": u"早期同源只读探针被认证/路由/服务错误阻塞，未逐条执行",
        })
    if not affected:
        affected.append({
            "name": case["name"], "method": case["method"], "path": path,
            "status": u"无法判定", "reason": u"早期探针本身未通过，未获得业务判定证据",
        })
    return affected


def _impact_scope(feature_dir, case):
    scope = ["%s %s" % (case["method"], case["path"])]
    payload = _read_json(_review_path(feature_dir, "impact-analysis.json"))
    frontend = payload.get("frontend") if isinstance(payload, dict) else None
    pages = frontend.get("affectedPages") if isinstance(frontend, dict) else None
    for page in pages or []:
        if not isinstance(page, dict):
            continue
        apis = page.get("apis") or []
        if case["path"] in [to_text(item) for item in apis]:
            scope.append(u"页面 %s" % (page.get("page") or page.get("componentFile") or "未命名"))
    return scope


def _change_relation(feature_dir, case, auth_clues):
    payload = _read_json(_review_path(feature_dir, "impact-analysis.json"))
    backend = payload.get("backend") if isinstance(payload, dict) else None
    apis = backend.get("changedApis") if isinstance(backend, dict) else None
    exact = [item for item in apis or [] if isinstance(item, dict)
             and item.get("path") == case["path"]]
    changed_auth = [item for item in (auth_clues or {}).get("items") or []
                    if isinstance(item, dict) and item.get("changed")]
    return {
        "endpointChanged": bool(exact),
        "authCodeChanged": bool(changed_auth),
        "causedByChange": u"suspected" if exact and changed_auth else u"not-established",
        "detail": (u"端点与认证代码都在本次改动中，只能算疑似相关，不能仅凭静态线索归因"
                   if exact and changed_auth else
                   u"本次改动尚未证明与该 401 有因果关系；按外部/既有认证问题处理"),
    }


def _classify(status, body, network_error, timed_out, expected, token=""):
    """响应 → ``(outcome, classification, blockedBy)``。

    **401 分三类，不许混判**：令牌过期、签名校验失败、普通未授权
    要改的东西完全不同（重新登录 vs 改签名算法 vs 问用户）。
    """
    if network_error or status == 0:
        if timed_out:
            return u"blocked", u"timeout", u"env:network:timeout"
        return u"blocked", u"network-error", u"env:network:unreachable"
    if 200 <= status < 300:
        if expected is not None and status != expected:
            return u"fail", u"unexpected-status", u"env:http:unexpected-status"
        # **200 + 业务成功但数据为空** —— 这不是认证问题，是「查询条件命不中」。
        # 分类单独列出来，避免上层把它当成「通过」或误判成「签名错误」。
        state = httpresp.business_state(body)
        if state.get("hasData") is False:
            return u"pass", u"empty-result", u""
        return u"pass", u"readonly-ok", u""
    if status == 401:
        kind = httpresp.unauthorized_kind(body, token)
        if kind == "token-expired":
            return u"blocked", u"token-expired", u"env:auth:token-expired"
        if kind == "signature":
            return u"blocked", u"signature", u"env:auth:signature"
        return u"blocked", u"unauthorized", u"env:auth:unauthorized"
    if status == 403:
        return u"blocked", u"forbidden", u"env:auth:forbidden"
    if status == 404:
        return u"blocked", u"not-found", u"env:route:not-found"
    if 500 <= status < 600:
        return u"blocked", u"server-error", u"env:server:5xx"
    if 300 <= status < 400:
        return u"blocked", u"redirect", u"env:http:redirect"
    return u"blocked", u"http-error", u"env:http:http-%d" % status


def _probe_request_case(feature_dir, path):
    """探针打的那个请求在清单里的**原始条目**（按归一化路径找）—— 找不到返回 ``None``。

    探针产物里只留了 ``path`` 与响应事实，**不留请求体**（不落凭据），所以要判断
    「这套参数是不是数据阶段验证过的那组」得回清单里找原始条目。
    """
    from . import pageprobe

    target = pageprobe.norm_request_path(path)
    if not target:
        return None
    sources = ((_review_path(feature_dir, "ab-cases.json"), ""),
               (_review_path(feature_dir, "impact-analysis.json"), "backend"))
    for file_path, wrapper in sources:
        payload = _read_json(file_path)
        if not isinstance(payload, dict):
            continue
        raw = payload.get("cases")
        if wrapper:
            backend = payload.get("backend")
            raw = backend.get("changedApis") if isinstance(backend, dict) else None
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            if pageprobe.norm_request_path(item.get("path")) == target:
                return item
    return None


def _empty_result_contradiction(feature_dir, case):
    """探针返回空，但数据阶段说这套参数**查得到数据** → ``(是否矛盾, 说明)``。

    **只判机器可比对的部分**：路径配得上、用例参数与数据阶段验证过的取值一致
    （至少命中一个声明参数、且没有任何一个冲突），而响应却是空 —— 两个产物
    不可能同时为真。

    **判不了就不判**（返回 ``False``）：路径配不上、没有任何声明参数可比、
    或者参数本身对不上（那是「参数该改」，由开跑前的
    ``preflight.check_ab_cases_against_probe`` 拦，不在这里重复判）。
    """
    from . import pageprobe

    if not isinstance(case, dict):
        return False, u""
    facts = pageprobe.ab_request_facts(feature_dir)
    if not facts:
        return False, u""
    bucket = facts.get(pageprobe.norm_request_path(case.get("path")))
    if not bucket:
        return False, u""
    declared = bucket.get("declared") or {}
    matched = []
    for param, values in pageprobe.case_request_params(case).items():
        allowed = declared.get(param)
        if not allowed:
            continue
        for value in values:
            if value not in allowed:
                # **参数对不上** —— 不是矛盾，是参数该改。
                return False, u""
        matched.append(param)
    if not matched:
        return False, u""
    ids = u"、".join(bucket.get("ids") or []) or u"（未命名）"
    return True, (u"数据阶段已验证这组条件查得到数据（数据 %s，参数 %s），"
                  u"探针却返回空 —— 两个产物矛盾，先查清再继续："
                  u"是数据阶段的 filterQuery / filterRows 记错了，"
                  u"还是探针这条链路查的库或口径与页面不同。"
                  % (ids, u"、".join(sorted(set(matched)))))


def _empty_result_problem(feature_dir, payload):
    """**探针返回空** → 一条问题（**一律警告级**）。

    单独拆出来是为了能**直接测判定** —— ``early_probe_gate`` 那一圈要真服务、
    真登记、真探活，冒烟里起不来；判定本身才是要钉住的东西。

    判定口径：

    - **参数对得上但两边都空** → **警告级**，并写清「库里有数据 ≠ 这条接口
      查得到」：数据阶段的 ``filterQuery`` 证明的是**库层**能查到，
      而服务端可能用别的维度覆盖入参（例如按 FC 关联支行覆盖 ``queryOrgId``）。
      实测踩过：数据阶段在 ``org_level=2`` 维度查到数据，接口却按
      ``org_level=4`` 逐个查 —— 参数值一致，查询路径完全不同。
      **这种情况不是矛盾，是口径不同** —— 硬拦会逼着 agent 去改已经正确的
      数据产物，反而把真问题掩盖掉。
    - **参数对不上 / 路径配不上 / 没有事实可比** → **警告级** ——
      那是「参数该改」，由开跑前的版本回归测试参数核验拦，不在这里重复判。
    """
    status = to_text(payload.get("status") or u"200") if isinstance(payload, dict) else u"200"
    probe_cases = payload.get("cases") or [] if isinstance(payload, dict) else []
    probe_path = ""
    if probe_cases and isinstance(probe_cases[0], dict):
        probe_path = probe_cases[0].get("path") or ""
    request_case = _probe_request_case(feature_dir, probe_path)
    contradiction, detail = _empty_result_contradiction(feature_dir, request_case)
    if contradiction:
        # **矛盾要升级成错误级** —— 数据阶段证明「这组参数查得到数据」，
        # 探针却说「查回来是空」，两个产物不可能同时为真。
        # 只给提醒的话，agent 会带着这个矛盾继续往下跑，
        # 「0 差异」「页面空态」都可能是因为其中一边记错了。
        return [{
            "area": u"早期业务探针", "level": "error",
            "message": u"早期探针连通了（HTTP %s），但业务结果为空；%s"
                       % (status, detail),
            "fix": u"先查清哪一边记错了再继续：数据阶段的 filterQuery / filterRows "
                   u"与探针这条链路（库、维度、参数）逐项对一遍；"
                   u"确实查不到就如实记「无法判定 + 原因」，"
                   u"不要在两边矛盾的状态下继续跑（后面的「0 差异」不可信）。",
            "requiresUserFeedback": False,
            "classification": u"empty-result",
            "blockedBy": [],
        }]
    return [{
        "area": u"早期业务探针", "level": "warn",
        "message": u"早期探针连通了（HTTP %s），但业务结果为空 —— "
                   u"按「查询条件命不中」处理：核对本次用的筛选条件组合，"
                   u"去数据库确认该组合是否存在；不要当成签名/认证问题。"
                   % status,
        "fix": u"换用页面上真实存在的筛选条件组合再查；"
               u"若确实无数据，如实记录「无法判定 + 原因」。",
        "requiresUserFeedback": False,
        "classification": u"empty-result",
        "blockedBy": [],
    }]


def _registered_service(feature_dir, base_url):
    """找与 baseUrl 同源的登记服务；不把 ready 字段当成实时事实。"""
    payload = _read_json(_review_path(feature_dir, "processes.json"))
    services = payload.get("services") if isinstance(payload, dict) else None
    for item in services or []:
        if not isinstance(item, dict):
            continue
        wait_url = to_text(item.get("waitUrl") or "").strip()
        if wait_url and not same_origin(base_url, wait_url):
            continue
        if item.get("name") != "backend" and not wait_url:
            continue
        return item
    return None


def _service_is_ready(item):
    status = to_text(item.get("status") or "").strip().lower()
    ready = item.get("ready") is True or item.get("waitState") == "ready"
    return bool(ready and status in ("running", ""))


def _ready_service(feature_dir, base_url):
    """兼容 helper：只做登记筛选，实时门禁由 ``_runtime_service_problem`` 负责。"""
    item = _registered_service(feature_dir, base_url)
    return item if item is not None and _service_is_ready(item) else None


def _runtime_service_problem(service, health_url):
    """执行探针 / 放行前重新确认状态、PID 与 HTTP 应答。

    登记里的 ``ready`` 只能证明“曾经起来过”。PID 已死、unhealthy、hung、
    refused 或探活异常都必须阻塞，不能继续发业务探针或消费旧 pass。
    """
    if service is None:
        return {
            "classification": "service-not-ready",
            "blockedBy": ["env:service:not-ready"],
            "reason": u"没有与 baseUrl 同源的后端服务登记",
            "action": u"先用 start_service.py 起服务并等到 ready，再重跑 --http-only",
        }
    status = to_text(service.get("status") or "").strip().lower()
    if status and status != "running":
        if status == "stopped":
            # **停得太早** —— 收工检查要实时发请求，服务一停就必然失败。
            # 把正确顺序直接给出来，别让 agent 在「重启服务」和「改配置」之间猜。
            return {
                "classification": "service-stopped-early",
                "blockedBy": ["env:service:stopped-early"],
                "reason": u"服务登记状态为 stopped，不是可用的 running —— "
                          u"服务在收工检查之前就被停了",
                "action": u"服务必须活到收工检查结束之后。正确顺序："
                          u"启动服务 → 跑探针 → 跑测试/版本回归测试 → 刷新探针 → "
                          u"preflight_check --finish（0 处要改）→ 刷新报告 → 最后才停服务。"
                          u"先按这个顺序把服务起回来重跑收工检查，再停服务。",
            }
        return {
            "classification": ("service-unhealthy" if status == "unhealthy"
                               else "service-not-ready"),
            "blockedBy": ["env:service:%s" % (
                "unhealthy" if status == "unhealthy" else "not-ready")],
            "reason": u"服务登记状态为 %s，不是可用的 running" % status,
            "action": u"先检查服务日志并用 stop_services.py --force 清理残留；"
                      u"修复后重新启动并等到 ready",
        }
    if not _service_is_ready(service):
        return {
            "classification": "service-not-ready",
            "blockedBy": ["env:service:not-ready"],
            "reason": u"服务尚未登记为 ready，旧 ready 记录不能作为运行时证据",
            "action": u"先用 start_service.py 起服务并等到 ready，再重跑 --http-only",
        }
    pid = service.get("pid")
    try:
        from . import services as service_runtime
        alive = service_runtime.is_alive(pid)
    except Exception:
        alive = False
    if not alive:
        return {
            "classification": "service-not-ready",
            "blockedBy": ["env:service:not-ready"],
            "reason": u"服务 PID %s 已不存在，旧 ready 记录已失效" % (pid or u"（缺失）"),
            "action": u"先清理失效登记并重新启动服务，再重跑 --http-only",
        }
    try:
        from . import services as service_runtime
        health = service_runtime.probe_service(
            health_url, timeout=SERVICE_HEALTH_TIMEOUT)
    except Exception as error:
        health = {"state": service_runtime.PROBE_ERROR,
                  "detail": to_text(error)[:200]}
    state = to_text((health or {}).get("state") or "").strip().lower()
    if state == service_runtime.PROBE_ALIVE:
        return None
    state = state if state in ("hung", "refused", "error") else "error"
    return {
        "classification": "service-%s" % state,
        "blockedBy": ["env:service:%s" % state],
        "reason": u"执行前 HTTP 复核未通过（%s）：%s" % (
            state, (health or {}).get("detail") or u"无有效探活结果"),
        "action": (u"服务端口在听但不应答，先检查 hung 根因并重启服务；"
                   u"确认 HTTP 恢复后重跑 --http-only"
                   if state == "hung" else
                   u"先检查服务进程、端口与日志；恢复 HTTP 应答后重跑 --http-only"),
    }


def _stopped_after_finish(feature_dir, service):
    """服务是不是在收工检查通过之后才停的 → ``True`` / ``False``。"""
    try:
        from . import finishgate
        return finishgate.stopped_after_finish(feature_dir, service)
    except Exception:
        return False


def _local_timestamp(value):
    text = to_text(value or "").strip()
    if not text:
        return None
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None


def _credential_headers(auth):
    """``backend.auth`` 里声明的凭据 → 请求头。

    两种声明：

    - ``headersFromEnv`` —— ``{"authorization": "TEST_AUTH_TOKEN"}``，
      值从**环境变量**取；
    - ``headersFromFile`` —— ``{"authorization": "C:/path/token.txt"}``，
      值从**文件**读。

    **为什么要有读文件这条路** —— 宿主进程的环境块不会刷新，
    ``setx`` 设的变量当前会话读不到（实测踩过：``setx`` 报成功，
    脚本仍说「环境变量未设置」）。读文件绕开这个死结，
    而且值**不落产物、不进命令行**。
    """
    from . import credentials
    headers = {}
    missing = []
    names = []
    if not isinstance(auth, dict):
        return headers, missing, names
    raw = auth.get("headersFromEnv")
    if isinstance(raw, dict):
        for name, env_name in list(raw.items())[:20]:
            header = to_text(name).strip()
            variable = to_text(env_name).strip()
            if not _HEADER_NAME.match(header):
                missing.append(u"非法凭据头/环境变量名：%s" % redact_sensitive_text(header, 80))
                continue
            if _method_override_header(header):
                missing.append(u"拒绝方法覆盖头：%s" % header)
                continue
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", variable):
                missing.append(u"非法凭据头/环境变量名：%s" % redact_sensitive_text(header, 80))
                continue
            value = os.environ.get(variable, "")
            if not value:
                missing.append(u"环境变量 %s 未设置" % variable)
                continue
            if "\r" in value or "\n" in value:
                missing.append(u"环境变量 %s 的值含非法换行" % variable)
                continue
            headers[header] = value
            names.append(header)
    raw_files = auth.get("headersFromFile")
    if isinstance(raw_files, dict):
        file_headers, file_missing, file_names = credentials.resolve_file_headers(raw_files)
        headers.update(file_headers)
        missing.extend(file_missing)
        for item in file_names:
            if item not in names:
                names.append(item)
    return headers, missing, names


def _case_headers(raw):
    """请求头只接受普通字面量或凭据引用；凭据值不落产物。

    **口径与版本回归测试共用**（``board_core/review/credentials.py``）：

    - ``${VAR}`` → 环境变量；
    - ``${FILE:/路径}`` → 文件内容（动态签名走这条）；
    - 凭据头写**字面量** → 拒绝（凭据不落产物）。

    版本回归测试那边允许凭据头写字面量（签名每条用例都不一样），
    但它**照样会展开**上面两种引用 —— 这样一份 ``ab-cases.json``
    两边都能用，不用人工分阶段改写。
    """
    from . import credentials
    return credentials.resolve_headers(raw, allow_literal_credentials=False)


def _probe_id(payload):
    body = (payload.get("cases") or [{}])[0] if payload.get("cases") else {}
    raw = json.dumps({
        "mode": payload.get("mode") or "",
        "baseUrl": payload.get("baseUrl") or "",
        "interface": payload.get("interface") or "",
        "requestBodySha256": body.get("requestBodySha256") or "",
        "checkedAt": payload.get("checkedAt") or "",
        "probeNonce": payload.get("probeNonce") or "",
        "service": payload.get("service") or {},
        "status": payload.get("status"),
        "blockedBy": payload.get("blockedBy") or [],
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _valid_probe_authorization_record(feature_dir, payload, run_id=""):
    record = _read_json(_evidence_path(feature_dir, AUTHORIZATION_NAME))
    if not isinstance(record, dict) or record.get("authorized") is not True:
        return None
    if record.get("invalidatedAt"):
        return None
    if record.get("consumedAt"):
        # **一次授权 = 一轮测试，不是「一个节点」** —— 同一轮里并发跑的多个单测
        # 节点共用这次授权；换一轮（runId 不同）就不能再用了。
        if not run_id or to_text(record.get("consumedRunId") or "") != to_text(run_id):
            return None
    approved_by = to_text(record.get("approvedBy") or "").strip().lower()
    if not approved_by or approved_by in ("agent", "plugin", "autobiz", "autobizdevops"):
        return None
    if not to_text(record.get("approvedAt") or "").strip():
        return None
    if not to_text(record.get("reason") or "").strip():
        return None
    checked_at = to_text(payload.get("checkedAt") or "").strip()
    probe_nonce = to_text(payload.get("probeNonce") or "").strip()
    service = payload.get("service") if isinstance(payload.get("service"), dict) else {}
    authorized_service = record.get("service") if isinstance(record.get("service"), dict) else {}
    if not checked_at or not probe_nonce or not to_text(service.get("startedAt") or "").strip():
        return None
    if service.get("pid") is None or authorized_service.get("pid") != service.get("pid"):
        return None
    if to_text(authorized_service.get("startedAt") or "") != to_text(service.get("startedAt") or ""):
        return None
    if record.get("checkedAt") != checked_at or record.get("probeNonce") != probe_nonce:
        return None
    if record.get("probeId") != _probe_id(payload):
        return None
    if to_text(record.get("interface") or "").strip() != to_text(payload.get("interface") or "").strip():
        return None
    blocked = record.get("blockedBy")
    if not isinstance(blocked, list) or blocked != (payload.get("blockedBy") or []):
        return None
    return record


def valid_probe_authorization(feature_dir, payload, consume=False, run_id=""):
    """读取用户明确授权；``consume=True`` 时在文件锁内原子消费一次。

    授权绑定本次探针 nonce/checkedAt、服务 pid/startedAt 与阻塞内容。
    插件不自动创建，agent/plugin 自我批准不算数。默认只读供报告展示；
    执行入口可显式一次性消费，消费或新探针作废后不能再次放行。

    ``run_id`` —— 消费它的这一轮标识。**同一轮里的多个执行入口共用这一次授权**
    （并发跑的单测节点会同时来消费），换一轮就不能复用。
    """
    if not consume:
        return _valid_probe_authorization_record(feature_dir, payload, run_id)
    from . import safewrite
    path = _evidence_path(feature_dir, AUTHORIZATION_NAME)
    try:
        with safewrite.file_lock(path + ".lock"):
            record = _valid_probe_authorization_record(feature_dir, payload, run_id)
            if record is None:
                return None
            if not record.get("consumedAt"):
                record["consumedAt"] = _now()
                record["consumedFor"] = record.get("probeId")
                record["consumedRunId"] = to_text(run_id)
                safewrite.atomic_write_json(path, record)
            return record
    except Exception:
        return None


def _invalidate_old_authorization(feature_dir, payload):
    """新探针落盘时作废旧授权，保留作废原因供审计。"""
    from . import safewrite
    path = _evidence_path(feature_dir, AUTHORIZATION_NAME)
    if not os.path.isfile(path):
        return
    try:
        with safewrite.file_lock(path + ".lock"):
            record = _read_json(path)
            if not isinstance(record, dict) or record.get("invalidatedAt"):
                return
            if record.get("probeId") == payload.get("probeId"):
                return
            record["invalidatedAt"] = _now()
            record["invalidatedByProbeId"] = payload.get("probeId")
            safewrite.atomic_write_json(path, record)
    except Exception:
        pass


def _write_integration(feature_dir, payload):
    from . import safewrite
    payload["probeId"] = _probe_id(payload)
    _invalidate_old_authorization(feature_dir, payload)
    path = _evidence_path(feature_dir, INTEGRATION_NAME)
    safewrite.atomic_write_json(path, payload)
    try:
        from . import process
        process.append_event(feature_dir, "postverify.early_http_probe",
                             payload.get("summary") or u"早期只读探针",
                             outcome=payload.get("outcome") or "incomplete",
                             requiresUserFeedback=payload.get("requiresUserFeedback") is True)
    except Exception:
        pass
    return path


def _base_payload(feature_dir, base_url, service):
    return {
        "checkedAt": _now(), "mode": EARLY_MODE, "baseUrl": safe_url_display(base_url),
        "probeNonce": os.urandom(8).hex(),
        "repeat": 1, "cases": [], "outcome": "incomplete",
        "summary": u"早期只读探针未执行", "stop": True, "retry": False,
        "requiresUserFeedback": False, "blockedCount": 0,
        "boundary": u"只发一条同源 GET/HEAD 或显式只读 POST；不执行写接口、不自动重试、不代表完整业务联调或容量结论",
        "service": {
            "name": service.get("name") or "backend" if service else "",
            "pid": service.get("pid") if service else None,
            "startedAt": service.get("startedAt") or "" if service else "",
        },
    }


def run_early_probe(feature_dir, timeout=10):
    """服务 ready 后执行一条显式最小同源只读探针，并写 integration.json。"""
    try:
        from . import testscope
        conditions = testscope.read_conditions(feature_dir)
    except Exception:
        conditions = {"backend": {}}
    backend = conditions.get("backend") if isinstance(conditions, dict) else None
    backend = backend if isinstance(backend, dict) else {}
    base_url = to_text(backend.get("baseUrl") or "").strip()
    probe_base_url = to_text(backend.get("probeBaseUrl") or "").strip() or base_url
    payload = _base_payload(feature_dir, probe_base_url, None)
    if not valid_base_url(base_url) or not valid_base_url(probe_base_url):
        payload.update({
            "summary": u"backend.baseUrl 或 probeBaseUrl 缺失或不合法，未发请求",
            "reason": u"只允许无用户信息/查询参数的 http/https 同源地址",
            "classification": "invalid-target", "blockedBy": ["env:probe:target"],
            "action": u"请用户确认 backend.baseUrl（含端口/context-path）；经前端 proxy 验证时另设 probeBaseUrl，不要自动猜地址",
        })
        return {"integration": payload, "path": _write_integration(feature_dir, payload)}

    service = _registered_service(feature_dir, base_url)
    payload["serviceBaseUrl"] = safe_url_display(base_url)
    payload["service"] = {
        "name": (service or {}).get("name") or "backend",
        "pid": (service or {}).get("pid"),
        "startedAt": (service or {}).get("startedAt") or "",
    }
    # **发业务请求前先重查实时健康**：旧 ready / 旧 PID / hung 都不能放行。
    runtime_problem = _runtime_service_problem(service, probe_base_url)
    if runtime_problem:
        payload.update(runtime_problem)
        payload.update({
            "summary": u"后端服务运行时门禁未通过，未发业务探针：%s"
                       % runtime_problem["reason"],
            "outcome": "blocked", "stop": True, "retry": False,
            "blockedCount": 0,
        })
        return {"integration": payload, "path": _write_integration(feature_dir, payload)}

    selection = select_probe_target(feature_dir, probe_base_url)
    payload["selection"] = {
        "source": (selection.get("case") or {}).get("source") or "",
        "skipped": selection.get("skipped") or [],
    }
    case = selection.get("case")
    if not case:
        payload.update({
            "summary": u"没有明确的同源只读端点，未发请求",
            "reason": selection.get("reason") or u"只读端点不明确",
            "classification": "missing-target", "blockedBy": ["env:probe:missing-target"],
            "action": u"请用户确认一条 GET/HEAD 或显式只读 POST 接口并写入 ab-cases.json；不要猜接口或自动尝试写接口",
        })
        return {"integration": payload, "path": _write_integration(feature_dir, payload)}

    auth = backend.get("auth") if isinstance(backend.get("auth"), dict) else {}
    headers, missing, credential_names = _credential_headers(auth)
    case_headers, case_missing = _case_headers(case.get("headers"))
    headers.update(case_headers)
    missing.extend(case_missing)
    payload["credentialHeaders"] = credential_names
    payload["requestHeaders"] = sorted(case_headers)
    payload["missingCredentialSources"] = missing
    if missing:
        payload.update({
            "summary": u"已配置的凭据环境变量或请求头不可用，未发请求",
            "reason": u"；".join(missing), "classification": "credential-missing",
            "blockedBy": ["env:auth:credential-missing"],
            "requiresUserFeedback": True,
            "action": u"请用户在宿主环境设置 test-targets.json 中 headersFromEnv 引用的变量；"
                      u"凭据值不写入配置、日志或产物，未获授权前不要继续或改认证配置",
            "interface": "%s %s" % (case["method"], case["path"]),
            "impactScope": _impact_scope(feature_dir, case), "blockedCount": 1,
        })
        payload["userFeedback"] = _feedback(payload)
        return {"integration": payload, "path": _write_integration(feature_dir, payload)}

    response = _request_once(case["url"], case["method"], headers, timeout,
                             case.get("body"))
    status = response["status"]
    body = response["body"]
    # **令牌只在内存里用一次** —— 用来判「是不是过期」，
    # **绝不写进产物**（产物里只落分类，不落令牌）。
    token = httpresp.find_token(headers)
    outcome, classification, blocked_by = _classify(
        status, body, response["networkError"], response["timedOut"],
        case.get("expectedStatus"), token)
    error = error_detail(status, body, response["networkError"])
    if status == 401:
        # **401 的成因分类要落进产物** —— 令牌过期与签名错误不能混判。
        error = httpresp.unauthorized_detail(classification)
    affected = _affected_cases(feature_dir, case) if outcome != "pass" else []
    case_result = {
        "name": case["name"], "method": case["method"], "path": case["path"],
        "source": case["source"], "ok": outcome == "pass",
        "status": status, "statuses": [status],
        "expectedStatus": case.get("expectedStatus"),
        "durationMs": response["durationMs"], "error": error,
        "classification": classification, "blockedBy": [blocked_by] if blocked_by else [],
        "caseStatus": u"通过" if outcome == "pass" else u"无法判定",
    }
    if status == 401:
        case_result["signatureFingerprint"] = signature_fingerprint(body)
        case_result["authKind"] = classification
        expired = httpresp.jwt_expired(token)
        if expired is not None:
            # **只落「过期与否」，不落 exp 值本身** —— 够判断、不泄凭据。
            case_result["tokenExpired"] = expired
    if 200 <= status < 300:
        # **业务数据状态** —— 空数据是「查询条件命不中」，不是认证问题。
        case_result["businessState"] = httpresp.business_state(body)
    if case.get("body") is not None:
        encoded_body = json.dumps(case["body"], ensure_ascii=False).encode("utf-8")
        case_result["requestBodyBytes"] = len(encoded_body)
        case_result["requestBodySha256"] = hashlib.sha256(encoded_body).hexdigest()
    payload["cases"] = [case_result]
    payload["outcome"] = outcome
    payload["classification"] = classification
    payload["blockedBy"] = [blocked_by] if blocked_by else []
    payload["interface"] = "%s %s" % (case["method"], case["path"])
    payload["status"] = status
    payload["error"] = error
    payload["affectedCases"] = affected
    payload["blockedCount"] = len(affected)
    payload["impactScope"] = _impact_scope(feature_dir, case)
    if status == 401:
        impact_payload = _read_json(_review_path(feature_dir, "impact-analysis.json"))
        impact_backend = impact_payload.get("backend") if isinstance(impact_payload, dict) else None
        auth_clues = impact_backend.get("authClues") if isinstance(impact_backend, dict) else {}
        payload["changeRelation"] = _change_relation(feature_dir, case, auth_clues)
    if outcome == "pass":
        if classification == "empty-result":
            # **HTTP 200 + 业务成功 + 数据为空** —— 这是「查询条件命不中」，
            # **不是**认证问题，更不是「通过」。要写清，别让上层误判。
            payload["summary"] = (
                u"单条同源只读探针连通，但业务数据为空（%s %s，HTTP %d）—— "
                u"按「查询条件命不中」处理：核对本次用的查询条件组合，"
                u"去数据库确认该组合是否存在；不要当成签名/认证问题" % (
                    case["method"], case["path"], status))
            payload["stop"] = False
            payload["dataEmpty"] = True
            payload["action"] = (
                u"换用页面上真实存在的筛选条件组合再查；确认条件组合后再判断"
                u"「有数据」还是「确实无数据」。")
        else:
            payload["summary"] = u"单条同源只读探针通过（%s %s，HTTP %d）" % (
                case["method"], case["path"], status)
            payload["stop"] = False
    else:
        payload["summary"] = u"早期只读探针阻塞：%s %s，HTTP %s，%s" % (
            case["method"], case["path"], status or u"无响应", error)
        payload["stop"] = True
        payload["retry"] = False
        if status == 401:
            payload["requiresUserFeedback"] = True
            if classification == "token-expired":
                # **令牌过期不是本次改动的问题** —— 要重新登录，不是改签名。
                payload["action"] = (
                    u"令牌已过期：请重新登录/刷新令牌后重跑探针；"
                    u"不要改签名算法、不要改前后端密钥、不要把它写成"
                    u"「前端签名与后端不一致」。")
            elif classification == "signature":
                payload["action"] = _signature_guidance()
            else:
                payload["action"] = (
                    u"请用户确认该 401 是否由本次改动引入，并提供正确认证/签名或明确授权下一步。"
                    u"静态探针不能证明归因；确认前不继续正式测试、不改认证/代理/签名配置、不逐条重试。")
        elif status == 403:
            payload["requiresUserFeedback"] = True
            payload["action"] = u"请用户确认测试账号权限/角色；确认前不继续正式测试，不自动改权限配置"
        elif classification == "not-found":
            payload["action"] = u"请用户核对接口路径、context-path 与代理 target；确认前不自动改配置"
        elif classification == "server-error":
            payload["action"] = u"先查服务日志与依赖状态；不自动重试，不把 5xx 判成业务通过"
        elif classification == "timeout":
            payload["action"] = u"先检查服务是否 hung/外部依赖超时；不自动重试，不继续正式测试"
        else:
            payload["action"] = u"先确认网络/路由/状态码原因；不自动重试或修改配置"
        payload["userFeedback"] = _feedback(payload)
    return {"integration": payload, "path": _write_integration(feature_dir, payload)}


def _signature_guidance():
    """签名校验失败时给**排查路径** —— 不是一句「去核对签名」。

    实测踩过：一次签名排查连试 4 轮（还去读了进程内存、dump 了 495MB 堆），
    烧掉整轮 60% 的时间 —— 每次都在盲试（换一个 pk、解密模式猜错、
    payload 拼接规则猜错），没人告诉它**按什么顺序查**。

    这里把顺序钉死：

    1. 密钥**从哪来**（运行时生效的那份，不是测试代码里硬编码的）；
    2. 密文**怎么解**（用框架自己的解密入口，别自己拼）；
    3. payload **怎么拼**（哪些字段参与、什么顺序、什么分隔符）；
    4. **用框架现成的工具类**算一遍（别手写 HMAC）；
    5. **比对服务端日志**与「signature 字段该放哪」。
    """
    return (
        u"签名校验失败 —— 按下面五步查，别盲试（每步都有明确的落点）：\n"
        u"① 密钥从哪来：找**运行时生效**的签名私钥（后端配置里的 "
        u"sign.privateKey / sign.key / secretKey 一类；被改过就看 runtime-config.json），"
        u"别拿测试代码里硬编码的 pk 试 —— 服务端用的往往不是同一把。\n"
        u"② 密文怎么解：配置里常见是 Base64 后的密文（可能带特定前缀）。"
        u"**用框架自己的解密入口**（搜 decrypt / Sm4 / AES / SecretUtil 一类工具类），"
        u"别自己拼 Base64 + SM4-CTR —— 模式差一位就解出垃圾，越试越偏。\n"
        u"③ payload 怎么拼：多数实现是 body 的**全部标量字段**按 key 升序、"
        u"``k=v`` 用 ``&`` 拼接（容器字段跳过；参与签名的才带 timestamp/nonce）。\n"
        u"④ 用框架现成的签名工具类算一遍（EncryptUtils / SignUtil 一类的公开方法），"
        u"别手写 HMAC —— key 的字节长度与编码很容易差一位。\n"
        u"⑤ 比对服务端日志：确认服务端报的是「signature verify error」还是"
        u"「缺少 signature 字段」—— 有的实现要求 signature 放在 **body** 里，"
        u"有的要求放 header，两个都要试。\n"
        u"查清之前不要改签名算法、不要改前后端密钥，也不要把它归因成"
        u"「令牌过期」或「前端签名与后端不一致」。")


def _feedback(payload):
    return {
        "required": payload.get("requiresUserFeedback") is True,
        "action": payload.get("action") or u"等待用户确认",
        "interface": payload.get("interface") or u"未确定",
        "status": payload.get("status"),
        "error": payload.get("error") or payload.get("reason") or u"未提供错误详情",
        "impactScope": payload.get("impactScope") or [],
        "blockedCount": int(payload.get("blockedCount") or 0),
        "authorizationBoundary": u"未获用户授权不得继续正式测试或修改认证/代理/签名配置",
    }


def _probe_state(feature_dir, service, probe_base_url, max_age, payload=None):
    """探针证据的现状 → 状态字典。

    **把「过期」和「不是本次启动的证据」分开** —— 两者要区别对待：

    - **过期**（只是放太久了）→ 可以自动重跑探针刷新，不该拦死；
    - **不是本次启动的**（pid / startedAt 对不上、来源地址不对）→ 真缺证据，
      必须报错。
    """
    if payload is None:
        payload = _read_json(_evidence_path(feature_dir, INTEGRATION_NAME))
    started_at = to_text(service.get("startedAt") or "")
    checked_at = to_text(payload.get("checkedAt") or "") if isinstance(payload, dict) else ""
    probe_service = payload.get("service") if isinstance(payload, dict) and \
        isinstance(payload.get("service"), dict) else {}
    checked_timestamp = _local_timestamp(checked_at)
    age_seconds = (time.time() - checked_timestamp
                   if checked_timestamp is not None else None)
    try:
        age_limit = max(0.0, float(max_age))
    except (TypeError, ValueError):
        age_limit = float(PROBE_MAX_AGE_SECONDS)
    expired = bool(age_seconds is None or age_seconds < 0 or age_seconds > age_limit)
    missing = bool(not isinstance(payload, dict) or payload.get("mode") != EARLY_MODE)
    service_mismatch = bool(
        not started_at or not checked_at or checked_at < started_at
        or probe_service.get("pid") != service.get("pid")
        or to_text(probe_service.get("startedAt") or "") != started_at)
    wrong_origin = bool(isinstance(payload, dict) and not same_origin(
        probe_base_url, to_text(payload.get("baseUrl") or "")))
    return {
        "payload": payload,
        "missing": missing,
        "expired": expired,
        "service_mismatch": service_mismatch,
        "wrong_origin": wrong_origin,
        "ageSeconds": age_seconds,
        "maxAgeSeconds": age_limit,
    }


def _auto_refresh_probe(feature_dir):
    """**自动重跑一次早期只读探针** —— 刷新过期的探针证据。

    排查签名、改配置这类动作一做就是几十分钟，探针证据必然过期；
    以前这会逼着 agent 把「起服务 → 探针 → 前置检查 → pipeline」整套重跑一遍。

    探针本身就是**只读**请求，所以这里重跑是安全的。刷新成功返回 True。
    """
    try:
        result = run_early_probe(feature_dir)
    except Exception:
        return False
    if not isinstance(result, dict):
        return False
    payload = result.get("integration")
    return bool(isinstance(payload, dict) and payload.get("checkedAt"))


def early_probe_gate(feature_dir, consume=False,
                     max_age_seconds=PROBE_MAX_AGE_SECONDS,
                     allow_stopped_after_finish=False, run_id="",
                     auto_refresh=True):
    """前置门禁：实时服务健康，且探针属于本次启动。

    **过期不再是硬拦** —— 证据过期时先**自动重跑一次探针**刷新；
    刷新不到就只留一条**提醒**（让 agent 知道要补跑
    ``post_verify.py --http-only``），不再把整轮流程卡死。

    「不是本次启动的证据」（pid / startedAt 对不上、来源地址不对）
    仍然是**错误** —— 那是真缺证据，不是放太久。

    ``consume=True`` 仅供真正开始编译/测试的执行入口调用；只读前置检查
    不能消费用户授权，否则后续执行入口会被误拦。

    ``allow_stopped_after_finish=True`` —— **只给收工检查用**：
    服务是在收工检查**通过之后**才停的，那时结论已经拿到，
    不该反过来被「服务已停」推翻。**执行入口（``consume=True``）
    绝不放行** —— 测试要真打服务，服务没了就是没了。
    """
    try:
        from . import testscope
        conditions = testscope.read_conditions(feature_dir)
    except Exception as error:
        return [{"area": u"早期业务探针", "level": "error",
                 "message": u"读取测试条件失败，无法确认服务与探针状态：%s" % error,
                 "fix": u"修复 test-targets.json 后重跑 --http-only"}]
    backend = conditions.get("backend") if isinstance(conditions, dict) else None
    backend = backend if isinstance(backend, dict) else {}
    base_url = to_text(backend.get("baseUrl") or "").strip()
    probe_base_url = to_text(backend.get("probeBaseUrl") or "").strip() or base_url
    if not valid_base_url(base_url) or not valid_base_url(probe_base_url):
        return []
    service = _registered_service(feature_dir, base_url)
    if service is None:
        if consume:
            return [{"area": u"早期业务探针", "level": "error",
                     "message": u"backend.baseUrl 已配置，但没有同源且 ready 的服务登记；"
                                u"编译/测试执行前必须先用 start_service.py 起服务并探活。",
                     "fix": cmdline.script_command("start_service.py", feature_dir)}]
        return []
    # **不能盲信旧 ready**：即使 integration.json 是 pass，也要先确认服务此刻健康。
    runtime_problem = _runtime_service_problem(service, probe_base_url)
    if runtime_problem:
        # **顺序正确的情况不该被拦** —— 服务是在收工检查**通过之后**才停的，
        # 那时收工检查已经拿到了结论，不该反过来被「服务已停」推翻。
        # **只读收工检查才放行**；执行入口（consume=True）不放行 ——
        # 测试要真打服务，服务没了就是没了。
        # （顺序错了的情况由 stop_services 的收工门禁提前挡住。）
        if allow_stopped_after_finish and not consume \
                and _stopped_after_finish(feature_dir, service):
            return []
        return [{
            "area": u"早期业务探针", "level": "error",
            "message": u"后端服务运行时门禁未通过：%s" % runtime_problem["reason"],
            "fix": runtime_problem["action"],
            "requiresUserFeedback": False,
            "classification": runtime_problem["classification"],
            "blockedBy": runtime_problem["blockedBy"],
        }]
    state = _probe_state(feature_dir, service, probe_base_url, max_age_seconds)
    # **过期 / 没证据 → 先自动重跑一次探针**（只读请求，安全）。
    # 「不是本次启动的证据」不重跑 —— 重跑也换不出对得上的证据。
    if auto_refresh and not state["service_mismatch"] and not state["wrong_origin"] \
            and (state["missing"] or state["expired"]):
        if _auto_refresh_probe(feature_dir):
            state = _probe_state(feature_dir, service, probe_base_url, max_age_seconds)
    if state["missing"] or state["service_mismatch"] or state["wrong_origin"]:
        minutes = int(state["maxAgeSeconds"] // 60) or 1
        return [{
            "area": u"早期业务探针", "level": "error",
            "message": u"后端服务已 ready，但缺少本次启动后且 %d 分钟内的单条同源只读探针 —— "
                       u"正式测试前先跑 post_verify.py --http-only 刷新证据。" % minutes,
            "fix": cmdline.script_command("post_verify.py", feature_dir,
                                       ["--http-only"]),
            "requiresUserFeedback": False,
        }]
    if state["expired"]:
        # **过期只提醒，不拦** —— 排查一轮就是几十分钟，硬拦等于逼人重跑整套流程。
        return [{
            "area": u"早期业务探针", "level": "warn",
            "message": u"早期探针证据已过期（已自动重跑一次探针，仍没拿到新的）—— "
                       u"不影响继续，但结论按「最近一次探针」理解；"
                       u"要刷新就再跑一次 post_verify.py --http-only。",
            "fix": cmdline.script_command("post_verify.py", feature_dir,
                                       ["--http-only"]),
            "requiresUserFeedback": False,
        }]
    payload = state["payload"]
    if payload.get("outcome") == "pass":
        if payload.get("classification") == "empty-result":
            # **HTTP 200 但业务数据为空** —— 连通是通的，**数据没查到**。
            # 这不是认证问题，也不是「业务验证通过」；点出来，别让它悄悄过去。
            #
            # **但有一种情况必须升级成错误**：数据阶段已经验证过「这套参数查得到
            # 数据」，探针却返回空 —— 两个产物不可能同时为真（矛盾事实优先于
            # 看起来自洽的解释）。参数本身对不上、路径配不上、没有事实可比时
            # 仍然只给警告：那是「参数该改」，由开跑前的版本回归测试参数核验拦。
            return _empty_result_problem(feature_dir, payload)
        return []
    authorization = valid_probe_authorization(feature_dir, payload, consume=consume,
                                              run_id=run_id) \
        if payload.get("requiresUserFeedback") is True else None
    if authorization:
        return [{
            "area": u"早期业务探针", "level": "warn",
            "message": u"用户已授权继续（%s，%s）；早期探针仍为 %s，关联 %d 条用例保持“无法判定”，"
                       u"不得改写成通过。" % (
                           authorization.get("approvedBy"), authorization.get("approvedAt"),
                           payload.get("blockedBy") or [u"阻塞"],
                           int(payload.get("blockedCount") or 0)),
            "fix": u"按用户授权继续正式测试；认证/代理/签名配置如需变更仍须另行授权。",
            "requiresUserFeedback": False, "userAuthorized": True,
            "authorization": authorization,
            "interface": payload.get("interface") or "",
            "status": payload.get("status"),
            "error": payload.get("error") or payload.get("reason") or "",
            "impactScope": payload.get("impactScope") or [],
            "blockedCount": int(payload.get("blockedCount") or 0),
            "blockedBy": payload.get("blockedBy") or [],
        }]
    feedback = payload.get("userFeedback") if isinstance(payload.get("userFeedback"), dict) else {}
    message = u"早期业务探针未通过：%s；接口 %s；状态 %s；错误 %s；影响范围 %s；阻塞 %d 条。" % (
        payload.get("summary") or u"未通过", payload.get("interface") or u"未确定",
        payload.get("status") if payload.get("status") is not None else u"无响应",
        payload.get("error") or payload.get("reason") or u"未提供",
        u"、".join(payload.get("impactScope") or []) or u"未确定",
        int(payload.get("blockedCount") or 0))
    return [{
        "area": u"早期业务探针", "level": "error", "message": message,
        "fix": payload.get("action") or u"等待用户确认后再继续",
        "requiresUserFeedback": payload.get("requiresUserFeedback") is True,
        "interface": payload.get("interface") or "",
        "status": payload.get("status"),
        "error": payload.get("error") or payload.get("reason") or "",
        "impactScope": payload.get("impactScope") or [],
        "blockedCount": int(payload.get("blockedCount") or 0),
        "blockedBy": payload.get("blockedBy") or [],
        "userFeedback": feedback,
    }]
