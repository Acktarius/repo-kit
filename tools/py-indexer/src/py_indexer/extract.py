"""Tree-sitter extraction of symbols, occurrences, and interaction sites.

A missing parser records ``parser_unavailable`` and does not raise.
ERROR and MISSING nodes are counted and not treated as complete syntax.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from py_indexer.structural import (
    EXPRESSION_CHARS,
    NODE_CAP,
    SIGNATURE_CHARS,
    SITE_CAP,
    SYMBOL_CAP,
    clip,
    language_ready,
    loaded_language,
    structural_language,
)

EXTRACT_CALLS = 0

_ROUTE_RECEIVERS = {
    "app",
    "router",
    "route",
    "routes",
    "server",
    "fastify",
    "express",
    "svr",
}
_CLIENT_RECEIVERS = {"axios", "http", "https", "fetch", "client"}
_RUST_CLIENT_RECEIVERS = {"client", "http", "https", "http_client", "reqwest_client", "reqwest"}
_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
_AXUM_ROUTING_METHODS = _HTTP_METHODS | {"trace", "any", "on"}
_AXUM_METHOD_FILTERS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"}
_TAURI_CORE_SPECS = {"@tauri-apps/api/core", "@tauri-apps/api/tauri"}
_TAURI_BARREL_SPEC = "@tauri-apps/api"
_SPAWN_NAMES = {"spawn", "execfile", "execa"}
_SHELL_NAMES = {"exec", "execacommand"}
_LISTEN_NAMES = {"listen", "bind"}
_CONNECT_NAMES = {"connect"}
_GENERIC_STEMS = {"main", "index", "app", "server", "mod", "lib"}


@dataclass
class SymbolRec:
    symbol_id: str
    identity_key: str
    path: str
    language: str
    kind: str
    name: str
    qualified_name: str
    signature: str
    params: str
    scope: list[str]
    anon_ord: int | None = None
    body_hash: str | None = None
    role: str = "decl_and_def"
    param_key: str | None = None
    impl_trait: str | None = None
    impl_trait_path: str | None = None
    impl_type_path: str | None = None
    path_attr: bool = False
    enum_scoped: bool | None = None
    specialization: str | None = None
    is_virtual: bool = False
    is_override: bool = False
    out_of_line: bool = False
    start_line: int = 1
    start_col: int = 1
    end_line: int = 1
    end_col: int = 1
    start_byte: int = 0
    end_byte: int = 0


@dataclass
class SiteRec:
    path: str
    site_kind: str
    rule_id: str
    resolution: str
    expression_text: str
    payload: dict
    start_line: int
    start_col: int
    end_line: int
    end_col: int
    start_byte: int
    end_byte: int
    enclosing_symbol_id: str | None = None
    http_method: str | None = None
    http_path: str | None = None
    http_suffix: str | None = None
    http_boundary: str | None = None
    http_rev: str | None = None
    dispatch_key: str | None = None
    norm_name: str | None = None
    norm_spec: str | None = None
    norm_tail: str | None = None
    handler_key: str | None = None
    handler_symbol_id: str | None = None
    exec_id: str | None = None
    exec_args_norm: str | None = None
    net_host: str | None = None
    net_port: int | None = None
    net_role: str | None = None
    net_wildcard: int | None = None
    rpc_command: str | None = None
    evidence_truncated: int = 0
    callee_name: str | None = None
    qualifier: str | None = None
    arg_count: int | None = None


@dataclass
class ExtractResult:
    language: str
    status: str
    error_count: int = 0
    truncated: bool = False
    detail: str = ""
    symbols: list[SymbolRec] = field(default_factory=list)
    sites: list[SiteRec] = field(default_factory=list)


def extract_file(path: str, text: str) -> ExtractResult:
    """Extract structural facts for one file. Never raises."""
    global EXTRACT_CALLS
    EXTRACT_CALLS += 1
    lang = structural_language(path)
    if lang is None:
        status = "lexical_only" if path.lower().endswith(".c") else "unsupported"
        detail = (
            ".c is not parsed; .h is parsed with the C++ grammar"
            if status == "lexical_only"
            else ""
        )
        return ExtractResult(language="" if status == "unsupported" else "c", status=status, detail=detail)
    if not language_ready(lang):
        return ExtractResult(
            language=lang,
            status="parser_unavailable",
            detail=f"{lang} parser is not available at the pinned version",
        )
    try:
        return _extract(path, text, lang)
    except Exception as exc:  # noqa: BLE001
        return ExtractResult(language=lang, status="failed", detail=type(exc).__name__)


def _extract(path: str, text: str, lang: str) -> ExtractResult:
    from tree_sitter import Parser

    language = loaded_language(lang)
    parser = Parser(language)
    source = text.encode("utf-8")
    tree = parser.parse(source)
    walk = _Walker(path, lang, source)
    consts = _collect_consts(tree.root_node, source, lang)
    walk.consts = consts
    walk.imports = _collect_named_imports(tree.root_node, source)
    walk.bindings = _collect_const_calls(tree.root_node, source)
    if lang in {"javascript", "typescript", "tsx"}:
        (
            walk.tauri_invoke_locals,
            walk.tauri_core_namespaces,
            walk.tauri_root_namespaces,
        ) = _collect_js_tauri_imports(tree.root_node, source)
    elif lang == "rust":
        (
            walk.rust_tauri_command_names,
            walk.rust_tauri_gen_handler_names,
        ) = _collect_rust_tauri_imports(tree.root_node, source)
    walk.visit(tree.root_node)
    walk.finish()
    status = "ok"
    if walk.errors:
        status = "partial" if walk.symbols or walk.sites else "failed"
    if walk.truncated:
        status = "partial"
    detail = ""
    if walk.errors:
        detail = f"{walk.errors} syntax error node(s) skipped"
    return ExtractResult(
        language=lang,
        status=status,
        error_count=walk.errors,
        truncated=walk.truncated,
        detail=detail,
        symbols=walk.symbols,
        sites=walk.sites,
    )


def _node_text(source: bytes, node) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _norm(text: str) -> str:
    return " ".join(text.split())


def _loc(node) -> tuple[int, int, int, int, int, int]:
    return (
        node.start_point[0] + 1,
        node.start_point[1] + 1,
        node.end_point[0] + 1,
        node.end_point[1] + 1,
        node.start_byte,
        node.end_byte,
    )


def _string_value(source: bytes, node) -> str | None:
    if node is None:
        return None
    if node.type in {"string", "string_literal", "raw_string_literal", "interpreted_string_literal"}:
        fragments = [
            _node_text(source, child)
            for child in _named(node)
            if child.type in {"string_fragment", "string_content"}
        ]
        if fragments:
            return "".join(fragments)
        raw = _node_text(source, node)
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'", "`"}:
            return raw[1:-1]
        return None
    if node.type in {"template_string", "template_literal"}:
        if any(child.type in {"template_substitution", "substitution"} for child in _named(node)):
            return None
        fragments = [
            _node_text(source, child)
            for child in _named(node)
            if child.type in {"string_fragment", "template_content"}
        ]
        return "".join(fragments) if fragments else ""
    return None


def _named(node):
    return [node.named_child(i) for i in range(node.named_child_count)]


def _collect_consts(root, source: bytes, lang: str) -> dict[str, str]:
    assigned: set[str] = set()
    found: dict[str, str] = {}

    def walk(node) -> None:
        if node.type in {"assignment_expression", "assignment_expression"} or (
            node.type == "assignment_expression"
        ):
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                assigned.add(_node_text(source, left))
        if lang in {"javascript", "typescript", "tsx"} and node.type == "lexical_declaration":
            kind = _node_text(source, node).lstrip().split(" ", 1)[0]
            if kind == "const":
                for decl in _named(node):
                    if decl.type != "variable_declarator":
                        continue
                    name = decl.child_by_field_name("name")
                    value = decl.child_by_field_name("value")
                    if name is not None and name.type == "identifier" and value is not None:
                        literal = _string_value(source, value)
                        if literal is None and value.type in {"number", "number_literal"}:
                            literal = _node_text(source, value)
                        if literal is not None:
                            found[_node_text(source, name)] = literal
        if lang == "cpp" and node.type == "declaration":
            header = _node_text(source, node)
            if header.lstrip().startswith("const ") or header.lstrip().startswith("constexpr "):
                for decl in _named(node):
                    if decl.type != "init_declarator":
                        continue
                    name = decl.child_by_field_name("declarator")
                    value = decl.child_by_field_name("value")
                    if name is not None and name.type == "identifier" and value is not None:
                        literal = _string_value(source, value)
                        if literal is not None:
                            found[_node_text(source, name)] = literal
        if lang == "rust" and node.type == "const_item":
            name = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if name is not None and value is not None:
                literal = _string_value(source, value)
                if literal is not None:
                    found[_node_text(source, name)] = literal
        for child in node.children:
            walk(child)

    walk(root)
    for name in assigned:
        found.pop(name, None)
    return found


class _Walker:
    def __init__(self, path: str, lang: str, source: bytes) -> None:
        self.path = path
        self.lang = lang
        self.source = source
        self.scope: list[tuple[str, str]] = []
        self.symbols: list[SymbolRec] = []
        self.sites: list[SiteRec] = []
        self.errors = 0
        self.nodes = 0
        self.truncated = False
        self.consts: dict[str, str] = {}
        self.imports: dict[str, tuple[str, str]] = {}
        self.bindings: dict[str, str] = {}
        self.tauri_invoke_locals: set[str] = set()
        self.tauri_core_namespaces: set[str] = set()
        self.tauri_root_namespaces: set[str] = set()
        self.rust_tauri_command_names: set[str] = set()
        self.rust_tauri_gen_handler_names: set[str] = set()
        self.http_tables: set[str] = set()
        self._enclosing: list[str] = []
        self._impl_meta: list[tuple[str | None, str | None, str | None]] = []
        self._fn_router_vars: list[dict[str, list[SiteRec]]] = []
        self._fn_returns_router: list[bool] = []
        self._expr_router_sites: dict[int, list[SiteRec]] = {}
        self._axum_unknown_nest_depth = 0
        self._cpp_template_params: list[set[str]] = []
        self._cpp_class_spec: list[str | None] = []
        self._cpp_enum_scoped: list[bool] = []
        self._anon: dict[tuple, int] = {}
        self._dup: dict[tuple, int] = {}

    def finish(self) -> None:
        for site in self.sites:
            table = site.payload.get("table") if isinstance(site.payload, dict) else None
            if site.site_kind == "dispatch" and table in self.http_tables and site.dispatch_key:
                site.site_kind = "http_route"
                site.rule_id = "http.cpp.table"
                site.http_path = site.dispatch_key
                site.http_rev = site.dispatch_key[::-1]
                site.resolution = "candidate"
                promoted = {
                    "classification": "http_route",
                    "table": table,
                    "handler": site.handler_key or "",
                    "path_known": True,
                }
                if "handler_scope" in site.payload:
                    promoted["handler_scope"] = site.payload["handler_scope"]
                    promoted["handler_absolute"] = bool(site.payload.get("handler_absolute"))
                site.payload = promoted

    def visit(self, node) -> None:
        if self.truncated:
            return
        self.nodes += 1
        if self.nodes > NODE_CAP or len(self.symbols) > SYMBOL_CAP or len(self.sites) > SITE_CAP:
            self.truncated = True
            return
        if node.type == "ERROR" or node.is_missing:
            self.errors += 1
            return
        handler = _HANDLERS.get((self.lang, node.type)) or _HANDLERS.get(("*", node.type))
        if handler is not None and handler(self, node):
            return
        for child in node.children:
            self.visit(child)

    def scope_labels(self) -> list[str]:
        return [f"{kind}:{name}" for kind, name in self.scope]

    def qualified(self, name: str) -> str:
        parts = [item[1] for item in self.scope] + [name]
        sep = "." if self.lang in {"javascript", "typescript", "tsx"} else "::"
        return sep.join(parts)

    def add_symbol(
        self,
        node,
        *,
        kind: str,
        name: str,
        params: str,
        signature: str,
        role: str,
        body_hash: str | None = None,
        anon: bool = False,
        param_key: str | None = None,
        impl_trait: str | None = None,
        impl_trait_path: str | None = None,
        impl_type_path: str | None = None,
        path_attr: bool = False,
        enum_scoped: bool | None = None,
        specialization: str | None = None,
        is_virtual: bool = False,
        is_override: bool = False,
        out_of_line: bool = False,
    ) -> str:
        signature, sig_cut = clip(_norm(signature), SIGNATURE_CHARS)
        params = _norm(params)[:SIGNATURE_CHARS]
        scope = self.scope_labels()
        anon_ord = None
        if anon or not name:
            key = (tuple(scope), params, body_hash or "")
            anon_ord = self._anon.get(key, 0)
            self._anon[key] = anon_ord + 1
            if not name:
                name = f"<anonymous:{anon_ord}>"
        else:
            key = (tuple(scope), kind, name, params)
            ordinal = self._dup.get(key, 0)
            self._dup[key] = ordinal + 1
            if ordinal:
                anon_ord = ordinal
        payload = {
            "v": 1,
            "lang": self.lang,
            "path": self.path,
            "kind": kind,
            "scope": scope,
            "name": name,
            "signature": params,
            "anon": None
            if anon_ord is None and body_hash is None
            else {"body": body_hash, "ord": anon_ord or 0},
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        symbol_id = "s1_" + digest[:24]
        loc = _loc(node)
        self.symbols.append(
            SymbolRec(
                symbol_id=symbol_id,
                identity_key=digest,
                path=self.path,
                language=self.lang,
                kind=kind,
                name=name,
                qualified_name=self.qualified(name),
                signature=signature,
                params=params,
                scope=scope,
                anon_ord=anon_ord,
                body_hash=body_hash,
                role=role,
                param_key=param_key,
                impl_trait=impl_trait,
                impl_trait_path=impl_trait_path,
                impl_type_path=impl_type_path,
                path_attr=path_attr,
                enum_scoped=enum_scoped,
                specialization=specialization,
                is_virtual=is_virtual,
                is_override=is_override,
                out_of_line=out_of_line,
                start_line=loc[0],
                start_col=loc[1],
                end_line=loc[2],
                end_col=loc[3],
                start_byte=loc[4],
                end_byte=loc[5],
            )
        )
        if sig_cut:
            self.truncated = True
        return symbol_id

    def add_site(self, node, **kwargs) -> SiteRec:
        loc = _loc(node)
        expr, cut = clip(_norm(kwargs.pop("expression_text", _node_text(self.source, node))), EXPRESSION_CHARS)
        enclosing = kwargs.pop(
            "enclosing_symbol_id",
            self._enclosing[-1] if self._enclosing else None,
        )
        site = SiteRec(
            path=self.path,
            expression_text=expr,
            evidence_truncated=1 if cut else 0,
            start_line=loc[0],
            start_col=loc[1],
            end_line=loc[2],
            end_col=loc[3],
            start_byte=loc[4],
            end_byte=loc[5],
            enclosing_symbol_id=enclosing,
            **kwargs,
        )
        self.sites.append(site)
        return site

    def eval_expr(self, node) -> str | None:
        if node is None:
            return None
        literal = _string_value(self.source, node)
        if literal is not None:
            return literal
        if node.type in {"number", "number_literal"}:
            return _node_text(self.source, node)
        if node.type == "identifier":
            return self.consts.get(_node_text(self.source, node))
        if node.type == "binary_expression":
            op = node.child_by_field_name("operator")
            if op is not None and _node_text(self.source, op) == "+":
                left = self.eval_expr(node.child_by_field_name("left"))
                right = self.eval_expr(node.child_by_field_name("right"))
                if left is not None and right is not None:
                    return left + right
        return None

    def with_scope(self, kind: str, name: str, node, body) -> None:
        self.scope.append((kind, name))
        if body is not None:
            self.visit(body)
        self.scope.pop()

    def with_function(self, symbol_id: str, body) -> None:
        self._enclosing.append(symbol_id)
        if body is not None:
            self.visit(body)
        self._enclosing.pop()


def _params_of(source: bytes, node) -> str:
    for field in ("parameters", "parameters"):
        found = node.child_by_field_name(field)
        if found is not None:
            return _norm(_node_text(source, found))
    for child in _named(node):
        if child.type in {"parameter_list", "parameters", "formal_parameters"}:
            return _norm(_node_text(source, child))
    return "()"


def _strip_cpp_template_args(text: str) -> str:
    """Strip balanced `<...>` template argument lists from a C++ type/name."""
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "<":
            depth += 1
        elif ch == ">" and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out).strip()


def _unwrap_fn_declarator(declarator):
    node = declarator
    while node is not None and node.type in {
        "pointer_declarator",
        "reference_declarator",
        "parenthesized_declarator",
    }:
        node = node.child_by_field_name("declarator") or (
            node.named_child(0) if node.named_child_count else None
        )
    if node is not None and node.type == "function_declarator":
        return node
    return None


def _cpp_has_virtual(node) -> bool:
    return any(ch.type == "virtual" for ch in node.children)


def _cpp_has_override_or_final(fn_decl) -> bool:
    if fn_decl is None:
        return False
    for ch in fn_decl.children:
        if ch.type == "virtual_specifier":
            return True
    return False


def _cpp_template_param_names(source: bytes, template_node) -> set[str]:
    params = template_node.child_by_field_name("parameters")
    if params is None:
        return set()
    names: set[str] = set()
    for child in _named(params):
        if child.type in {
            "type_parameter_declaration",
            "optional_type_parameter_declaration",
            "variadic_type_parameter_declaration",
            "template_template_parameter_declaration",
        }:
            name_node = child.child_by_field_name("name")
            if name_node is not None:
                names.add(_node_text(source, name_node).strip())
            else:
                for sub in _named(child):
                    if sub.type in {"type_identifier", "identifier"}:
                        names.add(_node_text(source, sub).strip())
        elif child.type in {"parameter_declaration", "optional_parameter_declaration"}:
            decl = child.child_by_field_name("declarator")
            if decl is not None and decl.type == "identifier":
                names.add(_node_text(source, decl).strip())
    return names


def _cpp_is_primary_template_args(source: bytes, args_node, active_params: set[str]) -> bool:
    if args_node is None or not active_params:
        return False
    args = _named(args_node)
    if not args:
        return False
    for arg in args:
        text = _norm(_node_text(source, arg))
        if text.endswith("..."):
            text = text[:-3].strip()
        if text not in active_params:
            return False
    return True


def _cpp_bare_type_path(source: bytes, node) -> tuple[str, bool, str | None]:
    """Return `(bare_qualified_path, is_absolute, leaf_specialization)` for a C++ type node."""
    if node is None:
        return "", False, None
    raw = _node_text(source, node).lstrip()
    is_abs = raw.startswith("::")
    parts: list[str] = []
    leaf_spec: str | None = None
    cur = node
    while cur is not None:
        if cur.type == "qualified_identifier":
            scope = cur.child_by_field_name("scope")
            name = cur.child_by_field_name("name")
            if scope is not None:
                s_bare, _s_abs, _s_spec = _cpp_bare_type_path(source, scope)
                if s_bare:
                    parts.append(s_bare)
            cur = name
            continue
        if cur.type == "template_type":
            inner = cur.child_by_field_name("name")
            args = cur.child_by_field_name("arguments")
            if args is not None:
                leaf_spec = _norm(_node_text(source, args))
            if inner is not None:
                i_bare, _i_abs, _i_spec = _cpp_bare_type_path(source, inner)
                if i_bare:
                    parts.append(i_bare)
            else:
                parts.append(_strip_cpp_template_args(_node_text(source, cur)))
            break
        if cur.type == "dependent_type":
            kids = _named(cur)
            cur = kids[0] if kids else None
            continue
        text = _strip_cpp_template_args(_node_text(source, cur))
        if text.startswith("::"):
            text = text[2:]
        if text:
            parts.append(text)
        break
    return "::".join(parts), is_abs, leaf_spec


def _cpp_name(
    source: bytes, declarator, active_params: set[str] | None = None
) -> tuple[str, list[tuple[str, str]], str | None]:
    """Return `(bare_name, extra_scope, specialization)` from a C++ declarator."""
    params_set = active_params or set()
    node = declarator
    extra: list[tuple[str, str]] = []
    class_spec: str | None = None
    while node is not None and node.type in {
        "pointer_declarator",
        "reference_declarator",
        "function_declarator",
        "parenthesized_declarator",
    }:
        node = node.child_by_field_name("declarator") or (
            node.named_child(0) if node.named_child_count else None
        )
    while node is not None and node.type == "qualified_identifier":
        scope = node.child_by_field_name("scope")
        name_node = node.child_by_field_name("name")
        if scope is not None:
            if scope.type == "template_type":
                s_name = scope.child_by_field_name("name")
                s_args = scope.child_by_field_name("arguments")
                bare_scope = (
                    _node_text(source, s_name)
                    if s_name is not None
                    else _strip_cpp_template_args(_node_text(source, scope))
                )
                extra.append(("class", bare_scope))
                if s_args is not None and not _cpp_is_primary_template_args(source, s_args, params_set):
                    class_spec = _norm(_node_text(source, s_args))
            else:
                extra.append(("class", _strip_cpp_template_args(_node_text(source, scope))))
        node = name_node
    if node is None:
        if declarator is None:
            return "", extra, class_spec
        return _strip_cpp_template_args(_node_text(source, declarator).split("(")[0]), extra, class_spec
    if node.type == "template_function":
        leaf_name = node.child_by_field_name("name")
        leaf_args = node.child_by_field_name("arguments")
        fn_spec = _norm(_node_text(source, leaf_args)) if leaf_args is not None else None
        bare = _node_text(source, leaf_name) if leaf_name is not None else _strip_cpp_template_args(_node_text(source, node))
        return bare, extra, fn_spec or class_spec
    if node.type in {"identifier", "field_identifier", "type_identifier", "operator_name", "destructor_name"}:
        return _node_text(source, node), extra, class_spec
    return _strip_cpp_template_args(_node_text(source, node).split("(")[0]), extra, class_spec


def _active_cpp_template_params(walk: _Walker) -> set[str]:
    merged: set[str] = set()
    for frame in walk._cpp_template_params:
        merged.update(frame)
    return merged


def _handle_cpp_namespace(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    body = node.child_by_field_name("body")
    walk.scope.append(("namespace", name))
    if body is not None:
        walk.visit(body)
    walk.scope.pop()
    return True


def _record_cpp_bases(
    walk: _Walker, clause, class_symbol_id: str, class_kind: str, enclosing_scope: list[str]
) -> None:
    default_access = "public" if class_kind == "struct" else "private"
    groups: list[list] = [[]]
    for ch in clause.children:
        if ch.type == ":":
            continue
        if ch.type == ",":
            groups.append([])
            continue
        groups[-1].append(ch)
    for group in groups:
        if not group:
            continue
        access = default_access
        is_virtual = False
        type_node = None
        for ch in group:
            if ch.type == "access_specifier":
                access = _node_text(walk.source, ch).strip()
            elif ch.type == "virtual":
                is_virtual = True
            elif ch.is_named and ch.type != "comment":
                type_node = ch
        if type_node is None:
            continue
        bare_path, is_abs, _leaf_spec = _cpp_bare_type_path(walk.source, type_node)
        if not bare_path:
            continue
        expr = _norm(" ".join(_node_text(walk.source, ch) for ch in group if ch.type != "comment"))
        walk.add_site(
            type_node,
            site_kind="cpp_base",
            rule_id="cpp.inherits",
            resolution="unresolved",
            enclosing_symbol_id=class_symbol_id,
            expression_text=expr,
            payload={
                "base": bare_path,
                "absolute": is_abs,
                "access": access,
                "virtual": is_virtual,
                "scope": enclosing_scope,
                "derived_id": class_symbol_id,
            },
        )


def _handle_cpp_class(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    spec: str | None = None
    extra_scope: list[tuple[str, str]] = []
    if name_node is None:
        name = "<anonymous>"
    elif name_node.type == "template_type":
        inner = name_node.child_by_field_name("name")
        args = name_node.child_by_field_name("arguments")
        name = (
            _node_text(walk.source, inner)
            if inner is not None
            else _strip_cpp_template_args(_node_text(walk.source, name_node))
        )
        if args is not None:
            spec = _norm(_node_text(walk.source, args))
    elif name_node.type == "qualified_identifier":
        bare_path, _abs, leaf_spec = _cpp_bare_type_path(walk.source, name_node)
        parts = [p for p in bare_path.split("::") if p]
        if parts:
            for comp in parts[:-1]:
                extra_scope.append(("class", comp))
            name = parts[-1]
        else:
            name = "<anonymous>"
        spec = leaf_spec
    else:
        name = _strip_cpp_template_args(_node_text(walk.source, name_node))
    for item in extra_scope:
        walk.scope.append(item)
    kind = "struct" if _node_text(walk.source, node).lstrip().startswith("struct") else "class"
    body = node.child_by_field_name("body")
    role = "decl_and_def" if body is not None else "declaration"
    enclosing_scope = walk.scope_labels()
    class_symbol_id = walk.add_symbol(
        node,
        kind=kind,
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role=role,
        specialization=spec,
    )
    for child in node.children:
        if child.type == "base_class_clause":
            _record_cpp_bases(walk, child, class_symbol_id, kind, enclosing_scope)
    walk.scope.append((kind, name))
    walk._cpp_class_spec.append(spec)
    try:
        if body is not None:
            walk.visit(body)
    finally:
        walk._cpp_class_spec.pop()
        walk.scope.pop()
        for _ in extra_scope:
            walk.scope.pop()
    return True


def _handle_cpp_template(walk: _Walker, node) -> bool:
    walk._cpp_template_params.append(_cpp_template_param_names(walk.source, node))
    try:
        for child in node.children:
            if child.type == "template_parameter_list":
                continue
            walk.visit(child)
    finally:
        walk._cpp_template_params.pop()
    return True


def _handle_cpp_include(walk: _Walker, node) -> bool:
    path_node = node.child_by_field_name("path")
    if path_node is None:
        return True
    if path_node.type == "string_literal":
        spec = _string_value(walk.source, path_node)
        if spec is None:
            raw = _node_text(walk.source, path_node).strip()
            spec = raw[1:-1] if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"' else ""
        system = False
    elif path_node.type == "system_lib_string":
        raw = _node_text(walk.source, path_node).strip()
        spec = raw[1:-1].strip() if len(raw) >= 2 and raw[0] == "<" and raw[-1] == ">" else raw
        system = True
    else:
        return True
    spec = spec.strip().replace("\\", "/")
    if not spec:
        return True
    walk.add_site(
        node,
        site_kind="include",
        rule_id="cpp.include",
        resolution="unresolved",
        expression_text=_node_text(walk.source, node),
        payload={"spec": spec, "system": system},
    )
    return True


def _handle_cpp_enum(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    is_scoped = any(ch.type in {"class", "struct"} for ch in node.children)
    body = node.child_by_field_name("body")
    role = "decl_and_def" if body is not None else "declaration"
    raw_name = _node_text(walk.source, name_node).strip() if name_node is not None else ""
    walk.add_symbol(
        node,
        kind="enum",
        name=raw_name,
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role=role,
        anon=not raw_name,
        enum_scoped=is_scoped,
    )
    enum_name = walk.symbols[-1].name
    if body is not None:
        walk.scope.append(("enum", enum_name))
        walk._cpp_enum_scoped.append(is_scoped)
        try:
            walk.visit(body)
        finally:
            walk._cpp_enum_scoped.pop()
            walk.scope.pop()
    return True


def _handle_cpp_enumerator(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node).strip() if name_node is not None else ""
    if not name:
        return True
    is_scoped = walk._cpp_enum_scoped[-1] if walk._cpp_enum_scoped else False
    walk.add_symbol(
        node,
        kind="variant",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node)),
        role="decl_and_def",
        enum_scoped=is_scoped,
    )
    return True


def _handle_cpp_alias(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _strip_cpp_template_args(_node_text(walk.source, name_node)) if name_node is not None else ""
    if not name:
        return True
    walk.add_symbol(
        node,
        kind="type_alias",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node)),
        role="decl_and_def",
    )
    return True


def _cpp_typedef_name(source: bytes, declarator) -> str:
    node = declarator
    while node is not None and node.type in {
        "function_declarator",
        "parenthesized_declarator",
        "pointer_declarator",
        "reference_declarator",
        "array_declarator",
    }:
        node = node.child_by_field_name("declarator") or (
            node.named_child(0) if node.named_child_count else None
        )
    if node is None:
        return ""
    if node.type in {"type_identifier", "identifier"}:
        return _node_text(source, node).strip()
    return _strip_cpp_template_args(_node_text(source, node))


def _handle_cpp_typedef(walk: _Walker, node) -> bool:
    type_node = node.child_by_field_name("type")
    if type_node is not None:
        if type_node.type == "enum_specifier":
            walk.visit(type_node)
        elif type_node.type in {"struct_specifier", "class_specifier"} and type_node.child_by_field_name("name") is not None:
            walk.visit(type_node)
    declarators = node.children_by_field_name("declarator")
    sig = _norm(_node_text(walk.source, node))
    for decl in declarators:
        name = _cpp_typedef_name(walk.source, decl)
        if not name:
            continue
        walk.add_symbol(
            node,
            kind="type_alias",
            name=name,
            params="",
            signature=sig,
            role="decl_and_def",
        )
    return True


def _handle_cpp_macro(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return True
    name = _node_text(walk.source, name_node).strip()
    if not name:
        return True
    params_node = node.child_by_field_name("parameters")
    params = _norm(_node_text(walk.source, params_node)) if params_node is not None else ""
    saved_scope = walk.scope
    walk.scope = []
    try:
        walk.add_symbol(
            node,
            kind="macro",
            name=name,
            params=params,
            signature=_norm(_node_text(walk.source, node)),
            role="decl_and_def",
        )
    finally:
        walk.scope = saved_scope
    return True


def _handle_cpp_using(walk: _Walker, node) -> bool:
    is_directive = any(ch.type == "namespace" for ch in node.children)
    target = None
    for ch in _named(node):
        if ch.type in {"identifier", "qualified_identifier"}:
            target = ch
            break
    if target is None:
        return True
    raw = _norm(_node_text(walk.source, target)).replace(" ", "")
    if not raw:
        return True
    if is_directive:
        ns = raw
        leaf: str | None = None
    else:
        if "::" not in raw:
            return True
        ns_part, leaf = raw.rsplit("::", 1)
        if not leaf:
            return True
        ns = "::" if raw.startswith("::") and not ns_part else ns_part
    walk.add_site(
        node,
        site_kind="import",
        rule_id="bind.cpp.using",
        resolution="candidate",
        expression_text=_node_text(walk.source, node),
        payload={
            "lang": "cpp",
            "namespace": ns,
            "name": leaf,
            "scope": walk.scope_labels(),
        },
    )
    return True


def _handle_cpp_function(walk: _Walker, node) -> bool:
    declarator = node.child_by_field_name("declarator")
    fn_decl = _unwrap_fn_declarator(declarator)
    params = _params_of(walk.source, fn_decl or declarator or node)
    name, extra, spec = _cpp_name(walk.source, declarator, _active_cpp_template_params(walk))
    if spec is None and not extra and walk._cpp_class_spec:
        spec = walk._cpp_class_spec[-1]
    for item in extra:
        walk.scope.append(item)
    kind = "function"
    if name.startswith("operator"):
        kind = "operator"
    elif walk.scope and name == walk.scope[-1][1]:
        kind = "constructor"
    body = node.child_by_field_name("body")
    _note_http_tables(walk, body)
    role = "definition" if body is not None else "declaration"
    signature = _norm(_node_text(walk.source, node if body is None else declarator or node))
    symbol_id = walk.add_symbol(
        node,
        kind=kind,
        name=name or "<anonymous>",
        params=params,
        signature=signature,
        role=role,
        param_key=_cpp_param_key(walk.source, fn_decl),
        specialization=spec,
        is_virtual=_cpp_has_virtual(node),
        is_override=_cpp_has_override_or_final(fn_decl),
        out_of_line=bool(extra),
    )
    if name == "main" and body is not None:
        stem = Path(walk.path).stem
        walk.add_site(
            node,
            site_kind="process_entry",
            rule_id="proc.entry",
            resolution="resolved",
            expression_text=name,
            payload={"stem": stem},
            exec_id=None if stem.lower() in _GENERIC_STEMS else stem,
        )
    walk.with_function(symbol_id, body)
    for _ in extra:
        walk.scope.pop()
    return True


def _handle_cpp_declaration(walk: _Walker, node) -> bool:
    if _record_dispatch_table(walk, node):
        return True
    declarator = node.child_by_field_name("declarator")
    fn_decl = _unwrap_fn_declarator(declarator)
    if fn_decl is None:
        return False
    params = _params_of(walk.source, fn_decl)
    name, extra, spec = _cpp_name(walk.source, declarator, _active_cpp_template_params(walk))
    if spec is None and not extra and walk._cpp_class_spec:
        spec = walk._cpp_class_spec[-1]
    for item in extra:
        walk.scope.append(item)
    kind = "constructor" if walk.scope and name == walk.scope[-1][1] else "function"
    if name.startswith("operator"):
        kind = "operator"
    walk.add_symbol(
        node,
        kind=kind,
        name=name or "<anonymous>",
        params=params,
        signature=_norm(_node_text(walk.source, node)),
        role="declaration",
        param_key=_cpp_param_key(walk.source, fn_decl),
        specialization=spec,
        is_virtual=_cpp_has_virtual(node),
        is_override=_cpp_has_override_or_final(fn_decl),
        out_of_line=bool(extra),
    )
    for _ in extra:
        walk.scope.pop()
    return True


def _handle_js_function(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else ""
    params = _params_of(walk.source, node)
    body = node.child_by_field_name("body")
    body_hash = None
    anon = not name
    if anon and body is not None:
        body_hash = hashlib.sha256(_node_text(walk.source, body).encode("utf-8")).hexdigest()[:16]
    symbol_id = walk.add_symbol(
        node,
        kind="function",
        name=name,
        params=params,
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def",
        body_hash=body_hash,
        anon=anon,
    )
    fact = _slash_normalizer_fact(body, walk.source)
    if fact and name:
        walk._enclosing.append(symbol_id)
        walk.add_site(
            node,
            site_kind="normalizer",
            rule_id="http.slash_normalizer",
            resolution="candidate",
            expression_text=name,
            payload={"empty_unseparated": fact["empty_unseparated"], "boundary": "conditional_slash"},
        )
        walk._enclosing.pop()
    walk.scope.append(("function", name or symbol_id))
    walk.with_function(symbol_id, body)
    walk.scope.pop()
    return True


def _handle_js_arrow(walk: _Walker, node) -> bool:
    params = _params_of(walk.source, node)
    body = node.child_by_field_name("body")
    body_hash = hashlib.sha256(_node_text(walk.source, body or node).encode("utf-8")).hexdigest()[:16]
    # Name comes from a parent variable declarator when present.
    name = ""
    parent = node.parent
    if parent is not None and parent.type == "variable_declarator":
        name_node = parent.child_by_field_name("name")
        if name_node is not None and name_node.type == "identifier":
            name = _node_text(walk.source, name_node)
    symbol_id = walk.add_symbol(
        node,
        kind="function",
        name=name,
        params=params,
        signature=_norm(_node_text(walk.source, node).split("=>", 1)[0] + "=>"),
        role="decl_and_def",
        body_hash=body_hash,
        anon=not name,
    )
    walk.scope.append(("function", name or symbol_id))
    if body is not None and body.type == "statement_block":
        walk.with_function(symbol_id, body)
    else:
        walk.with_function(symbol_id, None)
        if body is not None:
            walk.visit(body)
    walk.scope.pop()
    return True


def _handle_js_class(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else ""
    walk.add_symbol(
        node,
        kind="class",
        name=name or "<anonymous>",
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def",
        anon=not name,
    )
    body = node.child_by_field_name("body")
    walk.scope.append(("class", name or "<anonymous>"))
    if body is not None:
        walk.visit(body)
    walk.scope.pop()
    return True


def _handle_import(walk: _Walker, node) -> bool:
    source_node = node.child_by_field_name("source")
    spec = walk.eval_expr(source_node) or ""
    names = []
    clause = node.child_by_field_name("source")
    for child in _named(node):
        if child.type == "import_clause":
            for spec_node in _named(child):
                if spec_node.type == "import_specifier":
                    exported = spec_node.child_by_field_name("name")
                    local = spec_node.child_by_field_name("alias") or exported
                    if exported is not None and local is not None:
                        names.append(
                            {
                                "exported": _node_text(walk.source, exported),
                                "local": _node_text(walk.source, local),
                            }
                        )
                elif spec_node.type == "identifier":
                    names.append(
                        {
                            "exported": "default",
                            "local": _node_text(walk.source, spec_node),
                        }
                    )
    walk.add_site(
        node,
        site_kind="import",
        rule_id="bind.import",
        resolution="unresolved" if not spec.startswith(".") else "candidate",
        expression_text=_node_text(walk.source, node),
        payload={"specifier": spec, "names": names},
    )
    _ = clause
    return True


def _handle_call(walk: _Walker, node) -> bool:
    raw_func = node.child_by_field_name("function")
    func = _unwrap_call_func(raw_func)
    args = node.child_by_field_name("arguments")
    arg_nodes = _named(args) if args is not None else []
    if walk.lang == "rust":
        if _maybe_rust_axum_chain(walk, node):
            return True
    if _maybe_tauri_invoke(walk, node, func, arg_nodes):
        return True
    values = [walk.eval_expr(arg) for arg in arg_nodes]
    name, receiver, qualifier = _callee(walk, func)
    lower = name.lower()
    if walk.lang == "rust":
        if _maybe_rust_http_client(walk, node, func, name, receiver, qualifier, lower, arg_nodes, values):
            return True
    if _maybe_http(walk, node, name, receiver, lower, arg_nodes, values):
        return True
    if _maybe_process(walk, node, lower, arg_nodes, values):
        _walk_args(walk, arg_nodes)
        return True
    if _maybe_net(walk, node, lower, receiver, arg_nodes, values):
        _walk_args(walk, arg_nodes)
        return True
    if _maybe_rpc_write(walk, node, name, receiver, values):
        _walk_args(walk, arg_nodes)
        return True
    if lower in {"strcmp", "strncmp"} and len(values) >= 2 and values[1]:
        command = values[1]
        if _command_token(command):
            walk.add_site(
                node,
                site_kind="rpc_dispatch",
                rule_id="rpc.dispatch.arm",
                resolution="candidate",
                expression_text=_node_text(walk.source, node),
                payload={"command": command},
                rpc_command=command,
            )
            return True
    resolution = "unresolved"
    rule_id = "lang.call"
    if func is not None and func.type == "identifier":
        rule_id = "lang.call"
    elif qualifier:
        rule_id = "bind.qualified"
    else:
        rule_id = "lang.call"
        resolution = "unresolved"
    walk.add_site(
        node,
        site_kind="call",
        rule_id=rule_id,
        resolution=resolution,
        expression_text=_node_text(walk.source, node),
        payload={
            "callee": name,
            "receiver": receiver,
            "qualifier": qualifier,
            "args": len(arg_nodes),
        },
        callee_name=name,
        qualifier=qualifier,
        arg_count=len(arg_nodes),
    )
    if walk.lang == "rust" and func is not None and func.type == "field_expression":
        recv_val = func.child_by_field_name("value")
        if recv_val is not None and recv_val.type != "identifier":
            walk.visit(recv_val)
    _walk_args(walk, arg_nodes)
    return True


def _split_qualified_call(source: bytes, func) -> tuple[str, str]:
    """Split a qualified call into the callee name and its lexical qualifier.

    A leading ``::`` stays on the qualifier so absolute lookup does not become
    a relative name. Nested ``a::b::run`` keeps qualifier ``a::b``.
    """
    leaf = func
    while leaf is not None and leaf.type in {"qualified_identifier", "scoped_identifier"}:
        nxt = leaf.child_by_field_name("name")
        if nxt is None:
            break
        if nxt.type in {"qualified_identifier", "scoped_identifier"}:
            leaf = nxt
            continue
        if nxt.type == "template_function":
            raw_leaf = _node_text(source, nxt)
            inner = nxt.child_by_field_name("name")
            name = _node_text(source, inner) if inner is not None else _strip_cpp_template_args(raw_leaf)
            raw = _node_text(source, func)
            suffix = "::" + raw_leaf
            if not raw.endswith(suffix):
                return name, ""
            qualifier = raw[: -len(suffix)]
            if raw.startswith("::") and not qualifier.startswith("::"):
                qualifier = "::"
            return name, qualifier
        name = _node_text(source, nxt)
        raw = _node_text(source, func)
        suffix = "::" + name
        if not raw.endswith(suffix):
            return name, ""
        qualifier = raw[: -len(suffix)]
        if raw.startswith("::") and not qualifier.startswith("::"):
            qualifier = "::"
        return name, qualifier
    raw = _node_text(source, func)
    name = raw.split("::")[-1]
    return name, raw if "::" in raw else ""


def _unwrap_call_func(func):
    """Unwrap call-target wrappers such as TS `await_expression` (`await f<T>(x)`),
    generic/instantiation wrappers, parentheses, and TS type assertions."""
    while func is not None:
        kind = func.type
        if kind == "generic_function":
            inner = func.child_by_field_name("function")
            if inner is None:
                break
            func = inner
            continue
        if kind == "template_function":
            inner = func.child_by_field_name("name")
            if inner is None:
                break
            func = inner
            continue
        if kind in {
            "await_expression",
            "instantiation_expression",
            "parenthesized_expression",
            "non_null_expression",
            "as_expression",
            "satisfies_expression",
        }:
            if not func.named_child_count:
                break
            func = func.named_child(0)
            continue
        if kind == "type_assertion":
            if not func.named_child_count:
                break
            func = func.named_child(func.named_child_count - 1)
            continue
        break
    return func


def _callee(walk: _Walker, func) -> tuple[str, str, str]:
    func = _unwrap_call_func(func)
    if func is None:
        return "", "", ""
    if func.type in {"identifier", "field_identifier", "property_identifier"}:
        return _node_text(walk.source, func), "", ""
    if func.type == "member_expression":
        prop = func.child_by_field_name("property")
        obj = func.child_by_field_name("object")
        name = _node_text(walk.source, prop) if prop is not None else ""
        receiver = ""
        if obj is not None and obj.type == "identifier":
            receiver = _node_text(walk.source, obj)
        elif obj is not None:
            receiver = _node_text(walk.source, obj)
        return name, receiver, ""
    if func.type == "field_expression":
        if walk.lang == "rust":
            name_node = func.child_by_field_name("field")
            value_node = func.child_by_field_name("value")
            name = _node_text(walk.source, name_node) if name_node is not None else _node_text(walk.source, func).split(".")[-1]
            receiver = _node_text(walk.source, value_node) if value_node is not None else ""
            return name, receiver, ""
        name_node = func.child_by_field_name("field") or func.child_by_field_name("name")
        scope = func.child_by_field_name("argument") or func.child_by_field_name("scope") or func.child_by_field_name("object")
        name = _node_text(walk.source, name_node) if name_node is not None else _node_text(walk.source, func).split(".")[-1]
        qualifier = _node_text(walk.source, scope) if scope is not None else ""
        receiver = qualifier.split("::")[-1].split(".")[-1] if qualifier else ""
        return name, receiver, qualifier
    if func.type in {"scoped_identifier", "qualified_identifier"}:
        name, qualifier = _split_qualified_call(walk.source, func)
        receiver = qualifier.split("::")[-1].split(".")[-1] if qualifier else ""
        return name, receiver, qualifier
    raw = _node_text(walk.source, func)
    return raw.split("::")[-1].split(".")[-1], "", raw if "::" in raw or "." in raw else ""


_LITERAL_SUFFIX = re.compile(r"^/(?:[A-Za-z0-9._~-]+)(?:/[A-Za-z0-9._~-]+)*$")
_SEGMENT = re.compile(r"^[A-Za-z0-9._~-]+$")


def _template_tail(source: bytes, node):
    """Return (static tail, substitution node) for one leading substitution."""
    if node is None or node.type != "template_string":
        return None
    parts = []
    for child in node.children:
        if child.type == "template_substitution":
            parts.append(("sub", child))
        elif child.type == "string_fragment":
            parts.append(("frag", child))
    if sum(1 for kind, _ in parts if kind == "sub") != 1:
        return None
    if not parts or parts[0][0] != "sub":
        return None
    tail = "".join(_node_text(source, child) for kind, child in parts if kind == "frag")
    tail = tail.split("?", 1)[0].split("#", 1)[0]
    sub = next(child for kind, child in parts if kind == "sub")
    return tail, sub


def _substitution_expr(node):
    for child in _named(node):
        return child
    return None


def _dependency_for_expr(walk: _Walker, expr) -> tuple[str, str] | None:
    """Return (exported name, relative spec or '') for one callee hop."""
    callee = ""
    if expr is None:
        return None
    if expr.type == "identifier":
        callee = walk.bindings.get(_node_text(walk.source, expr), "")
        if not callee:
            return None
    elif expr.type == "call_expression":
        func = _unwrap_call_func(expr.child_by_field_name("function"))
        if func is None or func.type != "identifier":
            return None
        callee = _node_text(walk.source, func)
    else:
        return None
    if callee in walk.imports:
        exported, spec = walk.imports[callee]
        if not spec.startswith("."):
            return None
        return exported, spec
    return callee, ""


def _record_partial_url(walk: _Walker, node, template, method: str) -> bool:
    found = _template_tail(walk.source, template)
    if found is None:
        return False
    tail, sub = found
    expr = _substitution_expr(sub)
    payload = {"method": method, "path_known": False, "base": "unresolved"}
    if _LITERAL_SUFFIX.fullmatch(tail):
        walk.add_site(
            node,
            site_kind="http_client",
            rule_id="http.js.client",
            resolution="candidate",
            expression_text=_node_text(walk.source, node),
            payload={**payload, "suffix": tail, "boundary": "literal_slash"},
            http_method=method,
            http_suffix=tail,
            http_boundary="literal_slash",
        )
        return True
    if _SEGMENT.fullmatch(tail):
        dep = _dependency_for_expr(walk, expr)
        if dep is None:
            return False
        name, spec = dep
        walk.add_site(
            node,
            site_kind="http_client",
            rule_id="http.js.client",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={**payload, "tail": tail, "normalizer": name, "boundary": "conditional_slash"},
            http_method=method,
            norm_name=name,
            norm_spec=spec,
            norm_tail=tail,
        )
        return True
    return False


def _slash_normalizer_fact(body, source: bytes) -> dict | None:
    """Recognize `endsWith("/") ? value : value + "/"` plus an optional empty return."""
    if body is None or body.type != "statement_block":
        return None
    empty = False
    slash = False
    for stmt in _named(body):
        if stmt.type == "if_statement" and _empty_input_return(stmt, source):
            empty = True
        if stmt.type == "return_statement" and _slash_ternary(stmt, source):
            slash = True
    if not slash:
        return None
    return {"empty_unseparated": empty}


def _empty_input_return(stmt, source: bytes) -> bool:
    cond = stmt.child_by_field_name("condition")
    cons = stmt.child_by_field_name("consequence")
    ident = _unwrapped(cond)
    if ident is None or ident.type != "unary_expression":
        return False
    inner = _named(ident)
    if len(inner) != 1 or inner[0].type != "identifier":
        return False
    name = _node_text(source, inner[0])
    ret = cons
    if ret is not None and ret.type != "return_statement":
        return False
    if ret is None:
        return False
    value = _named(ret)
    return len(value) == 1 and value[0].type == "identifier" and _node_text(source, value[0]) == name


def _slash_ternary(stmt, source: bytes) -> bool:
    expr = _named(stmt)
    if len(expr) != 1 or expr[0].type != "ternary_expression":
        return False
    tern = expr[0]
    cond = tern.child_by_field_name("condition") or (tern.named_child(0) if tern.named_child_count else None)
    if cond is None or cond.type != "call_expression":
        return False
    func = cond.child_by_field_name("function")
    if func is None or func.type != "member_expression":
        return False
    prop = func.child_by_field_name("property")
    if prop is None or _node_text(source, prop) != "endsWith":
        return False
    args = _named(cond.child_by_field_name("arguments"))
    if len(args) != 1 or _string_value(source, args[0]) != "/":
        return False
    receiver = func.child_by_field_name("object")
    if receiver is None or receiver.type != "identifier":
        return False
    recv = _node_text(source, receiver)
    parts = [child for child in tern.children if child.type in {"identifier", "template_string"}]
    if len(parts) != 2:
        return False
    if parts[0].type != "identifier" or _node_text(source, parts[0]) != recv:
        return False
    tail = _template_tail(source, parts[1])
    if tail is None or tail[0] != "/":
        return False
    inner = _substitution_expr(tail[1])
    return inner is not None and inner.type == "identifier" and _node_text(source, inner) == recv


def _unwrapped(node):
    while node is not None and node.type == "parenthesized_expression" and node.named_child_count:
        node = node.named_child(0)
    return node


def _collect_named_imports(root, source: bytes) -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}

    def walk(node) -> None:
        if node.type == "import_statement":
            spec = ""
            for child in _named(node):
                if child.type == "string":
                    spec = _string_value(source, child) or ""
            for spec_node in _import_specifiers(node):
                idents = [child for child in _named(spec_node) if child.type == "identifier"]
                if not idents:
                    continue
                exported = _node_text(source, idents[0])
                local = _node_text(source, idents[-1])
                found[local] = (exported, spec)
        for child in node.children:
            walk(child)

    walk(root)
    return found


def _import_specifiers(node) -> list:
    found = []

    def walk(current) -> None:
        if current.type == "import_specifier":
            found.append(current)
            return
        for child in current.children:
            walk(child)

    walk(node)
    return found


def _collect_const_calls(root, source: bytes) -> dict[str, str]:
    found: dict[str, str] = {}
    blocked: set[str] = set()

    def walk(node) -> None:
        if node.type == "assignment_expression":
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                blocked.add(_node_text(source, left))
        if node.type == "lexical_declaration":
            kind = _node_text(source, node).lstrip().split(" ", 1)[0]
            if kind == "const":
                for decl in _named(node):
                    if decl.type != "variable_declarator":
                        continue
                    name = decl.child_by_field_name("name")
                    value = decl.child_by_field_name("value")
                    if name is None or name.type != "identifier" or value is None:
                        continue
                    if value.type == "call_expression":
                        func = _unwrap_call_func(value.child_by_field_name("function"))
                        if func is not None and func.type == "identifier":
                            found[_node_text(source, name)] = _node_text(source, func)
        for child in node.children:
            walk(child)

    walk(root)
    for name in blocked:
        found.pop(name, None)
    return found


def _record_dispatch_table(walk: _Walker, node) -> bool:
    table, entries = _dispatch_entries(walk.source, node)
    if not table or not entries:
        return False
    for key, handler, entry in entries:
        text, absolute = handler
        walk.add_site(
            entry,
            site_kind="dispatch",
            rule_id="dispatch.table",
            resolution="candidate",
            expression_text=key,
            payload={
                "classification": "dispatch",
                "table": table,
                "handler": text,
                "handler_scope": walk.scope_labels(),
                "handler_absolute": absolute,
                "reason": "slash-keyed member dispatch; HTTP request-path lookup not established",
            },
            dispatch_key=key,
            handler_key=text,
        )
    return True


def _dispatch_entries(source: bytes, node):
    declarator = None
    for child in _named(node):
        if child.type == "init_declarator":
            declarator = child
            break
    if declarator is None:
        return "", []
    name_node = declarator.child_by_field_name("declarator")
    value = declarator.child_by_field_name("value")
    table = _leaf_name(source, name_node)
    if not table or value is None or value.type != "initializer_list":
        return "", []
    entries = []
    for item in _named(value):
        if item.type != "initializer_list":
            continue
        kids = _named(item)
        if not kids or kids[0].type != "string_literal":
            continue
        key = _string_value(source, kids[0]) or ""
        if not key.startswith("/") or not _LITERAL_SUFFIX.fullmatch(key):
            continue
        handler = _member_pointer(source, item)
        if handler is None:
            continue
        entries.append((key, handler, item))
    return table, entries


def _leaf_name(source: bytes, node) -> str:
    if node is None:
        return ""
    if node.type in {"identifier", "field_identifier", "type_identifier"}:
        return _node_text(source, node)
    if node.type == "qualified_identifier":
        name = node.child_by_field_name("name")
        return _node_text(source, name) if name is not None else ""
    found = ""
    for child in node.children:
        if child.type in {"identifier", "field_identifier"}:
            found = _node_text(source, child)
    return found


def _member_pointer(source: bytes, node) -> tuple[str, bool] | None:
    found: tuple[str, bool] | None = None

    def walk(current) -> None:
        nonlocal found
        if found is not None:
            return
        if current.type == "pointer_expression":
            target = current.named_child(0) if current.named_child_count else None
            if target is not None and target.type == "qualified_identifier":
                text = _qualified_name(source, target)
                if text and "placeholders" not in text:
                    absolute = bool(target.child_count and target.child(0).type == "::")
                    found = (text, absolute)
                    return
        for child in current.children:
            walk(child)

    walk(node)
    return found


def _cpp_param_key(source: bytes, declarator) -> str | None:
    """Parameter structure with declared names removed. None means uncertain."""
    fn_decl = _unwrap_fn_declarator(declarator)
    if fn_decl is None:
        return None
    params = None
    quals: list[str] = []
    for child in fn_decl.children:
        if child.type == "parameter_list":
            params = child
        elif child.type in {"type_qualifier", "ref_qualifier"}:
            quals.append(_node_text(source, child))
    if params is None:
        return None
    body = _cpp_type_structure(source, params)
    if body is None:
        return None
    template = _cpp_template_suffix(source, fn_decl)
    if template is None:
        return None
    key = body + template
    if quals:
        key += " " + "".join(quals)
    return key


def _cpp_template_suffix(source: bytes, declarator) -> str | None:
    """Return function leaf template arguments, '' when absent, or None when uncertain.

    Class-scope template arguments (e.g. ``Box<T>::get``) are intentionally ignored so
    out-of-line method definitions match their in-class declaration ``param_key``.
    """
    leaf = declarator.child_by_field_name("declarator")
    while leaf is not None and leaf.type in {
        "pointer_declarator",
        "reference_declarator",
        "parenthesized_declarator",
    }:
        leaf = leaf.child_by_field_name("declarator") or (
            leaf.named_child(0) if leaf.named_child_count else None
        )
    while leaf is not None and leaf.type == "qualified_identifier":
        leaf = leaf.child_by_field_name("name")
    if leaf is not None and leaf.type == "template_function":
        args = leaf.child_by_field_name("arguments")
        if args is not None:
            return _cpp_type_structure(source, args)
    return ""


def _cpp_type_structure(source: bytes, node) -> str | None:
    kind = node.type
    if kind == "identifier":
        return ""
    if kind in {"*", "&", "&&", "::", "(", ")", "[", "]", "<", ">", ",", ";"}:
        return ""
    if kind in {
        "type_qualifier",
        "primitive_type",
        "type_identifier",
        "namespace_identifier",
        "number_literal",
        "placeholder_type_specifier",
        "sized_type_specifier",
        "decltype",
    }:
        return _node_text(source, node)
    if kind in {"pointer_declarator", "abstract_pointer_declarator"}:
        inner = _cpp_join(source, node)
        return None if inner is None else "*" + inner
    if kind in {"reference_declarator", "abstract_reference_declarator"}:
        raw = _node_text(source, node).lstrip()
        if raw.startswith("&&"):
            op = "&&"
        elif raw.startswith("&"):
            op = "&"
        else:
            return None
        inner = _cpp_join(source, node)
        return None if inner is None else op + inner
    if kind == "variadic_declarator":
        return "..."
    if kind == "array_declarator":
        inner = _cpp_join(source, node)
        return None if inner is None else inner + "[]"
    if kind in {
        "parameter_list",
        "template_argument_list",
        "parameter_declaration",
        "optional_parameter_declaration",
        "variadic_parameter_declaration",
        "type_descriptor",
        "qualified_identifier",
        "template_type",
        "parenthesized_declarator",
        "function_declarator",
        "abstract_function_declarator",
    }:
        inner = _cpp_join(source, node)
        if inner is None:
            return None
        if kind == "parameter_list":
            return "(" + inner + ")"
        if kind == "template_argument_list":
            return "<" + inner + ">"
        return inner
    return None


def _cpp_join(source: bytes, node) -> str | None:
    default_val = (
        node.child_by_field_name("default_value")
        if node.type == "optional_parameter_declaration"
        else None
    )
    parts: list[str] = []
    for child in node.children:
        if child.type in {"(", ")", "[", "]", "<", ">", ",", ";", "comment"}:
            continue
        if node.type == "optional_parameter_declaration" and (
            child.type == "=" or (default_val is not None and child == default_val)
        ):
            continue
        if child.type == "::":
            parts.append("::")
            continue
        part = _cpp_type_structure(source, child)
        if part is None:
            return None
        if part:
            parts.append(part)
    if node.type in {"parameter_list", "template_argument_list"}:
        kept = []
        for child in _named(node):
            part = _cpp_type_structure(source, child)
            if part is None:
                return None
            kept.append(part)
        return ",".join(kept)
    return "".join(parts)


def _qualified_name(source: bytes, node) -> str:
    parts = []
    for child in node.children:
        if child.type == "::":
            continue
        if child.type in {"namespace_identifier", "identifier", "type_identifier", "field_identifier"}:
            parts.append(_node_text(source, child))
        elif child.type == "qualified_identifier":
            nested = _qualified_name(source, child)
            if nested:
                parts.append(nested)
    return "::".join(parts)


def _note_http_tables(walk: _Walker, body) -> None:
    if body is None:
        return
    urls: set[str] = set()

    def walk_node(current) -> None:
        if current.type in {"declaration", "init_declarator"}:
            name = ""
            value = None
            if current.type == "init_declarator":
                name = _leaf_name(walk.source, current.child_by_field_name("declarator"))
                value = current.child_by_field_name("value")
            else:
                for child in _named(current):
                    if child.type == "init_declarator":
                        name = _leaf_name(walk.source, child.child_by_field_name("declarator"))
                        value = child.child_by_field_name("value")
            if name and _is_get_url_call(walk.source, value):
                urls.add(name)
        if current.type == "call_expression":
            func = current.child_by_field_name("function")
            args = current.child_by_field_name("arguments")
            if func is not None and func.type in {"field_expression", "qualified_identifier"}:
                field = func.child_by_field_name("field") or func.child_by_field_name("name")
                obj = func.child_by_field_name("argument") or func.child_by_field_name("scope")
                if field is not None and _node_text(walk.source, field) == "find" and obj is not None:
                    table = _leaf_name(walk.source, obj)
                    arg = _named(args)[0] if args is not None and _named(args) else None
                    if table and _uses_request_url(walk.source, arg, urls):
                        walk.http_tables.add(table)
        for child in current.children:
            walk_node(child)

    walk_node(body)


def _is_get_url_call(source: bytes, node) -> bool:
    if node is None or node.type != "call_expression":
        return False
    func = node.child_by_field_name("function")
    if func is None or func.type not in {"field_expression", "qualified_identifier"}:
        return False
    field = func.child_by_field_name("field") or func.child_by_field_name("name")
    return field is not None and _node_text(source, field) == "getUrl"


def _uses_request_url(source: bytes, node, urls: set[str]) -> bool:
    if node is None:
        return False
    if node.type == "identifier" and _node_text(source, node) in urls:
        return True
    return _is_get_url_call(source, node)


def _maybe_http(walk, node, name, receiver, lower, arg_nodes, values) -> bool:
    if walk.lang == "rust":
        return False
    if lower not in _HTTP_METHODS and name != "fetch":
        return False
    if name == "fetch":
        arg0 = arg_nodes[0] if arg_nodes else None
        target = values[0] if values else None
        if target is None and arg0 is not None:
            target = _eval_url_template(walk, arg0)
        method = _object_method(walk, arg_nodes[1]) if len(arg_nodes) >= 2 else None
        path, host = _split_url(target or "")
        if path:
            walk.add_site(
                node,
                site_kind="http_client",
                rule_id="http.js.client",
                resolution="candidate",
                expression_text=_node_text(walk.source, node),
                payload={"method": method, "path": path, "host": host, "path_known": True},
                http_method=method,
                http_path=path,
                http_rev=path[::-1],
            )
            return True
        if arg0 is not None and arg0.type == "template_string" and _record_partial_url(walk, node, arg0, method):
            return True
        walk.add_site(
            node,
            site_kind="http_client",
            rule_id="http.js.client",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={"reason": "dynamic url", "path_known": False},
        )
        return True
    arg0 = arg_nodes[0] if arg_nodes else None
    path_value = values[0] if values else None
    if path_value is None and arg0 is not None and walk.lang in {"javascript", "typescript", "tsx"}:
        path_value = _eval_url_template(walk, arg0)
    path, host = _split_url(path_value or "")
    receiver_name = receiver.split(".")[-1]
    is_route = receiver_name in _ROUTE_RECEIVERS and path.startswith("/")
    is_client = receiver_name in _CLIENT_RECEIVERS and bool(path)
    if not is_route and not is_client:
        return False
    method = lower.upper()
    handler = ""
    if len(arg_nodes) >= 2 and arg_nodes[1].type == "identifier":
        handler = _node_text(walk.source, arg_nodes[1])
    kind = "http_route" if is_route else "http_client"
    rule = "http.cpp.method" if walk.lang == "cpp" else ("http.js.route" if is_route else "http.js.client")
    walk.add_site(
        node,
        site_kind=kind,
        rule_id=rule,
        resolution="candidate",
        expression_text=_node_text(walk.source, node),
        payload={"method": method, "path": path, "host": host, "handler": handler, "path_known": True},
        http_method=method,
        http_path=path,
        http_rev=path[::-1],
        handler_key=handler or None,
    )
    _walk_args(walk, arg_nodes)
    return True


def _walk_args(walk: _Walker, arg_nodes) -> None:
    for arg in arg_nodes:
        walk.visit(arg)


def _object_method(walk: _Walker, node) -> str | None:
    if node.type != "object":
        return None
    for child in _named(node):
        if child.type != "pair":
            continue
        key = child.child_by_field_name("key")
        value = child.child_by_field_name("value")
        if key is not None and _node_text(walk.source, key) == "method":
            literal = walk.eval_expr(value)
            if literal:
                return literal.upper()
    return None


def _normalize_http_path(path: str) -> str:
    """Normalize an HTTP path shared across JS/TS, C++, and Rust/axum.

    Treats `:param`, `{param}`, `*rest`, and `{*rest}` segments as `{}`.
    """
    clean = path.split("?", 1)[0].split("#", 1)[0]
    parts: list[str] = []
    for seg in clean.split("/"):
        if seg.startswith(":") or seg.startswith("*") or (seg.startswith("{") and seg.endswith("}")):
            parts.append("{}")
        else:
            parts.append(seg)
    normalized = "/".join(parts)
    while "//" in normalized:
        normalized = normalized.replace("//", "/")
    if len(normalized) > 1 and normalized.endswith("/"):
        normalized = normalized[:-1]
    return normalized


def _join_http_paths(prefix: str, child: str) -> str:
    """Join a nest prefix and child path, returning a normalized HTTP path."""
    pref = (prefix or "").split("?", 1)[0].split("#", 1)[0]
    ch = (child or "").split("?", 1)[0].split("#", 1)[0]
    if not pref or pref == "/":
        combined = ch or "/"
    elif not ch or ch == "/":
        combined = pref
    else:
        combined = pref.rstrip("/") + "/" + ch.lstrip("/")
    if not combined.startswith("/"):
        combined = "/" + combined
    return _normalize_http_path(combined) or "/"


def _split_url(value: str) -> tuple[str, str | None]:
    if not value:
        return "", None
    host = None
    path = value.split("?", 1)[0].split("#", 1)[0]
    if path.startswith("http://") or path.startswith("https://"):
        rest = path.split("://", 1)[1]
        slash = rest.find("/")
        if slash < 0:
            return "/", rest
        host = rest[:slash]
        path = rest[slash:]
    path = _normalize_http_path(path)
    if path and not path.startswith("/") and host is None:
        return "", None
    return path or "/", host


def _eval_url_template(walk: _Walker, node) -> str | None:
    """Evaluate a JS/TS parameterized URL template or `+` chain with a static path prefix.

    Leading-substitution templates like `` `${base}/getheight` `` return None so
    the existing partial-suffix extractor handles them unchanged.
    """
    if node is None:
        return None
    if node.type in {"template_string", "template_literal"}:
        parts: list[tuple[str, object]] = []
        for child in node.children:
            if child.type in {"template_substitution", "substitution"}:
                parts.append(("sub", child))
            elif child.type in {"string_fragment", "template_content"}:
                parts.append(("frag", child))
        if not parts or parts[0][0] != "frag":
            return None
        first_text = _node_text(walk.source, parts[0][1])
        if not (
            first_text.startswith("/")
            or first_text.startswith("http://")
            or first_text.startswith("https://")
        ):
            return None
        return _assemble_url_pieces(
            walk,
            [
                ("lit", _node_text(walk.source, item))
                if kind == "frag"
                else ("expr", _substitution_expr(item))
                for kind, item in parts
            ],
        )
    if node.type == "binary_expression":
        operands = _flatten_plus(walk.source, node)
        if not operands:
            return None
        first_lit = walk.eval_expr(operands[0])
        if not first_lit or not (
            first_lit.startswith("/")
            or first_lit.startswith("http://")
            or first_lit.startswith("https://")
        ):
            return None
        pieces: list[tuple[str, object]] = []
        for op in operands:
            lit = walk.eval_expr(op)
            if lit is not None:
                pieces.append(("lit", lit))
            else:
                pieces.append(("expr", op))
        return _assemble_url_pieces(walk, pieces)
    return None


def _flatten_plus(source: bytes, node) -> list | None:
    if node is None:
        return None
    if node.type == "binary_expression":
        op = node.child_by_field_name("operator")
        if op is None or _node_text(source, op) != "+":
            return None
        left = _flatten_plus(source, node.child_by_field_name("left"))
        right = _flatten_plus(source, node.child_by_field_name("right"))
        if left is None or right is None:
            return None
        return left + right
    return [node]


def _assemble_url_pieces(walk: _Walker, pieces: list[tuple[str, object]]) -> str | None:
    resolved: list[tuple[str, str | None]] = []
    for kind, item in pieces:
        if kind == "lit":
            resolved.append(("lit", str(item)))
        else:
            val = walk.eval_expr(item)
            if val is not None:
                resolved.append(("lit", val))
            else:
                resolved.append(("dyn", None))
    out: list[str] = []
    in_query = False
    for idx, (kind, text) in enumerate(resolved):
        if kind == "lit" and text is not None:
            if not in_query:
                if "?" in text or "#" in text:
                    cut = min(
                        (pos for pos in (text.find("?"), text.find("#")) if pos >= 0),
                    )
                    out.append(text[:cut])
                    in_query = True
                else:
                    out.append(text)
            continue
        if in_query:
            continue
        so_far = "".join(out)
        if not so_far.endswith("/"):
            return None
        nxt_text = ""
        for n_kind, n_val in resolved[idx + 1 :]:
            if n_kind == "lit" and n_val:
                nxt_text = n_val
                break
            if n_kind == "dyn":
                return None
        if nxt_text and not nxt_text.startswith(("/", "?", "#")):
            return None
        out.append("{}")
    return "".join(out) or None


def _maybe_process(walk, node, lower, arg_nodes, values) -> bool:
    if lower in _SHELL_NAMES:
        walk.add_site(
            node,
            site_kind="process_spawn",
            rule_id="proc.js.spawn",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={"reason": "shell string is not interpreted"},
        )
        return True
    if lower not in _SPAWN_NAMES:
        return False
    exe = values[0] if values else None
    if not exe:
        walk.add_site(
            node,
            site_kind="process_spawn",
            rule_id="proc.js.spawn",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={"reason": "dynamic executable"},
        )
        return True
    args: list[str] = []
    if len(arg_nodes) >= 2:
        literals = _array_literals(walk, arg_nodes[1])
        if literals is None:
            walk.add_site(
                node,
                site_kind="process_spawn",
                rule_id="proc.js.spawn",
                resolution="unresolved",
                expression_text=_node_text(walk.source, node),
                payload={"reason": "dynamic arguments", "exe": Path(exe).name},
                exec_id=Path(exe).name,
            )
            return True
        args = literals
    exec_id = Path(exe).name
    walk.add_site(
        node,
        site_kind="process_spawn",
        rule_id="proc.js.spawn",
        resolution="candidate",
        expression_text=_node_text(walk.source, node),
        payload={"exe": exec_id, "args": args},
        exec_id=exec_id,
        exec_args_norm=" ".join(args),
    )
    return True


def _array_literals(walk: _Walker, node) -> list[str] | None:
    if node is None or node.type not in {"array", "array_expression"}:
        return None
    out = []
    for child in _named(node):
        value = walk.eval_expr(child)
        if value is None:
            return None
        out.append(value)
    return out


def _maybe_net(walk, node, lower, receiver, arg_nodes, values) -> bool:
    role = None
    if lower in _LISTEN_NAMES:
        role = "listen"
    elif lower in _CONNECT_NAMES:
        role = "connect"
    else:
        return False
    host, port, wildcard = _endpoint(walk, arg_nodes, values)
    if port is None:
        walk.add_site(
            node,
            site_kind="net_listen" if role == "listen" else "net_connect",
            rule_id="net.listen" if role == "listen" else "net.connect",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={"role": role, "reason": "dynamic endpoint"},
            net_role=role,
        )
        return True
    kind = "net_listen" if role == "listen" else "net_connect"
    walk.add_site(
        node,
        site_kind=kind,
        rule_id="net.listen" if role == "listen" else "net.connect",
        resolution="candidate",
        expression_text=_node_text(walk.source, node),
        payload={"role": role, "host": host, "port": port, "wildcard": wildcard},
        net_host=host,
        net_port=port,
        net_role=role,
        net_wildcard=1 if wildcard else 0,
    )
    _ = receiver
    return True


def _endpoint(walk, arg_nodes, values) -> tuple[str | None, int | None, bool]:
    host = None
    port = None
    if arg_nodes and arg_nodes[0].type == "object":
        for child in _named(arg_nodes[0]):
            if child.type != "pair":
                continue
            key = child.child_by_field_name("key")
            value = child.child_by_field_name("value")
            if key is None:
                continue
            key_text = _node_text(walk.source, key)
            literal = walk.eval_expr(value)
            if key_text == "port" and literal and literal.isdigit():
                port = int(literal)
            if key_text == "host" and literal:
                host = literal
    elif values:
        first = values[0] or ""
        if first.isdigit():
            port = int(first)
            if len(values) > 1 and values[1]:
                host = values[1]
        elif ":" in first and first.rsplit(":", 1)[-1].isdigit():
            host, _, port_s = first.rpartition(":")
            port = int(port_s)
        elif len(values) > 1 and values[1] and str(values[1]).isdigit():
            host = first or None
            port = int(values[1])
    wildcard = host in {"0.0.0.0", "::", "[::]"}
    return host, port, wildcard


def _maybe_rpc_write(walk, node, name, receiver, values) -> bool:
    if name != "write" or "stdin" not in receiver:
        return False
    command = values[0] if values else None
    if not command or not _command_token(command):
        walk.add_site(
            node,
            site_kind="rpc_send",
            rule_id="rpc.send",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={"reason": "dynamic stdin command"},
        )
        return True
    walk.add_site(
        node,
        site_kind="rpc_send",
        rule_id="rpc.send",
        resolution="candidate",
        expression_text=_node_text(walk.source, node),
        payload={"command": command},
        rpc_command=command,
    )
    return True


def _command_token(value: str) -> bool:
    if not value or len(value) > 64 or any(ch.isspace() for ch in value):
        return False
    return value[0].isalpha() or value.startswith("--")


def _rust_bare_type(source: bytes, node) -> str:
    if node is None:
        return "<impl>"
    while node.type == "generic_type":
        inner = node.child_by_field_name("type")
        if inner is None:
            break
        node = inner
    if node.type == "type_identifier":
        return _node_text(source, node)
    if node.type == "scoped_type_identifier":
        path = node.child_by_field_name("path")
        name = node.child_by_field_name("name")
        if name is not None:
            prefix = _rust_bare_type(source, path) if path is not None else ""
            leaf = _node_text(source, name)
            if prefix and prefix != "<impl>":
                return f"{prefix}::{leaf}"
            raw = _node_text(source, node).lstrip()
            return f"::{leaf}" if raw.startswith("::") else leaf
    text = _node_text(source, node)
    return text.split("<", 1)[0].strip() or "<impl>"


def _rust_impl_name(source: bytes, node) -> tuple[str, str | None]:
    full = _rust_bare_type(source, node)
    if "::" in full:
        bare = full.rsplit("::", 1)[-1].strip() or full
        return bare, full if full != bare else None
    return full, None


def _rust_has_self_param(node) -> bool:
    params = node.child_by_field_name("parameters")
    if params is None:
        return False
    for child in _named(params):
        if child.type == "self_parameter":
            return True
        if child.type == "parameter":
            pattern = child.child_by_field_name("pattern")
            if pattern is not None and pattern.type == "self":
                return True
    return False


def _rust_fn_kind(walk: _Walker, node) -> str:
    if walk.scope and walk.scope[-1][0] in {"impl", "trait"}:
        return "method" if _rust_has_self_param(node) else "associated_function"
    return "function"


def _current_impl_meta(walk: _Walker) -> tuple[str | None, str | None, str | None]:
    if walk.scope and walk.scope[-1][0] == "impl" and walk._impl_meta:
        return walk._impl_meta[-1]
    return None, None, None


def _rust_is_tauri_command(walk: _Walker, node) -> bool:
    sib = node.prev_sibling
    while sib is not None and sib.type in {"attribute_item", "line_comment", "block_comment"}:
        if sib.type == "attribute_item":
            for child in _named(sib):
                if child.type != "attribute":
                    continue
                kids = _named(child)
                if not kids:
                    continue
                head = kids[0]
                if head.type == "scoped_identifier":
                    text = _node_text(walk.source, head).strip()
                    if text.startswith("::"):
                        text = text[2:]
                    if text == "tauri::command":
                        return True
                elif head.type == "identifier":
                    if _node_text(walk.source, head).strip() in walk.rust_tauri_command_names:
                        return True
        sib = sib.prev_sibling
    return False


def _rust_return_type_mentions_router(source: bytes, fn_node) -> bool:
    ret = fn_node.child_by_field_name("return_type")
    if ret is None:
        return False
    return "Router" in _node_text(source, ret)


def _mark_rust_return_chain_sites(walk: _Walker, body, router_vars: dict[str, list[SiteRec]]) -> None:
    if body is None or body.type != "block":
        return
    targets: list = []
    # Tail expression of the block (last named child that is an expression, not a statement).
    named_children = _named(body)
    if named_children:
        last = named_children[-1]
        if last.type not in {
            "let_declaration",
            "expression_statement",
            "empty_statement",
            "function_item",
            "struct_item",
            "enum_item",
            "impl_item",
            "mod_item",
            "use_declaration",
            "const_item",
            "static_item",
            "type_item",
            "trait_item",
        }:
            targets.append(last)

    def collect_returns(cur) -> None:
        if cur.type in {"function_item", "closure_expression"}:
            return
        if cur.type == "return_expression":
            kids = _named(cur)
            if kids:
                targets.append(kids[0])
            return
        for ch in cur.children:
            collect_returns(ch)

    collect_returns(body)

    seen_ids: set[int] = set()
    for expr in targets:
        node = _unwrap_rust_expr(expr)
        if node is None:
            continue
        matched: list[SiteRec] = []
        if node.type == "identifier":
            matched = router_vars.get(_node_text(walk.source, node), [])
        else:
            matched = walk._expr_router_sites.get((node.start_byte, node.end_byte), [])
        for site in matched:
            if id(site) not in seen_ids:
                seen_ids.add(id(site))
                site.payload["in_return_chain"] = True


def _handle_rust_fn(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else ""
    params = _params_of(walk.source, node)
    body = node.child_by_field_name("body")
    kind = _rust_fn_kind(walk, node)
    impl_trait, impl_trait_path, impl_type_path = _current_impl_meta(walk)
    symbol_id = walk.add_symbol(
        node,
        kind=kind,
        name=name or "<anonymous>",
        params=params,
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def" if body is not None else "declaration",
        impl_trait=impl_trait,
        impl_trait_path=impl_trait_path,
        impl_type_path=impl_type_path,
    )
    if name and _rust_is_tauri_command(walk, node):
        walk.add_site(
            node,
            site_kind="ipc_handler",
            rule_id="ipc.tauri.handler",
            resolution="candidate",
            expression_text=name,
            enclosing_symbol_id=symbol_id,
            handler_symbol_id=symbol_id,
            handler_key=name,
            rpc_command=name,
            payload={"command": name, "registration": "unregistered"},
        )
    if name == "main" and body is not None:
        stem = Path(walk.path).stem
        walk.add_site(
            node,
            site_kind="process_entry",
            rule_id="proc.entry",
            resolution="resolved",
            expression_text=name,
            payload={"stem": stem},
            exec_id=None if stem.lower() in _GENERIC_STEMS else stem,
        )
    walk.scope.append((kind, name or symbol_id))
    router_vars: dict[str, list[SiteRec]] = {}
    walk._fn_router_vars.append(router_vars)
    walk._fn_returns_router.append(_rust_return_type_mentions_router(walk.source, node))
    try:
        walk.with_function(symbol_id, body)
        _mark_rust_return_chain_sites(walk, body, router_vars)
    finally:
        walk._fn_returns_router.pop()
        walk._fn_router_vars.pop()
        walk.scope.pop()
    return True


def _handle_rust_fn_sig(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else ""
    params = _params_of(walk.source, node)
    walk.add_symbol(
        node,
        kind=_rust_fn_kind(walk, node),
        name=name or "<anonymous>",
        params=params,
        signature=_norm(_node_text(walk.source, node)),
        role="declaration",
    )
    return True


def _handle_rust_impl(walk: _Walker, node) -> bool:
    type_node = node.child_by_field_name("type")
    name, impl_type_path = _rust_impl_name(walk.source, type_node)
    trait_node = node.child_by_field_name("trait")
    if trait_node is not None:
        impl_trait, impl_trait_path = _rust_impl_name(walk.source, trait_node)
        header = _norm(_node_text(walk.source, node).split("{", 1)[0])
        walk.add_site(
            node,
            site_kind="rust_impl",
            rule_id="rust.impl_trait",
            resolution="candidate",
            expression_text=header,
            payload={
                "type": name,
                "type_path": impl_type_path,
                "trait": impl_trait,
                "trait_path": impl_trait_path,
                "scope": walk.scope_labels(),
            },
        )
    else:
        impl_trait, impl_trait_path = None, None
    body = node.child_by_field_name("body")
    walk.scope.append(("impl", name))
    walk._impl_meta.append((impl_trait, impl_trait_path, impl_type_path))
    try:
        if body is not None:
            walk.visit(body)
    finally:
        walk._impl_meta.pop()
        walk.scope.pop()
    return True


def _handle_rust_struct(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    walk.add_symbol(
        node,
        kind="struct",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def",
    )
    return False


def _handle_rust_trait(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    walk.add_symbol(
        node,
        kind="trait",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def",
    )
    body = node.child_by_field_name("body")
    if body is not None:
        walk.with_scope("trait", name, node, body)
    return True


def _handle_rust_enum(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    walk.add_symbol(
        node,
        kind="enum",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def",
    )
    body = node.child_by_field_name("body")
    if body is not None:
        walk.with_scope("enum", name, node, body)
    return True


def _handle_rust_enum_variant(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    walk.add_symbol(
        node,
        kind="variant",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node)),
        role="decl_and_def",
    )
    return True


def _rust_has_path_attr(source: bytes, node) -> bool:
    sib = node.prev_sibling
    while sib is not None and sib.type in {"attribute_item", "line_comment", "block_comment"}:
        if sib.type == "attribute_item":
            for child in _named(sib):
                if child.type == "attribute":
                    kids = _named(child)
                    if kids and kids[0].type == "identifier" and _node_text(source, kids[0]) == "path":
                        return True
        sib = sib.prev_sibling
    return False


def _handle_rust_mod(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    body = node.child_by_field_name("body")
    walk.add_symbol(
        node,
        kind="module",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def" if body is not None else "declaration",
        path_attr=body is None and _rust_has_path_attr(walk.source, node),
    )
    if body is not None:
        walk.with_scope("module", name, node, body)
    return True


def _handle_rust_type(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    impl_trait, impl_trait_path, impl_type_path = _current_impl_meta(walk)
    walk.add_symbol(
        node,
        kind="type_alias",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node)),
        role="decl_and_def",
        impl_trait=impl_trait,
        impl_trait_path=impl_trait_path,
        impl_type_path=impl_type_path,
    )
    return True


def _handle_rust_const(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    value = node.child_by_field_name("value")
    impl_trait, impl_trait_path, impl_type_path = _current_impl_meta(walk)
    walk.add_symbol(
        node,
        kind="const",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node)),
        role="decl_and_def" if value is not None else "declaration",
        impl_trait=impl_trait,
        impl_trait_path=impl_trait_path,
        impl_type_path=impl_type_path,
    )
    return True


def _handle_rust_static(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    walk.add_symbol(
        node,
        kind="static",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node)),
        role="decl_and_def",
    )
    return True


def _handle_rust_union(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    walk.add_symbol(
        node,
        kind="union",
        name=name,
        params="",
        signature=_norm(_node_text(walk.source, node).split("{", 1)[0]),
        role="decl_and_def",
    )
    return True


def _rust_path_segments(source: bytes, node) -> list[str]:
    if node is None:
        return []
    if node.type == "scoped_identifier":
        path_node = node.child_by_field_name("path")
        name_node = node.child_by_field_name("name")
        if path_node is None:
            head = ["::"] if _node_text(source, node).lstrip().startswith("::") else []
        else:
            head = _rust_path_segments(source, path_node)
        tail = [_node_text(source, name_node)] if name_node is not None else []
        return head + tail
    text = _node_text(source, node).strip()
    return [text] if text else []


def _collect_rust_use(
    source: bytes, node, prefix: list[str]
) -> list[tuple[list[str], dict | None, bool]]:
    if node is None:
        return []
    kind = node.type
    if kind == "scoped_identifier":
        path_node = node.child_by_field_name("path")
        name_node = node.child_by_field_name("name")
        if path_node is None:
            extra = ["::"] if _node_text(source, node).lstrip().startswith("::") else []
        else:
            extra = _rust_path_segments(source, path_node)
        leaf = _node_text(source, name_node).strip() if name_node is not None else ""
        if not leaf:
            return []
        return [(prefix + extra, {"exported": leaf, "local": leaf}, False)]
    if kind in {"identifier", "crate", "self", "super"}:
        leaf = _node_text(source, node).strip()
        if not leaf:
            return []
        if leaf == "self":
            local = (
                prefix[-1]
                if prefix and prefix[-1] not in {"::", "crate", "self", "super"}
                else "self"
            )
            return [(list(prefix), {"exported": "self", "local": local}, False)]
        return [(list(prefix), {"exported": leaf, "local": leaf}, False)]
    if kind == "use_as_clause":
        path_node = node.child_by_field_name("path")
        alias_node = node.child_by_field_name("alias")
        alias = _node_text(source, alias_node).strip() if alias_node is not None else ""
        segs = _rust_path_segments(source, path_node)
        if not segs or not alias:
            return []
        if segs == ["self"]:
            return [(list(prefix), {"exported": "self", "local": alias}, False)]
        return [(prefix + segs[:-1], {"exported": segs[-1], "local": alias}, False)]
    if kind == "use_wildcard":
        kids = _named(node)
        extra = _rust_path_segments(source, kids[0]) if kids else []
        return [(prefix + extra, None, True)]
    if kind == "use_list":
        out: list[tuple[list[str], dict | None, bool]] = []
        for child in _named(node):
            out.extend(_collect_rust_use(source, child, prefix))
        return out
    if kind == "scoped_use_list":
        path_node = node.child_by_field_name("path")
        list_node = node.child_by_field_name("list")
        if path_node is not None:
            extra = _rust_path_segments(source, path_node)
        else:
            extra = ["::"] if _node_text(source, node).lstrip().startswith("::") else []
        return _collect_rust_use(source, list_node, prefix + extra)
    return []


def _handle_rust_use(walk: _Walker, node) -> bool:
    arg = node.child_by_field_name("argument")
    if arg is None:
        return True
    reexport = any(
        child.type == "visibility_modifier" and _node_text(walk.source, child).lstrip().startswith("pub")
        for child in _named(node)
    )
    entries = _collect_rust_use(walk.source, arg, [])
    grouped: dict[tuple[tuple[str, ...], bool], list[dict]] = {}
    order: list[tuple[tuple[str, ...], bool]] = []
    for path_segs, item, is_glob in entries:
        key = (tuple(path_segs), is_glob)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        if item is not None:
            grouped[key].append(item)
    scope = walk.scope_labels()
    expr = _node_text(walk.source, node)
    for key in order:
        path_tuple, is_glob = key
        payload: dict = {
            "lang": "rust",
            "path": list(path_tuple),
            "names": grouped[key],
            "glob": is_glob,
        }
        if reexport:
            payload["reexport"] = True
        if scope:
            payload["scope"] = scope
        walk.add_site(
            node,
            site_kind="import",
            rule_id="bind.import",
            resolution="unresolved" if path_tuple and path_tuple[0] == "::" else "candidate",
            expression_text=expr,
            payload=payload,
        )
    return True


def _handle_rust_macro(walk: _Walker, node) -> bool:
    name_node = node.child_by_field_name("name")
    name = _node_text(walk.source, name_node) if name_node is not None else "<anonymous>"
    header = re.split(r"[\{\(\[]", _node_text(walk.source, node), maxsplit=1)[0]
    walk.add_symbol(
        node,
        kind="macro",
        name=name,
        params="",
        signature=_norm(header),
        role="decl_and_def",
    )
    return True


def _collect_js_tauri_imports(root, source: bytes) -> tuple[set[str], set[str], set[str]]:
    """Collect JS/TS local bindings imported from Tauri API packages."""
    invoke_locals: set[str] = set()
    core_namespaces: set[str] = set()
    root_namespaces: set[str] = set()

    def walk(node) -> None:
        if node.type == "import_statement":
            raw = _node_text(source, node).lstrip()
            if not raw.startswith("import type "):
                source_node = node.child_by_field_name("source")
                spec = _string_value(source, source_node) or ""
                if spec in _TAURI_CORE_SPECS or spec == _TAURI_BARREL_SPEC:
                    for child in _named(node):
                        if child.type != "import_clause":
                            continue
                        for item in _named(child):
                            if item.type == "identifier":
                                local = _node_text(source, item)
                                if spec in _TAURI_CORE_SPECS:
                                    core_namespaces.add(local)
                                else:
                                    root_namespaces.add(local)
                            elif item.type == "namespace_import":
                                idents = [c for c in _named(item) if c.type == "identifier"]
                                if idents:
                                    local = _node_text(source, idents[-1])
                                    if spec in _TAURI_CORE_SPECS:
                                        core_namespaces.add(local)
                                    else:
                                        root_namespaces.add(local)
                            elif item.type == "named_imports":
                                for spec_node in _import_specifiers(item):
                                    idents = [c for c in _named(spec_node) if c.type == "identifier"]
                                    if not idents:
                                        continue
                                    exported = _node_text(source, idents[0])
                                    local = _node_text(source, idents[-1])
                                    if exported == "invoke":
                                        invoke_locals.add(local)
                                    elif spec == _TAURI_BARREL_SPEC and exported in {"tauri", "core"}:
                                        core_namespaces.add(local)
        for child in node.children:
            walk(child)

    walk(root)
    return invoke_locals, core_namespaces, root_namespaces


def _collect_rust_tauri_imports(root, source: bytes) -> tuple[set[str], set[str]]:
    """Collect Rust local names imported from `tauri::command` and `tauri::generate_handler`."""
    command_names: set[str] = set()
    gen_handler_names: set[str] = set()

    def walk(node) -> None:
        if node.type == "use_declaration":
            arg = node.child_by_field_name("argument")
            if arg is not None:
                for path_segs, item, is_glob in _collect_rust_use(source, arg, []):
                    segs = [s for s in path_segs if s != "::"]
                    if segs == ["tauri"]:
                        if is_glob:
                            command_names.add("command")
                            gen_handler_names.add("generate_handler")
                        elif item is not None:
                            exported = item.get("exported") or ""
                            local = item.get("local") or ""
                            if exported == "command" and local:
                                command_names.add(local)
                            elif exported == "generate_handler" and local:
                                gen_handler_names.add(local)
        for child in node.children:
            walk(child)

    walk(root)
    return command_names, gen_handler_names


def _js_member_chain(source: bytes, node) -> list[str] | None:
    """Return dotted property chain for JS/TS member expressions, unwrapping casts/parens."""
    parts: list[str] = []
    cur = node
    while cur is not None:
        cur = _unwrap_call_func(cur)
        if cur is None:
            return None
        if cur.type == "member_expression":
            prop = cur.child_by_field_name("property")
            obj = cur.child_by_field_name("object")
            if prop is None or obj is None:
                return None
            parts.append(_node_text(source, prop))
            cur = obj
            continue
        if cur.type in {"identifier", "property_identifier"}:
            parts.append(_node_text(source, cur))
            parts.reverse()
            return parts
        return None
    return None


def _is_tauri_invoke_call(walk: _Walker, func) -> bool:
    if walk.lang not in {"javascript", "typescript", "tsx"}:
        return False
    func = _unwrap_call_func(func)
    if func is None:
        return False
    if func.type == "identifier":
        return _node_text(walk.source, func) in walk.tauri_invoke_locals
    if func.type == "member_expression":
        chain = _js_member_chain(walk.source, func)
        if not chain:
            return False
        if len(chain) == 2 and chain[1] == "invoke":
            return chain[0] in walk.tauri_core_namespaces or chain[0] in walk.tauri_root_namespaces
        if len(chain) == 3 and chain[2] == "invoke":
            if chain[0] in walk.tauri_root_namespaces and chain[1] in {"tauri", "core"}:
                return True
            if chain[0] == "__TAURI__" and chain[1] in {"core", "tauri"}:
                return True
            if chain[0] in {"window", "globalThis"} and chain[1] == "__TAURI__":
                return True
        if (
            len(chain) == 4
            and chain[0] in {"window", "globalThis"}
            and chain[1] == "__TAURI__"
            and chain[2] in {"core", "tauri"}
            and chain[3] == "invoke"
        ):
            return True
    return False


def _maybe_tauri_invoke(walk: _Walker, node, func, arg_nodes) -> bool:
    if not _is_tauri_invoke_call(walk, func):
        return False
    cmd: str | None = None
    if arg_nodes and arg_nodes[0].type not in {"number", "number_literal"}:
        cmd = walk.eval_expr(arg_nodes[0])
    if not cmd:
        walk.add_site(
            node,
            site_kind="ipc_invoke",
            rule_id="ipc.tauri.invoke",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={"reason": "dynamic command name"},
        )
        _walk_args(walk, arg_nodes)
        return True
    if cmd.startswith("plugin:") and "|" in cmd:
        plugin_name, _, plugin_cmd = cmd[len("plugin:") :].partition("|")
        walk.add_site(
            node,
            site_kind="ipc_invoke",
            rule_id="ipc.tauri.invoke",
            resolution="unresolved",
            expression_text=_node_text(walk.source, node),
            payload={
                "command": cmd,
                "plugin": plugin_name,
                "plugin_command": plugin_cmd,
                "external": True,
            },
        )
        _walk_args(walk, arg_nodes[1:])
        return True
    walk.add_site(
        node,
        site_kind="ipc_invoke",
        rule_id="ipc.tauri.invoke",
        resolution="candidate",
        expression_text=_node_text(walk.source, node),
        payload={"command": cmd},
        rpc_command=cmd,
    )
    _walk_args(walk, arg_nodes[1:])
    return True


def _handle_rust_macro_invocation(walk: _Walker, node) -> bool:
    macro_node = node.child_by_field_name("macro")
    if macro_node is None:
        return False
    macro_text = _node_text(walk.source, macro_node).strip()
    clean_macro = macro_text[2:] if macro_text.startswith("::") else macro_text
    is_gen_handler = (
        clean_macro == "tauri::generate_handler"
        or macro_text in walk.rust_tauri_gen_handler_names
    )
    if not is_gen_handler:
        return False
    tree_node = None
    for child in node.children:
        if child.type == "token_tree":
            tree_node = child
            break
    if tree_node is None:
        return True
    entries = _parse_rust_macro_path_list(walk.source, tree_node)
    scope = walk.scope_labels()
    for entry in entries:
        walk.add_site(
            node,
            site_kind="ipc_register",
            rule_id="ipc.tauri.register",
            resolution="unresolved",
            expression_text=entry,
            payload={"path": entry, "scope": scope},
        )
    return True


def _parse_rust_macro_path_list(source: bytes, token_tree) -> list[str]:
    """Parse a comma-separated list of Rust paths from a macro `token_tree`."""
    entries: list[str] = []
    buf: list[str] = []
    children = token_tree.children
    inner = children[1:-1] if len(children) >= 2 and children[0].type in {"[", "(", "{"} else children
    for child in inner:
        if child.type in {"line_comment", "block_comment"}:
            continue
        if child.type == ",":
            text = "".join(buf).strip()
            if text:
                entries.append(text)
            buf = []
            continue
        buf.append(_node_text(source, child).strip())
    tail = "".join(buf).strip()
    if tail:
        entries.append(tail)
    return entries


def _unwrap_rust_expr(node):
    while node is not None:
        if node.type == "parenthesized_expression" and node.named_child_count == 1:
            node = node.named_child(0)
            continue
        if node.type == "block" and node.named_child_count == 1:
            only = node.named_child(0)
            if only.type not in {"let_declaration", "expression_statement"}:
                node = only
                continue
        break
    return node


def _unroll_rust_method_chain(source: bytes, node) -> tuple[object, list[tuple[str, object, list]]]:
    """Unroll `base.m1(a1).m2(a2)` into `(base, [(m1, call1, args1), (m2, call2, args2)])`."""
    steps: list[tuple[str, object, list]] = []
    cur = node
    while cur is not None and cur.type == "call_expression":
        func = cur.child_by_field_name("function")
        if func is None or func.type != "field_expression":
            break
        field_node = func.child_by_field_name("field")
        val_node = func.child_by_field_name("value")
        args_node = cur.child_by_field_name("arguments")
        if field_node is None or val_node is None:
            break
        steps.append((_node_text(source, field_node), cur, _named(args_node) if args_node is not None else []))
        cur = val_node
    steps.reverse()
    return cur, steps


def _is_router_constructor(source: bytes, node) -> bool:
    if node is None or node.type != "call_expression":
        return False
    func = node.child_by_field_name("function")
    if func is None:
        return False
    if func.type == "generic_function":
        func = func.child_by_field_name("function")
    if func is None:
        return False
    text = _node_text(source, func).strip()
    if "::" not in text:
        return False
    head, _leaf = text.rsplit("::", 1)
    head_clean = head.split("<", 1)[0].strip()
    return head_clean == "Router" or head_clean.endswith("::Router")


def _extract_method_filters(source: bytes, node) -> list[str]:
    if node is None:
        return []
    if node.type == "scoped_identifier":
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            val = _node_text(source, name_node).strip().upper()
            if val in _AXUM_METHOD_FILTERS:
                return [val]
    if node.type == "call_expression":
        func = node.child_by_field_name("function")
        args = node.child_by_field_name("arguments")
        arg_nodes = _named(args) if args is not None else []
        if func is not None and func.type == "field_expression":
            field = func.child_by_field_name("field")
            if field is not None and _node_text(source, field) == "or":
                left = _extract_method_filters(source, func.child_by_field_name("value"))
                right = _extract_method_filters(source, arg_nodes[0]) if arg_nodes else []
                return left + right
    return []


def _parse_axum_handler(walk: _Walker, h_node) -> tuple[str | None, bool, list]:
    if h_node is None:
        return None, False, []
    h_node = _unwrap_rust_expr(h_node)
    if h_node is None:
        return None, False, []
    if h_node.type == "closure_expression":
        return None, True, []
    if h_node.type in {"identifier", "scoped_identifier", "generic_function"}:
        return _node_text(walk.source, h_node).strip(), False, []
    return None, False, [h_node]


def _axum_routing_call_name(source: bytes, func) -> str | None:
    if func is None:
        return None
    if func.type == "generic_function":
        func = func.child_by_field_name("function")
    if func is None:
        return None
    if func.type == "identifier":
        name = _node_text(source, func)
        return name if name in _AXUM_ROUTING_METHODS else None
    if func.type == "scoped_identifier":
        name, qual = _split_qualified_call(source, func)
        if name in _AXUM_ROUTING_METHODS and (
            qual == "routing"
            or qual.endswith("::routing")
            or qual == "MethodRouter"
            or qual.endswith("::MethodRouter")
        ):
            return name
    return None


def _parse_axum_method_router(
    walk: _Walker, node
) -> tuple[list[tuple[str, object, object, str | None, bool]], list]:
    """Parse an axum MethodRouter expression into method/handler tuples and extra nodes to walk.

    Returns ``([(http_method, call_node, handler_node, handler_text, is_closure), ...], extra_nodes)``.
    """
    node = _unwrap_rust_expr(node)
    if node is None or node.type != "call_expression":
        return [], []
    base, steps = _unroll_rust_method_chain(walk.source, node)
    entries: list[tuple[str, object, object, str | None, bool]] = []
    extra: list = []

    def add_method_call(method_name: str, call_node, arg_nodes: list) -> bool:
        if method_name == "any" and arg_nodes:
            h_text, is_closure, h_extra = _parse_axum_handler(walk, arg_nodes[0])
            entries.append(("*", call_node, arg_nodes[0], h_text, is_closure))
            extra.extend(h_extra)
            extra.extend(arg_nodes[1:])
            return True
        if method_name == "on" and len(arg_nodes) >= 2:
            methods = _extract_method_filters(walk.source, arg_nodes[0])
            if not methods:
                return False
            h_text, is_closure, h_extra = _parse_axum_handler(walk, arg_nodes[1])
            for m in methods:
                entries.append((m, call_node, arg_nodes[1], h_text, is_closure))
            extra.extend(h_extra)
            extra.extend(arg_nodes[2:])
            return True
        if method_name in (_HTTP_METHODS | {"trace"}) and arg_nodes:
            h_text, is_closure, h_extra = _parse_axum_handler(walk, arg_nodes[0])
            entries.append((method_name.upper(), call_node, arg_nodes[0], h_text, is_closure))
            extra.extend(h_extra)
            extra.extend(arg_nodes[1:])
            return True
        return False

    base_ok = False
    if base is not None and base.type == "call_expression":
        b_func = base.child_by_field_name("function")
        b_args = base.child_by_field_name("arguments")
        b_arg_nodes = _named(b_args) if b_args is not None else []
        b_name = _axum_routing_call_name(walk.source, b_func)
        if b_name is not None:
            base_ok = add_method_call(b_name, base, b_arg_nodes)
        else:
            b_text = _node_text(walk.source, b_func).strip() if b_func is not None else ""
            if b_text.endswith("MethodRouter::new"):
                base_ok = True
    if not base_ok and not steps:
        return [], []

    for method_name, call_node, arg_nodes in steps:
        if method_name in _AXUM_ROUTING_METHODS:
            add_method_call(method_name, call_node, arg_nodes)
        else:
            extra.extend(arg_nodes)
    if not entries:
        return [], []
    return entries, extra


def _is_axum_router_chain(walk: _Walker, node) -> bool:
    node = _unwrap_rust_expr(node)
    if node is None or node.type != "call_expression":
        return False
    base, steps = _unroll_rust_method_chain(walk.source, node)
    if not steps:
        return False
    router_vars = walk._fn_router_vars[-1] if walk._fn_router_vars else {}
    returns_router = walk._fn_returns_router[-1] if walk._fn_returns_router else False
    base_is_router = _is_router_constructor(walk.source, base) or (
        base is not None
        and base.type == "identifier"
        and _node_text(walk.source, base) in router_vars
    )
    has_route = False
    has_nest = False
    has_merge = False
    for method_name, _call_node, arg_nodes in steps:
        if method_name == "route" and len(arg_nodes) >= 2:
            entries, _extra = _parse_axum_method_router(walk, arg_nodes[1])
            if entries:
                has_route = True
        elif method_name == "nest" and len(arg_nodes) >= 2:
            pref = walk.eval_expr(arg_nodes[0])
            if base_is_router or returns_router or (isinstance(pref, str) and pref.startswith("/")):
                has_nest = True
            elif _is_axum_router_chain(walk, arg_nodes[1]):
                has_nest = True
        elif method_name == "merge" and len(arg_nodes) >= 1:
            if base_is_router or returns_router or _is_axum_router_chain(walk, arg_nodes[0]):
                has_merge = True
    return has_route or has_nest or has_merge


def _prefix_router_sites(sites: list[SiteRec], prefix: str, *, unknown: bool) -> None:
    for site in sites:
        if site.site_kind == "http_route":
            if unknown or site.payload.get("nest") == "unknown":
                site.payload["nest"] = "unknown"
                site.payload["inline_nest_unknown"] = True
                if site.http_path:
                    site.resolution = "candidate"
            elif prefix and site.http_path:
                joined = _join_http_paths(prefix, site.http_path)
                site.http_path = joined
                site.http_rev = joined[::-1]
                site.payload["path"] = joined
                site.payload["base_path"] = joined
        elif site.site_kind == "axum_nest":
            depth = int(site.payload.get("inline_depth") or 1) + 1
            site.payload["inline_depth"] = depth
            if unknown or depth > 3 or not site.payload.get("prefix_known"):
                site.payload["prefix_known"] = False
                site.payload["nest"] = "unknown"
            elif prefix:
                cur_pref = site.payload.get("prefix") or ""
                site.payload["prefix"] = _join_http_paths(prefix, cur_pref) if cur_pref else prefix


def _process_axum_chain(
    walk: _Walker,
    node,
    *,
    prefix: str = "",
    depth: int = 0,
    unknown_nest: bool = False,
) -> list[SiteRec]:
    node = _unwrap_rust_expr(node)
    if node is None or node.type != "call_expression":
        return []
    base, steps = _unroll_rust_method_chain(walk.source, node)
    emitted: list[SiteRec] = []
    router_vars = walk._fn_router_vars[-1] if walk._fn_router_vars else {}
    effective_unknown = unknown_nest or walk._axum_unknown_nest_depth > 0

    if base is not None:
        if base.type == "identifier":
            base_name = _node_text(walk.source, base)
            if base_name in router_vars:
                emitted.extend(router_vars[base_name])
        elif not _is_router_constructor(walk.source, base):
            walk.visit(base)

    for method_name, call_node, arg_nodes in steps:
        if method_name == "route" and len(arg_nodes) >= 2:
            raw_path = walk.eval_expr(arg_nodes[0])
            path_known = isinstance(raw_path, str) and raw_path.startswith("/")
            entries, extra_nodes = _parse_axum_method_router(walk, arg_nodes[1])
            if not entries:
                _walk_args(walk, arg_nodes)
                continue
            for http_method, mr_call, handler_node, handler_text, is_closure in entries:
                norm_path: str | None = None
                nest_flag = effective_unknown or depth > 3
                if path_known:
                    if nest_flag:
                        norm_path = _normalize_http_path(raw_path)
                    elif prefix:
                        norm_path = _join_http_paths(prefix, raw_path)
                    else:
                        norm_path = _normalize_http_path(raw_path)
                payload: dict = {
                    "method": http_method,
                    "path": norm_path or "",
                    "base_path": norm_path or "",
                    "handler": handler_text or "",
                    "path_known": bool(norm_path),
                    "framework": "axum",
                    "scope": walk.scope_labels(),
                }
                if is_closure:
                    payload["handler_kind"] = "closure"
                    payload["handler_binding"] = "unresolved"
                if nest_flag:
                    payload["nest"] = "unknown"
                    payload["inline_nest_unknown"] = True
                step_expr = f".route({', '.join(_node_text(walk.source, a) for a in arg_nodes)})"
                site = walk.add_site(
                    mr_call,
                    site_kind="http_route",
                    rule_id="http.rust.axum",
                    resolution="candidate" if norm_path else "unresolved",
                    expression_text=step_expr,
                    payload=payload,
                    http_method=http_method,
                    http_path=norm_path,
                    http_rev=norm_path[::-1] if norm_path else None,
                    handler_key=handler_text or None,
                )
                emitted.append(site)
                if is_closure and handler_node is not None:
                    walk.visit(handler_node)
            _walk_args(walk, extra_nodes)
            continue

        if method_name in {"nest", "merge"}:
            is_merge = method_name == "merge"
            if is_merge and len(arg_nodes) >= 1:
                pref_val: str | None = ""
                pref_known = True
                sub_arg = _unwrap_rust_expr(arg_nodes[0])
            elif not is_merge and len(arg_nodes) >= 2:
                raw_pref = walk.eval_expr(arg_nodes[0])
                pref_known = isinstance(raw_pref, str) and raw_pref.startswith("/")
                pref_val = _normalize_http_path(raw_pref) if pref_known else None
                sub_arg = _unwrap_rust_expr(arg_nodes[1])
            else:
                _walk_args(walk, arg_nodes)
                continue

            next_depth = depth + 1
            child_unknown = effective_unknown or not pref_known or next_depth > 3
            next_prefix = ""
            if not child_unknown:
                if prefix and pref_val:
                    next_prefix = _join_http_paths(prefix, pref_val)
                else:
                    next_prefix = prefix or (pref_val or "")

            if sub_arg is not None and _is_axum_router_chain(walk, sub_arg):
                child_sites = _process_axum_chain(
                    walk,
                    sub_arg,
                    prefix=next_prefix,
                    depth=next_depth,
                    unknown_nest=child_unknown,
                )
                emitted.extend(child_sites)
                continue

            if sub_arg is not None and sub_arg.type == "identifier":
                sub_name = _node_text(walk.source, sub_arg)
                if sub_name in router_vars:
                    sub_sites = router_vars[sub_name]
                    _prefix_router_sites(sub_sites, next_prefix, unknown=child_unknown)
                    emitted.extend(sub_sites)
                    continue

            if sub_arg is not None and sub_arg.type == "call_expression":
                sub_func = sub_arg.child_by_field_name("function")
                sub_args_node = sub_arg.child_by_field_name("arguments")
                sub_arg_nodes = _named(sub_args_node) if sub_args_node is not None else []
                callee_name, recv, qual = _callee(walk, sub_func)
                step_expr = f".{method_name}({', '.join(_node_text(walk.source, a) for a in arg_nodes)})"
                nest_site = walk.add_site(
                    call_node,
                    site_kind="axum_nest",
                    rule_id="http.rust.axum.nest",
                    resolution="unresolved",
                    expression_text=step_expr,
                    payload={
                        "nest_kind": "merge" if is_merge else "nest",
                        "prefix": next_prefix if not child_unknown else None,
                        "prefix_known": not child_unknown,
                        "inline_depth": next_depth,
                        "target_kind": "call",
                        "target_callee": callee_name,
                        "target_qualifier": qual,
                        "target_receiver": recv,
                        "nest": "unknown" if child_unknown else "pending",
                    },
                )
                emitted.append(nest_site)
                walk._axum_unknown_nest_depth += 1
                try:
                    _walk_args(walk, sub_arg_nodes)
                finally:
                    walk._axum_unknown_nest_depth -= 1
                continue

            step_expr = f".{method_name}({', '.join(_node_text(walk.source, a) for a in arg_nodes)})"
            nest_site = walk.add_site(
                call_node,
                site_kind="axum_nest",
                rule_id="http.rust.axum.nest",
                resolution="unresolved",
                expression_text=step_expr,
                payload={
                    "nest_kind": "merge" if is_merge else "nest",
                    "prefix": next_prefix if not child_unknown else None,
                    "prefix_known": not child_unknown,
                    "inline_depth": next_depth,
                    "target_kind": "unknown",
                    "nest": "unknown",
                },
            )
            emitted.append(nest_site)
            if sub_arg is not None:
                walk._axum_unknown_nest_depth += 1
                try:
                    walk.visit(sub_arg)
                finally:
                    walk._axum_unknown_nest_depth -= 1
            continue

        if method_name in {"nest_service", "fallback", "fallback_service"}:
            continue

        _walk_args(walk, arg_nodes)

    walk._expr_router_sites[(node.start_byte, node.end_byte)] = list(emitted)
    return emitted


def _maybe_rust_axum_chain(walk: _Walker, node) -> bool:
    if not _is_axum_router_chain(walk, node):
        return False
    _process_axum_chain(walk, node)
    return True


def _is_rust_http_client_receiver(source: bytes, val_node) -> bool:
    if val_node is None:
        return False
    if val_node.type == "identifier":
        return _node_text(source, val_node).lower() in _RUST_CLIENT_RECEIVERS
    if val_node.type == "field_expression":
        field = val_node.child_by_field_name("field")
        if field is not None and _node_text(source, field).lower() in _RUST_CLIENT_RECEIVERS:
            return True
    if val_node.type == "call_expression":
        func = val_node.child_by_field_name("function")
        if func is not None:
            ftext = _node_text(source, func).strip()
            if "Client::" in ftext:
                return True
        base, _steps = _unroll_rust_method_chain(source, val_node)
        if base is not None and base.type == "call_expression":
            bfunc = base.child_by_field_name("function")
            if bfunc is not None and "Client::" in _node_text(source, bfunc):
                return True
    return False


def _maybe_rust_http_client(
    walk: _Walker, node, func, name, receiver, qualifier, lower, arg_nodes, values
) -> bool:
    if lower not in _HTTP_METHODS or not arg_nodes:
        return False
    arg0 = arg_nodes[0]
    if arg0.type in {"number", "number_literal"}:
        return False
    url_val = values[0] if values else None
    if not url_val:
        return False
    path, host = _split_url(url_val)
    if not path:
        return False
    is_client = False
    if qualifier:
        clean_q = qualifier[2:] if qualifier.startswith("::") else qualifier
        if clean_q in {"reqwest", "reqwest::blocking"}:
            is_client = True
    elif func is not None and func.type == "field_expression":
        is_client = _is_rust_http_client_receiver(walk.source, func.child_by_field_name("value"))
    if not is_client:
        return False
    method = lower.upper()
    walk.add_site(
        node,
        site_kind="http_client",
        rule_id="http.rust.client",
        resolution="candidate",
        expression_text=_node_text(walk.source, node),
        payload={"method": method, "path": path, "host": host, "path_known": True},
        http_method=method,
        http_path=path,
        http_rev=path[::-1],
    )
    if func is not None and func.type == "field_expression":
        recv_val = func.child_by_field_name("value")
        if recv_val is not None and recv_val.type != "identifier":
            walk.visit(recv_val)
    _walk_args(walk, arg_nodes)
    return True


def _handle_rust_let(walk: _Walker, node) -> bool:
    pat = node.child_by_field_name("pattern")
    val = node.child_by_field_name("value")
    for child in node.children:
        walk.visit(child)
    if walk._fn_router_vars and pat is not None and pat.type == "identifier" and val is not None:
        unwrapped = _unwrap_rust_expr(val)
        var_name = _node_text(walk.source, pat)
        router_vars = walk._fn_router_vars[-1]
        if unwrapped is not None:
            sites = walk._expr_router_sites.get((unwrapped.start_byte, unwrapped.end_byte))
            if sites:
                router_vars[var_name] = list(sites)
            elif _is_router_constructor(walk.source, unwrapped):
                router_vars[var_name] = []
            elif unwrapped.type == "identifier":
                alias = _node_text(walk.source, unwrapped)
                if alias in router_vars:
                    router_vars[var_name] = list(router_vars[alias])
    return True


def _handle_rust_assign(walk: _Walker, node) -> bool:
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    for child in node.children:
        walk.visit(child)
    if walk._fn_router_vars and left is not None and left.type == "identifier" and right is not None:
        unwrapped = _unwrap_rust_expr(right)
        var_name = _node_text(walk.source, left)
        router_vars = walk._fn_router_vars[-1]
        if unwrapped is not None:
            sites = walk._expr_router_sites.get((unwrapped.start_byte, unwrapped.end_byte))
            if sites:
                router_vars[var_name] = list(sites)
    return True


def _handle_if_command(walk: _Walker, node) -> bool:
    condition = node.child_by_field_name("condition")
    command = _comparison_string(walk, condition)
    if command and _command_token(command):
        walk.add_site(
            node,
            site_kind="rpc_dispatch",
            rule_id="rpc.dispatch.arm",
            resolution="candidate",
            expression_text=_node_text(walk.source, condition or node),
            payload={"command": command},
            rpc_command=command,
        )
    return False


def _comparison_string(walk: _Walker, node) -> str | None:
    if node is None:
        return None
    if node.type == "parenthesized_expression" and node.named_child_count:
        return _comparison_string(walk, node.named_child(0))
    if node.type in {"binary_expression", "binary_expression"}:
        left = walk.eval_expr(node.child_by_field_name("left"))
        right = walk.eval_expr(node.child_by_field_name("right"))
        for value in (left, right):
            if value and not value.isdigit():
                return value
    return None


_HANDLERS = {
    ("cpp", "namespace_definition"): _handle_cpp_namespace,
    ("cpp", "class_specifier"): _handle_cpp_class,
    ("cpp", "struct_specifier"): _handle_cpp_class,
    ("cpp", "template_declaration"): _handle_cpp_template,
    ("cpp", "preproc_include"): _handle_cpp_include,
    ("cpp", "enum_specifier"): _handle_cpp_enum,
    ("cpp", "enumerator"): _handle_cpp_enumerator,
    ("cpp", "alias_declaration"): _handle_cpp_alias,
    ("cpp", "type_definition"): _handle_cpp_typedef,
    ("cpp", "preproc_def"): _handle_cpp_macro,
    ("cpp", "preproc_function_def"): _handle_cpp_macro,
    ("cpp", "using_declaration"): _handle_cpp_using,
    ("cpp", "function_definition"): _handle_cpp_function,
    ("cpp", "declaration"): _handle_cpp_declaration,
    ("cpp", "field_declaration"): _handle_cpp_declaration,
    ("javascript", "function_declaration"): _handle_js_function,
    ("typescript", "function_declaration"): _handle_js_function,
    ("tsx", "function_declaration"): _handle_js_function,
    ("javascript", "arrow_function"): _handle_js_arrow,
    ("typescript", "arrow_function"): _handle_js_arrow,
    ("tsx", "arrow_function"): _handle_js_arrow,
    ("javascript", "class_declaration"): _handle_js_class,
    ("typescript", "class_declaration"): _handle_js_class,
    ("tsx", "class_declaration"): _handle_js_class,
    ("javascript", "import_statement"): _handle_import,
    ("typescript", "import_statement"): _handle_import,
    ("tsx", "import_statement"): _handle_import,
    ("*", "call_expression"): _handle_call,
    ("rust", "function_item"): _handle_rust_fn,
    ("rust", "function_signature_item"): _handle_rust_fn_sig,
    ("rust", "impl_item"): _handle_rust_impl,
    ("rust", "struct_item"): _handle_rust_struct,
    ("rust", "trait_item"): _handle_rust_trait,
    ("rust", "enum_item"): _handle_rust_enum,
    ("rust", "enum_variant"): _handle_rust_enum_variant,
    ("rust", "mod_item"): _handle_rust_mod,
    ("rust", "type_item"): _handle_rust_type,
    ("rust", "const_item"): _handle_rust_const,
    ("rust", "static_item"): _handle_rust_static,
    ("rust", "union_item"): _handle_rust_union,
    ("rust", "macro_definition"): _handle_rust_macro,
    ("rust", "macro_invocation"): _handle_rust_macro_invocation,
    ("rust", "let_declaration"): _handle_rust_let,
    ("rust", "assignment_expression"): _handle_rust_assign,
    ("rust", "use_declaration"): _handle_rust_use,
    ("*", "if_statement"): _handle_if_command,
    ("rust", "if_expression"): _handle_if_command,
}


def _handle_identifier(walk: _Walker, node) -> bool:
    """A name used as a value is a reference. The callee of a call is not."""
    parent = node.parent
    if parent is None:
        return False
    if parent.type == "call_expression" and parent.child_by_field_name("function") == node:
        return False
    interesting = False
    if parent.type in {"arguments", "argument_list", "argument"}:
        interesting = True
    value = parent.child_by_field_name("value") if parent.type in {"variable_declarator", "init_declarator"} else None
    right = parent.child_by_field_name("right") if parent.type == "assignment_expression" else None
    if value == node or right == node:
        interesting = True
    if not interesting and walk.lang == "rust":
        if parent.type in {"return_expression", "block"}:
            interesting = True
        elif parent.type == "let_declaration" and parent.child_by_field_name("value") == node:
            interesting = True
    if not interesting and walk.lang == "cpp":
        if parent.type == "return_statement":
            interesting = True
        elif parent.type == "case_statement" and parent.child_by_field_name("value") == node:
            interesting = True
    if not interesting:
        return False
    name = _node_text(walk.source, node)
    if name in walk.consts:
        return False
    walk.add_site(
        node,
        site_kind="reference",
        rule_id="lang.ref",
        resolution="unresolved",
        expression_text=name,
        payload={"name": name},
        callee_name=name,
        arg_count=None,
    )
    return False


def _handle_rust_scoped_ref(walk: _Walker, node) -> bool:
    """Record a Rust scoped path used as a value (e.g. `let cb = Self::f;` or `take(Self::f)`)."""
    parent = node.parent
    if parent is None:
        return False
    if parent.type in {"call_expression", "generic_function"} and parent.child_by_field_name("function") == node:
        return False
    if parent.type in {"scoped_identifier", "use_declaration", "use_as_clause", "use_list", "scoped_use_list", "use_wildcard"}:
        return False
    interesting = parent.type in {
        "arguments",
        "argument_list",
        "argument",
        "return_expression",
        "block",
        "expression_statement",
    }
    if not interesting and parent.type == "let_declaration" and parent.child_by_field_name("value") == node:
        interesting = True
    if not interesting and parent.type == "assignment_expression" and parent.child_by_field_name("right") == node:
        interesting = True
    if not interesting:
        return False
    name, receiver, qualifier = _callee(walk, node)
    if not name or not qualifier:
        return False
    walk.add_site(
        node,
        site_kind="reference",
        rule_id="bind.qualified",
        resolution="unresolved",
        expression_text=_node_text(walk.source, node),
        payload={"name": name, "receiver": receiver, "qualifier": qualifier},
        callee_name=name,
        qualifier=qualifier,
        arg_count=None,
    )
    return True


def _handle_cpp_qualified_ref(walk: _Walker, node) -> bool:
    """Record a C++ qualified identifier used as a value (e.g. `Enum::X` or `ns::Enum::X`)."""
    parent = node.parent
    if parent is None:
        return False
    if parent.type == "call_expression" and parent.child_by_field_name("function") == node:
        return False
    if parent.type in {
        "qualified_identifier",
        "using_declaration",
        "base_class_clause",
        "function_declarator",
        "pointer_declarator",
        "reference_declarator",
        "type_descriptor",
        "template_type",
        "alias_declaration",
        "type_definition",
        "pointer_expression",
    }:
        return False
    interesting = parent.type in {
        "arguments",
        "argument_list",
        "argument",
        "return_statement",
        "initializer_list",
    }
    if not interesting and parent.type == "case_statement" and parent.child_by_field_name("value") == node:
        interesting = True
    if not interesting and parent.type == "init_declarator" and parent.child_by_field_name("value") == node:
        interesting = True
    if not interesting and parent.type == "assignment_expression" and parent.child_by_field_name("right") == node:
        interesting = True
    if not interesting and parent.type == "binary_expression" and (
        parent.child_by_field_name("left") == node or parent.child_by_field_name("right") == node
    ):
        interesting = True
    if not interesting:
        return False
    name, receiver, qualifier = _callee(walk, node)
    if not name or not qualifier:
        return False
    walk.add_site(
        node,
        site_kind="reference",
        rule_id="bind.qualified",
        resolution="unresolved",
        expression_text=_node_text(walk.source, node),
        payload={"name": name, "receiver": receiver, "qualifier": qualifier},
        callee_name=name,
        qualifier=qualifier,
        arg_count=None,
    )
    return True


_HANDLERS[("*", "identifier")] = _handle_identifier
_HANDLERS[("rust", "scoped_identifier")] = _handle_rust_scoped_ref
_HANDLERS[("cpp", "qualified_identifier")] = _handle_cpp_qualified_ref
