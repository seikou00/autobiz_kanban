"""Durable Code Batch ownership and TASK run provenance."""

import json
from pathlib import Path


def code_dialogue_ledger(feature_dir: Path) -> Path:
    return feature_dir / ".task-runs" / "code-dialogues.json"


def read_code_dialogues(feature_dir: Path) -> dict:
    path = code_dialogue_ledger(feature_dir)
    if not path.is_file():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("invalid_code_dialogue_ledger")
    return state


def code_dialogue_threads(entry: dict) -> tuple[str, ...]:
    previous = entry.get("previousThreadIds", [])
    if not isinstance(previous, list):
        raise ValueError("invalid_code_dialogue_ownership")
    threads = (*previous, entry.get("threadId"))
    if any(not isinstance(thread, str) or not thread for thread in threads):
        raise ValueError("invalid_code_dialogue_ownership")
    return threads


def code_dialogue_run_matches(run: dict, session_id: str, batch_id: str, threads: tuple[str, ...]) -> bool:
    return (run.get("codeSessionRunId") == session_id and run.get("batchId") == batch_id
            and run.get("codeSessionThreadId") in threads)
