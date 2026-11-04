"""Java grammar binding. Lang-specific loader for the generic registry."""

from __future__ import annotations

import tree_sitter_java
from tree_sitter import Language


def load_java_language() -> Language:
    """Build the Java language. Called once; get_language caches the result."""
    return Language(tree_sitter_java.language())
