#!/usr/bin/env python3
"""C++ stage 4 structural tests: include graph, enums/aliases/macros/templates,
using-directives/declarations, inheritance, and method overrides.

Skips if the C++ tree-sitter grammar is not installed.
"""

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
from py_indexer.context_cmd import awareness_report, context_report  # noqa: E402
from py_indexer.index_cmd import index_repository  # noqa: E402
from py_indexer.relate import (  # noqa: E402
    _stored_canonical_owner,
    _stored_canonical_qualified,
    _stored_enum_scoped,
    _stored_is_override,
    _stored_is_virtual,
    _stored_out_of_line,
    _stored_param_key,
    _stored_scope,
    _stored_specialization,
)
from py_indexer.store import open_index  # noqa: E402
from py_indexer.structural import (  # noqa: E402
    CPP_EXTENSIONS,
    RULES_VERSION,
    language_ready,
)


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_fixture(root: Path, files: dict[str, str]):
    repo = root / "core"
    _git_init(repo)
    for rel, content in files.items():
        _write(repo / rel, content)
    tool = root / ".repo-kit" / "tools" / "py-indexer"
    tool.mkdir(parents=True, exist_ok=True)
    cfg_path = tool / "repos.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "active_repo": "core",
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
                        "id": "core",
                        "root": str(repo),
                        "role": "working",
                        "languages": ["cpp"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(cfg_path, project_root=root)
    index_repository(cfg, "core")
    conn = open_index(
        cfg.db_path("core"),
        "core",
        checkout=repo,
        fingerprint=cfg.content_fingerprint("core"),
    )
    return cfg, conn


class _CppFixtureBase(unittest.TestCase):
    def setUp(self) -> None:
        if not language_ready("cpp"):
            self.skipTest("cpp grammar not installed")
        self.tmp = Path(tempfile.mkdtemp(prefix="py_indexer_cpp_ext_"))
        self.old_cache = os.environ.get("PY_INDEXER_CACHE_DIR")
        os.environ["PY_INDEXER_CACHE_DIR"] = str(self.tmp / "cache")
        self._conns: list = []

    def tearDown(self) -> None:
        for conn in self._conns:
            conn.close()
        if self.old_cache is None:
            os.environ.pop("PY_INDEXER_CACHE_DIR", None)
        else:
            os.environ["PY_INDEXER_CACHE_DIR"] = self.old_cache
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _index(self, files: dict[str, str]):
        cfg, conn = _build_fixture(self.tmp, files)
        self._conns.append(conn)
        return cfg, conn


class CppIncludeGraphTests(_CppFixtureBase):
    def test_rules_version_and_inl_extension(self) -> None:
        self.assertGreaterEqual(RULES_VERSION, 8)
        self.assertIn(".inl", CPP_EXTENSIONS)

    def test_include_resolution_modes_and_context_awareness(self) -> None:
        files = {
            "src/CryptoNoteCore/Core.h": """
#pragma once
#include <vector>
#include <boost/x.hpp>
#include "Common/Util.h"
#include "Dup.h"

namespace CryptoNote {
class Core {
public:
  static void run();
};
}
""",
            "src/CryptoNoteCore/Core.cpp": """
#include "Core.h"
#include "../Common/Util.h"

namespace CryptoNote {
void Core::run() {}
}
""",
            "src/Common/Util.h": """
#pragma once
#include "Util.inl"

namespace Common {
int helper();
}
""",
            "src/Common/Util.inl": """
namespace Common {
inline int helper() { return 7; }
}
""",
            "src/Alpha/Dup.h": "namespace Alpha { int dup(); }\n",
            "src/Beta/Dup.h": "namespace Beta { int dup(); }\n",
        }
        cfg, conn = self._index(files)

        # Verify .inl file was discovered and indexed as cpp.
        inl_row = conn.execute(
            "SELECT path, language FROM files WHERE path = 'src/Common/Util.inl'"
        ).fetchone()
        self.assertIsNotNone(inl_row)
        self.assertEqual(inl_row["language"], "cpp")

        # Inspect include sites and cpp_include relationships.
        inc_rows = conn.execute(
            """
            SELECT s.path AS src_path, s.resolution, s.rule_id, s.payload_json,
                   r.status, r.rule_id AS rel_rule, r.target_key, r.target_symbol_id
            FROM sites s
            JOIN relationships r ON r.source_site_id = s.site_id
            WHERE s.site_kind = 'include' AND r.kind = 'cpp_include'
            ORDER BY s.path, s.start_line, r.target_key
            """
        ).fetchall()

        by_src_spec: dict[tuple[str, str], list[dict]] = {}
        for row in inc_rows:
            payload = json.loads(row["payload_json"])
            key = (row["src_path"], payload["spec"])
            by_src_spec.setdefault(key, []).append(dict(row) | {"payload": payload})
            # File-level edge keeps target_symbol_id NULL.
            self.assertIsNone(row["target_symbol_id"])

        # 1. Quoted relative include -> resolved (cpp.include.relative)
        rel_core = by_src_spec[("src/CryptoNoteCore/Core.cpp", "Core.h")]
        self.assertEqual(len(rel_core), 1)
        self.assertEqual(rel_core[0]["status"], "resolved")
        self.assertEqual(rel_core[0]["rel_rule"], "cpp.include.relative")
        self.assertEqual(rel_core[0]["target_key"], "src/CryptoNoteCore/Core.h")
        self.assertFalse(rel_core[0]["payload"]["system"])

        rel_parent = by_src_spec[("src/CryptoNoteCore/Core.cpp", "../Common/Util.h")]
        self.assertEqual(len(rel_parent), 1)
        self.assertEqual(rel_parent[0]["status"], "resolved")
        self.assertEqual(rel_parent[0]["rel_rule"], "cpp.include.relative")
        self.assertEqual(rel_parent[0]["target_key"], "src/Common/Util.h")

        rel_inl = by_src_spec[("src/Common/Util.h", "Util.inl")]
        self.assertEqual(len(rel_inl), 1)
        self.assertEqual(rel_inl[0]["status"], "resolved")
        self.assertEqual(rel_inl[0]["target_key"], "src/Common/Util.inl")

        # 2. Unique suffix include -> candidate (cpp.include.suffix)
        suf = by_src_spec[("src/CryptoNoteCore/Core.h", "Common/Util.h")]
        self.assertEqual(len(suf), 1)
        self.assertEqual(suf[0]["status"], "candidate")
        self.assertEqual(suf[0]["rel_rule"], "cpp.include.suffix")
        self.assertEqual(suf[0]["target_key"], "src/Common/Util.h")

        # 3. Two same-suffix files -> ambiguous (cpp.include.suffix)
        amb = by_src_spec[("src/CryptoNoteCore/Core.h", "Dup.h")]
        self.assertEqual(len(amb), 2)
        self.assertTrue(all(r["status"] == "ambiguous" for r in amb))
        self.assertTrue(all(r["rel_rule"] == "cpp.include.suffix" for r in amb))
        self.assertEqual(
            {r["target_key"] for r in amb},
            {"src/Alpha/Dup.h", "src/Beta/Dup.h"},
        )

        # 4. System / external headers -> unresolved (cpp.include.extern)
        vec = by_src_spec[("src/CryptoNoteCore/Core.h", "vector")]
        self.assertEqual(len(vec), 1)
        self.assertEqual(vec[0]["status"], "unresolved")
        self.assertEqual(vec[0]["rel_rule"], "cpp.include.extern")
        self.assertTrue(vec[0]["payload"]["system"])

        boost = by_src_spec[("src/CryptoNoteCore/Core.h", "boost/x.hpp")]
        self.assertEqual(len(boost), 1)
        self.assertEqual(boost[0]["status"], "unresolved")
        self.assertEqual(boost[0]["rel_rule"], "cpp.include.extern")
        self.assertTrue(boost[0]["payload"]["system"])

        # 5. context on a file shows direct includes & included_by
        ctx_core_h = context_report(cfg, query="src/CryptoNoteCore/Core.h")
        self.assertEqual(ctx_core_h["selection"]["kind"], "file")
        inc_by = {entry["path"]: entry for entry in ctx_core_h["included_by"]}
        self.assertIn("src/CryptoNoteCore/Core.cpp", inc_by)
        self.assertEqual(inc_by["src/CryptoNoteCore/Core.cpp"]["status"], "resolved")

        inc_out = ctx_core_h["includes"]
        out_paths = {e["path"] for e in inc_out if e["path"]}
        self.assertIn("src/Common/Util.h", out_paths)
        self.assertTrue(
            any(
                e["status"] == "ambiguous"
                and set(e["alternatives"]) == {"src/Alpha/Dup.h", "src/Beta/Dup.h"}
                for e in inc_out
            )
        )
        self.assertTrue(
            any(e["status"] == "unresolved" and e["spec"] == "vector" for e in inc_out)
        )

        # 6. context on a symbol in Core.h also surfaces direct includes / included_by
        ctx_sym = context_report(cfg, query="CryptoNote::Core")
        self.assertEqual(ctx_sym["selection"]["kind"], "class")
        self.assertIn(
            "src/CryptoNoteCore/Core.cpp",
            {e["path"] for e in ctx_sym["included_by"]},
        )
        self.assertIn(
            "src/Common/Util.h",
            {e["path"] for e in ctx_sym["includes"]},
        )

        # 7. awareness with depth=2 traverses transitive cpp_include (Core.cpp -> Util.h -> Util.inl)
        # while direct includes list only keeps depth 1.
        aw = awareness_report(cfg, query="src/CryptoNoteCore/Core.cpp", depth=2)
        rel_targets_depth2 = {
            (r["target"]["path"], r["depth"])
            for r in aw["relationships"]
            if r["kind"] == "cpp_include"
        }
        self.assertIn(("src/Common/Util.inl", 2), rel_targets_depth2)
        self.assertNotIn("src/Common/Util.inl", {e["path"] for e in aw["includes"]})

        # 8. Line selector on an #include line selects the file, and limit bounds includes list.
        ctx_line = context_report(
            cfg, repo="core", path="src/CryptoNoteCore/Core.h", line=3, limit=2
        )
        self.assertEqual(ctx_line["selection"]["kind"], "file")
        self.assertLessEqual(len(ctx_line["includes"]), 2)


class CppSymbolsAndTemplatesTests(_CppFixtureBase):
    def test_enums_aliases_macros_and_enumerator_resolution(self) -> None:
        files = {
            "src/Common/Types.h": """
#pragma once
#define PROTOCOL_VER 4
#define CLAMP_TX(x, hi) ((x) > (hi) ? (hi) : (x))

namespace CryptoNote {
enum Plain {
  Alpha = 1,
  Beta = 2
};

enum class ForwardErr : int;

enum class Scoped : int {
  Ok = 0,
  Fail = 1
};

enum struct Mode {
  Fast,
  Slow
};

using Amount = unsigned long long;
template<typename T> using Vec = T;
typedef struct { int a; int b; } PodHeader;
typedef int (*TxCallback)(int, const char*);

int take(int v);
}
""",
            "src/CryptoNoteCore/UseTypes.cpp": """
#include "Common/Types.h"

namespace CryptoNote {
int check_enums() {
  int a = Alpha;
  int b = Plain::Beta;
  Scoped ok = Scoped::Ok;
  int bad = Fail;
  return take(Alpha);
}
}
""",
        }
        _cfg, conn = self._index(files)

        syms = [dict(r) for r in conn.execute("SELECT * FROM symbols")]
        by_qname_kind = {(s["qualified_name"], s["kind"]): s for s in syms}

        # Macros at file scope (not expanded)
        self.assertIn(("PROTOCOL_VER", "macro"), by_qname_kind)
        self.assertIn(("CLAMP_TX", "macro"), by_qname_kind)
        self.assertEqual(_stored_scope(by_qname_kind[("PROTOCOL_VER", "macro")]["scope_json"]), [])
        self.assertEqual(by_qname_kind[("CLAMP_TX", "macro")]["params"], "(x, hi)")

        # Enums and forward-declared enum class
        self.assertIn(("CryptoNote::Plain", "enum"), by_qname_kind)
        self.assertFalse(_stored_enum_scoped(by_qname_kind[("CryptoNote::Plain", "enum")]["scope_json"]))
        self.assertIn(("CryptoNote::Scoped", "enum"), by_qname_kind)
        self.assertTrue(_stored_enum_scoped(by_qname_kind[("CryptoNote::Scoped", "enum")]["scope_json"]))
        self.assertIn(("CryptoNote::Mode", "enum"), by_qname_kind)
        self.assertTrue(_stored_enum_scoped(by_qname_kind[("CryptoNote::Mode", "enum")]["scope_json"]))

        fwd_sym = by_qname_kind[("CryptoNote::ForwardErr", "enum")]
        fwd_roles = {
            r["role"]
            for r in conn.execute(
                "SELECT role FROM occurrences WHERE symbol_id = ?",
                (fwd_sym["symbol_id"],),
            )
        }
        self.assertEqual(fwd_roles, {"declaration"})

        # Enumerators scoped under ["namespace:CryptoNote", "enum:E"]
        alpha_sym = by_qname_kind[("CryptoNote::Plain::Alpha", "variant")]
        self.assertEqual(
            _stored_scope(alpha_sym["scope_json"]),
            ["namespace:CryptoNote", "enum:Plain"],
        )
        ok_sym = by_qname_kind[("CryptoNote::Scoped::Ok", "variant")]
        self.assertEqual(
            _stored_scope(ok_sym["scope_json"]),
            ["namespace:CryptoNote", "enum:Scoped"],
        )

        # Type aliases: using, template alias, typedef struct, function-pointer typedef
        for alias in ("Amount", "Vec", "PodHeader", "TxCallback"):
            self.assertIn((f"CryptoNote::{alias}", "type_alias"), by_qname_kind)

        # Enumerator reference resolution:
        ref_rels = conn.execute(
            """
            SELECT s.expression_text,
                   r.status, r.rule_id, r.target_key, r.target_symbol_id
            FROM sites s
            JOIN relationships r ON r.source_site_id = s.site_id
            WHERE s.path = 'src/CryptoNoteCore/UseTypes.cpp' AND s.site_kind = 'reference'
            ORDER BY s.start_line
            """
        ).fetchall()
        by_expr: dict[str, list[dict]] = {}
        for row in ref_rels:
            by_expr.setdefault(row["expression_text"], []).append(dict(row))

        # Unscoped enumerator resolves unqualified AND qualified.
        self.assertEqual(by_expr["Alpha"][0]["status"], "resolved")
        self.assertEqual(by_expr["Alpha"][0]["target_symbol_id"], alpha_sym["symbol_id"])
        self.assertEqual(by_expr["Plain::Beta"][0]["status"], "resolved")
        self.assertEqual(by_expr["Plain::Beta"][0]["target_key"], "CryptoNote::Plain::Beta")

        # Scoped enumerator resolves via Scoped::Ok, NOT unqualified Fail.
        self.assertEqual(by_expr["Scoped::Ok"][0]["status"], "resolved")
        self.assertEqual(by_expr["Scoped::Ok"][0]["target_symbol_id"], ok_sym["symbol_id"])
        self.assertEqual(by_expr["Fail"][0]["status"], "unresolved")
        self.assertIsNone(by_expr["Fail"][0]["target_symbol_id"])

    def test_template_classes_specializations_and_decl_def_pairing(self) -> None:
        files = {
            "src/Common/Box.h": """
#pragma once
namespace Common {
template<typename T>
class Box {
public:
  T get() const;
  void set(T value);
};

template<typename T>
T Box<T>::get() const { return T(); }

template<typename T>
void Box<T>::set(T value) {}

template<>
class Box<int> {
public:
  int get() const;
};

template<typename T>
class Box<T*> {
public:
  T* get() const;
};

template<typename T>
T identity(T x) { return x; }
}
""",
            "src/Common/Box.cpp": """
#include "Box.h"

namespace Common {
template<>
int Box<int>::get() const { return 42; }

int use_box() {
  return identity<int>(1) + Common::identity<int>(2);
}
}
""",
        }
        _cfg, conn = self._index(files)

        boxes = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM symbols WHERE kind = 'class' AND qualified_name = 'Common::Box'"
            )
        ]
        # Bare name "Box" for primary, explicit specialization, and partial specialization.
        self.assertEqual(len(boxes), 3)
        self.assertTrue(all(b["name"] == "Box" for b in boxes))
        specs = {_stored_specialization(b["scope_json"]) for b in boxes}
        self.assertEqual(specs, {None, "<int>", "<T*>"})

        # cpp_decl_def pairing works cleanly for primary template methods AND specialization,
        # without cross-pairing primary vs <int>.
        pairs = conn.execute(
            """
            SELECT r.status, s1.qualified_name AS src_q, s1.scope_json AS src_scope,
                   s2.qualified_name AS tgt_q, s2.scope_json AS tgt_scope
            FROM relationships r
            JOIN symbols s1 ON s1.symbol_id = r.source_symbol_id
            JOIN symbols s2 ON s2.symbol_id = r.target_symbol_id
            WHERE r.kind = 'cpp_decl_def'
            """
        ).fetchall()
        pair_set = {
            (
                row["src_q"],
                _stored_specialization(row["src_scope"]),
                _stored_specialization(row["tgt_scope"]),
                row["status"],
            )
            for row in pairs
        }
        self.assertIn(("Common::Box::get", None, None, "candidate"), pair_set)
        self.assertIn(("Common::Box::set", None, None, "candidate"), pair_set)
        self.assertIn(("Common::Box::get", "<int>", "<int>", "candidate"), pair_set)

        # Template function calls unwrap `<int>` and bind to `Common::identity`.
        call_rels = {
            r["expression_text"]: dict(r)
            for r in conn.execute(
                """
                SELECT s.expression_text, r.status, r.target_key
                FROM sites s
                JOIN relationships r ON r.source_site_id = s.site_id
                WHERE s.path = 'src/Common/Box.cpp' AND s.site_kind = 'call'
                """
            )
        }
        self.assertEqual(call_rels["identity<int>(1)"]["target_key"], "Common::identity")
        self.assertIn(call_rels["identity<int>(1)"]["status"], {"resolved", "candidate"})
        self.assertEqual(call_rels["Common::identity<int>(2)"]["target_key"], "Common::identity")
        self.assertEqual(call_rels["Common::identity<int>(2)"]["status"], "resolved")


