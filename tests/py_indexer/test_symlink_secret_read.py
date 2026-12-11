#!/usr/bin/env python3
"""Symlink targets must be excluded before a read or an index stores them.

A caller path that is allowed on its own name can be a symlink to a secret,
gitignored credential, or other excluded file. Exclusion has to apply to the
repository-relative path of the file that is actually opened, and the open has
to use that same file. These tests fail while a later lookup of the caller path
can still return the other target.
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
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PKG_PARENT = ROOT / "tools" / "py-indexer" / "src"
sys.path.insert(0, str(PKG_PARENT))

from py_indexer.cli import main  # noqa: E402
from py_indexer.config import ConfigError, load_config  # noqa: E402
from py_indexer.exclude import (  # noqa: E402
    git_non_ignored_files,
    iter_candidate_files,
    load_exclude_rules,
    path_is_excluded,
)
from py_indexer.index_cmd import index_repository  # noqa: E402
from py_indexer.read_cmd import read_code  # noqa: E402
import py_indexer.read_cmd as read_cmd  # noqa: E402
from py_indexer.search_cmd import search  # noqa: E402

ENV_MARKER = "Markerenvfilebody"
NPMRC_MARKER = "Markernpmrcfilebody"
PEM_MARKER = "Markerpemfilebody"
SECRETS_MARKER = "Markersecretsjsonbody"
PRIVATE_MARKER = "Markerprivatefilebody"
GLOBBED_MARKER = "Markerexcludeglobbody"
VENDOR_MARKER = "Markervendorfilebody"
PUBLIC_MARKER = "Markerpublicfilebody"
EXAMPLE_MARKER = "Markerexamplefilebody"

# Caller path -> marker that must not come back. The caller path itself is not
# an excluded name; the symlink target is.
LEAK_CASES = (
    ("src/settings.ts", ENV_MARKER),
    ("src/registry.ts", NPMRC_MARKER),
    ("src/key-material.ts", PEM_MARKER),
    ("src/config.ts", SECRETS_MARKER),
    ("src/alias.ts", PRIVATE_MARKER),
    ("src/generated.ts", GLOBBED_MARKER),
    ("src/vendor.ts", VENDOR_MARKER),
    ("src/chain.ts", ENV_MARKER),
    ("src/.env.example", ENV_MARKER),
)

SECRET_MARKERS = (
    ENV_MARKER,
    NPMRC_MARKER,
    PEM_MARKER,
    SECRETS_MARKER,
    PRIVATE_MARKER,
    GLOBBED_MARKER,
    VENDOR_MARKER,
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _link(path: Path, target: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        path.unlink()
    path.symlink_to(os.path.relpath(target, start=path.parent))


def _retarget(link: Path, target: Path) -> None:
    link.unlink()
    link.symlink_to(os.path.relpath(target, start=link.parent))


def _snapshot(root: Path, ignore: frozenset[str] = frozenset()) -> list[tuple]:
    rows: list[tuple] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        for name in dirnames + filenames:
            path = current / name
            rel = path.relative_to(root).as_posix()
            if rel in ignore:
                continue
            if path.is_symlink():
                rows.append((rel, "symlink", os.readlink(path)))
            elif path.is_file():
                rows.append((rel, "file", path.read_bytes()))
    return sorted(rows)


def _index_blob(db: Path) -> bytes:
    blob = b""
    for path in sorted(db.parent.glob(db.name + "*")):
        if path.is_file():
            blob += path.read_bytes()
    return blob


def _same_path(left: Path, right: Path) -> bool:
    return left.absolute() == right.absolute()


class SymlinkSecretReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.cache = self.tmp / "cache"
        self.cache.mkdir()
        os.environ["XDG_CACHE_HOME"] = str(self.cache)
        self.target = self.tmp / "app"
        self.target.mkdir()
        self.tool = self.target / ".repo-kit" / "tools" / "py-indexer"
        self.tool.mkdir(parents=True)
        self._git_init(self.target)
        self._populate(self.target)
        self.cfg_path = self.tool / "repos.json"
        self.cfg_path.write_text(json.dumps(self._config()), encoding="utf-8")
        self.cfg = load_config(self.cfg_path, project_root=self.target)
        self.rules = load_exclude_rules(
            config_dir=self.cfg.config_dir,
            repo_root=self.target,
            config_exclude=self.cfg.get("app").exclude,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _git_init(self, root: Path) -> None:
        _git(root, "init", "-q")
        _git(root, "config", "user.email", "t@example.com")
        _git(root, "config", "user.name", "t")
        _git(root, "config", "core.symlinks", "true")

    def _config(self) -> dict:
        return {
            "schema_version": 1,
            "active_repo": "app",
            "defaults": {
                "max_results": 20,
                "max_snippet_chars": 2000,
                "max_total_chars": 20000,
                "chunk_lines": 40,
                "chunk_overlap_lines": 5,
                "max_file_bytes": 100000,
            },
            "repositories": [
                {
                    "id": "app",
                    "root": ".",
                    "role": "working",
                    "related": [],
                    "include": [],
                    "exclude": ["*.secret.ts"],
                }
            ],
        }

    def _populate(self, root: Path) -> None:
        _write(
            root / ".gitignore",
            ".env\n.npmrc\n*.pem\nsecrets.json\nnode_modules/\n",
        )
        _write(root / ".py-indexer-ignore", "src/private.ts\n")
        _write(root / "src" / "main.ts", f"export const {PUBLIC_MARKER} = 1;\n")
        _write(root / ".env.example", f"{EXAMPLE_MARKER}\n")
        _write(root / ".env", f"{ENV_MARKER}\n")
        _write(root / ".npmrc", f"{NPMRC_MARKER}\n")
        _write(root / "server.pem", f"{PEM_MARKER}\n")
        _write(root / "secrets.json", f"{SECRETS_MARKER}\n")
        _write(root / "src" / "private.ts", f"export const {PRIVATE_MARKER} = 1;\n")
        _write(root / "src" / "hidden.secret.ts", f"export const {GLOBBED_MARKER} = 1;\n")
        _write(root / "node_modules" / "pkg" / "index.js", f"export const {VENDOR_MARKER} = 1;\n")
        _link(root / "src" / "settings.ts", root / ".env")
        _link(root / "src" / "registry.ts", root / ".npmrc")
        _link(root / "src" / "key-material.ts", root / "server.pem")
        _link(root / "src" / "config.ts", root / "secrets.json")
        _link(root / "src" / "alias.ts", root / "src" / "private.ts")
        _link(root / "src" / "generated.ts", root / "src" / "hidden.secret.ts")
        _link(root / "src" / "vendor.ts", root / "node_modules" / "pkg" / "index.js")
        _link(root / "src" / "chain-mid.ts", root / ".env")
        _link(root / "src" / "chain.ts", root / "src" / "chain-mid.ts")
        _link(root / "src" / ".env.example", root / ".env")
        _link(root / "src" / "alias-public.ts", root / "src" / "main.ts")
        outside = self.tmp / "outside-marker.txt"
        _write(outside, "Markeroutsidefilebody\n")
        _link(root / "src" / "escape.ts", outside)
        _git(root, "add", "--", ".gitignore", ".py-indexer-ignore", "src", ".env.example")
        _git(root, "commit", "-q", "-m", "seed checkout")

    def _read(self, path: str):
        return read_code(self.cfg, repo_id="app", path=path, start_line=1, end_line=20)

    def test_caller_names_are_allowed_and_targets_are_not(self) -> None:
        for rel, _marker in LEAK_CASES:
            self.assertFalse(
                path_is_excluded(rel, exclude_rules=self.rules, is_dir=False),
                rel,
            )
        for rel in (".env", ".npmrc", "server.pem", "secrets.json", "src/private.ts"):
            self.assertTrue(path_is_excluded(rel, exclude_rules=self.rules, is_dir=False), rel)
        self.assertTrue(
            path_is_excluded("src/hidden.secret.ts", exclude_rules=self.rules, is_dir=False)
        )
        self.assertTrue(
            path_is_excluded(
                "node_modules/pkg/index.js", exclude_rules=self.rules, is_dir=False
            )
        )
        listed = git_non_ignored_files(self.target)
        self.assertIsNotNone(listed)
        assert listed is not None
        self.assertIn("src/settings.ts", listed)
        self.assertNotIn(".env", listed)
        self.assertNotIn(".npmrc", listed)

    def test_direct_secret_and_public_reads(self) -> None:
        with self.assertRaises(ConfigError):
            self._read(".env")
        with self.assertRaises(ConfigError):
            self._read(".npmrc")
        public = self._read("src/main.ts")
        self.assertIn(PUBLIC_MARKER, public.text)
        example = self._read(".env.example")
        self.assertIn(EXAMPLE_MARKER, example.text)
        self.assertNotIn(ENV_MARKER, example.text)
        via_public_link = self._read("src/alias-public.ts")
        self.assertIn(PUBLIC_MARKER, via_public_link.text)
        self.assertNotIn(ENV_MARKER, via_public_link.text)

    def test_symlink_outside_checkout_is_refused(self) -> None:
        before = _snapshot(self.target)
        outside = self.tmp / "outside-marker.txt"
        outside_before = outside.read_bytes()
        with self.assertRaises((ConfigError, ValueError)):
            self._read("src/escape.ts")
        self.assertEqual(_snapshot(self.target), before)
        self.assertEqual(outside.read_bytes(), outside_before)

    def test_read_code_refuses_symlink_to_excluded_target(self) -> None:
        for rel, marker in LEAK_CASES:
            with self.subTest(path=rel):
                before = _snapshot(self.target)
                try:
                    result = self._read(rel)
                except ConfigError as exc:
                    self.assertNotIn(marker, str(exc))
                    self.assertEqual(_snapshot(self.target), before)
                else:
                    self.assertNotIn(marker, result.text)
                    self.assertEqual(_snapshot(self.target), before)
                    self.fail("read_code returned a symlink whose target is excluded")

    def test_cli_read_refuses_symlink_to_env(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(PKG_PARENT)
        env["XDG_CACHE_HOME"] = str(self.cache)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "py_indexer",
                "--config",
                str(self.cfg_path),
                "--project-root",
                str(self.target),
                "read",
                "--repo",
                "app",
                "--path",
                "src/settings.ts",
                "--start",
                "1",
                "--end",
                "20",
                "--json",
            ],
            cwd=self.target,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertNotIn(ENV_MARKER, proc.stdout)
        self.assertNotIn(ENV_MARKER, proc.stderr)
        self.assertNotEqual(proc.returncode, 0)

    def test_cli_main_refuses_symlink_to_npmrc(self) -> None:
        from io import StringIO
        from contextlib import redirect_stderr, redirect_stdout

        out = StringIO()
        err = StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [
                    "--config",
                    str(self.cfg_path),
                    "--project-root",
                    str(self.target),
                    "read",
                    "--repo",
                    "app",
                    "--path",
                    "src/registry.ts",
                    "--start",
                    "1",
                    "--end",
                    "20",
                    "--json",
                ]
            )
        self.assertNotIn(NPMRC_MARKER, out.getvalue())
        self.assertNotIn(NPMRC_MARKER, err.getvalue())
        self.assertNotEqual(code, 0)

    def test_retarget_after_allow_is_not_returned(self) -> None:
        """Swap the link after an allow decision and before the bytes are read."""
        link = self.target / "src" / "alias-public.ts"
        secret = self.target / ".env"
        state = {"done": False}
        real = read_cmd.path_is_excluded

        def wrapped(*args, **kwargs):
            result = real(*args, **kwargs)
            if result is False and not state["done"]:
                state["done"] = True
                _retarget(link, secret)
            return result

        before = _snapshot(self.target, ignore=frozenset({"src/alias-public.ts"}))
        with mock.patch.object(read_cmd, "path_is_excluded", wrapped):
            try:
                result = self._read("src/alias-public.ts")
            except ConfigError as exc:
                self.assertNotIn(ENV_MARKER, str(exc))
            else:
                self.assertNotIn(ENV_MARKER, result.text)
                self.assertIn(PUBLIC_MARKER, result.text)
        self.assertTrue(state["done"])
        self.assertEqual(
            _snapshot(self.target, ignore=frozenset({"src/alias-public.ts"})),
            before,
        )

    def test_second_lookup_after_resolve_is_not_returned(self) -> None:
        """A second resolution of the caller path must not observe a new target."""
        link = self.target / "src" / "alias-public.ts"
        secret = self.target / ".env"
        state = {"done": False}
        real_resolve = Path.resolve

        def wrapped(self_path, *args, **kwargs):
            result = real_resolve(self_path, *args, **kwargs)
            if _same_path(self_path, link) and not state["done"]:
                state["done"] = True
                _retarget(link, secret)
            return result

        with mock.patch.object(Path, "resolve", wrapped):
            try:
                result = self._read("src/alias-public.ts")
            except ConfigError as exc:
                self.assertNotIn(ENV_MARKER, str(exc))
            else:
                self.assertNotIn(ENV_MARKER, result.text)
                self.assertIn(PUBLIC_MARKER, result.text)
        self.assertTrue(state["done"])

    def test_index_does_not_store_excluded_symlink_targets(self) -> None:
        listed = git_non_ignored_files(self.target)
        self.assertIsNotNone(listed)
        yielded = list(
            iter_candidate_files(
                self.target,
                include=[],
                exclude=["*.secret.ts"],
                max_file_bytes=100000,
                config_dir=self.tool,
            )
        )
        for rel, path in yielded:
            self.assertFalse(
                path_is_excluded(rel, exclude_rules=self.rules, is_dir=False),
                rel,
            )
            text = path.read_text(encoding="utf-8", errors="replace")
            for marker in SECRET_MARKERS:
                self.assertNotIn(marker, text, rel)
        index_repository(self.cfg, "app")
        blob = _index_blob(self.cfg.db_path("app"))
        self.assertIn(PUBLIC_MARKER.encode(), blob)
        for marker in SECRET_MARKERS:
            self.assertNotIn(marker.encode(), blob)
            found = search(self.cfg, marker, repo_ids=["app"])
            self.assertEqual(found.hits, [], marker)

    def test_index_does_not_reread_symlink_after_resolve(self) -> None:
        root = self.tmp / "reread"
        root.mkdir()
        tool = root / ".repo-kit" / "tools" / "py-indexer"
        tool.mkdir(parents=True)
        self._git_init(root)
        _write(root / ".gitignore", ".env\n")
        _write(root / "src" / "main.ts", f"export const {PUBLIC_MARKER} = 1;\n")
        _write(root / ".env", f"{ENV_MARKER}\n")
        link = root / "src" / "alias.ts"
        _link(link, root / "src" / "main.ts")
        _git(root, "add", "--", ".gitignore", "src")
        _git(root, "commit", "-q", "-m", "seed reread checkout")
        cfg_path = tool / "repos.json"
        cfg_body = self._config()
        cfg_body["repositories"][0]["exclude"] = []
        cfg_path.write_text(json.dumps(cfg_body), encoding="utf-8")
        cfg = load_config(cfg_path, project_root=root)
        state = {"done": False}
        real_resolve = Path.resolve

        def wrapped(self_path, *args, **kwargs):
            result = real_resolve(self_path, *args, **kwargs)
            if _same_path(self_path, link) and not state["done"]:
                state["done"] = True
                _retarget(link, root / ".env")
            return result

        with mock.patch.object(Path, "resolve", wrapped):
            index_repository(cfg, "app")
        self.assertTrue(state["done"])
        blob = _index_blob(cfg.db_path("app"))
        self.assertIn(PUBLIC_MARKER.encode(), blob)
        self.assertNotIn(ENV_MARKER.encode(), blob)
        found = search(cfg, ENV_MARKER, repo_ids=["app"])
        self.assertEqual(found.hits, [])


if __name__ == "__main__":
    unittest.main()
