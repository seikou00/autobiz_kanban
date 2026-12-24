# -*- coding: utf-8 -*-
"""配置秘密统一解析：引用、整项密文与字符串中的内嵌密文。明文只留在内存。"""

import os
import re

from . import beecrypt

_TOKEN = re.compile(re.escape(beecrypt.ENC_PREFIX) + r"[A-Za-z0-9+/]+={0,2}")


def _decrypt(token, label):
    try:
        return beecrypt.decrypt_value(token)
    except Exception:
        raise ValueError(u"%s 解密失败" % label) from None


def resolve_text(value, label=u"秘密"):
    """还原整项密文或字符串中的密文片段；损坏的密文直接拒绝。"""
    if not isinstance(value, str):
        raise ValueError(u"%s 必须是字符串" % label)
    if beecrypt.is_encrypted(value):
        text = value.strip()
        if _TOKEN.fullmatch(text):
            return _decrypt(text, label)
        if _TOKEN.match(text):
            return _TOKEN.sub(lambda match: _decrypt(match.group(0), label), text)
        raise ValueError(u"%s 密文格式不合法" % label)
    if beecrypt.ENC_PREFIX in value:
        return _TOKEN.sub(lambda match: _decrypt(match.group(0), label), value)
    return value


def resolve_value(value):
    """递归解析 JSON 值中的秘密引用和内嵌密文，其他内容保持不变。"""
    if isinstance(value, dict):
        if set(value) in ({"env"}, {"bee"}):
            return resolve_ref(value)
        return {key: resolve_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_value(item) for item in value]
    if isinstance(value, str) and beecrypt.ENC_PREFIX in value:
        return resolve_text(value)
    return value


def resolve_ref(ref, label=u"秘密"):
    """解析 env/bee 引用；环境变量里存放的密文也继续解密。"""
    if not isinstance(ref, dict) or len(ref) != 1:
        raise ValueError(u"%s引用结构不合法" % label)
    if "env" in ref:
        name = ref["env"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError(u"%s环境变量引用不合法" % label)
        value = os.environ.get(name)
        if value is None or value == "":
            raise ValueError(u"环境变量 %s 未设置或为空" % name)
        return resolve_text(value, label)
    if "bee" in ref:
        token = ref["bee"]
        if not isinstance(token, str) or not token.startswith(beecrypt.ENC_PREFIX):
            raise ValueError(u"%s密文引用不合法" % label)
        return _decrypt(token, label)
    raise ValueError(u"%s引用类型不支持" % label)
