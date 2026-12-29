#!/usr/bin/env python3
"""Rust structural extraction and indexing tests. Skips if rust grammar is not ready."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG_PARENT = ROOT / "tools" / "py-indexer" / "src"
sys.path.insert(0, str(PKG_PARENT))

from py_indexer.config import load_config  # noqa: E402
from py_indexer.extract import extract_file  # noqa: E402
from py_indexer.index_cmd import index_repository  # noqa: E402
from py_indexer.relate import (  # noqa: E402
    _stored_impl_trait,
    _stored_impl_trait_path,
    _stored_impl_type_path,
    _stored_param_key,
    _stored_scope,
)
from py_indexer.store import open_index  # noqa: E402
from py_indexer.structural import RULES_VERSION, language_ready  # noqa: E402


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _config(target: Path, repos: list[dict]) -> object:
    tool = target / ".repo-kit" / "tools" / "py-indexer"
    tool.mkdir(parents=True, exist_ok=True)
    cfg_path = tool / "repos.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "active_repo": repos[0]["id"],
                "defaults": {
                    "max_results": 8,
                    "max_snippet_chars": 400,
                    "max_total_chars": 4000,
                    "chunk_lines": 40,
                    "chunk_overlap_lines": 5,
                    "max_file_bytes": 100000,
                },
                "repositories": repos,
            }
        ),
        encoding="utf-8",
    )
    return load_config(cfg_path, project_root=target)


RUST_FIXTURE = """
pub trait Runner {
    fn run(&self, x: i32) -> i32;
    fn default_run(&self) -> i32 {
        self.run(1)
    }
}

pub trait GenericTrait<T> {
    fn make() -> Self;
    fn value(&self) -> T;
}

pub trait T {
    fn a(&self);
    fn b() -> Self;
    fn c(&self) {}
}

extern "C" {
    fn ext(x: i32);
}

pub enum Color {
    Red,
    Rgb(u8, u8, u8),
    Named { name: String },
}

pub mod a {
    pub mod b {
        pub fn f() {}
    }

    pub struct Scoped;
    impl Scoped {
        pub fn ping(&self) {}
    }
}

mod external_mod;

pub type Alias<T> = Vec<T>;
pub const MAX_ITEMS: usize = 42;
pub static GLOBAL_FLAG: bool = true;

pub union RawValue {
    i: i32,
    f: f32,
}

macro_rules! my_macro {
    ($x:expr) => { $x + 1 };
}

pub struct Foo<T> {
    val: T,
}

impl<T> Foo<T> {
    pub fn new(val: T) -> Self {
        Foo { val }
    }

    pub fn get(&self) -> &T {
        helper_fn(1);
        &self.val
    }

    pub fn take(self) -> T {
        self.val
    }

    pub fn boxed(self: Box<Self>) {}
}

impl Runner for Foo<i32> {
    fn run(&self, x: i32) -> i32 {
        helper_fn(x)
    }
}

impl<T> GenericTrait<T> for Foo<T> {
    fn make() -> Self {
        todo!()
    }

    fn value(&self) -> T {
        todo!()
    }
}

impl crate::a::Foo {
    fn x(&self) {}
}

pub struct Wrap<T>(T);

impl<T> fmt::Display for Wrap<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        todo!()
    }
}

pub struct Plain {
    count: usize,
}

impl Plain {
    pub fn create() -> Self {
        Plain { count: 0 }
    }

    pub fn bump(&mut self) {
        fn local_nested() {}
        local_nested();
        helper_fn(2);
    }
}

fn helper_fn(x: i32) -> i32 {
    x
}

