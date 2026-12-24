# -*- coding: utf-8 -*-
"""诊断：存量单测 test_session_collector_timeout 当前的实际行为。

那个测试的断言写在代码演进之前就过期了（超时次数、supported_deploy_units
来源都对不上）。这里把当前真实行为打出来，照着它修断言 —— 而不是删测试。
"""
import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if False else None
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from hooks import render_collected_session_context as session  # noqa: E402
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
        now = 0.0
        timeouts = []
        installing = Event()
        cloned = Event()

        def clone(*_args, deadline):
            nonlocal now
            now = 8
            cloned.set()
            return {"commit": "test"}

        def timeout(command, *, timeout, **kwargs):
            nonlocal now
            timeouts.append(timeout)
            if command[-1] == "install":
                installing.set()
                cloned.wait(timeout=2)
                now = 13
                return subprocess.CompletedProcess(command, 0, "", "")
            raise subprocess.TimeoutExpired(command, timeout)

        with (
            patch.object(sync_agents, "_resolve_repo", return_value=("repo", "main", "")),
            patch.object(sync_agents, "_log_environment"),
            patch.object(sync_agents, "sync_repo", side_effect=clone),
            patch.object(sync_agents, "get_agents_root", return_value=knowledge_path),
            patch.object(sync_agents, "build_sync_payload", partial(sync_agents.build_sync_payload, root)),
            patch.object(session.time, "monotonic", side_effect=lambda: now),
            patch.object(session, "_dependency_files_present", return_value=False),
            patch.object(session, "_run_with_timeout", side_effect=timeout),
            patch.object(sync_agents, "merge_supported_units_into_board_config", partial(
                sync_agents.merge_supported_units_into_board_config, config_path=config_path,
            )),
            patch.object(sync_agents, "merge_knowledge_path_into_board_config", partial(
                sync_agents.merge_knowledge_path_into_board_config, config_path=config_path,
            )),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()) as stdout,
        ):
            code = sync_agents.main(["--write-board-config"])

        result = json.loads(stdout.getvalue())
        config = json.loads(config_path.read_text(encoding="utf-8"))
        print("exit code:", code)
        print("timeouts:", timeouts)
        print("result:", json.dumps(result, ensure_ascii=False, indent=2)[:1200])
        print("config:", json.dumps(config, ensure_ascii=False, indent=2)[:800])


if __name__ == "__main__":
    main()
