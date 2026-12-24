# -*- coding: utf-8 -*-
"""**截图的确定性检查** —— 文件在不在、能不能解码、尺寸正不正常。

**为什么单独一个模块**：报告里要如实呈现「这张截图能不能用」，
但**插件没有视觉能力** —— 它看不出图里有没有弹窗挡住、页���是不是截了一半。
所以插件只做**确定性检查**（能靠字节判断的事）：

- **文件存在** —— 路径写得对但文件不在，不能当证据；
- **可解码** —— 文件头对得上、不是空文件、不是被截断的半个文件；
- **尺寸正常** —— 不是 1×1 那种占位图，也不是零宽零高。

**遮挡看不出来** —— 那是**宿主 agent 的声明**（产物里的 ``clear`` 字段）。
插件只负责**如实呈现声明与缺声明**，绝不替 agent 编一句「无遮挡」。

只用标准库，**要求 Python 3.7+**。
"""

import os
import struct

# 尺寸下限 —— 小于这个值基本是占位图，不是页面截图。
MIN_WIDTH = 32
MIN_HEIGHT = 32

# 尺寸上限 —— 超过这个值多半是误截了整张长图或异常文件。
MAX_WIDTH = 20000
MAX_HEIGHT = 20000


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


# ── 文件头解析 ───────────────────────────────────────────────────────────
#
# **只认常见几种格式** —— 认不出来就说「无法判定」，
# 不猜、不把未知格式当损坏。


def _png_size(head):
    """PNG —— 8 字节签名 + IHDR 里的宽高。"""
    if len(head) < 24:
        return None
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    if head[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", head[16:24])
    return int(width), int(height)


def _gif_size(head):
    """GIF —— 头 6 字节 + 逻辑屏幕宽高。"""
    if len(head) < 10:
        return None
    if head[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    width, height = struct.unpack("<HH", head[6:10])
    return int(width), int(height)


def _bmp_size(head):
    """BMP —— BITMAPINFOHEADER 里的宽高。"""
    if len(head) < 26:
        return None
    if head[:2] != b"BM":
        return None
    width, height = struct.unpack("<ii", head[18:26])
    return int(width), abs(int(height))


def _jpeg_size(head):
    """JPEG —— 逐段走，找 SOF 标记取宽高。

    **JPEG 的宽高在变长段里** —— SOI 之后是一串 ``FF xx`` 标记，
    带长度的段要跳过；SOF 段本身不带长度，读完 5 字节就是高和宽。
    """
    if len(head) < 4:
        return None
    if head[:2] != b"\xff\xd8":
        return None
    index = 2
    total = len(head)
    while index + 1 < total:
        if head[index] != 0xFF:
            index += 1
            continue
        marker = head[index + 1]
        # 填充字节 —— 连续多个 FF 跳到最后一个。
        while marker == 0xFF and index + 2 < total:
            index += 1
            marker = head[index + 1]
        # 独立标记（无长度）。
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > total:
            return None
        length = struct.unpack(">H", head[index + 2:index + 4])[0]
        if length < 2:
            return None
        # SOF0/1/2/3/5/6/7/9/10/11/13/14/15 —— 都不是 DHT(C4)/JPG(C8)/DAC(CC)
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if index + 9 > total:
                return None
            height, width = struct.unpack(">HH", head[index + 5:index + 9])
            return int(width), int(height)
        index += 2 + length
    return None


def _webp_size(head):
    """WebP —— RIFF 容器里的 VP8 / VP8L / VP8X 三种子格式。"""
    if len(head) < 30:
        return None
    if head[:4] != b"RIFF" or head[8:12] != b"WEBP":
        return None
    chunk = head[12:16]
    if chunk == b"VP8X" and len(head) >= 30:
        width = int(head[24]) | (int(head[25]) << 8) | (int(head[26]) << 16)
        height = int(head[27]) | (int(head[28]) << 8) | (int(head[29]) << 16)
        return width + 1, height + 1
    if chunk == b"VP8 " and len(head) >= 30:
        # 有损 VP8 —— 帧头之后 0x9d012a 同步码，再两字节宽高（14 位）。
        if head[23:26] != b"\x9d\x01\x2a":
            return None
        width = struct.unpack("<H", head[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", head[28:30])[0] & 0x3FFF
        return int(width), int(height)
    if chunk == b"VP8L" and len(head) >= 25:
        bits = struct.unpack("<I", head[21:25])[0]
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return int(width), int(height)
    return None


# 解析顺序 —— 先试最常见的。
_SIZE_READERS = (
    ("png", _png_size),
    ("jpeg", _jpeg_size),
    ("gif", _gif_size),
    ("webp", _webp_size),
    ("bmp", _bmp_size),
)


def read_header(path, length=4096):
    """读文件头 —— 返回 ``(字节内容, 文件大小)``；读不出来返回 ``("", 0)``。"""
    try:
        size = os.path.getsize(path)
        handle = open(path, "rb")
        try:
            head = handle.read(length)
        finally:
            handle.close()
        return head, size
    except Exception:
        return b"", 0


def probe(path):
    """探测一张图 —— 返回检查结果字典。

    返回字段：

    - ``exists``   —— 文件在不在；
    - ``decodable``—— 能不能认出格式并读出宽高；
    - ``size``     —— ``(宽, 高)``；认不出来是 ``None``；
    - ``bytes``    —— 文件大小；
    - ``problems`` —— 问题的文字说明（**空列表就是没问题**）。

    **认不出的格式不算损坏** —— 只说「无法判定尺寸」。
    """
    result = {
        "exists": False,
        "decodable": False,
        "format": "",
        "size": None,
        "bytes": 0,
        "problems": [],
    }
    path = _text(path)
    if not path:
        result["problems"].append("没有给截图路径")
        return result
    if not os.path.isfile(path):
        result["problems"].append("文件不存在")
        return result

    result["exists"] = True
    head, size = read_header(path)
    result["bytes"] = size
    if not head:
        result["problems"].append("文件是空的或读不出来")
        return result
    if size == 0:
        result["problems"].append("文件大小为 0")
        return result

    found = False
    for name, reader in _SIZE_READERS:
        try:
            size_pair = reader(head)
        except Exception:
            size_pair = None
        if size_pair:
            result["decodable"] = True
            result["format"] = name
            result["size"] = size_pair
            found = True
            break
    if not found:
        result["problems"].append("认不出图片格式，无法判定尺寸")
        return result

    width, height = result["size"]
    if width <= 0 or height <= 0:
        result["problems"].append("尺寸为 %d×%d，不是有效图片" % (width, height))
        return result
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        result["problems"].append(
            "尺寸只有 %d×%d（小于 %d×%d）—— 多半是占位图，不是页面截图"
            % (width, height, MIN_WIDTH, MIN_HEIGHT))
    if width > MAX_WIDTH or height > MAX_HEIGHT:
        result["problems"].append(
            "尺寸 %d×%d 超出正常范围" % (width, height))
    return result


def describe(result):
    """检查结果 → 一句话（给报告表格用）。"""
    result = result or {}
    problems = result.get("problems") or []
    if problems:
        return "；".join(problems)
    size = result.get("size") or ()
    if len(size) == 2:
        return "文件存在，可解码，%d×%d" % (size[0], size[1])
    return "文件存在，可解码"
