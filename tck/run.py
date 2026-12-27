#!/usr/bin/env python3
"""Execute the CUE-generated tracker certification cases through the product POA."""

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
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
BRIDGE = "operation.answer-through-the-tracker"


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

    def __init__(self, binary: Path, idl: dict[str, Any], tracker: str):
        self.module = load(binary, "tck_product")
        self.tracker = tracker
        types = {item["typeId"]: item for item in idl["types"]}
        self.surface = {}
        for op in idl["operations"]:
            name = op["operationId"].removeprefix("operation.")
            request = types[op["requestType"]]["fields"]
            response = types[op["responseType"]]["fields"]
            journeys = (op.get("tracesTo") or {}).get("journeyIds")
            tracker_operation = (
                journeys == ["journey.answer-through-the-tracker"] and op["operationId"] != BRIDGE
            )
            contract = [
                op.get(key)
                for key in ("preconditions", "postconditions", "failureTypes", "idempotency")
            ]
            self.surface[name] = {
                "contract": hashlib.sha256(
                    json.dumps(contract, sort_keys=True).encode()
                ).hexdigest(),
                "route": "tracker" if tracker_operation else "product",
                "request": sorted(f["name"] for f in request),
                "requireRequest": sorted(f["name"] for f in request if f.get("required")),
                "response": sorted(f["name"] for f in response),
                "requireResponse": sorted(f["name"] for f in response if f.get("required")),
            }
        self.routes: dict[str, Any] = {}

    def invoke(self, name: str, request: dict[str, Any], root: Path) -> dict[str, Any]:
        operation = "operation." + name
        entry = self.routes[name]
        fields = entry["request"]
        if "root" in fields:
            request.setdefault("root", str(root))
        if "tracker" in fields:
            request.setdefault("tracker", self.tracker)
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
    product: Product, events: list[dict[str, Any]], root: Path, context: dict[str, Any]
) -> tuple[dict[str, Any], int]:
    order: list[str] = []
    replies: dict[str, Any] = {}
    requests: dict[str, Any] = {}
    calls = 0
    for event in events:
        label = event["name"]
        try:
            request = resolve(event.get("request", {}), {"context": context, **replies})
            calls += 1
            requests[label] = request
            replies[label] = product.invoke(event["call"], request, root)
        except Exception as error:
            replies[label] = {
                "status": "execution-error",
                "detail": f"{type(error).__name__}: {error}",
            }
        order.append(label)
    return {"order": order, "requests": requests, "replies": replies}, calls


class Sandbox:
    """Supply a repository and a transport. Test state is established by POA calls."""

    def __init__(self, binary: Path, args: argparse.Namespace, directory: Path):
        self.args = args
        self.directory = directory
        self.binary = binary
        self.site: Any = None
        self.external: dict[str, str] = {}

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

    def case(self, index: int) -> tuple[Path, dict[str, Any], dict[str, str]]:
        base = Path(tempfile.mkdtemp(prefix="case-", dir=self.directory))
        root, home = base / "repo", base / "home"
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
        adapters = home / ".dotdiw" / "trackers"
        adapters.mkdir(parents=True)
        if self.site:
            shutil.copy(self.binary.parent / "trackers" / "jira.py", adapters / "jira.py")
        for path in self.args.adapter:
            shutil.copy(path, adapters / path.name)
        # The built-in local fixture partitions its in-memory site by this key.
        prefix = (self.args.prefix + f"{index:05d}").upper()
        settings = {"HOME": str(home), "JIRA_PROJECT": prefix, **self.external}
        return root, {"prefix": prefix, "root": str(root)}, settings


def worker(
    args: tuple[list[dict[str, Any]], tuple[Path, dict[str, Any], dict[str, str]]],
    *,
    binary: Path,
    idl: dict[str, Any],
    tracker: str,
    routes: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    events, (root, context, settings) = args
    with environment(settings, root):
        product = Product(binary, idl, tracker)
        product.routes = routes
        return execute(product, events, root, context)


def cue(data: Path, *expressions: str) -> str:
    command = ["cue", "export", *(str(path) for path in sorted(HERE.glob("*.cue"))), str(data)]
    for expression in expressions:
        command.extend(("-e", expression))
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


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
    subprocess.run(
        ["cue", "export", "./tck", "-e", "modelGate"],
        cwd=PROJECT,
        check=True,
        capture_output=True,
        text=True,
    )
    binary, idl_path = args.product.resolve(), args.idl.resolve()
    args.adapter = [path.resolve() for path in args.adapter]
    evidence_path = args.evidence.resolve() if args.evidence else None
    raw_idl = idl_path.read_bytes()
    idl = json.loads(raw_idl)
    product = Product(binary, idl, args.tracker)
    with tempfile.TemporaryDirectory(prefix="dotdiw-tck-") as scratch:
        directory = Path(scratch)
        input_file = directory / "input.json"
        profile: dict[str, Any] = {
            "tracker": args.tracker,
            "adversary": args.peer or ("beads" if args.tracker == "local" else "local"),
        }
        seed = {"profile": profile, "poaSurface": product.surface}
        input_file.write_text(json.dumps(seed))
        probe, product.routes = json.loads(cue(input_file, "[probe, signatureAgreement]"))
        product.routes.pop("count")
        with Sandbox(binary, args, directory) as sandbox:
            evidence, _ = worker(
                (probe, sandbox.case(0)),
                binary=binary,
                idl=idl,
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
            input_file.write_text(json.dumps(seed))
            cases, uncovered = json.loads(cue(input_file, "[cases, missing]"))
            selection = sorted(
                name for name in cases if not args.select or fnmatch.fnmatchcase(name, args.select)
            )
            if args.plan:
                print(json.dumps({"cases": selection, "missingOperations": uncovered}, indent=2))
                return int(bool(uncovered))
            if not selection:
                parser.error("the selection matched no generated case")
            report: dict[str, Any] = {
                **seed,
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
            run_case = partial(
                worker, binary=binary, idl=idl, tracker=args.tracker, routes=product.routes
            )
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
        input_file.write_text(json.dumps(report))
        try:
            cue(input_file, "coverage")
            cue(input_file, "verified")
            verdict = json.loads(cue(input_file, "certification"))
        except subprocess.CalledProcessError as error:
            print(error.stderr, file=sys.stderr)
            verdict = {"passed": False, "certified": False}
        result = {
            "tracker": args.tracker,
            "version": info.get("version"),
            "contract": idl.get("idlVersion"),
            "idlSha256": hashlib.sha256(raw_idl).hexdigest(),
            "cases": len(selection),
            "plannedCalls": planned,
            "executedCalls": executed,
            "missingOperations": uncovered,
            **verdict,
        }
        if evidence_path:
            evidence_path.write_text(json.dumps({**report, "result": result}, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return int(not verdict["passed"])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        print(error.stderr or str(error), file=sys.stderr)
        sys.exit(1)