fn main() {
    helper_fn(3);
}
""".lstrip()


@unittest.skipUnless(language_ready("rust"), "pinned rust tree-sitter parser is not ready")
class RustStructuralTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        self.repo = self.tmp / "crate"
        self.repo.mkdir()
        _git_init(self.repo)
        _write(self.repo / "src" / "main.rs", RUST_FIXTURE)
        self.cfg = _config(
            self.repo,
            [
                {
                    "id": "crate",
                    "root": ".",
                    "role": "working",
                    "related": [],
                    "include": [],
                    "exclude": [],
                }
            ],
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _indexed_rows(self) -> tuple[list[dict], list[dict], list[dict]]:
        index_repository(self.cfg, "crate")
        conn = open_index(
            self.cfg.db_path("crate"),
            "crate",
            checkout=self.repo,
            fingerprint=self.cfg.content_fingerprint("crate"),
        )
        try:
            symbols = [dict(row) for row in conn.execute("SELECT * FROM symbols")]
            occurrences = [dict(row) for row in conn.execute("SELECT * FROM occurrences")]
            sites = [dict(row) for row in conn.execute("SELECT * FROM sites")]
        finally:
            conn.close()
        return symbols, occurrences, sites

    def test_rules_version_bumped(self) -> None:
        self.assertGreaterEqual(RULES_VERSION, 6)

    def test_extract_all_rust_symbol_kinds(self) -> None:
        res = extract_file("src/main.rs", RUST_FIXTURE)
        self.assertEqual(res.language, "rust")
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.error_count, 0)

        by_qname = {sym.qualified_name: sym for sym in res.symbols}

        expected = {
            "Runner": ("trait", "Runner", []),
            "Runner::run": ("method", "run", ["trait:Runner"]),
            "Runner::default_run": ("method", "default_run", ["trait:Runner"]),
            "GenericTrait": ("trait", "GenericTrait", []),
            "GenericTrait::make": ("associated_function", "make", ["trait:GenericTrait"]),
            "GenericTrait::value": ("method", "value", ["trait:GenericTrait"]),
            "T": ("trait", "T", []),
            "T::a": ("method", "a", ["trait:T"]),
            "T::b": ("associated_function", "b", ["trait:T"]),
            "T::c": ("method", "c", ["trait:T"]),
            "ext": ("function", "ext", []),
            "Color": ("enum", "Color", []),
            "Color::Red": ("variant", "Red", ["enum:Color"]),
            "Color::Rgb": ("variant", "Rgb", ["enum:Color"]),
            "Color::Named": ("variant", "Named", ["enum:Color"]),
            "a": ("module", "a", []),
            "a::b": ("module", "b", ["module:a"]),
            "a::b::f": ("function", "f", ["module:a", "module:b"]),
            "a::Scoped": ("struct", "Scoped", ["module:a"]),
            "a::Scoped::ping": ("method", "ping", ["module:a", "impl:Scoped"]),
            "external_mod": ("module", "external_mod", []),
            "Alias": ("type_alias", "Alias", []),
            "MAX_ITEMS": ("const", "MAX_ITEMS", []),
            "GLOBAL_FLAG": ("static", "GLOBAL_FLAG", []),
            "RawValue": ("union", "RawValue", []),
            "my_macro": ("macro", "my_macro", []),
            "Foo": ("struct", "Foo", []),
            "Plain": ("struct", "Plain", []),
            "helper_fn": ("function", "helper_fn", []),
            "main": ("function", "main", []),
        }
        for qname, (kind, name, scope) in expected.items():
            self.assertIn(qname, by_qname, f"missing symbol {qname}")
            sym = by_qname[qname]
            self.assertEqual(sym.kind, kind, qname)
            self.assertEqual(sym.name, name, qname)
            self.assertEqual(sym.scope, scope, qname)

        # Struct and union fields are not extracted as symbols in stage 1.
        names = {sym.name for sym in res.symbols}
        self.assertNotIn("val", names)
        self.assertNotIn("count", names)
        self.assertNotIn("i", names)
        self.assertNotIn("f", {sym.name for sym in res.symbols if sym.scope != ["module:a", "module:b"]})

    def test_trait_declaration_vs_default_method_roles(self) -> None:
        symbols, occurrences, _sites = self._indexed_rows()
        by_qname = {row["qualified_name"]: row for row in symbols}
        roles_by_id = {row["symbol_id"]: row["role"] for row in occurrences}

        decl = by_qname["Runner::run"]
        default = by_qname["Runner::default_run"]
        self.assertEqual(decl["kind"], "method")
        self.assertEqual(default["kind"], "method")
        self.assertEqual(roles_by_id[decl["symbol_id"]], "declaration")
        self.assertEqual(roles_by_id[default["symbol_id"]], "decl_and_def")

        self.assertEqual(by_qname["T::a"]["kind"], "method")
        self.assertEqual(roles_by_id[by_qname["T::a"]["symbol_id"]], "declaration")
        self.assertEqual(by_qname["T::b"]["kind"], "associated_function")
        self.assertEqual(roles_by_id[by_qname["T::b"]["symbol_id"]], "declaration")
        self.assertEqual(by_qname["T::c"]["kind"], "method")
        self.assertEqual(roles_by_id[by_qname["T::c"]["symbol_id"]], "decl_and_def")

        ext_sym = by_qname["ext"]
        self.assertEqual(ext_sym["kind"], "function")
        self.assertEqual(roles_by_id[ext_sym["symbol_id"]], "declaration")

    def test_method_vs_associated_function_and_generic_impl_stripping(self) -> None:
        symbols, _occurrences, _sites = self._indexed_rows()
        by_qname = {row["qualified_name"]: row for row in symbols}

        # Generic impl<T> Foo<T> strips generics -> Foo::*
        self.assertNotIn("Foo<T>::new", by_qname)
        self.assertNotIn("Foo<T>::get", by_qname)
        self.assertNotIn("Foo<i32>::run", by_qname)

        self.assertEqual(by_qname["Foo::new"]["kind"], "associated_function")
        self.assertEqual(_stored_scope(by_qname["Foo::new"]["scope_json"]), ["impl:Foo"])
        self.assertIsNone(_stored_impl_trait(by_qname["Foo::new"]["scope_json"]))

        for method_qname in ("Foo::get", "Foo::take", "Foo::boxed", "Plain::bump"):
            self.assertEqual(by_qname[method_qname]["kind"], "method", method_qname)

        self.assertEqual(by_qname["Plain::create"]["kind"], "associated_function")
        self.assertEqual(by_qname["Plain::bump::local_nested"]["kind"], "function")
        self.assertIsNone(_stored_impl_trait(by_qname["Plain::bump::local_nested"]["scope_json"]))
        self.assertEqual(by_qname["helper_fn"]["kind"], "function")
        self.assertEqual(by_qname["a::b::f"]["kind"], "function")

    def test_impl_trait_for_type_records_impl_trait_in_scope_json(self) -> None:
        symbols, _occurrences, _sites = self._indexed_rows()
        by_qname = {row["qualified_name"]: row for row in symbols}

        run_sym = by_qname["Foo::run"]
        self.assertEqual(run_sym["kind"], "method")
        self.assertEqual(run_sym["name"], "run")
        self.assertEqual(run_sym["qualified_name"], "Foo::run")

        raw = json.loads(run_sym["scope_json"])
        self.assertIsInstance(raw, dict)
        self.assertEqual(raw["scope"], ["impl:Foo"])
        self.assertEqual(raw["impl_trait"], "Runner")

        # Existing relate.py helpers continue to handle dict scope_json cleanly.
        self.assertEqual(_stored_scope(run_sym["scope_json"]), ["impl:Foo"])
        self.assertIsNone(_stored_param_key(run_sym["scope_json"]))
        self.assertEqual(_stored_impl_trait(run_sym["scope_json"]), "Runner")

        # Generic trait + generic type strips generics from both.
        make_sym = by_qname["Foo::make"]
        self.assertEqual(make_sym["kind"], "associated_function")
        self.assertEqual(_stored_scope(make_sym["scope_json"]), ["impl:Foo"])
        self.assertEqual(_stored_impl_trait(make_sym["scope_json"]), "GenericTrait")

        val_sym = by_qname["Foo::value"]
        self.assertEqual(val_sym["kind"], "method")
        self.assertEqual(_stored_scope(val_sym["scope_json"]), ["impl:Foo"])
        self.assertEqual(_stored_impl_trait(val_sym["scope_json"]), "GenericTrait")
        self.assertIsNone(_stored_impl_trait_path(val_sym["scope_json"]))
        self.assertIsNone(_stored_impl_type_path(val_sym["scope_json"]))

    def test_path_qualified_impl_type_and_trait(self) -> None:
        symbols, _occurrences, _sites = self._indexed_rows()
        by_qname = {row["qualified_name"]: row for row in symbols}

        # impl crate::a::Foo { fn x(&self) {} }
        self.assertNotIn("crate::a::Foo::x", by_qname)
        x_sym = by_qname["Foo::x"]
        self.assertEqual(x_sym["kind"], "method")
        self.assertEqual(x_sym["name"], "x")
        self.assertEqual(_stored_scope(x_sym["scope_json"]), ["impl:Foo"])
        self.assertEqual(_stored_impl_type_path(x_sym["scope_json"]), "crate::a::Foo")
        self.assertIsNone(_stored_impl_trait(x_sym["scope_json"]))
        self.assertIsNone(_stored_impl_trait_path(x_sym["scope_json"]))
        self.assertEqual(
            json.loads(x_sym["scope_json"]),
            {"scope": ["impl:Foo"], "impl_type_path": "crate::a::Foo"},
        )

        # impl<T> fmt::Display for Wrap<T> { fn fmt(&self, ...) }
        self.assertNotIn("Wrap<T>::fmt", by_qname)
        fmt_sym = by_qname["Wrap::fmt"]
        self.assertEqual(fmt_sym["kind"], "method")
        self.assertEqual(fmt_sym["name"], "fmt")
        self.assertEqual(_stored_scope(fmt_sym["scope_json"]), ["impl:Wrap"])
        self.assertEqual(_stored_impl_trait(fmt_sym["scope_json"]), "Display")
        self.assertEqual(_stored_impl_trait_path(fmt_sym["scope_json"]), "fmt::Display")
        self.assertIsNone(_stored_impl_type_path(fmt_sym["scope_json"]))
        self.assertEqual(
            json.loads(fmt_sym["scope_json"]),
            {
                "scope": ["impl:Wrap"],
                "impl_trait": "Display",
                "impl_trait_path": "fmt::Display",
            },
        )

    def test_main_produces_proc_entry_and_calls_keep_enclosing_method(self) -> None:
        symbols, _occurrences, sites = self._indexed_rows()
        by_qname = {row["qualified_name"]: row for row in symbols}

        entries = [site for site in sites if site["site_kind"] == "process_entry"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["rule_id"], "proc.entry")
        self.assertEqual(entries[0]["resolution"], "resolved")
        self.assertEqual(entries[0]["expression_text"], "main")

        calls_by_expr = {}
        for site in sites:
            if site["site_kind"] == "call":
                calls_by_expr.setdefault(site["expression_text"], []).append(site)

        self.assertEqual(
            calls_by_expr["helper_fn(1)"][0]["enclosing_symbol_id"],
            by_qname["Foo::get"]["symbol_id"],
        )
        self.assertEqual(
            calls_by_expr["helper_fn(x)"][0]["enclosing_symbol_id"],
            by_qname["Foo::run"]["symbol_id"],
        )
        self.assertEqual(
            calls_by_expr["helper_fn(2)"][0]["enclosing_symbol_id"],
            by_qname["Plain::bump"]["symbol_id"],
        )
        self.assertEqual(
            calls_by_expr["helper_fn(3)"][0]["enclosing_symbol_id"],
            by_qname["main"]["symbol_id"],
        )
        self.assertEqual(
            calls_by_expr["self.run(1)"][0]["enclosing_symbol_id"],
            by_qname["Runner::default_run"]["symbol_id"],
        )


@unittest.skipUnless(language_ready("rust"), "pinned rust tree-sitter parser is not ready")
class RustModuleAndTraitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        self.repo = self.tmp / "demo_crate"
        self.repo.mkdir()
        _git_init(self.repo)
        _write(self.repo / "Cargo.toml", '[package]\nname = "demo_crate"\nversion = "0.1.0"\n')
        _write(
            self.repo / "src" / "lib.rs",
            """
