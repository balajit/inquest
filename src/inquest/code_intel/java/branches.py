"""Java branch-condition extraction. One file walk; decisions, not behavior.

Each decision point (``if``/``else-if``/``else``, ternary, ``switch``) yields
one fact with the exact condition text, a normalized AND-OR tree, the taken
and untaken line ranges, and a truth table over the top-level conjuncts.
Tables are capped: chains longer than four conjuncts emit the first sixteen
rows with certainty partial and truncated set, never a silent cut.

Scope notes, all deliberate:
- Only ``if_statement``, ``conditional_expression``/``ternary_expression``,
  and ``switch_statement`` nodes are visited; loops and exception handling
  keep the generic recursion of the facts pass.
- ``mutated_state`` summarizes the top-level statements of each range (calls
  by display name, assignment targets, returns). It never descends into a
  nested decision node: nested decisions get their own facts.
- A missing ``else`` has no untaken span, so the false range is the single
  fallthrough line after the statement (or the statement's own end line when
  the file ends there). That choice is recorded in the test goldens.
- ``switch`` arms are not boolean combinations, so each arm becomes one
  combo row (label match implies the arm) rather than a binary table.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from tree_sitter import Node

from inquest.code_intel.branches import BranchFact, ComboRow
from inquest.code_intel.capabilities import CapabilityDescriptor
from inquest.code_intel.grammars import LanguageName, get_parser
from inquest.code_intel.model import RevisionScope

SUPPORTS = CapabilityDescriptor(languages=("java",), kinds=("branch", "condition"))

_COMBO_CAP = 16
_MAX_CONJUNCTS_FULL = 4
_MAX_MUTATIONS = 8


def _text(data: bytes, node: Node) -> str:
    """Decode a node strictly from the raw source bytes."""
    return data[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _flat(data: bytes, node: Node) -> str:
    """Collapse whitespace so conditions stay formatting-stable."""
    return " ".join(_text(data, node).split())


def _line(node: Node) -> int:
    """One-based line."""
    return node.start_point.row + 1


def _end_line(node: Node) -> int:
    """One-based end line."""
    return node.end_point.row + 1


@dataclass
class _Norm:
    kind: str  # "atom" | "not" | "and" | "or"
    text: str = ""
    children: list[_Norm] = field(default_factory=list)


def _normalize(data: bytes, node: Node) -> _Norm:
    """Push NOT through && / || / parens (De Morgan); leaves stay literal."""
    ntype = node.type
    if ntype == "parenthesized_expression":
        named = [child for child in node.children if child.is_named]
        if len(named) == 1:
            return _normalize(data, named[0])
        return _Norm(kind="atom", text=_flat(data, node))
    if ntype == "unary_expression":
        operator = next((c for c in node.children if not c.is_named), None)
        operand = next((c for c in node.children if c.is_named), None)
        if operator is not None and _text(data, operator) == "!" and operand is not None:
            return _negate(_normalize(data, operand))
        return _Norm(kind="atom", text=_flat(data, node))
    if ntype == "binary_expression":
        named = [child for child in node.children if child.is_named]
        operator = next((c for c in node.children if not c.is_named), None)
        op = _text(data, operator) if operator is not None else ""
        if op in ("&&", "||") and len(named) == 2:
            kind = "and" if op == "&&" else "or"
            flattened: list[_Norm] = []
            for sub in (_normalize(data, named[0]), _normalize(data, named[1])):
                if sub.kind == kind:
                    flattened.extend(sub.children)
                else:
                    flattened.append(sub)
            return _Norm(kind=kind, children=flattened)
        return _Norm(kind="atom", text=_flat(data, node))
    return _Norm(kind="atom", text=_flat(data, node))


def _negate(norm: _Norm) -> _Norm:
    """De Morgan dual; double negation cancels; atoms take a NOT prefix."""
    if norm.kind == "not":
        return norm.children[0]
    if norm.kind == "and":
        return _Norm(kind="or", children=[_negate(child) for child in norm.children])
    if norm.kind == "or":
        return _Norm(kind="and", children=[_negate(child) for child in norm.children])
    return _Norm(kind="not", children=[norm])


def _render(norm: _Norm) -> str:
    """Deterministic AND-OR text. Conjunction order is first-appearance order."""
    if norm.kind == "atom":
        return norm.text
    if norm.kind == "not":
        child = norm.children[0]
        rendered = _render(child)
        inner = rendered if child.kind == "atom" else f"({rendered})"
        return f"NOT {inner}"
    joiner = " AND " if norm.kind == "and" else " OR "
    parts = []
    for child in norm.children:
        rendered = _render(child)
        parts.append(rendered if child.kind == "atom" else f"({rendered})")
    return joiner.join(parts)


def _atoms(norm: _Norm) -> list[str]:
    """Leaf atoms in first-appearance order, deduplicated."""
    seen: list[str] = []

    def visit(node: _Norm) -> None:
        if node.kind == "atom":
            if node.text not in seen:
                seen.append(node.text)
        elif node.kind == "not":
            visit(node.children[0])
        else:
            for child in node.children:
                visit(child)

    visit(norm)
    return seen


def _evaluate(norm: _Norm, values: dict[str, bool]) -> bool:
    """Evaluate the boolean skeleton under one assignment."""
    if norm.kind == "atom":
        return values[norm.text]
    if norm.kind == "not":
        return not _evaluate(norm.children[0], values)
    results = [_evaluate(child, values) for child in norm.children]
    return all(results) if norm.kind == "and" else any(results)


def _condition_node(data: bytes, node: Node) -> Node | None:
    """Unwrap a parenthesized condition to its named expression."""
    del data
    condition = node.child_by_field_name("condition")
    if condition is not None and condition.type == "parenthesized_expression":
        named = [child for child in condition.children if child.is_named]
        if len(named) == 1:
            return named[0]
    return condition


_DECISION_TYPES = frozenset(
    {
        "if_statement",
        "conditional_expression",
        "ternary_expression",
        "switch_statement",
        "switch_expression",
    }
)


def _summarize_range(data: bytes, node: Node | None) -> list[str]:
    """Top-level statement summaries; never descends into nested decisions."""
    if node is None:
        return []
    summaries: list[str] = []
    extra = 0

    def emit(text: str) -> None:
        nonlocal extra
        if len(summaries) < _MAX_MUTATIONS:
            summaries.append(text)
        else:
            extra += 1

    def visit(current: Node) -> None:
        if current.type in _DECISION_TYPES:
            return
        if current.type == "block":
            for child in current.children:
                if child.is_named:
                    visit(child)
            return
        if current.type == "return_statement":
            emit("return")
            for child in current.children:
                if child.is_named:
                    visit(child)
            return
        if current.type == "method_invocation":
            name = current.child_by_field_name("name")
            emit(f"call {_flat(data, name) if name is not None else _flat(data, current)}")
            return
        if current.type == "assignment_expression":
            target = current.child_by_field_name("left")
            label = _flat(data, target) if target is not None else "?"
            emit(f"assign {label[:40]}")
            return
        for child in current.children:
            if child.is_named:
                visit(child)

    visit(node)
    if extra:
        summaries.append(f"+{extra} more")
    return summaries


def _fact_id(path: str, norm_tree: str) -> str:
    """Stable identity: content hash of path plus normalized condition."""
    return hashlib.sha256(f"{path}\0{norm_tree}".encode()).hexdigest()[:16]


@dataclass
class _Outcome:
    facts: list[tuple[int, int, str, BranchFact]] = field(default_factory=list)


def _combo_rows(atoms: list[str], norm: _Norm) -> tuple[tuple[ComboRow, ...], bool, bool]:
    """Binary-counting truth table; partial plus truncated past the cap."""
    if len(atoms) <= _MAX_CONJUNCTS_FULL:
        rows = []
        for bits in range(2 ** len(atoms)):
            values = {
                atom: bool((bits >> (len(atoms) - 1 - i)) & 1) for i, atom in enumerate(atoms)
            }
            taken = _evaluate(norm, values)
            rows.append(
                ComboRow(
                    conjunct=" && ".join(atom if values[atom] else f"NOT {atom}" for atom in atoms),
                    value=taken,
                    outcome="true-arm" if taken else "false-arm",
                )
            )
        return tuple(rows), False, True
    rows = []
    for bits in range(_COMBO_CAP):
        values = {atom: bool((bits >> (len(atoms) - 1 - i)) & 1) for i, atom in enumerate(atoms)}
        taken = _evaluate(norm, values)
        rows.append(
            ComboRow(
                conjunct=" && ".join(atom if values[atom] else f"NOT {atom}" for atom in atoms),
                value=taken,
                outcome="true-arm" if taken else "false-arm",
            )
        )
    return tuple(rows), True, False


def _emit_binary(
    path: str,
    line: int,
    condition_text: str,
    norm: _Norm,
    true_range: tuple[int, int],
    false_range: tuple[int, int],
    data: bytes,
    true_node: Node | None,
    false_node: Node | None,
    outcome: _Outcome,
    order: int,
) -> None:
    """Build one BranchFact for a two-arm decision."""
    norm_tree = _render(norm)
    atoms = _atoms(norm)
    rows, truncated, full = _combo_rows(atoms, norm)
    outcome.facts.append(
        (
            order,
            line,
            _fact_id(path, norm_tree),
            BranchFact(
                fact_id=_fact_id(path, norm_tree),
                file=path,
                line=line,
                condition=condition_text,
                norm_tree=norm_tree,
                true_range=true_range,
                false_range=false_range,
                combo_rows=rows,
                mutated_state=tuple(
                    _summarize_range(data, true_node) + _summarize_range(data, false_node)
                ),
                certainty="observed" if full else "partial",
                truncated=truncated,
            ),
        )
    )


def _visit_if(
    path: str,
    data: bytes,
    node: Node,
    total_lines: int,
    outcome: _Outcome,
    order: int,
) -> None:
    """One fact per if_statement; else-if chains surface as nested facts."""
    condition = _condition_node(data, node)
    if condition is None:
        return
    line = _line(node)
    condition_text = _flat(data, condition)
    norm = _normalize(data, condition)
    consequence = node.child_by_field_name("consequence")
    alternative = node.child_by_field_name("alternative")
    true_range = (
        (_line(consequence), _end_line(consequence)) if consequence is not None else (line, line)
    )
    if alternative is not None:
        false_range = (_line(alternative), _end_line(alternative))
    else:
        fallthrough = _end_line(node) + 1
        fallthrough = min(fallthrough, total_lines)
        false_range = (fallthrough, fallthrough)
    _emit_binary(
        path,
        line,
        condition_text,
        norm,
        true_range,
        false_range,
        data,
        consequence,
        alternative,
        outcome,
        order,
    )


def _visit_ternary(path: str, data: bytes, node: Node, outcome: _Outcome, order: int) -> None:
    """Ternary arms are always both present."""
    condition = _condition_node(data, node)
    if condition is None:
        return
    line = _line(node)
    condition_text = _flat(data, condition)
    norm = _normalize(data, condition)
    consequence = node.child_by_field_name("consequence")
    alternative = node.child_by_field_name("alternative")
    true_range = (
        (_line(consequence), _end_line(consequence)) if consequence is not None else (line, line)
    )
    false_range = (
        (_line(alternative), _end_line(alternative)) if alternative is not None else (line, line)
    )
    _emit_binary(
        path,
        line,
        condition_text,
        norm,
        true_range,
        false_range,
        data,
        consequence,
        alternative,
        outcome,
        order,
    )


def _visit_switch(
    path: str, data: bytes, node: Node, total_lines: int, outcome: _Outcome, order: int
) -> None:
    """One fact per switch; each arm becomes one combo row (labels are not boolean)."""
    condition = _condition_node(data, node)
    if condition is None:
        return
    scrutinee = _flat(data, condition)
    line = _line(node)
    block = next(
        (child for child in node.children if child.type == "switch_block"),
        None,
    )
    arms: list[tuple[str, int, int]] = []
    if block is not None:
        for child in block.children:
            if child.type != "switch_block_statement_group":
                continue
            named = [sub for sub in child.children if sub.is_named]
            if not named or named[0].type != "switch_label":
                continue
            arms.append((_flat(data, named[0]), _line(child), _end_line(child)))
    if not arms:
        return
    norm_tree = f"SWITCH ({scrutinee}) IN {{{', '.join(label for label, _, _ in arms)}}}"
    default = next(((s, e) for label, s, e in arms if label == "default"), None)
    if default is not None:
        false_range = default
    else:
        fallthrough = min(_end_line(node) + 1, total_lines)
        false_range = (fallthrough, fallthrough)
    rows = tuple(
        ComboRow(
            conjunct=f"{scrutinee} == {label}" if label != "default" else "default",
            value=True,
            outcome=f"arm {start}-{end}",
        )
        for label, start, end in arms
    )
    outcome.facts.append(
        (
            order,
            line,
            _fact_id(path, norm_tree),
            BranchFact(
                fact_id=_fact_id(path, norm_tree),
                file=path,
                line=line,
                condition=f"switch ({scrutinee})",
                norm_tree=norm_tree,
                true_range=(_line(block), _end_line(block)) if block is not None else (line, line),
                false_range=false_range,
                combo_rows=rows,
                mutated_state=tuple(f"arm {label} {start}-{end}" for label, start, end in arms),
                certainty="observed",
                truncated=False,
            ),
        )
    )


def _walk(
    path: str, data: bytes, node: Node, total_lines: int, outcome: _Outcome, order: int
) -> None:
    """Pre-order walk; nested decisions get their own facts independently."""
    if node.type == "if_statement":
        _visit_if(path, data, node, total_lines, outcome, order)
    elif node.type in ("conditional_expression", "ternary_expression"):
        _visit_ternary(path, data, node, outcome, order)
    elif node.type in ("switch_statement", "switch_expression"):
        _visit_switch(path, data, node, total_lines, outcome, order)
    for child in node.children:
        if child.is_named:
            _walk(path, data, child, total_lines, outcome, order)


def resolve_java_branches(
    files: list[tuple[str, str]],
    scope: RevisionScope,
) -> list[BranchFact]:
    """Extract branch facts over Java files.

    Files are (path, text) in walk order; output is file order, then line
    order, then fact identity. Parse failures are the caller's problem:
    this function assumes text already passed the size guard.
    """
    del scope
    outcome = _Outcome()
    for order, (path, text) in enumerate(files):
        data = text.encode("utf-8")
        # Fresh parser per file plus a held tree: nodes borrow from it, and
        # dropping the temporary is use-after-free (intermittent segfaults).
        tree = get_parser(LanguageName.JAVA).parse(data)
        total_lines = text.count("\n") + 1
        _walk(path, data, tree.root_node, total_lines, outcome, order)
    outcome.facts.sort(key=lambda item: (item[0], item[1], item[2]))
    return [fact for _, _, _, fact in outcome.facts]


__all__ = ["SUPPORTS", "resolve_java_branches"]
