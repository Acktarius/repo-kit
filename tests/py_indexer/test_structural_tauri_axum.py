#!/usr/bin/env python3
"""Stage 3 structural tests: Tauri IPC links, axum routes, and Rust HTTP clients."""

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
from py_indexer.extract import extract_file  # noqa: E402
from py_indexer.index_cmd import index_repository  # noqa: E402
from py_indexer.store import open_index  # noqa: E402
from py_indexer.structural import RULES_VERSION, structural_ready  # noqa: E402


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def _line(path: Path, needle: str) -> int:
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if needle in line:
            return number
    raise AssertionError(f"needle not found in {path}: {needle!r}")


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


def _stored(cfg, repo: str, checkout: Path) -> tuple[list[dict], list[dict], list[dict]]:
    conn = open_index(
        cfg.db_path(repo),
        repo,
        checkout=checkout,
        fingerprint=cfg.content_fingerprint(repo),
    )
    try:
        sites = [dict(row) for row in conn.execute("SELECT * FROM sites")]
        symbols = [dict(row) for row in conn.execute("SELECT * FROM symbols")]
        rels = [dict(row) for row in conn.execute("SELECT * FROM relationships")]
    finally:
        conn.close()
    return sites, symbols, rels


@unittest.skipUnless(structural_ready(), "pinned tree-sitter parsers are not installed")
class TauriIpcTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        self.repo = self.tmp / "tauri_app"
        self.repo.mkdir()
        _git_init(self.repo)

        _write(
            self.repo / "src-tauri" / "Cargo.toml",
            '[package]\nname = "tauri_app"\nversion = "0.1.0"\nedition = "2021"\n',
        )
        _write(
            self.repo / "src-tauri" / "src" / "lib.rs",
            """
pub mod cmds;
pub mod extra;
pub mod no_tauri;

use tauri::command;

fn helper_log() {}

#[tauri::command(rename_all = "snake_case")]
pub async fn greet(name: String) -> String {
    helper_log();
    name
}

#[command]
pub fn ping() -> &'static str {
    "pong"
}

#[tauri::command]
pub fn orphan_cmd() {}

pub fn not_a_command() {}

pub struct Service;

impl Service {
    #[tauri::command]
    pub fn assoc_cmd() {}
}

pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            greet,
            cmds::save,
            crate::extra::v1_cmd,
            ping,
            Service::assoc_cmd,
            not_a_command,
            missing::ghost,
        ]);
}
""".lstrip(),
        )
        _write(
            self.repo / "src-tauri" / "src" / "cmds.rs",
            """
#[tauri::command(async)]
pub async fn save(data: String) -> Result<(), String> {
    let _ = data;
    Ok(())
}
""".lstrip(),
        )
        _write(
            self.repo / "src-tauri" / "src" / "extra.rs",
            """
#[tauri::command]
pub fn v1_cmd() {}
""".lstrip(),
        )
        _write(
            self.repo / "src-tauri" / "src" / "no_tauri.rs",
            """
// No `use tauri::command;` in this file -> #[command] must be ignored.
#[command]
pub fn fake_cmd() {}
""".lstrip(),
        )

        # TS frontend in the same checkout
        _write(
            self.repo / "src" / "app.ts",
            """
import { invoke } from "@tauri-apps/api/core";

const GREET_CMD = "greet";

export async function callGreet(name: string) {
  return invoke(GREET_CMD, { name });
}

export async function callSave(data: string) {
  return invoke<string>("save", { data });
}

export async function callOrphan() {
  return invoke("orphan_cmd");
}

export async function callDynamic(name: string) {
  return invoke(name);
}

export async function callPlugin() {
  return invoke("plugin:fs|read", { path: "/tmp/a" });
}

export async function callAssoc() {
  return invoke("assoc_cmd");
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "v1_client.ts",
            """
import { invoke } from "@tauri-apps/api/tauri";
import { tauri } from "@tauri-apps/api";

export function callV1Direct() {
  return invoke("v1_cmd");
}

export function callV1Namespace() {
  return tauri.invoke("ping");
}

export function callGlobal() {
  return window.__TAURI__.core.invoke("greet");
}
""".lstrip(),
        )
        _write(
            self.repo / "src" / "local_invoke.ts",
            """
function invoke(name: string) {
  return name;
}

export function runLocal() {
  return invoke("greet");
}
""".lstrip(),
        )

        self.cfg = _config(
            self.repo,
            [
                {
                    "id": "app",
                    "root": ".",
                    "role": "working",
                    "related": [],
                    "include": [],
                    "exclude": [],
                }
            ],
        )
        index_repository(self.cfg, "app")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rules_version_is_7(self) -> None:
        self.assertGreaterEqual(RULES_VERSION, 7)

    def test_handlers_and_registrations_in_sites(self) -> None:
        sites, symbols, _rels = _stored(self.cfg, "app", self.repo)
        by_id = {sym["symbol_id"]: sym for sym in symbols}

        handlers = {site["rpc_command"]: site for site in sites if site["site_kind"] == "ipc_handler"}
        self.assertEqual(set(handlers), {"greet", "ping", "orphan_cmd", "assoc_cmd", "save", "v1_cmd"})
        self.assertNotIn("fake_cmd", handlers)

        for registered_name in ("greet", "ping", "assoc_cmd", "save", "v1_cmd"):
            payload = json.loads(handlers[registered_name]["payload_json"])
            self.assertEqual(payload["registration"], "registered", registered_name)
            self.assertEqual(
                handlers[registered_name]["handler_symbol_id"],
                handlers[registered_name]["enclosing_symbol_id"],
            )
            self.assertEqual(by_id[handlers[registered_name]["handler_symbol_id"]]["name"], registered_name)

        orphan_payload = json.loads(handlers["orphan_cmd"]["payload_json"])
        self.assertEqual(orphan_payload["registration"], "unregistered")

        # Registered names that resolve to no #[tauri::command] fn stay unresolved with no error.
        reg_sites = {site["expression_text"]: site for site in sites if site["site_kind"] == "ipc_register"}
        self.assertEqual(reg_sites["not_a_command"]["resolution"], "unresolved")
        self.assertIsNone(reg_sites["not_a_command"]["handler_symbol_id"])
        self.assertEqual(reg_sites["missing::ghost"]["resolution"], "unresolved")
        self.assertIsNone(reg_sites["missing::ghost"]["handler_symbol_id"])
        self.assertEqual(reg_sites["greet"]["resolution"], "resolved")
        self.assertEqual(reg_sites["cmds::save"]["resolution"], "resolved")
        self.assertEqual(reg_sites["crate::extra::v1_cmd"]["resolution"], "resolved")

    def test_tauri_ipc_candidate_links_and_awareness_traversal(self) -> None:
        _sites, symbols, _rels = _stored(self.cfg, "app", self.repo)
        by_path_name = {(sym["path"], sym["name"]): sym for sym in symbols}
        greet_sym = by_path_name[("src-tauri/src/lib.rs", "greet")]
        save_sym = by_path_name[("src-tauri/src/cmds.rs", "save")]
        assoc_sym = by_path_name[("src-tauri/src/lib.rs", "assoc_cmd")]

        # Const-resolved greet: direct context has 1 tauri_ipc edge; depth-2 awareness also
        # follows into helper_log (capped at candidate path_status) and finds sibling caller callGlobal.
        greet_line = _line(self.repo / "src" / "app.ts", "function callGreet")
        ctx_greet = context_report(self.cfg, repo="app", path="src/app.ts", line=greet_line)
        ctx_ipc = [e for e in ctx_greet["relationships"] if e["kind"] == "tauri_ipc"]
        self.assertEqual(len(ctx_ipc), 1)
        self.assertEqual(ctx_ipc[0]["status"], "candidate")
        self.assertEqual(ctx_ipc[0]["path_status"], "candidate")
        self.assertEqual(ctx_ipc[0]["target_symbol_id"], greet_sym["symbol_id"])

        rep_greet = awareness_report(
            self.cfg,
            repo="app",
            path="src/app.ts",
            line=greet_line,
            depth=2,
            limit=40,
        )
        ipc_from_greet = [
            e for e in rep_greet["relationships"]
            if e["kind"] == "tauri_ipc" and e["source"]["path"] == "src/app.ts"
        ]
        self.assertEqual(len(ipc_from_greet), 1)
        self.assertEqual(ipc_from_greet[0]["status"], "candidate")
        self.assertEqual(ipc_from_greet[0]["path_status"], "candidate")
        self.assertEqual(ipc_from_greet[0]["target_symbol_id"], greet_sym["symbol_id"])
        # Traversal from greet -> helper_log keeps path_status candidate.
        helper_edges = [
            e for e in rep_greet["relationships"]
            if e["kind"] == "call" and e["target"].get("name") == "helper_log"
        ]
        self.assertEqual(len(helper_edges), 1)
        self.assertEqual(helper_edges[0]["path_status"], "candidate")

        # Generic invoke<string>("save", { data }) -> cmds::save.
        rep_save = context_report(
            self.cfg,
            repo="app",
            path="src/app.ts",
            line=_line(self.repo / "src" / "app.ts", "function callSave"),
        )
        ipc_save = [e for e in rep_save["relationships"] if e["kind"] == "tauri_ipc"]
        self.assertEqual(len(ipc_save), 1)
        self.assertEqual(ipc_save[0]["status"], "candidate")
        self.assertEqual(ipc_save[0]["target_symbol_id"], save_sym["symbol_id"])
        self.assertEqual(ipc_save[0]["target"]["path"], "src-tauri/src/cmds.rs")

        # Associated fn #[tauri::command] also links cleanly.
        rep_assoc = context_report(
            self.cfg,
            repo="app",
            path="src/app.ts",
            line=_line(self.repo / "src" / "app.ts", "function callAssoc"),
        )
        ipc_assoc = [e for e in rep_assoc["relationships"] if e["kind"] == "tauri_ipc"]
        self.assertEqual(len(ipc_assoc), 1)
        self.assertEqual(ipc_assoc[0]["status"], "candidate")
        self.assertEqual(ipc_assoc[0]["target_symbol_id"], assoc_sym["symbol_id"])

    def test_unregistered_dynamic_plugin_and_local_invoke(self) -> None:
        sites, _symbols, _rels = _stored(self.cfg, "app", self.repo)

        # Unregistered command -> ambiguous with exact reason.
        rep_orphan = context_report(
            self.cfg,
            repo="app",
            path="src/app.ts",
            line=_line(self.repo / "src" / "app.ts", "function callOrphan"),
        )
        ipc_orphan = [e for e in rep_orphan["relationships"] if e["kind"] == "tauri_ipc"]
        self.assertEqual(len(ipc_orphan), 1)
        self.assertEqual(ipc_orphan[0]["status"], "ambiguous")
        self.assertEqual(ipc_orphan[0]["reason"], "handler not registered in generate_handler!")
        self.assertEqual(ipc_orphan[0]["expansion"], "stopped_ambiguity")
        self.assertIsNone(ipc_orphan[0]["target_symbol_id"])

        # Dynamic invoke(name) -> ipc_invoke unresolved, no tauri_ipc link.
        rep_dyn = context_report(
            self.cfg,
            repo="app",
            path="src/app.ts",
            line=_line(self.repo / "src" / "app.ts", "function callDynamic"),
        )
        self.assertEqual([e for e in rep_dyn["relationships"] if e["kind"] == "tauri_ipc"], [])
        dyn_sites = [
            s for s in sites
            if s["site_kind"] == "ipc_invoke" and s["expression_text"] == "invoke(name)"
        ]
        self.assertEqual(len(dyn_sites), 1)
        self.assertEqual(dyn_sites[0]["resolution"], "unresolved")
        self.assertIsNone(dyn_sites[0]["rpc_command"])

        # "plugin:fs|read" -> payload plugin="fs", no tauri_ipc link.
        rep_plugin = context_report(
            self.cfg,
            repo="app",
            path="src/app.ts",
            line=_line(self.repo / "src" / "app.ts", "function callPlugin"),
        )
        self.assertEqual([e for e in rep_plugin["relationships"] if e["kind"] == "tauri_ipc"], [])
        plugin_sites = [
            s for s in sites
            if s["site_kind"] == "ipc_invoke" and "plugin:fs|read" in s["expression_text"]
        ]
        self.assertEqual(len(plugin_sites), 1)
        self.assertEqual(json.loads(plugin_sites[0]["payload_json"])["plugin"], "fs")
        self.assertIsNone(plugin_sites[0]["rpc_command"])

        # Local function named invoke (not imported from @tauri-apps) -> no ipc_invoke site.
        local_ipc = [s for s in sites if s["path"] == "src/local_invoke.ts" and s["site_kind"] == "ipc_invoke"]
        self.assertEqual(local_ipc, [])

    def test_v1_imports_and_window_tauri_global_detected(self) -> None:
        _sites, symbols, _rels = _stored(self.cfg, "app", self.repo)
        by_path_name = {(sym["path"], sym["name"]): sym for sym in symbols}

        for fn_name, expected_target in (
            ("callV1Direct", by_path_name[("src-tauri/src/extra.rs", "v1_cmd")]),
            ("callV1Namespace", by_path_name[("src-tauri/src/lib.rs", "ping")]),
            ("callGlobal", by_path_name[("src-tauri/src/lib.rs", "greet")]),
        ):
            rep = context_report(
                self.cfg,
                repo="app",
                path="src/v1_client.ts",
                line=_line(self.repo / "src" / "v1_client.ts", f"function {fn_name}"),
            )
            ipc = [e for e in rep["relationships"] if e["kind"] == "tauri_ipc"]
            self.assertEqual(len(ipc), 1, fn_name)
            self.assertEqual(ipc[0]["status"], "candidate", fn_name)
            self.assertEqual(ipc[0]["target_symbol_id"], expected_target["symbol_id"], fn_name)

    def test_multiple_registered_handlers_are_ambiguous(self) -> None:
        dup_repo = self.tmp / "dup_tauri"
        dup_repo.mkdir()
        _git_init(dup_repo)
        _write(dup_repo / "src-tauri" / "Cargo.toml", '[package]\nname = "dup"\nversion = "0.1.0"\n')
        _write(
            dup_repo / "src-tauri" / "src" / "lib.rs",
            """
mod a;
mod b;

pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![a::dup_cmd, b::dup_cmd]);
}
""".lstrip(),
        )
        _write(dup_repo / "src-tauri" / "src" / "a.rs", "#[tauri::command]\npub fn dup_cmd() {}\n")
        _write(dup_repo / "src-tauri" / "src" / "b.rs", "#[tauri::command]\npub fn dup_cmd() {}\n")
        _write(
            dup_repo / "src" / "ui.ts",
            'import { invoke } from "@tauri-apps/api/core";\nexport function go() { return invoke("dup_cmd"); }\n',
        )
        cfg = _config(
            dup_repo,
            [{"id": "dup", "root": ".", "role": "working", "related": [], "include": [], "exclude": []}],
        )
        index_repository(cfg, "dup")
        rep = context_report(cfg, repo="dup", path="src/ui.ts", line=2)
        ipc = [e for e in rep["relationships"] if e["kind"] == "tauri_ipc"]
        self.assertEqual(len(ipc), 1)
        self.assertEqual(ipc[0]["status"], "ambiguous")
        self.assertEqual(ipc[0]["expansion"], "stopped_ambiguity")
        self.assertIsNone(ipc[0]["target_symbol_id"])
        self.assertEqual(len(ipc[0]["alternatives"]), 2)

    def test_awaited_generic_tauri_invoke_and_const_command(self) -> None:
        async_repo = self.tmp / "async_tauri"
        async_repo.mkdir()
        _git_init(async_repo)
        _write(async_repo / "src-tauri" / "Cargo.toml", '[package]\nname = "app"\nversion = "0.1.0"\n')
        _write(
            async_repo / "src-tauri" / "src" / "lib.rs",
            """
