"""Shared atomic project file I/O and recoverable stage errors."""

import json
import os
import tempfile
from pathlib import Path
from typing import Any, List, Optional


class StageBlocked(RuntimeError):
    def __init__(self, reason: str, next_action: str, warnings: Optional[List[str]] = None):
        super().__init__(reason)
        self.reason = reason
        self.next_action = next_action
        self.warnings = warnings or []


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)
