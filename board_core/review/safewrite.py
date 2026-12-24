# -*- coding: utf-8 -*-
"""**安全写盘**：原子写 + 文件锁（Python 3.7+）。

**为什么不用 ``board_core.runtime.atomic_write``** —— 那个用 ``pathlib``，
这里是同一套写法的**纯标准库版**：临时文件 + 原子替换，失败不留半个文件。

**为什么要锁** —— ``hooks/refresh_report.py``（只重渲染）与
``hooks/run_review.py``（重扫并覆盖 ``review/review.json``）可能同时跑；
锁住整个读—算—写事务，避免两边交叉写出半张报告。
"""

import io
import json
import os
import time
from contextlib import contextmanager


def to_text(value):
    """转成文本（``bytes`` 按 UTF-8 解，其余走 ``str``）。"""
    if value is None:
        return u""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return str(value)


def ensure_parent(path):
    """确保父目录存在。"""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return parent


def _replace(temporary, path):
    """把临时文件换到目标位置（原子替换）。"""
    os.replace(temporary, path)


def atomic_write_text(path, text):
    """原子写文本（UTF-8，不带 BOM，行尾统一 ``\\n``）。

    写一半崩了也不会留下半个文件 —— 目标位置要么是旧内容，要么是新内容。
    """
    ensure_parent(path)
    temporary = "%s.tmp-%d-%d" % (path, os.getpid(), int(time.time() * 1000) % 100000)
    handle = io.open(temporary, "w", encoding="utf-8", newline="\n")
    try:
        handle.write(to_text(text))
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except Exception:
            pass  # 某些文件系统不支持 fsync —— 不因为它把整次写入判失败
    finally:
        handle.close()
    try:
        _replace(temporary, path)
    except Exception:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
        raise
    return path


def atomic_write_json(path, payload):
    """原子写 JSON（UTF-8、不转义中文、缩进 2）。"""
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    return atomic_write_text(path, text + u"\n")


@contextmanager
def file_lock(lock_path, timeout=5.0):
    """锁住一个文件，供一个完整的读—算—写事务使用。

    Windows 走 ``msvcrt``，POSIX 走 ``fcntl``；拿不到锁就在超时后报错
    （而不是无限等 —— 卡死比报错更糟）。
    """
    ensure_parent(lock_path)
    handle = open(lock_path, "a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.time() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, IOError):
                if time.time() >= deadline:
                    raise ValueError("另一个进程正在改这份报告，请稍后重试")
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass  # 解锁失败不该把主流程带崩
    finally:
        handle.close()
