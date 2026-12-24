# -*- coding: utf-8 -*-
"""HTTP 响应体的**业务事实**判定：令牌是否过期、body 里有没有真实业务数据。

## 为什么单独一个模块

上一轮测试节点出过两类**整轮级别的误判**，根因都是「只看状态码不看响应体」：

1. **401 全当一件事** —— token 过期与签名校验失败被混成一类，
   于是「我的签名不对」这个结论被写进了交付报告；
2. **200 + 空数据被当签名错误** —— 后端其实返回
   ``{"success":true,"result":{...全 null},"errorCode":"SUC0000"}``
   （HTTP 200、业务成功、数据为空），因为页面表格是「暂无数据」
   就被判成「前端签名与后端不一致」。

所以这里只做一件事：**把响应体里能核对的客观事实抽出来**，
让上层按「状态码 → 业务数据 → 认证」的顺序判断，而不是反过来。

## 三条判定口径

- :func:`jwt_expired` —— 解析 JWT payload 的 ``exp``，与当前时间比较；
  拿不到 token / token 不是 JWT / 没有 ``exp`` 时返回 ``None``（**不猜**）。
- :func:`business_state` —— 判断 body 里**有没有真实业务数据**；
  ``success=true`` 但 ``result`` 全 null 一律算「空业务数据」，
  这是「查询条件命不中」，**不是**认证问题。
- :func:`unauthorized_kind` —— 把 401 分成 **token 过期 / 签名错误 / 普通未授权**
  三类，不允许混判。

只用标准库，**要求 Python 3.7+**。
"""

import base64
import io
import json
import re
import time

from .safewrite import to_text

# **业务结果常在这些字段名下** —— 不同项目叫法不同，但语义一样：
# 「这次查询返回了哪些数据」。
RESULT_KEYS = ("result", "data", "records", "rows", "list", "items",
               "vo", "page", "pageData", "resultData", "content", "detail")
# **包裹层的成功标志** —— 有的接口用 ``success``，有的用 ``code``。
_SUCCESS_TRUE = ("true", "success", "suc0000", "0", "ok")
_SUCCESS_KEYS = ("success", "succeed", "isSuccess")
_CODE_KEYS = ("errorcode", "code", "errcode")

# 401 响应体里的**令牌过期**指纹。
_TOKEN_EXPIRED_RE = re.compile(
    r"token\s*(?:has\s*)?expired|expired\s*token|token\s*超时|令牌?过期|"
    r"登录(?:信息|态)?(?:已)?(?:过期|失效|超时)|login[_\s-]*info|"
    r"请(?:重新|再次)登录|未登录|登录超时|session[_\s-]*expired|"
    r"jwt\s*expired|invalid\s*token|token\s*(?:is\s*)?invalid",
    re.IGNORECASE)
# 401 响应体里的**签名校验失败**指纹。
_SIGNATURE_FAIL_RE = re.compile(
    r"signature\s*(?:verify|verification)?\s*(?:error|fail(?:ed|ure)?|invalid|"
    r"mismatch|not\s*match)|invalid\s*signature|签名(?:校验|验证|验签)?"
    r"(?:失败|错误|无效|不匹配|异常|不通过)|验签失败|无效签名|"
    r"sign\s*(?:error|invalid|mismatch)|apisign",
    re.IGNORECASE)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return to_text(value)


def parse_json(body):
    """响应体 → JSON 对象；不是 JSON 就返回 ``None``（**不猜**）。"""
    text = _text(body).strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except Exception:
        return None
    return payload if isinstance(payload, (dict, list)) else None


# ── 令牌过期 ──────────────────────────────────────────────────────────────


