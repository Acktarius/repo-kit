"""Rebuild local relationships from stored facts. Does not reparse files.

Cross-repository edges are not stored. Unresolved sites stay in ``sites``.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict, deque
from pathlib import Path, PurePosixPath

from py_indexer.extract import _join_http_paths
from py_indexer.structural import (
    ALTERNATIVE_CAP,
    EVIDENCE_CHARS,
    EVIDENCE_ITEMS,
    clip,
    structural_language,
)

REBUILD_MS = 0

_FUNCTION_KINDS = frozenset({"function", "method", "associated_function", "constructor", "operator"})
_SCOPE_LOOKUP_KINDS = _FUNCTION_KINDS | frozenset({"class", "struct"})
_CPP_VALUE_KINDS = _FUNCTION_KINDS | frozenset({"variant"})
_RUST_TYPE_KINDS = frozenset({"struct", "enum", "union"})
_RUST_CALL_KINDS = _FUNCTION_KINDS | frozenset({"variant"})
_RUST_VALUE_KINDS = _FUNCTION_KINDS | frozenset({"variant", "const", "static"})
_RUST_BARE_SCOPE_KINDS = frozenset({"const", "static"})
_RUST_TRAIT_KINDS = frozenset({"trait"})
_RUST_STDLIB_CRATES = frozenset({"std", "core", "alloc", "proc_macro", "test"})
_STATUS_RANK = {"unresolved": 0, "ambiguous": 1, "candidate": 2, "resolved": 3}
_MODULE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".d.ts")


def write_file_facts(conn, path: str, result, fingerprint: str) -> None:
    """Replace structural rows for one path. Lexical file row must already exist."""
    conn.execute("DELETE FROM occurrences WHERE path = ?", (path,))
    conn.execute("DELETE FROM sites WHERE path = ?", (path,))
    conn.execute("DELETE FROM symbols WHERE path = ?", (path,))
    conn.execute(
        """
        INSERT INTO file_structure(
          path, language, status, parser_fingerprint, error_count, truncated, detail
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
          language=excluded.language,
          status=excluded.status,
          parser_fingerprint=excluded.parser_fingerprint,
          error_count=excluded.error_count,
          truncated=excluded.truncated,
          detail=excluded.detail
        """,
        (
            path,
            result.language,
            result.status,
            fingerprint,
            result.error_count,
            1 if result.truncated else 0,
            result.detail,
        ),
    )
    seen: set[str] = set()
    for symbol in result.symbols:
        if symbol.symbol_id not in seen:
            conn.execute(
                """
                INSERT INTO symbols(
                  symbol_id, identity_key, path, language, kind, name, qualified_name,
                  signature, params, scope_json, anon_ord, body_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol.symbol_id,
                    symbol.identity_key,
                    symbol.path,
                    symbol.language,
                    symbol.kind,
                    symbol.name,
                    symbol.qualified_name,
                    symbol.signature,
                    symbol.params,
                    _scope_json(symbol),
                    symbol.anon_ord,
                    symbol.body_hash,
                ),
            )
            seen.add(symbol.symbol_id)
        conn.execute(
            """
            INSERT INTO occurrences(
              symbol_id, path, role, start_line, start_col, end_line, end_col,
              start_byte, end_byte
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                symbol.symbol_id,
                symbol.path,
                symbol.role,
                symbol.start_line,
                symbol.start_col,
                symbol.end_line,
                symbol.end_col,
                symbol.start_byte,
                symbol.end_byte,
            ),
        )
    for site in result.sites:
        payload, cut = _payload(site.payload)
        conn.execute(
            """
            INSERT INTO sites(
              path, site_kind, start_line, start_col, end_line, end_col, start_byte,
              end_byte, enclosing_symbol_id, rule_id, resolution, expression_text,
              payload_json, http_method, http_path, http_suffix, http_boundary, http_rev,
              dispatch_key, norm_name, norm_spec, norm_tail, handler_key, handler_symbol_id,
              exec_id, exec_args_norm, net_host, net_port, net_role, net_wildcard, rpc_command,
              evidence_truncated
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                site.path,
                site.site_kind,
                site.start_line,
                site.start_col,
                site.end_line,
                site.end_col,
                site.start_byte,
                site.end_byte,
                site.enclosing_symbol_id,
                site.rule_id,
                site.resolution,
                site.expression_text,
                payload,
                site.http_method,
                site.http_path,
                site.http_suffix,
                site.http_boundary,
                site.http_rev,
                site.dispatch_key,
                site.norm_name,
                site.norm_spec,
                site.norm_tail,
                site.handler_key,
                site.handler_symbol_id,
                site.exec_id,
                site.exec_args_norm,
                site.net_host,
                site.net_port,
                site.net_role,
                site.net_wildcard,
                site.rpc_command,
                1 if cut or site.evidence_truncated else 0,
            ),
        )


def _module_keys(path: str) -> set[str]:
    """Return every relative specifier target for which `_same_module(path, target)` is True."""
    keys = {path}
    for ext in _MODULE_EXTS:
        if path.endswith(ext):
            keys.add(path[: -len(ext)])
    keys.add(PurePosixPath(path).with_suffix("").as_posix())
    return keys


def _hydrate_symbol(row: dict) -> dict:
    """Decode `scope_json` once into cached fields on the symbol row dict."""
    raw = row.get("scope_json")
    scope: list[str] = []
    canonical_scope: list[str] | None = None
    scope_frame: list[str] | None = None
    param_key: str | None = None
    impl_trait: str | None = None
    impl_trait_path: str | None = None
    impl_type_path: str | None = None
    path_attr = False
    enum_scoped = False
    specialization: str | None = None
    is_virtual = False
    is_override = False
    out_of_line = False
    canonical_owner: str | None = None
    canonical_qualified: str | None = None

    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        value = None

    if isinstance(value, dict):
        raw_scope = value.get("scope")
        if isinstance(raw_scope, list):
            scope = list(raw_scope)
        raw_canon_scope = value.get("canonical_scope")
        if isinstance(raw_canon_scope, list):
            canonical_scope = list(raw_canon_scope)
        if not value.get("unavailable"):
            if canonical_scope is not None:
                scope_frame = list(canonical_scope)
            elif isinstance(raw_scope, list):
                scope_frame = list(raw_scope)

        v = value.get("param_key")
        param_key = v if isinstance(v, str) and v else None
        v = value.get("impl_trait")
        impl_trait = v if isinstance(v, str) and v else None
        v = value.get("impl_trait_path")
        impl_trait_path = v if isinstance(v, str) and v else None
        v = value.get("impl_type_path")
        impl_type_path = v if isinstance(v, str) and v else None
        path_attr = bool(value.get("path_attr"))
        enum_scoped = bool(value.get("enum_scoped"))
        v = value.get("specialization")
        specialization = v if isinstance(v, str) and v else None
        is_virtual = bool(value.get("virtual"))
        is_override = bool(value.get("override"))
        out_of_line = bool(value.get("out_of_line"))
        v = value.get("canonical_owner")
        canonical_owner = v if isinstance(v, str) and v else None
        v = value.get("canonical_qualified")
        canonical_qualified = v if isinstance(v, str) and v else None
    elif isinstance(value, list):
        scope = list(value)
        scope_frame = list(value)

    eff_scope = canonical_scope if canonical_scope is not None else scope
    eff_scope_t = tuple(eff_scope)
    scope_t = tuple(scope)
    canon_q = canonical_qualified or row["qualified_name"]
    params = row.get("params") or ""

    row["_scope"] = scope
    row["_scope_t"] = scope_t
    row["_canonical_scope"] = canonical_scope
    row["_eff_scope"] = eff_scope
    row["_eff_scope_t"] = eff_scope_t
    row["_scope_frame"] = scope_frame
    row["_scope_frame_t"] = tuple(scope_frame) if scope_frame is not None else None
    row["_scope_frame_names_t"] = (
        tuple(_scope_names(scope_frame)) if scope_frame is not None else None
    )
    row["_param_key"] = param_key
    row["_impl_trait"] = impl_trait
    row["_impl_trait_path"] = impl_trait_path
    row["_impl_type_path"] = impl_type_path
    row["_path_attr"] = path_attr
    row["_enum_scoped"] = enum_scoped
    row["_specialization"] = specialization
    row["_is_virtual"] = is_virtual
    row["_is_override"] = is_override
    row["_out_of_line"] = out_of_line
    row["_canonical_owner"] = canonical_owner
    row["_canonical_qualified"] = canon_q
    row["_anon_scope"] = _anonymous_scope(scope)
    row["_anon_eff_scope"] = _anonymous_scope(eff_scope)
    row["_eff_scope_names_t"] = tuple(_scope_names(eff_scope))
    row["_eff_scope_label_names_t"] = tuple(_label_name(lbl) for lbl in eff_scope)
    row["_stored_scope_label_names_t"] = tuple(_label_name(lbl) for lbl in scope)
    row["_arity"] = _arity(params)
    row["_variadic"] = _variadic(params)
    return row


class _SymbolIndex:
    """In-memory lookup indexes built once per `rebuild_relationships` run.

    Every bucket preserves the exact original `symbols` list order so caps,
    tie-breakers, and output order remain identical to linear scans.
    """

    def __init__(self, symbols: list[dict], indexed_files: list[str]) -> None:
        self.symbols = symbols
        self.indexed_files = indexed_files
        self.by_id: dict[str, dict] = {}
        self.cpp_symbols: list[dict] = []
        self.rust_symbols: list[dict] = []

        # Pre-canonicalization indexes (depend only on stored scope / class symbols / prefixes).
        self.classes_by_scope_name: dict[tuple[tuple[str, ...], str], list[dict]] = defaultdict(list)
        self.ns_prefixes_global: set[tuple[str, ...]] = set()
        self.ns_prefixes_by_path: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        self.component_prefixes: set[tuple[str, ...]] = set()

        for row in symbols:
            self.by_id[row["symbol_id"]] = row
            lang = row["language"]
            if lang == "cpp":
                self.cpp_symbols.append(row)
            elif lang == "rust":
                self.rust_symbols.append(row)

            kind = row["kind"]
            st = row["_scope_t"]
            path = row["path"]
            if kind in {"class", "struct"}:
                self.classes_by_scope_name[(st, row["name"])].append(row)

            if st:
                path_ns = self.ns_prefixes_by_path[path]
                for i in range(1, len(st) + 1):
                    if st[i - 1].startswith("namespace:"):
                        pref = st[:i]
                        self.ns_prefixes_global.add(pref)
                        path_ns.add(pref)

            self._add_component_prefixes(row["_canonical_qualified"])

        # File-level module key map for `_normalizer_files`.
        self.files_by_module_key: dict[str, list[str]] = defaultdict(list)
        for p in indexed_files:
            for key in _module_keys(p):
                self.files_by_module_key[key].append(p)

        # Post-canonicalization indexes (populated by `finalize_post_canonical`).
        self.by_name: dict[str, list[dict]] = {}
        self.functions_by_name: dict[str, list[dict]] = {}
        self.by_canonical_qualified: dict[str, list[dict]] = {}
        self.by_path_scope_func_type: dict[tuple[str, tuple[str, ...], str], list[dict]] = {}
        self.by_path_scope_ref: dict[tuple[str, tuple[str, ...], str], list[dict]] = {}
        self.cpp_class_methods_by_scope_names: dict[tuple[tuple[str, ...], str], list[dict]] = {}
        self.cpp_unscoped_variants_by_scope: dict[tuple[tuple[str, ...], str], list[dict]] = {}
        self.cpp_unscoped_variants_by_ns: dict[tuple[tuple[str, ...], str], list[dict]] = {}
        self.members_by_class_key: dict[tuple[tuple[str, ...], str], list[dict]] = {}
        self._by_module_key_name: dict[tuple[str, str], list[dict]] | None = None

        # Per-rebuild memoization caches.
        self.ns_parts_cache: dict[tuple[str, tuple[str, ...]], list[str]] = {}
        self.qualified_cache: dict[tuple, tuple] = {}
        self.cpp_using_cache: dict[tuple, object] = {}
        self.resolve_cache: dict[tuple, tuple] = {}

    def _add_component_prefixes(self, qualified: str) -> bool:
        parts = tuple(qualified.split("::"))
        added = False
        for i in range(1, len(parts) + 1):
            pref = parts[:i]
            if pref not in self.component_prefixes:
                self.component_prefixes.add(pref)
                added = True
        return added

    def on_canonicalized(self, row: dict) -> None:
        if self._add_component_prefixes(row["_canonical_qualified"]):
            self.ns_parts_cache.clear()

    def finalize_post_canonical(self) -> None:
        """Build all post-canonicalization lookup tables in one pass over `symbols`."""
        by_name: dict[str, list[dict]] = defaultdict(list)
        functions_by_name: dict[str, list[dict]] = defaultdict(list)
        by_canon_q: dict[str, list[dict]] = defaultdict(list)
        by_path_scope_ft: dict[tuple[str, tuple[str, ...], str], list[dict]] = defaultdict(list)
        by_path_scope_ref: dict[tuple[str, tuple[str, ...], str], list[dict]] = defaultdict(list)
        cpp_cls_methods: dict[tuple[tuple[str, ...], str], list[dict]] = defaultdict(list)
        cpp_unscoped_scope: dict[tuple[tuple[str, ...], str], list[dict]] = defaultdict(list)
        cpp_unscoped_ns: dict[tuple[tuple[str, ...], str], list[dict]] = defaultdict(list)
        members_by_cls: dict[tuple[tuple[str, ...], str], list[dict]] = defaultdict(list)

        for row in self.symbols:
            name = row["name"]
            kind = row["kind"]
            path = row["path"]
            lang = row["language"]
            eff = row["_eff_scope"]
            eff_t = row["_eff_scope_t"]

            by_name[name].append(row)
            by_canon_q[row["_canonical_qualified"]].append(row)

            if kind in _FUNCTION_KINDS:
                functions_by_name[name].append(row)
                if eff and _label_kind(eff[-1]) in {"class", "struct"}:
                    members_by_cls[(row["_eff_scope_label_names_t"], name)].append(row)
                    if lang == "cpp":
                        cpp_cls_methods[(row["_eff_scope_names_t"], name)].append(row)

            if kind in _SCOPE_LOOKUP_KINDS:
                key_ft = (path, eff_t, name)
                by_path_scope_ft[key_ft].append(row)
                by_path_scope_ref[key_ft].append(row)
            elif (
                kind == "variant"
                and not row["_enum_scoped"]
                and eff
                and _label_kind(eff[-1]) == "enum"
            ):
                by_path_scope_ref[(path, eff_t[:-1], name)].append(row)

            if lang == "cpp" and kind == "variant" and not row["_enum_scoped"]:
                st = row["_scope"]
                if st and _label_kind(st[-1]) == "enum":
                    cpp_unscoped_scope[(row["_scope_t"][:-1], name)].append(row)
                    cpp_unscoped_ns[(tuple(_scope_names(st[:-1])), name)].append(row)

        self.by_name = by_name
        self.functions_by_name = functions_by_name
        self.by_canonical_qualified = by_canon_q
        self.by_path_scope_func_type = by_path_scope_ft
        self.by_path_scope_ref = by_path_scope_ref
        self.cpp_class_methods_by_scope_names = cpp_cls_methods
        self.cpp_unscoped_variants_by_scope = cpp_unscoped_scope
        self.cpp_unscoped_variants_by_ns = cpp_unscoped_ns
        self.members_by_class_key = members_by_cls
        self.ns_parts_cache.clear()
        self.qualified_cache.clear()
        self.cpp_using_cache.clear()
        self.resolve_cache.clear()

    def module_name_hits(self, target: str, exported: str) -> list[dict]:
        """Lazy index for relative module imports (`_same_module(row['path'], target)`)."""
        if self._by_module_key_name is None:
            mkeys_cache: dict[str, set[str]] = {}
            table: dict[tuple[str, str], list[dict]] = defaultdict(list)
            for row in self.symbols:
                p = row["path"]
                keys = mkeys_cache.get(p)
                if keys is None:
                    keys = _module_keys(p)
                    mkeys_cache[p] = keys
                name = row["name"]
                for k in keys:
                    table[(k, name)].append(row)
            self._by_module_key_name = table
        return self._by_module_key_name.get((target, exported), [])