#[tauri::command]
pub fn greet(name: String) -> String {
    name
}

#[tauri::command]
pub fn balance(account: String) -> u64 {
    let _ = account;
    0
}

pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![greet, balance]);
}
""".lstrip(),
        )
        _write(
            async_repo / "src" / "async_calls.ts",
            """
import { invoke } from "@tauri-apps/api/core";

const CMD = "balance";

export async function callGreet() {
  return await invoke<string>("greet", { name: "x" });
}

export async function callBalance() {
  return await invoke<number>(CMD, { account: "main" });
}

export async function callGlobalGeneric() {
  return await window.__TAURI__.core.invoke<string>("greet", { name: "g" });
}
""".lstrip(),
        )
        cfg = _config(
            async_repo,
            [{"id": "app", "root": ".", "role": "working", "related": [], "include": [], "exclude": []}],
        )
        index_repository(cfg, "app")
        sites, symbols, _rels = _stored(cfg, "app", async_repo)
        by_name = {(s["path"], s["name"]): s for s in symbols}
        greet_sym = by_name[("src-tauri/src/lib.rs", "greet")]
        balance_sym = by_name[("src-tauri/src/lib.rs", "balance")]

        ipc_sites = [s for s in sites if s["path"] == "src/async_calls.ts" and s["site_kind"] == "ipc_invoke"]
        self.assertEqual(len(ipc_sites), 3)
        by_expr = {s["expression_text"]: s for s in ipc_sites}

        greet_site = by_expr['await invoke<string>("greet", { name: "x" })']
        self.assertEqual(greet_site["rpc_command"], "greet")
        self.assertEqual(greet_site["resolution"], "candidate")

        bal_site = by_expr['await invoke<number>(CMD, { account: "main" })']
        self.assertEqual(bal_site["rpc_command"], "balance")
        self.assertEqual(bal_site["resolution"], "candidate")

        global_site = by_expr['await window.__TAURI__.core.invoke<string>("greet", { name: "g" })']
        self.assertEqual(global_site["rpc_command"], "greet")
        self.assertEqual(global_site["resolution"], "candidate")

        for fn_name, expected in (
            ("callGreet", greet_sym),
            ("callBalance", balance_sym),
            ("callGlobalGeneric", greet_sym),
        ):
            rep = context_report(
                cfg,
                repo="app",
                path="src/async_calls.ts",
                line=_line(async_repo / "src" / "async_calls.ts", f"function {fn_name}"),
            )
            ipc = [e for e in rep["relationships"] if e["kind"] == "tauri_ipc"]
            self.assertEqual(len(ipc), 1, fn_name)
            self.assertEqual(ipc[0]["status"], "candidate", fn_name)
            self.assertEqual(ipc[0]["target_symbol_id"], expected["symbol_id"], fn_name)


@unittest.skipUnless(structural_ready(), "pinned tree-sitter parsers are not installed")
class AxumAndRustHttpClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        self.backend = self.tmp / "axum_srv"
        self.frontend = self.tmp / "web_client"
        for p in (self.backend, self.frontend):
            p.mkdir()
            _git_init(p)

        _write(
            self.backend / "Cargo.toml",
            '[package]\nname = "axum_srv"\nversion = "0.1.0"\nedition = "2021"\n',
        )
        _write(
            self.backend / "src" / "lib.rs",
            """
