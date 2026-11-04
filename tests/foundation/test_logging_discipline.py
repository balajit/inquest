"""Logging discipline: every exception log carries its traceback.

Contract: any logger call lexically inside an except block must pass the
traceback — logger.exception() carries it implicitly, warning/error/debug
pass exc_info=True explicitly. Bare-reraise chains are included on purpose:
each record stands alone with its own function, line, and stack.
"""

from __future__ import annotations

import ast
import json
import logging as _stdlib_logging
from pathlib import Path

from inquest.foundation.logging import StructuredJsonFormatter


def _in_except_calls() -> list[tuple[str, int, str, bool]]:
    """All (file, line, level, has-traceback) logger calls inside except blocks."""
    root = Path(__file__).resolve().parents[2] / "src" / "inquest"
    found: list[tuple[str, int, str, bool]] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in str(path):
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            for child in ast.walk(node):
                if not isinstance(child, ast.Call):
                    continue
                func = child.func
                if not (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "logger"
                ):
                    continue
                if func.attr not in ("debug", "info", "warning", "error", "exception"):
                    continue
                explicit = any(k.arg == "exc_info" for k in child.keywords)
                found.append(
                    (
                        str(path.relative_to(root)),
                        child.lineno,
                        func.attr,
                        explicit or func.attr == "exception",
                    )
                )
    return found


def test_every_in_except_log_carries_traceback() -> None:
    """AST scan: no in-except logger call without the traceback attached."""
    missing = [f"{path}:{line} {level}" for path, line, level, ok in _in_except_calls() if not ok]
    assert missing == [], f"in-except logs without tracebacks: {missing}"


def test_in_except_warning_renders_stack() -> None:
    """Runtime check: an in-except warning record carries frames into JSON."""
    record = _stdlib_logging.LogRecord(
        "inquest.test", _stdlib_logging.WARNING, __file__, 1, "refused", (), None
    )
    try:
        raise KeyError("absent")
    except KeyError:
        import sys

        record.exc_info = sys.exc_info()
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert payload["exc_type"] == "KeyError"
    assert payload["exc_message"] == "'absent'"
    assert any("test_in_except_warning_renders_stack" in frame for frame in payload["exc_stack"])
