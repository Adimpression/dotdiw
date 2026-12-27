#!/usr/bin/env python3
"""Does every adapter present answer the tracker interface the same way?

The scenario that defines an adapter lives in dotdiw, as the helper of
check-tracker that `dotdiw tracker check <name>` runs: open, describe,
create, need, show, list, ready, the blocked close, the close, update,
a composed pour, claims, choices, picks and comments, one result per operation.
These tests run it through the
door against every adapter present on this machine -- local always, beads
when bd is on PATH, jira against the stub in test_jira.py -- and then move a
workspace between each ordered pair of them and back, holding titles,
kinds, statuses, reasons, parents and needs across the move, with the source
unchanged and a second run moving nothing.

    python3 -I test_tracker.py
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
DOTDIW = os.path.join(HERE, "dotdiw")
sys.path.insert(0, HERE)
import test_jira  # noqa: E402  the stub Jira, so that jira counts as present


def load_module(name, path=DOTDIW):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def have_bd():
    return shutil.which("bd") is not None


def uses(*binaries):
    """Mark a test class or a test with the binaries it runs beyond Python and
    git -- "bd", "poa" -- which say the suite it is in (suites.py)."""

    def mark(obj):
        obj.uses = frozenset(binaries)
        return obj

    return mark


class Present:
    """A home with every adapter present installed, a stub Jira up, and a
    repository keyed to a workspace under that home; dotdiw loaded once."""

    def __init__(self, jira_stub=None):
        self.home = tempfile.mkdtemp(prefix="dotdiw-tracker-home-")
        self.site = test_jira.Site(jira_stub)
        os.makedirs(os.path.join(self.home, ".dotdiw", "trackers"))
        shutil.copy(test_jira.ADAPTER, os.path.join(self.home, ".dotdiw", "trackers", "jira.py"))
        self.before = {
            k: os.environ.get(k)
            for k in (
                "HOME",
                "JIRA_SITE",
                "JIRA_EMAIL",
                "JIRA_API_TOKEN",
                "JIRA_CHECK_PROJECT",
                "JIRA_PROJECT",
                "BEADS_DIR",
                "DOTDIW_TRACKER",
            )
        }
        # The project a move onto jira writes into: a hosted tracker opens no
        # store without a project named, by prefix or by this.
        os.environ.update(
            HOME=self.home,
            JIRA_SITE=self.site.url,
            JIRA_EMAIL="tester@example.invalid",
            JIRA_API_TOKEN=test_jira.TOKEN,
            JIRA_CHECK_PROJECT="CHK",
            JIRA_PROJECT="MV",
        )
        for k in ("BEADS_DIR", "DOTDIW_TRACKER"):
            os.environ.pop(k, None)
        self.m = load_module("dotdiw_for_trackers")
        self.names = ["local"] + (["beads"] if have_bd() else []) + ["jira"]
        for name in self.names:
            if name not in self.m.TRACKERS:
                self.m.load_tracker(name)
        self.repo = tempfile.mkdtemp(prefix="dotdiw-tracker-repo-")
        for args in (
            ["init", "-q", "."],
            ["config", "user.email", "t@example.invalid"],
            ["config", "user.name", "Test"],
            ["config", "beads.role", "maintainer"],
            ["config", "--local", "dotdiw.workspace", "t" * 16],
        ):
            subprocess.run(["git"] + args, cwd=self.repo, capture_output=True)
        os.makedirs(os.path.join(self.home, ".dotdiw", "t" * 16))

    def close(self):
        self.site.close()
        for k, v in self.before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.repo, ignore_errors=True)

    def ask(self, tracker, operation, **request):
        return self.m.invoke_tracker(
            "operation." + operation, dict(request, root=self.repo, tracker=tracker)
        )


@uses("bd")
class EveryAdapterPresent(unittest.TestCase):
    """The scenario, through the door, against each adapter here."""

    present: Present
    stub: test_jira.StubPropertyTasks

    @classmethod
    def setUpClass(cls):
        cls.stub = test_jira.StubPropertyTasks(auto_settle=True)
        cls.present = Present(cls.stub)

    @classmethod
    def tearDownClass(cls):
        cls.present.close()

    def test_conformance_rejects_an_adapter_that_ignores_the_claim_guard(self):
        m = self.present.m
        operations = m.TRACKERS["local"]["operations"]
        record_values = operations["operation.record-values"]

        def ignores_guard(request):
            return record_values({k: v for k, v in request.items() if k != "requireOpen"})

        with mock.patch.dict(operations, {"operation.record-values": ignores_guard}):
            report = m.invoke(
                "operation.check-tracker", {"root": self.present.repo, "name": "local"}
            )
        failed = [r for r in report["results"] if r["status"] == "fail"]
        self.assertEqual([r["operation"] for r in failed], ["operation.record-values"], failed)
        self.assertIn("requireOpen", failed[0]["detail"])

    def test_conformance_rejects_a_later_task_as_published_evidence(self):
        m = self.present.m
        operations = m.TRACKERS["local"]["operations"]
        list_items = operations["operation.list-items"]

        def includes_later_items(request):
            answer = list_items(request)
            if answer.get("publishedStepIds"):
                answer["publishedStepIds"] = [item["id"] for item in answer["items"]]
            return answer

        with mock.patch.dict(operations, {"operation.list-items": includes_later_items}):
            report = m.invoke(
                "operation.check-tracker", {"root": self.present.repo, "name": "local"}
            )
        failed = [r for r in report["results"] if r["status"] == "fail"]
        self.assertEqual([r["operation"] for r in failed], ["operation.list-items"], failed)
        self.assertIn("publishedStepIds", failed[0]["detail"])

    def test_conformance_requires_the_allocation_of_each_published_role(self):
        m = self.present.m
        operations = m.TRACKERS["local"]["operations"]
        list_items = operations["operation.list-items"]

        def loses_allocation(request):
            answer = list_items(request)
            if published := answer.get("publishedStepIds"):
                for item in answer["items"]:
                    if item["id"] == published[0]:
                        item.pop("allocationIdentity")
            return answer

        with mock.patch.dict(operations, {"operation.list-items": loses_allocation}):
            report = m.invoke(
                "operation.check-tracker", {"root": self.present.repo, "name": "local"}
            )
        failed = [r for r in report["results"] if r["status"] == "fail"]
        self.assertEqual([r["operation"] for r in failed], ["operation.list-items"], failed)
        self.assertIn("same allocation as its exact read", failed[0]["detail"])

    def test_publication_preflight_must_match_the_advertised_capability(self):
        m = self.present.m
        local = m.TRACKERS["local"]
        operations = local["operations"]
        describe = operations["operation.describe-tracker"]
        request = {"root": self.present.repo, "name": "local"}

        def unsupported(fields):
            answer = describe(fields)
            answer["info"]["extras"] = ["upgrade"]
            return answer

        with mock.patch.dict(local, {"extras": {"upgrade": local["extras"]["upgrade"]}}):
            report = m.invoke("operation.check-tracker", request)
            failures = {
                row["operation"]: row.get("detail")
                for row in report["results"]
                if row["status"] == "fail"
            }
            self.assertIn("publish-migrated-run", failures["operation.describe-tracker"])
            with mock.patch.dict(operations, {"operation.describe-tracker": unsupported}):
                report = m.invoke("operation.check-tracker", request)
                self.assertEqual(report["status"], "completed", report)

    def test_the_scenario_passes_on_every_adapter(self):
        m = self.present.m
        projects: set[str] = set()
        handle = self.stub.handle

        def observe_allocations(method, path, query, body):
            if method == "POST" and path == "/rest/api/3/issue":
                projects.add(body["fields"]["project"]["key"])
            return handle(method, path, query, body)

        self.enterContext(mock.patch.object(self.stub, "handle", observe_allocations))
        for name in self.present.names:
            with self.subTest(adapter=name):
                out = m.invoke("operation.check-tracker", {"root": self.present.repo, "name": name})
                self.assertEqual(out["status"], "completed", out["summary"])
                self.assertEqual(
                    [r["operation"] for r in out["results"]],
                    sorted(
                        m.TRACKER_DOOR,
                        key=lambda op: [
                            "operation.open-tracker",
                            "operation.describe-tracker",
                            "operation.create-item",
                            "operation.add-need",
                            "operation.show-item",
                            "operation.ready-items",
                            "operation.close-item",
                            "operation.list-items",
                            "operation.update-item",
                            "operation.pour-steps",
                            "operation.record-values",
                            "operation.record-choice",
                            "operation.record-pick",
                            "operation.write-item-message",
                            "operation.read-item-messages",
                        ].index(op),
                    ),
                )
                for r in out["results"]:
                    with self.subTest(adapter=name, operation=r["operation"]):
                        self.assertEqual(r["status"], "pass", r.get("detail"))
        # Jira's check filled its declared project and nothing else.
        self.assertEqual(projects, {"CHK"})
        self.assertFalse(
            any(
                job["name"].startswith("dotdiw.pick-terminal.") for job in self.stub.tasks.values()
            ),
            "Jira v5 conformance must leave unsupported picks unwritten",
        )

    def test_the_scenario_says_what_fails(self):
        """The scenario is only a proof if it fails on an adapter that drops a
        rule: one that closes a blocked item is named at close-item."""
        m = self.present.m
        lax = {
            "info": {
                "name": "lax",
                "version": "0",
                "interface": 4,
                "origin": "shipped",
                "checkTarget": "lax",
            },
            "operations": dict(m.TRACKERS["local"]["operations"]),
            "extras": {},
            "store": m.TRACKERS["local"]["store"],
        }
        real_close = lax["operations"]["operation.close-item"]
        real_describe = lax["operations"]["operation.describe-tracker"]

        def describes_supported_operations(request):
            out = real_describe(request)
            return dict(out, info=dict(out["info"], extras=[]))

        def closes_anything(request):
            out = real_close(request)
            if out["status"] == "blocked":
                return {
                    "status": "completed",
                    "summary": "closed anyway",
                    "closedIds": [request["id"]],
                    "exitCode": 0,
                }
            return out

        lax["operations"]["operation.close-item"] = closes_anything
        lax["operations"]["operation.describe-tracker"] = describes_supported_operations
        m.register_tracker("lax", lax)
        self.addCleanup(m.TRACKERS.pop, "lax", None)
        out = m.invoke("operation.check-tracker", {"root": self.present.repo, "name": "lax"})
        self.assertEqual(out["status"], "failed")
        failed = [r["operation"] for r in out["results"] if r["status"] != "pass"]
        self.assertEqual(failed[0], "operation.close-item", out)
        self.assertIn("refused while an open need exists", out["summary"])


class Memory:
    """A tracker in memory, in the registry's shape, that gives ids of its own,
    refuses a write when told to, and remembers every write it took."""

    def __init__(self, name):
        self.name = name
        self.items = {}
        self.refuse = {}  # (operation, title) -> how many times
        self.kill = set()  # titles whose create dies with the process
        self.writes = []

    def add(self, title, status="open", needs=(), parent=None, reason=None):
        ident = "%s-%d" % (self.name, len(self.items) + 1)
        self.items[ident] = {
            "id": ident,
            "title": title,
            "kind": "task",
            "status": status,
            "priority": 2,
            "parent": parent,
            "reason": reason,
            "needs": list(needs),
        }
        return ident

    def named(self, title):
        return next(i for i in self.items.values() if i["title"] == title)

    def refused(self, operation, title):
        if self.refuse.get((operation, title), 0) > 0:
            self.refuse[(operation, title)] -= 1
            return {"status": "failed", "exitCode": 1, "summary": "told to refuse %s" % title}
        return None

    def table(self):
        def open_tracker(request):
            return {"status": "completed", "summary": "open", "created": False, "exitCode": 0}

        def describe(request):
            return {
                "status": "completed",
                "summary": "memory",
                "info": {"name": self.name, "version": "0", "interface": 4, "origin": "loaded"},
                "exitCode": 0,
            }

        def create(request):
            title = request["title"]
            if title in self.kill:
                raise Killed(title)
            no = self.refused("create", title)
            if no:
                return no
            ident = self.add(title, parent=request.get("parent"))
            self.writes.append(("create", title))
            return {"status": "completed", "summary": "made", "item": self.items[ident]}

        def need(request):
            item = self.items[request["id"]]
            no = self.refused("need", item["title"])
            if no:
                return no
            if request["needs"] not in item["needs"]:
                item["needs"].append(request["needs"])
            self.writes.append(("need", item["title"]))
            return {
                "status": "completed",
                "summary": "linked",
                "edge": {"id": request["id"], "needs": request["needs"]},
            }

        def update(request):
            item = self.items[request["id"]]
            no = self.refused("update", item["title"])
            if no:
                return no
            item["status"] = request.get("status") or item["status"]
            self.writes.append(("update", item["title"]))
            return {"status": "completed", "summary": "updated", "item": item}

        def close(request):
            item = self.items[request["id"]]
            no = self.refused("close", item["title"])
            if no:
                return no
            if item["status"] == "closed":
                return {"status": "completed", "summary": "already", "item": item, "closedIds": []}
            blocked = [n for n in item["needs"] if self.items[n]["status"] != "closed"]
            blocked += [
                i["id"]
                for i in self.items.values()
                if i["parent"] == item["id"] and i["status"] != "closed"
            ]
            if blocked:
                return {
                    "status": "blocked",
                    "reason": "blocked",
                    "blockedBy": blocked,
                    "exitCode": 1,
                    "summary": "%s is blocked by %s." % (item["id"], ", ".join(blocked)),
                }
            item["status"], item["reason"] = "closed", request.get("closeReason")
            self.writes.append(("close", item["title"]))
            return {
                "status": "completed",
                "summary": "closed",
                "item": item,
                "closedIds": [item["id"]],
            }

        def show(request):
            return {"status": "completed", "summary": "x", "item": self.items[request["id"]]}

        def listing(request):
            return {"status": "completed", "summary": "x", "items": list(self.items.values())}

        def record_values(request):
            item = self.items[request["id"]]
            item["values"] = list(request["values"])
            return {"status": "completed", "summary": "recorded", "item": item}

        def pour(request):
            return {"status": "failed", "reason": "no-steps", "exitCode": 1, "summary": "none"}

        return {
            "info": {
                "name": self.name,
                "version": "0",
                "interface": 4,
                "origin": "loaded",
                "checkTarget": "scratch",
            },
            "operations": {
                "operation.open-tracker": open_tracker,
                "operation.describe-tracker": describe,
                "operation.create-item": create,
                "operation.add-need": need,
                "operation.pour-steps": pour,
                "operation.close-item": close,
                "operation.show-item": show,
                "operation.list-items": listing,
                "operation.update-item": update,
                "operation.ready-items": listing,
                "operation.record-values": record_values,
            },
            "extras": {},
        }


class Killed(BaseException):
    """The process dying: not an adapter's failure, nothing catches it."""