class CppUsingDirectivesTests(_CppFixtureBase):
    def test_using_directive_exact_declaration_ambiguity_and_no_transitive_propagation(self) -> None:
        files = {
            "src/CryptoNoteCore/Core.h": """
#pragma once
namespace CryptoNote {
class Core {
public:
  static void run();
};
void foo();
void shared();
}

namespace Alt {
void shared();
void only_alt();
}
""",
            "src/CryptoNoteCore/Core.cpp": """
#include "Core.h"
using namespace CryptoNote;

void driver() {
  Core::run();
  foo();
}
""",
            "src/CryptoNoteCore/Ambiguous.cpp": """
#include "Core.h"
using namespace CryptoNote;
using namespace Alt;

void clash() {
  shared();
}
""",
            "src/CryptoNoteCore/Exact.cpp": """
#include "Core.h"
using Alt::only_alt;
using CryptoNote::shared;

void exact_caller() {
  only_alt();
  shared();
}
""",
            "src/CryptoNoteCore/UsingInHeader.h": """
#pragma once
#include "Core.h"
using namespace CryptoNote;
inline void header_fn() { foo(); }
""",
            "src/CryptoNoteCore/NoTransitive.cpp": """
#include "UsingInHeader.h"
void outside() {
  Core::run();
}
""",
        }
        _cfg, conn = self._index(files)

        # Verify import sites have expected payload shape.
        using_sites = [
            json.loads(r["payload_json"])
            for r in conn.execute(
                "SELECT payload_json FROM sites WHERE site_kind = 'import' AND path = 'src/CryptoNoteCore/Exact.cpp'"
            )
        ]
        self.assertEqual(
            {(p["lang"], p["namespace"], p["name"]) for p in using_sites},
            {("cpp", "Alt", "only_alt"), ("cpp", "CryptoNote", "shared")},
        )

        # 1. `using namespace CryptoNote;` resolves Core::run() and free foo() via bind.cpp.using
        core_calls = {
            r["expression_text"]: dict(r)
            for r in conn.execute(
                """
                SELECT s.expression_text, r.status, r.rule_id, r.target_key
                FROM sites s
                JOIN relationships r ON r.source_site_id = s.site_id
                WHERE s.path = 'src/CryptoNoteCore/Core.cpp' AND s.site_kind = 'call'
                """
            )
        }
        self.assertEqual(core_calls["Core::run()"]["status"], "resolved")
        self.assertEqual(core_calls["Core::run()"]["rule_id"], "bind.cpp.using")
        self.assertEqual(core_calls["Core::run()"]["target_key"], "CryptoNote::Core::run")

        self.assertEqual(core_calls["foo()"]["status"], "resolved")
        self.assertEqual(core_calls["foo()"]["rule_id"], "bind.cpp.using")
        self.assertEqual(core_calls["foo()"]["target_key"], "CryptoNote::foo")

        # 2. Two directives exposing `shared` -> ambiguous
        amb_rows = conn.execute(
            """
            SELECT r.status, r.rule_id, r.target_key
            FROM sites s
            JOIN relationships r ON r.source_site_id = s.site_id
            WHERE s.path = 'src/CryptoNoteCore/Ambiguous.cpp' AND s.site_kind = 'call'
            """
        ).fetchall()
        self.assertEqual(len(amb_rows), 2)
        self.assertTrue(all(r["status"] == "ambiguous" for r in amb_rows))
        self.assertTrue(all(r["rule_id"] == "bind.cpp.using" for r in amb_rows))
        self.assertEqual(
            {r["target_key"] for r in amb_rows},
            {"CryptoNote::shared", "Alt::shared"},
        )

        # 3. `using ns::f;` resolves exact
        exact_calls = {
            r["expression_text"]: dict(r)
            for r in conn.execute(
                """
                SELECT s.expression_text, r.status, r.rule_id, r.target_key
                FROM sites s
                JOIN relationships r ON r.source_site_id = s.site_id
                WHERE s.path = 'src/CryptoNoteCore/Exact.cpp' AND s.site_kind = 'call'
                """
            )
        }
        self.assertEqual(exact_calls["only_alt()"]["status"], "resolved")
        self.assertEqual(exact_calls["only_alt()"]["rule_id"], "bind.cpp.using")
        self.assertEqual(exact_calls["only_alt()"]["target_key"], "Alt::only_alt")
        self.assertEqual(exact_calls["shared()"]["status"], "resolved")
        self.assertEqual(exact_calls["shared()"]["rule_id"], "bind.cpp.using")
        self.assertEqual(exact_calls["shared()"]["target_key"], "CryptoNote::shared")

        # 4. Header using-directive applies inside the header, NOT transitively to NoTransitive.cpp
        hdr_call = conn.execute(
            """
            SELECT r.status, r.rule_id, r.target_key
            FROM sites s
            JOIN relationships r ON r.source_site_id = s.site_id
            WHERE s.path = 'src/CryptoNoteCore/UsingInHeader.h' AND s.site_kind = 'call'
            """
        ).fetchone()
        self.assertEqual(hdr_call["status"], "resolved")
        self.assertEqual(hdr_call["rule_id"], "bind.cpp.using")

        no_trans = conn.execute(
            """
            SELECT r.status, r.rule_id
            FROM sites s
            JOIN relationships r ON r.source_site_id = s.site_id
            WHERE s.path = 'src/CryptoNoteCore/NoTransitive.cpp' AND s.site_kind = 'call'
            """
        ).fetchone()
        self.assertEqual(no_trans["status"], "unresolved")

    def test_using_directive_resolves_unscoped_enum_and_blocks_unqualified_scoped(self) -> None:
        files = {
            "src/Common/Enums.h": """
#pragma once
namespace CryptoNote {
enum Kind { Tx = 1 };
enum class Err { Bad = 2 };
}
""",
            "src/CryptoNoteCore/Client.cpp": """
#include "Common/Enums.h"
using namespace CryptoNote;

int use_enums() {
  int a = Tx;
  Err e = Err::Bad;
  int b = Bad;
  return a + b;
}
""",
        }
        _cfg, conn = self._index(files)
        refs = {
            r["expression_text"]: dict(r)
            for r in conn.execute(
                """
                SELECT s.expression_text, r.status, r.rule_id, r.target_key
                FROM sites s
                JOIN relationships r ON r.source_site_id = s.site_id
                WHERE s.path = 'src/CryptoNoteCore/Client.cpp' AND s.site_kind = 'reference'
                """
            )
        }
        self.assertEqual(refs["Tx"]["status"], "resolved")
        self.assertEqual(refs["Tx"]["rule_id"], "bind.cpp.using")
        self.assertEqual(refs["Tx"]["target_key"], "CryptoNote::Kind::Tx")

        self.assertEqual(refs["Err::Bad"]["status"], "resolved")
        self.assertEqual(refs["Err::Bad"]["rule_id"], "bind.cpp.using")
        self.assertEqual(refs["Err::Bad"]["target_key"], "CryptoNote::Err::Bad")

        self.assertEqual(refs["Bad"]["status"], "unresolved")


