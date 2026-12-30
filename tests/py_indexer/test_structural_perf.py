#!/usr/bin/env python3
"""Scale/performance regression test for relationship rebuilding.

Generates a synthetic checkout containing:
- C++: 300 headers + 300 .cpp files with namespaces, classes (10 methods each),
  out-of-line definitions under `using namespace`, includes, enums, inheritance,
  and ~30 calls per .cpp.
- Rust: a crate of 100 files with `mod`, `use`, inherent `impl`, and trait `impl`.

Skips when tree-sitter parsers are not ready.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG_PARENT = ROOT / "tools" / "py-indexer" / "src"
if str(PKG_PARENT) not in sys.path:
    sys.path.insert(0, str(PKG_PARENT))

from py_indexer.config import load_config  # noqa: E402
from py_indexer.index_cmd import index_repository  # noqa: E402
from py_indexer.relate import rebuild_relationships  # noqa: E402
from py_indexer.store import open_index  # noqa: E402
from py_indexer.structural import structural_ready  # noqa: E402

NUM_CPP_PAIRS = 300
NUM_NAMESPACES = 10
METHODS_PER_CLASS = 10
NUM_RUST_MODS = 98  # + src/lib.rs + src/traits.rs = 100 .rs files


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def generate_synthetic_checkout(repo: Path) -> None:
    """Populate `repo` with 300 C++ header/source pairs and a 100-file Rust crate."""
    repo.mkdir(parents=True, exist_ok=True)
    _git_init(repo)

    # --- C++: 300 headers + 300 .cpp ---
    for i in range(NUM_CPP_PAIRS):
        ns_idx = i % NUM_NAMESPACES
        ns = f"ns{ns_idx}"
        prev = i - 1 if i > 0 else None
        prev_ns = f"ns{prev % NUM_NAMESPACES}" if prev is not None else None
        # 3-level inheritance chains within the same namespace (i -> i-10 -> i-20).
        base_idx = i - NUM_NAMESPACES if (i // NUM_NAMESPACES) % 3 != 0 else None

        inc_lines = ["#pragma once", "#include <cstdint>"]
        if base_idx is not None:
            inc_lines.append(f'#include "comp_{base_idx:03d}.h"')
        elif prev is not None:
            inc_lines.append(f'#include "../{prev_ns}/comp_{prev:03d}.h"')

        method_decls = []
        for m in range(METHODS_PER_CLASS):
            if m == 0:
                if base_idx is None:
                    method_decls.append(f"  virtual int m{m}(int x);")
                else:
                    method_decls.append(f"  int m{m}(int x) override;")
            else:
                method_decls.append(f"  int m{m}(int x);")

        base_clause = f" : public Comp_{base_idx:03d}" if base_idx is not None else ""
        header = (
            "\n".join(inc_lines)
            + f"\n\nnamespace app {{\nnamespace {ns} {{\n"
            + f"enum Kind_{i:03d} {{ K_{i:03d}_A = 0, K_{i:03d}_B = 1 }};\n"
            + f"enum class Mode_{i:03d} {{ Fast, Safe }};\n"
            + f"int helper_{i:03d}(int x);\n"
            + f"class Comp_{i:03d}{base_clause} {{\npublic:\n"
            + "\n".join(method_decls)
            + f"\n}};\n}}  // namespace {ns}\n}}  // namespace app\n"
        )
        _write(repo / "cpp" / "include" / ns / f"comp_{i:03d}.h", header)

        peer = (i + 1) % NUM_CPP_PAIRS
        peer_ns = f"ns{peer % NUM_NAMESPACES}"
        cpp_lines = [
            f'#include "include/{ns}/comp_{i:03d}.h"',
            f'#include "comp_{peer:03d}.h"',
            f"using namespace app::{ns};",
            f"int app::{ns}::helper_{i:03d}(int x) {{ return x + {i}; }}",
        ]
        # 10 out-of-line method definitions, 3 calls each = ~30 calls per .cpp.
        for m in range(METHODS_PER_CLASS):
            nxt_m = (m + 1) % METHODS_PER_CLASS
            body = (
                f"int Comp_{i:03d}::m{m}(int x) {{\n"
                f"  int a = m{nxt_m}(x + K_{i:03d}_A);\n"
                f"  int b = helper_{i:03d}(a);\n"
                f"  int c = app::{peer_ns}::helper_{peer:03d}(b);\n"
                f"  return c;\n"
                f"}}"
            )
            cpp_lines.append(body)
        _write(repo / "cpp" / "src" / ns / f"comp_{i:03d}.cpp", "\n".join(cpp_lines) + "\n")

    # --- Rust crate: Cargo.toml + 100 .rs files ---
    crate = repo / "rust"
    _write(
        crate / "Cargo.toml",
        '[package]\nname = "synth_crate"\nversion = "0.1.0"\nedition = "2021"\n',
    )
    _write(
        crate / "src" / "traits.rs",
        "\n".join(
            [
                "pub enum Status { Ok, Err }",
                "pub fn shared_fn(x: i32) -> i32 { x + 1 }",
                "pub trait Worker {",
                "    fn work(&self, x: i32) -> i32;",
                "    fn tag() -> i32 { 1 }",
                "    fn default_step(&self) -> i32 { Self::tag() }",
                "}",
            ]
        )
        + "\n",
    )
    lib_lines = ["pub mod traits;"]
    for j in range(NUM_RUST_MODS):
        lib_lines.append(f"pub mod m{j:03d};")
    _write(crate / "src" / "lib.rs", "\n".join(lib_lines) + "\n")

    for j in range(NUM_RUST_MODS):
        prev_j = (j - 1) % NUM_RUST_MODS
        mod_src = "\n".join(
            [
                "use crate::traits::{Status, Worker, shared_fn};",
                f"use crate::m{prev_j:03d}::Item{prev_j:03d};",
                f"pub struct Item{j:03d} {{ pub v: i32 }}",
                f"impl Item{j:03d} {{",
                f"    pub fn new(v: i32) -> Self {{ Self {{ v }} }}",
                f"    pub fn step(&self, x: i32) -> i32 {{ shared_fn(self.v + x) }}",
                f"    pub fn run(&self, x: i32) -> i32 {{",
                f"        let _s = Status::Ok;",
                f"        let _other = Item{prev_j:03d}::new(x);",
                f"        Self::step(self, x) + crate::traits::shared_fn(x)",
                f"    }}",
                "}",
                f"impl Worker for Item{j:03d} {{",
                f"    fn work(&self, x: i32) -> i32 {{ Self::run(self, x) }}",
                "}",
            ]
        )
        _write(crate / "src" / f"m{j:03d}.rs", mod_src + "\n")


def build_synthetic_config(root: Path, repo: Path):
    tool = root / ".repo-kit" / "tools" / "py-indexer"
    tool.mkdir(parents=True, exist_ok=True)
    cfg_path = tool / "repos.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "active_repo": "synth",
                "defaults": {
                    "max_results": 8,
                    "max_snippet_chars": 400,
                    "max_total_chars": 4000,
                    "chunk_lines": 40,
                    "chunk_overlap_lines": 5,
                    "max_file_bytes": 100000,
                },
                "repositories": [
                    {
                        "id": "synth",
                        "root": str(repo),
                        "role": "working",
                        "related": [],
                        "include": [],
                        "exclude": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return load_config(cfg_path, project_root=root)


@unittest.skipUnless(structural_ready(), "pinned tree-sitter parsers are not installed")
class StructuralPerfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self._prev_cache = os.environ.get("XDG_CACHE_HOME")
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")

    def tearDown(self) -> None:
        if self._prev_cache is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = self._prev_cache
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_synthetic_cpp_and_rust_relationship_rebuild_under_20s(self) -> None:
        repo = self.tmp / "synth"
        generate_synthetic_checkout(repo)
        cfg = build_synthetic_config(self.tmp, repo)

        stats = index_repository(cfg, "synth")
        rebuild_ms = stats["relationship_rebuild_ms"]
        phases = stats.get("relationship_phases_ms")

        # Also time a standalone rebuild_relationships call directly on the indexed DB
        # and verify idempotency (second rebuild produces identical relationships).
        conn = open_index(
            cfg.db_path("synth"),
            "synth",
            checkout=repo,
            fingerprint=cfg.content_fingerprint("synth"),
        )
        try:
            first_rel_count = conn.execute("SELECT COUNT(*) FROM relationships").fetchone()[0]
            t0 = time.perf_counter()
            rebuilt = rebuild_relationships(conn, checkout=repo)
            direct_ms = int((time.perf_counter() - t0) * 1000)
            rel_count = conn.execute("SELECT COUNT(*) FROM relationships").fetchone()[0]
            sym_count = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            site_count = conn.execute("SELECT COUNT(*) FROM sites").fetchone()[0]
        finally:
            conn.close()

        print(
            f"\n[perf] files={stats['files']} symbols={sym_count} sites={site_count} "
            f"relationships={rel_count} index_rebuild_ms={rebuild_ms} "
            f"direct_rebuild_ms={direct_ms} phases_ms={phases}"
        )

        self.assertGreater(stats["files"], 700)
        self.assertGreater(rel_count, 5000)
        self.assertEqual(rel_count, first_rel_count)
        self.assertIsInstance(phases, dict)
        self.assertIn("load", phases)
        self.assertIn("bind_calls", phases)
        self.assertIn("write", phases)
        self.assertLess(rebuild_ms, 20_000, f"relationship rebuild took {rebuild_ms} ms (>= 20s)")
        self.assertLess(rebuilt["relationship_rebuild_ms"], 20_000)


if __name__ == "__main__":
    unittest.main()