pub mod users;
pub mod v8;
pub mod deep;
pub mod client_calls;

use axum::routing::{any, get, on, MethodFilter};
use axum::Router;

pub async fn health() {}
pub async fn create_item() {}
pub async fn list_items() {}
pub async fn handle_any() {}
pub async fn handle_on() {}
pub async fn merged_ping() {}
pub async fn fallback_handler() {}
pub async fn inline_ok() {}
pub async fn unres_child() {}
pub async fn files_v7() {}
pub async fn files_v8() {}

fn merged_routes() -> Router {
    Router::new().route("/ping", get(merged_ping))
}

pub fn app(dyn_prefix: &str, cond: bool) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/items", get(list_items).post(create_item))
        .route("/on-path", axum::routing::on(MethodFilter::PATCH, handle_on))
        .route("/any-path", any(handle_any))
        .route("/closure", get(|id: i32| async move { let _ = id; health().await }))
        .route("/files/*rest", get(files_v7))
        .route("/assets/{*rest}", get(files_v8))
        .nest("/inline", Router::new().route("/ok", axum::routing::get(inline_ok)))
        .nest("/api", users::routes())
        .nest("/v8", v8::routes())
        .nest(dyn_prefix, Router::new().route("/unres-inline", get(unres_child)))
        .nest("/cond", if cond { Router::new().route("/unres-cond", get(unres_child)) } else { Router::new() })
        .nest("/ext", external_crate::unknown_router())
        .merge(merged_routes())
        .nest_service("/static", serve_dir())
        .fallback(fallback_handler)
}

