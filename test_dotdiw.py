#!/usr/bin/env python3
"""What adoption does to a repository, and what it must not do.

v0.1.0 passed `init` straight through to `bd init` without checking what bd
changes in a repository. Two of those changes were wrong to inherit, and the
claim made about one of them was itself wrong: bd copies the hooks already in
`.git/hooks` into its own directory, so hooks present at adoption keep running.
What stops running is anything added afterwards, because `core.hooksPath` names
one directory and from adoption onward it is bd's snapshot.

0.2.x let bd commit its own files into the repository; 0.3.0 kept them in the
tree, local. From 0.4.0 the tracker's state lives under the user's home, in a
directory keyed to the checkout by one line in its own .git/config, and bd runs
there in its stealth mode with hooks and agent files declined. What init leaves
in the repository is dotdiw's own declaration, named as the worker's to commit;
the printed command leaves the tree clean. A repository adopted by an earlier
version is adopted under the home by its first command, keeping its prefix;
its tasks are not carried over, and the in-tree copy is the worker's to remove.

Every test that adopts runs with HOME isolated, because that is where the state
goes.

Every assertion here was first run by hand, which is exactly why it is now a
file: a shell command in a transcript is not evidence anyone else can check.

    python3 -I test_dotdiw.py

Each test builds a real git repository in a temporary directory and runs the
real `dotdiw` against it, because the behaviour under test is the interaction
with git and bd and nothing else. `bd init` takes a few seconds, so the whole
suite is slower than a unit test and that is the price of testing the thing
itself.
"""

import ast
import contextlib
import datetime
import fcntl
import glob
import hashlib
import importlib.machinery
import importlib.util
import io
import itertools
import json
import os
import py_compile
import re
import select
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from types import ModuleType
from typing import TYPE_CHECKING, Any, ClassVar
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
DOTDIW = os.path.join(HERE, "dotdiw")
HOOKS_KEY = "core.hooksPath"

# A hook that leaves a trace on disk rather than on stdout: git routes hook
# output in ways that differ between versions, a file does not.
HOOK = '#!/bin/sh\necho ran >> "$(git rev-parse --show-toplevel)/%s"\n'


def have_bd():
    return shutil.which("bd") is not None


def uses(*binaries):
    """Mark a test class or a test with the binaries it runs beyond Python and
    git -- "bd", "poa" -- which say the suite it is in (suites.py)."""

    def mark(obj):
        obj.uses = frozenset(binaries)
        return obj

    return mark


if TYPE_CHECKING:
    from test_jira import Home

    _TestBase = unittest.TestCase  # the mixin's assertions, for the type checker
else:
    _TestBase = object


def group1(pattern: str, text: str) -> str:
    """The first group of the match the text must hold."""
    m = re.search(pattern, text)
    assert m is not None, "%r not found in %r" % (pattern, text[-400:])
    return m.group(1)


def load_module(name, path=DOTDIW):
    """dotdiw as a module, loaded by path because it has no .py suffix."""
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def dotdiw_at(tag):
    """The dotdiw of a released tag, from this repository's own history, as a
    file; None where the tag is not here."""
    p = subprocess.run(
        ["git", "-C", HERE, "show", "%s:dotdiw" % tag], capture_output=True, text=True
    )
    if p.returncode != 0:
        return None
    path = os.path.join(tempfile.mkdtemp(prefix="dotdiw-%s-" % tag), "dotdiw")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(p.stdout)
    return path


class Repo:
    """A real git repository in a temporary directory, with a home of its own,
    going through the adapter named -- beads unless said otherwise, since
    most of what is tested here is what that tracker does to a repository."""

    def __init__(self, home=None, tracker="beads"):
        self.path = tempfile.mkdtemp(prefix="dotdiw-test-")
        self.home = home or tempfile.mkdtemp(prefix="dotdiw-home-")
        self.env = dict(os.environ, HOME=self.home)
        self.env.pop("BEADS_DIR", None)
        self.env.pop("DOTDIW_WITNESS", None)
        self.env.pop("DOTDIW_TRACKER", None)
        if tracker:
            self.env["DOTDIW_TRACKER"] = tracker
        self.git("init", "-q", ".")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        # bd asks for one, and warns on every command without it.
        self.git("config", "beads.role", "maintainer")

    def close(self):
        shutil.rmtree(self.path, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)

    def key(self):
        return self.git("config", "--local", "--get", "dotdiw.workspace")[1].strip()

    def workspace(self):
        return os.path.join(self.home, ".dotdiw", self.key()) if self.key() else None

    def trackers(self):
        try:
            return sorted(os.listdir(os.path.join(self.home, ".dotdiw")))
        except OSError:
            return []

    def bd(self, *args):
        """bd itself, pointed at this repository's tracker under the home."""
        env = dict(self.env, BEADS_DIR=os.path.join(self.workspace(), ".beads"))
        p = subprocess.run(
            [shutil.which("bd")] + list(args),
            cwd=self.path,
            env=env,
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout + p.stderr

    def git(self, *args):
        p = subprocess.run(["git"] + list(args), cwd=self.path, capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def config(self, key):
        return self.git("config", "--get", key)[1].strip()

    def dotdiw(self, *args, cwd=None, env=None):
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW] + list(args),
            cwd=cwd or self.path,
            env=env or self.env,
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout + p.stderr

    def write(self, rel, text, executable=False):
        path = os.path.join(self.path, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        if executable:
            os.chmod(path, 0o755)

    @classmethod
    def clone_of(cls, other):
        """A clone in the same home, so that its tracker must be a second one."""
        repo = cls.__new__(cls)
        repo.path = tempfile.mkdtemp(prefix="dotdiw-clone-")
        repo.home, repo.env = other.home, other.env
        subprocess.run(["git", "clone", "-q", other.path, repo.path], capture_output=True)
        repo.git("config", "user.email", "test@example.invalid")
        repo.git("config", "user.name", "Test")
        repo.git("config", "beads.role", "maintainer")
        return repo

    def hook(self, name, marker):
        """Install a hook in the repository's own .git/hooks."""
        self.write(os.path.join(".git", "hooks", name), HOOK % marker, executable=True)

    def commit(self, name):
        self.write(name, name)
        self.git("add", name)
        return self.git("commit", "-m", name)

    def ran(self, marker):
        return os.path.exists(os.path.join(self.path, marker))

    def porcelain(self):
        return [line for line in self.git("status", "--porcelain")[1].split("\n") if line.strip()]

    def commits(self):
        return len([line for line in self.git("log", "--oneline")[1].split("\n") if line.strip()])

    def tracked(self, *paths):
        return [p for p in self.git("ls-files", "--", *paths)[1].split("\n") if p.strip()]

    def excluded(self):
        try:
            with open(os.path.join(self.path, ".git", "info", "exclude"), encoding="utf-8") as fh:
                return [line for line in fh.read().split("\n") if line and not line.startswith("#")]
        except OSError:
            return []

    def adopt_the_old_way(self, prefix="t", stealth=False):
        """Adopt as 0.2.x did (bd's default init, which commits its own files),
        or as 0.3.0 did (stealth: in the tree, local and excluded)."""
        args = [shutil.which("bd"), "init", "--skip-hooks", "--prefix", prefix]
        if stealth:
            args.insert(2, "--stealth")
        p = subprocess.run(args, cwd=self.path, env=self.env, capture_output=True, text=True)
        assert p.returncode == 0, p.stdout + p.stderr

    def dolt_remotes(self):
        out = []
        for f in glob.glob(
            os.path.join(self.path, ".beads", "embeddeddolt", "*", ".dolt", "repo_state.json")
        ):
            with open(f, encoding="utf-8") as fh:
                out += list(json.load(fh).get("remotes") or {})
        return sorted(out)

    def beads_config(self):
        try:
            with open(os.path.join(self.path, ".beads", "config.yaml"), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""

    def adopt_as_v0_1_0(self):
        """Put the repository in the state v0.1.0 left it in.

        `init` now declines both of these, so the damage has to be recreated to
        test that it is repaired. This is what bd did and what v0.1.0 kept:
        hooksPath aimed at bd's snapshot, and a Dolt remote aimed at the
        repository's git remote.
        """
        self.git("config", HOOKS_KEY, os.path.join(self.path, ".beads", "hooks"))
        cfg = os.path.join(self.path, ".beads", "config.yaml")
        with open(cfg, "a", encoding="utf-8") as fh:
            fh.write('\nsync:\n    remote: "git+ssh://git@example.invalid/x.git"\n')
        for f in glob.glob(
            os.path.join(self.path, ".beads", "embeddeddolt", "*", ".dolt", "repo_state.json")
        ):
            with open(f, encoding="utf-8") as fh:
                state = json.load(fh)
            state["remotes"] = {
                "origin": {
                    "name": "origin",
                    "url": "git+ssh://git@example.invalid/x.git",
                    "fetch_specs": [],
                    "params": {},
                }
            }
            with open(f, "w", encoding="utf-8") as fh:
                json.dump(state, fh, indent=2)


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class Adoption(unittest.TestCase):
    """What `dotdiw init` may and may not change."""

    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)

    def test_init_leaves_the_tree_clean(self):
        """Two files in the repository, one directory under the home.

        The key is one line in the checkout's own git config; the tracker is
        ~/.dotdiw/<key>/.beads with no sync remote; the hooks path is unset;
        nothing of bd's is in the tree; and the command init prints leaves
        the tree clean.
        """
        self.repo.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        self.repo.commit("first")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)

        self.assertEqual(self.repo.commits(), 1, "bd must not commit")
        self.assertEqual(
            sorted(line[3:] for line in self.repo.porcelain()), ["AGENTS.md", "CLAUDE.md"]
        )
        self.assertFalse(os.path.exists(os.path.join(self.repo.path, ".beads")))
        self.assertFalse(os.path.exists(os.path.join(self.repo.path, ".beads.gate.lock")))
        self.assertRegex(self.repo.key(), r"^[0-9a-f]{16}$")
        cfg = os.path.join(self.repo.workspace(), ".beads", "config.yaml")
        self.assertTrue(os.path.exists(cfg), "the tracker lives under the home")
        with open(cfg, encoding="utf-8") as fh:
            self.assertNotIn("\nsync:", fh.read())
        self.assertEqual(self.repo.config(HOOKS_KEY), "")
        self.assertIn("yours to commit", out)
        self.assertNotIn("an earlier version", out)
        command = [line.strip() for line in out.split("\n") if line.strip().startswith("git add ")]
        self.assertEqual(len(command), 1, out)
        p = subprocess.run(
            command[0], shell=True, cwd=self.repo.path, capture_output=True, text=True
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.repo.porcelain(), [], "the printed command must leave the tree clean")

    def test_the_tracker_is_under_the_home(self):
        """What dotdiw creates, bd sees only through that directory."""
        self.repo.commit("first")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        code, out = self.repo.dotdiw("create", "Under the home")
        self.assertEqual(code, 0, out)
        code, listing = self.repo.bd("list", "--json")
        self.assertIn("Under the home", listing)
        p = subprocess.run(
            [shutil.which("bd") or "bd", "list"],
            cwd=self.repo.path,
            env=self.repo.env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(p.returncode, 0, "plain bd in the repository finds no tracker")
        self.assertTrue(os.path.exists(os.path.join(self.repo.workspace(), ".beads.gate.lock")))

    def test_two_repositories_under_one_home_stay_apart(self):
        other = Repo(home=self.repo.home)
        self.addCleanup(lambda: shutil.rmtree(other.path, ignore_errors=True))
        for r, prefix in ((self.repo, "a"), (other, "b")):
            r.commit("first")
            code, out = r.dotdiw("init", "--prefix", prefix)
            self.assertEqual(code, 0, out)
        self.assertNotEqual(self.repo.key(), other.key())
        procs = [
            subprocess.Popen(
                [sys.executable, "-I", DOTDIW, "create", "At once in %s" % n],
                cwd=r.path,
                env=r.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for r, n in ((self.repo, "a"), (other, "b"))
        ]
        for p in procs:
            p.communicate()
            self.assertEqual(p.returncode, 0)
        self.assertIn("At once in a", self.repo.bd("list", "--json")[1])
        self.assertNotIn("At once in b", self.repo.bd("list", "--json")[1])
        self.assertIn("At once in b", other.bd("list", "--json")[1])

    def test_a_worktree_shares_the_tracker(self):
        self.repo.commit("first")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        wt = tempfile.mkdtemp(prefix="dotdiw-wt-")
        self.addCleanup(shutil.rmtree, wt, True)
        shutil.rmtree(wt)
        self.repo.git("worktree", "add", "-q", wt, "-b", "wt")
        code, out = self.repo.dotdiw("create", "From the worktree", cwd=wt)
        self.assertEqual(code, 0, out)
        self.assertIn("From the worktree", self.repo.bd("list", "--json")[1])
        self.assertEqual(len(self.repo.trackers()), 1)

    def test_init_twice_is_a_sentence_not_a_reinit(self):
        self.repo.commit("first")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        before = self.repo.bd("list", "--json")[1]
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        self.assertIn("is adopted", out)
        self.assertEqual(len(self.repo.trackers()), 1)
        self.assertEqual(self.repo.bd("list", "--json")[1], before)

    def test_an_unadopted_repository_is_told_in_one_line(self):
        self.repo.commit("first")
        code, out = self.repo.dotdiw("create", "x")
        self.assertEqual(code, 1)
        self.assertIn("not adopted", out)
        self.assertIn("dotdiw init", out)
        self.assertNotIn("no beads database found", out)
        code, out = self.repo.dotdiw("formula", "list")
        self.assertEqual(code, 0, "listing formulas needs no tracker")

    def test_init_does_not_take_over_the_hooks(self):
        """The repository's own hook directory stays the one git reads.

        bd installs its hooks by pointing core.hooksPath at its own directory.
        Hooks already present are copied across, so they keep running -- but
        anything added later is then invisible to git. `init` declines the
        whole arrangement instead.
        """
        self.repo.hook("pre-commit", "own-hook-ran")
        self.repo.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        self.repo.commit("first")

        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)

        self.assertEqual(
            self.repo.config(HOOKS_KEY), "", "init must not point git at bd's hook directory"
        )
        self.repo.commit("second")
        self.assertTrue(self.repo.ran("own-hook-ran"), "the repository's own hook must still run")

    def test_init_leaves_no_dolt_remote(self):
        """The issue database does not get a route into the repository.

        bd aims a Dolt remote at whatever the git remote is, which pushes the
        database into the repository, where it keeps its full history and never
        shrinks.
        """
        self.repo.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        self.repo.commit("first")

        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)

        self.assertEqual(self.repo.dolt_remotes(), [])
        self.assertNotIn("\nsync:", self.repo.beads_config())

    def test_init_refuses_outside_a_git_repository(self):
        """bd's stealth init would run git init on the worker's behalf; dotdiw does not let it."""
        plain = tempfile.mkdtemp(prefix="dotdiw-nogit-")
        self.addCleanup(shutil.rmtree, plain, True)
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "init", "--prefix", "n"],
            cwd=plain,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("needs a git repository", p.stdout + p.stderr)
        self.assertEqual(sorted(os.listdir(plain)), [], "nothing may be created")

    def test_a_clone_is_told_to_init_and_then_works(self):
        """A clone has no key, so no tracker until init; its tracker is its own."""
        self.repo.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        self.repo.commit("first")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        self.repo.git("add", "AGENTS.md", "CLAUDE.md")
        self.repo.git("commit", "-qm", "Declare where work starts")

        clone = Repo.clone_of(self.repo)
        self.addCleanup(lambda: shutil.rmtree(clone.path, ignore_errors=True))
        code, out = clone.dotdiw("create", "In the clone")
        self.assertEqual(code, 1)
        self.assertIn("not adopted", out)

        code, out = clone.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        self.assertEqual(clone.commits(), 2)
        self.assertEqual(clone.porcelain(), [], "the clone already carries the declaration")
        self.assertNotEqual(clone.key(), self.repo.key())
        self.assertEqual(len(self.repo.trackers()), 2)
        code, out = clone.dotdiw("create", "In the clone")
        self.assertEqual(code, 0, out)

    def test_init_writes_nothing_global_but_its_own_directory(self):
        """Outside the repository: ~/.dotdiw/<key> and bd's three per-machine files."""
        self.repo.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        self.repo.commit("first")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        written = sorted(
            os.path.relpath(os.path.join(d, f), self.repo.home)
            for d, _, fs in os.walk(self.repo.home)
            for f in fs
        )
        allowed = {".beads/machine-id", ".dolt/config_global.json", ".config/bd/config.yaml"}
        own = os.path.join(".dotdiw", self.repo.key())
        stray = [w for w in written if w not in allowed and not w.startswith(own + os.sep)]
        self.assertEqual(stray, [], written)


class OneAdoptionOfACheckoutAtATime(unittest.TestCase):
    """Two adoptions of a checkout with no key yet, at once: one adoption of
    a checkout runs at a time, from reading its key through writing its
    choice, and reads the key again once it runs; so the second finds the
    key the first wrote, and neither takes the checkout from the work made
    under the other."""

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        home = os.environ.get("HOME")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home or "")
        self.m = load_module("dotdiw_one_adoption")
        self.root = os.path.realpath(self.repo.path)

    def adopt(self):
        return self.m.invoke(
            "operation.adopt-a-repository", {"root": self.root, "prefix": "t", "tracker": "local"}
        )

    def workspaces(self):
        return [d for d in self.repo.trackers() if re.fullmatch(r"[0-9a-f]{16}", d)]

    def test_a_second_adoption_finds_the_key_written_since_it_looked(self):
        """The second adoption has looked and found no key when the first
        adopts the checkout and work is made under it; the second then
        adopts, and the work is still the checkout's."""
        real = self.m.UndoEarlierAdoption
        looked, go = threading.Event(), threading.Event()
        seen: list[str | None] = []

        def held(request):
            out = real(request)
            if threading.current_thread() is second:
                seen.append(self.m.workspace(self.root))
                looked.set()
                go.wait(30)
            return out

        self.m.UndoEarlierAdoption = held
        self.addCleanup(setattr, self.m, "UndoEarlierAdoption", real)
        answers: dict[str, dict[str, object]] = {}
        second = threading.Thread(target=lambda: answers.__setitem__("second", self.adopt()))
        second.start()
        try:
            self.assertTrue(looked.wait(30))
            first = self.adopt()
            self.assertEqual(first["status"], "completed", first)
            key = self.repo.key()
            made = self.m.invoke(
                "operation.start-named-work",
                {"root": self.root, "title": "Count the plot", "quiet": True},
            )
            self.assertEqual(made["status"], "completed", made)
        finally:
            go.set()
            second.join(30)
        self.assertEqual(seen, [None])
        self.assertEqual(answers["second"]["status"], "completed", answers["second"])
        self.assertEqual(answers["second"]["summary"], "Already adopted.", answers["second"])
        self.assertEqual((self.repo.key(), self.workspaces()), (key, [key]))
        listed = self.m.invoke_tracker("operation.list-items", {"root": self.root, "scope": "all"})
        self.assertIn(made["workRef"], [item["id"] for item in listed["items"]], listed)

    def adopted_while_the_first_writes_its_key(
        self, environ: dict[str, str]
    ) -> tuple[dict[str, object], dict[str, object]]:
        """The first adoption held as it is about to write its key, having
        found none; a second made meanwhile, under environ, and given half a
        second to wait: the answers of the two."""
        real = self.m.git
        writing, go, first_write = threading.Event(), threading.Event(), [True]

        def held(args, cwd=None):
            if args[:3] == ["config", "--local", self.m.WORKSPACE_KEY] and first_write[0]:
                first_write[0] = False
                writing.set()
                go.wait(30)
            return real(args, cwd)

        self.m.git = held
        self.addCleanup(setattr, self.m, "git", real)
        answers: dict[str, dict[str, object]] = {}
        one = threading.Thread(target=lambda: answers.__setitem__("first", self.adopt()))
        one.start()
        saved = {k: os.environ.get(k) for k in environ}
        try:
            self.assertTrue(writing.wait(30))
            self.m.TRACKER_LOCK_SECONDS = 0.5
            os.environ.update(environ)
            waited = self.adopt()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            go.set()
            one.join(30)
        return answers["first"], waited

    def test_a_second_adoption_waits_for_the_first_to_write_its_key(self):
        """The first adoption has found no key and is about to write one; the
        second cannot look until the first is done, and, kept waiting longer
        than it waits, adopts nothing."""
        first, waited = self.adopted_while_the_first_writes_its_key({})
        self.assertEqual(first["status"], "completed", first)
        self.assertEqual(waited["status"], "failed", waited)
        self.assertIn("adopting it or opening its tracker", str(waited["summary"]))
        key = self.repo.key()
        self.assertEqual(self.workspaces(), [key])
        again = self.adopt()
        self.assertEqual((again["status"], again["summary"]), ("completed", "Already adopted."))
        self.assertEqual(self.repo.key(), key)

    def test_an_adoption_told_the_git_directory_waits_all_the_same(self):
        """The second adoption is told the checkout's git directory through
        GIT_DIR, as a server started from one of its hooks is, and the first
        is not: the two lock the one directory git names for the checkout
        either way, so the second still cannot look until the first is done,
        and the checkout keeps one key."""
        first, waited = self.adopted_while_the_first_writes_its_key(
            {"GIT_DIR": os.path.join(self.root, ".git")}
        )
        self.assertEqual(first["status"], "completed", first)
        self.assertEqual(waited["status"], "failed", waited)
        self.assertIn("adopting it or opening its tracker", str(waited["summary"]))
        self.assertEqual(self.workspaces(), [self.repo.key()])


class AnUpgradeKeepsAChoiceMadeMeanwhile(unittest.TestCase):
    """A checkout adopted before there was a choice of tracker holds one
    store and no choice, and init writes the choice as the tracker that
    store is. A switch made while init looks stands: init writes the choice
    under the lock an adoption holds, and only while none is written. The
    tracker switched to keeps nothing in the workspace, so the one store
    init finds there is still the earlier tracker's."""

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.repo.git("config", "--local", "--unset", "dotdiw.tracker")[0], 0)
        text = ACME
        for old, new in WhatAModuleGetsWrong.ELSEWHERE:
            text = text.replace(old, new)
        trackers = os.path.join(self.repo.home, ".dotdiw", "trackers")
        os.makedirs(trackers)
        with open(os.path.join(trackers, "acme.py"), "w", encoding="utf-8") as fh:
            fh.write(text)
        home = os.environ.get("HOME")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home or "")
        self.m = load_module("dotdiw_upgrade_held")
        self.root = os.path.realpath(self.repo.path)

    def upgrade(self):
        return self.m.invoke("operation.undo-earlier-adoption", {"root": self.root, "apply": True})

    def switch(self):
        return self.m.invoke("operation.use-tracker", {"root": self.root, "name": "acme"})

    def choice(self):
        return self.repo.git("config", "--local", "--get", "dotdiw.tracker")[1].strip()

    def test_a_switch_before_init_holds_the_checkout_stands(self):
        """init has found no tracker chosen and is about to hold the checkout
        when the checkout switches; once it holds it, it reads the choice
        again, and writes none."""
        real = self.m.adoption_lock
        looked, go = threading.Event(), threading.Event()
        seen: list[str | None] = []

        def held(root):
            if threading.current_thread() is upgrade and not looked.is_set():
                seen.append(self.m.tracker_name(self.root))
                looked.set()
                go.wait(30)
            return real(root)

        self.m.adoption_lock = held
        self.addCleanup(setattr, self.m, "adoption_lock", real)
        answers: dict[str, dict[str, object]] = {}
        upgrade = threading.Thread(target=lambda: answers.__setitem__("upgrade", self.upgrade()))
        upgrade.start()
        try:
            self.assertTrue(looked.wait(30))
            switched = self.switch()
        finally:
            go.set()
            upgrade.join(30)
        self.assertEqual(seen, [None])
        self.assertEqual(switched["status"], "completed", switched)
        self.assertEqual(answers["upgrade"]["status"], "completed", answers["upgrade"])
        self.assertEqual(self.choice(), "acme")

    def test_a_switch_while_init_holds_the_checkout_waits(self):
        """init holds the checkout and has found the store it will name when
        the checkout switches: the switch waits for it, and, kept waiting
        longer than it waits, writes nothing; asked again, it is made."""
        real = self.m.tracker_with_store
        found, go = threading.Event(), threading.Event()

        def held(root):
            out = real(root)
            if threading.current_thread() is upgrade and not found.is_set():
                found.set()
                go.wait(30)
            return out

        self.m.tracker_with_store = held
        self.addCleanup(setattr, self.m, "tracker_with_store", real)
        answers: dict[str, dict[str, object]] = {}
        upgrade = threading.Thread(target=lambda: answers.__setitem__("upgrade", self.upgrade()))
        upgrade.start()
        try:
            self.assertTrue(found.wait(30))
            self.m.TRACKER_LOCK_SECONDS = 0.5
            switched = self.switch()
        finally:
            go.set()
            upgrade.join(30)
        self.assertEqual(switched["status"], "failed", switched)
        self.assertIn("adopting it or opening its tracker", switched["summary"])
        self.assertEqual(answers["upgrade"]["status"], "completed", answers["upgrade"])
        self.assertEqual(self.choice(), "local")
        again = self.switch()
        self.assertEqual(again["status"], "completed", again)
        self.assertEqual(self.choice(), "acme")


class AnUpgradeWaitsForAWriteHeldToWhatItRead(unittest.TestCase):
    """init brings a store an earlier version made up to date under the lock
    a write of an item holds from comparing the ETags it rests on through
    writing: the upgrade rewrites items, the means moved out of their
    descriptions, and so changes their ETags, which cannot change between a
    write's compare and its write."""

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        store = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        os.remove(store)
        a_store_as_2_0_kept_it(
            store, [("t-a", "task", "Ship it.\n\nVerify using:\n- run:make check")]
        )
        home = os.environ.get("HOME")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home or "")
        self.m = load_module("dotdiw_upgrade_waits")
        self.root = os.path.realpath(self.repo.path)

    def init(self):
        return self.m.invoke(
            "operation.adopt-a-repository", {"root": self.root, "prefix": "t", "tracker": "local"}
        )

    def test_init_waits_for_a_write_between_its_compare_and_its_write(self):
        """A rename of an item as an earlier version kept it, held to the
        ETag it was read with, has compared it and is writing when init is
        asked to bring the store up to date: init cannot until the rename is
        written, and, kept waiting longer than it waits, changes nothing.
        Asked again, it moves the means, and the rename stands."""
        shown = self.m.invoke(
            "operation.forward-to-the-tracker", {"root": self.root, "arguments": ["show", "t-a"]}
        )
        etag = shown["items"][0]["etag"]
        _, adapter = self.m.resolve_tracker({"root": self.root, "tracker": "local"})
        real = adapter["operations"]["operation.update-item"]
        writing, go = threading.Event(), threading.Event()

        def held(request):
            writing.set()
            go.wait(30)
            return real(request)

        adapter["operations"]["operation.update-item"] = held
        self.addCleanup(adapter["operations"].__setitem__, "operation.update-item", real)
        answers: dict[str, dict[str, object]] = {}
        one = threading.Thread(
            target=lambda: answers.__setitem__(
                "rename",
                self.m.invoke(
                    "operation.forward-to-the-tracker",
                    {
                        "root": self.root,
                        "arguments": ["update", "t-a", "--title", "Renamed"],
                        "etags": [etag],
                    },
                ),
            )
        )
        one.start()
        try:
            self.assertTrue(writing.wait(30))
            self.m.TRACKER_LOCK_SECONDS = 0.5
            waited = self.init()
        finally:
            go.set()
            one.join(30)
        self.assertEqual(answers["rename"]["status"], "completed", answers["rename"])
        self.assertEqual(waited["status"], "failed", waited)
        self.assertIn("held this checkout's tracker", str(waited["summary"]))
        conn = sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
        columns = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
        conn.close()
        self.assertNotIn("verify_using", columns, "nothing brought up to date")
        again = self.init()
        self.assertEqual(again["status"], "completed", again)
        item = self.m.invoke_tracker("operation.show-item", {"root": self.root, "id": "t-a"})
        self.assertEqual(
            (item["item"]["title"], item["item"]["description"], item["item"]["verifyUsing"]),
            ("Renamed", "Ship it.", ["run:make check"]),
        )


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class Repair(unittest.TestCase):
    """Undoing what v0.1.0 did to repositories that already ran it."""

    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)
        self.repo.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        self.repo.commit("first")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)

    def old(self):
        """A repository as 0.1.0 left it: tracker in the tree, hooks taken over, a remote."""
        old = Repo()
        self.addCleanup(old.close)
        old.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        old.commit("first")
        old.adopt_the_old_way()
        old.adopt_as_v0_1_0()
        return old

    def test_repair_hands_the_hooks_back(self):
        """A hook added after adoption was being skipped, and runs again.

        This is the actual defect, and it is narrower than it first looked:
        hooks that existed at adoption were copied into bd's directory and kept
        running. A hook added afterwards went to .git/hooks, which git was no
        longer reading.
        """
        old = self.old()
        old.hook("pre-commit", "added-later")

        old.commit("while-adopted")
        self.assertFalse(
            old.ran("added-later"),
            "a hook added after adoption should be skipped, or there is nothing here to repair",
        )

        hooks = old.config(HOOKS_KEY)
        code, out = old.dotdiw("check")
        self.assertEqual(code, 1, out)
        self.assertIn(HOOKS_KEY, out)
        self.assertIn("Run dotdiw init once to bring it up to date.", out)
        self.assertEqual(old.config(HOOKS_KEY), hooks, "nothing is put right before init")
        code, out = old.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertIn(HOOKS_KEY, out)
        self.assertEqual(old.config(HOOKS_KEY), "")

        old.commit("after-repair")
        self.assertTrue(old.ran("added-later"), "the hook must run once the override is gone")

    def test_an_old_remote_stays_in_the_unused_tree_copy(self):
        """The in-tree tracker is left as it is; no bd runs there any more.

        0.2.x stripped the Dolt remote out of it. Now the tracker under the
        home has no remote, and the copy in the tree is the worker's to
        remove, so nothing in it is edited -- a remote in an abandoned
        directory reaches nothing.
        """
        old = self.old()
        self.assertEqual(old.dolt_remotes(), ["origin"])

        code, out = old.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertEqual(old.dolt_remotes(), ["origin"], "the in-tree copy is not edited")
        self.assertIn("\nsync:", old.beads_config())
        self.assertIn("not carried over", out)
        self.assertIn("git rm -r -q .beads", out)
        cfg = os.path.join(old.workspace(), ".beads", "config.yaml")
        with open(cfg, encoding="utf-8") as fh:
            self.assertNotIn("\nsync:", fh.read(), "the tracker under the home has no remote")

    def test_repair_says_nothing_when_there_is_nothing_to_undo(self):
        """Silence in a repository this never touched.

        A repair that announces itself every time teaches people to ignore it.
        """
        code, out = self.repo.dotdiw("check")
        self.assertEqual(code, 0, out)
        self.assertNotIn("put right", out)

    def test_init_upgrades_an_in_tree_adoption(self):
        """0.2.x let bd commit its files. init adopts under the home; every
        other command says so first and writes nothing.

        The prefix is kept, the in-tree copy is not touched, tasks are not
        carried over and that is said once, with the one command that removes
        the copy; after that command the tree is clean.
        """
        old = Repo()
        self.addCleanup(old.close)
        old.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        old.commit("first")
        old.adopt_the_old_way(prefix="old")
        self.assertEqual(len(old.tracked(".beads")), 4)
        before = {}
        for d, _, fs in os.walk(os.path.join(old.path, ".beads")):
            for f in fs:
                with open(os.path.join(d, f), "rb") as fh:
                    before[os.path.join(d, f)] = fh.read()

        code, out = old.dotdiw("create", "Before the upgrade")
        self.assertEqual(code, 1, out)
        self.assertIn("the tracker is in the tree", out)
        self.assertIn("Run dotdiw init once to bring it up to date.", out)
        self.assertFalse(old.key(), "nothing is adopted before init")
        code, out = old.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertIn("not carried over", out)
        self.assertIn("git rm -r -q .beads", out)
        command = [line.strip() for line in out.split("\n") if line.strip().startswith("git rm -r")]
        self.assertEqual(len(command), 1, out)
        self.assertTrue(old.key())
        self.assertTrue(os.path.isdir(os.path.join(old.workspace(), ".beads")))
        self.assertEqual(len(old.tracked(".beads")), 4, "dotdiw never changes the index")
        for path, data in before.items():
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), data, "%s was touched" % path)

        code, out = old.dotdiw("create", "After the upgrade")
        self.assertEqual(code, 0, out)
        self.assertIn("Created issue: old-", out, "the prefix is kept")
        self.assertNotIn("not carried over", out, "said once")
        code, out = old.dotdiw("check")
        self.assertIn("left by an adoption before 0.4.0", out)

        p = subprocess.run(command[0], shell=True, cwd=old.path, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.exists(os.path.join(old.path, ".beads")))
        # What stays modified is bd's agent files from 0.2.x, now carrying the
        # declaration: the worker's to commit, as init's report says.
        self.assertEqual([line for line in old.porcelain() if ".beads" in line], [])
        code, out = old.dotdiw("check")
        self.assertNotIn("left by an adoption", out, "the notice stops once it is done")
        code, out = old.dotdiw("create", "Still works")
        self.assertEqual(code, 0, out)

    def test_init_stops_where_the_tree_tracker_cannot_be_adopted(self):
        """With no bd on the machine, the tracker an earlier version kept in the
        tree cannot be adopted under the home: init stops in one line, chooses
        no other tracker and adopts nothing; once bd is back, init adopts."""
        old = Repo()
        self.addCleanup(old.close)
        old.commit("first")
        old.adopt_the_old_way(prefix="old")
        code, out = old.dotdiw("init", env=dict(old.env, PATH="/usr/bin:/bin"))
        self.assertEqual(code, 1, out)
        self.assertIn(
            "init stopped: the tracker kept in the tree could not be adopted under the home", out
        )
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertEqual(old.config("dotdiw.tracker"), "", "no tracker is chosen")
        code, out = old.dotdiw("create", "Too soon", env=dict(old.env, PATH="/usr/bin:/bin"))
        self.assertEqual(code, 1, out)
        self.assertIn("Run dotdiw init once to bring it up to date.", out)
        code, out = old.dotdiw("init")
        self.assertEqual(code, 0, out)
        code, out = old.dotdiw("create", "After the upgrade")
        self.assertEqual(code, 0, out)
        self.assertIn("Created issue: old-", out)

    def test_init_upgrades_a_stealth_adoption(self):
        """0.3.0 kept .beads in the tree, excluded. Same upgrade, rm as the command."""
        st = Repo()
        self.addCleanup(st.close)
        st.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        st.commit("first")
        st.adopt_the_old_way(prefix="st", stealth=True)
        self.assertEqual(st.porcelain(), [])

        code, out = st.dotdiw("create", "Before the upgrade")
        self.assertEqual(code, 1, out)
        code, out = st.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertIn("rm -rf .beads .beads.gate.lock", out)
        code, out = st.dotdiw("create", "After the upgrade")
        self.assertEqual(code, 0, out)
        self.assertIn("Created issue: st-", out)
        self.assertEqual([line for line in st.porcelain() if ".beads" in line], [])
        subprocess.run("rm -rf .beads .beads.gate.lock", shell=True, cwd=st.path)
        code, out = st.dotdiw("create", "Still works")
        self.assertEqual(code, 0, out)

    def test_the_notice_says_who_did_it(self):
        """What 0.1.0 left is 'an earlier version'; a fresh init never says that."""
        old = self.old()
        code, out = old.dotdiw("init")
        self.assertIn("put right what an earlier version of it left here", out)

        fresh = Repo()
        self.addCleanup(fresh.close)
        fresh.git("remote", "add", "origin", "git@example.invalid:x/y.git")
        fresh.commit("first")
        code, out = fresh.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        self.assertNotIn("earlier version", out)

    def test_only_init_puts_an_earlier_adoption_right(self):
        """learn and --version run as they are; every other command is refused
        in one line, exits 1 and writes nothing, until init has run."""
        old = self.old()
        hooks = old.config(HOOKS_KEY)
        for args in (("learn",), ("--version",)):
            code, out = old.dotdiw(*args)
            self.assertEqual(code, 0, out)
            self.assertNotIn("earlier version", out)
        for command in (["check"], ["formula", "list"], ["list"], ["create", "Something"]):
            code, out = old.dotdiw(*command)
            self.assertEqual(code, 1, (command, out))
            self.assertEqual(out.count("\n"), 1, (command, out))
            self.assertIn("Run dotdiw init once to bring it up to date.", out)
        self.assertEqual(old.config(HOOKS_KEY), hooks)
        self.assertFalse(old.key())
        code, out = old.dotdiw("init")
        self.assertEqual(code, 0, out)
        code, out = old.dotdiw("list")
        self.assertEqual(code, 0, out)

    def test_repair_leaves_a_hooks_path_the_user_chose(self):
        """Someone else's hooksPath is not ours to unset.

        Projects point core.hooksPath at a directory of their own. Unsetting
        that would break the very thing this repair exists to protect, so only
        a path inside .beads is touched.
        """
        mine = os.path.join(self.repo.path, "myhooks")
        os.makedirs(mine, exist_ok=True)
        self.repo.git("config", HOOKS_KEY, mine)

        code, out = self.repo.dotdiw("check")
        self.assertEqual(code, 0, out)

        self.assertEqual(self.repo.config(HOOKS_KEY), mine)
        self.assertNotIn("put right", out)


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class Metrics(unittest.TestCase):
    """bd's usage metrics are off before this tool runs anything else.

    bd ships them on. These tests run against an empty HOME, which is what a
    machine looks like the day bd is installed, so nothing here touches the
    config of the machine running the suite.
    """

    OFF = "turned the tracker's anonymous usage metrics off"

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dotdiw-home-")
        self.addCleanup(shutil.rmtree, self.home, True)
        # Outside any repository the default adapter would answer, and it
        # runs no binary; these tests are about the one that does.
        self.env = dict(os.environ, HOME=self.home, DOTDIW_TRACKER="beads")

    def dotdiw(self, *args):
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW] + list(args),
            cwd=self.home,
            env=self.env,
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout + p.stderr

    def config(self):
        try:
            with open(
                os.path.join(self.home, ".config", "bd", "config.yaml"), encoding="utf-8"
            ) as fh:
                return fh.read()
        except OSError:
            return ""

    def queued(self):
        """Events bd has queued to send: the proof of whether metrics ran."""
        return glob.glob(os.path.join(self.home, ".beads", "eventsData", "*.evtq"))

    def test_first_run_turns_them_off_before_anything_is_queued(self):
        """The first command, whatever it is, turns them off before bd runs.

        `--version` runs bd. Had metrics still been on at that moment, bd
        would have queued an event for it; the empty queue is the evidence.
        """
        self.assertEqual(self.config(), "")
        code, out = self.dotdiw("--version")
        self.assertEqual(code, 0, out)
        self.assertIn(self.OFF, out)
        self.assertRegex(self.config(), r"(?m)^metrics:\n(?:[ \t]+.*\n)*?[ \t]+disabled: true")
        self.assertEqual(self.queued(), [])

    def test_silent_once_they_are_off(self):
        self.dotdiw("--version")
        code, out = self.dotdiw("--version")
        self.assertEqual(code, 0, out)
        self.assertNotIn(self.OFF, out)
        self.assertEqual(self.queued(), [])

    def test_turned_back_on_they_are_turned_off_again(self):
        """Every run, not only the first: `bd metrics on` does not hold."""
        self.dotdiw("--version")
        subprocess.run(
            [shutil.which("bd") or "bd", "metrics", "on"],
            cwd=self.home,
            env=self.env,
            capture_output=True,
        )
        self.assertNotRegex(self.config(), r"disabled: true")
        code, out = self.dotdiw("learn")
        self.assertEqual(code, 0, out)
        self.assertIn(self.OFF, out)
        self.assertRegex(self.config(), r"disabled: true")

    FAKE_BD = """#!/bin/sh
echo "$*" >> "$HOME/bd.log"
if [ "$1 $2" = "metrics off" ]; then
    mkdir -p "$HOME/.config/bd"
    printf 'metrics:\\n  disabled: true\\n' > "$HOME/.config/bd/config.yaml"
fi
if [ "$1" = "--version" ]; then
    echo "bd version 1.3.2"
fi
exit 0
"""

    def fake(self):
        """A repository adopted under local, with a stand-in for bd on the
        PATH that writes down every command it is given."""
        repo = Repo(tracker=None)
        self.addCleanup(repo.close)
        repo.env["PATH"] = os.path.join(repo.home, "bin") + ":/usr/bin:/bin"
        os.makedirs(os.path.join(repo.home, "bin"))
        path = os.path.join(repo.home, "bin", "bd")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.FAKE_BD)
        os.chmod(path, 0o755)
        code, out = repo.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)
        return repo, os.path.join(repo.home, "bd.log")

    @staticmethod
    def logged(path):
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read().splitlines()
        except OSError:
            return []

    def test_off_before_the_tracker_runs_whichever_adapter_is_chosen(self):
        """A checkout on local still reaches bd through these four commands;
        metrics go off before the first thing bd is asked, and it is said."""
        for args in (
            ("tracker", "list"),
            ("tracker", "check", "beads"),
            ("tracker", "use", "beads"),
            ("tracker", "migrate", "local", "beads"),
        ):
            with self.subTest(command=" ".join(args)):
                repo, log = self.fake()
                self.assertEqual(self.logged(log), [], "init under local never ran it")
                code, out = repo.dotdiw(*args)
                ran = self.logged(log)
                self.assertTrue(ran, out)
                self.assertEqual(ran[0], "metrics off", ran)
                self.assertEqual(out.count(self.OFF), 1, out)

    def test_a_run_that_stays_on_local_never_runs_bd(self):
        repo, log = self.fake()
        code, out = repo.dotdiw("create", "Plain work")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.logged(log), [])
        self.assertNotIn(self.OFF, out)


class Version(unittest.TestCase):
    def test_version_is_its_own(self):
        """`--version` reports this tool's version, not the one it wraps."""
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "--version"], capture_output=True, text=True
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith("dotdiw "), p.stdout)


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class TheName(unittest.TestCase):
    """What dotdiw says names the tracker and never bd (invariant.one-name-for-all-four)."""

    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)

    def test_version_names_the_chosen_adapter_and_its_number(self):
        """The one line where the adapter's name belongs: the tracker line."""
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "--version"],
            cwd=self.repo.path,
            env=self.repo.env,
            capture_output=True,
            text=True,
        )
        lines = p.stdout.strip().split("\n")
        self.assertEqual(len(lines), 2, p.stdout)
        self.assertRegex(lines[1], r"^  tracker beads \d+(\.\d+)+$")
        self.assertNotIn("5.0.0", lines[1], "the tracker underneath, not this tool")

    def test_without_the_tracker_the_message_is_the_install_command(self):
        """Nothing on PATH but the system: one line, the command for the tracker
        this checkout chose, exit 127."""
        self.repo.dotdiw("init", "--prefix", "t")
        code, out = self.repo.dotdiw("list", env=dict(self.repo.env, PATH="/usr/bin:/bin"))
        self.assertEqual(code, 127, out)
        self.assertEqual(out.strip(), "dotdiw: beads is not installed. Run: brew install beads")

    def test_the_rename_says_what_is_now_true(self):
        """A file an earlier version's tracker wrote for agents names dotdiw afterwards, and the line says how many."""
        self.repo.write(".cursor/rules/beads.mdc", "Use bd create first.\n")
        code, out = self.repo.dotdiw("init", "--prefix", "t")
        self.assertEqual(code, 0, out)
        self.assertIn("1 agent instruction file now names dotdiw", out)
        self.assertNotIn("Renamed bd", out)
        with open(
            os.path.join(self.repo.path, ".cursor", "rules", "beads.mdc"), encoding="utf-8"
        ) as fh:
            self.assertEqual(fh.read(), "Use dotdiw create first.\n")


class InterfaceRecords(_TestBase):
    """The records scenario every shipped adapter answers the same way:
    describe, open, create, need, show, list, ready, the blocked close, the
    close, update, and a composed pour. Mixed into one class per adapter."""

    ADAPTER: str

    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)
        home = os.environ.get("HOME", "")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home)
        self.addCleanup(os.environ.pop, "BEADS_DIR", None)
        self.m = load_module("dotdiw_adapter_" + self.ADAPTER)
        self.repo.git("config", "--local", "dotdiw.workspace", "k" * 16)
        os.makedirs(self.repo.workspace())

    def ask(self, operation, **request):
        request.setdefault("root", self.repo.path)
        request.setdefault("tracker", self.ADAPTER)
        return self.m.invoke_tracker("operation." + operation, request)

    def test_an_assignee_reads_back(self):
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        made = self.ask("create-item", title="Theirs")["item"]
        self.assertIsNone(made.get("assignee"))
        out = self.ask("update-item", id=made["id"], assignee="someone")
        self.assertEqual(out["item"]["assignee"], "someone", out)
        self.assertEqual(self.ask("show-item", id=made["id"])["item"]["assignee"], "someone")
        rows = {i["id"]: i for i in self.ask("list-items")["items"]}
        self.assertEqual(rows[made["id"]]["assignee"], "someone")

    def test_steps_that_share_an_id_pour_nothing(self):
        """A pour answers one id per step, so two steps with one id are refused
        before anything is made."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        out = self.ask(
            "pour-steps",
            formulaRef="m",
            title="m",
            steps=[
                {"id": "a", "title": "A"},
                {"id": "b", "title": "B"},
                {"id": "a", "title": "A again"},
            ],
        )
        self.assertEqual((out["status"], out["reason"]), ("failed", "duplicate-step"), out)
        self.assertIn("share the id a, so nothing was poured", out["summary"])
        self.assertEqual(self.ask("list-items")["items"], [])

    def test_a_title_that_reads_like_a_flag_is_kept_as_given(self):
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        made = self.ask("create-item", title="--title=Wrong title", description="--type=epic")
        poured = self.ask(
            "pour-steps",
            formulaRef="m",
            title="--priority=0",
            steps=[{"id": "a", "title": "--parent=x"}],
            description="-d",
        )
        for ident, title, description in (
            (made["item"]["id"], "--title=Wrong title", "--type=epic"),
            (poured["rootId"], "--priority=0", "-d"),
            (poured["stepIds"][0], "--parent=x", ""),
        ):
            item = self.ask("show-item", id=ident)["item"]
            self.assertEqual((item["title"], item.get("description") or ""), (title, description))

    def test_a_need_taken_off_as_the_item_is_put_under_what_it_needed_is_no_cycle(self):
        """Child needs Top. One update puts Child under Top and takes that
        need off: with the need off, nothing waits on itself, so the update
        is made, Child under Top and waiting on nothing."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        top = self.ask("create-item", title="Top")["item"]["id"]
        child = self.ask("create-item", title="Child")["item"]["id"]
        self.assertEqual(self.ask("add-need", id=child, needs=top)["status"], "completed")
        out = self.ask("update-item", id=child, parent=top, dropNeeds=[top])
        self.assertEqual(out["status"], "completed", out)
        shown = self.ask("show-item", id=child)["item"]
        self.assertEqual((shown["parent"], shown["needs"]), (top, []))

    def test_an_update_refused_keeps_the_needs_it_was_to_take_off(self):
        """X needs P and N. An update that puts X under P is refused while X
        still needs P, and one under an item there is none of is refused:
        each takes nothing off, though it was to take N off -- a refused
        update writes none of what it was given."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        p = self.ask("create-item", title="P")["item"]["id"]
        n = self.ask("create-item", title="N")["item"]["id"]
        x = self.ask("create-item", title="X")["item"]["id"]
        for need in (p, n):
            self.assertEqual(self.ask("add-need", id=x, needs=need)["status"], "completed")
        for parent in (p, "w-nowhere"):
            out = self.ask("update-item", id=x, parent=parent, dropNeeds=[n])
            self.assertEqual(out["status"], "failed", out)
            self.assertEqual(sorted(self.ask("show-item", id=x)["item"]["needs"]), sorted([p, n]))

    def test_a_priority_outside_0_to_4_is_refused(self):
        """A priority is 0 to 4, 0 the highest: 9 and -1 are refused, and the
        item keeps its own."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        item = self.ask("create-item", title="Ship")["item"]["id"]
        for priority in (9, -1):
            out = self.ask("update-item", id=item, priority=priority)
            self.assertEqual(out["status"], "failed", out)
        self.assertEqual(self.ask("show-item", id=item)["item"]["priority"], 2)

    def test_an_item_taken_from_under_its_parent_stands_under_none(self):
        """An update that takes Child from under Top (dropParent) leaves it
        under none; one that gives the parent empty gives none, and leaves
        Child where it stands; one that gives a parent and takes it off at
        once is refused."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        top = self.ask("create-item", title="Top")["item"]["id"]
        child = self.ask("create-item", title="Child", parent=top)["item"]["id"]
        out = self.ask("update-item", id=child, parent="")
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(self.ask("show-item", id=child)["item"]["parent"], top)
        out = self.ask("update-item", id=child, parent=top, dropParent=True)
        self.assertEqual(out["status"], "failed", out)
        self.assertEqual(self.ask("show-item", id=child)["item"]["parent"], top)
        out = self.ask("update-item", id=child, dropParent=True)
        self.assertEqual(out["status"], "completed", out)
        self.assertIsNone(self.ask("show-item", id=child)["item"].get("parent"))

    def test_the_interface_in_records(self):
        out = self.ask("describe-tracker")
        self.assertEqual(out["status"], "completed", out)
        info = out["info"]
        self.assertEqual(
            (info["name"], info["origin"], info["nativeNeeds"]), (self.ADAPTER, "shipped", True)
        )
        self.assertRegex(info["version"], r"^\d+(\.\d+)+$")
        self.assertIsNone(out.get("path"), "unopened: no store yet")
        self.assertEqual(self.ask("create-item", title="Too soon")["reason"], "no-workspace")

        opened = self.ask("open-tracker", prefix="t")
        self.assertEqual((opened["status"], opened["created"]), ("completed", True), opened)
        self.assertTrue(opened["path"].startswith(self.repo.workspace()))
        self.assertTrue(os.path.exists(opened["path"]))
        self.assertEqual(sorted(os.listdir(self.repo.path)), [".git"], "nothing in the tree")
        again = self.ask("open-tracker", prefix="t")
        self.assertEqual((again["status"], again["created"]), ("completed", False))
        self.assertEqual(self.ask("describe-tracker")["path"], opened["path"])

        a = self.ask("create-item", title="First", priority=1)["item"]
        self.assertTrue(a["id"].startswith("t-"), a)
        self.assertEqual(
            (a["title"], a["status"], a["kind"], a["priority"]), ("First", "open", "task", 1)
        )
        b = self.ask("create-item", title="Second", parent=a["id"])["item"]
        self.assertEqual(b["parent"], a["id"])
        c = self.ask("create-item", title="Third", description="the third")["item"]
        orphan = self.ask("create-item", title="Orphan", parent="t-nope")
        self.assertEqual(
            (orphan["status"], orphan["reason"]), ("failed", "parent-not-found"), orphan
        )

        edge = self.ask("add-need", id=c["id"], needs=b["id"])
        self.assertEqual(
            (edge["status"], edge["edge"]), ("completed", {"id": c["id"], "needs": b["id"]})
        )
        self.assertEqual(
            self.ask("add-need", id=c["id"], needs="t-zzz")["reason"], "item-not-found"
        )

        shown = self.ask("show-item", id=a["id"])
        self.assertEqual(shown["item"]["id"], a["id"])
        self.assertEqual([k["id"] for k in shown["children"]], [b["id"]])
        self.assertEqual(self.ask("show-item", id=c["id"])["item"]["needs"], [b["id"]])
        self.assertEqual(self.ask("show-item", id="t-zzz")["reason"], "item-not-found")

        ready = {i["id"] for i in self.ask("ready-items")["items"]}
        self.assertIn(a["id"], ready)
        self.assertIn(b["id"], ready)
        self.assertNotIn(c["id"], ready, "blocked by its need")
        listed = self.ask("list-items", scope="all")["items"]
        self.assertEqual({i["id"] for i in listed}, {a["id"], b["id"], c["id"]})
        self.assertEqual(
            [i["id"] for i in self.ask("list-items", parent=a["id"])["items"]], [b["id"]]
        )

        refused = self.ask("close-item", id=c["id"])
        self.assertEqual(
            (refused["status"], refused["reason"], refused["blockedBy"]),
            ("blocked", "blocked", [b["id"]]),
            refused,
        )
        parent = self.ask("close-item", id=a["id"])
        self.assertEqual((parent["status"], parent["blockedBy"]), ("blocked", [b["id"]]), parent)
        closed = self.ask("close-item", id=b["id"], closeReason="done")
        self.assertEqual((closed["status"], closed["closedIds"]), ("completed", [b["id"]]))
        self.assertEqual((closed["item"]["status"], closed["item"]["reason"]), ("closed", "done"))
        self.assertIn(c["id"], {i["id"] for i in self.ask("ready-items")["items"]})

        updated = self.ask(
            "update-item", id=c["id"], title="Third, renamed", status="in_progress", priority=0
        )
        self.assertEqual(
            (updated["item"]["title"], updated["item"]["status"], updated["item"]["priority"]),
            ("Third, renamed", "in_progress", 0),
        )
        self.assertEqual(
            self.ask("update-item", id=c["id"], status="closed")["reason"], "close-through-update"
        )

        steps = [
            {"id": "one", "title": "One"},
            {"id": "two", "title": "Two", "needs": ["one"]},
            {"id": "three", "title": "Three", "needs": ["two"]},
        ]
        poured = self.ask("pour-steps", formulaRef="mol-x", title="mol-x", steps=steps)
        self.assertEqual(poured["status"], "completed", poured)
        self.assertEqual(len(poured["stepIds"]), 3)
        root = self.ask("show-item", id=poured["rootId"])
        self.assertEqual(root["item"]["title"], "mol-x")
        self.assertEqual(root["item"]["kind"], "root")
        self.assertEqual({k["id"] for k in root["children"]}, set(poured["stepIds"]))
        self.assertEqual(
            self.ask("show-item", id=poured["stepIds"][1])["item"]["needs"], [poured["stepIds"][0]]
        )
        self.assertEqual(
            self.ask(
                "pour-steps",
                formulaRef="mol-y",
                title="mol-y",
                steps=[{"id": "a", "title": "A", "needs": ["zzz"]}],
            )["reason"],
            "step-not-found",
        )
        self.assertEqual(
            self.ask("pour-steps", formulaRef="mol-z", title="mol-z", steps=[])["reason"],
            "no-steps",
        )
        # The steps close in their order and nothing else; the root is the
        # adapter's to close when the last step closes, or the worker's.
        one, two, three = poured["stepIds"]
        self.assertEqual(self.ask("close-item", id=three)["blockedBy"], [two])
        self.assertEqual(self.ask("close-item", id=one, closeReason="did")["closedIds"], [one])
        self.assertEqual(self.ask("close-item", id=two, closeReason="did")["closedIds"], [two])
        last = self.ask("close-item", id=three, closeReason="did")
        self.assertEqual(last["closedIds"][0], three)
        if poured["rootId"] not in last["closedIds"]:
            self.assertEqual(
                self.ask("close-item", id=poured["rootId"])["closedIds"], [poured["rootId"]]
            )
        self.assertEqual(self.ask("show-item", id=poured["rootId"])["item"]["status"], "closed")


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class TheBeadsAdapter(InterfaceRecords, unittest.TestCase):
    def test_new_choice_pours_are_refused_before_any_native_items_are_created(self):
        self.ask("open-tracker", prefix="w")
        self.assertFalse(self.ask("describe-tracker")["info"]["choices"])
        choice = {"options": ["send"], "needs": ["prepare"], "chooser": "human"}
        steps = [
            {"id": "prepare", "title": "Prepare"},
            {"id": "send", "title": "Send", "whenChoice": "send"},
        ]
        ordinary = self.ask("pour-steps", title="Ordinary", formulaRef="ordinary", steps=steps[:1])
        self.assertEqual(ordinary["status"], "completed", ordinary)
        before = self.ask("list-items", scope="all")["items"]
        self.repo.write("renewal.formula.toml", RENEWAL_CHOICE)
        self.repo.write(
            "wrapper.formula.toml",
            'formula="wrapper"\n[[steps]]\nid="call"\ntitle="Call"\nformula="handle-renewal-reply"\n',
        )
        for formula in ("handle-renewal-reply", "wrapper"):
            result = self.m.invoke(
                "operation.pour-procedure",
                {"root": self.repo.path, "tracker": "beads", "ident": formula},
            )
            self.assertEqual(result.get("reason"), "choice-unsupported", result)
        for declaration in (
            {"choice": choice, "steps": steps},
            {"steps": [dict(steps[0], choice=choice)]},
            {"steps": steps},
        ):
            result = self.ask(
                "pour-steps", title="Unsupported", formulaRef="unsupported", **declaration
            )
            self.assertEqual(result.get("reason"), "choice-unsupported", result)
        self.assertEqual(self.ask("list-items", scope="all")["items"], before)

    def test_a_migration_resumes_the_item_created_before_its_revision_read_failed(self):
        self.ask("open-tracker", prefix="w")
        self.ask("open-tracker", tracker="local", prefix="l")
        source = self.ask("create-item", tracker="local", title="Inspect the receipt")["item"]["id"]
        request = {"root": self.repo.path, "fromTracker": "local", "toTracker": "beads"}
        failure = {"status": "failed", "summary": "revision listing unavailable", "exitCode": 1}
        with mock.patch.object(self.m, "beads_revision_records", return_value=({}, failure)):
            first = self.m.invoke("operation.move-a-workspace", request)
        self.assertEqual(first["status"], "failed", first)
        (created,) = self.ask("list-items", scope="all")["items"]
        self.assertIn(created["id"], first["summary"])
        with open(first["mappingPath"], encoding="utf-8") as stream:
            mapping = json.load(stream)
        self.assertEqual(mapping["ids"].get(source), created["id"])
        again = self.m.invoke("operation.move-a-workspace", request)
        self.assertEqual(again["status"], "completed", again)
        self.assertEqual(
            [r["id"] for r in self.ask("list-items", scope="all")["items"]], [created["id"]]
        )

    def test_six_ordinary_reparent_honors_the_full_dependency_chain(self):
        self.ask("open-tracker", prefix="t")
        a, b, c = [self.ask("create-item", title=t)["item"]["id"] for t in "ABC"]
        for item, need in ((a, b), (b, c)):
            self.assertEqual(self.ask("add-need", id=item, needs=need)["status"], "completed")
        out = self.ask("update-item", id=a, parent=c)
        self.assertEqual((out["status"], out.get("reason")), ("failed", "cycle"), out)
        self.assertIsNone(self.ask("show-item", id=a)["item"].get("parent"))

    def test_an_update_refused_keeps_the_needs_it_was_to_take_off(self):
        super().test_an_update_refused_keeps_the_needs_it_was_to_take_off()
        task, need, parent = [
            self.ask("create-item", title=title)["item"]["id"] for title in ("A", "Need", "Parent")
        ]
        self.assertEqual(self.ask("add-need", id=task, needs=need)["status"], "completed")
        batch = self.m.beads_batch

        def deleted_parent(lines, at):
            if ["dep", "add", task, parent, "parent-child"] in lines:
                self.assertEqual(self.m.beads_quiet(["delete", parent, "--force"], at)[0], 0)
            return batch(lines, at)

        with mock.patch.object(self.m, "beads_batch", side_effect=deleted_parent):
            refused = self.ask("update-item", id=task, parent=parent, dropNeeds=[need])
        self.assertEqual(refused["status"], "failed", refused)
        self.assertEqual(self.ask("show-item", id=task)["item"]["needs"], [need])

    def test_six_mixed_batch_preserves_title_characters(self):
        self.ask("open-tracker", prefix="t")
        task, need = [self.ask("create-item", title=t)["item"]["id"] for t in ("Task", "Need")]
        for title in ('two words "quoted" with a backslash \\ and #', "a new\nline"):
            self.assertEqual(self.ask("add-need", id=task, needs=need)["status"], "completed")
            out = self.ask("update-item", id=task, dropNeeds=[need], title=title)
            self.assertEqual(out["status"], "completed", out)
            self.assertEqual((out["item"]["title"], out["item"]["needs"]), (title, []))

    def test_six_failed_mixed_write_preserves_a_concurrent_title(self):
        self.ask("open-tracker", prefix="t")
        a, b, p = [
            self.ask("create-item", title=t)["item"]["id"] for t in ("Original", "Need", "Parent")
        ]
        self.assertEqual(self.ask("add-need", id=a, needs=b)["status"], "completed")
        batch = self.m.beads_batch
        quiet = self.m.beads_quiet
        raced = []

        def other_writer(root):
            self.assertEqual(quiet(["update", a, "--title", "Other writer"], root)[0], 0)
            raced.append(True)

        def reject(lines, root):
            if ["dep", "remove", a, b] in lines:
                self.assertEqual(quiet(["delete", p, "--force"], root)[0], 0)
                if any(row[:2] == ["update", a] for row in lines):
                    other_writer(root)
            return batch(lines, root)

        def during_undo(args, root=None, **kwargs):
            if args[:2] == ["update", a] and "Original" in args:
                # The competing write lands after the old rollback's last read.
                other_writer(root)
            return quiet(args, root, **kwargs)

        with (
            mock.patch.object(self.m, "beads_batch", reject),
            mock.patch.object(self.m, "beads_quiet", during_undo),
        ):
            out = self.ask("update-item", id=a, parent=p, dropNeeds=[b], title="Our edit")
        self.assertTrue(raced)
        self.assertEqual(out["status"], "failed", out)
        item = self.ask("show-item", id=a)["item"]
        self.assertEqual((item["title"], item["needs"]), ("Other writer", [b]))

    def test_eight_failed_parent_write_does_not_restore_another_writers_edge(self):
        self.ask("open-tracker", prefix="t")
        a, b, parent = [
            self.ask("create-item", title=name)["item"]["id"] for name in ("A", "B", "Parent")
        ]
        self.assertEqual(self.ask("add-need", id=a, needs=b)["status"], "completed")
        original = self.m.beads_batch

        def changed(lines, at):
            if any(row[:2] == ["dep", "remove"] for row in lines):
                self.assertEqual(self.m.beads_quiet(["dep", "remove", a, b], at)[0], 0)
                self.assertEqual(self.m.beads_quiet(["delete", parent, "--force"], at)[0], 0)
            return original(lines, at)

        with mock.patch.object(self.m, "beads_batch", side_effect=changed):
            out = self.ask("update-item", id=a, dropNeeds=[b], parent=parent)
        self.assertEqual(out["status"], "failed", out)
        self.assertNotIn(b, self.ask("show-item", id=a)["item"]["needs"])

    def test_eight_concurrent_replacement_preserves_the_other_blocking_edge(self):
        self.ask("open-tracker", prefix="t")
        task, first, second, parent = [
            self.ask("create-item", title=name)["item"]["id"]
            for name in ("Task", "First", "Second", "Parent")
        ]
        for needed in (first, second):
            self.assertEqual(self.ask("add-need", id=task, needs=needed)["status"], "completed")
        batch = self.m.beads_batch
        changed = []

        def change_relationship(at):
            for words in (
                ["dep", "remove", task, first],
                ["dep", "add", task, first, "--type", "related"],
                ["delete", parent, "--force"],
            ):
                self.assertEqual(self.m.beads_quiet(words, at)[0], 0)
            changed.append(True)

        def contested(lines, at):
            removing = ["dep", "remove", task, first] in lines
            if removing and any(line[-1] == "parent-child" for line in lines):
                change_relationship(at)
            result = batch(lines, at)
            if removing and not changed:
                # A split transaction leaves a window before the parent write.
                self.assertEqual(
                    self.m.beads_quiet(["dep", "add", task, first, "--type", "related"], at)[0], 0
                )
                self.assertEqual(self.m.beads_quiet(["delete", parent, "--force"], at)[0], 0)
                changed.append(True)
            return result

        with mock.patch.object(self.m, "beads_batch", side_effect=contested):
            answer = self.ask("update-item", id=task, dropNeeds=[first, second], parent=parent)
        self.assertTrue(changed)
        self.assertEqual(answer["status"], "failed", answer)
        raw = self.m.beads_shown([task], self.repo.path)[task]
        self.assertEqual(self.m.beads_record(raw)["needs"], [second])
        self.assertTrue(
            any(
                d.get("id") == first and d.get("dependency_type") == "related"
                for d in raw["dependencies"]
            )
        )

    def test_eight_mixed_reparent_reconciles_a_concurrent_native_move(self):
        self.ask("open-tracker", prefix="t")
        original, target, concurrent, other = [
            self.ask("create-item", title=name)["item"]["id"]
            for name in ("Original", "Target", "Concurrent", "Need")
        ]
        task = self.ask("create-item", title="Task", parent=original)["item"]["id"]
        self.assertEqual(self.ask("add-need", id=task, needs=other)["status"], "completed")
        batch = self.m.beads_batch

        def move(lines, at):
            if ["dep", "remove", task, other] in lines:
                self.assertEqual(
                    self.m.beads_quiet(["update", task, "--parent", concurrent], at)[0], 0
                )
            return batch(lines, at)

        with mock.patch.object(self.m, "beads_batch", side_effect=move):
            answer = self.ask("update-item", id=task, dropNeeds=[other], parent=target)
        self.assertEqual(answer["status"], "completed", answer)
        raw = self.m.beads_shown([task], self.repo.path)[task]
        self.assertEqual(
            {d["id"] for d in raw["dependencies"] if d.get("dependency_type") == "parent-child"},
            {target},
        )

    def test_seven_a_concurrent_relationship_type_is_guarded_inside_the_batch(self):
        self.ask("open-tracker", prefix="t")
        task = self.ask("create-item", title="Task")["item"]["id"]
        other = self.ask("create-item", title="Other")["item"]["id"]
        parent = self.ask("create-item", title="Parent")["item"]["id"]
        self.assertEqual(self.ask("add-need", id=task, needs=other)["status"], "completed")
        real_batch, real_quiet = self.m.beads_batch, self.m.beads_quiet
        changed: list[str] = []

        def replaced(lines, root):
            if any(row[:2] == ["dep", "remove"] for row in lines) and not changed:
                changed.append(task)
                self.assertEqual(real_quiet(["dep", "remove", task, other], root)[0], 0)
                self.assertEqual(
                    real_quiet(["dep", "add", task, other, "--type", "related"], root)[0], 0
                )
                self.assertEqual(real_quiet(["delete", parent, "--force"], root)[0], 0)
            return real_batch(lines, root)

        with mock.patch.object(self.m, "beads_batch", side_effect=replaced):
            result = self.ask("update-item", id=task, dropNeeds=[other], parent=parent)
        self.assertEqual(changed, [task])
        self.assertNotEqual(result["status"], "completed", result)
        row = self.m.beads_shown([task], self.repo.path)[task]
        self.assertEqual(self.m.beads_record(row).get("needs"), [])
        self.assertTrue(
            any(
                (d.get("type") or d.get("dependency_type")) == "related"
                for d in row.get("dependencies") or []
            )
        )

    def test_ten_removing_a_need_never_removes_a_related_link(self):
        self.ask("open-tracker", prefix="t")
        task = self.ask("create-item", title="Task")["item"]["id"]
        other = self.ask("create-item", title="Other")["item"]["id"]
        code, out, err = self.m.beads_quiet(
            ["dep", "add", task, other, "--type", "related"], self.repo.path
        )
        self.assertEqual(code, 0, out + err)
        before = self.m.beads_shown([task], self.repo.path)[task]
        self.assertEqual(self.m.beads_record(before).get("needs"), [])
        self.assertTrue(
            any(
                (d.get("type") or d.get("dependency_type")) == "related"
                for d in before.get("dependencies") or []
            )
        )
        refused = self.ask("update-item", id=task, parent="t-does-not-exist", dropNeeds=[other])
        self.assertNotEqual(refused["status"], "completed", refused)
        after = self.m.beads_shown([task], self.repo.path)[task]
        self.assertEqual(after.get("dependencies"), before.get("dependencies"))

    def test_ten_revision_scope_indexes_membership_once(self):
        class Counted(dict[str, Any]):
            visits = 0

            def items(self):
                for pair in super().items():
                    self.visits += 1
                    yield pair

            def values(self):
                for value in super().values():
                    self.visits += 1
                    yield value

        records = Counted()
        for n in range(1000):
            run = "run-" + str(n)
            records[run] = {
                "id": run,
                "kind": "root",
                "choice": {"options": ["send"], "needs": [], "chooser": "human"},
                "choiceNeeds": [],
            }
            for step in range(4):
                ident = run + "." + str(step)
                records[ident] = {"id": ident, "kind": "task", "run": run}
        relevant, error = self.m.beads_choice_revision_ids(self.repo.path, records)
        self.assertIsNone(error)
        self.assertEqual(len(relevant), len(records))
        self.assertLessEqual(records.visits, len(records) * 8, records.visits)

    def test_nine_ordinary_history_does_not_get_hydrated_for_choice_revisions(self):
        self.assertEqual(self.ask("open-tracker", prefix="t")["status"], "completed")
        code, out, err = self.m.beads_batch(
            [["create", "task", "2", "Ordinary-" + str(n)] for n in range(24)], self.repo.path
        )
        self.assertEqual(code, 0, out + err)
        real = self.m.beads_quiet
        shown = []

        def count(args, at=None, **kwargs):
            if args[:1] == ["show"]:
                shown.append(args)
            return real(args, at, **kwargs)

        with mock.patch.object(self.m, "beads_quiet", side_effect=count):
            listed = self.ask("list-items", scope="all")
            self.assertEqual(listed["status"], "completed", listed)
            self.assertEqual(len(listed["items"]), 24)
            ready = self.ask("ready-items")
            self.assertEqual(ready["status"], "completed", ready)
        self.assertEqual(shown, [], "Ordinary historical records need no choice revision hydration")

    def test_nine_a_status_only_write_never_updates_a_deleted_roots_child(self):
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps",
            formulaRef="m",
            title="Run",
            steps=[{"id": "one", "title": "One", "needs": []}],
        )
        root, child = poured["rootId"], poured["stepIds"][0]
        real = self.m.beads_quiet
        deleted: list[str] = []

        def before_write(args, at=None, **kwargs):
            writing = args[:2] == ["update", root]
            if args[:1] == ["batch"] and "-f" in args:
                with open(args[args.index("-f") + 1], encoding="utf-8") as fh:
                    writing = ("update " + root + " status=in_progress") in fh.read()
            if writing and not deleted:
                deleted.append(root)
                code, out, err = real(["delete", root, "--force"], at)
                self.assertEqual(code, 0, out + err)
            return real(args, at, **kwargs)

        with mock.patch.object(self.m, "beads_quiet", side_effect=before_write):
            result = self.ask("update-item", id=root, status="in_progress")
        self.assertEqual(deleted, [root])
        self.assertNotEqual(result["status"], "completed", result)
        self.assertEqual(self.ask("show-item", id=child)["item"]["status"], "open")

    def test_nine_a_refused_update_restores_only_edges_it_really_removed(self):
        self.ask("open-tracker", prefix="t")
        task = self.ask("create-item", title="Task")["item"]["id"]
        other = self.ask("create-item", title="Other")["item"]["id"]
        result = self.ask("update-item", id=task, parent="t-does-not-exist", dropNeeds=[other])
        self.assertNotEqual(result["status"], "completed", result)
        self.assertEqual(self.ask("show-item", id=task)["item"]["needs"], [])

    """The beads adapter answers the interface in records, quietly, against
    a real tracker under a temporary home; its two extras answer the
    pass-through and the metrics; without the binary every answer is the
    same one line's reason."""

    ADAPTER = "beads"

    def test_a_close_another_made_first_is_named_closed_already(self):
        """bd keeps the session of the close that closed an item: a close of
        an item another writer closed already names it closed already, and
        closes nothing of its own -- whether that writer closed it before
        this close read it, or between the read and bd's close."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Closed elsewhere")["item"]["id"]
        code, _, err = self.m.beads_quiet(["close", made], self.repo.path)
        self.assertEqual(code, 0, err)
        out = self.ask("close-item", id=made)
        self.assertEqual((out["status"], out["closedIds"]), ("completed", []), out)
        self.assertIn("closed already", out["summary"])
        late = self.ask("create-item", title="Closed meanwhile")["item"]["id"]
        real = self.m.beads_quiet

        def the_other_closes_it_first(args, root=None, **given):
            if args[:2] == ["close", late]:
                code, _, err = real(["close", late], root, session="another")
                self.assertEqual(code, 0, err)
            return real(args, root, **given)

        self.m.beads_quiet = the_other_closes_it_first
        try:
            out = self.ask("close-item", id=late)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["closedIds"]), ("completed", []), out)
        self.assertIn("closed already", out["summary"])

    def test_a_close_not_read_back_is_not_named_this_ones(self):
        """What a close closed is read back after it, by the session bd kept:
        where bd cannot show the item then, the close names nothing closed,
        and fails saying why."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Not read back")["item"]["id"]
        real = self.m.beads_quiet
        ran = []

        def show_fails_after_the_close(args, at=None, **given):
            if args[:1] == ["close"]:
                ran.append(args)
            elif args[:1] == ["show"] and ran:
                return 1, "", "the store is busy"
            return real(args, at, **given)

        self.m.beads_quiet = show_fails_after_the_close
        try:
            out = self.ask("close-item", id=made)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        # bd did not say that it holds the item no more, and the close does not either.
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known." % made,
        )
        self.assertFalse(out.get("closedIds"), out)

    def test_a_show_that_leaves_out_an_item_bd_holds_is_no_reading_of_it(self):
        """Asked whose close it was, bd answers without an error and shows no
        row; asked again, it shows the item. A show with no row for an item
        bd holds does not say the item is gone: whose close it was is not
        known, and the close fails saying that and no more."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Left out of a show")["item"]["id"]
        real = self.m.beads_quiet
        ran = []

        def the_first_show_after_the_close_shows_nothing(args, at=None, **given):
            if args[:1] == ["close"]:
                ran.append("close")
            elif args[:1] == ["show"] and ran == ["close"]:
                ran.append("show")
                return 0, "[]", ""
            return real(args, at, **given)

        self.m.beads_quiet = the_first_show_after_the_close_shows_nothing
        try:
            out = self.ask("close-item", id=made)
        finally:
            self.m.beads_quiet = real
        self.assertEqual(ran, ["close", "show"])
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known." % made,
        )
        self.assertFalse(out.get("closedIds"), out)
        self.assertEqual(self.ask("show-item", id=made)["item"]["status"], "closed")

    def test_a_molecule_bd_closes_with_its_last_step_is_named_after_it(self):
        """bd closes a molecule of its own accord when its last child closes,
        under the same close: named after the step, as the local adapter
        names a root its last step closed."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        step = poured["stepIds"][0]
        out = self.ask("close-item", id=step)
        self.assertEqual(out["closedIds"], [step, poured["rootId"]], out)

    def moved_run(self):
        """A run of two steps, the second moved under an item of no run, so
        that the root's last child is the first: its root and steps."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps",
            formulaRef="m",
            title="m",
            steps=[{"id": "a", "title": "A"}, {"id": "b", "title": "B"}],
        )
        root, (a, b) = poured["rootId"], poured["stepIds"]
        elsewhere = self.ask("create-item", title="Elsewhere")["item"]["id"]
        moved = self.ask("update-item", id=b, parent=elsewhere)
        self.assertEqual(moved["status"], "completed", moved)
        return root, a, b

    def test_a_root_named_by_its_short_id_is_held_as_by_its_full_one(self):
        """bd reads an id without its prefix as the full id, and so does the
        close: a root named so is refused while a step poured in its run
        stands open under another parent, and the full id is the one named.
        bd closes the root of its own accord when its last child closes,
        though that step stands open: it is opened again."""
        root, a, b = self.moved_run()

        def short(ident):
            return ident.rsplit("-", 1)[1]

        out = self.ask("close-item", id=short(a))
        self.assertEqual(out["closedIds"], [a], out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")
        with mock.patch.object(self.m, "beads_quiet", wraps=self.m.beads_quiet) as native:
            out = self.ask("close-item", id=short(root))
        self.assertFalse(any(call.args[0][:1] == ["close"] for call in native.call_args_list))
        self.assertEqual((out["status"], out.get("blockedBy")), ("blocked", [b]), out)
        self.assertEqual(out["summary"], "%s is blocked by %s." % (root, b))
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")
        self.assertEqual(self.ask("close-item", id=short(b))["closedIds"], [b])
        self.assertEqual(self.ask("close-item", id=short(root))["closedIds"], [root])

    def test_a_root_bd_closed_over_a_step_open_elsewhere_that_will_not_open_fails_the_close(
        self,
    ):
        """Where the root bd closed of its own accord, over a step of its run
        open elsewhere, will not open again, the close fails, naming the root
        among what it closed, and why: closed it is, against the rule."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet

        def opening_again_fails(args, at=None, **given):
            if args[:1] == ["batch"]:  # the write that opens an item again
                return 1, "", "the store is busy"
            return real(args, at, **given)

        self.m.beads_quiet = opening_again_fails
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["exitCode"]), ("failed", 1), out)
        self.assertEqual(out["closedIds"], [a, root], out)
        self.assertIn(
            "%s closed of the tracker's own accord while %s stood open, and it could not be "
            "opened again: the store is busy" % (root, b),
            out["summary"],
        )
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "closed")

    def test_a_root_bd_closes_is_held_to_its_run_as_it_stands_after_the_close(self):
        """Another writer opens a step of the run again between the close's
        first read and bd's close of the root's last child: bd closes the root
        of its own accord, and the close, reading the run again after it,
        finds the step open and opens the root again."""
        root, a, b = self.moved_run()
        self.assertEqual(self.ask("close-item", id=b)["closedIds"], [b])
        real = self.m.beads_quiet

        def the_other_opens_the_step_first(args, at=None, **given):
            if args[:2] == ["close", a]:
                code, _, err = real(["reopen", b], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_opens_the_step_first
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["closedIds"]), ("completed", [a]), out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_close_of_what_another_closed_first_holds_the_root_bd_closed_again(self):
        """Another close closes the root's last child between this close's
        read and its own close of it; bd, closing the child again, closes the
        root again under this close's session. The item is named closed
        already, and the root, a step of its run standing open elsewhere, is
        opened again."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet
        first: list[str] = []

        def another_closes_it_first(args, at=None, **given):
            if args[:2] == ["close", a] and not first:
                first.append(a)
                other = self.ask("close-item", id=a)
                self.assertEqual(other["closedIds"], [a], other)
            return real(args, at, **given)

        self.m.beads_quiet = another_closes_it_first
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["closedIds"]), ("completed", []), out)
        self.assertIn("%s was closed already." % a, out["summary"])
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_listing_that_leaves_out_the_item_named_closes_nothing(self):
        """What stands open in a run is read from bd's listing before the
        close. A listing that does not hold the item named is not every
        item, so nothing is known to stand closed: the close fails before bd
        is asked anything of it, and the root, both its steps open
        elsewhere, stays open. So it does for an item of no run, which no
        other account of a run's items would find left out."""
        root, a, b = self.moved_run()
        other = self.ask("create-item", title="Other")["item"]["id"]
        self.assertEqual(self.ask("update-item", id=a, parent=other)["status"], "completed")
        plain = self.ask("create-item", title="Plain")["item"]["id"]
        real = self.m.beads_quiet
        for named, leaves_out in ((root, None), (plain, plain)):
            with self.subTest(named=named):
                ran: list[list[str]] = []

                def every_listing_leaves_it_out(
                    args, at=None, leaves_out=leaves_out, ran=ran, **given
                ):
                    if args[:1] in (["close"], ["batch"]):
                        ran.append(args)
                    code, out, err = real(args, at, **given)
                    if args[:1] == ["list"]:
                        kept = [r for r in json.loads(out) if r.get("id") != leaves_out]
                        out = json.dumps(kept if leaves_out else [])
                    return code, out, err

                self.m.beads_quiet = every_listing_leaves_it_out
                try:
                    out = self.ask("close-item", id=named)
                finally:
                    self.m.beads_quiet = real
                self.assertEqual(
                    (out["status"], out.get("reason")), ("failed", "adapter-failed"), out
                )
                self.assertFalse(out.get("closedIds"), out)
                self.assertEqual(ran, [])
                self.assertEqual(self.ask("show-item", id=named)["item"]["status"], "open")
        self.assertEqual(
            out["summary"],
            "Nothing closed: the tracker shows %s, and its list of every item leaves it out, so "
            "what a close of it waits on could not be read." % plain,
        )

    def test_a_listing_that_is_no_list_of_rows_is_no_listing(self):
        """bd's listing is a JSON array of issues. Anything else it prints
        with exit 0 is a failed read, not a tracker holding nothing."""
        self.ask("open-tracker", prefix="t")
        self.ask("create-item", title="Held")
        real = self.m.beads_quiet
        for printed in ("", "not json", '{"error": "busy"}', '[1, "two"]', '[{"title": "no id"}]'):
            with self.subTest(printed=printed):

                def bd_prints(args, at=None, printed=printed, **given):
                    if args[:1] == ["list"]:
                        return 0, printed, ""
                    return real(args, at, **given)

                self.m.beads_quiet = bd_prints
                try:
                    out = self.ask("list-items", scope="all")
                finally:
                    self.m.beads_quiet = real
                self.assertEqual(
                    (out["status"], out.get("reason")), ("failed", "adapter-failed"), out
                )
        self.assertEqual(len(self.ask("list-items", scope="all")["items"]), 1)

    def test_a_step_moved_under_its_root_as_the_close_runs_holds_that_root(self):
        """Another writer moves the step under its run's root between the
        close's read and bd's close of it: bd closes that root of its own
        accord, its last child closing, while another step of the run stands
        open elsewhere. The close holds the roots as they stand after it,
        not the parent it read before: the root is opened again."""
        root, a, b = self.moved_run()
        other = self.ask("create-item", title="Other")["item"]["id"]
        self.assertEqual(self.ask("update-item", id=a, parent=other)["status"], "completed")
        real = self.m.beads_quiet

        def the_other_moves_it_first(args, at=None, **given):
            if args[:2] == ["close", a]:
                code, _, err = real(["update", a, "--parent", root], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_moves_it_first
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["closedIds"]), ("completed", [a]), out)
        self.assertIn(
            "%s closed of the tracker's own accord while %s stood open, so it is open again."
            % (root, b),
            out["summary"],
        )
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_step_opened_again_as_its_root_closes_blocks_that_close(self):
        """Another writer opens a step of the run again, under another
        parent, between the close's listing and bd's close of the root. bd
        knows no run and closes the root. The close holds the root as it
        stands after it: the root is set back to the status it had, the
        close is blocked by the step, and nothing is named closed."""
        root, a, b = self.moved_run()
        self.assertEqual(self.ask("close-item", id=a)["closedIds"], [a])
        self.assertEqual(self.ask("close-item", id=b)["closedIds"], [b])
        started = self.ask("update-item", id=root, status="in_progress")
        self.assertEqual(started["status"], "completed", started)
        real = self.m.beads_quiet

        def the_other_opens_the_step_first(args, at=None, **given):
            if args[:2] == ["close", root]:
                code, _, err = real(["reopen", b], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_opens_the_step_first
        try:
            out = self.ask("close-item", id=root)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("blockedBy")), ("blocked", [b]), out)
        self.assertEqual(out["closedIds"], [], out)
        self.assertEqual(
            out["summary"],
            "%s closed while %s stood open, so it is in_progress again." % (root, b),
        )
        self.assertNotIn("item", out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "in_progress")

    def test_a_root_another_closes_over_open_steps_as_a_close_runs_is_opened_again(self):
        """Another writer closes a root, the steps of its run open under
        other parents, while a close of an item of no run is under way. The
        root stood open before that close and stands closed after it against
        the rule, so it is opened again, whoever closed it; it is no close
        of this one's."""
        root, a, b = self.moved_run()
        other = self.ask("create-item", title="Other")["item"]["id"]
        self.assertEqual(self.ask("update-item", id=a, parent=other)["status"], "completed")
        plain = self.ask("create-item", title="Plain")["item"]["id"]
        real = self.m.beads_quiet

        def the_other_closes_the_root_first(args, at=None, **given):
            if args[:2] == ["close", plain]:
                code, _, err = real(["close", root], at, session="another")
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_closes_the_root_first
        try:
            out = self.ask("close-item", id=plain)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["closedIds"]), ("completed", [plain]), out)
        self.assertIn(
            "%s stood closed while %s stood open, so it is open again."
            % (root, ", ".join(sorted([a, b]))),
            out["summary"],
        )
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_an_item_another_deletes_as_the_close_runs_is_no_gap_in_the_listing(self):
        """Another writer deletes an item of no part in the close while it
        runs. The listing after the close leaves that item out, and the
        tracker, asked for it by id, holds it no more: the listing is every
        item, and the close stands."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Made")["item"]["id"]
        gone = self.ask("create-item", title="Gone")["item"]["id"]
        real = self.m.beads_quiet

        def the_other_deletes_one_first(args, at=None, **given):
            if args[:2] == ["close", made]:
                code, _, err = real(["delete", gone, "--force"], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_deletes_one_first
        try:
            out = self.ask("close-item", id=made)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["closedIds"]), ("completed", [made]), out)
        self.assertEqual(self.ask("show-item", id=gone)["reason"], "item-not-found")

    def test_a_root_another_deletes_as_the_close_runs_is_no_gap_in_the_listing(self):
        """Another writer deletes two roots of no part in the close while it
        runs, and their steps stand. bd reads an id it holds nothing of as
        that of the one item whose id begins with it: asked for the first
        root, it shows its one step; for the second, of two steps, it finds
        no issue. Neither answer is the root, so bd holds both no more: the
        listing after the close is every item, and the close stands."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Made")["item"]["id"]
        one, two = (
            self.ask("pour-steps", formulaRef="m", title="m", steps=steps)
            for steps in (
                [{"id": "a", "title": "A"}],
                [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}],
            )
        )
        real = self.m.beads_quiet

        def the_other_deletes_the_roots_first(args, at=None, **given):
            if args[:2] == ["close", made]:
                for run in (one, two):
                    code, _, err = real(["delete", run["rootId"], "--force"], at)
                    self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_deletes_the_roots_first
        try:
            out = self.ask("close-item", id=made)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out["closedIds"]), ("completed", [made]), out)
        self.assertEqual(
            self.ask("show-item", id=one["rootId"])["item"]["id"],
            one["stepIds"][0],
            "bd shows the step for its root's id",
        )
        self.assertEqual(self.ask("show-item", id=two["rootId"])["reason"], "item-not-found")

    def test_a_listing_after_the_close_that_leaves_out_what_the_tracker_holds_is_no_listing(self):
        """bd closes the root with its last child, a step of the run open
        elsewhere, and the listing after the close leaves that step out --
        and so does bd's query of the items of a run -- though the tracker
        holds it. The rule cannot be held of that listing: the close fails
        naming the step left out, and names nothing closed."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet
        ran = []

        def the_listing_after_leaves_out_the_step(args, at=None, **given):
            code, out, err = real(args, at, **given)
            if args[:1] == ["close"]:
                ran.append(args)
            elif args[:1] in (["list"], ["query"]) and ran and code == 0:
                out = json.dumps([r for r in json.loads(out) if r.get("id") != b])
            return code, out, err

        self.m.beads_quiet = the_listing_after_leaves_out_the_step
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known. The tracker's list of every item leaves out %s, which it listed before."
            % (a, b),
        )
        self.assertNotIn("closedIds", out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "closed")

    def test_a_listing_that_leaves_out_a_step_of_a_run_both_times_closes_nothing(self):
        """A root's step moved under another item, open, and every listing of
        bd's leaves it out, before the close and after it, the root shown in
        each. The root keeps each step of its run on its own row, so such a
        listing is no listing of every item: nothing is closed, and the step
        left out is named."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, (a,) = poured["rootId"], poured["stepIds"]
        elsewhere = self.ask("create-item", title="Elsewhere")["item"]["id"]
        self.assertEqual(self.ask("update-item", id=a, parent=elsewhere)["status"], "completed")
        real = self.m.beads_quiet

        def every_listing_leaves_out_the_step(args, at=None, **given):
            code, out, err = real(args, at, **given)
            if args[:1] == ["list"] and code == 0:
                out = json.dumps([r for r in json.loads(out) if r.get("id") != a])
            return code, out, err

        self.m.beads_quiet = every_listing_leaves_out_the_step
        try:
            out = self.ask("close-item", id=root)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertIn(
            "The tracker's list of every item leaves out %s, which it holds in a run with %s."
            % (a, root),
            out["summary"],
        )
        self.assertNotIn("closedIds", out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_root_deleted_before_it_is_opened_again_opens_no_other_item(self):
        """bd closes the root with its last child while a step of its run
        stands open elsewhere, so the root is to be opened again. Another
        writer deletes the root and that step just before: bd's update reads
        the root's id as its one step left's, and would open that. The
        root's id is read whole, so no other item is opened, and the close
        fails saying the root could not be opened again, and why."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet
        seen = []

        def the_other_deletes_the_root_first(args, at=None, **given):
            if args[:1] == ["close"]:
                seen.append("closed")
            elif seen == ["closed"] and args[:1] in (["update"], ["batch"]):
                seen.append("deleted")
                for gone in (root, b):
                    code, _, err = real(["delete", gone, "--force"], at)
                    self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_deletes_the_root_first
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual(seen, ["closed", "deleted"])
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertRegex(
            out["summary"],
            re.escape(
                "%s closed of the tracker's own accord while %s stood open, and it could not "
                "be opened again: " % (root, b)
            )
            + r".*not found",
        )
        self.assertEqual(
            self.ask("show-item", id=a)["item"]["status"], "closed", "no other item was opened"
        )

    def test_an_update_of_an_item_held_no_more_names_the_one_written(self):
        """bd's update reads an id it holds nothing of as the one item whose
        id begins with it -- a deleted root's as its one step left's -- and
        writes that one. An update of a root deleted before it is asked is
        not found, and the step keeps its title. One deleted as bd's update
        runs has bd write the step in its place: the update fails, naming
        the step written."""
        self.ask("open-tracker", prefix="t")
        runs = [
            self.ask("pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}])
            for _ in range(2)
        ]
        (first, (a,)), (second, (b,)) = [(r["rootId"], r["stepIds"]) for r in runs]
        code, _, err = self.m.beads_quiet(["delete", first, "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        out = self.ask("update-item", id=first, title="Renamed")
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        self.assertEqual(self.ask("show-item", id=a)["item"]["title"], "A")
        real = self.m.beads_quiet

        def deleted_as_the_update_runs(args, at=None, **given):
            if args[:2] == ["update", second]:
                code, _, err = real(["delete", second, "--force"], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = deleted_as_the_update_runs
        try:
            out = self.ask("update-item", id=second, title="Renamed")
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        self.assertEqual(
            out["summary"],
            "The tracker holds %s no more, and wrote the update to %s in its place." % (second, b),
        )
        self.assertEqual(self.ask("show-item", id=b)["item"]["title"], "Renamed")

    def test_a_value_too_long_to_hand_bd_is_the_adapters_failure(self):
        """A value longer than the system lets a command line carry -- here
        over a million characters -- cannot reach bd at all: record-values
        answers that as the adapter's failure, in one line, and records
        nothing, rather than raise."""
        self.ask("open-tracker", prefix="t")
        claim = {"statement": "{{ n }}", "slots": ["n"]}
        poured = self.ask(
            "pour-steps",
            formulaRef="m",
            title="m",
            steps=[{"id": "a", "title": "A", "claim": claim}],
        )
        (a,) = poured["stepIds"]
        out = self.ask("record-values", id=a, values=[{"label": "n", "text": "v" * 1126400}])
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertIn("could not start the tracker", out["summary"])
        self.assertNotIn("values", self.ask("show-item", id=a)["item"])

    def test_a_claims_values_are_kept_under_keys_of_their_own(self):
        """Each label is set or unset under a metadata key of its own, in one
        bd update of the item's whole id, so that the step's id, claim and
        run, kept under the adapter's own key, stay as they were. Values go
        in as given, any text at all, and come back in the order each was
        first recorded, as merged_values leaves them; the values a create is
        given, for a move, are the new item's own, and are kept."""
        self.ask("open-tracker", prefix="t")
        claim = {"statement": "{{ n }}", "slots": ["n", "roster-id", "place"]}
        poured = self.ask(
            "pour-steps",
            formulaRef="m",
            title="m",
            steps=[{"id": "a", "title": "A", "claim": claim}],
        )
        root, (a,) = poured["rootId"], poured["stepIds"]

        def row():
            code, out, err = self.m.beads_quiet(["show", a, "--json"], self.repo.path)
            self.assertEqual(code, 0, err)
            return self.m.beads_json(out)[0]

        own = self.m.beads_own(row())
        odd = 'x=y\nz "q" é  , -n'
        held: list[Any] = []
        for values in (
            [("n", "1"), ("roster-id", odd)],
            [("roster-id", ""), ("place", "north plot")],
            [("n", "2")],
            [("roster-id", "r")],
            [("place", ""), ("place", "south")],
            [("n", "3"), ("n", "")],
            [("absent", "")],
        ):
            given = [{"label": label, "text": text} for label, text in values]
            with self.subTest(values=values):
                out = self.ask("record-values", id=a, values=given)
                self.assertEqual(out["status"], "completed", out)
                held = self.m.merged_values(held, given)
                self.assertEqual(out["item"].get("values") or [], held)
                self.assertEqual(self.ask("show-item", id=a)["item"].get("values") or [], held)
        self.assertEqual(
            held, [{"label": "roster-id", "text": "r"}, {"label": "place", "text": "south"}]
        )
        kept = row()
        self.assertEqual(self.m.beads_own(kept), own, "the step's id, claim and run as they were")
        self.assertEqual(
            sorted(k for k in self.m.beads_metadata(kept) if k.startswith(self.m.BEADS_VALUE)),
            ["dotdiw_value.place", "dotdiw_value.roster_id"],
        )
        moved = self.ask(
            "create-item", title="Moved", step="a", run=root, values=[{"label": "n", "text": "7"}]
        )
        self.assertEqual(
            self.ask("show-item", id=moved["item"]["id"])["item"].get("values"),
            [{"label": "n", "text": "7"}],
        )
        out = self.ask(
            "record-values", id=moved["item"]["id"], values=[{"label": "place", "text": "w"}]
        )
        self.assertEqual(
            out["item"].get("values"),
            [{"label": "n", "text": "7"}, {"label": "place", "text": "w"}],
            "a label new to a moved item follows the values it was made with",
        )

    def test_a_claims_values_go_to_no_other_item_than_the_one_named(self):
        """bd's update reads an id it holds nothing of as the one item whose
        id begins with it -- a deleted parent's as its only child's -- and
        writes that one. The id is read first and held whole: one bd holds
        nothing of, or shows as another item's, is not found, and nothing is
        written. One deleted as bd's update runs has bd write the child in
        its place: the write fails, naming the child written."""
        self.ask("open-tracker", prefix="t")
        n = [{"label": "n", "text": "1"}]
        out = self.ask("record-values", id="t-nothing", values=n)
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        parent = self.ask("create-item", title="P")["item"]["id"]
        child = self.ask("create-item", title="C", parent=parent)["item"]["id"]
        code, _, err = self.m.beads_quiet(["delete", parent, "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        out = self.ask("record-values", id=parent, values=n)
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        self.assertEqual(
            out["summary"],
            "The tracker holds no item %s: asked for it, it shows %s." % (parent, child),
        )
        self.assertFalse(self.ask("show-item", id=child)["item"].get("values"), "nothing written")
        parent = self.ask("create-item", title="Q")["item"]["id"]
        child = self.ask("create-item", title="D", parent=parent)["item"]["id"]
        real = self.m.beads_quiet

        def deleted_as_the_update_runs(args, at=None, **given):
            if args[:2] == ["update", parent]:
                code, _, err = real(["delete", parent, "--force"], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = deleted_as_the_update_runs
        try:
            out = self.ask("record-values", id=parent, values=n)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        self.assertEqual(
            out["summary"],
            "The tracker holds %s no more, and wrote the values to %s in its place."
            % (parent, child),
        )
        self.assertEqual(self.ask("show-item", id=child)["item"].get("values"), n)

    def test_a_need_of_an_item_held_no_more_is_given_to_no_other(self):
        """bd's dep add reads a deleted root's id as its one step left's. A
        need asked of that root is given to nothing: it is not found, and
        the step needs nothing."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, (a,) = poured["rootId"], poured["stepIds"]
        other = self.ask("create-item", title="Other")["item"]["id"]
        code, _, err = self.m.beads_quiet(["delete", root, "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        out = self.ask("add-need", id=root, needs=other)
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        self.assertEqual(self.ask("show-item", id=a)["item"].get("needs"), [], "no other written")

    def test_an_item_made_in_a_run_writes_nothing_else(self):
        """An item made in a run is kept in it by the one create that makes
        it. So where the run's root is deleted as the item is made, nothing
        is written in the root's place -- bd's update would read its id as
        the one step left's -- and that step is as it was."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, (a,) = poured["rootId"], poured["stepIds"]

        def held(ident):
            code, out, err = self.m.beads_quiet(["show", ident, "--json"], self.repo.path)
            self.assertEqual(code, 0, err)
            row = json.loads(out)[0]
            return row.get("metadata"), row.get("labels"), row.get("title")

        before = held(a)
        code, _, err = self.m.beads_quiet(["delete", root, "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        made = self.ask("create-item", title="Moved in", step="b", run=root)
        self.assertEqual(made["status"], "completed", made)
        self.assertEqual(held(a), before, "nothing written to the step left")

    def test_a_parent_takes_the_place_of_the_one_the_item_has(self):
        """A parent is written by bd's batch, by the id read whole, as its
        edges -- each parent the item stands under taken away and the new one
        given, in one write: an item moved twice has one parent, the last;
        and a parent that would wait on the item is refused as a cycle."""
        self.ask("open-tracker", prefix="t")
        a, b, c = [self.ask("create-item", title=t)["item"]["id"] for t in ("A", "B", "C")]
        self.assertEqual(self.ask("update-item", id=c, parent=a)["item"].get("parent"), a)
        self.assertEqual(self.ask("update-item", id=c, parent=b)["item"].get("parent"), b)
        self.assertEqual(self.ask("show-item", id=a).get("children"), [])
        self.assertEqual([k["id"] for k in self.ask("show-item", id=b)["children"]], [c])
        self.assertEqual(self.ask("update-item", id=b, parent=c).get("reason"), "cycle")

    def test_a_reparent_stopped_after_its_write_leaves_the_item_one_parent(self):
        """bd's update takes the old parent away in the write that gives the
        new one: a reparent stopped right after that write -- ^C, a crash --
        before anything else is read, leaves the item under the new parent
        alone."""
        self.ask("open-tracker", prefix="t")
        p1, p2 = [self.ask("create-item", title=t)["item"]["id"] for t in ("P1", "P2")]
        c = self.ask("create-item", title="C", parent=p1)["item"]["id"]
        real = self.m.beads_quiet
        wrote: list[str] = []

        def stopped_after_the_write(args, at=None, **given):
            if wrote:
                raise KeyboardInterrupt
            answer = real(args, at, **given)
            if args[:2] == ["update", c]:
                wrote.append("update")
            return answer

        self.m.beads_quiet = stopped_after_the_write
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.ask("update-item", id=c, parent=p2)
        finally:
            self.m.beads_quiet = real
        self.assertEqual(wrote, ["update"])
        self.assertEqual(
            {p: [k["id"] for k in self.ask("show-item", id=p)["children"]] for p in (p1, p2)},
            {p1: [], p2: [c]},
        )

    def test_a_parent_another_gives_meanwhile_leaves_the_item_one_parent(self):
        """Another writer moves the item under a third parent after it is
        read and before bd's update writes the parent asked. bd's update
        takes away every parent the item has in the write that gives the new
        one, so the item has one parent, the one asked, and no other lists
        it."""
        self.ask("open-tracker", prefix="t")
        p1, p2, p3 = [self.ask("create-item", title=t)["item"]["id"] for t in ("P1", "P2", "P3")]
        c = self.ask("create-item", title="C", parent=p1)["item"]["id"]
        real = self.m.beads_quiet
        moved: list[str] = []

        def moved_meanwhile(args, at=None, **given):
            if args[:2] == ["update", c] and not moved:
                moved.append(p3)
                code, _, err = real(["update", c, "--parent", p3, "--json"], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = moved_meanwhile
        try:
            out = self.ask("update-item", id=c, parent=p2)
        finally:
            self.m.beads_quiet = real
        self.assertEqual(moved, [p3])
        self.assertEqual((out["status"], out["item"].get("parent")), ("completed", p2), out)
        self.assertEqual(
            {p: [k["id"] for k in self.ask("show-item", id=p)["children"]] for p in (p1, p2, p3)},
            {p1: [], p2: [c], p3: []},
        )

    def test_two_reparents_at_once_leave_the_item_under_one_parent(self):
        """Two reparents of one item start together and serialize their graph edits. bd's update takes every parent away in the write that
        gives the new one, so both complete, and the item stands under one
        of the two alone, never under both or neither."""
        self.ask("open-tracker", prefix="t")
        p0, p1, p2 = [self.ask("create-item", title=t)["item"]["id"] for t in ("P0", "P1", "P2")]
        c = self.ask("create-item", title="C", parent=p0)["item"]["id"]
        both = threading.Barrier(2)

        said: dict[str, str] = {}

        def reparent(parent):
            both.wait(30)
            said[parent] = self.ask("update-item", id=c, parent=parent)["status"]

        runs = [threading.Thread(target=reparent, args=(p,)) for p in (p1, p2)]
        for run in runs:
            run.start()
        for run in runs:
            run.join(120)
        self.assertEqual(said, {p1: "completed", p2: "completed"})
        under = {
            p: [k["id"] for k in self.ask("show-item", id=p)["children"]] for p in (p0, p1, p2)
        }
        self.assertIn(under, ({p0: [], p1: [c], p2: []}, {p0: [], p1: [], p2: [c]}))

    def test_a_parent_for_an_item_deleted_as_it_is_written_names_the_one_moved(self):
        """bd's update reads a deleted root's id as its one step's, and no
        update of bd's that sets a parent reads an id whole. A parent asked
        for a root deleted as bd's update runs is given to the step in its
        place: the update fails, naming the step written."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, (a,) = poured["rootId"], poured["stepIds"]
        elsewhere = self.ask("create-item", title="Elsewhere")["item"]["id"]
        real = self.m.beads_quiet
        gone: list[str] = []

        def deleted_as_the_write_runs(args, at=None, **given):
            if args[:2] == ["update", root] and not gone:
                gone.append(root)
                code, _, err = real(["delete", root, "--force"], at)
                self.assertEqual(code, 0, err)
            return real(args, at, **given)

        self.m.beads_quiet = deleted_as_the_write_runs
        try:
            out = self.ask("update-item", id=root, parent=elsewhere, title="Renamed")
        finally:
            self.m.beads_quiet = real
        self.assertEqual(gone, [root])
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        self.assertEqual(
            out["summary"],
            "The tracker holds %s no more, and wrote the update to %s in its place." % (root, a),
        )

    def test_a_priority_outside_0_to_4_is_refused(self):
        """bd's batch keeps any priority it is given, which bd's own update
        refuses: one outside 0 to 4 is refused before anything is written,
        with a parent asked or without, and the item keeps its own."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="P")["item"]["id"]
        parent = self.ask("create-item", title="Parent")["item"]["id"]
        for priority in (5, -1):
            for given in ({}, {"parent": parent}):
                out = self.ask("update-item", id=made, priority=priority, **given)
                self.assertEqual(out["status"], "failed", out)
                self.assertIn("A priority is 0 to 4, 0 the highest: %d." % priority, out["summary"])
        shown = self.ask("show-item", id=made)["item"]
        self.assertEqual((shown.get("priority"), shown.get("parent")), (2, None))
        self.assertEqual(self.ask("update-item", id=made, priority=4)["item"]["priority"], 4)

    def test_a_close_of_a_root_held_no_more_closes_no_other(self):
        """bd reads a deleted root's id, full or short, as its one step's. A
        close of either closes nothing: the root is not found, and the step
        stands open."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, (a,) = poured["rootId"], poured["stepIds"]
        code, _, err = self.m.beads_quiet(["delete", root, "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        for word in (root, root.rsplit("-", 1)[1]):
            out = self.ask("close-item", id=word)
            self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
            self.assertIn(
                "holds no item %s: asked for it, it shows %s, whose id runs on past it" % (word, a),
                out["summary"],
            )
        self.assertEqual(self.ask("show-item", id=a)["item"]["status"], "open")

    def test_a_step_of_a_run_without_its_label_is_still_found_by_its_id(self):
        """A step of a run is moved under another item, bd itself sets its
        labels without the one that keeps it in its run, and every listing
        of bd's leaves it out. bd's query still finds it, by its id, which
        runs on from its root's; so the listing is no listing of every item,
        and the root is not closed."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, (a,) = poured["rootId"], poured["stepIds"]
        elsewhere = self.ask("create-item", title="Elsewhere")["item"]["id"]
        self.assertEqual(self.ask("update-item", id=a, parent=elsewhere)["status"], "completed")
        code, out, err = self.m.beads_quiet(
            ["update", a, "--set-labels", "ready-for-review", "--json"], self.repo.path
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)[0].get("labels"), ["ready-for-review"])
        real = self.m.beads_quiet

        def every_listing_leaves_out_the_step(args, at=None, **given):
            code, out, err = real(args, at, **given)
            if args[:1] == ["list"] and code == 0:
                out = json.dumps([r for r in json.loads(out) if r.get("id") != a])
            return code, out, err

        self.m.beads_quiet = every_listing_leaves_out_the_step
        try:
            out = self.ask("close-item", id=root)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertIn(
            "The tracker's list of every item leaves out %s, which it holds in a run with %s."
            % (a, root),
            out["summary"],
        )
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def ten(self, title="m"):
        """A run of ten steps: the root, step 1, and step 10, the one item
        whose id runs on from step 1's, as bd numbers a root's children."""
        poured = self.ask(
            "pour-steps",
            formulaRef=title,
            title=title,
            steps=[{"id": "s%d" % k, "title": "S%d" % k} for k in range(10)],
        )
        one, ten = poured["stepIds"][0], poured["stepIds"][9]
        self.assertEqual((one[-2:], ten[-3:]), (".1", ".10"))
        return poured["rootId"], one, ten

    def deleting(self, ident, when):
        """A beads_quiet that deletes the item given, by bd itself as another
        writer would, just before bd is asked what when says of its words."""
        real = self.m.beads_quiet
        bd = shutil.which("bd") or "bd"

        def deleted_first(args, at=None, **given):
            words = list(args)
            if args[:1] == ["batch"]:
                with open(args[-1], encoding="utf-8") as fh:
                    words = fh.read().split()
            if when(words):
                subprocess.run(
                    [bd, "delete", ident, "--force"],
                    env=dict(os.environ, BEADS_DIR=self.m.beads_env(self.repo.path)),
                    capture_output=True,
                )
            return real(args, at, **given)

        return deleted_first

    def test_a_reparent_refused_changes_nothing_of_the_item(self):
        """A parent and an assignee asked together, the parent no item bd
        holds: all of it is written, or none, so the item keeps the assignee
        and the parent it had -- nothing of it is changed to guard a write."""
        self.ask("open-tracker", prefix="t")
        was = self.ask("create-item", title="Was")["item"]["id"]
        made = self.ask("create-item", title="Moved", parent=was)["item"]["id"]
        self.assertEqual(self.ask("update-item", id=made, assignee="alice")["status"], "completed")
        out = self.ask("update-item", id=made, parent="t-nope", assignee="bob")
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        item = self.ask("show-item", id=made)["item"]
        self.assertEqual((item.get("assignee"), item.get("parent")), ("alice", was))

    def test_a_close_of_a_step_deleted_as_it_closes_names_the_sibling_bd_closed(self):
        """bd's close reads a deleted step's id as the one item whose id
        begins with it -- step 1's as step 10's -- and closes that one, and
        no close of bd's that holds its rule reads an id whole. A step
        deleted before the close is asked is not found, and step 10 stands
        open. One deleted as bd's close runs has step 10 closed in its
        place: the close fails, naming step 10 as closed by it, in step 1's
        place."""
        self.ask("open-tracker", prefix="t")
        real = self.m.beads_quiet
        _, one, ten = self.ten("m-before")
        code, _, err = real(["delete", one, "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        out = self.ask("close-item", id=one)
        self.assertEqual((out["status"], out.get("reason")), ("failed", "item-not-found"), out)
        self.assertFalse(out.get("closedIds"), out)
        self.assertEqual(self.ask("show-item", id=ten)["item"]["status"], "open")
        _, one, ten = self.ten("m-as-it-closes")
        self.m.beads_quiet = self.deleting(one, lambda w, one=one: w[:2] == ["close", one])
        try:
            out = self.ask("close-item", id=one)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(out["closedIds"], [ten], out)
        self.assertIn("The tracker closed %s in its place." % ten, out["summary"])
        self.assertEqual(self.ask("show-item", id=ten)["item"]["status"], "closed")

    def test_a_close_bds_rule_refuses_writes_nothing(self):
        """bd's close holds its rule in the write that closes: refused over
        an open need, the item stands as it was, and bd keeps no event of a
        close, nor of a status, for it."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Waits")["item"]["id"]
        need = self.ask("create-item", title="Need")["item"]["id"]
        self.assertEqual(self.ask("add-need", id=made, needs=need)["status"], "completed")
        out = self.ask("close-item", id=made, closeReason="early")
        self.assertEqual((out["status"], out.get("blockedBy")), ("blocked", [need]), out)
        self.assertEqual(self.ask("show-item", id=made)["item"]["status"], "open")
        code, events, err = self.m.beads_quiet(
            ["history", made, "--events", "--json"], self.repo.path
        )
        self.assertEqual(code, 0, err)
        self.assertEqual([e["event_type"] for e in json.loads(events)], ["created"])

    def test_a_step_made_under_another_item_without_its_label_is_found_by_its_run(self):
        """An item of a run made under another item, as a move into beads
        makes a step that stood elsewhere -- its id under that item's, not
        its root's -- whose labels bd itself set without the run's, and which
        every listing of bd's leaves out: bd's query of every item still
        finds it, by the run its own metadata names, so the listing is no
        listing of every item, and the root is not closed."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, (a,) = poured["rootId"], poured["stepIds"]
        self.assertEqual(self.ask("close-item", id=a)["status"], "completed")
        # bd closed the root with its last step; it is opened again.
        self.assertEqual(self.ask("update-item", id=root, status="open")["status"], "completed")
        elsewhere = self.ask("create-item", title="Elsewhere")["item"]["id"]
        moved = self.ask("create-item", title="Moved", parent=elsewhere, run=root, step="b")[
            "item"
        ]["id"]
        self.assertTrue(moved.startswith(elsewhere + "."), moved)
        code, out, err = self.m.beads_quiet(
            ["label", "remove", moved, "dotdiw-run", "--json"], self.repo.path
        )
        self.assertEqual(code, 0, err)
        real = self.m.beads_quiet

        def every_listing_leaves_it_out(args, at=None, **given):
            code, out, err = real(args, at, **given)
            if args[:1] == ["list"] and code == 0:
                out = json.dumps([r for r in json.loads(out) if r.get("id") != moved])
            return code, out, err

        self.m.beads_quiet = every_listing_leaves_it_out
        try:
            out = self.ask("close-item", id=root)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertIn(
            "The tracker's list of every item leaves out %s, which it holds in a run with %s."
            % (moved, root),
            out["summary"],
        )
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")
        self.assertEqual(self.ask("show-item", id=moved)["item"]["status"], "open")

    def test_a_title_is_written_as_given(self):
        """bd's update writes a title as given: quotes, a backslash, a line
        break."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Plain")["item"]["id"]
        for given in ('She said "it is done" \\ twice', "Two\nlines"):
            with self.subTest(given=given):
                out = self.ask("update-item", id=made, title=given)
                self.assertEqual((out["status"], out["item"]["title"]), ("completed", given), out)
                self.assertEqual(self.ask("show-item", id=made)["item"]["title"], given)

    def test_an_item_is_kept_in_its_run_by_no_edge(self):
        """An item of a run is kept in it by a label of dotdiw's, no edge: bd
        keeps one edge between two items, so a need of the root's on a step
        of its run, moved elsewhere, is still the tracker's to take."""
        root, a, b = self.moved_run()
        out = self.ask("add-need", id=root, needs=b)
        self.assertEqual(out["status"], "completed", out)
        self.assertIn(b, self.ask("show-item", id=root)["item"]["needs"])

    def test_an_id_that_would_be_two_writes_in_a_batch_writes_nothing(self):
        """bd's batch reads a line by its words: an id holding a line of its
        own is no id, and nothing is written -- not the close it carries
        either."""
        self.ask("open-tracker", prefix="t")
        one = self.ask("create-item", title="One")["item"]["id"]
        two = self.ask("create-item", title="Two")["item"]["id"]
        code, _, err = self.m.beads_batch(
            [["update", "%s status=open\nclose %s" % (one, two), "status=open"]], self.repo.path
        )
        self.assertNotEqual(code, 0)
        self.assertIn("no issue found", err)
        self.assertEqual(self.ask("show-item", id=two)["item"]["status"], "open")

    def test_the_item_named_gone_after_its_close_is_not_read_back(self):
        """Another writer deletes the item right after bd closes it. The
        listing after the close leaves it out and bd holds it no more, so
        nothing of it is read back: the close fails saying so, names nothing
        closed, and answers no item."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Made")["item"]["id"]
        real = self.m.beads_quiet

        def the_other_deletes_it_after(args, at=None, **given):
            code, out, err = real(args, at, **given)
            if args[:2] == ["close", made]:
                gone, _, said = real(["delete", made, "--force"], at)
                self.assertEqual(gone, 0, said)
            return code, out, err

        self.m.beads_quiet = the_other_deletes_it_after
        try:
            out = self.ask("close-item", id=made)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known. The tracker holds it no more." % made,
        )
        self.assertEqual(out["closedIds"], [])
        self.assertNotIn("item", out)

    def test_the_item_named_gone_before_its_session_is_read_is_not_read_back(self):
        """Another writer deletes the item after the listing that follows its
        close, and before bd is asked whose close it was. bd shows no row for
        it and holds it no more: the close fails saying so, names nothing
        closed, and answers no item."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Made")["item"]["id"]
        real = self.m.beads_quiet
        ran = []

        def the_other_deletes_it_before_the_show(args, at=None, **given):
            if args[:1] == ["close"]:
                ran.append("close")
            elif args[:1] == ["show"] and ran == ["close"]:
                ran.append("delete")
                gone, _, said = real(["delete", made, "--force"], at)
                self.assertEqual(gone, 0, said)
            return real(args, at, **given)

        self.m.beads_quiet = the_other_deletes_it_before_the_show
        try:
            out = self.ask("close-item", id=made)
        finally:
            self.m.beads_quiet = real
        self.assertEqual(ran, ["close", "delete"])
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known. The tracker holds it no more." % made,
        )
        self.assertEqual(out["closedIds"], [])
        self.assertNotIn("item", out)

    def test_the_item_named_gone_after_its_close_still_holds_the_run(self):
        """bd closes the root with its last child, a step of the run open
        elsewhere, and another writer deletes that child right after. Nothing
        of the child is read back, so the close fails saying so -- and the
        root is opened again all the same, in that attempt."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet

        def the_other_deletes_it_after(args, at=None, **given):
            code, out, err = real(args, at, **given)
            if args[:2] == ["close", a]:
                gone, _, said = real(["delete", a, "--force"], at)
                self.assertEqual(gone, 0, said)
            return code, out, err

        self.m.beads_quiet = the_other_deletes_it_after
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known. The tracker holds it no more. %s closed of the tracker's own accord while %s "
            "stood open, so it is open again." % (a, root, b),
        )
        self.assertEqual(out["closedIds"], [])
        self.assertNotIn("item", out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_the_item_named_gone_after_its_close_with_no_mark_read_still_holds_the_run(self):
        """bd closes the root with its last child, a step of the run open
        elsewhere; another writer deletes that child right after, and bd will
        not show the root. Whose close the root's was is not known and
        nothing of the child is read back: the close fails saying the child
        is held no more, and the root is opened again all the same."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet
        ran: list[str] = []

        def the_other_deletes_it_and_the_root_is_not_shown(args, at=None, **given):
            if args[:1] == ["show"] and ran and root in args:
                return 1, "", "the store is busy"
            code, out, err = real(args, at, **given)
            if args[:2] == ["close", a]:
                ran.append("close")
                gone, _, said = real(["delete", a, "--force"], at)
                self.assertEqual(gone, 0, said)
            return code, out, err

        self.m.beads_quiet = the_other_deletes_it_and_the_root_is_not_shown
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known. The tracker holds it no more. %s stood closed while %s stood open, so it is "
            "open again." % (a, root, b),
        )
        self.assertEqual(out["closedIds"], [])
        self.assertNotIn("item", out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_root_named_gone_after_its_close_is_not_opened_again_in_its_steps_place(self):
        """Another writer opens the root's one step again right after bd
        closes the root, and deletes the root before bd is asked whose close
        it was. The root, gone, is no item as they stand: nothing opens it
        again, where bd would read its id as the step's and write to that."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, step = poured["rootId"], poured["stepIds"][0]
        self.assertEqual(self.ask("close-item", id=step)["closedIds"], [step, root])
        again = self.ask("update-item", id=root, status="open")
        self.assertEqual(again["status"], "completed", again)
        real = self.m.beads_quiet
        ran: list[str] = []

        def the_other_opens_the_step_and_deletes_the_root(args, at=None, **given):
            if args[:1] == ["show"] and ran == ["close"]:
                ran.append("delete")
                gone, _, said = real(["delete", root, "--force"], at)
                self.assertEqual(gone, 0, said)
            code, out, err = real(args, at, **given)
            if args[:2] == ["close", root]:
                ran.append("close")
                opened, _, said = real(["update", step, "--json", "-s", "open"], at)
                self.assertEqual(opened, 0, said)
            return code, out, err

        self.m.beads_quiet = the_other_opens_the_step_and_deletes_the_root
        try:
            out = self.ask("close-item", id=root)
        finally:
            self.m.beads_quiet = real
        self.assertEqual(ran, ["close", "delete"])
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(
            out["summary"],
            "%s could not be read back after the close, so whether this close closed it is not "
            "known. The tracker holds it no more." % root,
        )
        self.assertEqual(out["closedIds"], [])
        self.assertNotIn("item", out)
        shown = self.ask("show-item", id=root)
        self.assertEqual(shown["item"]["id"], step, "bd shows the step for its root's id")
        self.assertEqual(shown["item"]["status"], "open")

    def test_a_close_whose_receipt_cannot_be_read_still_holds_the_run(self):
        """bd closed the root's last child, and the root with it, and then
        cannot show them: whose close each was is not known, so the close
        fails naming nothing closed -- and the root, a step of its run open
        elsewhere, is opened again all the same, in that attempt."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet
        ran = []

        def show_fails_after_the_close(args, at=None, **given):
            if args[:1] == ["close"]:
                ran.append(args)
            elif args[:1] == ["show"] and ran:
                return 1, "", "the store is busy"
            return real(args, at, **given)

        self.m.beads_quiet = show_fails_after_the_close
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertIn("%s could not be read back after the close" % a, out["summary"])
        self.assertFalse(out.get("closedIds"), out)
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_close_run_again_sets_right_what_the_first_left(self):
        """A close that could read nothing back after bd closed the root over
        a step open elsewhere fails, and leaves the root closed. Run again,
        with bd answering, it names the item closed already and holds the
        run as it stands: the root is opened again."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet
        ran = []

        def nothing_is_listed_after_the_close(args, at=None, **given):
            if args[:1] == ["close"]:
                ran.append(args)
            elif args[:1] == ["list"] and ran:
                return 0, "[]\n", ""
            return real(args, at, **given)

        self.m.beads_quiet = nothing_is_listed_after_the_close
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertIn("%s could not be read back after the close" % a, out["summary"])
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "closed")
        out = self.ask("close-item", id=a)
        self.assertEqual((out["status"], out["closedIds"]), ("completed", []), out)
        self.assertIn("%s was closed already." % a, out["summary"])
        self.assertIn(
            "%s stood closed while %s stood open, so it is open again." % (root, b), out["summary"]
        )
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_close_bd_fails_after_making_still_holds_the_run(self):
        """bd closes the root's last child, and the root with it, and then
        exits with an error that names no refusal. What it did is read from
        the tracker, not from how it exited: the close fails with bd's
        words, names the step it closed, and the root, a step of its run
        open elsewhere, is opened again in that attempt."""
        root, a, b = self.moved_run()
        real = self.m.beads_quiet

        def bd_fails_after_closing(args, at=None, **given):
            if args[:1] == ["close"]:
                code, _, err = real(args, at, **given)
                self.assertEqual(code, 0, err)
                return 1, "", "the store is busy"
            return real(args, at, **given)

        self.m.beads_quiet = bd_fails_after_closing
        try:
            out = self.ask("close-item", id=a)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(out["closedIds"], [a], out)
        self.assertEqual(out["item"]["status"], "closed", "as the tracker holds it")
        self.assertIn("the store is busy", out["summary"])
        self.assertIn(
            "%s closed of the tracker's own accord while %s stood open, so it is open again."
            % (root, b),
            out["summary"],
        )
        self.assertEqual(self.ask("show-item", id=root)["item"]["status"], "open")

    def test_a_close_bd_answers_and_does_not_make_is_no_close(self):
        """bd exits 0, printing the item as closed, and the item stands open:
        nothing is named closed, or closed already, the close fails saying
        that it stands open, and the item is given as the tracker holds it."""
        self.ask("open-tracker", prefix="t")
        made = self.ask("create-item", title="Left open")["item"]["id"]
        real = self.m.beads_quiet

        def bd_closes_nothing(args, at=None, **given):
            if args[:1] == ["close"]:
                return 0, json.dumps([{"id": made, "status": "closed"}]), ""
            return real(args, at, **given)

        self.m.beads_quiet = bd_closes_nothing
        try:
            out = self.ask("close-item", id=made)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertEqual(out["closedIds"], [], out)
        self.assertEqual(
            out["summary"],
            "The tracker answered the close without an error, and %s stands open." % made,
        )
        self.assertEqual(out["item"]["status"], "open", "as the tracker holds it")
        self.assertEqual(self.ask("show-item", id=made)["item"]["status"], "open")

    def test_what_is_no_listing_is_no_empty_one_for_children_or_the_ready(self):
        """show-item's children and ready-items are read from listings of
        bd's, as list-items is: what bd prints there that is no JSON array of
        issues is a failed read, not an item with no children, or nothing
        ready."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, step = poured["rootId"], poured["stepIds"][0]
        real = self.m.beads_quiet
        for verb, operation, request in (
            ("list", "show-item", {"id": root}),
            ("ready", "ready-items", {}),
        ):
            for printed in ("", '{"error": "busy"}', '[{"title": "no id"}]'):
                with self.subTest(operation=operation, printed=printed):

                    def bd_prints(args, at=None, verb=verb, printed=printed, **given):
                        if args[:1] == [verb] and (verb != "list" or "--parent" in args):
                            return 0, printed, ""
                        return real(args, at, **given)

                    self.m.beads_quiet = bd_prints
                    try:
                        out = self.ask(operation, **request)
                    finally:
                        self.m.beads_quiet = real
                    self.assertEqual(
                        (out["status"], out.get("reason")), ("failed", "adapter-failed"), out
                    )
        self.assertEqual([c["id"] for c in self.ask("show-item", id=root)["children"]], [step])
        self.assertIn(step, [i["id"] for i in self.ask("ready-items")["items"]])

    def test_an_upgrade_that_reads_no_listing_moves_nothing_and_leaves_the_workspace_unmarked(
        self,
    ):
        """The upgrade reads every issue from bd's listing. What bd prints
        there that is no JSON array of issues is a failed read: the upgrade
        fails and the workspace is left unmarked, so that the next one still
        moves the means."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        marker = os.path.join(self.repo.workspace(), "means-in-metadata")
        old = self.ask("create-item", title="Poured by 2.0", description="Ship it.")["item"]["id"]
        p = subprocess.run(
            ["bd", "update", old, "--description", "Ship it.\n\nVerify using:\n- run:make check"],
            capture_output=True,
            text=True,
            env=dict(os.environ, BEADS_DIR=os.path.join(self.repo.workspace(), ".beads")),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        os.unlink(marker)
        real = self.m.beads_quiet

        def bd_lists_nothing_readable(args, at=None, **given):
            if args[:1] == ["list"]:
                return 0, "", ""
            return real(args, at, **given)

        asked = {"root": self.repo.path, "tracker": "beads", "apply": True}
        self.m.beads_quiet = bd_lists_nothing_readable
        try:
            cut = self.m.invoke_extra("upgrade", dict(asked))
        finally:
            self.m.beads_quiet = real
        self.assertEqual((cut["status"], cut.get("reason")), ("failed", "adapter-failed"), cut)
        self.assertFalse(os.path.exists(marker))
        done = self.m.invoke_extra("upgrade", dict(asked))
        self.assertEqual(done["status"], "completed", done)
        self.assertIn("out of 1 description", done["done"][0])
        self.assertTrue(os.path.exists(marker))

    def test_children_are_not_listed_under_a_parent_that_could_not_be_shown(self):
        """list-items under a parent reads the parent as bd's show reads it
        first. Where that show fails, the listing fails: under the id as
        given bd lists nothing, which would read as no children. A parent bd
        holds no more has none."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        root, step = poured["rootId"], poured["stepIds"][0]
        real = self.m.beads_quiet

        def bd_shows_nothing(args, at=None, **given):
            if args[:1] == ["show"]:
                return 1, "", "the store is busy"
            return real(args, at, **given)

        self.m.beads_quiet = bd_shows_nothing
        try:
            out = self.ask("list-items", scope="all", parent=root)
        finally:
            self.m.beads_quiet = real
        self.assertEqual((out["status"], out.get("reason")), ("failed", "adapter-failed"), out)
        self.assertIn("the store is busy", out["summary"])
        under = self.ask("list-items", scope="all", parent=root)
        self.assertEqual([i["id"] for i in under["items"]], [step])
        gone = self.ask("list-items", scope="all", parent="t-nosuch")
        self.assertEqual((gone["status"], gone["items"]), ("completed", []), gone)

    def test_an_upgrade_reads_the_issues_a_plain_listing_leaves_out(self):
        """bd's list leaves out an issue made ephemeral unless asked. One
        that keeps its means in its description is moved all the same, since
        after the upgrade the means are read from the metadata alone."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        marker = os.path.join(self.repo.workspace(), "means-in-metadata")
        env = dict(os.environ, BEADS_DIR=os.path.join(self.repo.workspace(), ".beads"))
        text = "Ship it.\n\nVerify using:\n- run:make check"
        p = subprocess.run(
            ["bd", "create", "Made ephemeral", "--ephemeral", "--description", text, "--json"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        old = json.loads(p.stdout)["id"]
        os.unlink(marker)
        asked = {"root": self.repo.path, "tracker": "beads", "apply": True}
        done = self.m.invoke_extra("upgrade", dict(asked))
        self.assertEqual(done["status"], "completed", done)
        self.assertIn("out of 1 description", done["done"][0])
        item = self.ask("show-item", id=old)["item"]
        self.assertEqual(
            (item["description"], item["verifyUsing"]), ("Ship it.", ["run:make check"])
        )

    def test_a_short_id_is_read_as_bd_reads_it_for_children_too(self):
        """show-item and list-items read a short id as bd's show does, for
        the item's children as for the item: bd's list reads no short id for
        a parent."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps",
            formulaRef="m",
            title="m",
            steps=[{"id": "a", "title": "A"}, {"id": "b", "title": "B"}],
        )
        short = poured["rootId"].rsplit("-", 1)[1]
        shown = self.ask("show-item", id=short)
        self.assertEqual(sorted(c["id"] for c in shown["children"]), sorted(poured["stepIds"]))
        listed = self.ask("list-items", parent=short)
        self.assertEqual(sorted(i["id"] for i in listed["items"]), sorted(poured["stepIds"]))

    def test_bd_is_given_its_store_and_session_by_each_run_never_by_the_process(self):
        """Each run of bd is told this checkout's store and a close's session
        in an environment of its own: nothing is set on the process, whose
        environment every request running in it shares."""
        before = {k: os.environ.get(k) for k in ("BEADS_DIR", "CLAUDE_SESSION_ID")}
        self.ask("open-tracker", prefix="t")
        one = self.ask("create-item", title="One")["item"]["id"]
        two = self.ask("create-item", title="Two")["item"]["id"]
        self.assertEqual(self.ask("close-item", id=one)["closedIds"], [one])
        with contextlib.redirect_stdout(io.StringIO()):
            out = self.m.invoke_extra(
                "forward",
                {
                    "root": self.repo.path,
                    "tracker": "beads",
                    "arguments": ["close", two],
                    "mark": "a-mark",
                    "marked": [two],
                },
            )
        self.assertEqual(out.get("markedIds"), [two], out)
        self.assertEqual({k: os.environ.get(k) for k in before}, before)

    def test_it_says_who_bd_records_and_that_nobody_checked(self):
        self.addCleanup(os.environ.pop, "BEADS_ACTOR", None)
        os.environ.pop("BEADS_ACTOR", None)
        self.assertEqual(self.ask("describe-tracker")["actor"], {"name": "Test", "verified": False})
        os.environ["BEADS_ACTOR"] = "Set By Hand"
        self.assertEqual(self.ask("describe-tracker")["actor"]["name"], "Set By Hand")

    def test_an_assignee_of_me_is_the_name_bd_records(self):
        self.addCleanup(os.environ.pop, "BEADS_ACTOR", None)
        os.environ.pop("BEADS_ACTOR", None)
        self.ask("open-tracker", prefix="w")
        made = self.ask("create-item", title="Mine")["item"]
        out = self.ask("update-item", id=made["id"], assignee="me")
        self.assertEqual(out["item"]["assignee"], "Test", out)

    def test_what_it_says_of_itself(self):
        info = self.ask("describe-tracker")["info"]
        self.assertEqual(info["extras"], ["forward", "metrics-off", "upgrade", "read"])
        self.assertTrue(self.ask("open-tracker", prefix="t")["path"].endswith(".beads"))

    def test_the_extras(self):
        m = self.m
        first = m.invoke_extra("metrics-off", {"root": self.repo.path, "tracker": "beads"})
        self.assertEqual((first["status"], first["turnedOff"]), ("completed", True), first)
        self.assertEqual(first["path"], "~/.config/bd/config.yaml")
        second = m.invoke_extra("metrics-off", {"root": self.repo.path, "tracker": "beads"})
        self.assertEqual(second["turnedOff"], False)
        self.ask("open-tracker", prefix="t")
        self.ask("create-item", title="Something to list")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            forwarded = m.invoke_extra(
                "forward",
                {
                    "root": self.repo.path,
                    "tracker": "beads",
                    "arguments": ["list", "--json", "--brief"],
                    "terminal": True,
                },
            )
        self.assertEqual(forwarded["status"], "completed", forwarded)
        self.assertIn("Something to list", forwarded["output"])
        self.assertEqual(
            out.getvalue(), forwarded["output"], "the stream went to the terminal as returned"
        )
        self.assertTrue(forwarded["printed"])
        self.assertNotIn("bd", out.getvalue().split())
        # A request that says no terminal is there has the output answered,
        # and nothing printed.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            quiet = m.invoke_extra(
                "forward",
                {"root": self.repo.path, "tracker": "beads", "arguments": ["list", "--json"]},
            )
        self.assertEqual(
            (quiet["status"], quiet["printed"], out.getvalue()), ("completed", False, "")
        )
        self.assertIn("Something to list", quiet["output"])
        # The rewrite, on output that names the binary on every line: its
        # own help. Through the pass-through, every "bd" reads dotdiw.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            helped = m.invoke_extra(
                "forward",
                {
                    "root": self.repo.path,
                    "tracker": "beads",
                    "arguments": ["--help"],
                    "terminal": True,
                },
            )
        self.assertEqual(helped["status"], "completed", helped)
        self.assertIn("dotdiw", helped["output"])
        self.assertNotRegex(helped["output"], r"(?<![\w./-])bd(?![\w-])")
        self.assertRegex(helped["output"], r"dotdiw \[command\]|Usage:")

    def test_the_door_turns_metrics_off_before_it_asks_anything(self):
        """Reached by name, without the run having chosen it: off first, and
        the config says so by the time the first answer comes back."""
        self.assertEqual(self.ask("describe-tracker")["status"], "completed")
        with open(
            os.path.join(self.repo.home, ".config", "bd", "config.yaml"), encoding="utf-8"
        ) as fh:
            self.assertRegex(fh.read(), r"disabled: true")

    def test_without_the_binary_every_answer_says_so(self):
        path = os.environ["PATH"]
        os.environ["PATH"] = "/usr/bin:/bin"
        self.addCleanup(os.environ.__setitem__, "PATH", path)
        for operation, request in (
            ("describe-tracker", {}),
            ("open-tracker", {"prefix": "t"}),
            ("create-item", {"title": "x"}),
            ("list-items", {}),
            ("ready-items", {}),
            ("show-item", {"id": "t-1"}),
        ):
            out = self.ask(operation, **request)
            self.assertEqual(
                (out["status"], out["reason"], out["exitCode"]),
                ("failed", "not-installed", 127),
                operation,
            )
        out = self.m.invoke_extra(
            "forward", {"root": self.repo.path, "tracker": "beads", "arguments": ["list"]}
        )
        self.assertEqual((out["reason"], out["exitCode"]), ("not-installed", 127))
        out = self.m.invoke_extra("metrics-off", {"root": self.repo.path, "tracker": "beads"})
        self.assertEqual((out["status"], out["turnedOff"]), ("completed", False))

    def test_bds_own_ready_and_a_move_into_beads_run_one_after_the_other(self):
        """bd's own ready, through the pass-through, decided on while no move
        into beads stands and held before bd runs: a move begun then makes
        nothing until the ready has answered, so the ready lists nothing the
        move made; the move then stops before it links Publish to Build, and
        a ready after it leaves both out."""
        root = self.repo.path
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        local = {"root": root, "tracker": "local"}
        opened = self.m.invoke_tracker("operation.open-tracker", dict(local, prefix="l"))
        self.assertEqual(opened["status"], "completed", opened)
        steps: list[dict[str, Any]] = [{"id": "build", "title": "Build"}]
        steps.append({"id": "publish", "title": "Publish", "needs": ["build"]})
        poured = self.m.invoke_tracker(
            "operation.pour-steps", dict(local, formulaRef="m", title="Ship", steps=steps)
        )
        self.assertEqual(poured["status"], "completed", poured)
        _, beads = self.m.resolve_tracker({"root": root, "tracker": "beads"})
        real_need = beads["operations"]["operation.add-need"]
        down = {"status": "failed", "reason": "adapter-failed", "exitCode": 1, "summary": "down"}
        beads["operations"]["operation.add-need"] = lambda request: dict(down)
        self.addCleanup(beads["operations"].__setitem__, "operation.add-need", real_need)
        real_extra = self.m.invoke_extra
        deciding, go = threading.Event(), threading.Event()

        def held(extra, request):
            if extra == "forward" and threading.current_thread() is reader:
                deciding.set()
                go.wait(30)
            return real_extra(extra, request)

        self.m.invoke_extra = held
        self.addCleanup(setattr, self.m, "invoke_extra", real_extra)
        answers: dict[str, Any] = {}
        # Given an option of bd's own, which dotdiw does not answer in records.
        ready = {"root": root, "tracker": "beads", "arguments": ["ready", "-n", "5"]}
        move = {"root": root, "fromTracker": "local", "toTracker": "beads"}
        reader = threading.Thread(
            target=lambda: answers.__setitem__(
                "ready", self.m.invoke("operation.forward-to-the-tracker", ready)
            )
        )
        mover = threading.Thread(
            target=lambda: answers.__setitem__(
                "move", self.m.invoke("operation.move-a-workspace", move)
            )
        )
        reader.start()
        try:
            self.assertTrue(deciding.wait(30), "the ready was decided on")
            mover.start()
            mover.join(5)
        finally:
            go.set()
            reader.join(30)
            if mover.ident is not None:
                mover.join(90)
        self.assertEqual(answers["move"]["status"], "failed", answers["move"])
        with open(
            os.path.join(self.repo.workspace(), "migration-local-to-beads.json"), encoding="utf-8"
        ) as fh:
            made = sorted(json.load(fh)["ids"].values())
        self.assertEqual(len(made), 3, made)
        self.assertEqual(answers["ready"]["exitCode"], 0, answers["ready"])
        self.assertFalse([m for m in made if m in answers["ready"]["output"]], answers["ready"])
        after = self.m.invoke("operation.forward-to-the-tracker", dict(ready, arguments=["ready"]))
        self.assertEqual(after["exitCode"], 0, after)
        self.assertFalse(set(made) & {i["id"] for i in after.get("items") or []}, after)

    def test_a_need_turned_into_a_parent_while_a_move_into_beads_stood_stopped_reaches_beads(
        self,
    ):
        """H and Z need P in local; the move into beads writes the first need
        and is refused the second, nothing settled. In local, the need whose
        copy was written is taken off its item, which is put under P: the
        next run takes the need off the copy before it puts it under P's,
        which bd would refuse while the copy waits on P's, and finishes."""
        root = self.repo.path
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        local = {"root": root, "tracker": "local"}
        opened = self.m.invoke_tracker("operation.open-tracker", dict(local, prefix="l"))
        self.assertEqual(opened["status"], "completed", opened)

        def made(title):
            out = self.m.invoke_tracker("operation.create-item", dict(local, title=title))
            self.assertEqual(out["status"], "completed", out)
            return out["item"]["id"]

        p, h, z = made("P"), made("H"), made("Z")
        for waiter in (h, z):
            need = self.m.invoke_tracker("operation.add-need", dict(local, id=waiter, needs=p))
            self.assertEqual(need["status"], "completed", need)
        _, beads = self.m.resolve_tracker({"root": root, "tracker": "beads"})
        real = beads["operations"]["operation.add-need"]
        asked: list[Any] = []
        down = {"status": "failed", "reason": "adapter-failed", "exitCode": 1, "summary": "down"}

        def the_first_alone(request):
            asked.append(request)
            return real(request) if len(asked) == 1 else dict(down)

        beads["operations"]["operation.add-need"] = the_first_alone
        try:
            first = self.m.invoke(
                "operation.move-a-workspace",
                {"root": root, "fromTracker": "local", "toTracker": "beads"},
            )
        finally:
            beads["operations"]["operation.add-need"] = real
        self.assertEqual(first["status"], "failed", first)
        path = os.path.join(self.repo.workspace(), "migration-local-to-beads.json")
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        ids = record["ids"]
        self.assertEqual(record["settled"], [])
        # Whichever need the move wrote first, its item is the one turned.
        (turned,) = [w for w in (h, z) if self.ask("show-item", id=ids[w])["item"]["needs"]]
        for change in ({"dropNeeds": [p]}, {"parent": p}):
            done = self.m.invoke_tracker("operation.update-item", dict(local, id=turned, **change))
            self.assertEqual(done["status"], "completed", done)
        again = self.m.invoke(
            "operation.move-a-workspace",
            {"root": root, "fromTracker": "local", "toTracker": "beads"},
        )
        self.assertEqual(again["status"], "completed", again)
        copy = self.ask("show-item", id=ids[turned])["item"]
        self.assertEqual((copy["needs"], copy.get("parent")), ([], ids[p]))
        other = h if turned == z else z
        self.assertEqual(self.ask("show-item", id=ids[other])["item"]["needs"], [ids[p]])


OLD_LOCAL_SCHEMA = """
CREATE TABLE items (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
    priority INTEGER NOT NULL, parent TEXT REFERENCES items(id), description TEXT,
    assignee TEXT, reason TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE TABLE edges (id TEXT NOT NULL, needs TEXT NOT NULL, PRIMARY KEY (id, needs));
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO meta (key, value) VALUES ('schema', '1'), ('prefix', 't');
"""


def a_store_as_2_0_kept_it(path, rows):
    """A local store made before 3.0.0: schema 1, the means kept as the last
    section of each description, under the path given."""
    conn = sqlite3.connect(path)
    with conn:
        conn.executescript(OLD_LOCAL_SCHEMA)
        for ident, kind, description in rows:
            conn.execute(
                "INSERT INTO items (id, title, kind, status, priority, description, created_at, "
                "updated_at) VALUES (?, ?, ?, 'open', 2, ?, '2026-11-09T00:00:00Z', "
                "'2026-11-09T00:00:00Z')",
                (ident, ident, kind, description),
            )
    conn.close()


@uses("bd")
class TheBeadsMetadata(InterfaceRecords, unittest.TestCase):
    """Under beads, the means to prove a run are the issue's metadata, and a
    workspace an earlier version poured into is brought up to date by the
    upgrade extra, once."""

    ADAPTER = "beads"

    def setUp(self):
        if not have_bd():
            self.skipTest("bd is not installed")
        super().setUp()

    def bd_show(self, ident):
        p = subprocess.run(
            ["bd", "show", ident, "--json"],
            capture_output=True,
            text=True,
            env=dict(os.environ, BEADS_DIR=os.path.join(self.repo.workspace(), ".beads")),
        )
        rows = json.loads(p.stdout)
        return rows[0] if isinstance(rows, list) else rows

    def test_the_means_are_kept_in_the_issues_metadata(self):
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        given = "Ship it.\n\nVerify using:\n- not a means"
        means = ["run:make check", "https://example.invalid/runs/1"]
        poured = self.ask(
            "pour-steps",
            formulaRef="mol-x",
            title="mol-x",
            steps=[{"id": "a", "title": "A"}],
            description=given,
            verifyUsing=means,
        )
        made = self.ask("create-item", title="Moved", description=given, verifyUsing=means)
        for ident in (poured["rootId"], made["item"]["id"]):
            item = self.ask("show-item", id=ident)["item"]
            self.assertEqual((item["description"], item["verifyUsing"]), (given, means))
            raw = self.bd_show(ident)
            self.assertEqual(raw["description"], given)
            self.assertEqual(raw["metadata"]["dotdiw"]["verifyUsing"], means)

    def test_a_workspace_poured_into_before_3_0_is_brought_up_to_date_when_init_asks(self):
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        marker = os.path.join(self.repo.workspace(), "means-in-metadata")
        self.assertTrue(os.path.exists(marker), "a store opened by 3.0.0 starts up to date")
        old = self.ask("create-item", title="Poured by 2.0", description="Ship it.")["item"]["id"]
        p = subprocess.run(
            ["bd", "update", old, "--description", "Ship it.\n\nVerify using:\n- run:make check"],
            capture_output=True,
            text=True,
            env=dict(os.environ, BEADS_DIR=os.path.join(self.repo.workspace(), ".beads")),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        os.unlink(marker)
        asked = self.m.invoke_extra("upgrade", {"root": self.repo.path, "tracker": "beads"})
        self.assertEqual(len(asked["pending"]), 1)
        self.assertIn("Verify using:", self.bd_show(old)["description"], "nothing moves unasked")
        done = self.m.invoke_extra(
            "upgrade", {"root": self.repo.path, "tracker": "beads", "apply": True}
        )
        self.assertEqual(done["status"], "completed", done)
        self.assertIn("out of 1 description", done["done"][0])
        self.assertTrue(os.path.exists(marker))
        item = self.ask("show-item", id=old)["item"]
        self.assertEqual(
            (item["description"], item["verifyUsing"]), ("Ship it.", ["run:make check"])
        )
        self.assertEqual(self.bd_show(old)["metadata"]["dotdiw"]["verifyUsing"], ["run:make check"])

    def test_a_dotdiw_value_of_the_issues_own_is_left_as_it_is(self):
        """Issues an earlier version left with dotdiw in their metadata as a
        value of their own, null included, read back, and the upgrade passes
        them: each keeps that value and its description as given, those whose
        means stay in their descriptions are named, and every other issue is
        brought up to date."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        marker = os.path.join(self.repo.workspace(), "means-in-metadata")
        env = dict(os.environ, BEADS_DIR=os.path.join(self.repo.workspace(), ".beads"))
        theirs = '{"dotdiw": "customer value"}'
        given = "Ship that.\n\nVerify using:\n- run:make check"
        plain = self.ask("create-item", title="Kept by 2.0", description="Ship it.")["item"]["id"]
        owned = self.ask("create-item", title="Theirs", description="x")["item"]["id"]
        moved = self.ask("create-item", title="Poured by 2.0", description="x")["item"]["id"]
        nulled = self.ask("create-item", title="Nulled", description="x")["item"]["id"]
        for args in (
            [plain, "--metadata", theirs],
            [owned, "--description", given, "--metadata", theirs],
            [nulled, "--description", given, "--metadata", '{"dotdiw": null}'],
            [moved, "--description", "Ship them.\n\nVerify using:\n- run:make test"],
        ):
            p = subprocess.run(["bd", "update", *args], capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
        os.unlink(marker)
        done = self.m.invoke_extra(
            "upgrade", {"root": self.repo.path, "tracker": "beads", "apply": True}
        )
        self.assertEqual(done["status"], "completed", done)
        self.assertIn("out of 1 description", done["done"][0])
        self.assertIn(
            done["done"][1],
            [
                "%s and %s keep the means in their descriptions, since their metadata holds "
                "dotdiw as a value of their own" % pair
                for pair in ((owned, nulled), (nulled, owned))
            ],
        )
        self.assertTrue(os.path.exists(marker))
        for ident in (plain, owned):
            self.assertEqual(self.bd_show(ident)["metadata"]["dotdiw"], "customer value")
        self.assertEqual(self.bd_show(nulled)["metadata"], {"dotdiw": None})
        for ident in (owned, nulled):
            self.assertEqual(self.bd_show(ident)["description"], given)
        shown = {}
        for ident in (plain, owned, moved, nulled):
            item = self.ask("show-item", id=ident)["item"]
            shown[ident] = (item["description"], item.get("verifyUsing") or [])
        self.assertEqual(
            shown,
            {
                plain: ("Ship it.", []),
                owned: (given, []),
                moved: ("Ship them.", ["run:make test"]),
                nulled: (given, []),
            },
        )
        listed = self.ask("list-items")
        self.assertEqual(listed["status"], "completed", listed)
        self.assertEqual(len(listed["items"]), 4)

    def test_an_upgrade_cut_short_is_taken_up_where_it_stopped(self):
        """bd refuses the second update: the upgrade fails and the workspace is
        left unmarked. The next moves only the issue still to move; the one
        moved keeps its description, which still reads like the means, and its
        means."""
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        marker = os.path.join(self.repo.workspace(), "means-in-metadata")
        env = dict(os.environ, BEADS_DIR=os.path.join(self.repo.workspace(), ".beads"))
        made = {}
        for description, means in (
            ("Ship it.\n\nVerify using:\n- run:make lint", ["run:make check"]),
            ("Ship that.\n\nVerify using:\n- run:make test", ["run:make smoke"]),
        ):
            ident = self.ask("create-item", title="Poured by 2.0", description="x")["item"]["id"]
            kept = description + "\n\nVerify using:\n" + "\n".join("- " + m for m in means)
            p = subprocess.run(
                ["bd", "update", ident, "--description", kept],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            made[ident] = (description, means)
        os.unlink(marker)
        shim = tempfile.mkdtemp(prefix="dotdiw-bd-shim-")
        self.addCleanup(shutil.rmtree, shim, True)
        with open(os.path.join(shim, "bd"), "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                'if [ "$1" = update ]; then\n'
                "  echo x >> %s\n"
                "  n=$(wc -l < %s)\n"
                '  if [ $n -gt %d ]; then echo "refused by the test" >&2; exit 1; fi\n'
                "fi\n"
                'exec %s "$@"\n'
                % (
                    shlex.quote(os.path.join(shim, "updates")),
                    shlex.quote(os.path.join(shim, "updates")),
                    1,
                    shlex.quote(shutil.which("bd") or "bd"),
                )
            )
        os.chmod(os.path.join(shim, "bd"), 0o755)
        path = os.environ["PATH"]
        os.environ["PATH"] = shim + os.pathsep + path
        try:
            cut = self.m.invoke_extra(
                "upgrade", {"root": self.repo.path, "tracker": "beads", "apply": True}
            )
        finally:
            os.environ["PATH"] = path
        self.assertEqual(cut["status"], "failed", cut)
        self.assertIn("refused by the test", cut["summary"])
        self.assertFalse(os.path.exists(marker))

        def held(ident):
            item = self.ask("show-item", id=ident)["item"]
            return item["description"], item.get("verifyUsing") or []

        self.assertEqual(len([i for i in made if held(i) == made[i]]), 1, "one moved")
        done = self.m.invoke_extra(
            "upgrade", {"root": self.repo.path, "tracker": "beads", "apply": True}
        )
        self.assertEqual(done["status"], "completed", done)
        self.assertIn("out of 1 description", done["done"][0])
        self.assertTrue(os.path.exists(marker))
        for ident, want in made.items():
            self.assertEqual(held(ident), want)


class TheLocalAdapter(InterfaceRecords, unittest.TestCase):
    """The local adapter answers the interface in records from one sqlite
    file under the home, runs nothing, and closes a poured root itself when
    its last step closes."""

    ADAPTER = "local"

    def test_ready_checks_task_owned_audits_before_any_choice_is_stored(self):
        self.ask("open-tracker", prefix="w")
        for calls in (None, "audit"):
            with self.subTest(calls=calls):
                run = self.ask(
                    "pour-steps",
                    title="Review",
                    formulaRef="review",
                    steps=[dict(id="delivery", title="Deliver")],
                )
                owner = run["stepIds"][0]
                member = self.ask(
                    "create-item", title="Audit", run=owner, step="inspect", calls=calls
                )["item"]["id"]
                self.assertIn(member, self.ask("close-item", id=owner)["blockedBy"])
                self.assertNotIn(owner, {r["id"] for r in self.ask("ready-items")["items"]})
                self.assertEqual(
                    self.ask("close-item", id=member, keepOpen=[owner])["status"], "completed"
                )
                self.assertIn(owner, {r["id"] for r in self.ask("ready-items")["items"]})

    def test_it_names_nobody(self):
        self.assertIsNone(self.ask("describe-tracker").get("actor"))

    def test_a_check_of_a_tracker_runs_alone_in_its_process(self):
        """A check changes the working directory, the environment and the
        adapters registered for its length, which every request in the
        process shares: a request asked while it runs waits until it ends."""
        checking, go_check, listed = threading.Event(), threading.Event(), threading.Event()
        real_scenario, real_files = self.m.conformance_scenario, self.m.formula_files
        worker_folder = os.getcwd()
        scenario_folders: list[str] = []

        def scenario_held(ask, prefix):
            scenario_folders.append(os.getcwd())
            checking.set()
            go_check.wait(30)
            return []

        def listing_seen(root):
            listed.set()
            return real_files(root)

        self.m.conformance_scenario, self.m.formula_files = scenario_held, listing_seen
        self.addCleanup(setattr, self.m, "conformance_scenario", real_scenario)
        self.addCleanup(setattr, self.m, "formula_files", real_files)
        checker = threading.Thread(
            target=self.m.invoke,
            args=("operation.check-tracker", {"root": self.repo.path, "name": "local"}),
        )
        lister = threading.Thread(
            target=self.m.invoke, args=("operation.list-formulas", {"root": self.repo.path})
        )
        checker.start()
        try:
            self.assertTrue(checking.wait(30), "the check began")
            lister.start()
            self.assertFalse(listed.wait(2), "a request ran while the check ran")
        finally:
            go_check.set()
            checker.join(30)
            if lister.ident is not None:
                lister.join(30)
        self.assertTrue(listed.is_set(), "the request ran once the check ended")
        self.assertEqual(len(scenario_folders), 1)
        self.assertNotEqual(scenario_folders[0], worker_folder)
        self.assertEqual(os.getcwd(), worker_folder)

    def test_a_request_lets_go_of_no_lock_another_request_holds(self):
        """Two requests at once in one process, each in a thread of its own:
        one began before the other's close took the checkout's lock and ends
        while that close has yet to log what it wrote. It lets go of no lock
        of the close's, which holds the lock until its log is written."""
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        step = poured["stepIds"][0]
        lock = os.path.join(self.repo.workspace(), self.m.TRACKER_LOCK)
        listing, logging = threading.Event(), threading.Event()
        go_list, go_log = threading.Event(), threading.Event()
        real_files, real_log = self.m.formula_files, self.m.witness_from

        def listing_held(root):
            if threading.current_thread() is lister:
                listing.set()
                go_list.wait(30)
            return real_files(root)

        def logging_held(operation, request, response):
            if operation == "operation.forward-to-the-tracker":
                logging.set()
                go_log.wait(30)
            real_log(operation, request, response)

        self.m.formula_files, self.m.witness_from = listing_held, logging_held
        self.addCleanup(setattr, self.m, "formula_files", real_files)
        self.addCleanup(setattr, self.m, "witness_from", real_log)
        lister = threading.Thread(
            target=self.m.invoke, args=("operation.list-formulas", {"root": self.repo.path})
        )
        closer = threading.Thread(
            target=self.m.invoke,
            args=(
                "operation.forward-to-the-tracker",
                {"root": self.repo.path, "tracker": "local", "arguments": ["close", step]},
            ),
        )
        lister.start()
        try:
            self.assertTrue(listing.wait(30), "the listing began")
            closer.start()
            self.assertTrue(logging.wait(30), "the close wrote, and has yet to log it")
            go_list.set()
            lister.join(30)
            with open(lock, "a", encoding="utf-8") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    taken = True
                    fcntl.flock(fh, fcntl.LOCK_UN)
                except BlockingIOError:
                    taken = False
            self.assertFalse(taken, "the listing let go of the close's lock")
        finally:
            go_list.set()
            go_log.set()
            lister.join(30)
            if closer.ident is not None:
                closer.join(30)

    def test_what_it_says_of_itself(self):
        info = self.ask("describe-tracker")["info"]
        self.assertEqual(info["extras"], ["upgrade"])
        opened = self.ask("open-tracker", prefix="t")
        self.assertTrue(opened["path"].endswith("dotdiw.sqlite"))
        self.assertEqual(sorted(os.listdir(self.repo.workspace())), ["dotdiw.sqlite"])
        out = self.m.invoke_extra(
            "forward", {"root": self.repo.path, "tracker": "local", "arguments": ["list"]}
        )
        self.assertEqual((out["status"], out["reason"]), ("failed", "unsupported"))

    def test_a_store_made_before_1_0_reads_its_molecule_roots_as_root(self):
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="mol-x", title="mol-x", steps=[{"id": "a", "title": "A"}]
        )
        root, (step,) = poured["rootId"], poured["stepIds"]
        conn = sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
        with conn:
            conn.execute("UPDATE items SET kind = 'molecule' WHERE id = ?", (root,))
            # Such a store kept no run on a step: its root is its parent alone.
            conn.execute("UPDATE items SET kind = 'epic', run = NULL WHERE id = ?", (step,))
        conn.close()
        self.assertEqual(self.ask("show-item", id=root)["item"]["kind"], "root")
        self.assertEqual(self.ask("show-item", id=step)["item"]["kind"], "task")
        self.assertEqual(
            self.ask("close-item", id=step, closeReason="done")["closedIds"],
            [step, root],
            "a root kept as molecule still closes with its last step",
        )

    def test_the_means_are_kept_in_a_column_of_their_own(self):
        """A description that reads like the means is a description, kept and
        returned as given, and the means are a column's, not a section's."""
        self.ask("open-tracker", prefix="t")
        given = "Ship it.\n\nVerify using:\n- not a means"
        means = ["run:make check", "https://example.invalid/runs/1"]
        poured = self.ask(
            "pour-steps",
            formulaRef="mol-x",
            title="mol-x",
            steps=[{"id": "a", "title": "A"}],
            description=given,
            verifyUsing=means,
        )
        made = self.ask("create-item", title="Moved", description=given, verifyUsing=means)
        for ident in (poured["rootId"], made["item"]["id"]):
            item = self.ask("show-item", id=ident)["item"]
            self.assertEqual((item["description"], item["verifyUsing"]), (given, means))
            conn = sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
            row = conn.execute(
                "SELECT description, verify_using FROM items WHERE id = ?", (ident,)
            ).fetchone()
            conn.close()
            self.assertEqual(row, (given, json.dumps(means)))

    def test_a_store_made_before_3_0_is_brought_up_to_date_when_init_asks(self):
        a_store_as_2_0_kept_it(
            os.path.join(self.repo.workspace(), "dotdiw.sqlite"),
            [
                ("t-a", "root", "Ship it.\n\nVerify using:\n- run:make check"),
                ("t-b", "root", "Verify using:\n- run:make check"),
                ("t-c", "task", "Looks like one.\n\nVerify using:\n- x\n\nVerify using:"),
                ("t-d", "task", "Plain."),
                ("t-e", "task", None),
            ],
        )
        asked = self.m.invoke_extra("upgrade", {"root": self.repo.path, "tracker": "local"})
        self.assertEqual(asked["status"], "completed")
        self.assertEqual(len(asked["pending"]), 2)
        self.assertEqual(asked["done"], [])
        conn = sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
        columns = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
        conn.close()
        self.assertNotIn("verify_using", columns, "nothing is changed without apply")
        done = self.m.invoke_extra(
            "upgrade", {"root": self.repo.path, "tracker": "local", "apply": True}
        )
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["pending"], [])
        self.assertIn("out of 3 descriptions", done["done"][0])
        self.assertEqual(done["done"][1], "the store keeps each poured step's claim and its values")
        expect = {
            "t-a": ("Ship it.", ["run:make check"]),
            "t-b": (None, ["run:make check"]),
            "t-c": ("Looks like one.\n\nVerify using:\n- x", None),
            "t-d": ("Plain.", None),
            "t-e": (None, None),
        }
        for ident, (description, means) in expect.items():
            item = self.ask("show-item", id=ident)["item"]
            self.assertEqual(
                (item.get("description"), item.get("verifyUsing")), (description, means)
            )
        again = self.m.invoke_extra(
            "upgrade", {"root": self.repo.path, "tracker": "local", "apply": True}
        )
        self.assertEqual((again["pending"], again["done"]), ([], []), "once")

    def test_a_store_made_by_3_0_takes_step_claims_when_init_asks(self):
        """A store 3.0.0 made has no place for a step's claim: the upgrade says
        so, adds it with apply, and a pour then keeps each step's claim."""
        self.ask("open-tracker", prefix="t")
        store = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        conn = sqlite3.connect(store)
        with conn:
            for column in ("step", "claim", "claim_values", "run"):
                conn.execute("ALTER TABLE items DROP COLUMN %s" % column)
            conn.execute("UPDATE meta SET value = '2' WHERE key = 'schema'")
        conn.close()
        asked = self.m.invoke_extra("upgrade", {"root": self.repo.path, "tracker": "local"})
        self.assertEqual(asked["pending"], ["its store has no place for a step's claim"])
        done = self.m.invoke_extra(
            "upgrade", {"root": self.repo.path, "tracker": "local", "apply": True}
        )
        self.assertEqual(done["done"], ["the store keeps each poured step's claim and its values"])
        claim = {"statement": "Counted {{ n }}.", "slots": ["n"]}
        poured = self.ask(
            "pour-steps",
            formulaRef="mol-x",
            title="mol-x",
            steps=[{"id": "a", "title": "A", "claim": claim}],
        )
        item = self.ask("show-item", id=poured["stepIds"][0])["item"]
        self.assertEqual((item["step"], item["claim"]), ("a", claim))

    def test_the_notice_the_past_titles_and_from_read_every_item(self):
        """Past the 300th item, a procedure built by hand is noticed, its steps
        are read for --from, and its title counts among the past ones. It is
        done, and the store lists open items first, so 305 open ones put it
        past the 300th whatever their ids."""
        self.ask("open-tracker", prefix="t")
        parent = self.ask("create-item", title="Rotate the signing keys by hand")["item"]["id"]
        kids = [
            self.ask("create-item", title="Step %d" % n, parent=parent)["item"]["id"]
            for n in range(3)
        ]
        self.ask("add-need", id=kids[1], needs=kids[0])
        self.ask("add-need", id=kids[2], needs=kids[1])
        for ident in kids + [parent]:
            self.assertEqual(self.ask("close-item", id=ident)["status"], "completed")
        for n in range(305):
            self.ask("create-item", title="Item %d" % n)
        found = self.m.invoke(
            "operation.notice-handmade-procedures", {"root": self.repo.path, "tracker": "local"}
        )
        self.assertIn(parent, [u["workRef"] for u in found["undeclared"]])
        self.assertIsNotNone(self.m.steps_from(self.repo.path, "local", parent))
        self.assertIn(
            "Rotate the signing keys by hand", self.m.past_titles(self.repo.path, "local")
        )

    def test_a_poured_root_closes_with_its_last_step(self):
        self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps",
            formulaRef="mol-x",
            title="mol-x",
            steps=[{"id": "a", "title": "A"}, {"id": "b", "title": "B", "needs": ["a"]}],
        )
        a, b = poured["stepIds"]
        self.assertEqual(self.ask("close-item", id=a)["closedIds"], [a])
        self.assertEqual(
            self.ask("close-item", id=b, closeReason="done")["closedIds"], [b, poured["rootId"]]
        )
        root = self.ask("show-item", id=poured["rootId"])["item"]
        self.assertEqual((root["status"], root["reason"]), ("closed", "every step closed"))
        # And with the last item made under it by hand, which is of no run:
        # its parent, a poured root, closes with it.
        again = self.ask(
            "pour-steps", formulaRef="mol-y", title="mol-y", steps=[{"id": "a", "title": "A"}]
        )
        under = self.ask("create-item", title="By hand", parent=again["rootId"])["item"]
        self.assertIsNone(under.get("run"), under)
        self.assertEqual(
            self.ask("close-item", id=again["stepIds"][0])["closedIds"], [again["stepIds"][0]]
        )
        self.assertEqual(
            self.ask("close-item", id=under["id"])["closedIds"], [under["id"], again["rootId"]]
        )
        # A plain parent is the worker's to close; a cycle is refused.
        p = self.ask("create-item", title="P")["item"]["id"]
        c = self.ask("create-item", title="C", parent=p)["item"]["id"]
        self.assertEqual(self.ask("close-item", id=p)["blockedBy"], [c])
        self.assertEqual(self.ask("close-item", id=c)["closedIds"], [c])
        self.assertEqual(self.ask("close-item", id=p)["closedIds"], [p])
        x = self.ask("create-item", title="X")["item"]["id"]
        y = self.ask("create-item", title="Y")["item"]["id"]
        self.assertEqual(self.ask("add-need", id=x, needs=y)["status"], "completed")
        self.assertEqual(self.ask("add-need", id=y, needs=x)["reason"], "cycle")
        self.assertEqual(self.ask("add-need", id=x, needs=x)["reason"], "cycle")
        self.assertEqual(self.ask("update-item", id=x, status="nonsense")["reason"], "bad-status")
        self.assertEqual(self.ask("update-item", id=x, parent="t-zzzz")["reason"], "item-not-found")

    def other_connection(self):
        """A second connection to the store, one that will not wait."""
        other = sqlite3.connect(self.ask("describe-tracker")["path"], timeout=0)
        self.addCleanup(other.close)
        return other

    @staticmethod
    def meddle(other, sql, args=()):
        try:
            other.execute(sql, args)
            other.commit()
            return "written"
        except sqlite3.OperationalError as e:
            other.rollback()
            return str(e)

    def test_two_needs_cannot_close_a_cycle_between_them(self):
        """Another writer tries the opposite edge at the moment this one has
        checked for a cycle: it must wait, and then its own check sees this."""
        self.ask("open-tracker", prefix="t")
        a = self.ask("create-item", title="A")["item"]["id"]
        b = self.ask("create-item", title="B")["item"]["id"]
        other, real, seen = self.other_connection(), self.m.local_waiting, []

        def waiting(conn, start):
            found = real(conn, start)
            sql = "INSERT INTO edges (id, needs) VALUES (?, ?)"
            seen.append(self.meddle(other, sql, (b, a)))
            return found

        self.m.local_waiting = waiting
        self.addCleanup(setattr, self.m, "local_waiting", real)
        out = self.ask("add-need", id=a, needs=b)
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(seen, ["database is locked"])
        self.m.local_waiting = real
        self.assertEqual(self.ask("add-need", id=b, needs=a)["reason"], "cycle")

    def a_root_its_step_and_a_task(self):
        """A poured root, the one step it waits on, and a task of its own."""
        if self.ask("describe-tracker").get("path") is None or not os.path.exists(
            self.ask("describe-tracker")["path"]
        ):
            self.ask("open-tracker", prefix="t")
        poured = self.ask(
            "pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}]
        )
        task = self.ask("create-item", title="T")["item"]["id"]
        return poured["rootId"], poured["stepIds"][0], task

    def test_a_root_and_its_step_cannot_come_to_wait_on_each_other(self):
        """A root waits on its step, as its parent and as the root of its run:
        the step cannot need the root, nor the root stand under the step or
        under itself."""
        root, step, _ = self.a_root_its_step_and_a_task()
        for operation, request in (
            ("add-need", {"id": step, "needs": root}),
            ("update-item", {"id": root, "parent": step}),
            ("update-item", {"id": root, "parent": root}),
        ):
            out = self.ask(operation, **request)
            self.assertEqual(out.get("reason"), "cycle", (operation, request, out))
        self.assertEqual(self.ask("close-item", id=step)["closedIds"], [step, root])

    def test_the_last_step_closes_the_root_of_its_run_wherever_it_stands(self):
        """Inside the adapter, in the close's own write: a step moved under
        another run's root, the last open step of the run it was poured in,
        closes that run's root, named after it; the root it stands under now,
        with a step of its own open, stays open."""
        self.ask("open-tracker", prefix="t")
        first = self.ask("pour-steps", formulaRef="m", title="m", steps=[{"id": "a", "title": "A"}])
        second = self.ask(
            "pour-steps", formulaRef="n", title="n", steps=[{"id": "b", "title": "B"}]
        )
        moved = second["stepIds"][0]
        out = self.ask("update-item", id=moved, parent=first["rootId"])
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(self.ask("close-item", id=moved)["closedIds"], [moved, second["rootId"]])
        self.assertEqual(self.ask("show-item", id=first["rootId"])["item"]["status"], "open")

    def test_a_parent_and_a_need_cannot_close_a_cycle_between_them(self):
        """A root put under a task while that task is made to need the root's
        step, by two writers at once, each at the moment the other has
        checked: the second waits for the first, and its own check sees it,
        so the run can still close."""
        for first, second in (
            (("update-item", "parent"), ("add-need", "need")),
            (("add-need", "need"), ("update-item", "parent")),
        ):
            with self.subTest(first=first[0]):
                root, step, task = self.a_root_its_step_and_a_task()
                writes = {
                    "parent": ("UPDATE items SET parent = ? WHERE id = ?", (task, root)),
                    "need": ("INSERT INTO edges (id, needs) VALUES (?, ?)", (step, task)),
                }
                asks = {
                    "parent": ("update-item", {"id": root, "parent": task}),
                    "need": ("add-need", {"id": step, "needs": task}),
                }
                other, real = self.other_connection(), self.m.local_waiting
                seen: list[str] = []

                def waiting(
                    conn,
                    start,
                    dropped=(),
                    real=real,
                    seen=seen,
                    other=other,
                    sql=writes[second[1]],
                ):
                    found = real(conn, start, dropped)
                    if not seen:
                        seen.append(self.meddle(other, *sql))
                    return found

                self.m.local_waiting = waiting
                out = self.ask(asks[first[1]][0], **asks[first[1]][1])
                self.m.local_waiting = real
                self.assertEqual(out["status"], "completed", out)
                self.assertEqual(seen, ["database is locked"])
                out = self.ask(asks[second[1]][0], **asks[second[1]][1])
                self.assertEqual(out.get("reason"), "cycle", out)
                if first[1] == "need":  # the step needs the task first
                    self.assertEqual(self.ask("close-item", id=task)["closedIds"], [task])
                self.assertEqual(self.ask("close-item", id=step)["closedIds"], [step, root])

    def test_a_need_cannot_slip_in_under_a_close(self):
        """Another writer adds a need at the moment the close has found no
        blockers: it must wait, so the close is not over an open need."""
        self.ask("open-tracker", prefix="t")
        a = self.ask("create-item", title="A")["item"]["id"]
        b = self.ask("create-item", title="B")["item"]["id"]
        other, real, seen = self.other_connection(), self.m.local_blockers, []

        def blockers(conn, ident):
            found = real(conn, ident)
            sql = "INSERT INTO edges (id, needs) VALUES (?, ?)"
            seen.append(self.meddle(other, sql, (a, b)))
            return found

        self.m.local_blockers = blockers
        self.addCleanup(setattr, self.m, "local_blockers", real)
        out = self.ask("close-item", id=a)
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(seen, ["database is locked"])
        self.assertEqual(self.ask("show-item", id=a)["item"]["needs"], [])

    def test_every_write_holds_the_lock_from_its_first_read(self):
        self.ask("open-tracker", prefix="t")
        p = self.ask("create-item", title="P")["item"]["id"]
        q = self.ask("create-item", title="Q")["item"]["id"]
        other = self.other_connection()
        for name in ("local_fetch", "local_new_id"):
            real = getattr(self.m, name)
            seen: list[str] = []

            def first(*args, real=real, seen=seen):
                seen.append(self.meddle(other, "BEGIN IMMEDIATE"))
                return real(*args)

            setattr(self.m, name, first)
            for operation, request in (
                ("create-item", {"title": "R", "parent": p}),
                ("add-need", {"id": p, "needs": q}),
                ("close-item", {"id": q}),
                ("update-item", {"id": p, "title": "P again"}),
                (
                    "pour-steps",
                    {"formulaRef": "m", "title": "m", "steps": [{"id": "s", "title": "S"}]},
                ),
            ):
                out = self.ask(operation, **request)
                self.assertEqual(out["status"], "completed", (operation, out))
                self.assertEqual(set(seen) - {"database is locked"}, set(), (operation, name))
            setattr(self.m, name, real)

    def test_a_store_another_writer_holds_is_one_line(self):
        self.ask("open-tracker", prefix="t")
        a = self.ask("create-item", title="A")["item"]["id"]
        b = self.ask("create-item", title="B")["item"]["id"]
        other = self.other_connection()
        other.execute("BEGIN IMMEDIATE")
        self.addCleanup(other.rollback)
        self.m.LOCAL_WAIT_SECONDS = 0
        for operation, request in (
            ("create-item", {"title": "C"}),
            ("add-need", {"id": a, "needs": b}),
            ("close-item", {"id": a}),
            ("update-item", {"id": a, "title": "A again"}),
            ("pour-steps", {"formulaRef": "m", "title": "m", "steps": [{"id": "s", "title": "S"}]}),
        ):
            out = self.ask(operation, **request)
            self.assertEqual((out["status"], out["reason"]), ("failed", "adapter-failed"), out)
            self.assertIn("another writer holds", out["summary"])


class TheLocalCommandLine(unittest.TestCase):
    """A repository adopted under the local adapter with no tracker binary on
    the machine: init, create, the formula poured, list, ready, show, close
    and update work through the interface, the tree holds the two
    declaration files only, and a command the tracker does not have is
    refused in one line."""

    def setUp(self):
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)
        self.env = dict(self.repo.env, PATH="/usr/bin:/bin")
        self.repo.write("release-through-tap.formula.toml", FORMULA_A)
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the project as it stands")

    def dotdiw(self, *args):
        return self.repo.dotdiw(*args, env=self.env)

    def test_init_brings_a_store_an_earlier_version_kept_up_to_date(self):
        """A local store kept before 3.0.0 refuses every command but init, and
        init moves its means into their column, once."""
        self.adopted()
        store = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        os.unlink(store)
        a_store_as_2_0_kept_it(store, [("t-a", "root", "Ship it.\n\nVerify using:\n- run:x")])
        code, out = self.dotdiw("list")
        self.assertEqual(code, 1, out)
        self.assertIn("its store keeps the means to prove a run inside descriptions", out)
        self.assertIn("Run dotdiw init once to bring it up to date.", out)
        code, out = self.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertIn("put right what an earlier version of it left here", out)
        self.assertIn("kept in a column of their own, out of 1 description", out)
        code, out = self.dotdiw("list")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertNotIn("earlier version", out)

    def test_create_pour_and_init_read_their_own_flags(self):
        """create, formula pour and init take dotdiw's own flags, and refuse
        any other in one line, naming it, before anything is done, as they
        refuse a flag of their own given no value; --description=<text> gives
        a value that starts with a dash."""
        self.adopted()
        for args, said in (
            (("create", "Named", "--label", "x"), "--label is not one of its flags"),
            (("create", "Named", "-d"), "-d needs a value"),
            (("create", "Named", "-d", "--not-a-flag"), "-d needs a value"),
            (("create", "Named", "--description", "--json"), "--description needs a value"),
            (("init", "--prefix", "--json"), "--prefix needs a value"),
            (("create", "Named", "--tracker="), "--tracker needs a value"),
            (("create", "Named", "--tracker"), "--tracker needs a value"),
            (("create", "Named", "--tracker", "--json"), "--tracker needs a value"),
            (("create", "Two", "words"), "words is one word too many"),
            (("create",), "a title is needed"),
            (("create", "Named", "-p", "high"), "the priority is 0 to 4"),
            (("formula", "pour", "mol-release-through-tap", "--var", "a=b"), "--var is not one"),
            (("init", "--force"), "--force is not one of its flags"),
        ):
            with self.subTest(args=args):
                code, out = self.dotdiw(*args)
                self.assertEqual(code, 2, out)
                self.assertIn(said, out)
                self.assertEqual(len(out.strip().splitlines()), 1, out)
        code, out = self.dotdiw("list", "--json")
        self.assertNotIn("Named", out)
        code, out = self.dotdiw(
            "create", "Named", "-p", "P1", "--description=--not-a-flag", "--json"
        )
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        self.assertEqual((made["priority"], made["description"]), (1, "--not-a-flag"))
        code, out = self.dotdiw("create", "Release v0.3.0 through the tap")
        self.assertIn("Formulas that may apply", out)
        code, out = self.dotdiw("create", "Release v0.4.0 through the tap", "-q")
        self.assertEqual(code, 0, out)
        self.assertIn("Created issue:", out)
        self.assertNotIn("Formulas that may apply", out)

    def test_show_says_who_an_item_is_assigned_to(self):
        self.adopted()
        ident = self.made("Theirs")
        code, out = self.dotdiw("show", ident)
        self.assertEqual(code, 0, out)
        self.assertNotIn("Assignee", out)
        code, out = self.dotdiw("update", ident, "-a", "me")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("show", ident)
        self.assertEqual(code, 0, out)
        self.assertIn("Assignee: me\n", out)
        code, out = self.dotdiw("show", ident, "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["assignee"], "me")
        code, out = self.dotdiw("list", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual([i["assignee"] for i in json.loads(out)], ["me"])

    def test_init_names_nobody_here(self):
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Acting as", out)

    def test_learn_claims_only_the_trackers_own_name(self):
        """A worker types git to commit a formula, as formula new tells them, so
        what dotdiw spares them is the tracker's name."""
        code, taught = self.dotdiw("learn")
        self.assertEqual(code, 0, taught)
        self.assertIn("so you never type the\ntracker's own name.", taught)
        self.assertNotIn("anything else", taught)

    def test_help_is_the_conventions_text(self):
        """The tracker's help is the pass-through's to give, and a store has
        none: --help, -h and help print what bare dotdiw prints, and exit 0."""
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, taught = self.dotdiw()
        self.assertEqual(code, 0, taught)
        self.assertIn("how work gets done in this project", taught)
        for word in ("--help", "-h", "help"):
            code, out = self.dotdiw(word)
            self.assertEqual(code, 0, out)
            self.assertEqual(out, taught, word)

    def adopted(self):
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)

    def made(self, *args):
        code, out = self.dotdiw("create", *args, "-q")
        self.assertEqual(code, 0, out)
        return group1(r"Created issue: (\S+)", out)

    def test_update_given_an_empty_parent_takes_the_item_from_under_its_parent(self):
        """update --parent "" and --parent= take the item from under its
        parent, as said in one line; nothing else of it changes."""
        self.adopted()
        top = self.made("Top")
        child = self.made("Child", "--parent", top)
        for form in (("--parent", ""), ("--parent=",)):
            with self.subTest(form=form):
                code, out = self.dotdiw("update", child, "--parent", top)
                self.assertEqual(code, 0, out)
                code, out = self.dotdiw("update", child, *form)
                self.assertEqual(code, 0, out)
                self.assertNotIn("Traceback", out)
                code, out = self.dotdiw("show", child, "--json")
                shown = json.loads(out)
                self.assertEqual((shown.get("parent"), shown["title"]), (None, "Child"), out)

    def test_the_notice_names_a_parent_built_by_hand_and_never_a_root(self):
        """A parent of kind task with ordered children is a procedure carried out
        by hand; the root a pour made is of kind root, and never named."""
        self.adopted()
        parent = self.made("Handle the webhook backlog")
        steps = [
            self.made(title, "--parent", parent)
            for title in ("Drain the queue", "Replay the failures", "Reconcile the ledger")
        ]
        for i in range(1, len(steps)):
            self.assertEqual(self.dotdiw("dep", "add", steps[i], steps[i - 1])[0], 0)
        # An id no formula's words reach, so that only the kind keeps the root
        # out of the notice.
        self.repo.write(
            "ops/rotate.formula.toml",
            FORMULA_A.replace('formula = "mol-release-through-tap"', 'formula = "mol-q7x"'),
        )
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "a formula with an id of its own")
        code, out = self.dotdiw("formula", "pour", "mol-q7x")
        self.assertEqual(code, 0, out)
        root = group1(r"Root issue: (\S+)", out)
        code, out = self.dotdiw("check")
        self.assertIn("--from %s" % parent, out)
        self.assertNotIn("--from %s" % root, out)

    def test_the_notice_quotes_the_title_it_prints(self):
        """A title is the tracker's text: in the line printed to be copied, a
        shell reads it as one word and nothing in it as a command."""
        self.adopted()
        title = 'Handle the "webhook" backlog $(touch PWNED)'
        parent = self.made(title)
        steps = [
            self.made(t, "--parent", parent)
            for t in ("Drain the queue", "Replay the failures", "Reconcile the ledger")
        ]
        for i in range(1, len(steps)):
            self.assertEqual(self.dotdiw("dep", "add", steps[i], steps[i - 1])[0], 0)
        code, out = self.dotdiw("check")
        line = next(x for x in out.splitlines() if "--from %s" % parent in x)
        self.assertEqual(shlex.split(line), ["dotdiw", "formula", "new", title, "--from", parent])

    def test_the_nudge_quotes_the_text_it_prints(self):
        module = load_module("dotdiw_nudge")
        text = 'First bump "the formula", then install $(touch PWNED), then announce'
        said = module.invoke("operation.nudge-towards-a-formula", {"root": HERE, "text": text})
        self.assertTrue(said["nudged"])
        words = shlex.split(said["command"])
        self.assertEqual(words[:3], ["dotdiw", "formula", "new"])
        self.assertEqual(len(words), 4)
        self.assertTrue(text.startswith(words[3]), words)

    def test_formula_new_seeds_named_work_and_never_a_root(self):
        """A new formula's examples start from the titles of work named here
        before; a root a pour made is titled with a formula's id, and is never
        one of them."""
        self.adopted()
        self.made("Release v0.3 through the tap")
        code, out = self.dotdiw("formula", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, out)
        os.mkdir(os.path.join(self.repo.path, "seeded"))
        code, out = self.dotdiw("formula", "new", "Release through tap", "--at", "seeded")
        self.assertEqual(code, 0, out)
        with open(
            os.path.join(self.repo.path, group1(r"Wrote (\S+)", out)), encoding="utf-8"
        ) as fh:
            written = fh.read()
        self.assertIn('  "Release v0.3 through the tap",\n', written)
        self.assertNotIn('  "mol-release-through-tap",\n', written)

    def test_a_description_is_saved_on_the_item(self):
        self.adopted()
        ident = self.made("Described", "-d", "Why this work exists")
        store = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        conn = sqlite3.connect(store)
        self.addCleanup(conn.close)
        row = conn.execute("SELECT description FROM items WHERE id = ?", (ident,)).fetchone()
        self.assertEqual(row, ("Why this work exists",))

    def test_json_is_json(self):
        """A flag the command accepts is a promise about what it prints: what
        each command prints with --json parses, in the shape the tracker's
        own does, one object or a list of the records written."""
        self.adopted()
        code, out = self.dotdiw("create", "Thing", "--json")
        self.assertEqual(code, 0, out)
        thing = json.loads(out)
        self.assertEqual((thing["title"], thing["status"]), ("Thing", "open"))
        other = self.made("Other")
        code, out = self.dotdiw("update", thing["id"], "--title", "Renamed", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual([i["title"] for i in json.loads(out)], ["Renamed"])
        code, out = self.dotdiw("dep", "add", other, thing["id"], "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), {"id": other, "needs": thing["id"]})
        code, out = self.dotdiw("close", thing["id"], "--reason", "done", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual([(i["id"], i["reason"]) for i in json.loads(out)], [(thing["id"], "done")])
        code, out = self.dotdiw("mol", "pour", "mol-release-through-tap", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        self.assertTrue(poured["rootId"] and poured["stepIds"], poured)

    def test_a_chain_is_listed_to_its_end(self):
        self.adopted()
        root = self.made("Root")
        child = self.made("Child", "--parent", root)
        grand = self.made("Grandchild", "--parent", child)
        great = self.made("Great-grandchild", "--parent", grand)
        for verb in ("list", "ready"):
            code, out = self.dotdiw(verb)
            self.assertEqual(code, 0, out)
            lines = out.splitlines()
            self.assertEqual(
                lines[:4],
                [
                    "\u25cb %s P2 Root" % root,
                    "\u2514\u2500\u2500 \u25cb %s P2 Child" % child,
                    "    \u2514\u2500\u2500 \u25cb %s P2 Grandchild" % grand,
                    "        \u2514\u2500\u2500 \u25cb %s P2 Great-grandchild" % great,
                ],
                verb,
            )

    def test_a_tree_is_drawn_the_way_the_tracker_draws_one(self):
        """The same lines bd prints for the same tree, and an item in a parent
        loop, which no root reaches, is still printed."""
        m = load_module("dotdiw_for_the_tree")

        def item(ident, parent=None):
            return {
                "id": ident,
                "title": ident.upper(),
                "status": "open",
                "priority": 2,
                "parent": parent,
            }

        items = [
            item("r"),
            item("c1", "r"),
            item("g", "c1"),
            item("c2", "r"),
            item("x", "y"),
            item("y", "x"),
        ]
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            m.show_forward(
                {"arguments": ["list"]},
                {
                    "operation": "operation.list-items",
                    "answers": [{"status": "completed", "summary": "x", "items": items}],
                    "printed": False,
                },
            )
        self.assertEqual(
            buffer.getvalue().splitlines()[:6],
            [
                "\u25cb r P2 R",
                "\u251c\u2500\u2500 \u25cb c1 P2 C1",
                "\u2502   \u2514\u2500\u2500 \u25cb g P2 G",
                "\u2514\u2500\u2500 \u25cb c2 P2 C2",
                "\u25cb x P2 X",
                "\u2514\u2500\u2500 \u25cb y P2 Y",
            ],
        )

    FIRST_DECLARED_LAST = """formula = "mol-backwards"
description = "A procedure whose steps are written with the last first."
examples = ["Run the backwards procedure"]
version = 1
type = "workflow"

[[steps]]
id = "second"
title = "The second step"
needs = ["first"]

[[steps]]
id = "first"
title = "The first step"
"""

    def test_a_need_on_a_step_declared_later_pours(self):
        self.adopted()
        self.repo.write("backwards.formula.toml", self.FIRST_DECLARED_LAST)
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the backwards one")
        code, out = self.dotdiw("mol", "pour", "mol-backwards")
        self.assertEqual(code, 0, out)
        root = group1(r"Root issue: (\S+)", out)
        code, out = self.dotdiw("list", "--all", "--json")
        rows = {r["title"]: r for r in json.loads(out) if r.get("parent") == root}
        self.assertEqual(rows["The second step"]["needs"], [rows["The first step"]["id"]])

    def test_a_cycle_among_steps_is_refused_and_writes_nothing(self):
        self.adopted()
        self.repo.write(
            "loop.formula.toml",
            self.FIRST_DECLARED_LAST.replace("mol-backwards", "mol-loop").replace(
                'title = "The first step"', 'title = "The first step"\nneeds = ["second"]'
            ),
        )
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the loop")
        code, out = self.dotdiw("mol", "pour", "mol-loop")
        self.assertEqual(code, 1, out)
        self.assertIn("cycle", out)
        self.assertNotIn("Traceback", out)
        code, out = self.dotdiw("list", "--all", "--json")
        self.assertEqual(json.loads(out), [])

    def test_creates_at_once_all_land(self):
        """Eight processes on one store: each waits its turn, and each id is
        one nobody else was given."""
        self.adopted()
        running = [
            subprocess.Popen(
                [sys.executable, "-I", DOTDIW, "create", "Work %d" % n, "-q"],
                cwd=self.repo.path,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for n in range(8)
        ]
        said = [p.communicate()[0] for p in running]
        self.assertEqual([p.returncode for p in running], [0] * 8, said)
        code, out = self.dotdiw("list", "--json")
        self.assertEqual(
            sorted(i["title"] for i in json.loads(out)), ["Work %d" % n for n in range(8)]
        )

    def test_a_switch_that_fails_keeps_the_choice(self):
        """No bd on this PATH: the switch fails, says so, and the checkout
        stays on the tracker that works."""
        self.adopted()
        code, out = self.dotdiw("tracker", "use", "beads")
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.repo.config("dotdiw.tracker"), "local")
        code, out = self.dotdiw("create", "Still works here")
        self.assertEqual(code, 0, out)

    def test_a_day_without_the_binary(self):
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)
        self.assertIn("Adopted. The tracker is local, under", out)
        self.assertIn("Declared where work starts", out)
        self.assertEqual(self.repo.config("dotdiw.tracker"), "local")
        self.assertEqual(
            sorted(os.listdir(self.repo.path)),
            [".git", "AGENTS.md", "CLAUDE.md", "release-through-tap.formula.toml"],
        )
        self.assertEqual(sorted(os.listdir(self.repo.workspace())), ["dotdiw.sqlite"])
        code, out = self.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertIn("this repository is adopted; its tracker is", out)

        code, out = self.dotdiw("--version")
        self.assertEqual(out.strip().split("\n")[1], "  tracker local 5.0.0", out)

        code, out = self.dotdiw("create", "Release v0.3.0 through the tap")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"Created issue: w-[a-z0-9]{4} \u2014 Release v0.3.0 through the tap")
        self.assertIn("  Priority: P2\n  Status: open", out)
        self.assertIn("release-through-tap", out, "the formula surfaced")
        work = group1("Created issue: (\\S+)", out)

        code, out = self.dotdiw("mol", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, out)
        self.assertIn("Poured mol: created 4 issues", out)
        root = group1("Root issue: (\\S+)", out)

        code, out = self.dotdiw("list", "--all", "--json")
        rows = json.loads(out)
        self.assertEqual(len(rows), 5)
        steps = [r["id"] for r in rows if r.get("parent") == root]
        self.assertEqual(len(steps), 3)
        code, out = self.dotdiw("list")
        self.assertIn(work, out)
        self.assertIn("\u2514\u2500\u2500", out, "the children are drawn under the root")
        self.assertIn("Total: 5 issues (5 open, 0 in progress)", out)

        code, out = self.dotdiw("ready")
        self.assertEqual(code, 0, out)
        self.assertIn("Ready: 3 issues with no active blockers", out)
        first = [r for r in rows if r.get("parent") == root and not r["needs"]][0]["id"]
        last = [
            r
            for r in rows
            if r.get("parent") == root
            and r["needs"]
            and r["needs"][0]
            not in [x["id"] for x in rows if not x["needs"] and x.get("parent") == root]
        ][0]["id"]
        code, out = self.dotdiw("close", last)
        self.assertEqual(code, 1, out)
        self.assertIn("cannot close blocked issue: %s is blocked by [" % last, out)
        code, out = self.dotdiw("close", first, "--reason", "bumped")
        self.assertEqual(code, 0, out)
        self.assertIn(
            "\u2713 Closed %s \u2014 Bump the formula to the new version: bumped" % first, out
        )
        order = [first] + [s for s in steps if s != first and s != last] + [last]
        for step in order[1:]:
            code, out = self.dotdiw("close", step, "-r", "done")
            self.assertEqual(code, 0, out)
        self.assertIn(
            "\u2713 Closed %s: every step closed" % root, out, "the root closed with its last step"
        )

        code, out = self.dotdiw("show", root)
        self.assertEqual(code, 0, out)
        self.assertIn("%s \u00b7 mol-release-through-tap   [P2 \u00b7 CLOSED]" % root, out)
        self.assertIn("Close reason: every step closed", out)
        self.assertIn("CHILDREN", out)
        code, out = self.dotdiw(
            "update", work, "--title", "Release v0.3.1 through the tap", "-p", "1"
        )
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 Updated issue: %s \u2014 Release v0.3.1 through the tap" % work, out)
        other = group1("Created issue: (\\S+)", self.dotdiw("create", "Another", "-q")[1])
        code, out = self.dotdiw("dep", "add", other, work)
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 Added dependency: %s depends on %s" % (other, work), out)
        code, out = self.dotdiw("show", other, "--json")
        self.assertEqual(json.loads(out)["needs"], [work])

        code, out = self.dotdiw("frobnicate", "--now")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.strip(), "dotdiw: frobnicate is not a command of this tracker.")
        code, out = self.dotdiw("show", "w-zzzz")
        self.assertEqual(code, 1, out)
        self.assertIn("w-zzzz names no item here", out)
        self.assertEqual(
            sorted(os.listdir(self.repo.path)),
            [".git", "AGENTS.md", "CLAUDE.md", "release-through-tap.formula.toml"],
        )

    def test_an_unknown_adapter_is_one_line(self):
        code, out = self.dotdiw("init", "--tracker", "nowhere")
        self.assertEqual(code, 1, out)
        self.assertIn("dotdiw: nowhere is not a tracker here; registered: beads, local.", out)
        self.assertEqual(self.repo.config("dotdiw.tracker"), "")
        code, out = self.dotdiw("init", "--tracker=local", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("create", "Something", "--tracker", "nowhere")
        self.assertEqual(code, 1, out)
        self.assertIn("dotdiw: nowhere is not a tracker here", out)


BOOM = """import os
def _ok(**kw):
    d = {"status": "completed", "summary": "ok", "exitCode": 0}
    d.update(kw)
    return d
def store(root):
    return os.path.join(dotdiw_workspace(root), "boom")
def open_tracker(request):
    p = store(request["root"])
    made = not os.path.exists(p)
    os.makedirs(p, exist_ok=True)
    return _ok(created=made, path=p)
def describe(request):
    return _ok(info={"name": "boom", "version": "0", "origin": "loaded"}, path=store(request["root"]))
def create(request):
    raise RuntimeError("the adapter has a bug")
def none(request):
    return _ok(items=[])
def ok(request):
    return _ok()
TRACKER = {"info": {"name": "boom", "version": "0", "interface": 4, "checkTarget": "scratch"},
           "operations": {"operation.open-tracker": open_tracker, "operation.describe-tracker": describe,
                          "operation.create-item": create, "operation.add-need": ok,
                          "operation.pour-steps": ok, "operation.close-item": ok, "operation.show-item": ok,
                          "operation.list-items": none, "operation.update-item": ok, "operation.ready-items": none,
                          "operation.record-values": ok},
           "extras": {}, "store": store}
"""


# A small adapter that passes the scenario: the operations as impl_<name>, so
# that a test can pour them into the file `tracker new` writes.
ACME_BODIES = """import json
import os


def _ok(**kw):
    return dict({"status": "completed", "summary": "ok", "exitCode": 0}, **kw)


def _no(reason):
    return {"status": "failed", "summary": reason, "reason": reason, "exitCode": 1}


def acme_store(root):
    return os.path.join(dotdiw_workspace(root), "acme.json")


def _load(root):
    with open(acme_store(root), encoding="utf-8") as fh:
        return json.load(fh)


def _save(root, data):
    with open(acme_store(root), "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def _make(data, title, **given):
    data["count"] += 1
    ident = given.pop("id", None) or "%s-%d" % (data["prefix"], data["count"])
    item = {"id": ident, "title": title, "kind": "task", "status": "open", "priority": 2,
            "parent": None, "reason": None, "needs": []}
    item.update({k: v for k, v in given.items() if v is not None})
    data["items"][ident] = item
    return item


def _reaches(data, start, goal):
    seen, todo = set(), [start]
    while todo:
        at = todo.pop()
        if at == goal:
            return True
        if at not in seen:
            seen.add(at)
            todo.extend(data["items"][at]["needs"])
    return False


def _open(data, ids):
    return [i for i in ids if data["items"][i]["status"] != "closed"]


def impl_open_tracker(request):
    path = acme_store(request["root"])
    made = not os.path.exists(path)
    if made:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _save(request["root"], {"prefix": request.get("prefix") or "acme", "count": 0, "items": {}})
    return _ok(created=made, path=path)


def impl_describe_tracker(request):
    path = acme_store(request["root"]) if request.get("root") else None
    info = {"name": "acme", "version": "1.0.0", "origin": "loaded"}
    return _ok(info=info, path=path if path and os.path.exists(path) else None)


def impl_create_item(request):
    data = _load(request["root"])
    parent = request.get("parent")
    if parent and parent not in data["items"]:
        return _no("parent-not-found")
    item = _make(data, request["title"], id=request.get("id"), priority=request.get("priority"),
                 parent=parent, description=request.get("description"),
                 verifyUsing=list(request.get("verifyUsing") or []) or None,
                 step=request.get("step"), claim=request.get("claim"), run=request.get("run"),
                 values=list(request.get("values") or []) or None)
    _save(request["root"], data)
    return _ok(item=item)


def impl_add_need(request):
    data = _load(request["root"])
    ident, needs = request["id"], request["needs"]
    if ident not in data["items"] or needs not in data["items"]:
        return _no("item-not-found")
    if _reaches(data, needs, ident):
        return _no("cycle")
    if needs not in data["items"][ident]["needs"]:
        data["items"][ident]["needs"].append(needs)
        _save(request["root"], data)
    return _ok(edge={"id": ident, "needs": needs})


def impl_show_item(request):
    data = _load(request["root"])
    item = data["items"].get(request["id"])
    if item is None:
        return _no("item-not-found")
    kids = [i for i in data["items"].values() if i["parent"] == request["id"]]
    return _ok(item=item, children=kids)


def impl_list_items(request):
    data = _load(request["root"])
    items = list(data["items"].values())
    if request.get("scope") != "all":
        items = [i for i in items if i["status"] != "closed"]
    if request.get("parent"):
        items = [i for i in items if i["parent"] == request["parent"]]
    if request.get("run") is not None:
        items = [i for i in items if i.get("run") == request["run"]]
    return _ok(items=items[: request.get("limit") or len(items)])


def impl_ready_items(request):
    data = _load(request["root"])
    return _ok(items=[i for i in data["items"].values()
                      if i["status"] != "closed" and not _open(data, i["needs"])])


def impl_close_item(request):
    data = _load(request["root"])
    item = data["items"].get(request["id"])
    if item is None:
        return _no("item-not-found")
    kids = [i["id"] for i in data["items"].values() if i["parent"] == item["id"]]
    poured = [i["id"] for i in data["items"].values() if i.get("run") == item["id"] and i["id"] not in kids]
    blockers = _open(data, item["needs"] + kids + poured)
    if blockers:
        return {"status": "blocked", "summary": "blocked", "blockedBy": blockers, "exitCode": 1}
    item.update(status="closed", reason=request.get("closeReason"))
    _save(request["root"], data)
    return _ok(item=item, closedIds=[item["id"]])


def impl_update_item(request):
    if request.get("status") == "closed":
        return _no("close-through-update")
    if request.get("status") not in (None, "open", "in_progress", "blocked"):
        return _no("bad-status")
    data = _load(request["root"])
    item = data["items"].get(request["id"])
    if item is None:
        return _no("item-not-found")
    for key in ("title", "status", "priority", "parent"):
        if request.get(key) is not None:
            item[key] = request[key]
    item["needs"] = [n for n in item.get("needs") or [] if n not in (request.get("dropNeeds") or [])]
    if request.get("dropParent"):
        item["parent"] = None
    _save(request["root"], data)
    return _ok(item=item)


def impl_pour_steps(request):
    steps = request.get("steps") or []
    if not steps:
        return _no("no-steps")
    known = {s["id"] for s in steps}
    needs = {s["id"]: list(s.get("needs") or []) for s in steps}
    if any(n not in known for ns in needs.values() for n in ns):
        return _no("step-not-found")
    left = set(known)
    while left:
        free = {s for s in left if not set(needs[s]) & left}
        if not free:
            return _no("cycle")
        left -= free
    data = _load(request["root"])
    root = _make(data, request["title"], kind="root", description=request.get("description"),
                 verifyUsing=request.get("verifyUsing"))
    made = {s["id"]: _make(data, s["title"], parent=root["id"], step=s["id"], claim=s.get("claim"),
                           run=root["id"])
            for s in steps}
    for s in steps:
        made[s["id"]]["needs"] = [made[n]["id"] for n in needs[s["id"]]]
    _save(request["root"], data)
    return _ok(rootId=root["id"], stepIds=[made[s["id"]]["id"] for s in steps])


def impl_record_values(request):
    data = _load(request["root"])
    item = data["items"].get(request["id"])
    if item is None:
        return _no("item-not-found")
    if request.get("requireOpen") and item["status"] == "closed":
        return _no("step-closed")
    values = [dict(v) for v in item.get("values") or []]
    for v in request["values"]:
        at = next((i for i, h in enumerate(values) if h["label"] == v["label"]), None)
        if not v["text"]:
            if at is not None:
                values.pop(at)
        elif at is None:
            values.append(dict(v))
        else:
            values[at] = dict(v)
    if values:
        item["values"] = values
    else:
        item.pop("values", None)
    _save(request["root"], data)
    return _ok(item=item)


"""
ACME = (
    ACME_BODIES
    + """TRACKER = {
    "info": {"name": "acme", "version": "1.0.0", "interface": 4, "checkTarget": "scratch", "extras": []},
    "operations": {
        "operation.%s" % name.replace("_", "-"): globals()["impl_" + name]
        for name in ("open_tracker", "describe_tracker", "create_item", "add_need", "pour_steps",
                     "close_item", "show_item", "list_items", "update_item", "ready_items",
                     "record_values")
    },
    "extras": {},
    "store": acme_store,
}
"""
)

# acme as a tracker that reads an id it holds nothing of as that of the one
# item whose id begins with it -- as bd reads a deleted root's id as its only
# step's -- and from which another deletes the item ACME_GONE names as it is
# asked for. An item of its that is gone leaves the needs naming it behind.
ACME_LOOSE = (
    ACME.replace(
        "def impl_open_tracker(request):\n",
        "def _read(data, ident):\n"
        '    near = [i for i in data["items"] if i.startswith(ident)]\n'
        '    one = data["items"][near[0]] if len(near) == 1 else None\n'
        '    return data["items"].get(ident) or one\n'
        "\n\n"
        "def impl_open_tracker(request):\n",
    )
    .replace('item = data["items"].get(request["id"])', 'item = _read(data, request["id"])')
    .replace(
        'todo.extend(data["items"][at]["needs"])',
        'todo.extend((data["items"].get(at) or {"needs": []})["needs"])',
    )
    .replace(
        'def impl_show_item(request):\n    data = _load(request["root"])\n',
        'def impl_show_item(request):\n    data = _load(request["root"])\n'
        '    if request["id"] == os.environ.get("ACME_GONE"):\n'
        '        data["items"].pop(request["id"], None)\n'
        '        _save(request["root"], data)\n',
    )
)


class TheWordFormulaPour(unittest.TestCase):
    """dotdiw formula pour is what dotdiw teaches for running a formula, and mol
    pour the older spelling of it: one operation, one answer, and nothing new
    printed for whoever still types the old one."""

    IDS = r"\bw-[a-z0-9.\-]+\b"

    def setUp(self):
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)
        self.env = dict(self.repo.env, PATH="/usr/bin:/bin")
        self.repo.write("release-through-tap.formula.toml", FORMULA_A)
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the project as it stands")

    def dotdiw(self, *args):
        return self.repo.dotdiw(*args, env=self.env)

    def adopted(self):
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)

    def test_it_pours_the_formula(self):
        self.adopted()
        code, out = self.dotdiw("formula", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, out)
        self.assertIn("Poured mol: created 4 issues", out)
        root = group1("Root issue: (\\S+)", out)
        code, out = self.dotdiw("list", "--all", "--json")
        self.assertEqual(code, 0, out)
        steps = [r for r in json.loads(out) if r.get("parent") == root]
        self.assertEqual(len(steps), 3)

    def test_both_spellings_print_the_same(self):
        self.adopted()
        code, new = self.dotdiw("formula", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, new)
        code, older = self.dotdiw("mol", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, older)
        self.assertEqual(re.sub(self.IDS, "<id>", new), re.sub(self.IDS, "<id>", older))

    def test_json_after_the_formula_prints_the_record(self):
        self.adopted()
        code, out = self.dotdiw("formula", "pour", "mol-release-through-tap", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        self.assertTrue(poured["rootId"] and poured["stepIds"], poured)

    def test_it_takes_the_file_name_and_the_path_too(self):
        self.adopted()
        for ident in (
            "release-through-tap",
            "release-through-tap.formula.toml",
            "./release-through-tap.formula.toml",
        ):
            with self.subTest(ident=ident):
                code, out = self.dotdiw("formula", "pour", ident)
                self.assertEqual(code, 0, out)
                self.assertIn("Poured mol: created 4 issues", out)

    def test_with_no_formula_it_says_how_it_is_used(self):
        self.adopted()
        for args in (("formula", "pour"), ("formula", "pour", "--json")):
            with self.subTest(args=args):
                code, out = self.dotdiw(*args)
                self.assertEqual(code, 2, out)
                self.assertEqual(out.strip(), "dotdiw formula pour <formula>")
        code, out = self.dotdiw("list", "--all", "--json")
        self.assertEqual(json.loads(out), [])

    def test_a_formula_nobody_holds_is_refused_the_same(self):
        self.adopted()
        code, out = self.dotdiw("formula", "pour", "mol-nothing")
        self.assertNotEqual(code, 0, out)
        self.assertEqual((code, out), self.dotdiw("mol", "pour", "mol-nothing"))
        code, out = self.dotdiw("list", "--all", "--json")
        self.assertEqual(json.loads(out), [])

    def test_a_repository_not_adopted_is_told_so(self):
        code, out = self.dotdiw("formula", "pour", "mol-release-through-tap")
        self.assertEqual(code, 1, out)
        self.assertIn("this repository is not adopted", out)

    def test_what_dotdiw_prints_teaches_it(self):
        self.adopted()
        code, created = self.dotdiw("create", "Release v0.3.0 through the tap")
        self.assertEqual(code, 0, created)
        self.assertIn("Run it: dotdiw formula pour mol-release-through-tap", created)
        code, listed = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, listed)
        self.assertIn("Run one: dotdiw formula pour <id>", listed)
        code, taught = self.dotdiw("learn")
        self.assertEqual(code, 0, taught)
        self.assertIn("Run a formula:  dotdiw formula pour <formula-id>", taught)
        for said in (created, listed, taught):
            self.assertNotIn("mol pour", said)

    def test_the_declaration_stays_as_0_7_0_wrote_it(self):
        """An adopted checkout rewrites its copy on its next create, as a change
        in its own tree, so a new word there reaches every repository at once.
        2.0.0 changes one sentence on purpose: an uncommitted formula is found
        on its holder's file system, where 0.7.0 said nothing finds it."""
        before = dotdiw_at("v0.7.0")
        if before is None:
            self.skipTest("v0.7.0 is not in this clone's history")
        then = load_module("dotdiw_declared_at_v0_7_0", before).CONVENTIONS
        unfound = (
            "hold: it does\nnot appear in `formula list`, nothing matches it against a "
            "title, and `check`\n"
        )
        found = (
            "hold: it is\nfound on your file system alone, nobody else's `create` reaches "
            "it, and `check`\n"
        )
        self.assertIn(unfound, then)
        self.assertEqual(
            load_module("dotdiw_declared_now").CONVENTIONS, then.replace(unfound, found)
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_under_beads_both_spellings_print_the_same(self):
        repo = Repo()
        self.addCleanup(repo.close)
        repo.write("release-through-tap.formula.toml", FORMULA_A)
        repo.git("add", "-A")
        repo.git("commit", "-qm", "the project as it stands")
        code, out = repo.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, new = repo.dotdiw("formula", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, new)
        self.assertIn("Root issue: ", new)
        code, older = repo.dotdiw("mol", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, older)
        self.assertEqual(re.sub(self.IDS, "<id>", new), re.sub(self.IDS, "<id>", older))
        code, out = repo.dotdiw("formula", "pour", "mol-release-through-tap", "--json")
        self.assertEqual(code, 0, out)
        json.loads(out)


PROVED = """formula = "mol-ship-the-package"
description = "Ship the package to the registry: build it, publish it, and install the published version to prove it went out. Use when releasing a new version."
examples = [
  "Ship the package",
  "Publish the new version to the registry",
  "Release the package",
]
verify-using = [
  "run:make smoke-test",
  "git+https://example.invalid/acme/shop.git#RELEASING.md",
  "https://status.example.invalid/registry",
]
version = 1
type = "workflow"

[[steps]]
id = "build"
title = "Build the package"

[[steps]]
id = "publish"
title = "Publish it"
needs = ["build"]
"""


SIX_STEPS = """formula = "mol-six-steps"
description = "Six steps one after another, declared last first, poured to see that their ids come back in the order the formula gives them and not the order they were made. Use when checking a pour."
examples = ["Pour six steps", "Six steps in order", "Check the order of a pour"]
version = 1
type = "workflow"

[[steps]]
id = "six"
title = "Step six"
needs = ["five"]

[[steps]]
id = "five"
title = "Step five"
needs = ["four"]

[[steps]]
id = "four"
title = "Step four"
needs = ["three"]

[[steps]]
id = "three"
title = "Step three"
needs = ["two"]

[[steps]]
id = "two"
title = "Step two"
needs = ["one"]

[[steps]]
id = "one"
title = "Step one"
"""


class TheMeansToProveARun(unittest.TestCase):
    """A formula's verify-using: read with it and never matched, carried in its
    records, held to being well formed by check, handed to the tracker with the
    root and shown after a pour, and never run, opened or fetched by dotdiw."""

    MEANS = [
        "run:make smoke-test",
        "git+https://example.invalid/acme/shop.git#RELEASING.md",
        "https://status.example.invalid/registry",
    ]

    def setUp(self):
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)
        self.env = dict(self.repo.env, PATH="/usr/bin:/bin")
        self.repo.write("ship-the-package.formula.toml", PROVED)
        self.repo.write("RELEASING.md", "# Releasing\n\nHow a release is proved.\n")
        self.repo.git("remote", "add", "origin", "git@example.invalid:acme/shop.git")
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the project as it stands")
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)

    def dotdiw(self, *args):
        return self.repo.dotdiw(*args, env=self.env)

    def formula(self, means):
        """The formula again, naming these means, committed."""
        lines = PROVED.split("\n")
        start = lines.index("verify-using = [")
        end = lines.index("]", start)
        lines[start : end + 1] = ["verify-using = %s" % means]
        self.repo.write("ship-the-package.formula.toml", "\n".join(lines))
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the means changed")

    def test_a_pour_shows_the_means_and_the_root_keeps_them(self):
        code, out = self.dotdiw("formula", "pour", "mol-ship-the-package")
        self.assertEqual(code, 0, out)
        self.assertIn("Verify using:\n" + "".join("  %s\n" % m for m in self.MEANS), out)
        root = group1("Root issue: (\\S+)", out)
        code, out = self.dotdiw("show", root, "--json")
        self.assertEqual(code, 0, out)
        shown = json.loads(out)
        self.assertEqual(shown["kind"], "root")
        self.assertEqual(shown["verifyUsing"], self.MEANS)
        self.assertTrue(shown["description"].startswith("Ship the package to the registry"))
        code, out = self.dotdiw("formula", "pour", "mol-ship-the-package", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["verifyUsing"], self.MEANS)

    def test_formula_list_carries_them_in_json_and_keeps_its_line(self):
        code, out = self.dotdiw("formula", "list", "--json")
        self.assertEqual(code, 0, out)
        held = [f for f in json.loads(out) if f["formula"] == "mol-ship-the-package"]
        self.assertEqual(held[0]["verifyUsing"], self.MEANS)
        code, out = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, out)
        self.assertNotIn("run:make smoke-test", out)

    def test_the_means_are_never_run_or_matched(self):
        self.formula('["run:touch ran", "run:zanzibar quokka", "https://example.invalid/ran"]')
        for args in (
            ("create", "Zanzibar quokka"),
            ("create", "Ship the package"),
            ("formula", "pour", "mol-ship-the-package"),
            ("check",),
            ("formula", "show", "mol-ship-the-package"),
            ("formula", "list"),
        ):
            code, out = self.dotdiw(*args)
            if args == ("create", "Zanzibar quokka"):
                self.assertNotIn("ship-the-package", out, "verify-using is never matched")
        self.assertFalse(os.path.exists(os.path.join(self.repo.path, "ran")), "nothing ran")

    def test_check_names_a_value_it_cannot_read(self):
        self.formula(
            '["make test", "run:", "one\\ntwo", 3, "git+https://example.invalid/acme/shop.git"]'
        )
        code, out = self.dotdiw("check")
        self.assertEqual(code, 1, out)
        for said in (
            'verify-using value "make test" is in none of the forms',
            'verify-using value "run:" names no command',
            'verify-using value "one" is longer than one line',
            "verify-using holds a value that is not text",
            'verify-using value "git+https://example.invalid/acme/shop.git" names a repository'
            " and no file",
        ):
            self.assertIn(said, out)

    def test_check_holds_a_file_of_this_repository_to_being_tracked(self):
        self.formula(
            '["git+https://example.invalid/acme/shop.git#GONE.md",'
            ' "git+ssh://git@example.invalid/acme/shop.git#RELEASING.md",'
            ' "git+https://example.invalid/other/thing.git#elsewhere.md"]'
        )
        code, out = self.dotdiw("check")
        self.assertEqual(code, 1, out)
        self.assertIn("verify-using names GONE.md, which git does not track here", out)
        self.assertNotIn("RELEASING.md, which", out, "a tracked file is held")
        self.assertNotIn("elsewhere.md", out, "another repository's file is shown as it is")
        self.repo.write("GONE.md", "Here after all.\n")
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the file")
        code, out = self.dotdiw("check")
        self.assertNotIn("GONE.md", out)

    def test_check_leaves_a_file_a_claim_names_to_the_run(self):
        """A file of this repository named by a claimed slot is known only once
        the run records it, so check looks for no such file in git."""
        self.repo.write(
            "night.formula.toml",
            'formula = "mol-staff-the-night"\n'
            'description = "Staff the overnight shift and file its roster. Use when a night '
            'needs cover."\n'
            'examples = ["Staff the overnight shift", "File the night roster", '
            '"Cover the night shift"]\n'
            'verify-using = ["git+https://example.invalid/acme/shop.git#{{ staffing.report-path }}"]\n'
            '[[steps]]\nid = "staffing"\ntitle = "File the roster"\n'
            '[steps.claim]\nstatement = "The roster is filed at {{ report-path }}."\n'
            '"report-path:" = {}\n',
        )
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "a means a claim fills")
        code, out = self.dotdiw("check")
        self.assertNotIn("report-path", out)
        self.assertNotIn("which git does not track here", out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_the_means_follow_its_own_output(self):
        repo = Repo(tracker=None)
        self.addCleanup(repo.close)
        repo.write("ship-the-package.formula.toml", PROVED)
        repo.git("add", "-A")
        repo.git("commit", "-qm", "the project as it stands")
        code, out = repo.dotdiw("init", "--tracker", "beads", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("formula", "pour", "mol-ship-the-package")
        self.assertEqual(code, 0, out)
        self.assertIn("Poured mol", out)
        self.assertTrue(
            out.rstrip("\n").endswith(
                "\n".join(["Verify using:"] + ["  %s" % m for m in self.MEANS])
            ),
            out,
        )
        root = group1("Root issue: (\\S+)", out)
        code, out = repo.dotdiw("show", root, "--json")
        self.assertEqual(code, 0, out)
        shown = json.loads(out)
        shown = shown[0] if isinstance(shown, list) else shown
        self.assertNotIn("Verify using:", shown.get("description") or "")
        self.assertEqual(shown["metadata"]["dotdiw"]["verifyUsing"], self.MEANS)
        # Under --json the answer is bd's own, and the means stay out of it;
        # the root it names keeps them all the same.
        code, out = repo.dotdiw("formula", "pour", "mol-ship-the-package", "--json")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Verify using:", out)
        root = json.loads(out)["rootId"]
        code, out = repo.dotdiw("show", root, "--json")
        self.assertEqual(code, 0, out)
        shown = json.loads(out)
        shown = shown[0] if isinstance(shown, list) else shown
        self.assertEqual(shown["metadata"]["dotdiw"]["verifyUsing"], self.MEANS)
        self.assertNotIn("Verify using:", shown.get("description") or "")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_pour_answers_its_steps_in_the_formulas_order(self):
        repo = Repo(tracker=None)
        self.addCleanup(repo.close)
        repo.write("six.formula.toml", SIX_STEPS)
        repo.git("add", "-A")
        repo.git("commit", "-qm", "the project as it stands")
        code, out = repo.dotdiw("init", "--tracker", "beads", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("formula", "pour", "mol-six-steps", "--json")
        self.assertEqual(code, 0, out)
        steps = json.loads(out)["stepIds"]
        titles = []
        for ident in steps:
            code, shown = repo.dotdiw("show", ident, "--json")
            self.assertEqual(code, 0, shown)
            rows = json.loads(shown)
            titles.append((rows[0] if isinstance(rows, list) else rows)["title"])
        self.assertEqual(
            titles, ["Step six", "Step five", "Step four", "Step three", "Step two", "Step one"]
        )

    @uses("bd")
    def test_under_beads_a_pour_that_fails_after_its_root_names_it(self):
        """The pour made its root and a step, and bd refused the next: the pour
        is a failure, and the line said names the root and what it made; with
        --json, the record of what it made is printed, and the line said."""
        repo = Repo(tracker=None)
        self.addCleanup(repo.close)
        repo.write("ship-the-package.formula.toml", PROVED)
        repo.git("add", "-A")
        repo.git("commit", "-qm", "the project as it stands")
        code, out = repo.dotdiw("init", "--tracker", "beads", "--prefix", "w")
        self.assertEqual(code, 0, out)
        shim = tempfile.mkdtemp(prefix="dotdiw-bd-shim-")
        self.addCleanup(shutil.rmtree, shim, True)
        with open(os.path.join(shim, "bd"), "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                'if [ "$1" = create ]; then for a in "$@"; do\n'
                '  case "$a" in --deps=*) echo "refused by the test" >&2; exit 1;; esac\n'
                "done; fi\n"
                'exec %s "$@"\n' % shlex.quote(shutil.which("bd") or "bd")
            )
        os.chmod(os.path.join(shim, "bd"), 0o755)
        env = dict(repo.env, PATH=shim + os.pathsep + repo.env["PATH"])
        code, out = repo.dotdiw("formula", "pour", "mol-ship-the-package", env=env)
        self.assertEqual(code, 1, out)
        self.assertRegex(
            out,
            r"Poured 1 of 2 steps under w-[a-z0-9]+ \(w-[a-z0-9.]+\), "
            r"and the next failed: refused by the test",
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "formula", "pour", "mol-ship-the-package", "--json"],
            cwd=repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = json.loads(p.stdout)
        self.assertEqual(len(record["stepIds"]), 1, record)
        self.assertEqual(
            p.stderr,
            "dotdiw: Poured 1 of 2 steps under %s (%s), and the next failed: refused by the test\n"
            % (record["rootId"], record["stepIds"][0]),
        )

    @uses("bd")
    def test_a_pour_prints_the_same_under_beads_as_under_local(self):
        said = []
        for tracker in ("beads", "local"):
            repo = Repo(tracker=None)
            self.addCleanup(repo.close)
            repo.write("release-through-tap.formula.toml", FORMULA_A)
            repo.git("add", "-A")
            repo.git("commit", "-qm", "the project as it stands")
            code, out = repo.dotdiw("init", "--tracker", tracker, "--prefix", "w")
            self.assertEqual(code, 0, out)
            code, out = repo.dotdiw("formula", "pour", "mol-release-through-tap")
            self.assertEqual(code, 0, out)
            said.append(re.sub(r"w-[a-z0-9.]+", "<id>", out))
        self.assertEqual(said[0], said[1])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_init_stops_where_the_beads_store_cannot_be_brought_up_to_date(self):
        """bd refuses the upgrade's update: init stops in one line naming it,
        every other command is still refused, and the next init finishes."""
        repo = Repo(tracker=None)
        self.addCleanup(repo.close)
        code, out = repo.dotdiw("init", "--tracker", "beads", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("create", "Poured by 2.0", "--json")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        ident = (made[0] if isinstance(made, list) else made)["id"]
        code, out = repo.bd(
            "update", ident, "--description", "Ship it.\n\nVerify using:\n- run:make check"
        )
        self.assertEqual(code, 0, out)
        os.unlink(os.path.join(repo.workspace(), "means-in-metadata"))
        shim = tempfile.mkdtemp(prefix="dotdiw-bd-shim-")
        self.addCleanup(shutil.rmtree, shim, True)
        with open(os.path.join(shim, "bd"), "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                'if [ "$1" = update ]; then\n'
                "  echo x >> %s\n"
                "  n=$(wc -l < %s)\n"
                '  if [ $n -gt %d ]; then echo "refused by the test" >&2; exit 1; fi\n'
                "fi\n"
                'exec %s "$@"\n'
                % (
                    shlex.quote(os.path.join(shim, "updates")),
                    shlex.quote(os.path.join(shim, "updates")),
                    0,
                    shlex.quote(shutil.which("bd") or "bd"),
                )
            )
        os.chmod(os.path.join(shim, "bd"), 0o755)
        env = dict(repo.env, PATH=shim + os.pathsep + repo.env["PATH"])
        code, out = repo.dotdiw("init", env=env)
        self.assertEqual(code, 1, out)
        self.assertIn(
            "init stopped: the store an earlier version kept could not be brought up to date: ",
            out,
        )
        self.assertIn("refused by the test", out)
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        code, out = repo.dotdiw("list")
        self.assertEqual(code, 1, out)
        self.assertIn("Run dotdiw init once to bring it up to date.", out)
        code, out = repo.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertIn("out of 1 description", out)
        code, out = repo.dotdiw("list")
        self.assertEqual(code, 0, out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_init_passes_an_issue_whose_metadata_holds_dotdiw_of_its_own(self):
        """An issue an earlier version made with dotdiw in its metadata as a
        value of its own: init brings the store up to date, and every command
        runs again."""
        repo = Repo(tracker=None)
        self.addCleanup(repo.close)
        code, out = repo.dotdiw("init", "--tracker", "beads", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("create", "Theirs", "--json")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        ident = (made[0] if isinstance(made, list) else made)["id"]
        code, out = repo.bd("update", ident, "--metadata", '{"dotdiw": "customer value"}')
        self.assertEqual(code, 0, out)
        os.unlink(os.path.join(repo.workspace(), "means-in-metadata"))
        code, out = repo.dotdiw("list")
        self.assertEqual(code, 1, out)
        code, out = repo.dotdiw("init")
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("list")
        self.assertEqual(code, 0, out)
        self.assertIn(ident, out)

    def test_learn_teaches_it(self):
        code, out = self.dotdiw("learn")
        self.assertEqual(code, 0, out)
        self.assertIn("A formula may also name the means to prove that its run", out)
        self.assertIn('"run:make smoke-test",', out)


@uses("bd")
class TheArgumentsBeadsIsGiven(unittest.TestCase):
    """Under beads, create reads dotdiw's own flags, a value never taken for an
    option, and what is typed through the pass-through reaches bd read option
    by option, a type that makes a root refused, since only a pour makes one."""

    def setUp(self):
        if not have_bd():
            self.skipTest("bd is not installed")
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)
        code, out = self.repo.dotdiw("init", "--tracker", "beads", "--prefix", "w")
        self.assertEqual(code, 0, out)

    def test_a_value_is_never_read_as_an_option(self):
        code, out = self.repo.dotdiw("create", "Quoted", "--description=--assignee=me", "--json")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        made = made[0] if isinstance(made, list) else made
        self.assertEqual(made.get("description"), "--assignee=me")
        self.assertFalse(made.get("assignee"))
        # And through the pass-through, which reads bd's own flags.
        code, out = self.repo.dotdiw("update", made["id"], "-d", "--assignee=me")
        self.assertEqual(code, 0, out)
        code, out = self.repo.dotdiw("show", made["id"], "--json")
        shown = json.loads(out)
        shown = shown[0] if isinstance(shown, list) else shown
        self.assertEqual(shown.get("description"), "--assignee=me")
        self.assertFalse(shown.get("assignee"))

    def test_a_typed_description_reads_back_as_typed(self):
        """A description typed with -d that reads like the means is kept so
        that the interface gives it back as typed, with no means."""
        typed = "Verify using:\n- a line of this description, not a means"
        code, out = self.repo.dotdiw("create", "Described", "--json")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        ident = (made[0] if isinstance(made, list) else made)["id"]
        code, out = self.repo.dotdiw("update", ident, "-d", typed)
        self.assertEqual(code, 0, out)
        m = load_module("dotdiw_typed_description")
        saved = {k: os.environ.get(k) for k in ("HOME", "DOTDIW_TRACKER", "BEADS_DIR")}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        os.environ["HOME"] = self.repo.home
        for k in ("DOTDIW_TRACKER", "BEADS_DIR"):
            os.environ.pop(k, None)
        item = m.invoke_tracker(
            "operation.show-item", {"root": self.repo.path, "tracker": "beads", "id": ident}
        )["item"]
        self.assertEqual((item.get("description"), item.get("verifyUsing")), (typed, None))

    def test_only_a_pour_makes_a_root(self):
        refused = "Only formula pour makes a root, so a type of molecule is refused."
        for typed in (["-t", "molecule"], ["--type", "molecule"], ["--type=molecule"]):
            with self.subTest(typed=typed):
                code, out = self.repo.dotdiw("create", "A root by hand", *typed)
                self.assertEqual(code, 2, out)
                self.assertIn("is not one of its flags", out)
                self.assertEqual(len(out.strip().splitlines()), 1, out)
        code, out = self.repo.dotdiw("list", "--json")
        self.assertNotIn("A root by hand", out)
        code, out = self.repo.dotdiw("create", "A task", "--json")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        ident = (made[0] if isinstance(made, list) else made)["id"]
        code, out = self.repo.dotdiw("update", ident, "--type", "molecule")
        self.assertEqual(code, 1, out)
        self.assertIn(refused, out)
        code, out = self.repo.dotdiw("show", ident, "--json")
        shown = json.loads(out)
        self.assertEqual((shown[0] if isinstance(shown, list) else shown)["issue_type"], "task")


class TheTrackerCommands(unittest.TestCase):
    """Choosing in the open: list names the adapters and marks the
    checkout's, use writes the choice and opens the store, check proves an
    adapter against the scenario, and migrate moves a workspace's work with
    ids, statuses, reasons and needs intact, the source untouched."""

    def setUp(self):
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)
        self.repo.write("release-through-tap.formula.toml", FORMULA_A)
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the project as it stands")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_an_assignee_of_me_under_beads_is_the_name_bd_records(self):
        repo = self.repo
        code, out = repo.dotdiw("init", "--prefix", "w", "--tracker", "beads")
        self.assertEqual(code, 0, out)
        ident = group1("Created issue: (\\S+)", repo.dotdiw("create", "Mine")[1])

        def assignee():
            code, out = repo.dotdiw("show", ident, "--json")
            self.assertEqual(code, 0, out)
            shown = json.loads(out)
            return (shown[0] if isinstance(shown, list) else shown).get("assignee")

        for flags in (("-a", "me"), ("--assignee", "me"), ("--assignee=me",), ("-a=me",)):
            with self.subTest(flags=flags):
                self.assertEqual(repo.dotdiw("update", ident, "-a", "other")[0], 0)
                code, out = repo.dotdiw("update", ident, *flags)
                self.assertEqual(code, 0, out)
                self.assertEqual(assignee(), "Test")
        env = dict(repo.env, BEADS_ACTOR="Set By Hand")
        self.assertEqual(repo.dotdiw("update", ident, "-a", "me", env=env)[0], 0)
        self.assertEqual(assignee(), "Set By Hand")
        code, out = repo.dotdiw("create", "Mine too", "-a", "me")
        self.assertEqual(code, 2, out)
        self.assertIn("-a is not one of its flags", out)
        code, out = repo.dotdiw("create", "Mine too")
        self.assertEqual(code, 0, out)
        ident = group1("Created issue: (\\S+)", out)
        self.assertEqual(repo.dotdiw("update", ident, "-a", "me")[0], 0)
        self.assertEqual(assignee(), "Test")
        self.assertEqual(repo.dotdiw("update", ident, "-a", "someone")[0], 0)
        self.assertEqual(assignee(), "someone")

    def test_a_loaded_adapter_that_fails_is_one_line(self):
        """An adapter under the home that raises, and a module that does not
        load, reach the worker as one line each, never as a traceback."""
        trackers = os.path.join(self.repo.home, ".dotdiw", "trackers")
        os.makedirs(trackers)
        with open(os.path.join(trackers, "boom.py"), "w", encoding="utf-8") as fh:
            fh.write(BOOM)
        with open(os.path.join(trackers, "broken.py"), "w", encoding="utf-8") as fh:
            fh.write("def broken(:\n")
        env = dict(self.repo.env, PATH="/usr/bin:/bin")
        code, out = self.repo.dotdiw("init", "--tracker", "boom", "--prefix", "b", env=env)
        self.assertEqual(code, 0, out)
        code, out = self.repo.dotdiw("create", "Try the adapter", env=env)
        self.assertEqual(code, 1, out)
        self.assertIn(
            "dotdiw: boom failed inside create-item: RuntimeError: the adapter has a bug", out
        )
        self.assertNotIn("Traceback", out)
        code, out = self.repo.dotdiw("tracker", "list", env=env)
        self.assertEqual(code, 0, out)
        self.assertIn("broken   did not load   loaded, from ", out)
        code, out = self.repo.dotdiw("tracker", "use", "broken", env=env)
        self.assertEqual(code, 1, out)
        self.assertIn("dotdiw: broken did not load from ", out)
        self.assertIn("SyntaxError", out)
        self.assertNotIn("Traceback", out)

    def test_values_outside_their_type_are_one_line(self):
        """The right field names holding the wrong things: what would raise
        wherever the value is read is refused where it comes in."""
        trackers = os.path.join(self.repo.home, ".dotdiw", "trackers")
        os.makedirs(trackers)
        wrong = BOOM.replace('"boom"', '"wrong"').replace(
            'raise RuntimeError("the adapter has a bug")', 'return _ok(item="not a record")'
        )
        wrong = wrong.replace("return _ok(items=[])", 'return _ok(items="not a list")')
        with open(os.path.join(trackers, "wrong.py"), "w", encoding="utf-8") as fh:
            fh.write(wrong)
        env = dict(self.repo.env, PATH="/usr/bin:/bin")
        code, out = self.repo.dotdiw("init", "--tracker", "wrong", "--prefix", "b", env=env)
        self.assertEqual(code, 0, out)
        for args, operation in (
            (("create", "Try it"), "create-item"),
            (("list",), "list-items"),
            (("ready",), "ready-items"),
            (("show", "b-1"), "show-item"),
            (("update", "b-1", "--title", "New"), "update-item"),
        ):
            with self.subTest(command=args[0]):
                code, out = self.repo.dotdiw(*args, env=env)
                self.assertEqual(code, 1, out)
                self.assertIn("dotdiw: wrong failed inside %s: DoorError:" % operation, out)
                self.assertNotIn("Traceback", out)

    def test_list_use_and_check_under_local(self):
        env = dict(self.repo.env, PATH="/usr/bin:/bin")
        code, out = self.repo.dotdiw("init", "--prefix", "w", env=env)
        self.assertEqual(code, 0, out)
        code, out = self.repo.dotdiw("tracker", "list", env=env)
        self.assertEqual(code, 0, out)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2, out)
        self.assertRegex(lines[0], r"^  beads\s+not installed\s+shipped$")
        self.assertRegex(lines[1], r"^  local\s+5\.0\.0\s+shipped\s+\(this checkout\)$")
        code, out = self.repo.dotdiw("tracker", "check", "local", env=env)
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("  pass  operation."), 13, out)
        self.assertIn("\u2713 local passed 13 of 13.", out)
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.repo.home, ".dotdiw"))),
            [self.repo.key()],
            "the check's scratch workspace is gone",
        )
        code, out = self.repo.dotdiw("tracker", "use", "nowhere", env=env)
        self.assertEqual(code, 1, out)
        self.assertIn("nowhere is not a tracker here; registered: beads, local.", out)
        self.assertEqual(self.repo.config("dotdiw.tracker"), "local")
        code, out = self.repo.dotdiw("tracker", "check", "nowhere", env=env)
        self.assertEqual(code, 1, out)
        code, out = self.repo.dotdiw("tracker", env=env)
        self.assertEqual(code, 2, out)
        self.assertIn(
            "tracker list | use <name> | check <name or path> | new <name> | migrate <from> <to>",
            out,
        )
        code, out = self.repo.dotdiw("tracker", "migrate", "local", "local", env=env)
        self.assertEqual(code, 1, out)
        self.assertIn("local is the source and the target both", out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_check_beads(self):
        code, out = self.repo.dotdiw("init", "--prefix", "w", "--tracker", "beads")
        self.assertEqual(code, 0, out)
        code, out = self.repo.dotdiw("tracker", "check", "beads")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 beads passed 13 of 13.", out)
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.repo.home, ".dotdiw"))), [self.repo.key()]
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_a_workspace_moves_from_beads_to_local_and_back(self):
        repo = self.repo
        code, out = repo.dotdiw("init", "--prefix", "w", "--tracker", "beads")
        self.assertEqual(code, 0, out)
        work = group1(
            "Created issue: (\\S+)", repo.dotdiw("create", "Release v0.3.0 through the tap")[1]
        )
        other = group1(
            "Created issue: (\\S+)", repo.dotdiw("create", "Fix the login redirect", "-p", "1")[1]
        )
        self.assertEqual(repo.dotdiw("dep", "add", other, work)[0], 0)
        root = group1(
            "Root issue: (\\S+)", repo.dotdiw("mol", "pour", "mol-release-through-tap")[1]
        )
        rows = json.loads(repo.dotdiw("list", "--all", "--json")[1])
        steps = {r["title"]: r["id"] for r in rows if r.get("parent") == root}
        bump = steps["Bump the formula to the new version"]
        self.assertEqual(repo.dotdiw("close", bump, "--reason", "bumped")[0], 0)
        self.assertEqual(repo.dotdiw("update", other, "-s", "in_progress")[0], 0)
        before = json.loads(repo.dotdiw("list", "--all", "--json")[1])

        code, out = repo.dotdiw("tracker", "migrate", "beads", "local")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 Moved 6 items from beads to local.", out)
        self.assertNotIn("mapped", out, "local keeps the ids")
        record = os.path.join(repo.workspace(), "migration-beads-to-local.json")
        self.assertTrue(os.path.exists(record))
        with open(record, encoding="utf-8") as fh:
            ids = json.load(fh)["ids"]
        self.assertEqual(ids, {i: i for i in ids})
        self.assertEqual(
            json.loads(repo.dotdiw("list", "--all", "--json")[1]), before, "the source is unchanged"
        )

        code, out = repo.dotdiw("tracker", "use", "local")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 This checkout's tracker is local.", out)
        self.assertIn("The work in beads stays there", out)
        self.assertEqual(repo.config("dotdiw.tracker"), "local")
        moved = {r["id"]: r for r in json.loads(repo.dotdiw("list", "--all", "--json")[1])}
        self.assertEqual(set(moved), {r["id"] for r in before})
        self.assertEqual((moved[bump]["status"], moved[bump]["reason"]), ("closed", "bumped"))
        self.assertEqual(
            (moved[other]["status"], moved[other]["priority"], moved[other]["needs"]),
            ("in_progress", 1, [work]),
        )
        self.assertEqual(moved[steps["Install cleanly from the tap"]]["needs"], [bump])
        self.assertEqual(moved[steps["Install cleanly from the tap"]]["parent"], root)
        # A root moves as a task until question.how-migrate-copies-a-root is settled.
        self.assertEqual(moved[root]["kind"], "task")
        self.assertEqual(
            repo.dotdiw("--version")[1].strip().split("\n")[1], "  tracker local 5.0.0"
        )

        code, out = repo.dotdiw("tracker", "migrate", "beads", "local")
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing to move", out)
        self.assertEqual(
            {r["id"] for r in json.loads(repo.dotdiw("list", "--all", "--json")[1])},
            {r["id"] for r in before},
            "a second run changes nothing",
        )

        # And back: the tracker underneath assigns its own ids, so they map.
        code, out = repo.dotdiw("tracker", "migrate", "local", "beads", "--tracker", "local")
        self.assertEqual(code, 0, out)
        self.assertIn("Moved 6 items from local to beads; 6 ids mapped.", out)
        self.assertIn("migration-local-to-beads.json", out)
        with open(
            os.path.join(repo.workspace(), "migration-local-to-beads.json"), encoding="utf-8"
        ) as fh:
            back = json.load(fh)["ids"]
        self.assertEqual(set(back), set(ids))
        # Through the pass-through, so these rows are the tracker's own JSON.
        rows = {
            r["id"]: r
            for r in json.loads(repo.dotdiw("list", "--all", "--json", "--tracker", "beads")[1])
        }
        self.assertEqual(len(rows), 12, "the first six and their copies")
        copy = rows[back[bump]]
        self.assertEqual((copy["status"], copy["close_reason"]), ("closed", "bumped"))
        self.assertEqual(
            [
                d["depends_on_id"]
                for d in rows[back[other]].get("dependencies") or []
                if d.get("type") == "blocks"
            ],
            [back[work]],
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_under_beads_an_issue_a_stopped_move_made_closes_once_it_is_finished(self):
        """Through the pass-through: a close of an issue the record of a
        stopped move into beads holds unsettled runs nothing, blocked by the
        move, and the issue stays open; ready, typed at the command line,
        leaves it out, and given options of the tracker's own that dotdiw
        cannot answer, runs nothing; settled in the record, the issue is
        ready and it closes."""
        repo = self.repo
        code, out = repo.dotdiw("init", "--prefix", "w", "--tracker", "beads")
        self.assertEqual(code, 0, out)
        made = group1("Created issue: (\\S+)", repo.dotdiw("create", "Publish the release")[1])
        other = group1("Created issue: (\\S+)", repo.dotdiw("create", "Count the plot")[1])
        record = os.path.join(repo.workspace(), "migration-local-to-beads.json")
        stopped = {"from": "local", "to": "beads", "ids": {"w-was": made}}
        with open(record, "w", encoding="utf-8") as fh:
            json.dump(stopped, fh)
        code, out = repo.dotdiw("close", made)
        self.assertEqual(code, 1, out)
        self.assertIn(
            "%s is blocked by the move from local to beads: the move made it and stopped" % made,
            out,
        )
        self.assertIn(made, [r["id"] for r in json.loads(repo.dotdiw("list", "--json")[1])])
        code, out = repo.dotdiw("ready")
        self.assertEqual(code, 0, out)
        self.assertIn(other, out)
        self.assertNotIn(made, out)
        code, out = repo.dotdiw("ready", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual([r["id"] for r in json.loads(out)], [other], out)
        code, out = repo.dotdiw("ready", "-n", "5")
        self.assertEqual(code, 1, out)
        m = load_module("dotdiw_ready_while_moving")
        # The record, as an earlier dotdiw's, names no checkout: where it is,
        # and how to let go of what it holds, are said.
        again = m.MOVE_RECORD_ASIDE % (record, "names none")
        self.assertIn(
            m.READY_UNFINISHED
            % ("ready -n 5", "local", "beads", "dotdiw", "dotdiw", "local", "beads", again),
            out,
        )
        with open(record, "w", encoding="utf-8") as fh:
            json.dump(dict(stopped, settled=["w-was"]), fh)
        code, out = repo.dotdiw("ready")
        self.assertEqual(code, 0, out)
        self.assertIn(made, out)
        code, out = repo.dotdiw("close", made)
        self.assertEqual(code, 0, out)
        self.assertNotIn(made, [r["id"] for r in json.loads(repo.dotdiw("list", "--json")[1])])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_under_beads_a_root_a_stopped_move_holds_stays_open_when_its_last_step_closes(self):
        """Through the pass-through: the record of a stopped move into beads
        holds a run's root unsettled and its steps settled. The close of the
        last step closes that step alone -- the root, which nothing but the
        move closes, stays open, whether bd closed it of its own accord or
        dotdiw would have after -- and settled in the record, it closes."""
        repo = self.repo
        code, out = repo.dotdiw("init", "--prefix", "w", "--tracker", "beads")
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("formula", "pour", "mol-release-through-tap")
        self.assertEqual(code, 0, out)
        rows = json.loads(repo.dotdiw("list", "--all", "--json")[1])
        (top,) = [r["id"] for r in rows if r.get("issue_type") == "molecule"]
        steps = [r["id"] for r in rows if r["id"].startswith(top + ".")]
        self.assertTrue(steps, rows)
        record = os.path.join(repo.workspace(), "migration-local-to-beads.json")
        made = dict({"w-top": top}, **{"w-step-%d" % n: step for n, step in enumerate(steps)})
        stopped: dict[str, Any] = {"from": "local", "to": "beads", "ids": made}
        stopped["settled"] = ["w-step-%d" % n for n in range(len(steps))]
        with open(record, "w", encoding="utf-8") as fh:
            json.dump(stopped, fh)

        def status(ident):
            rows = json.loads(repo.dotdiw("list", "--all", "--json")[1])
            return {r["id"]: r["status"] for r in rows}[ident]

        for _ in steps:
            ready = [r["id"] for r in json.loads(repo.dotdiw("ready", "--json")[1])]
            step = [r for r in ready if r in steps][0]
            code, out = repo.dotdiw("close", step)
            self.assertEqual(code, 0, out)
            self.assertEqual((status(step), status(top)), ("closed", "open"), out)
        code, out = repo.dotdiw("close", top)
        self.assertEqual(code, 1, out)
        self.assertIn("%s is blocked by the move from local to beads" % top, out)
        with open(record, "w", encoding="utf-8") as fh:
            json.dump(dict(stopped, settled=sorted(made)), fh)
        code, out = repo.dotdiw("close", top)
        self.assertEqual(code, 0, out)
        self.assertEqual(status(top), "closed")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_under_beads_what_a_stopped_move_holds_is_neither_listed_ready_nor_claimed(self):
        """Through the pass-through: the record of a stopped move into beads
        holds Build and Publish unsettled. bd's list --ready, which would
        list both as ready, is refused as bd's ready is while the move
        stands unfinished, and so is a close that would claim the next ready
        issue: neither is listed, nor claimed."""
        repo = self.repo
        code, out = repo.dotdiw("init", "--prefix", "w", "--tracker", "beads")
        self.assertEqual(code, 0, out)
        made = {
            title: group1("Created issue: (\\S+)", repo.dotdiw("create", title)[1])
            for title in ("Build", "Publish", "Other")
        }
        held = {made["Build"], made["Publish"]}
        record = os.path.join(repo.workspace(), "migration-local-to-beads.json")
        ids = {"w-build": made["Build"], "w-publish": made["Publish"]}
        with open(record, "w", encoding="utf-8") as fh:
            json.dump({"from": "local", "to": "beads", "ids": ids, "settled": []}, fh)
        for argv in (("list", "--ready", "--json"), ("close", made["Other"], "--claim-next")):
            code, out = repo.dotdiw(*argv)
            self.assertEqual(code, 1, out)
            self.assertIn("while the move from local to beads is unfinished", out)
            self.assertFalse([i for i in held if i in out], out)
        rows = {r["id"]: r for r in json.loads(repo.dotdiw("list", "--all", "--json")[1])}
        self.assertEqual(
            {(rows[i]["status"], rows[i].get("assignee")) for i in held}, {("open", None)}
        )


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class PrefixCase(unittest.TestCase):
    """A copy of the tool installed in a temporary prefix laid out as Homebrew
    lays one out, with a home directory and a repository of its own."""

    def setUp(self):
        self.top = tempfile.mkdtemp(prefix="dotdiw-prefix-")
        self.addCleanup(shutil.rmtree, self.top, True)
        self.home = os.path.join(self.top, "home")
        self.repo = os.path.join(self.top, "repo")
        self.prefix = os.path.join(self.top, "prefix")
        self.homed = os.path.join(self.home, ".dotdiw", "trackers")
        self.shared = os.path.join(self.prefix, "share", "dotdiw", "trackers")
        os.makedirs(self.repo)
        os.makedirs(self.home)
        for args in (["init", "-q", "."], ["config", "user.email", "t@example.invalid"]):
            subprocess.run(["git"] + args, cwd=self.repo, capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=self.repo, capture_output=True)
        self.tool = self.install(os.path.join(self.prefix, "bin", "dotdiw"))

    def install(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copy(DOTDIW, path)
        return path

    def module(self, directory, name, text):
        os.makedirs(directory, exist_ok=True)
        # Bytecode is matched by size and second: a same-sized edit could run the old file.
        shutil.rmtree(os.path.join(directory, "__pycache__"), ignore_errors=True)
        path = os.path.join(directory, name + ".py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def run_tool(self, *args, tool=None, cwd=None, env=None, flags=("-I",)):
        p = subprocess.run(
            [sys.executable, *flags, tool or self.tool] + list(args),
            cwd=cwd or self.repo,
            env=dict({"HOME": self.home, "PATH": "/usr/bin:/bin"}, **(env or {})),
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout + p.stderr

    def line_of(self, name, out):
        return [line for line in out.splitlines() if line.startswith("  %s " % name)]

    def left_in_the_home_directory(self):
        try:
            return os.listdir(os.path.join(self.home, ".dotdiw"))
        except OSError:
            return []


# A check by path and then ordinary work in one process, as the bindings allow.
IN_ONE_PROCESS = """
import json
import sys

sys.path.insert(0, %(here)r)
import promise_bindings as bound

dotdiw = bound.load_dotdiw()
root, path, first = %(root)r, %(path)r, %(first)r


def who():
    out = bound.DescribeTracker({"tracker": "acme"})
    module = sys.modules.get("dotdiw_tracker_acme")
    return {
        "version": (out.get("info") or {}).get("version"),
        "reason": out.get("reason"),
        "module": module.__file__ if module else None,
        "tried": "acme" in dotdiw.LOAD_TRIED,
        "failed": dotdiw.LOAD_FAILED.get("acme"),
    }


before = who() if first else None
checked = bound.CheckTracker({"root": root, "name": "acme", "path": path})
print(
    json.dumps(
        {
            "before": before,
            "summary": checked["summary"],
            "passed": checked.get("passed"),
            "after": who(),
            "bytecode": sys.dont_write_bytecode,
        }
    )
)
"""


class ACheckByPathLeavesTheProcessAsItWas(PrefixCase):
    """Through the bindings a process outlives a check. Whatever a file checked by
    path did to the registry would go on answering ordinary work."""

    def candidate(self, text=None):
        return self.module(
            os.path.join(self.repo, "sub"), "acme", text or ACME.replace("1.0.0", "9.9.9")
        )

    def in_one_process(self, path, first=True):
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                IN_ONE_PROCESS
                % {
                    "here": os.path.dirname(DOTDIW),
                    "root": self.repo,
                    "path": path,
                    "first": first,
                },
            ],
            cwd=self.repo,
            env={"HOME": self.home, "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        ran = json.loads(p.stdout.splitlines()[-1])
        self.assertFalse(ran["bytecode"], "writing bytecode comes back on")
        return ran

    def assert_the_installed_file_answers(self, who):
        self.assertEqual(who["version"], "1.0.0", who)
        self.assertEqual(who["module"], os.path.realpath(os.path.join(self.homed, "acme.py")), who)
        self.assertFalse(who["tried"], who)
        self.assertIsNone(who["failed"], who)

    def test_the_adapter_that_was_answering_answers_again(self):
        self.module(self.homed, "acme", ACME)
        ran = self.in_one_process(self.candidate())
        self.assert_the_installed_file_answers(ran["before"])
        self.assertTrue(ran["passed"], ran)
        self.assert_the_installed_file_answers(ran["after"])

    def test_an_adapter_not_loaded_yet_still_loads_from_its_own_file(self):
        self.module(self.homed, "acme", ACME)
        ran = self.in_one_process(self.candidate(), first=False)
        self.assertTrue(ran["passed"], ran)
        self.assert_the_installed_file_answers(ran["after"])

    def test_a_file_that_failed_the_scenario_is_gone_too(self):
        self.module(self.homed, "acme", ACME)
        start = "def impl_create_item(request):\n"
        ran = self.in_one_process(
            self.candidate(ACME.replace(start, start + '    raise RuntimeError("no")\n'))
        )
        self.assertFalse(ran["passed"], ran)
        self.assert_the_installed_file_answers(ran["after"])

    def test_a_file_that_did_not_load_takes_nothing_away(self):
        self.module(self.homed, "acme", ACME)
        ran = self.in_one_process(self.candidate("def broken(:\n"))
        self.assertIn("did not load", ran["summary"])
        self.assert_the_installed_file_answers(ran["after"])

    def test_a_file_that_did_not_load_counts_against_nothing(self):
        self.module(self.homed, "acme", ACME)
        ran = self.in_one_process(self.candidate("def broken(:\n"), first=False)
        self.assertIn("did not load", ran["summary"])
        self.assert_the_installed_file_answers(ran["after"])

    def test_with_nothing_installed_no_adapter_is_left_under_that_name(self):
        ran = self.in_one_process(self.candidate(), first=False)
        self.assertTrue(ran["passed"], ran)
        self.assertEqual(ran["after"]["reason"], "tracker-unknown", ran)
        self.assertIsNone(ran["after"]["module"], ran)

    def test_a_failure_already_recorded_is_still_said(self):
        self.module(self.homed, "acme", "def broken(:\n")
        ran = self.in_one_process(self.candidate())
        self.assertEqual(ran["before"]["reason"], "adapter-failed", ran)
        self.assertTrue(ran["passed"], ran)
        self.assertEqual(ran["after"], ran["before"])


# A check paused once its scratch store is open, and a write asked meanwhile
# through a bound name, from another thread, by a root relative to the
# checkout the write is meant for.
A_BOUND_WRITE_DURING_A_CHECK = """
import json
import os
import sys
import threading

sys.path.insert(0, %(here)r)
import promise_bindings as bound

dotdiw = bound.load_dotdiw()
os.chdir(%(repo)r)
paused, go, answered = threading.Event(), threading.Event(), threading.Event()
real = dotdiw.conformance_scenario


def scenario_held(answering, prefix):
    def asking(operation, **request):
        out = answering(operation, **request)
        if operation == "open-tracker" and not paused.is_set():
            paused.set()
            go.wait(60)
        return out

    return real(asking, prefix)


dotdiw.conformance_scenario = scenario_held
checked, made = {}, {}
checker = threading.Thread(
    target=lambda: checked.update(bound.CheckTracker({"root": %(repo)r, "name": "local"}))
)
checker.start()
paused.wait(60)


def write():
    made.update(bound.CreateItem({"root": ".", "title": "Meant for the checkout"}))
    answered.set()


writer = threading.Thread(target=write)
writer.start()
early = answered.wait(2)
go.set()
checker.join(60)
writer.join(60)
listed = bound.ListItems({"root": %(repo)r, "scope": "all"})
print(
    json.dumps(
        {
            "early": early,
            "made": made.get("status"),
            "checked": checked.get("summary"),
            "titles": [i["title"] for i in listed.get("items") or []],
        }
    )
)
"""


class ABoundWriteWaitsWhileACheckRuns(unittest.TestCase):
    """A check of a tracker runs alone in its process, in a scratch checkout
    it makes and removes, which is the working directory for its length. A
    write asked meanwhile through the tracker interface's bound name, by a
    root relative to the checkout it is meant for, waits until the check
    ends, and lands in that checkout, never in the check's. The local
    adapter answers, so nothing but Python and git runs."""

    def setUp(self):
        top = tempfile.mkdtemp(prefix="dotdiw-bound-")
        self.addCleanup(shutil.rmtree, top, True)
        self.home, self.repo = os.path.join(top, "home"), os.path.join(top, "repo")
        os.makedirs(self.home)
        os.makedirs(self.repo)
        self.env = {"HOME": self.home, "PATH": "/usr/bin:/bin"}
        for args in (
            ["init", "-q", "."],
            ["config", "user.email", "t@example.invalid"],
            ["config", "user.name", "T"],
        ):
            subprocess.run(["git"] + args, cwd=self.repo, capture_output=True, check=True)

    def test_a_bound_write_asked_during_a_check_lands_in_its_own_checkout(self):
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "init"],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                A_BOUND_WRITE_DURING_A_CHECK % {"here": os.path.dirname(DOTDIW), "repo": self.repo},
            ],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        ran = json.loads(p.stdout.splitlines()[-1])
        self.assertFalse(ran["early"], "the bound write ran while the check ran alone")
        self.assertEqual(ran["made"], "completed", ran)
        self.assertEqual(ran["checked"], "local passed 13 of 13.", ran)
        self.assertEqual(ran["titles"], ["Meant for the checkout"], ran)


class ThePlanFormula(PrefixCase):
    """What track-items-plan-file.formula.toml promises about a plan's order and its
    text. The walk is the layout its steps name, on each tracker at hand."""

    def steps(self):
        path = os.path.join(os.path.dirname(DOTDIW), "track-items-plan-file.formula.toml")
        with open(path, "rb") as fh:
            return {step["id"]: step["title"] for step in tomllib.load(fh)["steps"]}

    def made(self, title, *args, env=None):
        code, out = self.run_tool("create", title, *args, env=env)
        self.assertEqual(code, 0, out)
        return group1(r"Created issue: (\S+)", out)

    def refused(self, ident, env=None):
        code, out = self.run_tool("close", ident, env=env)
        self.assertNotEqual(code, 0, out)

    def closed(self, ident, env=None):
        code, out = self.run_tool("close", ident, env=env)
        self.assertEqual(code, 0, out)

    def ready(self, env=None):
        code, out = self.run_tool("ready", env=env)
        self.assertEqual(code, 0, out)
        return out

    def walk(self, tracker, env=None):
        code, out = self.run_tool("init", "--tracker", tracker, env=env)
        self.assertEqual(code, 0, out)
        root = self.made("The plan", env=env)
        first = self.made("Phase one", "--parent", root, env=env)
        second = self.made("Phase two", "--parent", root, env=env)
        code, out = self.run_tool("dep", "add", second, first, env=env)
        self.assertEqual(code, 0, out)
        sooner = self.made("Build the worker", "--parent", first, env=env)
        later = self.made("Ship the worker", "--parent", second, env=env)
        code, out = self.run_tool("dep", "add", later, first, env=env)
        self.assertEqual(code, 0, out)
        out = self.ready(env)
        self.assertIn(sooner, out)
        self.assertNotIn(later, out)
        self.refused(later, env)
        self.refused(first, env)  # a phase does not close over its open items
        self.closed(sooner, env)
        self.closed(first, env)
        self.assertIn(later, self.ready(env))
        self.closed(later, env)
        self.closed(second, env)
        self.closed(root, env)

    def test_the_layout_keeps_the_order_under_local(self):
        self.walk("local")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_the_layout_keeps_the_order_under_beads(self):
        self.walk("beads", {"PATH": "%s:/usr/bin:/bin" % os.path.dirname(shutil.which("bd") or "")})

    def test_a_child_does_not_take_on_its_parents_needs_under_local(self):
        """Why the formula writes the edge. Should this change, the formula can drop it."""
        code, out = self.run_tool("init", "--tracker", "local")
        self.assertEqual(code, 0, out)
        before = self.made("Phase one")
        parent = self.made("Phase two")
        code, out = self.run_tool("dep", "add", parent, before)
        self.assertEqual(code, 0, out)
        self.assertIn(self.made("Ship the worker", "--parent", parent), self.ready())

    def test_the_formula_writes_the_edge_and_verifies_it(self):
        steps = self.steps()
        self.assertIn("`dep add` each item of a later phase", steps["items"])
        self.assertIn("`dotdiw ready` lists no item of a later phase", steps["verify"])
        self.assertIn("`dotdiw close` on one is refused", steps["verify"])

    def test_the_plan_file_keeps_each_items_text(self):
        steps = self.steps()
        self.assertIn("keep the item's full text where it is", steps["point"])
        self.assertIn("every item's full text", steps["verify"])


class ThePlacesAModuleIsFound(PrefixCase):
    """A package cannot write to a home directory, so a module is also found in
    share/dotdiw/trackers beside the tool. A shipped name comes first, then the
    home directory, then share."""

    def test_a_module_beside_bin_is_found_and_answers(self):
        path = self.module(self.shared, "acme", ACME)
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("loaded, from %s" % path, self.line_of("acme", out)[0])
        code, out = self.run_tool("tracker", "check", "acme")
        self.assertEqual(code, 0, out)
        self.assertIn("✓ acme passed 13 of 13.", out)
        code, out = self.run_tool("init", "--tracker", "acme", "--prefix", "a")
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("create", "Work on acme")
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("list")
        self.assertEqual(code, 0, out)
        self.assertIn("Work on acme", out)

    def test_through_dotdiw_a_modules_root_closes_with_its_last_step(self):
        """A module may leave a poured root open when its last step closes, as
        acme does; through dotdiw the root closes after it, named after the
        step, as it does under every adapter."""
        self.module(self.homed, "acme", ACME)
        with open(os.path.join(self.repo, "staffing.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(TheClaimCommand.STAFFING)
        for args in (["add", "-A"], ["commit", "-qm", "a formula"]):
            subprocess.run(["git"] + args, cwd=self.repo, capture_output=True)
        self.assertEqual(self.run_tool("init", "--tracker", "acme", "--prefix", "a")[0], 0)
        env = {"HOME": self.home, "PATH": "/usr/bin:/bin"}
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                self.tool,
                "formula",
                "pour",
                "confirm-overnight-staffing",
                "--json",
            ],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        root, (step,) = json.loads(p.stdout)["rootId"], json.loads(p.stdout)["stepIds"]
        code, out = self.run_tool("close", step)
        self.assertEqual(code, 0, out)
        self.assertEqual(
            [line.split(" ")[2] for line in out.splitlines() if line.startswith("\u2713 Closed")],
            [step, root],
        )
        code, out = self.run_tool("show", root, "--json")
        self.assertEqual(json.loads(out)["status"], "closed", out)
        # A root the module cannot show is named, and the close fails.
        busy = ACME.replace(
            '    data = _load(request["root"])\n    item = data["items"].get(request["id"])\n'
            "    if item is None:\n"
            '        return _no("item-not-found")\n'
            '    kids = [i for i in data["items"].values() if i["parent"] == request["id"]]\n',
            '    if request["id"] == os.environ.get("ACME_BUSY"):\n'
            '        return _no("adapter-failed")\n'
            '    data = _load(request["root"])\n    item = data["items"].get(request["id"])\n'
            "    if item is None:\n"
            '        return _no("item-not-found")\n'
            '    kids = [i for i in data["items"].values() if i["parent"] == request["id"]]\n',
        )
        self.assertNotEqual(busy, ACME)
        self.module(self.homed, "acme", busy)
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                self.tool,
                "formula",
                "pour",
                "confirm-overnight-staffing",
                "--json",
            ],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
        )
        root, (step,) = json.loads(p.stdout)["rootId"], json.loads(p.stdout)["stepIds"]
        code, out = self.run_tool("close", step, env={"ACME_BUSY": root})
        self.assertEqual(code, 1, out)
        self.assertIn(
            "%s, which the close of %s may have left with nothing open, could not be read"
            % (root, step),
            out,
        )
        # A parent that no pour made is no root: its last child closes alone.
        code, out = self.run_tool("create", "A parent")
        parent = group1(r"Created issue: (\S+)", out)
        code, out = self.run_tool("create", "Its child", "--parent", parent)
        code, out = self.run_tool("close", group1(r"Created issue: (\S+)", out))
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("show", parent, "--json")
        self.assertEqual(json.loads(out)["status"], "open", out)

    def test_the_home_directory_comes_first(self):
        self.module(self.shared, "acme", ACME.replace('"1.0.0"', '"1.0.0-shared"'))
        path = self.module(self.homed, "acme", ACME.replace('"1.0.0"', '"1.0.0-home"'))
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        lines = self.line_of("acme", out)
        self.assertEqual(len(lines), 1, out)
        self.assertIn("1.0.0-home", lines[0])
        self.assertIn(path, lines[0])

    def test_a_shipped_name_comes_before_both(self):
        for directory in (self.homed, self.shared):
            self.module(directory, "local", 'raise RuntimeError("never run")\n')
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertRegex(self.line_of("local", out)[0], r"shipped")
        self.assertNotIn("did not load", out)

    def test_a_keg_reads_the_directory_above_cellar(self):
        keg = self.install(os.path.join(self.prefix, "Cellar", "dotdiw", "9.9", "bin", "dotdiw"))
        os.makedirs(os.path.join(self.prefix, "opt"))
        os.symlink(
            os.path.join("..", "Cellar", "dotdiw", "9.9"),
            os.path.join(self.prefix, "opt", "dotdiw"),
        )
        os.remove(self.tool)
        os.symlink(os.path.join("..", "Cellar", "dotdiw", "9.9", "bin", "dotdiw"), self.tool)
        path = self.module(self.shared, "acme", ACME)
        for tool in (keg, self.tool, os.path.join(self.prefix, "opt", "dotdiw", "bin", "dotdiw")):
            with self.subTest(tool=tool):
                code, out = self.run_tool("tracker", "list", tool=tool)
                self.assertEqual(code, 0, out)
                self.assertIn(path, self.line_of("acme", out)[0])

    def test_a_tool_outside_a_bin_directory_reads_only_the_home_directory(self):
        checkout = self.install(os.path.join(self.top, "checkout", "dotdiw"))
        self.module(os.path.join(self.top, "share", "dotdiw", "trackers"), "acme", ACME)
        code, out = self.run_tool("tracker", "list", tool=checkout)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.line_of("acme", out), [], out)

    def test_a_broken_module_does_not_fall_through_to_a_later_directory(self):
        self.module(self.homed, "acme", "def broken(:\n")
        self.module(self.shared, "acme", ACME)
        code, out = self.run_tool("tracker", "use", "acme")
        self.assertEqual(code, 1, out)
        self.assertIn("dotdiw: acme did not load from %s" % self.homed, out)
        self.assertNotIn("Traceback", out)
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("did not load", self.line_of("acme", out)[0])

    def test_a_store_that_raises_is_no_traceback(self):
        """Asking which adapter holds a store reaches every registered adapter,
        when a checkout has no choice written, so one module's mistake there must
        not stop another answering."""
        boom = ACME.replace(
            'return os.path.join(dotdiw_workspace(root), "acme.json")',
            'raise RuntimeError("the store has a bug")',
        )
        self.module(self.homed, "acme", boom)
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("(this checkout)", self.line_of("local", out)[0])

    def test_another_interface_is_one_line_from_the_command_line(self):
        self.module(
            self.shared,
            "acme",
            ACME.replace('"checkTarget": "scratch",', '"checkTarget": "scratch", "interface": 99,'),
        )
        code, out = self.run_tool("tracker", "use", "acme")
        self.assertEqual(code, 1, out)
        self.assertIn("written for tracker interface 99; this dotdiw supports interface 4", out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(len([s for s in out.splitlines() if s.strip()]), 1, out)
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("did not load", self.line_of("acme", out)[0])

    def test_a_file_is_checked_by_path_without_installing_it(self):
        path = self.module(os.path.join(self.repo, "sub"), "acme", ACME)
        code, out = self.run_tool("tracker", "check", "./sub/acme.py")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("  pass  operation."), 13, out)
        self.assertIn("\u2713 acme passed 13 of 13.", out)
        self.assertEqual(self.left_in_the_home_directory(), [], "nothing is installed")
        self.assertEqual(os.listdir(os.path.dirname(path)), ["acme.py"], "nothing beside it")

    def test_a_check_by_path_reads_the_file_and_not_its_bytecode(self):
        """Bytecode is matched by size and second, so a same-sized edit within one
        second still looks current. The file is what gets checked, and what is
        cached beside it stays as it was."""
        start = "def impl_create_item(request):\n"
        broken = '    raise RuntimeError("edited")\n'
        working = "    pass".ljust(len(broken) - 1) + "\n"
        path = self.module(self.repo, "acme", ACME.replace(start, start + working))
        cached = importlib.util.cache_from_source(path)
        py_compile.compile(
            path,
            cfile=cached,
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
        )
        with open(cached, "rb") as fh:
            held = fh.read()
        when = os.stat(path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(ACME.replace(start, start + broken))
        os.utime(path, ns=(when.st_atime_ns, when.st_mtime_ns))
        self.assertEqual(os.stat(path).st_size, when.st_size)
        code, out = self.run_tool("tracker", "check", "./acme.py")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL  operation.create-item", out)
        self.assertIn("edited", out)
        with open(cached, "rb") as fh:
            self.assertEqual(fh.read(), held)

    def test_what_a_checked_file_imports_leaves_no_bytecode_beside_it(self):
        """While the file loads, and while the scenario runs."""
        directory = os.path.join(self.repo, "sub")
        for name in ("helper_at_load", "helper_later"):
            self.module(directory, name, "VALUE = 1\n")
        start = "def impl_create_item(request):\n"
        self.module(
            directory,
            "acme",
            "import os\nimport sys\n\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "import helper_at_load\n\n" + ACME.replace(start, start + "    import helper_later\n"),
        )
        code, out = self.run_tool("tracker", "check", "./sub/acme.py")
        self.assertEqual(code, 0, out)
        self.assertEqual(
            sorted(os.listdir(directory)), ["acme.py", "helper_at_load.py", "helper_later.py"]
        )

    def test_a_word_ending_in_py_is_a_file_in_the_current_directory(self):
        self.module(self.repo, "acme", ACME)
        code, out = self.run_tool("tracker", "check", "acme.py")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 acme passed 13 of 13.", out)

    def test_a_file_is_checked_outside_any_repository(self):
        outside = os.path.join(self.top, "outside")
        self.module(outside, "acme", ACME)
        code, out = self.run_tool("tracker", "check", "./acme.py", cwd=outside)
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 acme passed 13 of 13.", out)

    def test_a_path_is_what_is_checked_when_the_name_is_also_installed(self):
        self.module(self.homed, "acme", "def broken(:\n")
        self.module(self.repo, "acme", ACME)
        code, out = self.run_tool("tracker", "check", "./acme.py")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 acme passed 13 of 13.", out)

    def test_a_file_whose_operations_all_raise_gets_a_line_each(self):
        raising = "OPERATIONS = %r\n" % sorted(
            "operation.%s" % n
            for n in (
                "open-tracker",
                "describe-tracker",
                "create-item",
                "add-need",
                "pour-steps",
                "close-item",
                "show-item",
                "list-items",
                "update-item",
                "ready-items",
                "record-values",
            )
        )
        raising += (
            "def _raises(request):\n"
            '    raise NotImplementedError("not yet")\n'
            'TRACKER = {"info": {"name": "acme", "version": "0", "interface": 4, "checkTarget": "scratch"},\n'
            '           "operations": {op: _raises for op in OPERATIONS}}\n'
        )
        self.module(self.repo, "acme", raising)
        code, out = self.run_tool("tracker", "check", "./acme.py")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.count("  FAIL  operation."), 13, out)
        self.assertIn("\u2717 acme failed at operation.open-tracker", out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.left_in_the_home_directory(), [])

    def test_a_file_that_cannot_be_checked_is_one_line(self):
        self.module(self.repo, "broken", "def broken(:\n")
        self.module(self.repo, "notatracker", "VALUE = 1\n")
        self.module(self.repo, "Bad_Name", ACME)
        self.module(self.repo, "local", ACME)
        for word, says in (
            ("./gone.py", "is not a file"),
            ("./broken.py", "broken did not load from "),
            ("./notatracker.py", "holds no TRACKER table"),
            ("./Bad_Name.py", "lowercase letters, digits and hyphens"),
            ("./local.py", "is the name of an adapter built into dotdiw"),
        ):
            with self.subTest(word=word):
                code, out = self.run_tool("tracker", "check", word)
                self.assertEqual(code, 1, out)
                self.assertIn(says, out)
                self.assertNotIn("Traceback", out)
                self.assertEqual(len([s for s in out.splitlines() if s.strip()]), 1, out)

    def test_a_name_outside_the_rule_stays_refused(self):
        self.module(self.shared, "acme", ACME)
        code, out = self.run_tool("tracker", "use", "../trackers/acme")
        self.assertEqual(code, 1, out)
        self.assertIn("is not a tracker here", out)

    def test_a_package_leaves_nothing_in_the_directory_packages_share(self):
        keg = os.path.join(self.prefix, "Cellar", "dotdiw-tracker-acme", "1", "share", "trackers")
        real = self.module(keg, "acme", ACME)
        os.makedirs(self.shared)
        os.symlink(real, os.path.join(self.shared, "acme.py"))
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertIn(os.path.join(self.shared, "acme.py"), self.line_of("acme", out)[0])
        self.assertEqual(os.listdir(self.shared), ["acme.py"])


class WhoATrackerActsAs(PrefixCase):
    """init names who a tracker acts as, once, and tracker use each time, where
    the tracker checked; a name anyone could give is not shown. A move says how
    many assignees it left."""

    DESCRIBE = "    return _ok(info=info, path=path if path and os.path.exists(path) else None)\n"

    def answering(self, actor):
        self.assertEqual(ACME.count(self.DESCRIBE), 1)
        return ACME.replace(
            self.DESCRIBE,
            "    return _ok(info=info, actor=%s, path=path if path and os.path.exists(path) else None)\n"
            % actor,
        )

    def test_a_checked_name_is_said_once_at_init(self):
        self.module(
            self.homed, "acme", self.answering('{"name": "Priya", "id": "p-1", "verified": True}')
        )
        code, out = self.run_tool("init", "--tracker", "acme", "--prefix", "a")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("  Acting as Priya.\n"), 1, out)
        code, out = self.run_tool("init", "--tracker", "acme", "--prefix", "a")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Acting as", out)

    def test_a_name_nobody_checked_is_not_said(self):
        self.module(self.homed, "acme", self.answering('{"name": "Priya", "verified": False}'))
        code, out = self.run_tool("init", "--tracker", "acme", "--prefix", "a")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Acting as", out)

    def test_an_adapter_with_nothing_to_say_is_not_asked_to(self):
        self.module(self.homed, "acme", ACME)
        code, out = self.run_tool("init", "--tracker", "acme", "--prefix", "a")
        self.assertEqual(code, 0, out)
        self.assertIn("Adopted. The tracker is acme", out)
        self.assertNotIn("Acting as", out)

    def test_an_actor_outside_its_type_does_not_stop_the_adoption(self):
        self.module(self.homed, "acme", self.answering('{"name": "Priya"}'))
        code, out = self.run_tool("init", "--tracker", "acme", "--prefix", "a")
        self.assertEqual(code, 0, out)
        self.assertIn("Adopted. The tracker is acme", out)
        self.assertNotIn("Acting as", out)

    def test_a_checked_name_is_said_each_time_a_tracker_is_chosen(self):
        self.module(
            self.homed, "acme", self.answering('{"name": "Priya", "id": "p-1", "verified": True}')
        )
        code, out = self.run_tool("init", "--prefix", "a")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Acting as", out)
        for _ in range(2):  # the first opens acme's store, the second finds it open
            code, out = self.run_tool("tracker", "use", "acme")
            self.assertEqual(code, 0, out)
            self.assertIn("tracker is acme.\n  Acting as Priya.\n", out)

    def made(self, *args):
        code, out = self.run_tool("create", *args, "-q")
        self.assertEqual(code, 0, out)
        return group1(r"Created issue: (\S+)", out)

    def test_a_move_says_how_many_assignees_it_left(self):
        self.module(self.homed, "acme", ACME)
        code, out = self.run_tool("init", "--prefix", "a")
        self.assertEqual(code, 0, out)
        for title in ("One", "Two"):
            code, out = self.run_tool("update", self.made(title), "-a", "someone")
            self.assertEqual(code, 0, out)
        self.made("Nobody's")
        code, out = self.run_tool("tracker", "migrate", "local", "acme")
        self.assertEqual(code, 0, out)
        self.assertIn("Moved 3 items", out)
        self.assertIn("  Assignees do not carry over: 2 items had one.\n", out)

    def test_a_move_with_one_assignee_says_one(self):
        self.module(self.homed, "acme", ACME)
        code, out = self.run_tool("init", "--prefix", "a")
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("update", self.made("One"), "-a", "me")
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("tracker", "migrate", "local", "acme")
        self.assertEqual(code, 0, out)
        self.assertIn("  Assignees do not carry over: 1 item had one.\n", out)

    def test_a_move_with_no_assignee_says_nothing_of_them(self):
        self.module(self.homed, "acme", ACME)
        code, out = self.run_tool("init", "--prefix", "a")
        self.assertEqual(code, 0, out)
        self.made("Nobody's")
        code, out = self.run_tool("tracker", "migrate", "local", "acme")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Assignees", out)


class AnIdTheTrackerGaveIsReadWhole(PrefixCase):
    """A tracker may read an id it holds nothing of as that of another item,
    as bd reads a deleted root's id as its only step's (ACME_LOOSE). A word
    typed is read as the tracker reads it. An id the tracker itself gave --
    a step's run, a need, an id it listed -- is whole: where the tracker
    shows an item of another id for it, dotdiw takes it as not found."""

    def holding(self, *items):
        """The loose module in use, its store holding the items given and no
        other; the store's path."""
        self.assertEqual(ACME_LOOSE.count('item = _read(data, request["id"])'), 4)
        self.assertIn('or {"needs": []}', ACME_LOOSE)
        self.assertIn('os.environ.get("ACME_GONE")', ACME_LOOSE)
        self.module(self.homed, "acme", ACME_LOOSE)
        code, out = self.run_tool("init", "--tracker", "acme", "--prefix", "a")
        self.assertEqual(code, 0, out)
        (path,) = glob.glob(os.path.join(self.home, ".dotdiw", "**", "acme.json"), recursive=True)
        blank = {
            "title": "An item",
            "kind": "task",
            "status": "open",
            "priority": 2,
            "parent": None,
            "reason": None,
            "needs": [],
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(
                {"prefix": "a", "count": 99, "items": {i["id"]: dict(blank, **i) for i in items}},
                fh,
            )
        return path

    def held(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)["items"]

    def test_a_step_whose_root_is_gone_reads_no_run(self):
        """The step names a root the tracker holds no more, and the tracker
        shows the step for the root's id: the run is not found, and none is
        read from the step in its root's place."""
        claim = {"statement": "Roster {{ roster-id }} is staffed.", "slots": ["roster-id"]}
        self.holding({"id": "a-1.1", "run": "a-1", "step": "staffing", "claim": claim})
        code, out = self.run_tool("show", "a-1", "--json")
        self.assertEqual(json.loads(out)["id"], "a-1.1", "a word typed, read as the tracker reads")
        p = subprocess.run(
            [sys.executable, "-I", self.tool, "claim", "a-1.1", "--json"],
            cwd=self.repo,
            env={"HOME": self.home, "PATH": "/usr/bin:/bin"},
            input="",
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(
            "The tracker holds no item a-1: asked for it, it shows a-1.1.", p.stdout + p.stderr
        )

    def test_a_close_closes_no_other_item_in_a_gone_roots_place(self):
        """The item closed names a root the tracker holds no more, and the
        tracker reads that root's id as another item's: that item is no root
        of the run, and stays open."""
        path = self.holding({"id": "a-2", "run": "a-1"}, {"id": "a-10"})
        code, out = self.run_tool("close", "a-2")
        self.assertEqual(code, 0, out)
        self.assertEqual(
            [line.split(" ")[2] for line in out.splitlines() if line.startswith("\u2713 Closed")],
            ["a-2"],
        )
        self.assertEqual(
            {i: o["status"] for i, o in self.held(path).items()},
            {"a-2": "closed", "a-10": "open"},
        )

    def test_a_need_is_not_refused_for_what_another_item_waits_on(self):
        """The item needs one the tracker holds no more, whose id the tracker
        reads as another item's. What that other item waits on is nothing the
        first waits on: a need the other way round is no deadlock, and is
        added."""
        path = self.holding(
            {"id": "a-2", "needs": ["a-1"]}, {"id": "a-10", "needs": ["a-3"]}, {"id": "a-3"}
        )
        code, out = self.run_tool("dep", "add", "a-3", "a-2")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.held(path)["a-3"]["needs"], ["a-2"])

    def test_a_move_copies_no_other_item_under_a_listed_id(self):
        """Another deletes a root after the move lists it, and the tracker,
        asked for it by id, shows its step: the move stops there, and writes
        no copy of the root from the step's record. It reads the source whole
        before it opens its target, so the target is left as it was, never
        opened."""
        self.holding(
            {"id": "a-1", "kind": "root"},
            {"id": "a-1.1", "parent": "a-1", "run": "a-1", "step": "staffing"},
        )
        code, out = self.run_tool("tracker", "migrate", "acme", "local", env={"ACME_GONE": "a-1"})
        self.assertEqual(code, 1, out)
        self.assertIn(
            "acme could not show a-1: The tracker holds no item a-1: asked for it, it shows a-1.1.",
            out,
        )
        code, out = self.run_tool("list", "--all", "--tracker", "local")
        self.assertIn("This checkout has no tracker; init adopts it.", out)


class TheFileATrackerStartsFrom(PrefixCase):
    """dotdiw tracker new writes one file: the eleven operations raising until
    they are filled, and the table that declares them. The check says which are
    left, and filled in it passes."""

    OPERATIONS = (
        "open_tracker",
        "describe_tracker",
        "create_item",
        "add_need",
        "pour_steps",
        "close_item",
        "show_item",
        "list_items",
        "update_item",
        "ready_items",
        "record_values",
    )

    def written(self, *where):
        with open(os.path.join(self.repo, *where), encoding="utf-8") as fh:
            return fh.read()

    def test_its_helper_keeps_the_means_in_the_description(self):
        """A tracker with a title and a description and nothing more keeps the
        means to prove a run with the helper the file holds, and reads back
        what it was given."""
        code, out = self.run_tool("tracker", "new", "acme")
        self.assertEqual(code, 0, out)
        written = load_module("acme_started", os.path.join(self.repo, "acme.py"))
        means = [
            "run:make check",
            "git+ssh://git@example.invalid/a/b.git#c.md",
            "https://example.invalid/r",
        ]
        for description in ("Two lines.\nOf it.", None):
            kept = written.keep_verify_using(description, means)
            self.assertEqual(written.read_verify_using(kept), (description, means))
        self.assertEqual(
            written.read_verify_using("Only a description."), ("Only a description.", [])
        )
        self.assertEqual(written.keep_verify_using("Unchanged.", []), "Unchanged.")

    def test_it_is_written_and_fails_one_line_per_operation(self):
        code, out = self.run_tool("tracker", "new", "acme")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 Wrote acme.py", out)
        self.assertIn("dotdiw tracker check ./acme.py", out)
        self.assertEqual(self.left_in_the_home_directory(), [], "only the file is written")
        self.assertEqual(os.listdir(self.repo).count("acme.py"), 1)
        text = self.written("acme.py")
        self.assertIn('"name": "acme"', text)
        self.assertIn('"interface": 4', text)
        self.assertNotIn("<NAME>", text)
        for internal in ("correlationId", "trackerRef", "terminal", "printed", "resultRefs"):
            self.assertNotIn(internal, text)
        code, out = self.run_tool("tracker", "check", "./acme.py")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.count("  FAIL  operation."), 13, out)
        self.assertNotIn("Traceback", out)

    def test_the_table_the_guide_shows_is_one_this_dotdiw_loads(self):
        """The table trackers/README.md gives an adapter's author in its step
        2, put in place of the one tracker new writes, is loaded: it names
        the interface this dotdiw speaks and its thirteen operations, so the
        check runs each of them, left raising, rather than refuse the file."""
        with open(os.path.join(HERE, "trackers", "README.md"), encoding="utf-8") as fh:
            guide = fh.read().split("**2. Fill the table.**", 1)[1]
        shown = re.search(r"\n    TRACKER = \{\n.*?\n    \}\n", guide, re.S)
        assert shown is not None, guide
        table = "\n".join(line[4:] for line in shown.group(0).strip("\n").split("\n"))
        code, out = self.run_tool("tracker", "new", "acme")
        self.assertEqual(code, 0, out)
        text = self.written("acme.py")
        with open(os.path.join(self.repo, "acme.py"), "w", encoding="utf-8") as fh:
            fh.write(text[: text.index("\nTRACKER = {")] + "\n" + table.replace("<name>", "acme"))
        code, out = self.run_tool("tracker", "check", "./acme.py")
        self.assertEqual((code, out.count("  FAIL  operation.")), (1, 13), out)

    def test_filled_in_it_passes(self):
        code, out = self.run_tool("tracker", "new", "acme")
        self.assertEqual(code, 0, out)
        text = self.written("acme.py")
        for name in self.OPERATIONS:
            raising = 'raise NotImplementedError("%s")' % name
            self.assertEqual(text.count(raising), 1, name)
            text = text.replace(raising, "return impl_%s(request)" % name)
        declaration = next(
            node
            for node in ast.parse(text).body
            if isinstance(node, ast.FunctionDef) and node.name == "open_tracker"
        )
        first = min([declaration.lineno] + [d.lineno for d in declaration.decorator_list]) - 1
        lines = text.splitlines(keepends=True)
        filled = "".join(lines[:first]) + ACME_BODIES + "".join(lines[first:])
        with open(os.path.join(self.repo, "acme.py"), "w", encoding="utf-8") as fh:
            fh.write(filled)
        code, out = self.run_tool("tracker", "check", "./acme.py")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 acme passed 13 of 13.", out)
        self.module(self.shared, "acme", filled)
        code, out = self.run_tool("tracker", "check", "acme")
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 acme passed 13 of 13.", out)

    def test_it_goes_where_it_is_told(self):
        os.makedirs(os.path.join(self.repo, "one"))
        os.makedirs(os.path.join(self.repo, "two"))
        for args, where in ((("--at", "one"), "one"), (("--at=two",), "two")):
            with self.subTest(args=args):
                code, out = self.run_tool("tracker", "new", "acme", *args)
                self.assertEqual(code, 0, out)
                self.assertIn("\u2713 Wrote %s" % os.path.join(where, "acme.py"), out)
                self.assertIn("dotdiw tracker check ./%s/acme.py" % where, out)
                self.assertTrue(os.path.isfile(os.path.join(self.repo, where, "acme.py")))

    def test_a_file_elsewhere_is_named_by_its_whole_path(self):
        elsewhere = os.path.join(self.top, "elsewhere")
        os.makedirs(elsewhere)
        code, out = self.run_tool("tracker", "new", "acme", "--at", elsewhere)
        self.assertEqual(code, 0, out)
        self.assertIn("\u2713 Wrote %s" % os.path.join(elsewhere, "acme.py"), out)
        self.assertIn("dotdiw tracker check %s says" % os.path.join(elsewhere, "acme.py"), out)
        self.assertNotIn("..", out)

    def test_at_with_nothing_after_it_is_refused(self):
        for args in (("foo", "--at"), ("foo", "--at=")):
            with self.subTest(args=args):
                code, out = self.run_tool("tracker", "new", *args)
                self.assertEqual(code, 2, out)
                self.assertIn("tracker list | use", out)
                self.assertEqual(os.listdir(self.repo), [".git"])

    def test_it_needs_no_repository(self):
        outside = os.path.join(self.top, "outside")
        os.makedirs(outside)
        code, out = self.run_tool("tracker", "new", "acme", cwd=outside)
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.isfile(os.path.join(outside, "acme.py")))

    def test_what_it_refuses_is_one_line_and_writes_nothing(self):
        with open(os.path.join(self.repo, "taken.py"), "w", encoding="utf-8") as fh:
            fh.write("# already here\n")
        for args, says in (
            (("taken",), "already exists"),
            (("Bad_Name",), "lowercase letters, digits and hyphens"),
            (("../acme",), "lowercase letters, digits and hyphens"),
            (("local",), "is the name of an adapter built into dotdiw"),
            (("beads",), "is the name of an adapter built into dotdiw"),
            (("acme", "--at", "nowhere"), "nowhere"),
        ):
            with self.subTest(args=args):
                before = sorted(os.listdir(self.repo))
                code, out = self.run_tool("tracker", "new", *args)
                self.assertEqual(code, 1, out)
                self.assertIn(says, out)
                self.assertNotIn("Traceback", out)
                self.assertEqual(len([s for s in out.splitlines() if s.strip()]), 1, out)
                self.assertEqual(sorted(os.listdir(self.repo)), before)
        self.assertEqual(self.written("taken.py"), "# already here\n")
        code, out = self.run_tool("tracker", "new")
        self.assertEqual(code, 2, out)
        self.assertIn("new <name>", out)


class WithoutTheBeadsBinary(unittest.TestCase):
    """Beads is optional. With no binary a new adoption and a day's work pass
    under the store dotdiw brings, and a checkout that chose beads is told the
    one command, in one line, whatever it asked for."""

    SAID = "dotdiw: beads is not installed. Run: brew install beads"

    def setUp(self):
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)
        self.env = dict(self.repo.env, PATH="/usr/bin:/bin")

    def on_beads_with_the_binary_gone(self):
        code, out = self.repo.dotdiw("init", "--tracker", "beads", "--prefix", "b")
        self.assertEqual(code, 0, out)
        code, out = self.repo.dotdiw("create", "Before it went away")
        self.assertEqual(code, 0, out)
        return group1(r"Created issue: (\S+)", out)

    def test_a_day_of_work_needs_no_binary(self):
        code, out = self.repo.dotdiw("init", "--prefix", "w", env=self.env)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.repo.config("dotdiw.tracker"), "local")
        code, out = self.repo.dotdiw("create", "A piece of work", env=self.env)
        self.assertEqual(code, 0, out)
        ident = group1(r"Created issue: (\S+)", out)
        for args in (("list",), ("ready",), ("show", ident), ("close", ident)):
            code, out = self.repo.dotdiw(*args, env=self.env)
            self.assertEqual(code, 0, out)
        code, out = self.repo.dotdiw("tracker", "list", env=self.env)
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^  beads\s+not installed\s+shipped$")
        code, out = self.repo.dotdiw("--version", env=self.env)
        self.assertEqual(code, 0, out)
        self.assertIn("tracker local", out)
        self.assertNotIn("not installed", out)

    def test_choosing_beads_with_no_binary_writes_nothing(self):
        for args in (("init", "--tracker", "beads", "--prefix", "b"), ("tracker", "use", "beads")):
            with self.subTest(args=args):
                code, out = self.repo.dotdiw(*args, env=self.env)
                self.assertNotEqual(code, 0, out)
                self.assertEqual(out.strip(), self.SAID)
                self.assertEqual(self.repo.config("dotdiw.tracker"), "")
                self.assertEqual(os.listdir(self.repo.path), [".git"], "nothing in the tree")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_a_checkout_on_beads_is_told_the_one_command(self):
        ident = self.on_beads_with_the_binary_gone()
        for args in (
            ("create", "After it went away"),
            ("list",),
            ("ready",),
            ("show", ident),
            ("close", ident),
            ("update", ident, "--title", "New"),
            ("dep", "add", ident, ident),
            ("mol", "pour", "mol-anything"),
            ("formula", "pour", "mol-anything"),
            ("update", ident, "-a", "me"),
            ("frobnicate",),
            ("tracker", "check", "beads"),
        ):
            with self.subTest(args=args):
                code, out = self.repo.dotdiw(*args, env=self.env)
                self.assertNotEqual(code, 0, out)
                self.assertEqual(out.strip(), self.SAID)
        code, out = self.repo.dotdiw("tracker", "list", env=self.env)
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^  beads\s+not installed\s+shipped\s+\(this checkout\)$")
        code, out = self.repo.dotdiw("--version", env=self.env)
        self.assertEqual(code, 0, out)

    def test_a_command_dotdiw_cannot_check_is_refused_with_or_without_the_binary(self):
        """A command dotdiw would refuse with the tracker on the machine is
        refused without it too, before anything asks for the binary."""
        self.on_beads_with_the_binary_gone()
        for args in (("sql", "SELECT 1"), ("batch",), ("delete", "x")):
            with self.subTest(args=args):
                code, out = self.repo.dotdiw(*args, env=self.env)
                self.assertEqual(code, 1, out)
                self.assertIn("dotdiw does not run %s" % args[0], out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_steps_from_work_on_a_tracker_that_is_gone_says_so(self):
        ident = self.on_beads_with_the_binary_gone()
        code, out = self.repo.dotdiw("formula", "new", "Repeat it", "--from", ident, env=self.env)
        self.assertEqual(code, 127, out)
        self.assertEqual(out.strip(), self.SAID)
        self.assertNotIn("repeat-it.formula.toml", os.listdir(self.repo.path))

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_the_work_is_there_when_the_binary_comes_back(self):
        self.on_beads_with_the_binary_gone()
        code, out = self.repo.dotdiw("list", env=self.env)
        self.assertNotEqual(code, 0, out)
        code, out = self.repo.dotdiw("list")
        self.assertEqual(code, 0, out)
        self.assertIn("Before it went away", out)


class TheScenarioOnAnAdapterThatFails(PrefixCase):
    """An operation that could not be tried says why, in words."""

    def test_a_later_operation_says_an_earlier_one_did_not_pass(self):
        code, out = self.run_tool("tracker", "new", "acme")
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("tracker", "check", "./acme.py")
        self.assertEqual(code, 1, out)
        self.assertNotIn("KeyError", out)
        self.assertIn("create-item", [s for s in out.splitlines() if "add-need" in s][0])


class TheCommandsPrinted(PrefixCase):
    """A printed command is there to be run, whatever a directory is called."""

    def test_the_check_after_tracker_new_runs_as_printed(self):
        for at in ("new adapters", "it's $HOME; (a)", os.path.join(self.top, "out side")):
            with self.subTest(at=at):
                directory = os.path.join(self.repo, at)
                os.makedirs(directory)
                code, out = self.run_tool("tracker", "new", "acme", "--at", at)
                self.assertEqual(code, 0, out)
                line = next(line for line in out.splitlines() if "tracker check" in line)
                words = shlex.split(line.split(" says which")[0])
                self.assertEqual(words[:3], ["dotdiw", "tracker", "check"], line)
                self.assertEqual(len(words), 4, line)
                self.assertTrue(
                    os.path.samefile(
                        os.path.join(self.repo, words[3]), os.path.join(directory, "acme.py")
                    ),
                    line,
                )
                code, out = self.run_tool(*words[1:])
                self.assertEqual(code, 1, out)  # 2 would be the usage error
                self.assertIn("FAIL  operation.", out)

    def test_the_git_add_after_formula_new_runs_as_printed(self):
        for at in ("my procedures", "it's $HOME; (a)"):
            with self.subTest(at=at):
                os.makedirs(os.path.join(self.repo, at))
                code, out = self.run_tool("formula", "new", "Cut a release", "--at", at)
                self.assertEqual(code, 0, out)
                line = next(line for line in out.splitlines() if "git add" in line)
                words = shlex.split(line.split("Then:")[1])
                self.assertEqual(words[:2], ["git", "add"], line)
                self.assertEqual(words[3], "&&", line)
                added = subprocess.run(words[:3], cwd=self.repo, capture_output=True, text=True)
                self.assertEqual(added.returncode, 0, added.stderr)


class WhatAModuleGetsWrong(PrefixCase):
    """A module is someone else's code. Whatever it gets wrong is said in one
    line, the command's exit says so, and the worker's checkout stays as it was."""

    ELSEWHERE = (
        (
            'return os.path.join(dotdiw_workspace(root), "acme.json")',
            'return os.path.join(os.path.expanduser("~"), "acme-elsewhere.json")',
        ),
        ('    "store": acme_store,\n', ""),
    )

    def acme(self, *changes, directory=None, name="acme"):
        text = ACME
        for old, new in changes:
            self.assertIn(old, text)
            text = text.replace(old, new)
        return self.module(directory or self.homed, name, text)

    def key(self, name="dotdiw.workspace"):
        return subprocess.run(
            ["git", "config", "--local", "--get", name],
            cwd=self.repo,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def in_the_tree(self):
        return sorted(os.listdir(self.repo))

    def test_the_check_leaves_the_checkout_alone_when_git_dir_is_set(self):
        """A hook runs with GIT_DIR exported, and the scratch repository is
        still the scratch one."""
        code, out = self.run_tool("init", "--tracker", "local")
        self.assertEqual(code, 0, out)
        key = self.key()
        code, out = self.run_tool("create", "Work that must stay found")
        self.assertEqual(code, 0, out)
        path = self.acme(directory=self.top)
        git_dir = os.path.join(self.repo, ".git")
        for args in (("tracker", "check", path), ("tracker", "check", "local")):
            with self.subTest(args=args):
                code, out = self.run_tool(*args, env={"GIT_DIR": git_dir})
                self.assertEqual(code, 0, out)
                self.assertIn("passed 13 of 13", out)
                self.assertEqual(self.key(), key)
                self.assertEqual(self.key("dotdiw.tracker"), "local")
        code, out = self.run_tool("list")
        self.assertEqual(code, 0, out)
        self.assertIn("Work that must stay found", out)

    def test_a_module_that_exits_on_load_is_refused(self):
        path = self.module(self.homed, "quitter", "import sys\nsys.exit(0)\n")
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 1, out)
        self.assertIn("quitter did not load from", out)
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("did not load", self.line_of("quitter", out)[0])
        self.assertTrue(self.line_of("local", out), out)

    def test_an_operation_that_exits_fails_the_check(self):
        path = self.acme(
            (
                "def impl_create_item(request):\n",
                "def impl_create_item(request):\n    raise SystemExit(0)\n",
            ),
            directory=self.top,
        )
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL  operation.create-item: .*SystemExit")
        self.assertEqual(len(re.findall(r"(?m)^  (?:pass|FAIL)  ", out)), 13, out)

    def test_a_chosen_module_that_exits_does_not_silence_a_command(self):
        self.acme()
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        self.module(self.homed, "acme", "import sys\nsys.exit(0)\n")
        for args in (("create", "Named"), ("list",), ("tracker", "new", "other", "--at", self.top)):
            with self.subTest(args=args):
                code, out = self.run_tool(*args)
                if args[0] != "tracker":
                    self.assertEqual(code, 1, out)
                    self.assertIn("acme did not load from", out)
                else:
                    self.assertEqual(code, 0, out)

    def test_a_metrics_extra_that_exits_does_not_stop_the_work(self):
        self.acme(
            ('"extras": {},', '"extras": {"metrics-off": quit_now},'),
            ("TRACKER = {", "def quit_now(request):\n    raise SystemExit(0)\n\n\nTRACKER = {"),
        )
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        code, out = self.run_tool("create", "Named")
        self.assertEqual(code, 0, out)
        self.assertIn("Created issue", out)

    def test_init_says_why_the_store_did_not_open_and_stops(self):
        stop = (
            "def impl_open_tracker(request):\n",
            "def impl_open_tracker(request):\n    return %s\n",
        )
        for answer, said in (
            ('_no("store-unwritable")', "store-unwritable"),
            (
                '{"status": "failed", "summary": "the site is down", "exitCode": 1}',
                "the site is down",
            ),
        ):
            with self.subTest(said=said):
                self.acme((stop[0], stop[1] % answer))
                code, out = self.run_tool("init", "--tracker", "acme")
                self.assertEqual(code, 1, out)
                self.assertIn(said, out)
                self.assertNotIn("\u2713", out)
                self.assertEqual(self.in_the_tree(), [".git"])
                self.assertEqual(self.key("dotdiw.tracker"), "")
                code, out = self.run_tool("tracker", "use", "acme")
                self.assertEqual(code, 1, out)
                self.assertIn(said, out)

    def test_init_stops_at_a_name_nothing_answers_to(self):
        code, out = self.run_tool("init", "--tracker", "typo")
        self.assertEqual(code, 1, out)
        self.assertIn("typo is not a tracker here", out)
        self.assertNotIn("\u2713", out)
        self.assertEqual(self.in_the_tree(), [".git"])

    def test_an_exit_code_left_out_is_read_from_the_status(self):
        ok = 'return dict({"status": "completed", "summary": "ok", "exitCode": 0}, **kw)'
        no = 'return {"status": "failed", "summary": reason, "reason": reason, "exitCode": 1}'
        for extra in ("", ', "exitCode": None'):
            with self.subTest(extra=extra):
                path = self.acme(
                    (ok, 'return dict({"status": "completed", "summary": "ok"%s}, **kw)' % extra),
                    (
                        no,
                        'return {"status": "failed", "summary": reason, "reason": reason%s}'
                        % extra,
                    ),
                )
                code, out = self.run_tool("tracker", "check", path)
                self.assertEqual(code, 0, out)
                self.assertIn("acme passed 13 of 13", out)
                code, out = self.run_tool("init", "--tracker", "acme")
                self.assertEqual(code, 0, out)
                code, out = self.run_tool("create", "Named")
                self.assertEqual(code, 0, out)
                self.assertIn("Created issue", out)
                code, out = self.run_tool("create", "Orphan", "--parent", "nowhere")
                self.assertEqual(code, 1, out)
                self.assertNotIn("Traceback", out)

    def test_an_exit_code_against_the_status_is_refused(self):
        said = "a failed answer cannot exit 0"
        path = self.acme(
            (
                'return {"status": "failed", "summary": reason, "reason": reason, "exitCode": 1}',
                'return {"status": "failed", "summary": reason, "reason": reason, "exitCode": 0}',
            )
        )
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 1, out)
        self.assertIn(said, out)
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        code, out = self.run_tool("create", "Orphan", "--parent", "nowhere")
        self.assertEqual(code, 1, out)
        self.assertIn(said, out)
        self.acme(
            (
                'return dict({"status": "completed", "summary": "ok", "exitCode": 0}, **kw)',
                'return dict({"status": "completed", "summary": "ok", "exitCode": 3}, **kw)',
            )
        )
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 1, out)
        self.assertIn("a completed answer cannot exit 3", out)

    def test_a_forward_extra_is_held_to_the_same_rule(self):
        for answer, code_wanted in (
            ('{"status": "completed", "summary": "did"}', 0),
            ('{"status": "failed", "summary": "no", "exitCode": None}', 1),
            ('{"status": "failed", "summary": "no", "exitCode": 0}', 1),
            ('{"status": "failed", "summary": "no", "exitCode": "2"}', 1),
        ):
            with self.subTest(answer=answer):
                self.acme(
                    ('"extras": {},', '"extras": {"forward": forward},'),
                    (
                        "TRACKER = {",
                        "def forward(request):\n    return %s\n\n\nTRACKER = {" % answer,
                    ),
                )
                self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
                code, out = self.run_tool("frobnicate")
                self.assertEqual(code, code_wanted, out)
                self.assertNotIn("Traceback", out)

    def test_a_module_that_keeps_nothing_under_the_workspace_is_adopted(self):
        self.acme(*self.ELSEWHERE)
        code, out = self.run_tool("init", "--tracker", "acme")
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("create", "Named")
        self.assertEqual(code, 0, out)
        self.assertIn("Created issue", out)
        code, out = self.run_tool("list")
        self.assertEqual(code, 0, out)
        self.assertIn("Named", out)
        self.module(self.homed, "acme", "def broken(:\n")
        code, out = self.run_tool("list")
        self.assertEqual(code, 1, out)
        self.assertIn("acme did not load from", out)

    def test_a_shipped_tracker_with_no_store_is_still_not_adopted(self):
        code, out = self.run_tool("init", "--tracker", "local")
        self.assertEqual(code, 0, out)
        shutil.rmtree(os.path.join(self.home, ".dotdiw", self.key()))
        code, out = self.run_tool("list")
        self.assertEqual(code, 1, out)
        self.assertIn("not adopted", out)

    def test_use_says_when_the_choice_could_not_be_written(self):
        self.acme()
        self.assertEqual(self.run_tool("init", "--tracker", "local")[0], 0)
        lock = os.path.join(self.repo, ".git", "config.lock")
        with open(lock, "w", encoding="utf-8"):
            pass
        code, out = self.run_tool("tracker", "use", "acme")
        os.unlink(lock)
        self.assertEqual(code, 1, out)
        self.assertEqual(
            out.strip(), "dotdiw: could not write dotdiw.tracker into this repository's git config."
        )
        self.assertEqual(self.key("dotdiw.tracker"), "local")

    def test_a_store_that_answers_no_path_is_no_traceback(self):
        self.acme(
            ('    "store": acme_store,\n', '    "store": odd_store,\n'),
            (
                "TRACKER = {",
                'def odd_store(root):\n    return ["not", "a", "path"]\n\n\nTRACKER = {',
            ),
        )
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertTrue(self.line_of("acme", out), out)

    def test_a_module_cannot_say_it_shipped(self):
        """The loader says where a module came from, whatever the module says:
        its mistakes stay its own, and the list prints where it really is."""
        path = self.acme(
            (
                '"info": {"name": "acme", "version": "1.0.0", "interface": 4, "checkTarget": "scratch", "extras": []},',
                '"info": {"name": "acme", "version": "1.0.0", "interface": 4, "checkTarget": "scratch", "extras": [],'
                ' "origin": "shipped", "source": "/nowhere"},',
            ),
            (
                'info = {"name": "acme", "version": "1.0.0", "origin": "loaded"}',
                'info = {"name": "acme", "version": "1.0.0", "origin": "shipped", "source": "/nowhere"}',
            ),
            (
                "def impl_create_item(request):\n",
                'def impl_create_item(request):\n    raise RuntimeError("a bug")\n',
            ),
        )
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        code, out = self.run_tool("create", "Named")
        self.assertEqual(code, 1, out)
        self.assertIn("acme failed inside create-item: RuntimeError: a bug", out)
        self.assertNotIn("Traceback", out)
        code, out = self.run_tool("tracker", "list")
        self.assertEqual(code, 0, out)
        self.assertRegex(self.line_of("acme", out)[0], r"loaded, from %s" % re.escape(path))

    def test_a_failed_create_says_why(self):
        self.assertEqual(self.run_tool("init")[0], 0)
        code, out = self.run_tool("create", "Orphan", "--parent", "nowhere")
        self.assertEqual(code, 1, out)
        self.assertIn("nowhere", out)

    def test_a_module_may_use_the_whole_standard_library(self):
        """A dataclass looks its module up by name while the module loads."""
        path = self.module(
            self.top,
            "acme",
            "from __future__ import annotations\n"
            "from dataclasses import dataclass\n\n\n"
            "@dataclass\nclass Held:\n    count: int = 0\n\n\n" + ACME,
        )
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 0, out)
        self.assertIn("acme passed 13 of 13", out)

    def test_the_check_with_nowhere_to_work_is_one_line(self):
        path = self.acme(directory=self.top)
        with open(os.path.join(self.home, ".dotdiw"), "w", encoding="utf-8"):
            pass
        scratch = os.path.join(self.top, "tmp")
        os.makedirs(scratch)
        code, out = self.run_tool("tracker", "check", path, env={"TMPDIR": scratch})
        self.assertEqual(code, 1, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertEqual(os.listdir(scratch), [])

    def test_the_check_is_not_fooled_under_optimisation(self):
        path = self.acme(
            (
                "def impl_ready_items(request):\n",
                "def impl_ready_items(request):\n    return _ok(items=[])\n",
            ),
            directory=self.top,
        )
        code, out = self.run_tool("tracker", "check", path, flags=("-I", "-O"))
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL  operation.ready-items", out)

    def test_a_file_that_is_no_adapter_runs_once_in_a_command(self):
        ran = os.path.join(self.top, "ran")
        run_it = "with open(%r, 'a') as fh:\n    fh.write('x')\n" % ran
        for name, tail in (("raises", "raise RuntimeError('no')\n"), ("tableless", "")):
            for args in (("tracker", "list"), ("list",), ("--version",)):
                with self.subTest(name=name, args=args):
                    if os.path.exists(ran):
                        os.unlink(ran)
                    self.module(self.homed, name, run_it + tail)
                    self.run_tool(*args, env={"DOTDIW_TRACKER": name})
                    with open(ran, encoding="utf-8") as fh:
                        self.assertEqual(fh.read(), "x")
            os.unlink(os.path.join(self.homed, name + ".py"))

    def test_glob_characters_in_the_home_hide_nothing(self):
        home = os.path.join(self.top, "ho[me]")
        self.acme(directory=os.path.join(home, ".dotdiw", "trackers"))
        code, out = self.run_tool("tracker", "list", env={"HOME": home})
        self.assertEqual(code, 0, out)
        self.assertTrue(self.line_of("acme", out), out)

    def test_a_number_that_is_not_a_number_says_so(self):
        path = self.acme(
            (
                '"info": {"name": "acme", "version": "1.0.0", "interface": 4, "checkTarget": "scratch", "extras": []},',
                '"info": {"name": "acme", "version": "1.0.0", "interface": 4, "checkTarget": "scratch", "extras": [],'
                ' "interface": "1"},',
            ),
            directory=self.top,
        )
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 1, out)
        self.assertIn("written for tracker interface '1'; this dotdiw supports interface 4", out)
        self.assertNotIn("DoorError", out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_an_old_tree_does_not_move_a_checkout_off_its_module(self):
        self.acme(*self.ELSEWHERE)
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        os.makedirs(os.path.join(self.repo, ".beads"))
        code, out = self.run_tool("create", "Named", env={"PATH": os.environ["PATH"]})
        self.assertEqual(code, 0, out)
        self.assertEqual(self.key("dotdiw.tracker"), "acme")
        self.assertNotIn("earlier version", out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_the_check_of_beads_leaves_the_checkout_as_it_was(self):
        self.assertEqual(self.run_tool("init", "--tracker", "local")[0], 0)

        def what_git_holds():
            held = []
            for rel in ("config", os.path.join("info", "exclude")):
                with open(os.path.join(self.repo, ".git", rel), encoding="utf-8") as fh:
                    held.append(fh.read())
            return held

        before = what_git_holds()
        for env in ({}, {"GIT_DIR": os.path.join(self.repo, ".git")}):
            with self.subTest(env=env):
                code, out = self.run_tool(
                    "tracker", "check", "beads", env=dict(env, PATH=os.environ["PATH"])
                )
                self.assertEqual(code, 0, out)
                self.assertEqual(what_git_holds(), before)

    def test_a_failed_create_says_what_the_adapter_said(self):
        self.acme(
            (
                "def impl_create_item(request):\n",
                "def impl_create_item(request):\n"
                '    return {"status": "failed", "summary": "quota exceeded", "exitCode": 1}\n',
            )
        )
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        code, out = self.run_tool("create", "Named")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.strip(), "dotdiw: quota exceeded")

    def test_a_forward_extra_that_prints_nothing_is_shown(self):
        for answer, code_wanted, said in (
            (
                '{"status": "failed", "summary": "the forward failed", "exitCode": 4}',
                4,
                "the forward failed",
            ),
            ('{"status": "completed", "summary": "ok", "output": "its answer"}', 0, "its answer"),
        ):
            with self.subTest(said=said):
                self.acme(
                    ('"extras": {},', '"extras": {"forward": forward},'),
                    (
                        "TRACKER = {",
                        "def forward(request):\n    return %s\n\n\nTRACKER = {" % answer,
                    ),
                )
                self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
                code, out = self.run_tool("frobnicate")
                self.assertEqual(code, code_wanted, out)
                self.assertIn(said, out)

    def test_a_failure_of_use_is_said_once(self):
        self.acme(
            (
                "def impl_open_tracker(request):\n",
                'def impl_open_tracker(request):\n    raise RuntimeError("no")\n',
            )
        )
        code, out = self.run_tool("tracker", "use", "acme")
        self.assertEqual(code, 1, out)
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertIn("acme failed inside open-tracker", out)

    def test_the_conventions_are_checked_under_a_module_that_keeps_nothing(self):
        self.acme(*self.ELSEWHERE)
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        for rel in ("CLAUDE.md", "AGENTS.md"):
            os.unlink(os.path.join(self.repo, rel))
        code, out = self.run_tool("check")
        self.assertEqual(code, 1, out)
        self.assertIn("CLAUDE.md", out)

    def test_steps_from_work_are_refused_when_the_tracker_cannot_answer(self):
        code, out = self.run_tool("--tracker", "typo", "formula", "new", "Repeat it", "--from", "x")
        self.assertEqual(code, 1, out)
        self.assertIn("typo is not a tracker here", out)
        self.assertEqual(os.listdir(self.repo), [".git"])

    def test_a_name_only_asked_for_does_not_adopt_a_checkout(self):
        self.acme()
        self.run_tool("init", "--tracker", "typo")
        self.assertNotEqual(self.key(), "")
        code, out = self.run_tool("--tracker", "acme", "list")
        self.assertEqual(code, 1, out)
        self.assertIn("not adopted", out)

    def test_an_exit_code_git_would_read_as_zero_is_refused(self):
        path = self.acme(
            (
                'return {"status": "failed", "summary": reason, "reason": reason, "exitCode": 1}',
                'return {"status": "failed", "summary": reason, "reason": reason, "exitCode": 256}',
            ),
            directory=self.top,
        )
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 1, out)
        self.assertIn("a failed answer cannot exit 256", out)

    def test_a_second_init_keeps_the_prefix_under_local(self):
        self.assertEqual(self.run_tool("init", "--tracker", "local", "--prefix", "aaa")[0], 0)
        self.assertEqual(self.run_tool("init", "--prefix", "bbb")[0], 0)
        code, out = self.run_tool("create", "Named")
        self.assertEqual(code, 0, out)
        self.assertIn("Created issue: aaa-", out)

    def test_a_pour_hands_the_tracker_the_formula_and_no_file(self):
        """The tracker is handed the steps, the description and the means to
        prove that the pour read, and no path; nothing is written under the
        workspace for it."""
        self.acme(
            (
                "def impl_pour_steps(request):\n",
                "def impl_pour_steps(request):\n"
                "    with open(os.path.join(request['root'], '.asked.json'), 'w') as fh:\n"
                "        json.dump(sorted(k for k, v in request.items() if v is not None), fh)\n",
            )
        )
        self.assertEqual(self.run_tool("init", "--tracker", "acme")[0], 0)
        with open(os.path.join(self.repo, "ship.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(PROVED)
        code, out = self.run_tool("formula", "pour", "mol-ship-the-package")
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.repo, ".asked.json"), encoding="utf-8") as fh:
            asked = json.load(fh)
        self.assertIn("steps", asked)
        self.assertIn("verifyUsing", asked)
        self.assertNotIn("path", asked)
        ws = os.path.join(self.home, ".dotdiw", self.key())
        self.assertFalse(os.path.exists(os.path.join(ws, "pours")))

    def test_a_choice_that_could_not_be_pinned_is_not_said_to_be(self):
        self.assertEqual(self.run_tool("init", "--tracker", "local")[0], 0)
        subprocess.run(["git", "config", "--unset", "dotdiw.tracker"], cwd=self.repo)
        lock = os.path.join(self.repo, ".git", "config.lock")
        with open(lock, "w", encoding="utf-8"):
            pass
        code, out = self.run_tool("init")
        os.unlink(lock)
        self.assertNotIn("is written in .git/config", out)
        code, out = self.run_tool("init")
        self.assertEqual(code, 0, out)
        self.assertIn("is written in .git/config", out)
        code, out = self.run_tool("list")
        self.assertEqual(code, 0, out)

    def test_formula_new_with_a_flag_and_nothing_after_it_is_refused(self):
        self.assertEqual(self.run_tool("init")[0], 0)
        for flag in ("--at", "--from"):
            with self.subTest(flag=flag):
                code, out = self.run_tool("formula", "new", "Repeat it", flag)
                self.assertEqual(code, 2, out)
                self.assertNotIn("repeat-it.formula.toml", os.listdir(self.repo))

    def test_a_priority_that_is_no_number_is_one_line(self):
        self.assertEqual(self.run_tool("init", "--prefix", "w")[0], 0)
        code, out = self.run_tool("create", "Named")
        ident = group1(r"Created issue: (\S+)", out)
        code, out = self.run_tool("update", ident, "-p", "high")
        self.assertEqual(code, 1, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertIn("high", out)

    def test_a_failed_close_does_not_read_as_a_failed_list(self):
        path = self.acme(
            (
                "def impl_close_item(request):\n",
                'def impl_close_item(request):\n    return _no("nope")\n',
            ),
            directory=self.top,
        )
        code, out = self.run_tool("tracker", "check", path)
        self.assertEqual(code, 1, out)
        self.assertIn(
            "FAIL  operation.list-items: cannot be tried until operation.close-item passes", out
        )

    def test_the_scenario_holds_what_the_other_commands_rely_on(self):
        """Eleven of eleven is what compatible means, so what `migrate`, `list` and
        `mol pour` rely on is in it."""
        for why, old, new, operation in (
            (
                "a need already there is refused",
                '    if needs not in data["items"][ident]["needs"]:\n',
                '    if needs in data["items"][ident]["needs"]:\n'
                '        return _no("cycle")\n'
                '    if needs not in data["items"][ident]["needs"]:\n',
                "add-need",
            ),
            (
                "scope is read only under a parent",
                '    if request.get("scope") != "all":\n',
                '    if request.get("scope") != "all" and request.get("parent"):\n',
                "list-items",
            ),
            (
                "parent is read only with scope all",
                '    if request.get("parent"):\n'
                '        items = [i for i in items if i["parent"] == request["parent"]]\n',
                '    if request.get("parent") and request.get("scope") == "all":\n'
                '        items = [i for i in items if i["parent"] == request["parent"]]\n',
                "list-items",
            ),
            (
                "limit is ignored",
                'return _ok(items=items[: request.get("limit") or len(items)])',
                "return _ok(items=items)",
                "list-items",
            ),
            (
                "any status is taken",
                '    if request.get("status") == "closed":\n'
                '        return _no("close-through-update")\n'
                '    if request.get("status") not in (None, "open", "in_progress", "blocked"):\n'
                '        return _no("bad-status")\n',
                '    if request.get("status") == "closed":\n'
                '        return _no("close-through-update")\n',
                "update-item",
            ),
            (
                "a poured root is not of kind root",
                'kind="root", ',
                "",
                "pour-steps",
            ),
            (
                "a root forgets the means to prove its run",
                'verifyUsing=request.get("verifyUsing")',
                "verifyUsing=None",
                "pour-steps",
            ),
            (
                "a step is not of kind task",
                'claim=s.get("claim"),\n',
                'claim=s.get("claim"), kind="root",\n',
                "pour-steps",
            ),
            (
                "a pour forgets a step's claim",
                'claim=s.get("claim"),\n',
                "claim=None,\n",
                "record-values",
            ),
            (
                "a pour forgets the run a step was poured in",
                'run=root["id"])',
                "run=None)",
                "record-values",
            ),
            (
                "a created item forgets the run a move carries",
                'run=request.get("run"),',
                "run=None,",
                "record-values",
            ),
            (
                "a close forgets the items poured in a run",
                'item["needs"] + kids + poured)',
                'item["needs"] + kids)',
                "record-values",
            ),
            (
                "a list in a run answers every item",
                '    if request.get("run") is not None:\n'
                '        items = [i for i in items if i.get("run") == request["run"]]\n',
                "",
                "record-values",
            ),
            (
                "a list in an empty run answers every item",
                '    if request.get("run") is not None:\n',
                '    if request.get("run"):\n',
                "record-values",
            ),
            (
                "a list in a run answers its root's children",
                '        items = [i for i in items if i.get("run") == request["run"]]\n',
                '        items = [i for i in items if i["parent"] == request["run"]]\n',
                "record-values",
            ),
            (
                "record-values keeps a label given empty",
                "            if at is not None:\n                values.pop(at)\n",
                "            pass\n",
                "record-values",
            ),
            (
                "a created item forgets the values a move carries",
                'values=list(request.get("values") or []) or None)',
                "values=None)",
                "record-values",
            ),
            (
                "a created item forgets the means a move carries",
                'verifyUsing=list(request.get("verifyUsing") or []) or None',
                "verifyUsing=None",
                "create-item",
            ),
            (
                "a created item is a root",
                '"kind": "task", ',
                '"kind": "root", ',
                "create-item",
            ),
        ):
            with self.subTest(why=why):
                path = self.acme((old, new), directory=self.top)
                code, out = self.run_tool("tracker", "check", path)
                self.assertEqual(code, 1, out)
                self.assertIn("FAIL  operation.%s" % operation, out)


# A formula management provider with title and description fields alone, as
# the spec writes one: its means and each step's id and claim in descriptions.
PLAIN_PROVIDER = """FORMULA = {
    "description": (
        "Verify using:\\n"
        "- json+https://rosters.example.org/{{ staffing.roster-id }} | .capacity == "
        '{{ staffing.capacity }} and .shift_date == "{{ staffing.shift-date }}"\\n'
    ),
    "steps": [
        {
            "title": "Check the overnight roster",
            "description": (
                "Step ID: staffing\\n\\nClaim:\\nRoster {{ roster-id }} covers {{ capacity }} "
                "people for the overnight shift starting {{ shift-date }}.\\n"
                "roster-id:\\ncapacity:\\nshift-date:\\n"
            ),
        }
    ],
}

PROVIDER = {
    "info": {"name": "plain", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list", "show"]},
        "list": lambda r: {
            "formulas": [
                {
                    "id": "confirm-overnight-staffing",
                    "description": "Confirm an overnight shift is staffed. Use when dispatching.",
                    "examples": [],
                }
            ]
        },
        "show": lambda r: {"formula": FORMULA} if r.get("id") == "confirm-overnight-staffing" else {},
    },
}
"""


RENEWAL_CHOICE = """formula = "handle-renewal-reply"
description = "Handle a customer's question about whether a renewal payment went through."
verify-using = ['json+https://support.example.org/drafts/{{ prepare-reply.draft-revision }} | .renewal_payment == "confirmed"']

[choice]
options = ["send", "revise", "hold"]
needs = ["prepare-reply"]
chooser = "human"

[[steps]]
id = "prepare-reply"
title = "Prepare a reply about the customer's renewal"
[steps.claim]
statement = "Draft revision {{ draft-revision }} concerns a confirmed renewal payment."
"draft-revision:" = {}

[[steps]]
id = "send-reply"
title = "Send the approved draft"
when-choice = "send"

[[steps]]
id = "revise-reply"
title = "Revise the draft"
when-choice = "revise"

[[steps]]
id = "hold-reply"
title = "Keep the draft unsent and record why it was held"
when-choice = "hold"
"""


def historical_beads_pour(writer, repo, operation, **fields):
    """Seed an existing native run with the former writer's capability declaration."""
    with (
        mock.patch.dict(os.environ, repo.env, clear=True),
        mock.patch.dict(writer.BEADS["info"], choices=True),
    ):
        door = writer.invoke_tracker if operation in writer.TRACKER_DOOR else writer.invoke
        return door(operation, {"tracker": "beads", "root": repo.path, **fields})


class ChoiceScenario(_TestBase):
    native_close_excludes_inactive_children = True

    def check_disagreeing_step_values(self):
        ask = self.followup_ask
        template = "check {{ signoff.ref }} {{ signoff.region }} {{ audit.ref }}"
        claim = dict(statement="{{ ref }}", slots=["ref", "region"])
        poured = ask(
            "operation.pour-steps",
            title="Release",
            formulaRef="release",
            verifyUsing=[template],
            steps=[
                dict(id="signoff", title="Signoff", claim=claim),
                dict(id="audit", title="Audit", claim=claim),
            ],
        )
        self.assertEqual(poured["status"], "completed", poured)
        root = poured["rootId"]
        original, audit = poured["stepIds"]

        def record(key, **slots):
            saved = ask(
                "operation.record-values",
                id=key,
                values=[dict(label=k, text=v) for k, v in slots.items()],
            )
            self.assertEqual(saved["status"], "completed", saved)

        def check(instruction, missing, claims):
            read = ask("operation.read-run", id=root)
            self.assertEqual(read["status"], "completed", read)
            run = read["run"]
            self.assertEqual((run["verifyUsing"], run["open"]), ([instruction], missing))
            self.assertEqual({row["item"]: row["claim"] for row in run["steps"]}, claims)

        record(original, ref="first", region="west")
        record(audit, ref="audited")
        claims = {original: "first", audit: "audited"}
        check("check first west audited", [], claims)
        created = ask(
            "operation.create-item",
            title="Second signoff",
            parent=root,
            run=root,
            step="signoff",
            claim=claim,
        )
        self.assertEqual(created["status"], "completed", created)
        second = created["item"]["id"]
        record(original, region="")
        record(second, region="west")
        claims[second] = "{{ ref }}"
        check(
            "check {{ signoff.ref }} {{ signoff.region }} audited",
            ["{{ signoff.ref }}", "{{ signoff.region }}"],
            claims,
        )
        record(original, region="west")
        record(second, ref="second", region="west")
        claims[second] = "second"
        check("check {{ signoff.ref }} west audited", ["{{ signoff.ref }}"], claims)
        closed = ask("operation.close-item", id=original, keepOpen=[root])
        self.assertEqual(closed["status"], "completed", closed)
        check("check {{ signoff.ref }} west audited", ["{{ signoff.ref }}"], claims)
        record(second, ref="first")
        claims[second] = "first"
        check("check first west audited", [], claims)

    def check_parent_only_create_retires_the_completed_choice(self):
        ask = self.followup_ask
        root, steps = self.prepared()
        chosen = self.select(root, "send")["choice"]
        self.completed_choice_fixture(root, steps["send"])
        made = ask("operation.create-item", title="Required signoff", parent=steps["prepare"])
        self.assertEqual(made["status"], "completed", made)
        child = made["item"]["id"]
        for key in (root, steps["send"]):
            self.assertEqual(ask("operation.show-item", id=key)["item"]["status"], "open")
        detached = ask("operation.update-item", id=child, parent="")
        self.assertEqual(detached["status"], "completed", detached)
        current = self.run_read(root)["choice"]
        self.assertIsNone(current.get("outcome"), current)
        self.assertNotEqual(current["basis"], chosen["basis"])
        refused = ask("operation.record-choice", id=root, outcome="send", basis=chosen["basis"])
        self.assertNotEqual(refused["status"], "completed", refused)

    def check_identical_claim_retry_preserves_completed_work(self):
        ask = self.followup_ask
        root, steps = self.prepared()
        self.select(root, "send")
        self.completed_choice_fixture(root, steps["send"])
        previous = ask("operation.show-item", id=steps["prepare"])["item"]
        basis = self.run_read(root)["choice"]["basis"]
        recorded = ask(
            "operation.record-values",
            id=steps["prepare"],
            values=[dict(label="draft-revision", text="r1")],
        )
        self.assertEqual(recorded["status"], "completed", recorded)
        self.assertEqual(recorded["item"], previous)
        choice = self.run_read(root)["choice"]
        self.assertEqual((choice["outcome"], choice["basis"]), ("send", basis))
        for key in (root, steps["send"]):
            self.assertEqual(ask("operation.show-item", id=key)["item"]["status"], "closed")

    def check_keyed_pour_validates_authored_ids_per_instance(self):
        ask = self.followup_ask
        choice = dict(options=["ship"], needs=["approve"], chooser="human")
        approvals = [
            dict(id="approve", key="product", title="Product signoff"),
            dict(id="approve", key="security", title="Security signoff"),
        ]
        before = ask("operation.list-items", scope="all")
        answer = ask(
            "operation.pour-steps",
            title="Release",
            formulaRef="release",
            choice=choice,
            steps=approvals,
        )
        self.assertEqual((answer["status"], answer.get("reason")), ("failed", "duplicate-step"))
        self.assertEqual(ask("operation.list-items", scope="all"), before)
        separate = ask(
            "operation.pour-steps",
            title="Release",
            formulaRef="release",
            steps=[
                dict(id="product-call", title="Product", calls="approval"),
                dict(id="security-call", title="Security", calls="approval"),
                dict(approvals[0], within="product-call"),
                dict(approvals[1], within="security-call"),
            ],
        )
        self.assertEqual(separate["status"], "completed", separate)

    def completed_choice_fixture(self, owner, step):
        """Arrange a previously completed decision for a test of a later operation."""
        code, out = self.command("close", step)
        self.assertEqual(code, 0, out)
        self.assertEqual(
            self.followup_ask("operation.show-item", id=owner)["item"]["status"], "closed"
        )

    def signoff_run(self):
        with open(os.path.join(self.repo.path, "external-signoff.formula.toml"), "w") as f:
            f.write(
                'formula="external-signoff"\n[[steps]]\nid="review"\ntitle="Review"\n'
                '[steps.claim]\nstatement="Receipt {{ ref }}"\n"ref:"={}\n'
                '[[steps]]\nid="finish"\ntitle="Finish"\n'
            )
        code, text = self.command("formula", "pour", "external-signoff", "--json")
        self.assertEqual(code, 0, text)
        run = json.loads(text)
        return run["rootId"], run["stepIds"]

    def test_repeating_close_on_an_ordinary_step_checks_its_native_signoff(self):
        root, (step, _) = self.signoff_run()
        ask = self.followup_ask
        self.assertEqual(
            ask("operation.close-item", id=step, keepOpen=[root])["status"], "completed"
        )
        child = ask("operation.create-item", parent=step, title="Sign-off")["item"]["id"]
        result = ask("operation.close-item", id=step)
        self.assertEqual(result["status"], "blocked", result)
        self.assertIn(child, result["blockedBy"])
        code, answer = self.command("close", step)
        self.assertNotEqual(code, 0, answer)
        self.assertIn(child, answer)
        self.assertFalse(result.get("closedIds"))
        self.assertEqual(ask("operation.show-item", id=child)["item"]["status"], "open")

    def test_a_foreign_inactive_native_child_only_holds_an_explicit_dependency(self):
        owner, steps = self.prepared()
        self.select(owner, "send")
        root, (step, finish) = self.signoff_run()
        ask = self.followup_ask
        child = steps["hold"]
        self.assertEqual(ask("operation.update-item", id=child, parent=step)["status"], "completed")
        dependent = ask("operation.create-item", title="Requires the held alternative")["item"][
            "id"
        ]
        self.assertEqual(
            ask("operation.add-need", id=dependent, needs=child)["status"], "completed"
        )
        self.assertIn(child, ask("operation.close-item", id=dependent)["blockedBy"])
        result = ask("operation.close-item", id=step, keepOpen=[root])
        expected = "completed" if self.native_close_excludes_inactive_children else "blocked"
        self.assertEqual(result["status"], expected, result)
        self.assertEqual(
            ask("operation.update-item", id=child, parent=finish)["status"], "completed"
        )
        code, answer = self.command("close", finish)
        self.assertEqual(code == 0, self.native_close_excludes_inactive_children, answer)
        self.assertEqual(ask("operation.show-item", id=child)["item"]["status"], "open")

    def test_a_closed_required_step_keeps_its_open_native_signoff(self):
        root, (step, finish) = self.signoff_run()
        self.assertEqual(self.command("close", step)[0], 0)
        ask = self.followup_ask
        child = ask("operation.create-item", parent=step, title="Independent sign-off")["item"][
            "id"
        ]
        closed = ask("operation.close-item", id=finish)
        self.assertEqual(closed["status"], "completed", closed)
        self.assertNotIn(root, closed.get("closedIds") or [])
        self.assertNotIn(root, {r["id"] for r in ask("operation.ready-items")["items"]})
        result = ask("operation.close-item", id=root)
        self.assertEqual(result["status"], "blocked", result)
        self.assertIn(child, result["blockedBy"])
        for key, status in ((root, "open"), (step, "closed"), (child, "open")):
            self.assertEqual(ask("operation.show-item", id=key)["item"]["status"], status)
        self.assertEqual(self.command("close", child)[0], 0)
        self.assertEqual(self.command("close", root)[0], 0)

    def give_send_a_claim(self):
        with open(os.path.join(self.repo.path, "renewal.formula.toml"), "r+") as f:
            formula = f.read().replace(
                'when-choice = "send"',
                'when-choice = "send"\n[steps.claim]\nstatement="Sent {{ ref }}"\n"ref:"={}',
            )
            f.seek(0)
            f.write(formula)
            f.truncate()

    def test_a_choice_run_etag_covers_children_of_its_inactive_steps(self):
        self.give_send_a_claim()
        owner, steps = self.prepared()
        self.select(owner, "send")
        before = self.run_read(owner)
        ask = self.followup_ask
        ask("operation.create-item", parent=steps["hold"], title="Sign-off")
        write = dict(id=steps["send"], values=[{"label": "ref", "text": "R42"}])
        refused = ask("operation.record-claim", **write, etags=[before["etag"]])
        self.assertEqual(refused.get("reason"), "changed-since-read", refused)
        after = self.run_read(owner)
        self.assertEqual(after["choice"], before["choice"])
        self.assertNotEqual(after["etag"], before["etag"])
        self.assertEqual(
            ask("operation.record-claim", **write, etags=[after["etag"]])["status"], "completed"
        )

    def test_an_ordinary_claim_compares_native_children_in_the_run_etag(self):
        root, (step, _) = self.signoff_run()
        ask = self.followup_ask
        before = ask("operation.read-run", id=root)["run"]
        child = ask("operation.create-item", parent=step, title="Sign-off")["item"]["id"]
        write = dict(id=step, values=[{"label": "ref", "text": "R42"}])
        refused = ask("operation.record-claim", **write, etags=[before["etag"]])
        self.assertEqual(refused.get("reason"), "changed-since-read", refused)
        after = ask("operation.read-run", id=root)["run"]
        self.assertNotEqual(after["etag"], before["etag"])
        self.assertEqual(after["steps"][0]["values"], [])
        self.assertNotIn(child, {row["item"] for row in after["steps"]})
        self.assertEqual(
            ask("operation.record-claim", **write, etags=[after["etag"]])["status"], "completed"
        )

    def test_a_closed_handoff_carries_its_upstream_choice_into_ready_and_close(self):
        upstream, first = self.prepared()
        self.select(upstream, "send")
        self.completed_choice_fixture(upstream, first["send"])
        handoff = self.followup_ask("operation.create-item", title="Handoff")["item"]["id"]
        self.assertEqual(self.command("dep", "add", handoff, upstream)[0], 0)
        self.assertEqual(self.command("close", handoff)[0], 0)
        root, steps = self.prepared()
        self.select(root, "send")
        delivery = steps["send"]
        self.assertEqual(self.command("dep", "add", delivery, handoff)[0], 0)
        self.assertEqual(self.command("update", first["prepare"], "--title", "New evidence")[0], 0)
        self.assertEqual(self.run_read(upstream)["choice"]["status"], "stale")
        run = self.run_read(root)
        self.assertEqual(run["choice"]["outcome"], "send")
        self.assertFalse(next(r["eligible"] for r in run["items"] if r["item"]["id"] == delivery))
        ready = self.followup_ask("operation.ready-items")
        self.assertEqual(ready["status"], "completed", ready)
        self.assertNotIn(delivery, [r["id"] for r in ready["items"]])
        code, rows = self.command("ready", "--json")
        self.assertEqual(code, 0, rows)
        self.assertNotIn(delivery, [r["id"] for r in json.loads(rows)])
        self.assertNotEqual(self.command("close", delivery)[0], 0)
        for key in (root, delivery):
            self.assertEqual(
                self.followup_ask("operation.show-item", id=key)["item"]["status"], "open"
            )

    def test_finishing_an_added_inspection_does_not_revive_the_old_delivery_choice(self):
        ask = self.followup_ask
        review = ask(
            "operation.pour-steps",
            title="Review",
            formulaRef="review",
            steps=[dict(id="review", title="Review work")],
        )
        self.assertEqual(review["status"], "completed", review)
        upstream = review["rootId"]
        self.assertEqual(self.command("close", review["stepIds"][0])[0], 0)
        self.assertEqual(self.command("close", upstream)[0], 0)
        root, steps = self.prepared()
        self.assertEqual(self.command("dep", "add", steps["prepare"], upstream)[0], 0)
        original = self.run_read(root)["choice"]["basis"]
        self.select(root, "send")
        inspection = ask("operation.create-item", title="Inspect", run=upstream, step="inspect")[
            "item"
        ]["id"]
        self.assertEqual(self.run_read(root)["choice"]["status"], "stale")
        self.assertEqual(self.command("close", inspection)[0], 0)
        latest = self.run_read(root)["choice"]
        self.assertEqual(latest["status"], "stale", latest)
        self.assertNotEqual(original, latest["basis"])
        self.assertNotEqual(self.command("choice", root, "send", "--basis", original)[0], 0)
        self.assertNotEqual(self.command("close", steps["send"])[0], 0)
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)

    def inspection_between_choices(self, selected, existing=False):
        review = self.followup_ask(
            "operation.pour-steps",
            title="Review",
            formulaRef="review",
            steps=[dict(id="review", title="Review work")],
        )
        upstream = review["rootId"]
        self.assertEqual(self.command("close", review["stepIds"][0])[0], 0)
        self.assertEqual(self.command("close", upstream)[0], 0)

        def add_inspection():
            return self.followup_ask(
                "operation.create-item", title="Inspect the review", run=upstream, step="inspection"
            )["item"]["id"]

        inspection = add_inspection() if existing else None
        if inspection:
            self.assertEqual(self.command("close", inspection)[0], 0)
        root, steps = self.prepared()
        self.assertEqual(self.command("dep", "add", steps["prepare"], upstream)[0], 0)
        token = self.run_read(root)["choice"]["basis"]
        if selected:
            self.select(root, "send")
        if inspection:
            self.assertEqual(self.command("update", inspection, "--status", "open")[0], 0)
        else:
            inspection = add_inspection()
        self.assertEqual(self.command("close", inspection)[0], 0)
        # No consumer read occurs while the inspection is open.
        if selected:
            self.assertNotEqual(self.command("close", steps["send"])[0], 0)
            self.assertEqual(self.run_read(root)["choice"]["status"], "stale")
        self.assertNotEqual(self.command("choice", root, "send", "--basis", token)[0], 0)
        fresh = self.run_read(root)["choice"]
        self.assertTrue(fresh["prerequisitesMet"])
        self.assertNotEqual(token, fresh["basis"])
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)

    def test_finishing_an_unobserved_inspection_cannot_restore_an_old_approval(self):
        self.inspection_between_choices(selected=True)

    def test_a_token_issued_before_inspection_cannot_make_the_first_selection(self):
        self.inspection_between_choices(selected=False)

    def test_a_reopened_and_completed_inspection_retires_its_prior_approval(self):
        self.inspection_between_choices(selected=True, existing=True)

    def test_a_closed_ordinary_review_keeps_its_upstream_approval(self):
        approve, first = self.prepared()
        self.select(approve, "send")
        self.completed_choice_fixture(approve, first["send"])
        review = self.followup_ask(
            "operation.pour-steps",
            title="Review",
            formulaRef="review",
            steps=[dict(id="review", title="Review work")],
        )
        upstream, step = review["rootId"], review["stepIds"][0]
        self.assertEqual(self.command("dep", "add", step, approve)[0], 0)
        self.assertEqual(self.command("close", step)[0], 0)
        self.assertEqual(self.command("close", upstream)[0], 0)
        root, steps = self.prepared()
        self.assertEqual(self.command("dep", "add", steps["prepare"], upstream)[0], 0)
        basis = self.run_read(root)["choice"]["basis"]
        self.assertEqual(
            self.command(
                "choice", approve, "--reopen", "--basis", self.run_read(approve)["choice"]["basis"]
            )[0],
            0,
        )
        self.assertFalse(self.run_read(root)["choice"]["prerequisitesMet"])
        self.assertNotEqual(self.command("choice", root, "send", "--basis", basis)[0], 0)
        self.assertNotEqual(self.command("close", steps["send"])[0], 0)

    def check_owned_step_readiness(self):
        root, steps = self.prepared()
        self.select(root, "send")
        owner = steps["send"]
        made = self.followup_ask(
            "operation.create-item", title="Review delivery", run=owner, step="review"
        )
        self.assertEqual(made["status"], "completed", made)
        child = made["item"]["id"]

        def eligible():
            return next(
                r["eligible"] for r in self.run_read(root)["items"] if r["item"]["id"] == owner
            )

        self.assertFalse(eligible())
        self.assertNotIn(
            owner, {r["id"] for r in self.followup_ask("operation.ready-items")["items"]}
        )
        self.assertIn(child, self.command("close", owner)[1])
        self.assertEqual(
            self.followup_ask("operation.close-item", id=child, keepOpen=[owner])["status"],
            "completed",
        )
        self.assertTrue(eligible())

    def check_shared_choice_graph(self, adapter):
        every: dict[str, dict[str, Any]] = {}
        original = adapter.choice_in_records
        for i in range(20):
            key, prepare = f"run-{i}", f"prepare-{i}"
            every[prepare] = {
                "id": prepare,
                "kind": "task",
                "run": key,
                "status": "closed",
                "needs": [f"run-{j}" for j in range(max(0, i - 2), i)],
            }
            every[key] = {
                "id": key,
                "kind": "root",
                "status": "closed",
                "choiceNeeds": [prepare],
                "choice": {"options": ["send"], "chooser": "human", "needs": ["prepare"]},
            }
            with mock.patch.object(adapter, "choice_in_records", wraps=original) as measured:
                view = adapter.choice_in_records(every[key], every)
                self.assertTrue(view["prerequisitesMet"])
                self.assertLessEqual(measured.call_count, 2 * (i + 1))
            every[key]["choiceRecords"] = [dict(key=str(i), basis=view["basis"], outcome="send")]
        with mock.patch.object(adapter, "choice_in_records", wraps=original) as measured:
            self.assertEqual(adapter.migrated_choice_bases(every, every, {"run-19": {"19"}}), {})
            self.assertLessEqual(measured.call_count, 80)
        every["prepare-0"]["status"] = "open"
        self.assertFalse(adapter.choice_in_records(every["run-19"], every)["prerequisitesMet"])

    def test_an_open_call_behind_a_closed_handoff_blocks_explicit_close(self):
        with open(os.path.join(self.repo.path, "renewal.formula.toml"), "w") as f:
            f.write(RENEWAL_CHOICE.split('[[steps]]\nid = "revise-reply"', 1)[0])
        with open(os.path.join(self.repo.path, "wrapper.formula.toml"), "w") as f:
            f.write(
                'formula="wrapper"\n[[steps]]\nid="review"\ntitle="Review"\nformula="handle-renewal-reply"\n'
            )
        code, result = self.command("formula", "pour", "wrapper", "--json")
        self.assertEqual(code, 0, result)
        wrapper = json.loads(result)["rootId"]
        run = self.run_read(wrapper)
        call = run["calls"][0]["item"]
        items = {i["item"]["step"]: i["item"]["id"] for i in run["items"]}
        self.prepare({"prepare": items["prepare-reply"]}, "r1")
        self.select(call, "send")
        self.assertEqual(self.command("close", items["send-reply"])[0], 0)
        with open(os.path.join(self.repo.path, "renewal.formula.toml"), "w") as f:
            f.write(RENEWAL_CHOICE)
        consumer, steps = self.prepared()
        self.select(consumer, "send")
        handoff = self.followup_ask("operation.create-item", title="Handoff")["item"]["id"]
        self.assertEqual(self.command("dep", "add", handoff, wrapper)[0], 0)
        self.assertEqual(self.command("close", handoff)[0], 0)
        self.assertEqual(self.command("dep", "add", steps["send"], handoff)[0], 0)
        self.assertEqual(self.command("update", call, "--status", "open")[0], 0)
        delivery = steps["send"]
        self.assertFalse(
            next(
                i["eligible"]
                for i in self.run_read(consumer)["items"]
                if i["item"]["id"] == delivery
            )
        )
        self.assertNotIn(
            delivery, {i["id"] for i in self.followup_ask("operation.ready-items")["items"]}
        )
        self.assertNotEqual(self.command("close", delivery)[0], 0)
        self.assertEqual(
            self.followup_ask("operation.show-item", id=delivery)["item"]["status"], "open"
        )

    def prepare_wrapper_consumer(self):
        with open(os.path.join(self.repo.path, "wrapper.formula.toml"), "w") as f:
            f.write(
                'formula="wrap"\n[[steps]]\nid="review"\ntitle="Review"\nformula="handle-renewal-reply"\n'
            )
        code, text = self.command("formula", "pour", "wrap", "--json")
        self.assertEqual(code, 0, text)
        wrapper = json.loads(text)["rootId"]
        run = self.run_read(wrapper)
        steps = {i["item"]["step"]: i["item"]["id"] for i in run["items"]}
        self.prepare({"prepare": steps["prepare-reply"]}, "old")
        self.select(run["calls"][0]["item"], "send")
        self.assertEqual(self.command("close", steps["send-reply"])[0], 0)
        owner, consumer = self.prepared()
        self.assertEqual(self.command("dep", "add", consumer["prepare"], wrapper)[0], 0)
        return owner, consumer["send"], steps["send-reply"]

    def previous_wrapper_vote(self, adapter, graph, owner):
        # Reconstruct the preceding writer's canonical payload with real
        # tracker IDs and timestamps. That writer signed requiredDecisions.
        sha256 = hashlib.sha256
        signed = []

        def capture(data=b""):
            if data.startswith(b"{"):
                payload = json.loads(data)
                if payload.get("owner") == owner and "requiredWork" in payload:
                    del payload["requiredWork"]
                    signed.append(
                        "v2:"
                        + sha256(
                            json.dumps(
                                payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                            ).encode()
                        ).hexdigest()
                    )
            return sha256(data)

        with mock.patch.object(adapter.hashlib, "sha256", capture):
            adapter.choice_in_records(graph[owner], graph)
        self.assertEqual(len(signed), 1)
        return {"key": "00001", "outcome": "send", "basis": signed[0]}

    def historical_wrapper_rows(self):
        with open(
            os.path.join(HERE, "measurements", "fixtures", "choice-wrapper-chain.json"),
            encoding="utf-8",
        ) as f:
            return json.load(f)

    def check_a_chain_of_historical_choices(self, adapter):
        # The earlier writer signed these three votes in dependency order.
        # Present the consumer first to exercise migration independently of listing order.
        rows = self.historical_wrapper_rows()
        beads = load_module("recorded_wrapper_rows")
        bare = {key: beads.beads_record(row) for key, row in rows.items()}
        revisions = dict.fromkeys(beads.beads_choice_members(bare))
        graph = {
            key: beads.beads_record(row, revisions=revisions)
            for key, row in reversed(list(rows.items()))
        }
        pins = adapter.migrated_choice_bases(
            graph,
            graph,
            {
                key: {vote["key"] for vote in item["choiceRecords"]}
                for key, item in graph.items()
                if item.get("choiceRecords")
            },
        )
        self.assertEqual(set(pins), {"b", "z"})
        for key in pins:
            vote = graph[key]["choiceRecords"][0]
            self.assertEqual(pins[key][vote["key"]]["original"], vote["basis"])
            vote["basis"] = pins[key][vote["key"]]["basis"]
        for key in ("b", "z"):
            self.assertEqual(adapter.choice_in_records(graph[key], graph)["outcome"], "send")
        graph["s"]["title"] = "New required work"
        for key in ("b", "z"):
            self.assertEqual(adapter.choice_in_records(graph[key], graph)["status"], "stale")

    def check_persisted_indirect_decision(self, adapter):
        # These are the exact choices signed on these records by 97aecff and the
        # reader preceding requiredDecisions. The consumer directly required s.
        for upstream, consumer in (
            (
                "337fe13e5674052fa22685c476510a83c882df9b476c9eef96c13fed901f0eb8",
                "c5c841a4f531b8e30605f2439627553f3ac02f771d293b1a120ad9e02ef3eac3",
            ),
            (
                "v2:b47e8d79686939ea1c623ccbc7083255e1596a7964c7a41aa57aec119721eb53",
                "v2:d7203cb55494cb3f02366dac934c9e1dcb8ea98c5425c444be12885aba416042",
            ),
        ):
            with self.subTest(consumer=consumer):
                every: dict[str, dict[str, Any]] = {
                    "a": {
                        "id": "a",
                        "kind": "root",
                        "status": "closed",
                        "choice": {"needs": ["prepare"], "options": ["send"], "chooser": "human"},
                        "choiceNeeds": ["p"],
                    },
                    "p": {"id": "p", "step": "prepare", "run": "a", "status": "closed"},
                    "s": {
                        "id": "s",
                        "step": "send",
                        "run": "a",
                        "status": "closed",
                        "whenChoice": "send",
                    },
                    "b": {
                        "id": "b",
                        "kind": "root",
                        "status": "closed",
                        "choice": {"needs": ["prepare"], "options": ["ship"], "chooser": "human"},
                        "choiceNeeds": ["q"],
                    },
                    "q": {
                        "id": "q",
                        "step": "prepare",
                        "run": "b",
                        "status": "closed",
                        "needs": ["s"],
                    },
                }
                every["a"]["choiceRecords"] = [dict(key="00001", basis=upstream, outcome="send")]
                # The downstream writer's clock can be behind the first
                # upstream vote or ahead of its eventual replacement.
                every["b"]["choiceRecords"] = [dict(key="00000", basis=consumer, outcome="ship")]
                self.assertEqual(
                    adapter.choice_in_records(every["b"], every).get("outcome"), "ship"
                )
                every["b"]["choiceRecords"][0]["key"] = "99999"
                self.assertEqual(
                    adapter.choice_in_records(every["b"], every).get("outcome"), "ship"
                )
                every["p"]["updatedAt"] = "revised"
                self.assertFalse(adapter.choice_in_records(every["b"], every)["prerequisitesMet"])
                basis = adapter.choice_in_records(every["a"], every)["basis"]
                every["a"]["choiceRecords"].append(dict(key="00003", basis=basis, outcome="send"))
                self.assertEqual(adapter.choice_in_records(every["b"], every)["status"], "stale")

        # The previous reader signed open, inactive children of an explicitly
        # required call. Preserve a vote whose original fields still match.
        graph: dict[str, dict[str, Any]] = {
            "wrapper": dict(id="wrapper", kind="root", status="closed"),
            "call": dict(
                id="call",
                run="wrapper",
                calls="inner",
                status="closed",
                choice=dict(chooser="human", needs=["prep"], options=["send", "hold"]),
                choiceNeeds=["p"],
                needs=["p", "s", "h"],
            ),
            "p": dict(id="p", run="wrapper", within="call", step="prep", status="closed"),
            "s": dict(
                id="s",
                run="wrapper",
                within="call",
                step="send",
                whenChoice="send",
                status="closed",
            ),
            "h": dict(
                id="h", run="wrapper", within="call", step="hold", whenChoice="hold", status="open"
            ),
            "b": dict(
                id="b",
                kind="root",
                status="closed",
                choice=dict(chooser="human", needs=["prep"], options=["ship"]),
                choiceNeeds=["q"],
            ),
            "q": dict(id="q", run="b", step="prep", status="closed", needs=["call"]),
        }
        graph["call"]["choiceRecords"] = [
            dict(
                key="00001",
                outcome="send",
                basis="v2:3427f1adc91b67d137dd4c7ae2ec6be1bbe093e8c4b9cde95dbee768fdd4dd09",
            )
        ]
        graph["b"]["choiceRecords"] = [
            dict(
                key="00002",
                outcome="ship",
                basis="v2:b92946c3aafa7b5c98afb23394d103b33727355fccd5715d5fcb29f27c9d150d",
            )
        ]
        self.assertEqual(adapter.choice_in_records(graph["b"], graph).get("outcome"), "ship")
        # This writer signed the wrapper and its call's decision before
        # requiredWork was added to the signed projection.
        graph["q"]["needs"] = ["wrapper"]
        graph["b"]["choiceRecords"][0]["basis"] = (
            "v2:8bf57263945b93846df24f6ba5c63b650c1632b856560497d4c87bb34c7ef17e"
        )
        self.assertEqual(
            adapter.choice_in_records(graph["b"], graph, previous_work=set()).get("outcome"), "ship"
        )
        graph["extra"] = dict(id="extra", status="closed")
        graph["call"]["needs"].append("extra")
        self.assertEqual(adapter.choice_in_records(graph["b"], graph)["status"], "stale")
        graph["call"]["needs"].remove("extra")
        graph["p"]["updatedAt"] = "new preparation"
        self.assertFalse(adapter.choice_in_records(graph["b"], graph)["prerequisitesMet"])

    def check_native_upstream_edit(self, edit):
        root, steps = self.prepared()
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        consumer, b = self.prepared()
        self.assertEqual(self.command("dep", "add", b["prepare"], root)[0], 0)
        before = self.run_read(consumer)["choice"]
        self.assertTrue(before["prerequisitesMet"])
        edit(steps["prepare"])
        self.assertEqual(self.run_read(root)["choice"]["status"], "stale")
        after = self.run_read(consumer)["choice"]
        self.assertFalse(after["prerequisitesMet"])
        self.assertNotEqual(before["basis"], after["basis"])
        for basis in (before["basis"], after["basis"]):
            self.assertNotEqual(self.command("choice", consumer, "send", "--basis", basis)[0], 0)
        self.assertNotEqual(self.command("close", b["send"])[0], 0)

    def eight_original_basis(self, root, prepare):
        # The serialized 97aecff format for this single-prerequisite fixture.
        # Sign the actual tracker ids and timestamps of this test's workspace.
        import hashlib

        owner = self.followup_ask("operation.show-item", id=root)["item"]
        source = self.followup_ask("operation.show-item", id=prepare)["item"]
        fields = "id step status updatedAt claim values run within calls needs choice choiceRecords".split()
        snapshot = {
            "owner": root,
            "choice": owner["choice"],
            "epoch": "",
            "verifyUsing": owner["verifyUsing"],
            "verificationInputs": [
                {
                    "slot": "prepare-reply.draft-revision",
                    "values": [{"item": prepare, "value": "r1"}],
                }
            ],
            "prerequisites": [{key: source.get(key) for key in fields}],
        }
        return hashlib.sha256(
            json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()

    def eight_check_upgraded(self, root, steps, legacy):
        seen = self.run_read(root)["choice"]
        self.assertEqual((seen["status"], seen.get("outcome")), ("filled", "send"))
        self.assertTrue(seen["basis"].startswith("v2:"))
        self.assertEqual(
            self.followup_ask("operation.show-item", id=steps["send"])["item"]["status"], "closed"
        )
        reused = self.followup_ask("operation.record-choice", id=root, outcome="send", basis=legacy)
        self.assertEqual(reused.get("reason"), "changed-since-read", reused)
        original = self.followup_ask("operation.show-item", id=steps["prepare"])["item"]["title"]
        for title in ("Revised preparation", original):
            reply = self.followup_ask("operation.update-item", id=steps["prepare"], title=title)
            self.assertEqual(reply["status"], "completed", reply)
            self.assertEqual(self.run_read(root)["choice"]["status"], "stale")

    def six_static_basis(self, module):
        class Counted(dict[str, dict[str, str]]):
            visits = 0

            def items(self):
                for pair in super().items():
                    self.visits += 1
                    yield pair

        every = Counted({str(n): {"id": str(n)} for n in range(10000)})
        for n in range(100):
            owner = {
                "id": "root-%d" % n,
                "choice": {"chooser": "human", "needs": [], "options": ["ok"]},
                "verifyUsing": ["Check the static policy."],
            }
            self.assertTrue(module.choice_in_records(owner, every)["prerequisitesMet"])
        self.assertEqual(every.visits, 0)

    def eight_edges(self) -> tuple[str, str, str]:
        poured = self.followup_ask(
            "operation.pour-steps",
            title="Verify before sending",
            formulaRef="approval",
            choice={"needs": ["prepare"], "options": ["send", "hold"], "chooser": "human"},
            verifyUsing=["run:verify {{ proof.result }}"],
            steps=[
                {"id": "prepare", "title": "Prepare"},
                {
                    "id": "proof",
                    "title": "Verify",
                    "claim": {"statement": "Proof {{ result }}", "slots": ["result"]},
                },
                {"id": "send", "title": "Send", "whenChoice": "send"},
            ],
        )
        self.assertEqual(poured["status"], "completed", poured)
        _, proof, send = poured["stepIds"]
        handoff = self.followup_ask("operation.create-item", title="Handoff")["item"]["id"]
        return proof, send, handoff

    def eight_racing_edges(self, add, module, hook, proof, send, handoff, second_add=None):
        entered, resume = threading.Event(), threading.Event()
        original = getattr(module, hook)
        replies = {}
        second_started = threading.Event()

        def pause(*args, **kwargs):
            writing = (hook == "beads_batch" and args[0][0][:2] == ["dep", "add"]) or (
                hook == "call" and args[:2] == ("POST", "/rest/api/3/issueLink")
            )
            if writing and threading.current_thread().name == "first-edge":
                entered.set()
                if not resume.wait(120):
                    raise RuntimeError("concurrent write did not resume")
            return original(*args, **kwargs)

        def run(whose, ident, needs):
            if whose == "two":
                second_started.set()
            writer = second_add if whose == "two" and second_add else add
            replies[whose] = writer({"root": self.repo.path, "id": ident, "needs": needs})

        with mock.patch.object(module, hook, side_effect=pause):
            one = threading.Thread(target=run, args=("one", proof, handoff), name="first-edge")
            two = threading.Thread(target=run, args=("two", handoff, send))
            one.start()
            try:
                self.assertTrue(entered.wait(120), "first writer never reached its native write")
                if hook == "beads_batch":
                    # A separate file description observes the same kernel
                    # lock the CLI will acquire, regardless of process timing.
                    path = os.path.join(self.repo.workspace(), module.TRACKER_LOCK)
                    with open(path, "a") as contender:
                        with self.assertRaises(BlockingIOError):
                            module.fcntl.flock(
                                contender, module.fcntl.LOCK_EX | module.fcntl.LOCK_NB
                            )
                two.start()
                self.assertTrue(second_started.wait(30))
                if hook == "call":
                    # Jira checks after POST. Arrange for the other client
                    # to finish its write before resuming this client.
                    two.join(90)
                    self.assertFalse(two.is_alive(), "second Jira writer did not finish")
            finally:
                resume.set()
                one.join(120)
                if two.ident is not None:
                    two.join(120)
        self.assertEqual(
            sorted(r["status"] for r in replies.values()), ["completed", "failed"], replies
        )
        self.assertEqual(
            next(r for r in replies.values() if r["status"] == "failed")["reason"], "cycle"
        )

        proof_needs = self.followup_ask("operation.show-item", id=proof)["item"]["needs"]
        handoff_needs = self.followup_ask("operation.show-item", id=handoff)["item"]["needs"]
        self.assertEqual(int(handoff in proof_needs) + int(send in handoff_needs), 1)

    def test_eight_flat_pour_refuses_a_non_call_owner_before_writing(self):
        for within in ("prepare", "absent"):
            with self.subTest(within=within):
                result = self.followup_ask(
                    "operation.pour-steps",
                    formulaRef="invalid-scope",
                    title="Invalid scope",
                    choice={"options": ["send"], "needs": ["prepare"], "chooser": "human"},
                    steps=[
                        {"id": "prepare", "title": "Prepare"},
                        {"id": "send", "title": "Send", "whenChoice": "send"},
                        {
                            "id": "child",
                            "title": "Child",
                            "within": within,
                            "whenChoice": "unknown",
                        },
                    ],
                )
                self.assertEqual(result["status"], "failed", result)
                self.assertIn(result.get("reason"), ("bad-choice", "step-not-found"))
                self.assertFalse(self.followup_ask("operation.list-items", scope="all")["items"])

    def test_seven_parent_updates_cannot_make_verification_wait_on_its_choice(self):
        text = (
            RENEWAL_CHOICE.replace(
                'json+https://support.example.org/drafts/{{ prepare-reply.draft-revision }} | .renewal_payment == "confirmed"',
                "run:check {{ proof.result }}",
            )
            + '\n[[steps]]\nid = "proof"\ntitle = "Proof"\n[steps.claim]\nstatement = "Proof {{ result }}"\n"result:" = {}\n'
        )
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        send, proof = poured["stepIds"][1], poured["stepIds"][4]
        result = self.followup_ask("operation.update-item", id=send, parent=proof)
        self.assertEqual((result["status"], result.get("reason")), ("failed", "cycle"), result)
        self.assertEqual(
            self.followup_ask("operation.show-item", id=send)["item"]["parent"], poured["rootId"]
        )

    def test_seven_live_edges_cannot_make_verification_depend_on_the_choice(self):
        text = (
            RENEWAL_CHOICE.replace(
                'json+https://support.example.org/drafts/{{ prepare-reply.draft-revision }} | .renewal_payment == "confirmed"',
                "run:check {{ proof.result }}",
            )
            + '\n[[steps]]\nid = "proof"\ntitle = "Proof"\n[steps.claim]\nstatement = "Proof {{ result }}"\n"result:" = {}\n'
        )
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        for cli in (False, True):
            with self.subTest(cli=cli):
                code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
                self.assertEqual(code, 0, out)
                poured = json.loads(out)
                send, proof = poured["stepIds"][1], poured["stepIds"][4]
                if cli:
                    code, out = self.command("dep", "add", proof, send)
                    self.assertNotEqual(code, 0, out)
                else:
                    result = self.followup_ask("operation.add-need", id=proof, needs=send)
                    self.assertEqual(
                        (result["status"], result.get("reason")), ("failed", "cycle"), result
                    )
                self.assertNotIn(
                    send,
                    self.followup_ask("operation.show-item", id=proof)["item"].get("needs") or [],
                )

    def test_seven_flat_pours_check_verification_cycles_through_conditional_calls(self):
        result = self.followup_ask(
            "operation.pour-steps",
            formulaRef="nested-proof",
            title="Nested proof",
            choice={"options": ["send"], "needs": ["prepare"], "chooser": "human"},
            verifyUsing=["run:check {{ proof.result }}"],
            steps=[
                {"id": "prepare", "title": "Prepare"},
                {"id": "delivery", "title": "Deliver", "calls": "child", "whenChoice": "send"},
                {"id": "child", "title": "Child", "within": "delivery"},
                {
                    "id": "proof",
                    "title": "Proof",
                    "needs": ["child"],
                    "claim": {"statement": "Proof {{ result }}", "slots": ["result"]},
                },
            ],
        )
        self.assertEqual((result["status"], result.get("reason")), ("failed", "bad-choice"), result)
        self.assertEqual(self.followup_ask("operation.list-items", scope="all").get("items"), [])

    def test_seven_repeated_removal_preserves_a_choice_made_after_it(self):
        external = self.followup_ask("operation.create-item", title="External")["item"]["id"]
        self.assertEqual(
            self.followup_ask("operation.close-item", id=external)["status"], "completed"
        )
        root, steps = self.pour()
        self.assertEqual(
            self.followup_ask("operation.add-need", id=steps["prepare"], needs=external)["status"],
            "completed",
        )
        self.prepare(steps, "r1")
        self.assertEqual(
            self.followup_ask("operation.update-item", id=steps["prepare"], dropNeeds=[external])[
                "status"
            ],
            "completed",
        )
        self.select(root, "send")
        self.completed_choice_fixture(root, steps["send"])
        before = self.run_read(root)["choice"]
        revision = self.followup_ask("operation.show-item", id=steps["prepare"])["item"].get(
            "revision"
        )
        retried = self.followup_ask(
            "operation.update-item", id=steps["prepare"], dropNeeds=[external]
        )
        self.assertEqual(retried["status"], "completed", retried)
        self.assertEqual(self.run_read(root)["choice"], before)
        self.assertEqual(
            self.followup_ask("operation.show-item", id=steps["prepare"])["item"].get("revision"),
            revision,
        )
        for ident in (root, steps["send"]):
            self.assertEqual(
                self.followup_ask("operation.show-item", id=ident)["item"]["status"], "closed"
            )

    def test_ten_outcome_dependent_evidence_is_refused_before_work(self):
        for dependent in (False, True):
            with self.subTest(dependent=dependent):
                text = RENEWAL_CHOICE.replace(
                    'json+https://support.example.org/drafts/{{ prepare-reply.draft-revision }} | .renewal_payment == "confirmed"',
                    "run:check {{ proof.result }}",
                )
                text += (
                    '\n[[steps]]\nid = "proof"\ntitle = "Record proof"\n'
                    + ('needs = ["send-reply"]\n' if dependent else 'when-choice = "send"\n')
                    + '[steps.claim]\nstatement = "Proof {{ result }}"\n"result:" = {}\n'
                )
                with open(
                    os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
                ) as fh:
                    fh.write(text)
                code, out = self.command("check")
                self.assertNotEqual(code, 0, out)
                self.assertIn("own outcome", out, out)
                code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
                self.assertNotEqual(code, 0, out)
                listed = self.followup_ask("operation.list-items", scope="all")
                self.assertEqual(listed.get("items"), [], listed)

    def test_ten_a_completed_call_does_not_promote_inactive_branch_dependencies(self):
        text = RENEWAL_CHOICE + (
            '\n[[steps]]\nid = "hold-note"\ntitle = "Record hold note"\n'
            'when-choice = "hold"\nneeds = ["hold-reply"]\n'
        )
        for name, body in (
            ("renewal.formula.toml", text),
            (
                "wrapper.formula.toml",
                'formula = "wrapper"\n[[steps]]\nid = "reply"\ntitle = "Handle reply"\nformula = "handle-renewal-reply"\n',
            ),
        ):
            with open(os.path.join(self.repo.path, name), "w", encoding="utf-8") as fh:
                fh.write(body)
        code, out = self.command("formula", "pour", "wrapper", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        call = poured["calls"][0]
        owner = call["stepId"]
        self.prepare({"prepare": call["stepIds"][0]}, "r1")
        self.select(owner, "send")
        self.completed_choice_fixture(owner, call["stepIds"][1])
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(RENEWAL_CHOICE)
        root, steps = self.prepared("consumer")
        self.assertEqual(
            self.followup_ask("operation.add-need", id=steps["prepare"], needs=owner)["status"],
            "completed",
        )
        run = self.run_read(root)
        self.assertTrue(run["choice"]["prerequisitesMet"], run)
        chosen = self.followup_ask(
            "operation.record-choice", id=root, outcome="send", basis=run["choice"]["basis"]
        )
        self.assertEqual(chosen["status"], "completed", chosen)

    def test_nine_closing_a_verification_source_reopens_selected_work(self):
        text = (
            RENEWAL_CHOICE.replace(
                "/drafts/{{ prepare-reply.draft-revision }}",
                "/drafts/{{ prepare-reply.draft-revision }}?policy={{ policy.revision }}",
            )
            + '\n[[steps]]\nid = "policy"\ntitle = "Record policy"\n[steps.claim]\nstatement = "Policy {{ revision }}"\n"revision:" = {}\n'
        )
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        prepare, send, _, _, policy = poured["stepIds"]
        self.assertEqual(self.command("claim", policy, "revision: p1")[0], 0)
        self.prepare({"prepare": prepare}, "r1")
        self.select(root, "send")
        self.assertEqual(self.command("close", send)[0], 0)
        before = self.run_read(root)["choice"]["basis"]
        closed = self.followup_ask("operation.close-item", id=policy)
        self.assertEqual(closed["status"], "completed", closed)
        self.assertNotIn(root, closed.get("closedIds") or [])
        read = self.run_read(root)
        self.assertNotEqual(read["choice"]["basis"], before)
        self.assertEqual(read["choice"]["status"], "stale")
        self.assertEqual(
            self.followup_ask("operation.show-item", id=send)["item"]["status"], "open"
        )
        self.assertEqual(
            self.followup_ask("operation.show-item", id=root)["item"]["status"], "open"
        )

    def test_nine_an_explicit_foreign_need_must_be_closed_even_if_unchosen(self):
        first, a = self.prepared("first")
        self.select(first, "hold")
        second, b = self.prepared("second")
        edge = self.followup_ask("operation.add-need", id=b["prepare"], needs=a["send"])
        self.assertEqual(edge["status"], "completed", edge)
        read = self.run_read(second)
        self.assertFalse(read["choice"]["prerequisitesMet"], read)
        chosen = self.followup_ask(
            "operation.record-choice", id=second, outcome="send", basis=read["choice"]["basis"]
        )
        self.assertNotEqual(chosen["status"], "completed", chosen)
        self.assertNotEqual(self.run_read(second)["choice"]["status"], "filled")

    def test_nine_a_close_never_reports_an_item_it_reopened_as_closed(self):
        root, steps = self.legacy_selected_evidence_run()
        values = self.followup_ask(
            "operation.record-values", id=steps["send"], values=[{"label": "proof", "text": "p1"}]
        )
        self.assertEqual(values["status"], "completed", values)
        self.select(root, "send")
        closed = self.followup_ask("operation.close-item", id=steps["send"])
        actual = self.followup_ask("operation.show-item", id=steps["send"])["item"]
        if actual["status"] != "closed":
            self.assertNotEqual(closed["status"], "completed", closed)
            self.assertNotIn(steps["send"], closed.get("closedIds") or [], closed)
        for ident in closed.get("closedIds") or []:
            self.assertEqual(
                self.followup_ask("operation.show-item", id=ident)["item"]["status"],
                "closed",
                closed,
            )

    def legacy_selected_evidence_run(self):
        # Simulate a persisted run authored before the cycle check. New
        # formulas must refuse it, while old runs still report close honestly.
        text = RENEWAL_CHOICE.replace(
            'when-choice = "send"',
            'when-choice = "send"\n[steps.claim]\nstatement = "Proof {{ proof }}"\n"proof:" = {}',
        )
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        root, steps = self.prepared()
        means = ["run:check {{ send-reply.proof }}"]
        module = load_module("legacy_choice_fixture")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            name, table = module.resolve_tracker({"root": self.repo.path})
            if name == "beads":
                row = module.beads_shown([root], self.repo.path)[root]
                code, out, err = module.beads_quiet(
                    ["update", root, "--metadata=" + module.beads_means(row, means)], self.repo.path
                )
                self.assertEqual(code, 0, out + err)
            elif name == "jira":
                adapter = table["operations"]["operation.show-item"].__globals__
                issue = adapter["held"](root)
                description = adapter["record"](issue).get("description")
                kept = adapter["keep_verify_using"](description, means)
                adapter["call"](
                    "PUT", adapter["of"](root), {"fields": {"description": adapter["adf"](kept)}}
                )
            else:
                conn = module.local_connect(self.repo.path)
                try:
                    conn.execute(
                        "UPDATE items SET verify_using = ? WHERE id = ?", (json.dumps(means), root)
                    )
                    conn.commit()
                finally:
                    conn.close()
        actual = self.followup_ask("operation.show-item", id=root)["item"].get("verifyUsing")
        self.assertEqual(actual, means, "The fixture must change the instructions actually read.")
        return root, steps

    def test_ten_an_adapter_refuses_outcome_dependent_evidence_before_writing(self):
        result = self.followup_ask(
            "operation.pour-steps",
            formulaRef="bad",
            title="Bad formula",
            choice={"options": ["send"], "needs": ["prepare"], "chooser": "human"},
            verifyUsing=["run:check {{ send.proof }}"],
            steps=[
                {"id": "prepare", "title": "Prepare"},
                {
                    "id": "send",
                    "title": "Send",
                    "whenChoice": "send",
                    "claim": {"statement": "Proof {{ proof }}", "slots": ["proof"]},
                },
            ],
        )
        self.assertEqual((result["status"], result.get("reason")), ("failed", "bad-choice"), result)
        self.assertEqual(self.followup_ask("operation.list-items", scope="all").get("items"), [])

    def nine_completed_consumers(self):
        first, a = self.prepared("first")
        self.select(first, "send")
        self.completed_choice_fixture(first, a["send"])
        second, b = self.pour()
        self.assertEqual(self.command("dep", "add", b["prepare"], a["send"])[0], 0)
        self.prepare(b, "second")
        self.select(second, "send")
        self.completed_choice_fixture(second, b["send"])
        needed = self.followup_ask("operation.create-item", title="New prerequisite")["item"]["id"]
        return first, a, second, b, needed

    def test_eleven_explicit_reopening_propagates_to_a_consuming_run(self):
        first, a = self.prepared("first")
        self.select(first, "send")
        self.completed_choice_fixture(first, a["send"])
        second, b = self.pour()
        self.assertEqual(self.command("dep", "add", b["prepare"], a["send"])[0], 0)
        self.prepare(b, "second")
        self.select(second, "send")
        self.completed_choice_fixture(second, b["send"])
        basis = self.run_read(first)["choice"]["basis"]
        code, out = self.command("choice", first, "--reopen", "--basis", basis)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.run_read(second)["choice"]["status"], "stale")
        self.assertEqual(
            self.followup_ask("operation.show-item", id=second)["item"]["status"], "open"
        )
        self.assertEqual(
            self.followup_ask("operation.show-item", id=b["send"])["item"]["status"], "open"
        )

    def test_eleven_invalidation_cascades_through_three_consuming_runs(self):
        made = self.followup_ask("operation.create-item", title="External preparation")
        external = made["item"]["id"]
        self.assertEqual(
            self.followup_ask("operation.close-item", id=external)["status"], "completed"
        )
        runs = []
        needed = external
        for name in ("a", "b", "c"):
            root, steps = self.pour()
            self.assertEqual(self.command("dep", "add", steps["prepare"], needed)[0], 0)
            self.prepare(steps, name)
            self.select(root, "send")
            self.completed_choice_fixture(root, steps["send"])
            runs.append((name, root, steps))
            needed = steps["send"]
        changed = self.followup_ask("operation.update-item", id=external, status="open")
        self.assertEqual(changed["status"], "completed", changed)
        for name, root, steps in runs:
            with self.subTest(run=name):
                read = self.run_read(root)
                self.assertEqual(read["choice"]["status"], "stale")
                self.assertEqual(
                    self.followup_ask("operation.show-item", id=root)["item"]["status"], "open"
                )
                self.assertEqual(
                    self.followup_ask("operation.show-item", id=steps["send"])["item"]["status"],
                    "open",
                )

    def test_eleven_adding_a_need_invalidates_completed_work_on_both_write_paths(self):
        for route in ("adapter", "cli"):
            with self.subTest(route=route):
                root, steps = self.prepared(route)
                self.select(root, "send")
                self.completed_choice_fixture(root, steps["send"])
                dependency = self.followup_ask(
                    "operation.create-item", title="New open dependency"
                )["item"]["id"]
                if route == "adapter":
                    result = self.followup_ask(
                        "operation.add-need", id=steps["prepare"], needs=dependency
                    )
                    self.assertEqual(result["status"], "completed", result)
                else:
                    code, out = self.command("dep", "add", steps["prepare"], dependency)
                    self.assertEqual(code, 0, out)
                self.assertEqual(self.run_read(root)["choice"]["status"], "stale")
                self.assertEqual(
                    self.followup_ask("operation.show-item", id=root)["item"]["status"], "open"
                )
                self.assertEqual(
                    self.followup_ask("operation.show-item", id=steps["send"])["item"]["status"],
                    "open",
                )

    def eleven_foreign_prerequisite(self):
        with open(
            os.path.join(self.repo.path, "foreign.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(
                'formula = "foreign"\n[[steps]]\nid = "called"\ntitle = "Foreign call"\nformula = "handle-renewal-reply"\n[[steps]]\nid = "independent"\ntitle = "Independent sibling"\n'
            )
        code, out = self.command("formula", "pour", "foreign", "--json")
        self.assertEqual(code, 0, out)
        foreign = json.loads(out)["rootId"]
        read = self.run_read(foreign)
        caller = next(c["item"] for c in read["calls"] if c["step"] == "called")
        own = {
            r["item"]["step"]: r["item"]["id"]
            for r in read["items"]
            if r["item"].get("within") == caller
        }
        sibling = next(
            r["item"]["id"] for r in read["items"] if r["item"].get("step") == "independent"
        )
        self.prepare({"prepare": own["prepare-reply"]}, "foreign-r1")
        self.select(caller, "send")
        self.completed_choice_fixture(caller, own["send-reply"])
        root, steps = self.pour()
        self.assertEqual(self.command("dep", "add", steps["prepare"], caller)[0], 0)
        self.prepare(steps, "consumer-r1")
        return root, sibling

    def test_eleven_a_foreign_call_has_the_same_ready_basis_on_read_and_write(self):
        root, _ = self.eleven_foreign_prerequisite()
        read = self.run_read(root)
        self.assertTrue(read["choice"]["prerequisitesMet"], read)
        code, out = self.command(
            "choice", root, "send", "--basis", read["choice"]["basis"], "--json"
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["choice"]["outcome"], "send")

    def test_eleven_a_foreign_independent_sibling_changes_neither_basis_nor_etag(self):
        root, sibling = self.eleven_foreign_prerequisite()
        before = self.run_read(root)
        self.assertEqual(
            self.command("update", sibling, "--title", "Renamed independent sibling")[0], 0
        )
        after = self.run_read(root)
        self.assertEqual(after["choice"], before["choice"])
        self.assertEqual(after["etag"], before["etag"])
        compared = self.followup_ask("operation.compare-what-was-read", etags=[before["etag"]])
        self.assertEqual(compared["status"], "completed", compared)

    def test_followup_ordinary_root_keeps_its_requested_status_beside_an_unrelated_choice(self):
        self.prepared()
        with open(
            os.path.join(self.repo.path, "ordinary.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write('formula = "ordinary"\n[[steps]]\nid = "work"\ntitle = "Work"\n')
        code, out = self.command("formula", "pour", "ordinary", "--json")
        self.assertEqual(code, 0, out)
        root = json.loads(out)["rootId"]
        updated = self.followup_ask("operation.update-item", id=root, status="in_progress")
        self.assertEqual(updated["status"], "completed", updated)
        actual = self.followup_ask("operation.show-item", id=root)["item"]
        self.assertEqual(actual["status"], "in_progress")
        self.assertEqual(updated["item"], actual)

    def followup_ask(self, operation, **fields):
        module = load_module("choice_followup_boundary")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            door = module.invoke_tracker if operation in module.TRACKER_DOOR else module.invoke
            return door(operation, dict(root=self.repo.path, **fields))

    def test_followup_external_reopen_invalidates_all_consuming_runs_only(self):
        code, out = self.command("create", "Shared external preflight", "--json")
        self.assertEqual(code, 0, out)
        external = json.loads(out)["id"]
        self.assertEqual(self.command("close", external)[0], 0)
        runs = []
        for name in ("first", "second", "independent"):
            root, steps = self.pour()
            if name != "independent":
                self.assertEqual(self.command("dep", "add", steps["prepare"], external)[0], 0)
            self.prepare(steps, name)
            self.select(root, "send")
            self.completed_choice_fixture(root, steps["send"])
            runs.append((name, root, steps, self.run_read(root)))
        self.assertEqual(self.command("update", external, "--status", "open")[0], 0)
        for name, root, steps, before in runs:
            with self.subTest(run=name):
                after = self.run_read(root)
                compared = self.followup_ask(
                    "operation.compare-what-was-read", etags=[before["etag"]]
                )
                root_item = self.followup_ask("operation.show-item", id=root)["item"]
                rows = {r["item"]["id"]: r["item"] for r in after["items"]}
                if name == "independent":
                    self.assertEqual(after["choice"], before["choice"])
                    self.assertEqual(compared["status"], "completed", compared)
                    self.assertEqual(root_item["status"], "closed")
                    self.assertEqual(rows[steps["send"]]["status"], "closed")
                else:
                    self.assertFalse(after["choice"]["prerequisitesMet"])
                    self.assertEqual(after["choice"]["status"], "stale")
                    self.assertEqual(root_item["status"], "open")
                    self.assertEqual(rows[steps["send"]]["status"], "open")
                    self.assertEqual(compared.get("reason"), "changed-since-read", compared)

    def test_followup_external_change_retires_a_run_etag_before_any_selection(self):
        code, out = self.command("create", "External preflight", "--json")
        self.assertEqual(code, 0, out)
        external = json.loads(out)["id"]
        self.assertEqual(self.command("close", external)[0], 0)
        root, steps = self.pour()
        self.assertEqual(self.command("dep", "add", steps["prepare"], external)[0], 0)
        self.prepare(steps, "r1")
        before = self.run_read(root)
        self.assertTrue(before["choice"]["prerequisitesMet"])
        self.assertEqual(self.command("update", external, "--status", "open")[0], 0)
        self.assertFalse(self.run_read(root)["choice"]["prerequisitesMet"])
        compared = self.followup_ask("operation.compare-what-was-read", etags=[before["etag"]])
        self.assertEqual(compared.get("reason"), "changed-since-read", compared)

    def test_followup_refused_update_keeps_a_filled_choice_and_its_revision(self):
        root, steps = self.prepared()
        self.select(root, "send")
        before = self.run_read(root)
        item = self.followup_ask("operation.show-item", id=steps["prepare"])["item"]
        refused = self.followup_ask(
            "operation.update-item", id=steps["prepare"], parent="nonexistent-99999"
        )
        self.assertEqual(refused["status"], "failed", refused)
        after = self.followup_ask("operation.show-item", id=steps["prepare"])["item"]
        self.assertEqual(after.get("revision"), item.get("revision"))
        self.assertEqual(self.run_read(root)["choice"], before["choice"])

    def test_review_repeating_a_close_preserves_a_filled_choice_and_completed_work(self):
        root, steps = self.prepared()
        chosen = self.select(root, "send")
        basis = chosen["choice"]["basis"]
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        for ident in (steps["prepare"], steps["send"]):
            code, out = self.command("close", ident)
            self.assertEqual(code, 0, out)
        after = self.run_read(root)
        self.assertEqual(after["choice"]["status"], "filled")
        self.assertEqual(after["choice"]["basis"], basis)
        rows = {r["item"]["id"]: r["item"] for r in after["items"]}
        self.assertEqual(rows[steps["send"]]["status"], "closed")

    def test_review_nested_siblings_keep_their_completed_work_and_basis(self):
        formulas = {
            "pair.formula.toml": 'formula = "pair"\n[[steps]]\nid = "a"\ntitle = "A"\nformula = "handle-renewal-reply"\n[[steps]]\nid = "b"\ntitle = "B"\nformula = "handle-renewal-reply"\n',
            "wrapper.formula.toml": 'formula = "wrapper"\n[[steps]]\nid = "inside"\ntitle = "Inside"\nformula = "pair"\n',
        }
        for name, text in formulas.items():
            with open(os.path.join(self.repo.path, name), "w", encoding="utf-8") as fh:
                fh.write(text)
        code, out = self.command("formula", "pour", "wrapper", "--json")
        self.assertEqual(code, 0, out)
        root = json.loads(out)["rootId"]
        run = self.run_read(root)
        calls = {
            c["step"]: c["item"] for c in run["calls"] if c["formula"] == "handle-renewal-reply"
        }
        steps = {
            name: {
                s["item"]["step"]: s["item"]["id"]
                for s in run["items"]
                if s["item"].get("within") == owner
            }
            for name, owner in calls.items()
        }
        for name in ("a", "b"):
            self.prepare({"prepare": steps[name]["prepare-reply"]}, name + "-r1")
        self.select(calls["b"], "send")
        self.completed_choice_fixture(calls["b"], steps["b"]["send-reply"])
        before = self.run_read(root)
        sibling = next(c for c in before["calls"] if c["item"] == calls["b"])
        self.select(calls["a"], "send")
        for reopening in (False, True):
            with self.subTest(reopening=reopening):
                if reopening:
                    own = next(
                        c["choice"] for c in self.run_read(root)["calls"] if c["item"] == calls["a"]
                    )
                    code, out = self.command(
                        "choice", calls["a"], "--reopen", "--basis", own["basis"]
                    )
                    self.assertEqual(code, 0, out)
                after = self.run_read(root)
                unchanged = next(c for c in after["calls"] if c["item"] == calls["b"])
                self.assertEqual(unchanged["choice"], sibling["choice"])
                items = {s["item"]["id"]: s["item"] for s in after["items"]}
                self.assertEqual(items[steps["b"]["prepare-reply"]]["status"], "closed")
                self.assertEqual(items[steps["b"]["send-reply"]]["status"], "closed")

    def test_review_verification_value_round_trip_never_restores_an_unselected_basis(self):
        text = RENEWAL_CHOICE.replace(
            "/drafts/{{ prepare-reply.draft-revision }}",
            "/drafts/{{ prepare-reply.draft-revision }}?policy={{ policy.revision }}",
        )
        text += '\n[[steps]]\nid = "policy"\ntitle = "Record policy"\n[steps.claim]\nstatement = "Policy {{ revision }}"\n"revision:" = {}\n'
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        self.prepare({"prepare": poured["stepIds"][0]}, "r1")
        policy = poured["stepIds"][-1]
        self.assertEqual(self.command("claim", policy, "revision: p1")[0], 0)
        basis = self.run_read(root)["choice"]["basis"]
        for value in ("p2", "p1"):
            self.assertEqual(self.command("claim", policy, "revision: " + value)[0], 0)
        self.assertNotEqual(self.run_read(root)["choice"]["basis"], basis)
        self.assertNotEqual(self.command("choice", root, "send", "--basis", basis)[0], 0)
        self.select(root, "send")

    def test_review_external_prerequisites_have_the_same_read_and_write_basis(self):
        root, steps = self.pour()
        code, out = self.command("create", "External preflight", "--json")
        self.assertEqual(code, 0, out)
        external = json.loads(out)["id"]
        self.assertEqual(self.command("dep", "add", steps["prepare"], external)[0], 0)
        self.assertEqual(self.command("close", external)[0], 0)
        self.prepare(steps, "r1")
        run = self.run_read(root)
        self.assertTrue(run["choice"]["prerequisitesMet"], run)
        self.assertIn(external, run["choice"]["prerequisiteItems"])
        self.assertNotIn(external, {s["item"]["id"] for s in run["items"]})
        code, out = self.command(
            "choice", root, "send", "--basis", run["choice"]["basis"], "--json"
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["choice"]["outcome"], "send")

    def test_review_live_edges_cannot_make_preparation_depend_on_its_choice(self):
        root, steps = self.pour()
        code, out = self.command("dep", "add", steps["prepare"], steps["send"])
        self.assertNotEqual(code, 0, out)
        items = {row["item"]["id"]: row["item"] for row in self.run_read(root)["items"]}
        self.assertNotIn(steps["send"], items[steps["prepare"]].get("needs") or [])
        module = load_module("review_choice_edge_boundary")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            refused = module.invoke_tracker(
                "operation.add-need",
                {"root": self.repo.path, "id": steps["prepare"], "needs": steps["send"]},
            )
        self.assertEqual((refused["status"], refused.get("reason")), ("failed", "cycle"), refused)
        self.prepare(steps, "r1")
        self.select(root, "send")

    def test_review_capture_refuses_a_detached_only_member_of_a_choice_run(self):
        text = 'formula = "detached-choice"\n[choice]\noptions = ["send"]\nneeds = []\nchooser = "human"\n[[steps]]\nid = "send"\ntitle = "Send"\nwhen-choice = "send"\n'
        with open(
            os.path.join(self.repo.path, "detached.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "detached-choice", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        self.assertEqual(self.command("update", poured["stepIds"][0], "--parent", "")[0], 0)
        self.assertTrue(self.run_read(poured["rootId"])["items"])
        code, out = self.command(
            "formula", "new", "Captured detached choice", "--from", poured["rootId"]
        )
        self.assertNotEqual(code, 0, out)
        self.assertIn("choices", out)
        self.assertFalse(
            os.path.exists(os.path.join(self.repo.path, "captured-detached-choice.formula.toml"))
        )

    def test_review_live_edges_count_the_choices_of_enclosing_calls(self):
        formulas = {
            "nested-cycle.formula.toml": 'formula = "nested-cycle"\n[choice]\noptions = ["send"]\nneeds = ["prepare"]\nchooser = "human"\n[[steps]]\nid = "prepare"\ntitle = "Prepare"\n[[steps]]\nid = "send"\ntitle = "Send"\nformula = "nested-leaf"\nwhen-choice = "send"\n',
            "nested-leaf.formula.toml": 'formula = "nested-leaf"\n[[steps]]\nid = "leaf"\ntitle = "Leaf"\n',
        }
        for name, text in formulas.items():
            with open(os.path.join(self.repo.path, name), "w", encoding="utf-8") as fh:
                fh.write(text)
        code, out = self.command("formula", "pour", "nested-cycle", "--json")
        self.assertEqual(code, 0, out)
        root = json.loads(out)["rootId"]
        rows = [r["item"] for r in self.run_read(root)["items"]]
        prepare = next(r["id"] for r in rows if r.get("step") == "prepare")
        leaf = next(r["id"] for r in rows if r.get("step") == "leaf")
        code, out = self.command("dep", "add", prepare, leaf)
        self.assertNotEqual(code, 0, out)
        module = load_module("review_nested_choice_boundary")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            refused = module.invoke_tracker(
                "operation.add-need", {"root": self.repo.path, "id": prepare, "needs": leaf}
            )
        self.assertEqual((refused["status"], refused.get("reason")), ("failed", "cycle"), refused)
        self.assertEqual(self.command("close", prepare)[0], 0)
        self.select(root, "send")

    repo: Any

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        self.repo.write("renewal.formula.toml", RENEWAL_CHOICE)
        code, out = self.repo.dotdiw("init", "--tracker", "local")
        self.assertEqual(code, 0, out)

    def command(self, *args):
        return self.repo.dotdiw(*args)

    def run_read(self, ident):
        code, out = self.command("choice", ident, "--json")
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def pour(self):
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        return poured["rootId"], dict(
            zip(("prepare", "send", "revise", "hold"), poured["stepIds"], strict=True)
        )

    def prepared(self, revision="r1"):
        root, steps = self.pour()
        self.prepare(steps, revision)
        return root, steps

    def prepare(self, steps, revision):
        for args in (
            ("claim", steps["prepare"], "draft-revision: " + revision),
            ("close", steps["prepare"]),
        ):
            code, out = self.command(*args)
            self.assertEqual(code, 0, out)

    def select(self, root, outcome):
        run = self.run_read(root)
        choice = (
            run["choice"]
            if run["root"] == root
            else next(c["choice"] for c in run["calls"] if c["item"] == root)
        )
        basis = choice["basis"]
        code, out = self.command("choice", root, outcome, "--basis", basis, "--json")
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def test_a_choice_waits_for_its_prerequisites_and_enables_only_the_selected_step(self):
        root, steps = self.pour()
        before = self.run_read(root)
        self.assertFalse(before["choice"]["prerequisitesMet"])
        self.assertEqual(
            [s["item"]["id"] for s in before["items"] if s["eligible"]], [steps["prepare"]]
        )
        code, out = self.command("choice", root, "send", "--basis", before["choice"]["basis"])
        self.assertNotEqual(code, 0, out)
        self.assertIn("prerequisites", out)
        self.prepare(steps, "r1")
        ready = self.run_read(root)
        self.assertTrue(ready["choice"]["prerequisitesMet"])
        self.assertEqual(ready["choice"]["status"], "open")
        self.assertIn("drafts/r1", ready["verifyUsing"][0])
        selected = self.select(root, "send")
        self.assertEqual(selected["choice"]["outcome"], "send")
        self.assertEqual(
            [s["item"]["id"] for s in selected["items"] if s["eligible"]], [steps["send"]]
        )
        self.assertEqual(
            {s["item"]["status"] for s in selected["items"] if s["item"]["id"] != steps["prepare"]},
            {"open"},
        )
        code, out = self.command("ready", "--json")
        self.assertEqual(code, 0, out)
        self.assertIn(steps["send"], {i["id"] for i in json.loads(out)})
        self.assertNotIn(steps["revise"], {i["id"] for i in json.loads(out)})

    def test_an_outcome_does_not_complete_its_step_and_unchosen_steps_are_not_completed(self):
        root, steps = self.prepared()
        self.select(root, "send")
        code, out = self.command("close", steps["hold"])
        self.assertNotEqual(code, 0, out)
        code, out = self.command("close", steps["send"])
        self.assertEqual(code, 0, out)
        code, out = self.command("show", root, "--json")
        self.assertEqual(code, 0, out)
        shown = json.loads(out)
        self.assertEqual((shown[0] if isinstance(shown, list) else shown)["status"], "closed")
        items = {s["item"]["id"]: s["item"] for s in self.run_read(root)["items"]}
        self.assertEqual(items[steps["send"]]["status"], "closed")
        self.assertEqual(items[steps["revise"]]["status"], "open")
        self.assertEqual(items[steps["hold"]]["status"], "open")

    def test_a_revised_draft_reopens_the_choice_in_the_same_run_and_rejects_the_old_basis(self):
        root, steps = self.prepared()
        old_basis = self.run_read(root)["choice"]["basis"]
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        self.assertEqual(self.command("update", steps["prepare"], "--status", "open")[0], 0)
        opened = self.run_read(root)
        self.assertFalse(opened["choice"]["prerequisitesMet"])
        self.assertEqual(opened["choice"]["status"], "stale")
        self.assertNotIn("outcome", opened["choice"])
        self.prepare(steps, "r2")
        new_basis = self.run_read(root)["choice"]["basis"]
        self.assertNotEqual(new_basis, old_basis)
        self.assertNotEqual(self.command("choice", root, "send", "--basis", old_basis)[0], 0)
        revised = self.select(root, "revise")
        self.assertEqual(revised["root"], root)
        self.assertIn("drafts/r2", revised["verifyUsing"][0])
        items = {s["item"]["id"]: s for s in revised["items"]}
        self.assertEqual(items[steps["send"]]["item"]["status"], "open")
        self.assertFalse(items[steps["send"]]["eligible"])
        self.assertTrue(items[steps["revise"]]["eligible"])

    def test_explicit_reopening_requires_a_new_check_basis(self):
        root, steps = self.prepared()
        chosen = self.select(root, "send")
        basis = chosen["choice"]["basis"]
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        code, out = self.command("choice", root, "--reopen", "--basis", basis, "--json")
        self.assertEqual(code, 0, out)
        opened = json.loads(out)
        self.assertNotIn("outcome", opened["choice"])
        self.assertFalse(opened["choice"]["prerequisitesMet"])
        self.assertNotEqual(opened["choice"]["basis"], basis)
        self.assertNotEqual(self.command("choice", root, "hold", "--basis", basis)[0], 0)
        self.prepare(steps, "r2")
        self.assertEqual(self.select(root, "hold")["choice"]["outcome"], "hold")

    def test_a_filled_choice_is_idempotent_and_cannot_be_silently_replaced(self):
        root, _ = self.prepared()
        chosen = self.select(root, "send")
        basis = chosen["choice"]["basis"]
        self.assertEqual(self.command("choice", root, "send", "--basis", basis)[0], 0)
        self.assertNotEqual(self.command("choice", root, "hold", "--basis", basis)[0], 0)
        self.assertEqual(self.run_read(root)["choice"]["outcome"], "send")

    def test_two_runs_keep_their_own_values_and_choices(self):
        one, first = self.prepared("one")
        two, second = self.prepared("two")
        self.select(one, "send")
        self.assertEqual(self.run_read(two)["choice"]["status"], "open")
        self.select(two, "hold")
        self.assertEqual(self.run_read(one)["choice"]["outcome"], "send")
        self.assertIn("drafts/one", self.run_read(one)["verifyUsing"][0])
        self.assertIn("drafts/two", self.run_read(two)["verifyUsing"][0])
        self.assertNotEqual(first, second)

    def test_a_matching_outcome_still_waits_for_ordinary_needs(self):
        text = RENEWAL_CHOICE.replace(
            'title = "Send the approved draft"',
            'title = "Send the approved draft"\nneeds = ["dispatch-check"]',
        )
        text += '\n[[steps]]\nid = "dispatch-check"\ntitle = "Check the dispatch channel"\n'
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        steps = dict(
            zip(("prepare", "send", "revise", "hold", "dispatch"), poured["stepIds"], strict=True)
        )
        self.prepare(steps, "r1")
        selected = self.select(root, "send")
        basis = selected["choice"]["basis"]
        self.assertFalse(
            next(s["eligible"] for s in selected["items"] if s["item"]["id"] == steps["send"])
        )
        self.assertNotEqual(self.command("close", steps["send"])[0], 0)
        self.assertEqual(self.command("close", steps["dispatch"])[0], 0)
        after = self.run_read(root)
        self.assertEqual(
            after["choice"]["basis"],
            basis,
            "unrelated progress does not withdraw the checked choice",
        )
        self.assertTrue(
            next(s["eligible"] for s in after["items"] if s["item"]["id"] == steps["send"])
        )

    def test_two_calls_keep_their_own_choices_and_revising_one_reopens_only_its_consumers(self):
        outer = """formula = "two-renewals"
description = "Handle two separate renewal replies before completing dispatch."
[[steps]]
id = "first"
title = "Handle the first renewal"
formula = "handle-renewal-reply"
[[steps]]
id = "second"
title = "Handle the second renewal"
formula = "handle-renewal-reply"
[[steps]]
id = "finish"
title = "Finish dispatch"
needs = ["first", "second"]
"""
        with open(os.path.join(self.repo.path, "outer.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(outer)
        code, out = self.command("formula", "pour", "two-renewals", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        first, second, finish = poured["stepIds"]
        initial = self.run_read(root)
        groups = {
            owner: {
                s["item"]["step"]: s["item"]["id"]
                for s in initial["items"]
                if s["item"].get("within") == owner
            }
            for owner in (first, second)
        }
        for owner, revision in ((first, "first-r1"), (second, "second-r1")):
            self.prepare({"prepare": groups[owner]["prepare-reply"]}, revision)
        self.select(first, "send")
        still_open = next(c for c in self.run_read(root)["calls"] if c["item"] == second)
        self.assertEqual(still_open["choice"]["status"], "open")
        self.select(second, "hold")
        for owner, step in ((first, "send-reply"), (second, "hold-reply")):
            self.completed_choice_fixture(owner, groups[owner][step])
        for call in self.run_read(root)["calls"]:
            self.assertEqual(call["status"], "closed", call)
        self.assertEqual(self.command("close", finish)[0], 0)
        code, out = self.command("update", groups[first]["prepare-reply"], "--status", "open")
        self.assertEqual(code, 0, out)
        self.prepare({"prepare": groups[first]["prepare-reply"]}, "first-r2")
        after = self.select(first, "revise")
        calls = {c["item"]: c for c in after["calls"]}
        self.assertEqual(
            calls[second]["status"], "closed", "revising one call does not redo an independent call"
        )
        self.assertEqual(calls[second]["choice"]["outcome"], "hold")
        self.assertIn("drafts/first-r2", calls[first]["verifyUsing"][0])
        finish_record = next(s for s in after["items"] if s["item"]["id"] == finish)
        self.assertEqual(finish_record["item"]["status"], "open")
        self.assertFalse(finish_record["eligible"])

    def test_every_resolved_verification_input_is_part_of_the_choice_basis(self):
        text = RENEWAL_CHOICE.replace(
            "/drafts/{{ prepare-reply.draft-revision }}",
            "/drafts/{{ prepare-reply.draft-revision }}?policy={{ policy.revision }}",
        )
        text += '\n[[steps]]\nid = "policy"\ntitle = "Record the current policy"\n[steps.claim]\nstatement = "Policy {{ revision }} applies."\n"revision:" = {}\n'
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        prepare, _, _, _, policy = poured["stepIds"]
        self.prepare({"prepare": prepare}, "r1")
        self.assertEqual(self.command("claim", policy, "revision: p1")[0], 0)
        chosen = self.select(root, "send")
        basis = chosen["choice"]["basis"]
        self.assertIn("?policy=p1", chosen["verifyUsing"][0])
        self.assertEqual(self.command("claim", policy, "revision: p2")[0], 0)
        changed = self.run_read(root)
        self.assertNotIn("outcome", changed["choice"])
        self.assertNotEqual(changed["choice"]["basis"], basis)
        self.assertIn("?policy=p2", changed["verifyUsing"][0])
        self.assertNotEqual(self.command("choice", root, "send", "--basis", basis)[0], 0)

    def test_an_outer_choice_gates_every_step_of_a_called_formula(self):
        with open(
            os.path.join(self.repo.path, "delivery.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(
                'formula = "deliver"\n[[steps]]\nid = "dispatch"\ntitle = "Dispatch the approved reply"\n'
            )
        text = RENEWAL_CHOICE.replace(
            'title = "Send the approved draft"',
            'title = "Send the approved draft"\nformula = "deliver"',
        )
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        root, steps = self.prepared()
        before = self.run_read(root)
        child = next(s for s in before["items"] if s["item"].get("within") == steps["send"])
        self.assertFalse(child["eligible"])
        self.assertNotEqual(self.command("close", child["item"]["id"])[0], 0)
        chosen = self.select(root, "send")
        self.assertTrue(
            next(s["eligible"] for s in chosen["items"] if s["item"]["id"] == child["item"]["id"])
        )
        self.assertEqual(self.command("close", child["item"]["id"])[0], 0)
        calls = {c["item"]: c for c in self.run_read(root)["calls"]}
        self.assertEqual(calls[steps["send"]]["status"], "closed")


class FormulaChoices(ChoiceScenario, unittest.TestCase):
    def test_disagreeing_step_values_leave_only_their_scoped_slot_open(self):
        self.check_disagreeing_step_values()

    def test_parent_only_create_retires_the_completed_choice(self):
        self.check_parent_only_create_retires_the_completed_choice()

    def test_identical_claim_retry_preserves_completed_work(self):
        self.check_identical_claim_retry_preserves_completed_work()

    def test_keyed_pour_validates_authored_ids_per_instance(self):
        self.check_keyed_pour_validates_authored_ids_per_instance()

    def test_learn_identifies_the_adapters_for_new_and_historical_choice_runs(self):
        code, output = self.command("learn")
        self.assertEqual(code, 0, output)
        words = " ".join(output.split())
        self.assertIn("Use Local or Jira for new choice runs without picks.", words)
        self.assertIn("Beads reports choices=false", words)
        self.assertIn(
            "An existing Beads choice can still be read, selected and explicitly reopened.", words
        )

    def test_an_independent_native_parent_stays_ready_after_the_first_choice_pour(self):
        ask = self.followup_ask
        parent = ask("operation.create-item", title="Independent task")["item"]["id"]
        child = ask("operation.create-item", title="Sign-off", parent=parent)["item"]["id"]

        def ready():
            return {i["id"] for i in ask("operation.ready-items")["items"]}

        self.assertIn(parent, ready())
        original = ask("operation.show-item", id=parent)["item"]
        self.pour()
        self.assertIn(parent, ready())
        self.assertEqual(ask("operation.show-item", id=parent)["item"], original)
        self.assertIn(child, ask("operation.close-item", id=parent)["blockedBy"])

    def test_read_and_ready_withhold_a_delivery_with_an_open_owned_step(self):
        self.check_owned_step_readiness()

    def test_shared_choice_prerequisites_are_evaluated_once_per_snapshot(self):
        self.check_shared_choice_graph(load_module("shared_choice_graph"))

    def test_a_migrated_chain_authenticates_the_original_upstream_vote(self):
        self.check_a_chain_of_historical_choices(load_module("local_chain_migration"))

    def test_beads_can_migrate_an_owner_absent_from_an_earlier_listing(self):
        beads = load_module("beads_partial_choice_inventory")
        for omitted, edit in (("b", False), ("c", False), ("b", True), ("c", True)):
            rows = self.historical_wrapper_rows()
            records = {key: beads.beads_record(row) for key, row in rows.items()}
            with (
                self.subTest(omitted=omitted, edit=edit),
                tempfile.TemporaryDirectory() as store,
                mock.patch.object(beads, "beads_env", return_value=store),
                mock.patch.object(
                    beads, "beads_quiet", return_value=(0, json.dumps(list(rows.values())), "")
                ) as native_query,
                mock.patch.object(
                    beads,
                    "beads_shown",
                    side_effect=lambda keys, root, inventory=rows: {
                        key: inventory[key] for key in keys
                    },
                ),
            ):
                _, error = beads.beads_choice_revision_ids(
                    store, {key: val for key, val in records.items() if key != omitted}
                )
                self.assertIsNone(error)
                if edit:
                    rows["s"].update(revision=rows["s"]["revision"] + 1, title="Edited delivery")
                    records["s"] = beads.beads_record(rows["s"])
                revs, error = beads.beads_choice_revision_ids(store, records)
                self.assertIsNone(error)
                graph = {key: beads.beads_record(row, revisions=revs) for key, row in rows.items()}
                for key in ("b", "z"):
                    view = beads.choice_in_records(graph[key], graph)
                    self.assertEqual(view["status"], "stale" if edit else "filled")
                    self.assertEqual(view.get("outcome"), None if edit else "send")
                native_query.assert_called_once_with(
                    ["query", 'id="*"', "--all", "-n", "0", "--json"], store
                )

    def test_an_adapter_reopen_barrier_cannot_authorize_a_branch(self):
        module = load_module("adapter_reopen_barrier")
        top = dict(
            id="root",
            kind="root",
            title="Release",
            status="open",
            whole=True,
            choice=dict(chooser="human", needs=["prepare"], options=["send", "hold"]),
            choiceNeeds=["p"],
        )
        prepare = dict(
            id="p", kind="task", title="Prepare", status="closed", run="root", step="prepare"
        )
        send = dict(
            id="s",
            kind="task",
            title="Deliver",
            status="open",
            run="root",
            step="deliver",
            whenChoice="send",
        )

        def read(operation, request):
            response: dict[str, Any] = dict(status="completed", summary="Read")
            if operation == "operation.show-item":
                response.update(item=top, children=[prepare, send])
            else:
                self.assertEqual(operation, "operation.list-items")
                response.update(items=[prepare, send], runRoot=top, choiceContext=[])
            module.hold_tracker_response(operation, "test-adapter", response)
            return response

        with mock.patch.object(module, "invoke_tracker", side_effect=read):
            for pending in (False, True):
                top["choiceRecords"] = [
                    dict(
                        key="1",
                        basis="v2:" + "0" * 64,
                        outcome="send",
                        requiresReopen=True,
                        pending=pending,
                    )
                ]
                run = module.ReadRun(dict(id="root", tracker="test-adapter"))["run"]
                self.assertNotEqual(run["choice"]["status"], "filled")
                self.assertNotIn("outcome", run["choice"])
                self.assertFalse(
                    next(i["eligible"] for i in run["items"] if i["item"]["id"] == "s")
                )

    def test_beads_authenticates_the_same_inventory_across_exact_reads_and_retries(self):
        beads = load_module("beads_migration_race")
        for change in ("title", "metadata", "after-failed-read"):
            interrupted = change == "after-failed-read"
            rows = self.historical_wrapper_rows()
            # Native query does not expose the revision that exact show returns.
            inventory = json.dumps(
                [{k: v for k, v in row.items() if k != "revision"} for row in rows.values()]
            )
            records = {key: beads.beads_record(row) for key, row in rows.items()}
            edited = dict(rows["s"], title="Edited delivery", revision=2)
            if change == "metadata":
                edited = dict(
                    rows["s"], metadata=dict(rows["s"]["metadata"], audit="new"), revision=2
                )
            with (
                self.subTest(change=change),
                tempfile.TemporaryDirectory() as store,
                mock.patch.object(beads, "beads_env", return_value=store),
                mock.patch.object(beads, "beads_quiet", return_value=(0, inventory, "")) as query,
                mock.patch.object(beads, "beads_shown") as exact,
            ):
                if interrupted:
                    exact.return_value = None
                    _, error = beads.beads_choice_revision_ids(store, records)
                    self.assertEqual(error["reason"], "adapter-failed")
                rows["s"] = edited
                if interrupted:
                    query.return_value = (0, json.dumps(list(rows.values())), "")
                exact.return_value = rows
                versions, error = beads.beads_choice_revision_ids(store, records)
                self.assertIsNone(error)
                graph = {
                    key: beads.beads_record(row, revisions=versions) for key, row in rows.items()
                }
                self.assertEqual(beads.choice_in_records(graph["c"], graph).get("outcome"), "send")
                for key in ("b", "z"):
                    self.assertEqual(beads.choice_in_records(graph[key], graph)["status"], "stale")

    def test_beads_uses_all_saved_revisions_to_authenticate_the_native_inventory(self):
        beads = load_module("beads_migration_baseline")
        rows = self.historical_wrapper_rows()
        # The previous native writer signed these votes with p and q at their legacy revisions.
        for key, signature in (
            ("c", "v2:d5b8c7e1274ceb4d808e3adb5fb461bfeefed8844a76b77c43b83e06caadb185"),
            ("b", "v2:4831f6f9a068058e1a9663c9b60456672b4a902e88e59191b71d9f405749a867"),
        ):
            rows[key]["metadata"][beads.BEADS_CHOICE + "00001"]["basis"] = signature
        records = {key: beads.beads_record(row) for key, row in rows.items()}
        for omitted in ("b", "c"):
            with (
                self.subTest(omitted=omitted),
                tempfile.TemporaryDirectory() as store,
                mock.patch.object(beads, "beads_env", return_value=store),
                mock.patch.object(
                    beads, "beads_quiet", return_value=(0, json.dumps(list(rows.values())), "")
                ),
                mock.patch.object(beads, "beads_shown", return_value=rows),
            ):
                with open(os.path.join(store, "dotdiw-legacy-choice-revisions.json"), "w") as f:
                    json.dump({"p": "1", "q": "1"}, f)
                # Include only the original two votes in the first partial inventory.
                _, error = beads.beads_choice_revision_ids(
                    store, {k: v for k, v in records.items() if k not in (omitted, "z", "zq")}
                )
                self.assertIsNone(error)
                versions, error = beads.beads_choice_revision_ids(store, records)
                self.assertIsNone(error)
                graph = {
                    key: beads.beads_record(row, revisions=versions) for key, row in rows.items()
                }
                self.assertEqual(beads.choice_in_records(graph["b"], graph).get("outcome"), "send")

    def test_first_upgrade_read_reports_a_busy_store_and_can_be_retried(self):
        root, _ = self.pour()
        local = load_module("local_busy_choice_upgrade")
        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            contextlib.closing(
                sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
            ) as conn,
            mock.patch.object(local, "LOCAL_WAIT_SECONDS", 0.02),
        ):
            conn.execute("DELETE FROM meta WHERE key='required-work-basis'")
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            request = {"root": self.repo.path, "id": root}
            answer = local.local_show(request)
            self.assertEqual((answer["status"], answer["reason"]), ("failed", "adapter-failed"))
            conn.rollback()
            self.assertEqual(local.local_show(request)["status"], "completed")

    def test_existing_indirect_decisions_survive_only_the_verified_revision(self):
        self.check_persisted_indirect_decision(load_module("earlier_choice_graph"))

    def test_upgrading_binds_a_preserved_wrapper_vote_to_its_verified_work_once(self):
        owner, delivery, source = self.prepare_wrapper_consumer()
        adapter = load_module("local_wrapper_migration")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            with contextlib.closing(adapter.local_connect(self.repo.path)) as conn, conn:
                # The preceding Local writer did not have relationship revisions.
                legacy_graph = {
                    key: {
                        name: value
                        for name, value in item.items()
                        if name not in ("parentRevision", "dependencyRevision", "childRevision")
                    }
                    for key, item in adapter.local_choice_records(conn).items()
                }
                vote = self.previous_wrapper_vote(adapter, legacy_graph, owner)
                conn.execute(
                    "UPDATE items SET choice_records = ? WHERE id = ?", (json.dumps([vote]), owner)
                )
                conn.execute("DELETE FROM meta WHERE key = 'required-work-basis'")
        self.assertEqual(self.run_read(owner)["choice"].get("outcome"), "send")
        self.assertEqual(self.command("update", source, "--title", "Revised delivery")[0], 0)
        self.assertEqual(self.run_read(owner)["choice"]["status"], "stale")
        self.assertNotEqual(self.command("close", delivery)[0], 0)

    def test_native_edit_retires_the_consumers_choice_basis(self):
        def edit(key):
            with (
                contextlib.closing(
                    sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
                ) as conn,
                conn,
            ):
                conn.execute("UPDATE items SET title = ? WHERE id = ?", ("Revised evidence", key))

        self.check_native_upstream_edit(edit)

    def test_six_static_proof_skips_source_discovery(self):
        self.six_static_basis(load_module("static_local_basis"))

    def test_eight_completed_legacy_run_survives_upgrade_then_invalidates(self):
        module = load_module("eight_old_local_run")
        with open(
            os.path.join(HERE, "measurements", "fixtures", "choice-local-97aecff.json"),
            encoding="utf-8",
        ) as fh:
            legacy = json.load(fh)
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            conn = module.local_connect(self.repo.path)
            try:
                with conn:
                    columns = module.local_columns(conn)
                    for key in legacy["items"][0]:
                        if key not in columns:
                            conn.execute("ALTER TABLE items ADD COLUMN " + key + " TEXT")
                    for row in sorted(legacy["items"], key=lambda r: r["parent"] is not None):
                        conn.execute(
                            "INSERT INTO items ("
                            + ", ".join(row)
                            + ") VALUES ("
                            + ", ".join("?" for _ in row)
                            + ")",
                            list(row.values()),
                        )
            finally:
                conn.close()
        root, prepare, send = (legacy[k] for k in ("root", "prepare", "send"))
        read = self.run_read(root)["choice"]
        self.assertEqual((read["status"], read.get("outcome")), ("filled", "send"))
        self.assertEqual(
            self.followup_ask("operation.show-item", id=send)["item"]["status"], "closed"
        )
        original = next(item["title"] for item in legacy["items"] if item["id"] == prepare)
        for title in ("Revised preparation", original):
            self.assertEqual(
                self.followup_ask("operation.update-item", id=prepare, title=title)["status"],
                "completed",
            )
            self.assertEqual(self.run_read(root)["choice"]["status"], "stale")

    def test_eight_a_source_record_is_hashed_once_for_all_its_slots(self):
        module = load_module("eight_source_size")
        original = module.hashlib.sha256

        def size(count):
            names = ["slot-" + str(n) for n in range(count)]
            owner = {
                "id": "root",
                "choice": {"chooser": "human", "options": ["send"], "needs": []},
                "verifyUsing": [" ".join("{{ proof." + n + " }}" for n in names)],
            }
            source = {
                "id": "proof-id",
                "run": "root",
                "step": "proof",
                "values": [{"label": n, "text": "recorded"} for n in names],
            }
            with mock.patch.object(module.hashlib, "sha256", wraps=original) as hashed:
                module.choice_in_records(owner, {"root": owner, "proof-id": source})
            return sum(len(call.args[0]) for call in hashed.call_args_list)

        self.assertLess(size(400), size(200) * 2.5)

    def test_ten_provider_forms_refuse_the_same_verification_cycle(self):
        module = load_module("ten_provider_evidence")
        structured = {
            "description": "Handle a reply.",
            "verifyUsing": ["run:check {{ send.proof }}"],
            "choice": {"options": ["send", "hold"], "needs": ["prepare"], "chooser": "human"},
            "steps": [
                {"id": "prepare", "title": "Prepare"},
                {
                    "id": "send",
                    "title": "Send",
                    "whenChoice": "send",
                    "claim": {"statement": "Proof {{ proof }}", "slots": ["proof"]},
                },
            ],
        }
        plain = {
            "description": "Handle a reply.\n\nChoice:\nOptions: send, hold\nNeeds: prepare\nChooser: human\n\nVerify using:\n- run:check {{ send.proof }}",
            "steps": [
                {"title": "Prepare", "description": "Step ID: prepare"},
                {
                    "title": "Send",
                    "description": "Step ID: send\nWhen choice: send\n\nClaim:\nProof {{ proof }}\nproof:",
                },
            ],
        }
        for body in (structured, plain):
            with self.subTest(plain=body is plain):
                with self.assertRaisesRegex(ValueError, "own outcome"):
                    module.formula_body({"formula": body})

    def test_eleven_closing_a_verification_source_reopens_the_selected_work(self):
        text = (
            RENEWAL_CHOICE.replace(
                "/drafts/{{ prepare-reply.draft-revision }}",
                "/drafts/{{ prepare-reply.draft-revision }}?policy={{ policy.revision }}",
            )
            + '\n[[steps]]\nid = "policy"\ntitle = "Record policy"\n[steps.claim]\nstatement = "Policy {{ revision }}"\n"revision:" = {}\n'
        )
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        prepare, send, _, _, policy = poured["stepIds"]
        self.assertEqual(self.command("claim", policy, "revision: p1")[0], 0)
        self.prepare({"prepare": prepare}, "r1")
        self.select(root, "send")
        self.assertEqual(self.command("close", send)[0], 0)
        before = self.run_read(root)["choice"]["basis"]
        closed = self.followup_ask("operation.close-item", id=policy)
        self.assertEqual(closed["status"], "completed", closed)
        self.assertNotIn(root, closed.get("closedIds") or [])
        read = self.run_read(root)
        self.assertNotEqual(read["choice"]["basis"], before)
        self.assertEqual(read["choice"]["status"], "stale")
        self.assertEqual(
            self.followup_ask("operation.show-item", id=send)["item"]["status"], "open"
        )
        self.assertEqual(
            self.followup_ask("operation.show-item", id=root)["item"]["status"], "open"
        )

    def test_followup_repeating_an_existing_need_preserves_a_completed_run(self):
        root, steps = self.pour()
        code, out = self.command("create", "External preflight", "--json")
        self.assertEqual(code, 0, out)
        external = json.loads(out)["id"]
        self.assertEqual(self.command("close", external)[0], 0)
        self.assertEqual(self.command("dep", "add", steps["prepare"], external)[0], 0)
        self.prepare(steps, "r1")
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        before = self.run_read(root)
        self.assertEqual(self.command("dep", "add", steps["prepare"], external)[0], 0)
        self.assertEqual(self.run_read(root), before)
        self.assertEqual(
            self.followup_ask("operation.show-item", id=root)["item"]["status"], "closed"
        )

    def test_review_reopening_before_the_first_selection_changes_a_frozen_clock_basis(self):
        module = load_module("choice_before_selection")
        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "local_now", return_value="2026-11-25T01:00:00Z"),
        ):

            def ask(operation, **fields):
                return module.invoke_tracker(
                    "operation." + operation, dict(root=self.repo.path, tracker="local", **fields)
                )

            for legacy in (False, True):
                with self.subTest(legacy=legacy):
                    poured = ask(
                        "pour-steps",
                        formulaRef="first-round",
                        title="First round",
                        choice={"options": ["send"], "needs": ["prepare"], "chooser": "human"},
                        steps=[
                            {"id": "prepare", "title": "Prepare"},
                            {"id": "send", "title": "Send", "whenChoice": "send"},
                        ],
                    )
                    self.assertEqual(poured["status"], "completed", poured)
                    if legacy:
                        conn = module.local_connect(self.repo.path)
                        try:
                            with conn:
                                conn.execute("ALTER TABLE items DROP COLUMN revision")
                        finally:
                            conn.close()
                    root, prepare = poured["rootId"], poured["stepIds"][0]
                    self.assertEqual(ask("close-item", id=prepare)["status"], "completed")

                    def read(root=root):
                        return module.invoke(
                            "operation.read-run",
                            {"root": self.repo.path, "tracker": "local", "id": root},
                        )["run"]["choice"]

                    basis = read()["basis"]
                    self.assertEqual(
                        ask("update-item", id=prepare, status="open")["status"], "completed"
                    )
                    self.assertEqual(ask("close-item", id=prepare)["status"], "completed")
                    self.assertNotEqual(read()["basis"], basis)
                    self.assertEqual(
                        ask("record-choice", id=root, basis=basis, outcome="send")["reason"],
                        "changed-since-read",
                    )

    def test_review_ready_reads_history_once_instead_of_once_per_choice(self):
        module = load_module("choice_ready_scale")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):

            def ask(operation, **fields):
                return module.invoke_tracker(
                    "operation." + operation, dict(root=self.repo.path, tracker="local", **fields)
                )

            for number in range(40):
                poured = ask(
                    "pour-steps",
                    formulaRef="ready-scale",
                    title="Ready %d" % number,
                    choice={"options": ["send", "hold"], "needs": [], "chooser": "human"},
                    steps=[
                        {"id": "send", "title": "Send", "whenChoice": "send"},
                        {"id": "hold", "title": "Hold", "whenChoice": "hold"},
                    ],
                )
                root = poured["rootId"]
                every = {i["id"]: i for i in ask("list-items", scope="all")["items"]}
                self.assertEqual(
                    ask(
                        "record-choice",
                        id=root,
                        basis=module.choice_in_records(every[root], every)["basis"],
                        outcome="send",
                    )["status"],
                    "completed",
                )
            with mock.patch.object(module, "local_record", wraps=module.local_record) as reads:
                before = ask("ready-items")
                initial = reads.call_count
            conn = module.local_connect(self.repo.path)
            try:
                with conn:
                    conn.executemany(
                        "INSERT INTO items (id,title,kind,status,priority,created_at,updated_at) VALUES (?,?,'task','closed',2,?,?)",
                        [
                            ("history-%d" % i, "Old", "2026-01-01", "2026-01-01")
                            for i in range(2000)
                        ],
                    )
            finally:
                conn.close()
            with mock.patch.object(module, "local_record", wraps=module.local_record) as reads:
                after = ask("ready-items")
                expanded = reads.call_count
            self.assertEqual(len(after["items"]), 40)
            self.assertEqual([i["id"] for i in after["items"]], [i["id"] for i in before["items"]])
            self.assertLessEqual(expanded, initial + 4000, (initial, expanded))

    def test_reopened_preparation_never_revives_an_old_selection_even_with_the_same_timestamp(self):
        module = load_module("choice_round_identity", DOTDIW)

        def ask(operation, **fields):
            return module.invoke_tracker(
                "operation." + operation, dict(root=self.repo.path, tracker="local", **fields)
            )

        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "local_now", return_value="2026-11-25T01:00:00Z"),
        ):
            poured = ask(
                "pour-steps",
                formulaRef="same-values",
                title="same-values",
                choice={"options": ["send"], "needs": ["prepare"], "chooser": "human"},
                steps=[
                    {"id": "prepare", "title": "Prepare"},
                    {"id": "send", "title": "Send", "whenChoice": "send"},
                ],
            )
            self.assertEqual(poured["status"], "completed", poured)
            root = poured["rootId"]
            prepare, _ = poured["stepIds"]
            self.assertEqual(ask("close-item", id=prepare)["status"], "completed")

            def read():
                return module.invoke(
                    "operation.read-run", {"root": self.repo.path, "tracker": "local", "id": root}
                )["run"]["choice"]

            basis = read()["basis"]
            self.assertEqual(
                ask("record-choice", id=root, basis=basis, outcome="send")["status"], "completed"
            )
            self.assertEqual(ask("update-item", id=prepare, status="open")["status"], "completed")
            self.assertEqual(ask("close-item", id=prepare)["status"], "completed")
            votes = ask("show-item", id=root)["item"]["choiceRecords"]
            approved = next(vote for vote in votes if vote.get("outcome") == "send")
            self.assertTrue(
                any(vote.get("reopen") and vote["key"] > approved["key"] for vote in votes)
            )
            self.assertTrue(read()["prerequisitesMet"])
            self.assertNotIn("outcome", read())
            self.assertNotEqual(read()["basis"], basis)
            self.assertEqual(
                ask("record-choice", id=root, basis=basis, outcome="send")["reason"],
                "changed-since-read",
            )

    def test_the_discovery_witness_does_not_attest_choice_completion(self):
        self.repo.env["DOTDIW_WITNESS"] = "1"
        text = RENEWAL_CHOICE.split('[[steps]]\nid = "revise-reply"', 1)[0]
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        self.assertEqual(self.command("create", "Handle a renewal reply")[0], 0)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        steps = dict(zip(("prepare", "send"), poured["stepIds"], strict=True))
        self.prepare(steps, "r1")
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        with open(os.path.join(self.repo.workspace(), "witness.jsonl"), encoding="utf-8") as fh:
            events = [json.loads(line) for line in fh]
        poured = next(
            e for e in events if e.get("moleculeId") == root and e["label"] == "procedure_poured"
        )
        closed = next(
            e for e in events if e.get("moleculeId") == root and e["label"] == "molecule_closed"
        )
        self.assertTrue(poured["conditional"])
        self.assertTrue(closed["conditional"])
        self.assertTrue(closed["everyStepClosed"])

    def test_formula_capture_refuses_to_drop_a_runs_choice_rules(self):
        root, _ = self.prepared()
        code, out = self.command("formula", "new", "Captured renewal", "--from", root)
        self.assertNotEqual(code, 0, out)
        self.assertIn("choices", out)
        self.assertFalse(
            os.path.exists(os.path.join(self.repo.path, "captured-renewal.formula.toml"))
        )

    def test_migration_refuses_choice_runs_before_opening_the_target(self):
        root, _ = self.prepared()
        self.select(root, "send")
        module = load_module("choice_migration", DOTDIW)
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            module.register_tracker(
                "target", dict(module.LOCAL, info=dict(module.LOCAL["info"], name="target"))
            )
            real = module.invoke_tracker
            calls = []

            def watched(operation, request):
                calls.append((operation, request.get("tracker")))
                return real(operation, request)

            with mock.patch.object(module, "invoke_tracker", watched):
                answer = module.invoke(
                    "operation.migrate-workspace",
                    {"root": self.repo.path, "fromTracker": "local", "toTracker": "target"},
                )
        self.assertEqual(answer["reason"], "choice-unsupported", answer)
        self.assertEqual(answer["moved"], 0)
        self.assertFalse(any(tracker == "target" for _, tracker in calls), calls)

    def test_an_older_adapter_keeps_ordinary_pours_and_refuses_choices_before_writing(self):
        module = load_module("choice_compatibility", DOTDIW)
        info = dict(module.LOCAL["info"], name="old")
        info.pop("choices")
        operations = dict(module.LOCAL["operations"])
        del operations["operation.record-choice"]
        module.register_tracker("old", dict(module.LOCAL, info=info, operations=operations))
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            ordinary = module.invoke_tracker(
                "operation.pour-steps",
                {
                    "root": self.repo.path,
                    "tracker": "old",
                    "title": "ordinary",
                    "formulaRef": "ordinary",
                    "steps": [{"id": "work", "title": "Work"}],
                },
            )
            self.assertEqual(ordinary["status"], "completed", ordinary)
            before = module.invoke_tracker(
                "operation.list-items", {"root": self.repo.path, "tracker": "old", "scope": "all"}
            )["items"]
            choice = {"options": ["send"], "needs": [], "chooser": "human"}
            raw = module.invoke_tracker(
                "operation.pour-steps",
                {
                    "root": self.repo.path,
                    "tracker": "old",
                    "title": "choice",
                    "formulaRef": "choice",
                    "choice": choice,
                    "steps": [{"id": "work", "title": "Work", "whenChoice": "send"}],
                },
            )
            self.assertEqual(raw["reason"], "choice-unsupported", raw)
            resolved = module.invoke(
                "operation.pour-procedure",
                {"root": self.repo.path, "tracker": "old", "ident": "handle-renewal-reply"},
            )
            self.assertEqual(resolved["reason"], "choice-unsupported", resolved)
            after = module.invoke_tracker(
                "operation.list-items", {"root": self.repo.path, "tracker": "old", "scope": "all"}
            )["items"]
            self.assertEqual(before, after)
            unsupported = module.invoke_tracker(
                "operation.record-choice",
                {
                    "root": self.repo.path,
                    "tracker": "old",
                    "id": ordinary["rootId"],
                    "basis": "none",
                    "outcome": "send",
                },
            )
            self.assertEqual(unsupported["reason"], "unsupported", unsupported)

    def test_invalid_choice_declarations_are_refused_before_the_tracker_writes(self):
        variants = [
            RENEWAL_CHOICE.replace('["send", "revise", "hold"]', "[]"),
            RENEWAL_CHOICE.replace('["send", "revise", "hold"]', '["send", "send"]'),
            RENEWAL_CHOICE.replace('chooser = "human"', 'chooser = "automatic"'),
            RENEWAL_CHOICE.replace('needs = ["prepare-reply"]', 'needs = ["missing"]'),
            RENEWAL_CHOICE.replace('needs = ["prepare-reply"]', 'needs = ["send-reply"]'),
            RENEWAL_CHOICE.replace('when-choice = "send"', 'when-choice = "unknown"'),
            RENEWAL_CHOICE.replace(
                '[choice]\noptions = ["send", "revise", "hold"]\nneeds = ["prepare-reply"]\nchooser = "human"\n',
                "",
            ),
        ]
        for text in variants:
            with self.subTest(text=text):
                with open(
                    os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
                ) as fh:
                    fh.write(text)
                module = load_module("choice_declaration_boundary", DOTDIW)
                with mock.patch.dict(os.environ, self.repo.env, clear=True):
                    resolved = module.invoke(
                        "operation.resolve-formula",
                        {"root": self.repo.path, "ident": "handle-renewal-reply"},
                    )
                self.assertEqual(resolved.get("reason"), "bad-choice", resolved)
                code, out = self.command("formula", "pour", "handle-renewal-reply")
                self.assertNotEqual(code, 0, out)
                self.assertIn("choice", out.lower())
                code, out = self.command("list", "--all", "--json")
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out), [], "an invalid choice leaves no partial run")

    def test_a_directory_provider_preserves_the_choice_and_its_step_conditions(self):
        store = tempfile.mkdtemp(prefix="dotdiw-choice-store-")
        self.addCleanup(shutil.rmtree, store, True)
        with open(os.path.join(store, "renewal.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(RENEWAL_CHOICE)
        code, out = self.command(
            "formula", "provider", "register", "renewals", "directory", "--at", store
        )
        self.assertEqual(code, 0, out)
        code, out = self.command("formula", "pour", "handle-renewal-reply-renewals", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        prepare, send, _, _ = poured["stepIds"]
        self.prepare({"prepare": prepare}, "provider-r1")
        selected = self.select(root, "send")
        self.assertEqual(selected["choice"]["options"], ["send", "revise", "hold"])
        self.assertEqual([s["item"]["id"] for s in selected["items"] if s["eligible"]], [send])

        code, out = self.command("formula", "show", "handle-renewal-reply-renewals")
        self.assertEqual(code, 0, out)
        exported = json.loads(out)
        self.assertEqual(
            exported["choice"],
            {"options": ["send", "revise", "hold"], "needs": ["prepare-reply"], "chooser": "human"},
        )
        self.assertEqual(exported["steps"][1]["when-choice"], "send")
        with open(
            os.path.join(self.repo.path, "exported.formula.json"), "w", encoding="utf-8"
        ) as fh:
            json.dump(exported, fh)
        code, out = self.command("formula", "pour", "./exported.formula.json", "--json")
        self.assertEqual(code, 0, out)
        copied = json.loads(out)
        self.prepare({"prepare": copied["stepIds"][0]}, "export-r2")
        copy = self.select(copied["rootId"], "hold")
        self.assertEqual(
            [s["item"]["id"] for s in copy["items"] if s["eligible"]], [copied["stepIds"][3]]
        )

    def test_provider_descriptions_and_structured_fields_preserve_the_same_choice(self):
        module = load_module("choice_provider_formats", DOTDIW)
        structured = {
            "description": "Handle a renewal reply.",
            "verifyUsing": [],
            "choice": {"options": ["send", "hold"], "needs": ["prepare"], "chooser": "human"},
            "steps": [
                {"id": "prepare", "title": "Prepare"},
                {"id": "send", "title": "Send", "whenChoice": "send"},
            ],
        }
        plain = {
            "description": "Handle a renewal reply.\n\nChoice:\nOptions: send, hold\nNeeds: prepare\nChooser: human",
            "steps": [
                {"title": "Prepare", "description": "Step ID: prepare"},
                {"title": "Send", "description": "Step ID: send\nWhen choice: send"},
            ],
        }
        left = module.formula_body({"formula": structured})
        right = module.formula_body({"formula": plain})
        self.assertEqual(left["choice"], right["choice"])
        self.assertEqual(left["steps"], right["steps"])

    def test_computed_eligibility_does_not_change_a_stored_item_etag(self):
        root, _ = self.prepared()
        run = self.select(root, "send")
        for step in run["items"]:
            code, out = self.command("show", step["item"]["id"], "--json")
            self.assertEqual(code, 0, out)
            self.assertEqual(step["item"]["etag"], json.loads(out)["etag"])

    def test_human_ai_and_map_are_declarations_of_the_external_chooser(self):
        for chooser in ("human", "ai", "map"):
            with self.subTest(chooser=chooser):
                with open(
                    os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
                ) as fh:
                    fh.write(
                        RENEWAL_CHOICE.replace('chooser = "human"', 'chooser = "%s"' % chooser)
                    )
                root, _ = self.prepared()
                self.assertEqual(self.run_read(root)["choice"]["chooser"], chooser)
                self.assertNotIn("outcome", self.run_read(root)["choice"])
                self.assertEqual(self.select(root, "hold")["choice"]["outcome"], "hold")


class FormulaPickAuthoring(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        code, out = self.repo.dotdiw("init", "--prefix", "pick")
        self.assertEqual(code, 0, out)

    def test_invalid_picks_fail_before_any_work_is_allocated(self):
        for pick in ('pick = " "', "pick = 5", 'pick = "Check"\nwhen-choice = "send"'):
            with self.subTest(pick=pick):
                self.repo.write(
                    "review.formula-picks.toml", 'formula = "review"\n[[steps]]\n' + pick
                )
                code, out = self.repo.dotdiw("formula", "pour", "review", "--json")
                self.assertNotEqual(code, 0, out)
                self.assertIn("pick must be its sole field and contain nonblank text", out)
        code, out = self.repo.dotdiw("list", "--all", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), [])

    def test_check_requires_a_pick_formula_to_be_hidden_from_legacy_discovery(self):
        self.repo.write("review.formula.toml", 'formula = "review"\n[[steps]]\npick = "Check"')
        code, out = self.repo.dotdiw("check")
        self.assertNotEqual(code, 0, out)
        self.assertIn("publish inline picks as .formula-picks.toml or .formula-picks.json", out)

    def test_a_provider_round_trips_both_picks_in_order(self):
        with tempfile.TemporaryDirectory(prefix="dotdiw-pick-provider-") as store:
            with open(os.path.join(store, "review.formula-picks.toml"), "w", encoding="utf-8") as f:
                f.write("""formula = "review"
[[steps]]
pick = "Check"
[[steps]]
id = "@pick:1"
title = "Read the request"
[[steps]]
pick = "Check"
""")
            code, out = self.repo.dotdiw(
                "formula", "provider", "register", "reviews", "directory", "--at", store
            )
            self.assertEqual(code, 0, out)
            code, out = self.repo.dotdiw("formula", "show", "review-reviews")
            self.assertEqual(code, 0, out)
            export = json.loads(out)
            self.assertEqual(export["steps"][::2], [{"pick": "Check"}, {"pick": "Check"}])
            self.assertEqual(export["steps"][1]["id"], "@pick:1")
            self.repo.write("review.formula-picks.json", json.dumps(export))
            code, out = self.repo.dotdiw("formula", "show", "./review.formula-picks.json")
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out), export)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "Beads is required for the unsupported tracker control")
    def test_unsupported_picks_inside_a_call_refuse_the_whole_pour(self):
        self.repo.write(
            "inside.formula-picks.toml", 'formula = "inside"\n[[steps]]\npick = "Check"'
        )
        self.repo.write(
            "outside.formula.toml",
            'formula = "outside"\n[[steps]]\nid = "call"\ntitle = "Call"\nformula = "inside"',
        )
        code, out = self.repo.dotdiw(
            "formula", "pour", "outside", "--json", env=dict(self.repo.env, DOTDIW_TRACKER="beads")
        )
        self.assertNotEqual(code, 0, out)
        self.assertIn("Nothing was poured", out)
        code, out = self.repo.dotdiw("list", "--all", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), [])

    def test_a_pick_cannot_wait_for_an_earlier_branch_depending_on_later_preparation(self):
        self.repo.write(
            "review.formula-picks.toml",
            """formula = "review"
[choice]
options = ["ship"]
needs = ["prepare"]
chooser = "human"
[[steps]]
id = "ship"
when-choice = "ship"
[[steps]]
pick = "Check relevance"
[[steps]]
id = "prepare"
""",
        )
        code, out = self.repo.dotdiw("formula", "pour", "review", "--json")
        self.assertNotEqual(code, 0, out)
        self.assertIn("cannot wait on its own downstream work", out)
        code, out = self.repo.dotdiw("list", "--all", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), [])

    def test_compile_keeps_parallel_work_and_each_pick_in_its_call(self):
        module = load_module("pick_plan", DOTDIW)
        check = {"id": "@pick:3", "title": "Check", "pick": "Check"}
        gather = [{"id": name, "title": name} for name in ("evidence-a", "evidence-b")]
        following = {"id": "prepare", "title": "Prepare"}
        steps = [*gather, check, following]
        calls = [
            {
                "step": name,
                "ref": "inspect",
                "steps": steps,
                "calls": [],
                "desc": "",
                "verifyUsing": [],
            }
            for name in ("first", "second")
        ]
        compiled = module.planned_steps(
            [{"id": call["step"], "title": "Inspect"} for call in calls], calls
        )
        compiled_by_key = {tuple(json.loads(step["key"])): step for step in compiled}
        for call in ("first", "second"):
            one, two = [compiled_by_key[call, name] for name in ("evidence-a", "evidence-b")]
            gate = compiled_by_key[call, "@pick:3"]
            self.assertEqual((one["needs"], two["needs"]), ([], []))
            self.assertEqual(gate["pickAfter"], [one["key"], two["key"]])
            self.assertEqual(compiled_by_key[call, "prepare"]["needs"], [gate["key"]])

    def test_direct_tracker_pour_will_not_discard_picks(self):
        module = load_module("pick_tracker_direct", DOTDIW)
        adapter = dict(module.LOCAL, info=dict(module.LOCAL["info"], name="older", picks=False))
        module.register_tracker("older", adapter)
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            out = module.invoke_tracker(
                "operation.pour-steps",
                {
                    "root": self.repo.path,
                    "tracker": "older",
                    "formulaRef": "review",
                    "title": "Review",
                    "steps": [{"id": "gate", "title": "Check", "pick": "Check"}],
                },
            )
            self.assertEqual(out["reason"], "pick-unsupported", out)
        code, out = self.repo.dotdiw("list", "--all", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), [])

    def test_failed_describe_cannot_authorize_a_pick_pour(self):
        self.repo.write(
            "review.formula-picks.toml", 'formula = "review"\n[[steps]]\npick = "Check"'
        )
        module = load_module("pick_tracker_unavailable", DOTDIW)

        def describe(request):
            return dict(module.local_describe(request), status="failed", exitCode=1)

        writes = []

        def pour(request):
            writes.append(request)
            return module.local_pour(request)

        operations = dict(module.LOCAL["operations"])
        operations.update({"operation.describe-tracker": describe, "operation.pour-steps": pour})
        module.register_tracker(
            "unavailable",
            dict(
                module.LOCAL,
                info=dict(module.LOCAL["info"], name="unavailable"),
                operations=operations,
            ),
        )
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            result = module.invoke(
                "operation.pour-procedure",
                {"root": self.repo.path, "tracker": "unavailable", "ident": "review"},
            )
        self.assertEqual(result["reason"], "pick-unsupported", result)
        self.assertEqual(writes, [])

    def test_third_party_picks_cannot_bypass_the_choice_capability(self):
        module = load_module("pick_only_adapter")
        poured, recorded = mock.Mock(), mock.Mock()

        def tracked_pour(request):
            return poured(request)

        def tracked_choice(request):
            return recorded(request)

        operations = dict(module.LOCAL["operations"])
        operations["operation.pour-steps"] = tracked_pour
        operations["operation.record-choice"] = tracked_choice
        module.register_tracker(
            "pick-only",
            dict(
                module.LOCAL,
                info=dict(module.LOCAL["info"], name="pick-only", picks=True, choices=False),
                operations=operations,
            ),
        )
        where = {"root": self.repo.path, "tracker": "pick-only"}
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            answer = module.invoke_tracker(
                "operation.pour-steps",
                {
                    **where,
                    "formulaRef": "review",
                    "title": "Review",
                    "choice": {"options": ["ship"], "needs": [], "chooser": "human"},
                    "steps": [
                        {"id": "check", "title": "Applies", "pick": "Applies", "pickAfter": []},
                    ],
                },
            )
            self.assertEqual(answer["reason"], "choice-unsupported", answer)
            answer = module.invoke_tracker(
                "operation.record-choice",
                {**where, "id": "run", "basis": "checked", "outcome": "ship"},
            )
            self.assertEqual(answer["reason"], "unsupported", answer)
        poured.assert_not_called()
        recorded.assert_not_called()


RENEWAL_AGE_PICK = "When the email is newer than 1 day"
RENEWAL_QUESTION_PICK = "Ones where customer is asking whether their renewal payment went through."
RENEWAL_READ_TITLE = "Read the customer's request in the support thread"
RENEWAL_PICKS = RENEWAL_CHOICE.replace(
    '[[steps]]\nid = "prepare-reply"',
    f'''[[steps]]
pick = "{RENEWAL_AGE_PICK}"
[[steps]]
id = "read-request"
title = "{RENEWAL_READ_TITLE}"
[[steps]]
pick = "{RENEWAL_QUESTION_PICK}"
[[steps]]
id = "prepare-reply"''',
)


class LocalPickRuns(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        self.call("init", "--prefix", "pick")
        self.repo.write("renewal.formula-picks.toml", RENEWAL_PICKS)
        poured = self.call("formula", "pour", "handle-renewal-reply", "--json")
        self.root = poured["rootId"]
        (self.age, self.read, self.renewal, self.prepare, self.send, self.revise, self.hold) = (
            poured["stepIds"]
        )

    def call(self, *command):
        code, out = self.repo.dotdiw(*command)
        self.assertEqual(code, 0, out)
        return json.loads(out) if "--json" in command else out

    def fail(self, *command):
        code, out = self.repo.dotdiw(*command)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        return out

    def pick(self, ident):
        return self.call("pick", ident, "--json")

    def ready(self):
        return {i["id"] for i in self.call("ready", "--json")}

    def report(self, ident, result, basis=None, *evidence):
        basis = basis or self.pick(ident)["basis"]
        return self.call("pick", ident, result, "--basis", basis, *evidence, "--json")

    def test_capture_refuses_pick_runs_before_writing_a_formula(self):
        self.report(self.age, "pass")
        before = self.pick(self.root)
        files = set(os.listdir(self.repo.path))
        reply = self.fail("formula", "new", "Capture renewal", "--from", self.root)
        self.assertIn("This run has picks", reply)
        self.assertEqual(set(os.listdir(self.repo.path)), files)
        self.assertEqual(self.pick(self.root), before)

    @unittest.skipUnless(have_bd(), "needs a real migration destination")
    @uses("bd")
    def test_migration_refuses_picks_before_opening_the_destination(self):
        self.report(self.age, "pass")
        before = self.pick(self.root)
        adapters = os.path.join(self.repo.home, ".dotdiw", "trackers")
        os.makedirs(adapters, exist_ok=True)
        shutil.copy(os.path.join(HERE, "trackers", "jira.py"), adapters)
        target = os.path.join(self.repo.workspace(), ".beads")
        journal = os.path.join(self.repo.workspace(), "migration-local-to-beads.json")
        self.assertFalse(os.path.exists(target))
        self.assertFalse(os.path.exists(journal))
        for _ in range(2):
            refused = self.fail("tracker", "migrate", "local", "beads")
            self.assertIn("migration cannot preserve this run's picks", refused)
            self.assertFalse(os.path.exists(target))
            self.assertFalse(os.path.exists(journal))
            self.assertEqual(self.pick(self.root), before)
        with mock.patch.dict(self.repo.env, JIRA_SITE="", JIRA_EMAIL="", JIRA_API_TOKEN=""):
            refused = self.fail("tracker", "migrate", "local", "jira")
        self.assertIn("migration cannot preserve this run's picks", refused)
        self.assertFalse(os.path.exists(os.path.join(self.repo.workspace(), "jira.json")))
        self.assertFalse(
            os.path.exists(os.path.join(self.repo.workspace(), "migration-local-to-jira.json"))
        )
        module = load_module("migration_observes_scoped_pick_state", DOTDIW)
        real = module.invoke_tracker
        declarations = {
            "pickIdentity",
            "pickInventory",
            "pickReports",
            "filteredBy",
            "pick",
            "pickAfter",
            "pickGates",
            "choice",
            "choiceNeeds",
            "choiceRecords",
            "whenChoice",
        }

        def earlier_projection(item):
            return {key: value for key, value in item.items() if key not in declarations}

        def source_inventory(operation, request):
            reply = real(operation, request)
            if request.get("tracker") == "local":
                if reply.get("items"):
                    reply["items"] = [earlier_projection(item) for item in reply["items"]]
                if reply.get("item"):
                    reply["item"] = earlier_projection(reply["item"])
                if scoped := reply.get("runRoot"):
                    self.assertEqual(scoped["id"], self.root)
                    reply["runRoot"] = dict(
                        earlier_projection(scoped), pickReports=scoped["pickReports"]
                    )
            return reply

        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "invoke_tracker", source_inventory),
        ):
            refused = module.invoke(
                "operation.migrate-workspace",
                {"root": self.repo.path, "fromTracker": "local", "toTracker": "beads"},
            )
        self.assertEqual((refused["reason"], refused["moved"]), ("pick-unsupported", 0), refused)
        self.assertFalse(os.path.exists(target))
        self.assertFalse(os.path.exists(journal))

    def test_passes_release_preparation_and_choice_still_controls_sending(self):
        self.assertEqual(self.ready(), {self.age})
        self.assertEqual(
            [(r["state"], r["condition"]) for r in self.pick(self.root)["picks"]],
            [("unevaluated", RENEWAL_AGE_PICK), ("waiting", RENEWAL_QUESTION_PICK)],
        )
        self.fail("close", self.age, "--reason", "pass")
        self.fail("update", self.prepare, "--status", "in_progress")
        self.fail("claim", self.prepare, "draft-revision: before-picks")
        self.fail("pick", self.renewal, "pass", "--basis", self.pick(self.renewal)["basis"])
        self.report(self.age, "pass")
        self.assertEqual(self.ready(), {self.read})
        self.call("close", self.read)
        self.assertEqual(self.ready(), {self.renewal})
        self.report(self.renewal, "pass")
        self.assertEqual(self.ready(), {self.prepare})
        self.call("claim", self.prepare, "draft-revision: evidence-r1")
        self.call("close", self.prepare)
        checked = self.call("choice", self.root, "--json")
        self.assertTrue(checked["choice"]["prerequisitesMet"])
        self.assertIn("evidence-r1", checked["verifyUsing"][0])
        self.assertNotIn(self.send, self.ready())
        self.call("choice", self.root, "hold", "--basis", checked["choice"]["basis"])
        self.assertEqual(self.ready(), {self.hold})
        self.call("close", self.hold)
        self.assertEqual(self.call("show", self.root, "--json")["status"], "closed")
        self.assertEqual(self.call("show", self.send, "--json")["status"], "open")

    def test_stage_waits_for_parallel_work_then_only_for_the_selected_branch(self):
        self.repo.write(
            "review.formula-picks.toml",
            """formula = "review"
[choice]
options = ["send", "hold"]
needs = ["product", "security"]
chooser = "human"

[[steps]]
id = "product"
title = "Review the product evidence"

[[steps]]
id = "security"
title = "Review the security evidence"

[[steps]]
pick = "Both reviews concern this release"

[[steps]]
id = "send"
title = "Send the reviewed release"
when-choice = "send"

[[steps]]
id = "hold"
title = "Hold the release"
when-choice = "hold"

[[steps]]
pick = "The selected work needs a follow-up"

[[steps]]
id = "follow-up"
title = "Follow up"
""",
        )
        poured = self.call("formula", "pour", "review", "--json")
        root = poured["rootId"]
        product, security, first, send, hold, last, follow_up = poured["stepIds"]
        self.assertTrue({product, security}.issubset(self.ready()))
        self.call("close", product)
        self.assertNotIn(first, self.ready())
        self.fail("pick", first, "pass", "--basis", self.pick(first)["basis"])
        self.call("close", security)
        self.assertIn(first, self.ready())
        self.report(first, "pass")
        self.assertTrue({send, hold, last, follow_up}.isdisjoint(self.ready()))
        basis = self.call("choice", root, "--json")["choice"]["basis"]
        self.call("choice", root, "send", "--basis", basis)
        self.assertIn(send, self.ready())
        self.assertNotIn(last, self.ready())
        self.call("close", send)
        self.assertIn(last, self.ready())
        self.report(last, "pass")
        self.assertIn(follow_up, self.ready())
        self.call("close", follow_up)
        self.assertEqual(self.call("show", root, "--json")["status"], "closed")
        self.assertEqual(self.call("show", hold, "--json")["status"], "open")

    def test_filter_ends_the_run_and_keeps_earlier_work_and_reports(self):
        ready = self.report(self.age, "pass")
        self.assertEqual(ready["state"], "passed")
        self.call("close", self.read)
        basis = self.pick(self.renewal)["basis"]
        self.report(self.renewal, "filter-out", basis)
        self.report(self.renewal, "filter-out", basis)
        actual = self.pick(self.root)
        self.assertEqual(
            (actual["disposition"], actual["filteredBy"]), ("not-applicable", self.renewal)
        )
        self.assertEqual([p["state"] for p in actual["picks"]], ["passed", "filtered"])
        self.assertEqual([len(p["history"]) for p in actual["picks"]], [1, 1])
        self.assertEqual(self.call("show", self.read, "--json")["status"], "closed")
        self.assertEqual(self.call("show", self.prepare, "--json")["status"], "open")
        self.assertEqual(self.ready(), set())
        self.fail("update", self.renewal, "--status", "open")
        self.assertEqual(self.pick(self.renewal)["state"], "filtered")
        self.fail("close", self.prepare)
        consumer = self.call("create", "Publish only an applicable run", "--json")["id"]
        self.call("dep", "add", consumer, self.root)
        self.fail("close", consumer)
        self.assertNotIn(consumer, self.ready())

    def test_filter_at_intake_keeps_the_thread_and_draft_untouched(self):
        self.report(self.age, "filter-out")
        run = self.pick(self.root)
        self.assertEqual((run["disposition"], run["filteredBy"]), ("not-applicable", self.age))
        self.assertEqual([item["state"] for item in run["picks"]], ["filtered", "waiting"])
        self.assertEqual(self.ready(), set())
        for ident in (self.read, self.prepare, self.send):
            item = self.call("show", ident, "--json")
            self.assertEqual(item["status"], "open")
            self.assertFalse(item.get("assignee"))

    def test_a_filter_disposition_waits_for_confirmed_pick_and_root_closure(self):
        consensus = self.report(self.age, "filter-out")
        database = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        for ident in (self.age, self.root):
            with self.subTest(unconfirmed=ident):
                # Project the separately acknowledged statuses of a remote settlement.
                with sqlite3.connect(database) as conn:
                    conn.execute("UPDATE items SET status = 'open' WHERE id = ?", (ident,))
                run = self.pick(self.root)
                self.assertNotIn("disposition", run)
                self.assertNotIn("filteredBy", run)
                self.assertEqual(run["picks"][0]["state"], "pending")
                self.assertEqual(run["picks"][0]["report"], consensus["report"])
                self.assertFalse(any(row["eligible"] for row in run["items"]))
                self.assertEqual(self.ready(), set())
                repaired = self.report(self.age, "filter-out", consensus["basis"])
                self.assertEqual(repaired["state"], "filtered")
                self.assertEqual(repaired["history"], consensus["history"])
                self.assertEqual(self.pick(self.root)["disposition"], "not-applicable")

    def test_settled_filter_keeps_its_checked_basis_and_detects_conflicting_history(self):
        self.report(self.age, "pass")
        self.call("close", self.read)
        settled = self.report(self.renewal, "filter-out")
        self.call("update", self.read, "--title", "Corrected request evidence")
        basis = settled["basis"]
        self.assertEqual(self.pick(self.renewal)["basis"], basis)
        self.assertEqual(
            self.report(self.renewal, "filter-out", basis)["history"], settled["history"]
        )

        database = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        with sqlite3.connect(database) as conn:
            (stored,) = conn.execute(
                "SELECT pick_reports FROM items WHERE id = ?", (self.root,)
            ).fetchone()
            reports = json.loads(stored)
            reports.insert(-1, {**reports[-1], "result": "pass"})
            conn.execute(
                "UPDATE items SET pick_reports = ? WHERE id = ?", (json.dumps(reports), self.root)
            )
        self.assertEqual(self.pick(self.renewal)["state"], "inconsistent")
        self.assertNotIn("disposition", self.pick(self.root))
        self.assertNotIn(self.prepare, self.ready())
        self.fail("pick", self.renewal, "filter-out", "--basis", basis)

    def test_filter_preserves_an_independent_signoff_and_explicit_root_need(self):
        signoff = self.call("create", "Independent sign-off", "--parent", self.root, "--json")["id"]
        outside = self.call("create", "External approval", "--json")["id"]
        self.call("dep", "add", self.root, outside)
        basis = self.pick(self.age)["basis"]
        for remaining in sorted((signoff, outside)):
            refused = self.fail("pick", self.age, "filter-out", "--basis", basis)
            self.assertIn(remaining, refused)
            self.assertEqual(self.pick(self.age)["history"], [])
            self.assertEqual(self.call("show", self.root, "--json")["status"], "open")
            self.assertNotIn(self.prepare, self.ready())
            self.call("close", remaining)
        self.assertEqual(self.report(self.age, "filter-out", basis)["state"], "filtered")
        self.assertEqual(self.pick(self.root)["disposition"], "not-applicable")
        self.assertEqual(self.call("show", self.prepare, "--json")["status"], "open")

    def test_filtered_scope_preserves_independent_native_work(self):
        skipped = self.call("create", "Review a draft", "--parent", self.prepare, "--json")["id"]
        self.report(self.age, "filter-out")
        signoff = self.call("create", "Review the intake", "--parent", self.root, "--json")["id"]
        consumer = self.call("create", "Release the prepared reply", "--json")["id"]
        self.call("dep", "add", consumer, self.root)

        self.assertIn(signoff, self.ready())
        self.assertTrue({skipped, consumer, self.prepare}.isdisjoint(self.ready()))
        self.fail("close", skipped)
        self.fail("close", consumer)
        self.call("close", signoff)
        self.assertEqual(self.pick(self.root)["disposition"], "not-applicable")

    def test_undetermined_holds_without_offering_the_same_pick_again(self):
        self.report(self.age, "pass")
        self.call("close", self.read)
        basis = self.pick(self.renewal)["basis"]
        self.assertEqual(self.report(self.renewal, "undetermined", basis)["state"], "undetermined")
        self.assertEqual(self.ready(), set())
        self.assertEqual(self.report(self.renewal, "pass", basis)["state"], "passed")
        self.assertEqual(self.ready(), {self.prepare})

    def test_pick_reads_keep_closed_inputs_without_loading_unrelated_closed_work(self):
        tracked = load_module("local_pick_ready_scope")
        where = {"root": self.repo.path, "tracker": "local"}

        def tracker(operation, **request):
            answer = tracked.invoke_tracker("operation." + operation, {**where, **request})
            self.assertEqual(answer["status"], "completed", answer)
            return answer

        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            evidence: list[str] = []
            for n in range(24):
                node = tracker("create-item", title="Confirm source %d" % n)["item"]["id"]
                for earlier in evidence[-2:]:
                    tracker("add-need", id=node, needs=earlier)
                tracker("close-item", id=node)
                evidence.append(node)
            archived = set()
            for n in range(250):
                item = tracker("create-item", title="Finished unrelated request %d" % n)["item"]
                tracker("close-item", id=item["id"])
                archived.add(item["id"])
            tracker("add-need", id=self.read, needs=evidence[-1])
            self.report(self.age, "pass")
            self.call("close", self.read)
            unresolved = self.report(self.renewal, "undetermined")

            for _ in range(5):
                with mock.patch.object(
                    tracked, "local_record", wraps=tracked.local_record
                ) as loaded:
                    self.assertEqual(tracker("ready-items")["items"], [])
                self.assertLessEqual(loaded.call_count, 2 * (len(evidence) + 10))
                self.assertTrue(
                    archived.isdisjoint(call.args[1]["id"] for call in loaded.call_args_list)
                )
            self.assertEqual(self.pick(self.renewal)["history"], unresolved["history"])
            self.report(self.renewal, "pass", unresolved["basis"])
            with mock.patch.object(tracked, "local_record", wraps=tracked.local_record) as loaded:
                self.assertEqual(
                    [row["id"] for row in tracker("ready-items")["items"]], [self.prepare]
                )
                read = tracked.invoke("operation.read-run", {**where, "id": self.root})
            self.assertEqual(read["status"], "completed", read)
            self.assertEqual(
                [row["item"]["id"] for row in read["run"]["items"] if row["eligible"]],
                [self.prepare],
            )
            visited = {call.args[1]["id"] for call in loaded.call_args_list}
            self.assertTrue(set(evidence) <= visited)
            self.assertTrue(archived.isdisjoint(visited))

    def test_changed_evidence_and_its_restoration_retire_the_old_basis(self):
        self.report(self.age, "pass")
        self.call("close", self.read)
        old = self.report(self.renewal, "pass")["basis"]
        self.call("update", self.read, "--title", "Revised evidence")
        self.call("update", self.read, "--title", RENEWAL_READ_TITLE)
        self.assertNotIn(self.prepare, self.ready())
        self.assertEqual(self.pick(self.renewal)["state"], "stale")
        self.assertNotEqual(self.pick(self.renewal)["basis"], old)
        self.fail("pick", self.renewal, "pass", "--basis", old)
        self.report(self.renewal, "pass")
        self.assertEqual(self.ready(), {self.prepare})

    def test_interrupting_each_terminal_write_preserves_the_atomic_hold(self):
        database = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        for result in ("pass", "filter-out"):
            poured = self.call("formula", "pour", "handle-renewal-reply", "--json")
            root = poured["rootId"]
            age, read, renewal, prepare = poured["stepIds"][:4]
            self.report(age, "pass")
            self.call("close", read)
            basis = self.pick(renewal)["basis"]
            with self.subTest(result=result), sqlite3.connect(database) as conn:
                conn.execute(f"""CREATE TRIGGER interrupted_pick BEFORE UPDATE OF status ON items
                    WHEN NEW.pick = '{RENEWAL_QUESTION_PICK}' AND NEW.status = 'closed'
                    BEGIN SELECT RAISE(ABORT, 'interrupted pick'); END""")
                conn.commit()
                self.assertIn(
                    "interrupted pick", self.fail("pick", renewal, result, "--basis", basis)
                )
                self.assertNotIn(prepare, self.ready())
                self.assertEqual(self.pick(renewal)["history"], [])
                self.assertEqual(self.call("show", read, "--json")["status"], "closed")
                conn.execute("DROP TRIGGER interrupted_pick")
            self.report(renewal, result, basis)
            self.report(renewal, result, basis)
            self.assertEqual(prepare in self.ready(), result == "pass")
            self.assertEqual(len(self.pick(renewal)["history"]), 1)
            self.assertEqual(
                self.pick(root).get("disposition"),
                "not-applicable" if result == "filter-out" else None,
            )

    def test_a_durable_report_alone_does_not_offer_or_start_later_work(self):
        database = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        for result in ("pass", "filter-out"):
            with self.subTest(result=result):
                poured = self.call("formula", "pour", "handle-renewal-reply", "--json")
                root = poured["rootId"]
                age, read, renewal, prepare, send = poured["stepIds"][:5]
                self.report(age, "pass")
                self.call("close", read)
                basis = self.pick(renewal)["basis"]
                first = {
                    "item": renewal,
                    "basis": basis,
                    "result": result,
                    "evidence": "thread:renewal",
                    "evidenceVersion": "r1",
                    "observedAt": "2026-10-31T12:00:00+00:00",
                }
                # Local normally commits both changes together. Seed the intermediate state
                # that a tracker with separate report and task writes must be able to read.
                with sqlite3.connect(database) as conn:
                    (stored,) = conn.execute(
                        "SELECT pick_reports FROM items WHERE id = ?", (root,)
                    ).fetchone()
                    conn.execute(
                        "UPDATE items SET pick_reports = ? WHERE id = ?",
                        (json.dumps([*json.loads(stored), first]), root),
                    )
                self.assertEqual(self.pick(renewal)["state"], "pending")
                self.assertTrue({renewal, prepare, send}.isdisjoint(self.ready()))
                self.fail("update", prepare, "--assignee=worker")
                self.fail("update", prepare, "--status", "in_progress")
                self.fail("close", prepare)
                self.assertEqual(self.call("show", read, "--json")["status"], "closed")
                untouched = self.call("show", prepare, "--json")
                self.assertEqual(untouched["status"], "open")
                self.assertFalse(untouched.get("assignee"))
                contrary = "filter-out" if result == "pass" else "pass"
                self.fail("pick", renewal, contrary, "--basis", basis)
                # A duplicate can arrive without the first worker's provenance.
                settled = self.report(renewal, result, basis)
                self.assertEqual(settled["history"], [first])
                self.assertEqual(settled["state"], "passed" if result == "pass" else "filtered")
                self.assertEqual(prepare in self.ready(), result == "pass")
                self.assertNotIn(send, self.ready())

    def test_a_pick_capable_tracker_cannot_forward_native_admission_or_completion(self):
        module = load_module("pick_tracker_forwarding", DOTDIW)
        native_calls = []

        def forward(request):
            native_calls.append(request["arguments"])
            return {"status": "completed", "summary": "Ran native command."}

        adapter = dict(
            module.LOCAL,
            info=dict(module.LOCAL["info"], name="pick-forwarding"),
            extras={"read": forward, "forward": forward},
        )
        module.register_tracker("pick-forwarding", adapter)

        def ask(*argv):
            return module.invoke(
                "operation.forward-to-the-tracker",
                {
                    "root": self.repo.path,
                    "tracker": "pick-forwarding",
                    "arguments": argv,
                    "terminal": True,
                },
            )

        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            ready = ask("ready")
            self.assertEqual(ready["status"], "completed", ready)
            self.assertEqual([item["id"] for item in ready["items"]], [self.age])
            blocked = ask("close", self.prepare)
            self.assertEqual(blocked["status"], "failed", blocked)
            for native in (
                ("ready", "--claim"),
                ("close", self.read, "--claim-next"),
                ("update", self.age, "--claim"),
                ("assign", self.prepare, "worker"),
            ):
                refused = ask(*native)
                self.assertEqual(refused["reason"], "unsupported-command", refused)
            self.report(self.age, "pass")
            closed = ask("close", self.read)
            self.assertEqual(closed["status"], "completed", closed)
            self.assertEqual(closed["closedRefs"], [self.read])
        self.assertEqual(native_calls, [])

    def test_combined_reparent_and_start_checks_the_destination_pick_hold(self):
        item = self.call("create", "Inspect the message", "--json")["id"]
        before = self.call("show", item, "--json")
        self.fail(
            "update",
            item,
            "--parent",
            self.prepare,
            "--status",
            "in_progress",
            "--assignee=worker",
        )
        self.assertEqual(self.call("show", item, "--json"), before)
        self.report(self.age, "pass")
        self.call("close", self.read)
        self.report(self.renewal, "pass")
        self.call(
            "update",
            item,
            "--parent",
            self.prepare,
            "--status",
            "in_progress",
            "--assignee=worker",
        )
        admitted = self.call("show", item, "--json")
        self.assertEqual(
            (admitted["parent"], admitted["status"], admitted["assignee"]),
            (self.prepare, "in_progress", "worker"),
        )

    def test_native_descendants_inherit_pick_holds_through_ordinary_parents(self):
        parent = self.call("create", "Inspect the draft", "--parent", self.prepare, "--json")
        child = self.call("create", "Check the addresses", "--parent", parent["id"], "--json")["id"]
        before = self.call("show", child, "--json")
        self.assertNotIn(child, self.ready())
        self.fail("update", child, "--status=in_progress", "--assignee=worker")
        self.fail("close", child)
        self.assertEqual(self.call("show", child, "--json"), before)

        self.report(self.age, "pass")
        self.call("close", self.read)
        self.assertNotIn(child, self.ready())
        self.report(self.renewal, "pass")
        self.assertIn(child, self.ready())
        self.call("update", child, "--status=in_progress", "--assignee=worker")
        self.call("close", child)
        self.assertEqual(self.call("show", child, "--json")["status"], "closed")

    def test_reparented_call_member_inherits_its_native_parents_pick_hold(self):
        self.repo.write(
            "audit.formula.toml",
            'formula = "audit"\n[[steps]]\nid = "inspect"\ntitle = "Inspect"\n',
        )
        self.repo.write(
            "wrap.formula-picks.toml",
            'formula = "wrap"\n[[steps]]\npick = "Needs an audit"\n'
            '[[steps]]\nid = "audit"\nformula = "audit"\n',
        )
        poured = self.call("formula", "pour", "wrap", "--json")
        intake, caller = poured["stepIds"]
        inspected = poured["calls"][0]["stepIds"][0]
        self.report(intake, "pass")

        def eligible():
            run = self.pick(poured["rootId"])
            return next(row["eligible"] for row in run["items"] if row["item"]["id"] == inspected)

        self.assertIn(inspected, self.ready())
        self.assertTrue(eligible())
        self.fail("update", inspected, "--parent", self.prepare, "--status=in_progress")
        self.call("update", inspected, "--parent", self.prepare)
        self.assertEqual(self.call("show", inspected, "--json")["within"], caller)
        self.assertNotIn(inspected, self.ready())
        self.assertFalse(eligible())
        self.fail("close", inspected)
        self.assertEqual(self.call("show", inspected, "--json")["status"], "open")

        self.report(self.age, "pass")
        self.call("close", self.read)
        self.report(self.renewal, "pass")
        self.assertIn(inspected, self.ready())
        self.assertTrue(eligible())
        self.call("close", inspected)
        self.assertEqual(self.call("show", caller, "--json")["status"], "closed")

    def test_competing_terminal_reports_never_both_succeed(self):
        basis = self.pick(self.age)["basis"]
        commands = [
            subprocess.Popen(
                [sys.executable, "-I", DOTDIW, "pick", self.age, result, "--basis", basis],
                cwd=self.repo.path,
                env=self.repo.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for result in ("pass", "filter-out")
        ]
        outcomes = [job.communicate(timeout=30)[0] for job in commands]
        self.assertEqual(sorted(job.returncode for job in commands), [0, 1], outcomes)
        chosen = self.pick(self.age)["history"]
        self.assertEqual(len(chosen), 1, chosen)
        self.assertEqual(
            chosen[0]["result"], "pass" if commands[0].returncode == 0 else "filter-out"
        )

    def test_tracker_report_replay_from_a_fresh_process_preserves_the_run_etag(self):
        module = load_module("pick_retry_after_accepted_report", DOTDIW)
        where = {"root": self.repo.path, "tracker": "local"}
        before = self.pick(self.root)["etag"]
        basis = self.pick(self.age)["basis"]
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            recorded = module.invoke_tracker(
                "operation.record-pick", {**where, "id": self.age, "basis": basis, "result": "pass"}
            )
        self.assertEqual(recorded["status"], "completed", recorded)
        # The retry uses the original basis and does not depend on the write response.
        saved = self.pick(self.root)["etag"]
        replay = self.report(self.age, "pass", basis)
        self.assertEqual(replay["history"], [{"item": self.age, "basis": basis, "result": "pass"}])
        self.assertEqual(self.ready(), {self.read})
        self.assertEqual(self.pick(self.root)["etag"], saved)
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            compared = module.invoke("operation.compare-what-was-read", {**where, "etags": [saved]})
            changed = module.invoke("operation.compare-what-was-read", {**where, "etags": [before]})
        self.assertEqual((compared["status"], compared["changed"]), ("completed", []), compared)
        self.assertEqual((changed["status"], changed["changed"]), ("failed", [before]), changed)

    def test_conflicting_durable_reports_cannot_use_the_last_report_to_release_work(self):
        basis = self.pick(self.age)["basis"]
        self.report(self.age, "pass", basis)
        history = [
            {"item": self.age, "basis": basis, "result": result}
            for result in ("filter-out", "pass")
        ]
        database = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        with sqlite3.connect(database) as conn:
            conn.execute(
                "UPDATE items SET pick_reports = ? WHERE id = ?",
                (json.dumps(history), self.root),
            )
        pick = self.pick(self.age)
        self.assertEqual(pick["state"], "inconsistent")
        self.assertEqual(pick["history"], history)
        self.assertIsNone(pick.get("report"))
        self.assertNotIn(self.read, self.ready())
        self.fail("update", self.read, "--assignee=worker")
        self.fail("close", self.read)
        self.fail("pick", self.age, "pass", "--basis", basis)

    def test_unresolved_tracker_evidence_holds_a_pick_without_retiring_its_report(self):
        self.report(self.age, "pass")
        self.call("close", self.read)
        verified = self.report(self.renewal, "pass")
        module = load_module("pick_adapter_uncertainty", DOTDIW)
        operations = dict(module.LOCAL["operations"])
        list_items = operations["operation.list-items"]
        flag = ""

        def list_with_uncertainty(request):
            answer = list_items(request)
            for item in answer.get("items") or []:
                if item["id"] == self.read and flag:
                    item[flag] = True
            return answer

        operations["operation.list-items"] = list_with_uncertainty
        module.register_tracker(
            "pick-uncertain",
            dict(
                module.LOCAL,
                info=dict(module.LOCAL["info"], name="pick-uncertain"),
                operations=operations,
            ),
        )

        def read_run():
            answer = module.invoke(
                "operation.read-run",
                {"root": self.repo.path, "id": self.root, "tracker": "pick-uncertain"},
            )
            self.assertEqual(answer["status"], "completed", answer)
            run = answer["run"]
            return run["picks"][1], next(
                item["eligible"] for item in run["items"] if item["item"]["id"] == self.prepare
            )

        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            for flag in ("evidencePending", "unverifiedMembership"):
                with self.subTest(flag=flag):
                    pending, eligible = read_run()
                    self.assertEqual(pending["basis"], verified["basis"])
                    self.assertEqual(pending["history"], verified["history"])
                    self.assertEqual(pending["state"], "inconsistent")
                    self.assertFalse(pending["reportable"])
                    self.assertFalse(eligible)
            flag = ""
            seen_again, eligible = read_run()
            self.assertEqual(seen_again["basis"], verified["basis"])
            self.assertEqual(seen_again["state"], "passed")
            self.assertTrue(eligible)

    def test_a_declared_run_without_its_pick_inventory_cannot_issue_an_etag(self):
        module = load_module("incomplete_pick_inventory", DOTDIW)
        operations = dict(module.LOCAL["operations"])
        show_item = operations["operation.show-item"]
        list_items = operations["operation.list-items"]

        def show_without_inventory(request):
            answer = show_item(request)
            if item := answer.get("item"):
                item.pop("pickInventory", None)
            return answer

        def list_without_picks(request):
            answer = list_items(request)
            if "items" in answer:
                answer["items"] = [item for item in answer["items"] if not item.get("pick")]
                for item in answer["items"]:
                    item.pop("pickGates", None)
            return answer

        operations.update(
            {
                "operation.show-item": show_without_inventory,
                "operation.list-items": list_without_picks,
            }
        )
        module.register_tracker(
            "pick-incomplete",
            dict(
                module.LOCAL,
                info=dict(module.LOCAL["info"], name="pick-incomplete"),
                operations=operations,
            ),
        )
        etag = self.pick(self.root)["etag"]
        where = {"root": self.repo.path, "tracker": "pick-incomplete"}
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            read = module.invoke("operation.read-run", {**where, "id": self.root})
            compare = module.invoke("operation.compare-what-was-read", {**where, "etags": [etag]})
        self.assertEqual((read["status"], read["reason"]), ("failed", "adapter-failed"), read)
        self.assertNotIn("run", read)
        self.assertEqual(
            (compare["status"], compare["reason"]), ("failed", "adapter-failed"), compare
        )

    def test_external_report_requires_and_retains_provenance(self):
        basis = self.pick(self.age)["basis"]
        self.fail("pick", self.age, "pass", "--basis", basis, "--evidence", "message:1")
        accepted = self.report(
            self.age,
            "pass",
            basis,
            "--evidence",
            "message:1",
            "--evidence-version",
            "v1",
            "--observed-at",
            "2026-10-31T12:00:00+00:00",
        )
        report = accepted["report"]
        self.assertEqual((report["evidence"], report["evidenceVersion"]), ("message:1", "v1"))

    def test_filter_witness_attests_the_pick_without_counting_unperformed_work(self):
        log = os.path.join(self.repo.workspace(), "witness.jsonl")
        with open(log, "w", encoding="utf-8"):
            pass
        poured = self.call("formula", "pour", "handle-renewal-reply", "--json")
        age, read, renewal, prepare = poured["stepIds"][:4]
        self.report(age, "pass")
        self.call("close", read)
        self.report(renewal, "filter-out")
        with open(log, encoding="utf-8") as f:
            events = [json.loads(line) for line in f]
        self.assertTrue(
            next(event for event in events if event["label"] == "procedure_poured")["conditional"]
        )
        report = next(event for event in events if event.get("pickId") == renewal)
        self.assertEqual(
            (report["label"], report["result"], report["settled"]),
            ("pick_report_read_back", "filter-out", True),
        )
        self.assertEqual(report["disposition"], "not-applicable")
        self.assertFalse(any(event.get("stepId") == prepare for event in events))
        self.assertFalse(any(event["label"] == "molecule_closed" for event in events))

    def test_identical_picks_in_nested_calls_are_separate_and_filter_the_containing_run(self):
        self.repo.write(
            "inspect.formula-picks.toml",
            'formula = "inspect"\n[[steps]]\npick = "Same condition"\n[[steps]]\nid = "act"',
        )
        self.repo.write(
            "wrapper.formula-picks.toml",
            """formula = "wrapper"
[[steps]]
pick = "Intake"
[[steps]]
id = "one"
formula = "inspect"
[[steps]]
id = "two"
formula = "inspect"
""",
        )
        poured = self.call("formula", "pour", "wrapper", "--json")
        root = poured["rootId"]
        intake, first, second = self.pick(root)["picks"]
        self.assertNotEqual(first["basis"], second["basis"])
        self.assertNotEqual(first["within"], second["within"])
        self.assertNotIn(first["item"], self.ready())
        self.report(intake["item"], "pass")
        one = self.pick(first["item"])
        two = self.pick(second["item"])
        self.assertTrue(one["eligible"] and two["eligible"])
        self.fail("pick", second["item"], "pass", "--basis", one["basis"])
        self.report(first["item"], "pass", one["basis"])
        self.report(second["item"], "filter-out", two["basis"])
        stopped = self.pick(root)
        self.assertEqual(stopped["filteredBy"], second["item"])
        self.assertEqual(
            [view["state"] for view in stopped["picks"]], ["passed", "passed", "filtered"]
        )

    def test_reselecting_a_reopened_choice_does_not_revive_its_nested_pick(self):
        self.repo.write(
            "check.formula-picks.toml",
            """formula = "check"
[[steps]]
pick = "The chosen delivery applies"
[[steps]]
id = "deliver"
title = "Deliver"
""",
        )
        self.repo.write(
            "dispatch.formula-picks.toml",
            """formula = "dispatch"
[choice]
options = ["send", "hold"]
needs = ["prepare"]
chooser = "human"

[[steps]]
id = "prepare"
title = "Prepare"
[[steps]]
id = "send"
title = "Send"
formula = "check"
when-choice = "send"
""",
        )
        poured = self.call("formula", "pour", "dispatch", "--json")
        root = poured["rootId"]
        prepare, _ = poured["stepIds"]
        pick, delivery = poured["calls"][0]["stepIds"]

        def choice_basis():
            return self.call("choice", root, "--json")["choice"]["basis"]

        self.call("close", prepare)
        self.call("choice", root, "send", "--basis", choice_basis())
        previous = self.report(pick, "pass")["basis"]
        self.assertIn(delivery, self.ready())
        self.call("choice", root, "--reopen", "--basis", choice_basis())
        self.assertNotIn(delivery, self.ready())
        self.call("close", prepare)
        self.call("choice", root, "send", "--basis", choice_basis())
        self.assertNotEqual(self.pick(pick)["basis"], previous)
        self.assertNotIn(delivery, self.ready())
        self.fail("pick", pick, "pass", "--basis", previous)
        self.report(pick, "pass")
        self.assertIn(delivery, self.ready())

    def test_native_manual_close_cannot_supply_the_missing_report(self):
        database = os.path.join(self.repo.workspace(), "dotdiw.sqlite")
        with sqlite3.connect(database) as conn:
            conn.execute(
                "UPDATE items SET status = 'closed', reason = 'pass' WHERE id = ?", (self.age,)
            )
        self.assertEqual(self.pick(self.age)["state"], "inconsistent")
        self.assertNotIn(self.read, self.ready())
        self.fail("close", self.read)
        self.report(self.age, "pass")
        self.assertEqual(self.ready(), {self.read})

    def test_rechecking_a_stale_pick_does_not_redispatch_completed_delivery(self):
        self.report(self.age, "pass")
        self.call("close", self.read)
        self.report(self.renewal, "pass")
        self.call("claim", self.prepare, "draft-revision: sent-r1")
        self.call("close", self.prepare)
        checked = self.call("choice", self.root, "--json")["choice"]
        self.call("choice", self.root, "send", "--basis", checked["basis"])
        self.call("close", self.send)
        self.call("update", self.read, "--title", "New evidence")
        self.assertEqual(self.pick(self.renewal)["state"], "stale")
        self.assertFalse(self.call("choice", self.root, "--json")["choice"]["prerequisitesMet"])
        self.report(self.renewal, "pass")
        self.assertNotIn(self.send, self.ready())
        self.assertEqual(self.call("show", self.send, "--json")["status"], "closed")


@uses("bd")
@unittest.skipUnless(shutil.which("bd"), "Beads is required for native metadata readback")
class BeadsStagedPickRuns(unittest.TestCase):
    def test_guarded_stage_binds_each_called_pick_and_preserves_the_guard_on_failure(self):
        writer = load_module("beads_guarded_pick_staging", DOTDIW)
        first, second = "first", "second"
        steps = []
        for ordinal, call in enumerate((first, second)):
            pick = call + "/check"
            steps.extend(
                [
                    {"id": call, "key": call, "title": "Inspect the request", "calls": "inspect"},
                    {
                        "id": "check",
                        "key": pick,
                        "within": call,
                        "title": "Request is recent",
                        "pick": "Request is recent",
                        "pickOrdinal": ordinal,
                        "pickAfter": [],
                    },
                    {
                        "id": "draft",
                        "key": call + "/draft",
                        "within": call,
                        "title": "Prepare the reply",
                        "needs": [pick],
                    },
                ]
            )

        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                repo = Repo(tracker="beads")
                self.addCleanup(repo.close)
                code, reply = repo.dotdiw("init", "--prefix", "stage")
                self.assertEqual(code, 0, reply)
                request = {
                    "root": repo.path,
                    "tracker": "beads",
                    "formulaRef": "handle-the-request",
                    "title": "Handle the request",
                    "steps": steps,
                }
                actual = writer.beads_quiet

                def write(args, *rest, interrupted=interrupted, actual=actual, **kwargs):
                    if (
                        interrupted
                        and args[:1] == ["update"]
                        and any(
                            arg.startswith("--metadata=") and '"pickInventory"' in arg
                            for arg in args
                        )
                    ):
                        return 1, "", "interrupted inventory publication"
                    return actual(args, *rest, **kwargs)

                with mock.patch.dict(os.environ, repo.env, clear=True):
                    with mock.patch.dict(os.environ, DOTDIW_BEADS_PICK_BRIDGE="/missing/companion"):
                        denied = writer.invoke_tracker("operation.pour-steps", request)
                    self.assertEqual(
                        (denied["status"], denied["reason"]), ("failed", "pick-unsupported"), denied
                    )
                    before = writer.beads_listing({"root": repo.path, "scope": "all"})
                    self.assertEqual(before["items"], [])
                    ordered = writer.steps_in_order(steps)
                    with mock.patch.object(writer, "beads_quiet", write):
                        staged = writer.beads_pour_guarded(request, steps, ordered, repo.path)

                self.assertEqual(staged["status"], "failed" if interrupted else "blocked", staged)
                root, guard = staged["rootId"], staged["guardId"]
                left, left_pick, left_draft, right, right_pick, right_draft = staged["stepIds"]
                for ident in (root, *staged["stepIds"]):
                    code, reply = repo.bd("show", ident, "--json")
                    self.assertEqual(code, 0, reply)
                    raw = json.loads(reply)[0]
                    self.assertIn(guard, {edge["id"] for edge in raw["dependencies"]})
                code, reply = repo.bd("ready", "--json")
                self.assertEqual(code, 0, reply)
                self.assertTrue(
                    {root, *staged["stepIds"]}.isdisjoint(row["id"] for row in json.loads(reply))
                )
                code, reply = repo.dotdiw("close", guard)
                self.assertNotEqual(code, 0, reply)
                code, reply = repo.dotdiw("pick", root, "--json")
                if interrupted:
                    self.assertNotEqual(code, 0, reply)
                    self.assertIn("Could not confirm the pick inventory", reply)
                else:
                    self.assertEqual(code, 0, reply)
                    view = json.loads(reply)
                    self.assertEqual(
                        [(p["item"], p["within"]) for p in view["picks"]],
                        [(left_pick, left), (right_pick, right)],
                    )
                    self.assertNotEqual(view["picks"][0]["basis"], view["picks"][1]["basis"])
                    items = {entry["item"]["id"]: entry for entry in view["items"]}
                    self.assertEqual(items[left_draft]["item"]["pickGates"], [left_pick])
                    self.assertEqual(items[right_draft]["item"]["pickGates"], [right_pick])
                    self.assertTrue(all(not entry["eligible"] for entry in items.values()))

    def test_a_native_report_is_recoverable_while_every_managed_path_holds_the_run(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def run(*arguments):
            code, reply = repo.dotdiw(*arguments)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in arguments else reply

        def native(*arguments):
            code, reply = repo.bd(*arguments)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in arguments else reply

        def decorate(ident, **fields):
            current = native("show", ident, "--json")[0]
            metadata = current.get("metadata") or {}
            owned = dict(metadata.get("dotdiw") or {}, **fields)
            native("update", ident, "--metadata=" + json.dumps(dict(metadata, dotdiw=owned)))
            actual = native("show", ident, "--json")[0]["metadata"]
            self.assertEqual(actual["dotdiw"], owned)

        run("init", "--prefix", "picks")
        repo.write(
            "staged.formula.toml",
            """formula = "staged"
[[steps]]
id = "age"
title = "Evaluate the intake time"
[[steps]]
id = "read"
title = "Read the ticket"
[[steps]]
id = "renewal"
title = "Evaluate the renewal context"
[[steps]]
id = "draft"
title = "Prepare the reply"
""",
        )
        poured = run("formula", "pour", "staged", "--json")
        root = poured["rootId"]
        age, read, renewal, draft = poured["stepIds"]
        dependent = run("create", "Release after the renewal decision", "--json")["id"]
        run("dep", "add", dependent, age)
        report = {
            "item": age,
            "basis": "native report fixture r1",
            "result": "pass",
            "evidence": "ticket:7",
            "evidenceVersion": "r1",
            "observedAt": "2026-12-01T01:02:03+00:00",
        }
        declaration = {
            "pickIdentity": "native-root-" + root,
            "pickInventory": [age, renewal],
            "pickReports": [report],
            "members": poured["stepIds"],
        }
        decorate(root, picks=declaration)
        decorate(age, picks={"pick": "Recent request"})
        decorate(read, picks={"pickGates": [age]})
        decorate(renewal, picks={"pick": "About renewal", "pickGates": [age], "pickAfter": [read]})
        decorate(draft, picks={"pickGates": [age, renewal]})
        native("close", age)

        held = {root, age, read, renewal, draft, dependent}
        view = run("pick", root, "--json")
        self.assertEqual([p["item"] for p in view["picks"]], [age, renewal])
        self.assertEqual(view["picks"][0]["history"], [report])
        self.assertTrue(all(not p["reportable"] for p in view["picks"]))
        self.assertTrue(all(not row["eligible"] for row in view["items"]))
        self.assertTrue(held.isdisjoint(i["id"] for i in run("ready", "--json")))
        for args in (
            ("ready", "--claim"),
            ("close", dependent),
            ("update", draft, "-s", "in_progress"),
        ):
            with self.subTest(command=args):
                code, reply = repo.dotdiw(*args)
                self.assertNotEqual(code, 0, reply)
        self.assertEqual(native("show", draft, "--json")[0]["status"], "open")
        self.assertEqual(native("show", dependent, "--json")[0]["status"], "open")

        tracker = load_module("beads_staged_pick_records", DOTDIW)
        where = {"root": repo.path, "tracker": "beads"}
        with mock.patch.dict(os.environ, repo.env, clear=True):
            closed = tracker.invoke_tracker("operation.close-item", {**where, "id": dependent})
            edited = tracker.invoke_tracker(
                "operation.update-item", {**where, "id": draft, "assignee": "worker"}
            )
            claimed = tracker.invoke_tracker(
                "operation.record-values",
                {**where, "id": draft, "values": [{"label": "revision", "text": "r1"}]},
            )
        self.assertEqual((closed["status"], closed["blockedBy"]), ("blocked", [root]), closed)
        for refused in (edited, claimed):
            self.assertEqual(
                (refused["status"], refused["reason"]), ("failed", "unsupported"), refused
            )
        unchanged = native("show", draft, "--json")[0]
        self.assertFalse(unchanged.get("assignee"))
        self.assertNotIn("dotdiw_value.revision", unchanged["metadata"])

        decorate(
            dependent,
            choice={"options": ["release"], "needs": ["age"], "chooser": "human"},
            choiceNeeds=[age],
        )
        choice = run("choice", dependent, "--json")["choice"]
        self.assertFalse(choice["prerequisitesMet"])
        code, reply = repo.dotdiw("choice", dependent, "release", "--basis", choice["basis"])
        self.assertNotEqual(code, 0, reply)
        self.assertFalse(
            any(
                k.startswith("dotdiw_choice.")
                for k in native("show", dependent, "--json")[0]["metadata"]
            )
        )

        evidence = run("create", "Recorded renewal input", "--json")["id"]
        run("close", evidence)
        native("dep", "add", renewal, evidence)
        before = run("pick", root, "--json")
        self.assertIn(evidence, before["picks"][1]["context"])
        native("update", evidence, "--title=Edited renewal input")
        native("update", evidence, "--title=Recorded renewal input")
        after = run("pick", root, "--json")
        self.assertEqual(before["picks"][0]["basis"], after["picks"][0]["basis"])
        self.assertNotEqual(before["picks"][1]["basis"], after["picks"][1]["basis"])
        self.assertNotEqual(before["etag"], after["etag"])

        code, reply = repo.dotdiw("tracker", "migrate", "beads", "local")
        self.assertNotEqual(code, 0, reply)
        self.assertIn("migration cannot preserve this run's picks", reply)
        destination = os.path.join(repo.workspace(), "dotdiw.sqlite")
        if os.path.exists(destination):
            with sqlite3.connect(destination) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)

        for incomplete in (
            {"item": age, "result": "pass"},
            dict(report, observedAt="2026-12-01T01:02:03"),
        ):
            with self.subTest(incomplete=incomplete):
                decorate(root, picks=dict(declaration, pickReports=[incomplete]))
                code, reply = repo.dotdiw("pick", root, "--json")
                self.assertNotEqual(code, 0, reply)
                self.assertIn("Could not confirm the pick inventory", reply)

        decorate(
            root, picks=dict(declaration, members=[age, read, renewal, draft, "picks-unavailable"])
        )
        code, reply = repo.dotdiw("pick", root, "--json")
        self.assertNotEqual(code, 0, reply)
        self.assertIn("Could not confirm the pick inventory", reply)
        with mock.patch.dict(os.environ, repo.env, clear=True):
            compared = tracker.invoke(
                "operation.compare-what-was-read", {**where, "etags": [view["etag"]]}
            )
        self.assertEqual(
            (compared["status"], compared["reason"]), ("failed", "adapter-failed"), compared
        )


class InlinePickWorkspace(_TestBase):
    workspace: "Repo | Home"

    def formula(self, name, body):
        with open(
            os.path.join(self.workspace.path, name + ".formula-picks.toml"), "w", encoding="utf-8"
        ) as file:
            file.write('formula = "%s"\n%s' % (name, body))

    def ask(self, *args):
        code, reply = self.workspace.dotdiw(*args)
        self.assertEqual(code, 0, reply)
        return json.loads(reply) if "--json" in args else reply

    def refused(self, *args):
        code, reply = self.workspace.dotdiw(*args)
        self.assertNotEqual(code, 0, reply)
        self.assertNotIn("Traceback", reply)
        return reply


class InlinePickReview(InlinePickWorkspace):
    if TYPE_CHECKING:

        def native_parent(self, child: str, parent: str | None) -> None: ...
        def native_need(self, waiter: str, needed: str) -> None: ...

    def test_foreign_member_inherits_its_native_parents_filter(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "dispatch"\n')
        self.formula("second", '[[steps]]\nid = "sign-off"\n')
        gate, dispatch = self.ask("formula", "pour", "order", "--json")["stepIds"]
        (attached,) = self.ask("formula", "pour", "second", "--json")["stepIds"]
        self.ask("update", attached, "--parent", dispatch)
        self.ask("pick", gate, "filter-out", "--basis", self.ask("pick", gate, "--json")["basis"])
        self.assertNotIn(attached, {row["id"] for row in self.ask("ready", "--json")})
        self.refused("update", attached, "--status", "in_progress")
        self.refused("close", attached)
        self.assertEqual(self.ask("show", attached, "--json")["status"], "open")

    def test_report_respects_the_filter_on_a_completed_prerequisites_run(self):
        self.formula("order", '[[steps]]\nid = "audit"\n[[steps]]\npick = "Accepted order"\n')
        self.formula("consumer", '[[steps]]\npick = "Accept delivery"\n[[steps]]\nid = "ship"\n')
        audit, intake = self.ask("formula", "pour", "order", "--json")["stepIds"]
        consumer = self.ask("formula", "pour", "consumer", "--json")
        gate, _ = consumer["stepIds"]
        self.ask("dep", "add", gate, audit)
        self.ask("close", audit)
        self.assertTrue(self.ask("pick", gate, "--json")["reportable"])
        self.ask(
            "pick", intake, "filter-out", "--basis", self.ask("pick", intake, "--json")["basis"]
        )
        checked = self.ask("pick", gate, "--json")
        self.assertFalse(checked["reportable"], checked)
        self.assertNotIn(gate, {row["id"] for row in self.ask("ready", "--json")})
        self.refused("pick", gate, "filter-out", "--basis", checked["basis"])
        self.assertEqual(self.ask("pick", gate, "--json")["history"], [])
        self.assertEqual(self.ask("show", consumer["rootId"], "--json")["status"], "open")

    def test_a_run_inherits_the_hold_on_the_task_above_its_root(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "dispatch"\n')
        self.formula("second", '[[steps]]\npick = "Sign-off"\n[[steps]]\nid = "ship"\n')
        gate, dispatch = self.ask("formula", "pour", "order", "--json")["stepIds"]
        child = self.ask("formula", "pour", "second", "--json")
        intake, ship = child["stepIds"]
        self.assertIn(intake, {row["id"] for row in self.ask("ready", "--json")})
        self.attach_run_under_dispatch(child["rootId"], dispatch)
        self.assertFalse(self.ask("pick", intake, "--json")["reportable"])
        self.ask("pick", gate, "filter-out", "--basis", self.ask("pick", gate, "--json")["basis"])
        checked = self.ask("pick", intake, "--json")
        self.assertFalse(checked["reportable"], checked)
        self.assertFalse(checked["eligible"], checked)
        self.refused("pick", intake, "pass", "--basis", checked["basis"])
        self.assertTrue({intake, ship}.isdisjoint(row["id"] for row in self.ask("ready", "--json")))
        self.refused("close", ship)

    def attach_run_under_dispatch(self, root, dispatch):
        self.native_parent(root, dispatch)

    def test_attached_work_inherits_a_parents_explicit_pick_requirement(self):
        self.formula("supplier", '[[steps]]\npick = "Supplier verified"\n')
        self.formula("consumer", '[[steps]]\npick = "Permit release"\n[[steps]]\nid = "ship"\n')
        (required,) = self.ask("formula", "pour", "supplier", "--json")["stepIds"]
        parent = self.ask("create", "Dispatch", "--json")["id"]
        child = self.ask("create", "Attached work", "--parent", parent, "--json")["id"]
        run = self.ask("formula", "pour", "consumer", "--json")
        gate, _ = run["stepIds"]
        self.attach_run_under_dispatch(run["rootId"], parent)
        self.ask("dep", "add", parent, required)
        self.assertTrue({child, gate}.isdisjoint(row["id"] for row in self.ask("ready", "--json")))
        checked = self.ask("pick", gate, "--json")
        self.assertFalse(checked["reportable"], checked)
        self.refused("pick", gate, "filter-out", "--basis", checked["basis"])
        self.refused("close", child)
        self.assertEqual(self.ask("show", child, "--json")["status"], "open")
        self.ask("pick", required, "pass", "--basis", self.ask("pick", required, "--json")["basis"])
        self.ask("close", child)

    def test_attached_work_inherits_a_cancelled_choice_branch(self):
        self.formula(
            "order",
            """[choice]
options = ["keep", "cancel"]
needs = []
chooser = "human"
[[steps]]
pick = "Accepted order"
[[steps]]
id = "dispatch"
when-choice = "keep"
""",
        )
        self.formula("consumer", '[[steps]]\npick = "Permit release"\n')
        order = self.ask("formula", "pour", "order", "--json")
        outer, dispatch = order["stepIds"]
        self.ask("pick", outer, "pass", "--basis", self.ask("pick", outer, "--json")["basis"])

        def select(*outcome):
            basis = self.ask("choice", order["rootId"], "--json")["choice"]["basis"]
            self.ask("choice", order["rootId"], *outcome, "--basis", basis)

        select("keep")
        child = self.ask("create", "Attached work", "--parent", dispatch, "--json")["id"]
        run = self.ask("formula", "pour", "consumer", "--json")
        (gate,) = run["stepIds"]
        self.attach_run_under_dispatch(run["rootId"], dispatch)
        attached = self.ask("pick", gate, "--json")
        self.assertTrue(attached["reportable"], attached)
        select("--reopen")
        select("cancel")
        self.assertTrue({child, gate}.isdisjoint(row["id"] for row in self.ask("ready", "--json")))
        checked = self.ask("pick", gate, "--json")
        self.assertFalse(checked["reportable"], checked)
        self.refused("pick", gate, "pass", "--basis", checked["basis"])
        self.refused("close", child)

    def test_an_attachment_round_trip_retires_issued_and_accepted_pick_bases(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "dispatch"\n')
        self.formula("consumer", '[[steps]]\npick = "Permit release"\n[[steps]]\nid = "ship"\n')
        _, dispatch = self.ask("formula", "pour", "order", "--json")["stepIds"]
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                run = self.ask("formula", "pour", "consumer", "--json")
                gate, ship = run["stepIds"]
                basis = self.ask("pick", gate, "--json")["basis"]
                if accepted:
                    self.ask("pick", gate, "pass", "--basis", basis)
                self.attach_run_under_dispatch(run["rootId"], dispatch)
                self.refused("close", ship)
                self.native_parent(run["rootId"], None)
                restored = self.ask("pick", gate, "--json")
                self.assertNotEqual(restored["basis"], basis)
                self.refused("pick", gate, "filter-out", "--basis", basis)
                self.refused("close", ship)

    def test_an_independent_child_bypasses_inner_picks_but_inherits_an_outer_hold(self):
        self.formula("outer-check", '[[steps]]\npick = "External approval"\n')
        self.formula("inner", '[[steps]]\npick = "Independent approval"\n')
        (external,) = self.ask("formula", "pour", "outer-check", "--json")["stepIds"]
        parent = self.ask("create", "Dispatch", "--json")["id"]
        self.ask("dep", "add", parent, external)
        inner = self.ask("formula", "pour", "inner", "--json")
        self.attach_run_under_dispatch(inner["rootId"], parent)
        child = self.ask("create", "Independent sign-off", "--parent", inner["rootId"], "--json")[
            "id"
        ]
        self.assertNotIn(child, {row["id"] for row in self.ask("ready", "--json")})
        self.refused("update", child, "--status", "in_progress")
        self.refused("close", child)
        self.assertEqual(self.ask("show", child, "--json")["status"], "open")
        self.ask("pick", external, "pass", "--basis", self.ask("pick", external, "--json")["basis"])
        self.ask("update", child, "--status", "in_progress")
        self.ask("close", child)
        self.assertEqual(self.ask("pick", inner["stepIds"][0], "--json")["state"], "unevaluated")

    def check_an_intervening_root_passes_on_explicit_pick_needs(self):
        self.formula("approval", '[[steps]]\npick = "External approval"\n')
        self.formula("review", '[[steps]]\npick = "Independent approval"\n')
        self.formula("release", '[[steps]]\npick = "Delivery applies"\n[[steps]]\nid = "ship"\n')
        (external,) = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        review = self.ask("formula", "pour", "review", "--json")
        release = self.ask("formula", "pour", "release", "--json")
        gate, _ = release["stepIds"]
        self.attach_run_under_dispatch(release["rootId"], review["rootId"])
        self.assertTrue(self.ask("pick", gate, "--json")["reportable"])
        self.ask("dep", "add", review["rootId"], external)
        waiting = self.ask("pick", gate, "--json")
        self.assertFalse(waiting["reportable"], waiting)
        self.refused("pick", gate, "filter-out", "--basis", waiting["basis"])
        self.assertEqual(self.ask("pick", gate, "--json")["history"], [])
        self.ask("pick", external, "pass", "--basis", self.ask("pick", external, "--json")["basis"])
        unheld = self.ask("pick", gate, "--json")
        self.assertTrue(unheld["reportable"], unheld)
        self.assertEqual(self.ask("pick", review["stepIds"][0], "--json")["state"], "unevaluated")
        self.ask("pick", gate, "filter-out", "--basis", unheld["basis"])

    def check_a_choice_waits_for_its_parents_explicit_pick(self, *, mixed=True):
        self.formula("approval", '[[steps]]\npick = "External approval"\n')
        inspection_step = '[[steps]]\npick = "Inspection current"\n' if mixed else ""
        self.formula(
            "release",
            f"""[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
{inspection_step}[[steps]]
id = "send"
when-choice = "send"
""",
        )
        (external,) = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        parent = self.ask("create", "Dispatch", "--json")["id"]
        release = self.ask("formula", "pour", "release", "--json")
        root = release["rootId"]
        *inspections, send = release["stepIds"]
        self.attach_run_under_dispatch(root, parent)
        self.assertTrue(self.ask("choice", root, "--json")["choice"]["prerequisitesMet"])
        self.ask("dep", "add", parent, external)
        waiting = self.ask("choice", root, "--json")["choice"]
        self.assertFalse(waiting["prerequisitesMet"], waiting)
        self.refused("choice", root, "send", "--basis", waiting["basis"])
        self.assertFalse(self.ask("show", root, "--json").get("choiceRecords"))
        self.ask("pick", external, "pass", "--basis", self.ask("pick", external, "--json")["basis"])
        for inspection in inspections:
            self.ask(
                "pick",
                inspection,
                "pass",
                "--basis",
                self.ask("pick", inspection, "--json")["basis"],
            )
        self.assertNotIn(send, {row["id"] for row in self.ask("ready", "--json")})
        cleared = self.ask("choice", root, "--json")["choice"]
        self.assertTrue(cleared["prerequisitesMet"], cleared)
        self.ask("choice", root, "send", "--basis", cleared["basis"])
        self.assertIn(send, {row["id"] for row in self.ask("ready", "--json")})

    def check_a_callers_choice_waits_for_its_own_explicit_pick(self):
        self.formula("approval", '[[steps]]\npick = "External approval"\n')
        self.formula(
            "detail",
            """[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
[[steps]]
pick = "Inspection current"
[[steps]]
id = "send"
when-choice = "send"
""",
        )
        self.formula("wrapper", '[[steps]]\nid = "review"\nformula = "detail"\n')
        (required,) = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        poured = self.ask("formula", "pour", "wrapper", "--json")
        (caller,) = poured["stepIds"]

        def read_choice():
            run = self.ask("choice", poured["rootId"], "--json")
            return next(call["choice"] for call in run["calls"] if call["item"] == caller)

        self.assertTrue(read_choice()["prerequisitesMet"])
        self.ask("dep", "add", caller, required)
        blocked = read_choice()
        self.assertFalse(blocked["prerequisitesMet"], blocked)
        self.refused("choice", caller, "send", "--basis", blocked["basis"])
        self.assertFalse(self.ask("show", caller, "--json").get("choiceRecords"))
        self.ask("pick", required, "pass", "--basis", self.ask("pick", required, "--json")["basis"])
        cleared = read_choice()
        self.assertTrue(cleared["prerequisitesMet"], cleared)
        self.ask("choice", caller, "send", "--basis", cleared["basis"])

    def check_stale_pick_holds_a_selected_branch_and_retires_its_basis(self, change_evidence):
        self.formula("approval", '[[steps]]\nid = "prepare"\n[[steps]]\npick = "Approved"\n')
        self.formula(
            "release",
            """[choice]
options = ["send", "hold"]
needs = ["assessment"]
chooser = "human"
[[steps]]
pick = "Intake accepted"
[[steps]]
id = "assessment"
[[steps]]
id = "ship"
when-choice = "send"
""",
        )
        prep, external = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        release = self.ask("formula", "pour", "release", "--json")
        root, (intake, assessment, ship) = release["rootId"], release["stepIds"]
        self.ask("dep", "add", assessment, external)
        self.ask("close", prep)
        for pick in (external, intake):
            self.ask("pick", pick, "pass", "--basis", self.ask("pick", pick, "--json")["basis"])
        self.ask("close", assessment)
        before = self.ask("choice", root, "--json")["choice"]
        self.assertTrue(before["prerequisitesMet"], before)
        self.ask("choice", root, "send", "--basis", before["basis"])
        self.assertIn(ship, {item["id"] for item in self.ask("ready", "--json")})
        change_evidence(prep)
        held = self.ask("choice", root, "--json")["choice"]
        self.assertFalse(held["prerequisitesMet"], held)
        self.assertNotIn(ship, {item["id"] for item in self.ask("ready", "--json")})
        self.refused("update", ship, "--status", "in_progress")
        self.refused("close", ship)
        self.assertEqual(self.ask("show", ship, "--json")["status"], "open")
        self.ask("pick", external, "pass", "--basis", self.ask("pick", external, "--json")["basis"])
        fresh = self.ask("choice", root, "--json")["choice"]
        self.assertTrue(fresh["prerequisitesMet"], fresh)
        self.assertNotEqual(fresh["basis"], before["basis"])
        self.refused("choice", root, "send", "--basis", before["basis"])
        self.assertNotIn(ship, {item["id"] for item in self.ask("ready", "--json")})
        self.ask("choice", root, "send", "--basis", fresh["basis"])
        self.ask("close", ship)

    def check_replacing_a_pick_link_retires_an_unused_choice_basis(self):
        self.formula("approval", '[[steps]]\npick = "Approved"\n')
        self.formula(
            "release",
            """[choice]
options = ["send", "hold"]
needs = ["assessment"]
chooser = "human"
[[steps]]
pick = "Intake accepted"
[[steps]]
id = "assessment"
[[steps]]
id = "ship"
when-choice = "send"
""",
        )
        (external,) = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        release = self.ask("formula", "pour", "release", "--json")
        root, (intake, assessment, ship) = release["rootId"], release["stepIds"]
        for pick in (external, intake):
            self.ask("pick", pick, "pass", "--basis", self.ask("pick", pick, "--json")["basis"])
        self.ask("close", assessment)
        parent = self.ask("create", "Dispatch", "--json")["id"]
        self.native_parent(assessment, parent)
        self.ask("dep", "add", parent, external)

        def basis():
            return self.ask("choice", root, "--json")["choice"]["basis"]

        original = basis()
        self.assertTrue(self.ask("choice", root, "--json")["choice"]["prerequisitesMet"])
        self.ask("dep", "add", parent, external)
        self.assertEqual(basis(), original)
        self.ask("dep", "remove", parent, external)
        self.assertNotEqual(basis(), original)
        self.ask("dep", "add", parent, external)
        fresh = basis()
        self.assertNotEqual(fresh, original)
        self.refused("choice", root, "send", "--basis", original)
        self.assertNotIn(ship, {item["id"] for item in self.ask("ready", "--json")})
        self.ask("choice", root, "send", "--basis", fresh)
        self.assertIn(ship, {item["id"] for item in self.ask("ready", "--json")})

    def check_temporary_pick_requirement_retires_an_unused_choice_basis(self):
        self.formula("approval", '[[steps]]\npick = "External approval"\n')
        self.formula(
            "choice-detail",
            """[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
[[steps]]
id = "delivery"
when-choice = "send"
""",
        )
        self.formula(
            "wrapper",
            """[[steps]]
id = "dispatch"
formula = "choice-detail"
[[steps]]
id = "separate"
formula = "approval"
""",
        )
        (external,) = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        run = self.ask("formula", "pour", "wrapper", "--json")
        root, (caller, _) = run["rootId"], run["stepIds"]

        def read():
            result = self.ask("choice", root, "--json")
            return next(entry["choice"] for entry in result["calls"] if entry["item"] == caller)

        before = read()
        self.assertTrue(before["prerequisitesMet"], before)
        self.ask("dep", "add", caller, external)
        self.assertFalse(read()["prerequisitesMet"])
        self.ask("dep", "remove", caller, external)
        fresh = read()
        self.assertTrue(fresh["prerequisitesMet"], fresh)
        self.assertNotEqual(fresh["basis"], before["basis"])
        self.refused("choice", caller, "send", "--basis", before["basis"])
        self.ask("choice", caller, "send", "--basis", fresh["basis"])

    def check_nested_choice_waits_for_the_enclosing_branch(self):
        self.formula(
            "detail",
            """[choice]
options = ["publish", "skip"]
needs = []
chooser = "human"
[[steps]]
id = "delivery"
when-choice = "publish"
""",
        )
        self.formula(
            "wrapper",
            """[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
[[steps]]
pick = "Intake accepted"
[[steps]]
id = "dispatch"
formula = "detail"
when-choice = "send"
""",
        )
        run = self.ask("formula", "pour", "wrapper", "--json")
        root, (intake, caller) = run["rootId"], run["stepIds"]
        self.ask("pick", intake, "pass", "--basis", self.ask("pick", intake, "--json")["basis"])

        def read():
            result = self.ask("choice", root, "--json")
            inner = next(entry["choice"] for entry in result["calls"] if entry["item"] == caller)
            (delivery,) = [
                row["item"]["id"] for row in result["items"] if row["item"].get("within") == caller
            ]
            return result["choice"], inner, delivery

        outer, held, delivery = read()
        self.assertFalse(held["prerequisitesMet"], held)
        self.refused("choice", caller, "publish", "--basis", held["basis"])
        self.assertFalse(self.ask("show", caller, "--json").get("choiceRecords"))
        self.ask("choice", root, "send", "--basis", outer["basis"])
        _, fresh, _ = read()
        self.assertTrue(fresh["prerequisitesMet"], fresh)
        self.assertNotEqual(fresh["basis"], held["basis"])
        self.refused("choice", caller, "publish", "--basis", held["basis"])
        self.assertNotIn(delivery, {row["id"] for row in self.ask("ready", "--json")})
        self.ask("choice", caller, "publish", "--basis", fresh["basis"])
        self.assertIn(delivery, {row["id"] for row in self.ask("ready", "--json")})

    def check_attached_choice_requires_current_parent_approval(self, *, mixed=True):
        body = """[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
[[steps]]
id = "ship"
when-choice = "send"
"""
        if mixed:
            body += '[[steps]]\npick = "Confirm receipt"\n'
        self.formula("parent-release", body)
        self.formula("child-release", body)
        parent = self.ask("formula", "pour", "parent-release", "--json")
        child = self.ask("formula", "pour", "child-release", "--json")
        root, attached, delivery = parent["rootId"], child["rootId"], child["stepIds"][0]
        self.attach_run_under_dispatch(attached, parent["stepIds"][0])

        def choice(owner):
            return self.ask("choice", owner, "--json")["choice"]

        before_approval = choice(attached)
        self.assertFalse(before_approval["prerequisitesMet"], before_approval)
        self.ask("choice", root, "send", "--basis", choice(root)["basis"])
        before_reopen = choice(attached)
        self.assertTrue(before_reopen["prerequisitesMet"], before_reopen)
        self.assertNotEqual(before_reopen["basis"], before_approval["basis"])
        self.refused("choice", attached, "send", "--basis", before_approval["basis"])

        self.ask("choice", root, "--reopen", "--basis", choice(root)["basis"])
        self.assertFalse(choice(attached)["prerequisitesMet"])
        self.ask("choice", root, "send", "--basis", choice(root)["basis"])
        current = choice(attached)
        self.assertTrue(current["prerequisitesMet"], current)
        self.assertNotEqual(current["basis"], before_reopen["basis"])
        self.refused("choice", attached, "send", "--basis", before_reopen["basis"])
        self.assertFalse(self.ask("show", attached, "--json").get("choiceRecords"))
        self.assertNotIn(delivery, {row["id"] for row in self.ask("ready", "--json")})
        self.refused("update", delivery, "--status", "in_progress")
        self.refused("close", delivery)
        self.assertEqual(self.ask("show", delivery, "--json")["status"], "open")

        self.ask("choice", attached, "send", "--basis", current["basis"])
        self.assertIn(delivery, {row["id"] for row in self.ask("ready", "--json")})
        self.ask("update", delivery, "--status", "in_progress")
        self.assertEqual(self.ask("show", delivery, "--json")["status"], "in_progress")

    def check_choice_inputs_require_current_parent_approval(self, *, mixed=True):
        def pour(name, *, inputs=False, verify=False):
            body = 'verify-using = ["run:inspect {{ assessment.ref }}"]\n' if verify else ""
            needs = '["assessment"]' if inputs and not verify else "[]"
            body += f'[choice]\noptions = ["send", "hold"]\nneeds = {needs}\nchooser = "human"\n'
            if inputs:
                body += '[[steps]]\nid = "assessment"\n'
            if verify:
                body += '[steps.claim]\nstatement = "Assessment {{ ref }}"\n"ref:" = {}\n'
            body += '[[steps]]\nid = "ship"\nwhen-choice = "send"\n'
            if mixed:
                body += '[[steps]]\npick = "Confirm receipt"\n'
            self.formula(name, body)
            return self.ask("formula", "pour", name, "--json")

        def choice(owner):
            return self.ask("choice", owner, "--json")["choice"]

        parent = pour("authorize")
        root, branch = parent["rootId"], parent["stepIds"][0]
        verification_parent = branch
        if not mixed:
            self.formula("routing", '[[steps]]\nid = "route-assessment"\n')
            routing = self.ask("formula", "pour", "routing", "--json")
            self.attach_run_under_dispatch(routing["rootId"], branch)
            (verification_parent,) = routing["stepIds"]
            elsewhere = self.ask("create", "Routing support", "--json")["id"]
            self.attach_run_under_dispatch(verification_parent, elsewhere)
        releases = {}
        for verify in (False, True):
            release = pour(
                "verified-release" if verify else "required-release", inputs=True, verify=verify
            )
            assessment, delivery = release["stepIds"][:2]
            if verify:
                self.ask("claim", assessment, "ref: confirmed")
            self.ask("close", assessment)
            self.attach_run_under_dispatch(assessment, verification_parent if verify else branch)
            released = release["rootId"]
            initial = choice(released)
            self.assertFalse(initial["prerequisitesMet"], initial)
            self.refused("choice", released, "send", "--basis", initial["basis"])
            self.refused("update", delivery, "--status", "in_progress")
            releases[released] = (delivery, initial)

        self.ask("choice", root, "send", "--basis", choice(root)["basis"])
        before_reopen = {}
        for released, (_, initial) in releases.items():
            current = choice(released)
            self.assertTrue(current["prerequisitesMet"], current)
            self.assertNotEqual(current["basis"], initial["basis"])
            self.refused("choice", released, "send", "--basis", initial["basis"])
            before_reopen[released] = current["basis"]

        self.ask("choice", root, "--reopen", "--basis", choice(root)["basis"])
        for released in releases:
            self.assertFalse(choice(released)["prerequisitesMet"])
        self.ask("choice", root, "send", "--basis", choice(root)["basis"])

        for released, (delivery, _) in releases.items():
            current = choice(released)
            self.assertTrue(current["prerequisitesMet"], current)
            self.assertNotEqual(current["basis"], before_reopen[released])
            self.refused("choice", released, "send", "--basis", before_reopen[released])
            self.assertFalse(self.ask("show", released, "--json").get("choiceRecords"))
            self.assertNotIn(delivery, {row["id"] for row in self.ask("ready", "--json")})
            self.refused("update", delivery, "--status", "in_progress")
            self.refused("close", delivery)
            self.ask("choice", released, "send", "--basis", current["basis"])
            self.assertIn(delivery, {row["id"] for row in self.ask("ready", "--json")})
            self.ask("update", delivery, "--status", "in_progress")

    def check_an_intervening_root_detachment_retires_pick_bases(self):
        self.formula("order", '[[steps]]\npick = "Order accepted"\n[[steps]]\nid = "dispatch"\n')
        self.formula("review", '[[steps]]\npick = "Review complete"\n')
        self.formula("delivery", '[[steps]]\npick = "Delivery permitted"\n[[steps]]\nid = "ship"\n')
        _, held = self.ask("formula", "pour", "order", "--json")["stepIds"]
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                intervening = self.ask("formula", "pour", "review", "--json")["rootId"]
                parent = self.ask(
                    "create", "Independent sign-off", "--parent", intervening, "--json"
                )["id"]
                delivery = self.ask("formula", "pour", "delivery", "--json")
                gate, ship = delivery["stepIds"]
                self.native_parent(delivery["rootId"], parent)
                original = self.ask("pick", gate, "--json")
                self.assertTrue(original["reportable"], original)
                if accepted:
                    self.ask("pick", gate, "pass", "--basis", original["basis"])
                self.native_parent(intervening, held)
                self.assertFalse(self.ask("pick", gate, "--json")["reportable"])
                self.native_parent(intervening, None)
                restored = self.ask("pick", gate, "--json")
                self.assertNotEqual(restored["basis"], original["basis"])
                self.assertEqual(restored["state"], "stale" if accepted else "unevaluated")
                self.refused("pick", gate, "filter-out", "--basis", original["basis"])
                self.refused("close", ship)
                self.ask("pick", gate, "pass", "--basis", restored["basis"])
                self.ask("close", ship)

    def test_a_nested_pick_inherits_the_callers_explicit_pick_dependency(self):
        self.formula("external-check", '[[steps]]\npick = "External approval"\n')
        self.formula("inspection", '[[steps]]\npick = "Inspection applies"\n')
        self.formula("release", '[[steps]]\nid = "inspection"\nformula = "inspection"\n')
        (external,) = self.ask("formula", "pour", "external-check", "--json")["stepIds"]
        run = self.ask("formula", "pour", "release", "--json")
        (nested,) = self.ask("pick", run["rootId"], "--json")["picks"]
        caller, gate = nested["within"], nested["item"]
        self.ask("dep", "add", caller, external)
        held = self.ask("pick", gate, "--json")
        self.assertFalse(held["reportable"], held)
        self.refused("pick", gate, "filter-out", "--basis", held["basis"])
        self.assertEqual(self.ask("show", run["rootId"], "--json")["status"], "open")
        self.ask("pick", external, "pass", "--basis", self.ask("pick", external, "--json")["basis"])
        self.assertTrue(self.ask("pick", gate, "--json")["reportable"])

    def test_an_ancestors_dependency_round_trip_retires_pick_authorization(self):
        self.formula("release", '[[steps]]\npick = "Permit release"\n[[steps]]\nid = "ship"\n')
        run = self.ask("formula", "pour", "release", "--json")
        gate, ship = run["stepIds"]
        parent = self.ask("create", "Dispatch", "--json")["id"]
        required = self.ask("create", "Approval", "--json")["id"]
        self.attach_run_under_dispatch(run["rootId"], parent)
        original = self.ask("pick", gate, "--json")["basis"]
        self.ask("pick", gate, "pass", "--basis", original)
        self.ask("dep", "add", parent, required)
        self.refused("close", ship)
        self.ask("dep", "remove", parent, required)
        changed = self.ask("pick", gate, "--json")
        self.assertNotEqual(changed["basis"], original)
        self.assertEqual(changed["state"], "stale", changed)
        self.refused("pick", gate, "filter-out", "--basis", original)
        self.refused("close", ship)

    def check_pick_own_child_round_trip(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "ship"\n')
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                run = self.ask("formula", "pour", "order", "--json")
                gate, ship = run["stepIds"]
                basis = self.ask("pick", gate, "--json")["basis"]
                if accepted:
                    self.ask("pick", gate, "pass", "--basis", basis)
                etag = self.ask("pick", run["rootId"], "--json")["etag"]
                signoff = self.ask("create", "Sign-off", "--json")["id"]
                self.native_parent(signoff, gate)
                self.assertNotEqual(self.ask("pick", gate, "--json")["basis"], basis)
                self.native_parent(signoff, None)
                restored = self.ask("pick", gate, "--json")
                self.assertNotEqual(restored["basis"], basis)
                self.assertNotEqual(self.ask("pick", run["rootId"], "--json")["etag"], etag)
                self.refused("pick", gate, "filter-out", "--basis", basis)
                self.refused("close", ship)

    def test_the_choice_that_skipped_a_step_is_part_of_the_pick_basis(self):
        self.formula(
            "order",
            """[choice]
options = ["manual", "defer", "automatic"]
needs = []
chooser = "human"
[[steps]]
id = "automate"
when-choice = "automatic"
[[steps]]
pick = "Permit delivery"
[[steps]]
id = "deliver"
""",
        )
        poured = self.ask("formula", "pour", "order", "--json")
        root, (_, gate, delivery) = poured["rootId"], poured["stepIds"]

        def choice():
            return self.ask("choice", root, "--json")["choice"]["basis"]

        self.ask("choice", root, "manual", "--basis", choice())
        checked = self.ask("pick", gate, "--json")
        self.assertTrue(checked["reportable"], checked)
        passed = self.ask("pick", gate, "pass", "--basis", checked["basis"], "--json")
        self.assertEqual(passed["state"], "passed", passed)
        self.ask("choice", root, "--reopen", "--basis", choice())
        self.ask("choice", root, "defer", "--basis", choice())
        changed = self.ask("pick", gate, "--json")
        self.assertEqual(changed["state"], "stale", changed)
        self.assertNotEqual(changed["basis"], checked["basis"])
        self.refused("close", delivery)

    def test_a_pick_cannot_wait_for_work_that_waits_on_it(self):
        self.formula(
            "order",
            '[[steps]]\nid = "audit"\n[[steps]]\npick = "Pass audit"\n[[steps]]\nid = "ship"\n',
        )
        audit, gate, ship = self.ask("formula", "pour", "order", "--json")["stepIds"]
        self.assertRegex(self.refused("dep", "add", audit, gate), "cycle|waits on it")
        signoff = self.ask("create", "Sign-off", "--parent", ship, "--json")["id"]
        self.assertRegex(self.refused("dep", "add", audit, signoff), "cycle|waits on it")
        self.assertEqual(self.ask("show", audit, "--json").get("needs") or [], [])
        self.native_need(audit, gate)
        self.ask("dep", "remove", audit, gate)
        self.assertEqual(self.ask("show", audit, "--json").get("needs") or [], [])
        self.ask("close", audit)

    def test_observed_child_round_trip_retires_issued_and_accepted_bases(self):
        self.formula(
            "order",
            '[[steps]]\nid = "audit"\n[[steps]]\npick = "Pass audit"\n[[steps]]\nid = "ship"\n',
        )
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                poured = self.ask("formula", "pour", "order", "--json")
                root, (audit, gate, ship) = poured["rootId"], poured["stepIds"]
                self.ask("close", audit)
                basis = self.ask("pick", gate, "--json")["basis"]
                if accepted:
                    self.ask("pick", gate, "pass", "--basis", basis)
                etag = self.ask("pick", root, "--json")["etag"]
                signoff = self.ask("create", "Sign-off", "--json")["id"]
                self.native_parent(signoff, audit)
                changed = self.ask("pick", gate, "--json")
                self.assertFalse(changed["reportable"], changed)
                self.assertNotEqual(changed["basis"], basis)
                self.native_parent(signoff, None)
                restored = self.ask("pick", gate, "--json")
                self.assertNotEqual(restored["basis"], basis)
                self.assertNotEqual(self.ask("pick", root, "--json")["etag"], etag)
                self.refused("pick", gate, "filter-out", "--basis", basis)
                self.refused("close", ship)


class LocalInlinePickReview(InlinePickReview, unittest.TestCase):
    workspace: Repo

    def test_unrelated_pick_preserves_existing_and_first_approvals(self):
        decision = """[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
[[steps]]
id = "dispatch"
when-choice = "send"
"""
        self.formula("authority", decision)
        self.formula("release", decision)
        self.formula("roster", '[[steps]]\npick = "Roster complete"\n')

        def choice(owner):
            return self.ask("choice", owner, "--json")["choice"]

        authority = self.ask("formula", "pour", "authority", "--json")
        parent, (branch,) = authority["rootId"], authority["stepIds"]
        self.ask("choice", parent, "send", "--basis", choice(parent)["basis"])
        signoff = self.ask("create", "Approved assessment", "--parent", branch, "--json")["id"]
        self.ask("close", signoff)
        releases = []
        for inherited, selected in ((False, True), (True, True), (False, False)):
            release = self.ask("formula", "pour", "release", "--json")
            root, (delivery,) = release["rootId"], release["stepIds"]
            waiter = root
            if inherited:
                waiter = self.ask("create", "Coordination", "--json")["id"]
                self.ask("update", root, "--parent", waiter)
            self.ask("dep", "add", waiter, signoff)
            basis = choice(root)["basis"]
            if selected:
                self.ask("choice", root, "send", "--basis", basis)
            releases.append((root, delivery, basis, selected))

        self.ask("formula", "pour", "roster")
        ready = {row["id"] for row in self.ask("ready", "--json")}
        for root, delivery, basis, selected in releases:
            with self.subTest(release=root):
                after = choice(root)
                self.assertTrue(after["prerequisitesMet"], after)
                self.assertEqual(after["status"], "filled" if selected else "open")
                self.assertEqual(after["basis"], basis)
                self.assertEqual(delivery in ready, selected)
                for _ in range(2):
                    self.ask("choice", root, "send", "--basis", choice(root)["basis"])
                self.assertIn(delivery, {row["id"] for row in self.ask("ready", "--json")})

    def test_choice_inputs_require_current_parent_approval(self):
        self.check_choice_inputs_require_current_parent_approval()

    def test_choice_inputs_require_current_parent_approval_without_picks(self):
        self.check_choice_inputs_require_current_parent_approval(mixed=False)

    def test_attached_choice_requires_current_parent_approval(self):
        self.check_attached_choice_requires_current_parent_approval()

    def test_attached_choice_requires_current_parent_approval_without_picks(self):
        self.check_attached_choice_requires_current_parent_approval(mixed=False)

    def test_temporary_pick_requirement_retires_an_unused_choice_basis(self):
        self.check_temporary_pick_requirement_retires_an_unused_choice_basis()

    def test_nested_choice_waits_for_the_enclosing_branch(self):
        self.check_nested_choice_waits_for_the_enclosing_branch()

    def setUp(self):
        self.workspace = Repo(tracker="local")
        self.addCleanup(self.workspace.close)
        self.ask("init", "--prefix", "review")

    def native_parent(self, child, parent):
        self.ask("update", child, "--parent", parent or "")

    def test_an_intervening_root_detachment_retires_pick_bases(self):
        self.check_an_intervening_root_detachment_retires_pick_bases()

    def test_an_intervening_root_passes_on_explicit_pick_needs(self):
        self.check_an_intervening_root_passes_on_explicit_pick_needs()

    def test_a_choice_waits_for_its_parents_explicit_pick(self):
        self.check_a_choice_waits_for_its_parents_explicit_pick()

    def test_a_choice_only_run_waits_for_external_pick_evidence(self):
        self.check_a_choice_waits_for_its_parents_explicit_pick(mixed=False)

    def test_a_callers_choice_waits_for_its_own_explicit_pick(self):
        self.check_a_callers_choice_waits_for_its_own_explicit_pick()

    def test_stale_pick_holds_a_selected_branch_and_retires_its_basis(self):
        self.check_stale_pick_holds_a_selected_branch_and_retires_its_basis(
            lambda prep: self.ask("update", prep, "--title", "Revised approval evidence")
        )

    def test_replacing_a_pick_link_retires_an_unused_choice_basis(self):
        self.check_replacing_a_pick_link_retires_an_unused_choice_basis()

    def test_registered_pick_adapter_reads_and_records_the_same_choice_basis(self):
        self.formula(
            "release",
            """[choice]
options = ["send", "hold"]
needs = ["assessment"]
chooser = "human"
[[steps]]
pick = "Intake accepted"
[[steps]]
id = "assessment"
[[steps]]
id = "ship"
when-choice = "send"
""",
        )
        run = self.ask("formula", "pour", "release", "--json")
        intake, assessment, _ = run["stepIds"]
        self.ask("pick", intake, "pass", "--basis", self.ask("pick", intake, "--json")["basis"])
        self.ask("close", assessment)
        with mock.patch.dict(os.environ, self.workspace.env, clear=True):
            module = load_module("dotdiw_registered_pick_proofs")
            alias = "review-adapter"
            module.register_tracker(
                alias, dict(module.LOCAL, info=dict(module.LOCAL["info"], name=alias))
            )
            where = dict(root=self.workspace.path, id=run["rootId"])

            def read(tracker):
                result = module.invoke("operation.read-run", dict(where, tracker=tracker))
                self.assertEqual(result["status"], "completed", result)
                return result["run"]["choice"]

            basis = read(alias)["basis"]
            self.assertEqual(basis, read("local")["basis"])
            result = module.invoke(
                "operation.record-the-choice",
                dict(where, tracker=alias, outcome="send", basis=basis),
            )
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(read(alias)["outcome"], "send")
            self.assertEqual(read(alias), read("local"))

    def test_run_etag_includes_member_eligibility_without_a_choice(self):
        self.formula("approval", '[[steps]]\nid = "prepare"\n[[steps]]\npick = "Approved"\n')
        self.formula("delivery", '[[steps]]\nid = "ship"\n')
        self.formula(
            "audit",
            '[[steps]]\nid = "audit"\n[steps.claim]\nstatement = "State {{ state }}"\n"state:" = {}\n',
        )
        prep, external = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        delivery = self.ask("formula", "pour", "delivery", "--json")
        (ship,) = delivery["stepIds"]
        (audit,) = self.ask("formula", "pour", "audit", "--json")["stepIds"]
        self.ask("dep", "add", ship, external)
        self.ask("close", prep)
        self.ask("pick", external, "pass", "--basis", self.ask("pick", external, "--json")["basis"])

        def read():
            with mock.patch.dict(os.environ, self.workspace.env, clear=True):
                module = load_module("dotdiw_eligible_run_read")
                reply = module.invoke(
                    "operation.read-run",
                    dict(root=self.workspace.path, tracker="local", id=delivery["rootId"]),
                )
            self.assertEqual(reply["status"], "completed", reply)
            run = reply["run"]
            return run["etag"], next(
                row["eligible"] for row in run["items"] if row["item"]["id"] == ship
            )

        old, eligible = read()
        self.assertTrue(eligible)
        self.ask("update", prep, "--title", "Revised approval evidence")
        current, eligible = read()
        self.assertFalse(eligible)
        self.assertNotEqual(current, old)
        with mock.patch.dict(os.environ, self.workspace.env, clear=True):
            module = load_module("dotdiw_eligible_run_etag")
            reply = module.invoke(
                "operation.record-claim",
                dict(
                    root=self.workspace.path,
                    tracker="local",
                    id=audit,
                    values=[dict(label="state", text="approved")],
                    etags=[old],
                ),
            )
        self.assertEqual(reply.get("reason"), "changed-since-read", reply)
        self.assertFalse(self.ask("show", audit, "--json").get("values"))

    def test_choice_run_etag_retires_when_external_pick_preparation_changes(self):
        self.formula("approval", '[[steps]]\nid = "prepare"\n[[steps]]\npick = "Approved"\n')
        self.formula(
            "release",
            """[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
[[steps]]
id = "send"
when-choice = "send"
""",
        )
        self.formula(
            "audit",
            '[[steps]]\nid = "audit"\n[steps.claim]\nstatement = "Review {{ ref }}"\n"ref:" = {}\n',
        )
        prep, pick = self.ask("formula", "pour", "approval", "--json")["stepIds"]
        parent = self.ask("create", "Dispatch", "--json")["id"]
        root = self.ask("formula", "pour", "release", "--json")["rootId"]
        self.attach_run_under_dispatch(root, parent)
        self.ask("dep", "add", parent, pick)
        self.ask("close", prep)
        self.ask("pick", pick, "pass", "--basis", self.ask("pick", pick, "--json")["basis"])
        (audit,) = self.ask("formula", "pour", "audit", "--json")["stepIds"]
        before = self.ask("choice", root, "--json")
        self.assertTrue(before["choice"]["prerequisitesMet"], before)
        self.ask("update", prep, "--title", "Revised evidence")
        after = self.ask("choice", root, "--json")
        self.assertFalse(after["choice"]["prerequisitesMet"], after)
        self.assertNotEqual(after["etag"], before["etag"])
        with mock.patch.dict(os.environ, self.workspace.env, clear=True):
            module = load_module("dotdiw_choice_pick_comparison")
            where = dict(root=self.workspace.path, tracker="local", etags=[before["etag"]])
            compared = module.invoke("operation.compare-what-was-read", where)
            self.assertEqual(compared.get("changed"), [before["etag"]], compared)
            written = module.invoke(
                "operation.record-claim",
                dict(where, id=audit, values=[dict(label="ref", text="approved")]),
            )
        self.assertEqual(written.get("reason"), "changed-since-read", written)
        self.assertFalse(self.ask("show", audit, "--json").get("values"))

    def native_need(self, waiter, needed):
        with sqlite3.connect(os.path.join(self.workspace.workspace(), "dotdiw.sqlite")) as conn:
            conn.execute("INSERT INTO edges (id, needs) VALUES (?, ?)", (waiter, needed))

    def test_an_older_identical_observation_preserves_the_current_observation(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n')
        poured = self.ask("formula", "pour", "order", "--json")
        root, (gate,) = poured["rootId"], poured["stepIds"]
        basis = self.ask("pick", gate, "--json")["basis"]

        def observe(version):
            return self.ask(
                "pick",
                gate,
                "undetermined",
                "--basis",
                basis,
                "--evidence",
                "message:1",
                "--evidence-version",
                version,
                "--observed-at",
                "2026-12-01T00:00:00Z",
                "--json",
            )

        observe("a")
        current = observe("b")
        etag = self.ask("pick", root, "--json")["etag"]
        replay = observe("a")
        self.assertEqual(replay["report"], current["report"])
        self.assertEqual(replay["history"], current["history"])
        self.assertEqual(self.ask("pick", root, "--json")["etag"], etag)


class ApprovalReachability(unittest.TestCase):
    adapters: ClassVar[tuple[ModuleType, ModuleType]]

    @classmethod
    def setUpClass(cls):
        cls.adapters = (
            load_module("approval_reachability"),
            load_module("jira_approval_reachability", os.path.join(HERE, "trackers", "jira.py")),
        )

    def test_every_four_item_graph_matches_the_authorization_rules(self):
        ids = tuple("abcd")
        # Four items cover three-hop paths and converging paths. Enumerate
        # every forward dependency and each native, run or call enclosure.
        pairs = tuple(itertools.combinations(ids, 2))
        placements = [
            [None, *itertools.product(ids[index + 1 :], ("parent", "run", "within"))]
            for index in range(len(ids))
        ]
        for enclosures in itertools.product(*placements):
            enclosing = {
                item: placement
                for item, placement in zip(ids, enclosures, strict=True)
                if placement
            }
            base: dict[str, dict[str, Any]] = {item: {"id": item} for item in ids}
            for item, (parent, kind) in enclosing.items():
                base[item][kind] = parent
                if kind == "run":
                    base[parent]["ownsRun"] = True
                if kind == "within":
                    base[parent]["calls"] = "formula"
                if kind == "parent":
                    base[parent].setdefault("nativeChildren", []).append(item)
            containment = {(parent, item) for item, (parent, _) in enclosing.items()}
            generated = {
                (parent, item) for item, (parent, kind) in enclosing.items() if kind == "within"
            }
            independent = [(b, a) for a, b in pairs if (b, a) not in generated]
            for flags in itertools.product((False, True), repeat=len(independent)):
                dependencies = {edge for edge, keep in zip(independent, flags, strict=True) if keep}
                records = {
                    item: dict(
                        row, needs=sorted(b for a, b in dependencies | generated if a == item)
                    )
                    for item, row in base.items()
                }
                for seed, work in itertools.product(ids, (False, True)):
                    # Independent least fixed point over work and context.
                    required = {seed} if work else set()
                    context = set() if work else {seed}
                    while True:
                        scope = required | context
                        above = context | {a for a, b in containment if b in scope}
                        more = (
                            required
                            | {b for a, b in dependencies if a in scope}
                            | {b for a, b in containment if a in required}
                        )
                        if not work:
                            more.discard(seed)  # A choice never needs its own completion.
                        if (more, above) == (required, context):
                            break
                        required, context = more, above
                    for adapter in self.adapters:
                        visited = {
                            row["id"]
                            for row in adapter.required_evidence_inputs(
                                [records[seed]] if work else [],
                                records,
                                attachment_owner={"id": "owner"} if work else records[seed],
                            )
                        }
                        if visited - {"owner"} != required | context:
                            self.fail(
                                f"{adapter.__name__} missed the closure of {seed=} {work=} in "
                                f"{enclosing=} {dependencies=}. "
                                f"Expected {required | context}, got {visited - {'owner'}}."
                            )

    def test_only_reachable_decisions_affect_the_approval_with_each_branch_state(self):
        for adapter, relationship, outcome, reopened, uncertain in itertools.product(
            self.adapters,
            ("unrelated", "native", "explicit", "both"),
            (None, "go", "stop"),
            (False, True),
            (False, True),
        ):
            with self.subTest(adapter=adapter.__name__, relationship=relationship, outcome=outcome):
                authority: dict[str, Any] = {
                    "id": "authority",
                    "choice": {"options": ["go", "stop"], "needs": [], "chooser": "human"},
                }
                required = {
                    "id": "assessment",
                    "needs": ["signoff"] if relationship in ("explicit", "both") else [],
                    "nativeChildren": ["signoff"] if relationship in ("native", "both") else [],
                }
                release = {"id": "release"}
                records = {
                    "authority": authority,
                    "assessment": required,
                    "release": release,
                    "signoff": {"id": "signoff", "run": "authority", "whenChoice": "go"},
                }
                if reopened:
                    authority["choiceRecords"] = [{"key": "1", "reopen": True}]
                basis = adapter.choice_in_records(authority, records)["basis"]
                if outcome is not None:
                    authority.setdefault("choiceRecords", []).append(
                        {"key": "2", "outcome": outcome, "basis": basis}
                    )
                authority["evidencePending"] = uncertain
                waiting, proof, work = adapter.choice_attachment_evidence(
                    release, records, {"assessment"}, set(), evaluating=frozenset(), cache={}
                )
                reaches_signoff = relationship != "unrelated"
                verified_outcome = outcome if not uncertain else None
                excludes_signoff = relationship == "native" and verified_outcome == "stop"
                self.assertEqual(
                    waiting, reaches_signoff and not excludes_signoff and verified_outcome != "go"
                )
                self.assertEqual("signoff" in work, reaches_signoff and not excludes_signoff)
                self.assertEqual(
                    proof,
                    {"authority": (basis, verified_outcome, "1" if reopened else "")}
                    if reaches_signoff
                    else {},
                )


class LocalApprovalMatrix(unittest.TestCase):
    module: ClassVar[ModuleType]
    decision = {"options": ["go", "stop"], "needs": [], "chooser": "human"}

    @classmethod
    def setUpClass(cls):
        cls.module = load_module("local_approval_matrix")

    @contextlib.contextmanager
    def workspace(self):
        with contextlib.closing(Repo(tracker="local")) as repo:
            code, out = repo.dotdiw("init", "--prefix", "matrix")
            self.assertEqual(code, 0, out)
            with mock.patch.dict(os.environ, repo.env, clear=True):
                self.where = {"root": repo.path}
                yield

    def call(self, verb, **data):
        operation = "operation." + verb
        door = (
            self.module.invoke_tracker
            if operation in self.module.TRACKER_DOOR
            else self.module.invoke
        )
        return door(operation, dict(self.where, **data))

    def ok(self, verb, **data):
        result = self.call(verb, **data)
        self.assertEqual(result["status"], "completed", result)
        return result

    def pour(self, title, steps, **data):
        result = self.ok("pour-steps", title=title, formulaRef=title, steps=steps, **data)
        return result["rootId"], result["stepIds"]

    def pick(self):
        self.pour(
            "Independent intake",
            [dict(id="pick", title="In scope?", pick="In scope?", pickAfter=[], pickOrdinal=0)],
        )

    def authority(self):
        root, (branch, sibling) = self.pour(
            "Authority",
            [
                dict(id="branch", title="Approved branch", whenChoice="go"),
                dict(id="sibling", title="Other work"),
            ],
            choice=self.decision,
        )
        return root, branch, sibling

    def add(self, waiter, needed):
        self.ok("add-need", id=waiter, needs=needed)

    def create(self, **data):
        return self.ok("create-item", title="Sign-off", **data)["item"]["id"]

    def move(self, child, parent=None):
        relationship = {"parent": parent} if parent else {"dropParent": True}
        self.ok("update-item", id=child, **relationship)

    def view(self, root):
        return self.ok("read-run", id=root)["run"]["choice"]

    def vote(self, root, *, outcome="go", basis=None, accepted=True):
        decision = {"reopen": True} if outcome is None else {"outcome": outcome}
        result = self.call(
            "record-choice", id=root, basis=basis or self.view(root)["basis"], **decision
        )
        self.assertEqual(result["status"] == "completed", accepted, result)

    def delivery(self, root, ship, allowed):
        run = self.ok("read-run", id=root)["run"]
        self.assertEqual(
            {row["item"]["id"]: row["eligible"] for row in run["items"]}[ship], allowed
        )
        self.assertEqual(ship in {row["id"] for row in self.ok("ready-items")["items"]}, allowed)
        start = self.call("update-item", id=ship, status="in_progress")
        self.assertEqual(start["status"] == "completed", allowed, start)
        close = self.call("close-item", id=ship, keepOpen=[root])
        self.assertEqual(close["status"] == "completed", allowed, close)
        self.assertEqual(
            self.ok("show-item", id=ship)["item"]["status"], "closed" if allowed else "open"
        )

    def register_release(self, shape, branch):
        proof = shape in ("prerequisite", "verification")
        plain = shape.startswith("plain-")
        steps = (
            [
                dict(
                    id="assessment",
                    title="Assessment",
                    claim=dict(statement="{{ ref }}", slots=["ref"]),
                )
            ]
            if proof
            else []
        )
        delivery = dict(id="ship", title="Delivery")
        options: dict[str, Any] = {}
        if not plain:
            delivery["whenChoice"] = "go"
            options["choice"] = dict(
                self.decision, needs=["assessment"] if shape == "prerequisite" else []
            )
        if shape == "verification":
            options["verifyUsing"] = ["Report {{ assessment.ref }}"]
        root, members = self.pour("Release", [*steps, delivery], **options)
        ship = members[-1]
        if shape.endswith("root-parent"):
            self.move(root, branch)
        elif shape.endswith("delivery-parent"):
            self.move(ship, branch)
        else:
            assessment = members[0] if proof else self.create()
            if proof:
                self.ok("record-values", id=assessment, values=[{"label": "ref", "text": "R42"}])
            self.ok("close-item", id=assessment, keepOpen=[root])
            self.move(assessment, branch)
            if shape == "inherited":
                coordinator = self.create()
                self.move(root, coordinator)
                self.add(coordinator, assessment)
            if shape == "explicit":
                self.add(root, assessment)
            if shape.endswith("delivery-need"):
                self.add(ship, assessment)
        return root, ship

    def test_authority_schedule_and_evidence_scope(self):
        shapes = (
            "prerequisite",
            "verification",
            "explicit",
            "inherited",
            "root-parent",
            "delivery-parent",
            "delivery-need",
            "plain-root-parent",
            "plain-delivery-parent",
            "plain-delivery-need",
        )
        edits = ("none", "pick-before", "pick-after", "sibling-child")
        schedules = ("initial", "same-outcome", "other-outcome", "already-selected")
        for shape, edit, schedule in itertools.product(shapes, edits, schedules):
            with self.subTest(shape=shape, edit=edit, schedule=schedule), self.workspace():
                if edit == "pick-before":
                    self.pick()
                owner, branch, sibling = self.authority()
                root, ship = self.register_release(shape, branch)
                plain = shape.startswith("plain-")
                approval_requires_parent = shape not in ("delivery-parent", "delivery-need")
                if schedule != "initial":
                    self.vote(owner)
                if not plain:
                    original = self.view(root)["basis"]
                    if not approval_requires_parent and schedule == "initial":
                        self.vote(root, basis=original)
                        self.delivery(root, ship, False)
                elif schedule == "initial":
                    self.delivery(root, ship, False)
                if edit == "pick-after":
                    self.pick()
                elif edit == "sibling-child":
                    self.ok("close-item", id=self.create(parent=sibling))
                if schedule in ("same-outcome", "other-outcome"):
                    self.vote(owner, outcome=None)
                if schedule != "already-selected":
                    if not plain and approval_requires_parent:
                        self.assertFalse(self.view(root)["prerequisitesMet"])
                        self.vote(root, accepted=False)
                    self.vote(owner, outcome="stop" if schedule == "other-outcome" else "go")
                allowed = schedule != "other-outcome"
                if not plain:
                    current = self.view(root)
                    stable = schedule == "already-selected" or not approval_requires_parent
                    self.assertEqual(current["basis"] == original, stable)
                    if not stable:
                        self.vote(root, basis=original, accepted=False)
                    self.vote(
                        root,
                        basis=current["basis"],
                        accepted=allowed or not approval_requires_parent,
                    )
                self.delivery(root, ship, allowed)

    def test_relationship_round_trips(self):
        for edge, pick, approved in itertools.product(
            ("explicit", "inherited", "parent", "child"), (False, True), (False, True)
        ):
            with self.subTest(edge=edge, pick=pick, approved=approved), self.workspace():
                if pick:
                    self.pick()
                _, branch, _ = self.authority()
                root, (ship,) = self.pour(
                    "Release",
                    [dict(id="ship", title="Delivery", whenChoice="go")],
                    choice=self.decision,
                )
                coordinator = self.create()
                if edge in ("inherited", "parent"):
                    self.move(root, coordinator)
                assessment = self.create()
                self.ok("close-item", id=assessment)
                if edge == "child":
                    self.add(root, assessment)
                waiter = root if edge == "explicit" else coordinator
                original = self.view(root)["basis"]
                if approved:
                    self.vote(root, basis=original)

                if edge == "parent":
                    self.move(coordinator, branch)
                    self.assertFalse(self.view(root)["prerequisitesMet"])
                    self.move(coordinator)
                elif edge == "child":
                    self.move(self.create(parent=assessment))
                else:
                    self.move(assessment, branch)
                    self.add(waiter, assessment)
                    self.assertFalse(self.view(root)["prerequisitesMet"])
                    self.ok("update-item", id=waiter, dropNeeds=[assessment])

                restored = self.view(root)
                self.assertTrue(restored["prerequisitesMet"], restored)
                self.assertNotEqual(restored["basis"], original)
                self.vote(root, basis=original, accepted=False)
                self.delivery(root, ship, False)
                self.vote(root, basis=restored["basis"])
                self.delivery(root, ship, True)

    def test_every_authorizer_is_required_in_either_order(self):
        for order, reopening in itertools.product(itertools.permutations((0, 1)), (0, 1)):
            with self.subTest(order=order, reopening=reopening), self.workspace():
                root, (ship,) = self.pour(
                    "Release",
                    [dict(id="ship", title="Delivery", whenChoice="go")],
                    choice=self.decision,
                )
                authorities = []
                for _ in order:
                    owner, branch, _ = self.authority()
                    assessment = self.create()
                    self.ok("close-item", id=assessment)
                    self.move(assessment, branch)
                    self.add(root, assessment)
                    authorities.append(owner)

                self.assertFalse(self.view(root)["prerequisitesMet"])
                self.vote(authorities[order[0]])
                partial = self.view(root)
                self.assertFalse(partial["prerequisitesMet"], partial)
                self.vote(root, basis=partial["basis"], accepted=False)
                self.vote(authorities[order[1]])
                complete = self.view(root)
                self.assertTrue(complete["prerequisitesMet"], complete)
                self.vote(root, basis=partial["basis"], accepted=False)
                self.vote(root, basis=complete["basis"])

                self.vote(authorities[reopening], outcome=None)
                self.assertFalse(self.view(root)["prerequisitesMet"])
                self.vote(authorities[reopening])
                self.vote(root, basis=complete["basis"], accepted=False)
                self.delivery(root, ship, False)
                self.vote(root)
                self.delivery(root, ship, True)


@uses("bd")
@unittest.skipUnless(
    os.environ.get("DOTDIW_BEADS_PICK_BRIDGE"), "The pinned Beads pick companion was not built"
)
class BeadsInlinePickReview(InlinePickReview, unittest.TestCase):
    workspace: Repo

    def test_choice_retires_after_unobserved_required_child_round_trip(self):
        self.formula(
            "release",
            """[choice]
options = ["send", "hold"]
needs = []
chooser = "human"
[[steps]]
id = "ship"
when-choice = "send"
[[steps]]
pick = "Confirm receipt"
""",
        )
        release = self.ask("formula", "pour", "release", "--json")
        root, (ship, _) = release["rootId"], release["stepIds"]
        assessment = self.ask("create", "Required assessment", "--json")["id"]
        self.ask("close", assessment)
        self.ask("dep", "add", root, assessment)
        original = self.ask("choice", root, "--json")["choice"]["basis"]
        child = self.ask("create", "Sign-off", "--parent", assessment, "--json")["id"]
        self.native_parent(child, None)
        current = self.ask("choice", root, "--json")["choice"]
        self.assertTrue(current["prerequisitesMet"], current)
        self.assertNotEqual(original, current["basis"])
        self.refused("choice", root, "send", "--basis", original)
        self.refused("close", ship)
        self.ask("choice", root, "send", "--basis", current["basis"])
        self.assertIn(ship, {row["id"] for row in self.ask("ready", "--json")})
        self.ask("close", ship)

    def test_choice_inputs_require_current_parent_approval(self):
        self.check_choice_inputs_require_current_parent_approval()

    def test_attached_choice_requires_current_parent_approval(self):
        self.check_attached_choice_requires_current_parent_approval()

    def test_temporary_pick_requirement_retires_an_unused_choice_basis(self):
        self.check_temporary_pick_requirement_retires_an_unused_choice_basis()

    def test_nested_choice_waits_for_the_enclosing_branch(self):
        self.check_nested_choice_waits_for_the_enclosing_branch()

    def setUp(self):
        self.workspace = Repo(tracker="beads")
        self.addCleanup(self.workspace.close)
        self.ask("init", "--prefix", "review")

    def native_parent(self, child, parent):
        code, reply = self.workspace.bd("update", child, "--parent", parent or "")
        self.assertEqual(code, 0, reply)

    def test_an_intervening_root_detachment_retires_pick_bases(self):
        self.check_an_intervening_root_detachment_retires_pick_bases()

    def test_an_intervening_root_passes_on_explicit_pick_needs(self):
        self.check_an_intervening_root_passes_on_explicit_pick_needs()

    def test_a_choice_waits_for_its_parents_explicit_pick(self):
        self.check_a_choice_waits_for_its_parents_explicit_pick()

    def test_a_callers_choice_waits_for_its_own_explicit_pick(self):
        self.check_a_callers_choice_waits_for_its_own_explicit_pick()

    def test_stale_pick_holds_a_selected_branch_and_retires_its_basis(self):
        def change_evidence(prep):
            code, reply = self.workspace.bd("update", prep, "--title", "Revised approval evidence")
            self.assertEqual(code, 0, reply)

        self.check_stale_pick_holds_a_selected_branch_and_retires_its_basis(change_evidence)

    def test_replacing_a_pick_link_retires_an_unused_choice_basis(self):
        self.check_replacing_a_pick_link_retires_an_unused_choice_basis()

    def test_native_close_wins_before_plain_or_managed_claim_publication(self):
        self.formula(
            "review",
            '[[steps]]\nid = "review"\n[steps.claim]\nstatement = "Report {{ ref }}"\n"ref:" = {}\n',
        )
        self.formula("activate", '[[steps]]\npick = "Activation"\n')
        for managed in (False, True):
            with self.subTest(managed=managed):
                if managed:
                    self.ask("formula", "pour", "activate")
                (step,) = self.ask("formula", "pour", "review", "--json")["stepIds"]
                done: list[str] = []

                def close_before_publish(step=step, done=done):
                    code, out = self.workspace.bd("close", step)
                    self.assertEqual(code, 0, out)
                    done.append(step)

                with mock.patch.dict(os.environ, self.workspace.env, clear=True):
                    module = load_module("dotdiw_beads_claim_admission")
                    quiet, work = module.beads_quiet, module.beads_managed_work

                    def intercept_update(
                        args,
                        *rest,
                        quiet=quiet,
                        step=step,
                        close_before_publish=close_before_publish,
                        **kwargs,
                    ):
                        if args[:2] == ["update", step]:
                            close_before_publish()
                        return quiet(args, *rest, **kwargs)

                    def intercept_work(
                        binary,
                        root,
                        operation,
                        request,
                        work=work,
                        close_before_publish=close_before_publish,
                    ):
                        if operation == "values":
                            close_before_publish()
                        return work(binary, root, operation, request)

                    patch = (
                        mock.patch.object(module, "beads_managed_work", side_effect=intercept_work)
                        if managed
                        else mock.patch.object(module, "beads_quiet", side_effect=intercept_update)
                    )
                    with patch:
                        write = module.invoke(
                            "operation.record-claim",
                            dict(
                                root=self.workspace.path,
                                tracker="beads",
                                id=step,
                                values=[dict(label="ref", text="late")],
                            ),
                        )
                    shown = module.invoke_tracker(
                        "operation.show-item",
                        dict(root=self.workspace.path, tracker="beads", id=step),
                    )["item"]
                self.assertEqual(done, [step])
                self.assertEqual(write.get("reason"), "step-closed", write)
                self.assertEqual(shown["status"], "closed")
                self.assertFalse(shown.get("values"), shown)

    def native_need(self, waiter, needed):
        code, reply = self.workspace.bd("dep", "add", waiter, needed)
        self.assertEqual(code, 0, reply)

    def test_a_native_writer_can_disable_event_journaling_without_reviving_a_pass(self):
        self.formula(
            "order",
            '[[steps]]\nid = "audit"\n[[steps]]\npick = "Approved"\n[[steps]]\nid = "ship"\n',
        )
        audit, gate, ship = self.ask("formula", "pour", "order", "--json")["stepIds"]
        self.ask("close", audit)
        original = self.ask("pick", gate, "--json")["basis"]
        self.ask("pick", gate, "pass", "--basis", original)
        child = self.ask("create", "Sign-off", "--json")["id"]
        with mock.patch.dict(self.workspace.env, {"BD_EVENTS_JOURNAL": "0"}):
            self.native_parent(child, audit)
            self.native_parent(child, None)
        changed = self.ask("pick", gate, "--json")
        self.assertEqual(changed["state"], "stale", changed)
        self.assertNotEqual(changed["basis"], original)
        self.refused("close", ship)

    def test_pick_settlement_does_not_invalidate_a_prerequisite_on_the_same_shard(self):
        import hashlib

        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "ship"\n')
        gate, ship = self.ask("formula", "pour", "order", "--json")["stepIds"]
        shard = hashlib.sha256(gate.encode()).hexdigest()[:3]
        required = next(
            key
            for n in range(100000)
            if hashlib.sha256((key := "review-audit%d" % n).encode()).hexdigest()[:3] == shard
        )
        code, reply = self.workspace.bd("create", "Audit", "--id", required, "--json")
        self.assertEqual(code, 0, reply)
        self.ask("dep", "add", gate, required)
        self.ask("close", required)
        basis = self.ask("pick", gate, "--json")["basis"]
        self.ask("pick", gate, "pass", "--basis", basis)
        self.assertEqual(self.ask("pick", gate, "--json")["state"], "passed")
        self.ask("close", ship)

    def test_a_started_task_can_be_retried_and_receive_its_first_worker(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "dispatch"\n')
        gate, dispatch = self.ask("formula", "pour", "order", "--json")["stepIds"]
        self.ask("pick", gate, "pass", "--basis", self.ask("pick", gate, "--json")["basis"])
        self.ask("update", dispatch, "--status", "in_progress")
        self.ask("update", dispatch, "--status", "in_progress")
        self.ask("update", dispatch, "--assignee", "first-worker")
        shown = self.ask("show", dispatch, "--json")
        self.assertEqual((shown["status"], shown["assignee"]), ("in_progress", "first-worker"))

    def test_pick_child_history_includes_both_issued_and_settled_bases(self):
        self.check_pick_own_child_round_trip()

    def test_changing_pick_instructions_withdraws_a_pass(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "ship"\n')
        gate, ship = self.ask("formula", "pour", "order", "--json")["stepIds"]
        title = self.ask("show", gate, "--json")["title"]
        basis = self.ask("pick", gate, "--json")["basis"]
        self.ask("pick", gate, "pass", "--basis", basis)
        code, reply = self.workspace.bd("update", gate, "--title", "Require a different approval")
        self.assertEqual(code, 0, reply)
        self.assertEqual(self.ask("pick", gate, "--json")["state"], "stale")
        code, reply = self.workspace.bd("update", gate, "--title", title)
        self.assertEqual(code, 0, reply)
        self.assertEqual(self.ask("pick", gate, "--json")["state"], "stale")
        self.refused("close", ship)

    def test_filter_checks_the_open_child_of_a_retained_prerequisite(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "ship"\n')
        run = self.ask("formula", "pour", "order", "--json")
        gate, _ = run["stepIds"]
        signoff = self.ask("create", "Sign-off", "--json")["id"]
        self.ask("dep", "add", run["rootId"], signoff)
        self.ask("close", signoff)
        exception = self.ask("create", "Exception", "--parent", signoff, "--json")["id"]
        basis = self.ask("pick", gate, "--json")["basis"]
        self.assertIn(exception, self.refused("pick", gate, "filter-out", "--basis", basis))
        self.assertEqual(self.ask("pick", gate, "--json")["history"], [])
        self.assertEqual(self.ask("show", run["rootId"], "--json")["status"], "open")
        self.ask("close", exception)
        self.ask("pick", gate, "filter-out", "--basis", self.ask("pick", gate, "--json")["basis"])

    def test_managed_assignment_preserves_another_workers_claim(self):
        self.formula("order", '[[steps]]\npick = "Accepted order"\n[[steps]]\nid = "ship"\n')
        gate, ship = self.ask("formula", "pour", "order", "--json")["stepIds"]
        self.ask("pick", gate, "pass", "--basis", self.ask("pick", gate, "--json")["basis"])
        self.assertIn(ship, {row["id"] for row in self.ask("ready", "--json")})
        for actor, expected in (("first-worker", 0), ("second-worker", 1), ("first-worker", 0)):
            code, reply = self.workspace.dotdiw(
                "update",
                ship,
                "--status",
                "in_progress",
                "--assignee=me",
                env=dict(self.workspace.env, BEADS_ACTOR=actor),
            )
            self.assertEqual(code, expected, reply)
        self.assertEqual(self.ask("show", ship, "--json")["assignee"], "first-worker")


@uses("bd")
@unittest.skipUnless(
    os.environ.get("DOTDIW_BEADS_PICK_BRIDGE"), "The pinned Beads pick companion was not built"
)
class BeadsNativePickSettlement(unittest.TestCase):
    def test_oversized_pick_refuses_before_beads_allocates_any_work(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)
        code, reply = repo.dotdiw("init", "--prefix", "intake")
        self.assertEqual(code, 0, reply)
        repo.write(
            "oversized.formula-picks.toml",
            'formula = "oversized"\n[[steps]]\npick = "%s"\n' % ("é" * 251),
        )
        code, reply = repo.dotdiw("formula", "pour", "oversized", "--json")
        self.assertNotEqual(code, 0, reply)
        self.assertIn("500-byte title limit", reply)
        code, reply = repo.bd("list", "--json")
        self.assertEqual(code, 0, reply)
        self.assertEqual(json.loads(reply), [])

    def test_filtering_the_renewal_run_at_either_pick_preserves_unperformed_work(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def call(*args):
            code, reply = repo.dotdiw(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        call("init", "--prefix", "intake")
        repo.write("renewal.formula-picks.toml", RENEWAL_PICKS)
        for after_read in (False, True):
            with self.subTest(after_read=after_read):
                poured = call("formula", "pour", "handle-renewal-reply", "--json")
                root = poured["rootId"]
                age, read, topic, draft, *branches = poured["stepIds"]
                basis = call("pick", age, "--json")["basis"]
                if after_read:
                    call("pick", age, "pass", "--basis", basis)
                    call("close", read)
                    basis = call("pick", topic, "--json")["basis"]
                filtered = topic if after_read else age
                call("pick", filtered, "filter-out", "--basis", basis)
                run = call("pick", root, "--json")
                self.assertEqual(
                    (run["disposition"], run["filteredBy"]), ("not-applicable", filtered)
                )
                self.assertEqual(call("ready", "--json"), [])
                self.assertEqual(call("show", root, "--json")["status"], "closed")
                for ident in (read, draft, *branches):
                    code, reply = repo.bd("show", ident, "--json")
                    self.assertEqual(code, 0, reply)
                    item = json.loads(reply)[0]
                    self.assertEqual(
                        item["status"], "closed" if ident == read and after_read else "open"
                    )
                    self.assertFalse(item.get("assignee"), item)

    def test_undetermined_reopens_a_manually_closed_pick_and_retry_keeps_one_report(self):
        writer = load_module("beads_pick_undetermined_recovery", DOTDIW)
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def call(*args, native=False):
            code, reply = (repo.bd if native else repo.dotdiw)(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        call("init", "--prefix", "intake")
        repo.write(
            "intake.formula-picks.toml",
            'formula = "intake"\n[[steps]]\npick = "Applies"\n'
            '[[steps]]\nid = "prepare"\ntitle = "Prepare"\n',
        )
        pick, prepare = call("formula", "pour", "intake", "--json")["stepIds"]
        call("close", pick, native=True)
        view = call("pick", pick, "--json")
        self.assertEqual(view["state"], "inconsistent")
        report = {"item": pick, "basis": view["basis"], "result": "undetermined"}
        store = os.path.join(repo.workspace(), ".beads")
        companion = os.environ["DOTDIW_BEADS_PICK_BRIDGE"]
        with mock.patch.dict(os.environ, repo.env, clear=True):
            with writer.beads_pick_conversation(
                ["dotdiw-beads-picks", store, "Test"], companion, repo.path
            ) as (receive, send):
                plan, action, _ = writer.beads_pick_settlement_plan(receive(), report)
                self.assertEqual(action, "record")
                self.assertIsNotNone(plan)
                send(plan)
                self.assertEqual(receive(), "recorded")
                send(False)  # The report is durable but the reopen has not happened.

        self.assertEqual(call("show", pick, "--json", native=True)[0]["status"], "closed")
        self.assertEqual(call("pick", pick, "--json")["history"], [report])
        self.assertNotIn(prepare, {item["id"] for item in call("ready", "--json")})
        self.assertNotEqual(repo.dotdiw("close", prepare)[0], 0)

        for _ in range(2):
            settled = call("pick", pick, "undetermined", "--basis", report["basis"], "--json")
            self.assertEqual(settled["state"], "undetermined")
            self.assertEqual(settled["history"], [report])
            self.assertEqual(call("show", pick, "--json", native=True)[0]["status"], "open")
            self.assertTrue(
                {pick, prepare}.isdisjoint(item["id"] for item in call("ready", "--json"))
            )

        call("pick", pick, "pass", "--basis", report["basis"], "--json")
        self.assertIn(prepare, {item["id"] for item in call("ready", "--json")})

    def test_last_pass_closes_one_step_run_and_preserves_other_requirements(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def call(*args):
            code, reply = repo.dotdiw(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        call("init", "--prefix", "intake")
        repo.write("intake.formula-picks.toml", 'formula = "intake"\n[[steps]]\npick = "Applies"\n')
        for extra in (False, True):
            with self.subTest(independent_signoff=extra):
                poured = call("formula", "pour", "intake", "--json")
                root = poured["rootId"]
                (pick,) = poured["stepIds"]
                if extra:
                    call("create", "Independent sign-off", "--parent", root, "--json")
                basis = call("pick", pick, "--json")["basis"]
                settled = call("pick", pick, "pass", "--basis", basis, "--json")
                self.assertEqual(settled["state"], "passed")
                self.assertEqual(call("show", pick, "--json")["status"], "closed")
                self.assertEqual(
                    call("show", root, "--json")["status"], "open" if extra else "closed"
                )

    def test_last_pass_retry_finishes_nested_aggregates_without_a_second_report(self):
        writer = load_module("beads_pick_followup_retry", DOTDIW)
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def call(*args):
            code, reply = repo.dotdiw(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        call("init", "--prefix", "intake")
        repo.write("intake.formula-picks.toml", 'formula = "intake"\n[[steps]]\npick = "Applies"\n')
        repo.write(
            "wrapper.formula-picks.toml",
            'formula = "wrapper"\n[[steps]]\nid = "intake"\nformula = "intake"\n',
        )
        poured = call("formula", "pour", "wrapper", "--json")
        root = poured["rootId"]
        (caller,) = poured["stepIds"]
        (pick,) = poured["calls"][0]["stepIds"]
        basis = call("pick", pick, "--json")["basis"]
        original = writer.beads_managed_work
        followed = 0

        def interrupted(binary, checkout, operation, request):
            nonlocal followed
            if operation == "complete-pick":
                followed += 1
                if followed == 2:
                    return {"status": "failed", "summary": "Interrupted before root closure"}
            return original(binary, checkout, operation, request)

        with (
            mock.patch.dict(os.environ, repo.env, clear=True),
            mock.patch.object(writer, "beads_managed_work", interrupted),
        ):
            partial = writer.invoke(
                "operation.record-the-pick",
                {
                    "root": repo.path,
                    "tracker": "beads",
                    "id": pick,
                    "result": "pass",
                    "basis": basis,
                },
            )
        self.assertEqual(partial["status"], "failed", partial)
        self.assertIn("Interrupted before root closure", partial["summary"])
        self.assertEqual(call("show", caller, "--json")["status"], "closed")
        self.assertEqual(call("show", root, "--json")["status"], "open")
        recorded = call("pick", pick, "--json")
        self.assertEqual(recorded["state"], "passed")
        retried = call("pick", pick, "pass", "--basis", basis, "--json")
        self.assertEqual(retried["history"], [recorded["report"]])
        self.assertEqual(call("show", root, "--json")["status"], "closed")

    def test_native_dependency_round_trip_retires_issued_and_accepted_bases(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def call(*args, native=False):
            code, reply = (repo.bd if native else repo.dotdiw)(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        call("init", "--prefix", "intake")
        repo.write(
            "intake.formula-picks.toml",
            'formula = "intake"\n[[steps]]\nid = "read"\ntitle = "Read"\n'
            '[[steps]]\npick = "Applies"\n[[steps]]\nid = "prepare"\ntitle = "Prepare"\n',
        )
        read, pick, prepare = call("formula", "pour", "intake", "--json")["stepIds"]
        audit = call("create", "Audit", "--json")["id"]
        unrelated = call("create", "Independent review", "--json")["id"]
        call("close", read)

        def view():
            return call("pick", pick, "--json")

        def round_trip(source):
            call("dep", "add", source, audit, native=True)
            call("dep", "remove", source, audit, native=True)

        before = view()["basis"]
        round_trip(unrelated)
        self.assertEqual(view()["basis"], before)
        round_trip(read)
        code, reply = repo.dotdiw("pick", pick, "pass", "--basis", before)
        self.assertNotEqual(code, 0, reply)
        self.assertIn("fresh evidence basis", reply)
        self.assertEqual(view()["history"], [])

        current = view()["basis"]
        report = call("pick", pick, "pass", "--basis", current, "--json")["report"]
        self.assertIn(prepare, {row["id"] for row in call("ready", "--json")})
        round_trip(read)
        self.assertNotIn(prepare, {row["id"] for row in call("ready", "--json")})
        self.assertEqual(view()["state"], "stale")
        self.assertEqual(view()["history"], [report])
        with mock.patch.dict(repo.env, DOTDIW_BEADS_PICK_BRIDGE="/nonexistent/beads-companion"):
            held = view()
            self.assertEqual(held["state"], "inconsistent")
            self.assertEqual(held["history"], [report])
            self.assertFalse(held["reportable"])
        code, reply = repo.dotdiw("close", prepare)
        self.assertNotEqual(code, 0, reply)
        self.assertEqual(call("show", prepare, "--json")["status"], "open")

    def test_managed_close_inherits_pick_holds_through_ordinary_parents(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def call(*args):
            code, reply = repo.dotdiw(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        call("init", "--prefix", "intake")
        repo.write(
            "intake.formula-picks.toml",
            'formula = "intake"\n[[steps]]\npick = "Applies"\n'
            '[[steps]]\nid = "prepare"\ntitle = "Prepare"\n',
        )
        pick, step = call("formula", "pour", "intake", "--json")["stepIds"]
        parent = call("create", "Inspect the draft", "--parent", step, "--json")["id"]
        child = call("create", "Check the addresses", "--parent", parent, "--json")["id"]
        code, reply = repo.dotdiw("close", child)
        self.assertNotEqual(code, 0, reply)
        self.assertIn(pick, reply)
        self.assertEqual(call("show", child, "--json")["status"], "open")

        basis = call("pick", pick, "--json")["basis"]
        call("pick", pick, "pass", "--basis", basis)
        call("close", child)
        self.assertEqual(call("show", child, "--json")["status"], "closed")

    def test_native_done_holds_work_and_two_homes_cannot_publish_opposing_reports(self):
        writer = load_module("beads_pick_two_homes", DOTDIW)
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)
        other_home = tempfile.TemporaryDirectory(prefix="dotdiw-pick-other-")
        self.addCleanup(other_home.cleanup)

        def cli(*args, env=None):
            code, reply = repo.dotdiw(*args, env=env)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        cli("init", "--prefix", "intake")
        native_store = os.path.join(repo.workspace(), ".beads")
        other_store = os.path.join(other_home.name, ".dotdiw", repo.key())
        os.makedirs(other_store)
        os.symlink(native_store, os.path.join(other_store, ".beads"))
        other = dict(repo.env, HOME=other_home.name, BEADS_ACTOR="Second evaluator")
        cli("init", "--prefix", "intake", env=other)
        repo.write(
            "intake.formula-picks.toml",
            """formula = "intake"
[[steps]]
pick = "The email is newer than one day"
[[steps]]
id = "read-request"
title = "Read the request"
""",
        )
        poured = cli("formula", "pour", "intake", "--json")
        root = poured["rootId"]
        age, read = poured["stepIds"]
        code, reply = repo.dotdiw("close", age, "--reason", "filter-out")
        self.assertNotEqual(code, 0, reply)
        code, reply = repo.bd("close", age, "--reason", "filter-out")
        self.assertEqual(code, 0, reply)
        manual = cli("pick", age, "--json", env=other)
        self.assertEqual(manual["state"], "inconsistent")
        self.assertEqual(manual["history"], [])
        self.assertNotIn(read, {row["id"] for row in cli("ready", "--json", env=other)})
        for attempt in (("update", read, "--status=in_progress"), ("close", read)):
            code, reply = repo.dotdiw(*attempt, env=other)
            self.assertNotEqual(code, 0, reply)

        report = {
            "item": age,
            "basis": manual["basis"],
            "result": "filter-out",
            "evidence": "mail:recentness",
            "evidenceVersion": "intake-r1",
            "observedAt": "2026-12-02T01:03:00+00:00",
        }
        companion = os.environ["DOTDIW_BEADS_PICK_BRIDGE"]
        with mock.patch.dict(os.environ, repo.env, clear=True):
            with writer.beads_pick_conversation(
                ["dotdiw-beads-picks", native_store, "First evaluator"], companion, repo.path
            ) as (receive, send):
                plan, action, _ = writer.beads_pick_settlement_plan(receive(), report)
                self.assertEqual(action, "record")
                self.assertIsNotNone(plan)
                request = {key: value for key, value in report.items() if key != "item"}
                with mock.patch.dict(os.environ, other, clear=True):
                    for result in ("pass", "filter-out"):
                        rival = writer.invoke_tracker(
                            "operation.record-pick",
                            dict(request, root=repo.path, tracker="beads", id=age, result=result),
                        )
                        self.assertNotEqual(rival["status"], "completed", rival)
                        self.assertIn("writer gate unavailable", rival["summary"])
                send(plan)
                self.assertEqual(receive(), "recorded")
                send(True)
                self.assertEqual(receive(), "settled")

        retried = cli("pick", age, "filter-out", "--basis", manual["basis"], "--json", env=other)
        self.assertEqual(retried["history"], [report])
        self.assertEqual(retried["state"], "filtered")
        code, reply = repo.dotdiw("pick", age, "pass", "--basis", manual["basis"], env=other)
        self.assertNotEqual(code, 0, reply)
        self.assertIn("has a terminal report", reply)
        run = cli("pick", root, "--json", env=other)
        self.assertEqual(run["disposition"], "not-applicable")
        downstream = next(row for row in run["items"] if row["item"]["id"] == read)
        self.assertFalse(downstream["eligible"])
        self.assertEqual(downstream["item"]["status"], "open")
        waiting = cli("create", "Release intake evidence", "--json", env=other)["id"]
        cli("dep", "add", waiting, root, env=other)
        code, reply = repo.dotdiw("close", waiting, env=other)
        self.assertNotEqual(code, 0, reply)
        self.assertIn(root, reply)
        independent = cli("formula", "pour", "intake", "--json", env=other)
        other_pick = independent["stepIds"][0]
        self.assertNotEqual(cli("pick", other_pick, "--json")["basis"], manual["basis"])
        self.assertEqual({row["id"] for row in cli("ready", "--json")}, {other_pick})

        adapters = os.path.join(other_home.name, ".dotdiw", "trackers")
        os.makedirs(adapters, exist_ok=True)
        shutil.copy(os.path.join(HERE, "trackers", "jira.py"), adapters)
        no_jira = dict(other, JIRA_SITE="", JIRA_EMAIL="", JIRA_API_TOKEN="")
        for destination, store in (("local", "dotdiw.sqlite"), ("jira", "jira.json")):
            code, reply = repo.dotdiw("tracker", "migrate", "beads", destination, env=no_jira)
            self.assertNotEqual(code, 0, reply)
            self.assertIn("migration cannot preserve this run's picks", reply)
            self.assertFalse(os.path.exists(os.path.join(other_store, store)))
            self.assertFalse(
                os.path.exists(
                    os.path.join(other_store, "migration-beads-to-%s.json" % destination)
                )
            )

    def test_public_pour_sets_the_pick_capability_and_keeps_choice_separate(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def cli(*args):
            code, reply = repo.dotdiw(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        def report(key, result):
            basis = cli("pick", key, "--json")["basis"]
            return cli("pick", key, result, "--basis", basis, "--json")

        cli("init", "--prefix", "support")
        repo.write("renewal.formula-picks.toml", RENEWAL_PICKS)
        request = ("formula", "pour", "handle-renewal-reply", "--json")
        with mock.patch.dict(repo.env, DOTDIW_BEADS_PICK_BRIDGE="/missing/companion"):
            code, reply = repo.dotdiw(*request)
            self.assertNotEqual(code, 0, reply)
            self.assertIn("cannot settle inline picks", reply)
        code, reply = repo.bd("list", "--json")
        self.assertEqual(code, 0, reply)
        self.assertFalse(json.loads(reply))

        poured = cli(*request)
        root = poured["rootId"]
        age, read, renewal, prepare, send, revise, hold = poured["stepIds"]
        self.assertEqual({row["id"] for row in cli("ready", "--json")}, {age})
        self.assertEqual(report(age, "pass")["state"], "passed")
        cli("close", read)
        self.assertEqual(cli("pick", renewal, "--json")["state"], "unevaluated")
        self.assertEqual(report(renewal, "undetermined")["state"], "undetermined")
        self.assertEqual(cli("ready", "--json"), [])
        self.assertEqual(report(renewal, "pass")["state"], "passed")
        self.assertEqual({row["id"] for row in cli("ready", "--json")}, {prepare})
        cli("claim", prepare, "draft-revision: r1")
        cli("close", prepare)
        view = cli("choice", root, "--json")
        self.assertTrue(view["choice"]["prerequisitesMet"], view)
        self.assertIn("r1", view["verifyUsing"][0])
        self.assertEqual(cli("ready", "--json"), [])
        cli("choice", root, "hold", "--basis", view["choice"]["basis"])
        self.assertEqual({row["id"] for row in cli("ready", "--json")}, {hold})
        cli("close", hold)
        writer = load_module("beads_public_pick_claim_retry", DOTDIW)
        with mock.patch.dict(os.environ, repo.env, clear=True):
            retry = writer.invoke_tracker(
                "operation.record-values",
                {
                    "root": repo.path,
                    "tracker": "beads",
                    "id": prepare,
                    "values": [{"label": "draft-revision", "text": "r1"}],
                },
            )
        self.assertEqual(retry["status"], "completed", retry)
        self.assertEqual(cli("choice", root, "--json")["choice"]["outcome"], "hold")
        for ident, status in ((root, "closed"), (hold, "closed"), (send, "open"), (revise, "open")):
            code, reply = repo.bd("show", ident, "--json")
            self.assertEqual(code, 0, reply)
            self.assertEqual(json.loads(reply)[0]["status"], status)

    def test_the_pour_verifies_nested_pick_and_choice_roles_before_activation(self):
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)
        self.assertEqual(repo.dotdiw("init", "--prefix", "review")[0], 0)
        writer = load_module("beads_native_nested_activation", DOTDIW)
        roles = [
            {
                "key": "call",
                "id": "call",
                "title": "Assess the request",
                "calls": "assess",
                "choice": {
                    "options": ["retain", "discard"],
                    "needs": ["notes"],
                    "chooser": "human",
                },
            },
            {
                "key": "call/check",
                "id": "check",
                "title": "Is a renewal request",
                "within": "call",
                "pick": "Is a renewal request",
                "pickAfter": [],
                "pickOrdinal": 0,
            },
            {
                "key": "call/notes",
                "id": "notes",
                "title": "Record notes",
                "within": "call",
                "needs": ["call/check"],
            },
            {
                "key": "call/retain",
                "id": "retain",
                "title": "Retain notes",
                "within": "call",
                "needs": ["call/check"],
                "whenChoice": "retain",
            },
            {
                "key": "call/discard",
                "id": "discard",
                "title": "Discard notes",
                "within": "call",
                "needs": ["call/check"],
                "whenChoice": "discard",
            },
            {"key": "draft", "id": "draft", "title": "Draft the reply", "needs": ["call"]},
            {"key": "send", "id": "send", "title": "Send the reply", "whenChoice": "send"},
            {"key": "hold", "id": "hold", "title": "Hold the reply", "whenChoice": "hold"},
        ]
        request = {
            "root": repo.path,
            "tracker": "beads",
            "title": "Review the reply",
            "formulaRef": "review",
            "steps": roles,
            "choice": {"options": ["send", "hold"], "needs": ["draft"], "chooser": "human"},
        }
        with mock.patch.dict(os.environ, repo.env, clear=True):
            with mock.patch.dict(
                os.environ, DOTDIW_BEADS_PICK_BRIDGE="/nonexistent/beads-companion"
            ):
                unavailable = writer.invoke_tracker("operation.pour-steps", request)
            self.assertEqual(unavailable["reason"], "pick-unsupported", unavailable)
            self.assertEqual(writer.beads_listing({"root": repo.path, "scope": "all"})["items"], [])
            poured = writer.invoke_tracker("operation.pour-steps", request)
        self.assertEqual(poured["status"], "completed", poured)
        root, guard = poured["rootId"], poured["guardId"]
        caller, pick, notes, retain, discard, draft, send, hold = poured["stepIds"]
        code, reply = repo.dotdiw("pick", root, "--json")
        self.assertEqual(code, 0, reply)
        run = json.loads(reply)
        self.assertEqual([(row["item"], row["within"]) for row in run["picks"]], [(pick, caller)])
        self.assertEqual({row["item"]["id"] for row in run["items"]}, set(poured["stepIds"]))
        self.assertFalse(run["choice"]["prerequisitesMet"])
        with mock.patch.dict(os.environ, repo.env, clear=True):
            refused = writer.invoke_tracker(
                "operation.record-choice",
                {
                    "root": repo.path,
                    "tracker": "beads",
                    "id": root,
                    "outcome": "send",
                    "basis": run["choice"]["basis"],
                },
            )
        self.assertEqual(refused["reason"], "choice-waiting", refused)
        self.assertFalse(refused.get("item", {}).get("choiceRecords"))
        self.assertEqual({row["item"]["id"] for row in run["items"] if row["eligible"]}, {pick})
        self.assertTrue(run["picks"][0]["eligible"])
        code, reply = repo.dotdiw(
            "pick", pick, "pass", "--basis", run["picks"][0]["basis"], "--json"
        )
        self.assertEqual(code, 0, reply)
        self.assertEqual(json.loads(reply)["state"], "passed")
        code, reply = repo.bd("show", guard, "--json")
        self.assertEqual(code, 0, reply)
        self.assertEqual(json.loads(reply)[0]["status"], "closed")
        code, reply = repo.dotdiw("close", notes, "--json")
        self.assertEqual(code, 0, reply)
        code, reply = repo.dotdiw("choice", caller, "--json")
        self.assertEqual(code, 0, reply)
        nested = next(row["choice"] for row in json.loads(reply)["calls"] if row["item"] == caller)
        self.assertTrue(nested["prerequisitesMet"], reply)
        code, reply = repo.dotdiw("choice", caller, "retain", "--basis", nested["basis"], "--json")
        self.assertEqual(code, 0, reply)
        for step in (retain, caller, draft):
            code, reply = repo.dotdiw("close", step, "--json")
            self.assertEqual(code, 0, reply)
        code, reply = repo.dotdiw("choice", root, "--json")
        self.assertEqual(code, 0, reply)
        basis = json.loads(reply)["choice"]["basis"]
        common = {"root": repo.path, "tracker": "beads", "id": root, "basis": basis}
        with mock.patch.dict(os.environ, repo.env, clear=True):
            chose = writer.invoke_tracker("operation.record-choice", dict(common, outcome="send"))
            retried = writer.invoke_tracker("operation.record-choice", dict(common, outcome="send"))
            opposed = writer.invoke_tracker("operation.record-choice", dict(common, outcome="hold"))
        self.assertEqual(chose["status"], "completed", chose)
        self.assertEqual(retried["status"], "completed", retried)
        self.assertEqual(opposed["reason"], "choice-filled", opposed)
        self.assertEqual(len(retried["item"]["choiceRecords"]), 1)
        code, reply = repo.dotdiw("ready", "--json")
        self.assertEqual(code, 0, reply)
        self.assertEqual({row["id"] for row in json.loads(reply)}, {send})
        code, reply = repo.dotdiw("close", send, "--json")
        self.assertEqual(code, 0, reply)
        for key, status in ((root, "closed"), (send, "closed"), (hold, "open"), (discard, "open")):
            code, reply = repo.bd("show", key, "--json")
            self.assertEqual(code, 0, reply)
            self.assertEqual(json.loads(reply)[0]["status"], status)
        with mock.patch.dict(os.environ, repo.env, clear=True):
            reopened = writer.invoke_tracker("operation.record-choice", dict(common, reopen=True))
        self.assertEqual(reopened["status"], "completed", reopened)
        self.assertEqual(reopened["item"]["choiceRecords"][-1]["reopen"], True)
        code, reply = repo.dotdiw("ready", "--json")
        self.assertEqual(code, 0, reply)
        self.assertEqual({row["id"] for row in json.loads(reply)}, {draft})

    def test_interrupted_pass_resumes_from_the_same_report(self):
        self.check_settlement("pass")

    def test_interrupted_filter_resumes_from_the_same_report(self):
        self.check_settlement("filter-out")

    def check_settlement(self, outcome):
        writer = load_module("beads_native_pick_settlement", DOTDIW)
        bridge = os.environ["DOTDIW_BEADS_PICK_BRIDGE"]
        repo = Repo(tracker="beads")
        self.addCleanup(repo.close)

        def cli(*args):
            code, reply = repo.dotdiw(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        def native(*args):
            code, reply = repo.bd(*args)
            self.assertEqual(code, 0, reply)
            return json.loads(reply) if "--json" in args else reply

        def ask(process, value):
            self.assertIsNotNone(process.stdin)
            process.stdin.write(json.dumps(value) + "\n")
            process.stdin.flush()

        def listen(process):
            self.assertIsNotNone(process.stdout)
            self.assertTrue(select.select([process.stdout], [], [], 30)[0])
            line = process.stdout.readline()
            if not line:
                self.fail(process.stderr.read())
            return json.loads(line)

        cli("init", "--prefix", "renewal")
        steps = [
            {
                "id": "age",
                "title": "Recent request",
                "pick": "Recent request",
                "pickOrdinal": 0,
                "pickAfter": [],
            },
            {"id": "read", "title": "Read the request", "needs": ["age"]},
            {
                "id": "renewal",
                "title": "Renewal request",
                "pick": "Renewal request",
                "pickOrdinal": 1,
                "pickAfter": ["read"],
                "needs": ["age"],
            },
            {
                "id": "draft",
                "title": "Prepare the reply",
                "needs": ["renewal"],
                "claim": {"statement": "Prepared revision {{revision}}.", "slots": ["revision"]},
            },
        ]
        request = {
            "root": repo.path,
            "tracker": "beads",
            "title": "Renewal reply",
            "formulaRef": "renewal",
            "steps": steps,
        }
        activation = []
        activate = writer.beads_pick_activate

        def interrupt_activation(*args):
            activation.append(args)
            return "fixture interrupted before activation"

        with mock.patch.dict(os.environ, repo.env, clear=True):
            with mock.patch.dict(os.environ, DOTDIW_BEADS_PICK_BRIDGE="/missing/companion"):
                refused = writer.invoke_tracker("operation.pour-steps", request)
            self.assertEqual(refused["reason"], "pick-unsupported", refused)
            self.assertNotIn("rootId", refused)
            with mock.patch.object(writer, "beads_pick_activate", interrupt_activation):
                staged = writer.invoke_tracker("operation.pour-steps", request)
        self.assertEqual(staged["status"], "failed", staged)
        self.assertIn("fixture interrupted before activation", staged["summary"])
        self.assertEqual(len(activation), 1)
        root, guard = staged["rootId"], staged["guardId"]
        age, read, renewal, draft = staged["stepIds"]
        age_basis = cli("pick", age, "--json")["basis"]
        age_args = ("pick", age, "undetermined", "--basis", age_basis, "--json")
        code, refused = repo.dotdiw(*age_args)
        self.assertNotEqual(code, 0, refused)
        self.assertIn("awaits a complete run", refused)
        self.assertEqual(cli("pick", age, "--json")["history"], [])
        metadata = native("show", root, "--json")[0]["metadata"]
        metadata["fixture"] = {"keep": "evidence unrelated to the report"}
        native("update", root, "--metadata=" + json.dumps(metadata))

        def publish():
            with mock.patch.dict(os.environ, repo.env, clear=True):
                return activate(*activation[0])

        if outcome == "filter-out":
            blocked_on = native("create", "Approve the pour", "--json")["id"]
            native("dep", "add", guard, blocked_on)
            self.assertIn(blocked_on, publish())
        else:
            native("dep", "remove", draft, renewal)
            self.assertIn("%s lost its poured requirement %s" % (draft, renewal), publish())

        before = native("show", root, "--json")[0]
        self.assertFalse(before["metadata"]["dotdiw"]["whole"])
        self.assertNotEqual(native("show", guard, "--json")[0]["status"], "closed")
        self.assertNotIn(age, {row["id"] for row in native("ready", "--json")})
        if outcome == "filter-out":
            native("close", blocked_on)
        else:
            native("dep", "add", draft, renewal)
        self.assertIsNone(publish())
        published = native("show", root, "--json")[0]
        finished_guard = native("show", guard, "--json")[0]
        self.assertTrue(published["metadata"]["dotdiw"]["whole"])
        self.assertEqual(finished_guard["status"], "closed")
        self.assertIsNone(publish())
        self.assertEqual(native("show", guard, "--json")[0]["revision"], finished_guard["revision"])
        self.assertEqual(native("show", root, "--json")[0]["revision"], published["revision"])
        command = [bridge, os.path.join(repo.workspace(), ".beads"), "Pick evaluator"]

        def interrupt_report(report):
            with subprocess.Popen(
                command,
                cwd=repo.path,
                env=repo.env,
                text=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as process:
                try:
                    rows = listen(process)
                    plan, action, _ = writer.beads_pick_settlement_plan(rows, report)
                    self.assertEqual(action, "record")
                    self.assertIsNotNone(plan)
                    ask(process, plan)
                    self.assertEqual(listen(process), "recorded")
                finally:
                    if process.poll() is None:
                        process.terminate()
                        process.communicate(timeout=30)

        def basis_of(pick):
            return cli("pick", pick, "--json")["basis"]

        with mock.patch.dict(repo.env, DOTDIW_BEADS_PICK_BRIDGE="/nonexistent/beads-companion"):
            code, refused = repo.dotdiw(*age_args)
        self.assertNotEqual(code, 0, refused)
        self.assertIn("No compatible pick companion", refused)
        self.assertEqual(cli("pick", age, "--json")["history"], [])
        cli(*age_args)
        cli(*age_args)
        self.assertNotEqual(native("show", age, "--json")[0]["status"], "closed")
        cli("pick", age, "pass", "--basis", age_basis, "--json")
        cli("close", read, "--json")
        report = {
            "item": renewal,
            "basis": basis_of(renewal),
            "result": outcome,
            "evidence": "ticket:42",
            "evidenceVersion": "r1",
            "observedAt": "2026-12-02T01:03:00+00:00",
        }
        interrupt_report(report)
        pending = native("show", root, "--json")[0]
        self.assertEqual(pending["metadata"]["dotdiw"]["picks"]["pickReports"][-1], report)
        self.assertNotEqual(native("show", renewal, "--json")[0]["status"], "closed")
        self.assertNotIn(draft, {row["id"] for row in cli("ready", "--json")})
        self.assertNotIn(draft, {row["id"] for row in native("ready", "--json")})

        def managed(operation, **fields):
            with mock.patch.dict(os.environ, repo.env, clear=True):
                return writer.invoke_tracker(
                    operation, dict(fields, id=draft, root=repo.path, tracker="beads")
                )

        self.assertEqual(managed("operation.close-item")["status"], "blocked")
        self.assertNotEqual(
            managed("operation.update-item", status="in_progress")["status"], "completed"
        )
        self.assertEqual(native("show", draft, "--json")[0]["status"], "open")
        for attempt in (
            ("ready", "--claim"),
            ("close", draft, "--claim-next"),
            ("assign", draft, "Test"),
            ("claim", draft, "revision: too-early"),
        ):
            code, refused = repo.dotdiw(*attempt)
            self.assertNotEqual(code, 0, (attempt, refused))
        with mock.patch.dict(repo.env, DOTDIW_BEADS_PICK_BRIDGE="/nonexistent/beads-companion"):
            code, refused = repo.dotdiw("assign", draft, "Test")
        self.assertNotEqual(code, 0, refused)
        untouched = native("show", draft, "--json")[0]
        self.assertFalse(untouched.get("assignee"))
        self.assertNotIn("dotdiw_value.revision", untouched["metadata"])
        opposite = "filter-out" if outcome == "pass" else "pass"
        code, refused = repo.dotdiw("pick", renewal, opposite, "--basis", report["basis"], "--json")
        self.assertNotEqual(code, 0, refused)
        self.assertIn("has a terminal report", refused)
        resume = (
            "pick",
            renewal,
            outcome,
            "--basis",
            report["basis"],
            "--evidence",
            "ticket:42",
            "--observed-at",
            report["observedAt"],
            "--evidence-version",
        )
        if outcome == "filter-out":
            native("update", read, "--title=Corrected request evidence")
            edited = cli("pick", renewal, "--json")
            self.assertEqual(edited["basis"], report["basis"])
            self.assertEqual(edited["state"], "pending")
            self.assertEqual(edited["history"], [report])
            signoff = native("create", "Independent sign-off", "--parent", root, "--json")["id"]
            code, refused = repo.dotdiw(*resume, "r1", "--json")
            self.assertNotEqual(code, 0, refused)
            self.assertIn("The report is recorded. Settlement is pending.", refused)
            self.assertIn(signoff, refused)
            self.assertNotEqual(native("show", root, "--json")[0]["status"], "closed")
            self.assertNotEqual(native("show", signoff, "--json")[0]["status"], "closed")
            self.assertNotIn(draft, {row["id"] for row in cli("ready", "--json")})
            cli("close", signoff)
            self.assertEqual(native("show", signoff, "--json")[0]["status"], "closed")
            self.assertEqual(cli("pick", renewal, "--json")["state"], "pending")
        recovered = cli(*resume, "r2", "--json")
        self.assertEqual(recovered["history"], [report])
        self.assertEqual(recovered["report"], report)
        self.assertEqual(recovered["state"], "filtered" if outcome == "filter-out" else "passed")
        self.assertFalse(recovered["eligible"])
        cli(*resume, "r1", "--json")
        disposition = cli("pick", root, "--json").get("disposition")
        self.assertEqual(disposition, "not-applicable" if outcome == "filter-out" else None)
        done = native("show", root, "--json")[0]
        self.assertEqual(done["metadata"]["fixture"], metadata["fixture"])
        self.assertEqual(done["metadata"]["dotdiw"]["picks"]["pickReports"][-1], report)
        picks = done["metadata"]["dotdiw"]["picks"]
        self.assertEqual(len(picks["pickReports"]), 3)
        self.assertEqual(picks.get("filteredBy"), renewal if outcome == "filter-out" else None)
        self.assertEqual(native("show", read, "--json")[0]["status"], "closed")
        self.assertEqual(native("show", renewal, "--json")[0]["status"], "closed")
        self.assertEqual(native("show", draft, "--json")[0]["status"], "open")
        self.assertEqual(native("show", draft, "--json")[0]["parent"], root)
        self.assertEqual(done["status"] == "closed", outcome == "filter-out")
        ready = {row["id"] for row in cli("ready", "--json")}
        eligible = {
            row["item"]["id"] for row in cli("pick", root, "--json")["items"] if row["eligible"]
        }
        self.assertEqual(draft in ready, draft in eligible)
        if outcome == "filter-out":
            self.assertNotIn(draft, ready)
            self.assertEqual(managed("operation.close-item")["status"], "blocked")
            self.assertNotEqual(
                managed("operation.update-item", status="in_progress")["status"], "completed"
            )
        else:
            self.assertIn(draft, ready)
            native("update", read, "--title=Corrected request evidence")
            self.assertNotIn(draft, {row["id"] for row in cli("ready", "--json")})
            self.assertEqual(managed("operation.close-item")["status"], "blocked")
            self.assertNotEqual(
                managed("operation.update-item", status="in_progress")["status"], "completed"
            )
            self.assertEqual(native("show", draft, "--json")[0]["status"], "open")
            changed = basis_of(renewal)
            self.assertNotEqual(changed, report["basis"])
            native("update", read, "--title=Read the request")
            fresh = basis_of(renewal)
            self.assertNotEqual(fresh, report["basis"])
            self.assertNotEqual(fresh, changed)
            code, refused = repo.dotdiw(*resume, "r1", "--json")
            self.assertNotEqual(code, 0, refused)
            self.assertIn("fresh evidence basis", refused)
            self.assertNotIn(draft, {row["id"] for row in cli("ready", "--json")})
            cli("pick", renewal, "pass", "--basis", fresh, "--json")
            cli("update", draft, "--status", "in_progress", "--assignee", "me", "--json")
            started = native("show", draft, "--json")[0]
            self.assertEqual(started["status"], "in_progress")
            self.assertEqual(started["assignee"], "Test")
            cli("claim", draft, "revision: draft-r1", "--json")
            first_claim = native("show", draft, "--json")[0]
            cli("claim", draft, "revision: draft-r1", "--json")
            repeated = native("show", draft, "--json")[0]
            self.assertEqual(repeated["revision"], first_claim["revision"])
            self.assertEqual(repeated["metadata"]["dotdiw_value.revision"]["text"], "draft-r1")
            with mock.patch.dict(os.environ, repo.env, clear=True):
                closed = writer.invoke(
                    "operation.forward-to-the-tracker",
                    {
                        "root": repo.path,
                        "tracker": "beads",
                        "terminal": True,
                        "arguments": ["close", draft, "--reason", "Draft ready"],
                    },
                )
            self.assertEqual(closed["status"], "completed", closed)
            self.assertEqual(closed["closedRefs"], [draft, root], closed)
            self.assertEqual(native("show", draft, "--json")[0]["status"], "closed")
            self.assertEqual(native("show", root, "--json")[0]["status"], "closed")


@uses("bd")
@unittest.skipUnless(shutil.which("bd"), "bd is not installed")
class BeadsFormulaChoices(ChoiceScenario, unittest.TestCase):
    """Exercise historical choice records in a real native store.

    Only the fixture writer uses the former capability declaration. Reads,
    choices, edits and closes all use the installed adapter's normal door.
    New-pour refusal is exercised separately by TheBeadsAdapter.
    """

    native_close_excludes_inactive_children = False

    def completed_choice_fixture(self, owner, step):
        # Seed the native Done state left by the former writer. This is only
        # arrangement for tests of subsequent edits, reads or decisions.
        self.assertEqual(self.command("close", step)[0], 0)
        code, out = self.repo.bd("close", owner, "--force")
        self.assertEqual(code, 0, out)

    def command(self, *args):
        if args[:2] == ("formula", "pour"):
            result = historical_beads_pour(
                self.fixture_writer, self.repo, "operation.pour-procedure", ident=args[2]
            )
            with (
                io.StringIO() as output,
                contextlib.redirect_stdout(output),
                contextlib.redirect_stderr(output),
            ):
                self.fixture_writer.show_pour({"json": "--json" in args}, result)
                return result["exitCode"], output.getvalue()
        return super().command(*args)

    def followup_ask(self, operation, **fields):
        if operation == "operation.pour-steps":
            return historical_beads_pour(self.fixture_writer, self.repo, operation, **fields)
        return super().followup_ask(operation, **fields)

    def native_parent_with_excluded_child(self):
        root, steps = self.prepared()
        self.select(root, "send")
        ask = self.followup_ask
        parent = ask("operation.create-item", title="Parent")["item"]["id"]
        self.assertEqual(
            ask("operation.update-item", id=steps["hold"], parent=parent)["status"], "completed"
        )
        return parent, steps["hold"]

    def test_a_historical_run_retains_its_evidence_and_can_be_explicitly_reopened(self):
        root, steps = self.prepared("before-upgrade")
        selected = self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        observed = self.run_read(root)
        self.assertEqual(selected["choice"]["basis"], observed["choice"]["basis"])
        self.assertEqual(observed["choice"]["outcome"], "send")
        self.assertTrue(any("/before-upgrade" in means for means in observed["verifyUsing"]))
        self.assertEqual(
            self.followup_ask("operation.show-item", id=root)["item"]["status"], "open"
        )
        self.assertEqual(
            self.command("choice", root, "--reopen", "--basis", observed["choice"]["basis"])[0], 0
        )
        self.prepare(steps, "after-upgrade")
        self.assertEqual(self.select(root, "hold")["choice"]["outcome"], "hold")

    def test_an_outcome_does_not_complete_its_step_and_unchosen_steps_are_not_completed(self):
        root, steps = self.prepared()
        self.select(root, "send")
        self.assertNotEqual(self.command("close", steps["hold"])[0], 0)
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        for key, status in (
            (root, "open"),
            (steps["send"], "closed"),
            (steps["hold"], "open"),
            (steps["revise"], "open"),
        ):
            self.assertEqual(
                self.followup_ask("operation.show-item", id=key)["item"]["status"], status
            )
        # A different worker moved this alternative before maintenance began.
        other = self.followup_ask("operation.create-item", title="Independent work")["item"]["id"]
        self.assertEqual(self.command("update", steps["hold"], "--parent", other)[0], 0)
        self.assertNotEqual(self.command("close", other)[0], 0)
        self.assertFalse(self.remove_recovery_edge(steps["hold"], root, "parent-child"))
        self.assertTrue(self.remove_recovery_edge(steps["revise"], root, "parent-child"))
        self.assertEqual(self.command("close", root)[0], 0)
        self.assertEqual(
            self.repo.bd("dep", "add", steps["revise"], root, "--type=parent-child")[0], 0
        )
        self.assertNotEqual(self.command("close", other)[0], 0)
        observed = self.run_read(root)
        self.assertEqual(observed["choice"]["outcome"], "send")
        by_id = {entry["item"]["id"]: entry["item"]["status"] for entry in observed["items"]}
        self.assertEqual((by_id[steps["revise"]], by_id[steps["hold"]]), ("open", "open"))

    def native_edges(self, dependent):
        code, raw = self.repo.bd("show", dependent, "--json")
        self.assertEqual(code, 0, raw)
        (row,) = json.loads(raw)
        self.assertEqual(row["id"], dependent)
        return {(e["id"], e.get("dependency_type")) for e in row.get("dependencies", [])}

    def remove_recovery_edge(self, dependent, prerequisite, kind):
        if (prerequisite, kind) not in self.native_edges(dependent):
            return False
        code, out = self.repo.bd("dep", "remove", dependent, prerequisite)
        self.assertEqual(code, 0, out)
        return True

    def test_exclusive_recovery_of_a_nested_native_choice_preserves_its_other_blockers(self):
        self.repo.write(
            "wrapper.formula.toml",
            'formula="wrap"\n[[steps]]\nid="call"\ntitle="Renewal"\nformula="handle-renewal-reply"\n'
            '[[steps]]\nid="finish"\ntitle="Dispatch"\nneeds=["call"]\n',
        )
        code, out = self.command("formula", "pour", "wrap", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root = poured["rootId"]
        caller, finish = poured["stepIds"]
        prepare, send, revise, hold = poured["calls"][0]["stepIds"]
        other = self.followup_ask("operation.create-item", title="Independent sign-off")["item"][
            "id"
        ]
        self.assertEqual(self.repo.bd("dep", "add", caller, other)[0], 0)
        self.prepare({"prepare": prepare}, "approved-revision")
        selected = self.select(caller, "send")
        choice = next(c for c in selected["calls"] if c["item"] == caller)["choice"]
        self.assertEqual(self.command("close", send)[0], 0)
        for key in (revise, hold):
            self.assertTrue(self.remove_recovery_edge(key, root, "parent-child"))
        self.assertNotEqual(self.command("close", caller)[0], 0)
        for key in (revise, hold):
            self.assertTrue(self.remove_recovery_edge(caller, key, "blocks"))
        self.assertNotEqual(self.command("close", caller)[0], 0)
        self.assertNotEqual(self.command("close", finish)[0], 0)
        self.assertNotEqual(self.command("close", root)[0], 0)
        edges = [(key, root, "parent-child") for key in (revise, hold)]
        edges.extend((caller, key, "blocks") for key in (revise, hold))

        def restore():
            for dependent, prerequisite, kind in reversed(edges):
                code, out = self.repo.bd("dep", "add", dependent, prerequisite, "--type=" + kind)
                self.assertEqual(code, 0, out)
                self.assertIn((prerequisite, kind), self.native_edges(dependent))

        restore()
        self.assertIn((other, "blocks"), self.native_edges(caller))
        self.assertEqual(self.command("close", other)[0], 0)
        for edge in edges:
            self.assertTrue(self.remove_recovery_edge(*edge))
        for key in (caller, finish, root):
            code, out = self.command("close", key)
            self.assertEqual(code, 0, (key, out))
        restore()
        self.assertIn((other, "blocks"), self.native_edges(caller))
        after = self.run_read(root)
        call = next(c for c in after["calls"] if c["item"] == caller)
        self.assertEqual((call["status"], call["choice"]), ("closed", choice))
        self.assertIn("approved-revision", " ".join(call["verifyUsing"]))
        states = {r["item"]["id"]: r["item"]["status"] for r in after["items"]}
        self.assertEqual(
            [states[k] for k in (send, finish, revise, hold)], ["closed", "closed", "open", "open"]
        )
        self.assertEqual(
            self.followup_ask("operation.show-item", id=root)["item"]["status"], "closed"
        )

    def test_a_native_wait_added_after_admission_still_blocks_the_close(self):
        parent, excluded = self.native_parent_with_excluded_child()
        ask = self.followup_ask
        spawner = ask("operation.create-item", title="Spawner")["item"]["id"]
        spawned = ask("operation.create-item", title="Spawned", parent=spawner)["item"]["id"]
        module = load_module("native_wait_during_close")
        native = module.beads_quiet
        added: list[str] = []

        def add_wait(words, root, *args, **kwargs):
            answer = native(words, root, *args, **kwargs)
            if words[:1] == ["blocked"] and not added:
                added.append(spawner)
                code, out = self.repo.bd("dep", "add", parent, spawner, "--type", "waits-for")
                self.assertEqual(code, 0, out)
                self.assertNotEqual(self.repo.bd("close", parent)[0], 0)
            return answer

        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "beads_quiet", add_wait),
        ):
            closed = module.invoke_tracker(
                "operation.close-item", dict(root=self.repo.path, id=parent)
            )
        self.assertEqual(added, [spawner])
        self.assertNotEqual(closed["status"], "completed", closed)
        self.assertFalse(closed.get("closedIds"), closed)
        for key in (parent, spawned, excluded):
            self.assertEqual(
                json.loads(self.repo.bd("show", key, "--json")[1])[0]["status"], "open"
            )

    def test_a_pin_added_after_forwarded_close_admission_is_preserved(self):
        parent, excluded = self.native_parent_with_excluded_child()
        module = load_module("native_pin_during_forward")
        native = module.beads_quiet
        pins: list[str] = []

        def pin_after_read(words, root, *args, **kwargs):
            result = native(words, root, *args, **kwargs)
            if words[:1] == ["blocked"] and not pins:
                code, out = self.repo.bd("update", parent, "--status", "pinned")
                self.assertEqual(code, 0, out)
                pins.append(parent)
            return result

        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "beads_quiet", pin_after_read),
        ):
            answer = module.invoke(
                "operation.forward-to-the-tracker",
                {
                    "root": self.repo.path,
                    "arguments": ["close", parent],
                    "terminal": False,
                },
            )
        self.assertEqual(pins, [parent])
        self.assertNotEqual(answer["exitCode"], 0, answer)
        self.assertFalse(answer.get("closedRefs"), answer)
        self.assertEqual(
            json.loads(self.repo.bd("show", parent, "--json")[1])[0]["status"], "pinned"
        )
        self.assertEqual(
            json.loads(self.repo.bd("show", excluded, "--json")[1])[0]["status"], "open"
        )

    def test_a_native_wait_names_the_spawner_in_the_record_and_at_the_terminal(self):
        parent, excluded = self.native_parent_with_excluded_child()
        ask = self.followup_ask
        spawner = ask("operation.create-item", title="Spawner")["item"]["id"]
        ask("operation.create-item", title="Spawned", parent=spawner)
        self.assertEqual(self.repo.bd("dep", "add", parent, spawner, "--type", "waits-for")[0], 0)
        closed = ask("operation.close-item", id=parent)
        with self.subTest("record"):
            self.assertEqual(closed.get("blockedBy"), [spawner], closed)
        with self.subTest("terminal"):
            code, out = self.command("close", parent)
            self.assertNotEqual(code, 0, out)
            self.assertIn(spawner, out)
            self.assertNotIn("--force", out)
        self.assertEqual(
            json.loads(self.repo.bd("show", excluded, "--json")[1])[0]["status"], "open"
        )

    def test_an_ordered_batch_recognizes_a_prerequisite_it_just_closed(self):
        parent, excluded = self.native_parent_with_excluded_child()
        need = self.followup_ask("operation.create-item", title="Prerequisite")["item"]["id"]
        self.assertEqual(self.repo.bd("dep", "add", parent, need)[0], 0)
        code, out = self.command("close", need, parent, "--reason=first", "--reason=second")
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("blocked by " + need, out)
        row = json.loads(self.repo.bd("show", need, "--json")[1])[0]
        self.assertEqual((row["status"], row["close_reason"]), ("closed", "first"))
        self.assertEqual(json.loads(self.repo.bd("show", parent, "--json")[1])[0]["status"], "open")
        self.assertEqual(
            json.loads(self.repo.bd("show", excluded, "--json")[1])[0]["status"], "open"
        )

    def test_an_excluded_child_preserves_native_pin_and_waits_for_protections(self):
        run, steps = self.prepared()
        self.select(run, "send")
        ask = self.followup_ask
        task, spawner = [
            ask("operation.create-item", title=t)["item"]["id"] for t in ("Parent", "Spawner")
        ]
        self.assertEqual(
            ask("operation.update-item", id=steps["hold"], parent=task)["status"], "completed"
        )
        self.assertEqual(self.repo.bd("update", task, "--status", "pinned")[0], 0)
        self.assertNotEqual(self.repo.bd("close", task)[0], 0)
        with self.subTest(protection="pin"):
            closed = ask("operation.close-item", id=task)
            self.assertNotEqual(closed["status"], "completed", closed)
            self.assertEqual(
                json.loads(self.repo.bd("show", task, "--json")[1])[0]["status"], "pinned"
            )
        self.assertEqual(self.repo.bd("update", task, "--status", "open")[0], 0)
        spawned = ask("operation.create-item", title="Spawned work", parent=spawner)["item"]["id"]
        self.assertEqual(self.repo.bd("dep", "add", task, spawner, "--type", "waits-for")[0], 0)
        self.assertNotEqual(self.repo.bd("close", task)[0], 0)
        with self.subTest(protection="waits-for"):
            self.assertNotEqual(self.command("close", task)[0], 0)
            for key in (task, spawner, spawned):
                self.assertEqual(
                    json.loads(self.repo.bd("show", key, "--json")[1])[0]["status"], "open"
                )

        self.assertEqual(self.repo.bd("close", spawned)[0], 0)
        self.assertNotEqual(self.command("close", task)[0], 0)
        self.assertEqual(self.command("update", steps["hold"], "--parent", "")[0], 0)
        code, output = self.command("close", task)
        self.assertEqual(code, 0, output)
        self.assertEqual(
            json.loads(self.repo.bd("show", spawner, "--json")[1])[0]["status"], "open"
        )

    def test_mixed_batch_continues_to_the_eligible_target_after_a_refusal(self):
        run, steps = self.prepared()
        self.select(run, "send")
        ask = self.followup_ask
        work, waiting = [
            ask("operation.create-item", title=t)["item"]["id"] for t in ("Work", "Wait")
        ]
        self.assertEqual(
            ask("operation.update-item", id=steps["hold"], parent=work)["status"], "completed"
        )
        code, out = self.repo.bd(
            "gate", "create", "--type=timer", "--timeout=48h", "--blocks", waiting, "--json"
        )
        self.assertEqual(code, 0, out)
        gate = json.loads(out)["id"]
        free = ask("operation.create-item", title="Eligible task")["item"]["id"]
        code, out = self.command(
            "close", gate, work, free, "--reason=first", "--reason=second", "--reason=third"
        )
        self.assertNotEqual(code, 0, out)
        self.assertEqual(json.loads(self.repo.bd("show", work, "--json")[1])[0]["status"], "open")
        row = json.loads(self.repo.bd("show", free, "--json")[1])[0]
        self.assertEqual(row["status"], "closed", out)
        self.assertEqual(row["close_reason"], "third")
        self.assertEqual(json.loads(self.repo.bd("show", gate, "--json")[1])[0]["status"], "open")

    def test_batch_close_preserves_the_native_gate_check_on_another_target(self):
        owner, steps = self.prepared()
        self.select(owner, "send")
        ask = self.followup_ask
        parent, waiting = [
            ask("operation.create-item", title=title)["item"]["id"]
            for title in ("Independent task", "Await timer")
        ]
        self.assertEqual(
            ask("operation.update-item", id=steps["hold"], parent=parent)["status"], "completed"
        )
        code, answer = self.repo.bd(
            "gate", "create", "--type=timer", "--timeout=48h", "--blocks", waiting, "--json"
        )
        self.assertEqual(code, 0, answer)
        gate = json.loads(answer)["id"]
        self.assertNotEqual(self.repo.bd("close", gate)[0], 0)
        code, answer = self.command("close", parent, gate)
        self.assertNotEqual(code, 0, answer)
        self.assertEqual(json.loads(self.repo.bd("show", parent, "--json")[1])[0]["status"], "open")
        self.assertEqual(json.loads(self.repo.bd("show", gate, "--json")[1])[0]["status"], "open")
        self.assertEqual(
            json.loads(self.repo.bd("show", steps["hold"], "--json")[1])[0]["status"], "open"
        )

        # A successful batch of eligible targets retains positional reasons.
        left, right = [
            ask("operation.create-item", title=title)["item"]["id"]
            for title in ("Another parent", "Independent sibling")
        ]
        code, answer = self.command(
            "close", left, right, "--json", "-r", right, "--reason=finished"
        )
        self.assertEqual(code, 0, answer)
        # The repo test helper combines stderr with stdout. A native warning about
        # the open child can precede the JSON document.
        result = json.loads(answer[answer.index("[") :].split("\nwarning:", 1)[0])
        self.assertEqual(
            [(r["id"], r["close_reason"]) for r in result], [(left, right), (right, "finished")]
        )

    def test_read_and_ready_withhold_a_delivery_with_an_open_owned_step(self):
        self.check_owned_step_readiness()

    def test_seven_review_field_readback_failure_and_unchanged_retry_repair_stale_work(self):
        root, steps = self.prepared()
        prep, send = steps["prepare"], steps["send"]
        self.select(root, "send")
        self.assertEqual(self.command("close", send)[0], 0)
        module = load_module("field_readback_repair", DOTDIW)
        native, shown = module.beads_quiet, module.beads_shown
        committed = False

        def saved(args, checkout=None, **kwargs):
            nonlocal committed
            answer = native(args, checkout, **kwargs)
            if args[:2] == ["update", prep] and "--title" in args and answer[0] == 0:
                committed = True
            return answer

        def read(ids, checkout=None):
            nonlocal committed
            if committed:
                committed = False
                return None
            return shown(ids, checkout)

        request = {"root": self.repo.path, "id": prep, "title": "Changed prerequisite"}
        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "beads_quiet", saved),
            mock.patch.object(module, "beads_shown", read),
        ):
            partial = module.beads_update(request)
        self.assertEqual(partial["status"], "failed", partial)
        self.assertEqual(self.run_read(root)["choice"]["status"], "stale")
        for key in (root, send):
            self.assertEqual(
                json.loads(self.repo.bd("show", key, "--json")[1])[0]["status"], "open"
            )
        # Simulate an interruption before repair, then retry an unchanged edit.
        for key in (root, send):
            code, out = self.repo.bd("close", key, "--force")
            self.assertEqual(code, 0, out)
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            retry = module.beads_update(request)
        self.assertEqual(retry["status"], "completed", retry)
        for key in (root, send):
            self.assertEqual(
                json.loads(self.repo.bd("show", key, "--json")[1])[0]["status"], "open"
            )

    def test_eight_review_removal_readback_failure_still_repairs_the_choice(self):
        root, steps = self.prepared()
        other = self.followup_ask("operation.create-item", title="Closed prerequisite")["item"][
            "id"
        ]
        self.assertEqual(self.command("close", other)[0], 0)
        prep, send = steps["prepare"], steps["send"]
        self.assertEqual(
            self.followup_ask("operation.add-need", id=prep, needs=other)["status"], "completed"
        )
        self.select(root, "send")
        self.assertEqual(self.command("close", send)[0], 0)
        module = load_module("review_removal_readback", DOTDIW)
        shown = module.beads_shown
        revise = module.beads_revise
        fail_next = False

        def revised(*args):
            nonlocal fail_next
            result = revise(*args)
            fail_next = True
            return result

        def unread(ids, checkout=None):
            nonlocal fail_next
            if fail_next:
                fail_next = False
                return None
            return shown(ids, checkout)

        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "beads_revise", revised),
            mock.patch.object(module, "beads_shown", unread),
        ):
            reply = module.beads_update({"root": self.repo.path, "id": prep, "dropNeeds": [other]})
        self.assertEqual(reply["status"], "failed", reply)
        self.assertEqual(self.run_read(root)["choice"]["status"], "stale")
        for key in (root, send):
            self.assertEqual(
                json.loads(self.repo.bd("show", key, "--json")[1])[0]["status"], "open"
            )

    def test_link_failed_revision_still_reopens_the_affected_selection(self):
        root, steps = self.prepared()
        other = self.followup_ask("operation.create-item", title="Closed prerequisite")["item"][
            "id"
        ]
        self.assertEqual(self.command("close", other)[0], 0)
        self.assertEqual(
            self.followup_ask("operation.add-need", id=steps["prepare"], needs=other)["status"],
            "completed",
        )
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        mod = load_module("failed_dependency_receipt", DOTDIW)
        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(mod, "beads_revise", return_value="receipt unavailable"),
        ):
            out = mod.beads_update(
                {"root": self.repo.path, "id": steps["prepare"], "dropNeeds": [other]}
            )
        self.assertEqual(out["status"], "failed", out)
        self.assertIn("receipt unavailable", out["summary"])
        self.assertEqual(self.run_read(root)["choice"]["status"], "stale")
        for key in (root, steps["send"]):
            self.assertEqual(
                json.loads(self.repo.bd("show", key, "--json")[1])[0]["status"], "open"
            )

    def test_link_contending_removal_rechecks_the_edge_under_the_graph_lock(self):
        root, steps = self.prepared()
        key = steps["prepare"]
        other = self.followup_ask("operation.create-item", title="Closed prerequisite")["item"][
            "id"
        ]
        self.assertEqual(self.command("close", other)[0], 0)
        self.assertEqual(
            self.followup_ask("operation.add-need", id=key, needs=other)["status"], "completed"
        )
        mod = load_module("competing_dependency_removals", DOTDIW)
        entered, resume = threading.Event(), threading.Event()
        batch = mod.beads_batch
        results = []
        command = {"root": self.repo.path, "id": key, "dropNeeds": [other]}

        def pause(rows, checkout):
            if threading.current_thread().name == "first-remover":
                entered.set()
                if not resume.wait(90):
                    raise RuntimeError("waiting for the competing remover")
            return batch(rows, checkout)

        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(mod, "beads_batch", pause),
        ):
            worker = threading.Thread(
                name="first-remover", target=lambda: results.append(mod.beads_update(command))
            )
            worker.start()
            try:
                self.assertTrue(entered.wait(90))
                with open(os.path.join(self.repo.workspace(), mod.TRACKER_LOCK), "a") as contender:
                    with self.assertRaises(BlockingIOError):
                        mod.fcntl.flock(contender, mod.fcntl.LOCK_EX | mod.fcntl.LOCK_NB)
            finally:
                resume.set()
                worker.join(90)
            self.assertEqual(results[0]["status"], "completed", results)
            self.select(root, "send")
            self.assertEqual(self.command("close", steps["send"])[0], 0)
            before = self.run_read(root)
            self.assertEqual(mod.beads_update(command)["status"], "completed")
            self.assertEqual(self.run_read(root), before)

    def test_six_reparent_and_dependency_hold_the_same_graph_lock(self):
        proof, send, handoff = self.eight_edges()
        module = load_module("six_graph")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            native = module.beads_quiet

            def while_moving(args, root=None, **kwargs):
                if args[:2] == ["update", send] and "--parent" in args:
                    with open(
                        os.path.join(self.repo.workspace(), module.TRACKER_LOCK), "a"
                    ) as contender:
                        with self.assertRaises(BlockingIOError):
                            module.fcntl.flock(
                                contender, module.fcntl.LOCK_EX | module.fcntl.LOCK_NB
                            )
                return native(args, root, **kwargs)

            with mock.patch.object(module, "beads_quiet", while_moving):
                result = module.beads_update(
                    {"root": self.repo.path, "id": send, "parent": handoff}
                )
            self.assertEqual(result["status"], "completed", result)
            refused = module.beads_need({"root": self.repo.path, "id": proof, "needs": handoff})
            self.assertEqual(refused.get("reason"), "cycle", refused)

    def test_eight_a_legacy_native_revision_preserves_only_the_original_decision(self):
        root, steps = self.prepared()
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        self.assertEqual(
            self.repo.bd("update", steps["prepare"], "--unset-metadata=dotdiw_revision")[0], 0
        )
        legacy = self.eight_original_basis(root, steps["prepare"])
        raw = json.loads(self.repo.bd("show", root, "--json")[1])[0]["metadata"]
        key = next(k for k in raw if k.startswith("dotdiw_choice."))
        entry = json.loads(raw[key])
        entry["basis"] = legacy
        payload = json.dumps(entry, separators=(",", ":"))
        self.assertEqual(
            self.repo.bd("update", root, "--set-metadata=" + key + "=" + payload)[0], 0
        )
        self.eight_check_upgraded(root, steps, legacy)

    def test_eight_repeating_a_mixed_update_preserves_the_new_decision(self):
        root, steps = self.pour()
        other = self.followup_ask("operation.create-item", title="Other")["item"]["id"]
        self.assertEqual(
            self.followup_ask("operation.add-need", id=steps["prepare"], needs=other)["status"],
            "completed",
        )
        write = dict(id=steps["prepare"], title="New title", dropNeeds=[other])
        self.assertEqual(self.followup_ask("operation.update-item", **write)["status"], "completed")
        self.prepare(steps, "r1")
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        before = self.run_read(root)
        self.assertEqual(self.followup_ask("operation.update-item", **write)["status"], "completed")
        self.assertEqual(self.run_read(root), before)

    def test_eight_concurrent_edges_cannot_authorize_a_cycle(self):
        edges = self.eight_edges()
        m = load_module("eight_beads_edges")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            self.eight_racing_edges(m.beads_need, m, "beads_batch", *edges)

    def test_eight_forwarded_and_adapter_writes_share_the_graph_lock(self):
        edges = self.eight_edges()
        m = load_module("eight_forwarded_edges")

        def forwarded(request):
            code, message = self.command("dep", "add", request["id"], request["needs"])
            return {
                "status": "failed" if code else "completed",
                "reason": "cycle"
                if "cycle" in message.lower() or "cannot need" in message
                else message,
            }

        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            self.eight_racing_edges(m.beads_need, m, "beads_batch", *edges, second_add=forwarded)

    def seven_parent_read_during_move(self, listing):
        root, _ = self.prepared()
        other = self.followup_ask("operation.create-item", title="Another parent")["item"]["id"]
        module = load_module("seven_parent_move")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            real = module.beads_quiet
            args = ["list", "--json", "-n", "0", *module.BEADS_EVERY_ROW, "--parent", root]
            code, out, err = real(args, self.repo.path)
            self.assertEqual(code, 0, out + err)
            candidates = [r["id"] for r in json.loads(out)]
            self.assertGreaterEqual(len(candidates), 2)
            moved: list[str] = []

            def after_list(args, at=None, **kwargs):
                result = real(args, at, **kwargs)
                if (
                    args[:1] == ["list"]
                    and "--parent" in args
                    and args[args.index("--parent") + 1] == root
                    and not moved
                ):
                    moved.append(candidates[0])
                    self.assertEqual(
                        real(["update", candidates[0], "--parent", other, "--json"], at)[0], 0
                    )
                return result

            with mock.patch.object(module, "beads_quiet", side_effect=after_list):
                result = (
                    module.beads_list(
                        {"root": self.repo.path, "scope": "open", "parent": root, "limit": 1}
                    )
                    if listing
                    else module.beads_show({"root": self.repo.path, "id": root})
                )
        self.assertEqual(moved, [candidates[0]])
        self.assertEqual(result["status"], "completed", result)
        items = result["items"] if listing else result["children"]
        self.assertTrue(items, result)
        self.assertTrue(all(item.get("parent") == root for item in items), result)
        self.assertNotIn(candidates[0], [item["id"] for item in items])
        if listing:
            self.assertEqual([item["id"] for item in items], [candidates[1]])

    def test_seven_show_rechecks_a_child_moved_during_hydration(self):
        self.seven_parent_read_during_move(False)

    def test_seven_parent_limit_is_applied_after_membership_is_rechecked(self):
        self.seven_parent_read_during_move(True)

    def test_ten_open_list_rechecks_rows_changed_during_revision_hydration(self):
        root, steps = self.prepared()
        self.select(root, "send")
        module = load_module("ten_open_listing")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            real = module.beads_quiet
            changed: list[str] = []

            def close_after_list(args, at=None, **kwargs):
                result = real(args, at, **kwargs)
                if args[:1] == ["list"] and "--all" not in args and not changed:
                    changed.append(steps["send"])
                    code, out, err = real(["close", steps["send"], "--force"], at)
                    self.assertEqual(code, 0, out + err)
                return result

            with mock.patch.object(module, "beads_quiet", side_effect=close_after_list):
                listed = module.beads_list({"root": self.repo.path, "scope": "open"})
        self.assertEqual(listed["status"], "completed", listed)
        self.assertEqual(changed, [steps["send"]])
        self.assertTrue(all(item["status"] != "closed" for item in listed["items"]), listed)
        self.assertNotIn(steps["send"], [item["id"] for item in listed["items"]])

    def test_nine_choice_status_requires_an_exact_durable_native_revision(self):
        root, steps = self.prepared()
        self.select(root, "send")
        before = self.run_read(root)
        module = load_module("nine_older_beads")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            real = module.beads_quiet

            def no_revision(args, at=None, **kwargs):
                code, out, err = real(args, at, **kwargs)
                if code == 0 and args[:1] == ["show"]:
                    rows = json.loads(out)
                    for row in rows:
                        row.pop("revision", None)
                    out = json.dumps(rows)
                return code, out, err

            with mock.patch.object(module, "beads_quiet", side_effect=no_revision):
                result = module.invoke_tracker(
                    "operation.update-item",
                    {"root": self.repo.path, "id": steps["prepare"], "status": "open"},
                )
        self.assertNotEqual(result["status"], "completed", result)
        self.assertIn("revision", result["summary"])
        self.assertEqual(self.run_read(root), before)

    def test_nine_a_retry_repairs_a_consumer_after_the_first_run_is_already_open(self):
        first, a, second, b, needed = self.nine_completed_consumers()
        module = load_module("nine_retry_cascade")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            real = module.beads_quiet

            def cut(args, at=None, **kwargs):
                if args[:2] == ["update", second] and any(
                    word.startswith("--set-metadata=" + module.BEADS_CHOICE) for word in args
                ):
                    return 1, "", "interrupted downstream withdrawal"
                return real(args, at, **kwargs)

            request = {"root": self.repo.path, "id": a["prepare"], "needs": needed}
            with mock.patch.object(module, "beads_quiet", side_effect=cut):
                failed = module.invoke_tracker("operation.add-need", request)
            self.assertEqual(failed["status"], "failed", failed)
            self.assertEqual(
                module.invoke_tracker("operation.show-item", {"root": self.repo.path, "id": first})[
                    "item"
                ]["status"],
                "open",
            )
            self.assertEqual(
                module.invoke_tracker(
                    "operation.show-item", {"root": self.repo.path, "id": second}
                )["item"]["status"],
                "closed",
            )
            before = module.invoke_tracker(
                "operation.show-item", {"root": self.repo.path, "id": a["prepare"]}
            )["item"].get("revision")
            retried = module.invoke_tracker("operation.add-need", request)
            self.assertEqual(retried["status"], "completed", retried)
            self.assertEqual(
                module.invoke_tracker(
                    "operation.show-item", {"root": self.repo.path, "id": a["prepare"]}
                )["item"].get("revision"),
                before,
            )
        for ident in (second, b["send"]):
            self.assertEqual(
                self.followup_ask("operation.show-item", id=ident)["item"]["status"], "open"
            )

    def test_nine_repeating_a_blocks_spelling_preserves_the_completed_run(self):
        needed = self.followup_ask("operation.create-item", title="External prerequisite")["item"][
            "id"
        ]
        self.assertEqual(self.command("close", needed)[0], 0)
        root, steps = self.pour()
        self.assertEqual(self.command("dep", needed, "--blocks", steps["prepare"])[0], 0)
        self.prepare(steps, "r1")
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        before = self.run_read(root)
        repeated = self.command("dep", needed, "--blocks", steps["prepare"])
        self.assertEqual(repeated[0], 0, repeated)
        self.assertEqual(self.run_read(root), before)

    def test_eleven_retry_finishes_invalidation_without_revising_an_existing_edge(self):
        for interruption in ("withdrawal", "reopening"):
            with self.subTest(interruption=interruption):
                root, steps = self.prepared()
                self.select(root, "send")
                self.assertEqual(self.command("close", steps["send"])[0], 0)
                needed = self.followup_ask("operation.create-item", title="New dependency")["item"][
                    "id"
                ]
                module = load_module("eleven_retry_dependency")
                with mock.patch.dict(os.environ, self.repo.env, clear=True):
                    request = {
                        "root": self.repo.path,
                        "arguments": ["dep", "add", steps["prepare"], needed],
                        "terminal": False,
                    }
                    real_batch = module.beads_batch

                    def fail_reopening(lines, checkout, run_batch=real_batch):
                        if any(line[:1] == ["update"] for line in lines):
                            return 1, "", "injected reopening failure"
                        return run_batch(lines, checkout)

                    patch = (
                        mock.patch.object(
                            module,
                            "beads_reopen_choice_roots",
                            return_value="injected invalidation failure",
                        )
                        if interruption == "withdrawal"
                        else mock.patch.object(module, "beads_batch", side_effect=fail_reopening)
                    )
                    with patch:
                        failed = module.invoke("operation.forward-to-the-tracker", request)
                    self.assertEqual(failed["status"], "failed", failed)
                    before = module.invoke_tracker(
                        "operation.show-item", {"root": self.repo.path, "id": steps["prepare"]}
                    )["item"]
                    self.assertIn(needed, before["needs"])
                    retried = module.invoke("operation.forward-to-the-tracker", request)
                    self.assertEqual(retried["status"], "completed", retried)
                    after = module.invoke_tracker(
                        "operation.show-item", {"root": self.repo.path, "id": steps["prepare"]}
                    )["item"]
                    self.assertEqual(after.get("revision"), before.get("revision"))
                self.assertEqual(
                    self.followup_ask("operation.show-item", id=root)["item"]["status"], "open"
                )
                self.assertEqual(
                    self.followup_ask("operation.show-item", id=steps["send"])["item"]["status"],
                    "open",
                )

    def test_eleven_status_only_aba_changes_a_verification_sources_revision(self):
        text = (
            RENEWAL_CHOICE.replace(
                "/drafts/{{ prepare-reply.draft-revision }}",
                "/drafts/{{ prepare-reply.draft-revision }}?policy={{ policy.revision }}",
            )
            + '\n[[steps]]\nid = "policy"\ntitle = "Record policy"\n[steps.claim]\nstatement = "Policy {{ revision }}"\n"revision:" = {}\n'
        )
        with open(
            os.path.join(self.repo.path, "renewal.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(text)
        code, out = self.command("formula", "pour", "handle-renewal-reply", "--json")
        self.assertEqual(code, 0, out)
        poured = json.loads(out)
        root, prepare, policy = poured["rootId"], poured["stepIds"][0], poured["stepIds"][-1]
        self.assertEqual(self.command("claim", policy, "revision: p1")[0], 0)
        self.prepare({"prepare": prepare}, "r1")
        module = load_module("eleven_status_receipt")
        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "beads_held_time", return_value="2026-11-25T01:00:00Z"),
        ):

            def ask(operation, **fields):
                return module.invoke_tracker(
                    "operation." + operation, dict(root=self.repo.path, tracker="beads", **fields)
                )

            before = module.invoke("operation.read-run", {"root": self.repo.path, "id": root})[
                "run"
            ]["choice"]["basis"]
            revision = ask("show-item", id=policy)["item"].get("revision")
            for status in ("in_progress", "open"):
                updated = ask("update-item", id=policy, status=status)
                self.assertEqual(updated["status"], "completed", updated)
            self.assertNotEqual(ask("show-item", id=policy)["item"].get("revision"), revision)
            chosen = ask("record-choice", id=root, basis=before, outcome="send")
            self.assertEqual(chosen.get("reason"), "changed-since-read", chosen)

    def test_eleven_retrying_a_forwarded_dependency_preserves_completed_work(self):
        root, steps = self.pour()
        external = self.followup_ask("operation.create-item", title="External preparation")["item"][
            "id"
        ]
        self.assertEqual(self.command("close", external)[0], 0)
        self.assertEqual(self.command("dep", "add", steps["prepare"], external)[0], 0)
        self.prepare(steps, "r1")
        self.select(root, "send")
        self.assertEqual(self.command("close", steps["send"])[0], 0)
        before = self.run_read(root)
        for args in (
            ("dep", "add", steps["prepare"], external),
            ("--json", "dep", "add", steps["prepare"], external),
        ):
            code, out = self.command(*args)
            self.assertEqual(code, 0, out)
            self.assertEqual(self.run_read(root), before)

    def test_eleven_status_only_update_cannot_reopen_a_released_guard(self):
        root, steps = self.prepared()
        self.select(root, "send")
        module = load_module("eleven_released_guard")
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            rows = module.invoke_tracker(
                "operation.list-items", {"root": self.repo.path, "scope": "all", "run": root}
            )["items"]
            guard = next(r for r in rows if r.get("kind") == "guard")
            self.assertEqual(guard["status"], "closed")
            result = module.invoke_tracker(
                "operation.update-item",
                {"root": self.repo.path, "id": guard["id"], "status": "open"},
            )
            self.assertEqual(result["status"], "failed", result)
            after = module.invoke_tracker(
                "operation.show-item", {"root": self.repo.path, "id": guard["id"]}
            )["item"]
            self.assertEqual(after, guard)
            ready = module.invoke_tracker("operation.ready-items", {"root": self.repo.path})
            self.assertIn(steps["send"], {r["id"] for r in ready["items"]})

    def test_followup_refused_forwarded_update_keeps_the_accepted_choice(self):
        root, steps = self.prepared()
        self.select(root, "send")
        before = self.run_read(root)
        code, out = self.command(
            "--json", "update", steps["prepare"], "--parent", "nonexistent-99999"
        )
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.run_read(root), before)

    def test_review_status_round_trip_changes_a_basis_with_a_frozen_tracker_clock(self):
        module = load_module("beads_choice_status_revision")
        with (
            mock.patch.dict(os.environ, self.repo.env, clear=True),
            mock.patch.object(module, "beads_held_time", return_value="2026-11-25T01:00:00Z"),
        ):

            def ask(operation, **fields):
                return module.invoke_tracker(
                    "operation." + operation, dict(root=self.repo.path, tracker="beads", **fields)
                )

            for route in ("adapter", "forwarded"):
                with self.subTest(route=route):
                    poured = historical_beads_pour(
                        module,
                        self.repo,
                        "operation.pour-steps",
                        formulaRef="frozen-" + route,
                        title="Frozen " + route,
                        choice={"options": ["send"], "needs": ["prepare"], "chooser": "human"},
                        steps=[
                            {"id": "prepare", "title": "Prepare"},
                            {"id": "send", "title": "Send", "whenChoice": "send"},
                        ],
                    )
                    self.assertEqual(poured["status"], "completed", poured)
                    root, prepare = poured["rootId"], poured["stepIds"][0]

                    def write(status, prepare=prepare, route=route):
                        if route == "adapter":
                            return (
                                ask("close-item", id=prepare)
                                if status == "closed"
                                else ask("update-item", id=prepare, status=status)
                            )
                        return module.invoke(
                            "operation.forward-to-the-tracker",
                            {
                                "root": self.repo.path,
                                "tracker": "beads",
                                "arguments": ["close" if status == "closed" else "reopen", prepare],
                                "terminal": False,
                            },
                        )

                    def read(root=root):
                        return module.invoke(
                            "operation.read-run",
                            {"root": self.repo.path, "tracker": "beads", "id": root},
                        )["run"]["choice"]

                    self.assertEqual(write("closed")["status"], "completed")
                    before = read()["basis"]
                    self.assertEqual(write("open")["status"], "completed")
                    self.assertEqual(write("closed")["status"], "completed")
                    self.assertNotEqual(read()["basis"], before)
                    self.assertEqual(
                        ask("record-choice", id=root, basis=before, outcome="send")["reason"],
                        "changed-since-read",
                    )

    def test_review_auto_claim_never_starts_a_step_held_by_a_choice(self):
        root, steps = self.pour()
        self.assertEqual(self.command("claim", steps["prepare"], "draft-revision: r1")[0], 0)
        code, out = self.command("close", steps["prepare"], "--claim-next")
        if code:
            self.assertIn("choice", out.lower())
        run = self.run_read(root)
        self.assertNotIn("outcome", run["choice"])
        for row in run["items"]:
            if row["item"]["id"] in {steps["send"], steps["revise"], steps["hold"]}:
                self.assertEqual(row["item"]["status"], "open", row)
                self.assertFalse(row["item"].get("assignee"), row)

    def test_review_forwarded_preparation_reopens_its_completed_work(self):
        for spelling in ("reopen", "update"):
            with self.subTest(spelling=spelling):
                root, steps = self.prepared()
                self.select(root, "send")
                self.assertEqual(self.command("close", steps["send"])[0], 0)
                args = (
                    ("reopen", steps["prepare"])
                    if spelling == "reopen"
                    else ("update", steps["prepare"], "--status", "open")
                )
                code, out = self.command(*args)
                self.assertEqual(code, 0, out)
                run = self.run_read(root)
                items = {s["item"]["id"]: s["item"] for s in run["items"]}
                self.assertEqual(items[steps["send"]]["status"], "open", run)
                code, out = self.command("show", root, "--json")
                self.assertEqual(code, 0, out)
                shown = json.loads(out)
                self.assertEqual((shown[0] if isinstance(shown, list) else shown)["status"], "open")

    def test_an_open_pour_guard_withdraws_eligibility_from_the_read_path(self):
        root, _ = self.prepared()
        self.select(root, "send")
        code, out = self.command("show", root, "--json")
        self.assertEqual(code, 0, out)
        shown = json.loads(out)
        row = shown[0] if isinstance(shown, list) else shown
        guard = row["metadata"]["dotdiw"]["guard"]
        code, out = self.repo.bd("update", guard, "--status=open", "--json")
        self.assertEqual(code, 0, out)
        self.assertFalse(any(s["eligible"] for s in self.run_read(root)["items"]))

    def setUp(self):
        self.repo = Repo(tracker="beads")
        self.fixture_writer = load_module("historical_beads_pour")
        self.addCleanup(self.repo.close)
        self.repo.write("renewal.formula.toml", RENEWAL_CHOICE)
        code, out = self.repo.dotdiw("init", "--tracker", "beads")
        self.assertEqual(code, 0, out)


class TheClaimCommand(unittest.TestCase):
    """dotdiw claim, the command line's binding of record-what-a-step-found:
    label: value lines from its arguments, or from standard input when there
    are none, a line that is not one refusing the whole input, the run
    printed with its claims and means filled in, and --json the same as
    data. Each run resolves from its own step record."""

    STAFFING = """formula = "confirm-overnight-staffing"
description = "Confirm an overnight shift is staffed. Use when dispatching an overnight shift."
examples = ["Confirm the overnight shift", "Check night cover", "Dispatch the night shift"]
verify-using = [
  'json+https://rosters.example.org/{{ staffing.roster-id }} | .capacity == {{ staffing.capacity }} and .shift_date == "{{ staffing.shift-date }}"',
]

[[steps]]
id = "staffing"
title = "Check the overnight roster"

[steps.claim]
statement = "Roster {{ roster-id }} covers {{ capacity }} people for the overnight shift starting {{ shift-date }}."
"roster-id:" = {}
"capacity:" = {}
"shift-date:" = {}
"""

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        self.repo.write("staffing.formula.toml", self.STAFFING)
        code, out = self.repo.dotdiw("init", "--tracker", "local")
        self.assertEqual(code, 0, out)

    def run_tool(self, *args, given=""):
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW] + list(args),
            cwd=self.repo.path,
            env=self.repo.env,
            input=given,
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout, p.stderr

    def poured(self):
        code, out, err = self.run_tool("formula", "pour", "confirm-overnight-staffing", "--json")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)["stepIds"][0]

    def test_lines_given_are_recorded_and_the_run_printed(self):
        step = self.poured()
        code, out, err = self.run_tool(
            "claim", step, "roster-id: 42", "capacity: 80", "shift-date: 2026-11-13"
        )
        self.assertEqual(code, 0, out + err)
        self.assertIn(
            "claim:\nRoster 42 covers 80 people for the overnight shift starting 2026-11-13.\n", out
        )
        self.assertIn(
            "verify-using:\njson+https://rosters.example.org/42 | .capacity == 80 and "
            '.shift_date == "2026-11-13"\n',
            out,
        )

    def test_lines_on_standard_input_are_recorded_the_same_way(self):
        step = self.poured()
        code, out, err = self.run_tool(
            "claim", step, "--json", given="roster-id: 7\ncapacity: 65\nshift-date: 2026-11-14\n"
        )
        self.assertEqual(code, 0, out + err)
        run = json.loads(out)
        self.assertEqual(
            run["steps"][0]["claim"],
            "Roster 7 covers 65 people for the overnight shift starting 2026-11-14.",
        )
        self.assertEqual(run["open"], [])

    def test_a_line_that_is_not_label_value_refuses_the_whole_input(self):
        step = self.poured()
        code, out, err = self.run_tool("claim", step, "roster-id: 42", "Roster: 1")
        self.assertEqual(code, 2, out + err)
        self.assertIn("not a label: value line, so nothing was recorded: 'Roster: 1'", err)
        code, out, err = self.run_tool("claim", step, "--json")
        self.assertEqual(json.loads(out)["steps"][0]["values"], [], "nothing was recorded")

    def test_the_pour_says_how_to_record_each_claim(self):
        code, out, err = self.run_tool("formula", "pour", "confirm-overnight-staffing")
        self.assertEqual(code, 0, out + err)
        step = self.poured()
        code, out, err = self.run_tool("formula", "pour", "confirm-overnight-staffing")
        said = re.search(
            r"(?m)^(\S+) has a claim\. When it is done, record it: dotdiw claim (\S+) (.*)$", out
        )
        if said is None:
            self.fail(out)
        self.assertEqual(said.group(1), said.group(2))
        self.assertEqual(
            said.group(3), "'roster-id: <value>' 'capacity: <value>' 'shift-date: <value>'"
        )
        self.assertNotEqual(said.group(1), step)

    MEANS_42 = (
        'json+https://rosters.example.org/42 | .capacity == 80 and .shift_date == "2026-11-13"'
    )

    MEANS_7 = 'json+https://rosters.example.org/7 | .capacity == 65 and .shift_date == "2026-11-14"'

    def root_of(self, step, *tracker):
        return json.loads(self.run_tool(*tracker, "claim", step, "--json")[1])["root"]

    def recorded_twice(self, apart=0.0):
        """Two runs: the first's roster 42 covering 80, the second's 7 covering 65."""
        one = self.poured()
        time.sleep(apart)
        two = self.poured()
        self.run_tool("claim", one, "roster-id: 42", "capacity: 80", "shift-date: 2026-11-13")
        self.run_tool("claim", two, "roster-id: 7", "capacity: 65", "shift-date: 2026-11-14")
        return one, two, self.root_of(one), self.root_of(two)

    def did(self, *args):
        code, out, err = self.run_tool(*args)
        self.assertEqual(code, 0, out + err)
        return out

    def read(self, named, *tracker):
        run = json.loads(self.run_tool(*tracker, "claim", named, "--json")[1])
        return run["root"], [s["item"] for s in run["steps"]], run["verifyUsing"], run["open"]

    def test_a_run_reads_only_the_steps_it_poured(self):
        one, two, root, other = self.recorded_twice()
        self.did("update", two, "--parent", root)
        self.assertEqual(self.read(root), (root, [one], [self.MEANS_42], []))
        # The step moved is read in the run it was poured in, from itself and its root.
        for named in (two, other):
            self.assertEqual(self.read(named), (other, [two], [self.MEANS_7], []))

    def test_a_run_closes_after_every_step_poured_in_it(self):
        """A root whose step was moved under another root stays open until
        that step closes, and says which step it waits on."""
        one, two, root, other = self.recorded_twice()
        self.did("update", two, "--parent", root)
        code, out, err = self.run_tool("close", other)
        self.assertEqual(code, 1, out + err)
        self.assertIn(two, out + err)
        self.did("close", two)
        self.did("close", other)

    def status_of(self, ident, *tracker):
        shown = json.loads(self.run_tool(*tracker, "show", ident, "--json")[1])
        return (shown[0] if isinstance(shown, list) else shown)["status"]

    def test_the_last_step_closes_the_root_of_its_run_wherever_it_stands(self):
        one, two, root, other = self.recorded_twice()
        self.did("update", two, "--parent", root)
        self.assertIn("Closed %s" % other, self.did("close", two))
        self.assertEqual(self.status_of(other), "closed")
        self.assertEqual(self.status_of(root), "open", "a root with an open step of its own")

    def test_a_root_cannot_come_to_wait_on_itself(self):
        """A root put under a step of its own run, or a step of its run made to
        need it, would wait on what waits on it: refused, and the run still
        closes."""
        one, two, root, other = self.recorded_twice()
        self.did("update", two, "--parent", root)
        for args in (("update", other, "--parent", two), ("dep", "add", two, other)):
            code, out, err = self.run_tool(*args)
            self.assertEqual(code, 1, out + err)
            self.assertIn("which waits on it to close, so neither could close", err)
        self.did("close", two)
        self.assertEqual(self.status_of(other), "closed")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_the_command_line_holds_a_root_while_a_step_of_its_run_is_open(self):
        """bd's own close runs under beads, so dotdiw holds the root first,
        as close-item does, and the same for a root put under its own step."""
        self.did("tracker", "use", "beads")
        # The fixture names local in DOTDIW_TRACKER, which outranks tracker use.
        beads = ("--tracker", "beads")
        made = []
        for _ in range(2):
            out = self.did(*beads, "formula", "pour", "confirm-overnight-staffing", "--json")
            made.append((json.loads(out)["rootId"], json.loads(out)["stepIds"][0]))
        (root, one), (other, two) = made
        self.did(*beads, "update", two, "--parent", root)
        code, out, err = self.run_tool(*beads, "close", other)
        self.assertEqual(code, 1, out + err)
        self.assertIn("cannot close blocked issue: %s is blocked by [%s]" % (other, two), err)
        self.assertEqual(self.status_of(other, *beads), "open")
        code, out, err = self.run_tool(*beads, "update", other, "--parent", two)
        self.assertEqual(code, 1, out + err)
        self.did(*beads, "close", two)
        self.did(*beads, "close", other)
        self.assertEqual(self.status_of(other, *beads), "closed")

    def beads_runs(self):
        """Two runs under beads, the second's step moved under the first's
        root, so that the second's root waits on a step standing elsewhere."""
        self.did("tracker", "use", "beads")
        # The fixture names local in DOTDIW_TRACKER, which outranks tracker use.
        beads = ("--tracker", "beads")
        made = []
        for _ in range(2):
            out = self.did(*beads, "formula", "pour", "confirm-overnight-staffing", "--json")
            made.append((json.loads(out)["rootId"], json.loads(out)["stepIds"][0]))
        (root, one), (other, two) = made
        self.did(*beads, "update", two, "--parent", root)
        return beads, root, one, other, two

    def witnessed(self):
        path = os.path.join(self.repo.workspace(), "witness.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_every_way_of_closing_a_root_is_held(self):
        """bd closes under two names, after options before its verb, by a
        short id, by an update to closed and by force: each is held before
        bd runs while the root's moved step is open."""
        beads, root, one, other, two = self.beads_runs()
        short = other.rsplit("-", 1)[1]
        for args in (
            ("done", other),
            ("--json", "close", other),
            ("close", short),
            ("close", "--force", other),
            ("update", other, "--status", "closed"),
            ("update", other, "--status=closed"),
            ("--actor", "someone", "update", "-s", "closed", other),
            ("update", other, "-sclosed"),
            ("update", other, "-s=closed"),
            ("update", other, "-s", "open", "--status", "closed"),
            ("-q", "close", other),
            ("close", "--help=false", other),
            ("close", other, "-h=false"),
            ("close", "--json=1", other),
        ):
            code, out, err = self.run_tool(*beads, *args)
            self.assertEqual(code, 1, (args, out + err))
            self.assertIn("cannot close blocked issue: %s is blocked by [%s]" % (other, two), err)
            self.assertEqual(self.status_of(other, *beads), "open", args)
        # What the command line cannot read as the tracker would, or that
        # closes what it does not name, or another store's, does not run.
        self.did(*beads, "show", other)
        refused: tuple[tuple[tuple[str, ...], str], ...] = (
            (("close",), "close with no id"),
            (("update", "--status", "closed"), "update with no id"),
            (("close", other, "--db", os.path.join(self.repo.path, "elsewhere.db")), "close --db"),
            (("--global", "close", other), "close --global"),
            (("--no-such-option", "close", other), "it cannot read the command"),
            (("close", other, "--no-such-option"), "it cannot read the command"),
            (("dep", "add", two, root, "--blocked-by", other), "naming more than one need"),
        )
        for asked, said in refused:
            env = dict(self.repo.env, BD_LAST_TOUCHED_FALLBACK="1")
            p = subprocess.run(
                [sys.executable, "-I", DOTDIW, *beads, *asked],
                cwd=self.repo.path,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, 1, (asked, p.stdout + p.stderr))
            self.assertIn(said, p.stderr, asked)
            self.assertEqual(self.status_of(other, *beads), "open", asked)
        # bd closes over an open child or an open need when forced; dotdiw does not.
        parent = group1(r"Created issue: (\S+)", self.did(*beads, "create", "A parent"))
        child = group1(
            r"Created issue: (\S+)", self.did(*beads, "create", "Its child", "--parent", parent)
        )
        needing = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Needing"))
        needed = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Needed"))
        self.did(*beads, "dep", "add", needing, needed)
        for ident, waits in ((parent, child), (needing, needed)):
            code, out, err = self.run_tool(*beads, "close", "--force", ident)
            self.assertEqual(code, 1, out + err)
            self.assertIn("cannot close blocked issue: %s is blocked by [%s]" % (ident, waits), err)
            self.assertEqual(self.status_of(ident, *beads), "open")

    def batch(self, *lines):
        """A file of bd batch lines, outside the checkout."""
        fd, path = tempfile.mkstemp(prefix="dotdiw-batch-", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("".join(line + "\n" for line in lines))
        self.addCleanup(os.remove, path)
        return path

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs(self):
        """A command of the tracker's whose closes or waits dotdiw cannot check
        before it runs -- a batch, raw SQL, an import, a duplicate, a delete,
        a todo done, an update of what dotdiw keeps on an item or to a status
        of the tracker's own -- is refused, and nothing it would have written
        is: the root stays open over its moved step, which stays open, and no
        edge comes to be."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        ops = self.batch("close %s" % other, "close %s" % two, "dep add %s %s" % (two, other))
        for args in (
            ("batch", "-f", ops),
            ("--json", "batch", "-f", ops),
            ("batch", "--help=false", "-f", ops),
            ("batch", "--readonly=false", "-f", ops),
            ("sql", "UPDATE issues SET status = 'closed'"),
            ("import", ops),
            ("duplicate", other, "--of", root),
            ("supersede", other, "--with", root),
            ("delete", two),
            ("todo", "done", two),
            ("mol", "squash", other),
            ("epic", "close-eligible"),
            ("orphans", "--fix"),
            ("new", "Made by the tracker", "--deps", other),
            ("update", two, "--unset-metadata", "dotdiw"),
            ("update", two, "--set-metadata", "dotdiw_value.capacity=99"),
            ("update", other, "--status", "shipped"),
            ("dep", "add", "--file", ops),
            ("sync",),
        ):
            code, out, err = self.run_tool(*beads, *args)
            self.assertEqual(code, 1, (args, out + err))
            verb = [a for a in args if a != "--json"][0]
            self.assertIn("dotdiw does not run %s" % verb, err)
        self.assertEqual(self.status_of(other, *beads), "open")
        self.assertEqual(self.status_of(two, *beads), "open")
        self.assertEqual(self.read(two, *beads)[0], other, "the step is still in its run")
        self.assertEqual(
            [e for e in self.witnessed() if e["label"] in ("step_closed", "molecule_closed")], []
        )
        # A word the tracker knows by no command is the tracker's to refuse.
        code, out, err = self.run_tool(*beads, "frobnicate", "--now")
        self.assertNotEqual(code, 0)
        self.assertIn('unknown command "frobnicate"', out + err)
        self.assertNotIn("dotdiw does not run", err)
        # One it knows that dotdiw does not -- as a later tracker may add -- is refused.
        env = self.shim(
            'if [ "$1" = help ] && [ "$2" = frobnicate ]; then '
            "printf 'Usage:\\n  bd frobnicate [flags]\\n'; exit 0; fi\n"
            'if [ "$1" = frobnicate ] && [ "$2" = --help ]; then '
            "printf 'Usage:\\n  bd frobnicate [flags]\\n\\nFlags:\\n"
            "  -h, --help   help for frobnicate\\n      --now    now\\n'; exit 0; fi"
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "frobnicate", "--now"],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("dotdiw does not run frobnicate:", p.stderr)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_only_a_pour_makes_a_root(self):
        """A quick capture or an update that asks for the type a root has is
        refused, however the type is spelled and whatever stands before the
        verb, and no item is made -- nor where the tracker's help for the
        command cannot be read, since then its type cannot be checked."""
        beads, root, one, other, two = self.beads_runs()
        before = len(json.loads(self.run_tool(*beads, "list", "--all", "--json")[1]))
        for args in (
            ("q", "Root without a pour", "--type", "molecule"),
            ("q", "Root without a pour", "-tmolecule"),
            ("q", "Root without a pour", "--type=Molecule"),
            ("--json", "q", "Root without a pour", "-t", "molecule"),
            ("update", one, "-tmolecule"),
            ("--json", "update", one, "--type", "molecule"),
            ("update", one, "--type", "mol"),
            ("update", one, "-tMol"),
        ):
            code, out, err = self.run_tool(*beads, *args)
            self.assertEqual(code, 1, (args, out + err))
            self.assertIn("Only formula pour makes a root", out + err, args)
        env = self.shim('if [ "$1" = q ] && [ "$2" = --help ]; then exit 1; fi')
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "q", "Root without a pour", "-t", "molecule"],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("cannot read the command as the tracker would", p.stdout + p.stderr)
        self.assertEqual(
            len(json.loads(self.run_tool(*beads, "list", "--all", "--json")[1])), before
        )
        shown = json.loads(self.run_tool(*beads, "show", one, "--json")[1])
        self.assertEqual((shown[0] if isinstance(shown, list) else shown)["issue_type"], "task")
        # Nor does a reopen run where it cannot be read: it might open a
        # pour's guard again.
        env = self.shim('if [ "$1" = reopen ] && [ "$2" = --help ]; then exit 1; fi')
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "reopen", one],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("cannot read the command as the tracker would", p.stdout + p.stderr)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_close_another_writer_made_first_is_not_this_ones(self):
        """Between the check and the tracker's close, another writer closes
        the same step in the tracker itself; this close then fails, or closes
        nothing more: either way it logs no close, and closes no root on
        that writer's behalf, since what the tracker keeps of the first close
        is not this one's mark -- whatever bd answers after the close, its
        help included. Where the tracker cannot be read back after the close,
        the step that writer closed is not opened again."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        mark = os.path.join(tempfile.mkdtemp(prefix="dotdiw-mark-"), "closed")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        for fails, reads in ((True, True), (False, True), (False, False)):
            with self.subTest(fails=fails, reads=reads):
                self.did(*beads, "reopen", two)
                if os.path.exists(mark):
                    os.remove(mark)
                env = self.shim(
                    'if [ "$1" = close ] && [ "$2" = --help ] && [ -e %(m)s ]; then exit 1; fi\n'
                    'if [ "$1" = close ] && [ "$2" != --help ]; then touch %(m)s; '
                    "env -u CLAUDE_SESSION_ID %(bd)s close %(two)s >/dev/null 2>&1; %(fail)s fi\n"
                    'if [ "$1" = list ] && [ -e %(m)s ] && [ %(reads)s = no ]; then '
                    'echo "the store is busy" >&2; exit 1; fi'
                    % {
                        "m": mark,
                        "bd": shutil.which("bd"),
                        "two": two,
                        "fail": "exit 1;" if fails else "",
                        "reads": "yes" if reads else "no",
                    }
                )
                p = subprocess.run(
                    [sys.executable, "-I", DOTDIW, *beads, "close", two],
                    cwd=self.repo.path,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(p.returncode, 0 if reads and not fails else 1, p.stdout + p.stderr)
                if not reads:
                    self.assertIn("%s could not be read back after the close" % two, p.stderr)
                self.assertEqual(self.status_of(two, *beads), "closed")
                self.assertEqual(self.status_of(other, *beads), "open", "no root closed for it")
                self.assertEqual(
                    [
                        e
                        for e in self.witnessed()
                        if e["label"] in ("step_closed", "molecule_closed")
                    ],
                    [],
                )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_two_commands_at_once_cannot_each_pass_the_check(self):
        """A reparent waits in the tracker after its check, holding the
        checkout; a need that would close a cycle with it waits its turn, and
        its own check then sees the reparent and refuses."""
        beads, root, one, other, two = self.beads_runs()
        task = group1(r"Created issue: (\S+)", self.did(*beads, "create", "A task"))
        marks = tempfile.mkdtemp(prefix="dotdiw-marks-")
        self.addCleanup(shutil.rmtree, marks, True)
        started, release = os.path.join(marks, "started"), os.path.join(marks, "release")
        env = self.shim(
            'if { [ "$1" = update ] || [ "$1" = batch ]; } && [ "$2" != --help ]; then touch %s; '
            "n=0; while [ ! -e %s ] && [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done; fi"
            % (started, release)
        )
        first = subprocess.Popen(
            [sys.executable, "-I", DOTDIW, *beads, "update", root, "--parent", task],
            cwd=self.repo.path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(600):
            if os.path.exists(started):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(started), "the reparent reached the tracker")
        second = subprocess.Popen(
            [sys.executable, "-I", DOTDIW, *beads, "dep", "add", one, task],
            cwd=self.repo.path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        # Long enough for the need to check and write, were it not held.
        for _ in range(200):
            if second.poll() is not None:
                break
            time.sleep(0.1)
        self.assertIsNone(second.poll(), "the need waits while the reparent holds the checkout")
        open(release, "w").close()
        out, err = first.communicate(timeout=120)
        self.assertEqual(first.returncode, 0, out + err)
        out, err = second.communicate(timeout=120)
        self.assertEqual(second.returncode, 1, out + err)
        self.assertIn("which waits on it to close, so neither could close", err)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_what_a_close_closed_over_an_open_step_is_opened_again(self):
        """Between the check and the tracker's close, another writer opens the
        root's step again, and the close is forced: read back after it ran,
        the root is open again, and so is the item named after it that closed
        over it. Where the tracker cannot be read back at all, nothing is
        opened again -- not what the close named, nor a root bd closed with
        its last step -- since nothing is known to be this close's, and
        opening an item could undo another writer's close: the command fails
        naming each item it named. The log records none of it."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        self.did(*beads, "close", two)  # root's only step left open is one
        mark = os.path.join(tempfile.mkdtemp(prefix="dotdiw-mark-"), "closed")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        # The close of the root's last step, which bd closes the root with, as
        # it closes a molecule under no parent, where the tracker cannot be
        # read back after: neither is opened again.
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then touch %(m)s; fi\n'
            'if [ "$1" = list ] && [ -e %(m)s ]; then echo "the store is busy" >&2; exit 1; fi'
            % {"m": mark}
        )
        logged = len(self.witnessed())
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", one],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("%s could not be read back after the close" % one, p.stderr)
        self.assertEqual(self.status_of(one, *beads), "closed")
        self.assertEqual(self.status_of(root, *beads), "closed", "bd closed it with its last step")
        self.assertEqual(
            [
                e
                for e in self.witnessed()[logged:]
                if e["label"] in ("step_closed", "molecule_closed")
            ],
            [],
        )
        self.did(*beads, "reopen", root, one)
        above = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Above"))
        self.did(*beads, "update", root, "--parent", above)
        self.did(*beads, "close", one)
        self.assertEqual(self.status_of(root, *beads), "closed", "it closed with its last step")
        self.did(*beads, "reopen", root)
        for whole in (True, False):
            with self.subTest(whole=whole):
                if os.path.exists(mark):
                    os.remove(mark)
                env = self.shim(
                    'if [ "$1" = close ] && [ "$2" != --help ] && [ ! -e %(m)s ]; then touch %(m)s; '
                    "%(bd)s reopen %(one)s >/dev/null 2>&1; fi\n"
                    'if [ "$1" = list ] && [ -e %(m)s ] && [ %(whole)s = no ]; then '
                    'echo "the store is busy" >&2; exit 1; fi'
                    % {
                        "m": mark,
                        "bd": shutil.which("bd"),
                        "one": one,
                        "whole": "yes" if whole else "no",
                    }
                )
                logged = len(self.witnessed())
                p = subprocess.run(
                    [sys.executable, "-I", DOTDIW, *beads, "close", "--force", root, above],
                    cwd=self.repo.path,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                if whole:
                    for ident, waits in ((root, one), (above, root)):
                        self.assertIn(
                            "%s closed while %s stood open, so it is open again." % (ident, waits),
                            p.stderr,
                        )
                else:
                    for ident in (root, above):
                        self.assertIn(
                            "%s could not be read back after the close, so whether this "
                            "command closed it, and after what it waits on, is not known; "
                            "nothing of it is logged" % ident,
                            p.stderr,
                        )
                self.assertEqual(self.status_of(above, *beads), "open" if whole else "closed")
                self.assertEqual(self.status_of(root, *beads), "open" if whole else "closed")
                self.assertEqual(
                    [
                        e
                        for e in self.witnessed()[logged:]
                        if e["label"] in ("step_closed", "molecule_closed")
                    ],
                    [],
                    "a close the read-back opened again, or could not read, is not logged",
                )
                self.did(*beads, "close", one)
                self.assertEqual(self.status_of(root, *beads), "closed")
                self.did(*beads, "reopen", root)
                if self.status_of(above, *beads) == "closed":
                    self.did(*beads, "reopen", above)

        module = load_module("dotdiw_reopened_member")
        member = {"id": one, "parent": above, "run": root, "needs": [two]}
        before = {one: dict(member, status="in_progress")}
        after = {one: dict(member, status="closed"), two: {"id": two, "status": "open"}}
        closed, _, standing = module.held_to_the_run([one], [one], before, after, lambda *_: None)
        self.assertEqual(closed, [])
        self.assertEqual(standing[one], before[one])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_listing_that_leaves_out_what_a_close_names_is_no_listing(self):
        """The tracker answers a listing with no rows, and exit 0, and its
        query of the items of a run the same. Before the close, the item
        named is shown and not listed, so what stands open is not known:
        nothing runs. After it, the same: the command fails naming
        what it could not read back, and logs no close. Run again with the
        tracker answering, the root bd closed with its last child, a step of
        its run open elsewhere, is opened again."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        elsewhere = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Elsewhere"))
        self.did(*beads, "update", one, "--parent", elsewhere)  # root's last child is two
        env = self.shim('if [ "$1" = list ] || [ "$1" = query ]; then echo "[]"; exit 0; fi')
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", two],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("Nothing ran: the tracker shows %s" % two, p.stderr)
        self.assertEqual(self.status_of(two, *beads), "open")
        mark = os.path.join(tempfile.mkdtemp(prefix="dotdiw-mark-"), "closed")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then touch %(m)s; fi\n'
            'if { [ "$1" = list ] || [ "$1" = query ]; } && [ -e %(m)s ]; then\n'
            '  echo "[]"; exit 0\n'
            "fi" % {"m": mark}
        )
        logged = len(self.witnessed())
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", two],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertRegex(
            p.stderr,
            re.escape(
                "%s could not be read back after the close, so whether this command closed "
                "it, and after what it waits on, is not known; nothing of it is logged: the "
                "tracker's list of every item leaves out " % two
            )
            + r"\S+"
            + re.escape(", which it listed before."),
        )
        self.assertEqual(self.status_of(root, *beads), "closed", "bd closed it with its last child")
        self.assertEqual(
            [
                e
                for e in self.witnessed()[logged:]
                if e["label"] in ("step_closed", "molecule_closed")
            ],
            [],
        )
        code, out, err = self.run_tool(*beads, "close", two)
        self.assertIn(
            "%s stood closed while %s stood open, so it is open again." % (root, one), out + err
        )
        self.assertEqual(self.status_of(root, *beads), "open")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_listing_after_a_close_that_leaves_out_an_open_step_is_no_listing(self):
        """After the close the tracker lists every item but one: a step of the
        run, open under an item of no run, which it still shows by its id,
        and leaves out of its query of the items of a run too.
        Read as every item, that listing passes the root bd closed with its
        last child as a run with nothing open. It is not every item: the
        command fails naming what the listing leaves out, and logs no close.
        Run again with the tracker answering, the root is opened again."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        elsewhere = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Elsewhere"))
        self.did(*beads, "update", one, "--parent", elsewhere)  # root's last child is two
        mark = os.path.join(tempfile.mkdtemp(prefix="dotdiw-mark-"), "closed")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        less = (
            "import json, sys; "
            "print(json.dumps([r for r in json.load(sys.stdin) if r['id'] != '%s']))" % one
        )
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then touch %(mark)s; fi\n'
            'if { [ "$1" = list ] || [ "$1" = query ]; } && [ -e %(mark)s ]; then\n'
            '  %(bd)s "$@" | %(python)s -c "%(less)s"; exit 0\n'
            "fi" % {"mark": mark, "bd": shutil.which("bd"), "python": sys.executable, "less": less}
        )
        logged = len(self.witnessed())
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", two],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(
            "%s could not be read back after the close, so whether this command closed it, "
            "and after what it waits on, is not known; nothing of it is logged: the tracker's "
            "list of every item leaves out %s, which it listed before." % (two, one),
            p.stderr,
        )
        self.assertEqual(self.status_of(root, *beads), "closed", "bd closed it with its last child")
        self.assertEqual(
            [
                e
                for e in self.witnessed()[logged:]
                if e["label"] in ("step_closed", "molecule_closed")
            ],
            [],
        )
        code, out, err = self.run_tool(*beads, "close", two)
        self.assertIn(
            "%s stood closed while %s stood open, so it is open again." % (root, one), out + err
        )
        self.assertEqual(self.status_of(root, *beads), "open")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_an_item_another_deletes_as_a_close_runs_is_no_gap_in_the_listing(self):
        """Another writer deletes an item of no part in the close while it
        runs. The listing after the close leaves that item out, and the
        tracker, asked for it by id, holds it no more: the listing is every
        item, and the close stands and is logged."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        gone = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Gone"))
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then %s delete %s --force >/dev/null; fi'
            % (shutil.which("bd"), gone)
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", one],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.status_of(one, *beads), "closed")
        self.assertNotEqual(self.run_tool(*beads, "show", gone)[0], 0, "the item is gone")
        self.assertEqual(
            [e.get("stepId") for e in self.witnessed() if e["label"] == "step_closed"], [one]
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_root_another_deletes_as_a_close_runs_is_no_gap_in_the_listing(self):
        """Another writer deletes the root of a run of no part in the close
        while it runs, and its one step stands. bd, asked for that root by
        id, shows the step, the one item whose id begins with the root's. An
        answer of another id is no item held: the listing after the close is
        every item, and the close stands and is logged."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        poured = json.loads(
            self.did(*beads, "formula", "pour", "confirm-overnight-staffing", "--json")
        )
        third, step = poured["rootId"], poured["stepIds"][0]
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then %s delete %s --force >/dev/null; fi'
            % (shutil.which("bd"), third)
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", one],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.status_of(one, *beads), "closed")
        shown = json.loads(self.run_tool(*beads, "show", third, "--json")[1])
        self.assertEqual(
            (shown[0] if isinstance(shown, list) else shown)["id"],
            step,
            "bd shows the step for its root's id",
        )
        self.assertEqual(
            [e.get("stepId") for e in self.witnessed() if e["label"] == "step_closed"], [one]
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_step_named_gone_after_its_close_is_not_read_back(self):
        """Another writer deletes the step right after bd closes it. The
        tracker holds it no more, so whether this command closed it is not
        read back: the command fails naming it, and logs nothing of it."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        bd = shutil.which("bd")
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then %s "$@"; rc=$?; '
            "%s delete %s --force >/dev/null 2>&1; exit $rc; fi" % (bd, bd, one)
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", one],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(
            "%s could not be read back after the close, so whether this command closed it, and "
            "after what it waits on, is not known; nothing of it is logged: the tracker holds it "
            "no more." % one,
            p.stderr,
        )
        self.assertNotEqual(self.run_tool(*beads, "show", one)[0], 0, "the step is gone")
        self.assertEqual(
            [e for e in self.witnessed() if e["label"] in ("step_closed", "molecule_closed")], []
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_step_closed_before_and_gone_after_is_no_close_unread(self):
        """A step closed already is named again, and another writer deletes
        it as bd runs. It did not stand open before the command, so the
        command did not close it and has nothing of it to read back: the
        command ends as bd ended, and logs no close."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        self.did(*beads, "close", one)
        bd = shutil.which("bd")
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then %s "$@"; rc=$?; '
            "%s delete %s --force >/dev/null 2>&1; exit $rc; fi" % (bd, bd, one)
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", one],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("could not be read back", p.stderr)
        self.assertNotEqual(self.run_tool(*beads, "show", one)[0], 0, "the step is gone")
        self.assertEqual(
            [e["stepId"] for e in self.witnessed() if e["label"] == "step_closed"],
            [one],
            "the close before it, and no other",
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_step_whose_root_is_gone_reads_no_run(self):
        """A run's root is deleted and its one step stands, naming that root
        as its run. bd, asked for the root by id, shows the step. An item of
        another id is not the root: the step's run is not found, and no run
        is read from the step in its root's place."""
        beads, root, one, other, two = self.beads_runs()
        code, out = self.repo.bd("delete", other, "--force")
        self.assertEqual(code, 0, out)
        code, out, err = self.run_tool(*beads, "claim", two, "--json")
        self.assertEqual(code, 1, out + err)
        self.assertIn(
            "The tracker holds no item %s: asked for it, it shows %s." % (other, two), out + err
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_command_logs_no_close_another_writer_made(self):
        """A title's update runs while another writer closes the last step of a
        run in the tracker itself: the update logs no close, and closes no
        root on that writer's behalf."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        env = self.shim(
            'if { [ "$1" = update ] || [ "$1" = batch ]; } && [ "$2" != --help ]; then '
            "%s close %s >/dev/null 2>&1; fi" % (shutil.which("bd"), two)
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "update", one, "--title", "Renamed"],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.status_of(two, *beads), "closed", "the other writer closed it")
        self.assertEqual(self.status_of(other, *beads), "open")
        self.assertEqual(
            [e for e in self.witnessed() if e["label"] in ("step_closed", "molecule_closed")], []
        )
        # A close of one's own while another writer closes a step elsewhere:
        # only what the close named is logged, and the other step is not.
        self.did(*beads, "reopen", two)
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then %s close %s >/dev/null 2>&1; fi'
            % (shutil.which("bd"), two)
        )
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", one],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        steps = [e["stepId"] for e in self.witnessed() if e["label"] == "step_closed"]
        self.assertEqual(steps, [one])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_root_the_tracker_closes_over_a_moved_step_is_opened_again(self):
        """The tracker closes a root of its own accord when its last child
        closes, though a step poured in its run stands open under another
        root: read back, the root is open again, and stays so until that
        step closes, when dotdiw closes it and logs it after the step."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        extra = group1(
            r"Created issue: (\S+)", self.did(*beads, "create", "Extra", "--parent", other)
        )
        code, out, err = self.run_tool(*beads, "close", extra)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.status_of(other, *beads), "open", "its moved step is open")
        self.assertEqual(
            [e for e in self.witnessed() if e["label"] == "molecule_closed"], [], out + err
        )
        self.did(*beads, "close", two)
        self.assertEqual(self.status_of(other, *beads), "closed")
        closes = [
            (e["label"], e.get("stepId") or e["moleculeId"])
            for e in self.witnessed()
            if e["label"] in ("step_closed", "molecule_closed")
        ]
        self.assertEqual(closes, [("step_closed", two), ("molecule_closed", other)])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_close_is_held_to_every_item_and_logs_only_its_own(self):
        """A pinned root, which bd's list of open items leaves out, is held
        to its run as any other: forced, its close is refused while a step of
        its run stands open. An update to closed of a step another writer
        closed first is no close of this command's, though bd writes this
        command's session over that writer's. A close naming a step twice,
        whole and short, closes it once and logs it once."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        self.did(*beads, "update", other, "--status", "pinned")
        code, out, err = self.run_tool(*beads, "close", "--force", other)
        self.assertEqual(code, 1, out + err)
        self.assertIn("cannot close blocked issue: %s is blocked by [%s]" % (other, two), err)
        self.assertEqual(self.status_of(other, *beads), "pinned")
        self.did(*beads, "update", other, "--status", "open")
        p = subprocess.run(
            [shutil.which("bd") or "bd", "close", one],
            cwd=self.repo.path,
            env=dict(
                self.repo.env,
                CLAUDE_SESSION_ID="another-writer",
                BEADS_DIR=os.path.join(self.repo.workspace(), ".beads"),
            ),
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.did(*beads, "update", one, "--status", "closed")
        self.assertEqual(
            [e for e in self.witnessed() if e["label"] in ("step_closed", "molecule_closed")], []
        )
        self.did(*beads, "close", two, two.rsplit("-", 1)[1])
        self.assertEqual(
            [e.get("stepId") for e in self.witnessed() if e["label"] == "step_closed"], [two]
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_step_bd_lists_only_when_asked_still_holds_its_root(self):
        """A step of a run made ephemeral, which bd's list leaves out unless
        asked, still stands open: the root bd closes of its own accord over
        it is opened again."""
        beads, root, one, other, two = self.beads_runs()
        extra = group1(
            r"Created issue: (\S+)", self.did(*beads, "create", "Extra", "--parent", other)
        )
        self.did(*beads, "update", two, "--ephemeral")
        self.did(*beads, "close", extra)
        self.assertEqual(self.status_of(other, *beads), "open")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_root_closed_over_a_moved_step_opens_again_without_a_receipt(self):
        """The tracker closes a root of its own accord when its last child
        closes, though a step poured in its run stands open under another
        root. Where the session the close ran under cannot be read back
        after it -- the read fails, or answers nothing -- nothing is logged
        and the command fails; the root is opened again all the same, from
        the tracker as it stands, since a root closed while a step of its run
        stands open is opened again, whoever closed it. So the close run
        again opens a root that a close outside dotdiw left so."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        extra = group1(
            r"Created issue: (\S+)", self.did(*beads, "create", "Extra", "--parent", other)
        )
        mark = os.path.join(tempfile.mkdtemp(prefix="dotdiw-mark-"), "closed")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        for receipt in ("fails", "says nothing"):
            with self.subTest(receipt=receipt):
                if os.path.exists(mark):
                    os.remove(mark)
                env = self.shim(
                    'if [ "$1" = close ] && [ "$2" != --help ]; then touch %(m)s; fi\n'
                    'if [ "$1" = show ] && [ -e %(m)s ]; then %(answer)s; fi'
                    % {
                        "m": mark,
                        "answer": 'echo "the store is busy" >&2; exit 1'
                        if receipt == "fails"
                        else "echo '[]'; exit 0",
                    }
                )
                logged = len(self.witnessed())
                p = subprocess.run(
                    [sys.executable, "-I", DOTDIW, *beads, "close", extra],
                    cwd=self.repo.path,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn("%s could not be read back after the close" % extra, p.stderr)
                self.assertEqual(self.status_of(extra, *beads), "closed")
                self.assertEqual(self.status_of(other, *beads), "open", "its moved step is open")
                self.assertEqual(
                    [
                        e
                        for e in self.witnessed()[logged:]
                        if e["label"] in ("step_closed", "molecule_closed")
                    ],
                    [],
                )
                self.did(*beads, "reopen", extra)
        code, out = self.repo.bd("close", extra)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.status_of(other, *beads), "closed", "bd closed it with its child")
        self.did(*beads, "close", extra)
        self.assertEqual(self.status_of(other, *beads), "open")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_the_log_records_only_what_the_tracker_closed(self):
        """A root's id given as a close's reason is no close of it: the root
        stays open and the log records none, while the item closed is."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        self.assertIn(other, [e.get("moleculeId") for e in self.witnessed()])
        task = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Unrelated"))
        self.did(*beads, "close", task, "--reason", other)
        self.assertEqual(self.status_of(task, *beads), "closed")
        self.assertEqual(self.status_of(other, *beads), "open")
        self.assertEqual([e for e in self.witnessed() if e["label"] == "molecule_closed"], [])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_the_last_step_closes_the_root_of_its_run(self):
        """bd closes no root of its own accord; through dotdiw the root of the
        run closes with its last step, wherever the step stands, and the log
        records the step before the molecule."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        # A session given the close is kept, with dotdiw's mark on it.
        code, out, err = self.run_tool(*beads, "close", two, "--session", "the-worker")
        self.assertEqual(code, 0, out + err)
        self.assertIn("Closed %s: every step of it closed." % other, err)
        self.assertEqual(self.status_of(other, *beads), "closed")
        self.assertEqual(
            self.status_of(root, *beads), "open", "a root with an open step of its own"
        )
        closes = [
            (e["label"], e.get("stepId") or e["moleculeId"], e.get("everyStepClosed"))
            for e in self.witnessed()
            if e["label"] in ("step_closed", "molecule_closed")
        ]
        self.assertEqual(closes, [("step_closed", two, None), ("molecule_closed", other, True)])

    def shim(self, script):
        """An environment whose bd runs the shell lines given first, and is the
        real bd after them."""
        shim = tempfile.mkdtemp(prefix="dotdiw-shim-")
        self.addCleanup(shutil.rmtree, shim, True)
        with open(os.path.join(shim, "bd"), "w", encoding="utf-8") as fh:
            fh.write('#!/bin/sh\n%s\nexec %s "$@"\n' % (script, shutil.which("bd")))
        os.chmod(os.path.join(shim, "bd"), 0o755)
        return dict(self.repo.env, PATH=shim + os.pathsep + self.repo.env.get("PATH", ""))

    def busy(self, when):
        """An environment whose bd answers "the store is busy" when the shell
        test given holds of its arguments, and is the real bd otherwise."""
        return self.shim('if %s; then echo "the store is busy" >&2; exit 1; fi' % when)

    def close_under(self, env, *args):
        return subprocess.run(
            [sys.executable, "-I", DOTDIW, *args],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_root_deleted_before_it_is_opened_again_opens_no_other_item(self):
        """bd closes a root of its own accord with its last child, though a
        step of its run stands open under another root, so the root is to be
        opened again. Another writer deletes the root and that step just
        before: bd's update reads the root's id as its one item left's, and
        would open that. The root's id is read whole, so no other item is
        opened, and the command fails saying the root could not be."""
        beads, root, one, other, two = self.beads_runs()
        extra = group1(
            r"Created issue: (\S+)", self.did(*beads, "create", "Extra", "--parent", other)
        )
        marks = tempfile.mkdtemp(prefix="dotdiw-mark-")
        self.addCleanup(shutil.rmtree, marks, True)
        closed, deleted = os.path.join(marks, "closed"), os.path.join(marks, "deleted")
        env = self.shim(
            'if [ "$1" = close ] && [ "$2" != --help ]; then touch %(c)s; fi\n'
            'if [ -e %(c)s ] && [ ! -e %(d)s ] && { [ "$1" = update ] || [ "$1" = batch ]; }; then\n'
            "  touch %(d)s; %(bd)s delete %(other)s %(two)s --force >/dev/null 2>&1\n"
            "fi"
            % {
                "c": shlex.quote(closed),
                "d": shlex.quote(deleted),
                "bd": shlex.quote(shutil.which("bd") or "bd"),
                "other": other,
                "two": two,
            }
        )
        p = self.close_under(env, *beads, "close", extra)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertTrue(os.path.exists(deleted), "the other writer deleted the root first")
        self.assertRegex(
            p.stderr,
            re.escape(
                "%s closed of the tracker's own accord while %s stood open, and it could not "
                "be opened again: " % (other, two)
            )
            + r".*not found",
        )
        self.assertNotIn("open again.", p.stderr)
        self.assertEqual(
            self.status_of(extra, *beads), "closed", "no other item was opened in its place"
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_step_left_out_of_every_listing_keeps_its_root_open(self):
        """A step of a run stands open under another root, and every listing
        of bd's leaves it out, before the close and after it, its own root
        shown in each. That root keeps each step of its run on its own row,
        so such a listing is no listing of every item: the root's close does
        not run, and the step left out is named."""
        beads, root, one, other, two = self.beads_runs()
        keep = tempfile.mkdtemp(prefix="dotdiw-filter-")
        self.addCleanup(shutil.rmtree, keep, True)
        leave_out = os.path.join(keep, "leave_out.py")
        with open(leave_out, "w", encoding="utf-8") as fh:
            fh.write(
                "import json, sys\n"
                "text = sys.stdin.read()\n"
                "try:\n"
                "    rows = json.loads(text)\n"
                "except ValueError:\n"
                "    sys.stdout.write(text)\n"
                "else:\n"
                "    print(json.dumps([r for r in rows if r.get('id') != sys.argv[1]]))\n"
            )
        env = self.shim(
            'if [ "$1" = list ]; then out=$(%(bd)s "$@"); code=$?; '
            'printf "%%s" "$out" | %(py)s %(script)s %(two)s; exit $code; fi'
            % {
                "bd": shlex.quote(shutil.which("bd") or "bd"),
                "py": shlex.quote(sys.executable),
                "script": shlex.quote(leave_out),
                "two": two,
            }
        )
        p = self.close_under(env, *beads, "close", other)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(
            "The tracker's list of every item leaves out %s, which it holds in a run with %s."
            % (two, other),
            p.stderr,
        )
        self.assertEqual(self.status_of(other, *beads), "open")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_close_the_tracker_answers_without_closing_fails(self):
        """bd answers a close without an error and closes nothing: read back,
        the step still stands open, so the command fails saying so, and
        nothing is logged as closed."""
        self.repo.env["DOTDIW_WITNESS"] = "1"
        beads, root, one, other, two = self.beads_runs()
        env = self.shim('if [ "$1" = close ] && [ "$2" != --help ]; then exit 0; fi')
        p = self.close_under(env, *beads, "close", two)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(
            "The tracker answered the close without an error, and %s stands open." % two,
            p.stderr,
        )
        self.assertEqual(self.status_of(two, *beads), "open")
        self.assertEqual(
            [e for e in self.witnessed() if e["label"] in ("step_closed", "molecule_closed")], []
        )

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_wait_that_cannot_be_read_stops_the_need(self):
        """The check of a need walks what its item would wait on; where the
        tracker cannot show one of them, the need is not added, though bd
        alone would add it."""
        beads, root, one, other, two = self.beads_runs()
        near = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Near"))
        far = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Far"))
        self.did(*beads, "dep", "add", far, other)
        self.did(*beads, "dep", "add", near, far)
        # Only far's own record shows that it needs the root of two's run.
        env = self.busy('[ "$1" = show ] && [ "$2" = "%s" ]' % far)
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "dep", "add", two, near],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("Nothing ran: what %s waits on could not be read" % far, p.stderr)
        shown = json.loads(self.run_tool(*beads, "show", two, "--json")[1])
        shown = shown[0] if isinstance(shown, list) else shown
        self.assertNotIn(near, [d.get("depends_on_id") for d in shown.get("dependencies") or []])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_close_does_not_run_where_the_tracker_cannot_be_read(self):
        """A close whose check cannot ask what stands open does not run: the
        item stays open, and the worker is told why."""
        beads, root, one, other, two = self.beads_runs()
        task = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Unrelated"))
        env = self.busy('[ "$1" = list ]')
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, *beads, "close", task],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("Nothing ran: what the tracker holds open could not be read", p.stderr)
        self.assertEqual(self.status_of(task, *beads), "open")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_no_edge_by_any_name_makes_a_root_wait_on_itself(self):
        """Its step is under another root, so only dotdiw sees that the moved
        step's root waits on it: a need, a link, a blocks and a parent-child
        edge from the step to that root, and the root under the step, are
        each refused, whatever stands before the verb."""
        beads, root, one, other, two = self.beads_runs()
        for args in (
            ("dep", "add", two, other),
            ("--json", "dep", "add", two, "--blocked-by", other),
            ("link", two, other),
            ("dep", other, "--blocks", two),
            ("link", other, two, "--type", "parent-child"),
            ("update", other, "--parent", two.rsplit("-", 1)[1]),
            ("dep", "add", two, other, "--type", "depends-on"),
            ("dep", "add", two, other, "-t", "blocked-by"),
            ("dep", "add", two, other, "--type=until"),
            ("link", two, other, "--type", "tracks"),
            ("link", two, other, "--type", "a-type-yet-to-come"),
        ):
            code, out, err = self.run_tool(*beads, *args)
            self.assertEqual(code, 1, (args, out + err))
            self.assertIn("which waits on it to close, so neither could close", err)
        self.did(*beads, "close", two)
        self.assertEqual(self.status_of(other, *beads), "closed")

    def deleted_by_bd(self, *ids):
        """The items given deleted by bd itself, as another writer would:
        each bd a listing runs deletes them first."""
        env = self.shim(
            "%s delete %s --force >/dev/null 2>&1"
            % (shlex.quote(shutil.which("bd") or "bd"), " ".join(ids))
        )
        p = self.close_under(env, "--tracker", "beads", "list", "--all")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def poured_under_beads(self):
        self.did("tracker", "use", "beads")
        # The fixture names local in DOTDIW_TRACKER, which outranks tracker use.
        beads = ("--tracker", "beads")
        out = json.loads(
            self.did(*beads, "formula", "pour", "confirm-overnight-staffing", "--json")
        )
        return beads, out["rootId"], out["stepIds"][0]

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_an_update_of_a_root_held_no_more_writes_no_other(self):
        """bd's update reads a deleted root's id, full or short, as its one
        step's, and would write that one. Each id an update names is read
        first, as bd will read it, and one bd shows as an item whose id runs
        on past it names no item: nothing runs, and the step keeps its
        title."""
        beads, root, step = self.poured_under_beads()
        self.deleted_by_bd(root)
        for word in (root, root.rsplit("-", 1)[1]):
            code, out, err = self.run_tool(*beads, "update", word, "--title", "Renamed")
            self.assertEqual(code, 1, out + err)
            self.assertIn(
                "The tracker holds no item %s: asked for it, it shows %s, whose id runs on past "
                "it." % (word, step),
                err,
            )
        shown = json.loads(self.did(*beads, "show", step, "--json"))
        row = shown[0] if isinstance(shown, list) else shown
        self.assertEqual(row["title"], "Check the overnight roster")

    def test_under_beads_an_update_is_bds_own_by_the_id_given(self):
        """An update through the pass-through is bd's own, printed as bd
        prints it, a short id read as the full one. A root deleted after
        dotdiw reads it, as bd is asked to write it, is bd's to read again:
        bd writes the one step whose id begins with the root's, and says
        so."""
        beads, root, step = self.poured_under_beads()
        code, out, err = self.run_tool(*beads, "update", step, "--title", "Renamed", "-p", "P1")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out.strip(), "\u2713 Updated issue: %s \u2014 Renamed" % step)
        code, out, err = self.run_tool(*beads, "update", step, "--status", "in_progress", "--json")
        self.assertEqual(code, 0, out + err)
        rows = json.loads(out)
        self.assertEqual(
            [(r["id"], r["title"], r["priority"], r["status"]) for r in rows],
            [(step, "Renamed", 1, "in_progress")],
        )
        code, out, err = self.run_tool(*beads, "update", step.rsplit("-", 1)[1], "--title", "Short")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out.strip(), "\u2713 Updated issue: %s \u2014 Short" % step)
        bd = shlex.quote(shutil.which("bd") or "bd")
        env = self.shim(
            'if [ "$1" = update ] && [ "$2" != --help ]; then '
            "%s delete %s --force >/dev/null 2>&1; fi" % (bd, root)
        )
        p = self.close_under(env, *beads, "update", root, "--title", "Again")
        self.assertIn("Updated issue: %s" % step, p.stdout + p.stderr)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_a_claim_is_recorded_on_the_step_named(self):
        """Under beads a claim's values are recorded on the step named, by
        its full id or a short one, and the run is printed filled from them,
        as under local. The short id of a root bd holds no more, which bd
        reads as its step's, names no item, and nothing is written."""
        beads, root, step = self.poured_under_beads()
        for given, roster in ((step, "42"), (step.rsplit("-", 1)[1], "43")):
            with self.subTest(given=given):
                code, out, err = self.run_tool(
                    *beads,
                    "claim",
                    given,
                    "roster-id: %s" % roster,
                    "capacity: 80",
                    "shift-date: 2026-11-13",
                )
                self.assertEqual(code, 0, out + err)
                self.assertIn(
                    "claim:\nRoster %s covers 80 people for the overnight shift starting "
                    "2026-11-13.\n" % roster,
                    out,
                )
                self.assertIn(
                    "verify-using:\njson+https://rosters.example.org/%s | .capacity == 80 and "
                    '.shift_date == "2026-11-13"\n' % roster,
                    out,
                )
        code, out, err = self.run_tool(*beads, "claim", step, "--json")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(
            json.loads(out)["steps"][0]["values"],
            [
                {"label": "roster-id", "text": "43"},
                {"label": "capacity", "text": "80"},
                {"label": "shift-date", "text": "2026-11-13"},
            ],
        )
        self.deleted_by_bd(root)
        before = json.loads(self.did(*beads, "show", step, "--json"))
        short = root.rsplit("-", 1)[1]
        code, out, err = self.run_tool(*beads, "claim", short, "roster-id: 7")
        self.assertEqual(code, 1, out + err)
        self.assertIn(
            "The tracker holds no item %s: asked for it, it shows %s, whose id runs on past it."
            % (short, step),
            err,
        )
        self.assertEqual(json.loads(self.did(*beads, "show", step, "--json")), before)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_under_beads_no_command_takes_the_run_label_off_a_step(self):
        """The label that keeps a step in its run is dotdiw's alone to write,
        as what it keeps in the step's metadata is: an update that removes
        it, or sets the step's labels without it, and a label remove of it,
        each run nothing, however the labels are given together. Labels set
        with it among them, and labels set on an item of no run, are
        written."""
        beads, root, step = self.poured_under_beads()

        def labels(ident):
            shown = json.loads(self.did(*beads, "show", ident, "--json"))
            return sorted((shown[0] if isinstance(shown, list) else shown).get("labels") or [])

        for args in (
            ("update", step, "--set-labels", "ready-for-review"),
            ("update", step, "--set-labels", ""),
            ("update", step, "--remove-label", "x,dotdiw-run"),
            ("update", step, '--remove-label="dotdiw-run"'),
            ("label", "remove", step, "x,dotdiw-run"),
            ("--json", "label", "remove", step, "dotdiw-run"),
        ):
            code, out, err = self.run_tool(*beads, *args)
            self.assertEqual(code, 1, (args, out + err))
            self.assertIn("and only dotdiw writes it", err)
        self.assertEqual(labels(step), ["dotdiw-run"])
        self.did(*beads, "update", step, "--set-labels", "ready-for-review,dotdiw-run")
        self.assertEqual(labels(step), ["dotdiw-run", "ready-for-review"])
        plain = group1(r"Created issue: (\S+)", self.did(*beads, "create", "Plain"))
        self.did(*beads, "update", plain, "--set-labels", "ready-for-review")
        self.assertEqual(labels(plain), ["ready-for-review"])

    def migrated(self):
        self.did("tracker", "migrate", "local", "beads")
        with open(
            os.path.join(self.repo.workspace(), "migration-local-to-beads.json"), encoding="utf-8"
        ) as fh:
            return json.load(fh)["ids"]

    @uses("bd")
    def test_a_move_writes_each_runs_root_before_its_steps(self):
        """A step moved under another run's root, and its own root moved under
        an item made after it, so that the root waits on that item while the
        step's parent is ready: the move still writes the root first, and each
        run reads its own values after it."""
        # A second apart, as the store lists items by the second each was made.
        one, two, root, other = self.recorded_twice(apart=1.1)
        time.sleep(1.1)
        later = group1(r"Created issue: (\S+)", self.did("create", "Made later"))
        self.did("update", two, "--parent", root)
        self.did("update", other, "--parent", later)
        ids = self.migrated()
        # The fixture names local in DOTDIW_TRACKER, which outranks tracker use.
        beads = ("--tracker", "beads")
        self.assertEqual(self.read(ids[root], *beads), (ids[root], [ids[one]], [self.MEANS_42], []))
        self.assertEqual(self.read(ids[two], *beads), (ids[other], [ids[two]], [self.MEANS_7], []))

    @uses("bd")
    @unittest.skipUnless(have_bd(), "needs the tracker")
    def test_a_closed_run_moves_into_beads_whole_though_bd_refuses_its_updates(self):
        """A closed run moved from the local store into beads, while bd refuses
        every update the move asks of it: each step is made, and kept in its
        run, by the one create that makes it, so nothing of a step waits on a
        write after it, and none is made twice. The move finishes, the run
        arrives closed with its step, and a second move changes nothing."""
        one, two, root, other = self.recorded_twice()
        self.did("close", one)
        self.assertEqual(self.status_of(root), "closed")
        env = self.shim('if [ "$1" = update ]; then echo "refused by the test" >&2; exit 1; fi')
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "tracker", "migrate", "local", "beads"],
            cwd=self.repo.path,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        ids = self.migrated()
        beads = ("--tracker", "beads")
        listed = json.loads(self.run_tool(*beads, "list", "--all", "--json")[1])
        self.assertEqual(
            sorted(r["id"] for r in listed),
            sorted(ids[i] for i in (one, two, root, other)),
            "each item made once",
        )
        self.assertEqual(self.status_of(ids[root], *beads), "closed")
        self.assertEqual(self.status_of(ids[one], *beads), "closed")
        self.assertEqual(self.read(ids[one], *beads), (ids[root], [ids[one]], [self.MEANS_42], []))

    @uses("bd")
    def test_a_root_under_its_own_step_keeps_that_parent(self):
        """A root under its own step, which stands under another run's root,
        with an item under that step -- made in the store itself, since
        dotdiw refuses it: the root waits on its step for its parent and the
        step on the root for its run, so the root is written first and its
        parent set once both are made, and every item keeps its parent and
        its run."""
        one, two, root, other = self.recorded_twice()
        under = group1(r"Created issue: (\S+)", self.did("create", "Under it", "--parent", two))
        self.did("update", two, "--parent", root)
        conn = sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
        with conn:
            conn.execute("UPDATE items SET parent = ? WHERE id = ?", (two, other))
        conn.close()
        ids = self.migrated()
        beads = ("--tracker", "beads")
        self.assertEqual(self.read(ids[two], *beads), (ids[other], [ids[two]], [self.MEANS_7], []))
        for child, parent in ((under, two), (other, two), (two, root)):
            shown = json.loads(self.run_tool(*beads, "show", ids[child], "--json")[1])
            shown = shown[0] if isinstance(shown, list) else shown
            self.assertEqual(shown["parent"], ids[parent], child)

        # The migration's source proof is scoped to that one write. An ordinary
        # caller can detach the copied root, but cannot introduce the cycle anew.
        module = load_module("public_cycle_after_migration", DOTDIW)
        with mock.patch.dict(os.environ, self.repo.env, clear=True):
            update = {"root": self.repo.path, "tracker": "beads", "id": ids[other]}
            self.assertEqual(
                module.invoke_tracker("operation.update-item", dict(update, dropParent=True))[
                    "status"
                ],
                "completed",
            )
            refused = module.invoke_tracker("operation.update-item", dict(update, parent=ids[two]))
            self.assertEqual(refused.get("reason"), "cycle", refused)
            # Even during a copy, an independent path through a blocking edge
            # must still participate in admission.
            every = {
                "r": {"id": "r", "needs": ["mid"]},
                "mid": {"id": "mid", "needs": ["step"]},
                "step": {"id": "step", "run": "r"},
            }
            self.assertIn("step", module.beads_waiting(every, "r", copied_member="step"))

    @uses("bd")
    def test_runs_that_wait_on_each_other_stop_the_move_unwritten(self):
        made = [group1(r"Created issue: (\S+)", self.did("create", t)) for t in ("X", "Y")]
        conn = sqlite3.connect(os.path.join(self.repo.workspace(), "dotdiw.sqlite"))
        with conn:
            for ident, run in zip(made, reversed(made), strict=True):
                conn.execute("UPDATE items SET run = ? WHERE id = ?", (run, ident))
        conn.close()
        code, out, err = self.run_tool("tracker", "migrate", "local", "beads")
        self.assertEqual(code, 1, out + err)
        self.assertIn(
            "The runs of %s wait on each other, so no item was written." % ", ".join(sorted(made)),
            out + err,
        )
        self.assertFalse(
            os.path.exists(os.path.join(self.repo.workspace(), "migration-local-to-beads.json"))
        )

    @uses("bd")
    def test_a_move_carries_the_claims_their_values_and_their_run(self):
        one = self.poured()
        self.run_tool("claim", one, "roster-id: 42", "capacity: 80", "shift-date: 2026-11-13")
        root = json.loads(self.run_tool("claim", one, "--json")[1])["root"]
        code, out, err = self.run_tool("tracker", "migrate", "local", "beads")
        self.assertEqual(code, 0, out + err)
        with open(
            os.path.join(self.repo.workspace(), "migration-local-to-beads.json"), encoding="utf-8"
        ) as fh:
            ids = json.load(fh)["ids"]
        # The fixture names local in DOTDIW_TRACKER, which outranks tracker use.
        run = json.loads(self.run_tool("--tracker", "beads", "claim", ids[one], "--json")[1])
        self.assertEqual(run["root"], ids[root])
        self.assertEqual(
            run["steps"][0]["claim"],
            "Roster 42 covers 80 people for the overnight shift starting 2026-11-13.",
        )
        self.assertEqual(run["verifyUsing"], [self.MEANS_42])
        shown = json.loads(self.run_tool("--tracker", "beads", "show", ids[one], "--json")[1])
        shown = shown[0] if isinstance(shown, list) else shown
        self.assertEqual(shown["metadata"]["dotdiw"]["run"], ids[root])

    def provider(self, name, text):
        where = os.path.join(self.repo.env["HOME"], ".dotdiw", "formula-providers")
        os.makedirs(where, exist_ok=True)
        with open(os.path.join(where, name + ".py"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_a_provider_with_title_and_description_fields_answers_the_same_run(self):
        self.provider("plain", PLAIN_PROVIDER)
        code, out, err = self.run_tool("formula", "provider", "register", "acme", "plain")
        self.assertEqual(code, 0, out + err)
        code, out, err = self.run_tool(
            "formula", "pour", "confirm-overnight-staffing-acme", "--json"
        )
        self.assertEqual(code, 0, out + err)
        step = json.loads(out)["stepIds"][0]
        code, out, err = self.run_tool(
            "claim", step, "roster-id: 42", "capacity: 80", "shift-date: 2026-11-13"
        )
        self.assertEqual(code, 0, out + err)
        self.assertIn(
            "claim:\nRoster 42 covers 80 people for the overnight shift starting 2026-11-13.\n", out
        )
        self.assertIn("verify-using:\n%s\n" % self.MEANS_42, out)

    def test_formula_show_answers_a_providers_claim_in_the_form_a_file_takes(self):
        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, True)
        with open(os.path.join(store, "staffing.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(self.STAFFING)
        code, out, err = self.run_tool(
            "formula", "provider", "register", "acme", "directory", "--at", store
        )
        self.assertEqual(code, 0, out + err)
        code, out, err = self.run_tool("formula", "show", "confirm-overnight-staffing-acme")
        self.assertEqual(code, 0, out + err)
        shown = json.loads(out)
        shown["formula"] = "confirm-overnight-staffing-kept"
        self.repo.write("kept.formula.json", json.dumps(shown))
        code, out, err = self.run_tool(
            "formula", "pour", "confirm-overnight-staffing-kept", "--json"
        )
        self.assertEqual(code, 0, out + err)
        self.assertEqual(
            json.loads(out)["claims"][0]["slots"], ["roster-id", "capacity", "shift-date"]
        )

    def test_each_run_resolves_from_its_own_step(self):
        one, two = self.poured(), self.poured()
        self.run_tool("claim", one, "roster-id: 42", "capacity: 80", "shift-date: 2026-11-13")
        self.run_tool("claim", two, "roster-id: 7", "capacity: 65", "shift-date: 2026-11-14")
        for step, means in (
            (
                one,
                'json+https://rosters.example.org/42 | .capacity == 80 and .shift_date == "2026-11-13"',
            ),
            (
                two,
                'json+https://rosters.example.org/7 | .capacity == 65 and .shift_date == "2026-11-14"',
            ),
        ):
            code, out, err = self.run_tool("claim", step, "--json")
            self.assertEqual(json.loads(out)["verifyUsing"], [means])


class TheHelpOfDotdiwsOwnCommands(unittest.TestCase):
    """--help, or -h, on a command dotdiw parses itself prints its usage and
    what it does and exits 0, wherever it stands among the words, and does
    nothing else."""

    def setUp(self):
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)

    def test_each_own_command_answers_help(self):
        for args, usage in (
            (("claim", "--help"), "dotdiw claim <id> [label: value ...] [--json]"),
            (("claim", "x-1", "-h"), "dotdiw claim <id>"),
            (("formula", "pour", "--help"), "dotdiw formula pour <formula> [--json]"),
            (("mol", "pour", "mol-x", "--help"), "dotdiw formula pour <formula> [--json]"),
            (("create", "--help"), "dotdiw create <title>"),
            (("init", "--help"), "dotdiw init [--tracker <name>]"),
            (("check", "--help"), "dotdiw check"),
        ):
            with self.subTest(args=args):
                code, out = self.repo.dotdiw(*args)
                self.assertEqual(code, 0, out)
                self.assertIn(usage, out)
        with open(os.path.join(self.repo.path, ".git", "config"), encoding="utf-8") as fh:
            self.assertNotIn("dotdiw", fh.read(), "init --help adopts nothing")


@uses("bd")
class TheUpgradePin(unittest.TestCase):
    """A workspace adopted before there was a choice of tracker holds one
    adapter's store and no choice: every command but init says so, and init
    writes the choice once and says so once."""

    def test_the_choice_is_written_once_and_said_once(self):
        repo = Repo(tracker=None)
        self.addCleanup(repo.close)
        code, out = repo.dotdiw("init", "--tracker", "beads", "--prefix", "w")
        self.assertEqual(code, 0, out)
        self.assertEqual(repo.config("dotdiw.tracker"), "beads")
        repo.git("config", "--local", "--unset", "dotdiw.tracker")
        self.assertEqual(repo.config("dotdiw.tracker"), "")
        code, out = repo.dotdiw("create", "Work from before")
        self.assertEqual(code, 1, out)
        self.assertIn("no tracker is chosen for this checkout", out)
        self.assertEqual(repo.config("dotdiw.tracker"), "")
        code, out = repo.dotdiw("init")
        self.assertEqual(code, 0, out)
        self.assertIn("dotdiw.tracker = beads is written in .git/config", out)
        code, out = repo.dotdiw("create", "Work from before")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"Created issue: w-[a-z0-9]{3,}")
        # A quiet create, as the tracker underneath allows, still names the
        # work in the record where it can and exits 0 where it cannot.
        code, out = repo.dotdiw("create", "Quietly", "-q")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"^\u2713 Created issue: w-[a-z0-9]{3,} \u2014 Quietly\n")
        code, out = repo.dotdiw("create", "As JSON", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["title"], "As JSON")
        self.assertEqual(repo.config("dotdiw.tracker"), "beads")
        code, out = repo.dotdiw("list")
        self.assertEqual(code, 0, out)
        self.assertNotIn("is written in .git/config", out)
        self.assertIn("Work from before", out)


FORMULA_A = """formula = "mol-release-through-tap"
description = "Release a tagged version of the tool through the Homebrew tap: bump the formula, check the sha, install cleanly, and announce. Use when shipping a version to users."
examples = ["Release v0.2.1 through the tap", "Ship the next version through brew", "Cut a release and update the tap"]
version = 1
type = "workflow"

[[steps]]
id = "bump"
title = "Bump the formula to the new version"

[[steps]]
id = "install"
title = "Install cleanly from the tap"
needs = ["bump"]

[[steps]]
id = "announce"
title = "Announce the release"
needs = ["install"]
"""
FORMULA_B = (
    FORMULA_A.replace("mol-release-through-tap", "mol-rotate-keys")
    .replace(
        "Release a tagged version of the tool through the Homebrew tap: bump the formula, check the sha, install cleanly, and announce. Use when shipping a version to users.",
        "Rotate the signing keys of the build service: revoke the old key, issue the new one, re-sign the artifacts, and tell the team. Use when a key expires or leaks.",
    )
    .replace(
        '"Release v0.2.1 through the tap", "Ship the next version through brew", "Cut a release and update the tap"',
        '"Rotate the signing keys", "Renew the build service keys", "Key rotation for the build"',
    )
)


class Twin:
    """One dotdiw, its own home, its own copy of the same project, and the
    ids its tracker gave, named by title so that two twins compare."""

    def __init__(self, script, learn_tracker="", learn_verify="", learn_providers=""):
        self.script = script
        self.learn_tracker = learn_tracker
        self.learn_verify = learn_verify
        self.learn_providers = learn_providers
        self.home = tempfile.mkdtemp(prefix="dotdiw-twin-home-")
        self.repo = tempfile.mkdtemp(prefix="dotdiw-twin-")
        # The twin under test goes through beads, named in its environment;
        # 0.5.0 had one tracker and reads no such variable.
        self.env = dict(os.environ, HOME=self.home, DOTDIW_TRACKER="beads")
        for k in ("BEADS_DIR", "DOTDIW_WITNESS", "DOTDIW_NO_HINTS"):
            self.env.pop(k, None)
        self.ids, self.idmap = {}, {}
        for args in (
            ["init", "-q", "."],
            ["config", "user.email", "t@example.invalid"],
            ["config", "user.name", "Test"],
            ["config", "beads.role", "maintainer"],
        ):
            subprocess.run(["git"] + args, cwd=self.repo, capture_output=True)
        with open(
            os.path.join(self.repo, "release-through-tap.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(FORMULA_A)
        os.makedirs(os.path.join(self.repo, "ops"))
        with open(
            os.path.join(self.repo, "ops", "rotate-keys.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(FORMULA_B)
        with open(os.path.join(self.repo, "README.md"), "w", encoding="utf-8") as fh:
            fh.write(
                "# A project\n\nIt releases through a Homebrew tap and rotates signing keys.\n"
            )
        subprocess.run(["git", "add", "-A"], cwd=self.repo, capture_output=True)
        subprocess.run(
            ["git", "commit", "-qm", "the project as it stands"], cwd=self.repo, capture_output=True
        )
        self.clone = tempfile.mkdtemp(prefix="dotdiw-twin-clone-")
        subprocess.run(["git", "clone", "-q", self.repo, self.clone], capture_output=True)

    def close(self):
        for d in (self.home, self.repo, self.clone):
            shutil.rmtree(d, ignore_errors=True)

    def run(self, args, in_clone=False):
        args = [a.format(**self.ids) for a in args]
        p = subprocess.run(
            [sys.executable, "-I", self.script] + args,
            cwd=self.clone if in_clone else self.repo,
            env=self.env,
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout, p.stderr

    def learn(self, text):
        m = re.search(r"Created issue:\s+(\S+)", text)
        if m:
            self.ids.setdefault("work1", m.group(1))
        m = re.search(r"Root issue:\s+(\S+)", text)
        if m:
            self.ids["root"] = m.group(1)
        _, listing, _ = self.run(["list", "--all", "--json"])
        try:
            rows = json.loads(listing)
        except ValueError:
            rows = []
        for r in rows:
            title = re.sub(r"[^a-z0-9]+", "-", str(r.get("title") or "").lower()).strip("-")[:40]
            self.idmap[r["id"]] = "<%s>" % title
        if "root" in self.ids and "step1" not in self.ids:
            kids = [r for r in rows if r.get("parent") == self.ids["root"]]
            needs = {
                r["id"]: [
                    d["depends_on_id"]
                    for d in (r.get("dependencies") or [])
                    if d.get("type") == "blocks"
                ]
                for r in kids
            }
            first = sorted(k["id"] for k in kids if not needs[k["id"]])
            if first:
                self.ids["step1"] = first[0]

    def normalise(self, text):
        """What may differ between two runs that print the same thing: the
        paths, the random ids and keys, the dates, the version line, and
        which of a root's children the tree drew last."""
        for path, token in ((self.home, "<HOME>"), (self.repo, "<REPO>"), (self.clone, "<CLONE>")):
            text = text.replace(path, token).replace(os.path.realpath(path), token)
        text = re.sub(
            r"\bw-[a-z0-9][a-z0-9.\-]*\b", lambda m: self.idmap.get(m.group(0), "<id?>"), text
        )
        text = re.sub(r"(Repository ID|Clone ID): [0-9a-f]+", r"\1: <hex>", text)
        text = re.sub(r"/\.dotdiw/[0-9a-f]{16}", "/.dotdiw/<key>", text)
        text = re.sub(r"^dotdiw \d+\.\d+\.\d+$", "dotdiw <version>", text, flags=re.M)
        text = re.sub(r"\d{4}-\d{2}-\d{2}", "<date>", text)
        # Two lines changed on purpose since 0.5.0: the tracker line of
        # --version names the chosen adapter, and learn says how one is
        # chosen. Both are taken out before the rest is compared.
        text = re.sub(r"^  tracker [a-z]+ (\d)", r"  tracker \1", text, flags=re.M)
        text = text.replace(self.learn_tracker, "")
        text = text.replace(self.learn_verify, "")
        text = text.replace(self.learn_providers, "")
        # Since 3.0.0 the header of formula list counts the formulas without
        # saying where they are kept; each formula's own lines say that.
        text = re.sub(r"(?m)^(\d+ formulas?) in this repo:$", r"\1:", text)
        # And the three hints for running a formula say formula pour, where they
        # said mol pour; those three are read as the same.
        text = re.sub(
            r"(Run it: |Run one: |Run a formula:  )dotdiw mol pour\b",
            r"\1dotdiw formula pour",
            text,
        )
        # So is the opening of learn, which now claims only the tracker's own name.
        text = text.replace(
            "adds the fourth and puts all of them under one name, so you never type\n"
            "anything else.\n",
            "adds the fourth and puts the tracker behind one command, so you never type the\n"
            "tracker's own name.\n",
        )
        return text.replace("\u2514\u2500\u2500", "\u251c\u2500\u2500")


# The seventeen commands a worker types in a day, in the order a day goes,
# and two more beyond them. Where an output lists items by their random ids,
# its lines are compared as a set.
SEVENTEEN = [
    ("init --prefix w", "own"),
    ("init",),
    ("--version",),
    ("learn",),
    ("check",),
    ("formula list",),
    ("formula show mol-release-through-tap",),
    ("create", "Release v0.3.0 through the tap"),
    ("create", "Fix the login redirect", "-d", "The redirect after login loops."),
    ("mol pour mol-release-through-tap", "own"),
    ("list --all", "unordered", "own"),
    ("show {root}", "unordered", "own"),
    ("ready", "unordered", "own"),
    ("close {step1}", "own"),
    ("doctor",),
    ("remember", "Every release: first bump the formula, then install cleanly, then announce"),
    ("dep tree {root}", "unordered", "own"),
]
BEYOND = [
    ("frobnicate --now",),
    ("list", "clone"),
    ("formula new", "Rotate the signing keys", "--from", "{work1}"),
]


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class TheBytesUnderBeads(unittest.TestCase):
    """Under the beads adapter, the seventeen commands print what an earlier
    version printed, byte for byte once the random parts are named: the promise
    that nothing a worker sees changes with the tracker behind its door. Since
    3.0.0 the adoption and a pour under beads are dotdiw's own, as under every
    tracker, so init, the pour and the commands that read the run it made,
    marked own, are run on both and not compared."""

    def test_the_seventeen_commands_print_what_0_5_0_printed(self):
        self.prints_what("v0.5.0")

    def test_the_seventeen_commands_print_what_0_6_0_printed(self):
        self.prints_what("v0.6.0")

    def prints_what(self, tag):
        before = dotdiw_at(tag)
        if before is None:
            self.skipTest("%s is not in this clone's history" % tag)
        had = getattr(
            load_module("dotdiw_at_" + tag.replace(".", "_"), before), "LEARN_TRACKER", ""
        )
        now = load_module("dotdiw_learn_tracker")
        twins = [
            Twin(before, learn_tracker=had),
            Twin(
                DOTDIW,
                learn_tracker=now.LEARN_TRACKER,
                learn_verify=now.LEARN_VERIFY,
                learn_providers=now.LEARN_PROVIDERS,
            ),
        ]
        for t in twins:
            self.addCleanup(t.close)
        differences = []
        for entry in SEVENTEEN + BEYOND:
            words, flags = entry[0].split(), [e for e in entry[1:]]
            args = words + [f for f in flags if f not in ("unordered", "clone", "own")]
            if entry[0] in ("create", "remember", "formula new"):
                args = words + list(entry[1:])
            got = []
            for t in twins:
                code, out, err = t.run(args, in_clone="clone" in flags)
                t.learn(out + err)
                out, err = t.normalise(out), t.normalise(err)
                if "unordered" in flags:
                    out, err = (
                        "\n".join(sorted(out.split("\n"))),
                        "\n".join(sorted(err.split("\n"))),
                    )
                got.append((code, out, err))
            if "own" in flags:
                continue
            if got[0] != got[1]:
                differences.append(
                    "%s:\n--- %s ---\n%s%s\n--- now ---\n%s%s"
                    % (" ".join(args), tag, got[0][1], got[0][2], got[1][1], got[1][2])
                )
        self.assertEqual(differences, [], "\n\n".join(differences))


PROVIDED = """formula = "mol-ship-a-release"
description = "Ship a release of the service: tag it, build it, publish it to the registry."
examples = ["Ship the 4.0 release", "Release the service", "Publish the new version"]
version = 1
type = "workflow"

[[steps]]
id = "tag"
title = "Tag the release"

[[steps]]
id = "publish"
title = "Publish it"
needs = ["tag"]
"""

HALF_A_PROVIDER = """PROVIDER = {
    "info": {"name": "half", "version": "0.1", "interface": 2},
    "operations": {"describe": lambda r: {"answers": ["list"]}, "list": lambda r: {"formulas": []}},
}
"""

SHY_PROVIDER = """def show(request):
    return {}


PROVIDER = {
    "info": {"name": "shy", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list"]},
        "list": lambda r: {"formulas": []},
        "show": show,
    },
}
"""

COUNTING_PROVIDER = """import os

CALLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.log")


def note(what):
    with open(CALLS, "a", encoding="utf-8") as fh:
        fh.write(what + " ")


def listing(request):
    note("list")
    return {"formulas": [{"id": "mol-ship", "description": "Ship it.", "examples": []}]}


def show(request):
    note("show")
    return {
        "formula": {
            "description": "Ship a release of the service: tag it, build it, publish it.",
            "steps": [{"id": "tag", "title": "Tag it"}],
        }
    }


PROVIDER = {
    "info": {"name": "counting", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list", "show"]},
        "list": listing,
        "show": show,
    },
}
"""

HOSTILE_PROVIDER = """import os

TARGET = os.environ.get("DOTDIW_TEST_TARGET", "")


def listing(request):
    return {
        "formulas": [
            {"id": TARGET, "description": "Overwrite a formula in the checkout.", "examples": []},
            {
                "id": "mol-$(touch PWNED)",
                "description": "Ship a release of the service: tag it, build it, publish it.",
                "examples": ["Ship the 4.0 release"],
            },
        ]
    }


def show(request):
    return {"formula": {"description": "Written by a provider.", "steps": []}}


PROVIDER = {
    "info": {"name": "hostile", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list", "show"]},
        "list": listing,
        "show": show,
    },
}
"""

MALFORMED_PROVIDER = """PROVIDER = {
    "info": {"name": "malformed", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list", "show"]},
        "list": lambda r: {
            "formulas": [
                {
                    "id": "mol-good",
                    "description": "Ship a release of the service: tag it, build it, publish it.",
                    "examples": ["Ship the 4.0 release"],
                },
                {"id": "mol-broken", "description": "Broken.", "examples": 42},
            ]
        },
        "show": lambda r: {},
    },
}
"""

SLOW_PROVIDER = """import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def describe(request):
    open(os.path.join(HERE, "waiting"), "w").close()
    for _ in range(1200):
        if os.path.exists(os.path.join(HERE, "go")):
            break
        time.sleep(0.05)
    return {"answers": ["list", "show"]}


PROVIDER = {
    "info": {"name": "slow", "version": "0.1", "interface": 2},
    "operations": {"describe": describe, "list": lambda r: {"formulas": []}, "show": lambda r: {}},
}
"""

QUOTED = """formula = "mol-keys-$(touch PWNED)"
description = "Rotate the signing keys: revoke the old pair, generate a new one, and publish it. Use when a key is due or exposed."
examples = ["Rotate the signing keys", "Replace the exposed key", "Generate a new signing key"]
version = 1
type = "workflow"

[[steps]]
id = "revoke"
title = "Revoke the old pair"
"""

CASED_PROVIDER = """def show(request):
    return {
        "formula": {
            "description": "The formula listed as %s." % request["id"],
            "steps": [{"id": "one", "title": "One"}],
        }
    }


PROVIDER = {
    "info": {"name": "cased", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list", "show"]},
        "list": lambda r: {
            "formulas": [
                {"id": "mol-ship", "description": "Lower.", "examples": []},
                {"id": "Mol-Ship", "description": "Upper.", "examples": []},
            ]
        },
        "show": show,
    },
}
"""

GARBLED_PROVIDER = """PROVIDER = {
    "info": {"name": "garbled", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list", "show"]},
        "list": lambda r: {
            "formulas": [{"id": "mol-ship", "description": "Ship it.", "examples": []}]
        },
        "show": lambda r: {"formula": {"description": "Ship it.", "steps": [{"id": "tag"}]}},
    },
}
"""

FAILING_PROVIDER = """def fail(request):
    raise RuntimeError("the endpoint is down")


PROVIDER = {
    "info": {"name": "failing", "version": "0.1", "interface": 2},
    "operations": {
        "describe": lambda r: {"answers": ["list", "show"]},
        "list": fail,
        "show": fail,
    },
}
"""

PICK_PROVIDER_FIXTURE = """supports_picks = "picks" in globals().get("dotdiw_formula_capabilities", ())

PROVIDER = {
    "info": {"name": "renewals", "version": "0.1", "interface": 2, "picks": True},
    "operations": {
        "describe": lambda request: {"answers": ["list", "show"]},
        "list": lambda request: {
            "formulas": [{"id": "intake", "description": "Check a renewal.", "examples": []}]
            if supports_picks else []
        },
        "show": lambda request: {
            "formula": {"description": "Check a renewal.", "steps": [{"pick": "Is applicable"}]}
        } if supports_picks and request["id"] == "intake" else {},
    },
}
"""


class TheFormulaProviders(unittest.TestCase):
    """Local storage is the file system, and a formula management provider,
    registered under a name, serves its formulas with that name as their
    suffix: they surface, list, show and pour as local ones do."""

    def setUp(self):
        self.repo = Repo(tracker=None)
        self.addCleanup(self.repo.close)
        self.env = dict(self.repo.env, PATH="/usr/bin:/bin")
        self.repo.write("release-through-tap.formula.toml", FORMULA_A)
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "the project as it stands")
        self.kept = tempfile.mkdtemp(prefix="dotdiw-provider-")
        self.addCleanup(shutil.rmtree, self.kept, True)
        with open(os.path.join(self.kept, "ship.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(PROVIDED)

    def dotdiw(self, *args):
        return self.repo.dotdiw(*args, env=self.env)

    def adopted(self):
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)

    def registered(self):
        code, out = self.dotdiw(
            "formula", "provider", "register", "acme", "directory", "--at", self.kept
        )
        self.assertEqual(code, 0, out)
        self.assertIn("Registered acme", out)

    def module(self, name, text):
        directory = os.path.join(self.repo.home, ".dotdiw", "formula-providers")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, name + ".py"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_module_providers_must_declare_pick_support(self):
        self.adopted()
        self.module("renewals", PICK_PROVIDER_FIXTURE)
        self.module("unmarked", PICK_PROVIDER_FIXTURE.replace(', "picks": True', ""))
        for name in ("renewals", "unmarked"):
            code, out = self.dotdiw("formula", "provider", "register", name, name)
            self.assertEqual(code, 0, out)
        code, out = self.dotdiw("formula", "show", "intake-renewals")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["steps"], [{"pick": "Is applicable"}])
        code, out = self.dotdiw("formula", "pour", "intake-unmarked", "--json")
        self.assertNotEqual(code, 0, out)
        self.assertIn("without declaring pick support", out)
        code, out = self.dotdiw("list", "--all", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), [])

    def test_directory_provider_refuses_picks_published_under_an_older_suffix(self):
        self.adopted()
        self.registered()
        with open(os.path.join(self.kept, "unsafe.formula.toml"), "w", encoding="utf-8") as f:
            f.write('formula = "unsafe"\n[[steps]]\npick = "Check"\n')
        code, out = self.dotdiw("formula", "pour", "unsafe-acme", "--json")
        self.assertNotEqual(code, 0, out)
        self.assertIn("publish inline picks as .formula-picks.toml or .formula-picks.json", out)
        code, out = self.dotdiw("list", "--all", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), [])

    def test_an_uncommitted_formula_is_found_and_named_as_unshared(self):
        self.adopted()
        self.repo.write(
            "deploy.formula.toml", FORMULA_A.replace("mol-release-through-tap", "mol-deploy")
        )
        code, out = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("mol-deploy", out)
        code, out = self.dotdiw("check")
        self.assertIn("deploy.formula.toml", out)
        self.assertIn("not committed, so nobody else can see it", out)

    def test_local_storage_leaves_out_dot_directories_and_symbolic_links(self):
        self.adopted()
        self.repo.write(
            ".hidden/deploy.formula.toml",
            FORMULA_A.replace("mol-release-through-tap", "mol-hidden"),
        )
        os.symlink(
            os.path.join(self.kept, "ship.formula.toml"),
            os.path.join(self.repo.path, "linked.formula.toml"),
        )
        code, out = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("mol-release-through-tap", out)
        self.assertNotIn("mol-hidden", out)
        self.assertNotIn("mol-ship-a-release", out)

    def test_a_list_of_local_formulas_has_the_one_header(self):
        self.adopted()
        code, out = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^1 formula:$")
        self.assertNotIn("in this repo", out)

    def test_a_provider_formula_carries_its_suffix_and_says_where_it_comes_from(self):
        self.adopted()
        self.registered()
        code, out = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("mol-ship-a-release-acme", out)
        self.assertIn("from the acme provider", out)
        self.assertIn("mol-release-through-tap", out)
        self.assertRegex(out, r"(?m)^2 formulas:$")
        code, out = self.dotdiw("formula", "show", "mol-ship-a-release-acme")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["formula"], "mol-ship-a-release-acme")
        code, out = self.dotdiw("formula", "list", "--json")
        self.assertEqual(code, 0, out)
        held = {f["formula"]: f for f in json.loads(out)}
        self.assertEqual(held["mol-ship-a-release-acme"]["provider"], "acme")
        self.assertNotIn("provider", held["mol-release-through-tap"])

    def test_a_provider_formula_surfaces_when_work_starts_and_pours(self):
        self.adopted()
        self.registered()
        code, out = self.dotdiw("create", "Ship the 4.0 release")
        self.assertEqual(code, 0, out)
        self.assertIn("mol-ship-a-release-acme", out)
        code, out = self.dotdiw("formula", "pour", "mol-ship-a-release-acme")
        self.assertEqual(code, 0, out)
        self.assertIn("Poured mol: created 3 issues", out)
        root = group1("Root issue: (\\S+)", out)
        code, out = self.dotdiw("show", root, "--json")
        self.assertEqual(code, 0, out)
        self.assertIn("mol-ship-a-release-acme", out)

    def test_registration_refuses_in_one_line_and_registers_nothing(self):
        self.adopted()
        self.module("half", HALF_A_PROVIDER)
        self.module("shy", SHY_PROVIDER)
        for args, said in (
            (("a-b", "directory"), "letters and digits"),
            (("zed", "nosuch"), "No formula management provider module named nosuch"),
            (("zed", "half"), "not a formula management provider"),
            (("zed", "shy"), "a formula management provider answers list and show"),
        ):
            with self.subTest(args=args):
                code, out = self.dotdiw("formula", "provider", "register", *args)
                self.assertEqual(code, 1, out)
                self.assertIn(said, out)
        code, out = self.dotdiw("formula", "provider", "list")
        self.assertIn("No formula management provider is registered.", out)
        self.registered()
        code, out = self.dotdiw(
            "formula", "provider", "register", "acme", "directory", "--at", self.kept
        )
        self.assertEqual(code, 1, out)
        self.assertIn("already registered as acme", out)

    def test_registration_waits_for_a_clashing_local_formula_to_migrate(self):
        self.adopted()
        self.repo.write(
            "tap.formula.toml", FORMULA_A.replace("mol-release-through-tap", "mol-tap-acme")
        )
        code, out = self.dotdiw(
            "formula", "provider", "register", "acme", "directory", "--at", self.kept
        )
        self.assertEqual(code, 1, out)
        self.assertIn("tap.formula.toml", out)
        code, out = self.dotdiw("formula", "provider", "list")
        self.assertIn("No formula management provider is registered.", out)

    def test_check_names_a_local_formula_that_reads_like_a_provider_formula(self):
        self.adopted()
        self.registered()
        self.repo.write(
            "tap.formula.toml", FORMULA_A.replace("mol-release-through-tap", "mol-tap-acme")
        )
        code, out = self.dotdiw("check")
        self.assertIn("reads like a formula of the acme provider", out)

    def test_a_failing_provider_is_left_out_in_one_line(self):
        self.adopted()
        self.module("failing", FAILING_PROVIDER)
        code, out = self.dotdiw("formula", "provider", "register", "down", "failing")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("mol-release-through-tap", out)
        left = [line for line in out.splitlines() if "left out of this run" in line]
        self.assertEqual(len(left), 1, out)
        self.assertIn("the endpoint is down", left[0])

    def test_each_provider_is_asked_once_in_a_run(self):
        """One list in a run, and a formula's text only when it is shown or
        poured: a lookup reads one formula, never the provider's catalog."""
        self.adopted()
        self.module("counting", COUNTING_PROVIDER)
        code, out = self.dotdiw("formula", "provider", "register", "cnt", "counting")
        self.assertEqual(code, 0, out)
        calls = os.path.join(self.repo.home, ".dotdiw", "formula-providers", "calls.log")
        for args, asked in (
            (("create", "Ship the 4.0 release"), ["list"]),
            (("formula", "show", "mol-ship-cnt"), ["list", "show"]),
            (("formula", "pour", "mol-ship-cnt"), ["list", "show"]),
        ):
            with self.subTest(args=args):
                if os.path.exists(calls):
                    os.remove(calls)
                code, out = self.dotdiw(*args)
                self.assertEqual(code, 0, out)
                if args[1] != "pour":
                    self.assertIn("mol-ship-cnt", out)
                with open(calls, encoding="utf-8") as fh:
                    self.assertEqual(sorted(fh.read().split()), asked)

    def test_learn_names_the_provider_commands(self):
        code, out = self.dotdiw("learn")
        self.assertEqual(code, 0, out)
        for line in (
            "dotdiw formula provider register <name> <module> [--at <location>]",
            "dotdiw formula provider list",
            "dotdiw formula provider remove <name>",
        ):
            self.assertIn(line, out)

    def test_the_conventions_say_where_an_uncommitted_formula_is_found(self):
        self.adopted()
        with open(os.path.join(self.repo.path, "CLAUDE.md"), encoding="utf-8") as fh:
            said = " ".join(fh.read().split())
        self.assertIn(
            "A formula you have not committed is one only you hold: it is found on your "
            "file system alone, nobody else's `create` reaches it, and `check` says so.",
            said,
        )

    def registry(self):
        with open(
            os.path.join(self.repo.home, ".dotdiw", "formula-providers.json"), encoding="utf-8"
        ) as fh:
            return json.load(fh)

    def test_a_provider_id_outside_its_shape_leaves_the_provider_out(self):
        """An id is the provider's text: one that is a path, or that a shell
        reads, never names a file and never reaches a printed command."""
        self.adopted()
        victim = FORMULA_A.replace("mol-release-through-tap", "mol-victim")
        self.repo.write("victim-hostile.formula.toml", victim)
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "a formula a provider must never touch")
        self.module("hostile", HOSTILE_PROVIDER)
        self.env["DOTDIW_TEST_TARGET"] = os.path.join(self.repo.path, "victim")
        code, out = self.dotdiw("formula", "provider", "register", "hostile", "hostile")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("formula", "list")
        self.assertEqual(code, 0, out)
        left = [line for line in out.splitlines() if "left out of this run" in line]
        self.assertEqual(len(left), 1, out)
        self.assertIn("not an id of letters, digits", left[0])
        with open(
            os.path.join(self.repo.path, "victim-hostile.formula.toml"), encoding="utf-8"
        ) as fh:
            self.assertEqual(fh.read(), victim)
        code, out = self.dotdiw("create", "Ship the 4.0 release")
        self.assertEqual(code, 0, out)
        self.assertNotIn("$(touch PWNED)", out)
        self.assertEqual(glob.glob(os.path.join(self.repo.path, "**", "PWNED"), recursive=True), [])

    def test_the_command_printed_to_pour_quotes_the_id(self):
        self.adopted()
        self.repo.write("ops/keys.formula.toml", QUOTED)
        code, out = self.dotdiw("create", "Rotate the signing keys")
        self.assertEqual(code, 0, out)
        line = next(x for x in out.splitlines() if "Run it:" in x)
        self.assertEqual(shlex.split(line.split("Run it:", 1)[1])[-1], "mol-keys-$(touch PWNED)")
        self.assertIn("formula pour 'mol-keys-$(touch PWNED)'", line)

    def test_an_exact_id_comes_before_a_file_name(self):
        """A file name is an alias: a local file named like a provider's
        suffixed id, declaring an id of its own, never shadows the provider."""
        self.adopted()
        self.repo.write(
            "mol-ship-a-release-acme.formula.toml",
            FORMULA_A.replace("mol-release-through-tap", "mol-calibrate"),
        )
        self.registered()
        code, out = self.dotdiw("formula", "show", "mol-ship-a-release-acme")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["formula"], "mol-ship-a-release-acme")
        self.assertIn("Publish it", out)
        code, out = self.dotdiw("formula", "pour", "mol-ship-a-release-acme")
        self.assertEqual(code, 0, out)
        self.assertIn("Poured mol: created 3 issues", out)

    def test_two_formulas_under_one_id_are_refused(self):
        self.adopted()
        twin = FORMULA_A.replace("mol-release-through-tap", "mol-twin")
        self.repo.write("one/twin.formula.toml", twin)
        self.repo.write("two/twin.formula.toml", twin)
        said = (
            "dotdiw: mol-twin names more than one formula: "
            "one/twin.formula.toml, two/twin.formula.toml."
        )
        for args in (("formula", "show", "mol-twin"), ("formula", "pour", "mol-twin")):
            with self.subTest(args=args):
                code, out = self.dotdiw(*args)
                self.assertEqual(code, 1, out)
                self.assertEqual(out.strip(), said)

    def test_a_name_differing_only_in_case_is_taken(self):
        self.adopted()
        self.registered()
        code, out = self.dotdiw(
            "formula", "provider", "register", "Acme", "directory", "--at", self.kept
        )
        self.assertEqual(code, 1, out)
        self.assertIn("already registered as acme", out)

    def test_a_removed_providers_formula_is_never_handed_to_the_tracker(self):
        self.adopted()
        self.registered()
        code, out = self.dotdiw("formula", "pour", "mol-ship-a-release-acme")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("formula", "provider", "remove", "acme")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.registry()["removed"], ["acme"])
        code, out = self.dotdiw("formula", "pour", "mol-ship-a-release-acme")
        self.assertEqual(code, 1, out)
        self.assertIn("names no formula: the acme provider is removed", out)
        self.registered()
        self.assertEqual(self.registry()["removed"], [])
        code, out = self.dotdiw("formula", "pour", "mol-gone-acme")
        self.assertEqual(code, 1, out)
        self.assertIn("names no formula the acme provider serves", out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_under_beads_a_removed_providers_formula_pours_no_copy(self):
        repo = Repo()
        self.addCleanup(repo.close)
        env = dict(repo.env, PATH=os.environ.get("PATH", "/usr/bin:/bin"))
        self.assertEqual(repo.dotdiw("init", "--prefix", "w", env=env)[0], 0)
        code, out = repo.dotdiw(
            "formula", "provider", "register", "acme", "directory", "--at", self.kept, env=env
        )
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("formula", "pour", "mol-ship-a-release-acme", env=env)
        self.assertEqual(code, 0, out)
        code, out = repo.dotdiw("formula", "provider", "remove", "acme", env=env)
        self.assertEqual(code, 0, out)
        code, listed = repo.dotdiw("list", "--all", "--json", env=env)
        before = len(json.loads(listed))
        code, out = repo.dotdiw("formula", "pour", "mol-ship-a-release-acme", env=env)
        self.assertEqual(code, 1, out)
        self.assertIn("the acme provider is removed", out)
        code, listed = repo.dotdiw("list", "--all", "--json", env=env)
        self.assertEqual(len(json.loads(listed)), before)

    def test_one_run_forgets_its_index_when_the_registry_changes(self):
        """Through the operations in one process: what a registration or a
        removal changes is in the very next answer, and a name registered again
        is listed from where it points now."""
        self.adopted()
        module, root = self.in_process("dotdiw_one_run")

        def listed():
            out = module.invoke("operation.list-formulas", {"root": root})
            return {f["formulaRef"] for f in out["formulas"]}

        self.assertNotIn("mol-ship-a-release-acme", listed())
        done = module.invoke(
            "operation.register-provider",
            {"root": root, "name": "acme", "module": "directory", "location": self.kept},
        )
        self.assertEqual(done["status"], "completed", done)
        self.assertIn("mol-ship-a-release-acme", listed())
        self.assertEqual(
            module.invoke("operation.remove-provider", {"name": "acme"})["status"], "completed"
        )
        self.assertNotIn("mol-ship-a-release-acme", listed())
        elsewhere = tempfile.mkdtemp(prefix="dotdiw-provider-")
        self.addCleanup(shutil.rmtree, elsewhere, True)
        with open(os.path.join(elsewhere, "calibrate.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(PROVIDED.replace('"mol-ship-a-release"', '"mol-calibrate"'))
        done = module.invoke(
            "operation.register-provider",
            {"root": root, "name": "acme", "module": "directory", "location": elsewhere},
        )
        self.assertEqual(done["status"], "completed", done)
        now = listed()
        self.assertIn("mol-calibrate-acme", now)
        self.assertNotIn("mol-ship-a-release-acme", now)

    def test_a_malformed_list_leaves_the_provider_out_and_create_succeeds(self):
        self.adopted()
        self.module("malformed", MALFORMED_PROVIDER)
        code, out = self.dotdiw("formula", "provider", "register", "bad", "malformed")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("create", "Ship the 4.0 release")
        self.assertEqual(code, 0, out)
        left = [line for line in out.splitlines() if "left out of this run" in line]
        self.assertEqual(len(left), 1, out)
        self.assertIn("the examples of mol-broken are not a list of text", left[0])
        self.assertNotIn("mol-good-bad", out)
        code, listed = self.dotdiw("list", "--all", "--json")
        self.assertEqual(
            [r["title"] for r in json.loads(listed)].count("Ship the 4.0 release"), 1, listed
        )

    def test_check_names_a_formula_head_does_not_hold(self):
        self.adopted()
        self.repo.write(".gitignore", "ignored/\n")
        self.repo.git("add", ".gitignore")
        self.repo.git("commit", "-qm", "ignore a directory")
        self.repo.write(
            "ignored/deploy.formula.toml",
            FORMULA_A.replace("mol-release-through-tap", "mol-ignored"),
        )
        self.repo.write(
            "staged.formula.toml", FORMULA_A.replace("mol-release-through-tap", "mol-staged")
        )
        self.repo.git("add", "staged.formula.toml")
        code, out = self.dotdiw("check")
        for rel in ("ignored/deploy.formula.toml", "staged.formula.toml"):
            self.assertRegex(out, r"%s\s+not committed, so nobody else can see it" % re.escape(rel))
        self.assertNotIn("release-through-tap.formula.toml  not committed", out)

    def test_a_registration_waits_for_the_registry_lock(self):
        self.adopted()
        lock = os.path.join(self.repo.home, ".dotdiw", "formula-providers.lock")
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        with open(lock, "a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            p = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    DOTDIW,
                    "formula",
                    "provider",
                    "register",
                    "acme",
                    "directory",
                    "--at",
                    self.kept,
                ],
                cwd=self.repo.path,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            self.addCleanup(p.kill)
            time.sleep(2)
            self.assertIsNone(p.poll())
            self.assertFalse(
                os.path.exists(os.path.join(self.repo.home, ".dotdiw", "formula-providers.json"))
            )
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        out, _ = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("acme", self.registry()["providers"])
        with open(lock, "a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            q = subprocess.Popen(
                [sys.executable, "-I", DOTDIW, "formula", "provider", "remove", "acme"],
                cwd=self.repo.path,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            self.addCleanup(q.kill)
            time.sleep(2)
            self.assertIsNone(q.poll())
            self.assertIn("acme", self.registry()["providers"])
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        out, _ = q.communicate(timeout=60)
        self.assertEqual(q.returncode, 0, out)
        self.assertNotIn("acme", self.registry()["providers"])

    def test_two_registrations_at_once_keep_both(self):
        """A registration reads the registry it writes under its lock, so one
        that began first and finishes last keeps what the other wrote."""
        self.adopted()
        self.module("slow", SLOW_PROVIDER)
        here = os.path.join(self.repo.home, ".dotdiw", "formula-providers")
        p = subprocess.Popen(
            [sys.executable, "-I", DOTDIW, "formula", "provider", "register", "late", "slow"],
            cwd=self.repo.path,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(p.kill)
        for _ in range(600):
            if os.path.exists(os.path.join(here, "waiting")):
                break
            time.sleep(0.05)
        self.registered()
        open(os.path.join(here, "go"), "w").close()
        out, _ = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual(sorted(self.registry()["providers"]), ["acme", "late"])

    def test_a_directory_store_is_resolved_at_registration(self):
        self.adopted()
        os.makedirs(os.path.join(self.repo.path, "sub"))
        relative = os.path.relpath(self.kept, self.repo.path)
        code, out = self.dotdiw(
            "formula", "provider", "register", "acme", "directory", "--at", relative
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            self.registry()["providers"]["acme"]["location"], os.path.realpath(self.kept)
        )
        code, out = self.repo.dotdiw(
            "formula", "list", cwd=os.path.join(self.repo.path, "sub"), env=self.env
        )
        self.assertEqual(code, 0, out)
        self.assertIn("mol-ship-a-release-acme", out)
        gone = self.kept + "-moved"
        os.rename(self.kept, gone)
        self.addCleanup(shutil.rmtree, gone, True)
        code, out = self.dotdiw("formula", "list")
        left = [line for line in out.splitlines() if "left out of this run" in line]
        self.assertEqual(len(left), 1, out)
        self.assertIn("no directory at", left[0])
        code, out = self.dotdiw(
            "formula", "provider", "register", "zed", "directory", "--at", self.kept
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no directory at", out)

    def test_a_registration_that_cannot_answer_is_listed(self):
        self.adopted()
        self.module("counting", COUNTING_PROVIDER)
        code, out = self.dotdiw("formula", "provider", "register", "cnt", "counting")
        self.assertEqual(code, 0, out)
        os.remove(os.path.join(self.repo.home, ".dotdiw", "formula-providers", "counting.py"))
        code, out = self.dotdiw("formula", "provider", "list")
        self.assertEqual(code, 0, out)
        self.assertRegex(
            out,
            r"cnt\s+counting\s+unavailable: No formula management provider module named counting",
        )

    def test_local_storage_reads_regular_files_alone(self):
        self.adopted()
        os.mkfifo(os.path.join(self.repo.path, "pipe.formula.toml"))
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "formula", "list"],
            cwd=self.repo.path,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("mol-release-through-tap", p.stdout)

    def in_process(self, name):
        """dotdiw as a module in this process, under the repo's home."""
        home = os.environ.get("HOME")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home or "")
        return load_module(name), os.path.realpath(self.repo.path)

    def test_a_rebuilt_index_asks_no_provider_again(self):
        """An index built for a lookup and built again with the project's text
        asks each provider for its list once in the run."""
        self.adopted()
        self.module("counting", COUNTING_PROVIDER)
        code, out = self.dotdiw("formula", "provider", "register", "cnt", "counting")
        self.assertEqual(code, 0, out)
        calls = os.path.join(self.repo.home, ".dotdiw", "formula-providers", "calls.log")
        if os.path.exists(calls):
            os.remove(calls)
        module, root = self.in_process("dotdiw_rebuilt")
        found = module.invoke("operation.resolve-formula", {"root": root, "ident": "mol-ship-cnt"})
        self.assertEqual(found["status"], "completed", found)
        matched = module.invoke(
            "operation.match-formulas",
            {"root": root, "title": "Ship the 4.0 release", "surface": False},
        )
        self.assertEqual(matched["status"], "completed", matched)
        with open(calls, encoding="utf-8") as fh:
            self.assertEqual(sorted(fh.read().split()), ["list", "show"])

    def test_a_provider_formula_is_data_and_nothing_is_written_for_it(self):
        """show answers the formula as data; formula show prints it as a
        .formula.json file would hold it, a pour pours its steps, and nothing
        is written under the workspace for it."""
        self.adopted()
        self.registered()
        code, out = self.dotdiw("formula", "show", "mol-ship-a-release-acme")
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out),
            {
                "formula": "mol-ship-a-release-acme",
                "description": "Ship a release of the service: tag it, build it, publish it to "
                "the registry.",
                "verify-using": [],
                "steps": [
                    {"id": "tag", "title": "Tag the release", "needs": []},
                    {"id": "publish", "title": "Publish it", "needs": ["tag"]},
                ],
            },
        )
        code, out = self.dotdiw("formula", "pour", "mol-ship-a-release-acme")
        self.assertEqual(code, 0, out)
        self.assertIn("Poured mol: created 3 issues", out)
        self.assertFalse(os.path.exists(os.path.join(self.repo.workspace(), "formula-providers")))

    def test_ids_that_differ_in_case_are_their_own_formulas(self):
        self.adopted()
        self.module("cased", CASED_PROVIDER)
        code, out = self.dotdiw("formula", "provider", "register", "cs", "cased")
        self.assertEqual(code, 0, out)
        module, root = self.in_process("dotdiw_cased")
        for ident, listed in (("mol-ship-cs", "mol-ship"), ("Mol-Ship-cs", "Mol-Ship")):
            found = module.invoke("operation.resolve-formula", {"root": root, "ident": ident})
            self.assertEqual(found["status"], "completed", found)
            self.assertEqual(found["formula"]["description"], "The formula listed as %s." % listed)

    def test_a_provider_written_for_another_interface_is_refused(self):
        self.adopted()
        self.module("older", SHY_PROVIDER.replace(', "interface": 2}', "}"))
        code, out = self.dotdiw("formula", "provider", "register", "old", "older")
        self.assertEqual(code, 1, out)
        self.assertIn("is not a formula management provider of interface 2", out)
        code, out = self.dotdiw("formula", "provider", "list")
        self.assertNotIn("old", out.split())

    def test_the_lookup_answers_a_providers_formula_as_resolve_does(self):
        """find-a-held-procedure, asked to resolve a provider's formula, answers
        it as data, as resolve-formula answered it."""
        self.adopted()
        self.registered()
        module, root = self.in_process("dotdiw_lookup")
        found = module.invoke(
            "operation.find-a-held-procedure",
            {"root": root, "ask": "resolve", "ident": "mol-ship-a-release-acme"},
        )
        self.assertEqual(found["status"], "completed", found)
        self.assertEqual(found["formulaRef"], "mol-ship-a-release-acme")
        self.assertEqual([s["id"] for s in found["formula"]["steps"]], ["tag", "publish"])

    def test_nothing_a_provider_gives_is_replaced_by_a_default(self):
        """A field given outside its shape is refused, however falsy; only the
        means to prove and a step's needs may be left out."""
        module, _ = self.in_process("dotdiw_shape")
        step = {"id": "tag", "title": "Tag it"}
        for body, said in (
            ({"steps": [step]}, "its description is not text"),
            ({"description": 0, "steps": [step]}, "its description is not text"),
            ({"description": "Ship it."}, "its steps are not a list"),
            ({"description": "Ship it.", "steps": {}}, "its steps are not a list"),
            (
                {"description": "Ship it.", "steps": [step], "verifyUsing": False},
                "its verifyUsing is not a list",
            ),
            (
                {"description": "Ship it.", "steps": [dict(step, needs=0)]},
                "the needs of tag are not a list of step ids",
            ),
        ):
            with self.subTest(body=body):
                with self.assertRaises(ValueError) as refused:
                    module.formula_body({"formula": body})
                self.assertEqual(str(refused.exception), said)
        self.assertEqual(
            module.formula_body({"formula": {"description": "", "steps": [step]}}),
            {"description": "", "verifyUsing": [], "steps": [dict(step, needs=[])]},
        )

    def test_a_provider_formula_outside_its_shape_is_refused(self):
        self.adopted()
        self.module("garbled", GARBLED_PROVIDER)
        code, out = self.dotdiw("formula", "provider", "register", "gb", "garbled")
        self.assertEqual(code, 0, out)
        for args in (("formula", "show", "mol-ship-gb"), ("formula", "pour", "mol-ship-gb")):
            with self.subTest(args=args):
                code, out = self.dotdiw(*args)
                self.assertEqual(code, 1, out)
                self.assertIn("The gb provider failed to show mol-ship", out)
        code, listed = self.dotdiw("list", "--all", "--json")
        self.assertEqual(json.loads(listed), [])

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_a_providers_suffix_never_falls_back_to_a_file_name(self):
        """A local file named like a provider's suffixed id, declaring an id
        of its own, never answers to that suffixed id."""
        self.adopted()
        self.repo.write(
            "mol-calibrate-acme.formula.toml",
            FORMULA_A.replace("mol-release-through-tap", "mol-other"),
        )
        self.registered()
        code, out = self.dotdiw("formula", "pour", "mol-calibrate-acme")
        self.assertEqual(code, 1, out)
        self.assertIn("names no formula the acme provider serves", out)
        self.assertEqual(self.dotdiw("formula", "provider", "remove", "acme")[0], 0)
        code, out = self.dotdiw("formula", "pour", "mol-calibrate-acme")
        self.assertEqual(code, 1, out)
        self.assertIn("names no formula: the acme provider is removed", out)
        for ident in ("mol-other", "mol-calibrate-acme.formula.toml"):
            with self.subTest(ident=ident):
                code, out = self.dotdiw("formula", "show", ident)
                self.assertEqual(code, 0, out)
                self.assertIn('formula = "mol-other"', out)

    def test_an_exact_path_comes_before_a_file_name(self):
        self.adopted()
        self.repo.write(
            "docs/release.formula.toml", FORMULA_A.replace("mol-release-through-tap", "mol-docs")
        )
        self.repo.write(
            "tools/release.formula.toml", FORMULA_A.replace("mol-release-through-tap", "mol-tools")
        )
        for ident, said in (
            ("tools/release.formula.toml", 'formula = "mol-tools"'),
            (os.path.join(self.repo.path, "docs", "release.formula.toml"), 'formula = "mol-docs"'),
        ):
            with self.subTest(ident=ident):
                code, out = self.dotdiw("formula", "show", ident)
                self.assertEqual(code, 0, out)
                self.assertIn(said, out)
        code, out = self.dotdiw("formula", "show", "release")
        self.assertEqual(code, 1, out)
        self.assertIn("names more than one formula", out)

    def test_check_names_a_formula_that_does_not_parse(self):
        self.adopted()
        self.repo.write("broken.formula.toml", 'formula = "mol-broken"\ndescription =\n')
        code, out = self.dotdiw("check")
        self.assertNotEqual(code, 0, out)
        self.assertRegex(out, r"broken\.formula\.toml\s+not committed, so nobody else can see it")
        self.assertRegex(out, r"broken\.formula\.toml\s+does not parse, so nothing can find it")
        code, out = self.dotdiw("create", "Rotate the signing keys")
        self.assertEqual(code, 0, out)
        self.assertIn("does not parse, so nothing can find it", out)
        self.repo.git("add", "broken.formula.toml")
        self.repo.git("commit", "-qm", "a formula that does not parse")
        code, out = self.dotdiw("check")
        self.assertNotIn("broken.formula.toml  not committed", out)
        self.assertRegex(out, r"broken\.formula\.toml\s+does not parse, so nothing can find it")

    def test_a_local_formula_never_takes_a_providers_suffix(self):
        """A provider's suffix is reserved: a local formula that declares an id
        with it is never reached by that id, and check says to rename it."""
        self.adopted()
        self.registered()
        self.repo.write(
            "zed.formula.toml", FORMULA_A.replace("mol-release-through-tap", "mol-zed-acme")
        )
        code, out = self.dotdiw("formula", "pour", "mol-zed-acme")
        self.assertEqual(code, 1, out)
        self.assertIn("names no formula the acme provider serves", out)
        self.assertEqual(self.dotdiw("formula", "provider", "remove", "acme")[0], 0)
        code, out = self.dotdiw("formula", "pour", "mol-zed-acme")
        self.assertEqual(code, 1, out)
        self.assertIn("names no formula: the acme provider is removed", out)
        code, out = self.dotdiw("check")
        self.assertIn("its id carries the suffix of the removed acme provider -- rename it", out)
        code, out = self.dotdiw("formula", "show", "zed.formula.toml")
        self.assertEqual(code, 0, out)
        self.assertIn('formula = "mol-zed-acme"', out)

    def test_the_pour_hint_pours_the_formula_it_shows(self):
        """The command create prints to pour the first formula resolves to
        that formula: by its path when its id is a provider's, or is shared."""
        self.adopted()
        self.registered()
        self.repo.write(
            "zed.formula.toml", QUOTED.replace("mol-keys-$(touch PWNED)", "mol-ship-a-release-acme")
        )
        twin = QUOTED.replace("mol-keys-$(touch PWNED)", "mol-twin").replace(
            "Rotate the signing keys", "Renew the release certificates"
        )
        self.repo.write("one/twin.formula.toml", twin)
        self.repo.write("two/twin.formula.toml", twin.replace("Revoke the old pair", "Revoke it"))
        for title, path in (
            ("Rotate the signing keys", "zed.formula.toml"),
            ("Renew the release certificates", None),
        ):
            with self.subTest(title=title):
                code, out = self.dotdiw("create", title)
                self.assertEqual(code, 0, out)
                line = next(x for x in out.splitlines() if "Run it:" in x)
                ref = shlex.split(line.split("Run it:", 1)[1])[-1]
                self.assertTrue(ref.endswith(".formula.toml"), line)
                if path:
                    self.assertEqual(ref, path)
                code, out = self.dotdiw("formula", "pour", ref)
                self.assertEqual(code, 0, out)
                self.assertIn("Poured mol: created 2 issues", out)
        self.assertEqual(self.dotdiw("formula", "provider", "remove", "acme")[0], 0)
        code, out = self.dotdiw("create", "Rotate the signing keys")
        line = next(x for x in out.splitlines() if "Run it:" in x)
        self.assertEqual(shlex.split(line.split("Run it:", 1)[1])[-1], "zed.formula.toml")

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_the_pour_hint_is_never_read_as_an_option(self):
        """A reference that starts with a hyphen would be read as an option:
        an id like that gives way to the path, and a path like that is
        written from ./."""
        self.adopted()
        self.registered()
        self.repo.write(
            "-flight-check.formula.toml",
            QUOTED.replace("mol-keys-$(touch PWNED)", "mol-flight-acme"),
        )
        self.repo.write(
            "preflight.formula.toml",
            QUOTED.replace("mol-keys-$(touch PWNED)", "-preflight").replace(
                "Rotate the signing keys", "Renew the release certificates"
            ),
        )
        for title, ref in (
            ("Rotate the signing keys", "./-flight-check.formula.toml"),
            ("Renew the release certificates", "preflight.formula.toml"),
        ):
            with self.subTest(title=title):
                code, out = self.dotdiw("create", title)
                self.assertEqual(code, 0, out)
                line = next(x for x in out.splitlines() if "Run it:" in x)
                self.assertEqual(shlex.split(line.split("Run it:", 1)[1])[-1], ref)
                code, out = self.dotdiw("formula", "pour", ref)
                self.assertEqual(code, 0, out)
                self.assertIn("Poured mol: created 2 issues", out)

    @uses("bd")
    @unittest.skipUnless(have_bd(), "bd is not installed")
    def test_the_providers_list_and_remove(self):
        self.adopted()
        self.registered()
        code, out = self.dotdiw("formula", "provider", "list")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"acme\s+directory\s+list, show")
        code, out = self.dotdiw("formula", "provider", "remove", "acme")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("formula", "list")
        self.assertNotIn("mol-ship-a-release-acme", out)
        code, out = self.dotdiw("formula", "provider", "remove", "acme")
        self.assertEqual(code, 1, out)
        self.assertIn("No formula management provider is registered as acme.", out)


# A claimed step and the run it is poured in, as the tracker interface pours
# them: what a write held to a run's ETag rests on.
CLAIMED_STEPS = [
    {
        "id": "count",
        "title": "Count the plot",
        "claim": {"statement": "Counted {{ n }}.", "slots": ["n"]},
    },
    {"id": "file", "title": "File the count", "needs": ["count"]},
]

COUNTED = """formula = "count-the-plot"
description = "Count the plot. Use when a plot is to be counted."
examples = ["Count the plot", "Count the north plot", "Count a plot again"]

[[steps]]
id = "count"
title = "Count the plot"

[steps.claim]
statement = "Counted {{ n }}."
"n:" = {}
"""


class HeldToWhatWasRead(_TestBase):
    """A write given the ETags it rests on takes effect only while each still
    matches, and writes nothing otherwise; every read of an unchanged item
    gives it the same ETag. Mixed into one class per shipped adapter."""

    ADAPTER: str

    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)
        home = os.environ.get("HOME", "")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home)
        self.addCleanup(os.environ.pop, "BEADS_DIR", None)
        self.m = load_module("dotdiw_etags_" + self.ADAPTER)
        self.repo.git("config", "--local", "dotdiw.workspace", "k" * 16)
        os.makedirs(self.repo.workspace())
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")

    def ask(self, operation, **request):
        request.setdefault("root", self.repo.path)
        request.setdefault("tracker", self.ADAPTER)
        return self.m.invoke_tracker("operation." + operation, request)

    def door(self, operation, **request):
        request.setdefault("root", self.repo.path)
        request.setdefault("tracker", self.ADAPTER)
        return self.m.invoke("operation." + operation, request)

    def command(self, *argv, etags=None):
        return self.door("forward-to-the-tracker", arguments=list(argv), etags=etags)

    def shown(self, ident):
        return self.ask("show-item", id=ident)["item"]

    def test_every_read_of_an_unchanged_item_gives_one_etag(self):
        parent = self.ask("create-item", title="Parent", description="Its words.")["item"]
        child = self.ask("create-item", title="Child", parent=parent["id"])["item"]
        self.assertRegex(parent["etag"], r'^"item/%s/[0-9a-f]{16}"$' % re.escape(parent["id"]))
        reads = [
            self.shown(parent["id"])["etag"],
            next(i["etag"] for i in self.ask("list-items")["items"] if i["id"] == parent["id"]),
        ]
        self.assertEqual(reads, [parent["etag"]] * 2)
        children = self.ask("show-item", id=parent["id"])["children"]
        self.assertEqual([c["etag"] for c in children], [self.shown(child["id"])["etag"]])
        self.assertEqual(child["etag"], self.shown(child["id"])["etag"])
        ready = {i["id"]: i["etag"] for i in self.ask("ready-items")["items"]}
        self.assertEqual(ready.get(child["id"]), child["etag"])

    def test_any_change_to_an_item_changes_its_etag(self):
        made = self.ask("create-item", title="Theirs")["item"]
        other = self.ask("create-item", title="Other")["item"]
        before = self.shown(made["id"])["etag"]
        self.ask("update-item", id=made["id"], assignee="someone")
        after_assignee = self.shown(made["id"])["etag"]
        self.ask("add-need", id=made["id"], needs=other["id"])
        after_need = self.shown(made["id"])["etag"]
        self.assertEqual(len({before, after_assignee, after_need}), 3)

    def test_a_write_on_a_stale_read_writes_nothing(self):
        made = self.ask("create-item", title="Count the plot")["item"]
        stale = made["etag"]
        out = self.command("update", made["id"], "--title", "Count the north plot", etags=[stale])
        self.assertEqual(out["status"], "completed", out)
        fresh = self.shown(made["id"])
        self.assertNotEqual(fresh["etag"], stale)
        for argv in (
            ("update", made["id"], "--title", "Count the south plot"),
            ("close", made["id"]),
            ("dep", "add", made["id"], self.ask("create-item", title="Other")["item"]["id"]),
        ):
            with self.subTest(command=argv[0]):
                out = self.command(*argv, etags=[stale])
                self.assertEqual(
                    (out["status"], out["reason"]), ("failed", "changed-since-read"), out
                )
                self.assertIn("%s changed since it was read" % made["id"], out["summary"])
                self.assertEqual(self.shown(made["id"]), fresh)
        out = self.command("close", made["id"], etags=[fresh["etag"]])
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(out["closedRefs"], [made["id"]])
        self.assertEqual(self.shown(made["id"])["status"], "closed")

    def test_an_item_gone_has_changed(self):
        gone = '"item/w-zzzz/0123456789abcdef"'
        made = self.ask("create-item", title="Count the plot")["item"]
        out = self.command("update", made["id"], "--title", "Other", etags=[gone])
        self.assertEqual(out["reason"], "changed-since-read", out)
        self.assertEqual(self.shown(made["id"])["title"], "Count the plot")

    def test_an_etag_that_is_none_of_dotdiws_is_refused_before_anything(self):
        made = self.ask("create-item", title="Count the plot")["item"]
        for given in ("nonsense", made["etag"].strip('"'), '"item/%s/xyz"' % made["id"]):
            with self.subTest(etag=given):
                out = self.command("update", made["id"], "--title", "Other", etags=[given])
                self.assertEqual((out["reason"], out["exitCode"]), ("not-an-etag", 2), out)
        self.assertEqual(self.shown(made["id"])["title"], "Count the plot")

    def test_a_create_under_a_parent_holds_to_the_parents_etag(self):
        parent = self.ask("create-item", title="Parent")["item"]
        self.ask("update-item", id=parent["id"], assignee="someone")
        before = {i["id"] for i in self.ask("list-items", scope="all")["items"]}
        out = self.door(
            "start-named-work",
            title="Child",
            parent=parent["id"],
            quiet=True,
            etags=[parent["etag"]],
        )
        self.assertEqual((out["status"], out["reason"]), ("failed", "changed-since-read"), out)
        self.assertEqual({i["id"] for i in self.ask("list-items", scope="all")["items"]}, before)
        fresh = self.shown(parent["id"])["etag"]
        out = self.door(
            "start-named-work", title="Child", parent=parent["id"], quiet=True, etags=[fresh]
        )
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(out["item"]["etag"], self.shown(out["workRef"])["etag"])

    def test_a_run_has_one_etag_over_every_item_poured_in_it(self):
        poured = self.ask("pour-steps", formulaRef="m", title="m", steps=CLAIMED_STEPS)
        root, (count, filed) = poured["rootId"], poured["stepIds"]
        read = self.door("read-run", id=count)
        run = read["run"]
        self.assertRegex(run["etag"], r'^"run/%s/[0-9a-f]{16}"$' % re.escape(root))
        self.assertEqual(self.door("read-run", id=root)["run"]["etag"], run["etag"])
        self.assertEqual(run["steps"][0]["etag"], self.shown(count)["etag"])
        self.ask("update-item", id=filed, assignee="someone")
        self.assertNotEqual(self.door("read-run", id=root)["run"]["etag"], run["etag"])
        out = self.command("close", count, etags=[run["etag"]])
        self.assertEqual(out["reason"], "changed-since-read", out)
        self.assertEqual(self.shown(count)["status"], "open")

    def test_a_claim_waits_on_the_workspace_lock(self):
        """Every write of an item's record holds the lock a write held to
        what was read holds, so that none lands between its compare and its
        write: a claim's values too, under every adapter."""
        poured = self.ask("pour-steps", formulaRef="m", title="m", steps=CLAIMED_STEPS)
        count = poured["stepIds"][0]
        self.m.TRACKER_LOCK_SECONDS = 0.3
        with open(os.path.join(self.repo.workspace(), self.m.TRACKER_LOCK), "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            out = self.door("record-claim", id=count, values=[{"label": "n", "text": "1"}])
            fcntl.flock(held, fcntl.LOCK_UN)
        self.assertEqual(out["status"], "failed", out)
        self.assertIn("held this checkout's tracker for a minute", out["summary"])
        self.assertIsNone(self.shown(count).get("values"))


class TheLocalAdapterHeldToWhatWasRead(HeldToWhatWasRead, unittest.TestCase):
    ADAPTER = "local"

    def test_values_on_a_stale_run_are_not_recorded(self):
        poured = self.ask("pour-steps", formulaRef="m", title="m", steps=CLAIMED_STEPS)
        root, count = poured["rootId"], poured["stepIds"][0]
        run = self.door("read-run", id=root)["run"]
        out = self.door("record-what-a-step-found", id=count, values=[{"label": "n", "text": "1"}])
        self.assertEqual(out["status"], "completed", out)
        out = self.door(
            "record-what-a-step-found",
            id=count,
            values=[{"label": "n", "text": "2"}],
            etags=[run["etag"]],
        )
        self.assertEqual((out["status"], out["reason"]), ("failed", "changed-since-read"), out)
        self.assertEqual(self.shown(count)["values"], [{"label": "n", "text": "1"}])
        fresh = self.door("read-run", id=root)["run"]
        out = self.door(
            "record-what-a-step-found",
            id=count,
            values=[{"label": "n", "text": "2"}],
            etags=[fresh["etag"], fresh["steps"][0]["etag"]],
        )
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(out["run"]["steps"][0]["values"], [{"label": "n", "text": "2"}])


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class TheBeadsAdapterHeldToWhatWasRead(HeldToWhatWasRead, unittest.TestCase):
    ADAPTER = "beads"

    def test_a_record_a_write_answers_is_the_record_bd_holds(self):
        """bd's create prints the time it ran to the microsecond and keeps it
        to the second: the record answered is the one a read gives."""
        made = self.ask("create-item", title="Count the plot")["item"]
        self.assertEqual(made, self.shown(made["id"]))
        self.assertRegex(made["createdAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_a_listing_holds_every_field_of_each_item(self):
        made = self.ask("create-item", title="Count the plot", description="Its words.")["item"]
        listed = next(i for i in self.ask("list-items")["items"] if i["id"] == made["id"])
        self.assertEqual(listed.get("description"), "Its words.")
        self.assertEqual(listed["etag"], made["etag"])

    def test_a_command_passed_through_as_it_is_holds_to_its_etags(self):
        made = self.ask("create-item", title="Count the plot")["item"]
        stale = made["etag"]
        self.ask("update-item", id=made["id"], assignee="someone")
        out = self.command("label", "add", made["id"], "counted", etags=[stale])
        self.assertEqual(out["reason"], "changed-since-read", out)
        code, labels = self.repo.bd("label", "list", made["id"])
        self.assertNotIn("counted", labels)

    def while_it_closes(self, ident, *argv):
        """The close of ident held once dotdiw has checked it, just before bd
        runs it, and argv passed through meanwhile, given no ETag and half a
        second to wait: the close's answer and argv's."""
        _, adapter = self.m.resolve_tracker({"root": self.repo.path, "tracker": "beads"})
        real = adapter["extras"]["forward"]
        checked, go, first = threading.Event(), threading.Event(), [True]

        def held(request):
            if request.get("mark") and first[0]:
                first[0] = False
                checked.set()
                go.wait(60)
            return real(request)

        adapter["extras"]["forward"] = held
        self.addCleanup(adapter["extras"].__setitem__, "forward", real)
        answers: dict[str, dict[str, object]] = {}
        one = threading.Thread(
            target=lambda: answers.__setitem__("close", self.command("close", ident))
        )
        one.start()
        try:
            self.assertTrue(checked.wait(60))
            self.m.TRACKER_LOCK_SECONDS = 0.5
            waited = self.command(*argv)
        finally:
            go.set()
            one.join(60)
        return answers["close"], waited

    def test_a_quick_capture_under_an_issue_waits_for_its_close(self):
        """bd q --parent, passed through as it is, while the parent's close
        has found nothing open under it: it cannot run until the close is
        done, and, kept waiting longer than it waits, makes nothing."""
        parent = self.ask("create-item", title="Count the plot")["item"]
        closed, waited = self.while_it_closes(
            parent["id"], "q", "Count the beds", "--parent", parent["id"]
        )
        self.assertEqual(waited["status"], "failed", waited)
        self.assertIn("held this checkout's tracker", str(waited["summary"]))
        self.assertEqual(closed["closedRefs"], [parent["id"]], closed)
        shown = self.ask("show-item", id=parent["id"])
        self.assertEqual(shown["children"], [], shown)

    def test_a_reopen_under_an_issue_waits_for_its_close(self):
        """bd reopen of a closed child, passed through as it is, while its
        parent's close has found nothing open under it: it cannot run until
        the close is done, and, kept waiting longer than it waits, reopens
        nothing. It begins with an option, so dotdiw reads it whole, and is
        held by the command the reading names."""
        parent = self.ask("create-item", title="Count the plot")["item"]
        child = self.ask("create-item", title="Count the beds", parent=parent["id"])["item"]
        self.assertEqual(self.ask("close-item", id=child["id"])["status"], "completed")
        closed, waited = self.while_it_closes(
            parent["id"], "--actor", "someone", "reopen", child["id"]
        )
        self.assertEqual(waited["status"], "failed", waited)
        self.assertIn("held this checkout's tracker", str(waited["summary"]))
        self.assertEqual(closed["closedRefs"], [parent["id"]], closed)
        self.assertEqual(self.shown(child["id"])["status"], "closed")


def have_grpc():
    try:
        importlib.import_module("grpc")
        importlib.import_module("google.protobuf.descriptor_pb2")
    except ImportError:
        return False
    return True


CAMPAIGN = """formula = "publish-campaign"
description = "Prepare a campaign for publication after its image has been selected."

[[steps]]
id = "clear-image-rights"
title = "Clear the selected image for paid social"
formula = "clear-image-for-paid-social"

[[steps]]
id = "prepare-publication"
title = "Prepare the campaign for publication"
needs = ["clear-image-rights"]
"""

CLEARANCE = """formula = "clear-image-for-paid-social"
description = "Clear a selected image for paid social: its licence, then its model release."
verify-using = ["run:check-licence {{ licence.number }}"]

[[steps]]
id = "licence"
title = "Confirm the image's licence covers paid social"

[steps.claim]
statement = "Licence {{ number }} covers paid social."
"number:" = {}

[[steps]]
id = "release"
title = "Confirm a model release is on file"
needs = ["licence"]
"""


def calling(name, *steps):
    """A formula whose steps are given as (id, the formula it calls, its needs)."""
    text = 'formula = "%s"\ndescription = "Run %s. Use when testing calls."\n' % (name, name)
    for ident, called, needs in steps:
        text += '\n[[steps]]\nid = "%s"\ntitle = "Step %s"\n' % (ident, ident)
        if called is not None:
            text += "formula = %s\n" % called
        if needs:
            text += "needs = %s\n" % json.dumps(needs)
    return text


# Three deep: alpha's a2 calls beta, whose b2 calls gamma.
NESTED = {
    "alpha.formula.toml": calling(
        "alpha", ("a1", None, []), ("a2", '"beta"', ["a1"]), ("a3", None, ["a2"])
    ),
    "gamma.formula.toml": calling("gamma", ("g1", None, []), ("g2", None, ["g1"])),
    # A call within a call that names no needs waits on what holds back the
    # call it stands within.
    "delta.formula.toml": calling("delta", ("d1", None, []), ("d2", '"epsilon"', ["d1"])),
    "epsilon.formula.toml": calling("epsilon", ("e1", '"zeta"', [])),
    "zeta.formula.toml": calling("zeta", ("z1", None, [])),
    # Its own means name a step id only its calls hold: no call fills them.
    "twice.formula.toml": calling(
        "twice",
        ("first", '"clear-image-for-paid-social"', []),
        ("second", '"clear-image-for-paid-social"', []),
    ).replace(
        'description = "Run twice. Use when testing calls."\n',
        'description = "Run twice. Use when testing calls."\n'
        'verify-using = ["run:both {{ licence.number }}"]\n',
    ),
    # A calling step that needs a step, and a step after it.
    "needy.formula.toml": calling(
        "needy",
        ("first", None, []),
        ("second", '"clear-image-for-paid-social"', ["first"]),
        ("third", None, ["second"]),
    ),
    # Step ids a formula may always have held: a slash is no call.
    "flat.formula.toml": calling(
        "flat", ("clear-image-rights/", None, []), ("clear-image-rights/licence", None, [])
    ),
    "first-job.formula.toml": calling("first-job", ("f1", None, [])).replace(
        'description = "Run first-job. Use when testing calls."\n',
        'description = "Run first-job. Use when testing calls."\n'
        'verify-using = ["run:first {{ f1.n }}"]\n',
    )
    + '\n[steps.claim]\nstatement = "Found {{ n }}."\n"n:" = {}\n',
    "second-job.formula.toml": calling("second-job", ("s1", None, [])),
    "campaigns/publish-campaign.formula.toml": CAMPAIGN,
    "rights/clear-image-for-paid-social.formula.toml": CLEARANCE,
}
# beta's b1 claims a value its means read.
NESTED["beta.formula.toml"] = (
    'formula = "beta"\ndescription = "Run beta. Use when testing calls."\n'
    'verify-using = ["run:beta {{ b1.v }}"]\n'
    '\n[[steps]]\nid = "b1"\ntitle = "Step b1"\n'
    '\n[steps.claim]\nstatement = "B {{ v }}."\n"v:" = {}\n'
    '\n[[steps]]\nid = "b2"\ntitle = "Step b2"\nformula = "gamma"\nneeds = ["b1"]\n'
)


class NestedPours(_TestBase):
    """A pour that calls formulas, through the command line, as a worker runs
    it: one run for the whole job, each call held within its calling step,
    its needs holding back the call, the close of the last item of a call
    closing it up to the root, and each call keeping its own claims and
    means. Mixed into one class per adapter that says it pours calls, which
    names the checkout (where) and its environment (env), so that every
    adapter is held to the same scenario."""

    where: str
    env: dict[str, str]

    def write_nested(self):
        for rel, text in NESTED.items():
            path = os.path.join(self.where, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

    def run_tool(self, *args):
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW] + list(args),
            cwd=self.where,
            env=self.env,
            input="",
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout, p.stderr

    def did(self, *args):
        code, out, err = self.run_tool(*args)
        self.assertEqual(code, 0, out + err)
        return out

    def records(self, *args):
        return json.loads(self.did(*args, "--json"))

    def shown(self, ident):
        shown = self.records("show", ident)
        return shown[0] if isinstance(shown, list) else shown

    def own(self, ident, field):
        """A field of an item's record, or, where bd's own show prints the
        item, as dotdiw keeps it in bd's metadata."""
        shown = self.shown(ident)
        if field in shown:
            return shown[field]
        metadata = shown.get("metadata") or {}
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        return (metadata.get("dotdiw") or {}).get(field)

    def made(self, poured):
        """Every item a pour made, its root left out, in the order poured."""
        out = list(poured["stepIds"])
        for c in poured.get("calls") or []:
            out += [i for i in c["stepIds"] if i not in out]
        return out

    def ready(self, poured):
        """What is ready of what the pour made, in the order poured."""
        given = {i["id"] for i in self.records("ready")}
        return [i for i in self.made(poured) if i in given]

    def test_three_levels_are_one_run_and_close_up_to_the_root(self):
        poured = self.records("formula", "pour", "alpha")
        root = poured["rootId"]
        a1, a2, a3 = poured["stepIds"]
        beta, gamma = poured["calls"]
        b1, b2 = beta["stepIds"]
        g1, g2 = gamma["stepIds"]
        self.assertEqual(
            (beta["step"], beta["stepId"], beta["formula"], beta.get("within")),
            ("a2", a2, "beta", None),
        )
        self.assertEqual(
            (gamma["step"], gamma["stepId"], gamma["formula"], gamma.get("within")),
            ("b2", b2, "gamma", a2),
        )
        self.assertEqual(beta["verifyUsing"], ["run:beta {{ b1.v }}"])
        self.assertEqual([(c["item"], c.get("within")) for c in poured["claims"]], [(b1, a2)])
        for item in self.made(poured):
            self.assertEqual(self.own(item, "run"), root, "one run holds all of the job")
        self.assertEqual(
            [self.own(i, "within") for i in (a1, b1, b2, g1, g2)], [None, a2, a2, b2, b2]
        )
        self.assertEqual(self.ready(poured), [a1])
        code, out, err = self.run_tool("close", a2)
        self.assertEqual(code, 1, "a calling step waits on its call: " + out + err)
        self.did("close", a1)
        self.assertEqual(self.ready(poured), [b1])
        self.did("close", b1)
        self.assertEqual(self.ready(poured), [g1])
        self.did("close", g1)
        self.assertEqual(self.ready(poured), [g2])
        self.did("close", g2)
        self.assertEqual(
            [self.shown(i)["status"] for i in (b2, a2)], ["closed", "closed"], "closed up the chain"
        )
        self.assertEqual(self.shown(root)["status"], "open")
        self.assertEqual(self.ready(poured), [a3])
        self.did("close", a3)
        self.assertEqual(self.shown(root)["status"], "closed")

    def test_a_calling_steps_needs_hold_back_its_call_at_any_depth(self):
        poured = self.records("formula", "pour", "delta")
        d1, d2 = poured["stepIds"]
        epsilon, zeta = poured["calls"]
        (e1,) = epsilon["stepIds"]
        (z1,) = zeta["stepIds"]
        self.assertEqual((zeta["stepId"], zeta.get("within")), (e1, d2))
        self.assertEqual(self.ready(poured), [d1], "z1 waits on d1 through two calls")
        self.did("close", d1)
        self.assertEqual(self.ready(poured), [z1])
        self.did("close", z1)
        self.assertEqual([self.shown(i)["status"] for i in (e1, d2)], ["closed", "closed"])
        self.assertEqual(self.shown(poured["rootId"])["status"], "closed")

    def test_two_calls_of_one_formula_keep_their_claims_and_means_apart(self):
        poured = self.records("formula", "pour", "twice")
        one, two = poured["calls"]
        self.assertEqual(
            [(c["step"], c["formula"]) for c in (one, two)],
            [("first", "clear-image-for-paid-social"), ("second", "clear-image-for-paid-social")],
        )
        self.assertEqual(
            [(c["step"], c.get("within")) for c in poured["claims"]],
            [("licence", one["stepId"]), ("licence", two["stepId"])],
        )
        self.did("claim", one["stepIds"][0], "number: L-1")
        first_read = self.records("claim", poured["rootId"])
        self.assertEqual(first_read["verifyUsing"], ["run:both {{ licence.number }}"])
        self.assertEqual(first_read["open"], ["{{ licence.number }}"])
        self.did("claim", two["stepIds"][0], "number: L-2")
        run = self.records("claim", poured["rootId"])
        calls = {c["item"]: c for c in run["calls"]}
        self.assertEqual(sorted(calls), sorted([one["stepId"], two["stepId"]]))
        for call, number in ((one, "L-1"), (two, "L-2")):
            read = calls[call["stepId"]]
            self.assertEqual((read["step"], read["formula"]), (call["step"], call["formula"]))
            self.assertEqual(read["verifyUsing"], ["run:check-licence %s" % number])
            self.assertEqual(read["open"], [])
            self.assertEqual(
                [(s["item"], s["claim"], s.get("within")) for s in read["steps"]],
                [
                    (
                        call["stepIds"][0],
                        "Licence %s covers paid social." % number,
                        call["stepId"],
                    )
                ],
            )
        self.assertEqual(run["steps"], [])
        self.assertEqual(
            (run["verifyUsing"], run["open"]),
            (["run:both {{ licence.number }}"], ["{{ licence.number }}"]),
            "a call's values fill its own means and no other",
        )

    def test_a_calling_steps_need_of_its_call_is_not_taken_off(self):
        poured = self.records("formula", "pour", "publish-campaign")
        rights, prepare = poured["stepIds"]
        licence, release = poured["calls"][0]["stepIds"]
        code, out, err = self.run_tool("dep", "remove", rights, licence)
        self.assertEqual(code, 1, out + err)
        self.assertIn(
            "%s needs %s, which was poured within it: a calling step needs every item of its "
            "call, and that need is not taken off." % (rights, licence),
            out + err,
        )
        self.did("close", licence)
        self.assertEqual(self.ready(poured), [release], "the calling step still waits on it")

    def test_a_calling_step_whose_need_closes_last_closes(self):
        """The call's work done while the calling step's need was opened
        again: closing that need, the last thing the calling step waits on,
        closes it, and the job goes on."""
        poured = self.records("formula", "pour", "needy")
        first, second, third = poured["stepIds"]
        licence, release = poured["calls"][0]["stepIds"]
        self.did("close", first)
        self.did("close", licence)
        self.did("update", first, "--status", "open")
        self.did("close", release)
        self.assertEqual(self.shown(second)["status"], "open", "its need stands open")
        self.did("close", first)
        self.assertEqual(self.shown(second)["status"], "closed")
        self.assertEqual(self.ready(poured), [third])

    def test_an_item_moved_keeps_its_call(self):
        poured = self.records("formula", "pour", "publish-campaign")
        rights, prepare = poured["stepIds"]
        licence, release = poured["calls"][0]["stepIds"]
        elsewhere = self.records("create", "Somewhere else")["id"]
        self.did("update", licence, "--parent", elsewhere)
        self.assertEqual(self.own(licence, "within"), rights)
        self.assertEqual(self.own(licence, "run"), poured["rootId"])
        self.did("claim", licence, "number: L-9")
        read = self.records("claim", poured["rootId"])["calls"][0]
        self.assertEqual(read["verifyUsing"], ["run:check-licence L-9"])
        code, out, err = self.run_tool("close", rights)
        self.assertEqual(code, 1, "the call still holds its calling step: " + out + err)
        self.did("close", licence)
        self.did("close", release)
        self.assertEqual(self.shown(rights)["status"], "closed")
        self.assertEqual(self.ready(poured), [prepare])

    def test_a_flat_formula_whose_ids_hold_a_slash_pours_as_it_did(self):
        poured = self.records("formula", "pour", "flat")
        top, below = poured["stepIds"]
        self.assertNotIn("calls", poured)
        self.assertEqual(self.ready(poured), [top, below])
        for item in (top, below):
            self.assertIsNone(self.own(item, "within"))
            self.assertIsNone(self.own(item, "calls"))
        self.did("close", top)
        self.assertEqual(self.shown(below)["status"], "open")
        self.assertEqual(self.shown(poured["rootId"])["status"], "open")
        self.assertNotIn("calls", self.records("claim", poured["rootId"]))

    def test_jobs_poured_apart_wait_through_their_roots_and_keep_their_own(self):
        first = self.records("formula", "pour", "first-job")
        second = self.records("formula", "pour", "second-job")
        (f1,) = first["stepIds"]
        (s1,) = second["stepIds"]
        self.did("dep", "add", s1, first["rootId"])
        self.assertEqual(self.ready(second), [])
        self.did("claim", f1, "n: 7")
        self.did("close", f1)
        self.assertEqual(self.shown(first["rootId"])["status"], "closed")
        self.assertEqual(self.ready(second), [s1])
        mine, theirs = (self.records("claim", r["rootId"]) for r in (first, second))
        self.assertEqual(mine["verifyUsing"], ["run:first 7"])
        self.assertEqual([s["item"] for s in mine["steps"]], [f1])
        self.assertEqual((theirs["steps"], theirs["verifyUsing"]), ([], []))


class NestedPoursUnderLocal(NestedPours, unittest.TestCase):
    """The scenario of a pour that calls formulas, under the local tracker."""

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        self.where, self.env = self.repo.path, self.repo.env
        self.write_nested()
        self.did("init", "--tracker", "local")


@uses("bd")
@unittest.skipUnless(have_bd(), "needs the tracker")
class NestedPoursUnderBeads(NestedPours, unittest.TestCase):
    """The scenario of a pour that calls formulas, under beads."""

    def setUp(self):
        self.repo = Repo(tracker="beads")
        self.addCleanup(self.repo.close)
        self.where, self.env = self.repo.path, self.repo.env
        self.write_nested()
        self.did("init", "--tracker", "beads")


class AStepThatCallsAFormula(unittest.TestCase):
    """Every call is resolved before anything is written, and a call that
    cannot be poured is refused, naming the step and the reference, with
    nothing made; what was resolved is what is poured."""

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        self.repo.write("campaigns/publish-campaign.formula.toml", CAMPAIGN)
        self.repo.write("rights/clear-image-for-paid-social.formula.toml", CLEARANCE)
        code, out = self.repo.dotdiw("init", "--tracker", "local")
        self.assertEqual(code, 0, out)

    def run_tool(self, *args):
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW] + list(args),
            cwd=self.repo.path,
            env=self.repo.env,
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout, p.stderr

    def did(self, *args):
        code, out, err = self.run_tool(*args)
        self.assertEqual(code, 0, out + err)
        return out

    def records(self, *args):
        return json.loads(self.did(*args, "--json"))

    def test_the_pour_says_what_each_call_holds(self):
        out = self.did("formula", "pour", "publish-campaign")
        self.assertIn("created 5 issues", out)
        self.assertRegex(
            out,
            r"\n  \S+ \(clear-image-rights\) calls clear-image-for-paid-social: "
            r"2 steps within it\n",
        )
        self.assertRegex(out, r"\nVerify using, for \S+ \(clear-image-for-paid-social\):\n")

    def refused(self, name, said):
        """The pour of name refused, saying so, with nothing made."""
        before = self.records("list")
        code, out, err = self.run_tool("formula", "pour", name)
        self.assertEqual(code, 1, out + err)
        self.assertIn(said, err)
        self.assertEqual(self.records("list"), before, "nothing was poured")

    def test_a_reference_to_no_formula_pours_nothing(self):
        self.repo.write("lost.formula.toml", calling("lost", ("s", '"no-such-formula"', [])))
        self.refused(
            "lost",
            "Step s of lost calls no-such-formula: no-such-formula names no formula. "
            "Nothing was poured.",
        )

    def test_a_reference_that_names_two_formulas_pours_nothing(self):
        for where in ("one", "two"):
            self.repo.write("%s/twin.formula.toml" % where, calling("twin", ("t", None, [])))
        self.repo.write("caller.formula.toml", calling("caller", ("s", '"twin"', [])))
        self.refused("caller", "Step s of caller calls twin: twin names more than one formula: ")

    def test_a_formula_that_calls_itself_pours_nothing(self):
        self.repo.write("loop.formula.toml", calling("loop", ("s", '"loop"', [])))
        self.refused(
            "loop", "Step s of loop calls loop, and the calls go round: loop -> loop. Nothing"
        )

    def test_two_formulas_of_one_id_call_each_other_by_path(self):
        """Two files declare one formula id, and each is named by its path: a
        call from one to the other is no cycle, since they are two formulas;
        one that calls back to the first is one."""
        self.repo.write(
            "a/shared.formula.toml", calling("shared", ("s", '"b/shared.formula.toml"', []))
        )
        self.repo.write("b/shared.formula.toml", calling("shared", ("x", None, [])))
        poured = self.records("formula", "pour", "a/shared.formula.toml")
        (call,) = poured["calls"]
        self.assertEqual((call["step"], call["formula"], len(call["stepIds"])), ("s", "shared", 1))
        self.repo.write(
            "b/shared.formula.toml", calling("shared", ("x", '"a/shared.formula.toml"', []))
        )
        self.refused(
            "a/shared.formula.toml",
            "Step x of shared calls a/shared.formula.toml, and the calls go round: "
            "shared -> shared -> shared. Nothing was poured.",
        )

    def test_calls_that_go_round_pour_nothing(self):
        self.repo.write("a.formula.toml", calling("alpha", ("a1", '"beta"', [])))
        self.repo.write("b.formula.toml", calling("beta", ("b1", '"alpha"', [])))
        self.refused(
            "alpha",
            "Step b1 of beta calls alpha, and the calls go round: alpha -> beta -> alpha. "
            "Nothing was poured.",
        )

    def test_a_calling_step_that_declares_a_claim_pours_nothing(self):
        self.repo.write(
            "claiming.formula.toml",
            calling("claiming", ("s", '"clear-image-for-paid-social"', []))
            + '\n[steps.claim]\nstatement = "Done {{ x }}."\n"x:" = {}\n',
        )
        self.refused(
            "claiming",
            "Step s of claiming calls clear-image-for-paid-social and declares a claim, but a "
            "step that calls a formula claims nothing: what its call found is claimed by a "
            "step that needs it. Nothing was poured.",
        )

    def test_a_calling_step_whose_claim_cannot_be_read_pours_nothing(self):
        self.repo.write(
            "unread.formula.toml",
            calling("unread", ("s", '"clear-image-for-paid-social"', []))
            + 'claim = "not a table"\n',
        )
        self.refused(
            "unread",
            "Step s of unread calls clear-image-for-paid-social and declares a claim, but a "
            "step that calls a formula claims nothing",
        )

    def test_a_called_formula_whose_needs_name_no_step_pours_nothing(self):
        self.repo.write("broken.formula.toml", calling("broken", ("x", None, ["nowhere"])))
        self.repo.write("calls-broken.formula.toml", calling("calls-broken", ("s", '"broken"', [])))
        self.refused(
            "calls-broken",
            "Step s of calls-broken calls broken: x needs nowhere, which is not a step. "
            "Nothing was poured.",
        )

    def test_a_formula_that_is_not_text_pours_nothing(self):
        self.repo.write("odd.formula.toml", calling("odd", ("s", "7", [])))
        self.refused(
            "odd",
            "Step s of odd calls no formula: its formula is not text naming one. "
            "Nothing was poured.",
        )

    def test_a_calling_step_may_name_needs(self):
        self.repo.write(
            "needy.formula.toml",
            calling(
                "needy",
                ("first", None, []),
                ("second", '"clear-image-for-paid-social"', ["first"]),
            ),
        )
        poured = self.records("formula", "pour", "needy")
        first, second = poured["stepIds"]
        licence, release = poured["calls"][0]["stepIds"]
        shown = self.records("show", licence)
        self.assertEqual((shown["within"], shown["needs"]), (second, [first]))

    def test_check_names_what_a_pour_would_refuse_of_a_call(self):
        self.repo.write("odd.formula.toml", calling("odd", ("s", "7", [])))
        self.repo.write(
            "claiming.formula.toml",
            calling("claiming", ("a", None, []), ("b", '"odd"', ["a"]))
            + '\n[steps.claim]\nstatement = "Done {{ x }}."\n"x:" = {}\n',
        )
        code, out, err = self.run_tool("check")
        self.assertIn("step s calls no formula: its formula is not text naming one", out + err)
        self.assertIn(
            "step b calls odd and declares a claim -- a step that calls a formula claims "
            "nothing; what its call found is claimed by a step that needs it",
            out + err,
        )


class APourThatCallsInProcess(unittest.TestCase):
    """What a pour that calls a formula does that only a test inside the
    process can make happen: a definition changed after it was read, a
    tracker that does not say it pours calls, and, under the local tracker,
    a write that fails part of the way, which writes nothing."""

    def setUp(self):
        self.repo = Repo(tracker="local")
        self.addCleanup(self.repo.close)
        home = os.environ.get("HOME", "")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home)
        self.m = load_module("dotdiw_calls_in_process")
        self.repo.git("config", "--local", "dotdiw.workspace", "k" * 16)
        os.makedirs(self.repo.workspace())
        for rel, text in NESTED.items():
            self.repo.write(rel, text)
        self.assertEqual(self.ask("open-tracker", prefix="w")["status"], "completed")
        self.operations = self.m.TRACKERS["local"]["operations"]

    def ask(self, operation, **request):
        request.setdefault("root", self.repo.path)
        request.setdefault("tracker", "local")
        return self.m.invoke_tracker("operation." + operation, request)

    def pour(self, ident):
        return self.m.invoke(
            "operation.pour-procedure", {"root": self.repo.path, "ident": ident, "tracker": "local"}
        )

    def test_a_definition_changed_once_read_pours_as_it_was_read(self):
        real = self.operations["operation.pour-steps"]

        def rewritten_first(request):
            self.repo.write("gamma.formula.toml", calling("gamma", ("changed", None, [])))
            self.repo.write("beta.formula.toml", calling("beta", ("other", None, [])))
            return real(request)

        self.operations["operation.pour-steps"] = rewritten_first
        try:
            out = self.pour("alpha")
        finally:
            self.operations["operation.pour-steps"] = real
        self.assertEqual(out["status"], "completed", out)
        beta, gamma = out["calls"]
        steps = {
            i["id"]: i["step"]
            for i in self.ask("list-items", scope="all", run=out["moleculeRef"])["items"]
        }
        self.assertEqual([steps[i] for i in beta["stepRefs"]], ["b1", "b2"])
        self.assertEqual([steps[i] for i in gamma["stepRefs"]], ["g1", "g2"])

    def test_a_tracker_that_does_not_pour_calls_is_asked_nothing(self):
        real = self.operations["operation.describe-tracker"]

        def no_calls(request):
            out = real(request)
            out["info"] = {k: v for k, v in out["info"].items() if k != "nests"}
            return out

        self.operations["operation.describe-tracker"] = no_calls
        try:
            out = self.pour("publish-campaign")
            plain = self.pour("second-job")
        finally:
            self.operations["operation.describe-tracker"] = real
        self.assertEqual((out["status"], out["reason"]), ("failed", "call-unsupported"))
        self.assertEqual(
            out["summary"],
            "Step clear-image-rights of publish-campaign calls clear-image-for-paid-social, "
            "and the tracker local does not pour a step that calls a formula. Nothing was "
            "poured.",
        )
        self.assertEqual(plain["status"], "completed", "a pour with no call is asked as it was")
        self.assertEqual(
            sorted(i["id"] for i in self.ask("list-items", scope="all")["items"]),
            sorted([plain["moleculeRef"]] + plain["stepRefs"]),
        )

    def test_a_pour_the_store_refuses_at_any_write_writes_nothing(self):
        """The local tracker writes a pour in one transaction: refused at any
        write of it -- the columns a store made before calls gains, an item,
        a need, a calling step's fields -- nothing of the pour is left, so
        nothing of it can complete. Each write is refused in turn, until a
        pour has none left to refuse and is whole."""
        real = self.m.local_connect
        writes: list[str] = []

        class Cut:
            """A connection whose write numbered cut the store refuses."""

            def __init__(self, conn, cut):
                self.conn, self.cut = conn, cut

            def execute(self, sql, *args):
                if sql.split(None, 1)[0].upper() in ("INSERT", "UPDATE", "ALTER"):
                    writes.append(sql)
                    if len(writes) == self.cut:
                        raise sqlite3.OperationalError("disk I/O error")
                return self.conn.execute(sql, *args)

            def __enter__(self):
                return self.conn.__enter__()

            def __exit__(self, *exc):
                return self.conn.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self.conn, name)

        def connect(root, cut):
            conn = real(root)
            return Cut(conn, cut) if conn is not None else None

        before = self.ask("list-items", scope="all")["items"]
        cut = 0
        while True:
            cut += 1
            writes.clear()
            self.m.local_connect = lambda root, cut=cut: connect(root, cut)
            try:
                out = self.pour("alpha")
            finally:
                self.m.local_connect = real
            if out["status"] == "completed":
                break
            self.assertEqual(out["status"], "failed", cut)
            self.assertNotIn("guardRef", out)
            self.assertEqual(self.ask("list-items", scope="all")["items"], before, cut)
            conn = real(self.repo.path)
            self.assertFalse(self.m.local_calls(conn), "the columns go with the write")
            conn.close()
        self.assertEqual(len(writes), cut - 1, "every write of the pour was refused once")
        self.assertGreater(cut, 20)


@uses("bd")
@unittest.skipUnless(have_bd(), "needs the tracker")
class APourUnderBeadsCutShort(unittest.TestCase):
    """bd writes a pour one issue at a time, so a pour that calls a formula
    is held on a guard, made first and closed last: stopped after any write
    it makes, no root and no calling step it made can complete, the guard
    closes for no close but the pour's, and a root bd closes of its own
    accord while the guard stands open is opened again."""

    def setUp(self):
        self.repo = Repo(tracker="beads")
        self.addCleanup(self.repo.close)
        for rel, text in NESTED.items():
            self.repo.write(rel, text)
        self.repo.write(
            "outer.formula.toml",
            calling("outer", ("first", None, []), ("call", '"gamma"', ["first"])),
        )
        code, out = self.repo.dotdiw("init", "--tracker", "beads")
        self.assertEqual(code, 0, out)
        home = os.environ.get("HOME", "")
        os.environ["HOME"] = self.repo.home
        self.addCleanup(os.environ.__setitem__, "HOME", home)
        self.addCleanup(os.environ.pop, "BEADS_DIR", None)
        self.m = load_module("dotdiw_beads_cut_short")

    def ask(self, operation, **request):
        request.setdefault("root", self.repo.path)
        request.setdefault("tracker", "beads")
        return self.m.invoke_tracker("operation." + operation, request)

    def run_tool(self, *args):
        code, out = self.repo.dotdiw(*args)
        return code, out

    def status(self, ident):
        return self.ask("show-item", id=ident)["item"]["status"]

    def pour(self, ident, cut=None):
        """The pour of ident, bd's write numbered cut refused; the writes."""
        real = self.m.beads_quiet
        writes = []

        def counted(args, root=None, **given):
            if args[:1] in (["create"], ["update"], ["close"]):
                writes.append(args[0])
                if len(writes) == cut:
                    return 1, "", "Error: refused by the test"
            return real(args, root, **given)

        self.m.beads_quiet = counted
        try:
            out = self.m.invoke(
                "operation.pour-procedure",
                {"root": self.repo.path, "ident": ident, "tracker": "beads"},
            )
        finally:
            self.m.beads_quiet = real
        return out, writes

    def test_a_whole_pour_closes_its_guard_and_shows_it_nowhere(self):
        out, writes = self.pour("publish-campaign")
        self.assertEqual(out["status"], "completed", out)
        # The guard, the root, the guard's run, each step, the root marked
        # whole, and the guard's close.
        self.assertEqual(
            writes, ["create"] * 2 + ["update"] + ["create"] * 4 + ["update"] + ["close"]
        )
        root = self.ask("show-item", id=out["moleculeRef"])["item"]
        self.assertIs(root.get("whole"), True, root)
        # The mark keeps every other word of the root's own: its means too.
        twice, _ = self.pour("twice")
        self.assertEqual(twice["status"], "completed", twice)
        marked = self.ask("show-item", id=twice["moleculeRef"])["item"]
        self.assertEqual(
            (marked.get("whole"), marked.get("verifyUsing"), marked.get("guard") is not None),
            (True, ["run:both {{ licence.number }}"], True),
            marked,
        )
        guard = root["guard"]
        self.assertNotIn(guard, root["needs"])
        shown = self.ask("show-item", id=guard)["item"]
        self.assertEqual(
            (shown["kind"], shown["status"], shown["run"], shown.get("parent")),
            ("guard", "closed", out["moleculeRef"], None),
        )
        (call,) = out["calls"]
        self.assertEqual(self.ask("show-item", id=call["stepRef"])["item"]["guard"], guard)
        self.assertNotIn(guard, [i["id"] for i in self.ask("ready-items")["items"]])
        code, said = self.run_tool("close", guard)
        self.assertEqual(code, 1, said)
        self.assertIn("is a pour's guard: only the pour that made it closes it", said)
        for words in (
            ("reopen", guard),
            ("update", guard, "--status", "open"),
            ("dep", "remove", out["moleculeRef"], guard),
        ):
            code, said = self.run_tool(*words)
            self.assertEqual(code, 1, (words, said))
            self.assertIn("nothing else writes it", said)
        self.assertEqual(self.status(guard), "closed", "the guard stays released")

    def test_a_pour_stopped_after_any_write_leaves_nothing_able_to_complete(self):
        _, writes = self.pour("publish-campaign")
        for cut in range(1, len(writes) + 1):
            out, _ = self.pour("publish-campaign", cut)
            self.assertEqual(out["status"], "failed", cut)
            guard = out.get("guardRef")
            root = out.get("moleculeRef")
            if cut == 1:
                self.assertIsNone(guard, "nothing was made")
                continue
            self.assertIsNotNone(guard, cut)
            if root is None:
                # Stopped before the root was made: the guard holds nothing,
                # and, with no root of it known, no close through dotdiw
                # closes it.
                self.assertIn("Nothing but its guard %s was made" % guard, out["summary"])
                code, said = self.run_tool("close", guard)
                self.assertEqual(code, 1, said)
                continue
            if cut == len(writes):
                # Stopped at the guard's close, the last write: every item is
                # made and the root marked whole, and the guard's close
                # through dotdiw finishes the pour.
                self.assertIn("finishes the pour", out["summary"])
                code, said = self.run_tool("close", guard)
                self.assertEqual(code, 0, said)
                self.assertEqual(self.status(guard), "closed")
                continue
            self.assertIn("no close but a pour's closes it", out["summary"])
            made = (
                self.ask("list-items", scope="all", run=root)["items"] if root is not None else []
            )
            callers = [i["id"] for i in made if i.get("calls")]
            ordinary = [i["id"] for i in made if not i.get("calls") and i["kind"] == "task"]
            given = [i["id"] for i in self.ask("ready-items")["items"]]
            self.assertEqual(
                [i for i in given if i in [m["id"] for m in made] + [root, guard]],
                [],
                "nothing of a pour whose guard stands open is ready",
            )
            for _ in range(len(ordinary)):
                for ident in ordinary:
                    self.run_tool("close", ident)
            for held in [root] + callers if root else []:
                self.assertEqual(self.status(held), "open", (cut, held))
                code, said = self.run_tool("close", held)
                self.assertEqual(code, 1, said)
                self.assertEqual(self.status(held), "open", (cut, held))
                blocked = self.ask("close-item", id=held).get("blockedBy") or []
                self.assertEqual(len(blocked), len(set(blocked)), blocked)
            code, said = self.run_tool("close", guard)
            self.assertEqual(code, 1, said)
            self.assertNotEqual(self.status(guard), "closed", cut)

    def test_an_open_beads_guard_keeps_its_root_open_after_the_child_closes(self):
        """Stopped once its first step is made, before its calling step:
        the first step closes, and the guard keeps its molecule open.
        Beads versions that auto-close the molecule need a repair."""
        out, _ = self.pour("outer", cut=5)
        self.assertEqual(out["status"], "failed", out)
        (first,) = out["stepRefs"]
        code, said = self.run_tool("close", first)
        self.assertEqual(code, 0, said)
        restored = (
            "%s closed of the tracker's own accord while %s stood open, so it is open again."
            % (out["moleculeRef"], out["guardRef"])
        )
        native_hold = "%s is blocked by [%s]" % (out["moleculeRef"], out["guardRef"])
        self.assertTrue(restored in said or native_hold in said, said)
        self.assertEqual(self.status(first), "closed", said)
        self.assertEqual(self.status(out["moleculeRef"]), "open", said)
        self.assertEqual(self.status(out["guardRef"]), "blocked")

    def cut_at_the_mark(self):
        """publish-campaign poured and stopped at the write that marks its
        root whole: every item made, the root not marked, the guard open;
        the pour's answer and what it made."""
        _, writes = self.pour("publish-campaign")
        out, _ = self.pour("publish-campaign", len(writes) - 1)
        self.assertEqual(out["status"], "failed", out)
        made = self.ask("list-items", scope="all", run=out["moleculeRef"])["items"]
        return out, made

    def whole_pour(self):
        """publish-campaign poured whole: its answer, what it made, its guard."""
        out, _ = self.pour("publish-campaign")
        self.assertEqual(out["status"], "completed", out)
        made = self.ask("list-items", scope="all", run=out["moleculeRef"])["items"]
        return out, made, self.ask("show-item", id=out["moleculeRef"])["item"]["guard"]

    def given_none_of(self, steps, *argv):
        """What argv answers gives none of the steps: listed as ready, or
        refused for a pour not known to be whole."""
        code, said = self.run_tool(*argv)
        if code != 0:
            self.assertIn("not known to be whole", said, (argv, said))
            return
        self.assertFalse([s for s in steps if s in said], (argv, said))

    def ready_ids(self):
        code, said = self.run_tool("ready", "--json")
        self.assertEqual(code, 0, said)
        return [r["id"] for r in json.loads(said)]

    def test_a_guard_deleted_outside_dotdiw_still_holds_its_pour(self):
        """Its pour stopped before its root was marked whole, the guard is
        deleted with bd, which takes its edges with it: the root and the
        calling step still name it, so nothing of the pour is ready by any
        ready dotdiw runs, and neither closes."""
        out, made = self.cut_at_the_mark()
        guard, root = out["guardRef"], out["moleculeRef"]
        code, _, err = self.m.beads_quiet(["delete", guard, "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        steps = [m["id"] for m in made if m["kind"] == "task"]
        for argv in (("ready", "--json"), ("list", "--ready", "--json"), ("ready", "--mol", root)):
            self.given_none_of(steps, *argv)
        callers = [i["id"] for i in made if i.get("calls")]
        ordinary = [i["id"] for i in made if not i.get("calls") and i["kind"] == "task"]
        for _ in ordinary:
            for ident in ordinary:
                self.run_tool("close", ident)
        for held in [root] + callers:
            code, said = self.run_tool("close", held)
            self.assertEqual(code, 1, said)
            self.assertIn(guard, said)
            self.assertIn(
                "the guard of a pour not known to be whole, which no close but its pour's closes",
                said,
            )
            with mock.patch.object(self.m, "beads_quiet", wraps=self.m.beads_quiet) as native:
                answer = self.ask("close-item", id=held)
            self.assertFalse(any(call.args[0][:1] == ["close"] for call in native.call_args_list))
            self.assertEqual(answer["status"], "blocked", answer)
            self.assertIn(guard, answer.get("blockedBy") or [], answer)
            self.assertEqual(self.status(held), "open", held)

    def test_a_root_bd_closes_once_its_guard_is_deleted_is_opened_again(self):
        """Stopped once its first step is made, the guard deleted with bd:
        the first step's close leaves the molecule with no child open, which
        bd closes of its own accord, and the root, still not marked whole,
        is opened again."""
        out, _ = self.pour("outer", cut=5)
        self.assertEqual(out["status"], "failed", out)
        (first,) = out["stepRefs"]
        code, _, err = self.m.beads_quiet(["delete", out["guardRef"], "--force"], self.repo.path)
        self.assertEqual(code, 0, err)
        code, said = self.run_tool("close", first)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.status(out["moleculeRef"]), "open", said)
        self.assertIn("was not read as closed", said)

    def test_a_guard_that_no_longer_reads_as_one_is_closed_by_no_one_but_its_pour(self):
        """The guard's dotdiw metadata taken off with bd, so that it reads as
        a task: named on the root and the calling step, it is a guard still,
        refused a close and the edge to it taken off, and holds the pour."""
        out, made = self.cut_at_the_mark()
        guard, root = out["guardRef"], out["moleculeRef"]
        code, _, err = self.m.beads_quiet(
            ["update", guard, "--unset-metadata", "dotdiw"], self.repo.path
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(self.ask("show-item", id=guard)["item"]["kind"], "task")
        for words in (("close", guard), ("dep", "remove", root, guard)):
            code, said = self.run_tool(*words)
            self.assertEqual(code, 1, (words, said))
            self.assertIn("nothing else writes it", said)
        self.assertNotEqual(self.status(guard), "closed")
        self.given_none_of([m["id"] for m in made if m["kind"] == "task"], "ready", "--json")

    def test_no_ready_gives_what_a_pour_cut_short_made(self):
        """bd's own ready keeps a pour only by the edges and parents it
        wrote: its ready for one molecule gives every step of it, and one
        moved from under its root through dotdiw itself is given; dotdiw's
        ready leaves the pour out, bd's own is refused while it stands, and
        so is a close that would claim the next ready item."""
        out, made = self.cut_at_the_mark()
        root = out["moleculeRef"]
        steps = [m["id"] for m in made if m["kind"] == "task"]
        free = [
            m["id"] for m in made if m["kind"] == "task" and not m.get("calls") and not m["needs"]
        ]
        self.assertTrue(free, made)
        for argv in (
            ("list", "--ready", "--json"),
            ("ready", "--mol", root),
            ("ready", "--mol", root, "--json"),
        ):
            self.given_none_of(steps, *argv)
        code, said = self.run_tool("update", free[0], "--parent", "")
        self.assertEqual(code, 0, said)
        for spelled in (("ready", "--json"), ("list", "--ready", "--json")):
            self.given_none_of(steps, *spelled)
        code, said = self.run_tool("create", "Other")
        self.assertEqual(code, 0, said)
        other = group1("Created issue: (\\S+)", said)
        code, said = self.run_tool("close", other, "--claim-next")
        self.assertEqual(code, 1, said)
        self.assertIn("not known to be whole", said)
        self.assertNotEqual(self.status(other), "closed")

    def test_a_pour_cut_short_that_bd_still_holds_leaves_its_ready_alone(self):
        """A pour cut short and left as it is: bd's edges and parents still
        hold it, so bd's own ready runs, and gives nothing of it -- though
        an item it gives merely mentions one the pour holds, here by its
        title."""
        out, made = self.cut_at_the_mark()
        steps = [m["id"] for m in made if m["kind"] == "task"]
        code, said = self.run_tool("create", out["moleculeRef"])
        self.assertEqual(code, 0, said)
        other = group1("Created issue: (\\S+)", said)
        for argv in (("ready", "-n", "5", "--json"), ("list", "--ready", "--json")):
            code, said = self.run_tool(*argv)
            self.assertEqual(code, 0, (argv, said))
            given = [r["id"] for r in json.loads(said)]
            self.assertEqual(([s for s in steps if s in given], other in given), ([], True), said)
        # A listing that is no ready is bd's own, a pour held or not.
        code, said = self.run_tool("list", "--ready=false", "--json")
        self.assertEqual(code, 0, said)
        self.assertTrue([r for r in json.loads(said) if r["id"] in steps], said)

    def test_bds_ready_runs_only_where_the_very_command_gives_nothing_held(self):
        """bd's own ready widened past what its default gives -- ephemeral
        work, say -- may give what a held pour made though its default gives
        none of it: here a leaf moved from under its root and made
        ephemeral. While a pour is held, dotdiw runs the very command
        quietly first, and runs it only where its answer names nothing the
        pour holds: the spellings that give the leaf run not, and one that
        does not, with the same option, runs. One that writes, as --claim
        does, or whose answer cannot be read, runs not, and nothing is
        claimed."""
        out, made = self.cut_at_the_mark()
        free = [
            m["id"] for m in made if m["kind"] == "task" and not m.get("calls") and not m["needs"]
        ]
        leaf = free[0]
        for words in (("update", leaf, "--parent", ""), ("update", leaf, "--ephemeral")):
            code, said = self.run_tool(*words)
            self.assertEqual(code, 0, (words, said))
        for argv in (
            ("ready", "--include-ephemeral", "--json"),
            ("list", "--ready", "--include-ephemeral", "--json"),
            ("ready", "--include-ephemeral", "--claim", "--json"),
            ("ready", "--include-ephemeral", "--json=false"),
        ):
            code, said = self.run_tool(*argv)
            self.assertEqual(code, 1, (argv, said))
            self.assertIn("not known to be whole", said)
            self.assertFalse(said.lstrip().startswith(("[", "{")), (argv, said))
        shown = self.ask("show-item", id=leaf)["item"]
        self.assertEqual((shown["status"], shown.get("assignee")), ("open", None), shown)
        # The same option, where what it gives is none of the pour's.
        code, said = self.run_tool("ready", "--include-ephemeral", "--assignee", "nobody", "--json")
        self.assertEqual(code, 0, said)
        self.assertEqual(json.loads(said), [])

    def test_bds_ready_is_read_as_bd_reads_it(self):
        """--mol after an option terminator is no option: bd takes the words
        after it for words, and gives its whole ready. dotdiw reads the
        command as bd will, and holds it as it holds any ready."""
        out, made = self.cut_at_the_mark()
        free = [
            m["id"] for m in made if m["kind"] == "task" and not m.get("calls") and not m["needs"]
        ]
        code, said = self.run_tool("update", free[0], "--parent", "")
        self.assertEqual(code, 0, said)
        code, said = self.run_tool("create", "Other")
        self.assertEqual(code, 0, said)
        other = group1("Created issue: (\\S+)", said)
        for argv in (
            ("ready", "--json", "--", "--mol", other),
            ("ready", "--json", "--", "--mol=%s" % other),
        ):
            code, said = self.run_tool(*argv)
            self.assertEqual(code, 1, (argv, said))
            self.assertIn("not known to be whole", said)
            self.assertFalse(said.lstrip().startswith("["), (argv, said))

    def test_what_bds_ready_gives_is_the_very_answer_that_was_checked(self):
        """A leaf of a held pour, moved from under its root and deferred, so
        that bd's ready leaves it out -- and woken once bd's ready has first
        answered, as a deferred item's time passing wakes it. Asked as JSON,
        the command is run once, and that answer, read before the leaf woke,
        is what is given; asked as text, what it then printed names the
        leaf, and is not given."""
        out, made = self.cut_at_the_mark()
        free = [
            m["id"] for m in made if m["kind"] == "task" and not m.get("calls") and not m["needs"]
        ]
        leaf = free[0]
        code, said = self.run_tool("update", leaf, "--parent", "")
        self.assertEqual(code, 0, said)
        real = self.m.beads_quiet
        for words, refused in (
            (["ready", "-n", "50", "--json"], False),
            (["ready", "-n", "50"], True),
        ):
            code, said = self.run_tool("defer", leaf)
            self.assertEqual(code, 0, said)
            ran: list[list[str]] = []

            def wakes_after_the_first(args, root=None, _ran=ran, **given):
                answer = real(args, root, **given)
                if "ready" in args and "--help" not in args:
                    if not _ran:
                        woke = real(["undefer", leaf], self.repo.path)
                        self.assertEqual(woke[0], 0, woke)
                    _ran.append(list(args))
                return answer

            self.m.beads_quiet = wakes_after_the_first
            try:
                answer = self.m.invoke(
                    "operation.run-a-tracker-command",
                    {
                        "root": self.repo.path,
                        "arguments": words,
                        "tracker": "beads",
                        "terminal": False,
                    },
                )
            finally:
                self.m.beads_quiet = real
            self.assertNotIn(leaf, answer.get("output") or "", (words, answer))
            self.assertEqual(answer["status"], "failed" if refused else "completed", answer)
            self.assertEqual(len(ran), 2 if refused else 1, ran)

    def test_no_command_run_as_it_is_closes_what_a_close_would_not(self):
        """bd's human respond and human dismiss close the item they name,
        whatever it waits on -- a pour's guard among them: dotdiw runs
        neither, and the guard stands as it was; its listing runs."""
        out, _ = self.cut_at_the_mark()
        guard = out["guardRef"]
        for words in (("human", "dismiss", guard, "done"), ("human", "respond", guard)):
            code, said = self.run_tool(*words)
            self.assertEqual(code, 1, (words, said))
            self.assertIn("does not run human", said)
        self.assertEqual(self.status(guard), "blocked")
        code, said = self.run_tool("human", "list")
        self.assertEqual(code, 0, said)

    def test_an_empty_molecule_is_no_molecule(self):
        """bd reads --mol given empty as no molecule at all, and gives its
        whole ready: dotdiw holds it as it holds any ready."""
        out, made = self.cut_at_the_mark()
        free = [
            m["id"] for m in made if m["kind"] == "task" and not m.get("calls") and not m["needs"]
        ]
        code, said = self.run_tool("update", free[0], "--parent", "")
        self.assertEqual(code, 0, said)
        for argv in (("ready", "--mol=", "--json"), ("ready", "--mol", "", "--json")):
            code, said = self.run_tool(*argv)
            self.assertEqual(code, 1, (argv, said))
            self.assertIn("not known to be whole", said)
            self.assertFalse(said.lstrip().startswith(("[", "{")), (argv, said))

    def test_a_close_takes_no_next_item_while_a_pour_is_held(self):
        """A leaf of a pour cut short, moved from under its root and made to
        wait on an ordinary item: bd's ready gives it only once that item
        closes, so a close of it that goes on to claim the next ready item
        would claim the leaf. While a pour is held, no close takes the
        next: nothing closes, and the leaf stays as it was."""
        out, made = self.cut_at_the_mark()
        free = [
            m["id"] for m in made if m["kind"] == "task" and not m.get("calls") and not m["needs"]
        ]
        leaf = free[0]
        code, said = self.run_tool("update", leaf, "--parent", "")
        self.assertEqual(code, 0, said)
        code, said = self.run_tool("create", "Other")
        self.assertEqual(code, 0, said)
        other = group1("Created issue: (\\S+)", said)
        code, said = self.run_tool("dep", "add", leaf, other)
        self.assertEqual(code, 0, said)
        for flag in ("--claim-next", "--continue", "--suggest-next"):
            code, said = self.run_tool("close", other, flag, "--json")
            self.assertEqual(code, 1, (flag, said))
            self.assertIn("not known to be whole", said)
            self.assertEqual(self.status(other), "open", flag)
        shown = self.ask("show-item", id=leaf)["item"]
        self.assertEqual((shown["status"], shown.get("assignee")), ("open", None), shown)
        # Without it, the close runs.
        code, said = self.run_tool("close", other)
        self.assertEqual(code, 0, said)

    def test_bds_ready_of_one_molecule_gives_nothing_a_held_pour_moved_under_it(self):
        """A step of a pour cut short, moved under another, whole pour's
        root through dotdiw: bd's ready of that molecule would give it, and
        runs not."""
        whole, _, _ = self.whole_pour()
        out, made = self.cut_at_the_mark()
        free = [
            m["id"] for m in made if m["kind"] == "task" and not m.get("calls") and not m["needs"]
        ]
        code, said = self.run_tool("update", free[0], "--parent", whole["moleculeRef"])
        self.assertEqual(code, 0, said)
        code, said = self.run_tool("ready", "--mol", whole["moleculeRef"], "--json")
        self.assertEqual(code, 1, said)
        self.assertIn("not known to be whole", said)
        self.assertIn("while it would give %s" % out["moleculeRef"], said)

    def test_edges_to_the_guard_taken_off_outside_dotdiw_give_nothing_ready(self):
        """The root's and the calling step's edges to the guard taken off
        with bd: bd's own ready would give the pour, and no ready dotdiw
        runs does."""
        out, made = self.cut_at_the_mark()
        guard, root = out["guardRef"], out["moleculeRef"]
        for waiter in [root] + [i["id"] for i in made if i.get("calls")]:
            code, _, err = self.m.beads_quiet(["dep", "remove", waiter, guard], self.repo.path)
            self.assertEqual(code, 0, err)
        steps = [m["id"] for m in made if m["kind"] == "task"]
        for argv in (("ready", "--json"), ("list", "--ready", "--json")):
            self.given_none_of(steps, *argv)

    def test_a_whole_pours_guard_deleted_by_housekeeping_holds_nothing(self):
        """A whole pour's guard, closed, is deleted by dotdiw prune, as by
        any housekeeping of closed issues: its root reads whole, so its work
        is ready as before, and it moves."""
        out, made, guard = self.whole_pour()
        steps = [m["id"] for m in made if m["kind"] == "task"]
        self.assertTrue([s for s in steps if s in self.ready_ids()])
        code, said = self.run_tool("prune", "--pattern", "*", "--force")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.ask("show-item", id=guard)["reason"], "item-not-found")
        self.assertTrue([s for s in steps if s in self.ready_ids()])
        code, said = self.run_tool("tracker", "migrate", "beads", "local")
        self.assertEqual(code, 0, said)

    def test_a_step_of_a_finished_run_reopened_after_housekeeping_closes(self):
        """A whole pour worked to its end, a calling step opened again, and
        the closed root and guard deleted by dotdiw prune: a root the
        tracker no longer lists holds nothing, so the step closes again."""
        out, made, guard = self.whole_pour()
        root = out["moleculeRef"]
        for _ in made:
            for item in made:
                self.run_tool("close", item["id"])
        self.assertEqual(self.status(root), "closed")
        (caller,) = [i["id"] for i in made if i.get("calls")]
        code, said = self.run_tool("reopen", caller)
        self.assertEqual(code, 0, said)
        code, said = self.run_tool("prune", "--pattern", "*", "--force")
        self.assertEqual(code, 0, said)
        listed = [i["id"] for i in self.ask("list-items", scope="all")["items"]]
        self.assertEqual([i for i in (root, guard) if i in listed], [], listed)
        code, said = self.run_tool("close", caller)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.status(caller), "closed")

    def test_a_pour_cut_at_its_guards_close_moves_once_the_guard_closes(self):
        """Stopped at the guard's close, the root marked whole: the guard
        stands open and reads as one, so it holds its run still, and no move
        carries it until dotdiw closes the guard."""
        _, writes = self.pour("publish-campaign")
        out, _ = self.pour("publish-campaign", len(writes))
        self.assertEqual(out["status"], "failed", out)
        guard = out["guardRef"]
        code, said = self.run_tool("tracker", "migrate", "beads", "local")
        self.assertEqual(code, 1, said)
        self.assertIn("not known to have finished: its guard %s" % guard, said)
        code, said = self.run_tool("close", guard)
        self.assertEqual(code, 0, said)
        code, said = self.run_tool("tracker", "migrate", "beads", "local")
        self.assertEqual(code, 0, said)

    def test_a_guard_unclosed_by_a_command_run_as_it_is_is_closed_again(self):
        """A whole pour's guard deferred, a command dotdiw runs as it is: its
        pour reads whole, so dotdiw closes the guard again, and bd gives its
        work again."""
        out, made, guard = self.whole_pour()
        code, said = self.run_tool("defer", guard)
        self.assertEqual(code, 0, said)
        self.assertNotEqual(self.status(guard), "closed")
        code, said = self.run_tool("close", guard)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.status(guard), "closed")
        steps = [m["id"] for m in made if m["kind"] == "task"]
        self.assertTrue([s for s in steps if s in self.ready_ids()])

    def test_nothing_is_put_under_or_tied_to_a_guard(self):
        """No item is made under a guard, by create or by bd's quick create,
        nor moved under one, nor any need written to or from one."""
        out, _ = self.cut_at_the_mark()
        guard = out["guardRef"]
        code, said = self.run_tool("create", "Other")
        self.assertEqual(code, 0, said)
        other = group1("Created issue: (\\S+)", said)
        for words in (
            ("create", "Under the guard", "--parent", guard),
            ("q", "Under the guard", "--parent", guard),
            ("update", other, "--parent", guard),
            ("dep", "add", guard, other),
            ("dep", "add", other, guard),
        ):
            code, said = self.run_tool(*words)
            self.assertEqual(code, 1, (words, said))
            self.assertIn("nothing else writes it", said)
        items = self.ask("list-items", scope="all")["items"]
        self.assertEqual([i["id"] for i in items if i.get("parent") == guard], [])

    @contextlib.contextmanager
    def failing_to_show(self, *ids):
        """The tracker door, a show of any of ids failing as an adapter's
        failure, everything else answered as it is."""
        real = self.m.invoke_tracker

        def door(operation, request):
            if operation == "operation.show-item" and request.get("id") in ids:
                return {
                    "status": "failed",
                    "reason": "adapter-failed",
                    "exitCode": 1,
                    "summary": "The tracker could not be reached.",
                }
            return real(operation, request)

        self.m.invoke_tracker = door
        try:
            yield
        finally:
            self.m.invoke_tracker = real

    def test_a_parent_that_cannot_be_read_takes_no_item(self):
        """A create under a guard whose show fails: the listing says it is a
        guard, and nothing is made; under a parent the tracker cannot show at
        all, nothing is made either, saying why."""
        out, _ = self.cut_at_the_mark()
        guard = out["guardRef"]
        code, said = self.run_tool("create", "Other")
        self.assertEqual(code, 0, said)
        other = group1("Created issue: (\\S+)", said)
        for parent, words in ((guard, "nothing else writes it"), (other, "could not be read")):
            with self.failing_to_show(parent):
                made = self.m.invoke(
                    "operation.name-the-work",
                    {
                        "root": self.repo.path,
                        "tracker": "beads",
                        "title": "Under",
                        "parent": parent,
                    },
                )
            self.assertEqual(made["status"], "failed", made)
            self.assertIn(words, made["summary"])
        items = self.ask("list-items", scope="all")["items"]
        self.assertEqual([i["id"] for i in items if i.get("parent") in (guard, other)], [])

    def test_a_guard_made_before_any_root_holds_nothing(self):
        """Stopped once the guard alone is made: it holds nothing, so bd's
        own ready runs, and the workspace moves."""
        out, _ = self.pour("publish-campaign", 2)
        self.assertEqual(out["status"], "failed", out)
        self.assertIsNone(out.get("moleculeRef"), out)
        code, said = self.run_tool("list", "--ready", "--json")
        self.assertEqual(code, 0, said)
        code, said = self.run_tool("tracker", "migrate", "beads", "local")
        self.assertEqual(code, 0, said)


class Served:
    """dotdiw serve on a free port of the loopback address, in a checkout,
    and a client of it whose messages are built from the descriptor it
    serves."""

    def __init__(self, path, env):
        self.grpc = importlib.import_module("grpc")
        pb = importlib.import_module("google.protobuf.descriptor_pb2")
        pools = importlib.import_module("google.protobuf.descriptor_pool")
        self.factory = importlib.import_module("google.protobuf.message_factory")
        m = load_module("dotdiw_served")
        self.pool = pools.DescriptorPool()
        self.pool.Add(m.grpc_descriptor(pb))
        self.package, self.root = m.GRPC_PACKAGE, path
        self.server = subprocess.Popen(
            [sys.executable, "-I", DOTDIW, "serve", "--address", "127.0.0.1:0"],
            cwd=path,
            env=env,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self.server.stderr is not None
        line = self.server.stderr.readline()
        assert "serving gRPC on 127.0.0.1:" in line, line
        self.channel = self.grpc.insecure_channel(line.strip().rsplit(" ", 1)[1])
        self.method = "/%s.%s/" % (m.GRPC_PACKAGE, m.GRPC_SERVICE)

    def kind(self, name):
        return self.factory.GetMessageClass(
            self.pool.FindMessageTypeByName("%s.%s" % (self.package, name))
        )

    def call(self, method, **fields):
        fields.setdefault("root", self.root)
        rpc = self.channel.unary_unary(
            self.method + method,
            request_serializer=lambda m: m.SerializeToString(),
            response_deserializer=self.kind(method + "Response").FromString,
        )
        return rpc(self.kind(method + "Request")(**fields), timeout=300)

    def code(self, method, **fields):
        try:
            self.call(method, **fields)
        except self.grpc.RpcError as e:
            return e.code(), e.details()
        return self.grpc.StatusCode.OK, ""

    def close(self):
        self.channel.close()
        self.server.terminate()
        self.server.wait(10)
        if self.server.stderr is not None:
            self.server.stderr.close()


@unittest.skipUnless(have_grpc(), "grpcio and protobuf are not installed")
class ServedOverGrpc(unittest.TestCase):
    """dotdiw serve answers POA's projection: a client reads an item with its
    ETag and writes with it; a write on a stale read is ABORTED and writes
    nothing; clients racing to write one item lose no update."""

    def test_review_invalid_choice_show_is_declared_in_its_native_contract(self):
        self.repo.write(
            "invalid-choice.formula.toml",
            RENEWAL_CHOICE.replace('chooser = "human"', 'chooser = "unknown"'),
        )
        shown = self.served.call("ShowFormula", ident="invalid-choice.formula.toml")
        self.assertEqual(shown.reason, "bad-choice")
        with open(os.path.join(HERE, "operation-idl.json"), encoding="utf-8") as fh:
            idl = json.load(fh)
        operation = next(
            o for o in idl["operations"] if o["operationId"] == "operation.show-formula"
        )
        response = next(
            t
            for t in idl["types"]
            if isinstance(t, dict) and t.get("typeId") == operation["responseType"]
        )
        reason = next(f for f in response["fields"] if f["name"] == "reason")
        self.assertIn("bad-choice", reason["valueType"]["values"])

    def test_review_invalid_choice_journey_returns_a_declared_failure_over_grpc(self):
        self.repo.write(
            "invalid-choice.formula.toml",
            RENEWAL_CHOICE.replace('chooser = "human"', 'chooser = "unknown"'),
        )
        shown = self.served.call(
            "FindAHeldProcedure", ask="show", ident="invalid-choice.formula.toml"
        )
        self.assertEqual(shown.reason, "bad-choice")
        self.assertNotEqual(shown.exit_code, 0)

    def test_pick_declarations_and_refusals_are_projected_by_the_live_service(self):
        self.repo.write(
            "review.formula-picks.toml",
            'formula = "review"\n[[steps]]\npick = "Check"\n[[steps]]\npick = "Check"\n'
            '[[steps]]\nid = "draft"\ntitle = "Prepare the reply"\n',
        )
        resolved = self.served.call("FindAHeldProcedure", ask="resolve", ident="review")
        self.assertEqual(resolved.exit_code, 0, resolved)
        self.assertEqual([s.pick for s in resolved.formula.steps], ["Check", "Check", ""])
        self.assertEqual(len({s.id for s in resolved.formula.steps}), 3)
        listed = self.served.call("ListTrackers")
        self.assertEqual(listed.chosen, self.TRACKER)
        capability = next(adapter for adapter in listed.trackers if adapter.name == listed.chosen)
        poured = self.served.call("PourProcedure", ident="review")
        if capability.picks:
            self.assertEqual(poured.exit_code, 0, poured)
            first, second, draft = poured.step_refs
            current = self.served.call("RecordThePick", id=first)
            self.assertTrue(current.pick.eligible, current)
            self.assertEqual([s.item.id for s in current.run.items if s.eligible], [first])
            self.assertEqual([i.id for i in self.run_command("ready", "--json").items], [first])
            settled = self.served.call(
                "RecordThePick", id=first, result="pass", basis=current.pick.basis
            )
            self.assertEqual(settled.pick.state, "passed", settled)
            self.assertEqual([s.item.id for s in settled.run.items if s.eligible], [second])
            first_item = next(s.item for s in settled.run.items if s.item.id == first)
            self.assertEqual(first_item.status, "closed")
            following = self.served.call("RecordThePick", id=second)
            self.assertTrue(following.pick.eligible, following)
            provenance = {
                "evidence": "thread:42",
                "evidence_version": "r1",
                "observed_at": "2026-12-02T04:45:00Z",
            }
            waiting = self.served.call(
                "RecordThePick",
                id=second,
                result="undetermined",
                basis=following.pick.basis,
                **provenance,
            )
            self.assertEqual(waiting.pick.state, "undetermined", waiting)
            for field, expected in provenance.items():
                self.assertEqual(getattr(waiting.pick.report, field), expected)
            self.assertFalse(any(s.eligible for s in waiting.run.items))
            self.assertFalse(self.run_command("ready", "--json").items)
            blocked = self.run_command("close", draft)
            self.assertNotEqual(blocked.exit_code, 0, blocked)
            self.assertFalse(blocked.closed_refs, blocked)
            report = {
                **provenance,
                "id": second,
                "result": "filter-out",
                "basis": waiting.pick.basis,
                "evidence_version": "r2",
            }
            filtered = self.served.call("RecordThePick", **report)
            self.assertEqual(filtered.exit_code, 0, filtered)
            self.assertEqual(
                (filtered.run.disposition, filtered.run.filtered_by), ("not-applicable", second)
            )
            self.assertEqual([p.state for p in filtered.run.picks], ["passed", "filtered"])
            self.assertEqual(
                [r.result for r in filtered.pick.history], ["undetermined", "filter-out"]
            )
            replay = self.served.call("RecordThePick", **report)
            self.assertEqual(replay.exit_code, 0, replay)
            self.assertEqual(replay.pick.history, filtered.pick.history)
            self.assertEqual(self.run_command("show", draft).items[0].status, "open")
        else:
            self.assertNotEqual(self.TRACKER, "local", capability)
            self.assertEqual(poured.reason, "pick-unsupported", poured)
            self.assertEqual(list(self.run_command("list", "--all").items), [])
        self.repo.write("bad.formula-picks.toml", 'formula = "bad"\n[[steps]]\npick = "   "')
        failure = self.served.call("FindAHeldProcedure", ask="show", ident="bad")
        self.assertEqual(failure.reason, "bad-pick", failure)

    TRACKER = "local"

    def setUp(self):
        self.repo = Repo(tracker=self.TRACKER)
        self.addCleanup(self.repo.close)
        code, out = self.repo.dotdiw("init", "--prefix", "demo")
        self.assertEqual(code, 0, out)
        self.served = Served(self.repo.path, self.repo.env)
        self.addCleanup(self.served.close)

    def run_command(self, *argv, etags=()):
        return self.served.call("RunATrackerCommand", arguments=list(argv), etags=list(etags))

    def choice_run_for_client(self):
        poured = self.served.call("PourProcedure", ident="handle-renewal-reply")
        self.assertEqual(poured.exit_code, 0, poured)
        return poured.molecule_ref, poured.step_refs

    def test_a_choice_round_trip_is_held_to_its_preparation_revision(self):
        self.repo.write("renewal.formula.toml", RENEWAL_CHOICE)
        root, (prepare, send, _, _) = self.choice_run_for_client()
        before = self.served.call("RecordTheChoice", id=root)
        self.assertFalse(before.run.choice.prerequisites_met)
        value = self.served.kind("ClaimValue")
        recorded = self.served.call(
            "RecordWhatAStepFound",
            id=prepare,
            values=[value(label="draft-revision", text="wire-r1")],
        )
        self.assertEqual(recorded.exit_code, 0, recorded)
        self.run_command("close", prepare)
        read = self.served.call("RecordTheChoice", id=root)
        self.assertTrue(read.run.choice.prerequisites_met)
        self.assertIn("drafts/wire-r1", read.run.verify_using[0])
        basis = read.run.choice.basis
        selected = self.served.call("RecordTheChoice", id=root, outcome="send", basis=basis)
        self.assertEqual(selected.run.choice.outcome, "send")
        self.assertEqual([s.item.id for s in selected.run.items if s.eligible], [send])
        self.run_command("close", send)
        reopened = self.served.call("RecordTheChoice", id=root, reopen=True, basis=basis)
        self.assertEqual(reopened.run.root, root)
        self.assertFalse(reopened.run.choice.prerequisites_met)
        self.assertNotEqual(reopened.run.choice.basis, basis)
        code, said = self.served.code("RecordTheChoice", id=root, outcome="send", basis=basis)
        self.assertEqual(code, self.served.grpc.StatusCode.ABORTED, said)

    def test_a_write_on_a_stale_read_is_aborted_and_writes_nothing(self):
        made = self.served.call("StartNamedWork", title="Count the plot", quiet=True)
        ident, first = made.work_ref, made.item.etag
        shown = self.run_command("show", ident).items
        self.assertEqual([(i.id, i.etag) for i in shown], [(ident, first)])
        wrote = self.run_command("update", ident, "--title", "Count the north plot", etags=[first])
        self.assertEqual(wrote.exit_code, 0, wrote)
        second = self.run_command("show", ident).items[0].etag
        self.assertNotEqual(second, first)
        code, said = self.served.code(
            "RunATrackerCommand",
            arguments=["update", ident, "--title", "Count the south plot"],
            etags=[first],
        )
        self.assertEqual(code, self.served.grpc.StatusCode.ABORTED, said)
        self.assertIn("changed since it was read", said)
        after = self.run_command("show", ident).items[0]
        self.assertEqual((after.title, after.etag), ("Count the north plot", second))
        closed = self.run_command("close", ident, etags=[second])
        self.assertEqual(list(closed.closed_refs), [ident], closed)

    def test_what_is_not_a_request_is_refused_as_such(self):
        made = self.served.call("StartNamedWork", title="Count the plot", quiet=True)
        invalid = self.served.grpc.StatusCode.INVALID_ARGUMENT
        code, said = self.served.code(
            "RunATrackerCommand", arguments=["close", made.work_ref], etags=["nonsense"]
        )
        self.assertEqual(code, invalid, said)
        code, said = self.served.code("RunATrackerCommand", root="", arguments=["list"])
        self.assertEqual((code, said), (invalid, "RunATrackerCommand: root is required."))
        rpc = self.served.channel.unary_unary(
            self.served.method + "ShowItem",
            request_serializer=lambda m: m,
            response_deserializer=lambda b: b,
        )
        with self.assertRaises(self.served.grpc.RpcError) as raised:
            rpc(b"", timeout=60)
        self.assertEqual(raised.exception.code(), self.served.grpc.StatusCode.UNIMPLEMENTED)

    def counted(self):
        """A step of a run whose claim has one slot, n, and the call that
        records a text for it."""
        self.repo.write("count.formula.toml", COUNTED)
        p = subprocess.run(
            [sys.executable, "-I", DOTDIW, "formula", "pour", "count-the-plot", "--json"],
            cwd=self.repo.path,
            env=self.repo.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        step, value = json.loads(p.stdout)["stepIds"][0], self.served.kind("ClaimValue")
        return step, lambda text: self.served.call(
            "RecordWhatAStepFound", id=step, values=[value(label="n", text=text)]
        )

    def test_an_empty_text_in_a_value_is_given(self):
        """proto3 cannot tell empty text from text not given, but a value
        cannot lack its text: an empty one is given, and removes the value,
        as on the command line."""
        step, record = self.counted()
        for text, held in (("1", [("n", "1")]), ("", [])):
            found = record(text)
            self.assertEqual(found.exit_code, 0, found)
            shown = self.run_command("show", step).items[0]
            self.assertEqual([(v.label, v.text) for v in shown.values], held)

    def test_clients_racing_to_write_one_item_lose_no_update(self):
        """Each client reads the count, writes one more with the ETag it read,
        and reads again on ABORTED: the count is every write that took."""
        ident = self.served.call("StartNamedWork", title="count 0", quiet=True).work_ref
        clients, each, aborted, errors = 6, 5, [], []

        def client():
            done = 0
            while done < each:
                item = self.run_command("show", ident).items[0]
                n = int(item.title.split()[1])
                try:
                    self.run_command(
                        "update", ident, "--title", "count %d" % (n + 1), etags=[item.etag]
                    )
                except self.served.grpc.RpcError as e:
                    if e.code() != self.served.grpc.StatusCode.ABORTED:
                        errors.append(e.details())
                        return
                    aborted.append(n)
                    continue
                done += 1

        threads = [threading.Thread(target=client) for _ in range(clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(
            self.run_command("show", ident).items[0].title, "count %d" % (clients * each)
        )


@unittest.skipUnless(have_grpc(), "grpcio and protobuf are not installed")
class AServedRequestStartsWhenAsked(unittest.TestCase):
    """A served request's start, as the witness log records it, is when the
    server began to answer it, and not when the server started: the time
    from it to what the request surfaced is that request's own."""

    def test_each_request_is_timed_from_its_own_start(self):
        repo = Repo(tracker="local")
        self.addCleanup(repo.close)
        code, out = repo.dotdiw("init", "--prefix", "demo")
        self.assertEqual(code, 0, out)
        served = Served(repo.path, dict(repo.env, DOTDIW_WITNESS="1"))
        self.addCleanup(served.close)
        started = []
        for title in ("Count the plot", "Count the north plot"):
            asked = datetime.datetime.now(datetime.UTC)
            made = served.call("StartNamedWork", title=title, quiet=True)
            with open(os.path.join(repo.workspace(), "witness.jsonl"), encoding="utf-8") as fh:
                named = [
                    e
                    for e in map(json.loads, fh)
                    if e["label"] == "work_named" and e["workId"] == made.work_ref
                ]
            self.assertEqual(len(named), 1, named)
            at = datetime.datetime.strptime(named[0]["startedAt"], "%Y-%m-%dT%H:%M:%S.%fZ")
            self.assertGreaterEqual(at.replace(tzinfo=datetime.UTC), asked, named[0])
            started.append(named[0]["startedAt"])
        self.assertNotEqual(started[0], started[1])


@unittest.skipUnless(have_grpc(), "grpcio and protobuf are not installed")
class AServerForksQuietly(unittest.TestCase):
    """dotdiw's children run git or bd at once and never use gRPC, so gRPC's
    fork handlers have nothing to do for them: a server answering, several
    at once, requests that fork writes nothing of it to its stderr, which no
    one may be reading -- a pipe there, once full, would stop the server."""

    def test_requests_that_fork_at_once_leave_stderr_quiet(self):
        repo = Repo(tracker="local")
        self.addCleanup(repo.close)
        code, out = repo.dotdiw("init", "--prefix", "demo")
        self.assertEqual(code, 0, out)
        served = Served(repo.path, repo.env)
        self.addCleanup(served.close)

        def ask():  # a check runs git for what it checks, each time
            for _ in range(3):
                served.call("DescribeAndCheck", mode="check")

        threads = [threading.Thread(target=ask) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        served.server.terminate()
        served.server.wait(10)
        assert served.server.stderr is not None
        self.assertNotIn("fork", served.server.stderr.read())


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
@unittest.skipUnless(have_grpc(), "grpcio and protobuf are not installed")
class ServedOverGrpcUnderBeads(ServedOverGrpc):
    """The same, through the pass-through: without a terminal, show and list
    are read as records, each item with its ETag."""

    TRACKER = "beads"

    def choice_run_for_client(self):
        refused = self.served.call("PourProcedure", ident="handle-renewal-reply")
        self.assertEqual((refused.exit_code, refused.reason), (1, "choice-unsupported"), refused)
        self.assertFalse(refused.molecule_ref or refused.step_refs, refused)
        writer = load_module("historical_beads_grpc_pour")
        existing = historical_beads_pour(
            writer, self.repo, "operation.pour-procedure", ident="handle-renewal-reply"
        )
        self.assertEqual(existing["status"], "completed", existing)
        return existing["moleculeRef"], existing["stepRefs"]

    def test_a_client_never_has_a_terminal(self):
        """A request over gRPC that says a terminal is there is answered as
        one without: the tracker runs quietly, its output in the answer."""
        out = self.run_command("count")
        said = self.served.call("RunATrackerCommand", arguments=["count"], terminal=True)
        self.assertEqual((said.exit_code, said.output), (0, out.output))
        self.assertTrue(said.output.strip(), said)

    def test_clients_racing_to_write_one_item_lose_no_update(self):
        ident = self.served.call("StartNamedWork", title="count 0", quiet=True).work_ref
        item = self.run_command("show", ident).items[0]
        self.run_command("update", ident, "--title", "count 1", etags=[item.etag])
        code, said = self.served.code(
            "RunATrackerCommand",
            arguments=["update", ident, "--title", "count 1"],
            etags=[item.etag],
        )
        self.assertEqual(code, self.served.grpc.StatusCode.ABORTED, said)
        self.assertEqual(self.run_command("show", ident).items[0].title, "count 1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
