#!/usr/bin/env python3
"""独立命令行入口。看板内部直接导入 hooks.collect_knowledge。"""

from collect_knowledge import cli


if __name__ == "__main__":
    cli()