class CppInheritanceAndOverridesTests(_CppFixtureBase):
    def test_inheritance_multiple_virtual_template_base_and_unresolved(self) -> None:
        files = {
            "src/CryptoNoteCore/Interfaces.h": """
#pragma once
namespace CryptoNote {
class ICore {
public:
  virtual void start() = 0;
  virtual void stop() {}
  void nonVirtual(int x);
  virtual void overloaded(int x);
};

class Base {
public:
  virtual void ping() {}
};

template<typename T>
class TBase {
public:
  virtual T read() { return T(); }
};
}
""",
            "src/CryptoNoteCore/Derived.h": """
#pragma once
#include "Interfaces.h"

using namespace CryptoNote;

class D : public ICore, private virtual Base {
public:
  void start() override;
  void nonVirtual(int x);
  void overloaded(int x, int y);
};

class Mid : public ICore {
public:
  void start() override {}
};

class Leaf : public Mid {
public:
  void start() override {}
  void stop() override {}
};

class TDerived : public TBase<int> {};

class ExternalChild : public UnknownExternalBase {};
""",
            "src/CryptoNoteCore/Derived.cpp": """
#include "Derived.h"

void D::start() {}
void D::nonVirtual(int x) {}
""",
        }
        _cfg, conn = self._index(files)

        # 1. Inheritance edges (cpp_inherits) and site payloads
        inherits = conn.execute(
            """
            SELECT src.qualified_name AS derived, tgt.qualified_name AS base,
                   r.status, r.rule_id, st.payload_json
            FROM relationships r
            JOIN symbols src ON src.symbol_id = r.source_symbol_id
            JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            JOIN sites st ON st.site_id = r.source_site_id
            WHERE r.kind = 'cpp_inherits'
            ORDER BY derived, base
            """
        ).fetchall()
        inh_map = {
            (row["derived"], row["base"]): {
                "status": row["status"],
                "rule_id": row["rule_id"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in inherits
        }

        # `class D : public ICore, private virtual Base` -> two cpp_inherits
        self.assertIn(("D", "CryptoNote::ICore"), inh_map)
        self.assertEqual(inh_map[("D", "CryptoNote::ICore")]["status"], "resolved")
        self.assertEqual(inh_map[("D", "CryptoNote::ICore")]["payload"]["access"], "public")
        self.assertFalse(inh_map[("D", "CryptoNote::ICore")]["payload"]["virtual"])

        self.assertIn(("D", "CryptoNote::Base"), inh_map)
        self.assertEqual(inh_map[("D", "CryptoNote::Base")]["status"], "resolved")
        self.assertEqual(inh_map[("D", "CryptoNote::Base")]["payload"]["access"], "private")
        self.assertTrue(inh_map[("D", "CryptoNote::Base")]["payload"]["virtual"])

        # Template base `TBase<int>` resolved by bare name `CryptoNote::TBase`
        self.assertIn(("TDerived", "CryptoNote::TBase"), inh_map)
        self.assertEqual(inh_map[("TDerived", "CryptoNote::TBase")]["status"], "resolved")

        # Unresolved base keeps site with no cpp_inherits edge
        self.assertFalse(any(k[0] == "ExternalChild" for k in inh_map))
        ext_site = conn.execute(
            """
            SELECT resolution, payload_json FROM sites
            WHERE site_kind = 'cpp_base' AND expression_text LIKE '%UnknownExternalBase%'
            """
        ).fetchone()
        self.assertIsNotNone(ext_site)
        self.assertEqual(ext_site["resolution"], "unresolved")

        # 2. Overrides (cpp_override)
        overrides = conn.execute(
            """
            SELECT src.symbol_id AS src_id, src.path AS src_path, src.qualified_name AS src_q,
                   src.scope_json AS src_scope,
                   tgt.qualified_name AS tgt_q, r.status, r.rule_id
            FROM relationships r
            JOIN symbols src ON src.symbol_id = r.source_symbol_id
            JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE r.kind = 'cpp_override'
            ORDER BY src_q, tgt_q
            """
        ).fetchall()
        ovr_map = {
            (row["src_q"], row["tgt_q"]): dict(row)
            for row in overrides
        }

        # virtual + override -> resolved, and sits on the DECLARATION in Derived.h (not out-of-line def)
        self.assertIn(("D::start", "CryptoNote::ICore::start"), ovr_map)
        d_start = ovr_map[("D::start", "CryptoNote::ICore::start")]
        self.assertEqual(d_start["status"], "resolved")
        self.assertEqual(d_start["src_path"], "src/CryptoNoteCore/Derived.h")
        self.assertFalse(_stored_out_of_line(d_start["src_scope"]))
        self.assertTrue(_stored_is_override(d_start["src_scope"]))

        # Out-of-line definition `void D::start() {}` in Derived.cpp links to declaration via cpp_decl_def
        decl_def = conn.execute(
            """
            SELECT r.status, src.path AS src_path, tgt.path AS tgt_path
            FROM relationships r
            JOIN symbols src ON src.symbol_id = r.source_symbol_id
            JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
            WHERE r.kind = 'cpp_decl_def' AND src.qualified_name = 'D::start'
            """
        ).fetchone()
        self.assertIsNotNone(decl_def)
        self.assertEqual(decl_def["status"], "candidate")
        self.assertEqual(
            {decl_def["src_path"], decl_def["tgt_path"]},
            {"src/CryptoNoteCore/Derived.h", "src/CryptoNoteCore/Derived.cpp"},
        )

        # Non-virtual same signature -> candidate (name hiding possible)
        self.assertIn(("D::nonVirtual", "CryptoNote::ICore::nonVirtual"), ovr_map)
        self.assertEqual(
            ovr_map[("D::nonVirtual", "CryptoNote::ICore::nonVirtual")]["status"],
            "candidate",
        )

        # Different param_key -> no override edge
        self.assertNotIn(("D::overloaded", "CryptoNote::ICore::overloaded"), ovr_map)

        # 2-level chain:
        # - Mid overrides start -> Leaf::start links to Mid::start, Mid::start links to ICore::start
        # - Mid does NOT override stop -> Leaf::stop walks 2 levels directly to ICore::stop
        self.assertIn(("Mid::start", "CryptoNote::ICore::start"), ovr_map)
        self.assertEqual(ovr_map[("Mid::start", "CryptoNote::ICore::start")]["status"], "resolved")
        self.assertIn(("Leaf::start", "Mid::start"), ovr_map)
        self.assertEqual(ovr_map[("Leaf::start", "Mid::start")]["status"], "resolved")
        self.assertIn(("Leaf::stop", "CryptoNote::ICore::stop"), ovr_map)
        self.assertEqual(
            ovr_map[("Leaf::stop", "CryptoNote::ICore::stop")]["status"],
            "resolved",
        )

    def test_override_walks_up_to_three_levels_and_stops(self) -> None:
        files = {
            "src/Chain.h": """
#pragma once
class Root {
public:
  virtual void tick() = 0;
};
class L1 : public Root {};
class L2 : public L1 {};
class L3 : public L2 {
public:
  void tick() override {}
};
class L4 : public L3 {
public:
  void tick() override {}
};
""",
        }
        _cfg, conn = self._index(files)
        pairs = {
            (r["src_q"], r["tgt_q"], r["status"])
            for r in conn.execute(
                """
                SELECT src.qualified_name AS src_q, tgt.qualified_name AS tgt_q, r.status
                FROM relationships r
                JOIN symbols src ON src.symbol_id = r.source_symbol_id
                JOIN symbols tgt ON tgt.symbol_id = r.target_symbol_id
                WHERE r.kind = 'cpp_override'
                """
            )
        }
        # L3 is 3 levels below Root -> resolved
        self.assertIn(("L3::tick", "Root::tick", "resolved"), pairs)
        # L4 -> L3 is 1 level -> resolved; L4 -> Root is 4 levels -> beyond 3-level cap
        self.assertIn(("L4::tick", "L3::tick", "resolved"), pairs)
        self.assertNotIn(("L4::tick", "Root::tick", "resolved"), pairs)


class CppOutOfLineUsingTests(_CppFixtureBase):
    def test_using_namespace_out_of_line_defs_match_in_namespace_binding_and_pairing(self) -> None:
        header = """
#pragma once
namespace CryptoNote {
class ICore {
public:
  virtual ~ICore() = default;
  virtual bool addBlock(int h) = 0;
  virtual void stop() = 0;
};

class Core : public ICore {
public:
  Core();
  ~Core();
  bool addBlock(int h) override;
  void stop() override;
  void run();
  void declOnly();
  struct Inner {
    void helper(int x);
  };
};
}
"""
        cpp_using = """
#include "Core.h"
using namespace CryptoNote;

Core::Core() {}
Core::~Core() {}
bool Core::addBlock(int h) { return h > 0; }
void Core::stop() {}
void Core::run() {
  addBlock(1);
  stop();
  declOnly();
}
void Core::Inner::helper(int x) {}
"""
        cpp_ns = """
#include "Core.h"
namespace CryptoNote {
Core::Core() {}
Core::~Core() {}
bool Core::addBlock(int h) { return h > 0; }
void Core::stop() {}
void Core::run() {
  addBlock(1);
  stop();
  declOnly();
}
void Core::Inner::helper(int x) {}
}
"""
        # Index using-namespace style in a dedicated subfolder of self.tmp
        cfg_using, conn_using = _build_fixture(
            self.tmp / "using_style",
            {"src/CryptoNoteCore/Core.h": header, "src/CryptoNoteCore/Core.cpp": cpp_using},
        )
        self._conns.append(conn_using)

        _cfg_ns, conn_ns = _build_fixture(
            self.tmp / "ns_style",
            {"src/CryptoNoteCore/Core.h": header, "src/CryptoNoteCore/Core.cpp": cpp_ns},
        )
        self._conns.append(conn_ns)

        # 1. Verify canonical_owner / canonical_qualified stored in scope_json while qualified_name stays syntactic.
        add_def = conn_using.execute(
            "SELECT * FROM symbols WHERE path = 'src/CryptoNoteCore/Core.cpp' AND name = 'addBlock'"
        ).fetchone()
        self.assertIsNotNone(add_def)
        self.assertEqual(add_def["qualified_name"], "Core::addBlock")
        self.assertEqual(_stored_canonical_owner(add_def["scope_json"]), "CryptoNote::Core")
        self.assertEqual(
            _stored_canonical_qualified(add_def["scope_json"]),
            "CryptoNote::Core::addBlock",
        )

        # 2. cpp_decl_def pairs for addBlock, stop, run, ctor, dtor, and nested Inner::helper
        decl_defs = {
            (r["src_q"], r["tgt_q"]): dict(r)
            for r in conn_using.execute(
                """
                SELECT s1.qualified_name AS src_q, s2.qualified_name AS tgt_q,
                       r.status, r.reason, r.target_key
                FROM relationships r
                JOIN symbols s1 ON s1.symbol_id = r.source_symbol_id
                JOIN symbols s2 ON s2.symbol_id = r.target_symbol_id
                WHERE r.kind = 'cpp_decl_def'
                """
            )
        }
        expected_pairs = [
            ("CryptoNote::Core::Core", "Core::Core"),
            ("CryptoNote::Core::~Core", "Core::~Core"),
            ("CryptoNote::Core::addBlock", "Core::addBlock"),
            ("CryptoNote::Core::stop", "Core::stop"),
            ("CryptoNote::Core::run", "Core::run"),
            ("CryptoNote::Core::Inner::helper", "Core::Inner::helper"),
        ]
        for decl_q, def_q in expected_pairs:
            self.assertIn((decl_q, def_q), decl_defs)
            row = decl_defs[(decl_q, def_q)]
            self.assertEqual(row["status"], "candidate")
            self.assertEqual(row["reason"], "out-of-line definition via using-directive")
            self.assertEqual(row["target_key"], decl_q)

        # 3. Call binding inside Core::run() matches in-namespace style identically
        def _calls(conn):
            return {
                r["expression_text"]: (
                    r["status"],
                    r["rule_id"],
                    r["target_key"],
                    r["tgt_path"],
                    r["tgt_role"],
                )
                for r in conn.execute(
                    """
                    SELECT s.expression_text, r.status, r.rule_id, r.target_key,
                           t.path AS tgt_path, o.role AS tgt_role
                    FROM sites s
                    JOIN relationships r ON r.source_site_id = s.site_id
                    LEFT JOIN symbols t ON t.symbol_id = r.target_symbol_id
                    LEFT JOIN occurrences o ON o.symbol_id = t.symbol_id
                    WHERE s.path = 'src/CryptoNoteCore/Core.cpp' AND s.site_kind = 'call'
                    """
                )
            }

        calls_using = _calls(conn_using)
        calls_ns = _calls(conn_ns)
        self.assertEqual(calls_using, calls_ns)
        self.assertEqual(calls_using["addBlock(1)"][0], "resolved")
        self.assertEqual(calls_using["addBlock(1)"][1], "bind.scope")
        self.assertEqual(calls_using["addBlock(1)"][2], "CryptoNote::Core::addBlock")
        self.assertEqual(calls_using["declOnly()"][0], "resolved")
        self.assertEqual(calls_using["declOnly()"][2], "CryptoNote::Core::declOnly")
        self.assertEqual(calls_using["declOnly()"][3], "src/CryptoNoteCore/Core.h")

        # 4. Override edge on Core.h reaches Core.cpp definition via cpp_decl_def in awareness(depth=2)
        aw = awareness_report(cfg_using, query="CryptoNote::ICore::addBlock", depth=2)
        edge_kinds = {(e["kind"], e["status"]) for e in aw["relationships"]}
        self.assertIn(("cpp_override", "resolved"), edge_kinds)
        self.assertIn(("cpp_decl_def", "candidate"), edge_kinds)
        self.assertTrue(
            any(
                e["kind"] == "cpp_decl_def" and e["target"]["symbol_id"] == add_def["symbol_id"]
                for e in aw["relationships"]
            )
        )

    def test_ambiguous_using_directives_for_out_of_line_owner(self) -> None:
        files = {
            "src/Both.h": """
#pragma once
namespace A {
class Core {
public:
  void run();
};
}
namespace B {
class Core {
public:
  void run();
};
}
""",
            "src/Core.cpp": """
#include "Both.h"
using namespace A;
using namespace B;

void Core::run() {}
""",
        }
        _cfg, conn = self._index(files)

        def_row = conn.execute(
            "SELECT * FROM symbols WHERE path = 'src/Core.cpp' AND name = 'run'"
        ).fetchone()
        self.assertIsNotNone(def_row)
        self.assertIsNone(_stored_canonical_owner(def_row["scope_json"]))
        self.assertIsNone(_stored_canonical_qualified(def_row["scope_json"]))

        rels = conn.execute(
            """
            SELECT r.status, s1.qualified_name AS src_q, s2.qualified_name AS tgt_q
            FROM relationships r
            JOIN symbols s1 ON s1.symbol_id = r.source_symbol_id
            JOIN symbols s2 ON s2.symbol_id = r.target_symbol_id
            WHERE r.kind = 'cpp_decl_def'
            """
        ).fetchall()
        self.assertEqual(len(rels), 2)
        self.assertTrue(all(r["status"] == "ambiguous" for r in rels))
        self.assertEqual(
            {r["src_q"] for r in rels},
            {"A::Core::run", "B::Core::run"},
        )

    def test_out_of_line_without_using_or_namespace_stays_unpaired(self) -> None:
        files = {
            "src/Core.h": """
#pragma once
namespace CryptoNote {
class Core {
public:
  bool addBlock(int h);
};
}
""",
            "src/Core.cpp": """
#include "Core.h"

bool Core::addBlock(int h) { return h > 0; }
""",
        }
        _cfg, conn = self._index(files)

        def_row = conn.execute(
            "SELECT * FROM symbols WHERE path = 'src/Core.cpp' AND name = 'addBlock'"
        ).fetchone()
        self.assertIsNotNone(def_row)
        self.assertIsNone(_stored_canonical_owner(def_row["scope_json"]))
        self.assertIsNone(_stored_canonical_qualified(def_row["scope_json"]))

        rels = conn.execute(
            "SELECT * FROM relationships WHERE kind = 'cpp_decl_def'"
        ).fetchall()
        self.assertEqual(rels, [])

    def test_override_chain_with_out_of_line_defs_in_separate_cpp(self) -> None:
        files = {
            "src/Chain.h": """
#pragma once
namespace CryptoNote {
class ICore {
public:
  virtual void tick() = 0;
};
class Mid : public ICore {
public:
  void tick() override;
};
class Leaf : public Mid {
public:
  void tick() override;
};
}
""",
            "src/Chain.cpp": """
#include "Chain.h"
using namespace CryptoNote;

void Mid::tick() {}
void Leaf::tick() {}
""",
        }
        _cfg, conn = self._index(files)

        overrides = {
            (r["src_q"], r["src_path"], r["tgt_q"], r["status"])
            for r in conn.execute(
                """
                SELECT s1.qualified_name AS src_q, s1.path AS src_path,
                       s2.qualified_name AS tgt_q, r.status
                FROM relationships r
                JOIN symbols s1 ON s1.symbol_id = r.source_symbol_id
                JOIN symbols s2 ON s2.symbol_id = r.target_symbol_id
                WHERE r.kind = 'cpp_override'
                """
            )
        }
        self.assertEqual(
            overrides,
            {
                ("CryptoNote::Mid::tick", "src/Chain.h", "CryptoNote::ICore::tick", "resolved"),
                ("CryptoNote::Leaf::tick", "src/Chain.h", "CryptoNote::Mid::tick", "resolved"),
            },
        )

        decl_defs = {
            (r["src_q"], r["tgt_path"], r["status"], r["reason"])
            for r in conn.execute(
                """
                SELECT s1.qualified_name AS src_q, s2.path AS tgt_path, r.status, r.reason
                FROM relationships r
                JOIN symbols s1 ON s1.symbol_id = r.source_symbol_id
                JOIN symbols s2 ON s2.symbol_id = r.target_symbol_id
                WHERE r.kind = 'cpp_decl_def'
                """
            )
        }
        self.assertEqual(
            decl_defs,
            {
                ("CryptoNote::Mid::tick", "src/Chain.cpp", "candidate", "out-of-line definition via using-directive"),
                ("CryptoNote::Leaf::tick", "src/Chain.cpp", "candidate", "out-of-line definition via using-directive"),
            },
        )


if __name__ == "__main__":
    unittest.main()
