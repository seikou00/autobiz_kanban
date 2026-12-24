# -*- coding: utf-8 -*-
"""**按 hunk 拆分 git diff** —— 把「本次改动」与「存量改动」分开提交。

## 为什么需要

一个文件里可能**同时**有本次的改动与之前遗留的改动
（本次：``README.md`` / ``skills/autodev-test-runtime/references/runtime.md``）。
要分开提交，就得**按 hunk** 挑，不能整文件 add。

做法：``git diff`` 出补丁 → 按 hunk 拆 → 用标记串把 hunk 分成两类 →
各自写成补丁文件 → ``git apply --cached`` 只把要的那类放进暂存区。

**纯逻辑，不碰工作区文件** —— 只有 ``git apply --cached`` 会动暂存区。

用法::

    python scripts/split_diff.py <文件> --mine-marker "标记A" --mine-marker "标记B" \\
        --out-mine /tmp/mine.patch --out-rest /tmp/rest.patch
"""

import io
import os
import subprocess
import sys


def run_git(args):
    process = subprocess.Popen(args, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
    out, err = process.communicate()
    return process.returncode, out.decode("utf-8", "replace"), \
        err.decode("utf-8", "replace")


def split_hunks(patch):
    """把一个 unified diff 拆成 ``(头部, [hunk, ...])``。"""
    lines = patch.splitlines(True)
    header = []
    hunks = []
    current = None
    for line in lines:
        if line.startswith("@@"):
            if current is not None:
                hunks.append(current)
            current = [line]
            continue
        if current is None:
            header.append(line)
        else:
            current.append(line)
    if current is not None:
        hunks.append(current)
    return header, hunks


def write_patch(path, header, hunks):
    with io.open(path, "w", encoding="utf-8", newline="") as handle:
        for line in header:
            handle.write(line)
        for hunk in hunks:
            for line in hunk:
                handle.write(line)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    target = argv[1]
    markers = []
    out_mine = ""
    out_rest = ""
    index = 2
    while index < len(argv):
        token = argv[index]
        if token == "--mine-marker" and index + 1 < len(argv):
            markers.append(argv[index + 1])
            index += 2
            continue
        if token == "--out-mine" and index + 1 < len(argv):
            out_mine = argv[index + 1]
            index += 2
            continue
        if token == "--out-rest" and index + 1 < len(argv):
            out_rest = argv[index + 1]
            index += 2
            continue
        index += 1
    if not markers or not out_mine or not out_rest:
        print(__doc__)
        return 1

    code, patch, err = run_git(["git", "diff", "--", target])
    if code != 0:
        print("git diff 失败：%s" % err)
        return 1
    if not patch.strip():
        print("%s 没有改动" % target)
        return 0

    header, hunks = split_hunks(patch)
    mine = []
    rest = []
    for hunk in hunks:
        text = "".join(hunk)
        if any(marker in text for marker in markers):
            mine.append(hunk)
        else:
            rest.append(hunk)

    write_patch(out_mine, header, mine)
    write_patch(out_rest, header, rest)
    print("%s：共 %d 个 hunk → 本次 %d 个 / 存量 %d 个"
          % (target, len(hunks), len(mine), len(rest)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
