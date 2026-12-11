#!/usr/bin/env python3
"""Symlink targets must face the same exclusion checks as their real paths.

A committed symlink whose own name looks indexable can point at a file the
indexer would refuse under the target's name. These tests follow that path
through candidate selection, indexing, search, and read_code. They fail while
the target is selected or read under the symlink name.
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
sys.path.insert(0, str(ROOT / "tools" / "py-indexer" / "src"))

from py_indexer.config import ConfigError, load_config  # noqa: E402
from py_indexer.exclude import iter_candidate_files  # noqa: E402
from py_indexer.index_cmd import index_repository  # noqa: E402
from py_indexer.read_cmd import read_code  # noqa: E402
from py_indexer.search_cmd import search  # noqa: E402
from py_indexer.store import open_index  # noqa: E402

# Obvious placeholder. Not a credential.
MARKER = "SYMLINK_TARGET_MARKER"
PUBLIC_TOKEN = "publicSourceToken"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _marker(kind: str) -> str:
    return f"{MARKER}_{kind}"


def _tree_entries(root: Path) -> list[str]:
    """File and symlink names without following links."""
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(name for name in dirnames if not (current / name).is_symlink())
        for name in sorted(filenames):
            found.append((current / name).relative_to(root).as_posix())
    return found


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")


def _config(repo: Path, cache: Path, *, exclude: list[str]) -> object:
    os.environ["XDG_CACHE_HOME"] = str(cache)
    tool = repo / ".repo-kit" / "tools" / "py-indexer"
    tool.mkdir(parents=True, exist_ok=True)
    cfg_path = tool / "repos.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "active_repo": "working",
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
                        "id": "working",
                        "root": ".",
                        "role": "working",
                        "related": [],
                        "include": [],
                        "exclude": exclude,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return load_config(cfg_path, project_root=repo)


class _ReadlinkSwap:
    """Retarget one symlink after the first readlink of that path.

    ``Path.resolve`` follows links with ``os.readlink`` (posixpath). Swapping
    after that call leaves the path string already returned unchanged, and
    makes a later open of the symlink itself observe the new target.
    """

    def __init__(self, link: Path, new_target: Path) -> None:
        self.link = link
        self.new_target = new_target
        self.fired = False
        self._original = os.readlink

    def __enter__(self) -> "_ReadlinkSwap":
        link = self.link
        new_target = self.new_target
        original = self._original
        swap = self

        def wrapped(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if not swap.fired and os.path.abspath(path) == os.path.abspath(link):
                swap.fired = True
                link.unlink()
                link.symlink_to(new_target)
            return result

        os.readlink = wrapped
        return self

    def __exit__(self, *exc: object) -> None:
        os.readlink = self._original


class SymlinkTargetExclusionTests(unittest.TestCase):
    """Committed symlinks whose targets would not be indexed on their own."""

    exclude = ["src/config-hidden.ts"]

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="py-indexer-symlink-"))
        self.cache = self.tmp / "cache"
        self.cache.mkdir()
        self.repo = self.tmp / "working"
        self.repo.mkdir()
        self._saved_cache = os.environ.get("XDG_CACHE_HOME")
        _init_repo(self.repo)
        self._plant_targets()
        self._plant_links()
        self._commit_links()
        self.cfg = _config(self.repo, self.cache, exclude=self.exclude)

    def tearDown(self) -> None:
        if self._saved_cache is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = self._saved_cache
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _plant_targets(self) -> None:
        _write(self.repo / ".gitignore", ".env\n.npmrc\nhidden-notes.txt\n")
        _write(self.repo / ".py-indexer-ignore", "src/overlay-hidden.ts\n")
        _write(self.repo / ".env", _marker("ENV") + "\n")
        _write(self.repo / ".npmrc", _marker("NPMRC") + "\n")
        _write(self.repo / "hidden-notes.txt", _marker("GITIGNORED") + "\n")
        _write(self.repo / "payload.dat", _marker("NOTINCLUDED") + "\n")
        _write(
            self.repo / "node_modules" / "leftpad" / "index.js",
            _marker("HARDDIR") + "\n",
        )
        _write(self.repo / "src" / "overlay-hidden.ts", f"export const {_marker('OVERLAY')} = 1;\n")
        _write(self.repo / "src" / "config-hidden.ts", f"export const {_marker('CONFIG')} = 1;\n")
        _write(
            self.repo / "src" / "public.ts",
            f"export function {PUBLIC_TOKEN}() {{\n  return 1;\n}}\n",
        )

    def _plant_links(self) -> None:
        links = {
            "src/settings.ts": "../.env",
            "src/npm-config.json": "../.npmrc",
            "src/notes.ts": "../hidden-notes.txt",
            "src/via.ts": "../payload.dat",
            "src/dep.ts": "../node_modules/leftpad/index.js",
            "src/proxy.ts": "overlay-hidden.ts",
            "src/config-proxy.ts": "config-hidden.ts",
            "src/alias.ts": "public.ts",
        }
        for rel, target in links.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)

    def _commit_links(self) -> None:
        _git(self.repo, "add", "--", ".gitignore", ".py-indexer-ignore", "src")
        _git(self.repo, "commit", "-q", "-m", "add source names")
        listed = _git(self.repo, "ls-files", "-s")
        modes = {
            line.split("\t", 1)[1]: line.split(" ", 1)[0]
            for line in listed.splitlines()
            if "\t" in line
        }
        self.assertEqual(modes.get("src/settings.ts"), "120000")
        self.assertNotIn(".env", modes)
        ignored = _git(self.repo, "check-ignore", ".env", "hidden-notes.txt")
        self.assertIn(".env", ignored)
        self.assertIn("hidden-notes.txt", ignored)

    def _candidates(self) -> list[tuple[str, Path]]:
        return list(
            iter_candidate_files(
                self.repo,
                include=[],
                exclude=self.exclude,
                max_file_bytes=100000,
                config_dir=self.cfg.config_dir,
            )
        )

    def test_git_selection_reads_only_paths_that_pass_target_checks(self) -> None:
        pairs = self._candidates()
        rels = [rel for rel, _path in pairs]
        self.assertIn("src/public.ts", rels)
        self.assertNotIn("src/alias.ts", rels)
        for rel in (
            "src/settings.ts",
            "src/npm-config.json",
            "src/notes.ts",
            "src/via.ts",
            "src/dep.ts",
            "src/proxy.ts",
            "src/config-proxy.ts",
            ".env",
            ".npmrc",
            "hidden-notes.txt",
            "payload.dat",
            "node_modules/leftpad/index.js",
            "src/overlay-hidden.ts",
            "src/config-hidden.ts",
        ):
            self.assertNotIn(rel, rels)
        for rel, path in pairs:
            body = path.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn(MARKER, body, rel)
            self.assertNotIn(MARKER, rel)

    def test_index_and_search_omit_symlink_target_bodies(self) -> None:
        before = _tree_entries(self.repo)
        index_repository(self.cfg, "working")
        self.assertEqual(_tree_entries(self.repo), before)

        conn = open_index(
            self.cfg.db_path("working"),
            "working",
            checkout=self.cfg.get("working").root,
            fingerprint=self.cfg.content_fingerprint("working"),
            create=False,
        )
        try:
            rows = conn.execute("SELECT path, text FROM chunks").fetchall()
        finally:
            conn.close()
        stored_paths = {row["path"] for row in rows}
        self.assertIn("src/public.ts", stored_paths)
        self.assertNotIn("src/alias.ts", stored_paths)
        for row in rows:
            self.assertNotIn(MARKER, row["path"])
            self.assertNotIn(MARKER, row["text"])

        leaked = search(self.cfg, MARKER, repo_ids=["working"])
        self.assertEqual(leaked.hits, [])
        public = search(self.cfg, PUBLIC_TOKEN, repo_ids=["working"])
        self.assertTrue(public.hits)
        self.assertTrue(all(hit.path == "src/public.ts" for hit in public.hits))
        self.assertTrue(all(MARKER not in hit.text for hit in public.hits))

    def test_read_code_refuses_symlink_whose_target_is_excluded(self) -> None:
        before = _tree_entries(self.repo)
        for rel in (
            "src/settings.ts",
            "src/npm-config.json",
            "src/dep.ts",
            "src/proxy.ts",
            "src/config-proxy.ts",
            ".env",
            ".npmrc",
            "node_modules/leftpad/index.js",
            "src/overlay-hidden.ts",
            "src/config-hidden.ts",
        ):
            with self.assertRaises(ConfigError) as caught:
                read_code(
                    self.cfg,
                    repo_id="working",
                    path=rel,
                    start_line=1,
                    end_line=5,
                )
            self.assertNotIn(MARKER, str(caught.exception))
        self.assertEqual(_tree_entries(self.repo), before)

    def test_non_git_walk_applies_target_path_checks(self) -> None:
        bare = self.tmp / "bare"
        shutil.copytree(self.repo, bare, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        pairs = list(
            iter_candidate_files(
                bare,
                include=[],
                exclude=self.exclude,
                max_file_bytes=100000,
                config_dir=None,
            )
        )
        rels = [rel for rel, _path in pairs]
        self.assertIn("src/public.ts", rels)
        self.assertNotIn("src/alias.ts", rels)
        for _rel, path in pairs:
            body = path.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn(MARKER, body)


class SymlinkRetargetTests(unittest.TestCase):
    """A second lookup of the symlink must not observe a different target."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="py-indexer-symlink-race-"))
        self.cache = self.tmp / "cache"
        self.cache.mkdir()
        self.repo = self.tmp / "working"
        self.repo.mkdir()
        self._saved_cache = os.environ.get("XDG_CACHE_HOME")
        _init_repo(self.repo)
        _write(self.repo / ".gitignore", ".env\n")
        _write(self.repo / ".env", _marker("RACE") + "\n")
        _write(
            self.repo / "src" / "public.ts",
            f"export function {PUBLIC_TOKEN}() {{\n  return 1;\n}}\n",
        )
        link = self.repo / "src" / "race.ts"
        link.symlink_to("public.ts")
        _git(self.repo, "add", "--", ".gitignore", "src")
        _git(self.repo, "commit", "-q", "-m", "add race link")
        self.cfg = _config(self.repo, self.cache, exclude=[])
        self.link = link
        self.secret = self.repo / ".env"

    def tearDown(self) -> None:
        if self._saved_cache is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = self._saved_cache
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_index_keeps_the_resolved_target_it_checked(self) -> None:
        with _ReadlinkSwap(self.link, self.secret) as swap:
            index_repository(self.cfg, "working")
        self.assertTrue(swap.fired)
        self.assertEqual(os.readlink(self.link), str(self.secret))

        conn = open_index(
            self.cfg.db_path("working"),
            "working",
            checkout=self.cfg.get("working").root,
            fingerprint=self.cfg.content_fingerprint("working"),
            create=False,
        )
        try:
            rows = conn.execute("SELECT path, text FROM chunks").fetchall()
        finally:
            conn.close()
        stored = {row["path"] for row in rows}
        self.assertIn("src/public.ts", stored)
        self.assertNotIn("src/race.ts", stored)
        for row in rows:
            self.assertNotIn(MARKER, row["text"])
        leaked = search(self.cfg, MARKER, repo_ids=["working"])
        self.assertEqual(leaked.hits, [])
        public = search(self.cfg, PUBLIC_TOKEN, repo_ids=["working"])
        self.assertTrue(public.hits)
        self.assertTrue(all(hit.path == "src/public.ts" for hit in public.hits))

    def test_read_code_keeps_the_resolved_target_it_checked(self) -> None:
        with _ReadlinkSwap(self.link, self.secret) as swap:
            try:
                result = read_code(
                    self.cfg,
                    repo_id="working",
                    path="src/race.ts",
                    start_line=1,
                    end_line=5,
                )
            except ConfigError as exc:
                result = None
                self.assertNotIn(MARKER, str(exc))
        self.assertTrue(swap.fired)
        self.assertEqual(os.readlink(self.link), str(self.secret))
        if result is not None:
            self.assertNotIn(MARKER, result.text)
            self.assertIn(PUBLIC_TOKEN, result.text)


if __name__ == "__main__":
    unittest.main()