pub fn deep_app() -> Router {
    Router::new().nest("/l1", deep::l1())
}
""".lstrip(),
        )
        _write(
            self.backend / "src" / "users.rs",
            """
use axum::routing::{self, get};
use axum::Router;

pub async fn list_users() {}
pub async fn get_user() {}
pub async fn update_user() {}

pub fn routes() -> Router {
    Router::new()
        .route("/users", get(list_users))
        .route("/users/:id", get(get_user).post(update_user))
        .route("/users-alt", routing::post(update_user))
}
""".lstrip(),
        )
        _write(
            self.backend / "src" / "v8.rs",
            """
use axum::routing::get;
use axum::Router;

pub async fn get_user_v8() {}

pub fn routes() -> Router {
    let r = Router::new().route("/users/{id}", get(get_user_v8));
    r
}
""".lstrip(),
        )
        _write(
            self.backend / "src" / "deep.rs",
            """
use axum::routing::get;
use axum::Router;

pub async fn h3() {}
pub async fn h4() {}

pub fn l1() -> Router {
    Router::new().nest("/l2", l2())
}

pub fn l2() -> Router {
    Router::new()
        .nest("/l3", l3())
}

pub fn l3() -> Router {
    Router::new()
        .route("/ok3", get(h3))
        .nest("/l4", l4())
}

