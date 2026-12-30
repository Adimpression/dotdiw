#!/usr/bin/env python3
"""Execute the CUE-generated tracker certification cases through the product POA.

Everything the cases and paths are derived from is data handed to CUE: the
IDL, the product model it names as its source, and the event-structure
contracts it names. The runner adds the report: each call's request, reply,
and the witness events the door logged while answering it.
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
BRIDGE = "operation.answer-through-the-tracker"
# Each data file is placed under `input`, by its file name.
PLACEMENT = ("--with-context", "-l", "input:", "-l", "path.Base(filename)", "--list")
# Witness fields that differ on every run and carry no meaning for a case.
VOLATILE = ("observedEventId", "occurredAt", "observedAt", "startedAt")


def load(path: Path, name: str) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def git(root: Path, *words: str) -> None:
    subprocess.run(["git", *words], cwd=root, check=True, capture_output=True)


@contextlib.contextmanager
def environment(values: dict[str, str], root: Path) -> Iterator[None]:
    before = os.environ.copy()
    current = Path.cwd()
    try:
        for name in ("BEADS_DIR", "DOTDIW_TRACKER", "DOTDIW_WITNESS"):
            os.environ.pop(name, None)
        os.environ.update(values)
        os.chdir(root)
        yield
    finally:
        os.chdir(current)
        os.environ.clear()
        os.environ.update(before)


class Product:
    """The typed POA entry point, including its tracker-facing operation."""

    def __init__(self, binary: Path, tracker: str):
        self.module = load(binary, "tck_product")
        self.binary = binary
        self.tracker = tracker
        self.routes: dict[str, Any] = {}

    def witnessed(self, root: Path) -> tuple[str | None, list[str]]:
        """The checkout's witness log, as lines, oldest first."""
        ws = self.module.workspace(str(root))
        if not ws:
            return None, []
        try:
            text = (Path(ws) / self.module.WITNESS_FILE).read_text(encoding="utf-8")
        except OSError:
            return ws, []
        return ws, text.splitlines()

    def complete(self, name: str, request: dict[str, Any], root: Path) -> None:
        """Give the request the root and tracker its operation takes, unless
        the case gave its own; the request kept as evidence is this one."""
        fields = self.routes[name]["request"]
        if "root" in fields:
            request.setdefault("root", str(root))
        if "tracker" in fields:
            request.setdefault("tracker", self.tracker)

    def invoke(self, name: str, request: dict[str, Any], root: Path) -> dict[str, Any]:
        operation = "operation." + name
        entry = self.routes[name]
        self.complete(name, request, root)
        if entry["route"] == "tracker":
            answer = self.module.invoke(BRIDGE, {"operation": operation, "request": request})
            return dict(answer["response"])
        return dict(self.module.invoke(operation, request))


def resolve(value: Any, known: dict[str, Any]) -> Any:
    if isinstance(value, list):
        return [resolve(element, known) for element in value]
    if isinstance(value, dict):
        if set(value) == {"$"}:
            reached: Any = known
            for part in value["$"]:
                reached = reached[part]
            return reached
        return {key: resolve(element, known) for key, element in value.items()}
    return value