pub mod a;
pub mod shapes;

#[path = "custom.rs"]
mod custom;

pub use a::reexported_one;
pub use a::b::f as reexported_direct;

use std::collections::HashMap;
use crate::a::b::shared;
use crate::shapes::Square;

pub fn root_fn() {}

pub fn call_via_use() {
    shared();
    Square::new(3.0);
    let _ = HashMap::new();
    crate::a::b::f();
}

pub fn call_with_glob() {
    use crate::a::b::*;
    glob_only();
}

pub fn call_method(sq: Square) {
    sq.area();
}

pub fn call_reexports() {
    crate::a::reexported_one();
    crate::reexported_one();
    crate::orphan::orphan_fn();
    orphan_fn();
}

pub fn call_via_self_group() {
    use crate::a::b::{self, f as b_f};
    b::f();
    b_f();
}

pub mod ambig_impl {
    use crate::a::b::*;
    use crate::shapes::*;
    pub struct AmbigTarget;
    impl DupTrait for AmbigTarget {
        fn ping(&self) {}
    }
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "a.rs",
            """
pub mod b;

pub use b::f as reexported_one;

use crate::shapes::Shape;
use std::fmt;

pub fn parent_fn() {}

pub struct Square {
    pub side: f64,
}

impl Shape for Square {
    fn area(&self) -> f64 {
        self.side * self.side
    }

    fn super_only(&self) {}
}

impl fmt::Display for Square {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        Ok(())
    }
}

pub fn call_self_and_reexport() {
    self::b::f();
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "a" / "b.rs",
            """
pub trait DupTrait {
    fn ping(&self);
}

pub fn f() {}
pub fn shared() {}
pub fn glob_only() {}

pub fn call_super() {
    super::parent_fn();
    super::super::root_fn();
    super::super::super::root_fn();
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "shapes" / "mod.rs",
            """
pub trait DupTrait {
    fn ping(&self);
}

pub trait Shape {
    fn area(&self) -> f64;
    fn label(&self) -> &'static str {
        "shape"
    }
}

pub struct Square {
    pub side: f64,
}

impl Square {
    pub fn new(side: f64) -> Self {
        Square { side }
    }

    pub fn area(&self) -> f64 {
        self.side * self.side
    }
}

pub fn shared() {}

pub fn use_reexports() {
    use crate::a::reexported_one as one_hop;
    use crate::reexported_one as two_hop;
    one_hop();
    two_hop();
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "main.rs",
            """
use demo_crate::a::b::f;

fn main() {
    f();
    demo_crate::a::b::f();
}
""".lstrip(),
        )
        _write(self.repo / "src" / "orphan.rs", "pub fn orphan_fn() {}\n")
        _write(self.repo / "src" / "custom.rs", "pub fn custom_fn() {}\n")
        _write(self.repo / "src" / "bin" / "tool.rs", "fn main() {}\n")
        _write(self.repo / "build.rs", "fn main() {}\n")
        _write(self.repo / "tests" / "it.rs", "fn it_works() {}\n")

        self.cfg = _config(
            self.repo,
            [
                {
                    "id": "demo",
                    "root": ".",
                    "role": "working",
                    "related": [],
                    "include": [],
                    "exclude": [],
                }
            ],
        )
        index_repository(self.cfg, "demo")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _query(self, sql: str, args=()) -> list[dict]:
        conn = open_index(
            self.cfg.db_path("demo"),
            "demo",
            checkout=self.repo,
            fingerprint=self.cfg.content_fingerprint("demo"),
        )
        try:
            return [dict(row) for row in conn.execute(sql, args)]
        finally:
            conn.close()

    def _call(self, source_path: str, source_name: str, expr: str) -> dict:
        rows = self._query(
            """
            SELECT r.status, r.rule_id, r.reason, r.target_symbol_id,
                   s.expression_text, s.path AS source_path,
                   src.name AS source_name,
                   tgt.path AS target_path, tgt.qualified_name AS target_name
            FROM relationships r
            JOIN sites s ON s.site_id = r.source_site_id
            LEFT JOIN symbols src ON src.symbol_id = r.source_symbol_id
            LEFT JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE r.kind = 'call'
              AND s.path = ? AND src.name = ? AND s.expression_text = ?
            """,
            (source_path, source_name, expr),
        )
        self.assertEqual(len(rows), 1, f"{source_path} {source_name} {expr}: {rows}")
        return rows[0]

    def test_module_paths_and_unknown_files(self) -> None:
        rows = self._query("SELECT path, detail FROM file_structure WHERE language = 'rust'")
        details = {row["path"]: json.loads(row["detail"]) for row in rows}

        self.assertEqual(details["src/lib.rs"], {"crate_root": "src/lib.rs", "module_path": []})
        self.assertEqual(details["src/a.rs"], {"crate_root": "src/lib.rs", "module_path": ["a"]})
        self.assertEqual(details["src/a/b.rs"], {"crate_root": "src/lib.rs", "module_path": ["a", "b"]})
        self.assertEqual(details["src/shapes/mod.rs"], {"crate_root": "src/lib.rs", "module_path": ["shapes"]})
        self.assertEqual(details["src/main.rs"], {"crate_root": "src/main.rs", "module_path": []})
        self.assertEqual(details["src/bin/tool.rs"], {"crate_root": "src/bin/tool.rs", "module_path": []})
        self.assertEqual(details["build.rs"], {"crate_root": "build.rs", "module_path": []})
        self.assertEqual(details["tests/it.rs"], {"crate_root": "tests/it.rs", "module_path": []})

        # Unreferenced file and #[path = "..."] mod stay unknown.
        self.assertEqual(details["src/orphan.rs"], {"crate_root": None, "module_path": "unknown"})
        self.assertEqual(details["src/custom.rs"], {"crate_root": None, "module_path": "unknown"})

    def test_use_declaration_extraction_forms(self) -> None:
        src = """
use a::b::c;
use a::b::c as d;
use a::b::{c, d as e, self};
use a::{b::{c, d}, e};
use a::*;
use crate::a::b;
use self::m::f;
use super::super::g;
use ::external::Item;
pub use a::b::f;
"""
        res = extract_file("src/uses.rs", src)
        imports = [site.payload for site in res.sites if site.site_kind == "import"]

        self.assertIn(
            {"lang": "rust", "path": ["a", "b"], "names": [{"exported": "c", "local": "c"}], "glob": False},
            imports,
        )
        self.assertIn(
            {"lang": "rust", "path": ["a", "b"], "names": [{"exported": "c", "local": "d"}], "glob": False},
            imports,
        )
        self.assertIn(
            {
                "lang": "rust",
                "path": ["a", "b"],
                "names": [
                    {"exported": "c", "local": "c"},
                    {"exported": "d", "local": "e"},
                    {"exported": "self", "local": "b"},
                ],
                "glob": False,
            },
            imports,
        )
        self.assertIn(
            {
                "lang": "rust",
                "path": ["a", "b"],
                "names": [{"exported": "c", "local": "c"}, {"exported": "d", "local": "d"}],
                "glob": False,
            },
            imports,
        )
        self.assertIn(
            {"lang": "rust", "path": ["a"], "names": [{"exported": "e", "local": "e"}], "glob": False},
            imports,
        )
        self.assertIn({"lang": "rust", "path": ["a"], "names": [], "glob": True}, imports)
        self.assertIn(
            {"lang": "rust", "path": ["crate", "a"], "names": [{"exported": "b", "local": "b"}], "glob": False},
            imports,
        )
        self.assertIn(
            {"lang": "rust", "path": ["self", "m"], "names": [{"exported": "f", "local": "f"}], "glob": False},
            imports,
        )
        self.assertIn(
            {"lang": "rust", "path": ["super", "super"], "names": [{"exported": "g", "local": "g"}], "glob": False},
            imports,
        )
        self.assertIn(
            {"lang": "rust", "path": ["::", "external"], "names": [{"exported": "Item", "local": "Item"}], "glob": False},
            imports,
        )
        self.assertIn(
            {
                "lang": "rust",
                "path": ["a", "b"],
                "names": [{"exported": "f", "local": "f"}],
                "glob": False,
                "reexport": True,
            },
            imports,
        )

    def test_use_path_glob_extern_and_reexport_resolution(self) -> None:
        # Same-named fns in src/a/b.rs and src/shapes/mod.rs: use picks src/a/b.rs (not ambiguous).
        shared = self._call("src/lib.rs", "call_via_use", "shared()")
        self.assertEqual(shared["status"], "resolved")
        self.assertEqual(shared["rule_id"], "bind.rust.use")
        self.assertEqual(shared["target_path"], "src/a/b.rs")
        self.assertEqual(shared["target_name"], "shared")

        # T::f() via use binds to Square::new in src/shapes/mod.rs.
        sq_new = self._call("src/lib.rs", "call_via_use", "Square::new(3.0)")
        self.assertEqual(sq_new["status"], "resolved")
        self.assertEqual(sq_new["rule_id"], "bind.rust.use")
        self.assertEqual(sq_new["target_path"], "src/shapes/mod.rs")
        self.assertEqual(sq_new["target_name"], "Square::new")

        # std::collections::HashMap -> unresolved extern, no false edge.
        hm = self._call("src/lib.rs", "call_via_use", "HashMap::new()")
        self.assertEqual(hm["status"], "unresolved")
        self.assertEqual(hm["rule_id"], "bind.rust.extern")
        self.assertIsNone(hm["target_symbol_id"])

        # Qualified crate::, self::, super:: paths and excess super.
        crate_call = self._call("src/lib.rs", "call_via_use", "crate::a::b::f()")
        self.assertEqual(crate_call["status"], "resolved")
        self.assertEqual(crate_call["rule_id"], "bind.rust.path")
        self.assertEqual(crate_call["target_path"], "src/a/b.rs")

        self_call = self._call("src/a.rs", "call_self_and_reexport", "self::b::f()")
        self.assertEqual(self_call["status"], "resolved")
        self.assertEqual(self_call["rule_id"], "bind.rust.path")
        self.assertEqual(self_call["target_path"], "src/a/b.rs")

        sup1 = self._call("src/a/b.rs", "call_super", "super::parent_fn()")
        self.assertEqual(sup1["status"], "resolved")
        self.assertEqual(sup1["rule_id"], "bind.rust.path")
        self.assertEqual(sup1["target_path"], "src/a.rs")

        sup2 = self._call("src/a/b.rs", "call_super", "super::super::root_fn()")
        self.assertEqual(sup2["status"], "resolved")
        self.assertEqual(sup2["rule_id"], "bind.rust.path")
        self.assertEqual(sup2["target_path"], "src/lib.rs")

        sup_excess = self._call("src/a/b.rs", "call_super", "super::super::super::root_fn()")
        self.assertEqual(sup_excess["status"], "unresolved")
        self.assertIsNone(sup_excess["target_symbol_id"])

        # Glob import -> candidate only.
        glob_call = self._call("src/lib.rs", "call_with_glob", "glob_only()")
        self.assertEqual(glob_call["status"], "candidate")
        self.assertEqual(glob_call["rule_id"], "bind.rust.glob")
        self.assertEqual(glob_call["target_path"], "src/a/b.rs")

        # Separate crate root (src/main.rs) using lib by crate name stays unresolved extern.
        main_use = self._call("src/main.rs", "main", "f()")
        self.assertEqual(main_use["status"], "unresolved")
        self.assertEqual(main_use["rule_id"], "bind.rust.extern")
        self.assertIsNone(main_use["target_symbol_id"])

        main_path = self._call("src/main.rs", "main", "demo_crate::a::b::f()")
        self.assertEqual(main_path["status"], "unresolved")
        self.assertEqual(main_path["rule_id"], "bind.rust.extern")
        self.assertIsNone(main_path["target_symbol_id"])

        # Method call receiver type stays unresolved (no type inference).
        method_call = self._call("src/lib.rs", "call_method", "sq.area()")
        self.assertEqual(method_call["status"], "unresolved")
        self.assertIsNone(method_call["target_symbol_id"])

        # One-level pub use re-export resolves; two-level stays candidate.
        one_hop = self._call("src/shapes/mod.rs", "use_reexports", "one_hop()")
        self.assertEqual(one_hop["status"], "resolved")
        self.assertEqual(one_hop["rule_id"], "bind.rust.use")
        self.assertEqual(one_hop["target_path"], "src/a/b.rs")
        self.assertEqual(one_hop["target_name"], "f")

        two_hop = self._call("src/shapes/mod.rs", "use_reexports", "two_hop()")
        self.assertEqual(two_hop["status"], "candidate")
        self.assertEqual(two_hop["rule_id"], "bind.rust.use")
        self.assertEqual(two_hop["target_path"], "src/a/b.rs")
        self.assertEqual(two_hop["target_name"], "f")

        # Direct path calls through 1-level vs 2-level pub use, plus orphan file cap.
        one_hop_path = self._call("src/lib.rs", "call_reexports", "crate::a::reexported_one()")
        self.assertEqual(one_hop_path["status"], "resolved")
        self.assertEqual(one_hop_path["rule_id"], "bind.rust.path")
        self.assertEqual(one_hop_path["target_path"], "src/a/b.rs")

        two_hop_path = self._call("src/lib.rs", "call_reexports", "crate::reexported_one()")
        self.assertEqual(two_hop_path["status"], "candidate")
        self.assertEqual(two_hop_path["rule_id"], "bind.rust.path")
        self.assertEqual(two_hop_path["target_path"], "src/a/b.rs")

        orphan_path = self._call("src/lib.rs", "call_reexports", "crate::orphan::orphan_fn()")
        self.assertEqual(orphan_path["status"], "unresolved")
        self.assertIsNone(orphan_path["target_symbol_id"])

        orphan_bare = self._call("src/lib.rs", "call_reexports", "orphan_fn()")
        self.assertEqual(orphan_bare["status"], "candidate")
        self.assertEqual(orphan_bare["target_path"], "src/orphan.rs")

        # `self` and alias inside a use group.
        self_grp = self._call("src/lib.rs", "call_via_self_group", "b::f()")
        self.assertEqual(self_grp["status"], "resolved")
        self.assertEqual(self_grp["rule_id"], "bind.rust.use")
        self.assertEqual(self_grp["target_path"], "src/a/b.rs")

        alias_grp = self._call("src/lib.rs", "call_via_self_group", "b_f()")
        self.assertEqual(alias_grp["status"], "resolved")
        self.assertEqual(alias_grp["rule_id"], "bind.rust.use")
        self.assertEqual(alias_grp["target_path"], "src/a/b.rs")

    def test_cross_file_trait_impl_and_method_relationships(self) -> None:
        impl_edges = self._query(
            """
            SELECT r.status, r.rule_id,
                   src.path AS src_path, src.qualified_name AS src_name,
                   tgt.path AS tgt_path, tgt.qualified_name AS tgt_name
            FROM relationships r
            JOIN symbols src ON src.symbol_id = r.source_symbol_id
            JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE r.kind = 'rust_impl_trait'
            """
        )
        # In-crate Shape impl resolves; AmbigTarget via two globs is ambiguous; fmt::Display emits no edge.
        resolved_impls = [row for row in impl_edges if row["src_name"] == "Square"]
        self.assertEqual(len(resolved_impls), 1)
        self.assertEqual(resolved_impls[0]["status"], "resolved")
        self.assertEqual(resolved_impls[0]["src_path"], "src/a.rs")
        self.assertEqual(resolved_impls[0]["tgt_path"], "src/shapes/mod.rs")
        self.assertEqual(resolved_impls[0]["tgt_name"], "Shape")

        ambig_impls = [row for row in impl_edges if row["src_name"] == "ambig_impl::AmbigTarget"]
        self.assertEqual(len(ambig_impls), 2)
        self.assertTrue(all(row["status"] == "ambiguous" for row in ambig_impls))
        self.assertEqual({row["tgt_path"] for row in ambig_impls}, {"src/a/b.rs", "src/shapes/mod.rs"})
        self.assertEqual(len(impl_edges), 3)

        method_edges = self._query(
            """
            SELECT r.status, r.rule_id,
                   src.path AS src_path, src.qualified_name AS src_name,
                   tgt.path AS tgt_path, tgt.qualified_name AS tgt_name
            FROM relationships r
            JOIN symbols src ON src.symbol_id = r.source_symbol_id
            JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE r.kind = 'rust_trait_method_impl'
            """
        )
        # area() links to Shape::area; super_only() and Display::fmt() emit no edges.
        self.assertEqual(len(method_edges), 1)
        self.assertEqual(method_edges[0]["status"], "resolved")
        self.assertEqual(method_edges[0]["src_path"], "src/a.rs")
        self.assertEqual(method_edges[0]["src_name"], "Square::area")
        self.assertEqual(method_edges[0]["tgt_path"], "src/shapes/mod.rs")
        self.assertEqual(method_edges[0]["tgt_name"], "Shape::area")


@unittest.skipUnless(language_ready("rust"), "pinned rust tree-sitter parser is not ready")
class RustSelfAndTurbofishTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        self.repo = self.tmp / "self_crate"
        self.repo.mkdir()
        _git_init(self.repo)
        _write(
            self.repo / "Cargo.toml",
            '[package]\nname = "self_crate"\nversion = "0.1.0"\nedition = "2021"\n',
        )
        _write(
            self.repo / "src" / "lib.rs",
            """
pub mod nodes;
pub mod other;

use crate::nodes::Node;

pub fn free_self() {
    Self::x();
}

pub fn turbofish_calls() {
    Node::<u8>::f();
    crate::nodes::Node::<u8>::helper();
    Vec::<u8>::new();
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "nodes" / "mod.rs",
            """
mod inherent;

pub struct Node<T> {
    pub val: T,
}

pub trait Builder {
    fn make() -> Self;
    fn build() -> Self {
        Self::make()
    }
}

pub trait Runner {
    fn run(&self);
    fn dup(&self);
    fn trait_default(&self) {}
}

impl<T> Runner for Node<T> {
    fn run(&self) {
        Self::helper();
        let _cb = Self::helper;
        Self::dup();
        Self::trait_default();
    }

    fn dup(&self) {}
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "nodes" / "inherent.rs",
            """
use super::Node;

impl<T> Node<T> {
    pub fn helper() {}
    pub fn dup(&self) {}
    pub fn f() {}
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "other.rs",
            """
pub struct Node;

impl Node {
    pub fn helper() {}

    pub fn call_own() {
        Self::helper();
    }
}
""".lstrip(),
        )
        self.cfg = _config(
            self.repo,
            [
                {
                    "id": "selfcrate",
                    "root": ".",
                    "role": "working",
                    "related": [],
                    "include": [],
                    "exclude": [],
                }
            ],
        )
        index_repository(self.cfg, "selfcrate")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _query(self, sql: str, params=()) -> list[dict]:
        conn = open_index(
            self.cfg.db_path("selfcrate"),
            "selfcrate",
            checkout=self.repo,
            fingerprint=self.cfg.content_fingerprint("selfcrate"),
        )
        try:
            return [dict(row) for row in conn.execute(sql, params)]
        finally:
            conn.close()

    def _edges(self, path: str, caller_name: str, expr: str, *, kind: str = "call") -> list[dict]:
        return self._query(
            """
            SELECT r.status, r.rule_id, r.target_symbol_id,
                   tgt.path AS target_path, tgt.name AS target_name,
                   tgt.qualified_name AS target_qname
            FROM relationships r
            JOIN sites s ON s.site_id = r.source_site_id
            JOIN symbols src ON src.symbol_id = r.source_symbol_id
            LEFT JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE r.kind = ? AND s.path = ? AND src.name = ? AND s.expression_text = ?
            """,
            (kind, path, caller_name, expr),
        )

    def test_self_in_trait_impl_resolves_cross_file_inherent_and_disambiguates_modules(self) -> None:
        # Self::helper() inside impl Runner for Node resolves to src/nodes/inherent.rs::Node::helper
        # even though src/other.rs also defines impl Node { fn helper() }.
        rows = self._edges("src/nodes/mod.rs", "run", "Self::helper()")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "resolved")
        self.assertEqual(rows[0]["rule_id"], "bind.rust.self")
        self.assertEqual(rows[0]["target_path"], "src/nodes/inherent.rs")
        self.assertEqual(rows[0]["target_qname"], "Node::helper")

        # Self::helper used as a value (let _cb = Self::helper;) also resolves with bind.rust.self.
        val_rows = self._edges("src/nodes/mod.rs", "run", "Self::helper", kind="reference")
        self.assertEqual(len(val_rows), 1)
        self.assertEqual(val_rows[0]["status"], "resolved")
        self.assertEqual(val_rows[0]["rule_id"], "bind.rust.self")
        self.assertEqual(val_rows[0]["target_path"], "src/nodes/inherent.rs")
        self.assertEqual(val_rows[0]["target_qname"], "Node::helper")

        # Self::trait_default() resolves to the trait's declared default method.
        def_rows = self._edges("src/nodes/mod.rs", "run", "Self::trait_default()")
        self.assertEqual(len(def_rows), 1)
        self.assertEqual(def_rows[0]["status"], "resolved")
        self.assertEqual(def_rows[0]["rule_id"], "bind.rust.self")
        self.assertEqual(def_rows[0]["target_path"], "src/nodes/mod.rs")
        self.assertEqual(def_rows[0]["target_qname"], "Runner::trait_default")

        # In src/other.rs, Self::helper() prefers src/other.rs's own Node.
        other_rows = self._edges("src/other.rs", "call_own", "Self::helper()")
        self.assertEqual(len(other_rows), 1)
        self.assertEqual(other_rows[0]["status"], "resolved")
        self.assertEqual(other_rows[0]["rule_id"], "bind.rust.self")
        self.assertEqual(other_rows[0]["target_path"], "src/other.rs")
        self.assertEqual(other_rows[0]["target_qname"], "Node::helper")

    def test_self_ambiguous_when_inherent_and_trait_impl_both_define_method(self) -> None:
        rows = self._edges("src/nodes/mod.rs", "run", "Self::dup()")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["status"] == "ambiguous" for row in rows))
        self.assertTrue(all(row["rule_id"] == "bind.rust.self" for row in rows))
        self.assertEqual(
            {row["target_path"] for row in rows},
            {"src/nodes/mod.rs", "src/nodes/inherent.rs"},
        )

    def test_self_in_trait_default_method_and_free_fn(self) -> None:
        make_rows = self._edges("src/nodes/mod.rs", "build", "Self::make()")
        self.assertEqual(len(make_rows), 1)
        self.assertEqual(make_rows[0]["status"], "resolved")
        self.assertEqual(make_rows[0]["rule_id"], "bind.rust.self")
        self.assertEqual(make_rows[0]["target_path"], "src/nodes/mod.rs")
        self.assertEqual(make_rows[0]["target_qname"], "Builder::make")

        free_rows = self._edges("src/lib.rs", "free_self", "Self::x()")
        self.assertEqual(len(free_rows), 1)
        self.assertEqual(free_rows[0]["status"], "unresolved")
        self.assertEqual(free_rows[0]["rule_id"], "bind.rust.self")
        self.assertIsNone(free_rows[0]["target_symbol_id"])

    def test_turbofish_qualifiers(self) -> None:
        node_f = self._edges("src/lib.rs", "turbofish_calls", "Node::<u8>::f()")
        self.assertEqual(len(node_f), 1)
        self.assertEqual(node_f[0]["status"], "resolved")
        self.assertEqual(node_f[0]["target_path"], "src/nodes/inherent.rs")
        self.assertEqual(node_f[0]["target_qname"], "Node::f")

        node_path = self._edges("src/lib.rs", "turbofish_calls", "crate::nodes::Node::<u8>::helper()")
        self.assertEqual(len(node_path), 1)
        self.assertEqual(node_path[0]["status"], "resolved")
        self.assertEqual(node_path[0]["rule_id"], "bind.rust.path")
        self.assertEqual(node_path[0]["target_path"], "src/nodes/inherent.rs")
        self.assertEqual(node_path[0]["target_qname"], "Node::helper")

        vec_new = self._edges("src/lib.rs", "turbofish_calls", "Vec::<u8>::new()")
        self.assertEqual(len(vec_new), 1)
        self.assertEqual(vec_new[0]["status"], "unresolved")
        self.assertEqual(vec_new[0]["rule_id"], "bind.rust.extern")
        self.assertIsNone(vec_new[0]["target_symbol_id"])


