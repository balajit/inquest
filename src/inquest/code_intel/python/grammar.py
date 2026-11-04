"""Python grammar binding. Lang-specific loader for the generic registry."""

from __future__ import annotations

import tree_sitter_python
from tree_sitter import Language


def load_python_language() -> Language:
    """Build the Python language. Called once; get_language caches the result."""
    return Language(tree_sitter_python.language())