def execute(
    product: Product,
    events: list[dict[str, Any]],
    root: Path,
    context: dict[str, Any],
    workers: dict[str, dict[str, str]] | None = None,
) -> tuple[dict[str, Any], int]:
    """Make the case's calls in order. A call the case's own worker makes
    alone is made here; one a second worker makes, and the calls that share a
    race, are each made by a worker process of their own, the calls of a race
    released at the same moment once every worker is ready."""
    order: list[str] = []
    replies: dict[str, Any] = {}
    requests: dict[str, Any] = {}
    witness: dict[str, list[dict[str, Any]]] = {}
    seen: dict[str, int] = {}
    calls = 0
    at = 0
    while at < len(events):
        group = [events[at]]
        race = events[at].get("race")
        while (
            race and at + len(group) < len(events) and events[at + len(group)].get("race") == race
        ):
            group.append(events[at + len(group)])
        at += len(group)
        labels = [event["name"] for event in group]
        alone = len(group) == 1 and not race and group[0].get("worker", "first") == "first"
        try:
            asked = [
                resolve(event.get("request", {}), {"context": context, **replies})
                for event in group
            ]
            calls += len(group)
            requests.update(zip(labels, asked, strict=True))
            if alone:
                replies[labels[0]] = product.invoke(group[0]["call"], asked[0], root)
            else:
                answers = at_once(product, group, asked, root, workers or {})
                replies.update(zip(labels, answers, strict=True))
        except Exception as error:
            for label in labels:
                replies.setdefault(
                    label,
                    {"status": "execution-error", "detail": f"{type(error).__name__}: {error}"},
                )
        # What the door logged while answering these calls, and nothing
        # earlier, in this worker's log: a race's lines go to its first call.
        ws, lines = product.witnessed(root)
        fresh = lines[seen.get(ws or "", 0) :]
        seen[ws or ""] = len(lines)
        for index, label in enumerate(labels):
            witness[label] = [
                {key: value for key, value in json.loads(line).items() if key not in VOLATILE}
                for line in (fresh if index == 0 else [])
                if line.strip()
            ]
            order.append(label)
    return {"order": order, "requests": requests, "replies": replies, "witness": witness}, calls


READY, GO, REPLY = "ready", "go", "reply "
RACE_SECONDS = 300


def at_once(
    product: Product,
    group: list[dict[str, Any]],
    asked: list[dict[str, Any]],
    root: Path,
    workers: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """Each call by a worker process of its own: each loads the product and
    says it is ready, and once all are, all are told to go together."""
    started = []
    for event, request in zip(group, asked, strict=True):
        product.complete(event["call"], request, root)
        task = {
            "binary": str(product.binary),
            "tracker": product.tracker,
            "routes": product.routes,
            "call": event["call"],
            "request": request,
            "root": str(root),
            "settings": workers[event.get("worker", "first")],
        }
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--call"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=root,
        )
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(task) + "\n")
        process.stdin.flush()
        started.append(process)
    for process in started:
        assert process.stdout is not None
        line = process.stdout.readline().strip()
        if line != READY:
            raise RuntimeError(f"a worker did not get ready: {line or process.stderr.read()}")
    for process in started:
        assert process.stdin is not None
        process.stdin.write(GO + "\n")
        process.stdin.flush()
    answers = []
    for process in started:
        out, err = process.communicate(timeout=RACE_SECONDS)
        said = [line for line in out.splitlines() if line.startswith(REPLY)]
        if not said:
            raise RuntimeError(f"a worker gave no reply: {err.strip()}")
        answers.append(json.loads(said[-1][len(REPLY) :]))
    return answers


def call_alone() -> int:
    """A worker of its own: told one call, it loads the product, says it is
    ready, waits for the word, makes the call and says its reply."""
    task = json.loads(sys.stdin.readline())
    root = Path(task["root"])
    with environment(task["settings"], root):
        product = Product(Path(task["binary"]), task["tracker"])
        product.routes = task["routes"]
        print(READY, flush=True)
        sys.stdin.readline()
        try:
            reply = product.invoke(task["call"], task["request"], root)
        except Exception as error:
            reply = {"status": "execution-error", "detail": f"{type(error).__name__}: {error}"}
    print(REPLY + json.dumps(reply), flush=True)
    return 0


