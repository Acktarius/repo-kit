#!/usr/bin/env python3
"""Equivalence test: assert identical relationships table across every structural fixture.

Captures every existing structural fixture (C++, JS/TS, Rust, Tauri/axum, cpp_ext)
by running the fixture setup/test methods while recording a sorted canonical dump
of the `relationships` table after each `index_repository` call, and compares
against the pre-optimization baseline in `tests/py_indexer/data/relationships_baseline.json`.

To regenerate the baseline intentionally (only before an optimization change):
    PY_INDEXER_UPDATE_BASELINE=1 python3 -m unittest test_structural_equivalence
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PKG_PARENT = ROOT / "tools" / "py-indexer" / "src"
TESTS_DIR = Path(__file__).resolve().parent
if str(PKG_PARENT) not in sys.path:
    sys.path.insert(0, str(PKG_PARENT))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from py_indexer import index_cmd  # noqa: E402
from py_indexer.store import open_index  # noqa: E402
from py_indexer.structural import structural_ready  # noqa: E402

BASELINE_PATH = TESTS_DIR / "data" / "relationships_baseline.json"


def dump_canonical_relationships(conn) -> list[dict]:
    """Dump all rows in `relationships` to a sorted, deterministic canonical list."""
    rows = conn.execute(
        """
        SELECT
          r.kind,
          r.status,
          r.rule_id,
          r.reason,
          r.source_site_id,
          r.source_symbol_id,
          r.target_symbol_id,
          r.target_key,
          r.evidence_json,
          r.evidence_truncated,
          s.path AS site_path,
          s.site_kind AS site_kind,
          s.start_line AS site_start_line,
          s.start_col AS site_start_col,
          s.end_line AS site_end_line,
          s.end_col AS site_end_col
        FROM relationships r
        LEFT JOIN sites s ON s.site_id = r.source_site_id
        """
    ).fetchall()
    canonical: list[dict] = []
    for row in rows:
        source_site = (
            [
                row["site_path"],
                row["site_kind"],
                int(row["site_start_line"]),
                int(row["site_start_col"]),
                int(row["site_end_line"]),
                int(row["site_end_col"]),
            ]
            if row["source_site_id"] is not None and row["site_path"] is not None
            else None
        )
        canonical.append(
            {
                "kind": row["kind"],
                "status": row["status"],
                "rule_id": row["rule_id"],
                "reason": row["reason"],
                "source_site": source_site,
                "source_symbol_id": row["source_symbol_id"],
                "target_symbol_id": row["target_symbol_id"],
                "target_key": row["target_key"] or "",
                "evidence": json.loads(row["evidence_json"] or "[]"),
                "evidence_truncated": bool(row["evidence_truncated"]),
            }
        )
    canonical.sort(
        key=lambda item: (
            item["kind"],
            item["status"],
            item["rule_id"],
            item["reason"],
            item["source_site"] or [],
            item["source_symbol_id"] or "",
            item["target_symbol_id"] or "",
            item["target_key"],
            item["evidence"],
            item["evidence_truncated"],
        )
    )
    return canonical


# (module_name, class_name, method_name) — covers every distinct fixture across all
# structural suites without running redundant tests that share the same setUp fixture.
_FIXTURE_CASES: list[tuple[str, str, str]] = [
    # C++ & JS/TS (test_structural.py)
    ("test_structural", "StructuralGrammarTests", "test_cross_repo_http_chain_and_limits"),
    ("test_structural", "StructuralGrammarTests", "test_ts_awaited_generic_calls_unwrap_callee"),
    ("test_structural", "HttpSuffixFixtureTests", "test_conditional_suffix_reaches_handler_without_storing_full_path"),
    ("test_structural", "HttpSuffixFixtureTests", "test_literal_suffix_keeps_prefix_base_uncertain"),
    ("test_structural", "HttpSuffixFixtureTests", "test_unrelated_slash_dispatch_is_not_an_http_route"),
    ("test_structural", "HttpSuffixFixtureTests", "test_two_http_tables_stop_expansion"),
    ("test_structural", "HttpSuffixFixtureTests", "test_changed_import_drops_suffix_without_rereading_client"),
    ("test_structural", "HttpSuffixFixtureTests", "test_exclusion_and_escape_do_not_supply_a_normalizer"),
    ("test_structural", "HandlerBindingTests", "test_namespace_pointer_traverses_definition_and_keeps_http_candidate"),
    ("test_structural", "HandlerBindingTests", "test_inner_class_hides_outer_and_missing_member_stays_unresolved"),
    ("test_structural", "HandlerBindingTests", "test_header_overload_and_duplicate_definitions_stop"),
    ("test_structural", "HandlerBindingTests", "test_global_scope_binds_and_missing_scope_does_not"),
    ("test_structural", "HandlerBindingTests", "test_anonymous_namespace_stays_in_its_file"),
    ("test_structural", "HandlerBindingTests", "test_parameter_names_pair_and_qualifiers_do_not"),
    ("test_structural", "HandlerBindingTests", "test_absolute_qualifier_uses_the_named_namespace"),
    ("test_structural", "HandlerBindingTests", "test_qualified_calls_follow_scope_and_exact_components"),
    # C++ extended (test_structural_cpp_ext.py)
    ("test_structural_cpp_ext", "CppIncludeGraphTests", "test_include_resolution_modes_and_context_awareness"),
    ("test_structural_cpp_ext", "CppSymbolsAndTemplatesTests", "test_enums_aliases_macros_and_enumerator_resolution"),
    ("test_structural_cpp_ext", "CppSymbolsAndTemplatesTests", "test_template_classes_specializations_and_decl_def_pairing"),
    ("test_structural_cpp_ext", "CppUsingDirectivesTests", "test_using_directive_exact_declaration_ambiguity_and_no_transitive_propagation"),
    ("test_structural_cpp_ext", "CppUsingDirectivesTests", "test_using_directive_resolves_unscoped_enum_and_blocks_unqualified_scoped"),
    ("test_structural_cpp_ext", "CppInheritanceAndOverridesTests", "test_inheritance_multiple_virtual_template_base_and_unresolved"),
    ("test_structural_cpp_ext", "CppInheritanceAndOverridesTests", "test_override_walks_up_to_three_levels_and_stops"),
    ("test_structural_cpp_ext", "CppOutOfLineUsingTests", "test_using_namespace_out_of_line_defs_match_in_namespace_binding_and_pairing"),
    ("test_structural_cpp_ext", "CppOutOfLineUsingTests", "test_ambiguous_using_directives_for_out_of_line_owner"),
    ("test_structural_cpp_ext", "CppOutOfLineUsingTests", "test_out_of_line_without_using_or_namespace_stays_unpaired"),
    ("test_structural_cpp_ext", "CppOutOfLineUsingTests", "test_override_chain_with_out_of_line_defs_in_separate_cpp"),
    # Rust (test_structural_rust.py)
    ("test_structural_rust", "RustStructuralTests", "test_extract_all_rust_symbol_kinds"),
    ("test_structural_rust", "RustModuleAndTraitTests", "test_cross_file_trait_impl_and_method_relationships"),
    ("test_structural_rust", "RustSelfAndTurbofishTests", "test_turbofish_qualifiers"),
    ("test_structural_rust", "RustValueReferenceTests", "test_enum_variant_values_and_tuple_variant_call"),
    # Tauri / Axum (test_structural_tauri_axum.py)
    ("test_structural_tauri_axum", "TauriIpcTests", "test_handlers_and_registrations_in_sites"),
    ("test_structural_tauri_axum", "TauriIpcTests", "test_multiple_registered_handlers_are_ambiguous"),
    ("test_structural_tauri_axum", "TauriIpcTests", "test_awaited_generic_tauri_invoke_and_const_command"),
    ("test_structural_tauri_axum", "AxumAndRustHttpClientTests", "test_axum_routes_chains_handlers_and_no_generic_double_record"),
]


def collect_all_fixture_relationships() -> dict[str, list[dict]]:
    """Run every structural fixture and capture canonical relationships per index build."""
    import importlib

    captured: dict[str, list[dict]] = {}
    orig_index_repo = index_cmd.index_repository

    for mod_name, cls_name, method_name in _FIXTURE_CASES:
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name)
        prefix = f"{mod_name}.{cls_name}.{method_name}"
        seq_counts: dict[str, int] = {}

        def _wrapped_index_repository(cfg, repo_id: str, _prefix=prefix, _seq=seq_counts):
            stats = orig_index_repo(cfg, repo_id)
            repo = cfg.get(repo_id)
            conn = open_index(
                cfg.db_path(repo_id),
                repo_id,
                checkout=repo.root,
                fingerprint=cfg.content_fingerprint(repo_id),
            )
            try:
                rels = dump_canonical_relationships(conn)
            finally:
                conn.close()
            idx = _seq.get(repo_id, 0)
            _seq[repo_id] = idx + 1
            captured[f"{_prefix}::{repo_id}#{idx}"] = rels
            return stats

        with mock.patch.object(mod, "index_repository", side_effect=_wrapped_index_repository):
            case = cls(method_name)
            case.setUp()
            try:
                getattr(case, method_name)()
            finally:
                case.tearDown()

    return captured


@unittest.skipUnless(structural_ready(), "pinned tree-sitter parsers are not installed")
class RelationshipEquivalenceTests(unittest.TestCase):
    def test_all_structural_fixtures_match_baseline(self) -> None:
        actual = collect_all_fixture_relationships()
        if os.environ.get("PY_INDEXER_UPDATE_BASELINE") == "1":
            BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
            BASELINE_PATH.write_text(
                json.dumps(actual, indent=2, sort_keys=True, ensure_ascii=True) + "\n",
                encoding="utf-8",
            )
            self.assertTrue(actual)
            return

        self.assertTrue(
            BASELINE_PATH.is_file(),
            f"missing relationship baseline at {BASELINE_PATH}",
        )
        expected = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(sorted(actual.keys()), sorted(expected.keys()))
        for key in sorted(expected.keys()):
            self.assertEqual(
                actual[key],
                expected[key],
                f"relationships mismatch for fixture {key}",
            )


if __name__ == "__main__":
    unittest.main()
