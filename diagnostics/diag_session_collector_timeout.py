# -*- coding: utf-8 -*-
"""模拟仓库同步后收集超时，检查清单回退和配置写入。"""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from hooks import collect_knowledge as collector  # noqa: E402
from hooks import sync_agents  # noqa: E402


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        knowledge_path = root / "sys"
        knowledge_path.mkdir()
        manifest = {"systems": [{"systemId": "SYS",
                                 "deployUnits": [{"deployUnitId": "UNIT"}]}]}
        (knowledge_path / "agents.manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8")
        config_path = root / "board_config.json"
        platform = sync_agents._platform_key()
        config_path.write_text(json.dumps({
            "supported_deploy_units": ["OLD"],
            "inspectCommands": {platform: {"knowledge_path": "${pluginPath}/sys"}},
        }), encoding="utf-8")
        with (
            patch.object(sync_agents, "_resolve_repo", return_value=("repo", "main", "")),
            patch.object(sync_agents, "_log_environment"),
            patch.object(sync_agents, "sync_repo", return_value={"commit": "test"}),
            patch.object(sync_agents, "get_agents_root", return_value=knowledge_path),
            patch.object(sync_agents, "build_sync_payload", partial(sync_agents.build_sync_payload, root)),
            patch.object(collector, "monotonic", side_effect=[0, collector.LIST_TIMEOUT_SECONDS]),
            patch.object(collector, "scan", wraps=collector.scan) as scan,
            patch.object(sync_agents, "BOARD_CONFIG_PATH", config_path),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()) as stdout,
        ):
            code = sync_agents.main(["--write-board-config"])

        result = json.loads(stdout.getvalue())
        config = json.loads(config_path.read_text(encoding="utf-8"))
        print("exit code:", code)
        print("scan count:", scan.call_count)
        print("result:", json.dumps(result, ensure_ascii=False, indent=2)[:1200])
        print("config:", json.dumps(config, ensure_ascii=False, indent=2)[:800])


if __name__ == "__main__":
    main()
