"""JSON encoding and append-only operation history."""

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

HISTORY_SCHEMA = "tilelang-harness/history@1"
DEFAULT_HISTORY = object()


def sanitize_json(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: sanitize_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_json(item) for item in value]
    return value


def dumps_json(value):
    return json.dumps(sanitize_json(value), allow_nan=False, ensure_ascii=False)


def resolve_history_path(history=DEFAULT_HISTORY) -> Path | None:
    if history is DEFAULT_HISTORY:
        history = os.environ.get("TILELANG_HARNESS_HISTORY", "").strip() or "history.jsonl"
    return Path(history).expanduser() if history is not None else None


def append_history(arguments, response, *, history=DEFAULT_HISTORY) -> Path | None:
    path = resolve_history_path(history)
    if path is not None:
        record = {
            "schema": HISTORY_SCHEMA,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "arguments": arguments,
            "response": response,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(dumps_json(record) + "\n")
    return path