@unittest.skipUnless(language_ready("rust"), "pinned rust tree-sitter parser is not ready")
class RustValueReferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        self.repo = self.tmp / "val_crate"
        self.repo.mkdir()
        _git_init(self.repo)
        _write(
            self.repo / "Cargo.toml",
            '[package]\nname = "val_crate"\nversion = "0.1.0"\nedition = "2021"\n',
        )
        _write(
            self.repo / "src" / "cfg.rs",
            """
pub const LIMIT: usize = 100;
pub static COUNTER: usize = 1;
pub const v: i32 = 99;
""".lstrip(),
        )
        _write(
            self.repo / "src" / "lib.rs",
            """
pub mod cfg;

use crate::cfg::COUNTER;

pub const LOCAL_CONST: usize = 7;

pub enum Mode {
    Fast,
    Slow,
    B(i32),
}

impl Mode {
    pub fn default_mode() -> Self {
        Self::Fast
    }

    pub fn make_b() -> Self {
        Self::B(1)
    }
}

fn take_mode(_m: Mode) {}
fn take_int(_x: i32) {}

pub fn variant_refs() {
    let _a = Mode::Fast;
    take_mode(Mode::Slow);
    let _b = Mode::B(1);
    let _ord = std::cmp::Ordering::Less;
}

pub fn variant_glob() {
    use Mode::*;
    take_mode(Fast);
}

pub fn variant_explicit_use() -> Mode {
    use self::Mode::Fast;
    Fast
}

pub fn const_and_static_refs() {
    let _lim = crate::cfg::LIMIT;
    let _cnt = COUNTER;
    let _loc = LOCAL_CONST;
}

pub fn bare_local_no_noise() {
    let v = 1;
    take_int(v);
}
""".lstrip(),
        )
        self.cfg = _config(
            self.repo,
            [
                {
                    "id": "valcrate",
                    "root": ".",
                    "role": "working",
                    "related": [],
                    "include": [],
                    "exclude": [],
                }
            ],
        )
        index_repository(self.cfg, "valcrate")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _query(self, sql: str, params=()) -> list[dict]:
        conn = open_index(
            self.cfg.db_path("valcrate"),
            "valcrate",
            checkout=self.repo,
            fingerprint=self.cfg.content_fingerprint("valcrate"),
        )
        try:
            return [dict(row) for row in conn.execute(sql, params)]
        finally:
            conn.close()

    def _edges(self, path: str, caller_name: str, expr: str, *, kind: str = "reference") -> list[dict]:
        return self._query(
            """
            SELECT r.status, r.rule_id, r.target_symbol_id,
                   tgt.path AS target_path, tgt.kind AS target_kind,
                   tgt.qualified_name AS target_qname
            FROM relationships r
            JOIN sites s ON s.site_id = r.source_site_id
            JOIN symbols src ON src.symbol_id = r.source_symbol_id
            LEFT JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE r.kind = ? AND s.path = ? AND src.name = ? AND s.expression_text = ?
            """,
            (kind, path, caller_name, expr),
        )

    def test_enum_variant_values_and_tuple_variant_call(self) -> None:
        fast = self._edges("src/lib.rs", "variant_refs", "Mode::Fast")
        self.assertEqual(len(fast), 1)
        self.assertEqual(fast[0]["status"], "resolved")
        self.assertEqual(fast[0]["target_kind"], "variant")
        self.assertEqual(fast[0]["target_qname"], "Mode::Fast")

        slow = self._edges("src/lib.rs", "variant_refs", "Mode::Slow")
        self.assertEqual(len(slow), 1)
        self.assertEqual(slow[0]["status"], "resolved")
        self.assertEqual(slow[0]["target_kind"], "variant")
        self.assertEqual(slow[0]["target_qname"], "Mode::Slow")

        tuple_var = self._edges("src/lib.rs", "variant_refs", "Mode::B(1)", kind="call")
        self.assertEqual(len(tuple_var), 1)
        self.assertEqual(tuple_var[0]["status"], "resolved")
        self.assertEqual(tuple_var[0]["target_kind"], "variant")
        self.assertEqual(tuple_var[0]["target_qname"], "Mode::B")

        ext = self._edges("src/lib.rs", "variant_refs", "std::cmp::Ordering::Less")
        self.assertEqual(len(ext), 1)
        self.assertEqual(ext[0]["status"], "unresolved")
        self.assertEqual(ext[0]["rule_id"], "bind.rust.extern")
        self.assertIsNone(ext[0]["target_symbol_id"])

    def test_self_variant_and_use_variants(self) -> None:
        self_fast = self._edges("src/lib.rs", "default_mode", "Self::Fast")
        self.assertEqual(len(self_fast), 1)
        self.assertEqual(self_fast[0]["status"], "resolved")
        self.assertEqual(self_fast[0]["rule_id"], "bind.rust.self")
        self.assertEqual(self_fast[0]["target_kind"], "variant")
        self.assertEqual(self_fast[0]["target_qname"], "Mode::Fast")

        self_b = self._edges("src/lib.rs", "make_b", "Self::B(1)", kind="call")
        self.assertEqual(len(self_b), 1)
        self.assertEqual(self_b[0]["status"], "resolved")
        self.assertEqual(self_b[0]["rule_id"], "bind.rust.self")
        self.assertEqual(self_b[0]["target_kind"], "variant")
        self.assertEqual(self_b[0]["target_qname"], "Mode::B")

        glob_fast = self._edges("src/lib.rs", "variant_glob", "Fast")
        self.assertEqual(len(glob_fast), 1)
        self.assertEqual(glob_fast[0]["status"], "candidate")
        self.assertEqual(glob_fast[0]["rule_id"], "bind.rust.glob")
        self.assertEqual(glob_fast[0]["target_kind"], "variant")
        self.assertEqual(glob_fast[0]["target_qname"], "Mode::Fast")

        use_fast = self._edges("src/lib.rs", "variant_explicit_use", "Fast")
        self.assertEqual(len(use_fast), 1)
        self.assertEqual(use_fast[0]["status"], "resolved")
        self.assertEqual(use_fast[0]["rule_id"], "bind.rust.use")
        self.assertEqual(use_fast[0]["target_kind"], "variant")
        self.assertEqual(use_fast[0]["target_qname"], "Mode::Fast")

    def test_const_static_and_bare_local_no_noise(self) -> None:
        lim = self._edges("src/lib.rs", "const_and_static_refs", "crate::cfg::LIMIT")
        self.assertEqual(len(lim), 1)
        self.assertEqual(lim[0]["status"], "resolved")
        self.assertEqual(lim[0]["rule_id"], "bind.rust.path")
        self.assertEqual(lim[0]["target_path"], "src/cfg.rs")
        self.assertEqual(lim[0]["target_kind"], "const")
        self.assertEqual(lim[0]["target_qname"], "LIMIT")

        cnt = self._edges("src/lib.rs", "const_and_static_refs", "COUNTER")
        self.assertEqual(len(cnt), 1)
        self.assertEqual(cnt[0]["status"], "resolved")
        self.assertEqual(cnt[0]["rule_id"], "bind.rust.use")
        self.assertEqual(cnt[0]["target_path"], "src/cfg.rs")
        self.assertEqual(cnt[0]["target_kind"], "static")
        self.assertEqual(cnt[0]["target_qname"], "COUNTER")

        loc = self._edges("src/lib.rs", "const_and_static_refs", "LOCAL_CONST")
        self.assertEqual(len(loc), 1)
        self.assertEqual(loc[0]["status"], "resolved")
        self.assertEqual(loc[0]["rule_id"], "bind.scope")
        self.assertEqual(loc[0]["target_kind"], "const")
        self.assertEqual(loc[0]["target_qname"], "LOCAL_CONST")

        # Bare local `v` must not bind to unrelated `const v` in src/cfg.rs.
        local_v = self._edges("src/lib.rs", "bare_local_no_noise", "v")
        self.assertTrue(all(row["target_symbol_id"] is None for row in local_v))
        incoming_to_cfg_v = self._query(
            """
            SELECT r.status, r.rule_id
            FROM relationships r
            JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE tgt.path = 'src/cfg.rs' AND tgt.name = 'v'
            """
        )
        self.assertEqual(incoming_to_cfg_v, [])


if __name__ == "__main__":
    unittest.main()