def rebuild_relationships(conn, checkout: Path | None = None) -> dict:
    """Delete and recreate local relationship rows from symbols and sites."""
    global REBUILD_MS
    started = time.perf_counter()
    phases_ms: dict[str, int] = {}

    own_tx = not conn.in_transaction
    if own_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        # 1. Load all facts with one query per table and parse JSON once.
        t_phase = time.perf_counter()
        indexed_files = sorted(row["path"] for row in conn.execute("SELECT path FROM files"))
        symbols = [dict(row) for row in conn.execute("SELECT * FROM symbols")]
        sites = [dict(row) for row in conn.execute("SELECT * FROM sites")]
        for site in sites:
            site["_payload"] = _load(site["payload_json"])
        roles: dict[str, set[str]] = defaultdict(set)
        occ_ranges: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for row in conn.execute("SELECT symbol_id, role, start_byte, end_byte FROM occurrences"):
            sid = row["symbol_id"]
            roles[sid].add(row["role"])
            occ_ranges[sid].append((int(row["start_byte"]), int(row["end_byte"])))
        _strip_cpp_canonical_fields(conn, symbols)
        for row in symbols:
            _hydrate_symbol(row)
        idx = _SymbolIndex(symbols, indexed_files)
        cpp_usings, cpp_func_local_using_ids = _build_cpp_using_index(sites)
        phases_ms["load"] = int((time.perf_counter() - t_phase) * 1000)

        # 2. Canonicalize C++ out-of-line method owners and finalize full symbol indexes.
        t_phase = time.perf_counter()
        via_using_ids, ambiguous_owners, _canonicalized_any = _canonicalize_cpp_out_of_line(
            conn, idx, roles, cpp_usings
        )
        idx.finalize_post_canonical()
        phases_ms["cpp_canon"] = int((time.perf_counter() - t_phase) * 1000)

        # 3. Derived HTTP normalizers and C++ member-pointer handler binding.
        t_phase = time.perf_counter()
        _refresh_derived_http(conn, sites=sites, idx=idx, roles=roles)
        phases_ms["http"] = int((time.perf_counter() - t_phase) * 1000)

        # 4. C++ #include file graph.
        t_phase = time.perf_counter()
        include_rels = _resolve_cpp_includes(conn, sites, indexed_files=indexed_files)
        phases_ms["cpp_includes"] = int((time.perf_counter() - t_phase) * 1000)

        # 5. Rust crate/module/use/impl index.
        t_phase = time.perf_counter()
        rust = _build_rust_index(
            conn, idx, sites, roles, occ_ranges, indexed_files=indexed_files, checkout=checkout
        )
        rust_ms = time.perf_counter() - t_phase

        # 6. Tauri IPC & Axum routes (when Rust is present).
        t_phase = time.perf_counter()
        axum_rels: list[dict] = []
        if rust is not None:
            _resolve_tauri_registrations(conn, idx, sites, roles, rust)
            axum_rels = _resolve_axum_routes(conn, idx, sites, roles, rust)
        phases_ms["tauri"] = int((time.perf_counter() - t_phase) * 1000)

        # 7. Call, reference, handler_binding, and declaration-definition pairing.
        t_phase = time.perf_counter()
        rows: list[dict] = []
        rows.extend(include_rels)
        rows.extend(
            _bind_sites(
                idx,
                sites,
                roles,
                rust=rust,
                cpp_usings=cpp_usings,
                cpp_func_local_using_ids=cpp_func_local_using_ids,
            )
        )
        rows.extend(axum_rels)
        rows.extend(
            _pair_declarations(
                idx,
                roles,
                via_using_ids=via_using_ids,
                ambiguous_owners=ambiguous_owners,
            )
        )
        phases_ms["bind_calls"] = int((time.perf_counter() - t_phase) * 1000)

        # 8. C++ inheritance and method overrides.
        t_phase = time.perf_counter()
        rows.extend(
            _resolve_cpp_inheritance_and_overrides(
                conn, idx, sites, roles, occ_ranges, cpp_usings
            )
        )
        phases_ms["cpp_inherit"] = int((time.perf_counter() - t_phase) * 1000)

        # 9. Rust trait impl relationships.
        if rust is not None:
            t_phase = time.perf_counter()
            rows.extend(rust.build_trait_relationships())
            rust_ms += time.perf_counter() - t_phase
        phases_ms["rust"] = int(rust_ms * 1000)

        # 10. Bulk write relationships in one transaction.
        t_phase = time.perf_counter()
        conn.execute("DELETE FROM relationships")
        insert_rows = []
        for row in rows:
            evidence, truncated = _evidence(row.pop("evidence"))
            insert_rows.append(
                (
                    row["kind"],
                    row["status"],
                    row.get("source_site_id"),
                    row.get("source_symbol_id"),
                    row.get("target_symbol_id"),
                    row.get("target_key") or "",
                    row["rule_id"],
                    row["reason"],
                    evidence,
                    1 if truncated else 0,
                )
            )
        if insert_rows:
            conn.executemany(
                """
                INSERT INTO relationships(
                  kind, status, source_site_id, source_symbol_id, target_symbol_id,
                  target_key, rule_id, reason, evidence_json, evidence_truncated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                insert_rows,
            )
        if own_tx:
            conn.execute("COMMIT")
        phases_ms["write"] = int((time.perf_counter() - t_phase) * 1000)
    except Exception:
        if own_tx:
            conn.execute("ROLLBACK")
        raise

    REBUILD_MS = int((time.perf_counter() - started) * 1000)
    return {
        "relationships": len(rows),
        "relationship_rebuild_ms": REBUILD_MS,
        "relationship_phases_ms": phases_ms,
    }


def _build_relative_imports(sites: list[dict]) -> dict[tuple[str, str], list[tuple[str, str]]]:
    by_path_local: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for site in sites:
        if site["site_kind"] != "import":
            continue
        payload = site["_payload"]
        spec = str(payload.get("specifier") or "")
        if not spec.startswith("."):
            continue
        target = _relative_spec(site["path"], spec)
        for item in payload.get("names") or []:
            local = item.get("local")
            if local:
                exported = item.get("exported") or local
                by_path_local[(site["path"], local)].append((target, exported))
    return by_path_local


def _bind_sites(
    idx: _SymbolIndex,
    sites: list[dict],
    roles,
    rust=None,
    cpp_usings=None,
    cpp_func_local_using_ids: set[str] | None = None,
) -> list[dict]:
    out = []
    relative_imports = _build_relative_imports(sites)
    func_local_usings = cpp_func_local_using_ids or set()
    for site in sites:
        site_kind = site["site_kind"]
        if site_kind not in {"call", "reference"}:
            if site_kind == "http_route" and site["rule_id"] not in {"http.cpp.table", "http.rust.axum"}:
                out.extend(
                    _handler_binding(
                        site,
                        idx,
                        relative_imports,
                        roles,
                        rust=rust,
                        cpp_usings=cpp_usings,
                        cpp_func_local_using_ids=func_local_usings,
                    )
                )
            continue
        payload = site["_payload"]
        if payload.get("unavailable"):
            out.append(
                _rel(
                    kind="reference" if site_kind == "reference" else "call",
                    status="unresolved",
                    rule_id="lang.call",
                    reason="call fact is unavailable",
                    source_site_id=site["site_id"],
                    source_symbol_id=site["enclosing_symbol_id"],
                    evidence=[site["expression_text"]],
                )
            )
            continue
        name = payload.get("callee") or payload.get("name") or ""
        status, rule, targets, reason = _resolve_name(
            name,
            payload,
            site,
            idx,
            relative_imports,
            roles,
            rust=rust,
            cpp_usings=cpp_usings,
            cpp_func_local_using_ids=func_local_usings,
        )
        kind = "reference" if site_kind == "reference" else "call"
        if not targets:
            out.append(
                _rel(
                    kind=kind,
                    status="unresolved",
                    rule_id=rule,
                    reason=reason,
                    source_site_id=site["site_id"],
                    source_symbol_id=site["enclosing_symbol_id"],
                    evidence=[site["expression_text"]],
                )
            )
            continue
        status, rule, targets, reason = _cap(status, rule, targets, reason)
        for target in targets:
            out.append(
                _rel(
                    kind=kind,
                    status=status,
                    rule_id=rule,
                    reason=reason,
                    source_site_id=site["site_id"],
                    source_symbol_id=site["enclosing_symbol_id"],
                    target_symbol_id=target["symbol_id"],
                    target_key=target["_canonical_qualified"],
                    evidence=[site["expression_text"], target["signature"] or target["name"]],
                )
            )
    return out


def _handler_binding(
    site,
    idx: _SymbolIndex,
    relative_imports,
    roles,
    rust=None,
    cpp_usings=None,
    cpp_func_local_using_ids: set[str] | None = None,
) -> list[dict]:
    payload = site["_payload"]
    if payload.get("unavailable"):
        return []
    handler = payload.get("handler") or ""
    if not handler:
        return []
    status, rule, targets, reason = _resolve_name(
        handler,
        {"callee": handler, "args": None, "receiver": "", "qualifier": ""},
        site,
        idx,
        relative_imports,
        roles,
        rust=rust,
        cpp_usings=cpp_usings,
        cpp_func_local_using_ids=cpp_func_local_using_ids,
    )
    if status != "resolved" or len(targets) != 1:
        return []
    return [
        _rel(
            kind="handler_binding",
            status="resolved",
            rule_id=rule,
            reason="route handler argument is a direct binding",
            source_site_id=site["site_id"],
            source_symbol_id=site["enclosing_symbol_id"],
            target_symbol_id=targets[0]["symbol_id"],
            target_key=targets[0]["_canonical_qualified"],
            evidence=[site["expression_text"], targets[0]["name"]],
        )
    ]


def _resolve_name(
    name,
    payload,
    site,
    idx: _SymbolIndex,
    relative_imports,
    roles,
    rust=None,
    cpp_usings=None,
    cpp_func_local_using_ids: set[str] | None = None,
):
    if not name or name.startswith("<anonymous"):
        return "unresolved", "lang.call", [], "callee is not a named binding"
    qualifier = payload.get("qualifier") or ""
    receiver = payload.get("receiver") or ""
    arg_count = payload.get("args")
    site_path = site["path"]
    if rust is not None and site_path.lower().endswith(".rs"):
        return rust.resolve_call(name, qualifier, receiver, arg_count, site, idx, roles)
    is_cpp = structural_language(site_path) == "cpp"
    is_ref = site["site_kind"] == "reference"
    eff_args = None if is_ref else arg_count

    enclosing_id = site.get("enclosing_symbol_id")
    by_id = idx.by_id
    enc_sym = by_id.get(enclosing_id) if enclosing_id else None
    if enc_sym is not None:
        chain_t = enc_sym["_eff_scope_t"] + (f"{enc_sym['kind']}:{enc_sym['name']}",)
        scope_frame_t = enc_sym["_scope_frame_t"]
        scope_names_t = enc_sym["_scope_frame_names_t"]
    else:
        chain_t = ()
        scope_frame_t = ()
        scope_names_t = ()
    enc_local = enclosing_id if (cpp_func_local_using_ids and enclosing_id in cpp_func_local_using_ids) else None

    cache_key = (name, qualifier, receiver, eff_args, site_path, is_ref, chain_t, scope_frame_t, enc_local)
    cached = idx.resolve_cache.get(cache_key)
    if cached is not None:
        return cached

    res = _resolve_name_uncached(
        name,
        qualifier,
        receiver,
        eff_args,
        site_path,
        is_cpp,
        is_ref,
        chain_t,
        scope_frame_t,
        scope_names_t,
        enc_local,
        idx,
        relative_imports,
        roles,
        cpp_usings,
    )
    idx.resolve_cache[cache_key] = res
    return res


def _resolve_name_uncached(
    name: str,
    qualifier: str,
    receiver: str,
    eff_args,
    site_path: str,
    is_cpp: bool,
    is_ref: bool,
    chain_t: tuple[str, ...],
    scope_frame_t: tuple[str, ...] | None,
    scope_names_t: tuple[str, ...] | None,
    enc_local: str | None,
    idx: _SymbolIndex,
    relative_imports,
    roles,
    cpp_usings,
):
    target_kinds = _CPP_VALUE_KINDS if (is_cpp and is_ref) else _FUNCTION_KINDS
    if qualifier:
        if scope_frame_t is None or scope_names_t is None:
            return "unresolved", "bind.qualified", [], "caller scope is not available"
        res = _qualified(name, qualifier, eff_args, idx, scope_names_t, roles, kinds=target_kinds)
        if res[0] != "unresolved":
            return res
        if is_cpp and res[3] == "qualifier is not in the caller scope" and cpp_usings:
            via_using = _cpp_using_lookup(
                name,
                qualifier,
                eff_args,
                site_path,
                enc_local,
                idx,
                scope_frame_t,
                roles,
                cpp_usings,
                target_kinds,
                is_ref,
            )
            if via_using is not None:
                return via_using
        return res
    if receiver and receiver not in {"this", "self"}:
        return "unresolved", "lang.call", [], "receiver type is not known from syntax"
    scoped = _scope_lookup(name, site_path, chain_t, idx, is_cpp=is_cpp, is_ref=is_ref)
    if scoped:
        hits = _collapse_same_signature(scoped, roles) if is_cpp else scoped
        return _finish_hits(hits, eff_args, "bind.scope", "enclosing scope binding")
    if is_cpp:
        if cpp_usings and scope_frame_t is not None:
            via_using = _cpp_using_lookup(
                name,
                "",
                eff_args,
                site_path,
                enc_local,
                idx,
                scope_frame_t,
                roles,
                cpp_usings,
                target_kinds,
                is_ref,
            )
            if via_using is not None:
                return via_using
        if is_ref:
            return "unresolved", "lang.ref", [], "bare identifier has no scope or using binding"
        return _checkout_name(name, idx)
    imported = _import_lookup(name, site_path, idx, relative_imports)
    if imported is not None:
        return imported
    return _checkout_name(name, idx)


def _call_scope(site, by_id):
    """Lexical frames around the call. None when the stored scope is unusable.

    An empty list is a known global scope.
    """
    enclosing_id = site.get("enclosing_symbol_id")
    if not enclosing_id or enclosing_id not in by_id:
        return []
    sym = by_id[enclosing_id]
    if "_scope_frame" in sym:
        return sym["_scope_frame"]
    return _scope_frame(sym.get("scope_json"))


def _scope_frame(raw) -> list | None:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return None
    if isinstance(value, dict):
        if value.get("unavailable"):
            return None
        canonical = value.get("canonical_scope")
        if isinstance(canonical, list):
            return list(canonical)
        scope = value.get("scope")
        return list(scope) if isinstance(scope, list) else None
    if isinstance(value, list):
        return value
    return None


def _scope_names(labels) -> list[str]:
    names = []
    for label in labels:
        text = str(label)
        kind, _, name = text.partition(":")
        if name and kind in {"namespace", "class", "struct"}:
            names.append(name)
        elif text and ":" not in text:
            names.append(text)
    return names


def _plain_component(part: str) -> bool:
    return bool(part) and all(char.isalnum() or char == "_" for char in part)


def _component_exists(idx: _SymbolIndex, prefix: tuple[str, ...] | list[str], anchor: str) -> bool:
    return (tuple(prefix) + (anchor,)) in idx.component_prefixes


def _exact_qualified(
    idx: _SymbolIndex,
    components: list[str] | tuple[str, ...],
    kinds: frozenset[str] = _FUNCTION_KINDS,
) -> list[dict]:
    want = "::".join(components)
    bucket = idx.by_canonical_qualified.get(want)
    if not bucket:
        return []
    leaf = components[-1]
    return [row for row in bucket if row["kind"] in kinds and row["name"] == leaf]


def _collapse_same_signature(hits, roles) -> list:
    """Prefer one definition when a declaration and definition share a signature."""
    if len(hits) <= 1:
        return list(hits)
    groups: dict[tuple, list] = defaultdict(list)
    for row in hits:
        groups[(row["_canonical_qualified"], row["_param_key"] or row["params"])].append(row)
    chosen = []
    for group in groups.values():
        definitions = [
            row
            for row in group
            if roles.get(row["symbol_id"], set()) & {"definition", "decl_and_def"}
        ]
        if len(definitions) == 1:
            chosen.append(definitions[0])
        elif definitions:
            chosen.extend(definitions)
        else:
            chosen.append(group[0])
    return chosen


def _qualified(
    name: str,
    qualifier: str,
    arg_count,
    idx: _SymbolIndex,
    scope_names_t: tuple[str, ...],
    roles,
    kinds: frozenset[str] = _FUNCTION_KINDS,
):
    """Bind a qualified call from the caller's lexical scope.

    Components match exactly. A relative qualifier stops at the first scope
    that contains its first component. Absolute qualification starts at the
    global scope. Aliases, using directives, and inheritance are not searched.
    """
    cache_key = (name, qualifier, arg_count, scope_names_t, kinds)
    cached = idx.qualified_cache.get(cache_key)
    if cached is not None:
        return cached

    text = str(qualifier).strip()
    absolute = text.startswith("::")
    parts = [part for part in text.split("::") if part]
    if any(not _plain_component(part) for part in parts) or not _plain_component(name):
        res = ("unresolved", "bind.qualified", [], "qualifier is not a supported lexical path")
        idx.qualified_cache[cache_key] = res
        return res
    if not parts and not absolute:
        res = ("unresolved", "bind.qualified", [], "qualifier is not a supported lexical path")
        idx.qualified_cache[cache_key] = res
        return res
    if absolute:
        hits = _exact_qualified(idx, parts + [name], kinds=kinds)
        if not hits:
            res = ("unresolved", "bind.qualified", [], "absolute qualifier has no symbol")
        else:
            res = _finish_hits(
                _collapse_same_signature(hits, roles),
                arg_count,
                "bind.qualified",
                "absolute qualified name",
            )
        idx.qualified_cache[cache_key] = res
        return res
    first = parts[0]
    for length in range(len(scope_names_t), -1, -1):
        prefix = scope_names_t[:length]
        if (prefix + (first,)) not in idx.component_prefixes:
            continue
        hits = _exact_qualified(idx, list(prefix) + parts + [name], kinds=kinds)
        if not hits:
            res = (
                "unresolved",
                "bind.qualified",
                [],
                "qualifier is in this scope but the member is not",
            )
        else:
            res = _finish_hits(
                _collapse_same_signature(hits, roles),
                arg_count,
                "bind.qualified",
                "lexical qualified name",
            )
        idx.qualified_cache[cache_key] = res
        return res
    res = ("unresolved", "bind.qualified", [], "qualifier is not in the caller scope")
    idx.qualified_cache[cache_key] = res
    return res


def _scope_lookup(
    name: str,
    site_path: str,
    chain_t: tuple[str, ...],
    idx: _SymbolIndex,
    *,
    is_cpp: bool = False,
    is_ref: bool = False,
) -> list[dict]:
    table = idx.by_path_scope_ref if (is_cpp and is_ref) else idx.by_path_scope_func_type
    for length in range(len(chain_t), -1, -1):
        hits = table.get((site_path, chain_t[:length], name))
        if hits:
            return hits
    if is_cpp and not is_ref:
        for length in range(len(chain_t), 0, -1):
            prefix = chain_t[:length]
            if _label_kind(prefix[-1]) not in {"class", "struct"}:
                continue
            prefix_names_t = tuple(_scope_names(prefix))
            bucket = idx.cpp_class_methods_by_scope_names.get((prefix_names_t, name))
            if not bucket:
                continue
            file_local = _anonymous_scope(prefix)
            if file_local:
                hits = [row for row in bucket if row["path"] == site_path]
            else:
                hits = [row for row in bucket if not row["_anon_eff_scope"] or row["path"] == site_path]
            if hits:
                return hits
    if is_cpp and is_ref:
        ns_chain = tuple(lbl for lbl in chain_t if _label_kind(lbl) in {"namespace", "class", "struct"})
        for length in range(len(ns_chain), -1, -1):
            bucket = idx.cpp_unscoped_variants_by_scope.get((ns_chain[:length], name))
            if not bucket:
                continue
            hits = [row for row in bucket if not row["_anon_scope"] or row["path"] == site_path]
            if hits:
                return hits
    return []


def _import_lookup(name: str, site_path: str, idx: _SymbolIndex, relative_imports):
    entries = relative_imports.get((site_path, name))
    if not entries:
        return None
    for target, exported in entries:
        hits = idx.module_name_hits(target, exported)
        if len(hits) == 1:
            return "resolved", "bind.import", hits, "relative named import"
        if len(hits) > 1:
            return _finish_hits(hits, None, "bind.import", "imported name has several symbols")
    return None


def _checkout_name(name: str, idx: _SymbolIndex):
    hits = idx.functions_by_name.get(name)
    if not hits:
        return "unresolved", "lang.call", [], "no supported binding"
    if len(hits) == 1:
        return (
            "candidate",
            "name.unique",
            hits,
            "unique name is not a scope, import, or qualified binding",
        )
    return (
        "ambiguous",
        "name.many",
        hits,
        "same name in more than one scope; uniqueness is not a binding",
    )


def _finish_hits(hits, arg_count, rule, reason):
    if len(hits) == 1:
        return "resolved", rule, hits, reason
    if arg_count is not None:
        arity_hits = [row for row in hits if row["_arity"] == arg_count and not row["_variadic"]]
        if len(arity_hits) == 1:
            return "resolved", "bind.arity", arity_hits, "one overload matches the call arity"
        if len(arity_hits) > 1:
            return "ambiguous", "bind.arity", arity_hits, "several overloads match the call arity"
    return "ambiguous", rule, hits, "several symbols match this static rule"


def _pair_declarations(
    idx: _SymbolIndex,
    roles,
    *,
    via_using_ids: set[str] | None = None,
    ambiguous_owners: dict[str, list[dict]] | None = None,
) -> list[dict]:
    via_using = via_using_ids or set()
    ambiguous = ambiguous_owners or {}
    groups: dict[tuple, list] = defaultdict(list)
    by_id = idx.by_id
    for row in idx.cpp_symbols:
        if row["kind"] not in _FUNCTION_KINDS:
            continue
        if row["symbol_id"] in ambiguous:
            continue
        key = row["_param_key"]
        if not key:
            continue
        spec = row["_specialization"] or ""
        groups[(row["_canonical_qualified"], key, spec)].append(row)
    out = []
    for group in groups.values():
        decls = [row for row in group if "declaration" in roles.get(row["symbol_id"], set())]
        defs = [row for row in group if "definition" in roles.get(row["symbol_id"], set())]
        if len(decls) == 1 and len(defs) == 1 and decls[0]["symbol_id"] != defs[0]["symbol_id"]:
            reason = (
                "out-of-line definition via using-directive"
                if defs[0]["symbol_id"] in via_using
                else "same qualified source signature; declaration and definition stay distinct"
            )
            out.append(
                _rel(
                    kind="cpp_decl_def",
                    status="candidate",
                    rule_id="cpp.decl_def",
                    reason=reason,
                    source_symbol_id=decls[0]["symbol_id"],
                    target_symbol_id=defs[0]["symbol_id"],
                    target_key=defs[0]["_canonical_qualified"],
                    evidence=[decls[0]["signature"], defs[0]["signature"]],
                )
            )
        elif len(decls) > 1 or len(defs) > 1:
            for decl in decls[:ALTERNATIVE_CAP]:
                for definition in defs[:ALTERNATIVE_CAP]:
                    out.append(
                        _rel(
                            kind="cpp_decl_def",
                            status="ambiguous",
                            rule_id="cpp.decl_def",
                            reason="more than one declaration or definition shares this signature",
                            source_symbol_id=decl["symbol_id"],
                            target_symbol_id=definition["symbol_id"],
                            target_key=definition["_canonical_qualified"],
                            evidence=[decl["signature"], definition["signature"]],
                        )
                    )
    for def_id, cand_classes in ambiguous.items():
        definition = by_id.get(def_id)
        if definition is None:
            continue
        def_key = definition["_param_key"]
        if not def_key:
            continue
        def_spec = definition["_specialization"] or ""
        matching_decls: list[dict] = []
        seen_decls: set[str] = set()
        for cls in cand_classes:
            want_q = f"{cls['qualified_name']}::{definition['name']}"
            for cand in groups.get((want_q, def_key, def_spec), []):
                if (
                    "declaration" in roles.get(cand["symbol_id"], set())
                    and cand["symbol_id"] not in seen_decls
                ):
                    seen_decls.add(cand["symbol_id"])
                    matching_decls.append(cand)
        matching_decls.sort(key=lambda r: (r["qualified_name"], r["path"], r["symbol_id"]))
        for decl in matching_decls[:ALTERNATIVE_CAP]:
            out.append(
                _rel(
                    kind="cpp_decl_def",
                    status="ambiguous",
                    rule_id="cpp.decl_def",
                    reason="more than one class matches out-of-line owner via using-directive",
                    source_symbol_id=decl["symbol_id"],
                    target_symbol_id=definition["symbol_id"],
                    target_key=decl["qualified_name"],
                    evidence=[decl["signature"], definition["signature"]],
                )
            )
    return out


def _cap(status, rule, targets, reason):
    if len(targets) <= ALTERNATIVE_CAP:
        return status, rule, targets, reason
    return status, rule, targets[:ALTERNATIVE_CAP], reason + "; alternatives truncated"


def _arity(params: str) -> int | None:
    text = (params or "").strip()
    if text in {"", "()"}:
        return 0
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    if not text:
        return 0
    if "..." in text or "*args" in text or "* " in text:
        return None
    return text.count(",") + 1


def _variadic(params: str) -> bool:
    text = params or ""
    return "..." in text or "..." in text or "*args" in text


def _relative_spec(from_path: str, spec: str) -> str:
    base = Path(from_path).parent
    joined = (base / spec).as_posix()
    parts: list[str] = []
    for part in joined.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def _same_module(symbol_path: str, target: str) -> bool:
    stem_target = target
    for ext in (
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".d.ts",
    ):
        if symbol_path == target + ext or symbol_path == target:
            return True
        stem_target = stem_target
    return Path(symbol_path).with_suffix("").as_posix() == target or symbol_path == target


def _rel(**kwargs) -> dict:
    kwargs.setdefault("evidence", [])
    return kwargs


def _load(raw: str) -> dict:
    try:
        value = json.loads(raw if raw else "{}")
    except json.JSONDecodeError:
        return {"unavailable": True, "reason": "malformed payload"}
    if isinstance(value, dict):
        return value
    return {"unavailable": True, "reason": "payload is not an object"}


_PAYLOAD_CAP = 1000
_PAYLOAD_KEEP = (
    "callee",
    "qualifier",
    "receiver",
    "args",
    "handler",
    "classification",
    "path_known",
    "specifier",
    "names",
    "command",
    "lang",
    "path",
    "glob",
    "reexport",
    "scope",
    "type",
    "type_path",
    "trait",
    "trait_path",
    "registration",
    "plugin",
    "plugin_command",
    "external",
    "nest",
    "inline_nest_unknown",
    "base_path",
    "in_return_chain",
    "framework",
    "handler_kind",
    "handler_binding",
    "nest_kind",
    "prefix",
    "prefix_known",
    "inline_depth",
    "target_kind",
    "target_callee",
    "target_qualifier",
    "target_receiver",
    "spec",
    "system",
    "namespace",
    "name",
    "base",
    "absolute",
    "access",
    "virtual",
    "derived_id",
)


def _payload_text(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _shrink_payload(payload: dict) -> dict:
    kept = {"truncated": True}
    for key in _PAYLOAD_KEEP:
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, str) and len(value) > 160:
            kept[key] = value[:160]
        elif isinstance(value, list):
            kept[key] = value[:8]
        elif isinstance(value, (int, float, bool)) or value is None:
            kept[key] = value
        elif isinstance(value, str):
            kept[key] = value
    return kept


def _payload(payload: dict) -> tuple[str, bool]:
    """Store a site payload as valid JSON within the byte cap.

    Oversized values are shortened before serialization. The result is never a
    sliced JSON string and never an empty object standing in for a lost fact.
    """
    if not isinstance(payload, dict):
        return (
            _payload_text({"unavailable": True, "reason": "payload is not an object"}),
            True,
        )
    raw = _payload_text(payload)
    if len(raw.encode("utf-8")) <= _PAYLOAD_CAP:
        return raw, False
    shrunk = _shrink_payload(payload)
    raw = _payload_text(shrunk)
    if len(raw.encode("utf-8")) <= _PAYLOAD_CAP:
        return raw, True
    return (
        _payload_text({"unavailable": True, "reason": "payload exceeded the stored fact budget"}),
        True,
    )


def _evidence(items: list[str]) -> tuple[str, bool]:
    truncated = False
    kept = []
    for item in items[:EVIDENCE_ITEMS]:
        text, cut = clip(str(item), EVIDENCE_CHARS)
        truncated = truncated or cut
        kept.append(text)
    if len(items) > EVIDENCE_ITEMS:
        truncated = True
    return json.dumps(kept, ensure_ascii=True), truncated


def _refresh_derived_http(
    conn,
    *,
    sites: list[dict] | None = None,
    idx: _SymbolIndex | None = None,
    roles: dict[str, set[str]] | None = None,
) -> None:
    """Recompute suffix and handler links from stored facts.

    The request file keeps its raw normalizer dependency. A changed
    normalizer file updates the derived suffix here without reparsing the
    request.
    """
    facts: dict[tuple[str, str], dict] = {}
    dupes: set[tuple[str, str]] = set()
    if sites is not None and idx is not None:
        by_id = idx.by_id
        for site in sites:
            if site["site_kind"] != "normalizer":
                continue
            enc = site.get("enclosing_symbol_id")
            sym = by_id.get(enc) if enc else None
            if sym is None:
                continue
            key = (site["path"], sym["name"])
            if key in facts:
                dupes.add(key)
            facts[key] = site["_payload"]
    else:
        rows = conn.execute(
            """
            SELECT s.path AS path, sym.name AS name, s.payload_json AS payload
            FROM sites s
            JOIN symbols sym ON sym.symbol_id = s.enclosing_symbol_id
            WHERE s.site_kind = 'normalizer'
            """
        )
        for row in rows:
            key = (row["path"], row["name"])
            if key in facts:
                dupes.add(key)
            facts[key] = _load(row["payload"])
    for key in dupes:
        facts.pop(key, None)

    if sites is not None:
        pending = [
            site for site in sites if site.get("norm_tail") is not None and site.get("norm_name") is not None
        ]
    else:
        pending = conn.execute(
            """
            SELECT site_id, path, norm_name, norm_spec, norm_tail
            FROM sites
            WHERE norm_tail IS NOT NULL AND norm_name IS NOT NULL
            """
        ).fetchall()

    matched_updates: list[tuple] = []
    unmatched_updates: list[tuple] = []
    for site in pending:
        fact = _normalizer_fact(
            conn, facts, site["path"], site["norm_spec"] or "", site["norm_name"], idx=idx
        )
        if fact and fact.get("boundary") == "conditional_slash":
            if isinstance(site, dict):
                site["http_suffix"] = site["norm_tail"]
                site["http_boundary"] = "conditional_slash"
                site["http_path"] = None
                site["resolution"] = "candidate"
            matched_updates.append((site["norm_tail"], site["site_id"]))
        else:
            if isinstance(site, dict):
                site["http_suffix"] = None
                site["http_boundary"] = None
                site["http_path"] = None
                site["resolution"] = "unresolved"
            unmatched_updates.append((site["site_id"],))

    if matched_updates:
        conn.executemany(
            """
            UPDATE sites
            SET http_suffix = ?, http_boundary = 'conditional_slash',
                http_path = NULL, resolution = 'candidate'
            WHERE site_id = ?
            """,
            matched_updates,
        )
    if unmatched_updates:
        conn.executemany(
            """
            UPDATE sites
            SET http_suffix = NULL, http_boundary = NULL, http_path = NULL,
                resolution = 'unresolved'
            WHERE site_id = ?
            """,
            unmatched_updates,
        )

    _bind_handler_pointers(conn, sites=sites, idx=idx, roles=roles)


def _normalizer_fact(
    conn, facts: dict, from_path: str, spec: str, name: str, *, idx: _SymbolIndex | None = None
) -> dict | None:
    paths = _normalizer_files(conn, from_path, spec, idx=idx)
    if len(paths) != 1:
        return None
    return facts.get((paths[0], name))


def _normalizer_files(
    conn, from_path: str, spec: str, *, idx: _SymbolIndex | None = None
) -> list[str]:
    if spec == "":
        return [from_path]
    if not spec.startswith("."):
        return []
    resolved = _strict_relative(from_path, spec)
    if not resolved:
        return []
    if idx is not None:
        return list(idx.files_by_module_key.get(resolved, ()))
    rows = [row["path"] for row in conn.execute("SELECT path FROM files")]
    return [path for path in rows if _same_module(path, resolved)]


def _strict_relative(from_path: str, spec: str) -> str | None:
    """Resolve one relative specifier. Excess '..' is outside the checkout."""
    parts = list(Path(from_path).parent.parts)
    for part in Path(spec).parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        if part.startswith("/") or part == "":
            return None
        parts.append(part)
    return "/".join(parts)


def _scope_json(symbol) -> str:
    extra = {}
    if symbol.param_key:
        extra["param_key"] = symbol.param_key
    if getattr(symbol, "impl_trait", None):
        extra["impl_trait"] = symbol.impl_trait
    if getattr(symbol, "impl_trait_path", None):
        extra["impl_trait_path"] = symbol.impl_trait_path
    if getattr(symbol, "impl_type_path", None):
        extra["impl_type_path"] = symbol.impl_type_path
    if getattr(symbol, "path_attr", False):
        extra["path_attr"] = True
    if getattr(symbol, "enum_scoped", None) is not None:
        extra["enum_scoped"] = bool(symbol.enum_scoped)
    if getattr(symbol, "specialization", None):
        extra["specialization"] = symbol.specialization
    if getattr(symbol, "is_virtual", False):
        extra["virtual"] = True
    if getattr(symbol, "is_override", False):
        extra["override"] = True
    if getattr(symbol, "out_of_line", False):
        extra["out_of_line"] = True
    if extra:
        return json.dumps({"scope": symbol.scope, **extra}, ensure_ascii=True)
    return json.dumps(symbol.scope, ensure_ascii=True)


def _stored_scope(raw) -> list:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if isinstance(value, dict):
        scope = value.get("scope") or []
        return list(scope) if isinstance(scope, list) else []
    if isinstance(value, list):
        return value
    return []


def _stored_scope_field(raw, key: str) -> str | None:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return None
    if isinstance(value, dict):
        field = value.get(key)
        return field if isinstance(field, str) and field else None
    return None


def _stored_scope_bool(raw, key: str) -> bool:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return False
    return isinstance(value, dict) and bool(value.get(key))


def _stored_param_key(raw) -> str | None:
    return _stored_scope_field(raw, "param_key")


def _stored_impl_trait(raw) -> str | None:
    return _stored_scope_field(raw, "impl_trait")


def _stored_impl_trait_path(raw) -> str | None:
    return _stored_scope_field(raw, "impl_trait_path")


def _stored_impl_type_path(raw) -> str | None:
    return _stored_scope_field(raw, "impl_type_path")


def _stored_path_attr(raw) -> bool:
    return _stored_scope_bool(raw, "path_attr")


def _stored_enum_scoped(raw) -> bool:
    return _stored_scope_bool(raw, "enum_scoped")


def _stored_specialization(raw) -> str | None:
    return _stored_scope_field(raw, "specialization")


def _stored_is_virtual(raw) -> bool:
    return _stored_scope_bool(raw, "virtual")


def _stored_is_override(raw) -> bool:
    return _stored_scope_bool(raw, "override")


def _stored_out_of_line(raw) -> bool:
    return _stored_scope_bool(raw, "out_of_line")


def _stored_canonical_owner(raw) -> str | None:
    return _stored_scope_field(raw, "canonical_owner")


def _stored_canonical_qualified(raw) -> str | None:
    return _stored_scope_field(raw, "canonical_qualified")


def _stored_canonical_scope(raw) -> list[str] | None:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return None
    if isinstance(value, dict):
        scope = value.get("canonical_scope")
        if isinstance(scope, list):
            return list(scope)
    return None


def _canonical_qualified(row: dict) -> str:
    cached = row.get("_canonical_qualified")
    if cached is not None:
        return cached
    return _stored_canonical_qualified(row.get("scope_json")) or row["qualified_name"]


def _effective_scope(row: dict) -> list[str]:
    cached = row.get("_eff_scope")
    if cached is not None:
        return cached
    canonical = _stored_canonical_scope(row.get("scope_json"))
    if canonical is not None:
        return canonical
    return _stored_scope(row.get("scope_json"))


def _bind_handler_pointers(
    conn,
    *,
    sites: list[dict] | None = None,
    idx: _SymbolIndex | None = None,
    roles: dict[str, set[str]] | None = None,
) -> None:
    """Bind a member pointer from its recorded lexical scope.

    A missing scope is unknown context and stays unresolved. An empty scope
    is known global scope. Lookup stops at the first scope that contains the
    first qualifier.
    """
    if idx is None or roles is None:
        indexed_files = sorted(row["path"] for row in conn.execute("SELECT path FROM files"))
        symbols = [_hydrate_symbol(dict(row)) for row in conn.execute("SELECT * FROM symbols")]
        roles = defaultdict(set)
        for row in conn.execute("SELECT symbol_id, role FROM occurrences"):
            roles[row["symbol_id"]].add(row["role"])
        idx = _SymbolIndex(symbols, indexed_files)
        idx.finalize_post_canonical()
    if sites is not None:
        target_sites = [
            site
            for site in sites
            if site.get("handler_key") and site["rule_id"] in {"http.cpp.table", "dispatch.table"}
        ]
    else:
        target_sites = conn.execute(
            """
            SELECT site_id, path, handler_key, payload_json
            FROM sites
            WHERE handler_key IS NOT NULL AND handler_key != ''
              AND rule_id IN ('http.cpp.table', 'dispatch.table')
            """
        ).fetchall()

    updates: list[tuple] = []
    for site in target_sites:
        payload = dict(site["_payload"]) if isinstance(site, dict) and "_payload" in site else _load(site["payload_json"])
        decision = _resolve_member_pointer(
            site["path"],
            site["handler_key"],
            payload,
            idx,
            roles,
        )
        payload["handler_binding"] = decision["binding"]
        if decision["alternatives"]:
            payload["handler_alternatives"] = decision["alternatives"]
        else:
            payload.pop("handler_alternatives", None)
        payload["handler_alternatives_truncated"] = decision["truncated"]
        raw_payload = json.dumps(payload, ensure_ascii=True, sort_keys=True)
        if isinstance(site, dict):
            site["handler_symbol_id"] = decision["symbol_id"]
            site["payload_json"] = raw_payload
            site["_payload"] = payload
        updates.append((decision["symbol_id"], raw_payload, site["site_id"]))

    if updates:
        conn.executemany(
            """
            UPDATE sites
            SET handler_symbol_id = ?, payload_json = ?
            WHERE site_id = ?
            """,
            updates,
        )


def _resolve_member_pointer(path, handler_key, payload, idx: _SymbolIndex, roles) -> dict:
    empty = {"binding": "unresolved", "symbol_id": None, "alternatives": [], "truncated": False}
    if "handler_scope" not in payload or not isinstance(payload.get("handler_scope"), list):
        return empty
    parts = [part for part in str(handler_key).split("::") if part]
    if len(parts) < 2:
        return empty
    absolute = bool(payload.get("handler_absolute"))
    lexical = [str(item) for item in payload["handler_scope"]]
    resolved = _resolve_qualifiers(parts[:-1], lexical, absolute, idx, path)
    if resolved is None or resolved.get("status") != "class":
        return empty
    members = _class_members(resolved["symbol"], parts[-1], idx, path)
    return _choose_handler(members, roles)


def _resolve_qualifiers(qualifiers, lexical, absolute, idx: _SymbolIndex, path) -> dict | None:
    if absolute:
        starts = [()]
    else:
        frame = tuple(lexical)
        starts = [frame[:length] for length in range(len(frame), -1, -1)]
    for start in starts:
        found = _resolve_from(qualifiers, start, idx, path)
        if found.get("status") == "missing":
            continue
        return found
    return None


def _resolve_from(qualifiers, start: tuple[str, ...], idx: _SymbolIndex, path) -> dict:
    current = start
    for index, component in enumerate(qualifiers):
        limited = _anonymous_scope(current)
        classes = _classes_named(idx, component, current, path, limited)
        namespace = _namespace_exists(idx, current, component, path, limited)
        if classes and namespace:
            return {"status": "ambiguous"}
        if len(classes) > 1:
            return {"status": "ambiguous"}
        if len(classes) == 1:
            cls = classes[0]
            current = cls["_scope_t"] + (f"{cls['kind']}:{cls['name']}",)
            if index == len(qualifiers) - 1:
                return {"status": "class", "symbol": cls}
            continue
        if namespace:
            current = current + (f"namespace:{component}",)
            continue
        return {"status": "missing" if index == 0 else "unresolved"}
    return {"status": "unresolved"}


def _classes_named(idx: _SymbolIndex, name: str, scope: tuple[str, ...], path: str, limited: bool) -> list[dict]:
    bucket = idx.classes_by_scope_name.get((scope, name))
    if not bucket:
        return []
    if limited:
        return [row for row in bucket if row["path"] == path]
    return bucket


def _namespace_exists(idx: _SymbolIndex, scope: tuple[str, ...], name: str, path: str, limited: bool) -> bool:
    prefix = scope + (f"namespace:{name}",)
    if limited:
        ns_set = idx.ns_prefixes_by_path.get(path)
        return ns_set is not None and prefix in ns_set
    return prefix in idx.ns_prefixes_global


def _anonymous_scope(scope) -> bool:
    return any(label == "namespace:<anonymous>" for label in scope)


def _class_members(class_symbol: dict, member_name: str, idx: _SymbolIndex, path: str) -> list[dict]:
    expected_t = class_symbol["_stored_scope_label_names_t"] + (class_symbol["name"],)
    bucket = idx.members_by_class_key.get((expected_t, member_name))
    if not bucket:
        return []
    if class_symbol["_anon_scope"]:
        return [row for row in bucket if row["path"] == path]
    return [row for row in bucket if not row["_anon_eff_scope"] or row["path"] == path]


def _label_name(label: str) -> str:
    return label.split(":", 1)[1] if ":" in label else label


def _label_kind(label: str) -> str:
    return label.split(":", 1)[0] if ":" in label else ""


def _choose_handler(members, roles) -> dict:
    empty = {"binding": "unresolved", "symbol_id": None, "alternatives": [], "truncated": False}
    if not members:
        return empty
    keys = [row["_param_key"] for row in members]
    if any(key is None for key in keys):
        return _ambiguous_handlers(members, roles, "incomplete signature")
    if len(set(keys)) != 1:
        return _ambiguous_handlers(members, roles, "overload")
    defs = [row for row in members if "definition" in roles.get(row["symbol_id"], set())]
    if len(defs) == 1:
        return {
            "binding": "definition",
            "symbol_id": defs[0]["symbol_id"],
            "alternatives": [],
            "truncated": False,
        }
    if len(defs) > 1:
        return _ambiguous_handlers(defs, roles, "multiple definitions")
    return empty


def _ambiguous_handlers(members, roles, _reason) -> dict:
    ordered = sorted(members, key=lambda row: (row["path"], row["qualified_name"], row["symbol_id"]))
    shown = ordered[:ALTERNATIVE_CAP]
    alternatives = []
    for row in shown:
        role_set = roles.get(row["symbol_id"], set())
        if "definition" in role_set:
            role = "definition"
        elif "declaration" in role_set:
            role = "declaration"
        else:
            role = "unknown"
        alternatives.append(
            {
                "symbol_id": row["symbol_id"],
                "name": row["qualified_name"],
                "path": row["path"],
                "role": role,
            }
        )
    return {
        "binding": "ambiguous",
        "symbol_id": None,
        "alternatives": alternatives,
        "truncated": len(ordered) > ALTERNATIVE_CAP,
    }


def weaker(left: str, right: str) -> str:
    if _STATUS_RANK[left] <= _STATUS_RANK[right]:
        return left
    return right


def _strip_rust_generics(text: str) -> str:
    """Strip balanced `<...>` generic/turbofish arguments from a Rust path."""
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "<":
            if depth == 0:
                while out and out[-1].isspace():
                    out.pop()
                if len(out) >= 2 and out[-2] == ":" and out[-1] == ":":
                    out.pop()
                    out.pop()
            depth += 1
        elif ch == ">" and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _is_rust_crate_root(in_crate: str) -> bool:
    parts = PurePosixPath(in_crate).parts
    if in_crate in {"src/lib.rs", "src/main.rs", "build.rs"}:
        return True
    if len(parts) == 3 and parts[:2] == ("src", "bin") and parts[2].endswith(".rs"):
        return True
    if len(parts) == 4 and parts[:2] == ("src", "bin") and parts[3] == "main.rs":
        return True
    if len(parts) == 2 and parts[0] in {"tests", "examples", "benches"} and parts[1].endswith(".rs"):
        return True
    return False


def _find_cargo_dir(rel_path: str, indexed_files: set[str], checkout: Path | None) -> str | None:
    parent = PurePosixPath(rel_path).parent
    while True:
        anc = "" if str(parent) in {"", "."} else parent.as_posix()
        cargo = f"{anc}/Cargo.toml" if anc else "Cargo.toml"
        if cargo in indexed_files:
            return anc
        if checkout is not None and (checkout / cargo).is_file():
            return anc
        if not anc:
            return None
        parent = parent.parent


def _relative_to_dir(rel_path: str, base_dir: str) -> str:
    if not base_dir:
        return rel_path
    prefix = base_dir + "/"
    return rel_path[len(prefix) :] if rel_path.startswith(prefix) else rel_path


def _format_rust_file_detail(prev_detail: str, info: dict) -> str:
    payload: dict = {
        "crate_root": info["crate_root"],
        "module_path": info["module_path"],
    }
    if prev_detail:
        try:
            existing = json.loads(prev_detail)
        except json.JSONDecodeError:
            payload["note"] = prev_detail
        else:
            if isinstance(existing, dict) and existing.get("note"):
                payload["note"] = existing["note"]
    return json.dumps(payload, ensure_ascii=True, sort_keys=True)


def _compute_rust_file_info(
    conn,
    idx: _SymbolIndex,
    roles,
    checkout: Path | None,
    *,
    indexed_files: list[str] | None = None,
) -> dict[str, dict]:
    indexed_set = (
        set(indexed_files)
        if indexed_files is not None
        else {row["path"] for row in conn.execute("SELECT path FROM files")}
    )
    fs_rows = conn.execute(
        "SELECT path, detail FROM file_structure WHERE language = 'rust'"
    ).fetchall()
    rust_files = {row["path"] for row in fs_rows}
    if not rust_files:
        rust_files = {row["path"] for row in idx.rust_symbols}
    if not rust_files:
        return {}

    mod_decls: dict[str, list[tuple[list[str], str]]] = defaultdict(list)
    for row in idx.rust_symbols:
        if row["kind"] != "module":
            continue
        if "declaration" not in roles.get(row["symbol_id"], set()):
            continue
        if row["_path_attr"]:
            continue
        scope = row["_scope"]
        if any(_label_kind(label) != "module" for label in scope):
            continue
        inline_mods = [_label_name(label) for label in scope]
        mod_decls[row["path"]].append((inline_mods, row["name"]))

    crate_dirs: dict[str, str | None] = {
        path: _find_cargo_dir(path, indexed_set, checkout) for path in rust_files
    }
    roots: list[tuple[str, str, str]] = []
    for path in sorted(rust_files):
        cdir = crate_dirs[path]
        if cdir is None:
            continue
        in_crate = _relative_to_dir(path, cdir)
        if _is_rust_crate_root(in_crate):
            roots.append((path, cdir, in_crate))

    info: dict[str, dict] = {}
    for root_path, cdir, in_crate in roots:
        info[root_path] = {"crate_root": root_path, "module_path": []}
        queue: deque[tuple[str, list[str], bool]] = deque([(root_path, [], True)])
        visited = {root_path}
        while queue:
            parent_path, parent_mod, is_root = queue.popleft()
            p = PurePosixPath(parent_path)
            if is_root:
                if in_crate in {"src/lib.rs", "src/main.rs", "build.rs"} or p.name == "main.rs":
                    base_dirs = [p.parent]
                else:
                    base_dirs = [p.parent / p.stem, p.parent]
            elif p.name == "mod.rs":
                base_dirs = [p.parent]
            else:
                base_dirs = [p.parent / p.stem]
            for inline_mods, mod_name in mod_decls.get(parent_path, []):
                found_child = None
                for base in base_dirs:
                    search_dir = base.joinpath(*inline_mods) if inline_mods else base
                    for candidate in (
                        (search_dir / f"{mod_name}.rs").as_posix(),
                        (search_dir / mod_name / "mod.rs").as_posix(),
                    ):
                        if candidate in rust_files and crate_dirs.get(candidate) == cdir:
                            found_child = candidate
                            break
                    if found_child is not None:
                        break
                if found_child is None or found_child in visited:
                    continue
                if found_child in info and info[found_child]["crate_root"] != root_path:
                    continue
                visited.add(found_child)
                child_mod = parent_mod + inline_mods + [mod_name]
                info[found_child] = {"crate_root": root_path, "module_path": child_mod}
                queue.append((found_child, child_mod, False))

    for path in rust_files:
        if path not in info:
            info[path] = {"crate_root": None, "module_path": "unknown"}

    if fs_rows:
        updates = [
            (_format_rust_file_detail(row["detail"] or "", info[row["path"]]), row["path"])
            for row in fs_rows
        ]
        conn.executemany("UPDATE file_structure SET detail = ? WHERE path = ?", updates)
    return info


def _build_rust_index(
    conn,
    idx: _SymbolIndex,
    sites,
    roles,
    occ_ranges,
    *,
    indexed_files: list[str] | None = None,
    checkout: Path | None = None,
) -> _RustIndex | None:
    if not idx.rust_symbols and not any(site["path"].lower().endswith(".rs") for site in sites):
        return None
    file_info = _compute_rust_file_info(conn, idx, roles, checkout, indexed_files=indexed_files)
    if not file_info:
        has_rust = bool(idx.rust_symbols) or any(
            site["path"].lower().endswith(".rs") for site in sites
        )
        if not has_rust:
            return None
    return _RustIndex(file_info, idx, sites, roles, occ_ranges)


class _RustIndex:
    """In-crate module, use/pub-use, and trait/impl resolution for Rust files."""

    def __init__(
        self, file_info: dict[str, dict], idx: _SymbolIndex, sites: list[dict], roles, occ_ranges
    ) -> None:
        self.file_info = file_info
        self.idx = idx
        self.symbols = idx.symbols
        self.sites = sites
        self.roles = roles
        self.occ_ranges = occ_ranges
        self.rust_symbols = idx.rust_symbols

        self.by_path_qname: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.by_path_scope_name: dict[tuple[str, tuple[str, ...], str], list[dict]] = defaultdict(list)
        self.by_path_scope: dict[tuple[str, tuple[str, ...]], list[dict]] = defaultdict(list)
        self.self_candidates: dict[tuple[str, str], list[dict]] = defaultdict(list)

        for row in self.rust_symbols:
            path = row["path"]
            scope = row["_scope"]
            scope_t = row["_scope_t"]
            name = row["name"]
            self.by_path_qname[(path, row["qualified_name"])].append(row)
            self.by_path_scope_name[(path, scope_t, name)].append(row)
            self.by_path_scope[(path, scope_t)].append(row)
            if scope:
                tail = scope[-1]
                tkind = _label_kind(tail)
                if (tkind == "impl" and row["kind"] in {"method", "associated_function", "const"}) or (
                    tkind == "enum" and row["kind"] == "variant"
                ):
                    self.self_candidates[(_label_name(tail), name)].append(row)

        self.crate_modules: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        self.crate_items: dict[str, dict[tuple[str, ...], list[dict]]] = defaultdict(lambda: defaultdict(list))
        self.crate_known: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        self.crate_reexports: dict[str, dict[tuple[str, ...], list[tuple[str, ...]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self.crate_glob_reexports: dict[str, dict[tuple[str, ...], list[tuple[str, ...]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self.uses_by_path: dict[str, list[dict]] = defaultdict(list)
        self.impl_sites: list[dict] = []

        self._symbol_path_cache: dict[tuple, tuple] | None = None
        self._call_cache: dict[tuple, tuple] = {}

        self._index_modules_and_items()
        self._index_uses_and_reexports()
        self._index_external_impl_methods()
        self._symbol_path_cache = {}

    def _file_crate(self, path: str) -> tuple[str | None, list[str] | None]:
        entry = self.file_info.get(path)
        if not entry or not entry["crate_root"] or not isinstance(entry["module_path"], list):
            return None, None
        return entry["crate_root"], entry["module_path"]

    def _index_modules_and_items(self) -> None:
        for path, entry in self.file_info.items():
            crate_root = entry.get("crate_root")
            mod_path = entry.get("module_path")
            if not crate_root or not isinstance(mod_path, list):
                continue
            for idx in range(len(mod_path) + 1):
                self.crate_modules[crate_root].add(tuple(mod_path[:idx]))

        for row in self.rust_symbols:
            crate_root, file_mod = self._file_crate(row["path"])
            if crate_root is None or file_mod is None:
                continue
            scope = row["_scope"]
            if any(_label_kind(label) in {"function", "method", "associated_function"} for label in scope):
                continue
            abs_path = tuple(file_mod) + row["_stored_scope_label_names_t"] + (row["name"],)
            self._add_crate_item(crate_root, abs_path, row)
            if row["kind"] == "module":
                self.crate_modules[crate_root].add(abs_path)

    def _add_crate_item(self, crate_root: str, abs_path: tuple[str, ...], row: dict) -> None:
        bucket = self.crate_items[crate_root][abs_path]
        sid = row["symbol_id"]
        if not any(existing["symbol_id"] == sid for existing in bucket):
            bucket.append(row)

    def _index_uses_and_reexports(self) -> None:
        pending_reexports: list[tuple[str, list[str], dict]] = []
        for site in self.sites:
            sk = site["site_kind"]
            if sk == "rust_impl":
                self.impl_sites.append(site)
                continue
            if sk != "import":
                continue
            payload = site["_payload"]
            if payload.get("lang") != "rust":
                continue
            use_scope = [str(item) for item in (payload.get("scope") or [])]
            entry = {
                "path": site["path"],
                "scope": use_scope,
                "segs": [str(item) for item in (payload.get("path") or [])],
                "names": [item for item in (payload.get("names") or []) if isinstance(item, dict)],
                "glob": bool(payload.get("glob")),
                "reexport": bool(payload.get("reexport")),
            }
            self.uses_by_path[site["path"]].append(entry)
            if entry["reexport"]:
                crate_root, file_mod = self._file_crate(site["path"])
                if crate_root is not None and file_mod is not None:
                    if not any(_label_kind(label) != "module" for label in use_scope):
                        use_mod = list(file_mod) + [_label_name(label) for label in use_scope]
                        for item in entry["names"]:
                            local = item.get("local")
                            if local:
                                self.crate_known[crate_root].add(tuple(use_mod + [local]))
                        pending_reexports.append((crate_root, use_mod, entry))

        for entries in self.uses_by_path.values():
            entries.sort(key=lambda item: len(item["scope"]), reverse=True)

        for crate_root, use_mod, entry in pending_reexports:
            if entry["glob"]:
                kind, target = self._resolve_raw_path(crate_root, use_mod, entry["segs"])
                if kind == "in_crate" and target is not None:
                    self.crate_glob_reexports[crate_root][tuple(use_mod)].append(target)
                continue
            for item in entry["names"]:
                exported = item.get("exported") or ""
                local = item.get("local") or ""
                if not exported or not local:
                    continue
                raw = list(entry["segs"]) if exported == "self" else list(entry["segs"]) + [exported]
                kind, target = self._resolve_raw_path(crate_root, use_mod, raw)
                if kind == "in_crate" and target is not None:
                    self.crate_reexports[crate_root][tuple(use_mod + [local])].append(target)

    def _index_external_impl_methods(self) -> None:
        for row in self.rust_symbols:
            if row["kind"] not in {"method", "associated_function"}:
                continue
            scope = row["_scope"]
            if not scope or _label_kind(scope[-1]) != "impl":
                continue
            type_path = row["_impl_type_path"] or _label_name(scope[-1])
            crate_root, file_mod = self._file_crate(row["path"])
            if crate_root is None or file_mod is None:
                continue
            mod_scope = [label for label in scope[:-1] if _label_kind(label) == "module"]
            status, _rule, hits, _reason = self._resolve_symbol_path(
                row["path"], mod_scope, type_path, kinds=_RUST_TYPE_KINDS
            )
            if status in {"resolved", "candidate"} and len(hits) == 1:
                target_type = hits[0]
                t_root, t_mod = self._file_crate(target_type["path"])
                if t_root == crate_root and t_mod is not None:
                    type_abs = tuple(t_mod) + target_type["_stored_scope_label_names_t"] + (target_type["name"],)
                    self._add_crate_item(crate_root, type_abs + (row["name"],), row)

    def _in_crate_anchor(self, crate_root: str, cur_mod: list[str], first: str) -> bool:
        cand = tuple(cur_mod) + (first,)
        return (
            cand in self.crate_modules[crate_root]
            or cand in self.crate_items[crate_root]
            or cand in self.crate_known[crate_root]
            or cand in self.crate_reexports[crate_root]
        )

    def _resolve_raw_path(
        self, crate_root: str, cur_mod: list[str], segments: list[str]
    ) -> tuple[str, tuple[str, ...] | None]:
        if not segments:
            return "unresolved", None
        first = segments[0]
        if first == "::" or first in _RUST_STDLIB_CRATES:
            return "extern", None
        if first == "crate":
            return "in_crate", tuple(segments[1:])
        if first == "self":
            return "in_crate", tuple(cur_mod) + tuple(segments[1:])
        if first == "super":
            n_super = 0
            while n_super < len(segments) and segments[n_super] == "super":
                n_super += 1
            if n_super > len(cur_mod):
                return "excess_super", None
            base = cur_mod[: len(cur_mod) - n_super]
            return "in_crate", tuple(base) + tuple(segments[n_super:])
        if self._in_crate_anchor(crate_root, cur_mod, first):
            return "in_crate", tuple(cur_mod) + tuple(segments)
        return "extern", None

    def _items_at(self, crate_root: str, target: tuple[str, ...], kinds: frozenset[str] | set[str] | None) -> list[dict]:
        rows = self.crate_items[crate_root].get(target)
        if not rows:
            return []
        if kinds is None:
            return list(rows)
        return [row for row in rows if row["kind"] in kinds]

    def _resolve_target_symbols(
        self, crate_root: str, target: tuple[str, ...], *, kinds: frozenset[str] | set[str] | None
    ) -> tuple[list[dict], int, bool]:
        """Follow pub use reexports. Returns (hits, hops, via_glob)."""
        direct = self._items_at(crate_root, target, kinds)
        if direct:
            return direct, 0, False
        reexports = self.crate_reexports.get(crate_root)
        glob_reexports = self.crate_glob_reexports.get(crate_root)
        if not reexports and not glob_reexports:
            return [], 0, False
        seen = {target}
        frontier: deque[tuple[tuple[str, ...], int, bool]] = deque([(target, 0, False)])
        found: list[tuple[list[dict], int, bool]] = []
        while frontier:
            path, hops, via_glob = frontier.popleft()
            if hops >= 6:
                continue
            for split in range(len(path), 0, -1):
                head = path[:split]
                tail = path[split:]
                if reexports:
                    for redirected in reexports.get(head, ()):
                        nxt = redirected + tail
                        if nxt in seen:
                            continue
                        seen.add(nxt)
                        hits = self._items_at(crate_root, nxt, kinds)
                        if hits:
                            found.append((hits, hops + 1, via_glob))
                        else:
                            frontier.append((nxt, hops + 1, via_glob))
                if tail and glob_reexports:
                    for glob_mod in glob_reexports.get(head, ()):
                        nxt = glob_mod + tail
                        if nxt in seen:
                            continue
                        seen.add(nxt)
                        hits = self._items_at(crate_root, nxt, kinds)
                        if hits:
                            found.append((hits, hops + 1, True))
                        else:
                            frontier.append((nxt, hops + 1, True))
            if found:
                min_hops = min(h for _, h, _ in found)
                combined: list[dict] = []
                seen_ids: set[str] = set()
                any_glob = False
                for group, h, g in found:
                    if h == min_hops:
                        any_glob = any_glob or g
                        for sym in group:
                            if sym["symbol_id"] not in seen_ids:
                                seen_ids.add(sym["symbol_id"])
                                combined.append(sym)
                return combined, min_hops, any_glob
        return [], 0, False

    def _visible_uses(self, path: str, caller_chain: list[str]) -> list[dict]:
        entries = self.uses_by_path.get(path)
        if not entries:
            return []
        clen = len(caller_chain)
        return [
            entry
            for entry in entries
            if len(entry["scope"]) <= clen and caller_chain[: len(entry["scope"])] == entry["scope"]
        ]

    def _use_mod(self, file_mod: list[str], use_scope: list[str]) -> list[str]:
        return list(file_mod) + [_label_name(label) for label in use_scope if _label_kind(label) == "module"]

    def _lookup_via_uses(
        self,
        path: str,
        caller_chain: list[str],
        first: str,
        tail: list[str],
        *,
        kinds: frozenset[str] | set[str],
        arg_count: int | None = None,
    ):
        crate_root, file_mod = self._file_crate(path)
        if crate_root is None or file_mod is None:
            return None
        visible = self._visible_uses(path, caller_chain)
        if not visible:
            return None
        explicit_matches: list[tuple[int, dict, dict]] = []
        best_depth = -1
        for entry in visible:
            if entry["glob"]:
                continue
            depth = len(entry["scope"])
            if best_depth >= 0 and depth < best_depth:
                break
            for item in entry["names"]:
                if item.get("local") == first:
                    explicit_matches.append((depth, entry, item))
                    best_depth = depth
        if explicit_matches:
            hits: list[dict] = []
            seen_ids: set[str] = set()
            saw_extern = False
            saw_excess_super = False
            max_hops = 0
            any_glob = False
            for _depth, entry, item in explicit_matches:
                use_mod = self._use_mod(file_mod, entry["scope"])
                exported = item.get("exported") or ""
                raw = list(entry["segs"]) if exported == "self" else list(entry["segs"]) + [exported]
                kind, resolved = self._resolve_raw_path(crate_root, use_mod, raw)
                if kind == "extern":
                    saw_extern = True
                    continue
                if kind == "excess_super":
                    saw_excess_super = True
                    continue
                if kind == "in_crate" and resolved is not None:
                    target = resolved + tuple(tail)
                    found, hops, via_glob = self._resolve_target_symbols(crate_root, target, kinds=kinds)
                    max_hops = max(max_hops, hops)
                    any_glob = any_glob or via_glob
                    for sym in found:
                        if sym["symbol_id"] not in seen_ids:
                            seen_ids.add(sym["symbol_id"])
                            hits.append(sym)
            if hits:
                if len(hits) == 1:
                    if any_glob or max_hops > 1:
                        return (
                            "candidate",
                            "bind.rust.glob" if any_glob else "bind.rust.use",
                            hits,
                            "multi-hop pub use re-export" if max_hops > 1 else "glob re-export candidate",
                        )
                    return "resolved", "bind.rust.use", hits, "rust use binding"
                return _finish_hits(hits, arg_count, "bind.rust.use", "several symbols match rust use")
            if saw_extern:
                return "unresolved", "bind.rust.extern", [], "imported from external crate"
            if saw_excess_super:
                return "unresolved", "bind.rust.use", [], "excess super in use path"
            return "unresolved", "bind.rust.use", [], "rust use target has no matching symbol"

        glob_hits: list[dict] = []
        seen_ids = set()
        for entry in visible:
            if not entry["glob"]:
                continue
            use_mod = self._use_mod(file_mod, entry["scope"])
            kind, resolved = self._resolve_raw_path(crate_root, use_mod, entry["segs"])
            if kind != "in_crate" or resolved is None:
                continue
            target = resolved + (first,) + tuple(tail)
            found, _hops, _via_glob = self._resolve_target_symbols(crate_root, target, kinds=kinds)
            for sym in found:
                if sym["symbol_id"] not in seen_ids:
                    seen_ids.add(sym["symbol_id"])
                    glob_hits.append(sym)
        if len(glob_hits) == 1:
            return "candidate", "bind.rust.glob", glob_hits, "glob import is a candidate binding"
        if len(glob_hits) > 1:
            return "ambiguous", "bind.rust.glob", glob_hits, "several glob imports match"
        return None

    def _same_file_qualified(
        self, path: str, caller_chain: list[str], components: list[str], kinds: frozenset[str] | set[str]
    ) -> list[dict]:
        mod_names = [_label_name(label) for label in caller_chain if _label_kind(label) == "module"]
        leaf = components[-1]
        for length in range(len(mod_names), -1, -1):
            want = "::".join(mod_names[:length] + components)
            bucket = self.by_path_qname.get((path, want))
            if not bucket:
                continue
            hits = [row for row in bucket if row["kind"] in kinds and row["name"] == leaf]
            if hits:
                return hits
        return []

    def _same_file_unqualified(
        self, path: str, caller_chain: list[str], name: str, kinds: frozenset[str] | set[str]
    ) -> list[dict]:
        chain_t = tuple(caller_chain)
        for length in range(len(chain_t), -1, -1):
            bucket = self.by_path_scope_name.get((path, chain_t[:length], name))
            if not bucket:
                continue
            hits = [row for row in bucket if row["kind"] in kinds]
            if hits:
                return hits
        return []

    def _caller_context(self, site: dict, by_id: dict) -> tuple[list[str], list[str] | None]:
        enclosing_id = site.get("enclosing_symbol_id")
        caller_chain: list[str] = []
        if enclosing_id and enclosing_id in by_id:
            sym = by_id[enclosing_id]
            caller_chain = sym["_scope"] + [f"{sym['kind']}:{sym['name']}"]
        crate_root, file_mod = self._file_crate(site["path"])
        if crate_root is None or file_mod is None:
            return caller_chain, None
        inline_mods = [_label_name(label) for label in caller_chain if _label_kind(label) == "module"]
        return caller_chain, list(file_mod) + inline_mods

    def _finish_path_hits(self, hits: list[dict], hops: int, via_glob: bool, rule: str, arg_count: int | None):
        if len(hits) == 1:
            if via_glob or hops > 1:
                return (
                    "candidate",
                    "bind.rust.glob" if via_glob else rule,
                    hits,
                    "multi-hop pub use re-export" if hops > 1 else "glob re-export candidate",
                )
            return "resolved", rule, hits, "rust module path binding"
        if len(hits) > 1:
            return _finish_hits(hits, arg_count, rule, "several symbols match rust module path")
        return "unresolved", rule, [], "rust path has no matching symbol"

    def _resolve_impl_target_type(self, row: dict) -> dict | None:
        scope = row["_scope"]
        if not scope or _label_kind(scope[-1]) != "impl":
            return None
        type_path = row["_impl_type_path"] or _label_name(scope[-1])
        mod_scope = [label for label in scope[:-1] if _label_kind(label) == "module"]
        status, _rule, hits, _reason = self._resolve_symbol_path(
            row["path"], mod_scope, type_path, kinds=_RUST_TYPE_KINDS
        )
        if status in {"resolved", "candidate"} and len(hits) == 1:
            return hits[0]
        return None

    def _resolve_member_owner_type(self, row: dict) -> dict | None:
        scope = row["_scope"]
        if not scope:
            return None
        tail = scope[-1]
        if _label_kind(tail) == "impl":
            return self._resolve_impl_target_type(row)
        if row["kind"] == "variant" and _label_kind(tail) == "enum":
            enum_name = _label_name(tail)
            enum_scope_t = row["_scope_t"][:-1]
            for cand in self.by_path_scope_name.get((row["path"], enum_scope_t, enum_name), ()):
                if cand["kind"] == "enum":
                    return cand
        return None

    def _row_module(self, row: dict) -> list[str] | None:
        crate_root, file_mod = self._file_crate(row["path"])
        if crate_root is None or file_mod is None:
            return None
        inline_mods = [_label_name(label) for label in row["_scope"] if _label_kind(label) == "module"]
        return list(file_mod) + inline_mods

    def _resolve_self(
        self,
        name: str,
        site: dict,
        by_id: dict,
        caller_chain: list[str],
        *,
        kinds: frozenset[str] = _FUNCTION_KINDS,
    ):
        container_idx = -1
        for i in range(len(caller_chain) - 1, -1, -1):
            if _label_kind(caller_chain[i]) in {"impl", "trait"}:
                container_idx = i
                break
        if container_idx < 0:
            return "unresolved", "bind.rust.self", [], "Self used outside an impl or trait"

        container = caller_chain[container_idx]
        container_kind = _label_kind(container)
        container_name = _label_name(container)
        prefix = caller_chain[:container_idx]

        if container_kind == "trait":
            expected_scope_t = tuple(prefix) + (container,)
            hits = [
                row
                for row in self.by_path_scope_name.get((site["path"], expected_scope_t, name), ())
                if row["kind"] in kinds
            ]
            if not hits:
                return "unresolved", "bind.rust.self", [], "Self method not found in enclosing trait"
            if len(hits) == 1:
                return "resolved", "bind.rust.self", hits, "Self method in enclosing trait"
            return "ambiguous", "bind.rust.self", hits, "several methods match Self in trait"

        enclosing_id = site.get("enclosing_symbol_id")
        impl_member = by_id.get(enclosing_id) if enclosing_id else None
        if impl_member is not None and container_idx != len(caller_chain) - 2 and container_idx + 1 < len(caller_chain):
            member_label = caller_chain[container_idx + 1]
            member_scope_t = tuple(caller_chain[: container_idx + 1])
            for row in self.by_path_scope.get((site["path"], member_scope_t), ()):
                if f"{row['kind']}:{row['name']}" == member_label:
                    impl_member = row
                    break

        crate_root, file_mod = self._file_crate(site["path"])
        mod_scope = [label for label in prefix if _label_kind(label) == "module"]
        impl_mod = (
            list(file_mod) + [_label_name(label) for label in mod_scope]
            if crate_root is not None and file_mod is not None
            else None
        )
        want_impl_label = f"impl:{container_name}"
        want_enum_label = f"enum:{container_name}"
        impl_member_kinds = kinds & {"method", "associated_function", "const"}
        allow_variants = "variant" in kinds

        impl_hits: list[dict] = []
        for row in self.self_candidates.get((container_name, name), ()):
            tail = row["_scope"][-1]
            is_impl_hit = row["kind"] in impl_member_kinds and tail == want_impl_label
            is_variant_hit = allow_variants and row["kind"] == "variant" and tail == want_enum_label
            if not (is_impl_hit or is_variant_hit):
                continue
            if crate_root is not None:
                if self._file_crate(row["path"])[0] != crate_root:
                    continue
            elif row["path"] != site["path"]:
                continue
            impl_hits.append(row)

        if len(impl_hits) > 1:
            enc_type_path = (impl_member["_impl_type_path"] if impl_member is not None else None) or container_name
            enc_status, _r, enc_type_hits, _reason = self._resolve_symbol_path(
                site["path"], mod_scope, enc_type_path, kinds=_RUST_TYPE_KINDS
            )
            enc_type_id = (
                enc_type_hits[0]["symbol_id"]
                if enc_status in {"resolved", "candidate"} and len(enc_type_hits) == 1
                else None
            )
            narrowed: list[dict] = []
            if enc_type_id is not None:
                for row in impl_hits:
                    row_type = self._resolve_member_owner_type(row)
                    if row_type is not None and row_type["symbol_id"] == enc_type_id:
                        narrowed.append(row)
            if not narrowed and impl_mod is not None:
                narrowed = [row for row in impl_hits if self._row_module(row) == impl_mod]
            if narrowed:
                impl_hits = narrowed

        hits = list(impl_hits)
        enc_trait = impl_member["_impl_trait"] if impl_member is not None else None
        if enc_trait:
            enc_trait_path = impl_member["_impl_trait_path"] or enc_trait
            t_status, _r, t_hits, _reason = self._resolve_symbol_path(
                site["path"], mod_scope, enc_trait_path, kinds=_RUST_TRAIT_KINDS
            )
            if t_status in {"resolved", "candidate"} and len(t_hits) == 1:
                trait_sym = t_hits[0]
                overridden_in_this_trait_impl = any(
                    row["_impl_trait"] == enc_trait
                    and (row["_impl_trait_path"] or enc_trait) == enc_trait_path
                    for row in impl_hits
                )
                if not overridden_in_this_trait_impl:
                    seen_ids = {row["symbol_id"] for row in hits}
                    for method in self._trait_methods(trait_sym, kinds=kinds).get(name, []):
                        if method["symbol_id"] not in seen_ids:
                            seen_ids.add(method["symbol_id"])
                            hits.append(method)

        if not hits:
            return "unresolved", "bind.rust.self", [], "Self member not found in impl"
        if len(hits) == 1:
            return "resolved", "bind.rust.self", hits, "Self member binding"
        return "ambiguous", "bind.rust.self", hits, "several members match Self"

    def resolve_call(self, name, qualifier, receiver, arg_count, site, idx: _SymbolIndex, roles):
        if not qualifier and receiver and receiver not in {"this", "self"}:
            return "unresolved", "lang.call", [], "receiver type is not known from syntax"
        is_ref = site["site_kind"] == "reference"
        eff_args = None if is_ref else arg_count
        cache_key = (name, qualifier, receiver, eff_args, site["path"], is_ref, site.get("enclosing_symbol_id"))
        cached = self._call_cache.get(cache_key)
        if cached is not None:
            return cached
        res = self._resolve_call_uncached(name, qualifier, eff_args, is_ref, site, idx, roles)
        self._call_cache[cache_key] = res
        return res

    def _resolve_call_uncached(self, name, qualifier, eff_args, is_ref: bool, site, idx: _SymbolIndex, roles):
        by_id = idx.by_id
        caller_chain, cur_mod = self._caller_context(site, by_id)
        crate_root, _file_mod = self._file_crate(site["path"])
        clean_name = _strip_rust_generics(str(name or "").strip())
        target_kinds = _RUST_VALUE_KINDS if is_ref else _RUST_CALL_KINDS

        if qualifier:
            text = _strip_rust_generics(str(qualifier).strip())
            if text.startswith("::"):
                return "unresolved", "bind.rust.extern", [], "external crate path"
            q_parts = [part.strip() for part in text.split("::") if part.strip()]
            if not q_parts or any(not _plain_component(part) for part in q_parts) or not _plain_component(clean_name):
                return "unresolved", "bind.rust.path", [], "qualifier is not a supported rust path"
            first = q_parts[0]
            if first == "Self":
                if len(q_parts) != 1:
                    return "unresolved", "bind.rust.self", [], "nested Self path is not supported"
                return self._resolve_self(clean_name, site, by_id, caller_chain, kinds=target_kinds)
            if first in _RUST_STDLIB_CRATES:
                return "unresolved", "bind.rust.extern", [], "external crate path"
            if first in {"crate", "self", "super"}:
                if crate_root is None or cur_mod is None:
                    return "unresolved", "bind.rust.path", [], "file module path is unknown"
                kind, target = self._resolve_raw_path(crate_root, cur_mod, q_parts + [clean_name])
                if kind == "excess_super":
                    return "unresolved", "bind.rust.path", [], "excess super in path"
                if kind != "in_crate" or target is None:
                    return "unresolved", "bind.rust.extern", [], "external crate path"
                hits, hops, via_glob = self._resolve_target_symbols(
                    crate_root, target, kinds=target_kinds
                )
                return self._finish_path_hits(hits, hops, via_glob, "bind.rust.path", eff_args)

            # Precedence: same-file scope -> use -> in-crate path
            local_hits = self._same_file_qualified(
                site["path"], caller_chain, q_parts + [clean_name], target_kinds
            )
            if local_hits:
                return _finish_hits(local_hits, eff_args, "bind.qualified", "same-file qualified binding")
            via_use = self._lookup_via_uses(
                site["path"],
                caller_chain,
                first,
                q_parts[1:] + [clean_name],
                kinds=target_kinds,
                arg_count=eff_args,
            )
            if via_use is not None:
                return via_use
            if crate_root is not None and cur_mod is not None:
                kind, target = self._resolve_raw_path(crate_root, cur_mod, q_parts + [clean_name])
                if kind == "in_crate" and target is not None:
                    hits, hops, via_glob = self._resolve_target_symbols(
                        crate_root, target, kinds=target_kinds
                    )
                    return self._finish_path_hits(hits, hops, via_glob, "bind.rust.path", eff_args)
                return "unresolved", "bind.rust.extern", [], "external crate path"
            scope = _call_scope(site, by_id)
            if scope is not None:
                res = _qualified(clean_name, text, eff_args, idx, tuple(_scope_names(scope)), roles)
                if res[0] != "unresolved":
                    return res
            return "unresolved", "bind.rust.extern", [], "external crate path"

        # Bare single-identifier value reference: scope (const/static) -> use/glob only (no checkout-unique).
        if is_ref:
            local_vals = self._same_file_unqualified(
                site["path"], caller_chain, clean_name, _RUST_BARE_SCOPE_KINDS
            )
            if local_vals:
                return _finish_hits(local_vals, None, "bind.scope", "enclosing scope binding")
            via_use = self._lookup_via_uses(
                site["path"], caller_chain, clean_name, [], kinds=_RUST_VALUE_KINDS, arg_count=None
            )
            if via_use is not None:
                return via_use
            return "unresolved", "lang.ref", [], "bare identifier has no scope or use binding"

        # Unqualified call: same-file scope -> use/glob -> checkout-unique
        scoped = _scope_lookup(clean_name, site["path"], tuple(caller_chain), idx)
        if scoped:
            return _finish_hits(scoped, eff_args, "bind.scope", "enclosing scope binding")
        via_use = self._lookup_via_uses(
            site["path"], caller_chain, clean_name, [], kinds=_RUST_CALL_KINDS, arg_count=eff_args
        )
        if via_use is not None:
            return via_use
        return _checkout_name(clean_name, idx)

    def _resolve_symbol_path(
        self, path: str, scope_chain: list[str], raw_path: str, *, kinds: frozenset[str]
    ):
        cache = self._symbol_path_cache
        cache_key = None
        if cache is not None:
            cache_key = (path, tuple(scope_chain), raw_path, kinds)
            cached = cache.get(cache_key)
            if cached is not None:
                return cached
        res = self._resolve_symbol_path_uncached(path, scope_chain, raw_path, kinds=kinds)
        if cache is not None and cache_key is not None:
            cache[cache_key] = res
        return res

    def _resolve_symbol_path_uncached(
        self, path: str, scope_chain: list[str], raw_path: str, *, kinds: frozenset[str]
    ):
        text = _strip_rust_generics((raw_path or "").strip())
        if not text:
            return "unresolved", "bind.rust.path", [], "empty path"
        if text.startswith("::"):
            return "unresolved", "bind.rust.extern", [], "external crate path"
        parts = [part.strip() for part in text.split("::") if part.strip()]
        if not parts or any(not _plain_component(part) for part in parts):
            return "unresolved", "bind.rust.path", [], "unsupported rust path"
        first = parts[0]
        if first in _RUST_STDLIB_CRATES:
            return "unresolved", "bind.rust.extern", [], "external crate path"
        crate_root, file_mod = self._file_crate(path)
        cur_mod = (
            list(file_mod) + [_label_name(label) for label in scope_chain if _label_kind(label) == "module"]
            if crate_root is not None and file_mod is not None
            else None
        )
        if first in {"crate", "self", "super"}:
            if crate_root is None or cur_mod is None:
                return "unresolved", "bind.rust.path", [], "file module path is unknown"
            kind, target = self._resolve_raw_path(crate_root, cur_mod, parts)
            if kind != "in_crate" or target is None:
                return "unresolved", "bind.rust.extern", [], "external crate path"
            hits, hops, via_glob = self._resolve_target_symbols(crate_root, target, kinds=kinds)
            return self._finish_path_hits(hits, hops, via_glob, "bind.rust.path", None)

        if len(parts) == 1:
            local = self._same_file_unqualified(path, scope_chain, first, kinds)
            if local:
                return _finish_hits(local, None, "bind.scope", "same-file symbol")
            via_use = self._lookup_via_uses(path, scope_chain, first, [], kinds=kinds)
            if via_use is not None:
                return via_use
            if crate_root is not None and cur_mod is not None:
                hits, hops, via_glob = self._resolve_target_symbols(
                    crate_root, tuple(cur_mod) + (first,), kinds=kinds
                )
                if hits:
                    return self._finish_path_hits(hits, hops, via_glob, "bind.rust.path", None)
            return "unresolved", "bind.rust.extern", [], "symbol not found in crate"

        local_q = self._same_file_qualified(path, scope_chain, parts, kinds)
        if local_q:
            return _finish_hits(local_q, None, "bind.qualified", "same-file qualified symbol")
        via_use = self._lookup_via_uses(path, scope_chain, first, parts[1:], kinds=kinds)
        if via_use is not None:
            return via_use
        if crate_root is not None and cur_mod is not None:
            kind, target = self._resolve_raw_path(crate_root, cur_mod, parts)
            if kind == "in_crate" and target is not None:
                hits, hops, via_glob = self._resolve_target_symbols(crate_root, target, kinds=kinds)
                if hits:
                    return self._finish_path_hits(hits, hops, via_glob, "bind.rust.path", None)
        return "unresolved", "bind.rust.extern", [], "external crate path"

    def _trait_methods(
        self, trait_sym: dict, *, kinds: frozenset[str] = _FUNCTION_KINDS
    ) -> dict[str, list[dict]]:
        expected_scope_t = trait_sym["_scope_t"] + (f"trait:{trait_sym['name']}",)
        by_name: dict[str, list[dict]] = defaultdict(list)
        for row in self.by_path_scope.get((trait_sym["path"], expected_scope_t), ()):
            if row["kind"] in kinds:
                by_name[row["name"]].append(row)
        return by_name

    def build_trait_relationships(self) -> list[dict]:
        out: list[dict] = []
        for site in self.impl_sites:
            payload = site["_payload"]
            trait_raw = payload.get("trait_path") or payload.get("trait") or ""
            type_raw = payload.get("type_path") or payload.get("type") or ""
            scope_chain = [str(item) for item in (payload.get("scope") or [])]
            if not trait_raw:
                continue

            trait_status, trait_rule, trait_hits, trait_reason = self._resolve_symbol_path(
                site["path"], scope_chain, trait_raw, kinds=_RUST_TRAIT_KINDS
            )
            if not trait_hits:
                continue

            type_status, _type_rule, type_hits, _type_reason = self._resolve_symbol_path(
                site["path"], scope_chain, type_raw, kinds=_RUST_TYPE_KINDS
            )
            if len(type_hits) == 1:
                type_sym = type_hits[0]
                cap_status, cap_rule, cap_traits, cap_reason = _cap(
                    trait_status, trait_rule, trait_hits, trait_reason
                )
                edge_status = weaker(cap_status, type_status) if cap_status != "ambiguous" else "ambiguous"
                for trait_sym in cap_traits:
                    out.append(
                        _rel(
                            kind="rust_impl_trait",
                            status=edge_status,
                            rule_id=cap_rule,
                            reason=cap_reason,
                            source_site_id=site["site_id"],
                            source_symbol_id=type_sym["symbol_id"],
                            target_symbol_id=trait_sym["symbol_id"],
                            target_key=trait_sym["qualified_name"],
                            evidence=[site["expression_text"], trait_sym["qualified_name"]],
                        )
                    )

            if len(trait_hits) != 1 or trait_status == "ambiguous":
                continue
            trait_sym = trait_hits[0]
            trait_methods = self._trait_methods(trait_sym)
            method_status = weaker(trait_status, "resolved")
            expected_impl_scope_t = tuple(scope_chain) + (f"impl:{payload.get('type') or ''}",)
            impl_start = site["start_byte"]
            impl_end = site["end_byte"]
            for row in self.by_path_scope.get((site["path"], expected_impl_scope_t), ()):
                if row["kind"] not in {"method", "associated_function"}:
                    continue
                if not self._symbol_in_byte_range(row, impl_start, impl_end):
                    continue
                targets = trait_methods.get(row["name"], [])
                if len(targets) != 1:
                    continue
                target_method = targets[0]
                out.append(
                    _rel(
                        kind="rust_trait_method_impl",
                        status=method_status,
                        rule_id="rust.trait_method_impl",
                        reason=f"implements trait method {target_method['qualified_name']}",
                        source_site_id=None,
                        source_symbol_id=row["symbol_id"],
                        target_symbol_id=target_method["symbol_id"],
                        target_key=target_method["qualified_name"],
                        evidence=[
                            row["signature"] or row["qualified_name"],
                            target_method["signature"] or target_method["qualified_name"],
                        ],
                    )
                )
        return out

    def _symbol_in_byte_range(self, row: dict, start_byte: int, end_byte: int) -> bool:
        ranges = self.occ_ranges.get(row["symbol_id"], [])
        return any(start_byte <= s_start and s_end <= end_byte for s_start, s_end in ranges)


def _split_rust_path(raw: str) -> tuple[str, str]:
    """Split a Rust path (stripping turbofish generics) into `(qualifier, leaf)`."""
    clean = _strip_rust_generics((raw or "").strip())
    if not clean:
        return "", ""
    if "::" in clean:
        qual, leaf = clean.rsplit("::", 1)
        if clean.startswith("::") and not qual:
            qual = "::"
        return qual.strip(), leaf.strip()
    return "", clean


def _resolve_tauri_registrations(conn, idx: _SymbolIndex, sites, roles, rust: _RustIndex) -> None:
    """Resolve `tauri::generate_handler![...]` paths and mark `ipc_handler` registration state."""
    handler_by_sym: dict[str, list[dict]] = defaultdict(list)
    for site in sites:
        if site["site_kind"] == "ipc_handler":
            sym_id = site.get("handler_symbol_id") or site.get("enclosing_symbol_id")
            if sym_id:
                handler_by_sym[sym_id].append(site)

    registered_syms: set[str] = set()
    reg_updates: list[tuple] = []
    for site in sites:
        if site["site_kind"] != "ipc_register":
            continue
        payload = dict(site["_payload"])
        if payload.get("unavailable"):
            continue
        raw_path = str(payload.get("path") or site.get("expression_text") or "").strip()
        qual, leaf = _split_rust_path(raw_path)
        matched: list[dict] = []
        status = "unresolved"
        if leaf:
            status, _rule, targets, _reason = rust.resolve_call(
                leaf, qual, "", None, site, idx, roles
            )
            matched = [t for t in targets if t["symbol_id"] in handler_by_sym]
        if matched:
            for target in matched:
                registered_syms.add(target["symbol_id"])
            if len(matched) == 1:
                reg_res = status if status in {"resolved", "candidate"} else "candidate"
                sym_id = matched[0]["symbol_id"]
                payload["status"] = "registered"
                payload["target"] = matched[0]["qualified_name"]
            else:
                reg_res = "ambiguous"
                sym_id = None
                payload["status"] = "ambiguous"
                payload.pop("target", None)
        else:
            reg_res = "unresolved"
            sym_id = None
            payload["status"] = "unresolved"
            payload.pop("target", None)
        raw_payload, cut = _payload(payload)
        site["resolution"] = reg_res
        site["handler_symbol_id"] = sym_id
        site["payload_json"] = raw_payload
        site["_payload"] = payload
        reg_updates.append((reg_res, sym_id, raw_payload, 1 if cut else 0, site["site_id"]))

    if reg_updates:
        conn.executemany(
            """
            UPDATE sites
            SET resolution = ?, handler_symbol_id = ?, payload_json = ?,
                evidence_truncated = CASE WHEN ? THEN 1 ELSE evidence_truncated END
            WHERE site_id = ?
            """,
            reg_updates,
        )

    handler_updates: list[tuple] = []
    for site in sites:
        if site["site_kind"] != "ipc_handler":
            continue
        payload = dict(site["_payload"])
        if payload.get("unavailable"):
            continue
        sym_id = site.get("handler_symbol_id") or site.get("enclosing_symbol_id")
        payload["registration"] = "registered" if sym_id in registered_syms else "unregistered"
        raw_payload, cut = _payload(payload)
        site["payload_json"] = raw_payload
        site["_payload"] = payload
        handler_updates.append((raw_payload, 1 if cut else 0, site["site_id"]))

    if handler_updates:
        conn.executemany(
            """
            UPDATE sites
            SET payload_json = ?,
                evidence_truncated = CASE WHEN ? THEN 1 ELSE evidence_truncated END
            WHERE site_id = ?
            """,
            handler_updates,
        )


def _resolve_axum_routes(conn, idx: _SymbolIndex, sites, roles, rust: _RustIndex) -> list[dict]:
    """Resolve axum handler bindings and propagate `.nest`/`.merge` prefixes (max depth 3)."""
    axum_routes = [
        site for site in sites if site["site_kind"] == "http_route" and site["rule_id"] == "http.rust.axum"
    ]
    nest_sites = [site for site in sites if site["site_kind"] == "axum_nest"]
    if not axum_routes and not nest_sites:
        return []

    handler_rels: list[dict] = []
    # Map enclosing_symbol_id -> routes, distinguishing return-chain routes.
    return_routes_by_fn: dict[str, list[dict]] = defaultdict(list)
    other_routes_by_fn: dict[str, list[dict]] = defaultdict(list)
    route_payloads: dict[int, dict] = {}
    route_handlers: dict[int, str | None] = {}

    for site in axum_routes:
        payload = dict(site["_payload"])
        if payload.get("unavailable"):
            continue
        route_payloads[site["site_id"]] = payload
        enc = site.get("enclosing_symbol_id")
        if enc:
            if payload.get("in_return_chain"):
                return_routes_by_fn[enc].append(site)
            else:
                other_routes_by_fn[enc].append(site)

        handler_raw = str(site.get("handler_key") or payload.get("handler") or "").strip()
        if not handler_raw:
            route_handlers[site["site_id"]] = None
            payload["handler_binding"] = "unresolved"
            payload.pop("handler_alternatives", None)
            payload.pop("handler_alternatives_truncated", None)
            continue

        qual, leaf = _split_rust_path(handler_raw)
        if not leaf:
            route_handlers[site["site_id"]] = None
            payload["handler_binding"] = "unresolved"
            continue

        status, rule, targets, reason = rust.resolve_call(
            leaf, qual, "", None, site, idx, roles
        )
        if status in {"resolved", "candidate"} and len(targets) == 1:
            target = targets[0]
            route_handlers[site["site_id"]] = target["symbol_id"]
            payload["handler_binding"] = "definition"
            payload.pop("handler_alternatives", None)
            payload.pop("handler_alternatives_truncated", None)
            handler_rels.append(
                _rel(
                    kind="handler_binding",
                    status=status,
                    rule_id=rule,
                    reason=reason or "axum route handler binding",
                    source_site_id=site["site_id"],
                    source_symbol_id=site.get("enclosing_symbol_id"),
                    target_symbol_id=target["symbol_id"],
                    target_key=target["qualified_name"],
                    evidence=[site["expression_text"], target["qualified_name"]],
                )
            )
        elif status == "ambiguous" and targets:
            ordered = sorted(
                targets, key=lambda row: (row["path"], row["qualified_name"], row["symbol_id"])
            )
            route_handlers[site["site_id"]] = None
            payload["handler_binding"] = "ambiguous"
            payload["handler_alternatives"] = [
                {
                    "symbol_id": row["symbol_id"],
                    "name": row["qualified_name"],
                    "path": row["path"],
                    "role": "definition",
                }
                for row in ordered[:ALTERNATIVE_CAP]
            ]
            payload["handler_alternatives_truncated"] = len(ordered) > ALTERNATIVE_CAP
        else:
            route_handlers[site["site_id"]] = None
            payload["handler_binding"] = "unresolved"
            payload.pop("handler_alternatives", None)
            payload.pop("handler_alternatives_truncated", None)

    # Resolve axum_nest sites -> directed edges parent_fn -> child_fn.
    outgoing: dict[str | None, list[dict]] = defaultdict(list)
    incoming_targets: set[str] = set()
    nest_updates: list[tuple] = []
    for site in nest_sites:
        payload = dict(site["_payload"])
        if payload.get("unavailable"):
            continue
        target_fn_id: str | None = None
        nest_res = "unresolved"
        if payload.get("target_kind") == "call" and payload.get("target_callee"):
            t_callee = str(payload.get("target_callee") or "")
            t_qual = str(payload.get("target_qualifier") or "")
            t_recv = str(payload.get("target_receiver") or "")
            status, _rule, targets, _reason = rust.resolve_call(
                t_callee, t_qual, t_recv, None, site, idx, roles
            )
            if status in {"resolved", "candidate"} and len(targets) == 1:
                target_fn_id = targets[0]["symbol_id"]
                nest_res = status
                payload["nest"] = "resolved" if payload.get("prefix_known") else "unknown"
            else:
                payload["nest"] = "unknown"
        else:
            payload["nest"] = "unknown"

        raw_payload, cut = _payload(payload)
        site["resolution"] = nest_res
        site["handler_symbol_id"] = target_fn_id
        site["payload_json"] = raw_payload
        site["_payload"] = payload
        nest_updates.append((nest_res, target_fn_id, raw_payload, 1 if cut else 0, site["site_id"]))
        if target_fn_id is not None:
            parent_id = site.get("enclosing_symbol_id")
            outgoing[parent_id].append(
                {
                    "child": target_fn_id,
                    "prefix": payload.get("prefix") or "",
                    "prefix_known": bool(payload.get("prefix_known")),
                    "inline_depth": int(payload.get("inline_depth") or 1),
                    "in_return_chain": bool(payload.get("in_return_chain")),
                }
            )
            incoming_targets.add(target_fn_id)

    if nest_updates:
        conn.executemany(
            """
            UPDATE sites
            SET resolution = ?, handler_symbol_id = ?, payload_json = ?,
                evidence_truncated = CASE WHEN ? THEN 1 ELSE evidence_truncated END
            WHERE site_id = ?
            """,
            nest_updates,
        )

    # Propagate prefixes through the nesting graph (max depth 3).
    fn_prefixes: dict[str, set[str]] = defaultdict(set)
    fn_unknown: set[str] = set()

    roots = [parent for parent in outgoing if parent is None or parent not in incoming_targets]
    # Also handle cyclic-only components by starting from any remaining parent.
    visited_edges: set[tuple[str | None, str, str, int, bool]] = set()

    def propagate(parent: str | None, cur_prefix: str, cur_depth: int, cur_unknown: bool, is_root: bool, stack: set) -> None:
        for edge in outgoing.get(parent, []):
            if not is_root and not edge["in_return_chain"]:
                continue
            child = edge["child"]
            hop_depth = cur_depth + edge["inline_depth"]
            if child in stack or cur_unknown or not edge["prefix_known"] or hop_depth > 3:
                fn_unknown.add(child)
                key = (parent, child, "", hop_depth, True)
                if key not in visited_edges and child not in stack:
                    visited_edges.add(key)
                    propagate(child, "", hop_depth, True, False, stack | {child})
                continue
            if cur_prefix and edge["prefix"]:
                nxt_prefix = _join_http_paths(cur_prefix, edge["prefix"])
            else:
                nxt_prefix = cur_prefix or edge["prefix"]
            fn_prefixes[child].add(nxt_prefix)
            key = (parent, child, nxt_prefix, hop_depth, False)
            if key not in visited_edges:
                visited_edges.add(key)
                propagate(child, nxt_prefix, hop_depth, False, False, stack | {child})

    for root in roots:
        propagate(root, "", 0, False, True, {root} if root is not None else set())

    for fn_id, prefixes in fn_prefixes.items():
        if len(prefixes) > 1:
            fn_unknown.add(fn_id)

    # Apply computed prefixes and handler bindings back to axum http_route sites.
    route_updates: list[tuple] = []
    for site in axum_routes:
        sid = site["site_id"]
        if sid not in route_payloads:
            continue
        payload = route_payloads[sid]
        base_path = str(payload.get("base_path") or site.get("http_path") or "")
        enc = site.get("enclosing_symbol_id")
        in_return = bool(payload.get("in_return_chain"))
        inline_unknown = bool(payload.get("inline_nest_unknown"))

        final_path: str | None = base_path or None
        nest_unknown = inline_unknown

        if enc and enc in incoming_targets:
            if in_return:
                if enc in fn_unknown or inline_unknown:
                    nest_unknown = True
                    final_path = base_path or None
                elif enc in fn_prefixes and len(fn_prefixes[enc]) == 1:
                    eff_prefix = next(iter(fn_prefixes[enc]))
                    if eff_prefix and base_path:
                        final_path = _join_http_paths(eff_prefix, base_path)
                    else:
                        final_path = base_path or None
            elif not return_routes_by_fn.get(enc):
                # Targeted fn has routes but no simple return chain -> keep own path with nest="unknown".
                nest_unknown = True
                final_path = base_path or None

        if nest_unknown:
            payload["nest"] = "unknown"
        else:
            payload.pop("nest", None)
        payload["path"] = final_path or ""
        payload["path_known"] = bool(final_path)
        resolution = "candidate" if final_path else "unresolved"
        http_rev = final_path[::-1] if final_path else None
        handler_sym = route_handlers.get(sid)
        raw_payload, cut = _payload(payload)

        site["http_path"] = final_path
        site["http_rev"] = http_rev
        site["resolution"] = resolution
        site["handler_symbol_id"] = handler_sym
        site["payload_json"] = raw_payload
        site["_payload"] = payload
        route_updates.append((final_path, http_rev, resolution, handler_sym, raw_payload, 1 if cut else 0, sid))

    if route_updates:
        conn.executemany(
            """
            UPDATE sites
            SET http_path = ?, http_rev = ?, resolution = ?, handler_symbol_id = ?, payload_json = ?,
                evidence_truncated = CASE WHEN ? THEN 1 ELSE evidence_truncated END
            WHERE site_id = ?
            """,
            route_updates,
        )

    return handler_rels


def _resolve_cpp_includes(
    conn, sites, *, indexed_files: list[str] | None = None
) -> list[dict]:
    """Resolve C++ ``#include`` sites to indexed files (relative -> suffix -> extern)."""
    include_sites = [site for site in sites if site["site_kind"] == "include"]
    if not include_sites:
        return []
    if indexed_files is None:
        indexed_files = sorted(row["path"] for row in conn.execute("SELECT path FROM files"))
    indexed_set = set(indexed_files)
    # Precompute every "/"-suffix -> sorted matching paths once.
    by_suffix: dict[str, list[str]] = defaultdict(list)
    for p in indexed_files:
        by_suffix[p].append(p)
        pos = p.find("/")
        while pos != -1:
            by_suffix[p[pos + 1 :]].append(p)
            pos = p.find("/", pos + 1)

    out: list[dict] = []
    site_updates: list[tuple] = []
    for site in include_sites:
        payload = site["_payload"]
        if payload.get("unavailable"):
            continue
        spec = str(payload.get("spec") or "").strip().replace("\\", "/")
        system = bool(payload.get("system"))
        status = "unresolved"
        rule = "cpp.include.extern"
        reason = "header is not an indexed file"
        targets: list[str] = []
        if spec:
            if not system:
                rel = _strict_relative(site["path"], spec)
                if rel and rel in indexed_set:
                    status = "resolved"
                    rule = "cpp.include.relative"
                    reason = "quoted include matches relative indexed file"
                    targets = [rel]
            if not targets:
                clean = spec
                while clean.startswith("./"):
                    clean = clean[2:]
                matches = by_suffix.get(clean, [])
                if len(matches) == 1:
                    status = "candidate"
                    rule = "cpp.include.suffix"
                    reason = "unique indexed path suffix match"
                    targets = list(matches)
                elif len(matches) > 1:
                    status = "ambiguous"
                    rule = "cpp.include.suffix"
                    reason = "several indexed files share this include suffix"
                    if len(matches) > ALTERNATIVE_CAP:
                        reason += "; alternatives truncated"
                    targets = matches[:ALTERNATIVE_CAP]
        site["resolution"] = status
        site["rule_id"] = rule
        site_updates.append((status, rule, site["site_id"]))
        if not targets:
            out.append(
                _rel(
                    kind="cpp_include",
                    status="unresolved",
                    rule_id=rule,
                    reason=reason,
                    source_site_id=site["site_id"],
                    source_symbol_id=None,
                    target_symbol_id=None,
                    target_key=spec,
                    evidence=[site["expression_text"]],
                )
            )
        else:
            for target_path in targets:
                out.append(
                    _rel(
                        kind="cpp_include",
                        status=status,
                        rule_id=rule,
                        reason=reason,
                        source_site_id=site["site_id"],
                        source_symbol_id=None,
                        target_symbol_id=None,
                        target_key=target_path,
                        evidence=[site["expression_text"], target_path],
                    )
                )
    if site_updates:
        conn.executemany(
            "UPDATE sites SET resolution = ?, rule_id = ? WHERE site_id = ?",
            site_updates,
        )
    return out


def _build_cpp_using_index(sites) -> tuple[dict[str, list[dict]], set[str]]:
    """Index C++ ``using namespace`` directives and ``using ns::name`` declarations per file.

    Directives apply to their own file only (no transitive ``#include`` propagation).
    """
    by_path: dict[str, list[dict]] = defaultdict(list)
    func_local_ids: set[str] = set()
    for site in sites:
        if site["site_kind"] != "import":
            continue
        payload = site["_payload"]
        if payload.get("lang") != "cpp":
            continue
        ns = str(payload.get("namespace") or "").strip()
        if not ns:
            continue
        name = payload.get("name")
        enc = site.get("enclosing_symbol_id")
        if enc is not None:
            func_local_ids.add(enc)
        by_path[site["path"]].append(
            {
                "path": site["path"],
                "namespace": ns,
                "name": str(name) if isinstance(name, str) and name else None,
                "scope": tuple(str(item) for item in (payload.get("scope") or [])),
                "enclosing_symbol_id": enc,
            }
        )
    for entries in by_path.values():
        entries.sort(
            key=lambda item: (item["enclosing_symbol_id"] is not None, len(item["scope"])),
            reverse=True,
        )
    return by_path, func_local_ids


def _visible_cpp_usings(
    cpp_usings: dict[str, list[dict]],
    path: str,
    scope_labels: tuple[str, ...] | list[str],
    enclosing_symbol_id: str | None,
) -> list[dict]:
    entries = cpp_usings.get(path)
    if not entries:
        return []
    scope_t = scope_labels if isinstance(scope_labels, tuple) else tuple(scope_labels)
    slen = len(scope_t)
    visible: list[dict] = []
    for entry in entries:
        enc = entry["enclosing_symbol_id"]
        if enc is not None:
            if enc == enclosing_symbol_id:
                visible.append(entry)
            continue
        entry_scope = entry["scope"]
        elen = len(entry_scope)
        if elen <= slen and scope_t[:elen] == entry_scope:
            visible.append(entry)
    return visible


def _resolve_cpp_namespace_parts(
    ns_raw: str, directive_scope: tuple[str, ...] | list[str], idx: _SymbolIndex
) -> list[str]:
    scope_t = directive_scope if isinstance(directive_scope, tuple) else tuple(directive_scope)
    cache_key = (ns_raw, scope_t)
    cached = idx.ns_parts_cache.get(cache_key)
    if cached is not None:
        return cached
    if ns_raw == "::":
        res: list[str] = []
    else:
        absolute = ns_raw.startswith("::")
        parts = [part for part in ns_raw.split("::") if part]
        if not parts or absolute:
            res = parts
        else:
            frames = tuple(_scope_names(scope_t))
            res = parts
            first = parts[0]
            for length in range(len(frames), -1, -1):
                prefix = frames[:length]
                if (prefix + (first,)) in idx.component_prefixes:
                    res = list(prefix) + parts
                    break
    idx.ns_parts_cache[cache_key] = res
    return res


def _cpp_unscoped_variants_in(
    idx: _SymbolIndex, ns_parts: list[str], name: str, path: str
) -> list[dict]:
    bucket = idx.cpp_unscoped_variants_by_ns.get((tuple(ns_parts), name))
    if not bucket:
        return []
    return [row for row in bucket if not row["_anon_scope"] or row["path"] == path]


def _finish_cpp_using_hits(hits: list[dict], arg_count, reason: str):
    if len(hits) == 1:
        return "resolved", "bind.cpp.using", hits, reason
    if arg_count is not None:
        qnames = {row["_canonical_qualified"] for row in hits}
        if len(qnames) == 1:
            arity_hits = [
                row
                for row in hits
                if row["_arity"] == arg_count and not row["_variadic"]
            ]
            if len(arity_hits) == 1:
                return "resolved", "bind.cpp.using", arity_hits, reason
            if len(arity_hits) > 1:
                return "ambiguous", "bind.cpp.using", arity_hits, "several overloads match " + reason
    return "ambiguous", "bind.cpp.using", hits, "several symbols match " + reason


def _cpp_using_lookup(
    name: str,
    qualifier: str,
    arg_count,
    site_path: str,
    enclosing_symbol_id: str | None,
    idx: _SymbolIndex,
    scope_labels: tuple[str, ...],
    roles,
    cpp_usings: dict[str, list[dict]],
    kinds: frozenset[str],
    is_ref: bool,
):
    if site_path not in cpp_usings:
        return None
    cache_key = (name, qualifier, arg_count, site_path, scope_labels, enclosing_symbol_id, kinds, is_ref)
    if cache_key in idx.cpp_using_cache:
        return idx.cpp_using_cache[cache_key]

    res = _cpp_using_lookup_uncached(
        name, qualifier, arg_count, site_path, enclosing_symbol_id, idx, scope_labels, roles, cpp_usings, kinds, is_ref
    )
    idx.cpp_using_cache[cache_key] = res
    return res


def _cpp_using_lookup_uncached(
    name: str,
    qualifier: str,
    arg_count,
    site_path: str,
    enclosing_symbol_id: str | None,
    idx: _SymbolIndex,
    scope_labels: tuple[str, ...],
    roles,
    cpp_usings: dict[str, list[dict]],
    kinds: frozenset[str],
    is_ref: bool,
):
    visible = _visible_cpp_usings(cpp_usings, site_path, scope_labels, enclosing_symbol_id)
    if not visible:
        return None
    if qualifier:
        q_text = str(qualifier).strip()
        if q_text.startswith("::"):
            return None
        q_parts = [part for part in q_text.split("::") if part]
        if not q_parts or any(not _plain_component(part) for part in q_parts) or not _plain_component(name):
            return None
    else:
        if not _plain_component(name):
            return None
        q_parts = []

    first = q_parts[0] if q_parts else name
    tail = q_parts[1:] + [name] if q_parts else []

    # 1. Exact `using ns::name;` declarations.
    decl_hits: list[dict] = []
    seen_ids: set[str] = set()
    for entry in visible:
        if entry["name"] is None or entry["name"] != first:
            continue
        ns_parts = _resolve_cpp_namespace_parts(entry["namespace"], entry["scope"], idx)
        full = ns_parts + [entry["name"]] + tail
        found = _exact_qualified(idx, full, kinds=kinds)
        if not found and is_ref and not tail:
            found = _cpp_unscoped_variants_in(idx, ns_parts, entry["name"], site_path)
        for row in found:
            if row["symbol_id"] not in seen_ids:
                seen_ids.add(row["symbol_id"])
                decl_hits.append(row)
    if decl_hits:
        return _finish_cpp_using_hits(
            _collapse_same_signature(decl_hits, roles),
            arg_count,
            "cpp using declaration",
        )

    # 2. `using namespace ns;` directives visible in this file+scope.
    dir_hits: list[dict] = []
    seen_ids = set()
    for entry in visible:
        if entry["name"] is not None:
            continue
        ns_parts = _resolve_cpp_namespace_parts(entry["namespace"], entry["scope"], idx)
        full = ns_parts + q_parts + [name]
        found = _exact_qualified(idx, full, kinds=kinds)
        if is_ref and not q_parts:
            found = found + _cpp_unscoped_variants_in(idx, ns_parts, name, site_path)
        for row in found:
            if row["symbol_id"] not in seen_ids:
                seen_ids.add(row["symbol_id"])
                dir_hits.append(row)
    if dir_hits:
        return _finish_cpp_using_hits(
            _collapse_same_signature(dir_hits, roles),
            arg_count,
            "cpp using-directive",
        )
    return None


def _classes_named_filtered(
    idx: _SymbolIndex, name: str, scope: tuple[str, ...], path: str, limited: bool, roles
) -> list[dict]:
    found = _classes_named(idx, name, scope, path, limited)
    if len(found) <= 1:
        return found
    primary = [row for row in found if not row["_specialization"]]
    if primary:
        found = primary
    if len(found) <= 1:
        return found
    defs = [
        row
        for row in found
        if roles.get(row["symbol_id"], set()) & {"definition", "decl_and_def"}
    ]
    return defs or found


def _resolve_class_from(
    parts: list[str], start: tuple[str, ...], idx: _SymbolIndex, path: str, roles
) -> tuple[str, list[dict]]:
    current = start
    for index, component in enumerate(parts):
        limited = _anonymous_scope(current)
        classes = _classes_named_filtered(idx, component, current, path, limited, roles)
        namespace = _namespace_exists(idx, current, component, path, limited)
        if classes and namespace:
            return "ambiguous", classes
        if len(classes) > 1:
            return "ambiguous", classes
        if len(classes) == 1:
            cls = classes[0]
            current = cls["_scope_t"] + (f"{cls['kind']}:{cls['name']}",)
            if index == len(parts) - 1:
                return "class", [cls]
            continue
        if namespace:
            current = current + (f"namespace:{component}",)
            continue
        return ("missing" if index == 0 else "unresolved"), []
    return "unresolved", []


def _resolve_cpp_class_target(
    base_raw: str,
    scope_labels: tuple[str, ...] | list[str],
    absolute: bool,
    path: str,
    enclosing_id: str | None,
    idx: _SymbolIndex,
    roles,
    cpp_usings: dict[str, list[dict]],
) -> tuple[str, list[dict]]:
    clean = str(base_raw or "").strip()
    if clean.startswith("::"):
        absolute = True
        clean = clean[2:]
    parts = [part for part in clean.split("::") if part]
    if not parts or any(not _plain_component(part) for part in parts):
        return "unresolved", []

    scope_t = scope_labels if isinstance(scope_labels, tuple) else tuple(scope_labels)
    if absolute:
        starts = [()]
    else:
        starts = [scope_t[:length] for length in range(len(scope_t), -1, -1)]

    for start in starts:
        st, hits = _resolve_class_from(parts, start, idx, path, roles)
        if st == "missing":
            continue
        return st, hits

    if not absolute and cpp_usings:
        visible = _visible_cpp_usings(cpp_usings, path, scope_t, enclosing_id)
        # 1. Explicit `using ns::Base;`
        decl_hits: list[dict] = []
        seen_ids: set[str] = set()
        for entry in visible:
            if entry["name"] is None or entry["name"] != parts[0]:
                continue
            ns_parts = _resolve_cpp_namespace_parts(entry["namespace"], entry["scope"], idx)
            st, found = _resolve_class_from(ns_parts + parts, (), idx, path, roles)
            if st in {"class", "ambiguous"}:
                for row in found:
                    if row["symbol_id"] not in seen_ids:
                        seen_ids.add(row["symbol_id"])
                        decl_hits.append(row)
        if len(decl_hits) == 1:
            return "class", decl_hits
        if len(decl_hits) > 1:
            return "ambiguous", decl_hits

        # 2. `using namespace ns;`
        dir_hits: list[dict] = []
        seen_ids = set()
        for entry in visible:
            if entry["name"] is not None:
                continue
            ns_parts = _resolve_cpp_namespace_parts(entry["namespace"], entry["scope"], idx)
            st, found = _resolve_class_from(ns_parts + parts, (), idx, path, roles)
            if st in {"class", "ambiguous"}:
                for row in found:
                    if row["symbol_id"] not in seen_ids:
                        seen_ids.add(row["symbol_id"])
                        dir_hits.append(row)
        if len(dir_hits) == 1:
            return "class", dir_hits
        if len(dir_hits) > 1:
            return "ambiguous", dir_hits

    return "unresolved", []


def _strip_cpp_canonical_fields(conn, symbols: list[dict]) -> None:
    """Remove previously stored canonical owner fields so rebuilds stay idempotent."""
    updates: list[tuple[str, str]] = []
    for row in symbols:
        if row["language"] != "cpp":
            continue
        raw = row.get("scope_json") or "[]"
        if (
            "canonical_owner" not in raw
            and "canonical_qualified" not in raw
            and "canonical_scope" not in raw
        ):
            continue
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(value, dict):
            continue
        changed = False
        for key in ("canonical_owner", "canonical_qualified", "canonical_scope"):
            if key in value:
                value.pop(key, None)
                changed = True
        if not changed:
            continue
        new_raw = json.dumps(value, ensure_ascii=True)
        row["scope_json"] = new_raw
        updates.append((new_raw, row["symbol_id"]))
    if updates:
        conn.executemany(
            "UPDATE symbols SET scope_json = ? WHERE symbol_id = ?",
            updates,
        )


def _canonicalize_cpp_out_of_line(
    conn,
    idx: _SymbolIndex,
    roles,
    cpp_usings: dict[str, list[dict]],
) -> tuple[set[str], dict[str, list[dict]], bool]:
    """Resolve out-of-line C++ method owners via qualifier lookup + visible using-directives.

    Stores ``canonical_owner``, ``canonical_qualified``, and ``canonical_scope`` in
    ``scope_json`` without rewriting ``qualified_name`` or ``symbol_id``.
    """
    via_using_ids: set[str] = set()
    ambiguous_owners: dict[str, list[dict]] = {}
    updates: list[tuple[str, str]] = []
    direct_cache: dict[tuple, tuple[str, list[dict]]] = {}
    target_cache: dict[tuple, tuple[str, list[dict]]] = {}

    for row in idx.cpp_symbols:
        if row["kind"] not in _FUNCTION_KINDS or not row["_out_of_line"]:
            continue
        stored = row["_scope"]
        if not stored:
            continue
        ns_len = 0
        while ns_len < len(stored) and _label_kind(stored[ns_len]) == "namespace":
            ns_len += 1
        lexical_scope_t = row["_scope_t"][:ns_len]
        owner_labels = stored[ns_len:]
        if not owner_labels:
            continue
        owner_parts = [_label_name(lbl) for lbl in owner_labels]
        if any(not _plain_component(part) for part in owner_parts):
            continue

        owner_t = tuple(owner_parts)
        path = row["path"]
        dkey = (owner_t, lexical_scope_t, path)
        direct_res = direct_cache.get(dkey)
        if direct_res is None:
            direct_res = _resolve_class_from(owner_parts, lexical_scope_t, idx, path, roles)
            direct_cache[dkey] = direct_res
        direct_st, direct_hits = direct_res
        if direct_st == "class" and len(direct_hits) == 1:
            if f"{direct_hits[0]['qualified_name']}::{row['name']}" == row["qualified_name"]:
                continue
        elif direct_st == "ambiguous" and direct_hits:
            ambiguous_owners[row["symbol_id"]] = direct_hits
            continue

        owner_str = "::".join(owner_parts)
        tkey = (owner_str, lexical_scope_t, path)
        target_res = target_cache.get(tkey)
        if target_res is None:
            target_res = _resolve_cpp_class_target(
                owner_str,
                lexical_scope_t,
                False,
                path,
                None,
                idx,
                roles,
                cpp_usings,
            )
            target_cache[tkey] = target_res
        st, hits = target_res
        if st == "class" and len(hits) == 1:
            cls = hits[0]
            canonical_owner = cls["qualified_name"]
            canonical_qualified = f"{canonical_owner}::{row['name']}"
            canonical_scope = cls["_scope"] + [f"{cls['kind']}:{cls['name']}"]
            if canonical_qualified == row["qualified_name"] and canonical_scope == stored:
                continue
            try:
                parsed = json.loads(row["scope_json"] or "[]")
            except json.JSONDecodeError:
                parsed = {"scope": stored}
            if isinstance(parsed, list):
                parsed = {"scope": parsed}
            if not isinstance(parsed, dict):
                parsed = {"scope": stored}
            parsed["canonical_owner"] = canonical_owner
            parsed["canonical_qualified"] = canonical_qualified
            parsed["canonical_scope"] = canonical_scope
            new_raw = json.dumps(parsed, ensure_ascii=True)
            row["scope_json"] = new_raw
            _hydrate_symbol(row)
            idx.on_canonicalized(row)
            updates.append((new_raw, row["symbol_id"]))
            via_using_ids.add(row["symbol_id"])
        elif st == "ambiguous" and hits:
            ambiguous_owners[row["symbol_id"]] = hits

    if updates:
        conn.executemany(
            "UPDATE symbols SET scope_json = ? WHERE symbol_id = ?",
            updates,
        )

    return via_using_ids, ambiguous_owners, bool(updates)


def _resolve_cpp_inheritance_and_overrides(
    conn,
    idx: _SymbolIndex,
    sites: list[dict],
    roles,
    occ_ranges: dict[str, list[tuple[int, int]]],
    cpp_usings: dict[str, list[dict]],
) -> list[dict]:
    """Resolve C++ ``base_class_clause`` inheritance and method overrides (up to 3 levels)."""
    base_sites = [site for site in sites if site["site_kind"] == "cpp_base"]
    if not base_sites:
        return []

    out: list[dict] = []
    resolved_bases: dict[str, list[dict]] = defaultdict(list)
    site_updates: list[tuple[str, int]] = []
    target_cache: dict[tuple, tuple[str, list[dict]]] = {}

    for site in base_sites:
        payload = site["_payload"]
        if payload.get("unavailable"):
            continue
        derived_id = site.get("enclosing_symbol_id") or payload.get("derived_id")
        if not derived_id:
            continue
        base_raw = str(payload.get("base") or "").strip()
        absolute = bool(payload.get("absolute"))
        scope_labels = tuple(str(item) for item in (payload.get("scope") or []))
        access = str(payload.get("access") or "private")
        is_virtual = bool(payload.get("virtual"))

        tkey = (base_raw, scope_labels, absolute, site["path"])
        target_res = target_cache.get(tkey)
        if target_res is None:
            target_res = _resolve_cpp_class_target(
                base_raw,
                scope_labels,
                absolute,
                site["path"],
                None,
                idx,
                roles,
                cpp_usings,
            )
            target_cache[tkey] = target_res
        st, hits = target_res
        if st == "class" and len(hits) == 1:
            base_sym = hits[0]
            res = "resolved"
            resolved_bases[derived_id].append(base_sym)
            virt_tag = " virtual" if is_virtual else ""
            out.append(
                _rel(
                    kind="cpp_inherits",
                    status="resolved",
                    rule_id="cpp.inherits",
                    reason=f"{access}{virt_tag} inheritance from {base_sym['qualified_name']}",
                    source_site_id=site["site_id"],
                    source_symbol_id=derived_id,
                    target_symbol_id=base_sym["symbol_id"],
                    target_key=base_sym["qualified_name"],
                    evidence=[site["expression_text"], base_sym["qualified_name"]],
                )
            )
        elif st == "ambiguous" and hits:
            res = "ambiguous"
            shown = sorted(
                hits, key=lambda row: (row["qualified_name"], row["path"], row["symbol_id"])
            )[:ALTERNATIVE_CAP]
            reason = "several base classes match this inheritance clause"
            if len(hits) > ALTERNATIVE_CAP:
                reason += "; alternatives truncated"
            for base_sym in shown:
                out.append(
                    _rel(
                        kind="cpp_inherits",
                        status="ambiguous",
                        rule_id="cpp.inherits",
                        reason=reason,
                        source_site_id=site["site_id"],
                        source_symbol_id=derived_id,
                        target_symbol_id=base_sym["symbol_id"],
                        target_key=base_sym["qualified_name"],
                        evidence=[site["expression_text"], base_sym["qualified_name"]],
                    )
                )
        else:
            res = "unresolved"

        site["resolution"] = res
        site_updates.append((res, site["site_id"]))

    if site_updates:
        conn.executemany(
            "UPDATE sites SET resolution = ? WHERE site_id = ?",
            site_updates,
        )

    if not resolved_bases:
        return out

    # Index in-class methods per C++ class/struct symbol_id in O(cpp_symbols).
    inclass_by_path_scope: dict[tuple[str, tuple[str, ...]], list[dict]] = defaultdict(list)
    cpp_classes: dict[str, dict] = {}
    for row in idx.cpp_symbols:
        kind = row["kind"]
        if kind in {"class", "struct"}:
            cpp_classes[row["symbol_id"]] = row
        elif kind in {"function", "method", "operator"} and not row["_out_of_line"]:
            inclass_by_path_scope[(row["path"], row["_scope_t"])].append(row)

    class_methods: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for class_id, cls in cpp_classes.items():
        expected_scope_t = cls["_scope_t"] + (f"{cls['kind']}:{cls['name']}",)
        candidates = inclass_by_path_scope.get((cls["path"], expected_scope_t))
        if not candidates:
            continue
        c_ranges = occ_ranges.get(class_id, [])
        for row in candidates:
            if c_ranges:
                m_ranges = occ_ranges.get(row["symbol_id"], [])
                if m_ranges and not any(
                    c_start <= m_start and m_end <= c_end
                    for c_start, c_end in c_ranges
                    for m_start, m_end in m_ranges
                ):
                    continue
            class_methods[class_id][row["name"]].append(row)

    virt_cache: dict[str, bool] = {}

    def is_effectively_virtual(class_id: str, method: dict, depth: int = 0, seen: set[str] | None = None) -> bool:
        mid = method["symbol_id"]
        if mid in virt_cache:
            return virt_cache[mid]
        if method["_is_virtual"] or method["_is_override"]:
            virt_cache[mid] = True
            return True
        if depth >= 3:
            return False
        m_key = method["_param_key"]
        if not m_key:
            return False
        visited = set(seen or ()) | {class_id}
        for base_sym in resolved_bases.get(class_id, []):
            b_id = base_sym["symbol_id"]
            if b_id in visited:
                continue
            for bm in class_methods.get(b_id, {}).get(method["name"], []):
                if bm["_param_key"] == m_key:
                    if is_effectively_virtual(b_id, bm, depth + 1, visited):
                        virt_cache[mid] = True
                        return True
        virt_cache[mid] = False
        return False

    for derived_id, direct_bases in resolved_bases.items():
        if not direct_bases:
            continue
        for method_list in class_methods.get(derived_id, {}).values():
            for method in method_list:
                m_key = method["_param_key"]
                if not m_key:
                    continue
                m_override = method["_is_override"]
                queue: deque[tuple[dict, int]] = deque((b, 1) for b in direct_bases)
                visited_classes: set[str] = {derived_id}
                emitted_targets: set[str] = set()
                while queue:
                    base_sym, depth = queue.popleft()
                    b_id = base_sym["symbol_id"]
                    if b_id in visited_classes:
                        continue
                    visited_classes.add(b_id)
                    matches = [
                        bm
                        for bm in class_methods.get(b_id, {}).get(method["name"], [])
                        if bm["_param_key"] == m_key
                    ]
                    if matches:
                        for bm in matches:
                            if bm["symbol_id"] in emitted_targets:
                                continue
                            emitted_targets.add(bm["symbol_id"])
                            base_virt = is_effectively_virtual(b_id, bm)
                            if m_override or base_virt:
                                status = "resolved"
                                reason = f"overrides virtual base method {bm['qualified_name']}"
                            else:
                                status = "candidate"
                                reason = (
                                    f"same signature as non-virtual {bm['qualified_name']}; "
                                    "name hiding is possible"
                                )
                            out.append(
                                _rel(
                                    kind="cpp_override",
                                    status=status,
                                    rule_id="cpp.override",
                                    reason=reason,
                                    source_site_id=None,
                                    source_symbol_id=method["symbol_id"],
                                    target_symbol_id=bm["symbol_id"],
                                    target_key=bm["qualified_name"],
                                    evidence=[
                                        method["signature"] or method["qualified_name"],
                                        bm["signature"] or bm["qualified_name"],
                                    ],
                                )
                            )
                        continue
                    if depth < 3:
                        for grand_base in resolved_bases.get(b_id, []):
                            if grand_base["symbol_id"] not in visited_classes:
                                queue.append((grand_base, depth + 1))

    return out