pub fn l4() -> Router {
    Router::new().route("/too-deep", get(h4))
}
""".lstrip(),
        )
        _write(
            self.backend / "src" / "client_calls.rs",
            """
const STATUS_URL: &str = "http://127.0.0.1:8080/health";

pub async fn fetch_things(client: &reqwest::Client) {
    let _ = reqwest::get("http://127.0.0.1:8080/items");
    let _ = client.get(STATUS_URL).send();
    let _ = Client::new().post("https://example.com/api/users");
    // Must not be treated as HTTP client:
    let _ = axum::routing::get(not_a_url);
}
""".lstrip(),
        )

        # TS frontend in related repo calling axum routes
        _write(
            self.frontend / "src" / "api.ts",
            """
export function fetchUserV7(id: string) {
  return fetch(`/api/users/${id}`, { method: "GET" });
}

export function fetchUserV7Concat(id: string) {
  return fetch("/api/users/" + id, { method: "POST" });
}

export function fetchUserV8(id: string) {
  return fetch(`/v8/users/${id}`);
}

export function fetchAny() {
  return fetch("/any-path", { method: "DELETE" });
}
""".lstrip(),
        )

        self.cfg = _config(
            self.frontend,
            [
                {
                    "id": "web",
                    "root": ".",
                    "role": "working",
                    "related": ["srv"],
                    "include": [],
                    "exclude": [],
                },
                {
                    "id": "srv",
                    "root": str(self.backend),
                    "role": "reference",
                    "related": [],
                    "include": [],
                    "exclude": [],
                },
            ],
        )
        index_repository(self.cfg, "web")
        index_repository(self.cfg, "srv")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_axum_routes_chains_handlers_and_no_generic_double_record(self) -> None:
        sites, symbols, _rels = _stored(self.cfg, "srv", self.backend)
        by_id = {sym["symbol_id"]: sym for sym in symbols}

        routes = [s for s in sites if s["site_kind"] == "http_route"]
        # Old generic http.rust.route must never be emitted.
        self.assertTrue(all(r["rule_id"] == "http.rust.axum" for r in routes))

        # get().post() chain on "/items" -> two routes with distinct methods and resolved handlers.
        item_routes = [r for r in routes if r["http_path"] == "/items"]
        self.assertEqual(len(item_routes), 2)
        item_by_method = {r["http_method"]: r for r in item_routes}
        self.assertEqual(set(item_by_method), {"GET", "POST"})
        self.assertEqual(by_id[item_by_method["GET"]["handler_symbol_id"]]["name"], "list_items")
        self.assertEqual(by_id[item_by_method["POST"]["handler_symbol_id"]]["name"], "create_item")

        # on(MethodFilter::PATCH, handle_on) and any(handle_any)
        on_routes = [r for r in routes if r["http_path"] == "/on-path"]
        self.assertEqual(len(on_routes), 1)
        self.assertEqual(on_routes[0]["http_method"], "PATCH")
        self.assertEqual(by_id[on_routes[0]["handler_symbol_id"]]["name"], "handle_on")

        any_routes = [r for r in routes if r["http_path"] == "/any-path"]
        self.assertEqual(len(any_routes), 1)
        self.assertEqual(any_routes[0]["http_method"], "*")
        self.assertEqual(by_id[any_routes[0]["handler_symbol_id"]]["name"], "handle_any")

        # Closure handler -> route kept, handler unresolved.
        closure_routes = [r for r in routes if r["http_path"] == "/closure"]
        self.assertEqual(len(closure_routes), 1)
        self.assertEqual(closure_routes[0]["http_method"], "GET")
        self.assertIsNone(closure_routes[0]["handler_symbol_id"])
        self.assertIsNone(closure_routes[0]["handler_key"])
        self.assertEqual(json.loads(closure_routes[0]["payload_json"])["handler_kind"], "closure")

        # Wildcard segments /*rest and /{*rest} normalize to /{}.
        self.assertTrue(any(r["http_path"] == "/files/{}" for r in routes))
        self.assertTrue(any(r["http_path"] == "/assets/{}" for r in routes))

        # nest_service and fallback are ignored.
        self.assertFalse(any(r["http_path"] == "/static" for r in routes))
        self.assertFalse(any(r["handler_key"] == "fallback_handler" for r in routes))

    def test_axum_nesting_merging_depth_and_unresolvable(self) -> None:
        sites, symbols, _rels = _stored(self.cfg, "srv", self.backend)
        by_id = {sym["symbol_id"]: sym for sym in symbols}
        routes = [s for s in sites if s["site_kind"] == "http_route"]

        # Inline nest -> /inline/ok
        inline = [r for r in routes if r["http_path"] == "/inline/ok"]
        self.assertEqual(len(inline), 1)
        self.assertEqual(by_id[inline[0]["handler_symbol_id"]]["name"], "inline_ok")

        # Function-call nest -> /api/users, /api/users/{} (GET + POST), /api/users-alt, /v8/users/{}
        api_users = [r for r in routes if r["http_path"] == "/api/users/{}"]
        self.assertEqual({r["http_method"] for r in api_users}, {"GET", "POST"})
        v8_users = [r for r in routes if r["http_path"] == "/v8/users/{}"]
        self.assertEqual(len(v8_users), 1)
        self.assertEqual(by_id[v8_users[0]["handler_symbol_id"]]["name"], "get_user_v8")

        # .merge(merged_routes()) -> empty prefix -> /ping
        merged = [r for r in routes if r["http_path"] == "/ping"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(by_id[merged[0]["handler_symbol_id"]]["name"], "merged_ping")

        # Unresolvable nests -> child routes keep own path with nest="unknown" and status at most candidate.
        for own_path in ("/unres-inline", "/unres-cond"):
            matched = [r for r in routes if r["http_path"] == own_path]
            self.assertEqual(len(matched), 1, own_path)
            self.assertEqual(json.loads(matched[0]["payload_json"]).get("nest"), "unknown", own_path)
            self.assertEqual(matched[0]["resolution"], "candidate", own_path)

        # Unresolvable external fn nest site itself recorded as unknown.
        ext_nests = [
            s for s in sites
            if s["site_kind"] == "axum_nest" and "unknown_router" in s["expression_text"]
        ]
        self.assertEqual(len(ext_nests), 1)
        self.assertEqual(ext_nests[0]["resolution"], "unresolved")
        self.assertEqual(json.loads(ext_nests[0]["payload_json"]).get("nest"), "unknown")

        # Max depth 3: /l1/l2/l3/ok3 works; depth 4 (/too-deep) stays own path with nest="unknown".
        ok3 = [r for r in routes if r["http_path"] == "/l1/l2/l3/ok3"]
        self.assertEqual(len(ok3), 1)
        too_deep = [r for r in routes if r["http_path"] == "/too-deep"]
        self.assertEqual(len(too_deep), 1)
        self.assertEqual(json.loads(too_deep[0]["payload_json"]).get("nest"), "unknown")
        self.assertEqual(too_deep[0]["resolution"], "candidate")

    def test_ts_fetch_matches_axum_v7_v8_param_and_any_routes(self) -> None:
        _sites, srv_symbols, _rels = _stored(self.cfg, "srv", self.backend)
        by_name = {sym["name"]: sym for sym in srv_symbols}

        # TS template `/api/users/${id}` GET -> axum 0.7 `/:id` get_user
        rep_v7 = context_report(
            self.cfg,
            repo="web",
            path="src/api.ts",
            line=_line(self.frontend / "src" / "api.ts", "function fetchUserV7("),
        )
        http_v7 = [e for e in rep_v7["relationships"] if e["kind"] == "http_request_to_handler"]
        self.assertEqual(len(http_v7), 1)
        self.assertEqual(http_v7[0]["status"], "candidate")
        self.assertEqual(http_v7[0]["target_symbol_id"], by_name["get_user"]["symbol_id"])

        # TS concat `"/api/users/" + id` POST -> axum 0.7 `/:id` update_user
        rep_v7_post = context_report(
            self.cfg,
            repo="web",
            path="src/api.ts",
            line=_line(self.frontend / "src" / "api.ts", "function fetchUserV7Concat"),
        )
        http_v7_post = [e for e in rep_v7_post["relationships"] if e["kind"] == "http_request_to_handler"]
        self.assertEqual(len(http_v7_post), 1)
        self.assertEqual(http_v7_post[0]["status"], "candidate")
        self.assertEqual(http_v7_post[0]["target_symbol_id"], by_name["update_user"]["symbol_id"])

        # TS template `/v8/users/${id}` -> axum 0.8 `/{id}` get_user_v8
        rep_v8 = context_report(
            self.cfg,
            repo="web",
            path="src/api.ts",
            line=_line(self.frontend / "src" / "api.ts", "function fetchUserV8"),
        )
        http_v8 = [e for e in rep_v8["relationships"] if e["kind"] == "http_request_to_handler"]
        self.assertEqual(len(http_v8), 1)
        self.assertEqual(http_v8[0]["status"], "candidate")
        self.assertEqual(http_v8[0]["target_symbol_id"], by_name["get_user_v8"]["symbol_id"])

        # TS DELETE /any-path -> axum any(handle_any) with method "*"
        rep_any = context_report(
            self.cfg,
            repo="web",
            path="src/api.ts",
            line=_line(self.frontend / "src" / "api.ts", "function fetchAny"),
        )
        http_any = [e for e in rep_any["relationships"] if e["kind"] == "http_request_to_handler"]
        self.assertEqual(len(http_any), 1)
        self.assertEqual(http_any[0]["status"], "candidate")
        self.assertEqual(http_any[0]["target_symbol_id"], by_name["handle_any"]["symbol_id"])

    def test_rust_http_clients_and_axum_get_not_client(self) -> None:
        sites, _symbols, _rels = _stored(self.cfg, "srv", self.backend)
        clients = [s for s in sites if s["site_kind"] == "http_client"]
        self.assertTrue(all(c["rule_id"] == "http.rust.client" for c in clients))

        found = {(c["http_method"], c["http_path"]) for c in clients}
        self.assertEqual(
            found,
            {
                ("GET", "/items"),
                ("GET", "/health"),
                ("POST", "/api/users"),
            },
        )
        # axum::routing::get(not_a_url) must NOT produce an http_client site.
        self.assertFalse(any("not_a_url" in c["expression_text"] for c in clients))


if __name__ == "__main__":
    unittest.main()