def jwt_payload(token):
    """JWT → payload 字典；不是合法 JWT / 解不开返回 ``None``。"""
    text = _text(token).strip()
    if not text:
        return None
    # 允许 `Bearer xxx` 前缀。
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    parts = text.split(".")
    if len(parts) != 3:
        return None
    segment = parts[1]
    try:
        # base64url → 补 padding → 解码。
        segment += "=" * (-len(segment) % 4)
        raw = base64.urlsafe_b64decode(segment.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def jwt_exp(token):
    """JWT 的 ``exp``（秒级时间戳）；拿不到返回 ``None``。"""
    payload = jwt_payload(token)
    if not payload:
        return None
    value = payload.get("exp")
    if value is None:
        return None
    try:
        return int(value)
    except Exception:
        return None


def jwt_expired(token, now=None):
    """令牌是否已过期 → ``True`` / ``False`` / ``None``（**判不了就是 None**）。

    ``None`` 表示「这不是 JWT、没有 exp、或时间戳坏了」——
    调用方必须把这种情况当成「不知道」，**不许**当成没过期。
    """
    exp = jwt_exp(token)
    if exp is None:
        return None
    current = time.time() if now is None else float(now)
    return exp <= current


def find_token(headers):
    """从请求头里找出可能的令牌值（Authorization / x-auth-token / cookie）。

    只在**内存里**用一次 —— 调用方不得把返回值写进产物。
    """
    if not isinstance(headers, dict):
        return ""
    for name in ("authorization", "Authorization", "x-auth-token", "X-Auth-Token",
                 "token", "Token"):
        value = headers.get(name)
        if value:
            text = _text(value).strip()
            if text:
                return text
    cookie = headers.get("cookie") or headers.get("Cookie")
    if cookie:
        match = re.search(r"(?:token|jwt|session(?:id)?)=([^;]+)",
                          _text(cookie), re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return ""


# ── 业务数据是否为空 ──────────────────────────────────────────────────────


def _is_empty_container(value):
    """一个「结果容器」是不是空的。"""
    if value is None:
        return True
    if isinstance(value, (list, tuple)):
        return len(value) == 0
    if isinstance(value, dict):
        if not value:
            return True
        # **全 null 的字典算空** —— 这是本轮实测到的真实形态：
        # ``{"success":true,"result":{"xxx":null,"yyy":null},"errorCode":"SUC0000"}``。
        return all(item is None for item in value.values())
    return False


def _business_value(payload):
    """从 body 里取出承载业务数据的那块；取不到返回 ``None``。"""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return None
    for key in RESULT_KEYS:
        if key in payload:
            return payload[key]
    return None


def business_state(body):
    """响应体的业务数据状态。

    返回字典：

    ============== ==========================================================
    字段           含义
    ============== ==========================================================
    ``parsed``     body 是不是合法 JSON
    ``success``    业务是否成功（``True`` / ``False`` / ``None`` 判不了）
    ``hasData``    有没有真实业务数据
    ``rows``       数据行数（认得出时给，认不出给 ``None``）
    ``emptyReason`` 空的原因说明（人读）
    ============== ==========================================================

    **「HTTP 200 + 业务成功 + 数据为空」在这里是 ``hasData=False``**，
    上层据此判定「查询条件命不中」，**不是**认证问题。
    """
    payload = parse_json(body)
    if payload is None:
        return {"parsed": False, "success": None, "hasData": None,
                "rows": None, "emptyReason": u"响应体不是 JSON，判不了业务数据"}
    success = _business_success(payload)
    value = _business_value(payload)
    if value is None:
        # **没有结果容器** —— 可能是健康检查 / 布尔结果 / 纯成功响应。
        # 这时不能武断说「空」，只能说「没有可核对的数据」。
        if isinstance(payload, dict) and payload:
            scalar_only = all(not isinstance(item, (dict, list))
                              for item in payload.values())
            if scalar_only:
                return {"parsed": True, "success": success, "hasData": True,
                        "rows": None,
                        "emptyReason": u"响应体是标量结果，没有可核对的数据行"}
        return {"parsed": True, "success": success, "hasData": None,
                "rows": None,
                "emptyReason": u"响应体里没有业务结果字段，判不了有没有数据"}
    if _is_empty_container(value):
        return {"parsed": True, "success": success, "hasData": False, "rows": 0,
                "emptyReason": u"业务结果为空（HTTP 成功但没查到数据）—— "
                               u"按「查询条件命不中」处理，去数据库核对条件组合，"
                               u"不是认证问题"}
    rows = len(value) if isinstance(value, (list, tuple)) else None
    return {"parsed": True, "success": success, "hasData": True, "rows": rows,
            "emptyReason": u""}


def _business_success(payload):
    """``success`` 字段 / ``errorCode`` 推出的业务成功标志。"""
    if not isinstance(payload, dict):
        return None
    for key in _SUCCESS_KEYS:
        if key in payload:
            value = payload[key]
            if isinstance(value, bool):
                return value
            text = _text(value).strip().lower()
            if text in ("true", "false"):
                return text == "true"
            if text in ("1", "0"):
                return text == "1"
    for key in _CODE_KEYS:
        if key in payload:
            text = _text(payload[key]).strip().lower()
            if not text:
                continue
            if text in _SUCCESS_TRUE:
                return True
            return False
    return None


def has_chinese(value):
    """值里有没有中文（用于「枚举字段传了页面显示中文」这类判定）。"""
    return bool(_CJK_RE.search(_text(value)))


# ── 枚举字段传了中文显示串 ────────────────────────────────────────────────
#
# 后端常这么写：
#
#     String propType = "monthDay".equals(reqVo.getPropType()) ? "月日均" : "时点";
#
# 传中文**不报错**，静默落成另一个口径 —— 结果集换了，页面只是「没数据」，
# 很容易被误判成接口或签名问题。所以请求体里枚举类字段一律传英文枚举码。

# **枚举字段名的常见后缀** —— 与 ``hooks/save_browser_script.py`` 的静态规则同口径。
ENUM_FIELD_RE = re.compile(r"(?:type|cd|code|enum|mode|flag)$", re.IGNORECASE)


def enum_chinese_problems(payload):
    """请求体里「枚举字段传了中文字面量」→ ``[{"path", "field", "value"}]``。

    递归走 dict / list；只看**字段名**命中枚举后缀、且**值**是含中文的文本。
    非文本值（数字 / 布尔 / null）与嵌套容器不算问题 —— 嵌套容器继续往下走。

    **只在请求体上用**（``ab-cases.json`` 的 ``body``、脚本的 ``data:`` / ``json:``）——
    响应体与断言里的中文是正常的，拿这个函数去扫会满屏误报。
    """
    found = []

    def _walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                name = _text(key)
                child = u"%s.%s" % (path, name) if path else name
                if isinstance(value, (dict, list, tuple)):
                    _walk(value, child)
                elif value is None or isinstance(value, (bool, int, float)):
                    continue
                elif ENUM_FIELD_RE.search(name) and has_chinese(value):
                    found.append({"path": child, "field": name,
                                  "value": _text(value)})
        elif isinstance(node, (list, tuple)):
            for index, item in enumerate(node):
                _walk(item, u"%s[%d]" % (path, index))

    _walk(payload, u"")
    return found


# ── 401 分三类 ────────────────────────────────────────────────────────────


def unauthorized_kind(body, token=None):
    """401 的成因 → ``token-expired`` / ``signature`` / ``unauthorized``。

    判定顺序（**先看令牌本身，再看响应体**）：

    1. 请求里的令牌 ``exp`` 已过 → ``token-expired``；
    2. 响应体命中签名失败指纹 → ``signature``；
    3. 响应体命中令牌过期指纹 → ``token-expired``；
    4. 其余 → ``unauthorized``（**不猜**是哪一类）。

    **不允许把过期混判成签名错误** —— 这两类要改的地方完全不同。
    """
    if token:
        expired = jwt_expired(token)
        if expired is True:
            return "token-expired"
    text = _text(body)
    if _SIGNATURE_FAIL_RE.search(text):
        return "signature"
    if _TOKEN_EXPIRED_RE.search(text):
        return "token-expired"
    return "unauthorized"


def unauthorized_detail(kind):
    """三类 401 各自的「该改什么」—— 不要给同一个模板。"""
    if kind == "token-expired":
        return (u"令牌已过期（401 + 登录态失效）—— 重新登录/刷新令牌后再跑，"
                u"不要改签名算法、不要改前后端密钥")
    if kind == "signature":
        return (u"签名校验失败（401 + 签名不匹配）—— 核对签名算法、"
                u"参与签名的字段与密钥来源，不要当成令牌过期")
    return (u"未授权（401）—— 响应体没指出是令牌过期还是签名错误；"
            u"先看真实响应体再下结论，不要猜")


def read_text(path):
    """读文本文件（UTF-8）；读不到返回 ``""``。"""
    if not path:
        return ""
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            return handle.read()
    except Exception:
        return ""
