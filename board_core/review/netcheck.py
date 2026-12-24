# -*- coding: utf-8 -*-
"""**端口探测** —— 「这个端口上有没有东西在听」。

## 为什么需要它

以前插件判断「服务起没起来」只有一个办法：HTTP 探活
（``services._http_ok``）。但 HTTP 探活**认不出服务是谁起的**：

- 用户自己在终端 ``java -jar`` 起的后端 —— 插件探活照样通，
  插件却以为是自己起的；结果 **Stop 时不会停它**（不在登记里），
  用户以为"插件管的"，实际是个孤儿进程；
- 反过来，端口被**别的东西**占着时，HTTP 探活也可能"通"，
  于是 ``--wait-url`` 报 ready，其实验的是别人的服务。

**端口探测能补上这一块**：端口上有人听，但登记里没有 —— 就是
「服务不是用插件脚本起的」，这要**点名**，不能默默当就绪。

## 口径

- 只做**只读**连接尝试（TCP connect），不发送数据、不打业务接口；
- 探测失败（连接被拒 / 超时 / 主机不可达）= **端口没人听**；
- 探测本身出错（非法 URL、没权限）= **不知道**，按「没人听」处理，
  但调用方可以据此区分「确定没起」和「探不了」。

只用标准库，**要求 Python 3.7+**。
"""

import socket

from urllib.parse import urlsplit

# 探测超时（秒）—— 短一点，端口被占是立即可知的
PROBE_TIMEOUT = 1.0

# 常见默认端口 —— URL 没写端口时按协议猜
DEFAULT_PORTS = {"http": 80, "https": 443}


def split_url(url):
    """``url`` → ``(host, port)``；认不出来返回 ``(None, None)``。

    **只认 http/https** —— 别的协议（jdbc、ws…）探不了端口。
    """
    if not url:
        return (None, None)
    text = url.strip()
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
    except Exception:
        return (None, None)
    scheme = (parts.scheme or "").lower()
    if scheme not in DEFAULT_PORTS:
        return (None, None)
    host = parts.hostname or ""
    try:
        port = parts.port
    except Exception:
        port = None
    if not port:
        port = DEFAULT_PORTS[scheme]
    return (host, port)


def port_in_use(url, timeout=PROBE_TIMEOUT):
    """这个 URL 上的端口有没有东西在听。

    返回 ``True`` / ``False``；**探不了**（协议不认识、地址为空）
    也返回 ``False`` —— 调用方要区分「确定没人听」的话，
    用 ``probe(url)`` 的三态结果。
    """
    return probe(url, timeout=timeout) == "in-use"


def probe(url, timeout=PROBE_TIMEOUT):
    """端口探测 → 三态字符串。

    - ``"in-use"``  —— 端口上有人在听；
    - ``"free"``    —— 确定没人听（连接被拒 / 超时）；
    - ``"unknown"`` —— 探不了（地址/协议不对、参数坏了）。

    **超时按 "free" 归** —— 端口被占时 connect 会立即成功，
    真正超时的是「没人听但防火墙丢包」，那更该按没人听处理。
    """
    host, port = split_url(url)
    if not host or not port:
        return "unknown"
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        result = sock.connect_ex((host, int(port)))
        if result == 0:
            return "in-use"
        return "free"
    except Exception:
        return "free"
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def describe(url):
    """给人看的一句话：``"localhost:8080（有人在听）"``。"""
    host, port = split_url(url)
    if not host or not port:
        return u"%s（认不出地址）" % (url or u"")
    state = probe(url)
    if state == "in-use":
        return u"%s:%s（有人在听）" % (host, port)
    if state == "free":
        return u"%s:%s（没人听）" % (host, port)
    return u"%s:%s（探不了）" % (host, port)