class Sandbox:
    """Supply a repository and a transport. Test state is established by POA calls."""

    def __init__(self, binary: Path, args: argparse.Namespace, directory: Path):
        self.args = args
        self.directory = directory
        self.binary = binary
        self.site: Any = None
        self.external: dict[str, str] = {}
        # Whether a second worker shares this machine's store (the profile's
        # sharedStore), known once the probe has run.
        self.shared = True

    def __enter__(self) -> Sandbox:
        if self.args.jira_fixture:
            sys.path.insert(0, str(self.binary.parent))
            fixture: Any = importlib.import_module("test_jira")

            self.site = fixture.Site(fixture.StubPropertyTasks(auto_settle=True))
            self.external = {
                "JIRA_SITE": self.site.url,
                "JIRA_EMAIL": "tck@example.invalid",
                "JIRA_API_TOKEN": fixture.TOKEN,
            }
        return self

    def __exit__(self, *exception: Any) -> None:
        if self.site:
            self.site.close()

    def case(self, index: int) -> tuple[Path, dict[str, Any], dict[str, str], dict[str, str]]:
        base = Path(tempfile.mkdtemp(prefix="case-", dir=self.directory))
        root, home, elsewhere = base / "repo", base / "home", base / "second-home"
        root.mkdir()
        home.mkdir()
        git(root, "init", "--quiet", "--initial-branch=main")
        git(root, "config", "user.name", "Tracker TCK")
        git(root, "config", "user.email", "tck@example.invalid")
        git(root, "config", "beads.role", "maintainer")
        git(root, "commit", "--quiet", "--allow-empty", "-m", "Empty TCK repository")
        for fixture in (HERE / "fixtures").iterdir():
            if fixture.is_file():
                shutil.copy(fixture, root / f"{fixture.stem}.formula.toml")
        git(root, "add", ".")
        git(root, "commit", "--quiet", "--allow-empty", "-m", "Install TCK fixtures")
        for place in (home, elsewhere):
            adapters = place / ".dotdiw" / "trackers"
            adapters.mkdir(parents=True)
            if self.site:
                shutil.copy(self.binary.parent / "trackers" / "jira.py", adapters / "jira.py")
            for path in self.args.adapter:
                shutil.copy(path, adapters / path.name)
        # The built-in local fixture partitions its in-memory site by this key.
        prefix = (self.args.prefix + f"{index:05d}").upper()
        settings = {
            "HOME": str(home),
            "JIRA_PROJECT": prefix,
            "DOTDIW_WITNESS": "1",
            **self.external,
        }
        # A second worker: another process on this machine where the store
        # is here, another machine, with a home of its own, where it is not.
        second = dict(settings, HOME=str(home if self.shared else elsewhere))
        return root, {"prefix": prefix, "root": str(root)}, settings, second