class AnInterruptedMove(unittest.TestCase):
    """A move that a target refused part of says so and keeps what was
    written, and the next run finishes every phase of it, nothing twice."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dotdiw-resume-home-")
        self.repo = tempfile.mkdtemp(prefix="dotdiw-resume-repo-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.addCleanup(shutil.rmtree, self.repo, True)
        before = {k: os.environ.get(k) for k in ("HOME", "DOTDIW_TRACKER")}

        def restore():
            for k, v in before.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        os.environ["HOME"] = self.home
        os.environ.pop("DOTDIW_TRACKER", None)
        for args in (["init", "-q", "."], ["config", "--local", "dotdiw.workspace", "m" * 16]):
            subprocess.run(["git"] + args, cwd=self.repo, capture_output=True)
        self.ws = os.path.join(self.home, ".dotdiw", "m" * 16)
        os.makedirs(self.ws)
        self.m = load_module("dotdiw_for_moves")
        self.src, self.dst = Memory("src"), Memory("dst")
        self.m.register_tracker("src", self.src.table())
        self.m.register_tracker("dst", self.dst.table())

    def move(self):
        return self.m.invoke(
            "operation.migrate-workspace",
            {"root": self.repo, "fromTracker": "src", "toTracker": "dst"},
        )

    def needs_of(self, title):
        return sorted(self.dst.items[n]["title"] for n in self.dst.named(title)["needs"])

    def test_a_refused_item_leaves_the_earlier_ones_to_be_finished(self):
        """A needs B and is in progress; B is refused once. The retry writes
        B, and A's need and status, which the first run never reached."""
        b = self.src.add("B")
        a = self.src.add("A", status="in_progress", needs=[b])
        self.src.items = {a: self.src.items[a], b: self.src.items[b]}  # A goes first
        self.dst.refuse[("create", "B")] = 1
        first = self.move()
        self.assertEqual((first["status"], first["reason"]), ("failed", "item-refused"), first)
        self.assertEqual(first["exitCode"], 1)
        self.assertEqual(first["moved"], 1)
        self.assertEqual(self.dst.named("A")["status"], "open")
        second = self.move()
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual((second["moved"], second["resumed"]), (1, 1))
        self.assertEqual(self.dst.named("A")["status"], "in_progress")
        self.assertEqual(self.needs_of("A"), ["B"])

    def test_a_refused_need_is_reported_and_written_by_the_next_run(self):
        b = self.src.add("B")
        a = self.src.add("A", needs=[b])
        self.dst.refuse[("need", "A")] = 1
        first = self.move()
        self.assertEqual((first["status"], first["reason"]), ("failed", "item-refused"), first)
        self.assertEqual(first["exitCode"], 1)
        self.assertIn("the need of %s on %s" % (a, b), first["summary"])
        self.assertEqual(self.needs_of("A"), [], "the need is missing, and the move says so")
        second = self.move()
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual((second["moved"], second["resumed"]), (0, 2))
        self.assertEqual(self.needs_of("A"), ["B"])

    def test_a_refused_status_is_reported_and_written_by_the_next_run(self):
        self.src.add("A", status="in_progress")
        self.dst.refuse[("update", "A")] = 1
        first = self.move()
        self.assertEqual((first["status"], first["reason"]), ("failed", "item-refused"), first)
        self.assertEqual(self.dst.named("A")["status"], "open")
        self.assertEqual(self.move()["status"], "completed")
        self.assertEqual(self.dst.named("A")["status"], "in_progress")

    def test_a_refused_close_is_reported_and_written_by_the_next_run(self):
        self.src.add("A", status="closed", reason="shipped")
        self.dst.refuse[("close", "A")] = 1
        first = self.move()
        self.assertEqual((first["status"], first["reason"]), ("failed", "item-refused"), first)
        self.assertEqual(self.dst.named("A")["status"], "open")
        self.assertEqual(self.move()["status"], "completed")
        self.assertEqual(
            (self.dst.named("A")["status"], self.dst.named("A")["reason"]), ("closed", "shipped")
        )

    def test_a_close_that_stays_blocked_is_not_a_completed_move(self):
        """Closed in the source with a need still open, which a target that
        holds to the rule will not close: the move says which, and why."""
        b = self.src.add("B")
        a = self.src.add("A", status="closed", reason="forced", needs=[b])
        first = self.move()
        self.assertEqual((first["status"], first["reason"]), ("failed", "item-refused"), first)
        self.assertIn("the close of %s" % a, first["summary"])
        self.assertIn("is blocked by", first["summary"])
        self.assertEqual(self.dst.named("A")["status"], "open")
        self.dst.named("B")["status"] = "closed"  # the worker closes it there
        self.assertEqual(self.move()["status"], "completed")
        self.assertEqual(self.dst.named("A")["status"], "closed")

    def test_a_finished_move_writes_nothing_again(self):
        b = self.src.add("B")
        self.src.add("A", status="in_progress", needs=[b])
        self.src.add("C", status="closed", reason="done")
        self.assertEqual(self.move()["status"], "completed")
        writes = list(self.dst.writes)
        again = self.move()
        self.assertEqual((again["status"], again["moved"], again["resumed"]), ("completed", 0, 0))
        self.assertEqual(self.dst.writes, writes)

    def test_the_mapping_is_saved_as_each_item_is_made(self):
        """The process dies between two creates: the next run does not make
        the first one twice."""
        self.src.add("A")
        self.src.add("B")
        self.dst.kill = {"B"}
        with self.assertRaises(Killed):
            self.move()
        self.assertEqual([i["title"] for i in self.dst.items.values()], ["A"])
        self.dst.kill = set()
        self.assertEqual(self.move()["status"], "completed")
        self.assertEqual(sorted(i["title"] for i in self.dst.items.values()), ["A", "B"])

    def test_a_run_that_only_finishes_says_so(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.m.show_migrate(
                {},
                {
                    "status": "completed",
                    "summary": "Finished 2 items an earlier run left from src to dst.",
                    "moved": 0,
                    "resumed": 2,
                },
            )
        self.assertEqual(
            buffer.getvalue(), "\u2713 Finished 2 items an earlier run left from src to dst.\n"
        )


class AMoveShowsEachItemItMakes(unittest.TestCase):
    """A tracker's listing need not carry an item's description or the means
    to prove it, so a move shows each item it makes, and writes both as
    shown."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dotdiw-shown-home-")
        self.repo = tempfile.mkdtemp(prefix="dotdiw-shown-repo-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.addCleanup(shutil.rmtree, self.repo, True)
        before = {k: os.environ.get(k) for k in ("HOME", "DOTDIW_TRACKER")}

        def restore():
            for k, v in before.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        os.environ["HOME"] = self.home
        os.environ.pop("DOTDIW_TRACKER", None)
        for args in (["init", "-q", "."], ["config", "--local", "dotdiw.workspace", "s" * 16]):
            subprocess.run(["git"] + args, cwd=self.repo, capture_output=True)
        os.makedirs(os.path.join(self.home, ".dotdiw", "s" * 16))
        self.m = load_module("dotdiw_for_shown_moves")
        self.src, self.dst = Memory("src"), Memory("dst")
        source, target = self.src.table(), self.dst.table()
        listed = source["operations"]["operation.list-items"]
        create = target["operations"]["operation.create-item"]
        self.asked: list[dict[str, object]] = []

        def brief(request):
            out = listed(request)
            kept = [
                {k: v for k, v in i.items() if k not in ("description", "verifyUsing")}
                for i in out["items"]
            ]
            return dict(out, items=kept)

        def created(request):
            self.asked.append(dict(request))
            return create(request)

        source["operations"]["operation.list-items"] = brief
        target["operations"]["operation.create-item"] = created
        self.m.register_tracker("src", source)
        self.m.register_tracker("dst", target)

    def test_the_description_and_the_means_move_as_shown(self):
        made = self.src.add("Count the plot")
        self.src.items[made].update(description="Count it.", verifyUsing=["run:make check"])
        moved = self.m.invoke(
            "operation.migrate-workspace",
            {"root": self.repo, "fromTracker": "src", "toTracker": "dst"},
        )
        self.assertEqual(moved["status"], "completed", moved)
        self.assertEqual(
            [(r["title"], r.get("description"), r.get("verifyUsing")) for r in self.asked],
            [("Count the plot", "Count it.", ["run:make check"])],
        )


@uses("bd")
class MovingBetweenAdapters(unittest.TestCase):
    """A workspace's work moves from each adapter present to each other one
    with everything intact, the source unchanged, and nothing twice."""

    present: Present

    @classmethod
    def setUpClass(cls):
        cls.present = Present()

    @classmethod
    def tearDownClass(cls):
        cls.present.close()

    def fill(self, tracker):
        """A few items with everything the records carry, in one adapter."""

        def ask(op, **r):
            return self.present.ask(tracker, op, **r)

        self.assertEqual(ask("open-tracker", prefix="mv")["status"], "completed")
        a = ask("create-item", title="Alpha", priority=1)["item"]["id"]
        b = ask("create-item", title="Beta", parent=a)["item"]["id"]
        c = ask("create-item", title="Gamma", priority=3)["item"]["id"]
        self.assertEqual(ask("add-need", id=c, needs=b)["status"], "completed")
        poured = ask(
            "pour-steps",
            formulaRef="mol-mv",
            title="mol-mv",
            steps=[{"id": "x", "title": "Step X"}, {"id": "y", "title": "Step Y", "needs": ["x"]}],
            description=self.POURED,
            verifyUsing=self.MEANS,
        )
        self.assertEqual(poured["status"], "completed", poured)
        self.assertEqual(
            ask("create-item", title="Delta", description=self.DESCRIBED)["status"], "completed"
        )
        self.assertEqual(
            ask("create-item", title="Epsilon", description="Moved once.", verifyUsing=self.MEANS)[
                "status"
            ],
            "completed",
        )
        self.assertEqual(ask("close-item", id=b, closeReason="beta done")["status"], "completed")
        self.assertEqual(ask("update-item", id=c, status="in_progress")["status"], "completed")
        self.assertEqual(
            ask("close-item", id=poured["stepIds"][0], closeReason="x done")["status"], "completed"
        )
        return ask("list-items", scope="all")["items"]

    # A root's description and means, a description that reads like the means,
    # and an item a move carried them to: each arrives exactly as given.
    POURED = "Verify using:\n- a line of the formula's description"
    DESCRIBED = "Verify using:\n- a line of this description, not a means"
    MEANS = ["run:make check", "https://example.invalid/runs/1"]

    def carried(self, tracker, items):
        """Each item's description and means, keyed by title, as show-item gives
        them: list-items need not carry either."""
        out = {}
        for i in items:
            item = self.present.ask(tracker, "show-item", id=i["id"])["item"]
            out[i["title"]] = (item.get("description"), list(item.get("verifyUsing") or []))
        return out

    @staticmethod
    def shape(items):
        """What a move must keep, keyed by title: status, reason, the parent's
        title and the needs' titles. A root moves as a task, which
        question.how-migrate-copies-a-root leaves open."""
        title = {i["id"]: i["title"] for i in items}
        return {
            i["title"]: (
                i["status"],
                i.get("reason"),
                title.get(i.get("parent")),
                sorted(title[n] for n in i["needs"] if n in title),
            )
            for i in items
        }

    def test_every_pair_and_back(self):
        m, present = self.present.m, self.present
        for src in present.names:
            for dst in present.names:
                if src == dst:
                    continue
                with self.subTest(move="%s to %s" % (src, dst)):
                    home = tempfile.mkdtemp(prefix="dotdiw-move-")
                    shutil.copytree(
                        os.path.join(present.home, ".dotdiw", "trackers"),
                        os.path.join(home, ".dotdiw", "trackers"),
                    )
                    os.makedirs(os.path.join(home, ".dotdiw", "t" * 16))
                    os.environ["HOME"] = home
                    try:
                        before = self.fill(src)
                        moved = m.invoke(
                            "operation.migrate-workspace",
                            {"root": present.repo, "fromTracker": src, "toTracker": dst},
                        )
                        self.assertEqual(moved["status"], "completed", moved["summary"])
                        self.assertEqual(moved["moved"], len(before))
                        after = present.ask(dst, "list-items", scope="all")["items"]
                        self.assertEqual(self.shape(after), self.shape(before))
                        self.assertEqual(
                            {i["kind"] for i in after}, {"task"}, "a root moves as a task"
                        )
                        given = self.carried(src, before)
                        self.assertEqual(given["mol-mv"], (self.POURED, self.MEANS))
                        self.assertEqual(given["Delta"], (self.DESCRIBED, []))
                        self.assertEqual(given["Epsilon"], ("Moved once.", self.MEANS))
                        self.assertEqual(
                            self.carried(dst, after),
                            given,
                            "a root's description and means arrive with it, as a task's",
                        )
                        onward = [n for n in present.names if n not in (src, dst)]
                        if onward:
                            again_out = m.invoke(
                                "operation.migrate-workspace",
                                {"root": present.repo, "fromTracker": dst, "toTracker": onward[0]},
                            )
                            self.assertEqual(again_out["status"], "completed", again_out["summary"])
                            onto = present.ask(onward[0], "list-items", scope="all")["items"]
                            self.assertEqual(
                                self.carried(onward[0], onto),
                                given,
                                "a second move carries them again, %s to %s" % (dst, onward[0]),
                            )
                        self.assertEqual(
                            present.ask(src, "list-items", scope="all")["items"],
                            before,
                            "the source is unchanged",
                        )
                        if dst == "local":
                            self.assertEqual(moved["mapped"], 0, "local keeps every id")
                            self.assertEqual({i["id"] for i in after}, {i["id"] for i in before})
                        else:
                            self.assertEqual(
                                moved["mapped"], len(before), "%s assigns its own ids" % dst
                            )
                        again = m.invoke(
                            "operation.migrate-workspace",
                            {"root": present.repo, "fromTracker": src, "toTracker": dst},
                        )
                        self.assertEqual((again["status"], again["moved"]), ("completed", 0))
                        self.assertEqual(
                            len(present.ask(dst, "list-items", scope="all")["items"]),
                            len(before),
                            "a second run moves nothing",
                        )
                        if dst == "jira":
                            rows = {item["title"]: item["id"] for item in after}
                            ready = present.ask(dst, "ready-items")
                            self.assertIn(rows["Step Y"], {item["id"] for item in ready["items"]})
                            closed = present.ask(dst, "close-item", id=rows["Step Y"])
                            self.assertEqual(closed["status"], "completed", closed)
                            self.assertIn(rows["mol-mv"], closed["closedIds"])
                    finally:
                        os.environ["HOME"] = present.home
                        m.forget_workspace(present.repo)
                        shutil.rmtree(home, ignore_errors=True)
                        present.site.stub.reset()


if __name__ == "__main__":
    unittest.main(verbosity=2)
