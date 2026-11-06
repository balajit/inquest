"""Java framework boundary extraction. Declared bindings only, never behavior.

Tree-sitter walk over one file: Spring config annotations (@Value,
@ConfigurationProperties, @Bean, @Qualifier), MicroProfile REST clients
(@RegisterRestClient, @ConfigProperty, JAX-RS @Path), Feign clients, Spring
MVC mappings on clients and on @RestController/@Controller server types,
Spring-WS @PayloadRoot actions, and Swagger operation annotations
(Springfox @Api/@ApiOperation, MicroProfile @Operation, springdoc @Hidden).
Every record carries its declaration span; dynamic, conditional, and runtime
semantics stay out of scope.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from tree_sitter import Node

from inquest.code_intel.capabilities import CapabilityDescriptor
from inquest.code_intel.grammars import LanguageName, get_parser

_MAPPING_ANNOTATIONS = frozenset(
    {
        "RequestMapping",
        "GetMapping",
        "PostMapping",
        "PutMapping",
        "DeleteMapping",
        "PatchMapping",
    }
)


class ConfigBinding(BaseModel):
    """One declared config binding. Key plus inline default, never resolved."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["value", "config_property", "configuration_properties", "bean", "qualifier"] = (
        Field(description="Binding flavor.")
    )
    key: str = Field(min_length=1, description="Config key, prefix, or bean name.")
    default: str | None = Field(default=None, description="Inline default, if any.")
    owner: str = Field(min_length=1, description="Qualified declaring member or type.")
    source: Literal["tree-sitter", "fallback"] = Field(
        default="tree-sitter", description="Extractor that produced this record."
    )
    line: int = Field(ge=1, description="Declaration line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class TypeDecl(BaseModel):
    """One declared type with its supertypes. Raw names; resolution is later."""

    model_config = ConfigDict(frozen=True)

    qualified: str = Field(min_length=1, description="Dotted type name.")
    source: Literal["tree-sitter", "fallback"] = Field(
        default="tree-sitter", description="Extractor that produced this record."
    )
    supertypes: tuple[str, ...] = Field(default=(), description="Extends plus implements.")
    line: int = Field(ge=1, description="Declaration line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class FieldDecl(BaseModel):
    """One field with its declared type. Initializers belong to facts."""

    model_config = ConfigDict(frozen=True)

    owner: str = Field(min_length=1, description="Qualified enclosing type.")
    name: str = Field(min_length=1, description="Field simple name.")
    type_name: str = Field(min_length=1, description="Declared type as written.")
    line: int = Field(ge=1, description="Declaration line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class JavaCallSite(BaseModel):
    """One invocation on an explicit receiver. Bare calls are facts' work."""

    model_config = ConfigDict(frozen=True)

    owner: str = Field(min_length=1, description="Qualified enclosing method.")
    receiver: str = Field(min_length=1, description="Receiver identifier or field.")
    method: str = Field(min_length=1, description="Invoked method name.")
    first_arg: str | None = Field(
        default=None, description="First argument when a plain string literal."
    )
    line: int = Field(ge=1, description="Call-site line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class RestClientDecl(BaseModel):
    """One declared or programmatic client contract. Paths are found, never invoked."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Qualified client type.")
    source: Literal["tree-sitter", "fallback"] = Field(
        default="tree-sitter", description="Extractor that produced this record."
    )
    config_key: str | None = Field(default=None, description="Endpoint config key or URL.")
    service: str | None = Field(
        default=None, description="Declared logical service id (Feign name/value)."
    )
    kind: Literal["microprofile", "bean", "feign", "rest-template", "soap"] = Field(
        description="Declaration flavor: annotation contract or programmatic call."
    )
    paths: tuple[str, ...] = Field(default=(), description="Declared paths.")
    line: int = Field(ge=1, description="Declaration line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class BeanDecl(BaseModel):
    """One @Bean factory method. Return type plus endpoint wiring, if any."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Bean name.")
    return_type: str = Field(default="", description="Declared return type as written.")
    owner: str = Field(min_length=1, description="Qualified factory method.")
    source: Literal["tree-sitter", "fallback"] = Field(
        default="tree-sitter", description="Extractor that produced this record."
    )
    line: int = Field(ge=1, description="Declaration line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class ServerMapping(BaseModel):
    """One exposed server endpoint. Controller type plus composed paths.

    Class-level @RequestMapping/@Path bases compose with each mapped method;
    every listed path becomes one entry. Templates stay as written, slash and
    placeholder normalized, so client-declared paths can meet them exactly.
    Swagger operation annotations are evidence only: path-like nicknames
    corroborate mapped paths (and supply otherwise-unresolvable constant
    mappings), labels group operations, hidden flags mark doc-hidden paths.
    Hidden never excludes: doc-hidden endpoints stay in the server surface.
    """

    model_config = ConfigDict(frozen=True)

    owner: str = Field(min_length=1, description="Qualified controller type.")
    paths: tuple[str, ...] = Field(default=(), description="Composed exposed paths.")
    http_methods: tuple[str, ...] = Field(
        default=(), description="HTTP methods, empty when undeclared."
    )
    operation_nicknames: tuple[str, ...] = Field(
        default=(), description="Path-like Swagger nicknames, composed with bases."
    )
    nickname_paths: tuple[str, ...] = Field(
        default=(),
        description="Nickname-supplied paths: mapping gave nothing, nickname did.",
    )
    operation_labels: tuple[str, ...] = Field(
        default=(), description="Swagger service/operation labels, sorted."
    )
    hidden_paths: tuple[str, ...] = Field(
        default=(), description="Doc-hidden paths; still live server surface."
    )
    source: Literal["tree-sitter", "fallback"] = Field(
        default="tree-sitter", description="Extractor that produced this record."
    )
    line: int = Field(ge=1, description="Declaration line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class SoapActionDecl(BaseModel):
    """One exposed SOAP action. @PayloadRoot on a method, no marker needed.

    The annotation exists only in Spring-WS, so the method annotation alone
    identifies the endpoint; @Endpoint on the type is corroboration, never
    a requirement. Namespace plus local part is the join identity.
    """

    model_config = ConfigDict(frozen=True)

    owner: str = Field(min_length=1, description="Qualified endpoint type.")
    namespace: str = Field(default="", description="Payload namespace, empty when absent.")
    local_part: str = Field(min_length=1, description="Payload local part.")
    source: Literal["tree-sitter", "fallback"] = Field(
        default="tree-sitter", description="Extractor that produced this record."
    )
    line: int = Field(ge=1, description="Declaration line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class JavaBoundaryResult(BaseModel):
    """Boundary declarations for one file, in walk order."""

    model_config = ConfigDict(frozen=True)

    bindings: tuple[ConfigBinding, ...] = Field(default_factory=tuple)
    clients: tuple[RestClientDecl, ...] = Field(default_factory=tuple)
    beans: tuple[BeanDecl, ...] = Field(default_factory=tuple)
    servers: tuple[ServerMapping, ...] = Field(default_factory=tuple)
    soap_actions: tuple[SoapActionDecl, ...] = Field(default_factory=tuple)
    types: tuple[TypeDecl, ...] = Field(default_factory=tuple)
    fields: tuple[FieldDecl, ...] = Field(default_factory=tuple)
    calls: tuple[JavaCallSite, ...] = Field(default_factory=tuple)


def _text(data: bytes, node: Node) -> str:
    """Decode a node strictly from the raw source bytes.

    Error-recovery subtrees can carry out-of-range offsets; those decode
    to empty instead of faulting the process.
    """
    start, end = node.start_byte, node.end_byte
    if not 0 <= start <= end <= len(data):
        return ""
    return data[start:end].decode("utf-8", errors="replace")


def _unquote(text: str) -> str:
    """Strip one pair of double quotes from a string literal."""
    stripped = text.strip()
    if len(stripped) >= 2 and stripped.startswith('"') and stripped.endswith('"'):
        return stripped[1:-1]
    return stripped


def _string_value(node: Node, data: bytes) -> str | None:
    """Decoded string literal, or None when the value is not a plain string."""
    if node.type == "string_literal":
        return _unquote(_text(data, node))
    return None


def _annotation_args(node: Node, data: bytes) -> tuple[dict[str, str], str]:
    """Named argument pairs plus the bare string argument, if any."""
    named: dict[str, str] = {}
    bare = ""
    for child in node.children:
        if child.type != "annotation_argument_list":
            continue
        for item in child.children:
            if item.type == "element_value_pair":
                key_node = item.child_by_field_name("key")
                value_node = item.child_by_field_name("value")
                if key_node is None or value_node is None:
                    continue
                value = _string_value(value_node, data)
                named[_text(data, key_node)] = (
                    value if value is not None else _text(data, value_node)
                )
            elif item.type == "string_literal" and not bare:
                bare = _unquote(_text(data, item))
            elif item.type in ("annotation_array_initializer", "element_value_array_initializer"):
                if not bare:
                    bare = _text(data, item)
    return named, bare


def _annotations(node: Node, data: bytes) -> list[tuple[str, dict[str, str], str]]:
    """(name, named args, bare string arg) for annotations on a declaration.

    Names reduce to simple form: @jakarta.ws.rs.Path and @Path name the same
    annotation under JLS rules, and matching is always on the simple name.
    """
    found: list[tuple[str, dict[str, str], str]] = []
    for child in node.children:
        if child.type != "modifiers":
            continue
        for modifier in child.children:
            if modifier.type == "marker_annotation":
                name_node = modifier.child_by_field_name("name")
                if name_node is not None:
                    name = _text(data, name_node).rsplit(".", 1)[-1]
                    found.append((name, {}, ""))
            elif modifier.type == "annotation":
                name_node = modifier.child_by_field_name("name")
                if name_node is None:
                    continue
                named, bare = _annotation_args(modifier, data)
                name = _text(data, name_node).rsplit(".", 1)[-1]
                found.append((name, named, bare))
    return found


def _mapping_path(named: dict[str, str], bare: str) -> str:
    """First declared path from mapping annotation arguments."""
    paths = _mapping_paths(named, bare)
    return paths[0] if paths else ""


_QUOTED_RE = re.compile(r'"([^"]+)"')

_JAX_RS_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"})

_REQUEST_METHOD_RE = re.compile(r"RequestMethod\.([A-Z]+)")

_CONSTANT_SEGMENT_RE = re.compile(r"[A-Z0-9_]+")


def _mapping_paths(named: dict[str, str], bare: str) -> list[str]:
    """Every declared path from mapping annotation arguments.

    value=/path= scalars, bare strings, and {"a", "b"} array initializers
    all count: Spring maps every listed path, so the extractor records each.
    """
    found: list[str] = []
    for key in ("value", "path"):
        raw = named.get(key)
        if raw:
            found.extend(_QUOTED_RE.findall(raw) or [raw])
    if bare:
        found.extend(_QUOTED_RE.findall(bare) or [bare])
    return [segment for segment in found if segment]


def _normalize_path_template(segment: str) -> str:
    """Canonical path template: leading slash, no trailing slash, {var} params.

    :var placeholders become {var} so Spring and JAX-RS spellings meet.
    Empty segments stay empty; callers drop them.
    """
    text = segment.strip()
    if not text:
        return ""
    text = re.sub(r":([A-Za-z0-9_]+)", r"{\1}", text)
    if not text.startswith("/"):
        text = "/" + text
    while len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    return text


def _compose_paths(base: str, segments: list[str]) -> list[str]:
    """Join a class-level base with method segments, normalized, deduped."""
    composed: list[str] = []
    for segment in segments:
        joined = (base.rstrip("/") + "/" + segment.lstrip("/")) if base else segment
        normalized = _normalize_path_template(joined)
        if normalized and normalized not in composed:
            composed.append(normalized)
    return composed


def _http_methods(annotation: str, named: dict[str, str]) -> tuple[str, ...]:
    """HTTP methods for one mapping annotation. Empty when undeclared."""
    if annotation in _JAX_RS_METHODS:
        return (annotation,)
    if annotation.endswith("Mapping") and annotation != "RequestMapping":
        return (annotation[: -len("Mapping")].upper(),)
    if annotation == "RequestMapping":
        methods = _REQUEST_METHOD_RE.findall(named.get("method", ""))
        if methods:
            return tuple(dict.fromkeys(methods))
    return ()


_SWAGGER_OPERATION_ANNOTATIONS = frozenset({"ApiOperation", "Operation"})

_SWAGGER_TYPE_ANNOTATIONS = frozenset({"Api", "Tag"})


def _swagger_labels(named: dict[str, str], bare: str, keys: tuple[str, ...]) -> list[str]:
    """Label strings from Swagger annotation args.

    Named scalars (value/summary/description/name) count verbatim; tags
    arrays contribute each quoted entry. Bare strings count when they are
    not arrays and not path-shaped: a bare "/ping" is a nickname spelling,
    not a label.
    """
    found: list[str] = []
    for key in keys:
        raw = named.get(key, "")
        if not raw:
            continue
        pieces = _QUOTED_RE.findall(raw)
        if pieces:
            found.extend(pieces)
        elif not raw.startswith("{"):
            found.append(raw)
    if bare and not bare.startswith(("{", "@")) and "/" not in bare:
        found.append(bare)
    return [label for label in found if label]


def _swagger_operation(
    name: str, named: dict[str, str], bare: str
) -> tuple[str | None, list[str], bool]:
    """Nickname, labels, and hidden flag from one Swagger method annotation.

    Only slash-shaped nicknames count: a bare "update" names the operation,
    while "/update" restates its path. Hidden marks doc visibility only and
    never excludes the endpoint from the server surface.
    """
    if name == "Hidden":
        return None, [], True
    nickname: str | None = None
    raw_nickname = named.get("nickname", "")
    if raw_nickname and "/" in raw_nickname:
        normalized = _normalize_path_template(raw_nickname)
        nickname = normalized or None
    labels = _swagger_labels(named, bare, ("value", "summary", "description", "name"))
    return nickname, labels, named.get("hidden") == "true"


def _split_placeholder(expression: str) -> tuple[str, str | None]:
    """Split ${key} or ${key:default} into key plus optional default."""
    key, separator, default = expression.partition(":")
    if not separator or not default:
        return key, None
    return key, default


def extract_java_boundary(path: str, text: str) -> JavaBoundaryResult:
    """Extract framework boundary declarations from one Java file."""
    data = text.encode("utf-8")
    # Hold the tree for the whole walk: nodes borrow from it, and dropping
    # the temporary is use-after-free (intermittent native segfaults).
    tree = get_parser(LanguageName.JAVA).parse(data)
    root = tree.root_node
    package = ""
    for child in root.children:
        if child.type == "package_declaration":
            for sub in child.children:
                if sub.type in ("scoped_identifier", "identifier"):
                    package = _text(data, sub)
    bindings: list[ConfigBinding] = []
    clients: list[RestClientDecl] = []
    beans: list[BeanDecl] = []
    servers: list[ServerMapping] = []
    soap_actions: list[SoapActionDecl] = []
    types: list[TypeDecl] = []
    fields: list[FieldDecl] = []
    calls: list[JavaCallSite] = []
    stack: list[str] = []

    def _prefix() -> str:
        parts = [package] if package else []
        parts.extend(stack)
        return ".".join(part for part in parts if part)

    def _visit(node: Node, owner: str = "") -> None:
        if node.type in (
            "class_declaration",
            "interface_declaration",
            "enum_declaration",
            "record_declaration",
            "annotation_type_declaration",
        ):
            name_node = node.child_by_field_name("name")
            if name_node is None:
                for child in node.children:
                    _visit(child, owner)
                return
            name = _text(data, name_node)
            qualified = f"{_prefix()}.{name}" if _prefix() else name
            if not node.has_error:
                _record_type(node, qualified)
            stack.append(name)
            for child in node.children:
                _visit(child, "")
            stack.pop()
            return
        if node.type in ("method_declaration", "constructor_declaration"):
            name_node = node.child_by_field_name("name")
            if name_node is None:
                for child in node.children:
                    _visit(child, owner)
                return
            qualified = (
                f"{_prefix()}#{_text(data, name_node)}" if _prefix() else _text(data, name_node)
            )
            if not node.has_error:
                _record_member(node, qualified, is_method=True)
                owner = qualified
            for child in node.children:
                _visit(child, owner)
            return
        if node.type == "field_declaration":
            for child in node.children:
                if child.type != "variable_declarator":
                    continue
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    continue
                qualified = (
                    f"{_prefix()}#{_text(data, name_node)}" if _prefix() else _text(data, name_node)
                )
                if not node.has_error and not child.has_error:
                    _record_member(node, qualified, is_method=False)
                    _record_field(node, qualified)
            for child in node.children:
                _visit(child, owner)
            return
        if node.type == "method_invocation" and owner:
            _record_call(node, owner)
        for child in node.children:
            _visit(child, owner)

    def _supertypes(node: Node) -> list[str]:
        """Raw extends plus implements type names, in source order."""
        found: list[str] = []
        for child in node.children:
            if child.type == "superclass":
                for sub in child.children:
                    if sub.type not in ("extends",):
                        text = _text(data, sub).strip()
                        if text:
                            found.append(text)
            elif child.type == "super_interfaces":
                for sub in child.children:
                    if sub.type == "type_list":
                        for item in sub.children:
                            if item.type not in (",",):
                                text = _text(data, item).strip()
                                if text:
                                    found.append(text)
        return found

    def _field_type(node: Node) -> str:
        """Declared type text: first non-modifier, non-declarator child."""
        for child in node.children:
            if child.type in ("modifiers", "variable_declarator", ";"):
                continue
            return _text(data, child).strip()
        return ""

    def _record_field(node: Node, qualified: str) -> None:
        """Record one field's declared type under its enclosing type."""
        type_name = _field_type(node)
        if not type_name:
            return
        owner, _, _ = qualified.rpartition("#")
        fields.append(
            FieldDecl(
                owner=owner,
                name=qualified.rpartition("#")[2],
                type_name=type_name,
                line=node.start_point.row + 1,
                path=path,
            )
        )

    def _record_call(node: Node, owner: str) -> None:
        """Record one explicit-receiver invocation. Bare calls stay with facts."""
        children = node.children
        if len(children) < 3:
            return
        receiver_node, dot, name_node = children[0], children[1], children[2]
        if dot.type != "." or name_node.type != "identifier":
            return
        if receiver_node.type == "identifier":
            receiver = _text(data, receiver_node)
        elif receiver_node.type == "field_access":
            parts = receiver_node.children
            if (
                len(parts) != 3
                or parts[0].type != "this"
                or parts[1].type != "."
                or parts[2].type != "identifier"
            ):
                return
            receiver = _text(data, parts[2])
        else:
            return
        first_arg: str | None = None
        for child in node.children:
            if child.type != "argument_list":
                continue
            for argument in child.children:
                if argument.type == "string_literal":
                    first_arg = _unquote(_text(data, argument))
                    break
            break
        calls.append(
            JavaCallSite(
                owner=owner,
                receiver=receiver,
                method=_text(data, name_node),
                first_arg=first_arg,
                line=node.start_point.row + 1,
                path=path,
            )
        )

    def _record_type(node: Node, qualified: str) -> None:
        line = node.start_point.row + 1
        types.append(
            TypeDecl(
                qualified=qualified,
                supertypes=tuple(_supertypes(node)),
                line=line,
                path=path,
            )
        )
        pending_client: RestClientDecl | None = None
        paths: list[str] = []
        is_controller = False
        class_bases: list[str] = []
        class_methods: list[str] = []
        type_labels: list[str] = []
        for name, named, bare in _annotations(node, data):
            if name in ("RestController", "Controller"):
                is_controller = True
                continue
            if name in _SWAGGER_TYPE_ANNOTATIONS:
                for label in _swagger_labels(named, bare, ("value", "tags", "name", "description")):
                    if label not in type_labels:
                        type_labels.append(label)
                continue
            if name in _MAPPING_ANNOTATIONS or name == "Path":
                if name == "Path":
                    # JAX-RS resources are plain @Path types: the class-level
                    # path itself marks a server, no stereotype needed.
                    is_controller = True
                for segment in _mapping_paths(named, bare):
                    normalized = _normalize_path_template(segment)
                    if normalized and normalized not in class_bases:
                        class_bases.append(normalized)
                if name == "RequestMapping":
                    for method in _http_methods(name, named):
                        if method not in class_methods:
                            class_methods.append(method)
                continue
            if name == "RegisterRestClient":
                pending_client = RestClientDecl(
                    name=qualified,
                    config_key=named.get("configKey"),
                    kind="microprofile",
                    line=line,
                    path=path,
                )
            elif name == "FeignClient":
                pending_client = RestClientDecl(
                    name=qualified,
                    config_key=named.get("url"),
                    service=named.get("name") or named.get("value") or bare or None,
                    kind="feign",
                    line=line,
                    path=path,
                )
            elif name == "ConfigurationProperties":
                prefix = named.get("prefix") or named.get("value") or bare
                if prefix:
                    bindings.append(
                        ConfigBinding(
                            kind="configuration_properties",
                            key=prefix,
                            owner=qualified,
                            line=line,
                            path=path,
                        )
                    )
        if pending_client is not None:
            for child in node.children:
                if child.type not in ("class_body", "interface_body"):
                    continue
                for member in child.children:
                    if member.type != "method_declaration":
                        continue
                    client_segments: list[str] = []
                    for annotation_name, named, bare in _annotations(member, data):
                        if annotation_name in _MAPPING_ANNOTATIONS or annotation_name == "Path":
                            for segment in _mapping_paths(named, bare):
                                normalized = _normalize_path_template(segment)
                                if normalized and normalized not in client_segments:
                                    client_segments.append(normalized)
                    if not client_segments:
                        continue
                    for method_base in class_bases or [""]:
                        for composed in _compose_paths(method_base, client_segments):
                            if composed and composed not in paths:
                                paths.append(composed)
            clients.append(pending_client.model_copy(update={"paths": tuple(paths)}))
        if is_controller and pending_client is None:
            server_paths: list[str] = []
            server_methods: list[str] = []
            op_nicknames: list[str] = []
            nickname_supplied: list[str] = []
            op_labels: list[str] = list(type_labels)
            hidden_paths: list[str] = []
            # A @RegisterRestClient/@FeignClient type is a client contract,
            # never an exposed server, even when it carries @Path methods.
            for child in node.children:
                if child.type not in ("class_body", "interface_body"):
                    continue
                for member in child.children:
                    if member.type != "method_declaration":
                        continue
                    member_segments: list[str] = []
                    member_methods: list[str] = []
                    member_has_marker = False
                    member_nickname: str | None = None
                    member_labels: list[str] = []
                    member_hidden = False
                    for annotation_name, named, bare in _annotations(member, data):
                        if annotation_name in _SWAGGER_OPERATION_ANNOTATIONS or annotation_name in (
                            "Hidden",
                            "Tag",
                        ):
                            nickname, labels, hidden = _swagger_operation(
                                annotation_name, named, bare
                            )
                            if nickname is not None and member_nickname is None:
                                member_nickname = nickname
                            for label in labels:
                                if label not in member_labels:
                                    member_labels.append(label)
                            member_hidden = member_hidden or hidden
                            continue
                        is_marker = (
                            annotation_name in _MAPPING_ANNOTATIONS
                            or annotation_name == "Path"
                            or annotation_name in _JAX_RS_METHODS
                        )
                        if not is_marker:
                            continue
                        member_has_marker = True
                        for segment in _mapping_paths(named, bare):
                            normalized = _normalize_path_template(segment)
                            if normalized and normalized not in member_segments:
                                member_segments.append(normalized)
                        for method in _http_methods(annotation_name, named) or class_methods:
                            if method not in member_methods:
                                member_methods.append(method)
                    if not member_has_marker:
                        continue
                    method_paths: list[str] = []
                    # A segment is literal unless it is constant-shaped
                    # (UPPER_SNAKE, the Java constant convention): the tree
                    # keeps constant names as segments, so slash-prefixing
                    # cannot tell them apart. When nothing literal is mapped,
                    # a path-like nickname supplies the path instead.
                    member_has_literal = any(
                        not _CONSTANT_SEGMENT_RE.fullmatch(segment.lstrip("/"))
                        for segment in member_segments
                    )
                    for method_base in class_bases or [""]:
                        for composed in _compose_paths(method_base, member_segments or [""]):
                            if composed not in server_paths:
                                server_paths.append(composed)
                            if composed not in method_paths:
                                method_paths.append(composed)
                        if member_nickname is not None:
                            # A path-like nickname restates the mapped path;
                            # when no mapping segment is literal (a bare word
                            # or an unresolvable constant) the nickname
                            # supplies the path instead. Additive only: mapped
                            # paths are never replaced.
                            for composed in _compose_paths(method_base, [member_nickname]):
                                if composed not in op_nicknames:
                                    op_nicknames.append(composed)
                                if not member_has_literal:
                                    if composed not in server_paths:
                                        server_paths.append(composed)
                                    if composed not in method_paths:
                                        method_paths.append(composed)
                                    if composed not in nickname_supplied:
                                        nickname_supplied.append(composed)
                    for method in member_methods:
                        if method not in server_methods:
                            server_methods.append(method)
                    for label in member_labels:
                        if label not in op_labels:
                            op_labels.append(label)
                    if member_hidden:
                        for composed in method_paths:
                            if composed not in hidden_paths:
                                hidden_paths.append(composed)
            if server_paths:
                servers.append(
                    ServerMapping(
                        owner=qualified,
                        paths=tuple(server_paths),
                        http_methods=tuple(server_methods),
                        operation_nicknames=tuple(sorted(op_nicknames)),
                        nickname_paths=tuple(sorted(nickname_supplied)),
                        operation_labels=tuple(sorted(op_labels)),
                        hidden_paths=tuple(sorted(hidden_paths)),
                        line=line,
                        path=path,
                    )
                )
        for child in node.children:
            if child.type not in ("class_body", "interface_body"):
                continue
            for member in child.children:
                if member.type != "method_declaration":
                    continue
                for annotation_name, named, _ in _annotations(member, data):
                    if annotation_name != "PayloadRoot":
                        continue
                    local_part = named.get("localPart", "")
                    if local_part:
                        soap_actions.append(
                            SoapActionDecl(
                                owner=qualified,
                                namespace=named.get("namespace", ""),
                                local_part=local_part,
                                line=member.start_point.row + 1,
                                path=path,
                            )
                        )

    def _return_type(node: Node) -> str:
        """Declared return type text: first type-shaped child of a method."""
        for child in node.children:
            if child.type in ("modifiers", "formal_parameters", "block", "throws", ";"):
                continue
            if child.type == "identifier":
                continue
            if child.type == "@":
                continue
            return _text(data, child).strip()
        return ""

    def _record_param_bindings(node: Node, qualified: str) -> None:
        """@Value and @Qualifier bindings on a method's parameters."""
        for child in node.children:
            if child.type != "formal_parameters":
                continue
            for param in child.children:
                if param.type != "formal_parameter":
                    continue
                for name, named, bare in _annotations(param, data):
                    line = param.start_point.row + 1
                    if name == "Value" and bare.startswith("${") and bare.endswith("}"):
                        key, default = _split_placeholder(bare[2:-1])
                        if key:
                            bindings.append(
                                ConfigBinding(
                                    kind="value",
                                    key=key,
                                    default=default,
                                    owner=qualified,
                                    line=line,
                                    path=path,
                                )
                            )
                    elif name == "Qualifier" and (named.get("value") or bare):
                        bindings.append(
                            ConfigBinding(
                                kind="qualifier",
                                key=named.get("value") or bare,
                                owner=qualified,
                                line=line,
                                path=path,
                            )
                        )
                    elif name == "ConfigProperty" and named.get("name"):
                        bindings.append(
                            ConfigBinding(
                                kind="config_property",
                                key=named["name"],
                                default=named.get("defaultValue"),
                                owner=qualified,
                                line=line,
                                path=path,
                            )
                        )

    def _record_member(node: Node, qualified: str, is_method: bool) -> None:
        line = node.start_point.row + 1
        for name, named, bare in _annotations(node, data):
            if name == "Value" and bare.startswith("${") and bare.endswith("}"):
                key, default = _split_placeholder(bare[2:-1])
                if key:
                    bindings.append(
                        ConfigBinding(
                            kind="value",
                            key=key,
                            default=default,
                            owner=qualified,
                            line=line,
                            path=path,
                        )
                    )
            elif name == "ConfigProperty":
                key = named.get("name", "")
                if key:
                    bindings.append(
                        ConfigBinding(
                            kind="config_property",
                            key=key,
                            default=named.get("defaultValue"),
                            owner=qualified,
                            line=line,
                            path=path,
                        )
                    )
            elif name == "Qualifier" and (named.get("value") or bare):
                bindings.append(
                    ConfigBinding(
                        kind="qualifier",
                        key=named.get("value") or bare,
                        owner=qualified,
                        line=line,
                        path=path,
                    )
                )
            elif name == "Bean" and is_method:
                bean = (
                    named.get("name") or named.get("value") or bare or qualified.rsplit("#", 1)[-1]
                )
                if bean:
                    beans.append(
                        BeanDecl(
                            name=bean,
                            return_type=_return_type(node),
                            owner=qualified,
                            line=line,
                            path=path,
                        )
                    )
            elif name in _MAPPING_ANNOTATIONS or name == "Path":
                continue
        if is_method:
            _record_param_bindings(node, qualified)

    _visit(root)

    return JavaBoundaryResult(
        bindings=tuple(bindings),
        clients=tuple(clients),
        beans=tuple(beans),
        servers=tuple(servers),
        soap_actions=tuple(soap_actions),
        types=tuple(types),
        fields=tuple(fields),
        calls=tuple(calls),
    )


_VALUE_RE = re.compile(r'@Value\(\s*"\$\{([^}:]+)(?::([^}]*))?\}"')
_CONFIG_PROPERTY_RE = re.compile(
    r"@ConfigProperty\(\s*name\s*=\s*\"([^\"]+)\""
    r"(?:[^)]*defaultValue\s*=\s*\"([^\"]*)\")?"
)
_CONFIG_PROPERTIES_RE = re.compile(
    r"@ConfigurationProperties\(\s*(?:prefix\s*=\s*|value\s*=\s*)?\"([^\"]+)\""
)
_BEAN_RE = re.compile(r"@Bean(?:\(\s*(?:name|value)\s*=\s*\"([^\"]+)\"\s*\))?")
_REGISTER_REST_RE = re.compile(r"@RegisterRestClient\(\s*configKey\s*=\s*\"([^\"]+)\"")
_FEIGN_RE = re.compile(
    r"@FeignClient\(\s*(?:name|value)\s*=\s*\"([^\"]+)\""
    r"(?:[^)]*url\s*=\s*\"([^\"]*)\")?"
)
_QUALIFIER_RE = re.compile(r"@Qualifier\(\s*(?:value\s*=\s*)?\"([^\"]+)\"\s*\)")
_PATH_RE = re.compile(r"@(?:[\w.]+\.)?Path\(\s*\"([^\"]+)\"\s*\)")
_SPRING_MAPPING_RE = re.compile(
    r"@(?:[\w.]+\.)?(?:Get|Post|Put|Delete|Patch)Mapping"
    r"\(\s*(?:value|path)?\s*=?\s*\"([^\"]+)\""
)
_CONTROLLER_FB_RE = re.compile(r"@(?:[\w.]+\.)?(?:RestController|Controller)\b")
_MAPPING_NAME_FB_RE = re.compile(
    r"@(?:[\w.]+\.)?((?:Get|Post|Put|Delete|Patch)?Mapping|RequestMapping|Path)\b"
)
_JAX_RS_MARKER_FB_RE = re.compile(r"@(?:[\w.]+\.)?(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\b")
_FB_SEGMENT_RES = (
    re.compile(r"(?:value|path)\s*=\s*(?:\{\s*)?\"([^\"]+)\""),
    re.compile(r"\(\s*\"([^\"]+)\""),
)


def _fallback_mapping_segments(line: str) -> list[str]:
    """Quoted path segments on a mapping-annotation line, in order.

    Only value=/path=/bare-first-arg positions count, so produces= or
    consumes= media types never become paths.
    """
    if not _MAPPING_NAME_FB_RE.search(line):
        return []
    found: list[str] = []
    for matcher in _FB_SEGMENT_RES:
        for match in matcher.finditer(line):
            if match.group(1) not in found:
                found.append(match.group(1))
    return found


_PAYLOAD_ROOT_FB_RES = (
    re.compile(r"namespace\s*=\s*\"([^\"]+)\"[^)]*localPart\s*=\s*\"([^\"]+)\""),
    re.compile(r"localPart\s*=\s*\"([^\"]+)\"[^)]*namespace\s*=\s*\"([^\"]+)\""),
)


_SWAGGER_OP_FB_RE = re.compile(r"@(?:[\w.]+\.)?(?:ApiOperation|Operation)\s*\(([^)]*)\)")
_SWAGGER_TYPE_FB_RE = re.compile(r"@(?:[\w.]+\.)?(?:Api|Tag)\s*\(([^)]*)\)")
_SWAGGER_HIDDEN_FB_RE = re.compile(r"@(?:[\w.]+\.)?Hidden\b")
_SWAGGER_NAMED_STR_FB_RE = re.compile(r"(\w+)\s*=\s*\"([^\"]*)\"")
_SWAGGER_HIDDEN_ARG_FB_RE = re.compile(r"hidden\s*=\s*true\b")
_SWAGGER_TAGS_FB_RE = re.compile(r"tags\s*=\s*\{([^}]*)\}")


def _fallback_swagger_op(line: str) -> dict[str, object] | None:
    """Nickname, labels, and hidden flag from one Swagger method line.

    Line-oriented like the rest of the fallback: multi-line annotations
    are missed here and left to the tree extractor. Only slash-shaped
    nicknames count, mirroring the tree extractor.
    """
    hidden_marker = _SWAGGER_HIDDEN_FB_RE.search(line) is not None
    match = _SWAGGER_OP_FB_RE.search(line)
    if match is None:
        if hidden_marker:
            return {"nickname": None, "labels": [], "hidden": True}
        return None
    args = match.group(1)
    named = dict(_SWAGGER_NAMED_STR_FB_RE.findall(args))
    nickname: str | None = None
    raw_nickname = named.get("nickname", "")
    if raw_nickname and "/" in raw_nickname:
        normalized = _normalize_path_template(raw_nickname)
        nickname = normalized or None
    labels: list[str] = []
    for key in ("value", "summary", "description", "name"):
        raw = named.get(key, "")
        if raw:
            labels.append(raw)
    hidden = hidden_marker or _SWAGGER_HIDDEN_ARG_FB_RE.search(args) is not None
    return {"nickname": nickname, "labels": labels, "hidden": hidden}


def _fallback_swagger_type_labels(line: str) -> list[str]:
    """Label strings from one @Api/@Tag line: value, tags, name, description."""
    match = _SWAGGER_TYPE_FB_RE.search(line)
    if match is None:
        return []
    args = match.group(1)
    named = dict(_SWAGGER_NAMED_STR_FB_RE.findall(args))
    found: list[str] = []
    for key in ("value", "name", "description"):
        raw = named.get(key, "")
        if raw:
            found.append(raw)
    tags_match = _SWAGGER_TAGS_FB_RE.search(args)
    if tags_match is not None:
        found.extend(_QUOTED_RE.findall(tags_match.group(1)))
    return [label for label in found if label]


def _fallback_soap_action(line: str) -> tuple[str, str] | None:
    """(namespace, localPart) from a @PayloadRoot line in either arg order."""
    if "PayloadRoot" not in line:
        return None
    for matcher in _PAYLOAD_ROOT_FB_RES:
        match = matcher.search(line)
        if match:
            groups = match.groups()
            if matcher.pattern.startswith("namespace"):
                return groups[0], groups[1]
            return groups[1], groups[0]
    return None


_PACKAGE_FB_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;")
_TYPE_FB_RE = re.compile(
    r"^\s*(?:public|private|protected)?\s*(?:abstract\s+|final\s+)?"
    r"(?:class|interface|enum|record)\s+(\w+)"
    r"(?:\s+extends\s+([\w.,\s]+?))?"
    r"(?:\s+implements\s+([\w.,\s]+?))?\s*(?:\{|$)"
)
_METHOD_FB_RE = re.compile(
    r"^\s*(?:public|private|protected)?\s*(?:static\s+)?"
    r"[\w<>\[\].,\s\?]+\s+(\w+)\s*\([^;{}]*\)"
    r"(?:\s+throws\s+[\w.,\s]+)?\s*\{?\s*$"
)
_METHOD_START_FB_RE = re.compile(
    r"^\s*(?:public|private|protected)?\s*(?:static\s+)?"
    r"[\w<>\[\].,\s\?]+\s+(\w+)\s*\([^;{}]*$"
)


def _split_supertypes(text: str | None) -> list[str]:
    """Split an extends/implements clause into raw type names."""
    if not text:
        return []
    return [
        part.strip().split("<")[0].split(".")[-1].strip(" ?")
        for part in text.split(",")
        if part.strip()
    ]


def _fallback_annotations(line: str) -> list[tuple[str, dict[str, str], str]]:
    """Annotation name plus named/bare args from one source line."""
    found: list[tuple[str, dict[str, str], str]] = []
    match = _REGISTER_REST_RE.search(line)
    if match:
        found.append(("RegisterRestClient", {"configKey": match.group(1)}, ""))
    match = _FEIGN_RE.search(line)
    if match:
        named = {"name": match.group(1)}
        if match.group(2):
            named["url"] = match.group(2)
        found.append(("FeignClient", named, ""))
    match = _CONFIG_PROPERTIES_RE.search(line)
    if match:
        found.append(("ConfigurationProperties", {"prefix": match.group(1)}, ""))
    match = _CONFIG_PROPERTY_RE.search(line)
    if match:
        named = {"name": match.group(1)}
        if match.group(2) is not None:
            named["defaultValue"] = match.group(2)
        found.append(("ConfigProperty", named, ""))
    for match in _VALUE_RE.finditer(line):
        found.append(("Value", {"key": match.group(1), "default": match.group(2) or ""}, ""))
    for match in _QUALIFIER_RE.finditer(line):
        found.append(("Qualifier", {"value": match.group(1)}, ""))
    match = _BEAN_RE.search(line)
    if match:
        found.append(("Bean", {"name": match.group(1) or ""}, ""))
    return found


def extract_java_boundary_fallback(path: str, text: str) -> JavaBoundaryResult:
    """Regex fallback when tree-sitter fails. Bindings, clients, servers, soap, types.

    Line-oriented and deliberately narrow: no field types, no call sites,
    owners tracked by package plus the nearest type and method headers.
    Server paths compose class-level bases (mapping lines before the first
    method header) with method-level segments after it; marker-only method
    lines without paths are skipped. Every record carries source="fallback"
    so consumers can weight it.
    """
    bindings: list[ConfigBinding] = []
    clients: list[RestClientDecl] = []
    beans: list[BeanDecl] = []
    servers: list[ServerMapping] = []
    soap_actions: list[SoapActionDecl] = []
    types: list[TypeDecl] = []
    package = ""
    current_type = ""
    current_method = ""
    current_qualified = ""
    pending_client: dict[str, object] | None = None
    pending_paths: list[str] = []
    pending_server: dict[str, object] | None = None
    server_base: list[str] = []
    server_paths: list[str] = []
    server_methods: list[str] = []
    server_class_methods: list[str] = []
    pending_base: list[str] = []
    pending_class_methods: list[str] = []
    pending_op: dict[str, object] | None = None
    pending_type_labels: list[str] = []
    server_type_labels: list[str] = []
    server_op_nicknames: list[str] = []
    server_nickname_supplied: list[str] = []
    server_op_labels: list[str] = []
    server_hidden_paths: list[str] = []
    method_open_paths: list[str] = []
    method_had_segments = False
    method_hidden = False
    saw_method = False
    saw_controller_marker = False
    saw_path_marker = False
    last_line = 0

    def owner() -> str:
        base = f"{package}.{current_type}" if package else current_type
        if not base:
            base = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        return f"{base}#{current_method}" if current_method else base

    def flush_client(line_no: int) -> None:
        nonlocal pending_client, pending_paths
        if pending_client is not None:
            clients.append(
                RestClientDecl(
                    name=str(pending_client["name"]),
                    config_key=pending_client.get("config_key"),  # type: ignore[arg-type]
                    service=pending_client.get("service"),  # type: ignore[arg-type]
                    kind=pending_client["kind"],  # type: ignore[arg-type]
                    paths=tuple(pending_paths),
                    line=line_no,
                    path=path,
                    source="fallback",
                )
            )
        pending_client = None
        pending_paths = []

    def flush_server() -> None:
        nonlocal pending_server, saw_method
        nonlocal pending_op, pending_type_labels
        if pending_server is not None and server_paths:
            servers.append(
                ServerMapping(
                    owner=str(pending_server["owner"]),
                    paths=tuple(server_paths),
                    http_methods=tuple(server_methods),
                    operation_nicknames=tuple(sorted(server_op_nicknames)),
                    nickname_paths=tuple(sorted(server_nickname_supplied)),
                    operation_labels=tuple(sorted(server_op_labels)),
                    hidden_paths=tuple(sorted(server_hidden_paths)),
                    line=pending_server["line"],  # type: ignore[arg-type]
                    path=path,
                    source="fallback",
                )
            )
        pending_server = None
        saw_method = False
        pending_op = None
        server_type_labels.clear()
        server_op_nicknames.clear()
        server_nickname_supplied.clear()
        server_op_labels.clear()
        server_hidden_paths.clear()
        method_open_paths.clear()
        server_base.clear()
        server_paths.clear()
        server_methods.clear()
        server_class_methods.clear()

    def consume_pending_op(had_segments: bool, open_paths: list[str]) -> None:
        """Fold one Swagger method annotation into the server under construction.

        A path-like nickname restates mapped paths; when no mapping segment
        was ever seen it supplies the path instead, composed with the class
        base like any mapping segment. Labels accumulate at server level;
        hidden marks the method's paths without excluding them.
        """
        nonlocal pending_op, method_hidden
        if pending_op is None:
            return
        nickname = pending_op.get("nickname")
        if isinstance(nickname, str) and nickname:
            if had_segments:
                for base in server_base or [""]:
                    for composed in _compose_paths(base, [nickname]):
                        if composed not in server_op_nicknames:
                            server_op_nicknames.append(composed)
            else:
                for base in server_base or [""]:
                    for composed in _compose_paths(base, [nickname]):
                        if composed not in server_op_nicknames:
                            server_op_nicknames.append(composed)
                        if composed not in server_paths:
                            server_paths.append(composed)
                        if composed not in open_paths:
                            open_paths.append(composed)
                        if composed not in server_nickname_supplied:
                            server_nickname_supplied.append(composed)
        labels = pending_op.get("labels")
        if isinstance(labels, list):
            for label in labels:
                if isinstance(label, str) and label and label not in server_op_labels:
                    server_op_labels.append(label)
        method_hidden = method_hidden or bool(pending_op.get("hidden"))
        pending_op = None

    def apply_method_hidden() -> None:
        """Mark the current method's paths hidden when its Swagger said so."""
        if method_hidden:
            for composed in method_open_paths:
                if composed not in server_hidden_paths:
                    server_hidden_paths.append(composed)

    for lineno, raw in enumerate(str(text or "").splitlines(), start=1):
        line = raw.strip()
        last_line = lineno
        package_match = _PACKAGE_FB_RE.match(raw)
        if package_match:
            package = package_match.group(1)
            continue
        type_match = _TYPE_FB_RE.match(raw)
        if type_match:
            current_type = type_match.group(1)
            current_method = ""
            supers = _split_supertypes(type_match.group(2)) + _split_supertypes(type_match.group(3))
            qualified = f"{package}.{current_type}" if package else current_type
            current_qualified = qualified
            flush_server()
            if saw_controller_marker or saw_path_marker:
                pending_server = {"owner": qualified, "line": lineno}
                server_base.extend(pending_base)
                server_class_methods.extend(pending_class_methods)
                for type_label in pending_type_labels:
                    if type_label not in server_op_labels:
                        server_op_labels.append(type_label)
            pending_type_labels.clear()
            pending_op = None
            method_open_paths.clear()
            method_had_segments = False
            method_hidden = False
            saw_controller_marker = False
            saw_path_marker = False
            pending_base.clear()
            pending_class_methods.clear()
            pending_line = pending_client.get("line") if pending_client is not None else None
            if (
                pending_client is not None
                and not pending_paths
                and isinstance(pending_line, int)
                and lineno - pending_line <= 2
            ):
                pending_client["name"] = qualified
                pending_client["line"] = lineno
            else:
                flush_client(lineno)
            types.append(
                TypeDecl(
                    qualified=qualified,
                    supertypes=tuple(supers),
                    line=lineno,
                    path=path,
                    source="fallback",
                )
            )
            continue
        method_match = _METHOD_FB_RE.match(raw) or _METHOD_START_FB_RE.match(raw)
        if method_match and not raw.strip().startswith(
            ("if ", "for ", "while ", "switch ", "catch ", "new ", "return ", "throw ")
        ):
            if pending_op is not None:
                if method_open_paths:
                    consume_pending_op(method_had_segments, method_open_paths)
                else:
                    pending_op = None
            apply_method_hidden()
            method_open_paths.clear()
            method_had_segments = False
            method_hidden = False
            current_method = method_match.group(1)
            saw_method = True
        if _CONTROLLER_FB_RE.search(line):
            saw_controller_marker = True
        mapping_match = _MAPPING_NAME_FB_RE.search(line)
        marker_match = _JAX_RS_MARKER_FB_RE.search(line)
        soap_action = _fallback_soap_action(line)
        if soap_action is not None:
            namespace, local_part = soap_action
            if local_part:
                soap_actions.append(
                    SoapActionDecl(
                        owner=current_qualified or path,
                        namespace=namespace,
                        local_part=local_part,
                        line=lineno,
                        path=path,
                        source="fallback",
                    )
                )
        swagger_op = _fallback_swagger_op(line)
        if swagger_op is not None:
            if pending_op is None:
                pending_op = swagger_op
            else:
                if not pending_op.get("nickname"):
                    incoming_nickname = swagger_op.get("nickname")
                    if isinstance(incoming_nickname, str):
                        pending_op["nickname"] = incoming_nickname
                existing_labels = pending_op.get("labels")
                incoming_labels = swagger_op.get("labels")
                if isinstance(existing_labels, list) and isinstance(incoming_labels, list):
                    for label in incoming_labels:
                        if label not in existing_labels:
                            existing_labels.append(label)
                pending_op["hidden"] = bool(pending_op.get("hidden")) or bool(
                    swagger_op.get("hidden")
                )
        for type_label in _fallback_swagger_type_labels(line):
            if type_label not in pending_type_labels:
                pending_type_labels.append(type_label)
        if pending_server is None and mapping_match:
            if mapping_match.group(1) == "Path" and not saw_method:
                saw_path_marker = True
            if saw_controller_marker or saw_path_marker:
                for raw_segment in _fallback_mapping_segments(line):
                    normalized = _normalize_path_template(raw_segment)
                    if normalized and normalized not in pending_base:
                        pending_base.append(normalized)
                if mapping_match.group(1) == "RequestMapping":
                    for method in _REQUEST_METHOD_RE.findall(line):
                        if method not in pending_class_methods:
                            pending_class_methods.append(method)
        if pending_server is not None and (mapping_match or marker_match):
            segments = [
                normalized
                for raw_segment in _fallback_mapping_segments(line)
                if (normalized := _normalize_path_template(raw_segment))
            ]
            methods: list[str] = []
            if mapping_match:
                methods = list(_http_methods(mapping_match.group(1), {"method": line}))
            if marker_match and marker_match.group(1) not in methods:
                methods.append(marker_match.group(1))
            # Class bases are @RequestMapping/@Path lines before the first
            # method header; every other mapping line belongs to the method
            # that follows it (annotations precede their declaration).
            is_base_line = (
                mapping_match is not None
                and mapping_match.group(1) in ("RequestMapping", "Path")
                and not saw_method
            )
            if is_base_line:
                for segment in segments:
                    if segment not in server_base:
                        server_base.append(segment)
                if mapping_match and mapping_match.group(1) == "RequestMapping":
                    server_class_methods.extend(
                        method for method in methods if method not in server_class_methods
                    )
            else:
                if segments:
                    method_had_segments = True
                    for base in server_base or [""]:
                        for composed in _compose_paths(base, segments):
                            if composed not in server_paths:
                                server_paths.append(composed)
                            if composed not in method_open_paths:
                                method_open_paths.append(composed)
                consume_pending_op(method_had_segments, method_open_paths)
                for method in methods or server_class_methods:
                    if method not in server_methods:
                        server_methods.append(method)
        for name, named, _ in _fallback_annotations(line):
            if name == "RegisterRestClient":
                flush_client(lineno)
                pending_client = {
                    "name": owner() or path,
                    "config_key": named.get("configKey"),
                    "kind": "microprofile",
                    "line": lineno,
                }
            elif name == "FeignClient":
                flush_client(lineno)
                pending_client = {
                    "name": owner() or path,
                    "config_key": named.get("url"),
                    "service": named.get("name"),
                    "kind": "feign",
                    "line": lineno,
                }
            elif name == "ConfigurationProperties" and named.get("prefix"):
                bindings.append(
                    ConfigBinding(
                        kind="configuration_properties",
                        key=named["prefix"],
                        owner=owner() or path,
                        line=lineno,
                        path=path,
                        source="fallback",
                    )
                )
            elif name == "ConfigProperty" and named.get("name"):
                bindings.append(
                    ConfigBinding(
                        kind="config_property",
                        key=named["name"],
                        default=named.get("defaultValue"),
                        owner=owner() or path,
                        line=lineno,
                        path=path,
                        source="fallback",
                    )
                )
            elif name == "Value":
                key = named["key"]
                bindings.append(
                    ConfigBinding(
                        kind="value",
                        key=key,
                        default=named.get("default") or None,
                        owner=owner() or path,
                        line=lineno,
                        path=path,
                        source="fallback",
                    )
                )
            elif name == "Qualifier" and named.get("value"):
                bindings.append(
                    ConfigBinding(
                        kind="qualifier",
                        key=named["value"],
                        owner=owner() or path,
                        line=lineno,
                        path=path,
                        source="fallback",
                    )
                )
            elif name == "Bean":
                bean_name = named.get("name") or current_method
                if bean_name:
                    beans.append(
                        BeanDecl(
                            name=bean_name,
                            owner=owner() or path,
                            line=lineno,
                            path=path,
                            source="fallback",
                        )
                    )
        if pending_client is not None:
            path_match = _PATH_RE.search(line) or _SPRING_MAPPING_RE.search(line)
            if path_match:
                normalized = _normalize_path_template(path_match.group(1))
                if normalized and normalized not in pending_paths:
                    pending_paths.append(normalized)
    flush_server()
    flush_client(last_line)
    return JavaBoundaryResult(
        bindings=tuple(bindings),
        clients=tuple(clients),
        beans=tuple(beans),
        servers=tuple(servers),
        soap_actions=tuple(soap_actions),
        types=tuple(types),
    )


__all__ = [
    "BeanDecl",
    "ConfigBinding",
    "FieldDecl",
    "JavaBoundaryResult",
    "JavaCallSite",
    "RestClientDecl",
    "ServerMapping",
    "SoapActionDecl",
    "TypeDecl",
    "extract_java_boundary",
    "extract_java_boundary_fallback",
    "SUPPORTS",
]


SUPPORTS = CapabilityDescriptor(
    languages=("java",),
    servers=("spring-mvc", "jax-rs"),
    clients=("microprofile-restclient", "feign", "rest-template", "bean", "soap"),
    doc_annotations=("springfox", "microprofile-openapi", "springdoc-hidden"),
    kinds=("route", "client", "server", "config-binding"),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