def worker(
    args: tuple[list[dict[str, Any]], tuple[Path, dict[str, Any], dict[str, str], dict[str, str]]],
    *,
    binary: Path,
    tracker: str,
    routes: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    events, (root, context, settings, second) = args
    with environment(settings, root):
        product = Product(binary, tracker)
        product.routes = routes
        return execute(product, events, root, context, {"first": settings, "second": second})


def sources(idl_path: Path) -> list[Path]:
    """The IDL and every file it names: the product model it was derived
    from, its event-structure contracts and the witness logs they classify.
    CUE reads the names out of the files handed to it so far, until no new
    name appears."""
    inputs = [idl_path]
    while True:
        named = cue(inputs, "sourceFiles")
        found = [(idl_path.parent / name).resolve() for name in named]
        fresh = [path for path in found if path not in inputs]
        if not fresh:
            return inputs
        inputs += fresh


# The typed evaluation loads only these: holding every call to its IDL type
# beside the rest of the TCK more than doubles one evaluation's memory.
TYPED = (HERE / "idl.cue", HERE / "typed.cue")
TYPED_CHUNK = 200


def cue(inputs: list[Path], expression: str | None = None, files: Sequence[Path] = ()) -> Any:
    """Export the whole package, or one field of it, from one evaluation.

    A run's verdict reads the whole package: every check is a constraint
    evaluated where it is declared, and the export fails if any one fails.
    Never export a list or struct of fields instead: in CUE v0.11 a field
    exported inside a new value is evaluated again there, and references
    within it can be left incomplete, failing checks that hold. Several -e
    flags would evaluate the package once for each."""
    package = files or sorted(HERE.glob("*.cue"))
    command = ["cue", "export", "--out", "json", *(str(path) for path in package)]
    command += [str(path) for path in inputs]
    command += PLACEMENT
    if expression:
        command.extend(("-e", expression))
    return json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracker", required=True)
    parser.add_argument("--product", type=Path, default=PROJECT / "dotdiw")
    parser.add_argument("--idl", type=Path, default=PROJECT / "operation-idl.json")
    parser.add_argument("--adapter", type=Path, action="append", default=[])
    parser.add_argument("--jira-fixture", action="store_true")
    parser.add_argument("--prefix", help="Reserved scratch prefix for this run")
    parser.add_argument("--peer", help="Second tracker used by the workspace migration cases")
    parser.add_argument(
        "--select", help="Diagnostic case-name pattern. A selection cannot certify."
    )
    parser.add_argument(
        "--plan", action="store_true", help="Print generated case names and coverage."
    )
    parser.add_argument(
        "--evidence", type=Path, help="Save complete replies and the result as JSON."
    )
    parser.add_argument("--jobs", type=int, default=1, help="Run independent cases in parallel.")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.tracker not in ("local", "beads") and not args.jira_fixture and not args.prefix:
        parser.error("an external tracker needs --prefix naming reserved scratch projects")
    args.prefix = args.prefix or "TCK"
    binary, idl_path = args.product.resolve(), args.idl.resolve()
    args.adapter = [path.resolve() for path in args.adapter]
    evidence_path = args.evidence.resolve() if args.evidence else None
    raw_idl = idl_path.read_bytes()
    idl = json.loads(raw_idl)
    inputs = sources(idl_path)
    product = Product(binary, args.tracker)
    with tempfile.TemporaryDirectory(prefix="dotdiw-tck-") as scratch:
        directory = Path(scratch)
        report_file = directory / "report.json"
        run = [*inputs, report_file]
        profile: dict[str, Any] = {
            "tracker": args.tracker,
            "adversary": args.peer or ("beads" if args.tracker == "local" else "local"),
        }
        report_file.write_text(json.dumps({"profile": profile}))
        package = cue(run)
        probe, product.routes = package["probe"], package["routes"]
        with Sandbox(binary, args, directory) as sandbox:
            evidence, _ = worker(
                (probe, sandbox.case(0)),
                binary=binary,
                tracker=args.tracker,
                routes=product.routes,
            )
            info = evidence["replies"].get("describe", {}).get("info") or {}
            if evidence["replies"].get("describe", {}).get("status") != "completed":
                print(json.dumps(evidence, indent=2), file=sys.stderr)
                return 1
            profile.update(
                {
                    name: bool(info.get(name))
                    for name in ("choices", "picks", "nests", "messages", "nativeNeeds")
                }
            )
            profile["checks"] = bool(info.get("checkTarget"))
            # A tracker that names a store on this machine shares it with a
            # second worker here; one that names none is a site, which a
            # second worker reaches from another machine.
            profile["sharedStore"] = bool(evidence["replies"]["describe"].get("path"))
            sandbox.shared = profile["sharedStore"]
            limit = info.get("messageBytes")
            profile["messageBytes"] = limit if type(limit) is int and limit > 0 else 0
            # A tracker whose own history keeps every unprefixed message says
            # so, and refuses to expunge one.
            profile["historyKeepsDiscussion"] = bool(info.get("historyKeepsDiscussion"))
            # Only a peer that says it cannot recover allocations is taken
            # at its word: one that does not say keeps none to recover.
            peer = evidence["replies"].get("describe-peer", {}).get("info") or {}
            profile["peerRecovers"] = peer.get("recoverableAllocations") is not False
            report_file.write_text(json.dumps({"profile": profile}))
            package = cue(run)
            cases, uncovered = package["cases"], package["missing"]
            planned_paths = package["plannedPaths"]["summary"]
            selection = sorted(
                name for name in cases if not args.select or fnmatch.fnmatchcase(name, args.select)
            )
            if args.plan:
                plan = {
                    "profile": profile,
                    "cases": selection,
                    "missingOperations": uncovered,
                    "paths": planned_paths,
                }
                print(json.dumps(plan, indent=2))
                return int(bool(uncovered) or bool(planned_paths["unaccounted"]))
            if not selection:
                parser.error("the selection matched no generated case")
            report: dict[str, Any] = {
                "profile": profile,
                "selection": selection,
                "observations": {},
                "requireFullCoverage": args.select is None,
            }
            executed = 0
            planned = sum(len(cases[name]["events"]) for name in selection)
            print(
                f"{args.tracker}: {len(selection)} cases, {planned} planned POA calls",
                file=sys.stderr,
            )
            jobs = [
                (cases[name]["events"], sandbox.case(index))
                for index, name in enumerate(selection, 1)
            ]
            run_case = partial(worker, binary=binary, tracker=args.tracker, routes=product.routes)
            with contextlib.ExitStack() as cleanup:
                if args.jobs > 1:
                    pool = cleanup.enter_context(ProcessPoolExecutor(max_workers=args.jobs))
                    runs = pool.map(run_case, jobs)
                else:
                    runs = map(run_case, jobs)
                for index, (name, (trace, count)) in enumerate(
                    zip(selection, runs, strict=True), 1
                ):
                    report["observations"][name] = trace
                    executed += count
                    if index % 10 == 0:
                        progress = f"{args.tracker}: {index}/{len(selection)} cases executed"
                        print(progress, file=sys.stderr)
        # Every call, held to its IDL types by CUE in its own evaluation, a
        # chunk at a time; the main evaluation requires the result complete.
        calls = [
            {
                "case": name,
                "event": event["name"],
                "call": event["call"],
                "request": report["observations"][name]["requests"][event["name"]],
                "reply": report["observations"][name]["replies"][event["name"]],
            }
            for name in report["observations"]
            for event in cases[name]["events"]
            if event["name"] in report["observations"][name]["replies"]
        ]
        report["typed"] = {}
        typed_file = directory / "typed-calls.json"
        for start in range(0, len(calls), TYPED_CHUNK):
            typed_file.write_text(json.dumps({"typedCalls": calls[start : start + TYPED_CHUNK]}))
            report["typed"].update(cue([*inputs, typed_file], files=TYPED)["typedBreaks"])
        report_file.write_text(json.dumps(report))
        # Every check is a CUE constraint, so the run passed exactly when the
        # package exports; a failure names each check that does not hold.
        try:
            package = cue(run)
            paths = package["observedPaths"]["summary"]
            verdict = {"passed": True, "certified": package["certification"]["certified"]}
        except subprocess.CalledProcessError as error:
            print(error.stderr, file=sys.stderr)
            verdict = {"passed": False, "certified": False}
            try:
                paths = cue(run, "observedPaths.summary")
            except subprocess.CalledProcessError:
                paths = None
        result = {
            "tracker": args.tracker,
            "version": info.get("version"),
            "profile": profile,
            "contract": idl.get("idlVersion"),
            "idlSha256": hashlib.sha256(raw_idl).hexdigest(),
            "sources": {
                str(path.relative_to(PROJECT)) if path.is_relative_to(PROJECT) else str(path): (
                    hashlib.sha256(path.read_bytes()).hexdigest()
                )
                for path in inputs
            },
            "cases": len(selection),
            "plannedCalls": planned,
            "executedCalls": executed,
            "missingOperations": uncovered,
            "paths": paths,
            **verdict,
        }
        if evidence_path:
            evidence_path.write_text(json.dumps({**report, "result": result}, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return int(not verdict["passed"])


if __name__ == "__main__":
    if sys.argv[1:] == ["--call"]:
        sys.exit(call_alone())
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        print(error.stderr or str(error), file=sys.stderr)
        sys.exit(1)
