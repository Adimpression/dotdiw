#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A Jira Cloud adapter for dotdiw's tracker interface: a worked example on a
tracker hosted elsewhere, tested against a stub of its API.

Install it with Homebrew, naming both packages, because Homebrew loads a
dependency from a tap only if that formula is trusted, and naming a formula
trusts it. Or copy the file to `~/.dotdiw/trackers/`. dotdiw loads it when
`--tracker`, a checkout's choice or `tracker use` names it:

    brew install adimpression/tap/dotdiw adimpression/tap/dotdiw-tracker-jira
    # or: mkdir -p ~/.dotdiw/trackers && cp trackers/jira.py ~/.dotdiw/trackers/jira.py
    dotdiw tracker list                      # jira is listed, from where it was found
    dotdiw init --tracker jira --prefix PROJ # this checkout's work goes to project PROJ

Credentials never touch dotdiw: this module reads them from the environment,
JIRA_SITE (https://<you>.atlassian.net), JIRA_EMAIL and JIRA_API_TOKEN, or
from ~/.dotdiw/trackers/jira.json holding the same three names, under the
home and never in a repository. JIRA_PROJECT is the project a checkout opened
without a prefix goes to; JIRA_CHECK_PROJECT is the one project
`dotdiw tracker check jira` may fill, and the check runs against nothing
else. Nothing here prints, and no response carries a credential.

How the interface maps onto Jira: a project is a workspace, recorded in the
workspace's jira.json; an issue is an item, its key the id; summary is the
title; a poured root is an Epic labelled `root`, and every other issue is a task,
whatever its type, the root's description keeping the means to prove the run
as its last section; the status category is the status, new, indeterminate or
done, with a
label `blocked` for blocked; priority is Highest to Lowest for 0 to 4; the
parent field is the parent; the assignee is read by display name and set by
account id, `me` being the account behind the token; a Blocks issue link is a
need, the inward issue needing the outward one, which is where Jira carries
edges natively; and the close reason is a comment, "closed: <reason>", the
last of them read back.
A close is refused while an open need or an open child exists, and a poured
root closes when its last step does, both decided here, since Jira decides
neither. Ids are Jira's: an id asked for is not honoured, and the record
says which.

Jira's REST API v3, over urllib: nothing outside the standard library.
"""

import base64
import contextlib
import contextvars
import datetime
import fcntl
import functools
import glob
import hashlib
import http.client
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, Literal, NamedTuple, TypeVar

ALLOCATION = "dotdiw.migration-allocation"

Request = dict[str, Any]
Response = dict[str, Any]
Record = dict[str, Any]
FormulaChoice = Record
RunChoice = Record
ChoiceRecord = Record
CHOICE_WRITE = "dotdiw.choice."
CHOICE_CONFIRMATION = "dotdiw.choice-confirmed."
CHOICE_GRANT = "dotdiw.input-grant."
MEMBER_ROLE = "dotdiw.member-role."
ADDED_ROLE = "dotdiw.added-member-role."
REPLACED_MEMBER = "dotdiw.replaced-member."
FLAT_STEP_COUNT = "dotdiw.flat-step-count"
CHOICE_ADMITTED = "dotdiw.choice-admitted."
CHOICE_CANCELLED = "dotdiw.choice-cancelled."
REPAIR_PROPAGATED = "dotdiw.repair-propagated."
REPAIR_TICKET = "dotdiw.legacy-repair."
RETIRED_VOTE = "dotdiw.retired-choice."
WORK_BASIS = "dotdiw.choice-work-basis."
CHOICE_MIGRATION = "dotdiw.choice-native-links."

JourneyFunction = TypeVar("JourneyFunction", bound=Callable[..., Any])


def journey(journey_id: str) -> Callable[[JourneyFunction], JourneyFunction]:
    """Record source journey metadata while preserving the callable itself."""

    def annotate(function: JourneyFunction) -> JourneyFunction:
        function.__dict__["__journey_ids__"] = (
            *getattr(function, "__journey_ids__", ()),
            journey_id,
        )
        return function

    return annotate


VERSION = "0.1"
STORE = "jira.json"
PRIORITIES = ("Highest", "High", "Medium", "Low", "Lowest")
CATEGORIES = {"new": "open", "indeterminate": "in_progress", "done": "closed"}
# Jira's search is without a write for a while after it -- seconds as a rule,
# minutes at the most it says -- while a read by key holds it at once. So what
# is written through here is kept, by key, for RECENT_SECONDS, in one file for
# every checkout under the dotdiw home, and read by its key wherever a search
# decides what may close or what a listing of every issue holds.
RECENT = "jira-written.log"
RECENT_SECONDS = 600.0

NOT_CONFIGURED: Response = {
    "status": "failed",
    "reason": "not-installed",
    "exitCode": 1,
    "summary": "JIRA_SITE, JIRA_EMAIL and JIRA_API_TOKEN are not set, in the "
    "environment or in ~/.dotdiw/trackers/jira.json.",
}
NO_WORKSPACE: Response = {
    "status": "failed",
    "reason": "no-workspace",
    "exitCode": 1,
    "summary": "This checkout has no project here; init adopts it, or open names one.",
}


def config() -> tuple[str, str, str] | None:
    """Keep this operation on its original site across every nested adapter call."""
    context = globals().get("dotdiw_request_context")
    state = context() if context else None
    if state is None:
        return configured_site()
    if "config" not in state:
        state["config"] = configured_site()
    cfg: tuple[str, str, str] | None = state["config"]
    return cfg


def configured_site() -> tuple[str, str, str] | None:
    """Site, email and token from the environment or the configuration file."""
    names = ("JIRA_SITE", "JIRA_EMAIL", "JIRA_API_TOKEN")
    values = {n: os.environ.get(n) for n in names}
    if not all(values.values()):
        try:
            with open(os.path.expanduser("~/.dotdiw/trackers/jira.json"), encoding="utf-8") as fh:
                held = json.load(fh)
            for n in names:
                values[n] = values[n] or held.get(n)
        except (OSError, ValueError):
            pass
    site, email, token = values["JIRA_SITE"], values["JIRA_EMAIL"], values["JIRA_API_TOKEN"]
    if not (site and email and token):
        return None
    # One site however it is spelled: its scheme and host read in any case,
    # and its port left out where it is the one its scheme takes, so that
    # where the checkout's items are (storeId) and what was written there of
    # late name it alike.
    # The port a scheme takes by default is the same site spelled without it.
    parts = urllib.parse.urlsplit(site.rstrip("/"))
    scheme, netloc = parts.scheme.lower(), parts.netloc.lower()
    default = {"https": ":443", "http": ":80"}.get(scheme)
    if default and netloc.endswith(default):
        netloc = netloc[: -len(default)]
    site = urllib.parse.urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))
    return site, email, token


def workspace(root: str) -> str | None:
    """This checkout's workspace under the home, as dotdiw hands it in; read
    from git the same way when the module runs on its own."""
    handed = globals().get("dotdiw_workspace")
    if handed is not None:
        given: str | None = handed(root)
        return given
    try:
        p = subprocess.run(
            ["git", "config", "--local", "--get", "dotdiw.workspace"],
            capture_output=True,
            text=True,
            cwd=root,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    key = p.stdout.strip() if p.returncode == 0 else ""
    return os.path.join(os.path.expanduser("~/.dotdiw"), key) if key else None


def store(root: str | None) -> str | None:
    ws = workspace(root) if root else None
    return os.path.join(ws, STORE) if ws else None


def project_of(root: str | None) -> str | None:
    """The project this checkout's work goes to, from the workspace's record."""
    path = store(root)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            project: str | None = json.load(fh).get("project")
            return project
    except (OSError, ValueError):
        return None


class JiraError(Exception):
    def __init__(self, status: int, text: str) -> None:
        Exception.__init__(self, "%s: %s" % (status, text))
        self.status = status
        self.text = text
        self.closed: str | None = None  # A Done transition acknowledged before a later error.


class IncompleteRun(JiraError):
    """The root is visible, but a recorded run member could not be read."""

    def __init__(self, run: str, member: str) -> None:
        super().__init__(
            0,
            "Run %s names %s, which could not be read; no complete run is available."
            % (run, member),
        )


class RunChanged(JiraError):
    def __init__(self, run: str) -> None:
        super().__init__(409, "Run %s changed while reading its members. Retry the read." % run)


class UnorderedParentRead(RunChanged):
    """Two exact reads disagree and neither can supersede the other."""


def of(key: str, *more: str) -> str:
    """The path of an issue, or of what it holds, each part quoted, so that
    whatever a key handed in holds -- a space, a slash, a question mark --
    is that one part of the path and never more of the request."""
    parts = "".join("/" + urllib.parse.quote(part, safe="") for part in (key,) + more)
    return "/rest/api/3/issue" + parts


def open_allocation(req: urllib.request.Request, dispatch: Callable[[], None]) -> Any:
    """Mark dispatch after the socket (and TLS, where used) is connected, before POST bytes."""

    class ConnectedHTTP(http.client.HTTPConnection):
        def connect(self) -> None:
            super().connect()
            dispatch()

    class ConnectedHTTPS(http.client.HTTPSConnection):
        def connect(self) -> None:
            super().connect()
            dispatch()

    class Plain(urllib.request.HTTPHandler):
        def http_open(self, request: urllib.request.Request) -> Any:
            return self.do_open(ConnectedHTTP, request)

    class Secure(urllib.request.HTTPSHandler):
        def https_open(self, request: urllib.request.Request) -> Any:
            return self.do_open(ConnectedHTTPS, request)

    return urllib.request.build_opener(Plain(), Secure()).open(req, timeout=30)


def call(method: str, path: str, body: Any = None, query: dict[str, Any] | None = None) -> Any:
    """One request to the site, Basic auth from the config; the JSON answer."""
    cfg = config()
    if cfg is None:
        raise JiraError(0, "JIRA_SITE, JIRA_EMAIL and JIRA_API_TOKEN are not set")
    site, email, token = cfg
    url = site + path + ("?" + urllib.parse.urlencode(query) if query else "")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header(
        "Authorization",
        "Basic " + base64.b64encode(("%s:%s" % (email, token)).encode("utf-8")).decode("ascii"),
    )
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    before_send = None
    if method == "POST" and path == "/rest/api/3/issue" and isinstance(body, dict):
        dispatch = globals().get("dotdiw_allocation_dispatch")
        if dispatch:
            for prop in body.get("properties") or ():
                if prop.get("key") == ALLOCATION:
                    before_send = functools.partial(dispatch, prop["value"]["token"])
                    break
    try:
        with (
            open_allocation(req, before_send)
            if before_send
            else urllib.request.urlopen(req, timeout=30)
        ) as resp:
            text = resp.read().decode("utf-8")
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as e:
        with e:
            try:
                detail = e.read(300).decode("utf-8", "replace")
            except (OSError, http.client.HTTPException):
                detail = str(e.reason)
            raise JiraError(e.code, detail) from e
    except (
        urllib.error.URLError,
        OSError,
        http.client.HTTPException,
        UnicodeError,
        ValueError,
    ) as e:
        raise JiraError(0, str(e)) from e


def failed(e: JiraError, reasons: Sequence[tuple[str, int]] = ()) -> Response:
    """A failed response from what Jira said, with the reason its status names."""
    reason = None
    for key, status in reasons:
        if e.status == status:
            reason = key
            break
    return {
        "status": "failed",
        "reason": reason,
        "exitCode": 1,
        "summary": "Jira answered %s" % (e.status or "nothing")
        + (": %s" % e.text if e.text else ""),
    }


def failed_write(
    e: JiraError,
    key: str,
    project: str,
    closing: bool = False,
    already_closed: bool = False,
    *,
    observations: "ObservedParents | None" = None,
    target: "IssueTarget | None" = None,
) -> Response:
    """Identify acknowledged effects; only expose an item freshly read after failure."""
    if closing:
        accepted = (
            "%s was already closed" % key if already_closed else "Jira accepted closing %s" % key
        )
        if e.closed and e.closed != key:
            accepted += " and %s" % e.closed
    else:
        accepted = "Updated %s" % key
    answer: Response = {
        "status": "failed",
        "reason": "adapter-failed",
        "exitCode": 1,
        "summary": "%s, but the operation could not finish: %s" % (accepted, failed(e)["summary"]),
    }
    if closing:
        # These IDs drive the witness log. An acknowledged transition is
        # not a positive post-repair closure observation.
        answer["closedIds"] = []
    try:
        current = target.read(observations) if target else fetch_here(key, project, observations)
        if current is not None:
            answer["item"] = public_record(current)
    except JiraError:
        pass
    return answer


def adf(text: str) -> dict[str, Any]:
    return {
        "type": "doc",
        "version": 1,
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
    }


LISTS = ("bulletList", "orderedList", "taskList", "decisionList")


def plain(doc: Any) -> str:
    """A document's text, as adf() is given it: what one adf() wrote reads
    back as written, and one Jira's editor wrote reads with its paragraphs
    apart, its line breaks kept, and each item of a list -- an action item
    or a decision among them -- on a line of its own, after the line before
    it, so that a section of means, a heading and a list under it, reads as
    one; a list within an item reads indented under it, as no more of the
    list it is in, and an ordered one numbered from where it starts. What
    the editor keeps as a node of its own reads as its text: a link card as
    its address, a mention, an emoji or a status as it shows, a date as the
    day; an expand as its title, then what it holds. An empty paragraph
    holds no text."""
    if isinstance(doc, str):
        return doc

    def attrs(node: dict[str, Any]) -> dict[str, Any]:
        given = node.get("attrs")
        return given if isinstance(given, dict) else {}

    def day(stamp: Any) -> str:
        try:
            when = datetime.datetime.fromtimestamp(int(str(stamp)) / 1000, datetime.UTC)
        except (TypeError, ValueError, OverflowError, OSError):
            return ""
        return when.strftime("%Y-%m-%d")

    def inline(node: dict[str, Any]) -> str:
        out = []
        for leaf in node.get("content") or []:
            if not isinstance(leaf, dict):
                continue
            kind = leaf.get("type")
            if kind == "text":
                out.append(leaf.get("text") or "")
            elif kind == "hardBreak":
                out.append("\n")
            elif kind in ("inlineCard", "blockCard", "embedCard"):
                out.append(str(attrs(leaf).get("url") or ""))
            elif kind in ("mention", "emoji", "status", "placeholder"):
                out.append(str(attrs(leaf).get("text") or attrs(leaf).get("shortName") or ""))
            elif kind == "date":
                out.append(day(attrs(leaf).get("timestamp")))
            elif leaf.get("content"):
                out.append(inline(leaf))
        return "".join(out)

    def listed(node: dict[str, Any], depth: int) -> list[str]:
        kind = node.get("type")
        order = attrs(node).get("order")
        first = order if isinstance(order, int) and not isinstance(order, bool) else 1
        lines: list[str] = []
        n = 0
        for entry in node.get("content") or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") in LISTS:  # a list held straight in a list
                lines.extend(listed(entry, depth + 1))
                continue
            if kind == "orderedList":
                mark = "%d. " % (first + n)
            elif kind == "taskList":
                mark = "[x] " if attrs(entry).get("state") == "DONE" else "[ ] "
            elif kind == "decisionList":
                mark = "* "
            else:
                mark = "- "
            n += 1
            said: list[str] = []
            nested: list[str] = []
            if entry.get("type") in ("taskItem", "decisionItem"):
                said.append(inline(entry))  # what an action item holds is inline
            else:
                for child in entry.get("content") or []:
                    if isinstance(child, dict) and child.get("type") in LISTS:
                        nested.extend(listed(child, depth + 1))
                    elif isinstance(child, dict):
                        said.extend(text for _, text in blocks({"content": [child]}))
            lines.append("  " * depth + mark + "\n".join(said))
            lines.extend(nested)
        return lines

    def blocks(node: dict[str, Any]) -> list[tuple[bool, str]]:
        out: list[tuple[bool, str]] = []
        for child in node.get("content") or []:
            if not isinstance(child, dict):
                continue
            kind = child.get("type")
            if kind in LISTS:
                lines = listed(child, 0)
                if lines:
                    out.append((True, "\n".join(lines)))
            elif kind in ("paragraph", "heading", "codeBlock"):
                said = inline(child)
                if said:
                    out.append((False, said))
            elif kind == "text":
                out.append((False, child.get("text") or ""))
            elif kind in ("blockCard", "embedCard"):
                if attrs(child).get("url"):
                    out.append((False, str(attrs(child)["url"])))
            elif kind in ("expand", "nestedExpand"):
                if attrs(child).get("title"):
                    out.append((False, str(attrs(child)["title"])))
                out.extend(blocks(child))
            elif child.get("content"):
                out.extend(blocks(child))
        return out

    said = ""
    for n, (listed_here, text) in enumerate(blocks(doc or {})):
        said += ("" if n == 0 else "\n" if listed_here else "\n\n") + text
    return said


# An item keeps the means to prove a run, a root's from its pour and a moved
# item's from its move, as the last section of its description, one to a line,
# the way the file dotdiw tracker new writes does.
VERIFY_HEADING = "Verify using:"


def keep_verify_using(description: str | None, means: list[str]) -> str | None:
    """The description, with the means kept as its last section. With none,
    the description as given, or followed by an empty section when it would
    otherwise read back as holding one."""
    if means:
        block = "\n".join([VERIFY_HEADING] + ["- " + m for m in means])
        return description + "\n\n" + block if description else block
    if not description or read_verify_using(description) == (description, []):
        return description
    return description + "\n\n" + VERIFY_HEADING


def read_verify_using(text: str | None) -> tuple[str | None, list[str]]:
    """The description as it was given, and the means kept in it: the last
    section headed Verify using:, at the start or after a blank line, whose
    lines to the end are each a means."""
    if not text:
        return text, []
    at = text.rfind("\n\n" + VERIFY_HEADING)
    if at < 0 and not text.startswith(VERIFY_HEADING):
        return text, []
    start, description = (at + 2, text[:at]) if at >= 0 else (0, None)
    rest = text[start + len(VERIFY_HEADING) :]
    if not rest:
        return description, []
    lines = rest.split("\n")
    if lines[0] or not all(line.startswith("- ") and len(line) > 2 for line in lines[1:]):
        return text, []
    return description, [line[2:] for line in lines[1:]]


# The issue property dotdiw keeps a poured step's id, its claim and its run
# in, and the prefix of the properties that keep a claim's values: one for
# each write, named for a moment after every write the issue held when it
# was written. Jira sets one property at a time, so a write is there whole or
# not at all, a writer of other labels keeps what it recorded, and the
# values are the writes read in the order of their names.
PROPERTY = "dotdiw"
PARENT_CANDIDATE = PROPERTY + ".parent-candidate."
PARENT_APPLIED = PROPERTY + ".parent-applied."
PARENT_CURRENT = PROPERTY + ".parent-current"
PARENT_CANCELLED = PROPERTY + ".cancelled-parent."
LINK_INTENT = PROPERTY + ".proposed-need."
LINK_SETTLED = PROPERTY + ".settled-need."
ADDING_LINK = PROPERTY + ".adding-link."
ADDED_LINK = PROPERTY + ".added-link."
REMOVED_LINK = PROPERTY + ".removed-link."
LINK_HISTORY = PROPERTY + ".link-history"
UNRECORDED_LINK = PROPERTY + ".unrecorded-link."

WRITE = PROPERTY + ".write."
PROPERTY_HOLDS = 32000  # characters: Jira holds no more than 32768 in a property


def write_moment(key: str) -> int | None:
    """The moment a write property was written, in microseconds, from its
    name; None for any other property."""
    moment = key[len(WRITE) :].partition(".")[0] if key.startswith(WRITE) else ""
    return int(moment) if moment.isdigit() else None


def write_name(properties: dict[str, Any]) -> str:
    """A new write's property: named for now, or for just after the latest
    write the issue holds, should a clock be behind it."""
    moments = [m for m in (write_moment(k) for k in properties) if m is not None]
    moment = max([time.time_ns() // 1000] + [m + 1 for m in moments])
    return "%s%020d.v2-%s" % (WRITE, moment, os.urandom(4).hex())


def complete_writes(properties: dict[str, Any]) -> list[str]:
    """The same committed write groups drive both values and their revision."""
    names = sorted(
        k
        for k, value in properties.items()
        if write_moment(k) is not None and isinstance(value, dict)
    )
    groups: dict[str, list[dict[str, Any]]] = {}
    for name in names:
        value = properties[name]
        if isinstance(value.get("group"), str):
            groups.setdefault(value["group"], []).append(value)
    complete = set()
    for group, records in groups.items():
        count = records[0].get("of")
        if (
            not isinstance(count, int)
            or isinstance(count, bool)
            or count < 1
            or len(records) != count
        ):
            continue
        if all(
            r.get("of") == count
            and isinstance(r.get("part"), int)
            and not isinstance(r["part"], bool)
            for r in records
        ) and {r["part"] for r in records} == set(range(count)):
            complete.add(group)
    return [
        name
        for name in names
        if not isinstance(properties[name].get("group"), str)
        or properties[name]["group"] in complete
    ]


def written(properties: dict[str, Any]) -> list[dict[str, str]]:
    """A claim's values: the writes read in order, each label at the last
    text written for it, a label written empty removed, in the order each
    was first recorded. A write kept in more properties than one (group)
    is read whole once all its parts are there, where its last part is, and
    not at all while one is missing, as a write cut short leaves it; a text
    cut in pieces (more) is read joined."""
    names = complete_writes(properties)
    there: dict[str, int] = {}
    for key in names:
        write = properties[key]
        if isinstance(write, dict) and isinstance(write.get("group"), str):
            there[write["group"]] = there.get(write["group"], 0) + 1
    held: dict[str, str] = {}
    gathered: dict[str, list[Any]] = {}
    for key in names:
        write = properties[key]
        if not isinstance(write, dict):
            continue
        values = [v for v in write.get("values") or [] if isinstance(v, dict)]
        group = write.get("group")
        if isinstance(group, str):
            parts = write.get("of")
            if not isinstance(parts, int) or there.get(group, 0) < parts:
                continue  # a part is missing: none of it
            gathered.setdefault(group, []).extend(values)
            if write.get("part") != parts - 1:
                continue  # read where its last part is
            values = gathered.pop(group)
        piece = ""
        for v in values:
            if not isinstance(v.get("text"), str):
                continue
            if v.get("more"):
                piece += v["text"]
                continue
            text, piece = piece + v["text"], ""
            if text:
                held[str(v.get("label"))] = text
            else:
                held.pop(str(v.get("label")), None)
    return [{"label": label, "text": text} for label, text in held.items()]


def in_writes(values: list[Any]) -> list[list[dict[str, Any]]]:
    """The values in as few writes as properties hold them, in the order
    given: each value whole where one property holds it, a longer one's text
    cut in pieces, each but the last marked as followed by more."""
    room = PROPERTY_HOLDS - 200  # what a write's group, part and count take
    pieces: list[dict[str, Any]] = []
    for value in values:
        v = dict(value)
        if len(json.dumps(v)) <= room:
            pieces.append(v)
            continue
        text, label = str(v.get("text") or ""), v.get("label")
        start = 0
        while start < len(text):
            size = room - len(json.dumps({"label": label, "text": "", "more": True}))
            while size > 1 and len(json.dumps(text[start : start + size])) > room - 100:
                size //= 2
            pieces.append({"label": label, "text": text[start : start + size], "more": True})
            start += size
        pieces[-1].pop("more", None)
    writes: list[list[dict[str, Any]]] = []
    for piece in pieces:
        if writes and len(json.dumps({"values": writes[-1] + [piece]})) <= room:
            writes[-1].append(piece)
        else:
            writes.append([piece])
    return writes


def keep_values(target: "IssueTarget", values: list[Any], properties: dict[str, Any]) -> None:
    """The values written on the issue, after every write it holds
    (properties): in one property where they fit, or in as few as hold
    them, one group, so that the write is read whole or not at all."""
    writes = in_writes(values)
    group = os.urandom(8).hex() if len(writes) > 1 else None
    for n, part in enumerate(writes):
        name = write_name(properties)
        properties[name] = None
        body: dict[str, Any] = {"values": part, "workBasis": True}
        if group is not None:
            body.update(group=group, part=n, of=len(writes))
        call("PUT", target.path("properties", name), body)


FIELDS = (
    "summary,status,issuetype,parent,labels,priority,issuelinks,created,updated,comment,assignee,"
    "description,project,statuscategorychangedate"
)


def moment(value: Any) -> datetime.datetime | None:
    """A time as Jira writes one, or None."""
    if not isinstance(value, str):
        return None
    for shape in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.datetime.strptime(value, shape)
        except ValueError:
            continue
    return None


def held_choice(
    said: Any, steps: list[Any], verify_using: list[str] | None = None
) -> FormulaChoice | None:
    """Decode a formula's optional choice and reject an impossible prerequisite.

    This is the formula representation shared by local and provider storage;
    it executes neither a check nor a chooser.
    """
    conditional = [s for s in steps if "whenChoice" in s]
    if said is None:
        if conditional:
            raise ValueError(
                "step %s has when-choice but its formula has no choice" % conditional[0]["id"]
            )
        return None
    if not isinstance(said, dict) or set(said) != {"options", "needs", "chooser"}:
        raise ValueError("choice must declare options, needs and chooser")
    options, needs, chooser = said["options"], said["needs"], said["chooser"]
    if (
        not isinstance(options, list)
        or not options
        or not all(isinstance(o, str) and o.strip() and o == o.strip() for o in options)
    ):
        raise ValueError("choice.options must be a nonempty list of outcome names")
    if len(set(options)) != len(options):
        raise ValueError("choice.options names an outcome twice")
    if (
        not isinstance(needs, list)
        or not all(isinstance(n, str) and n for n in needs)
        or len(set(needs)) != len(needs)
    ):
        raise ValueError("choice.needs must list each prerequisite step once")
    if chooser not in ("human", "ai", "map"):
        raise ValueError("choice.chooser must be human, ai or map")
    by_id = {s["id"]: s for s in steps}
    for s in conditional:
        if not isinstance(s["whenChoice"], str) or s["whenChoice"] not in options:
            raise ValueError("step %s has when-choice naming no declared outcome" % s["id"])
    seen: set[str] = set()
    todo = list(needs)
    while todo:
        ident = todo.pop()
        if ident in seen:
            continue
        seen.add(ident)
        step = by_id.get(ident)
        if step is None:
            raise ValueError("choice.needs names no step %s" % ident)
        if "whenChoice" in step:
            raise ValueError("choice prerequisite %s depends on its own outcome" % ident)
        todo.extend(step.get("needs") or [])
    for line in verify_using or []:
        for placeholder in re.findall(r"\{\{\s*(.*?)\s*\}\}", line):
            source, _, _ = placeholder.rpartition(".")
            visited: set[str] = set()
            sources = [source]
            while sources:
                ident = sources.pop()
                if ident in visited:
                    continue
                visited.add(ident)
                step = by_id.get(ident)
                if step is None:
                    continue  # Unknown slots have their own formula diagnostic.
                if "whenChoice" in step:
                    raise ValueError(
                        "choice verification source %s depends on its own outcome" % source
                    )
                sources.extend(step.get("needs") or [])
    return {"options": list(options), "needs": list(needs), "chooser": chooser}


def applicable_needs(item: Mapping[str, Any]) -> list[str]:
    """Explicit dependencies and native children required to certify completion."""
    needs = list(item.get("needs") or [])
    if children := item.get("nativeChildren"):
        needs = list(dict.fromkeys([*needs, *children]))
    omitted = set(item.get("inactiveCallNeeds") or []) if item.get("calls") else set()
    return [key for key in needs if key not in omitted] if omitted else needs


def implicit_child(parent: Mapping[str, Any], key: str, child: Mapping[str, Any]) -> bool:
    """Whether containment alone makes this item a prerequisite of its parent."""
    return bool(
        (parent.get("calls") and child.get("within") == parent["id"])
        or (key in (parent.get("nativeChildren") or ()) and key not in (parent.get("needs") or ()))
    )


def choice_in_records(
    owner: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    *,
    accepted: set[str] | None = None,
    previous_work: set[str] | None = None,
    historical: bool = False,
    check_evidence: bool = True,
    evaluating: frozenset[str] = frozenset(),
    cache: dict[tuple[str, bool, bool], RunChoice] | None = None,
) -> RunChoice | None:
    """Read a choice from its stored definition, exact prerequisites and records.

    The basis describes the prerequisite revision, never an outcome or a
    branch's completion. A reopening changes the basis even with unchanged
    claim values. Conflicting outcomes for one basis enable nothing.
    """
    definition = owner.get("choice")
    if not definition or owner["id"] in evaluating:
        return None
    if cache is None:
        cache = {}
    historical = historical or previous_work is not None
    cache_key = (owner["id"], check_evidence, historical)
    reusable = previous_work is None and accepted is None and every.get(owner["id"]) is owner
    if reusable and cache_key in cache:
        return cache[cache_key]
    evaluating = evaluating | {owner["id"]}
    needs = list(owner.get("choiceNeeds") or [])
    unread = bool(owner.get("unverifiedMembership"))
    complete = len(needs) == len(definition["needs"])
    found: dict[str, Mapping[str, Any]] = {}
    inactive: dict[str, Mapping[str, Any]] = {}
    explicit: set[str] = set()
    expanded: set[str] = set()
    todo = [(ident, True) for ident in needs]
    while todo:
        ident, required = todo.pop()
        if required:
            explicit.add(ident)
        item = every.get(ident)
        if item is None:
            found[ident] = {"id": ident, "status": "missing"}
            continue
        if ident in expanded:
            continue
        # An implicit unselected child has no completion obligations to
        # promote. A later explicit edge can still require and expand it.
        if ident not in explicit and choice_inactive(
            item,
            every,
            check_evidence=False,
            evaluating=evaluating,
            cache=cache,
            historical=historical,
        ):
            inactive[ident] = item
            continue
        found[ident] = item
        expanded.add(ident)
        todo.extend(
            (n, not implicit_child(item, n, every.get(n) or {})) for n in applicable_needs(item)
        )
        if item.get("calls"):
            todo.extend(
                (i, False)
                for i, r in every.items()
                if r.get("within") == ident and r.get("kind") != "guard"
            )

    def votes_of(item: Mapping[str, Any]) -> list[Any]:
        # Keep the stored signature on the wire. Reproduce the earlier signed
        # projection when hashing a prerequisite that itself holds a decision.
        votes = []
        for entry in item.get("choiceRecords") or []:
            if entry.get("verifiedBasis") or entry.get("retired") or entry.get("requiresReopen"):
                vote = dict(entry)
                vote.pop("requiresReopen", None)
                basis = vote.pop("verifiedBasis", None) or vote["basis"]
                vote["basis"] = "retired:" + basis if vote.pop("retired", False) else basis
                votes.append(vote)
            else:
                votes.append(entry)
        return votes

    def signed_fields(item: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
        result = {k: item.get(k) for k in names}
        if result.get("choiceRecords"):
            result["choiceRecords"] = votes_of(item)
        return result

    records = votes_of(owner)
    epoch = max((r["key"] for r in records if r.get("reopen")), default="")
    fields = (
        "id",
        "title",
        "kind",
        "priority",
        "parent",
        "assignee",
        "reason",
        "createdAt",
        "description",
        "verifyUsing",
        "guard",
        "whole",
        "choiceNeeds",
        "whenChoice",
        "step",
        "status",
        "updatedAt",
        "revision",
        "claim",
        "values",
        "run",
        "within",
        "calls",
        "needs",
        "choice",
        "choiceRecords",
    )
    scope = owner["id"] if owner.get("calls") else None
    run = owner.get("run") or owner["id"]
    templates = list(owner.get("verifyUsing") or [])
    placeholders = [
        (slot, *slot.rsplit(".", 1))
        for line in templates
        for slot in re.findall(r"\{\{\s*(.*?)\s*\}\}", line)
        if "." in slot
    ]
    wanted = {step for _, step, _ in placeholders}
    sources: dict[str, list[str]] = {}
    items = dict(found)
    values: dict[str, dict[str, str]] = {}
    for ident, record in sorted(every.items()) if wanted else ():
        step = record.get("step")
        if (
            step not in wanted
            or record.get("run") != run
            or (record.get("within") or None) != scope
        ):
            continue
        items[ident] = record
        sources.setdefault(str(step), []).append(ident)
        values[ident] = {v["label"]: v["text"] for v in record.get("values") or []}
    inputs = [
        {
            "slot": slot,
            "values": [
                {"item": ident, "value": values[ident].get(label)}
                for ident in sources.get(step, ())
            ],
        }
        for slot, step, label in placeholders
    ]
    snapshot: dict[str, Any] = {
        "owner": owner["id"],
        "choice": definition,
        "epoch": epoch,
        "verifyUsing": templates,
        "verificationInputs": inputs,
        "prerequisites": sorted(found),
        "items": {ident: signed_fields(item, fields) for ident, item in items.items()},
    }
    if identity := owner.get("choiceOwnerIdentity"):
        snapshot["ownerIdentity"] = identity

    def digest(data: Mapping[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()

    # A native Done status cannot certify an upstream formula decision. A
    # recorded vote on an explicitly required owner already signs its basis;
    # retain that digest when it still verifies. Bind indirect decisions too.
    obligations: dict[str, set[str | None]] = {}
    calls: dict[str, list[str]] | None = None
    # Walk the work a prerequisite actually requires, including the native
    # dependencies of calls discovered through a wrapper's membership.
    work = [(n, True) for n in needs]
    visited_members: set[str] = set()
    incomplete: set[str] = set()
    while work:
        key, required = work.pop()
        if key == owner["id"] or key in visited_members:
            continue
        member = every.get(key)
        if member is None:
            unread = True
            incomplete.add(key)
            continue
        if not required and choice_inactive(
            member,
            every,
            check_evidence=False,
            evaluating=evaluating,
            cache=cache,
            historical=historical,
        ):
            continue
        visited_members.add(key)
        unread |= bool(member.get("unverifiedMembership"))
        if member.get("status") != "closed" or member.get("unverifiedMembership"):
            incomplete.add(key)
        if member.get("choice"):
            obligations.setdefault(key, set()).add(None)
        if member.get("kind") == "root" or member.get("ownsRun") or member.get("calls"):
            if calls is None:
                calls = members_by_owner(every)
            children = calls.get(key, ())
            # The upstream choice authenticates its own preparation and that
            # preparation's transitive dependencies in the recursive check below.
            preparation = set(member.get("choiceNeeds") or ()) if member.get("choice") else set()
            work.extend((n, False) for n in children if n not in preparation)
        work.extend(
            (n, not implicit_child(member, n, every.get(n) or {})) for n in applicable_needs(member)
        )
        at = member
        ancestors: set[str] = set()
        while at and at["id"] != owner["id"] and at["id"] not in ancestors:
            ancestors.add(at["id"])
            if at.get("whenChoice") is not None:
                parent = str(at.get("within") or at.get("run") or "")
                if parent != owner["id"]:
                    obligations.setdefault(parent, set()).add(at["whenChoice"])
            within = at.get("within")
            if within and within not in every:
                unread = True
                incomplete.add(within)
            at = every.get(str(within or "")) or {}
    required_bases = {}
    unambiguous_history = True
    for key, outcomes_needed in sorted(obligations.items()):
        upstream = choice_in_records(
            every.get(key) or {},
            every,
            check_evidence=False,
            evaluating=evaluating,
            cache=cache,
            historical=historical,
        )
        verified = bool(
            upstream
            and upstream["status"] == "filled"
            and all(
                expected is None or upstream.get("outcome") == expected
                for expected in outcomes_needed
            )
        )
        if not verified:
            complete = False
        if verified and key not in items:
            votes = votes_of(every.get(key) or {})
            # A legacy consumer did not name an upstream vote. One distinct
            # authorization can be established without ordering different
            # writers' clocks. Several historical decisions are ambiguous.
            decisions = {
                (r.get("basis"), r["outcome"])
                for r in votes
                if r.get("outcome") and not r.get("pending")
            }
            if len(decisions) != 1 or any(r.get("reopen") for r in votes):
                unambiguous_history = False
        if not verified or key not in items:
            required_bases[key] = (upstream["basis"], upstream.get("outcome")) if upstream else None
    if incomplete:
        complete = False
        if newly_missing := sorted(incomplete - found.keys()):
            snapshot["incompleteWork"] = newly_missing
    # Completed members remain part of the approval. Their stable identities
    # and revisions distinguish a later inspection even if nobody read it open.
    indirect_work = visited_members - items.keys()
    if indirect_work:
        snapshot["requiredWork"] = {
            ident: signed_fields(every[ident], fields) for ident in indirect_work
        }
    if required_bases:
        snapshot["requiredDecisions"] = required_bases

    if owner.get("choiceEvidenceRevision"):
        snapshot["observedRevision"] = owner["choiceEvidenceRevision"]
    basis = "v2:" + digest(snapshot)
    # Requiring a fresh check after a native value returns to its old value
    # also retires the token that authorized that particular decision.
    retired_by_basis: dict[str, list[str]] = {}
    for vote in records:
        signed = vote.get("basis", "")
        if signed.startswith("retired:"):
            retired_by_basis.setdefault(signed[len("retired:") :], []).append(vote["key"])
    while retired := retired_by_basis.pop(basis, []):
        if any(
            r["key"] > max(retired)
            and r.get("basis") == basis
            and r.get("outcome")
            and not r.get("pending")
            for r in records
        ):
            break
        basis = "v2:" + digest({"basis": basis, "retiredVotes": sorted(retired)})
    accepted_bases = set() if accepted is None else accepted
    accepted_bases.add(basis)

    # Older writers signed their recorded prerequisites. Preserve an exact
    # match only while each additional authorization still verifies and
    # has an unambiguous history. Fresh writes use the current basis.
    def historical_vote(signed: str) -> bool:
        return complete and unambiguous_history and any(r.get("basis") == signed for r in records)

    if historical and indirect_work and complete and records and required_bases:
        # The preceding writer signed the wrapper and the verified decisions
        # of its calls. Their own poured children have immutable membership.
        # An independent prerequisite behind a call had no such signature.
        if all(
            ident in required_bases
            or (
                (scope_id := str(every[ident].get("within") or "")) in required_bases
                and every[ident].get("run") == every[scope_id].get("run")
            )
            for ident in indirect_work
        ):
            prior_snapshot = dict(snapshot)
            del prior_snapshot["requiredWork"]
            signed = "v2:" + digest(prior_snapshot)
            if previous_work is not None:
                previous_work.add(signed)
            if any(r.get("basis") == signed for r in records):
                accepted_bases.add(signed)
                basis = signed  # The historical reader reported the signature it verified.

    if complete and records and (omitted := inactive.keys() - found.keys()):
        # Earlier writers also signed implicit inactive children of directly
        # required calls. Authenticate their original projection when present.
        prior_snapshot = dict(snapshot)
        prior_snapshot["prerequisites"] = sorted(found.keys() | omitted)
        prior_snapshot["items"] = {
            **{ident: signed_fields(inactive[ident], fields) for ident in omitted},
            **snapshot["items"],
        }
        signed = "v2:" + digest(prior_snapshot)
        if any(r.get("basis") == signed for r in records):
            accepted_bases.add(signed)
        if required_bases:
            del prior_snapshot["requiredDecisions"]
            signed = "v2:" + digest(prior_snapshot)
            if historical_vote(signed):
                accepted_bases.add(signed)

    if required_bases and complete and records:
        original = dict(snapshot)
        del original["requiredDecisions"]
        previous = "v2:" + digest(original)
        if historical_vote(previous):
            accepted_bases.add(previous)
    # Existing decisions authenticate their original inputs. A new write
    # receipt retires them even if the old field values return. An adapter
    # can identify an unchanged revision inherited at upgrade.
    if any(len(r.get("basis", "")) == 64 for r in records) and all(
        not item.get("revision") or str(item["revision"]).startswith("legacy:")
        for item in items.values()
    ):
        legacy_fields = (
            "id",
            "step",
            "status",
            "updatedAt",
            "claim",
            "values",
            "run",
            "within",
            "calls",
            "needs",
            "choice",
            "choiceRecords",
        )
        legacy_items = dict(found)
        pending_ids = list(needs)
        seen: set[str] = set()
        while pending_ids:
            ident = pending_ids.pop()
            if ident in seen:
                continue
            seen.add(ident)
            record = every.get(ident) or {"id": ident, "status": "missing"}
            legacy_items[ident] = record
            pending_ids.extend(record.get("needs") or [])
            if record.get("calls"):
                pending_ids.extend(
                    i
                    for i, r in every.items()
                    if r.get("within") == ident and r.get("kind") != "guard"
                )
        legacy = dict(snapshot)
        del legacy["items"]
        legacy.pop("ownerIdentity", None)
        legacy.pop("requiredDecisions", None)
        legacy.pop("incompleteWork", None)
        legacy["prerequisites"] = [
            signed_fields(record, legacy_fields) for _, record in sorted(legacy_items.items())
        ]
        previous = digest(legacy)
        if historical_vote(previous):
            accepted_bases.add(previous)
    met = complete and all(
        i.get("status") == "closed"
        or (
            ident not in explicit
            and choice_inactive(
                i,
                every,
                check_evidence=False,
                evaluating=evaluating,
                cache=cache,
                historical=historical,
            )
        )
        for ident, i in found.items()
    )
    guard = owner.get("guard")
    if guard and (every.get(str(guard)) or {}).get("status") != "closed":
        run = every.get(str(owner.get("run") or owner["id"])) or owner
        if run.get("whole") is not True:
            met = False
    pending = any(
        r.get("pending")
        and ((r.get("reopen") and r["key"] == epoch) or r.get("basis") in accepted_bases)
        for r in records
    )
    outcomes = {
        r["outcome"]
        for r in records
        if not r.get("pending")
        and r.get("basis") in accepted_bases
        and r.get("outcome") in definition["options"]
    }
    barriers = [
        vote
        for vote in owner.get("choiceRecords") or []
        if vote.get("requiresReopen") and vote["key"] > epoch
    ]
    pending |= any(vote.get("pending") for vote in barriers)
    status: Literal["open", "filled", "stale", "conflicted"] = "open"
    if len(outcomes) > 1 or any(not vote.get("pending") for vote in barriers):
        status = "conflicted"
    elif met and outcomes and not pending:
        status = "filled"
    elif any(r.get("outcome") and not r.get("pending") for r in records):
        status = "stale"
    view: RunChoice = {
        "options": list(definition["options"]),
        "needs": list(definition["needs"]),
        "chooser": definition["chooser"],
        "prerequisiteItems": sorted(found.keys() | visited_members),
        "prerequisitesMet": met,
        "basis": basis,
        "status": status,
    }
    if check_evidence and (
        unread
        or owner.get("evidencePending")
        or any(
            source.get("evidencePending")
            for source in required_evidence_inputs(
                (
                    item
                    for ident, item in items.items()
                    if ident in explicit
                    or not choice_inactive(
                        item,
                        every,
                        check_evidence=False,
                        evaluating=evaluating,
                        cache=cache,
                        historical=historical,
                    )
                ),
                every,
                cache=cache,
            )
        )
    ):
        view["evidencePending"] = True
        if status == "filled":
            view["status"] = "open"
    elif status == "filled":
        view["outcome"] = next(iter(outcomes))
    if pending:
        view["pending"] = True
    if reusable:
        cache[cache_key] = view
    return view


def migrated_choice_bases(
    original: Mapping[str, Mapping[str, Any]],
    current: Mapping[str, Mapping[str, Any]],
    candidates: Mapping[str, set[str]],
) -> dict[str, dict[str, dict[str, str]]]:
    """Authenticate historical votes together, then bind them from prerequisites to consumers."""
    graph = dict(current)
    verified = {}
    historic_cache: dict[tuple[str, bool, bool], RunChoice] = {}
    for key, keys in candidates.items():
        accepted: set[str] = set()
        old = choice_in_records(
            original[key], original, historical=True, accepted=accepted, cache=historic_cache
        )
        if old and old.get("outcome") and not old.get("evidencePending"):
            votes = {
                r["key"]: r["basis"]
                for r in original[key].get("choiceRecords") or []
                if r["key"] in keys
                and r["basis"] in accepted
                and r.get("outcome") == old["outcome"]
                and not r.get("pending")
            }
            if votes:
                verified[key] = votes
    receipts: dict[str, dict[str, dict[str, str]]] = {}
    current_cache: dict[tuple[str, bool, bool], RunChoice] = {}
    while verified:
        advanced = []
        for key, votes in verified.items():
            owner = graph[key]
            now = choice_in_records(owner, graph, cache=current_cache)
            if not now or not now["prerequisitesMet"] or now.get("evidencePending"):
                continue
            advanced.append(key)
            pins = {
                k: {"original": v, "basis": now["basis"]}
                for k, v in votes.items()
                if v != now["basis"]
            }
            if not pins:
                continue
            graph[key] = dict(
                owner,
                choiceRecords=[
                    dict(r, basis=pins[r["key"]]["basis"]) if r["key"] in pins else r
                    for r in owner.get("choiceRecords") or []
                ],
            )
            current_cache.clear()
            receipts[key] = pins
        if not advanced:
            break
        for key in advanced:
            del verified[key]
    return receipts


def held_choices(choice: Any, steps: list[Any], verify_using: list[str] | None = None) -> None:
    """Validate each formula instance in a flat tracker pour, before any write."""
    definitions = [(None, choice, verify_using)] + [
        (str(s.get("key") or s["id"]), s.get("choice"), s.get("verifyUsing"))
        for s in steps
        if s.get("calls")
    ]
    scoped: dict[str | None, list[Any]] = {}
    for step in steps:
        scoped.setdefault(step.get("within"), []).append(step)
    callers = {owner for owner, _, _ in definitions}
    for within in scoped:
        if within not in callers:
            raise ValueError("step scope %s does not name a calling step" % within)
    for owner, definition, means in definitions:
        local = scoped.get(owner, [])
        names = {str(s.get("key") or s["id"]): s["id"] for s in local}
        # Keys inherited from an enclosing call are already checked by the
        # whole pour's dependency validation, outside this choice's scope.
        decoded = [
            dict(s, needs=[names[n] for n in s.get("needs") or [] if n in names]) for s in local
        ]
        held_choice(definition, decoded, means)
    for step in steps:
        if step.get("choice") and not step.get("calls"):
            raise ValueError("only a formula root or calling step holds a choice")

    if not any(definition for _, definition, _ in definitions):
        return
    every: dict[str, dict[str, Any]] = {}
    root_key = "@formula"
    keys = {str(s.get("key") or s["id"]) for s in steps}
    while root_key in keys:
        root_key += "."
    every[root_key] = {
        "id": root_key,
        "kind": "root",
        "choice": choice,
        "verifyUsing": verify_using or [],
    }
    for step in steps:
        key = str(step.get("key") or step["id"])
        every[key] = dict(step, id=key, step=step["id"], run=root_key)
    for owner, definition, _means in definitions:
        key = root_key if owner is None else owner
        names = {s["id"]: str(s.get("key") or s["id"]) for s in scoped.get(owner, [])}
        every[key]["choiceNeeds"] = [names[n] for n in (definition or {}).get("needs", [])]
    sources = choice_sources(every)
    edges: dict[str, set[str]] = {}
    for ident, item in every.items():
        dependencies = set(item.get("needs") or [])
        dependencies.update(choice_waits(item, every, sources))
        if item.get("calls"):
            dependencies.update(str(s.get("key") or s["id"]) for s in scoped.get(ident, []))
        if dependencies - every.keys():
            raise ValueError("a choice dependency names no step")
        edges[ident] = dependencies
    consumers: dict[str, list[str]] = {}
    for ident, dependencies in edges.items():
        for needed in dependencies:
            consumers.setdefault(needed, []).append(ident)
    ready = [ident for ident, dependencies in edges.items() if not dependencies]
    visited = 0
    while ready:
        ident = ready.pop()
        visited += 1
        for consumer in consumers.get(ident, []):
            edges[consumer].discard(ident)
            if not edges[consumer]:
                ready.append(consumer)
    if visited != len(every):
        raise ValueError("choice preparation or verification depends on its own outcome")


def choice_blocker(
    item: Mapping[str, Any], every: Mapping[str, Mapping[str, Any]], closing: bool = False
) -> str | None:
    """The unresolved or nonmatching choice holding an item or its enclosing call."""
    if closing and item.get("choice"):
        own = choice_in_records(item, every)
        if not own or own["status"] != "filled":
            return str(item["id"])
    seen: set[str] = set()
    at = item
    while at and str(at.get("id")) not in seen:
        seen.add(str(at.get("id")))
        if at.get("whenChoice") is not None:
            owner_id = str(at.get("within") or at.get("run") or at["id"])
            owner = every.get(owner_id) or {}
            view = choice_in_records(owner, every)
            if not view or view["status"] != "filled" or view.get("outcome") != at["whenChoice"]:
                return owner_id
        within = at.get("within")
        if within and within not in every:
            return str(within)
        at = every.get(str(within or "")) or {}
    return None


def choice_inactive(
    item: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    *,
    check_evidence: bool = True,
    historical: bool = False,
    evaluating: frozenset[str] = frozenset(),
    cache: dict[tuple[str, bool, bool], RunChoice] | None = None,
) -> bool:
    """Whether a filled choice excludes this branch from this run's completion."""
    seen: set[str] = set()
    at = item
    while at and str(at.get("id")) not in seen:
        seen.add(str(at.get("id")))
        if at.get("whenChoice") is not None:
            owner = every.get(str(at.get("within") or at.get("run") or "")) or {}
            view = choice_in_records(
                owner,
                every,
                check_evidence=check_evidence,
                evaluating=evaluating,
                cache=cache,
                historical=historical,
            )
            if view and view["status"] == "filled" and view.get("outcome") != at["whenChoice"]:
                return True
        at = every.get(str(at.get("within") or "")) or {}
    return False


def choice_reopened(
    owner: str, every: Mapping[str, Mapping[str, Any]], preparation: bool = False
) -> list[str]:
    """Reset conditional work and consumers, without descending through aggregates.

    A synthetic need of an enclosing call propagates invalidation upward, but
    does not make that call's independent children consumers of this choice.
    Only a conditional or ordinary consuming call has its descendants reset.
    """
    run = (every.get(owner) or {}).get("run") or owner
    branches = {
        i
        for i, r in every.items()
        if r.get("whenChoice") is not None and (r.get("within") or r.get("run")) == owner
    }
    if preparation:
        branches.update((every.get(owner) or {}).get("choiceNeeds") or [])
    changed, descend = {owner, *branches}, set(branches)
    while True:
        before = (set(changed), set(descend))
        for ident, item in every.items():
            if item.get("run") != run or item.get("kind") == "guard":
                continue
            below = item.get("within") in descend
            consumed = [n for n in item.get("needs") or [] if n in changed]
            if below or consumed:
                changed.add(ident)
                if below or any((every.get(n) or {}).get("within") != ident for n in consumed):
                    descend.add(ident)
        if (changed, descend) == before:
            break
    return sorted(changed - {owner})


def choice_sources(every: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    """Index each choice's verification-source IDs in their run and call scope."""
    scoped: dict[tuple[str, Any, Any], list[str]] = {}
    for ident, item in every.items():
        if item.get("step") is not None:
            key = (str(item.get("run") or ident), item.get("within") or None, item["step"])
            scoped.setdefault(key, []).append(ident)
    sources: dict[str, list[str]] = {}
    for ident, owner in every.items():
        if not owner.get("choice"):
            continue
        run = str(owner.get("run") or ident)
        scope = ident if owner.get("calls") else None
        found: set[str] = set()
        for line in owner.get("verifyUsing") or []:
            for placeholder in re.findall(r"\{\{\s*(.*?)\s*\}\}", line):
                step, dot, _ = placeholder.rpartition(".")
                if dot:
                    found.update(scoped.get((run, scope, step), ()))
        sources[ident] = sorted(found)
    return sources


def choice_waits(
    item: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    sources: Mapping[str, list[str]] | None = None,
) -> list[str]:
    """Cycle guards' virtual waits on preparation and verification inputs."""
    source_ids = choice_sources(every) if sources is None else sources
    waits: list[str] = []
    seen: set[str] = set()
    at = item
    while at and str(at.get("id")) not in seen:
        seen.add(str(at.get("id")))
        if at.get("whenChoice") is not None:
            owner = every.get(str(at.get("within") or at.get("run") or "")) or {}
            waits.extend(owner.get("choiceNeeds") or [])
            waits.extend(source_ids.get(str(owner.get("id")), ()))
        at = every.get(str(at.get("within") or "")) or {}
    return list(dict.fromkeys(waits))


def withdrawn_choice(owner: Mapping[str, Any], view: Mapping[str, Any]) -> ChoiceRecord | None:
    """Retire an observed selection once; returning to its old values cannot revive it."""
    records = list(owner.get("choiceRecords") or [])
    epoch = max((r["key"] for r in records if r.get("reopen")), default="")
    if (
        view["status"] == "stale"
        and not view.get("pending")
        and any(r.get("outcome") and not r.get("pending") and r["key"] > epoch for r in records)
    ):
        return {"key": choice_record_key(records), "basis": view["basis"], "reopen": True}
    return None


def choice_record_key(records: list[Any]) -> str:
    """A fresh append key after every key already read, with a unique suffix."""
    latest = max((int(r["key"].partition("_")[0]) for r in records), default=0)
    return "%020d_%s" % (max(time.time_ns(), latest + 1), os.urandom(8).hex())


def outstanding_needs(props: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for name, intent in props.items():
        if (
            name.startswith(LINK_INTENT)
            and isinstance(intent, dict)
            and isinstance(intent.get("needs"), str)
        ):
            ticket = name[len(LINK_INTENT) :]
            if not props.get(LINK_SETTLED + ticket):
                yield ticket, intent


def admitted_writes(props: Mapping[str, Any]) -> dict[str, set[tuple[str, str]]]:
    """Durable authorizations, indexed once per owner irrespective of its history."""
    accepted: dict[str, set[tuple[str, str]]] = {}
    for name, receipt in props.items():
        if not name.startswith(CHOICE_ADMITTED) or not isinstance(receipt, dict):
            continue
        suffix = name[len(CHOICE_ADMITTED) :]
        write, _, attempt = suffix.partition(".")
        if attempt and props.get(CHOICE_CANCELLED + attempt):
            continue
        if isinstance(receipt.get("basis"), str) and isinstance(receipt.get("outcome"), str):
            accepted.setdefault(write, set()).add((receipt["basis"], receipt["outcome"]))
    return accepted


def publication_pending(
    entry: Mapping[str, Any], props: Mapping[str, Any], accepted: Mapping[str, set[tuple[str, str]]]
) -> bool:
    if not entry.get("confirmPublication"):
        return False
    write = entry["key"]
    receipt = props.get(CHOICE_CONFIRMATION + write)
    decision = (entry["basis"], entry["outcome"])
    if not isinstance(receipt, dict) or (receipt.get("basis"), receipt.get("outcome")) != decision:
        return True
    # Before per-input admission, the owner's confirmation was itself definitive.
    return (
        "inputs" in receipt or receipt.get("requiresAdmission") is True
    ) and decision not in accepted.get(write, set())


def superseded_choice_write(
    props: Mapping[str, Any],
    key: str,
    basis: str | None,
    accepted: Mapping[str, set[tuple[str, str]]],
) -> bool:
    """A later reopen or a durable decision on revised inputs retires this attempt."""
    return any(
        n.startswith(CHOICE_WRITE)
        and isinstance(r, dict)
        and str(r.get("key", "")) > key
        and (
            r.get("reopen")
            or (
                r.get("basis") != basis
                and (r.get("basis"), r.get("outcome")) in accepted.get(r["key"], set())
            )
        )
        for n, r in props.items()
    )


def admission_finished(props: Mapping[str, Any], name: str, grant: Mapping[str, Any]) -> bool:
    write = grant["write"]
    vote = props.get(CHOICE_WRITE + write) or {}
    accepted = admitted_writes(props)
    return bool(
        superseded_choice_write(props, write, vote.get("basis"), accepted)
        or props.get(CHOICE_CANCELLED + name[len(CHOICE_GRANT) :])
        or (vote and not publication_pending(vote, props, accepted))
    )


def settle_input_grant(source: str, name: str, grant: dict[str, Any]) -> None:
    """Publish settlement where the link writer can read it, then collect the grant."""
    source = grant.get("subjectId") or source
    settled = dict(grant, settled=True)
    acknowledged = False
    try:
        call("PUT", of(source, "properties", name), settled)
        acknowledged = True
    except JiraError:
        pass
    try:
        discard_property(source, name)
    except JiraError:
        if not acknowledged:
            # Either write can settle a brief outage. A surviving registration
            # is retried from its owner's durable receipt on subsequent reads.
            with contextlib.suppress(JiraError):
                call("PUT", of(source, "properties", name), settled)


def unfinished_admission(checkout: str | None, issue: dict[str, Any]) -> bool:
    for name, grant in (issue.get("properties") or {}).items():
        if (
            not name.startswith(CHOICE_GRANT)
            or not isinstance(grant, dict)
            or not grant.get("write")
        ):
            continue  # Earlier versions retained historical registrations without an active write.
        if grant.get("settled") is True:
            with contextlib.suppress(JiraError, OSError):
                repair_ticket_waits(checkout, issue["key"], name, grant)
            continue
        owner = fetch(grant.get("ownerId") or grant["owner"])
        if owner is None:
            # A 404 can hide a live choice. Only the originating lease can
            # establish that the writer stopped without an outstanding request.
            if repair_ticket_waits(checkout, issue["key"], name, grant):
                return True
            continue
        props = owner.get("properties") or {}
        if admission_finished(props, name, grant):
            with contextlib.suppress(JiraError, OSError):
                settled = dict(grant, settled=True)
                if grant.get("origin") != repair_origin(checkout, create=False):
                    call("PUT", of(issue["id"], "properties", name), settled)
                repair_ticket_waits(checkout, issue["key"], name, settled)
            continue
        if repair_ticket_waits(checkout, issue["key"], name, grant):
            return True
    return False


def admit_choice(
    checkout: str | None,
    project: str,
    scope: dict[str, Any],
    target: "IssueTarget",
    vote: Mapping[str, Any],
    sources: dict[str, str],
) -> bool:
    """Register on every input before checking proposals. Link writers do the converse."""
    write = vote["key"]
    attempt = os.urandom(16).hex()
    name = CHOICE_GRANT + attempt
    receipt = {"basis": vote["basis"], "outcome": vote["outcome"]}
    authorization = CHOICE_ADMITTED + write + "." + attempt
    owner = target.key
    grant = {
        "owner": owner,
        "ownerId": target.native_id,
        "write": write,
        "origin": repair_origin(checkout, create=True),
    }
    uncertain = False
    with contextlib.ExitStack() as stack:
        files = []
        registered = []
        try:
            for source in sources.values():
                path = repair_lease(checkout, source, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                lease = stack.enter_context(open(path, "x+b"))
                fcntl.flock(lease, fcntl.LOCK_EX)
                files.append((path, lease))
                registered.append(source)
                call("PUT", of(source, "properties", name), dict(grant, subjectId=source))
            raw: dict[str, dict[str, Any]] = {}
            every = execution_items(
                checkout, project, scope["key"], owner=scope, evidence=raw, migrate=False
            )
            view = choice_in_records(every[owner], every) if owner in every else None
            if (
                not view
                or raw[owner].get("id") != target.native_id
                or any(raw.get(key, {}).get("id") != native for key, native in sources.items())
                or view["basis"] != vote["basis"]
                or not view["prerequisitesMet"]
                or choice_inputs(owner, view, every) != set(sources)
                or choice_write_waits(owner, view, every, raw, checkout, False)
            ):
                return False
            for _, lease in files:
                lease.write(b"submitted")
                lease.flush()
                os.fsync(lease.fileno())
            uncertain = True
            try:
                call("PUT", target.path("properties", authorization), receipt)
            except JiraError:
                # A lost acknowledgement can be recovered by exact read. Otherwise
                # retire this attempt before releasing its inputs, even if its PUT lands late.
                if (target.read().get("properties") or {}).get(authorization) != receipt:
                    call(
                        "PUT",
                        target.path("properties", CHOICE_CANCELLED + attempt),
                        {"cancelled": True},
                    )
                    uncertain = False
                    raise
            uncertain = False
            return True
        finally:
            if not uncertain:
                for source in registered:
                    settle_input_grant(source, name, dict(grant, subjectId=source))
                for path, _ in files:
                    os.unlink(path)


def record(issue: dict[str, Any], *, previous: bool = False, original_work: bool = False) -> Record:
    """An issue as the interface's record."""
    f = issue.get("fields") or {}
    labels = f.get("labels") or []
    own = (issue.get("properties") or {}).get(PROPERTY) or {}
    kind = "guard" if own.get("kind") == "guard" else "root" if "root" in labels else "task"
    status = CATEGORIES.get(
        ((f.get("status") or {}).get("statusCategory") or {}).get("key") or "", "open"
    )
    if status != "closed" and "blocked" in labels:
        status = "blocked"
    needs = [
        link["inwardIssue"]["key"]
        for link in f.get("issuelinks") or []
        if (link.get("type") or {}).get("name") == "Blocks" and link.get("inwardIssue")
    ]
    # The reason of the latest close: one written since the issue last came
    # to be done, where Jira says when that was, and none where it wrote none
    # since -- an earlier close's is not this one's.
    reason = None
    since = moment(f.get("statuscategorychangedate"))
    for comment in (f.get("comment") or {}).get("comments") or []:
        text = plain(comment.get("body"))
        made = moment(comment.get("created"))
        if since is not None and made is not None and made < since:
            continue
        if text.startswith("closed: "):
            reason = text[len("closed: ") :] or None
    name = (f.get("priority") or {}).get("name")
    assignee = f.get("assignee") or {}
    out: Record = {
        "id": issue["key"],
        "title": f.get("summary") or "",
        "kind": kind,
        "status": status,
        "priority": PRIORITIES.index(name) if name in PRIORITIES else 2,
        "parent": (f.get("parent") or {}).get("key"),
        "assignee": assignee.get("displayName") or assignee.get("accountId"),
        "reason": reason if status == "closed" else None,
        "needs": sorted(needs),
        "createdAt": f.get("created"),
        "updatedAt": f.get("updated"),
    }
    if kind == "task" and (
        own.get("runRoot")
        or any(name.startswith(ADDED_ROLE) for name in (issue.get("properties") or {}))
    ):
        out["ownsRun"] = True
    revision = (issue.get("properties") or {}).get("dotdiw.revision")
    if isinstance(revision, dict):
        revision = revision.get("value")
    writes = complete_writes(issue.get("properties") or {})
    props = issue.get("properties") or {}
    live_links = {str(link["id"]) for link in f.get("issuelinks") or [] if "id" in link}
    removed = sorted(
        name
        for name in props
        if name.startswith(REMOVED_LINK) and name[len(REMOVED_LINK) :] not in live_links
    )
    additions: set[str] = (
        set()
        if previous
        else {
            str(link["id"])
            for link in f.get("issuelinks") or []
            if (link.get("type") or {}).get("name") == "Blocks" and link.get("inwardIssue")
        }
    )
    for name, receipt in props.items():
        if name.startswith(ADDED_LINK) and isinstance(receipt, dict) and receipt.get("link"):
            additions.add(str(receipt["link"]))
        if not previous or not name.startswith(ADDING_LINK) or not isinstance(receipt, dict):
            continue
        ticket = name[len(ADDING_LINK) :]
        if props.get(LINK_SETTLED + ticket) == {"written": False}:
            continue
        earlier = set(receipt.get("before") or [])
        additions.update(
            str(link["id"])
            for link in f.get("issuelinks") or []
            if (link.get("type") or {}).get("name") == "Blocks"
            and (link.get("inwardIssue") or {}).get("key") == receipt.get("needs")
            and str(link["id"]) not in earlier
        )
    if any(
        intent.get("needs") not in needs
        and (not intent.get("preflight") or ADDING_LINK + ticket in props)
        for ticket, intent in outstanding_needs(props)
    ):
        out["evidencePending"] = True
    unrecorded = sorted(name for name in props if name.startswith(UNRECORDED_LINK))
    if isinstance(revision, str) or writes or removed or additions or unrecorded:
        parts: list[Any] = [revision if isinstance(revision, str) else None, writes]
        if removed:
            parts.append(removed)
        if additions:
            parts.append(sorted(additions))
        if unrecorded:
            parts.append(unrecorded)
        out["revision"] = hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()
        if (
            not isinstance(revision, str)
            and not removed
            and not additions
            and not unrecorded
            and all(".v2-" not in name for name in writes)
        ):
            out["revision"] = "legacy:" + out["revision"]
    description, means = read_verify_using(
        plain(f["description"]) if f.get("description") else None
    )
    if description is not None:
        out["description"] = description
    if means:
        out["verifyUsing"] = means
    if isinstance(own.get("step"), str):
        out["step"] = own["step"]
    if isinstance(own.get("claim"), dict):
        out["claim"] = own["claim"]
    if isinstance(own.get("choice"), dict):
        out["choice"] = own["choice"]
        cfg = config()
        if cfg and issue.get("id"):
            # Native issue IDs are unique within a Jira site, across its projects.
            identity = json.dumps([cfg[0], issue["id"]], separators=(",", ":"))
            out["choiceOwnerIdentity"] = hashlib.sha256(identity.encode()).hexdigest()
        if observed := observed_revision(observed_bases(props)):
            out["choiceEvidenceRevision"] = observed
    if isinstance(own.get("choiceNeeds"), list):
        out["choiceNeeds"] = list(own["choiceNeeds"])
    if isinstance(own.get("whenChoice"), str):
        out["whenChoice"] = own["whenChoice"]
    records = [
        v
        for k, v in (issue.get("properties") or {}).items()
        if k.startswith(CHOICE_WRITE)
        and isinstance(v, dict)
        and v.get("key") == k[len(CHOICE_WRITE) :]
        and isinstance(v.get("basis"), str)
    ]
    if records:
        exposed = []
        accepted = admitted_writes(props)
        pinned: dict[tuple[str, str], set[str]] = {}
        for name, receipt in props.items():
            if name.startswith(WORK_BASIS) and isinstance(receipt, dict):
                token = receipt.get("basis")
                if (
                    isinstance(token, str)
                    and isinstance(receipt.get("key"), str)
                    and isinstance(receipt.get("original"), str)
                    and name == WORK_BASIS + receipt["key"] + "." + token.removeprefix("v2:")
                ):
                    pinned.setdefault((receipt["key"], receipt["original"]), set()).add(token)
        barriers = legacy_choice_barriers(issue)
        for entry in records:
            exposed_entry = {
                k: v
                for k, v in entry.items()
                if k
                not in (
                    "nativeLinks",
                    "legacyWithdrawal",
                    "confirmPublication",
                    "repairTargets",
                    "workBasis",
                )
            }
            if entry["key"] in barriers:
                exposed_entry["requiresReopen"] = True
            if publication_pending(entry, props, accepted):
                exposed_entry["pending"] = True
            targets = pinned.get((entry["key"], entry["basis"]))
            if targets and not original_work:
                # Two observers can authenticate different snapshots concurrently.
                # Both facts survive. An ambiguous migration authorizes neither.
                exposed_entry["verifiedBasis"] = (
                    next(iter(targets)) if len(targets) == 1 else "ambiguous-work-migration"
                )
            if props.get(RETIRED_VOTE + entry["key"]) == {"basis": entry["basis"]}:
                exposed_entry["retired"] = True
            exposed.append(exposed_entry)
        out["choiceRecords"] = sorted(exposed, key=lambda r: r["key"])
    for name in ("run", "within", "calls", "guard"):
        if isinstance(own.get(name), str):
            out[name] = own[name]
    if own.get("whole") is True:
        out["whole"] = True
    values = written(issue.get("properties") or {})
    if values:
        out["values"] = values
    return out


def ready_evidence(item: Mapping[str, Any]) -> bool:
    """Which candidates need other records to establish readiness."""
    return bool(
        item.get("kind") == "root"
        or item.get("choice")
        or item.get("ownsRun")
        or item.get("run")
        or item.get("guard")
        or item.get("needs")
        or item.get("calls")
        or item.get("within")
    )


def full(
    issue: dict[str, Any],
    project: str,
    observations: "ObservedParents",
    *,
    visible_only: bool = False,
    exact_open: bool = False,
) -> dict[str, Any] | None:
    """An issue a search found, read again with every property of its own
    where it was poured for a step or holds values -- its own property says
    so -- so that its values come with it: a search answers only the
    properties it names. Ready confirms dependent candidates together with their evidence."""
    own = (issue.get("properties") or {}).get(PROPERTY) or {}
    if issue.get("whole") or not (
        (exact_open and (item := record(issue))["status"] == "open" and ready_evidence(item))
        or own.get("runRoot")
        or own.get("step")
        or own.get("values")
        or own.get("choicesInRun")
        or (issue.get("properties") or {}).get(LINK_HISTORY)
    ):
        return issue
    return listed_issue(issue["key"], project, visible_only=visible_only, observations=observations)


def full_project_rows(
    checkout: str | None, project: str, rows: list[dict[str, Any]], *, exact_open: bool = False
) -> dict[str, dict[str, Any]]:
    observations = ObservedParents(checkout)
    written_lately(checkout, observations=observations)
    with observations.batch(share_parent_reads=True):
        return {
            i["key"]: whole
            for i in rows
            if (whole := full(i, project, observations, visible_only=True, exact_open=exact_open))
            is not None
        }


def as_they_stand(
    root: str | None,
    project: str,
    found: list[dict[str, Any]],
    under: str | None = None,
    *,
    visible_only: bool = False,
    run: str | None = None,
) -> list[dict[str, Any]]:
    """The project's issues a search found, as they stand: each written of
    late through this dotdiw home read by its key in place of what the
    search has of it, and left out where it is the project's no more, or no
    longer under the issue the search was of (under); and those written of
    late that the search is still without, read by key as well. Each so
    read is whole, every property of its own with it."""
    observations = ObservedParents(root)
    with observations.batch(share_parent_reads=True):
        lately_written = written_lately(root, run=run, observations=observations)
        out = []
        for issue in found:
            if (
                run is not None
                and issue["key"] not in lately_written
                and ((issue.get("properties") or {}).get(PROPERTY) or {}).get("run") != run
            ):
                continue
            if issue["key"] in lately_written:
                fresh = listed_issue(
                    issue["key"], project, visible_only=visible_only, observations=observations
                )
                if fresh is None or (under and record(fresh).get("parent") != under):
                    continue
                issue = dict(fresh, whole=True)
            out.append(issue)
        have = {i["key"] for i in found}
        for key, above in lately_written.items():
            if key in have or (under and under not in above):
                continue
            if not key.upper().startswith(project.upper() + "-"):
                continue  # another project's key: none of this one's, unread
            fresh = listed_issue(key, project, visible_only=visible_only, observations=observations)
            if fresh is not None and not (under and record(fresh).get("parent") != under):
                out.append(dict(fresh, whole=True))
    return out


def text(value: str) -> str:
    """A value as JQL reads one: quoted, a quote or backslash within it
    escaped, so that whatever it holds -- a key handed in by a caller --
    is that one value, never more of the query."""
    return '"%s"' % value.replace("\\", "\\\\").replace('"', '\\"')


def search(jql: str, *, role_keys: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Every issue the JQL names, in pages. A page that holds no list of
    issues fails the search: it says nothing of the issues it leaves out, and
    those would be taken for not there -- an open step, for one, under a root
    about to close."""
    out: list[dict[str, Any]] = []
    token = None
    while True:
        query = {
            "jql": jql,
            "maxResults": 100,
            "fields": FIELDS,
            "properties": ",".join((PROPERTY, "dotdiw.revision", LINK_HISTORY, *role_keys)),
        }
        if token:
            query["nextPageToken"] = token
        page = call("GET", "/rest/api/3/search/jql", query=query)
        issues = page.get("issues") if isinstance(page, dict) else None
        if not isinstance(issues, list):
            raise JiraError(200, "a search page that holds no list of issues")
        out.extend(issues)
        token = page.get("nextPageToken")
        if not token or page.get("isLast"):
            return out


def read_issue(key: str) -> dict[str, Any] | None:
    """Read Jira's full response, which may give the current key for a former key."""
    try:
        issue: dict[str, Any] = call("GET", of(key), query={"fields": FIELDS, "properties": "*all"})
        actual = issue.get("key")
        fields = issue.get("fields") or {}
        if isinstance(fields.get("labels"), list):
            fields["labels"] = sorted(set(fields["labels"]))
        if fields.get("issuelinks"):
            fields["issuelinks"] = sorted(
                fields["issuelinks"],
                key=lambda link: (str(link.get("id", "")), json.dumps(link, sort_keys=True)),
            )
        return issue if isinstance(actual, str) else None
    except JiraError as e:
        if e.status == 404:
            return None
        raise


def fetch(
    key: str,
    observations: "ObservedParents | None" = None,
    *,
    project: str | None = None,
    verify_parent: bool = False,
) -> dict[str, Any] | None:
    if observations is not None and observations.pending is None:
        observations.reset_relationships()
        written_lately(observations.checkout, observations=observations)
    issue = read_issue(key)
    if (
        project is not None
        and issue
        and (issue["fields"].get("project") or {}).get("key") != project
    ):
        return None
    if observations is not None and issue is not None:
        parent = issue["fields"].get("parent") or {}
        if verify_parent and parent.get("key") and not parent.get("id") and reported_holder(issue):
            observations.retain(key, issue, first=True)
        else:
            observations.observe_full(key, issue)
    if issue and (
        issue.get("id") == key if key.isdecimal() else issue["key"].casefold() == key.casefold()
    ):
        return issue
    return None


ParentReference = tuple[str | None, str | None]
ParentState = tuple[str | None, str | None, str | None, str | None, int, frozenset[ParentReference]]


class HistoricalParent(NamedTuple):
    parent: str
    parent_id: str | None
    observed_at: float | None
    recorded_at: float
    possible_ids: frozenset[str] = frozenset()


class ParentRecovery(NamedTuple):
    child: str
    parent: str
    parent_id: str | None = None
    observed_at: float | None = None
    confirmed_by: str | None = None
    audit_ref: str | None = None
    recorded_at: float | None = None


class KeyHolder(NamedTuple):
    key: str
    issue_id: str
    start: int | None  # None adds a candidate without superseding an observed holder.


def issue_time(key: str, value: Any) -> str | None:
    if not value:
        return None
    try:
        instant = datetime.datetime.fromisoformat(value)
        if instant.tzinfo is None:
            raise ValueError
        return instant.astimezone(datetime.UTC).isoformat()
    except (TypeError, ValueError) as error:
        raise JiraError(200, "Invalid Jira update timestamp on %s." % key) from error


def reported_holder(value: Any) -> KeyHolder | None:
    """A key and native ID present together identify a possible holder of that spelling."""
    if isinstance(value, Mapping):
        key, ident = value.get("key"), value.get("id")
        if isinstance(key, str) and key and isinstance(ident, str) and ident.isdecimal():
            return KeyHolder(key, ident, None)
    return None


class ParentReading(NamedTuple):
    key: str
    issue_id: str
    former: str | None
    parent: str | None
    parent_id: str | None
    updated: str | None
    before: ParentState
    legacy_receipt: ParentRecovery | None = None
    alternatives: frozenset[ParentReference] = frozenset()
    inferred_parent: bool = False
    holder_checks: tuple[tuple[str, int], ...] = ()
    direct_holders: tuple[KeyHolder, ...] = ()
    move_ticket: str | None = None


class ListedParent(ParentReading):
    """An exact issue row whose relationship can be superseded before listing finishes."""

    __slots__ = ()


ParentObservation = ParentReading | KeyHolder


def parent_journal_entry(row: Mapping[str, Any]) -> bool:
    return "observedParent" in row or "parentKeyHolders" in row


class ObservedParents:
    """Retain exact changes to known parent relationships across Jira reads."""

    def __init__(self, checkout: str | None):
        self.checkout = checkout
        self.member_runs: dict[str, str | None] = {}
        self.pending: list[ParentObservation] | None = None
        self.batch_parent_ids: dict[str, str | None] | None = None
        self.reset_relationships()

    def reset_relationships(self) -> None:
        self.parents: dict[str, str | None] = {}
        self.aliases: dict[str, str] = {}  # preceding journals only recorded keys
        self.issue_ids: dict[str, str] = {}
        # For each spelling, the latest observation number for each native holder.
        self.key_holders: dict[str, dict[str, int]] = {}
        self.concurrent_holders: dict[str, set[str]] = {}
        self.current_by_id: dict[str, str] = {}

        self.parent_ids: dict[str, str] = {}
        self.move_tickets: dict[str, str] = {}
        self.revisions: dict[str, str] = {}
        self.identity_revisions: dict[str, str] = {}
        self.generations: dict[str, int] = {}
        self.conflicts: dict[str, set[ParentReference]] = {}
        self.recovered: dict[str, dict[tuple[str, str], ParentRecovery]] = {}
        self.legacy: dict[tuple[str, ...], HistoricalParent] = {}

    def parent_key(self, child: str) -> str | None:
        parent = self.parents.get(child)
        if not parent:
            return None
        ident = self.parent_ids.get(self.issue_ids.get(child, ""))
        return self.resolved_parent(parent, ident) if ident else parent

    def resolved_parent(self, key: str, ident: str | None) -> str:
        if not ident:
            return self.current_key(key)
        if ident in self.current_by_id:
            return self.current_by_id[ident]
        # The native ID remains a lookup key even before the new spelling is known.
        return ident if self.issue_ids.get(key, ident) != ident else key

    def state(self, ident: str) -> ParentState:
        key = self.current_by_id.get(ident)
        return (
            key,
            self.parents.get(key or ""),
            self.parent_ids.get(ident),
            self.revisions.get(ident),
            self.generations.get(ident, 0),
            frozenset(self.conflicts.get(ident, ())),
        )

    def disputed_parents(self) -> Iterator[tuple[str, str]]:
        for ident, alternatives in self.conflicts.items():
            for parent, native_id in alternatives:
                if parent:
                    yield (
                        self.current_by_id[ident],
                        (self.resolved_parent(parent, native_id) if native_id else parent),
                    )

    def referenced_parents(self) -> set[str | None]:
        """Keys and native IDs that can identify a parent of a retained sign-off."""
        refs = set(self.parents.values())
        refs.update(self.parent_ids.values())
        for alternatives in self.conflicts.values():
            for key, ident in alternatives:
                refs.update((key, ident))
        for hold in self.legacy.values():
            refs.update((hold.parent, hold.parent_id))
            refs.update(hold.possible_ids)
        return refs

    def disputed_id(self, key: str) -> str | None:
        ident = self.issue_ids.get(key, key)
        return ident if ident in self.conflicts else None

    def legacy_holds(self) -> Iterator[tuple[tuple[str, ...], str]]:
        for names, hold in self.legacy.items():
            ids = [self.issue_ids[name] for name in names if name in self.issue_ids]
            # One occupant of one spelling is compatible with key reuse.
            if len(set(ids)) == len(ids):
                yield names, self.resolved_parent(hold.parent, hold.parent_id)

    def unresolved(self) -> Iterator[tuple[tuple[str, ...], str]]:
        for names, parent in self.legacy_holds():
            yield names, parent
            hold = self.legacy[names]
            for ident in hold.possible_ids:
                candidate = self.resolved_parent(hold.parent, ident)
                if candidate != parent:
                    yield names, candidate
        for child, parent in self.disputed_parents():
            yield (child,), parent

    @contextlib.contextmanager
    def batch(self, *, share_parent_reads: bool = False) -> Iterator[None]:
        self.pending = []
        self.batch_parent_ids = {} if share_parent_reads else None
        try:
            yield
        finally:
            anchors, self.batch_parent_ids = self.batch_parent_ids, None
            changed = {}
            for key, first_id in (anchors or {}).items():
                if first_id is not None and (last_id := self.read_holder(key)) != first_id:
                    changed[key] = frozenset(((key, first_id), (key, last_id)))
            readings, self.pending = self.pending, None
            if changed and readings:
                readings = [
                    r._replace(parent_id=None, alternatives=r.alternatives | changed[r.parent])
                    if isinstance(r, ParentReading) and r.inferred_parent and r.parent in changed
                    else r
                    for r in readings
                ]
            if readings:
                wrote(self.checkout, readings[0].key, observations=readings, snapshot=self)
            if changed:
                raise RunChanged(next(iter(changed)))

    def observe_identity(
        self, requested: str | None, issue: Mapping[str, Any] | None, start: int | None
    ) -> str | None:
        """Keep explicit identities even when Jira cannot confirm the requested spelling."""
        if not issue:
            return None
        observations: list[ParentObservation] = []
        exact_id = None
        if holder := reported_holder(issue):
            current, ident, _ = holder
            if requested is not None:
                if requested.casefold() == current.casefold():
                    holder = holder._replace(start=start)
                    exact_id = ident
                else:
                    holder = holder._replace(start=self.holder_generation(current))
                    if not requested.isdecimal():
                        observations.append(KeyHolder(requested, ident, None))
            observations.append(holder)
        if parent := reported_holder((issue.get("fields") or {}).get("parent")):
            observations.append(parent)
        self.publish_identities(observations)
        return exact_id

    def observe_full(self, requested: str, issue: Mapping[str, Any]) -> None:
        holder = reported_holder(issue)
        parent = reported_holder((issue.get("fields") or {}).get("parent"))
        if holder is None:
            if parent is not None:
                self.publish_identities([parent])
            return
        current, ident, _ = holder
        holders = [holder._replace(start=self.holder_generation(current))]
        if requested.casefold() != current.casefold() and not requested.isdecimal():
            holders.append(KeyHolder(requested, ident, None))
        if parent:
            holders.append(parent._replace(start=self.holder_generation(parent.key)))
        _, parent_key = projected_parent(issue)
        reading = ListedParent(
            current,
            ident,
            requested
            if requested.casefold() != current.casefold() and not requested.isdecimal()
            else None,
            parent_key,
            parent.issue_id if parent else None,
            issue_time(current, issue["fields"].get("updated")),
            self.state(ident),
            direct_holders=tuple(holders),
            move_ticket=(issue.get("properties") or {}).get(PARENT_CURRENT),
        )
        self.publish_identities([reading])

    def publish_identities(self, observations: list[ParentObservation]) -> None:
        if observations:
            if self.pending is None:
                wrote(self.checkout, observations[0].key, observations=observations, snapshot=self)
            else:
                self.pending.extend(observations)

    def read_holder(self, key: str) -> str | None:
        start = self.holder_generation(key)
        return self.observe_identity(key, parent_projection(key), start)

    def lookup_parent_id(self, key: str) -> str | None:
        if self.batch_parent_ids is None:
            return self.read_holder(key)
        if key not in self.batch_parent_ids:
            self.batch_parent_ids[key] = self.read_holder(key)
        return self.batch_parent_ids[key]

    def current_key(self, key: str) -> str:
        while key in self.aliases:
            key = self.aliases[key]
        return self.current_by_id.get(self.issue_ids.get(key, ""), key)

    def restore(
        self, current: str, parent: str | None, former: Iterable[str], issue_id: str | None
    ) -> None:
        """Replay old key-based receipts and site-scoped native issue identities."""
        if issue_id:
            previous = self.current_by_id.get(issue_id)
            if previous != current and previous is not None:
                self.parents.pop(previous, None)
            for key in (current, *former):
                other = self.issue_ids.get(key)
                if other and other != issue_id and self.current_by_id[other] == key:
                    # The spelling was reused before we learned where the old
                    # issue went. Its native ID is itself an exact Jira GET key.
                    self.current_by_id[other] = other
                    self.parents[other] = self.parents.pop(key)
                    self.issue_ids[other] = other
                if key != current:
                    self.parents.pop(key, None)
                self.aliases.pop(key, None)
                self.issue_ids[key] = issue_id
            self.current_by_id[issue_id] = current
        else:
            previous = self.current_key(current)
            self.aliases.pop(current, None)
            for key in (previous, *former):
                terminal = self.current_key(key)
                if terminal != current:
                    self.aliases[terminal] = current
                    self.parents.pop(terminal, None)
        self.parents[current] = parent

    def replay_journal(self, rows: Iterable[dict[str, Any]]) -> None:
        legacy: dict[str, set[str]] = {}
        former_holders: dict[str, set[str]] = {}
        for row in rows:
            self.replay(row)
            if ident := row.get("issueId"):
                for key in row.get("formerKeys", ()):
                    former_holders.setdefault(key, set()).add(ident)
            if not row.get("conflictHoldersRecorded"):
                for key, ident in row.get("parentConflict", ()):
                    if key and ident:
                        legacy.setdefault(key, set()).add(ident)
        # An older writer could record a verified spelling only in formerKeys.
        # Seed the starting candidates of in-flight reads without publishing a
        # new observation or reviving a holder already superseded in the ledger.
        for key, ids in former_holders.items():
            missing = ids - self.key_holders.get(key, {}).keys()
            if missing:
                legacy.setdefault(key, set()).update(missing)
        # A previous writer kept some native identities only on the child whose
        # reads disagreed. Recover those possibilities without inventing a new
        # observation or settling another child's attachment.
        for key, ids in legacy.items():
            possible = self.possible_holders(key) | ids
            holders = self.key_holders.setdefault(key, {})
            for ident in ids:
                holders.setdefault(ident, 0)
            if len(possible) > 1:
                self.concurrent_holders[key] = possible
        self.extend_unresolved_parents(former_holders)

    def replay(self, row: dict[str, Any]) -> None:
        if "parentKeyHolders" in row:
            self.key_holders = {key: dict(ids) for key, ids in row["parentKeyHolders"].items()}
            self.identity_revisions.update(row.get("identityRevisions", {}))
            # The older ledger counted response arrivals without recording which
            # lookups overlapped. Its largest count cannot settle a reused key.
            peers = row.get("concurrentHolders", self.key_holders)
            self.concurrent_holders = {key: set(ids) for key, ids in peers.items() if len(ids) > 1}
            return
        if row.get("legacyHold") or (not row.get("issueId") and row.get("observedParent")):
            names = tuple(sorted({row["key"], *row.get("formerKeys", ())}))
            if row.get("legacyHold"):
                # Earlier compactors stamped the rewrite time and inferred the ID
                # from the current occupant. Neither establishes the old relationship.
                self.legacy[names] = HistoricalParent(
                    row["observedParent"],
                    row.get("parentId") if "receiptAt" in row else None,
                    row.get("receiptAt"),
                    row["at"],
                    frozenset(row.get("possibleParentIds", ())),
                )
                return
            self.legacy.setdefault(
                names,
                HistoricalParent(row["observedParent"], row.get("parentId"), row["at"], row["at"]),
            )
        if ident := row.get("issueId"):
            # Old receipts retain identities without an observation number.
            for key, holder in ((row["key"], ident), (row["observedParent"], row.get("parentId"))):
                if key and holder:
                    self.key_holders.setdefault(key, {}).setdefault(holder, 0)
            if row.get("parentId"):
                self.parent_ids[ident] = row["parentId"]
            if ticket := row.get("observedMove"):
                self.move_tickets[ident] = ticket
            for key, parent in row.get("recoveredParents", ()):
                self.recovered.setdefault(ident, {})[key, parent] = ParentRecovery(key, parent)
            for entry in row.get("parentRecoveries", ()):
                binding = ParentRecovery(**entry)
                self.recovered.setdefault(ident, {})[binding.child, binding.parent] = binding
            # Older journals sometimes copied a timestamp from a different parent.
            self.generations[ident] = row.get("parentGeneration", 0)
            if alternatives := row.get("parentConflict"):
                self.conflicts[ident] = {(key, native_id) for key, native_id in alternatives}
            dated = not row["observedParent"] or row.get("parentTimeVerified")
            if (
                dated
                and self.generations[ident]
                and ident not in self.conflicts
                and row.get("parentUpdated")
            ):
                self.revisions[ident] = row["parentUpdated"]
        self.restore(
            row["key"], row["observedParent"], row.get("formerKeys", ()), row.get("issueId")
        )
        # A new observation of the current key does not verify the identity
        # of every alias inherited from a key-only journal.
        for old in row.get("unverifiedKeys", ()):
            if old != row["key"] and old not in self.issue_ids:
                self.aliases[old] = row["key"]

    def receipts(self, site: str, now: float) -> Iterator[dict[str, Any]]:
        if self.key_holders:
            yield {
                "site": site,
                "at": now,
                "parentKeyHolders": self.key_holders,
                "identityRevisions": self.identity_revisions,
                "concurrentHolders": {k: sorted(ids) for k, ids in self.concurrent_holders.items()},
            }
        former: dict[str, list[str]] = {}
        unverified: dict[str, list[str]] = {}
        for key in self.aliases.keys() | self.issue_ids.keys():
            current = self.current_key(key)
            if current != key:
                group = (
                    unverified
                    if current in self.issue_ids and key not in self.issue_ids
                    else former
                )
                group.setdefault(current, []).append(key)
        for names, _ in self.legacy_holds():
            hold = self.legacy[names]
            yield {
                "site": site,
                "key": names[0],
                "formerKeys": names[1:],
                "legacyHold": True,
                "observedParent": hold.parent,
                "parentId": hold.parent_id,
                **({"possibleParentIds": sorted(hold.possible_ids)} if hold.possible_ids else {}),
                "receiptAt": hold.observed_at,
                "at": hold.recorded_at,
            }
        for key, parent in self.parents.items():
            ident = self.issue_ids.get(key, "")
            yield {
                "site": site,
                "key": key,
                "observedParent": parent,
                "at": now,
                "issueId": self.issue_ids.get(key),
                "parentId": self.parent_ids.get(ident),
                "parentUpdated": self.revisions.get(ident),
                **({"parentTimeVerified": True} if ident in self.revisions else {}),
                "parentGeneration": self.generations.get(ident, 0),
                **(
                    {"observedMove": self.move_tickets[ident]} if ident in self.move_tickets else {}
                ),
                **(
                    {
                        "conflictHoldersRecorded": True,
                        "parentConflict": sorted(
                            alternatives, key=lambda pair: (pair[0] or "", pair[1] or "")
                        ),
                    }
                    if (alternatives := self.conflicts.get(ident))
                    else {}
                ),
                **(
                    {
                        "recoveredParents": sorted(recovered),
                        "parentRecoveries": [recovered[k]._asdict() for k in sorted(recovered)],
                    }
                    if (recovered := self.recovered.get(ident))
                    else {}
                ),
                "formerKeys": sorted(former.get(key, [])),
                "unverifiedKeys": sorted(unverified.get(key, [])),
            }

    def retain(
        self,
        requested: str,
        issue: Mapping[str, Any],
        *,
        first: bool = False,
        legacy_receipt: ParentRecovery | None = None,
        checked_parent: tuple[str, dict[str, Any]] | None = None,
    ) -> None:
        with self.batch() if self.pending is None else contextlib.nullcontext():
            self.retain_child(requested, issue, first, legacy_receipt, checked_parent)

    def retain_child(
        self,
        requested: str,
        issue: Mapping[str, Any],
        first: bool,
        legacy_receipt: ParentRecovery | None,
        checked_parent: tuple[str, dict[str, Any]] | None,
    ) -> None:
        current, parent = projected_parent(issue)
        issue_id = issue.get("id")
        former = (
            requested
            if not requested.isdecimal() and requested.casefold() != current.casefold()
            else None
        )
        if not isinstance(issue_id, str) or not issue_id:
            if first or former or current in self.issue_ids:
                raise RunChanged(requested)
            return
        if not (
            first
            or former
            or current in self.parents
            or current in self.issue_ids
            or issue_id in self.current_by_id
        ):
            return
        before = self.state(issue_id)
        parent_id = (issue["fields"].get("parent") or {}).get("id")
        alternatives: set[ParentReference] = set()
        disagreed = False
        inferred_parent = False
        disputed_key = None
        updated = issue["fields"].get("updated")
        if parent and not parent_id:
            # A lookup can find a replacement before the child can be read
            # again. The holders at the start still matter if confirmation fails.
            alternatives.update((parent, ident) for ident in self.possible_holders(parent))
            candidate = (
                self.lookup_parent_id(parent) if checked_parent is None else checked_parent[0]
            )
            if candidate is not None:
                inferred_parent = True
                # Anchor the second observation to the child, even if either
                # issue changed keys between the first observation and this one.
                requested_child = issue_id if requested == issue_id else current
                again = (
                    parent_projection(requested_child)
                    if checked_parent is None
                    else checked_parent[1]
                )
                if again is None and former:
                    requested_child = former
                    again = parent_projection(former)
                if (again is not None and again.get("id") != issue_id) or (
                    again is None and issue_id in self.conflicts
                ):
                    if again is not None:
                        self.observe_identity(
                            requested_child, again, self.holder_generation(requested_child)
                        )
                    requested_child = issue_id
                    again = parent_projection(issue_id)
                if again and again.get("id") == issue_id:
                    child_key, above = projected_parent(again)
                    if child_key != current:
                        self.observe_identity(
                            requested_child, again, self.holder_generation(requested_child)
                        )
                    above_id = (again["fields"].get("parent") or {}).get("id")
                    updated = again["fields"].get("updated")
                    if child_key == current and above == parent and above_id in (None, candidate):
                        # An ID on the child is direct evidence. Otherwise the
                        # lookup of its parent key must bracket the child read.
                        if above_id:
                            parent_id = above_id
                            inferred_parent = False
                        elif self.batch_parent_ids is not None:
                            parent_id = candidate
                        else:
                            last_id = self.read_holder(parent)
                            if candidate == last_id:
                                parent_id = candidate
                            else:
                                disagreed = True
                                alternatives.add((parent, last_id))
                    else:
                        disagreed = True
                        if above and above_id:
                            assert self.pending is not None
                            self.pending.append(
                                KeyHolder(above, above_id, self.holder_generation(above))
                            )
                        elif above:
                            disputed_key = above
                            alternatives.update(
                                (above, ident) for ident in self.possible_holders(above)
                            )
                            alternatives.add((above, self.issue_ids.get(above)))
                            alternatives.add((above, None))
                        alternatives.add(
                            (above, above_id or (self.lookup_parent_id(above) if above else None))
                        )
                if parent_id is None:
                    alternatives.add((parent, candidate))
        updated = issue_time(current, updated)
        direct = [KeyHolder(current, issue_id, self.holder_generation(current))]
        if former and not former.isdecimal():
            direct.append(KeyHolder(former, issue_id, None))
        if parent and parent_id and not inferred_parent:
            direct.append(KeyHolder(parent, parent_id, self.holder_generation(parent)))
        reading = ParentReading(
            current,
            issue_id,
            former,
            parent,
            parent_id,
            updated,
            before,
            legacy_receipt,
            frozenset(alternatives),
            inferred_parent,
            tuple(
                (key, self.holder_generation(key))
                for key in {parent if inferred_parent or not parent_id else None, disputed_key}
                if key is not None
            ),
            tuple(direct),
            (issue.get("properties") or {}).get(PARENT_CURRENT),
        )
        assert self.pending is not None
        self.pending.append(reading)
        self.apply(reading)
        if disagreed:
            raise RunChanged(current)

    def holder_generation(self, key: str) -> int:
        return max(self.key_holders.get(key, {}).values(), default=0)

    def possible_holders(self, key: str) -> set[str]:
        if key in self.concurrent_holders:
            return self.concurrent_holders[key]
        holders = self.key_holders.get(key, {})
        latest = max(holders.values(), default=0)
        return {ident for ident, revision in holders.items() if revision == latest}

    def remember_holder(self, observation: KeyHolder) -> None:
        key, ident, start = observation
        holders = self.key_holders.setdefault(key, {})
        # A response can supersede only sightings already published when its
        # read began. Arrival order alone cannot order overlapping lookups.
        possible = {
            other for other in self.possible_holders(key) if start is None or holders[other] > start
        }
        possible.add(ident)
        holders[ident] = max(holders.values(), default=0) + 1
        if len(possible) > 1:
            self.concurrent_holders[key] = possible
        else:
            self.concurrent_holders.pop(key, None)

    def extend_unresolved_parents(self, observed: dict[str, set[str]]) -> None:
        # A possible parent keeps work held; it cannot identify the historical
        # child or provide an authenticated parent ID for recovery.
        for names, hold in self.legacy.items():
            if hold.parent_id is None:
                candidates = hold.possible_ids.union(
                    self.possible_holders(hold.parent), observed.get(hold.parent, ())
                )
                if candidates != hold.possible_ids:
                    self.legacy[names] = hold._replace(possible_ids=candidates)
        for possible in self.conflicts.values():
            for key, ident in tuple(possible):
                if key and ident is None:
                    possible.update((key, native) for native in self.possible_holders(key))
                    possible.update((key, native) for native in observed.get(key, ()))

    def check_holders(self, reading: ParentReading) -> ParentReading:
        alternatives: set[ParentReference] = {
            (key, ident)
            for key, start in reading.holder_checks
            for ident, revision in self.key_holders.get(key, {}).items()
            if revision > start and (key, ident) != (reading.parent, reading.parent_id)
        }
        if alternatives:
            alternatives.add((reading.parent, reading.parent_id))
            return reading._replace(
                parent_id=None, updated=None, alternatives=reading.alternatives | alternatives
            )
        return reading

    def apply(self, reading: ParentReading) -> None:
        known = self.state(reading.issue_id)
        version = known[3]
        updated = reading.updated
        latest = max(version or "", self.identity_revisions.get(reading.issue_id, ""))
        if updated and updated < latest:
            raise RunChanged(reading.key)
        # The source revision can rule out a delayed response even if its key-only
        # parent cannot date a confirmed attachment.
        if reading.parent and not reading.parent_id:
            reading = reading._replace(updated=None)
        target = (reading.key, reading.parent, reading.parent_id)
        overlapping = known != reading.before
        if (
            isinstance(reading, ListedParent)
            and not reading.parent_id
            and known[:2] == target[:2]
            and reading.parent
        ):
            # A projection repeating the same spelling cannot settle its native
            # identity. Keep the previously verified ID and any competing holds below.
            overlapping = False
        if overlapping and (known[:3] != target or known[5]):
            if not (version and reading.updated and reading.updated > version):
                # Neither receipt establishes which edge is current. Keep both
                # obligations until a read begun after this conflict settles it.
                self.conflicts.setdefault(reading.issue_id, set()).update(
                    (known[1:3], target[1:3]), reading.alternatives
                )
                self.generations[reading.issue_id] = known[4] + 1
                self.revisions.pop(reading.issue_id, None)
                raise UnorderedParentRead(reading.key)
        if updated:
            self.identity_revisions[reading.issue_id] = updated
        if reading.legacy_receipt:
            binding = reading.legacy_receipt
            old, parent = binding.child, binding.parent
            hold = self.legacy.get((old,))
            recorded = self.recovered.setdefault(reading.issue_id, {})
            if hold is not None:
                if (
                    hold.parent != parent
                    or (hold.parent_id and hold.parent_id != binding.parent_id)
                    or hold.observed_at != binding.observed_at
                    or hold.recorded_at != binding.recorded_at
                ):
                    raise RunChanged(old)
                if reading.parent and not reading.parent_id:
                    candidates = self.conflicts.setdefault(reading.issue_id, set())
                    if not binding.parent_id:
                        candidates.add((hold.parent, None))
                    candidates.update((hold.parent, ident) for ident in hold.possible_ids)
                    if binding.parent_id:
                        candidates.add((hold.parent, binding.parent_id))
                del self.legacy[(old,)]
                recorded[old, parent] = binding
                if old != reading.key and old not in self.issue_ids:
                    self.parents.pop(old, None)
                    self.aliases.pop(old, None)
            elif (old, parent) not in recorded:
                raise RunChanged(old)
            elif binding.confirmed_by and not recorded[old, parent].confirmed_by:
                recorded[old, parent] = binding
        self.restore(
            reading.key,
            reading.parent,
            (reading.former,) if reading.former else (),
            reading.issue_id,
        )
        if reading.parent_id:
            self.parent_ids[reading.issue_id] = reading.parent_id
        else:
            self.parent_ids.pop(reading.issue_id, None)
        if reading.parent and not reading.parent_id:
            alternatives = self.conflicts.setdefault(reading.issue_id, set())
            alternatives.add((reading.parent, None))
            alternatives.update(reading.alternatives)
            if prior_id := self.issue_ids.get(reading.parent):
                alternatives.add((reading.parent, prior_id))
            if known[1] == reading.parent and known[2]:
                alternatives.add((reading.parent, known[2]))
        else:
            self.conflicts.pop(reading.issue_id, None)
        # Agreement with an undated observation cannot date it retroactively.
        if reading.updated and (not overlapping or version is not None):
            self.revisions[reading.issue_id] = reading.updated
        else:
            self.revisions.pop(reading.issue_id, None)
        # Even confirmation of the same edge intervenes between a concurrent
        # reader's snapshot and its write. A projection has no timestamp of its own.
        self.generations[reading.issue_id] = known[4] + 1
        if reading.move_ticket and reading.issue_id not in self.conflicts:
            self.move_tickets[reading.issue_id] = reading.move_ticket
        # A match established in this transaction survives future key reuse.
        for names in list(self.legacy):
            ids = [self.issue_ids[n] for n in names if n in self.issue_ids]
            if len(ids) != len(set(ids)):
                del self.legacy[names]


def check_historical_key(changelog: Any, key: str, observed_at: float | None) -> float | None:
    """Verify the receipt key backwards through Jira history and return its latest timestamp."""
    if changelog is None:
        return None
    if not isinstance(changelog, dict):
        raise ValueError("Invalid Jira key history in the export.")
    histories = changelog.get("histories", changelog.get("values"))
    if not isinstance(histories, list):
        raise ValueError("The exported changelog must contain Jira issue histories.")
    start = changelog.get("startAt", 0)
    if not isinstance(start, int) or start < 0:
        raise ValueError("Invalid start of the exported key history.")
    end = start + len(histories)
    total = changelog.get("total", end)
    if not isinstance(total, int) or end > total:
        raise ValueError("Invalid length of the exported key history.")
    expanded = "histories" in changelog
    more = end < total or changelog.get("isLast") is False or bool(changelog.get("nextPage"))
    if expanded:
        # Issue expansion exposes at most the most recent 100 groups. Even
        # a reported total of 100 can describe only that window.
        missing_older = (
            more
            or len(histories) == 100
            or ("total" not in changelog and len(histories) == changelog.get("maxResults"))
        )
        missing_newer = start > 0
    else:
        # The dedicated changelog endpoint pages forward from the oldest group.
        missing_older = start > 0
        missing_newer = more or ("total" not in changelog and changelog.get("isLast") is not True)
    changes = []
    times = []
    for history in histories:
        if not isinstance(history, dict) or not isinstance(history.get("items"), list):
            raise ValueError("Invalid change group in the exported key history.")
        date = moment(history.get("created"))
        if date is None:
            raise ValueError("Missing or invalid timestamp in the exported key history.")
        when = date.timestamp()
        times.append(when)
        # Jira group IDs order distinct changes with the same timestamp.
        group = str(history.get("id", ""))
        for item in history["items"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid change in the exported key history.")
            if (
                item.get("fieldtype", "jira") != "jira"
                or str(item.get("fieldId") or item.get("field", "")).casefold() != "key"
            ):
                continue
            before = item.get("fromString") or item.get("from")
            after = item.get("toString") or item.get("to")
            if not isinstance(before, str) or not isinstance(after, str):
                raise ValueError("The exported key change must name both issue keys.")
            changes.append(
                (when, int(group) if group.isdecimal() else 0, before.casefold(), after.casefold())
            )
    if observed_at is None:
        if not changes and not missing_older and not missing_newer:
            return None
        raise ValueError(
            "The receipt time is unknown. Supply an audited historical key confirmation."
        )
    if missing_older or missing_newer:
        ordered = sorted(times)
        if times != ordered and not (expanded and times == ordered[::-1]):
            raise ValueError("The exported key history is not ordered.")
    # An omitted adjacent page may include another change at the same instant.
    if (missing_older and (not times or min(times) >= observed_at)) or (
        missing_newer and (not times or max(times) <= observed_at)
    ):
        raise ValueError("The exported key history does not cover the receipt date.")
    current = None if missing_newer else key.casefold()
    # Preserve Jira's order within a change group. Undo the last change first.
    for when, _, before, after in reversed(sorted(changes, key=lambda change: change[:2])):
        if current is not None and current != after:
            raise ValueError("The exported key changes disagree about the issue's key.")
        if when <= observed_at:
            current = after
            break
        current = before
    if current != key.casefold():
        raise ValueError("The issue did not hold the receipt key at that time in the export.")
    return max(times, default=None)


def recover_legacy_parent(root: str, archived: Any) -> None:
    """Bind a one-key receipt using an independently retained, same-site Jira issue export."""
    if not isinstance(archived, dict) or not isinstance(archived.get("self"), str):
        raise ValueError("Supply the original Jira issue export with its self URL.")
    ident = archived.get("id")
    site, _, endpoint = archived["self"].rpartition("/rest/api/")
    if endpoint not in {f"2/issue/{ident}", f"3/issue/{ident}"}:
        raise ValueError("The archived issue URL must identify its numeric ID.")
    old, parent = projected_parent(archived)
    if not parent:
        raise ValueError("The archived issue must identify the recorded parent.")
    bind_historical_parent(
        root,
        site,
        ident,
        old,
        parent,
        archived_parent=archived["fields"]["parent"],
        archived_created=archived["fields"].get("created"),
        archived_updated=archived["fields"].get("updated"),
        changelog=archived.get("changelog"),
    )


def bind_historical_parent(
    root: str,
    site: str,
    ident: object,
    old: str,
    parent: str,
    *,
    archived_parent: Mapping[str, Any] | None = None,
    archived_created: str | None = None,
    archived_updated: str | None = None,
    changelog: Any = None,
    confirmed_by: str | None = None,
    audit_ref: str | None = None,
) -> None:
    """The original ID comes from historical evidence; the live read confirms that same ID."""
    cfg = config()
    if not cfg or not project_of(root):
        raise ValueError("Open the Jira checkout with its configured credentials.")
    if site.rstrip("/") != cfg[0]:
        raise ValueError("The historical site must match this checkout’s configured Jira site.")
    if not isinstance(ident, str) or not re.fullmatch(r"[1-9][0-9]*", ident):
        raise ValueError("Supply the original numeric Jira issue ID.")
    if archived_parent is None and not ((confirmed_by or "").strip() and (audit_ref or "").strip()):
        raise ValueError("Supply the confirming operator and the historical audit reference.")
    observations = ObservedParents(root)
    written_lately(root, observations=observations)
    hold = observations.legacy.get((old,))
    previous = observations.recovered.get(ident, {}).get((old, parent))
    if hold and hold.parent == parent:
        parent_id = hold.parent_id or (archived_parent or {}).get("id")
        binding = ParentRecovery(
            old, parent, parent_id, hold.observed_at, confirmed_by, audit_ref, hold.recorded_at
        )
        if hold.observed_at is None and archived_parent is not None:
            raise ValueError(
                "The original receipt time was lost. "
                "Supply an operator-confirmed ID and audit reference."
            )
    elif previous and hold is None:
        binding = previous
        if confirmed_by and not binding.confirmed_by:
            binding = binding._replace(confirmed_by=confirmed_by, audit_ref=audit_ref)
    else:
        raise ValueError("No one-key receipt matches the given child and parent keys.")
    if (
        archived_parent is not None
        and binding.parent_id
        and archived_parent.get("id") != binding.parent_id
    ):
        raise ValueError("The archived parent must match the receipt's native parent ID.")
    history_through = check_historical_key(changelog, old, binding.observed_at)
    issue = read_issue(ident)
    if not issue or issue.get("id") != ident:
        raise ValueError("Jira could not confirm the original issue by its numeric ID.")
    created_values = (archived_created, issue["fields"].get("created"))
    if archived_parent is not None and hold and not any(created_values):
        raise ValueError("The export or the live issue must supply its created timestamp.")
    cutoff = binding.observed_at if binding.observed_at is not None else binding.recorded_at
    for value in created_values:
        if value is not None:
            created = moment(value)
            if created is None:
                raise ValueError("Invalid created timestamp for the historical Jira issue.")
            if cutoff is not None and created.timestamp() > cutoff:
                raise ValueError("The issue was created after the parent receipt was observed.")
    if binding.observed_at is not None:
        updated = moment(issue["fields"].get("updated"))
        live_covers = updated is not None and updated.timestamp() <= binding.observed_at
        if live_covers and issue["key"].casefold() != old.casefold():
            raise ValueError(
                "Jira last updated this issue under a different key by the receipt date."
            )
        if hold and archived_parent is not None and not live_covers:
            exported = moment(archived_updated)
            if not (
                (exported and exported.timestamp() == binding.observed_at)
                or (
                    changelog is not None
                    and exported
                    and exported.timestamp() >= binding.observed_at
                )
                or (history_through is not None and history_through >= binding.observed_at)
            ):
                raise ValueError(
                    "The available key history leaves the receipt date unverified. "
                    "Supply a historical export covering that date or an audited original ID."
                )
    # Its old spelling might now belong to another issue. Only the stable ID
    # and the live canonical key are verified by this request.
    observations.retain(
        issue["key"],
        issue,
        first=True,
        legacy_receipt=binding,
    )


def native_child(
    key: str, observations: ObservedParents, *, visible_only: bool = False
) -> tuple[str, str | None, dict[str, Any] | None]:
    """Follow exact redirects or retained identities and confirm status at the current key."""
    requested = key
    redirect_id: str | None = None
    attempted: set[str] = set()
    while requested not in attempted:
        attempted.add(requested)
        try:
            issue = read_issue(requested)
        except JiraError as error:
            if error.status != 403:
                raise
            issue = None
        if issue is None:
            if requested.isdecimal():
                current = observations.current_by_id.get(requested, requested)
                if observations.issue_ids.get(current, requested) != requested:
                    return requested, None, None
                return current, observations.parent_key(current), None
            current = observations.current_key(requested)
            if current == requested:
                ident = observations.disputed_id(current)
                if ident is None or ident in attempted:
                    return current, observations.parent_key(current), None
                current = ident
        else:
            current, parent = projected_parent(issue)
            by_id = requested.isdecimal()
            if (by_id and issue.get("id") != requested) or (
                redirect_id is not None and redirect_id != issue.get("id")
            ):
                raise RunChanged(key)
            redirect_id = issue.get("id")
            observations.retain(requested, issue, first=True)
            if by_id and visible_only:
                # The ID identifies the child. A visible listing must still be
                # able to show it under the canonical key returned by Jira.
                if current in attempted:
                    return current, observations.parent_key(current), None
                requested = current
                continue
            if by_id or requested.casefold() == current.casefold():
                return current, observations.parent_key(current), issue
            current = observations.current_key(current)
        requested = current
    raise RunChanged(key)


def listed_issue(
    key: str,
    project: str | None,
    *,
    visible_only: bool,
    observations: ObservedParents | None = None,
) -> dict[str, Any] | None:
    """Omit a forbidden issue only when the caller requested the visible subset."""
    try:
        return fetch(key, observations, project=project, verify_parent=True)
    except JiraError as error:
        if visible_only and error.status == 403:
            return None
        raise


def lately(root: str | None) -> str | None:
    """The file of what was written of late, beside the modules under the
    dotdiw home this checkout's workspace is in; None without a workspace."""
    ws = workspace(root) if root else None
    return os.path.join(os.path.dirname(ws), "trackers", RECENT) if ws else None


def entries(lines: Any) -> list[dict[str, Any]]:
    """The writes a file of them holds, a line cut short or not one left out."""
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("at"), (int, float)):
            out.append(entry)
    return out


def wrote(
    root: str | None,
    key: str,
    parent: str | None = None,
    run: str | None = None,
    within: str | None = None,
    *,
    edge: tuple[str, bool] | None = None,
    parent_confirmed: bool = False,
    observations: list[ParentObservation] | None = None,
    snapshot: ObservedParents | None = None,
    issue_id: str | None = None,
) -> None:
    """Keep that the issue is written now, with the issues it stands under
    and in the run of once written, and forget what was written longer ago
    than a search may be without. Kept before a write of an issue there, and
    once a new one has its key. Ordinary journal hints are best effort;
    a confirmed edge requires its discovery receipt and raises if saving
    that receipt fails, so the caller can report the edge already written."""
    cfg, path = config(), lately(root)
    if cfg is None or path is None:
        if observations:
            raise JiraError(0, "Could not retain the observed parent of %s in this checkout." % key)
        if edge is not None:
            raise JiraError(
                0,
                "Dependency %s needing %s changed, but no discovery journal is available."
                % (key, edge[0]),
            )
        return
    now = time.time()
    above = (parent, run, within)
    entry = {"site": cfg[0], "key": key, "above": sorted({a for a in above if a}), "at": now}
    entry["run"] = run
    if issue_id:
        entry["issueId"] = issue_id
    if parent_confirmed:
        entry["nativeParent"] = parent
        entry["within"] = within
    if edge is not None:
        entry.update(need=edge[0], needed=edge[1])
    # Written whole to a file beside it and put in its place, under a lock of
    # its own: a write cut short -- a full disk, a stop -- loses at most its
    # own entry, never the others.
    temporary = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with open(path, encoding="utf-8") as fh:
                    kept = [
                        e
                        for e in entries(fh)
                        if parent_journal_entry(e) or e["at"] > now - RECENT_SECONDS
                    ]
            except FileNotFoundError:
                kept = []
            stale = None
            if observations:
                previous = [e for e in kept if parent_journal_entry(e) and e.get("site") == cfg[0]]
                # Continue the caller's decision with the same relationships
                # that are about to become durable, including newly disputed IDs.
                if snapshot is None:
                    snapshot = ObservedParents(root)
                else:
                    snapshot.reset_relationships()
                ordering = ObservedParents(root)
                snapshot.replay_journal(previous)
                ordering.replay_journal(previous)
                # Check the order of child observations under the same lock as
                # publication. Exact key lookups are evidence in their own right.
                # Collect the whole batch before certifying any key-only parent.
                witnessed: dict[str, set[str]] = {}
                for observation in observations:
                    if isinstance(observation, KeyHolder):
                        holders = [observation]
                    else:
                        try:
                            ordering.apply(observation)
                        except UnorderedParentRead:
                            holders = [
                                holder._replace(start=None) for holder in observation.direct_holders
                            ]
                        except RunChanged:
                            # Historical IDs can still identify a parent of an already
                            # disputed child. They do not establish today's holder.
                            snapshot.extend_unresolved_parents(
                                {h.key: {h.issue_id} for h in observation.direct_holders}
                            )
                            holders = []
                        else:
                            holders = list(observation.direct_holders)
                    for holder in holders:
                        snapshot.remember_holder(holder)
                        witnessed.setdefault(holder.key, set()).add(holder.issue_id)
                for observed in observations:
                    if not isinstance(observed, ParentReading):
                        continue
                    reading = snapshot.check_holders(observed)
                    if reading.parent_id != observed.parent_id:
                        stale = RunChanged(reading.key)
                    try:
                        snapshot.apply(reading)
                    except RunChanged as error:
                        if not isinstance(observed, ListedParent) or isinstance(
                            error, UnorderedParentRead
                        ):
                            stale = error
                snapshot.extend_unresolved_parents(witnessed)
                kept = [e for e in kept if not parent_journal_entry(e) or e.get("site") != cfg[0]]
                kept.extend(snapshot.receipts(cfg[0], now))
            if not observations:
                kept.append(entry)
            try:
                with open(temporary, "w", encoding="utf-8") as fh:
                    fh.write("".join(json.dumps(e) + "\n" for e in kept))
                os.replace(temporary, path)
                if stale:
                    raise stale
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
    except OSError as e:
        if observations:
            raise JiraError(0, "Could not retain the observed parent of %s: %s" % (key, e)) from e
        if edge is not None:
            raise JiraError(
                0,
                "Dependency %s needing %s changed, but its discovery record could not be saved: %s"
                % (key, edge[0], e),
            ) from e


def written_lately(
    root: str | None,
    *,
    run: str | None = None,
    known_members: set[str] | None = None,
    native_parents: dict[str, str | None] | None = None,
    member_runs: dict[str, str | None] | None = None,
    observations: ObservedParents | None = None,
) -> dict[str, set[str]]:
    """Each issue written through this dotdiw home on this site within
    RECENT_SECONDS, the latest first, with every issue it stood under or in
    the run of when written."""
    cfg, path = config(), lately(root)
    if cfg is None or path is None:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            held = entries(fh)  # whole, as each write puts a whole file in its place
    except FileNotFoundError:
        return {}
    except OSError as error:
        if observations is not None:
            raise JiraError(0, "Could not read observed Jira parents: %s" % error) from error
        return {}
    out: dict[str, set[str]] = {}
    known_run: dict[str, str | None] = {}
    cutoff = time.time() - RECENT_SECONDS
    if observations is not None:
        observations.replay_journal(
            e for e in held if e.get("site") == cfg[0] and parent_journal_entry(e)
        )
    for e in reversed(held):
        if e.get("site") != cfg[0]:
            continue
        if parent_journal_entry(e):
            continue
        key = str(e.get("key"))
        if e["at"] <= cutoff:
            continue
        if observations is not None and e.get("issueId") and "run" in e:
            observations.member_runs.setdefault(e["issueId"], e["run"])
        if native_parents is not None and "nativeParent" in e:
            # Structural run and call membership has its own inventory, including
            # retired roles and released guards. This index supplies extra edges.
            parent = e["nativeParent"]
            native_parents.setdefault(
                key, parent if parent not in (e.get("run"), e.get("within")) else None
            )
        if "run" in e and not (
            member_runs is not None and observations is not None and e.get("issueId")
        ):
            known_run.setdefault(key, e["run"])
        out.setdefault(key, set()).update(e.get("above") or [])
    if run:
        # A newer writer distinguishes parentage from membership, including
        # an explicit empty run. Earlier parent hints only fill unknown roles.
        if known_members is not None:
            known_members.update(key for key, owner in known_run.items() if owner == run)
        if member_runs is not None:
            for key, owner in known_run.items():
                member_runs.setdefault(key, owner)
        return {
            key: above
            for key, above in out.items()
            if (known_run[key] == run if key in known_run else run in above)
        }
    return out


def needs_written_lately(root: str | None) -> dict[tuple[str, str], bool]:
    """Confirmed native link writes missing from either endpoint's search row."""
    cfg, path = config(), lately(root)
    if cfg is None or path is None:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            rows = entries(fh)
    except OSError:
        return {}
    return {
        (str(row["key"]), row["need"]): row["needed"]
        for row in rows
        if row.get("site") == cfg[0]
        and row["at"] > time.time() - RECENT_SECONDS
        and isinstance(row.get("key"), str)
        and isinstance(row.get("need"), str)
        and isinstance(row.get("needed"), bool)
    }


def fetch_here(
    key: str, project: str, observations: "ObservedParents | None" = None
) -> dict[str, Any] | None:
    """The issue under the key where it is one of the project's: a checkout's
    store is its project, and an issue of another, on the same site, is none
    of this checkout's to read or write -- nor does anything this checkout
    holds of a move hold it."""
    return fetch(key, observations, project=project)


def held(key: str, observations: "ObservedParents | None" = None) -> dict[str, Any]:
    """The issue that must be there: its absence is Jira's 404, raised."""
    issue = fetch(key, observations)
    if issue is None:
        raise JiraError(404, "%s names no issue" % key)
    return issue


def way_to(
    key: str,
    category: str,
    editable: set[str] | None = None,
    required: set[str] | None = None,
) -> str | None:
    """The first transition the issue's workflow offers whose target is in
    the category, or None: asked, nothing written."""
    answer = call(
        "GET",
        of(key, "transitions"),
        query={"expand": "transitions.fields"} if editable is not None else None,
    )
    for t in answer.get("transitions") or []:
        if (((t.get("to") or {}).get("statusCategory") or {}).get("key")) == category:
            if editable is not None:
                editable.update(t.get("fields") or {})
            if required is not None:
                required.update(k for k, f in (t.get("fields") or {}).items() if f.get("required"))
            return str(t["id"])
    return None


def revise(key: str) -> None:
    """Record a clock-independent revision for an accepted issue update."""
    call(
        "PUT",
        of(key, "properties", "dotdiw.revision"),
        {"value": os.urandom(16).hex(), "workBasis": True},
    )


def transition_to(key: str, category: str) -> bool:
    """Move an issue to the first transition whose target is in the category."""
    way = way_to(key, category)
    if way is None:
        return False
    call("POST", of(key, "transitions"), {"transition": {"id": way}})
    return True


def move_to(key: str, issue: dict[str, Any], category: str) -> bool:
    """The issue in the status category, moved only if it is not there already,
    since a workflow offers no transition from a status to itself; False when
    it offers none that reaches the category."""
    status = (issue.get("fields") or {}).get("status") or {}
    if (status.get("statusCategory") or {}).get("key") == category:
        return True
    way = way_to(key, category)
    if way is None:
        return False
    target = IssueTarget.from_issue(issue, issue["fields"]["project"]["key"])
    latest = target.read()
    if latest["fields"]["status"]["statusCategory"].get("key") != category:
        call("POST", of(target.native_id, "transitions"), {"transition": {"id": way}})
    return True


def in_order(steps: list[Any]) -> list[Any]:
    """The steps each after those it needs and the calling step it stands
    within, otherwise as declared; steps are named by key where they have
    one, and steps under keys keep the order given where it is one. A need
    naming no step raises LookupError, and a cycle ValueError."""

    def name(s: Any) -> str:
        return str(s.get("key") or s["id"])

    def waits(s: Any) -> list[str]:
        return [str(n) for n in s.get("needs") or []] + (
            [str(s["within"])] if s.get("within") else []
        )

    known = {name(s) for s in steps}
    for s in steps:
        for need in waits(s):
            if need not in known:
                raise LookupError("%s needs %s, which is not a step." % (name(s), need))
    if any(s.get("key") for s in steps):
        seen: set[str] = set()
        for s in steps:
            if not all(n in seen for n in waits(s)):
                break
            seen.add(name(s))
        else:
            return list(steps)
    order: list[Any] = []
    placed: set[str] = set()
    left = list(steps)
    while left:
        ready = [s for s in left if all(n in placed for n in waits(s))]
        if not ready:
            raise ValueError("A cycle among the steps: %s." % ", ".join(name(s) for s in left))
        order.extend(ready)
        placed.update(name(s) for s in ready)
        left = [s for s in left if name(s) not in placed]
    return order


def ready_to_go(cfg: tuple[str, str, str] | None) -> Response | None:
    if cfg is None:
        return dict(NOT_CONFIGURED)
    return None


def opened(root: str | None) -> tuple[str | None, Response | None]:
    """The project, or the response that says there is none."""
    project = project_of(root)
    return project, (None if project else dict(NO_WORKSPACE))


@journey("journey.answer-through-the-tracker")
def jira_open(request: Request) -> Response:
    """open-tracker: the project a checkout's work goes to, recorded under the
    workspace; the prefix is the project key, else JIRA_PROJECT."""
    if config() is None:
        return dict(NOT_CONFIGURED)
    root = request.get("root")
    path = store(root)
    if path is None:
        return dict(NO_WORKSPACE)
    created = not os.path.exists(path)
    project = (
        (project_of(root) if not created else None)  # a second open changes nothing
        or (request.get("prefix") or "").upper()
        or os.environ.get("JIRA_PROJECT")
    )
    if not project:
        return {
            "status": "failed",
            "reason": "no-workspace",
            "exitCode": 1,
            "summary": "No project named: init --prefix <KEY>, or JIRA_PROJECT.",
        }
    try:
        call("GET", "/rest/api/3/project/%s" % urllib.parse.quote(project, safe=""))
    except JiraError as e:
        return failed(e, [("no-workspace", 404)])
    # Written whole beside it and put in its place, and only where it
    # changes: a reader at that moment finds the project, never an empty
    # file it would read as no project at all.
    if created or project_of(root) != project:
        temporary = "%s.%d.tmp" % (path, os.getpid())
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(temporary, "w", encoding="utf-8") as fh:
                json.dump({"project": project}, fh)
                fh.write("\n")
            os.replace(temporary, path)
        except OSError as e:
            if os.path.exists(temporary):
                os.unlink(temporary)
            return {
                "status": "failed",
                "reason": "store-unwritable",
                "exitCode": 1,
                "summary": str(e),
            }
    return {
        "status": "completed",
        "summary": "Project %s." % project,
        "path": path,
        "created": created,
        "exitCode": 0,
    }


def myself() -> dict[str, Any]:
    """The account behind the token, which is who every request here acts as."""
    mine: dict[str, Any] = call("GET", "/rest/api/3/myself")
    return mine


def acting_as() -> Record | None:
    """Who the token says this is. Jira checked it. Never the email address."""
    try:
        mine = myself()
    except JiraError:
        return None
    ident = mine.get("accountId")
    if not ident:
        return None
    return {"name": mine.get("displayName") or ident, "id": ident, "verified": True}


@journey("journey.answer-through-the-tracker")
def jira_describe(request: Request) -> Response:
    cfg = config()
    version = VERSION
    if cfg is not None:
        try:
            version = "%s, site %s" % (
                VERSION,
                call("GET", "/rest/api/3/serverInfo").get("version") or "?",
            )
        except JiraError:
            version = VERSION
    path = store(request.get("root"))
    project = project_of(request.get("root"))
    return {
        "status": "completed",
        "summary": "Jira Cloud, through its REST API.",
        # Where this checkout's issues are: the site and the project, which
        # two checkouts name alike only when they reach the same issues.
        "storeId": "%s/projects/%s" % (cfg[0], project) if cfg is not None and project else None,
        "info": {
            "name": "jira",
            "version": version,
            "origin": "loaded",
            "nativeNeeds": True,
            "nests": True,
            "choices": True,
            "checkTarget": os.environ.get("JIRA_CHECK_PROJECT"),
            "extras": [],
            "replacesDeletedMembers": True,
            "recoverableAllocations": True,
        },
        "actor": acting_as() if cfg is not None else None,
        "path": path if path and os.path.isfile(path) else None,
        "exitCode": 0,
    }


def allocation_token(issue: Mapping[str, Any]) -> str | None:
    receipt = (issue.get("properties") or {}).get(ALLOCATION)
    return receipt.get("token") if isinstance(receipt, dict) else None


def submitted_allocation(
    project: str, receipt: Mapping[str, Any], native_id: str | None
) -> dict[str, Any]:
    """Find the exact issue bearing the token sent atomically in the original create."""
    if native_id is None:
        matches = [
            row
            for row in search("project = %s" % text(project), role_keys=(ALLOCATION,))
            if allocation_token(row) == receipt["token"]
        ]
        owner = reported_holder(matches[0]) if len(matches) == 1 else None
        native_id = owner.issue_id if owner else None
    if native_id:
        issue = fetch_here(native_id, project)
        original = (issue.get("properties") or {}).get(ALLOCATION) if issue else None
        if (
            issue
            and isinstance(original, dict)
            and (original.get("token"), original.get("source"))
            == (receipt["token"], receipt.get("source"))
        ):
            return issue
    raise JiraError(
        409,
        "The earlier allocation is still unverified in %s. Retry when Jira can show its receipt."
        % project,
    )


def make(
    request: Request,
    root: bool = False,
    *,
    run_root: dict[str, Any] | None = None,
    flat_step_count: int | None = None,
    receipt: dict[str, Any] | None = None,
    run_origin: Mapping[str, Any] | None = None,
    local_candidates: Iterable[str] = (),
    retired_aliases: Mapping[str, dict[str, str]] | None = None,
    parent_id: str | None = None,
    caller_id: str | None = None,
    resumed_issue: dict[str, Any] | None = None,
) -> tuple[Response, str | None]:
    """One issue: a task, or a poured root, an Epic labelled root; and the key
    Jira answered for it, which an issue Jira made and could not be read back
    keeps, so that a failure still names what is in Jira."""
    if config() is None:
        return dict(NOT_CONFIGURED), None
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE), None
    priority = 2 if request.get("priority") is None else int(request["priority"])
    fields = {
        "project": {"key": project},
        "summary": request["title"],
        "issuetype": {"name": "Epic" if root else "Task"},
        "priority": {"name": PRIORITIES[min(max(priority, 0), 4)]},
        "labels": ["root"] if root else [],
    }
    if request.get("parent"):
        fields["parent"] = {"id": parent_id} if parent_id else {"key": request["parent"]}
    description = keep_verify_using(
        request.get("description"), list(request.get("verifyUsing") or [])
    )
    if description:
        fields["description"] = adf(description)
    try:
        body: dict[str, Any] = {"fields": fields}
        if flat_step_count is not None:
            body["properties"] = [{"key": FLAT_STEP_COUNT, "value": flat_step_count}]
        token = request.get("allocationToken")
        allocation = {
            "token": token,
            "source": request.get("id"),
            "parent": parent_id,
            "run": (run_root or {}).get("id"),
            "caller": caller_id,
            "keys": {k: request[k] for k in ("parent", "run", "within") if request.get(k)},
        }
        if token:
            body.setdefault("properties", []).append({"key": ALLOCATION, "value": allocation})
        if request.get("resumeAllocation"):
            if not isinstance(token, str) or not token:
                raise JiraError(400, "A resumed allocation requires its original token.")
            if resumed_issue is None:
                raise JiraError(409, "The original allocation has not been authenticated.")
            made = resumed_issue
        else:
            made = call("POST", "/rest/api/3/issue", body)
        if not isinstance(made, dict) or not reported_holder(made):
            raise JiraError(0, "Jira did not return a complete allocation receipt.")
    except JiraError as e:
        if token and (request.get("resumeAllocation") or e.status == 0 or e.status >= 500):
            return dict(failed(e), allocationPending=True), None
        if request.get("parent") and e.status in (400, 404) and fetch(request["parent"]) is None:
            return {
                "status": "failed",
                "reason": "parent-not-found",
                **({"allocationPending": False} if token else {}),
                "exitCode": 1,
                "summary": "%s names no issue here." % request["parent"],
            }, None
        return dict(failed(e), **({"allocationPending": False} if token else {})), None
    if receipt is not None:
        receipt.update(key=made["key"], id=made["id"], project=project)
    key = made["key"]
    allocated = made["id"]
    target = IssueTarget(key, allocated, project, parent_id)
    try:
        issue = target.read()
    except JiraError as error:
        refusal = failed(error)
        if token:
            refusal["allocationPending"] = True
        refusal["summary"] = "Jira made %s and could not read it back: %s" % (
            key,
            refusal["summary"],
        )
        return refusal, key
    key = issue["key"]
    current_parent = (issue["fields"].get("parent") or {}).get("key")
    if run_root is not None:
        # The key exists before it has run metadata. Publish its obligation
        # on the root before anyone can read it as an active calling step.
        try:
            run_root = IssueTarget.from_issue(run_root, project).read()
            name = ADDED_ROLE + key
            role = dict(stored_member_role(request), memberId=allocated)
            owner_props = run_root.get("properties") or {}
            existing = owner_props.get(name) or {}
            if not isinstance(existing, dict) or existing.get("memberId") not in (None, allocated):
                raise JiraError(409, "The run already records another allocation at %s." % key)
            if request.get("resumeAllocation"):
                retired = set(recorded_predecessors(run_root))
                retired.update(request.get("replacesDeletedIds") or [])
                for recorded, previous_role in owner_props.items():
                    if not recorded.startswith(ADDED_ROLE) or recorded == name:
                        continue
                    former = recorded[len(ADDED_ROLE) :]
                    if former in retired or not isinstance(previous_role, dict):
                        continue
                    previous_id = previous_role.get("memberId")
                    if previous_id == allocated:
                        raise JiraError(
                            409, "The run still records this allocation under %s." % former
                        )
                    if previous_id is None and member_role(previous_role) == member_role(role):
                        previous_issue = fetch_here(former, project)
                        if (
                            not previous_issue
                            or previous_issue["key"] != former
                            or not verified_run(
                                previous_issue, run_root["key"], previous_role, run_root
                            )
                        ):
                            raise JiraError(
                                409, "Could not distinguish the earlier membership at %s." % former
                            )
            # A migration can know an allocated key that an older writer never
            # published. This hint only reconciles matching reader-local receipts.
            prefix, _, number = key.rpartition("-")
            previous = []
            for old in local_candidates:
                old_prefix, _, old_number = old.rpartition("-")
                if (
                    old_prefix == prefix
                    and re.fullmatch(r"[1-9][0-9]*", old_number)
                    and (len(old_number), old_number) < (len(number), number)
                ):
                    previous.append(old)
            if previous:
                role["previousLocalIds"] = previous
            properties = [{"key": name, "value": role}]
            for old in request.get("replacesDeletedIds") or []:
                properties.append(
                    {
                        "key": REPLACED_MEMBER + old,
                        "value": {
                            "replacement": key,
                            "recorded": True,
                            **(retired_aliases or {}).get(old, {}),
                        },
                    }
                )
            if REPLACED_MEMBER + key in (run_root.get("properties") or {}):
                # A previous writer could have reserved this key before Jira assigned it.
                properties.append({"key": REPLACED_MEMBER + key, "value": {}})
            if len(properties) == 1:
                call("PUT", of(run_root["id"], "properties", name), role)
            else:
                call("PUT", of(run_root["id"]), {"properties": properties})
        except JiraError as error:
            wrote(
                request.get("root"),
                key,
                current_parent,
                parent_confirmed=True,
                issue_id=made.get("id"),
            )
            refusal = failed(error)
            refusal["summary"] = "Jira made %s but could not confirm its membership on %s: %s" % (
                key,
                run_root["key"],
                refusal["summary"],
            )
            return refusal, key
    wrote(
        request.get("root"),
        key,
        current_parent,
        request.get("run"),
        request.get("within"),
        parent_confirmed=True,
        issue_id=made.get("id"),
    )
    kept: dict[str, Any] = {
        k: request[k] for k in ("step", "claim", "run", "within", "calls") if request.get(k)
    }
    origin = reported_holder(run_root or run_origin)
    if origin:
        kept["run"] = origin.key
        kept["runOrigin"] = {"key": origin.key, "id": origin.issue_id}
    if caller_id:
        kept["callerId"] = caller_id
    values = list(request.get("values") or [])
    if values:
        kept["values"] = True  # so that a search's issue is read again whole (full)
    if kept or values:
        try:
            if kept:
                call("PUT", target.path("properties", PROPERTY), kept)
            if values and record(issue).get("values") != values:
                keep_values(target, values, dict(issue.get("properties") or {}))
        except JiraError as e:
            out = failed(e)
            out["summary"] = "Jira made %s and could not keep its claim: %s" % (key, out["summary"])
            return out, key
    try:
        if parent_id or kept or values or run_root is not None:
            issue = target.read()
    except JiraError as e:
        out = failed(e)
        out["summary"] = "Jira made %s and could not read it back: %s" % (key, out["summary"])
        return out, key
    return {
        "status": "completed",
        "summary": "Created %s." % issue["key"],
        "item": record(issue),
        "exitCode": 0,
    }, key


@journey("journey.answer-through-the-tracker")
def jira_create(request: Request) -> Response:
    """create-item: one issue, under its parent and in its run where they are
    issues of the checkout's project, and nothing made where either is not:
    a parent or a run root of another project is none this checkout reaches,
    and its close would not see the issue stand open under it. A create that
    fails once Jira made the issue names it (madeId), so that a move holds it
    as made and finishes it, rather than make a second."""
    run_root: dict[str, Any] | None = None
    local_candidates: list[str] = []
    retired_aliases: dict[str, dict[str, str]] = {}
    parent_id = None
    caller_id = None
    resumed_issue = None
    if request.get("replacedNativeIds") and not (
        request.get("run") and request.get("replacesDeletedIds")
    ):
        return failed(
            JiraError(400, "Predecessor identities require a run and its deleted member keys.")
        )
    if config() is not None and (
        request.get("parent")
        or request.get("run")
        or request.get("within")
        or request.get("resumeAllocation")
    ):
        project, refused = opened(request.get("root"))
        if refused or not project:
            return refused or dict(NO_WORKSPACE)
        try:
            saved: dict[str, Any] = {}
            if request.get("resumeAllocation"):
                token = request.get("allocationToken")
                if not token:
                    raise JiraError(400, "A resumed allocation requires its original token.")
                resumed_issue = submitted_allocation(
                    project,
                    {"token": token, "source": request.get("id")},
                    request.get("allocationNativeId"),
                )
                saved = resumed_issue["properties"][ALLOCATION]
            for field, participant in (("parent", "parent"), ("run", "run"), ("within", "caller")):
                supplied = request.get(field)
                address = saved.get(participant) if resumed_issue is not None else supplied
                above = fetch_here(address, project) if address else None
                if resumed_issue is not None and (
                    bool(supplied) != bool(address)
                    or address
                    and (
                        above is None
                        or above["id"] != address
                        or supplied
                        not in (address, above["key"], (saved.get("keys") or {}).get(field))
                    )
                ):
                    raise JiraError(
                        409, "Could not authenticate the original %s of the allocation." % field
                    )
                if supplied and above is None:
                    return {
                        "status": "failed",
                        "reason": "parent-not-found",
                        "exitCode": 1,
                        "summary": "%s names no issue here." % supplied,
                    }
                if above is not None:
                    if field == "within":
                        caller_id = above["id"]
                    if field == "parent":
                        parent_id = above["id"]
                    request = dict(request, **{field: above["key"]})
                if field == "run":
                    run_root = above
            deleted = set(request.get("replacesDeletedIds") or [])
            previous_ids = request.get("replacedNativeIds") or {}
            if set(previous_ids) - deleted:
                raise JiraError(400, "A predecessor identity requires its confirmed deleted key.")
            replacements: set[str] = set()
            for old in sorted(deleted):
                native = previous_ids.get(old)
                if not old.startswith(project + "-") or run_root is None:
                    raise JiraError(400, "%s is outside the run's project." % old)
                if native is not None and (not isinstance(native, str) or not native.isdecimal()):
                    raise JiraError(400, "%s has no valid native Jira issue ID." % old)
                present = read_issue(old)
                if (present and (not native or present["id"] == native)) or (
                    native and read_issue(native)
                ):
                    raise JiraError(
                        409, "Cannot replace %s without a confirmed deletion in this run." % old
                    )
                props = run_root.get("properties") or {}
                role = props.get(ADDED_ROLE + old)
                if isinstance(role, dict) and (
                    role.get("memberId") == native
                    or (not present and not (native and role.get("memberId")))
                ):
                    replacements.add(old)
                aliases: set[str] = set()
                if native:
                    aliases = {
                        name[len(ADDED_ROLE) :]
                        for name, saved_role in props.items()
                        if name.startswith(ADDED_ROLE)
                        and isinstance(saved_role, dict)
                        and saved_role.get("memberId") == native
                    }
                    for former in aliases - {old}:
                        retired_aliases[former] = {"memberId": native, "lastKey": old}
                    replacements.update(aliases)
                if old not in replacements:
                    if request.get("replaceRecordedOnly"):
                        local_candidates.append(old)
                    elif not aliases:
                        raise JiraError(
                            409,
                            "%s has no recorded added membership in run %s."
                            % (old, run_root["key"]),
                        )
            if deleted:
                request = dict(request, replacesDeletedIds=sorted(replacements))
        except JiraError as e:
            failure = failed(e)
            if request.get("resumeAllocation"):
                failure["allocationPending"] = True
                if resumed_issue:
                    subject = IssueTarget.from_issue(resumed_issue, project)
                    failure.update(nativeId=subject.native_id, madeId=subject.receipt_id())
            return failure
    if request.get("replacesDeletedIds") and run_root is None:
        return failed(JiraError(0, "A replacement requires a run."))
    allocation: dict[str, Any] = {}
    out, key = make(
        request,
        run_root=run_root,
        local_candidates=local_candidates,
        retired_aliases=retired_aliases,
        receipt=allocation,
        parent_id=parent_id,
        caller_id=caller_id,
        resumed_issue=resumed_issue,
    )
    if out["status"] == "completed" and key is not None and caller_id:
        assert project is not None
        # The calling step needs what is poured within it; the issue is read
        # back with that need, and a failure of either still names it made.
        edge = linked_to(
            {"root": request.get("root"), "id": caller_id, "needs": allocation["id"]}, True
        )
        if edge["status"] != "completed":
            out = dict(
                edge, summary="Jira made %s and could not link it: %s" % (key, edge["summary"])
            )
    if out["status"] == "completed" and run_root is not None:
        assert project is not None
        # The root of the run said to be one in its own property, so that a
        # cycle check reads the run's issues where it reaches it, and only
        # there: written where Jira takes it, the issue made either way.
        own = (run_root.get("properties") or {}).get(PROPERTY) or {}
        if not own.get("runRoot"):
            try:
                owner = IssueTarget.from_issue(run_root, project).read()
                own = (owner.get("properties") or {}).get(PROPERTY) or {}
                call("PUT", of(owner["id"], "properties", PROPERTY), dict(own, runRoot=True))
            except JiraError:
                pass
    if out["status"] == "completed" and key and (parent_id or caller_id or run_root):
        try:
            current = IssueTarget(key, allocation["id"], allocation["project"], parent_id).read()
            metadata = (current.get("properties") or {}).get(PROPERTY) or {}
            item = record(current)
            if run_root is not None:
                owner = IssueTarget.from_issue(run_root, allocation["project"]).read()
                role = (owner.get("properties") or {}).get(ADDED_ROLE + current["key"])
                if (
                    not isinstance(role, dict)
                    or role.get("memberId") != allocation["id"]
                    or not verified_run(current, owner["key"], role, owner)
                ):
                    raise JiraError(
                        409, "The run does not confirm the allocated member and its role."
                    )
                for former in request.get("replacesDeletedIds") or []:
                    marker = owner["properties"].get(REPLACED_MEMBER + former) or {}
                    expected = {
                        "replacement": current["key"],
                        "recorded": True,
                        **retired_aliases.get(former, {}),
                    }
                    if not isinstance(marker, dict) or any(
                        marker.get(k) != value for k, value in expected.items()
                    ):
                        raise JiraError(409, "The run does not confirm replacement of %s." % former)
                item["run"] = owner["key"]
            if caller_id:
                caller = IssueTarget(request["within"], caller_id, allocation["project"]).read()
                if metadata.get("within") != caller["key"] or not blocking_link_ids(
                    caller, current["key"], allocation["id"]
                ):
                    raise JiraError(
                        409, "The member and its native dependency do not confirm the same caller."
                    )
            if parent_id:
                parent = held(parent_id)
                if parent["fields"]["project"]["key"] != allocation["project"]:
                    raise JiraError(409, "The allocated child's parent left the checkout project.")
                if not reopen_choice_roots(
                    request.get("root"),
                    allocation["project"],
                    parent,
                    repair_only=True,
                    changed_items=[current],
                ):
                    raise JiraError(409, "The new child still awaits repair of its choice work.")
            out = dict(out, item=item, summary="Created %s." % current["key"])
        except JiraError as error:
            out = failed(error)
            out["summary"] = "Jira made %s and could not read it back: %s" % (key, out["summary"])
    if out["status"] != "completed" and key is not None:
        out = dict(
            out, madeId=IssueTarget.from_issue(allocation, allocation["project"]).receipt_id()
        )
    if allocation.get("id"):
        out["nativeId"] = allocation["id"]
        if out["status"] != "completed" and request.get("allocationToken"):
            out["allocationPending"] = True
    return out


def need_lease(root: str | None, ticket: str) -> str:
    journal = lately(root)
    if journal is None:
        raise JiraError(0, "The Jira workspace for the proposed dependency could not be read.")
    return os.path.join(os.path.dirname(journal), "jira-need-" + ticket + ".lock")


def save_need_state(path: str, state: dict[str, Any]) -> None:
    """Persist known native identity before any fallible receipt write or cleanup."""
    with open(path, "r+b") as lease:
        lease.write(json.dumps(state).encode())
        lease.truncate()
        lease.flush()
        os.fsync(lease.fileno())


def native_prerequisite(issue: Mapping[str, Any], link: dict[str, Any]) -> dict[str, Any]:
    """Identify both native ends when the issue projection omits the other ID."""
    endpoint: dict[str, Any] = link["inwardIssue"]
    if endpoint.get("id"):
        return endpoint
    detail = call("GET", "/rest/api/3/issueLink/" + urllib.parse.quote(str(link["id"]), safe=""))
    if (
        not isinstance(detail, dict)
        or str(detail.get("id")) != str(link["id"])
        or (detail.get("type") or {}).get("name") != "Blocks"
        or (detail.get("inwardIssue") or {}).get("id") != issue["id"]
        or not reported_holder(detail.get("outwardIssue"))
    ):
        raise JiraError(409, "Jira could not identify both endpoints of link %s." % link["id"])
    endpoint = detail["outwardIssue"]
    link["inwardIssue"] = endpoint
    return endpoint


def blocking_link_ids(
    issue: Mapping[str, Any], needs: str | None, native_id: str | None
) -> list[str]:
    """Identify the prerequisite on Jira's native link, including a renamed endpoint."""
    found = []
    for link in issue["fields"].get("issuelinks") or []:
        endpoint = link.get("inwardIssue") or {}
        if not endpoint or (link.get("type") or {}).get("name") != "Blocks":
            continue
        if native_id:
            if native_prerequisite(issue, link)["id"] != native_id:
                continue
        elif needs and endpoint.get("key") != needs:
            continue
        found.append(str(link["id"]))
    return found


def settle_need(waiter: str, ticket: str, path: str, state: dict[str, Any]) -> bool:
    """Finish known requests; a timed-out publication retains its cancellation barrier."""
    phase = state["phase"]
    if phase == "submitted":
        return False  # Jira may still write the native link after this process exits.
    if phase == "acknowledged":
        # Only an exact successful read establishes absence. An outage leaves
        # the acknowledgement in its lease for a retry, including duplicate POSTs.
        issue = held(waiter)
        links = blocking_link_ids(issue, state.get("needs"), state.get("needsId"))
        if links:
            state.update(phase="identified", links=links)
            save_need_state(path, state)
            phase = "identified"
        else:
            # No native ID is known: persist the acknowledged uncertainty once,
            # before discarding the lease, after confirming the edge is absent.
            call(
                "PUT",
                of(waiter, "properties", UNRECORDED_LINK + ticket),
                {"needs": state.get("needs")},
            )
    if phase == "identified":
        for ident in state["links"]:
            call("PUT", of(waiter, "properties", ADDED_LINK + ident), {"link": ident})
    if phase == "publishing":
        call("PUT", of(waiter, "properties", LINK_SETTLED + ticket), {"written": False})
        current = held(waiter)
        if LINK_INTENT + ticket not in (current.get("properties") or {}):
            return True  # Cancelled remotely, but the late PUT still needs its barrier.
    call(
        "PUT",
        of(waiter, "properties", LINK_SETTLED + ticket),
        {"written": phase in ("acknowledged", "identified", "recorded")},
    )
    discard_property(waiter, LINK_INTENT + ticket)
    discard_property(waiter, ADDING_LINK + ticket)
    discard_property(waiter, LINK_SETTLED + ticket)
    os.unlink(path)
    return True


def recover_need_proposals(
    root: str | None, waiter: str, issue: dict[str, Any], *, before_submission: bool = False
) -> bool:
    """Recover every stopped cleanup, including one whose intent was already deleted."""
    recovered = False
    directory = os.path.dirname(need_lease(root, ""))
    props = issue.get("properties") or {}
    site = (config() or ("",))[0].rstrip("/").lower()
    # A submission-marker PUT can arrive after a pre-submit cancellation.
    # This writer publishes its intent first and never reuses it. Without
    # that intent the marker is inert, and any home can finish its cleanup.
    for name, marker in props.items():
        if (
            name.startswith(ADDING_LINK)
            and isinstance(marker, dict)
            and marker.get("underIntent") is True
            and LINK_INTENT + name[len(ADDING_LINK) :] not in props
        ):
            discard_property(waiter, name)
            recovered = True
    for path in glob.glob(os.path.join(directory, "jira-need-*.lock")):
        try:
            lease = open(path, "r+b")
        except FileNotFoundError:
            continue  # A concurrent owner completed cleanup after the directory scan.
        with lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            if not os.path.exists(path):
                continue  # The prior owner unlinked this inode before we acquired its lock.
            data = lease.read()
            ticket = os.path.basename(path)[len("jira-need-") : -len(".lock")]
            if data.startswith(b"{"):
                state = json.loads(data)
                if state.get("waiter") is None and state.get("site") is None:
                    # An earlier upgrade rewrote byte leases without their scope.
                    # Only the issue holding this unique reservation identifies it.
                    if not any(
                        prefix + ticket in props
                        for prefix in (LINK_INTENT, ADDING_LINK, LINK_SETTLED)
                    ):
                        continue
                    state.update(waiter=waiter, site=site)
                    save_need_state(path, state)
                elif (
                    state.get("waiter") not in (waiter, issue["key"], issue["id"])
                    or state.get("site") != site
                ):
                    continue
            elif any(
                prefix + ticket in props for prefix in (LINK_INTENT, ADDING_LINK, LINK_SETTLED)
            ):
                # Recover leases left by the previous adapter, without guessing
                # that a submitted or unreadable request has finished.
                phase = data.decode()
                if phase not in ("prepared", "cancelled", "acknowledged", "recorded"):
                    continue
                reservation = (
                    props.get(LINK_INTENT + ticket) or props.get(ADDING_LINK + ticket) or {}
                )
                if phase in ("prepared", "cancelled") and not any(
                    prefix + ticket in props for prefix in (LINK_INTENT, ADDING_LINK)
                ):
                    phase = "publishing"  # The old client did not record a publication ACK.
                state = {
                    "phase": phase,
                    "needs": reservation.get("needs"),
                    "site": site,
                    "waiter": waiter,
                }
            else:
                continue
            if before_submission and state["phase"] not in ("publishing", "prepared", "cancelled"):
                continue
            recovered = settle_need(issue["id"], ticket, path, state) or recovered
    return recovered


def proposed_needs(root: str | None, issue: dict[str, Any]) -> list[str]:
    """Follow remote writers; only their originating home can settle stopped leases."""
    recovered = recover_need_proposals(root, issue["id"], issue)
    props = (held(issue["id"]) if recovered else issue).get("properties") or {}
    return [
        reservation.get("needsId") or reservation["needs"]
        for name, reservation in props.items()
        if name.startswith(LINK_INTENT)
        and isinstance(reservation, dict)
        and isinstance(reservation.get("needs"), str)
        and not props.get(LINK_SETTLED + name[len(LINK_INTENT) :])
    ]


@contextlib.contextmanager
def proposed_need(
    root: str | None, waiter: str, needs: str, needs_id: str | None = None
) -> Iterator[Callable[..., None]]:
    """Keep a unique intent and a durable phase until acknowledged cleanup completes."""
    ticket = os.urandom(16).hex()
    path = need_lease(root, ticket)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "x+b") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        state: dict[str, Any] = {
            "phase": "prepared",
            "waiter": waiter,
            "needs": needs,
            "needsId": needs_id,
            "site": (config() or ("",))[0].rstrip("/").lower(),
        }

        def phase(value: str, links: list[str] | None = None) -> None:
            if value == "submitted":
                # Publish the possibility of a native change before sending it.
                # A preflight-only reservation can still be refused without
                # affecting a previously verified outcome.
                call(
                    "PUT",
                    of(waiter, "properties", ADDING_LINK + ticket),
                    {"needs": needs, "needsId": needs_id, "underIntent": True},
                )
            state["phase"] = value
            if links is not None:
                state["links"] = links
            lease.seek(0)
            lease.write(json.dumps(state).encode())
            lease.truncate()
            lease.flush()
            os.fsync(lease.fileno())

        phase("publishing")
        try:
            call(
                "PUT",
                of(waiter, "properties", LINK_INTENT + ticket),
                {
                    "needs": needs,
                    "needsId": needs_id,
                    "preflight": True,
                },
            )
            phase("prepared")
            # An admitted link proposal and the final choice write cannot pass
            # one another. Only live publications participate, never choice history.
            if unfinished_admission(root, held(waiter)):
                raise JiraError(
                    409, "A choice is being admitted on %s; retry the dependency." % waiter
                )
            call("PUT", of(waiter, "properties", LINK_HISTORY), {"tracked": True})
            yield phase
        except JiraError as error:
            if 400 <= error.status < 500 and state["phase"] in ("publishing", "submitted"):
                phase("cancelled")
            raise
        finally:
            settle_need(waiter, ticket, path, state)


def reaches(
    root: str | None,
    project: str,
    start: str,
    target: str,
    dropped: Iterable[str] = (),
    *,
    committed: bool = False,
) -> bool:
    """Whether start waits on target before it can close, to any depth: its
    needs, its children and the issues poured in its run, as local_waiting
    has them, and as blockers() holds a close to them. Each issue reached is
    read by its key, as it stands; its children are searched for on the
    site, in whichever project Jira holds them, with what was written under
    it of late through this home (as_they_stand), and without what was
    written of late that its lookup shows under it no more -- moved from
    under it a moment ago, as the search does not yet know, which
    blockers() holds no close to either; and the issues poured in
    the run of a root reached -- a poured root, or one its own property
    says a run's -- are the project's whose run it is, read in one search,
    since JQL reaches no run: once, and only where such a root is reached.
    Needs of start given as dropped are not followed: an update that takes
    them off checks what the issue will wait on."""
    left_off = {str(n).upper() for n in dropped}
    whole: list[dict[str, Any]] | None = None
    seen: set[str] = set()
    sources: dict[str, list[str]] = {}
    source_index: dict[tuple[str, Any, str], set[str]] | None = None
    indexed_sources: set[str] = set()
    source_roots: dict[str, dict[str, Any]] = {}
    # Each issue to read, with the one it was found under or in the run of
    # by a search (via), None for a need: a need is read from a lookup.
    todo: list[tuple[str, str | None]] = [(start, None)]
    while todo:
        key, via = todo.pop()
        unsure = via is not None
        if key == target and not unsure:
            return True
        if key in seen:
            continue
        fetched = fetch(key)
        now = record(fetched) if fetched is not None else None
        if (
            unsure
            and now is not None
            and via
            not in (
                now.get("parent"),
                now.get("run"),
                now.get("within"),
            )
        ):
            continue  # under it no more, as blockers() reads it
        if key == target:
            return True
        seen.add(key)
        if fetched is None or now is None:
            if key.isdecimal() and not unsure:
                raise JiraError(409, "Jira could not verify issue %s during the cycle check." % key)
            continue
        key = now["id"]  # as Jira gives it
        if key == target or fetched["id"] == target:
            return True
        needs = [n for n in now["needs"] if key != start or n.upper() not in left_off]
        if target.isdecimal():
            needs = [
                native_prerequisite(fetched, link)["id"]
                for link in fetched["fields"].get("issuelinks") or []
                if link.get("inwardIssue") and (link.get("type") or {}).get("name") == "Blocks"
            ]
        ancestors = {key: now}
        enclosing = now
        while True:
            above = enclosing.get("within") or (
                enclosing.get("run") if enclosing.get("whenChoice") is not None else None
            )
            if not above or above in ancestors:
                break
            issue_above = fetch(str(above))
            if issue_above is None:
                break
            enclosing = record(issue_above)
            ancestors[enclosing["id"]] = enclosing
        for owner in ancestors.values():
            if not owner.get("choice") or owner["id"] in sources:
                continue
            run = str(owner.get("run") or owner["id"])
            scope = owner["id"] if owner.get("calls") else None
            wanted_sources = {
                placeholder.rpartition(".")[0]
                for line in owner.get("verifyUsing") or []
                for placeholder in re.findall(r"\{\{\s*(.*?)\s*\}\}", line)
                if "." in placeholder
            }
            # A declared prerequisite already has an authoritative step-ID
            # binding on the owner. Other sources need only scoped identity
            # metadata, not every issue of the foreign run.
            resolved: dict[str, set[str]] = {
                name: {key}
                for name, key in zip(
                    owner["choice"]["needs"], owner.get("choiceNeeds") or [], strict=False
                )
                if name in wanted_sources
            }
            missing_sources = wanted_sources - resolved.keys()
            if missing_sources and source_index is None:
                source_index = {}
                for row in search("project = %s ORDER BY created ASC" % text(project)):
                    own = (row.get("properties") or {}).get(PROPERTY) or {}
                    if not isinstance(own, dict):
                        continue
                    if own.get("run") and isinstance(own.get("step"), str):
                        binding = (str(own["run"]), own.get("within") or None, own["step"])
                        source_index.setdefault(binding, set()).add(row["key"])
                        indexed_sources.add(row["key"])
            for name in list(missing_sources):
                found = (source_index or {}).get((run, scope, name))
                if found:
                    resolved[name] = set(found)
                    missing_sources.remove(name)
            if missing_sources:
                if run not in source_roots:
                    actual_root = fetch_here(run, project)
                    if actual_root is None:
                        raise JiraError(404, "Choice run %s is not in this project." % run)
                    source_roots[run] = actual_root
                own = (source_roots[run].get("properties") or {}).get(PROPERTY) or {}
                if not isinstance(own, dict):
                    raise JiraError(0, "Choice run %s has no membership metadata." % run)
                candidates = set(own.get("members") or [])
                candidates.update(
                    key
                    for key, above in written_lately(root).items()
                    if owner["id"] in above or run in above
                )
                for candidate in sorted(candidates - indexed_sources):
                    try:
                        actual = fetch_here(candidate, project)
                    except JiraError:
                        continue  # An unrelated candidate need not be available.
                    if actual is None:
                        continue
                    identity = (actual.get("properties") or {}).get(PROPERTY) or {}
                    if not isinstance(identity, dict):
                        continue
                    name = identity.get("step")
                    if (
                        identity.get("run") == run
                        and (identity.get("within") or None) == scope
                        and name in missing_sources
                    ):
                        resolved[str(name)] = {actual["key"]}
                        missing_sources.remove(name)
                    if not missing_sources:
                        break
                if missing_sources:
                    raise JiraError(
                        0,
                        "Could not resolve verification source %s for choice %s."
                        % (", ".join(sorted(missing_sources)), owner["id"]),
                    )
            sources[owner["id"]] = sorted({key for keys in resolved.values() for key in keys})
        if not committed:
            needs += proposed_needs(root, fetched)
        needs += choice_waits(now, ancestors, sources)
        needs += [now["guard"]] if now.get("guard") else []
        children = {i["key"] for i in search("parent = %s" % text(key))} | {
            i["key"] for i in as_they_stand(root, project, [], key)
        }
        poured: set[str] = set()
        own = (fetched.get("properties") or {}).get(PROPERTY) or {}
        if now["kind"] == "root" or own.get("runRoot"):
            if whole is None:
                whole = as_they_stand(root, project, search("project = %s" % text(project)))
            poured = {
                i["key"]
                for i in whole
                if ((i.get("properties") or {}).get(PROPERTY) or {}).get("run") == key
            }
        if now.get("calls"):
            if whole is None:
                whole = as_they_stand(root, project, search("project = %s" % text(project)))
            poured |= {
                i["key"]
                for i in whole
                if ((i.get("properties") or {}).get(PROPERTY) or {}).get("within") == key
            }
        # The destination advertises a reparent before its final cycle check.
        # Read the destination by key: search indexes may still show the old parent.
        for prop, candidate in (fetched.get("properties") or {}).items():
            if not prop.startswith(PARENT_CANDIDATE) or not isinstance(candidate, dict):
                continue
            ticket = prop.rsplit(".", 1)[-1]
            if (fetched.get("properties") or {}).get(PARENT_CANCELLED + ticket):
                continue
            child = candidate.get("child")
            if not isinstance(child, str):
                continue
            child_issue = fetch(candidate.get("childId") or child)
            if child_issue is None:
                continue
            child_parent = ((child_issue.get("fields") or {}).get("parent") or {}).get("key")
            ticket = prop.rsplit(".", 1)[-1]
            applied = (child_issue.get("properties") or {}).get(PARENT_APPLIED + ticket)
            if child_parent == key or (not committed and candidate.get("pending") and not applied):
                todo.append((child_issue["key"], None))
        todo.extend([(n, None) for n in needs] + [(c, key) for c in sorted(children | poured)])
    return False


@journey("journey.answer-through-the-tracker")
def jira_need(request: Request) -> Response:
    """add-need: the issue waits on the one it needs, a Blocks link, where
    that closes no cycle."""
    return linked_to(request, fresh=False)


def remove_link(waiter: str, link_id: str) -> None:
    """Persist the identity before DELETE. A failed DELETE preserves the old basis.
    Once Jira removes that link ID, re-adding the same endpoints cannot revive it."""
    call("PUT", of(waiter, "properties", LINK_HISTORY), {"tracked": True})
    call("PUT", of(waiter, "properties", REMOVED_LINK + link_id), {"link": link_id})
    call("DELETE", "/rest/api/3/issueLink/" + urllib.parse.quote(link_id, safe=""))


def remember_additions(
    issue: dict[str, Any],
    needs: str | None = None,
    native_id: str | None = None,
    identified: Callable[[list[str]], None] | None = None,
) -> bool:
    """Persist visible native IDs. Missing read-back is not a recorded addition."""
    props = issue.get("properties") or {}
    links = blocking_link_ids(issue, needs, native_id)
    if links and identified is not None:
        identified(links)
    for ident in links:
        if ADDED_LINK + ident not in props:
            call("PUT", of(issue["id"], "properties", ADDED_LINK + ident), {"link": ident})
    return bool(links)


def linked_to(request: Request, fresh: bool) -> Response:
    """The need written, a Blocks link, where it closes no cycle -- unasked
    where both are steps a pour has just made (fresh), whose needs it read
    whole for a cycle before it made any."""
    if config() is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    confirmed = False
    try:
        ends = []
        for one in (request["id"], request["needs"]):
            issue = fetch_here(one, project)
            if issue is None:
                return {
                    "status": "failed",
                    "reason": "item-not-found",
                    "exitCode": 1,
                    "summary": "%s names no issue here." % one,
                }
            if not fresh and record(issue).get("kind") == "guard":
                return {"status": "failed", "exitCode": 1, "summary": GUARD_HELD % issue["key"]}
            ends.append(IssueTarget.from_issue(issue, project))
        waiter, prerequisite = ends
        ident, needs = waiter.key, prerequisite.key
        waiting_issue = waiter.read()
        waiting = record(waiting_issue)
        checkout = request.get("root")
        if not fresh:
            recover_need_proposals(checkout, waiter.native_id, waiting_issue)
            waiting_issue = waiter.read()
            waiting = record(waiting_issue)

        def refusal(issue: dict[str, Any]) -> Response:
            answer: Response = {
                "status": "failed",
                "reason": "cycle",
                "exitCode": 1,
                "summary": "%s needing %s would close a cycle." % (ident, needs),
            }
            native_cycle = reaches(
                checkout, project, prerequisite.native_id, waiter.native_id, committed=True
            )
            for link in issue["fields"].get("issuelinks") or []:
                if (
                    native_cycle
                    and (link.get("type") or {}).get("name") == "Blocks"
                    and (link.get("inwardIssue") or {}).get("id") == prerequisite.native_id
                ):
                    answer["edge"] = {"id": ident, "needs": needs}
                    answer["summary"] += (
                        " Jira link %s is present. Resolve the cycle by explicitly "
                        "removing a dependency." % link["id"]
                    )
                    try:
                        reopen_choice_roots(checkout, project, issue, repair_only=True)
                    except JiraError as error:
                        answer["summary"] += (
                            " Choice repair is incomplete: " + failed(error)["summary"]
                        )
                    break
            return answer

        existing = blocking_link_ids(waiting_issue, needs, prerequisite.native_id)
        if waiter.native_id == prerequisite.native_id or (
            not fresh
            and existing
            and reaches(checkout, project, prerequisite.native_id, waiter.native_id, committed=True)
        ):
            return refusal(waiter.read())
        discovery = None
        if not existing:
            with (
                proposed_need(checkout, waiter.native_id, needs, prerequisite.native_id)
                if not fresh
                else contextlib.nullcontext(None)
            ) as submitting:
                if not fresh:
                    if reaches(checkout, project, prerequisite.native_id, waiter.native_id):
                        return refusal(waiter.read())
                    discovery = choice_discovery(project, waiting_issue, checkout)
                waiter.read()
                prerequisite.read()
                if submitting is not None:
                    submitting("submitted")
                try:
                    call(
                        "POST",
                        "/rest/api/3/issueLink",
                        {
                            "type": {"name": "Blocks"},
                            "outwardIssue": {"id": prerequisite.native_id},
                            "inwardIssue": {"id": waiter.native_id},
                        },
                    )
                except JiraError as error:
                    if not fresh and (error.status == 0 or error.status >= 500):
                        # A lost response proves no authorship. Report and repair a
                        # link we can see without attributing it to this request.
                        try:
                            observed = waiter.read()
                        except JiraError:
                            observed = None
                        if observed and (
                            links := blocking_link_ids(observed, needs, prerequisite.native_id)
                        ):
                            confirmed = True
                            if submitting is not None:
                                submitting("identified", links)
                    raise
                confirmed = True
                if submitting is not None:
                    submitting("acknowledged")
                waiting_issue = waiter.read()
                if not fresh:
                    assert submitting is not None
                    if not remember_additions(
                        waiting_issue,
                        needs,
                        prerequisite.native_id,
                        lambda links: submitting("identified", links),
                    ):
                        # The acknowledged native request finished, but the edge
                        # vanished before its ID could be retained. Retire the
                        # pre-request basis and report the missing evidence.
                        raise JiraError(
                            0,
                            "Jira acknowledged the addition but no native link ID "
                            "could be recorded.",
                        )
                    assert submitting is not None
                    submitting("recorded")
            endpoint_keys = [
                endpoint["key"]
                for link in waiting_issue["fields"].get("issuelinks") or []
                if (link.get("type") or {}).get("name") == "Blocks"
                and link.get("inwardIssue")
                and (endpoint := native_prerequisite(waiting_issue, link))["id"]
                == prerequisite.native_id
            ]
            if not endpoint_keys:
                raise JiraError(
                    0, "Jira could not confirm the dependency between the allocated issues."
                )
            ident, needs = waiting_issue["key"], endpoint_keys[0]
            waiting = record(waiting_issue)
            wrote(checkout, ident, waiting.get("parent"), waiting.get("run"), edge=(needs, True))
            if not fresh:
                # Jira returns 201 for a duplicate too. An ID read after the POST
                # identifies a link, never its author. Only explicit removal deletes it.
                if reaches(
                    checkout, project, prerequisite.native_id, waiter.native_id, committed=True
                ):
                    return refusal(waiter.read())
                # The link itself and its immutable removal receipts carry graph
                # changes. A duplicate POST adds no new revision to the same graph.
                reopen_choice_roots(checkout, project, waiter.read(), discovery, repair_only=True)
        elif not fresh:
            confirmed = True
            remember_additions(waiting_issue, needs, prerequisite.native_id)
            wrote(checkout, ident, waiting.get("parent"), waiting.get("run"), edge=(needs, True))
            reopen_choice_roots(checkout, project, waiting_issue, discovery, repair_only=True)
    except (JiraError, OSError) as error:
        failure = (
            error
            if isinstance(error, JiraError)
            else JiraError(0, "Could not maintain the dependency reservation: %s" % error)
        )
        if confirmed:
            detail = failed(failure)["summary"]
            if not fresh:
                try:
                    reopen_choice_roots(
                        checkout, project, waiter.read(), discovery, repair_only=True
                    )
                except JiraError as repair:
                    detail += ". Choice repair: " + failed(repair)["summary"]
            return {
                "status": "failed",
                "reason": "adapter-failed",
                "exitCode": 1,
                "edge": {"id": ident, "needs": needs},
                "summary": (
                    "Jira acknowledged or showed %s needing %s. "
                    "The request did not finish: %s" % (ident, needs, detail)
                ),
            }
        return failed(failure, [("item-not-found", 404)])
    return {
        "status": "completed",
        "summary": "%s needs %s." % (ident, needs),
        "edge": {"id": ident, "needs": needs},
        "exitCode": 0,
    }


@journey("journey.answer-through-the-tracker")
def jira_pour(request: Request) -> Response:
    steps = list(request.get("steps") or [])
    if not steps:
        return {
            "status": "failed",
            "reason": "no-steps",
            "exitCode": 1,
            "summary": "No steps to pour.",
        }
    seen: set[str] = set()
    authored: set[tuple[str | None, str]] = set()
    for s in steps:
        named = str(s.get("key") or s["id"])
        scoped = (s.get("within"), s["id"])
        if named in seen or scoped in authored:
            # One id per step comes back, so two steps with one id pour nothing.
            return {
                "status": "failed",
                "reason": "duplicate-step",
                "exitCode": 1,
                "summary": "Two steps share the id %s, so nothing was poured."
                % (named if named in seen else s["id"]),
            }
        seen.add(named)
        authored.add(scoped)
    try:
        ordered = in_order(steps)
    except LookupError as e:
        return {"status": "failed", "reason": "step-not-found", "exitCode": 1, "summary": str(e)}
    except ValueError as e:
        return {"status": "failed", "reason": "cycle", "exitCode": 1, "summary": str(e)}
    try:
        held_choices(request.get("choice"), steps, request.get("verifyUsing"))
    except ValueError as e:
        return {
            "status": "failed",
            "reason": "bad-choice",
            "exitCode": 1,
            "summary": "%s Nothing was poured." % e,
        }
    root = request.get("root")
    if request.get("choice") or any(
        s.get("within") or s.get("calls") or s.get("whenChoice") is not None for s in steps
    ):
        return pour_guarded(request, steps, ordered)
    receipt: dict[str, Any] = {}
    made, root_id = make(
        {
            "root": root,
            "title": request["title"],
            "description": request.get("description"),
            "verifyUsing": list(request.get("verifyUsing") or []),
        },
        root=True,
        flat_step_count=len(steps),
        receipt=receipt,
    )
    if made["status"] != "completed":
        if root_id is None:
            return made
        # Jira allocated this root even if its complete issue cannot be read.
        root_id = IssueTarget.from_issue(receipt, receipt["project"]).receipt_id()
        return {
            "status": "failed",
            "reason": "adapter-failed",
            "exitCode": 1,
            "rootId": root_id,
            "stepIds": [],
            "summary": "Poured 0 of %d steps under %s: %s" % (len(steps), root_id, made["summary"]),
        }
    root_id = made["item"]["id"]
    project = receipt["project"]
    root_target = IssueTarget.from_issue(receipt, project)
    ids: dict[str, str] = {}
    native_steps: dict[str, str] = {}

    def cut_short(said: Response) -> Response:
        """A pour that fails after making its root names the root and the steps
        it made, so that what is in Jira can be found and put right."""
        root_id = root_target.receipt_id()
        done = [
            IssueTarget(ids[x["id"]], native_steps[x["id"]], project).receipt_id()
            for x in steps
            if x["id"] in ids
        ]
        return {
            "status": "failed",
            "reason": "adapter-failed",
            "exitCode": 1,
            "rootId": root_id,
            "stepIds": done,
            "summary": "Poured %d of %d steps under %s%s, and the next failed: %s"
            % (
                len(done),
                len(steps),
                root_id,
                " (%s)" % ", ".join(done) if done else "",
                said["summary"],
            ),
        }

    for s in ordered:
        try:
            root_id = root_target.read()["key"]
        except JiraError as error:
            return cut_short(failed(error))
        step_receipt: dict[str, Any] = {}
        step, key = make(
            {
                "root": root,
                "title": s["title"],
                "parent": root_id,
                "step": s["id"],
                "claim": s.get("claim"),
                "run": root_id,
            },
            run_origin=receipt,
            parent_id=receipt["id"],
            receipt=step_receipt,
        )
        if key is not None:
            ids[s["id"]] = (step.get("item") or {}).get("id") or key
            native_steps[s["id"]] = step_receipt["id"]
        if step["status"] != "completed":
            return cut_short(step)
        try:
            call(
                "PUT",
                root_target.path("properties", MEMBER_ROLE + ids[s["id"]]),
                stored_member_role({"step": s["id"]}),
            )
        except JiraError as error:
            return cut_short(failed(error))
        for n in s.get("needs") or []:
            edge = linked_to(
                {"root": root, "id": native_steps[s["id"]], "needs": native_steps[n]}, fresh=True
            )
            if edge["status"] != "completed":
                return cut_short(edge)
    try:
        root_id = root_target.read()["key"]
        for name, native in native_steps.items():
            current = IssueTarget(ids[name], native, project).read()["key"]
            if current != ids[name]:
                raise JiraError(
                    409, "Step %s was renamed during the pour to %s." % (ids[name], current)
                )
    except JiraError as error:
        return cut_short(failed(error))
    return {
        "status": "completed",
        "summary": "Poured %d steps under %s." % (len(ids), root_id),
        "rootId": root_id,
        "stepIds": [ids[s["id"]] for s in steps],
        "exitCode": 0,
    }


def made_at_once(
    checkout: str | None, fields: dict[str, Any], own: dict[str, Any]
) -> dict[str, Any]:
    """One issue made by one write: its fields and the adapter's property
    together in the create, so that what holds it -- the guard it names --
    holds it from the moment Jira has made it; its key. Jira takes no more
    than one link in a create, so a need is written after it, by itself. The create
    receipt identifies the issue by key and native ID."""
    body: dict[str, Any] = {"fields": fields, "properties": [{"key": PROPERTY, "value": own}]}
    made: dict[str, Any] = call("POST", "/rest/api/3/issue", body)
    if not isinstance(made, dict) or not reported_holder(made):
        raise JiraError(0, "Jira did not return a complete allocation receipt.")
    key = str(made["key"])
    wrote(
        checkout,
        key,
        own.get("run")
        if fields.get("parent")
        else None,  # Members are created under the run by ID.
        own.get("run"),
        own.get("within"),
        parent_confirmed=True,
        issue_id=made.get("id"),
    )
    return made


# What the core says of these, as an adapter of its own says it.
GUARD_HELD = (
    "%s is a pour's guard: only the pour that made it closes it, and nothing else writes it."
)
CALL_NEED_HELD = (
    "%s needs %s, which was poured within it: a calling step needs every item of its "
    "call, and that need is not taken off."
)


class LinkRefused(Exception):
    """A need a guarded pour asked for and did not get, in Jira's words."""


def pour_guarded(request: Request, steps: list[Any], ordered: list[Any]) -> Response:
    """A pour of steps that call a formula, which Jira cannot write at once,
    held on a guard until it is whole, one write at a time:

    1. the guard: a task labelled blocked, under no parent -- outside the
       root's epic -- its property saying it is a guard;
    2. the root, an Epic labelled root, its property naming the guard;
    3. the guard's property given the root's run;
    4. each step, in the order given, under the root, made by one create
       with its property -- its step, its claim, its run, the calling step
       it stands within, and, for a calling step, the formula it calls and
       the guard -- and then, a Blocks link each, as add-need writes one,
       its needs and its calling step's need of it, since Jira takes no
       more than one link in a create;
    5. the guard closed, by its transition alone.

    Stopped after any of them, nothing it made can complete: the root and
    every calling step name the guard from the create that made each, a
    close of one is refused while its guard stands open (blockers), a
    guard's close is refused, and nothing closes one in the wake of another
    close; and nothing of the pour is given ready while the guard stands
    open (jira_ready), so a step made before its needs are linked is no
    work yet. A pour that fails part of the way names the guard, the root
    and the steps it made, in the order given."""
    checkout = request.get("root")
    project, refused = opened(checkout)
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    ref = request.get("formulaRef") or request["title"]
    has_choices = bool(request.get("choice") or any(s.get("choice") for s in steps))
    guard: str | None = None
    root_id: str | None = None
    ids: dict[str, str] = {}
    targets: dict[str, IssueTarget] = {}

    def named(s: Any) -> str:
        return str(s.get("key") or s["id"])

    def task(title: str, labels: list[str], **more: Any) -> dict[str, Any]:
        fields = {
            "project": {"key": project},
            "summary": title,
            "issuetype": {"name": "Task"},
            "priority": {"name": PRIORITIES[2]},
            "labels": labels,
        }
        fields.update(more)
        return fields

    try:
        receipt = made_at_once(checkout, task("Pour of %s" % ref, ["blocked"]), {"kind": "guard"})
        guard = str(receipt["key"])
        guard_target = IssueTarget.from_issue(receipt, project)
        fields = task(request["title"], ["root"], issuetype={"name": "Epic"})
        described = keep_verify_using(
            request.get("description"), list(request.get("verifyUsing") or [])
        )
        if described:
            fields["description"] = adf(described)
        root_own = {
            "guard": guard,
            **({"choice": request["choice"]} if request.get("choice") else {}),
            **({"choicesInRun": True} if has_choices else {}),
        }
        root_receipt = made_at_once(checkout, fields, root_own)
        root_target = IssueTarget.from_issue(root_receipt, project)
        root_id = root_target.key
        root_id = root_target.read()["key"]
        membership = {"run": root_id, "runOrigin": {"key": root_id, "id": root_receipt["id"]}}
        call(
            "PUT",
            guard_target.path("properties", PROPERTY),
            {"kind": "guard", **membership},
        )
        wrote(checkout, guard, run=root_id)
        for s in ordered:
            membership["run"] = root_target.read()["key"]
            own: dict[str, Any] = {"step": s["id"], **membership}
            if has_choices:
                own["choicesInRun"] = True
            if s.get("whenChoice") is not None:
                own["whenChoice"] = s["whenChoice"]
            if s.get("choice"):
                own["choice"] = s["choice"]
            if s.get("claim"):
                own["claim"] = s["claim"]
            more: dict[str, Any] = {"parent": {"id": root_target.native_id}}
            if s.get("calls"):
                own["calls"] = s["calls"]
                own["guard"] = guard
                described = keep_verify_using(
                    s.get("description"), list(s.get("verifyUsing") or [])
                )
                if described:
                    more["description"] = adf(described)
            if s.get("within"):
                caller = targets[str(s["within"])]
                own["within"] = caller.read()["key"]
                own["callerId"] = caller.native_id
            created = made_at_once(checkout, task(s["title"], [], **more), own)
            targets[named(s)] = IssueTarget.from_issue(created, project)
            made = str(created["key"])
            ids[named(s)] = made
            if has_choices:
                # Publish membership as each create succeeds. If publishing
                # fails, parent search and the write journal recover this
                # unfinished run without hydrating unrelated runs.
                root_own["choiceItems"] = list(ids.values())
                wrote(checkout, root_id)
                call("PUT", root_target.path("properties", PROPERTY), root_own)
            # Each need, then the calling step's need of it, a link each: the
            # writes add-need makes.
            edges = [
                (targets[named(s)].native_id, targets[str(n)].native_id)
                for n in s.get("needs") or []
            ]
            if s.get("within"):
                edges.append((targets[str(s["within"])].native_id, targets[named(s)].native_id))
            for waiter, needed in edges:
                edge = linked_to({"root": checkout, "id": waiter, "needs": needed}, fresh=True)
                if edge["status"] != "completed":
                    raise LinkRefused(edge["summary"])
        # Before publishing completion confirm the identity and project of every allocation.
        root_id = root_target.read()["key"]

        def confirm_members() -> None:
            if root_target.read()["key"] != root_id or guard_target.read()["key"] != guard:
                raise JiraError(409, "The pour root or guard was renamed during completion.")
            for name, target in targets.items():
                if ids[name] != target.read()["key"]:
                    raise JiraError(409, "Step %s was renamed during the pour." % ids[name])

        confirm_members()
        definitions = [(None, request.get("choice"))] + [(named(s), s.get("choice")) for s in steps]
        for owner_key, definition in definitions:
            if definition is None:
                continue
            owner_id = ids[owner_key] if owner_key else root_id
            by_step = {s["id"]: ids[named(s)] for s in steps if s.get("within") == owner_key}
            owner_target = targets[owner_key] if owner_key else root_target
            mine = dict((owner_target.read().get("properties") or {}).get(PROPERTY) or {})
            mine.update(choice=definition, choiceNeeds=[by_step[n] for n in definition["needs"]])
            if owner_key is None:
                root_own.update(mine)
            else:
                wrote(checkout, owner_id, run=root_id)
                call("PUT", of(owner_target.native_id, "properties", PROPERTY), mine)
        # Store the roles relevant to checking this run on its root. A deleted
        # issue cannot tell a consumer whether it was a required calling step.
        # Separate properties keep each value bounded as the run grows.
        roles = []
        for step in steps:
            role = {k: step[k] for k in ("step", "calls", "whenChoice") if k in step}
            role["step"] = step["id"]
            if step.get("within"):
                role["within"] = ids[step["within"]]
            roles.append({"key": MEMBER_ROLE + ids[named(step)], "value": stored_member_role(role)})
        if has_choices:
            if roles:
                call("PUT", root_target.path(), {"properties": roles})
            root_own["indexedChoiceRoles"] = True
            root_own["choiceItems"] = [ids[named(s)] for s in steps]
        elif not roles:
            # Distinguish an ordinary run known to contain no calls from a
            # legacy wrapper that never recorded which calls it contained.
            root_own["indexedChoiceRoles"] = True
        root_own["whole"] = True
        # The root marked whole: so a guard Jira no longer holds -- deleted,
        # as old done issues are, once it closed -- holds nothing of the run.
        wrote(checkout, root_id)
        if roles and not has_choices:
            # Preserve the guard's write boundary for ordinary nested pours.
            # Call membership and the complete root become visible together.
            call(
                "PUT",
                root_target.path(),
                {"properties": [*roles, {"key": PROPERTY, "value": root_own}]},
            )
        else:
            call("PUT", root_target.path("properties", PROPERTY), root_own)
        # Closed by the transition alone: a reason is a comment, a write of
        # its own, which could fail once the guard was closed.
        if not close_one(
            guard_target, None, ObservedParents(checkout), before_transition=confirm_members
        ):
            raise JiraError(0, "the guard %s has no transition to done" % guard)
        confirm_members()
    except (JiraError, LinkRefused) as e:
        said = failed(e)["summary"] if isinstance(e, JiraError) else str(e)
        root_id = root_target.receipt_id() if root_id else None
        guard = guard_target.receipt_id() if guard else None
        done = [targets[named(x)].receipt_id() for x in steps if named(x) in targets]
        out: Response = {
            "status": "failed",
            "reason": "adapter-failed",
            "exitCode": 1,
            "stepIds": done,
            "summary": "Poured %d of %d steps%s%s, and the next write failed: %s"
            % (
                len(done),
                len(steps),
                " under %s" % root_id if root_id else ", no root made",
                " (%s)" % ", ".join(done) if done else "",
                said,
            ),
        }
        if root_id:
            out["rootId"] = root_id
        if guard:
            out["guardId"] = guard
        return out
    return {
        "status": "completed",
        "summary": "Poured %d steps under %s." % (len(ids), root_id),
        "rootId": root_id,
        "stepIds": [ids[named(s)] for s in steps],
        "exitCode": 0,
    }


def pours_held(every: dict[str, Record]) -> dict[str, dict[str, Any]]:
    """Each pour not known to be whole, by its guard, of every issue listed
    (by key), as dotdiw tells one: a guard is an issue that reads as one, or
    a key an issue names as its guard; its pour's roots are each namer's
    run, or the namer itself where it names none, and the guard's own run.
    A guard that stands open and reads as one holds its run whatever its
    roots read; otherwise a root that reads whole -- marked so once every
    issue and link was made -- holds nothing, and nor does a root no longer
    listed. With a root listed that does not read whole, the pour
    holds unless its guard reads closed: listed so, or read so by its key,
    which only then is read. One no lookup finds holds; one Jira would not
    answer holds, and what it said is kept (unread). What it holds: the
    guard, every namer, every issue of its roots' runs and the roots."""
    named: dict[str, list[str]] = {}
    for k, o in every.items():
        g = o.get("guard")
        if isinstance(g, str) and g:
            named.setdefault(g, []).append(k)
    out: dict[str, dict[str, Any]] = {}
    for g in sorted({k for k, o in every.items() if o["kind"] == "guard"} | set(named)):
        namers = sorted(named.get(g, []))
        listed = every.get(g)
        roots = {str(every[n].get("run") or n) for n in namers}
        if listed is not None and isinstance(listed.get("run"), str) and listed["run"]:
            roots.add(str(listed["run"]))
        standing = listed is not None and listed["kind"] == "guard" and listed["status"] != "closed"
        live = [r for r in roots if r in every and every[r].get("whole") is not True]
        if not live and not (standing and roots):
            continue
        unread: str | None = None
        if listed is not None:
            if listed["status"] == "closed":
                continue
        else:
            try:
                issue = fetch(g)
            except JiraError as e:
                issue, unread = None, str(failed(e)["summary"])
            if issue is not None and record(issue)["status"] == "closed":
                continue
        runs = [k for k, o in every.items() if k in roots or o.get("run") in roots]
        out[g] = {
            "guard": g,
            "roots": sorted(roots),
            "namers": namers,
            "holds": sorted({g, *namers, *runs}),
            "unread": unread,
        }
    return out


def whole_by_its_run(guard: Record) -> bool:
    """Whether a guard's pour is known to be whole: the root of the run the
    guard was given, read by its key -- never as a search has it, which may
    be without the root, or without its mark -- reads whole. A guard given
    no run yet stopped before its root could be known, and is not."""
    run = guard.get("run")
    if not isinstance(run, str) or not run:
        return False
    fetched = fetch(run)
    return fetched is not None and record(fetched).get("whole") is True


def guarded_still(guard: Record, namers: list[Record]) -> bool:
    """Whether the pour a guard holds is not known to be whole (pours_held),
    given the guard and the open issues that name it: some root of it --
    each namer's run, or the namer itself, and the guard's own run -- that
    is not read by its key as whole: no lookup reads it -- deleted, or not
    the token's to see, which Jira's 404 does not tell apart -- or it reads
    otherwise."""
    roots = {str(n.get("run") or n["id"]) for n in namers}
    if isinstance(guard.get("run"), str) and guard["run"]:
        roots.add(guard["run"])
    for k in sorted(roots):
        fetched = fetch(k)
        if fetched is None or record(fetched).get("whole") is not True:
            return True
    return False


def legacy_choice_entries(issue: dict[str, Any]) -> list[dict[str, Any]]:
    """Only unversioned, settled choice facts can require basis migration."""
    props = issue.get("properties") or {}
    accepted = admitted_writes(props)
    cutoff = max(
        (
            entry["key"]
            for name, entry in props.items()
            if name.startswith(CHOICE_WRITE)
            and isinstance(entry, dict)
            and isinstance(entry.get("key"), str)
            and (
                entry.get("reopen")
                or (
                    entry.get("nativeLinks")
                    and not entry.get("pending")
                    and not publication_pending(entry, props, accepted)
                )
            )
        ),
        default="",
    )
    return [
        entry
        for name, entry in props.items()
        if name.startswith(CHOICE_WRITE)
        and isinstance(entry, dict)
        and isinstance(entry.get("key"), str)
        and name == CHOICE_WRITE + entry["key"]
        and isinstance(entry.get("basis"), str)
        and entry["key"] > cutoff
        and (entry.get("outcome") or entry.get("pending"))
        and not entry.get("nativeLinks")
    ]


def legacy_choice_barriers(issue: dict[str, Any]) -> set[str]:
    entries = legacy_choice_entries(issue)
    # A pending publication or conflicting outcomes are historical facts.
    # Editing a prerequisite cannot turn either into a new decision.
    settled = [r for r in entries if not r.get("pending") and r.get("outcome")]
    if settled:
        latest = max(settled, key=lambda r: r["key"])
        # A later completed choice on revised evidence superseded attempts
        # on the earlier basis. Same-basis conflicts remain barriers.
        entries = [r for r in entries if r["basis"] == latest["basis"] or r["key"] >= latest["key"]]
    outcomes: dict[str, set[str]] = {}
    for entry in entries:
        if not entry.get("pending") and entry.get("outcome"):
            outcomes.setdefault(entry["basis"], set()).add(entry["outcome"])
    return {r["key"] for r in entries if r.get("pending") or len(outcomes.get(r["basis"], ())) > 1}


def migration_epoch(issue: dict[str, Any]) -> str | None:
    """Only the most recent choice record can authorize legacy status repair."""
    props = issue.get("properties") or {}
    latest = max(
        (
            name
            for name in props
            if name.startswith(CHOICE_WRITE)
            and isinstance(props[name], dict)
            and name == CHOICE_WRITE + str(props[name].get("key"))
            and isinstance(props[name].get("basis"), str)
        ),
        default="",
    )
    return latest[len(CHOICE_WRITE) :] if latest and props[latest].get("legacyWithdrawal") else None


def repair_lease(checkout: str | None, target: str, name: str) -> str:
    journal = lately(checkout)
    if journal is None:
        raise JiraError(0, "No Jira workspace is available for choice repair.")
    site = (config() or ("",))[0].rstrip("/").lower()
    ident = hashlib.sha256(json.dumps([site, target, name]).encode()).hexdigest()
    return os.path.join(os.path.dirname(journal), "jira-choice-" + ident + ".lock")


def repair_origin(checkout: str | None, *, create: bool) -> str | None:
    journal = lately(checkout)
    if journal is None:
        return None
    path = os.path.join(os.path.dirname(journal), "jira-repair-origin")
    try:
        file = open(path, "a+b" if create else "rb")
    except FileNotFoundError:
        return None
    with file:
        fcntl.flock(file, fcntl.LOCK_EX if create else fcntl.LOCK_SH)
        file.seek(0)
        identity = file.read().decode("ascii")
        if not identity and create:
            identity = os.urandom(16).hex()
            file.write(identity.encode("ascii"))
            file.flush()
            os.fsync(file.fileno())
        return identity or None


def repair_ticket_waits(checkout: str | None, key: str, name: str, ticket: dict[str, Any]) -> bool:
    key = ticket.get("subjectId") or key
    settled = ticket.get("settled") is True
    path = repair_lease(checkout, key, name)
    try:
        lease = open(path, "r+b")
    except FileNotFoundError:
        if ticket.get("origin") and ticket["origin"] == repair_origin(checkout, create=False):
            # This home unlinks only after establishing that no transition can land.
            discard_property(key, name)
            return False
        # Leave the acknowledgement for the home holding the submitted lease.
        return not settled
    with lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return not settled
        if not os.path.exists(path):
            current = (held(key).get("properties") or {}).get(name)
            return bool(current and not current.get("settled"))
        if not settled and lease.read() == b"submitted":
            return True
        discard_property(key, name)
        os.unlink(path)
    return False


def repair_in_flight(
    checkout: str | None, issue: dict[str, Any], owner: str, owner_id: str | None = None
) -> bool:
    """A native transition acknowledges its own ticket in the same Jira request."""
    for name, ticket in (issue.get("properties") or {}).items():
        if (
            not name.startswith(REPAIR_TICKET)
            or not isinstance(ticket, dict)
            or (
                ticket["ownerId"] != owner_id
                if owner_id and ticket.get("ownerId")
                else ticket.get("owner") != owner
            )
        ):
            continue
        if ticket.get("settled") is True:
            # Recovery is housekeeping once Jira acknowledged the transition.
            with contextlib.suppress(JiraError, OSError):
                repair_ticket_waits(checkout, issue["key"], name, ticket)
        elif repair_ticket_waits(checkout, issue["key"], name, ticket):
            return True
    return False


def pending_reopen(issue: dict[str, Any], key: str) -> bool:
    records = record(issue).get("choiceRecords") or []
    latest: Mapping[str, Any] = max(records, key=lambda r: r["key"], default={})
    return latest.get("key") == key and bool(latest.get("reopen") and latest.get("pending"))


def reopen_choice_item(
    checkout: str | None,
    owner: str,
    epoch: str,
    target: str,
    *,
    action: Literal["migration", "reopen", "selection"] = "migration",
    owner_id: str | None = None,
    target_id: str | None = None,
) -> bool:
    """Fence one native transition against a concurrent pending or published choice."""

    def active() -> bool:
        issue = held(owner_id or owner)
        if action == "migration":
            return migration_epoch(issue) == epoch
        if action == "reopen":
            return pending_reopen(issue, epoch)
        props = issue.get("properties") or {}
        vote = props.get(CHOICE_WRITE + epoch) or {}
        return vote.get("pending") is True and not superseded_choice_write(
            props, epoch, vote.get("basis"), admitted_writes(props)
        )

    if not active():
        return False
    name = REPAIR_TICKET + os.urandom(16).hex()
    address = target_id or target
    path = repair_lease(checkout, address, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "x+b") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        ticket = {"owner": owner, "origin": repair_origin(checkout, create=True)}
        if owner_id and target_id:
            ticket.update(ownerId=owner_id, subjectId=target_id)
        # A failed registration has never submitted a native transition.
        try:
            call("PUT", of(address, "properties", name), ticket)
        except JiraError:
            os.unlink(path)
            raise
        submitted = False
        acknowledged = False
        try:
            issue = held(address)
            status = record(issue)["status"]
            if status == "open" or (
                action == "migration" and status not in ("closed", "in_progress")
            ):
                return False
            fields = issue.get("fields") or {}
            category = ((fields.get("status") or {}).get("statusCategory") or {}).get("key")
            body: dict[str, Any] = {
                "properties": [{"key": name, "value": dict(ticket, settled=True)}]
            }
            method, endpoint = "PUT", of(address)
            if category != "new":
                way = way_to(address, "new")
                if way is None:
                    if action != "migration":
                        raise JiraError(409, "%s has no transition to open" % target)
                    return False
                body["transition"] = {"id": way}
                method, endpoint = "POST", of(address, "transitions")
            if action != "migration" and status == "blocked":
                body["fields"] = {
                    "labels": [label for label in fields.get("labels") or [] if label != "blocked"]
                }
            if not active():
                return False
            lease.write(b"submitted")
            lease.flush()
            os.fsync(lease.fileno())
            submitted = True
            call(method, endpoint, body)
            submitted = False
            acknowledged = True
            wrote(checkout, issue["key"], record(issue).get("parent"), record(issue).get("run"))
            return True
        except JiraError as error:
            if 400 <= error.status < 500:
                submitted = False
            raise
        finally:
            if not submitted:
                lease.seek(0)
                lease.truncate()
                lease.flush()
                os.fsync(lease.fileno())
                try:
                    if acknowledged:
                        with contextlib.suppress(JiraError):
                            discard_property(address, name)
                    else:
                        discard_property(address, name)
                finally:
                    os.unlink(path)


def choice_inputs(owner: str, view: RunChoice, every: dict[str, Record]) -> set[str]:
    inputs = set(view["prerequisiteItems"])
    if any("{{" in line for line in every[owner].get("verifyUsing") or []):
        inputs.update(choice_sources(every).get(owner, ()))
    return {
        source["id"]
        for source in required_evidence_inputs(
            (
                every[n]
                for n in inputs
                if n in every and not choice_inactive(every[n], every, check_evidence=False)
            ),
            every,
        )
    }


def absent_proposal(issue: dict[str, Any], item: Record) -> bool:
    return any(
        intent["needs"] not in item["needs"]
        for _, intent in outstanding_needs(issue.get("properties") or {})
    )


def choice_write_waits(
    owner: str,
    view: RunChoice,
    every: dict[str, Record],
    raw: dict[str, dict[str, Any]],
    checkout: str | None,
    reopening: bool,
) -> bool:
    if not reopening and (view.get("evidencePending") or pending_propagations(raw[owner])):
        return True
    if not reopening and any(
        absent_proposal(raw[key], every[key])
        for key in choice_inputs(owner, view, every).intersection(raw)
    ):
        return True
    return any(
        repair_in_flight(checkout, issue, owner, raw[owner].get("id")) for issue in raw.values()
    )


def membership_directory(run: str) -> str:
    site = (config() or ("",))[0].rstrip("/")
    owner = hashlib.sha256(json.dumps([site, run]).encode()).hexdigest()
    return os.path.expanduser("~/.dotdiw/trackers/jira-member-roles/" + owner)


def local_member_roles(run: str) -> dict[str, dict[str, Any]]:
    directory = membership_directory(run)
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise JiraError(0, "Could not read membership for %s: %s" % (run, error)) from error
    roles = {}
    try:
        for name in names:
            if name.endswith(".json"):
                with open(os.path.join(directory, name), encoding="utf-8") as f:
                    receipt = json.load(f)
                roles[receipt["id"]] = receipt["role"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise JiraError(0, "Could not read membership for %s: %s" % (run, error)) from error
    return roles


def keep_member_role(run: str, key: str, role: dict[str, Any]) -> None:
    """Keep a verified immutable role in this home when Jira cannot publish it."""
    directory = membership_directory(run)
    path = os.path.join(directory, hashlib.sha256(key.encode()).hexdigest() + ".json")
    if os.path.isfile(path):
        return
    try:
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=directory, mode="w", encoding="utf-8", delete=False
        ) as f:
            try:
                json.dump({"id": key, "role": role}, f)
                f.flush()
                os.fsync(f.fileno())
                os.replace(f.name, path)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(f.name)
    except OSError as error:
        raise JiraError(
            0, "Could not retain membership of %s in %s: %s" % (key, run, error)
        ) from error


def member_role(own: Mapping[str, Any]) -> dict[str, Any]:
    return {k: own[k] for k in ("step", "within", "whenChoice", "calls") if own.get(k)}


def stored_member_role(own: Mapping[str, Any]) -> dict[str, Any]:
    role = member_role(own)
    return dict(
        role, scopeDigest=hashlib.sha256(json.dumps(role, sort_keys=True).encode()).hexdigest()
    )


def unfinished_flat_inventory(top: Mapping[str, Any]) -> bool:
    props = top.get("properties") or {}
    expected = props.get(FLAT_STEP_COUNT)
    return expected is not None and sum(name.startswith(MEMBER_ROLE) for name in props) != expected


def recorded_predecessors(top: Mapping[str, Any]) -> Iterator[str]:
    props = top.get("properties") or {}
    for name, value in props.items():
        if (
            not name.startswith(REPLACED_MEMBER)
            or not isinstance(value, dict)
            or not value.get("replacement")
        ):
            continue
        old = name[len(REPLACED_MEMBER) :]
        if ADDED_ROLE + old not in props:
            continue
        if not value.get("recorded"):
            # A legacy writer could name any unassigned or hidden key. An
            # unreadable issue cannot turn that assertion into a deletion.
            continue
        yield old


def retired_role_identity(top: Mapping[str, Any], former: str) -> str | None:
    """The original allocation attested by the owner's confirmed replacement role."""
    props = top.get("properties") or {}
    marker = props.get(REPLACED_MEMBER + former) or {}
    role = props.get(ADDED_ROLE + former) or {}
    if (
        isinstance(marker, dict)
        and isinstance(role, dict)
        and marker.get("recorded")
        and marker.get("replacement")
    ):
        native = role.get("memberId")
        if marker.get("memberId", native) != native:
            raise IncompleteRun(top["key"], former)
        return native if isinstance(native, str) and native else None
    return None


def replacement_member(top: Mapping[str, Any], former: str, native: str) -> dict[str, Any] | None:
    """A retired spelling can still name a live obligation under its native identity."""
    issue = read_issue(native)
    if issue:
        if issue["id"] != native:
            raise IncompleteRun(top["key"], former)
        return issue
    marker = top["properties"].get(REPLACED_MEMBER + former) or {}
    last = marker.get("lastKey", former)
    issue = read_issue(last)
    return issue if issue and issue["id"] == native else None


def retained_member_roles(
    top: dict[str, Any],
    indexed: Iterable[str],
    journal: set[str],
    only: set[str] | None = None,
    *,
    require_complete: bool = False,
    gone: frozenset[str] = frozenset(),
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """Reconcile local membership with confirmed replacements in this same run."""
    local = local_member_roles(top["key"])
    props = top.get("properties") or {}
    native = set(indexed)
    published = {
        name[len(ADDED_ROLE) :]: role
        for name, role in props.items()
        if name.startswith(ADDED_ROLE) and isinstance(role, dict)
    }
    predecessors = {
        old: props[REPLACED_MEMBER + old]["replacement"] for old in recorded_predecessors(top)
    }
    replaced: dict[str, str] = {}
    historical_keys: set[str] = set()
    current: dict[str, dict[str, Any]] = {}

    def predecessor_absent(key: str) -> bool:
        issue = fetch(key)
        if issue is None and require_complete and key not in gone:
            raise IncompleteRun(top["key"], key)
        return issue is None

    # Resolve every generation, including the last replacement, by allocation.
    # A former key of one generation can be the current key of another.
    allocations: dict[str, dict[str, Any] | None] = {}
    for key in sorted(predecessors.keys() | set(predecessors.values())):
        if only is not None and key not in only:
            continue
        role = published.get(key) or {}
        member_id = retired_role_identity(top, key) if key in predecessors else role.get("memberId")
        try:
            if not member_id:
                if key in predecessors and predecessor_absent(key):
                    replaced[key] = predecessors[key]
                continue
            if member_id not in allocations:
                allocations[member_id] = replacement_member(top, key, member_id)
            issue = allocations[member_id]
        except JiraError as error:
            if require_complete:
                raise JiraError(
                    error.status, "Run %s could not verify %s. %s" % (top["key"], key, error.text)
                ) from error
            raise
        historical_keys.add(key)
        if issue is None:
            if (require_complete or key not in predecessors) and key not in gone:
                raise IncompleteRun(top["key"], key)
        else:
            new = issue["key"]
            if new in current and current[new]["memberId"] != member_id:
                raise RunChanged(top["key"])
            current[new] = role
        if key in predecessors and (issue is None or issue["key"] != key):
            replaced[key] = predecessors[key]
    candidates = {}
    for name, role in props.items():
        if not name.startswith(ADDED_ROLE) or not isinstance(role, dict):
            continue
        for old in role.get("previousLocalIds") or []:
            if (
                (only is None or old in only)
                and (old in local or old in journal)
                and old not in native
                and (ADDED_ROLE + old not in props and MEMBER_ROLE + old not in props)
            ):
                candidates[old] = (name[len(ADDED_ROLE) :], member_role(role))
    # Resolve callers before their children, independent of Jira's property order.
    # A child's old within is compared with the caller the move actually remade.
    while candidates:
        count = len(candidates)
        for old, (new, role) in list(candidates.items()):
            previous = member_role(local[old]) if old in local else None
            if previous is not None and (caller := previous.get("within")):
                if caller in candidates:
                    continue
                previous["within"] = replaced.get(caller, caller)
            del candidates[old]
            if previous is not None and previous != role:
                continue
            try:
                absent = predecessor_absent(old)
            except JiraError as error:
                if error.status == 403 and not require_complete:
                    continue
                raise
            if absent:
                replaced[old] = new
        if count == len(candidates):
            break
    obsolete = historical_keys | replaced.keys()
    roles = {key: role for key, role in (local | published).items() if key not in obsolete}
    roles.update(current)
    return roles, obsolete - current.keys()


def attests_member(owner: dict[str, Any], member: str, native: str | None = None) -> bool:
    properties = owner.get("properties") or {}
    return (
        member in poured_members(owner)
        or any(
            isinstance(properties.get(prefix + member), dict)
            for prefix in (MEMBER_ROLE, ADDED_ROLE)
        )
        or bool(
            native
            and any(
                name.startswith(ADDED_ROLE)
                and isinstance(role, dict)
                and role.get("memberId") == native
                for name, role in properties.items()
            )
        )
    )


def attesting_parent(member: Mapping[str, Any]) -> dict[str, Any] | None:
    """A native parent identifies a historical owner only if it also records this member."""
    parent = reported_holder(member["fields"].get("parent"))
    owner = fetch(parent.issue_id) if parent else None
    if owner and attests_member(owner, member["key"]):
        return owner
    return None


def historical_run_parent(
    owner: dict[str, Any], member: Mapping[str, Any], *, added_receipt: bool = False
) -> bool:
    """Prove that a legacy membership key named this issue when the step was created."""
    parent = member["fields"].get("parent") or {}
    native = owner.get("id")
    made = moment(member["fields"].get("created"))
    founded = moment(owner["fields"].get("created"))
    if (
        not native
        or (
            not added_receipt
            and (parent.get("key") != owner["key"] or parent.get("id") not in (None, native))
        )
        or made is None
        or founded is None
        or made <= founded
    ):
        return False
    # A key seen on the parent today need not have belonged to it when the
    # step was created. Read history by immutable ID and require every page.
    start = 0
    while True:
        try:
            page = call("GET", of(native, "changelog"), query={"startAt": start, "maxResults": 100})
        except JiraError:
            return False
        if not isinstance(page, dict) or page.get("startAt") != start:
            return False
        groups = page.get("values")
        if not isinstance(groups, list):
            return False
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("items"), list):
                return False
            for change in group["items"]:
                if not isinstance(change, dict):
                    return False
                field = change.get("fieldId") or change.get("field")
                if not isinstance(field, str) or field.casefold() == "key":
                    return False
        start += len(groups)
        if page.get("isLast") is True:
            total = page.get("total", start)
            return isinstance(total, int) and total == start
        if not groups or page.get("isLast") is not False:
            return False


def verified_run(
    issue: Mapping[str, Any],
    run: str | None = None,
    role: Mapping[str, Any] | None = None,
    owner: dict[str, Any] | None = None,
    *,
    owners: dict[str, dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Verify the containing run. A supplied owner is the inventory being certified.

    Native parentage is movable. Current members identify their original owner
    by Jira ID; historical records need independent evidence for their stored key.
    """
    own = (issue.get("properties") or {}).get(PROPERTY) or {}
    stored = own.get("run")
    if not stored or (
        role is not None
        and (
            member_role(own) != member_role(role)
            or role.get("memberId", issue["id"]) != issue["id"]
        )
    ):
        return None
    origin = reported_holder(own.get("runOrigin"))
    parent = issue["fields"].get("parent") or {}
    parent_id = reported_holder(parent)

    def matches(candidate: dict[str, Any]) -> bool:
        key = candidate["key"]
        if run is not None and key != run:
            return False
        if key != stored:
            if parent.get("key") == key and parent_id != reported_holder(candidate):
                return False
            if not origin:
                candidate_project = ((candidate.get("fields") or {}).get("project") or {}).get(
                    "key"
                )
                member_project = (issue["fields"].get("project") or {}).get("key")
                if candidate_project != member_project:
                    return False
        if origin:
            return (
                candidate.get("id") == origin.issue_id
                and stored in (key, origin.key)
                and (key == stored or attests_member(candidate, issue["key"], issue.get("id")))
            )
        props = candidate.get("properties") or {}
        if key == stored:
            if not attests_member(candidate, issue["key"]):
                return historical_run_parent(candidate, issue)
            if ADDED_ROLE + issue["key"] in props and MEMBER_ROLE + issue["key"] not in props:
                return historical_run_parent(candidate, issue, added_receipt=True)
            return True
        if not attests_member(candidate, issue["key"]):
            return False
        guard = (
            own.get("kind") == "guard"
            and poured_root_metadata(candidate).get("guard") == issue["key"]
        )
        if guard or (parent_id and reported_holder(candidate) == parent_id):
            former = read_issue(stored)
            if former and reported_holder(former) == reported_holder(candidate):
                return True
            saved = props.get(MEMBER_ROLE + issue["key"])
            return bool(
                not guard and isinstance(saved, dict) and member_role(saved) == member_role(own)
            )
        return False

    if owner is not None:
        return owner if matches(owner) else None
    if origin:
        if owners is None:
            candidate = fetch(origin.issue_id)
        else:
            if origin.issue_id not in owners:
                owners[origin.issue_id] = listed_issue(origin.issue_id, None, visible_only=True)
            candidate = owners[origin.issue_id]
        return candidate if candidate and matches(candidate) else None
    if owners is None:
        candidate = read_issue(stored)
    else:
        if stored not in owners:
            owners[stored] = read_issue(stored)
        candidate = owners[stored]
    if candidate and matches(candidate):
        return candidate
    candidate = attesting_parent(issue)
    return candidate if candidate and matches(candidate) else None


def remember_member_role(
    top: dict[str, Any],
    member: str,
    role: Mapping[str, Any],
    *,
    added: bool = False,
    native: str | None = None,
) -> None:
    """Retain the immutable scope seen on a named, positively identified member."""
    props = top.get("properties") or {}
    name = (ADDED_ROLE if added else MEMBER_ROLE) + member
    if (
        role.get("run") != top["key"]
        or not (added or role.get("within") or role.get("whenChoice"))
        or name in props
        or (added and native and attests_member(top, member, native))
    ):
        return
    saved = stored_member_role(role)
    try:
        call("PUT", of(top["key"], "properties", name), saved)
    except JiraError as error:
        if added:
            keep_member_role(top["key"], member, saved)
        elif error.status not in (400, 403):
            raise
    else:
        top.setdefault("properties", {})[name] = saved


def poured_root_metadata(top: Mapping[str, Any]) -> dict[str, Any]:
    """Only a poured root defines the guard and original steps of this inventory."""
    own = (top.get("properties") or {}).get(PROPERTY) or {}
    return {} if own.get("run") and own["run"] != top["key"] else own


def poured_members(top: dict[str, Any]) -> set[str]:
    own = poured_root_metadata(top)
    recorded = {top["key"], *own.get("choiceItems", [])}
    if own.get("guard"):
        recorded.add(own["guard"])
    return recorded


def discovered_members(
    checkout: str | None,
    project: str,
    top: dict[str, Any],
    gone: frozenset[str] = frozenset(),
    *,
    migration: bool = False,
    require_complete: bool = False,
) -> dict[str, dict[str, Any]]:
    """Confirm the exact identity and role of recorded and discovered run members."""
    run = top["key"]
    props = top.get("properties") or {}
    own = poured_root_metadata(top)
    original = poured_members(top)
    known = {
        row["key"]
        for row in search("project = %s ORDER BY created ASC" % text(project))
        if ((row.get("properties") or {}).get(PROPERTY) or {}).get("run") == run
    }
    witnessed: set[str] = set()
    observations = ObservedParents(checkout)
    recent = written_lately(checkout, run=run, known_members=witnessed, observations=observations)
    named, replaced = retained_member_roles(
        top,
        known,
        witnessed,
        require_complete=require_complete,
        gone=gone,
    )
    known.update(witnessed)
    for name, role in props.items():
        if name.startswith(MEMBER_ROLE):
            key = name[len(MEMBER_ROLE) :]
            named[key] = role
            original.add(key)
    if own.get("guard"):
        named[own["guard"]] = {}
    known.update(named)
    members: dict[str, dict[str, Any]] = {}
    with observations.batch(share_parent_reads=True):
        for key in sorted((known | recent.keys()) - replaced):
            role = named.get(key)
            native = (role or {}).get("memberId")
            if not native and not key.upper().startswith(project.upper() + "-"):
                continue
            if migration and own.get("whole") and key == own.get("guard"):
                # The move leaves a released guard behind. Only a still-standing
                # guard holds this run. Distinguish denial from a missing issue.
                issue = listed_issue(key, project, visible_only=False, observations=observations)
                if issue is None or record(issue)["kind"] != "guard":
                    continue
            else:
                issue = listed_issue(
                    native or key,
                    None if native else project,
                    visible_only=True,
                    observations=observations,
                )
            if issue is None:
                if key in known and (key not in gone or key == own.get("guard")):
                    raise IncompleteRun(run, key)
                continue
            if key == own.get("guard") and record(issue)["kind"] != "guard":
                raise IncompleteRun(run, key)
            if verified_run(issue, run, role, top):
                if issue["key"] in members and members[issue["key"]]["id"] != issue["id"]:
                    raise RunChanged(run)
                members[issue["key"]] = issue
                if key not in original:
                    remember_member_role(
                        top,
                        issue["key"],
                        issue["properties"][PROPERTY],
                        added=True,
                        native=issue["id"],
                    )
            elif key in known:
                # A reused run key can still appear on another owner's members in search.
                # A competing parent receipt rules out discovery by spelling alone.
                # A contradictory receipt on this owner remains an incomplete inventory.
                origin = reported_holder(
                    ((issue.get("properties") or {}).get(PROPERTY) or {}).get("runOrigin")
                )
                if key not in original and key not in named:
                    if origin and origin.issue_id != top.get("id"):
                        continue
                    if (
                        not origin
                        and (other := attesting_parent(issue))
                        and other["id"] != top["id"]
                    ):
                        continue
                raise IncompleteRun(run, key)
    return members


class RunMembership:
    """The immutable roles available to one graph read, grouped by project and run."""

    def __init__(self, checkout: str | None, complete_run: str | None = None):
        self.checkout = checkout
        self.complete_run = complete_run
        self.projects: dict[str, dict[str, dict[str, Any]]] = {}
        self.by_run: dict[str, dict[str, dict[str, Any]]] = {}
        self.additions: dict[
            tuple[str, str | None, frozenset[str]], dict[str, dict[str, Any] | None]
        ] = {}
        self.exact_issues: dict[str, dict[str, Any]] = {}
        self.exact_roles: dict[str, dict[str, Any] | None] = {}
        self.verified_runs: dict[str, str] = {}
        self.native_child_ids: dict[str, str] = {}
        self.native_roots: dict[str, dict[str, Any]] = {}
        self.native_parents: dict[str, tuple[str | None, str | None]] = {}
        self.predecessors: set[str] = set()
        self.native_scopes: set[tuple[str, str | None]] = set()

    def discover_parents(self, top: dict[str, Any], within: str | None = None) -> None:
        """Index possible former parents once per scope, without requiring their completion."""
        scope = (top["key"], within)
        if scope in self.native_scopes:
            return
        self.native_scopes.add(scope)
        predecessors = set(recorded_predecessors(top))
        self.predecessors.update(predecessors)
        props = top.get("properties") or {}
        replacements = {props[REPLACED_MEMBER + key]["replacement"] for key in predecessors}
        run = top["key"]
        self.native_roots[run] = top
        if within is None:
            for member in poured_members(top):
                self.native_parents.setdefault(member, (run, None))
        for name, role in (top.get("properties") or {}).items():
            if not isinstance(role, dict) or (within is not None and role.get("within") != within):
                continue
            for prefix in (MEMBER_ROLE, ADDED_ROLE):
                if name.startswith(prefix):
                    key = name[len(prefix) :]
                    native = retired_role_identity(top, key)
                    if key in replacements and not native:
                        native = role.get("memberId")
                    if native:
                        # Sibling discovery needs only the current parent. Never
                        # assign an unreadable predecessor's role to a reused key.
                        last_key = (props.get(REPLACED_MEMBER + key) or {}).get("lastKey")
                        projection = (
                            replacement_member(top, key, native)
                            if last_key
                            else member_parent(native)
                        )
                        if projection is not None:
                            if projection.get("id") != native:
                                raise IncompleteRun(run, key)
                            key = projection["key"]
                        elif last_key:
                            continue
                        else:
                            key = native
                        self.predecessors.add(key)
                    self.native_parents[key] = (run, role.get("within"))

    def index(
        self, project: str, rows: list[dict[str, Any]] | None = None
    ) -> dict[str, dict[str, Any]]:
        if project not in self.projects:
            if rows is None:
                rows = search("project = %s ORDER BY created ASC" % text(project))
            index = self.projects[project] = {}
            for row in rows:
                meta = (row.get("properties") or {}).get(PROPERTY) or {}
                index[row["key"]] = meta
                if meta.get("run"):
                    self.by_run.setdefault(meta["run"], {})[row["key"]] = meta
        return self.projects[project]

    def added(
        self, top: dict[str, Any], within: str | None = None, direct: frozenset[str] = frozenset()
    ) -> dict[str, dict[str, Any] | None]:
        run = top["key"]
        scope = (run, within, direct)
        if scope in self.additions:
            return self.additions[scope]
        project = top["fields"]["project"]["key"]
        self.index(project)
        poured = poured_members(top)
        props = top.get("properties") or {}
        poured.update(n[len(MEMBER_ROLE) :] for n in props if n.startswith(MEMBER_ROLE))
        meta = dict(self.by_run.get(run, {}))
        known: set[str] = set()
        recent = written_lately(self.checkout, run=run, known_members=known)
        published = {
            name[len(ADDED_ROLE) :]: role
            for name, role in props.items()
            if name.startswith(ADDED_ROLE) and isinstance(role, dict)
        }
        only = None
        if within is not None:
            only = set(direct)
            for known_roles in (meta, local_member_roles(run), published):
                only.update(
                    key for key, role in known_roles.items() if role.get("within") == within
                )
        retained, replaced = retained_member_roles(
            top, meta, known, only, require_complete=run == self.complete_run and within is None
        )
        poured.update(replaced)
        meta.update(retained)
        roles: dict[str, dict[str, Any] | None] = {}
        candidates = (meta.keys() | recent.keys()) - poured
        if only is not None:
            candidates.intersection_update(
                only | {key for key, role in retained.items() if role.get("within") == within}
            )
        for key in sorted(candidates):
            role = meta.get(key)
            if not (role and role.get("memberId")) and not key.upper().startswith(
                project.upper() + "-"
            ):
                continue
            if role is None or (key not in published and not role.get("memberId")):
                # Earlier journals also name native parents. Only a positive
                # run ID establishes a missing obligation when the issue is hidden.
                issue = listed_issue(key, project, visible_only=True)
                if issue is None:
                    if key in known or role is not None:
                        roles[key] = member_role(role) if role is not None else None
                    continue
                current_role = (issue.get("properties") or {}).get(PROPERTY) or {}
                # Search can match the key of this run on another run's step.
                # Only the exact issue can establish its original native owner.
                origin = reported_holder(current_role.get("runOrigin"))
                if origin and origin.issue_id != top.get("id"):
                    continue
                if not origin and (other := attesting_parent(issue)) and other["id"] != top["id"]:
                    continue
                if role is None:
                    if current_role.get("run") != run:
                        continue
                    role = current_role
            saved_role = member_role(role)
            if role.get("memberId"):
                saved_role["memberId"] = role["memberId"]
            roles[key] = saved_role
        self.additions[scope] = roles
        return roles

    def exact_role(self, key: str) -> dict[str, Any] | None:
        if key not in self.exact_roles:
            issue = listed_issue(key, None, visible_only=True)
            if issue is not None:
                self.exact_issues[key] = issue
            own = ((issue or {}).get("properties") or {}).get(PROPERTY) or {}
            self.exact_roles[key] = (
                dict(
                    member_role(own), run=own.get("run"), ownsRun=bool(record(issue).get("ownsRun"))
                )
                if issue is not None
                else None
            )
        return self.exact_roles[key]

    def disputed_role(
        self, top: dict[str, Any], member: str, role: dict[str, Any]
    ) -> tuple[bool, dict[str, Any]]:
        props = top.get("properties") or {}
        added = ADDED_ROLE + member in props
        saved = props.get(ADDED_ROLE + member, props.get(MEMBER_ROLE + member))
        if (native := role.get("memberId")) and (
            not isinstance(saved, dict) or saved.get("memberId") != native
        ):
            saved = next(
                (
                    candidate
                    for name, candidate in props.items()
                    if name.startswith(ADDED_ROLE)
                    and isinstance(candidate, dict)
                    and candidate.get("memberId") == native
                ),
                None,
            )
            added = saved is not None
        if not isinstance(saved, dict):
            return False, self.exact_role(member) or {}
        indexed = self.index(top["fields"]["project"]["key"]).get(member)
        damaged = (
            "scopeDigest" in saved
            and saved["scopeDigest"] != stored_member_role(saved)["scopeDigest"]
        )
        expected = dict(member_role(role), run=top["key"])
        different = (
            indexed is not None and dict(member_role(indexed), run=indexed.get("run")) != expected
        )
        plain = not any(role.get(k) for k in ("within", "whenChoice", "calls"))
        if not plain and not added and "scopeDigest" in saved and not damaged and not different:
            # Poured roles classify archived alternatives without reading their subtrees.
            return False, {}
        actual = self.exact_role(member)
        if actual is None:
            # A previously indexed inactive alternative may have been archived.
            # A plain role can now be a required call. Neither its stored
            # checksum nor a matching search row authenticates the exact issue.
            return damaged or different or plain, member_role(indexed or {})
        issue = self.exact_issues[member]
        return damaged or not verified_run(issue, top["key"], role, top), actual

    def confirm(self, issues: Mapping[str, dict[str, Any]]) -> None:
        fresh = RunMembership(self.checkout, self.complete_run)
        for member, role in self.exact_roles.items():
            if fresh.exact_role(member) != role:
                raise RunChanged(member)
        for (key, within, direct), roles in self.additions.items():
            top = issues.get(key) or listed_issue(key, None, visible_only=True)
            if top is None or fresh.added(top, within, direct) != roles:
                raise RunChanged(key)


def ready_owners(rows: list[dict[str, Any]], project: str) -> list[dict[str, Any]]:
    """Discover newly owned runs on otherwise independent search rows.

    Search can lag on both the owner and every member. Ask Jira for property
    names on the candidate issues themselves. keys() costs one expensive
    expression operation per issue, and Jira allows ten per evaluation.
    """
    keys = [
        row["key"]
        for row in rows
        if not row.get("whole")
        and (item := record(row))["status"] == "open"
        and not ready_evidence(item)
    ]
    resolved: dict[str, dict[str, Any] | None] = {}
    prefix = ADDED_ROLE.replace(".", "[.]")
    owns_run = f"i.properties.keys().some(k => k.matchAll('^{prefix}').length > 0)"
    legacy = f"i.properties.get('{PROPERTY}')?.runRoot == true"
    expression = f"candidates.map(i => [i.key, {legacy} || {owns_run}])"
    for start in range(0, len(keys), 8):
        batch = keys[start : start + 8]
        candidates = [{"type": "issue", "key": key} for key in batch]
        try:
            answer = call(
                "POST",
                "/rest/api/3/expression/evaluate",
                {
                    "context": {"custom": {"candidates": candidates}},
                    "expression": expression,
                },
            )
        except JiraError as error:
            if error.status not in (400, 403, 404, 405):
                raise
            # Sites that restrict expression evaluation can still serve
            # the ordinary exact issue reads under this user's permissions.
            ownership = dict.fromkeys(batch, True)
        else:
            rows_seen = answer.get("value") if isinstance(answer, dict) else None
            if not isinstance(rows_seen, list) or any(
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or not isinstance(pair[1], bool)
                or pair[0] not in batch
                for pair in rows_seen
            ):
                raise JiraError(200, "Jira did not return the requested ownership checks.")
            ownership = dict(rows_seen)
            if len(ownership) != len(rows_seen):
                raise JiraError(200, "Jira returned duplicate ownership checks.")
        for key in batch:
            if ownership.get(key) is False:
                continue
            # A missing answer also requires the exact issue read.
            fresh = listed_issue(key, project, visible_only=True)
            resolved[key] = dict(fresh, whole=True) if fresh is not None else None
    return [
        row for candidate in rows if (row := resolved.get(candidate["key"], candidate)) is not None
    ]


def choice_issues(
    checkout: str | None,
    project: str,
    run: str | None,
    missing: dict[str, list[dict[str, Any]]],
    inactive_edges: dict[str, set[str]],
    *,
    inventory: RunMembership,
    owner_id: str | None = None,
    observations: ObservedParents | None = None,
    for_ready: bool = False,
    require_members: bool = False,
    additional: frozenset[str] = frozenset(),
) -> dict[str, dict[str, Any]]:
    """Read choice runs by their recorded membership, across search-index lag."""
    if run:
        top = listed_issue(
            owner_id or run,
            None if owner_id else project,
            visible_only=False,
            observations=observations,
        )
        if owner_id and (top is None or top["key"] != run):
            raise IncompleteRun(run, run)
        if owner_id and top is not None:
            inventory.native_child_ids[top["key"]] = owner_id
        raw = {top["key"]: top} if top is not None else {}
    else:
        found = search("project = %s ORDER BY created ASC" % text(project))
        inventory.index(project, found)
        rows = as_they_stand(checkout, project, found, visible_only=True)
        if for_ready:
            rows = ready_owners(rows, project)
        raw = full_project_rows(checkout, project, rows, exact_open=for_ready)
        # Project reads also contain ordinary runs. Normalize their members
        # before computing readiness or producing public item ETags.
        owners: dict[str, dict[str, Any] | None] = {}
        for project_member in list(raw.values()):
            own = (project_member.get("properties") or {}).get(PROPERTY) or {}
            stored = own.get("run")
            if not stored:
                continue
            origin = reported_holder(own.get("runOrigin"))
            cached = raw.get(stored)
            candidate = (
                cached if origin and cached and cached.get("id") == origin.issue_id else None
            )
            try:
                owner = verified_run(project_member, owner=candidate, owners=owners)
            except JiraError as error:
                if error.status != 403:
                    raise
                owner = None
            if owner:
                inventory.verified_runs[project_member["key"]] = owner["key"]
                if for_ready and owner["fields"]["project"]["key"] != project:
                    raw[owner["key"]] = owner
            elif for_ready:
                missing.setdefault(project_member["key"], []).append(
                    {"id": stored, "unverifiedOwner": True}
                )
    for issue in list(raw.values()):
        own = (issue.get("properties") or {}).get(PROPERTY) or {}
        if run and issue["key"] != run:
            continue
        if not own.get("choicesInRun") or "root" not in (
            (issue.get("fields") or {}).get("labels") or []
        ):
            continue
        for key in own.get("choiceItems") or []:
            role = (issue.get("properties") or {}).get(MEMBER_ROLE + key)
            member = listed_issue(key, project, visible_only=True, observations=observations)
            if member is None or not verified_run(member, issue["key"], role, issue):
                if require_members and run == issue["key"]:
                    raise IncompleteRun(issue["key"], key)
                raw.pop(key, None)
                if run and not (role and (role.get("whenChoice") or role.get("within"))):
                    raise IncompleteRun(issue["key"], key)
                if (
                    role is not None
                    or not own.get("indexedChoiceRoles")
                    or record(issue)["status"] != "closed"
                ):
                    absent = dict(role or {}, id=key, run=issue["key"], indexedMember=True)
                    missing.setdefault(absent.get("within") or issue["key"], []).append(absent)
                continue
            inventory.verified_runs[member["key"]] = issue["key"]
            raw[member["key"]] = member
            remember_member_role(issue, key, (member.get("properties") or {}).get(PROPERTY) or {})
        for key, role in inventory.added(issue).items():
            native = (role or {}).get("memberId")
            member = raw.get(key)
            if member is None or (native and member["id"] != native):
                member = listed_issue(
                    native or key,
                    None if native else project,
                    visible_only=True,
                    observations=observations,
                )
            if member is None or not verified_run(member, issue["key"], role, issue):
                if require_members and run == issue["key"]:
                    raise IncompleteRun(issue["key"], key)
                raw.pop(key, None)
                absent = dict(role or {}, id=key, run=issue["key"], indexedMember=True)
                missing.setdefault(absent.get("within") or issue["key"], []).append(absent)
            else:
                current = member["key"]
                if current in raw and raw[current]["id"] != member["id"]:
                    raise RunChanged(issue["key"])
                inventory.verified_runs[current] = issue["key"]
                raw[current] = member
                if native:
                    inventory.native_child_ids[current] = native
                remember_member_role(
                    issue, current, member["properties"][PROPERTY], added=True, native=member["id"]
                )
        if own.get("guard"):
            guard = listed_issue(
                own["guard"], project, visible_only=True, observations=observations
            )
            if (
                guard is not None
                and record(guard)["kind"] == "guard"
                and verified_run(guard, issue["key"], None, issue)
            ):
                inventory.verified_runs[guard["key"]] = issue["key"]
                raw[guard["key"]] = guard
            elif require_members and run == issue["key"]:
                raise IncompleteRun(issue["key"], own["guard"])
    # Read the ordinary prerequisite closure too: choices on read and write
    # must see the same external dependencies, without unrelated run members.
    members = (set(raw) - additional) if run else set()
    exact = set(members)
    todo = [
        (n, True)
        for issue in raw.values()
        for item in [record(issue)]
        for n in (item.get("needs") or [])
        + (item.get("choiceNeeds") or [])
        + ([item["guard"]] if item.get("guard") else [])
    ]
    todo.extend((key, True) for key in additional)
    if run and run in raw:
        top_record = record(raw[run])
        # A close can scope this lookup to a single nested step. Its enclosing
        # call must be read before an absent caller can be treated as hidden.
        todo.extend((key, False) for key in choice_ancestors(top_record))
        if not top_record.get("choice") and (
            top_record["kind"] == "root"
            or top_record.get("ownsRun")
            or (top_record.get("step") and not top_record.get("calls"))
        ):
            # A direct close of a single step needs the same sibling parent
            # discovery as a consumer that explicitly requires that step.
            members.discard(run)
            todo.append((run, True))
    visited: set[tuple[str, bool]] = set()
    tops: dict[str, dict[str, Any]] = {}
    # Resolve ordinary prerequisites first. Only then can a conditional
    # membership edge be classified without reading its restricted subtree.
    deferred: dict[str, tuple[str, dict[str, Any]]] = {}
    membership: dict[str, tuple[str, dict[str, Any]]] = {}
    # Work owned by an inactive branch has no bearing on this delivery.
    # Classify conditional owners once their prerequisites have been read.
    for key, issue in raw.items():
        item = record(issue)
        if item.get("ownsRun") and (run or (for_ready and item["status"] == "open")):
            if ancestors := choice_ancestors(item):
                deferred[key] = (ancestors[0], dict(member_role(item), id=key, run=item.get("run")))
            else:
                todo.append((key, True))
    while todo or deferred:
        if not todo:
            known = choice_evidence_records(raw, inactive_edges, inventory.verified_runs)
            classified = []
            for member_key, (owner_key, role) in deferred.items():
                if choice_inactive(role, known, check_evidence=False):
                    if role.get("within") == owner_key and member_key in (
                        known[owner_key].get("needs") or []
                    ):
                        inactive_edges.setdefault(owner_key, set()).add(member_key)
                elif choice_blocker(role, known) is None:
                    membership[member_key] = (owner_key, role)
                    todo.append((member_key, True))
                else:
                    # Its owner's proof may itself require another deferred call.
                    # A still-unresolved owner cannot authorize this subtree.
                    continue
                classified.append(member_key)
            for member_key in classified:
                del deferred[member_key]
            if not todo:
                if classified:
                    continue
                break
        key, required = todo.pop()
        expected = membership.get(key)
        if expected is not None and key in exact and key in raw:
            owner_key, role = expected
            if not verified_run(
                raw[key], role["run"], role, tops.get(role["run"]) or raw.get(role["run"])
            ):
                missing.setdefault(owner_key, []).append(role)
                continue
            inventory.verified_runs[key] = role["run"]
        if (key in members and not record(raw[key]).get("ownsRun")) or (key, required) in visited:
            continue
        visited.add((key, required))
        if key not in exact:
            dependency_issue = listed_issue(key, None, visible_only=True)
            if dependency_issue is None or (
                expected is not None
                and not verified_run(
                    dependency_issue,
                    expected[1]["run"],
                    expected[1],
                    tops.get(expected[1]["run"]) or raw.get(expected[1]["run"]),
                )
            ):
                raw.pop(key, None)
                if key in membership:
                    owner_key, role = membership[key]
                    missing.setdefault(owner_key, []).append(role)
                continue
            raw[key] = dependency_issue
            exact.add(key)
            if expected is not None:
                inventory.verified_runs[key] = expected[1]["run"]
            needed = record(dependency_issue)
            # A call's native needs include synthetic edges to its own steps.
            # Classify these after loading the immutable roles on its wrapper.
            todo.extend((n, True) for n in needed.get("choiceNeeds") or [])
            if not needed.get("calls"):
                todo.extend((n, True) for n in needed.get("needs") or [])
            if needed.get("guard"):
                todo.append((needed["guard"], True))
            todo.extend((n, False) for n in choice_ancestors(needed))
        issue = raw[key]
        needed = record(issue)
        if key in inventory.verified_runs:
            needed["run"] = inventory.verified_runs[key]
        if (
            required
            and needed.get("step")
            and not needed.get("calls")
            and (owner := needed.get("run"))
        ):
            # The step may be unconditional. Its immutable peers still locate
            # sign-offs whose old parent is indexed in search or a move receipt.
            if owner not in tops:
                wrapper = raw.get(owner) or listed_issue(owner, None, visible_only=True)
                if wrapper is None or not verified_run(issue, owner, None, wrapper):
                    try:
                        wrapper = verified_run(issue)
                    except JiraError as error:
                        if error.status != 403:
                            raise
                        wrapper = None
                if wrapper is not None:
                    owner = wrapper["key"]
                    needed["run"] = inventory.verified_runs[key] = owner
                    tops[owner] = wrapper
            if owner in tops:
                inventory.discover_parents(tops[owner])
            else:
                missing.setdefault(key, []).append({"id": owner, "run": owner})
        if not (needed.get("calls") or needed["kind"] == "root" or needed.get("ownsRun")):
            continue
        wanted = extra_choice_sources(needed)
        if not (required or wanted or needed.get("choice")):
            continue
        for top_key, within in obligation_scopes(needed):
            if top_key not in tops:
                top_issue = raw.get(top_key) or listed_issue(top_key, None, visible_only=True)
                if top_issue is None:
                    # The call is visible but its wrapper cannot establish membership.
                    # Keep this hold on the call and the work depending on it.
                    missing.setdefault(key, []).append({"id": top_key, "run": top_key})
                    continue
                tops[top_key] = top_issue
            top = tops[top_key]
            props = top.get("properties") or {}
            if not required and needed.get("choice"):
                # A direct step's owner supplies the alternative parent keys
                # where a sign-off may still be indexed after a native move.
                inventory.discover_parents(top, within)
                if not wanted:
                    continue
            top_own = poured_root_metadata(top)
            if required and within is None and unfinished_flat_inventory(top):
                missing.setdefault(key, []).append({"id": key, "run": top_key})
            roles = {
                name[len(MEMBER_ROLE) :]: value
                for name, value in props.items()
                if name.startswith(MEMBER_ROLE) and isinstance(value, dict)
            }
            direct = set(needed.get("needs") or []) if within is not None and required else set()
            # Flat pours had no calls at creation. Only guarded legacy wrappers
            # can lack an inventory of their original calling steps.
            indexed = (
                not top_own.get("guard")
                or top_own.get("indexedChoiceRoles")
                or (roles and not top_own.get("choicesInRun"))
            )
            # Earlier role indexes named calls and verification sources, but could
            # omit conditional siblings. Their immutable search metadata classifies
            # native links without reading the restricted issues themselves.
            recorded = set(top_own.get("choiceItems") or [])
            unresolved = (
                recorded if not indexed or (required and within is None) else direct & recorded
            ) - roles.keys()
            native_project = top["fields"]["project"]["key"]
            for added_key, role in inventory.added(top, within, frozenset(direct)).items():
                if role is not None:
                    roles[added_key] = role
                elif required and key == top_key:
                    missing.setdefault(key, []).append({"id": added_key, "run": top_key})
            if not indexed or unresolved:
                index = inventory.index(native_project)
                if not indexed and "choiceItems" not in top_own:
                    members_in_run = {n: r for n, r in index.items() if r.get("run") == top_key}
                    # A surviving step remembers its calling issue even when the
                    # issue itself has vanished from search or moved to another parent.
                    roles.update({n: r for n, r in members_in_run.items() if r.get("calls")})
                    # This writer never sealed the full list of calls on an ordinary
                    # wrapper. Surviving search rows cannot prove exhaustive membership.
                    # A direct call has its own native child links and needs no sibling.
                    if required and key == top_key:
                        missing.setdefault(key, []).append({"id": top_key, "run": top_key})
                for member in sorted(unresolved):
                    role = inventory.exact_role(member) or {}
                    if not role.get("step") or role.get("run") != top_key:
                        direct.discard(member)
                        missing.setdefault(key, []).append({"id": member, "run": top_key})
                    else:
                        roles[member] = role
                        remember_member_role(top, member, role)
            # Search may still place a moved sign-off on an excluded branch.
            # Its member key is enough for parent discovery, even when the
            # consumer never needs to read that excluded issue.
            if required:
                inventory.native_parents.update(
                    (member, (top_key, role.get("within")))
                    for member, role in roles.items()
                    if within is None or role.get("within") == within
                )
            for member, role in roles.items():
                if within is not None and member not in direct and role.get("within") != within:
                    # A direct call depends on its own members. Check a conflicting
                    # index entry if it puts this member inside the requested call.
                    indexed_role = inventory.index(native_project).get(member) or {}
                    if indexed_role.get("within") != within:
                        continue
                disputed, actual = inventory.disputed_role(top, member, role)
                if disputed:
                    if required and (
                        key == top_key or within in (role.get("within"), actual.get("within"))
                    ):
                        # A disputed scope cannot prove that this member is inactive.
                        missing.setdefault(key, []).append({"id": member, "run": top_key})
                    continue
                if role.get("within") != within:
                    continue
                source = role.get("step") in wanted
                # Classify a conditional step after its owner's inputs arrive.
                # An active step may itself own a run created after the pour.
                if not (source or required or member in direct):
                    continue
                direct.discard(member)
                context = dict(role, id=member, run=top_key)
                if role.get("whenChoice") and not source:
                    deferred[member] = (key, context)
                else:
                    membership[member] = (key, context)
                    todo.append((member, True))
            todo.extend((n, True) for n in direct)
    # A scoped consumer can be the first client to see an older addition.
    # Retain only roles verified by exact reads of the work actually reached.
    for (top_key, _, _), additions in inventory.additions.items():
        if top_key not in tops:
            continue
        top = tops[top_key]
        for key in additions.keys() & exact:
            if key in raw and verified_run(raw[key], top_key, additions[key], top):
                remember_member_role(
                    top,
                    key,
                    (raw[key].get("properties") or {}).get(PROPERTY) or {},
                    added=True,
                    native=raw[key]["id"],
                )
    return raw


def pending_propagations(issue: dict[str, Any]) -> list[dict[str, Any]]:
    props = issue.get("properties") or {}
    return [
        entry
        for name, entry in props.items()
        if name.startswith(CHOICE_WRITE)
        and isinstance(entry, dict)
        and entry.get("legacyWithdrawal")
        and not props.get(REPAIR_PROPAGATED + entry["key"])
    ]


def choice_evidence_records(
    issues: dict[str, dict[str, Any]],
    inactive_edges: dict[str, set[str]],
    verified_runs: Mapping[str, str],
) -> dict[str, Record]:
    records = {key: record(issue) for key, issue in issues.items()}
    for key, owner in verified_runs.items():
        if key in records:
            records[key]["run"] = owner
    for caller, skipped in inactive_edges.items():
        absent = sorted(skipped - records.keys())
        if absent:
            records[caller]["inactiveCallNeeds"] = absent
    return records


OBSERVATION = "dotdiw.choice-observation."


def observed_bases(props: Mapping[str, Any]) -> list[tuple[int, str, str]]:
    events = []
    for name in props:
        if name.startswith(OBSERVATION):
            parts = name[len(OBSERVATION) :].split(".")
            if (
                len(parts) == 3
                and parts[0].isdigit()
                and re.fullmatch("[0-9a-f]{64}", parts[1])
                and re.fullmatch("(?:(?:v2|base)-)?[0-9a-f]{64}", parts[2])
            ):
                events.append((int(parts[0]), parts[1], parts[2]))
    return events


def observed_revision(events: list[tuple[int, str, str]]) -> str | None:
    if not events:
        return None
    # A shorter branch can arrive after another client has already decided
    # on the longer one. Every event in a fork belongs to the signed history.
    if len({depth for depth, _, _ in events}) != len(events):
        return hashlib.sha256(json.dumps(sorted(events)).encode()).hexdigest()
    # A one-time upgrade baseline inherits the revision on which the last
    # historical selection was verified. Later observations sign a new revision.
    latest = max((e for e in events if not e[2].startswith("base-")), default=None)
    if latest is None or latest[0] == 1:
        return None
    depth, raw, token = latest
    if not token.startswith("v2-") and not any(e[0] < depth and e[1] == raw for e in events):
        return None  # Preserve the token already issued for this older event.
    return hashlib.sha256(json.dumps([latest]).encode()).hexdigest()


def observation_view(owner: Record, graph: Mapping[str, Record]) -> RunChoice | None:
    # Track changes in the work itself. The public basis separately signs the
    # reopening epoch, including a withdrawal made while serving this read.
    plain = dict(owner)
    plain.pop("choiceEvidenceRevision", None)
    plain["choiceRecords"] = []
    return choice_in_records(plain, graph)


def remember_observation(
    issue: dict[str, Any], basis: str | None = None, *, preserve_vote: bool = False
) -> None:
    """Append observed changes to a choice's evidence. Concurrent readers of
    the same change produce the same event. Different branches remain visible."""
    props = issue["properties"]
    site = (config() or ("",))[0]
    owner = hashlib.sha256(json.dumps([site, issue["key"]]).encode()).hexdigest()
    directory = os.path.expanduser("~/.dotdiw/trackers/jira-choice-observations/" + owner)
    try:
        local = os.listdir(directory) if os.path.isdir(directory) else []
        names = {name for name in local if name.startswith(OBSERVATION)}
        events = observed_bases(dict.fromkeys(props.keys() | names))
        if basis is not None:
            raw = basis.removeprefix("v2:")
            depth = max((e[0] for e in events), default=0)
            heads = sorted(e for e in events if e[0] == depth)
            if len(heads) != 1 or heads[0][1] != raw:
                token = hashlib.sha256(json.dumps([heads, raw]).encode()).hexdigest()
                # Older writers stopped observing after the first vote. A vote
                # that still signs today's work can start the new history at
                # its existing revision. This applies only at the transition.
                baseline = preserve_vote and all("-" not in e[2] for e in events)
                kind = "base" if baseline else "v2"
                names.add("%s%d.%s.%s-%s" % (OBSERVATION, depth + 1, raw, kind, token))
        for name in sorted(names):
            path = os.path.join(directory, name)
            if name not in props or name in local:
                try:
                    call("PUT", of(issue["key"], "properties", name), {"observed": True})
                except JiraError as error:
                    os.makedirs(directory, exist_ok=True)
                    with open(path, "ab") as marker:
                        os.fsync(marker.fileno())
                    if error.status not in (400, 403, 404):
                        raise
                    props[name] = {"observed": True}
                    continue
                props[name] = {"observed": True}
            if name in local:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
    except OSError as error:
        raise JiraError(
            0, "Could not retain the observed evidence on %s: %s" % (issue["key"], error)
        ) from error


def work_edited_since_upgrade(issue: dict[str, Any]) -> bool:
    props = issue.get("properties") or {}
    revision = props.get("dotdiw.revision")
    return bool(
        (isinstance(revision, dict) and revision.get("workBasis"))
        or any(props[name].get("workBasis") for name in complete_writes(props))
    )


def remember_retired_votes(issue: dict[str, Any], newly_stale: set[str] | None = None) -> bool:
    """Replay a withdrawal for its exact native vote, including after read-only access."""
    props = issue.get("properties") or {}
    site = (config() or ("",))[0].rstrip("/")
    owner = hashlib.sha256(json.dumps([site, issue["key"]]).encode()).hexdigest()
    directory = os.path.join(os.path.expanduser("~/.dotdiw/trackers"), "jira-retired-votes", owner)
    if not newly_stale and not os.path.isdir(directory):
        return True
    published = True
    for name, vote in list(props.items()):
        if not name.startswith(CHOICE_WRITE) or not isinstance(vote, dict):
            continue
        key, signed = vote.get("key"), vote.get("basis")
        if not isinstance(key, str) or not isinstance(signed, str) or name != CHOICE_WRITE + key:
            continue
        receipt = {"basis": signed}
        prop = RETIRED_VOTE + key
        path = os.path.join(
            directory, hashlib.sha256(json.dumps([key, signed]).encode()).hexdigest()
        )
        if not (newly_stale and key in newly_stale) and not os.path.isfile(path):
            continue
        try:
            if props.get(prop) != receipt:
                try:
                    call("PUT", of(issue["key"], "properties", prop), receipt)
                except JiraError as error:
                    os.makedirs(directory, exist_ok=True)
                    with open(path, "ab") as marker:
                        os.fsync(marker.fileno())
                    if error.status not in (400, 403, 404):
                        raise
                    props[prop] = receipt
                    published = False
                    continue
                props[prop] = receipt
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        except OSError as error:
            raise JiraError(
                0, "Could not retain the observed retirement on %s: %s" % (issue["key"], error)
            ) from error
    return published


def confirm_run_members(
    run: str, issues: Iterable[dict[str, Any]], native_child_ids: Mapping[str, str]
) -> None:
    """Recheck the collected versions before using them together to evaluate the run."""
    for issue in issues:
        key = issue["key"]
        current = listed_issue(native_child_ids.get(key, key), None, visible_only=True)
        if current is None or any(
            current.get(field) != issue.get(field)
            for field in ("id", "key", "fields", "properties")
        ):
            raise RunChanged(run)


class ChildMoveReceipt(NamedTuple):
    key: str
    native_id: str | None
    run: str | None
    run_id: str | None
    role: dict[str, Any] | None
    ticket: str
    acknowledged: bool
    submitted: bool

    @property
    def address(self) -> str:
        return self.native_id or self.key

    def awaits_observation(self, observations: ObservedParents) -> bool:
        """A cached parent can supersede this move only after the child attests its ticket."""
        ident = self.native_id or observations.issue_ids.get(self.key, "")
        return (self.submitted or self.acknowledged) and (
            ident in observations.conflicts or observations.move_tickets.get(ident) != self.ticket
        )

    def choice_owner(self, observations: ObservedParents) -> KeyHolder | None:
        """Identify the original run before its choice may excuse this native child."""
        if self.run_id:
            owner = reported_holder(member_parent(self.run_id))
            return owner if owner and owner.issue_id == self.run_id else None
        if self.native_id and not self.run:
            return None
        # An older receipt can recover the owner from the issue that holds its
        # unique move ticket. A replacement under the same key cannot attest it.
        address = self.native_id
        if address is None:
            row = bulk_parents([self.key], observations).get(self.key)
            if identity := reported_holder(row):
                address = identity.issue_id
        child = listed_issue(address or self.key, None, visible_only=True)
        if not child or not (child.get("properties") or {}).get(PARENT_APPLIED + self.ticket):
            return None
        return reported_holder(verified_run(child))


# A cycle through native parentage cannot prove either branch inactive.
CHECKING_CHILD_OWNERS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "checking_child_owners", default=frozenset()
)


class NativeChildChoices:
    """Classify native sign-offs against the original run, even after Jira key reuse."""

    def __init__(self, checkout: str | None):
        self.checkout = checkout
        self.owners: dict[str, tuple[str | None, dict[str, Record], dict[str, Record]]] = {}
        self.verified: dict[str, dict[str, Any] | None] = {}

    def owner(self, key: str) -> tuple[str | None, dict[str, Record], dict[str, Record]]:
        if key in CHECKING_CHILD_OWNERS.get():
            return None, {}, {}
        if key not in self.owners:
            missing: dict[str, Record] = {}
            evidence: dict[str, dict[str, Any]] = {}
            token = CHECKING_CHILD_OWNERS.set(CHECKING_CHILD_OWNERS.get() | {key})
            try:
                rows = execution_items(
                    self.checkout,
                    key.rsplit("-", 1)[0],
                    key,
                    migrate=False,
                    unavailable=missing,
                    evidence=evidence,
                )
                self.owners[key] = evidence.get(key, {}).get("id"), rows, missing
            except IncompleteRun:
                self.owners[key] = None, {}, {}
            finally:
                CHECKING_CHILD_OWNERS.reset(token)
        return self.owners[key]

    def excluded_member(self, issue: dict[str, Any], child: Record) -> bool:
        owner = reported_holder(verified_run(issue, owners=self.verified))
        if not owner:
            return False
        native_id, records, _ = self.owner(owner.key)
        return native_id == owner.issue_id and choice_inactive(dict(child, run=owner.key), records)

    def excluded_receipt(
        self,
        move: ChildMoveReceipt | None,
        child: str,
        run: str | None,
        observations: ObservedParents,
    ) -> bool:
        owner_id = None
        if move:
            identity = move.choice_owner(observations)
            if not identity:
                return False
            child, run = move.key, identity.key
            owner_id = identity.issue_id
        if not run:
            return False
        native_id, records, missing = self.owner(run)
        role = missing.get(child) or records.get(child)
        if not role or role.get("run") != run:
            return False
        if move and (
            native_id != owner_id or (move.role is not None and member_role(role) != move.role)
        ):
            return False
        return choice_inactive(role, records)


def parent_receipts(issue: Mapping[str, Any]) -> Iterator[ChildMoveReceipt]:
    """Native moves proposed or acknowledged at this destination, excluding retired tickets."""
    props = issue.get("properties") or {}
    for name, receipt in props.items():
        if not name.startswith(PARENT_CANDIDATE) or not isinstance(receipt, dict):
            continue
        child = receipt.get("child")
        ticket = name.rsplit(".", 1)[-1]
        if isinstance(child, str) and not props.get(PARENT_CANCELLED + ticket):
            yield ChildMoveReceipt(
                child,
                receipt.get("childId"),
                receipt.get("run"),
                receipt.get("runId"),
                receipt.get("role"),
                ticket,
                not receipt.get("pending"),
                bool(receipt.get("submitted")),
            )


def moved_child_receipt(issue: Mapping[str, Any]) -> dict[str, Any]:
    receipt = {"child": issue["key"], "childId": issue["id"]}
    metadata = (issue.get("properties") or {}).get(PROPERTY) or {}
    if run := metadata.get("run"):
        receipt.update(run=run, role=member_role(metadata))
        origin = reported_holder(metadata.get("runOrigin")) or reported_holder(verified_run(issue))
        if origin:
            receipt["runId"] = origin.issue_id
    return receipt


def destination_child_hints(parent: str) -> set[str]:
    """Read just the move-ticket keys of a discovery-only alternative."""
    try:
        response = call("GET", of(parent, "properties"))
    except JiraError as error:
        if error.status in (403, 404):
            return set()
        raise
    entries = response.get("keys") if isinstance(response, dict) else None
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) or not isinstance(entry.get("key"), str) for entry in entries
    ):
        raise JiraError(200, "Jira did not return the property keys of %s." % parent)
    names = {entry["key"] for entry in entries}
    children = set()
    for name in names:
        if name.startswith(PARENT_CANDIDATE):
            child, _, ticket = name[len(PARENT_CANDIDATE) :].partition(".")
            if child and PARENT_CANCELLED + ticket not in names:
                children.add(child)
    return children


def member_parent(key: str) -> dict[str, Any] | None:
    """Resolve a recorded key using Jira's current issue and its parent field."""
    try:
        issue: dict[str, Any] = call("GET", of(key), query={"fields": "parent"})
    except JiraError as error:
        if error.status in (403, 404):
            return None
        raise
    return issue


def parent_projection(key: str) -> dict[str, Any] | None:
    try:
        return member_parent(key)
    except JiraError:
        return None


def projected_parent(issue: Any) -> tuple[str, str | None]:
    if (
        not isinstance(issue, dict)
        or not isinstance(issue.get("key"), str)
        or not isinstance(issue.get("fields"), dict)
    ):
        raise JiraError(200, "Jira did not return the requested issue parent.")
    parent = issue["fields"].get("parent")
    if parent is not None and (
        not isinstance(parent, dict) or not isinstance(parent.get("key"), str)
    ):
        raise JiraError(200, "Jira returned an invalid parent field.")
    return issue["key"], parent["key"] if parent is not None else None


def bulk_parents(batch: list[str], observations: ObservedParents) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    try:
        response = call(
            "POST",
            "/rest/api/3/issue/bulkfetch",
            {"issueIdsOrKeys": batch, "fields": ["parent"]},
        )
    except JiraError as error:
        if error.status not in (400, 403, 404, 405):
            raise
    else:
        if not isinstance(response, dict) or not isinstance(response.get("issues"), list):
            raise JiraError(200, "Jira did not return the requested parent fields.")
        for row in response["issues"]:
            key, _ = projected_parent(row)
            observations.observe_identity(None, row, None)
            if key in found and found[key] != row:
                raise JiraError(200, "Jira returned conflicting parents for the same issue.")
            found[key] = row
    return found


def current_parents(
    members: Iterable[str],
    observations: ObservedParents,
    unread: set[str] | None = None,
    structural: Mapping[str, tuple[str | None, str | None]] | None = None,
) -> Iterator[tuple[str, str, str]]:
    """Yield confirmed parents. Record unreadable keys separately from visible unparented issues."""
    keys = sorted(members)
    for start in range(0, len(keys), 100):
        batch = keys[start : start + 100]
        found = bulk_parents(batch, observations)
        checked: dict[str, tuple[str, dict[str, Any]]] = {}
        # A discovered issue may be outside the requested parent or branch.
        # Confirm key-only relationships in bulk before opening any matching child.
        anchors = {}
        for key in batch:
            parent = (found.get(key, {}).get("fields") or {}).get("parent") or {}
            if (
                parent.get("key")
                and not parent.get("id")
                and (
                    structural is None
                    or key in observations.parents
                    or parent["key"] not in structural[key]
                )
            ):
                ident = observations.lookup_parent_id(parent["key"])
                if ident is not None:
                    anchors[key] = ident
        if anchors:
            confirmed = bulk_parents(list(anchors), observations)
            checked = {k: (ident, confirmed[k]) for k, ident in anchors.items() if k in confirmed}
        # Bulk results have no input positions. Resolve a missing key on its
        # own, including when Jira returned the renamed issue under a new key.
        lookups = [(key, key) for key in batch]
        for original, key in lookups:
            canonical = observations.current_by_id.get(key, observations.current_key(key))
            requested = key
            if key != canonical:
                found.pop(key, None)
            issue = found[key] if key in found else member_parent(key)
            if issue is None and canonical != key and not key.isdecimal():
                requested = canonical
                issue = member_parent(canonical)
            if (ident := observations.disputed_id(canonical)) and ident not in (key, requested):
                if issue is not None and issue.get("id") != ident:
                    # The key and the disputed sign-off now name two issues.
                    # Reconcile both in this listing, including both parents.
                    lookups.append((original, ident))
                elif issue is None:
                    requested = ident
                    issue = member_parent(ident)
            if issue is None:
                if unread is not None:
                    unread.add(original)
                if canonical in observations.parents:
                    parent = observations.parent_key(canonical)
                else:
                    continue
            else:
                current, parent = projected_parent(issue)
                if requested.isdecimal() and issue.get("id") != requested:
                    raise RunChanged(key)
                observations.retain(
                    requested,
                    issue,
                    first=structural is None or parent not in structural[original],
                    checked_parent=checked.get(key) if issue is found.get(key) else None,
                )
                canonical = observations.current_key(current)
                if canonical in observations.parents:
                    parent = observations.parent_key(canonical)
            if parent is not None:
                yield original, canonical, parent


def native_completion_children(
    checkout: str | None,
    parents: set[str],
    issues: dict[str, dict[str, Any]],
    *,
    descendants: bool = True,
    siblings: set[str] | None = None,
    inventory: RunMembership | None = None,
    unknown_scopes: dict[str, str] | None = None,
    unverified_parents: set[str] | None = None,
    excluded_children: set[tuple[str, str]] | None = None,
) -> dict[str, list[str]]:
    """Collect extra native children by exact parent. Search and recent writes discover keys."""
    if not parents:
        return {}
    choices = NativeChildChoices(checkout)
    recent: dict[str, str | None] = {}
    observations = ObservedParents(checkout)
    written_lately(checkout, native_parents=recent, observations=observations)
    # A dependency may be the first place this checkout encounters a parent's
    # new spelling. Confirm that spelling by identity before matching its children.
    parent_refs = observations.referenced_parents()
    with observations.batch():
        for key in parents:
            ident = (issues.get(key) or {}).get("id")
            if (
                ident
                and (ident in parent_refs or key in parent_refs)
                and observations.current_by_id.get(ident) != key
            ):
                exact = member_parent(key)
                if not exact or exact.get("id") != ident:
                    raise RunChanged(key)
                observations.retain(key, exact, first=True)
    known: dict[str, set[str]] = {}
    for key, parent in (
        recent | {k: observations.parent_key(k) for k in observations.parents}
    ).items():
        if parent and not (inventory and parent in inventory.native_parents.get(key, ())):
            known.setdefault(parent, set()).add(key)
    for key, row in issues.items():
        parent = ((row.get("fields") or {}).get("parent") or {}).get("key")
        own = (row.get("properties") or {}).get(PROPERTY) or {}
        if parent and parent not in (own.get("run"), own.get("within")):
            known.setdefault(parent, set()).add(key)
    edges: dict[str, set[str]] = {}
    visited: set[str] = set()
    frontier = set(parents)
    exact_children: dict[str, dict[str, Any] | None] = {}
    lookups: dict[str, tuple[str, str | None, dict[str, Any] | None]] = {}
    siblings = siblings or set()
    with observations.batch(share_parent_reads=True):
        while frontier:
            discover = frontier | siblings if not visited else frontier
            candidates: dict[str, set[str]] = {}
            original_parents = dict(inventory.native_parents) if inventory and not visited else {}
            ordered = sorted(discover)
            for start in range(0, len(ordered), 40):
                group = ordered[start : start + 40]
                jql = " OR ".join("parent = " + text(parent) for parent in group)
                for row in search(jql + " ORDER BY created ASC"):
                    parent = ((row.get("fields") or {}).get("parent") or {}).get("key")
                    own = (row.get("properties") or {}).get(PROPERTY) or {}
                    if parent in discover:
                        if parent in (own.get("run"), own.get("within")):
                            original_parents.setdefault(
                                row["key"], (own.get("run"), own.get("within"))
                            )
                        else:
                            candidates.setdefault(row["key"], set()).add(parent)
            unread: set[str] = set()
            for original, key, parent in current_parents(
                original_parents, observations, unread, original_parents
            ):
                if parent not in original_parents[original]:
                    known.setdefault(parent, set()).add(key)
            if unknown_scopes is not None:
                for original in unread:
                    if scope := original_parents[original][0]:
                        unknown_scopes[original] = scope
            for names, parent in observations.unresolved():
                if parent in discover:
                    for k in names:
                        candidates.setdefault(k, set())
            moves: dict[str, list[tuple[str, ChildMoveReceipt]]] = {}
            for parent in discover:
                for key in known.get(parent, ()):
                    candidates.setdefault(key, set()).add(parent)
                destination = issues.get(parent) or exact_children.get(parent) or {}
                if not destination and parent in siblings:
                    for child in destination_child_hints(parent):
                        candidates.setdefault(child, set())
                for move in parent_receipts(destination):
                    hints = candidates.setdefault(move.address, set())
                    if move.acknowledged or move.submitted:
                        hints.add(parent)
                    moves.setdefault(move.address, []).append((parent, move))
            visited.update(frontier)
            # A child seen in an earlier search may actually belong to a parent
            # reached only now. Conversely it can move back to a previously read parent.
            following = {
                key
                for parent in frontier
                for key in edges.get(parent, ())
                if exact_children.get(key)
            }
            pending_children = list(candidates.items())
            for requested, possible in pending_children:
                disputed = observations.disputed_id(requested)
                if requested not in lookups:
                    lookups[requested] = native_child(
                        requested, observations, visible_only=requested.isdecimal()
                    )
                key, observed_parent, issue = lookups[requested]
                if inventory is not None and requested.isdecimal() and issue is not None:
                    inventory.native_child_ids[key] = requested
                if disputed and disputed != requested and issue and issue.get("id") != disputed:
                    pending_children.append((disputed, possible.copy()))
                exact_children[key] = issue
                if issue is None:
                    if key in observations.parents:
                        possible = {observed_parent} if observed_parent is not None else set()
                    possible.update(
                        parent
                        for parent, move in moves.get(requested, ())
                        if move.awaits_observation(observations)
                    )
                    # The formula already accounts for a member under its run or
                    # calling step, including whether that branch was selected.
                    # Only a separate native relationship adds a sign-off here.
                    if inventory is not None and requested in inventory.native_parents:
                        run, within = inventory.native_parents[requested]
                        possible = {parent for parent in possible if parent not in (run, within)}
                    for parent in possible:
                        edges.setdefault(parent, set()).add(key)
                        if excluded_children is not None:
                            receipts = [
                                move for dest, move in moves.get(requested, ()) if dest == parent
                            ]
                            if receipts and all(
                                choices.excluded_receipt(move, key, move.run, observations)
                                for move in receipts
                            ):
                                excluded_children.add((parent, key))
                    continue
                current = record(issue)
                parent = observed_parent
                if not parent or parent in (current.get("run"), current.get("within")):
                    continue
                if inventory is not None and choice_ancestors(current):
                    owner = verified_run(issue, owners=choices.verified)
                    if owner:
                        inventory.verified_runs[key] = owner["key"]
                    elif unverified_parents is not None and current["status"] != "closed":
                        # A visible open sign-off cannot borrow an exclusion
                        # from a replacement under its recorded owner's key.
                        unverified_parents.add(parent)
                edges.setdefault(parent, set()).add(key)
                if parent in visited:
                    following.add(key)
            frontier = following - visited if descendants else set()
    if unverified_parents is not None:
        unverified_parents.update(
            parent for _, parent in observations.unresolved() if parent in visited
        )
    for child, parent in observations.disputed_parents():
        if parent in visited or parent in siblings:
            edges.setdefault(parent, set()).add(child)
    scoped = {parent: sorted(children) for parent, children in edges.items() if parent in visited}
    for children in scoped.values():
        for key in children:
            if (issue := exact_children.get(key)) is None:
                issues.pop(key, None)
            else:
                issues[key] = issue
    # A sibling may discover a child that has moved onto required work.
    # Keep its own direct IDs for a complete run ETag, without traversing it.
    scoped.update((p, sorted(edges[p])) for p in siblings - visited if p in edges)
    return scoped


def execution_items(
    checkout: str | None,
    project: str,
    run: str | None = None,
    *,
    migrate: bool = True,
    owner: dict[str, Any] | None = None,
    evidence: dict[str, dict[str, Any]] | None = None,
    incomplete: set[str] | None = None,
    unavailable: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Record]:
    """Recollect once when a native edit crosses a choice, ready or close decision."""

    owner_id = owner["id"] if owner else None
    foreign_owner = bool(owner and owner["fields"]["project"]["key"] != project)

    def collect() -> dict[str, Record]:
        return choice_items(
            checkout,
            project,
            run,
            owner_id=owner_id,
            migrate=migrate and not foreign_owner,
            observe=True,
            evidence=evidence,
            incomplete=incomplete,
            unavailable=unavailable,
            confirm=True,
        )

    try:
        return collect()
    except RunChanged:
        if evidence is not None:
            evidence.clear()
        return collect()


def choice_items(
    checkout: str | None,
    project: str,
    run: str | None = None,
    *,
    owner_id: str | None = None,
    evidence: dict[str, dict[str, Any]] | None = None,
    migrate: bool = True,
    observe: bool | None = None,
    incomplete: set[str] | None = None,
    unavailable: dict[str, dict[str, Any]] | None = None,
    confirm: bool = False,
    require_members: bool = False,
    repair_only: bool = False,
) -> dict[str, Record]:
    def snapshot() -> tuple[dict[str, dict[str, Any]], dict[str, Record]]:
        missing: dict[str, list[dict[str, Any]]] = {}
        inactive_edges: dict[str, set[str]] = {}
        inventory = RunMembership(checkout, run if require_members and confirm else None)
        additional: set[str] = set()
        while True:
            observations = ObservedParents(checkout) if require_members else None
            if observations is not None:
                written_lately(checkout, observations=observations)
            with (
                observations.batch(share_parent_reads=True)
                if observations is not None
                else contextlib.nullcontext()
            ):
                issues = choice_issues(
                    checkout,
                    project,
                    run,
                    missing,
                    inactive_edges,
                    inventory=inventory,
                    owner_id=owner_id,
                    observations=observations,
                    for_ready=confirm and run is None,
                    require_members=require_members,
                    additional=frozenset(additional),
                )
            graph = choice_evidence_records(issues, inactive_edges, inventory.verified_runs)
            if (
                repair_only
                and run is not None
                and run in graph
                and graph[run]["status"] == "open"
                and not missing
                and all(
                    owner["status"] == "open" and not owner.get("choiceRecords")
                    for owner in graph.values()
                    if owner.get("choice") and (owner.get("run") or owner["id"]) == run
                )
            ):
                # Reopening work still uses its enclosing calls. Only the local
                # topology is needed when there is no decision to re-evaluate.
                local = {k: row for k, row in graph.items() if k == run or row.get("run") == run}
                return {k: issues[k] for k in local}, local
            cache: dict[tuple[str, bool, bool], RunChoice] = {}
            candidates_for_completion = (
                item
                for item in graph.values()
                if item["kind"] != "guard"
                and (
                    item["id"] in additional
                    or (run and (item.get("run") == run or item["id"] == run))
                    or (
                        not run
                        and (
                            item.get("choice")
                            or (item["status"] == "open" and ready_evidence(item))
                        )
                    )
                )
            )
            parents = {
                str(item["id"])
                for item in required_evidence_inputs(candidates_for_completion, graph, cache=cache)
                if item.get("kind") != "guard"
                and not choice_inactive(item, graph, check_evidence=False, cache=cache)
            }
            scopes = {str(graph[key].get("run") or key) for key in parents}
            siblings = (
                inventory.native_parents.keys()
                | {key for key, row in graph.items() if row.get("run") in scopes}
            ) - parents
            unverified_parents: set[str] = set()
            unknown_scopes: dict[str, str] = {}
            excluded_children: set[tuple[str, str]] = set()
            observed_children = native_completion_children(
                checkout,
                parents,
                issues,
                siblings=siblings,
                inventory=inventory,
                unknown_scopes=unknown_scopes,
                unverified_parents=unverified_parents,
                excluded_children=excluded_children,
            )
            native = {
                parent: keys for parent, keys in observed_children.items() if parent not in siblings
            }
            # A native child may itself be a call or depend on work outside the
            # collected run. Use the same exact dependency lookup as a formula step.
            more = {
                key
                for children in native.values()
                for key in children
                if key not in additional and key in issues and ready_evidence(record(issues[key]))
            }
            if not more:
                break
            additional.update(more)
            missing.clear()
            inactive_edges.clear()
        if confirm and run:
            confirm_run_members(run, issues.values(), inventory.native_child_ids)
            inventory.confirm(issues)
        elif confirm:
            # Confirm each open candidate along with the work it requires.
            # A branch can have dependencies in addition to its owner's evidence.
            graph = choice_evidence_records(issues, inactive_edges, inventory.verified_runs)
            for parent, children in native.items():
                if parent in graph:
                    graph[parent]["nativeChildren"] = children
            candidates = (
                item
                for item in graph.values()
                if item.get("choice")
                or (
                    item["status"] == "open"
                    and item["kind"] != "guard"
                    and ready_evidence(item)
                    and issues[item["id"]]["fields"]["project"]["key"] == project
                )
            )
            inputs = {item["id"] for item in required_evidence_inputs(candidates, graph)}
            confirm_run_members(
                project, (issues[key] for key in sorted(inputs)), inventory.native_child_ids
            )
            inventory.confirm(issues)
        if confirm:
            confirmed_unverified: set[str] = set()
            confirmed_unknown: dict[str, str] = {}
            confirmed_exclusions: set[tuple[str, str]] = set()
            again = native_completion_children(
                checkout,
                parents,
                dict(issues),
                siblings=siblings,
                inventory=inventory,
                unknown_scopes=confirmed_unknown,
                unverified_parents=confirmed_unverified,
                excluded_children=confirmed_exclusions,
            )
            if not require_members:
                again = {p: keys for p, keys in again.items() if p not in siblings}
            if (
                again != (observed_children if require_members else native)
                or confirmed_unverified != unverified_parents
                or confirmed_exclusions != excluded_children
                or confirmed_unknown != unknown_scopes
            ):
                raise RunChanged(run or project)
        # A process can stop between durable authorization and recording
        # its release on every input. The surviving input grants are the
        # worklist. An authorized read can settle them using the exact owner.
        for source, issue in issues.items():
            if ((issue.get("properties") or {}).get(PROPERTY) or {}).get("choice"):
                remember_observation(issue)
                remember_retired_votes(issue)
            for name, grant in (issue.get("properties") or {}).items():
                if not (
                    name.startswith(CHOICE_GRANT)
                    and isinstance(grant, dict)
                    and grant.get("write")
                    and not grant.get("settled")
                ):
                    continue
                owner = issues.get(str(grant.get("owner") or ""))
                if (
                    owner
                    and grant.get("ownerId", owner.get("id")) == owner.get("id")
                    and grant.get("subjectId", issue.get("id")) == issue.get("id")
                    and admission_finished(owner.get("properties") or {}, name, grant)
                ):
                    settle_input_grant(source, name, grant)
        records = choice_evidence_records(issues, inactive_edges, inventory.verified_runs)
        for parent, children in native.items():
            if parent in records:
                records[parent]["nativeChildren"] = children
        if incomplete is not None:
            incomplete.clear()
        if unavailable is not None:
            unavailable.clear()
            unavailable.update((role["id"], role) for roles in missing.values() for role in roles)
        inactive_missing: set[str] = set()
        for key, roles in missing.items():
            if key not in records:
                continue
            required = []
            for role in roles:
                if choice_inactive(role, records, check_evidence=False):
                    if role["id"] not in records:
                        inactive_missing.add(role["id"])
                    if role.get("within") == key and role["id"] in records[key].get("needs", []):
                        skipped = set(records[key].get("inactiveCallNeeds", []))
                        records[key]["inactiveCallNeeds"] = sorted(skipped | {role["id"]})
                else:
                    required.append(role)
            if not required:
                continue
            records[key]["evidencePending"] = True
            records[key]["unverifiedMembership"] = True
            if run and (
                unread := next(
                    (r["id"] for r in required if r.get("indexedMember") and r.get("run") == run),
                    None,
                )
            ):
                raise IncompleteRun(run, unread)
            if incomplete is not None:
                if any(not role.get("unverifiedOwner") for role in required):
                    incomplete.add(str(records[key].get("run") or key))
        for parent in unverified_parents:
            if parent in records:
                records[parent]["unverifiedMembership"] = True
                records[parent]["evidencePending"] = True
        if unknown_scopes:
            # A missing projection can hide a move onto any required step in
            # that scope. Suspend authorization without retiring the vote.
            held = set()
            for key, scope in unknown_scopes.items():
                top = inventory.native_roots.get(scope) or issues.get(scope) or {}
                root_meta = poured_root_metadata(top)
                if root_meta.get("whole") and key == root_meta.get("guard"):
                    continue
                row = records.get(key)
                if row is None:
                    props = top.get("properties") or {}
                    recorded_role = props.get(MEMBER_ROLE + key) or props.get(ADDED_ROLE + key)
                    if isinstance(recorded_role, dict):
                        row = {"id": key, "run": scope, **member_role(recorded_role)}
                if key not in inventory.predecessors and (
                    key in inactive_missing
                    or (row and choice_inactive(row, records, check_evidence=False))
                ):
                    continue
                held.add(scope)
            for parent in parents:
                if parent in records and (parent in held or records[parent].get("run") in held):
                    records[parent]["evidencePending"] = True
                    records[parent]["unverifiedMembership"] = True
        # An unavailable issue has no row for an evaluator to classify. Its
        # immutable role can still exclude it from native child obligations.
        # Explicit dependencies remain in needs, including on the same key.
        if inactive_missing or excluded_children:
            for parent, children in native.items():
                if parent in records:
                    records[parent]["nativeChildren"] = [
                        k
                        for k in children
                        if k not in inactive_missing and (parent, k) not in excluded_children
                    ]
        if require_members and run:
            for parent in siblings.intersection(observed_children):
                if parent in records and records[parent].get("run") == run:
                    records[parent]["nativeChildren"] = observed_children[parent]
        return issues, records

    raw, every = snapshot()
    awaiting_pin: dict[str, set[str]] = {}
    if migrate:
        original = dict(every)
        candidates = {}
        for key, owner in every.items():
            votes = owner.get("choiceRecords") or []
            if not votes or not owner.get("choice"):
                continue
            props = raw[key].get("properties") or {}
            original[key] = dict(
                owner, choiceRecords=record(raw[key], original_work=True)["choiceRecords"]
            )
            keys = {
                r["key"]
                for r in votes
                if not r.get("pending")
                and r.get("outcome")
                and (entry := props.get(CHOICE_WRITE + r["key"]) or {}).get("nativeLinks")
                and not entry.get("workBasis")
                and not r.get("verifiedBasis")
                and not r.get("retired")
                and r["basis"] == entry.get("basis")
            }
            if keys:
                prior = choice_in_records(original[key], every, check_evidence=False)
                if prior and not any(
                    work_edited_since_upgrade(raw[source])
                    for source in choice_inputs(key, prior, every).intersection(raw)
                ):
                    candidates[key] = keys
        for key, pins in migrated_choice_bases(original, every, candidates).items():
            # If an upstream receipt could not be published, its consumers
            # cannot bind a vote against the hypothetical upgraded graph.
            awaiting_pin[key] = set(pins)
            current = choice_in_records(every[key], every)
            for vote_key, pin in pins.items():
                if (
                    not current
                    or not current["prerequisitesMet"]
                    or current["basis"] != pin["basis"]
                ):
                    continue
                name = WORK_BASIS + vote_key + "." + pin["basis"].removeprefix("v2:")
                try:
                    call("PUT", of(key, "properties", name), dict(key=vote_key, **pin))
                except JiraError as error:
                    if error.status not in (400, 403):
                        raise
                else:
                    raw[key] = held(key)
                    if name in (raw[key].get("properties") or {}):
                        awaiting_pin[key].discard(vote_key)
                    every[key] = dict(every[key], choiceRecords=record(raw[key])["choiceRecords"])
            if awaiting_pin[key]:
                every[key]["evidencePending"] = True
    if observe is None:
        observe = migrate
    if observe:
        for key, owner in list(every.items()):
            if not owner.get("choice"):
                continue
            own_run = str(owner.get("run") or key)
            props = raw[key]["properties"]
            history = observed_bases(props)
            graph = every
            view = observation_view(owner, graph)
            if not view or view.get("evidencePending"):
                continue
            if history:
                latest = max(e[0] for e in history)
                heads = [raw_basis for depth, raw_basis, _ in history if depth == latest]
                if heads == [view["basis"].removeprefix("v2:")]:
                    continue
            if own_run != run and (run or raw[key]["fields"]["project"]["key"] != project):
                # A foreign snapshot may contain only part of the owner's work.
                # Consult its full scope only to authenticate a prospective change.
                try:
                    graph = choice_items(
                        checkout,
                        raw[key]["fields"]["project"]["key"],
                        own_run,
                        migrate=False,
                        observe=False,
                    )
                except JiraError as error:
                    if error.status not in (0, 403, 404):
                        raise
                    continue
                if key not in graph:
                    continue
                view = observation_view(graph[key], graph)
                if not view or view.get("evidencePending"):
                    continue
            preserve_vote = False
            if graph[key].get("choiceRecords") and all("-" not in e[2] for e in history):
                signed = choice_in_records(graph[key], graph)
                preserve_vote = bool(
                    signed
                    and signed["status"] == "filled"
                    and any(
                        (vote.get("verifiedBasis") or vote["basis"]) == signed["basis"]
                        and vote.get("outcome") == signed.get("outcome")
                        and not vote.get("pending")
                        and not vote.get("retired")
                        for vote in graph[key].get("choiceRecords") or []
                    )
                )
            remember_observation(raw[key], view["basis"], preserve_vote=preserve_vote)
            if revision := observed_revision(observed_bases(props)):
                every[key] = dict(owner, choiceEvidenceRevision=revision)
            elif owner.get("choiceEvidenceRevision"):
                every[key] = dict(owner)
                every[key].pop("choiceEvidenceRevision", None)
    if observe:
        for key, owner in list(every.items()):
            votes = owner.get("choiceRecords") or []
            if not votes or not owner.get("choice") or legacy_choice_entries(raw[key]):
                continue
            accepted: set[str] = set()
            view = choice_in_records(owner, every, accepted=accepted)
            if (
                not view
                or view["status"] != "stale"
                or view.get("pending")
                or view.get("evidencePending")
            ):
                continue
            epoch = max((v["key"] for v in votes if v.get("reopen")), default="")
            stale = {
                v["key"]
                for v in votes
                if v["key"] > epoch
                and v.get("outcome")
                and not v.get("pending")
                and (v.get("verifiedBasis") or v["basis"]) not in accepted
                and not v.get("retired")
                and v["key"] not in awaiting_pin.get(key, ())
                and (
                    migrate
                    or v.get("verifiedBasis")
                    or (raw[key]["properties"].get(CHOICE_WRITE + v["key"]) or {}).get("workBasis")
                )
            }
            if not stale:
                continue
            # A foreign owner reached as an ancestor can be represented only
            # partially here. Confirm its own evidence before retiring a vote.
            own_run = str(owner.get("run") or key)
            if run != own_run and (
                run is not None or raw[key]["fields"]["project"]["key"] != project
            ):
                try:
                    scoped = choice_items(
                        checkout,
                        raw[key]["fields"]["project"]["key"],
                        own_run,
                        migrate=False,
                        observe=False,
                    )
                except JiraError as error:
                    if error.status not in (0, 403, 404):
                        raise
                    continue
                observed = scoped.get(key)
                if not observed or observed.get("choiceRecords") != votes:
                    continue
                verified = choice_in_records(observed, scoped)
                if (
                    not verified
                    or verified["basis"] != view["basis"]
                    or verified.get("evidencePending")
                ):
                    continue
            if not remember_retired_votes(raw[key], stale):
                # The owner and its inputs can have different editors. A native
                # link observed on a writable input can reach other homes now.
                for source in choice_inputs(key, view, every).intersection(raw):
                    try:
                        remember_additions(raw[source])
                    except JiraError as error:
                        if error.status not in (400, 403, 404):
                            raise
            every[key] = dict(owner, choiceRecords=record(raw[key])["choiceRecords"])
    # Propagation belongs to the withdrawal that started it. A later vote can
    # supersede that owner's transitions without cancelling its consumers' repair.
    resumed = False
    if migrate:
        for key, issue in raw.items():
            if not every[key].get("choice") or issue["fields"]["project"]["key"] != project:
                continue
            epoch = migration_epoch(issue)
            for entry in pending_propagations(issue):
                if entry["key"] == epoch:
                    continue
                targets = [n for n in entry.get("repairTargets") or [key] if n in raw]
                if reopen_choice_roots(
                    checkout,
                    project,
                    raw[key],
                    changed_ids=targets,
                    repair_only=True,
                    migrating=key,
                ):
                    try:
                        call(
                            "PUT",
                            of(key, "properties", REPAIR_PROPAGATED + entry["key"]),
                            {"complete": True},
                        )
                    except JiraError as error:
                        if error.status not in (400, 403):
                            raise
                resumed = True
    if resumed:
        raw, every = snapshot()
    legacy = {
        key: entries
        for key, issue in raw.items()
        if every[key].get("choice")
        and issue["fields"]["project"]["key"] == project
        and ((entries := legacy_choice_entries(issue)) or migration_epoch(issue))
    }
    if evidence is not None:
        evidence.update(raw)
    if not legacy:
        return every
    # A consumer's snapshot can contain another choice owner's records. Project
    # prerequisite migrations first so consumers authenticate the final view.
    ordered: list[str] = []
    visited_owners: set[str] = set()

    def order_owner(key: str) -> None:
        if key in visited_owners:
            return
        visited_owners.add(key)
        view = choice_in_records(every[key], every)
        if view:
            for dependency in view["prerequisiteItems"]:
                if dependency in legacy:
                    order_owner(dependency)
        ordered.append(key)

    for key in legacy:
        order_owner(key)
    attempted = False
    for key in ordered:
        entries = legacy[key]
        current = choice_in_records(every[key], every)
        if current is None:
            continue
        if any(r.get("requiresReopen") for r in every[key].get("choiceRecords") or []):
            continue
        if migrate and current["status"] == "stale" and not current.get("evidencePending"):
            changed, epoch, complete = repair_stale_choice(checkout, key, raw, every, entries)
            attempted |= epoch is not None
            if changed and epoch:
                owner = held(key)
                propagated = reopen_choice_roots(
                    checkout, project, owner, changed_ids=changed, repair_only=True, migrating=key
                )
                if (
                    complete
                    and propagated
                    and REPAIR_PROPAGATED + epoch not in (owner.get("properties") or {})
                ):
                    try:
                        call(
                            "PUT",
                            of(key, "properties", REPAIR_PROPAGATED + epoch),
                            {"complete": True},
                        )
                    except JiraError as error:
                        if error.status not in (400, 403):
                            raise
    if attempted:
        # Refresh graph membership as well as native fields. Project every
        # legacy barrier from this single post-repair snapshot, including ancestors.
        if evidence is not None:
            evidence.clear()
        return choice_items(
            checkout,
            project,
            run,
            evidence=evidence,
            migrate=False,
            incomplete=incomplete,
            confirm=confirm,
        )
    return every


def repair_stale_choice(
    checkout: str | None,
    key: str,
    raw: dict[str, dict[str, Any]],
    every: dict[str, Record],
    entries: list[dict[str, Any]] | None = None,
) -> tuple[list[str], str | None, bool]:
    """Retire the observed decision and fence each native reopening against its owner."""
    issue = raw[key]
    epoch = migration_epoch(issue)
    # A native pending choice or explicit reopening supersedes this reader.
    last = max(every[key].get("choiceRecords") or [], key=lambda r: r["key"])
    if (
        last.get("pending")
        or (not epoch and not last.get("outcome"))
        or (entries is not None and not epoch and last["key"] not in {r["key"] for r in entries})
    ):
        return [], None, True
    targets = {key, str(every[key].get("run") or key), *choice_reopened(key, every)}
    at = str(every[key].get("within") or "")
    while at and at in every:
        targets.add(at)
        at = str(every[at].get("within") or "")
    candidates = sorted(
        target
        for target in targets
        if target in raw and every[target]["status"] in ("closed", "in_progress")
    )
    changed: list[str] = []
    complete = True
    if epoch:
        props = issue.get("properties") or {}
        if not props.get(REPAIR_PROPAGATED + epoch):
            # Replay from every target of this withdrawal after an interruption,
            # including work we reopened before the downstream failure.
            changed.extend(
                k
                for k in props[CHOICE_WRITE + epoch].get("repairTargets", sorted(targets))
                if k in raw
            )
        if not candidates:
            return changed, epoch if changed else None, True
    if not epoch:
        # All observers of this legacy entry publish the same withdrawal.
        # Its key sorts immediately after that entry, before newer decisions.
        epoch = last["key"] + "_withdrawn"
        latest = held(key)
        if record(latest).get("choiceRecords") == record(issue).get("choiceRecords"):
            try:
                withdrawal = {
                    "key": epoch,
                    "basis": last["basis"],
                    "reopen": True,
                    "legacyWithdrawal": True,
                    "repairTargets": sorted({key, *candidates}),
                }
                call("PUT", of(key, "properties", CHOICE_WRITE + epoch), withdrawal)
                changed.append(key)
            except JiraError as error:
                if error.status not in (400, 403):
                    raise
                return changed, epoch, False
    for target in candidates:
        try:
            if repair_in_flight(checkout, raw[target], key, issue.get("id")):
                complete = False
            elif reopen_choice_item(checkout, key, epoch, target):
                changed.append(target)
            elif migration_epoch(held(key)) == epoch and record(held(target))["status"] in (
                "closed",
                "in_progress",
            ):
                complete = False
        except JiraError as error:
            if error.status not in (400, 403):
                raise
            complete = False
    return changed, epoch, complete


def choice_discovery(
    project: str, issue: dict[str, Any], checkout: str | None = None
) -> dict[str, dict[str, Any]]:
    """Discover identities without hydrating unrelated ordinary dependents."""
    own = (issue.get("properties") or {}).get(PROPERTY) or {}
    links = (issue.get("fields") or {}).get("issuelinks") or []
    if not own.get("choicesInRun") and not any(
        (link.get("type") or {}).get("name") == "Blocks" and link.get("outwardIssue")
        for link in links
    ):
        return {issue["key"]: issue}
    rows = search("project = %s ORDER BY created ASC" % text(project))
    known = {**{row["key"]: row for row in rows}, issue["key"]: issue}
    return known


def reopen_choice_roots(
    checkout: str | None,
    project: str,
    issue: dict[str, Any],
    discovery: dict[str, dict[str, Any]] | None = None,
    changed_ids: Iterable[str] = (),
    repair_only: bool = False,
    migrating: str | None = None,
    *,
    changed_items: Iterable[dict[str, Any]] = (),
) -> bool:
    """Whether every reached consumer finished its repair."""
    complete = True
    scopes: dict[str, str] = {}
    foreign_owners: dict[str, str] = {}

    def scope_of(member: dict[str, Any]) -> str:
        ident = member["key"]
        if ident not in scopes:
            meta = (member.get("properties") or {}).get(PROPERTY) or {}
            stored = meta.get("run")
            if stored and meta.get("choicesInRun"):
                owner = verified_run(member)
                if owner is None:
                    raise IncompleteRun(stored, ident)
                scopes[ident] = owner["key"]
                if owner["fields"]["project"]["key"] != project:
                    foreign_owners[owner["key"]] = owner["id"]
            else:
                scopes[ident] = stored or ident
        return scopes[ident]

    known = choice_discovery(project, issue, checkout) if discovery is None else dict(discovery)
    frontier = [
        issue,
        *changed_items,
        *(held(key) for key in sorted(set(changed_ids) - {issue["key"]})),
    ]
    receipts: dict[str, dict[str, bool]] = {}
    for (waiting, needed), present in needs_written_lately(checkout).items():
        receipts.setdefault(needed, {})[waiting] = present
    evidence: dict[str, dict[str, Any]] = {}

    def repair_target(key: str) -> IssueTarget:
        observed = evidence.get(key)
        if observed is None:
            raise JiraError(409, "Could not verify the native issue for choice repair of %s." % key)
        return IssueTarget.from_issue(observed, observed["fields"]["project"]["key"])

    fresh: set[str] = set()
    replayed: set[str] = set()
    while frontier:
        wave, frontier = frontier, []
        changed_ids = {item["key"] for item in wave}
        fresh.update(changed_ids)
        changed_runs = {scope_of(item) for item in wave}
        known.update({item["key"]: item for item in wave})
        runs: set[str] = set()
        todo = list(wave)
        visited: set[str] = set()
        while todo:
            current = todo.pop()
            key = current["key"]
            if key in visited:
                continue
            visited.add(key)
            observed = {
                (link.get("outwardIssue") or {}).get("key")
                for link in (current.get("fields") or {}).get("issuelinks") or []
                if (link.get("type") or {}).get("name") == "Blocks"
            }
            if key not in fresh and any(
                (waiting in observed) != present
                for waiting, present in receipts.get(key, {}).items()
            ):
                exact = fetch_here(key, project)
                fresh.add(key)
                if exact is None:
                    continue
                current = exact
                known[key] = current
            own = (current.get("properties") or {}).get(PROPERTY) or {}
            if own.get("choicesInRun"):
                runs.add(scope_of(current))
            for link in (current.get("fields") or {}).get("issuelinks") or []:
                dependent = (link.get("outwardIssue") or {}).get("key")
                if (
                    (link.get("type") or {}).get("name") != "Blocks"
                    or not dependent
                    or dependent in visited
                ):
                    continue
                # Search supplies discovery metadata even when an ordinary
                # issue's read endpoint is down. Only a choice run actually
                # reached here is hydrated. A new unindexed endpoint is read
                # by its exact key rather than silently ignored.
                reached = known.get(dependent)
                if reached is None:
                    reached = fetch_here(dependent, project)
                    if reached is not None:
                        known[dependent] = reached
                if reached is not None:
                    todo.append(reached)
        every: dict[str, Record] = {}
        evidence.clear()
        for root in sorted(runs):
            run_evidence: dict[str, dict[str, Any]] = {}
            every.update(
                choice_items(
                    checkout,
                    project,
                    root,
                    owner_id=foreign_owners.get(root),
                    evidence=run_evidence,
                    migrate=migrating is None and root not in foreign_owners,
                    observe=False,
                    repair_only=repair_only and not migrating,
                )
            )
            evidence.update(run_evidence)
        if migrating:
            changed_by_repair: set[str] = set()
            for key, owner in every.items():
                if (
                    key == migrating
                    or not owner.get("choice")
                    or (owner.get("run") or key) not in runs
                ):
                    continue
                view = choice_in_records(owner, every)
                if not view or view["status"] != "stale" or view.get("pending"):
                    continue
                if (owner.get("run") or key) not in changed_runs and not changed_ids.intersection(
                    view["prerequisiteItems"]
                ):
                    continue
                changed_now, _, repaired = repair_stale_choice(checkout, key, evidence, every)
                complete &= repaired
                changed_by_repair.update(changed_now)
            frontier = [held(key) for key in sorted(changed_by_repair - replayed)]
            replayed.update(changed_by_repair)
            continue
        reset: set[str] = set()
        for changed in wave:
            item = every.get(changed["key"]) or record(changed)
            run = scope_of(changed)
            if run in runs and item["status"] != "closed" and not choice_inactive(item, every):
                reset.add(run)

        revised: set[str] = set()
        replay: set[str] = set()
        for owner in every.values():
            if not owner.get("choice") or (owner.get("run") or owner["id"]) not in runs:
                continue
            view = choice_in_records(owner, every)
            owner_run = str(owner.get("run") or owner["id"])
            if owner_run not in changed_runs and (
                not view or not changed_ids.intersection(view["prerequisiteItems"])
            ):
                continue
            if view and view.get("evidencePending") and view["status"] != "stale":
                continue  # Suspension alone leaves a verified selection intact.
            # A different confirmed edit can already have retired this basis.
            if repair_only and (not view or view["status"] == "filled"):
                continue
            targets = {owner_run, owner["id"]}
            if owner.get("choiceRecords"):
                targets.update(choice_reopened(owner["id"], every))
            if repair_only and view and view["status"] == "open" and not view.get("pending"):
                if owner.get("choiceRecords"):
                    replay.update(targets)
                if not any(key in every and every[key]["status"] == "closed" for key in targets):
                    continue
            if (
                view
                and (withdrawal := withdrawn_choice(owner, view))
                and repair_target(owner["id"]).project == project
            ):
                wrote(
                    checkout,
                    owner["id"],
                    owner.get("parent"),
                    owner.get("run"),
                    owner.get("within"),
                )
                call(
                    "PUT",
                    of(
                        repair_target(owner["id"]).native_id,
                        "properties",
                        CHOICE_WRITE + withdrawal["key"],
                    ),
                    withdrawal,
                )
                revised.add(owner["id"])
            if view and view["status"] != "filled":
                reset.update(targets)
        for changed in wave:
            at = str(record(changed).get("within") or "")
            while at and at in every:
                if reset:
                    reset.add(at)
                at = str(every[at].get("within") or "")
        for key in sorted(reset):
            target = repair_target(key)
            if target.project != project:
                continue
            current = target.read()
            if record(current)["status"] == "open":
                continue
            wrote(
                checkout,
                current["key"],
                record(current).get("parent"),
                record(current).get("run"),
                record(current).get("within"),
            )
            if not move_to(target.native_id, current, "new"):
                raise JiraError(0, "Invalidated choice work %s has no transition to open." % key)
            if "blocked" in ((current.get("fields") or {}).get("labels") or []):
                labels = target.read()["fields"].get("labels") or []
                call(
                    "PUT",
                    of(target.native_id),
                    {"fields": {"labels": [label for label in labels if label != "blocked"]}},
                )
            revised.add(key)
        # The native writes, not their intended effects, become the next
        # wave. No unchanged item is queued, so a stale view cannot loop.
        frontier = []
        for key in sorted(revised | ((reset | replay) - replayed)):
            current = repair_target(key).read()
            if key in revised and key in reset and record(current)["status"] != "open":
                raise JiraError(409, "Jira did not confirm reopening %s." % current["key"])
            frontier.append(current)
        replayed.update(reset | replay)
    return complete


def obligation_scopes(item: Mapping[str, Any]) -> Iterator[tuple[str, str | None]]:
    """The runs whose members can be required by this item, and the call within each."""
    key = str(item["id"])
    if item.get("kind") == "root" or item.get("ownsRun"):
        yield key, None
    if item.get("calls") and item.get("run"):
        yield str(item["run"]), key


def extra_choice_sources(owner: Mapping[str, Any]) -> set[str]:
    """Verification steps without a native ID in the declared prerequisites."""
    return {
        slot.rpartition(".")[0]
        for line in owner.get("verifyUsing") or []
        for slot in re.findall(r"\{\{\s*(.*?)\s*\}\}", line)
        if "." in slot
    } - set((owner.get("choice") or {}).get("needs") or [])


def choice_ancestors(item: Mapping[str, Any]) -> list[str]:
    if item.get("within"):
        return [str(item["within"])]
    if item.get("whenChoice") is not None and item.get("run"):
        return [str(item["run"])]
    return []


def required_evidence_inputs(
    items: Iterable[Mapping[str, Any]],
    every: Mapping[str, Mapping[str, Any]],
    *,
    cache: dict[tuple[str, bool, bool], RunChoice] | None = None,
) -> Iterator[Mapping[str, Any]]:
    """Follow the inputs of required work and of the choices authorizing it."""
    if cache is None:
        cache = {}
    todo = [(item, True) for item in items]
    seen: set[tuple[str, bool]] = set()
    sources: dict[str, list[str]] | None = None
    calls: dict[str, list[str]] | None = None
    while todo:
        current, required = todo.pop()
        key = str(current["id"])
        if (key, required) in seen:
            continue
        seen.add((key, required))
        yield current
        inputs = list(current.get("choiceNeeds") or [])
        if current.get("choice") and any("{{" in line for line in current.get("verifyUsing") or []):
            if sources is None:
                sources = choice_sources(every)
            inputs.extend(sources.get(key, ()))
        if required:
            for n in applicable_needs(current):
                child = every.get(n)
                if (
                    child
                    and implicit_child(current, n, child)
                    and choice_inactive(child, every, check_evidence=False, cache=cache)
                ):
                    continue
                inputs.append(n)
            if current.get("kind") == "root" or current.get("ownsRun"):
                if calls is None:
                    calls = members_by_owner(every)
                inputs.extend(
                    n
                    for n in calls.get(key, ())
                    if not choice_inactive(every[n], every, check_evidence=False, cache=cache)
                )
        todo.extend((every[n], True) for n in inputs if n in every)
        todo.extend((every[n], False) for n in choice_ancestors(current) if n in every)


def closing_choice_blocker(
    item: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    *,
    calls: Mapping[str, list[str]] | None = None,
    check_edges: bool = False,
    ready: bool = False,
) -> str | None:
    """Check a close against the choices of the work it requires, even if Jira reports Done."""
    if calls is None:
        calls = members_by_owner(every)
    # An independent native parent can be picked up while its children are
    # open. A run member or aggregate must be able to certify its work.
    if (
        ready
        and item.get("nativeChildren")
        and item.get("kind") == "task"
        and not (item.get("run") or item.get("ownsRun") or item.get("choice") or item.get("calls"))
    ):
        item = dict(item, nativeChildren=[])
    todo = [item]
    seen: set[str] = set()
    while todo:
        current = todo.pop()
        key = current["id"]
        if key in seen:
            continue
        seen.add(key)
        if current.get("unverifiedMembership") or (
            current.get("evidencePending")
            and (current.get("calls") or current.get("kind") == "root" or current.get("ownsRun"))
        ):
            return str(key)
        if owner := choice_blocker(current, every, closing=True):
            return owner
        # A call's synthetic edges also include its inactive children. An
        # explicit dependency on a call outside that scope remains required.
        children = set(calls.get(key, ()))
        required = {child for child in children if not choice_inactive(every[child], every)}
        if check_edges:
            for child in sorted(required):
                if every[child].get("status") != "closed":
                    return child
        for n in applicable_needs(current):
            needed = every.get(n) or {}
            if implicit_child(current, n, needed) and choice_inactive(needed, every):
                continue
            # A completed ordinary intermediary satisfies its consumer. Walk
            # through it for choice evidence, even when an earlier task reopened.
            if (
                check_edges
                and needed.get("status") != "closed"
                and (
                    not needed
                    or key == item["id"]
                    or n in (current.get("nativeChildren") or [])
                    or current.get("calls")
                    or current.get("kind") == "root"
                    or current.get("ownsRun")
                )
            ):
                return str(n)
            if needed:
                required.add(n)
        todo.extend(every[n] for n in sorted(required))
    return None


def members_by_owner(every: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    calls: dict[str, list[str]] = {}
    for key, member in every.items():
        parent = member.get("within") or member.get("run")
        if parent and parent != key and member.get("kind") != "guard":
            calls.setdefault(str(parent), []).append(key)
    return calls


def open_children(
    root: str | None,
    project: str,
    key: str,
    every: Mapping[str, Record],
    rows: Iterable[dict[str, Any]],
    inactive: set[str],
    first: bool,
    parent_issue: Mapping[str, Any],
    namers: list[Record] | None = None,
) -> list[str]:
    """Reconcile parent search and locally known membership before certifying closure."""
    choices = NativeChildChoices(root)
    exact_roles: dict[str, bool] = {}

    def excluded(child: Record) -> bool:
        if child["id"] in exact_roles:
            return exact_roles[child["id"]]
        return choice_inactive(child, every)

    out: list[str] = []
    found = {i["key"]: record(i) for i in search("parent = %s ORDER BY created ASC" % text(key))}
    for i in rows:
        own = (i.get("properties") or {}).get(PROPERTY) or {}
        if key in (own.get("run"), own.get("within")):
            found.setdefault(i["key"], record(i))
        if namers is not None and own.get("guard") == key:
            namers.append(record(i))
    # The scoped graph has exact member records. Search supplies native
    # children too, but an older row cannot override a confirmed member.
    for ident in found.keys() & every.keys():
        current = every[ident]
        if key in (current.get("parent"), current.get("run"), current.get("within")):
            found[ident] = current
        else:
            del found[ident]
    for ident in inactive:
        found.pop(ident, None)
    confirmed_parents: dict[str, str | None] = {}
    observations = ObservedParents(root)
    again = [
        k
        for k, above in written_lately(
            root, native_parents=confirmed_parents, observations=observations
        ).items()
        if k != key and k not in inactive and (key in above or k in found)
    ]
    ident = parent_issue.get("id")
    if (
        ident
        and observations.current_by_id.get(ident) != key
        and (again or found or not observations.referenced_parents().isdisjoint((key, ident)))
    ):
        # This close obtained parent_issue before reading its journal. Only an
        # observation begun against this snapshot can change a retained relationship.
        fresh_parent = member_parent(key)
        if fresh_parent is None or fresh_parent.get("id") != ident:
            raise RunChanged(key)
        observations.retain(key, fresh_parent, first=True)
    again = list(
        dict.fromkeys(
            [
                *(
                    ident
                    for ident, row in found.items()
                    if row.get("parent") == key and ident not in every
                ),
                *again,
            ]
        )
    )
    receipts: dict[str, list[ChildMoveReceipt]] = {}
    for receipt in parent_receipts(parent_issue):
        if receipt.address not in inactive:
            receipts.setdefault(receipt.address, []).append(receipt)
    observed_here = [
        k for k in observations.parents if observations.parent_key(k) == key and k not in inactive
    ]
    legacy = [names for names, parent in observations.unresolved() if parent == key]
    again = list(
        dict.fromkeys([*again, *receipts, *observed_here, *(n for names in legacy for n in names)])
    )
    with observations.batch():
        if first:
            for k, r in found.items():
                if k not in again and r["status"] != "closed" and not excluded(every.get(k) or r):
                    return [k]
        # The least lately written first: what was just closed is the last to stand open.
        pending_children = list(reversed(again))
        for k in pending_children:
            disputed = observations.disputed_id(k)
            read_child = k in receipts or k not in every or disputed is not None
            ident, observed_parent, fresh = (
                native_child(k, observations, visible_only=k.isdecimal())
                if read_child
                else (k, None, None)
            )
            if disputed and disputed != k and fresh and fresh.get("id") != disputed:
                pending_children.append(disputed)
            candidate = found.get(k) or {}
            moves = receipts.get(k) or receipts.get(observations.issue_ids.get(ident, "")) or []
            outstanding = [m for m in moves if m.awaits_observation(observations)]
            expected = (
                k in found
                or confirmed_parents.get(k) == key
                or any(m.submitted or m.acknowledged for m in moves)
            )
            if ident != k:
                found.pop(k, None)
            if ident in observations.parents or ident != k:
                expected = key in (observed_parent, candidate.get("run"), candidate.get("within"))
            if fresh is None and outstanding:
                expected = True
            if read_child and fresh is None and expected:
                obligations: Iterable[ChildMoveReceipt | None] = outstanding or moves or (None,)
                if all(
                    choices.excluded_receipt(m, k, candidate.get("run"), observations)
                    for m in obligations
                ):
                    found.pop(k, None)
                    found.pop(ident, None)
                    continue
                if (
                    candidate.get("kind") == "guard"
                    and candidate["status"] == "closed"
                    and (run_root := every.get(str(candidate.get("run"))))
                    and run_root.get("whole")
                    and run_root.get("guard") == k
                ):
                    continue
                # A parent search names the relationship, but its indexed status
                # cannot certify a child whose issue is currently unavailable.
                if first:
                    return [ident]
                out.append(ident)
                continue
            now = every.get(k)
            if read_child:
                now = dict(record(fresh), parent=observed_parent) if fresh is not None else None
            if now is None or key not in (now.get("parent"), now.get("run"), now.get("within")):
                found.pop(k, None)
                continue
            if fresh is not None and now["status"] != "closed" and choice_ancestors(now):
                exact_roles[ident] = choices.excluded_member(fresh, now)
            found[ident] = now
            if first and now["status"] != "closed" and not excluded(now):
                return [ident]
    for names, parent in observations.unresolved():
        if parent == key and names[0] not in out:
            out.append(names[0])
    under = sorted(found.values(), key=lambda r: (r.get("createdAt") or "", r["id"]))
    children = [r for r in under if r.get("parent") == key]
    poured = [r for r in under if key in (r.get("run"), r.get("within"))]
    for c in children + poured:
        if c["status"] != "closed" and c["id"] not in out and not excluded(c):
            out.append(c["id"])
    return out


def blockers(
    root: str | None,
    project: str,
    key: str,
    item: Record,
    parent_issue: Mapping[str, Any],
    first: bool = False,
    namers: list[Record] | None = None,
    choice_run: bool = False,
) -> list[str]:
    """Open needs, then open children, then the open issues poured in its run,
    wherever they stand, of an issue: its needs and its children in whichever
    project Jira holds them, as a site may link an issue to, and put one
    under, another project's; the issues poured in its run in its project,
    where alone a run is poured or made. What was written of late through
    this dotdiw home -- made under the issue or in its run, moved under it,
    closed or opened again -- is read by its key, as it stands, and not as
    a search has it, which may be without the write for a while: a child
    made a moment ago stands open under the issue though no search finds it
    yet, and one closed a moment ago is closed though a search has it open.
    One the search has open under it that no lookup reads -- deleted, or no
    longer the token's to see, which Jira's 404 does not tell apart -- holds
    the close as the search has it: what cannot be read is not taken for
    closed. Given first, one that stands open is answer enough, and the
    first found is all that is answered."""
    out = []
    owner = None
    if stored := item.get("run"):
        owner = verified_run(parent_issue)
        if owner is None:
            return [stored]
        item = dict(item, run=owner["key"])
    scope = str(item.get("run") or key) if choice_run else key
    unavailable: dict[str, dict[str, Any]] = {}
    every = (
        execution_items(
            root,
            project,
            scope,
            migrate=choice_run,
            unavailable=unavailable,
            owner=owner if choice_run else None,
        )
        if choice_run
        or item["needs"]
        or item.get("ownsRun")
        or item.get("run")
        or choice_ancestors(item)
        or item["kind"] == "root"
        else {}
    )
    if (choice_run or choice_ancestors(item)) and scope not in every:
        return [scope]
    if every:
        item = every.get(key) or item
        if blocked := closing_choice_blocker(item, every, check_edges=True):
            out.append(blocked)
    for n in applicable_needs(item):
        needed = every.get(n)
        if needed and implicit_child(item, n, needed) and choice_inactive(needed, every):
            continue
        if (not needed or needed["status"] != "closed") and n not in out:
            out.append(n)
    # A root, or a calling step, waits on its guard -- its own, its run
    # root's, and any guard of its run: one that stands open and reads as a
    # guard, whatever the root reads, as bd's own edges hold it; and, while
    # the run's root is not known to be whole, one no lookup reads or that no
    # longer reads as a guard. A root no lookup reads that a search still
    # lists open is not gone: Jira's 404 does not tell a deleted issue from
    # one no longer the token's to see.
    rows: list[dict[str, Any]] = search(
        "project = %s AND statusCategory != Done ORDER BY created ASC" % text(project)
    )
    run_key = str(item.get("run") or key)
    guards: list[str] = []
    live = False
    if item["kind"] == "root" or item.get("calls") or item.get("guard"):
        run_root: Record | None = item
        if run_key != key:
            fetched = verified_run(parent_issue)
            run_root = record(fetched) if fetched is not None else None
        live = (
            run_root.get("whole") is not True
            if run_root is not None
            else run_key in {r["key"] for r in rows}
        )
        guards = [
            g
            for g in (item.get("guard"), (run_root or {}).get("guard"))
            if isinstance(g, str) and g
        ]
        guards += [
            r["key"]
            for r in rows
            if ((r.get("properties") or {}).get(PROPERTY) or {}).get("kind") == "guard"
            and ((r.get("properties") or {}).get(PROPERTY) or {}).get("run") == run_key
        ]
    for g in dict.fromkeys(guards):
        issue = fetch(g)
        if issue is None:
            holds = live
        else:
            as_read = record(issue)
            holds = as_read["status"] != "closed" and (as_read["kind"] == "guard" or live)
        if holds and g not in out:
            out.append(g)
    if first and out:
        return out[:1]
    inactive = {ident for ident, role in unavailable.items() if choice_inactive(role, every)}
    for child in open_children(
        root, project, key, every, rows, inactive, first, parent_issue, namers
    ):
        if child not in out:
            out.append(child)
    if choice_run or item["kind"] == "root" or item.get("ownsRun"):
        # The inventory reaches the required steps even while JQL omits them.
        for c in every.values():
            if (
                c["id"] != key
                and key in (c.get("parent"), c.get("run"), c.get("within"))
                and c["status"] != "closed"
                and c["id"] not in out
                and not choice_inactive(c, every)
            ):
                out.append(c["id"])
    return out


class IssueTarget(NamedTuple):
    key: str
    native_id: str
    project: str
    parent_id: str | None = None

    @classmethod
    def from_issue(cls, issue: Mapping[str, Any], project: str) -> "IssueTarget":
        holder = reported_holder(issue)
        if holder is None:
            raise JiraError(200, "Jira did not identify the issue by native ID.")
        return cls(holder.key, holder.issue_id, project)

    def read(self, observations: ObservedParents | None = None) -> dict[str, Any]:
        issue = fetch_here(self.native_id, self.project, observations)
        if issue is None:
            raise JiraError(
                404, "%s (Jira ID %s) could not be confirmed." % (self.key, self.native_id)
            )
        if self.parent_id:
            parent = issue["fields"].get("parent") or {}
            address = parent.get("id") or parent.get("key")
            actual = fetch_here(address, self.project) if address else None
            if not actual or actual["id"] != self.parent_id:
                raise JiraError(
                    409, "Could not confirm the allocated child's parent in %s." % self.project
                )
        return issue

    def receipt_id(self) -> str:
        """A verified current key, or the immutable allocation ID while unavailable."""
        try:
            return str(self.read()["key"])
        except JiraError:
            return self.native_id

    def path(self, *parts: str) -> str:
        """Resolve project membership before addressing a write by immutable ID."""
        self.read()
        return of(self.native_id, *parts)


class CloseInputsChanged(RunChanged):
    def __init__(self, issue: dict[str, Any]) -> None:
        super().__init__(issue["key"])
        self.issue = issue


def close_properties(issue: Mapping[str, Any]) -> dict[str, Any]:
    """Properties consumed by the run, choice, dependency and sign-off checks."""
    exact = (PROPERTY, FLAT_STEP_COUNT, LINK_HISTORY, PARENT_CURRENT, "dotdiw.revision")
    families = (
        MEMBER_ROLE,
        ADDED_ROLE,
        REPLACED_MEMBER,
        WRITE,
        CHOICE_WRITE,
        CHOICE_CONFIRMATION,
        CHOICE_GRANT,
        CHOICE_ADMITTED,
        CHOICE_CANCELLED,
        CHOICE_MIGRATION,
        WORK_BASIS,
        REPAIR_PROPAGATED,
        REPAIR_TICKET,
        RETIRED_VOTE,
        OBSERVATION,
        LINK_INTENT,
        LINK_SETTLED,
        ADDING_LINK,
        ADDED_LINK,
        REMOVED_LINK,
        UNRECORDED_LINK,
        PARENT_CANDIDATE,
        PARENT_APPLIED,
        PARENT_CANCELLED,
    )
    return {
        key: value
        for key, value in (issue.get("properties") or {}).items()
        if key in exact or key.startswith(families)
    }


def close_inputs_changed(checked: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    return (
        checked["key"] != current["key"]
        or any(
            current["fields"].get(k) != checked["fields"].get(k)
            for k in ("issuelinks", "labels", "status")
        )
        or (current["fields"].get("parent") or {}).get("key")
        != (checked["fields"].get("parent") or {}).get("key")
        or (
            (before_parent := reported_holder(checked["fields"].get("parent"))) is not None
            and before_parent != reported_holder(current["fields"].get("parent"))
        )
        or close_properties(current) != close_properties(checked)
    )


def close_one(
    target: IssueTarget,
    reason: str | None,
    observations: ObservedParents,
    checked: dict[str, Any] | None = None,
    before_transition: Callable[[], None] | None = None,
) -> bool:
    """Move to Done, confirm it, then record the reason.

    A read or comment failure retains the acknowledged transition's key;
    it does not certify that the issue remains closed after choice repair.
    """
    transition = way_to(target.native_id, "done")
    if transition is None:
        return False
    if checked is not None:
        item = record(checked)
        if blockers(
            observations.checkout,
            target.project,
            target.key,
            item,
            checked,
            first=True,
            choice_run=bool(
                ((checked.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")
            ),
        ):
            raise CloseInputsChanged(checked)
    current = target.read(observations)
    if current["key"] != target.key or (
        checked is not None and close_inputs_changed(checked, current)
    ):
        raise CloseInputsChanged(current)
    if before_transition is not None:
        before_transition()
    call("POST", of(target.native_id, "transitions"), {"transition": {"id": transition}})
    try:
        if record(target.read(observations))["status"] != "closed":
            return False
        if reason:
            call("POST", of(target.native_id, "comment"), {"body": adf("closed: %s" % reason)})
    except JiraError as e:
        e.closed = target.key
        raise
    return True


def stood_open_since(key: str, since: datetime.datetime) -> bool | None:
    """Whether the issue has stood open from the moment given to now, as its
    changelog has it -- open then, the last status it was moved to before
    that in an open category, or never moved, and never done since -- each
    status read for its category; None where Jira says nothing of it."""
    categories: dict[str, str | None] = {}
    changes: list[tuple[datetime.datetime, str | None]] = []
    start = 0
    while True:
        try:
            page = call("GET", of(key, "changelog"), query={"startAt": start, "maxResults": 100})
        except JiraError:
            return None
        values = page.get("values") if isinstance(page, dict) else None
        if not isinstance(values, list):
            return None
        for entry in values:
            made = moment(entry.get("created")) if isinstance(entry, dict) else None
            if made is None:
                continue
            for change in entry.get("items") or []:
                if not isinstance(change, dict) or change.get("field") != "status":
                    continue
                to = str(change.get("to") or "")
                if to not in categories:
                    try:
                        shown = call(
                            "GET", "/rest/api/3/status/%s" % urllib.parse.quote(to, safe="")
                        )
                    except JiraError:
                        return None
                    categories[to] = ((shown or {}).get("statusCategory") or {}).get("key")
                changes.append((made, categories[to]))
        start += len(values)
        if not values or page.get("isLast", True):
            break
    changes.sort(key=lambda c: c[0])
    then = [category for when, category in changes if when <= since]
    if then and then[-1] == "done":
        return False
    return not any(category == "done" for when, category in changes if when > since)


def in_the_wake(
    checkout: str | None,
    project: str,
    issue: dict[str, Any],
    keep: set[str],
    since: datetime.datetime | None = None,
) -> dict[str, IssueTarget]:
    """The poured root above a closed issue, and the root of the run it was
    poured in, wherever it stands, each closed when that was its last open
    step -- save one to keep open (keepOpen); the keys closed. Given when
    the issue came to be done (since), as a close of one closed already
    gives it, a root done then, or since, and opened again -- on purpose --
    is left as it stands, as is one whose changelog Jira does not give:
    only one that has stood open since before the close, as a close cut
    short leaves it, moved between open statuses or not, is closed in its
    wake."""
    closed: dict[str, IssueTarget] = {}
    todo = [issue]
    while todo:
        at = todo.pop(0)
        for root in above_in_the_wake(checkout, project, at, keep, since, closed):
            closed[root["key"]] = IssueTarget.from_issue(root, project)
            todo.append(root)
        since = None  # what closes in the wake of this close closes now
    return closed


def above_in_the_wake(
    checkout: str | None,
    project: str,
    issue: dict[str, Any],
    keep: set[str],
    since: datetime.datetime | None,
    closed: Mapping[str, IssueTarget],
) -> list[dict[str, Any]]:
    """What in_the_wake closes one level up from an issue: its poured root,
    the root of the run it was poured in, the calling step it was poured
    within, and each calling step that needs it, whose last need it may have
    been, each closed when nothing of it stands open; the records closed.
    One that is the parent as well as one of the others is taken for the
    other."""
    item = record(issue)
    child_native_id = issue.get("id")
    reached = [
        (str(up), parent_only)
        for up, parent_only in ((item.get("parent"), True), (item.get("run"), False))
        if up
    ]
    roots: dict[str, dict[str, Any]] = {}
    parent = reported_holder(issue["fields"].get("parent"))
    for up, must_be_root in reached:
        lookup = parent.issue_id if parent and parent.key == up else up
        if not must_be_root:
            above = verified_run(issue)
            if above and above["fields"]["project"]["key"] != project:
                continue
        else:
            above = fetch_here(lookup, project)
        if above is None or (must_be_root and record(above)["kind"] != "root"):
            continue
        # A key-only parent matching the historical run spelling cannot
        # independently authorize closure of a different Jira issue.
        if (
            must_be_root
            and not parent
            and up == item.get("run")
            and not verified_run(issue, owner=above)
        ):
            continue
        roots[above.get("id") or above["key"]] = above
    # A nested pour adds an outward Blocks link to its caller. Resolve the
    # current endpoint once. The historical within key cannot add a second caller.
    linked_callers: dict[str, Mapping[str, Any]] = {}
    for link in ((issue.get("fields") or {}).get("issuelinks")) or []:
        endpoint = link.get("outwardIssue") or {}
        other = endpoint.get("id") or endpoint.get("key")
        if (link.get("type") or {}).get("name") == "Blocks" and other:
            needing = fetch_here(other, project)
            if needing is not None and record(needing).get("calls"):
                if needing["id"] not in roots:
                    linked_callers[needing["id"]] = link
                roots[needing["id"]] = needing
    shut = []
    for issue in roots.values():
        for _ in range(2):
            root = record(issue)
            if edge := linked_callers.get(issue["id"]):
                if not root.get("calls") or not any(
                    (back.get("type") or {}).get("name") == "Blocks"
                    and (
                        (back.get("inwardIssue") or {}).get("id") == child_native_id
                        if (back.get("inwardIssue") or {}).get("id")
                        else (back.get("inwardIssue") or {}).get("key") == item["id"]
                    )
                    and (not edge.get("id") or back.get("id") == edge["id"])
                    for back in issue["fields"].get("issuelinks") or []
                ):
                    break
            if (
                issue["id"] in keep
                or root["id"] in keep
                or "allocation:" + str(allocation_token(issue)) in keep
                or root["id"] in closed
                or root["kind"] == "guard"
            ):
                break  # one to keep open: nothing closes it in the wake of this close
            changed = moment((issue.get("fields") or {}).get("statuscategorychangedate"))
            if (
                since is not None
                and changed is not None
                and changed > since
                and stood_open_since(root["id"], since) is not True
            ):
                break  # done when the issue was, or since, and opened again: as it stands
            if root["status"] == "closed" or blockers(
                checkout,
                project,
                root["id"],
                root,
                issue,
                True,
                choice_run=bool(
                    ((issue.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")
                ),
            ):
                break
            wrote(checkout, root["id"], root.get("parent"), root.get("run"), root.get("within"))
            target = IssueTarget.from_issue(issue, project)
            try:
                if close_one(target, "every step closed", ObservedParents(checkout), issue):
                    shut.append(target.read())
                break
            except CloseInputsChanged as moved:
                issue = moved.issue
        else:
            raise RunChanged(issue["key"])
    return shut


def close_awaiting_evidence(
    checkout: str | None,
    project: str,
    issue: dict[str, Any],
    observations: ObservedParents,
    aggregates: Mapping[str, IssueTarget] | None = None,
) -> Response | None:
    """Confirm every closure witness against the graph after the last native transition."""
    key = issue["key"]
    requested = record(issue)
    for ident, target in {
        key: IssueTarget.from_issue(issue, project),
        **(aggregates or {}),
    }.items():
        observed = issue if ident == key else target.read(observations)
        if observed["key"] != ident:
            raise RunChanged(ident)
        current = record(observed)
        owner = None
        records: dict[str, Record] = {}
        unavailable: dict[str, dict[str, Any]] = {}
        if current["status"] == "closed" and (
            current["needs"]
            or current.get("ownsRun")
            or current.get("run")
            or choice_ancestors(current)
            or current["kind"] == "root"
            or ((observed.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")
        ):
            own = (observed.get("properties") or {}).get(PROPERTY) or {}
            run = ident
            verified = None
            if own.get("choicesInRun") and (stored := current.get("run")):
                verified = verified_run(observed)
                if verified is None:
                    return {
                        "status": "blocked",
                        "reason": "blocked",
                        "blockedBy": [stored],
                        "closedIds": [],
                        "item": requested,
                        "exitCode": 1,
                        "summary": "Could not verify the run of %s." % ident,
                    }
                run = verified["key"]
            evidence: dict[str, dict[str, Any]] = {}
            records = execution_items(
                checkout,
                project,
                run,
                migrate=False,
                evidence=evidence,
                unavailable=unavailable,
                owner=verified,
            )
            if ident in records and evidence.get(ident, {}).get("id") != target.native_id:
                raise RunChanged(ident)
            if run != ident and run not in records:
                owner = run
            elif ident not in records:
                raise JiraError(404, "%s disappeared during closure verification" % ident)
            else:
                current = records[ident]
                owner = closing_choice_blocker(current, records, check_edges=True)
        if not owner and current["status"] == "closed":
            inactive = {k for k, role in unavailable.items() if choice_inactive(role, records)}
            children = open_children(
                checkout, project, ident, records, (), inactive, True, observed
            )
            owner = next(iter(children), None)
        if (
            owner in (None, ident)
            and current["status"] == "closed"
            and (root := current.get("run"))
            and not ((observed.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")
            and verified_run(observed) is None
        ):
            owner = root
        if ident == key:
            requested = current
        if owner or current["status"] != "closed":
            blocker = owner or ident
            return {
                "status": "blocked",
                "reason": "blocked",
                "blockedBy": [blocker],
                "closedIds": [],
                "item": requested,
                "exitCode": 1,
                "summary": "Jira reports %s as %s. Its closure awaits confirmed completion of %s."
                % (ident, current["status"], blocker),
            }
    return None


@journey("journey.answer-through-the-tracker")
def jira_close(request: Request) -> Response:
    if config() is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    key = request["id"]
    observations = ObservedParents(request.get("root"))
    try:
        issue = fetch_here(key, project, observations)
        if issue is None:
            return {
                "status": "failed",
                "reason": "item-not-found",
                "exitCode": 1,
                "summary": "%s names no issue here." % key,
            }
        issue = IssueTarget.from_issue(issue, project).read(observations)
        keep: set[str] = set()
        for requested in request.get("keepOpen") or []:
            if requested.isdecimal() or requested.startswith("allocation:"):
                keep.add(requested)
                continue
            kept = read_issue(requested)
            keep.add(kept["id"] if kept else requested)
        for _ in range(2):
            try:
                return close_checked_issue(request, project, issue, observations, keep)
            except CloseInputsChanged as moved:
                issue = moved.issue
        raise RunChanged(issue["key"])
    except JiraError as e:
        return failed(e, [("item-not-found", 404)])


def close_checked_issue(
    request: Request,
    project: str,
    issue: dict[str, Any],
    observations: ObservedParents,
    keep: set[str],
) -> Response:
    checkout = request.get("root")
    confirmed = False
    already_closed = False
    try:
        key = issue["key"]  # as Jira gives it, which reads a key in any case
        target = IssueTarget.from_issue(issue, project)
        item = record(issue)
        if item["kind"] == "guard" and item["status"] == "closed":
            return {
                "status": "blocked",
                "reason": "blocked",
                "exitCode": 1,
                "summary": GUARD_HELD % key,
            }
        if item["status"] == "closed":
            confirmed = True
            already_closed = True
            # And what a close cut short left open above it: a root whose
            # last step this was, and that has stood open since, closes now,
            # as it would have then.
            reopen_choice_roots(checkout, project, issue, repair_only=True)
            issue = target.read(observations)
            item = record(issue)
            if item["status"] != "closed":
                return {
                    "status": "blocked",
                    "reason": "blocked",
                    "exitCode": 1,
                    "summary": "Reopened %s: its choice basis changed. Check a fresh choice." % key,
                    "item": item,
                    "closedIds": [],
                }
            waiting = close_awaiting_evidence(checkout, project, issue, observations)
            restore_reason = (
                request.get("restoreCopyReason")
                and item["kind"] == "task"
                and not (item.get("run") or item.get("ownsRun"))
                and request.get("closeReason")
                and not item.get("reason")
            )
            if waiting and not restore_reason:
                return waiting
            if request.get("closeReason") and not item.get("reason"):
                checked = issue
                issue = target.read(observations)
                item = record(issue)
                if item["status"] == "closed" and not item.get("reason"):
                    if close_inputs_changed(checked, issue):
                        raise CloseInputsChanged(issue)
                    body = {"body": adf("closed: %s" % request["closeReason"])}
                    call("POST", of(target.native_id, "comment"), body)
                    issue = target.read(observations)
                    item = record(issue)
                if waiting := close_awaiting_evidence(checkout, project, issue, observations):
                    return waiting
            done_at = moment((issue.get("fields") or {}).get("statuscategorychangedate"))
            after = in_the_wake(checkout, project, issue, keep, done_at)
            final = target.read(observations)
            if waiting := close_awaiting_evidence(checkout, project, final, observations, after):
                return waiting
            return {
                "status": "completed",
                "summary": "%s was closed already." % final["key"]
                + (" Closed %s." % ", ".join(after) if after else ""),
                "item": public_record(final),
                "closedIds": list(after),
                "exitCode": 0,
            }
        # A pour's guard -- one that reads as one, or a key an open issue names
        # as its guard -- closes only where its pour is known to be whole:
        # the pour's own last write again, the way out of a pour cut short at
        # its guard's close.
        namers: list[Record] = []
        blocked = blockers(
            checkout,
            project,
            key,
            item,
            issue,
            namers=namers,
            choice_run=bool(
                ((issue.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")
            ),
        )
        if (
            not whole_by_its_run(item)
            if item["kind"] == "guard"
            else bool(namers) and guarded_still(item, namers)
        ):
            return {
                "status": "blocked",
                "reason": "blocked",
                "exitCode": 1,
                "summary": GUARD_HELD % key,
            }
        if blocked:
            return {
                "status": "blocked",
                "reason": "blocked",
                "blockedBy": blocked,
                "exitCode": 1,
                "summary": "%s is blocked by %s." % (key, ", ".join(blocked)),
            }
        discovery = choice_discovery(project, issue, checkout)
        wrote(checkout, key, item.get("parent"), item.get("run"), item.get("within"))
        if not close_one(target, request.get("closeReason"), observations, issue):
            return {
                "status": "failed",
                "exitCode": 1,
                "summary": "%s has no transition to done in its workflow; it stays %s."
                % (key, item["status"]),
            }
        confirmed = True
        closed_issue = None
        try:
            closed_issue = target.read(observations)
            if item["kind"] != "guard":
                revise(target.native_id)
                closed_issue = target.read(observations)
            reopen_choice_roots(checkout, project, closed_issue, discovery)
        except JiraError as e:
            return failed_write(
                e, key, project, closing=True, observations=observations, target=target
            )
        issue = target.read(observations)
        item = record(issue)
        if item["status"] != "closed":
            return {
                "status": "blocked",
                "reason": "blocked",
                "exitCode": 1,
                "summary": "Reopened %s: its choice basis changed. Check a fresh choice." % key,
                "item": item,
                "closedIds": [],
            }
        after = in_the_wake(checkout, project, issue, keep)
        observed = target.read(observations)
        if waiting := close_awaiting_evidence(checkout, project, observed, observations, after):
            return waiting
        item = public_record(observed)
        closed = [item["id"], *after]
    except JiraError as e:
        if isinstance(e, CloseInputsChanged) and already_closed:
            raise
        if confirmed or e.closed:
            return failed_write(
                e,
                key,
                project,
                closing=True,
                already_closed=already_closed,
                target=target,
                observations=observations,
            )
        if isinstance(e, CloseInputsChanged):
            raise
        return failed(e, [("item-not-found", 404)])
    if item["status"] != "closed":
        return {
            "status": "blocked",
            "reason": "blocked",
            "exitCode": 1,
            "summary": "Reopened %s during close verification; it remains incomplete." % key,
            "item": item,
            "closedIds": [],
        }
    return {
        "status": "completed",
        "summary": "Closed %s." % ", ".join(closed),
        "item": item,
        "closedIds": closed,
        "exitCode": 0,
    }


def public_record(
    issue: dict[str, Any], *, owners: dict[str, dict[str, Any] | None] | None = None
) -> Record:
    """Project a visible choice with the observations and withdrawals held by this home."""
    if ((issue.get("properties") or {}).get(PROPERTY) or {}).get("choice"):
        remember_observation(issue)
        remember_retired_votes(issue)
    item = record(issue)
    own = (issue.get("properties") or {}).get(PROPERTY) or {}
    owner = None
    if item.get("run"):
        # An item's own fields remain readable when its owner is hidden.
        # The full run inventory separately requires verified membership.
        with contextlib.suppress(JiraError):
            if owner := verified_run(issue, owners=owners):
                item["run"] = owner["key"]
    within = item.get("within")
    if within:
        caller_id = own.get("callerId") or (
            (issue.get("properties") or {}).get(ALLOCATION) or {}
        ).get("caller")
        if not caller_id and owner:
            # Earlier creates kept the caller's allocation in its role on the run.
            role = (owner.get("properties") or {}).get(ADDED_ROLE + within)
            if isinstance(role, dict):
                caller_id = role.get("memberId")
        if caller_id:
            item["within"] = caller_id
            # The member still identifies its caller when the caller or link is hidden.
            with contextlib.suppress(JiraError):
                caller = fetch(caller_id)
                if caller and blocking_link_ids(caller, issue["key"], issue["id"]):
                    item["within"] = caller["key"]
    return item


def visible_children(
    checkout: str | None,
    project: str,
    parent: str,
    parent_issue: dict[str, Any] | None,
    run_issue: dict[str, Any] | None = None,
) -> list[Record]:
    """Read the parent's visible children and apply an optional immutable run filter."""
    run = run_issue["key"] if run_issue else None
    observations = ObservedParents(checkout)
    journal_runs: dict[str, str | None] = {}
    recent = written_lately(checkout, run=run, member_runs=journal_runs, observations=observations)
    supplied = parent_issue is not None
    if parent_issue is None:
        parent_issue = fetch(parent) or {}
        parent = parent_issue.get("key", parent)
    rows = search(
        "project = %s AND parent = %s ORDER BY created ASC" % (text(project), text(parent))
    )
    child_runs = {move.address: move.run for move in parent_receipts(parent_issue)}
    candidates = set(child_runs)
    for row in rows:
        candidates.add(row["key"])
        if owner := ((row.get("properties") or {}).get(PROPERTY) or {}).get("run"):
            if isinstance(row.get("id"), str):
                observations.member_runs[row["id"]] = owner
            else:
                child_runs[row["key"]] = owner
    for key, owner in journal_runs.items():
        child_runs.setdefault(key, owner)
    candidates.update(
        key
        for key, hints in recent.items()
        if parent in hints and key.upper().startswith(project.upper() + "-")
    )
    inventory = RunMembership(checkout)
    if run_issue:
        inventory.discover_parents(run_issue)
    elif parent_issue:
        inventory.discover_parents(parent_issue)
        own = (parent_issue.get("properties") or {}).get(PROPERTY) or {}
        containing = own.get("run")
        if containing and containing != parent:
            top = listed_issue(containing, project, visible_only=True)
            if top:
                inventory.discover_parents(top)
    candidates.update(inventory.native_parents)

    def outside_run(key: str, issue_id: str | None) -> bool:
        return bool(
            run
            and key not in inventory.native_parents
            and issue_id is not None
            and issue_id in observations.member_runs
            and observations.member_runs[issue_id] != run
        )

    with observations.batch(share_parent_reads=True):
        if not supplied and parent_issue.get("id"):
            observations.retain(
                parent,
                parent_issue,
                first=bool(candidates)
                or not observations.referenced_parents().isdisjoint((parent, parent_issue["id"])),
            )
        candidates.update(
            key for key in observations.parents if observations.parent_key(key) == parent
        )
        candidates.update(
            key for key, possible in observations.disputed_parents() if possible == parent
        )
        candidates.discard(parent)
        keys = {
            key for _, key, above in current_parents(candidates, observations) if above == parent
        }
        children: dict[str, Record] = {}
        untyped = {observations.current_key(k) for k, owner in child_runs.items() if owner != run}
        for key in sorted({observations.current_key(k) for k in keys}):
            issue_id = observations.issue_ids.get(key)
            if outside_run(key, issue_id):
                continue
            if (
                run
                and key in untyped
                and issue_id not in observations.member_runs
                and key not in inventory.native_parents
            ):
                # Older receipts associate membership with a spelling. Verify
                # its current occupant without requesting its full issue body.
                try:
                    role = call("GET", of(key), query={"fields": "parent", "properties": PROPERTY})
                except JiraError as error:
                    if error.status in (403, 404):
                        continue
                    raise
                if role.get("id") != issue_id:
                    raise RunChanged(parent)
                # A key-only membership may need the creation time from the
                # full child read below to confirm the owner's history.
                meta = (role.get("properties") or {}).get(PROPERTY) or {}
                if meta.get("run") != run and not verified_run(role, run, None, run_issue):
                    continue
            current, confirmed_parent, issue = native_child(key, observations, visible_only=True)
            if issue is None or (issue["fields"].get("project") or {}).get("key") != project:
                continue
            if confirmed_parent != parent:
                continue
            if run is None or verified_run(issue, run, None, run_issue):
                children[current] = public_record(issue)
                if run:
                    children[current]["run"] = run
        return list(children.values())


@journey("journey.answer-through-the-tracker")
def jira_show(request: Request) -> Response:
    if config() is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    key = request["id"]
    try:
        observations = ObservedParents(request.get("root"))
        written_lately(request.get("root"), observations=observations)
        issue: dict[str, Any] | None
        if token := request.get("allocationToken"):
            issue = submitted_allocation(
                project, {"source": key, "token": token}, request.get("allocationNativeId")
            )
            key = issue["key"]
        else:
            issue = fetch_here(key, project)
        if issue is None:
            return {
                "status": "failed",
                "reason": "item-not-found",
                "exitCode": 1,
                "summary": "%s names no issue here." % key,
            }
        observations.retain(key, issue, first=True)
        key = issue["key"]
        endpoints: dict[str, Any] = {}
        if request.get("readRelationshipIds"):
            parent = issue["fields"].get("parent") or {}
            identity = issue["id"]
            parent_id = parent.get("id")
            if not parent_id and observations.parents.get(key) == parent.get("key"):
                parent_id = observations.parent_ids.get(identity)
            if identity in observations.conflicts or (parent.get("key") and not parent_id):
                raise JiraError(409, "Could not verify the native parent of %s." % key)
            if parent:
                endpoints["nativeParentId"] = parent_id
            edges = sorted(
                (link["inwardIssue"]["key"], native_prerequisite(issue, dict(link))["id"])
                for link in issue["fields"].get("issuelinks") or []
                if (link.get("type") or {}).get("name") == "Blocks" and link.get("inwardIssue")
            )
            endpoints["nativeNeedIds"] = [native for _, native in edges]
        item = public_record(issue)
        if item.get("choice") and (
            legacy_choice_entries(issue)
            or migration_epoch(issue)
            or pending_propagations(issue)
            or any(
                entry.get("outcome") and not entry.get("pending") and not entry.get("workBasis")
                for name, entry in (issue.get("properties") or {}).items()
                if name.startswith(CHOICE_WRITE) and isinstance(entry, dict)
            )
        ):
            try:
                item = (
                    choice_items(request.get("root"), project, str(item.get("run") or key)).get(key)
                    or item
                )
            except JiraError as error:
                if error.status != 403 and not isinstance(error, IncompleteRun):
                    raise
                # The native item was read. A hidden proof cannot authorize its choice.
                item["evidencePending"] = True
        if request.get("readRelationshipIds") and (
            item.get("needs") != [display for display, _ in edges]
            or item.get("parent") != parent.get("key")
        ):
            raise RunChanged(key)
        children = visible_children(request.get("root"), project, key, issue)
        children.sort(key=lambda c: (c["createdAt"] or "", c["id"]))
    except JiraError as e:
        return failed(e, [("item-not-found", 404)])
    return {
        "status": "completed",
        "summary": "Showed %s." % key,
        **endpoints,
        "nativeId": issue["id"],
        **({"allocationToken": token} if (token := allocation_token(issue)) else {}),
        "item": item,
        "children": children,
        "exitCode": 0,
    }


@journey("journey.answer-through-the-tracker")
def jira_list(request: Request) -> Response:
    if config() is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    return list_in_project(request, project)


def list_in_project(request: Request, project: str, *, retry: bool = True) -> Response:
    context: dict[str, Any] = {}
    run = request.get("run")
    under = request.get("parent")
    whole_run = bool(
        run and request.get("scope") == "all" and not under and not request.get("limit")
    )
    try:
        observations = ObservedParents(request.get("root")) if run else None
        root_issue = (
            listed_issue(run, project, visible_only=False, observations=observations)
            if run
            else None
        )
        if run and root_issue is None:
            raise JiraError(404, "Run %s could not be read with its members." % run)
        observed_root = root_issue
        if root_issue is not None:
            run = root_issue["key"]
        if run == "":
            items = []
        elif under:
            items = visible_children(request.get("root"), project, under, None, root_issue)
        elif root_issue is not None and poured_root_metadata(root_issue).get("choicesInRun"):
            evidence: dict[str, dict[str, Any]] = {}
            records = choice_items(
                request.get("root"),
                project,
                run,
                owner_id=root_issue["id"] if request.get("run") == root_issue["id"] else None,
                evidence=evidence if whole_run else None,
                confirm=whole_run,
                require_members=True,
            )
            listed_root = records.get(root_issue["key"])
            if listed_root is None:
                raise JiraError(404, "Run %s could not be read with its members." % run)
            if whole_run:
                # This is the root used for these members, including evidence
                # that the lookup itself recorded or migrated.
                observed_root = evidence[root_issue["key"]]
            # An explicit run listing promises every recorded member, including
            # archived alternatives. Execution only requires the selected work.
            unread = next(
                (
                    key
                    for key in sorted(poured_members(observed_root or root_issue))
                    if key not in records
                ),
                None,
            )
            if unread:
                raise IncompleteRun(root_issue["key"], unread)
            items = [i for i in records.values() if i.get("run") == run]
            if whole_run:
                context["runRoot"] = listed_root
                context["choiceContext"] = [
                    i for k, i in records.items() if k != run and i.get("run") != run
                ]
        elif run is not None and root_issue is not None:
            if whole_run and unfinished_flat_inventory(root_issue):
                raise JiraError(
                    409,
                    "Run %s has an unfinished flat pour. Its original step inventory is incomplete."
                    % run,
                )
            migration = bool(whole_run and request.get("migrationInventory"))
            gone = frozenset(request.get("sourceGoneIds") or []) if migration else frozenset()
            members = discovered_members(
                request.get("root"),
                project,
                root_issue,
                gone,
                migration=migration,
                require_complete=whole_run,
            )
            native: dict[str, list[str]] = {}
            if whole_run:
                parents = {run, *members}
                if not migration:
                    native = native_completion_children(
                        request.get("root"),
                        parents,
                        {run: root_issue, **members},
                        descendants=False,
                    )
                # The second search brackets the first collection. A new member
                # can appear without changing any of the issues already collected.
                confirmed = discovered_members(
                    request.get("root"),
                    project,
                    root_issue,
                    gone,
                    migration=migration,
                    require_complete=whole_run,
                )
                if confirmed != members or (
                    not migration
                    and native
                    != native_completion_children(
                        request.get("root"),
                        parents,
                        {run: root_issue, **confirmed},
                        descendants=False,
                    )
                ):
                    raise RunChanged(run)
                context["runRoot"] = record(root_issue)
                if run in native:
                    context["runRoot"]["nativeChildren"] = native[run]
            items = [dict(public_record(issue), run=run) for issue in members.values()]
            for item in items:
                if item["id"] in native:
                    item["nativeChildren"] = native[item["id"]]
        else:
            sources = as_they_stand(
                request.get("root"),
                project,
                search("project = %s ORDER BY created ASC" % text(project)),
                visible_only=True,
            )
            if any(
                ((i.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")
                for i in sources
            ):
                raw: dict[str, dict[str, Any]] = {}
                all_records = choice_items(request.get("root"), project, evidence=raw)
                items = [
                    i
                    for key, i in all_records.items()
                    if raw[key]["fields"]["project"]["key"] == project
                ]
            else:
                owners: dict[str, dict[str, Any] | None] = {}
                items = [
                    public_record(whole, owners=owners)
                    for whole in full_project_rows(request.get("root"), project, sources).values()
                ]
        if whole_run and root_issue is not None:
            # Jira reads issues separately. Bracket the member reads with exact
            # root reads so a deleted or edited root cannot authorize this result.
            final = listed_issue(
                root_issue["key"], project, visible_only=False, observations=observations
            )
            if final is None:
                raise JiraError(404, "Run %s disappeared while reading its members." % run)
            if final != observed_root and (context.get("runRoot") or {}).get("choice"):
                # A read-only home can hold observations that Jira has yet
                # to accept. Compare both reads with that same local evidence.
                remember_observation(final)
                remember_retired_votes(final)
            if (
                final != observed_root
                or final["fields"] != root_issue["fields"]
                or (final.get("properties") or {}).get(PROPERTY)
                != (root_issue.get("properties") or {}).get(PROPERTY)
            ):
                raise RunChanged(str(run))
            if "runRoot" not in context:
                context["runRoot"] = record(final)
    except RunChanged as e:
        if retry:
            return list_in_project(request, project, retry=False)
        return failed(e)
    except JiraError as e:
        return failed(e)
    if request.get("scope") != "all":
        items = [i for i in items if i["status"] != "closed"]
    items.sort(key=lambda i: (i["status"] == "closed", i["createdAt"] or "", i["id"]))
    if request.get("limit"):
        items = items[: int(request["limit"])]
    return {
        "status": "completed",
        "summary": "%d items." % len(items),
        **context,
        "items": items,
        "exitCode": 0,
    }


def discard_property(key: str, name: str) -> None:
    try:
        call("DELETE", of(key, "properties", name))
    except JiraError as error:
        if error.status != 404:
            raise


def parent_lease_prefix(root: str | None, child: str) -> str:
    journal, cfg = lately(root), config()
    if journal is None or cfg is None:
        raise JiraError(0, "The Jira workspace for the proposed parent could not be read.")
    return os.path.join(
        os.path.dirname(journal),
        "jira-parent-" + hashlib.sha256(json.dumps([cfg[0], child]).encode()).hexdigest() + "-",
    )


def matches_move_parent(current: Mapping[str, Any], receipt: Mapping[str, Any]) -> bool:
    """Confirm the parent on the child against the destination chosen for this move."""
    actual = (current.get("fields") or {}).get("parent") or {}
    if not actual.get("key"):
        return False
    if native := receipt.get("parentId"):
        if actual.get("id"):
            return bool(actual["id"] == native)
        return bool(held(native)["key"] == actual["key"])
    return bool(actual["key"] == receipt.get("parent"))


def retire_previous_parents(
    current: dict[str, Any], previous: str | None, previous_ticket: str | None
) -> None:
    """An acknowledged ticket is immutable. Only the current parent can still own it."""
    child = current["key"]
    parent = ((current.get("fields") or {}).get("parent") or {}).get("key")
    properties = current.get("properties") or {}
    for name, receipt in properties.items():
        if not name.startswith(PARENT_APPLIED) or not isinstance(receipt, dict):
            continue
        ticket = name[len(PARENT_APPLIED) :]
        old_parent = receipt.get("parentId") or receipt.get("parent")
        if old_parent and (
            properties.get(PARENT_CURRENT) != ticket or not matches_move_parent(current, receipt)
        ):
            # A delayed acknowledgement can arrive even after deletion. Retire
            # the unique ticket independently of the mutable destination receipt.
            call("PUT", of(old_parent, "properties", PARENT_CANCELLED + ticket), True)
            discard_property(
                old_parent, PARENT_CANDIDATE + (receipt.get("childId") or child) + "." + ticket
            )
            discard_property(current["id"], name)
    if previous and not previous_ticket and previous != parent:
        # Older versions left an unsuffixed property after a successful move.
        discard_property(previous, PARENT_CANDIDATE + child)


def finish_parent_move(
    child: str, ticket: str, move: dict[str, Any], path: str, current: dict[str, Any] | None = None
) -> None:
    """Publish the current parent and retire superseded, acknowledged tickets."""
    parent = move.get("parentId") or move["parent"]
    reference = move["childId"] if move.get("parentId") else child
    prop = PARENT_CANDIDATE + reference + "." + ticket
    if move.get("phase") == "prepared":
        # No native move is outstanding. Rejection is sufficient evidence
        # even when the child cannot be read.
        call("PUT", of(parent, "properties", PARENT_CANCELLED + ticket), True)
        discard_property(parent, prop)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        return
    if current is None:
        current = held(move.get("childId") or child)
    properties = current.get("properties") or {}
    if not properties.get(PARENT_APPLIED + ticket):
        if move.get("phase") not in ("prepared", "accepted", "acknowledged"):
            return  # Jira can still apply this submitted or legacy unknown write.
        # A later move may already have retired our child-side acknowledgement.
        call("PUT", of(parent, "properties", PARENT_CANCELLED + ticket), True)
    if properties.get(PARENT_APPLIED + ticket):
        if properties.get(PARENT_CURRENT) == ticket and matches_move_parent(current, move):
            if move.get("phase") != "acknowledged":
                receipt = moved_child_receipt(current)
                call("PUT", of(parent, "properties", prop), receipt)
            # A move away could have retired our marker before the PUT above.
            # Its own move back to this destination has a distinct marker.
            current = held(move.get("childId") or child)
        retire_previous_parents(current, move.get("previous"), move.get("previousTicket"))
    if (current.get("properties") or {}).get(PARENT_CURRENT) != ticket or not matches_move_parent(
        current, move
    ):
        discard_property(parent, prop)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def recover_parent_moves(root: str | None, child: str, native_id: str | None = None) -> None:
    """Recover old key-named tickets and the verified child's native-ID tickets."""
    if native_id is None and (current := fetch(child)) is not None:
        native_id = current["id"]
    for name in dict.fromkeys((child, native_id)):
        if name is None:
            continue
        prefix = parent_lease_prefix(root, name)
        for path in glob.iglob(glob.escape(prefix) + "*.lock"):
            ticket = path[len(prefix) : -5]
            if not re.fullmatch("[a-f0-9]{32}", ticket):
                continue
            try:
                fp = open(path, "r+b")
            except FileNotFoundError:
                continue
            with fp:
                try:
                    fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                if not os.path.exists(path):
                    continue
                data = fp.read()
                if data:
                    finish_parent_move(child, ticket, json.loads(data), path)


def assignee_refused(error: JiraError, fields: dict[str, Any]) -> bool:
    return (
        "assignee" in fields
        and error.status in (400, 404)
        and (error.status == 404 or "assig" in error.text.lower() or "user" in error.text.lower())
    )


def reconfirm_replacements(
    issue: dict[str, Any], project: str, deleted: Iterable[str]
) -> list[str]:
    """Confirm explicitly deleted predecessors against the live mapped member."""
    own = (issue.get("properties") or {}).get(PROPERTY) or {}
    root = fetch_here(own["run"], project) if own.get("run") else None
    if root is None:
        return []
    key = issue["key"]
    props = root.get("properties") or {}
    markers = {
        name[len(REPLACED_MEMBER) :]: value
        for name, value in props.items()
        if name.startswith(REPLACED_MEMBER)
        and isinstance(value, dict)
        and isinstance(value.get("replacement"), str)
        and value["replacement"]
    }
    requested = set(deleted)

    def path_to_current(start: str, stop: str | None, *, recorded_only: bool = False) -> list[str]:
        path = [start]
        seen = {start}
        while path[-1] != stop and (marker := markers.get(path[-1])):
            if recorded_only and not marker.get("recorded"):
                break
            following = marker["replacement"]
            if following in seen:
                raise JiraError(
                    409, "Run %s records a replacement cycle at %s." % (root["key"], following)
                )
            path.append(following)
            seen.add(following)
        return path

    # A marker on this root may describe some other mapped copy. Only a
    # path ending at this exact issue can testify to its predecessors.
    confirmed: set[str] = set()
    predecessors: dict[str, list[str]] = {}
    for old, marker in markers.items():
        predecessors.setdefault(marker["replacement"], []).append(old)
    reachable = {key}
    todo = [key]
    while todo:
        for old in predecessors.get(todo.pop(), ()):
            if old not in reachable:
                reachable.add(old)
                todo.append(old)
    for old in sorted(requested & (reachable - {key})):
        confirmed.update(path_to_current(old, key)[:-1])
    if not confirmed:
        return []
    new_role = props.get(ADDED_ROLE + key)
    if not isinstance(new_role, dict) or not verified_run(issue, root["key"], new_role, root):
        raise JiraError(409, "Run %s cannot confirm its live replacement %s." % (root["key"], key))
    changes = []
    for old in sorted(confirmed):
        marker = markers[old]
        previous = props.get(ADDED_ROLE + old)
        if not isinstance(previous, dict):
            raise JiraError(409, "Run %s has no recorded membership for %s." % (root["key"], old))
        role = member_role(previous)
        if caller := role.get("within"):
            role["within"] = path_to_current(caller, own.get("within"), recorded_only=True)[-1]
        if old not in requested and not marker.get("recorded"):
            raise JiraError(409, "Confirm deletion of intermediate replacement %s too." % old)
        if role != member_role(own) or not old.startswith(project + "-") or fetch(old) is not None:
            raise JiraError(409, "Cannot confirm %s as a deleted predecessor of %s." % (old, key))
        if not marker.get("recorded"):
            changes.append({"key": REPLACED_MEMBER + old, "value": dict(marker, recorded=True)})
    if changes:
        call("PUT", of(root["id"]), {"properties": changes})
    return sorted(confirmed & requested)


@journey("journey.answer-through-the-tracker")
def jira_update(request: Request) -> Response:
    if request.get("status") == "closed":
        return {
            "status": "failed",
            "reason": "close-through-update",
            "exitCode": 1,
            "summary": "Closing is close-item's, with a reason.",
        }
    if request.get("status") is not None and request["status"] not in (
        "open",
        "in_progress",
        "blocked",
    ):
        return {
            "status": "failed",
            "reason": "bad-status",
            "exitCode": 1,
            "summary": "%s is not a status here." % request["status"],
        }
    if request.get("priority") is not None and not 0 <= int(request["priority"]) <= 4:
        return {
            "status": "failed",
            "exitCode": 1,
            "summary": "A priority is 0 to 4, 0 the highest: %d." % int(request["priority"]),
        }
    request = dict(request, parent=request.get("parent") or None)  # empty is none given
    if request["parent"] and request.get("dropParent"):
        return {
            "status": "failed",
            "exitCode": 1,
            "summary": "A parent given and taken off at once: give one or the other.",
        }
    if config() is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    key = request["id"]
    confirmed = False
    try:
        issue = fetch_here(key, project)
        if issue is None:
            return {
                "status": "failed",
                "reason": "item-not-found",
                "exitCode": 1,
                "summary": "%s names no issue here." % key,
            }
        target = IssueTarget.from_issue(issue, project)
        key = target.key
        if request.get("reconfirmDeletedIds"):
            if any(
                request.get(k) is not None
                for k in (
                    "title",
                    "status",
                    "priority",
                    "assignee",
                    "parent",
                    "dropParent",
                    "dropNeeds",
                )
            ):
                raise JiraError(400, "Reconfirm deleted memberships in a separate update.")
            confirmed_ids = reconfirm_replacements(issue, project, request["reconfirmDeletedIds"])
            return {
                "status": "completed",
                "summary": "Checked replacement membership for %s." % key,
                "confirmedDeletedIds": confirmed_ids,
                "item": public_record(issue),
                "exitCode": 0,
            }
        drop = {str(n).upper() for n in request.get("dropNeeds") or []}
        if record(issue)["kind"] == "guard":
            return {"status": "failed", "exitCode": 1, "summary": GUARD_HELD % key}
        if request.get("parent") or request.get("dropParent"):
            recover_parent_moves(request.get("root"), key, target.native_id)
        native_drops = {}
        for need in sorted(drop):
            held_need = fetch(need)
            if held_need is not None and held_need["id"] == need:
                drop.discard(need)
                need = held_need["key"]
                drop.add(need)
                native_drops[need] = held_need["id"]
            if held_need is not None and record(held_need).get("within") == key:
                return {"status": "failed", "exitCode": 1, "summary": CALL_NEED_HELD % (key, need)}
        parent_target = None
        if request.get("parent"):
            above = fetch_here(request["parent"], project)
            if above is None:
                return {
                    "status": "failed",
                    "reason": "item-not-found",
                    "exitCode": 1,
                    "summary": "%s names no issue here." % request["parent"],
                }
            parent_target = IssueTarget.from_issue(above, project)
            request = dict(request, parent=parent_target.key)
            # A parent that waits on the issue to close, as add-need refuses
            # such a need -- the needs given to take off left out of it.
            if above["key"] == key or reaches(
                request.get("root"), project, key, above["key"], drop
            ):
                return {
                    "status": "failed",
                    "reason": "cycle",
                    "exitCode": 1,
                    "summary": "%s cannot stand under %s, which waits on it to close, so "
                    "neither could close." % (key, above["key"])
                    if above["key"] != key
                    else "%s cannot stand under %s: an issue cannot wait on itself."
                    % (key, above["key"]),
                }
        was = record(issue)
        # What Jira can be asked before anything is written, asked first: the
        # way to the status, so that a workflow with no way there leaves it
        # all as it was. Jira writes an issue in parts, one request each.
        wanted = request.get("status")
        category = {"open": "new", "blocked": "new", "in_progress": "indeterminate"}.get(
            wanted or ""
        )
        status = (issue.get("fields") or {}).get("status") or {}
        way = None
        transition_fields: set[str] = set()
        required_fields: set[str] = set()
        if category and (status.get("statusCategory") or {}).get("key") != category:
            way = way_to(target.native_id, category, transition_fields, required_fields)
            if way is None:
                return {
                    "status": "failed",
                    "reason": "bad-status",
                    "exitCode": 1,
                    "summary": "%s has no transition to %s in its workflow." % (key, wanted),
                }
        discovery = choice_discovery(project, issue, request.get("root"))
        wrote(request.get("root"), key, request.get("parent") or was.get("parent"), was.get("run"))
        now = issue.get("fields") or {}
        edit_property: list[dict[str, Any]] = [
            {"key": "dotdiw.revision", "value": {"value": os.urandom(16).hex(), "workBasis": True}}
        ]
        fields: dict[str, Any] = {}
        if request.get("assignee"):
            who = myself().get("accountId") if request["assignee"] == "me" else request["assignee"]
            if who != (now.get("assignee") or {}).get("accountId") or (
                way is not None and "assignee" in transition_fields
            ):
                fields["assignee"] = {"accountId": who}
        if request.get("title") is not None and (
            request["title"] != was.get("title")
            or (way is not None and "summary" in transition_fields)
        ):
            fields["summary"] = request["title"]
        if request.get("priority") is not None and (
            request["priority"] != was.get("priority")
            or (way is not None and "priority" in transition_fields)
        ):
            fields["priority"] = {"name": PRIORITIES[int(request["priority"])]}
        parent = str(request.get("parent") or "")
        moving = bool(
            parent
            and (
                parent != was.get("parent")
                or (
                    parent_target
                    and (now.get("parent") or {}).get("id") not in (None, parent_target.native_id)
                )
                or (way is not None and "parent" in transition_fields)
            )
        )
        if moving or (parent and way is not None and "parent" in transition_fields):
            assert parent_target is not None
            fields["parent"] = {"id": parent_target.native_id}
        elif request.get("dropParent") and was.get("parent"):
            fields["parent"] = None
        labels = list(now.get("labels") or [])
        if wanted is not None:
            labels = [label for label in labels if label != "blocked"]
            if wanted == "blocked":
                labels.append("blocked")
            if labels != (now.get("labels") or []):
                fields["labels"] = labels

        needs_removed: set[str] = set()
        removed_needs: list[str] = []

        def remove_requested_needs(selected: set[str] | None = None) -> None:
            nonlocal confirmed
            taking = (drop if selected is None else selected) - needs_removed
            if not taking:
                return
            # Each need given to take off, its link deleted: the issue waits on
            # it no more.
            receipted: set[str] = set()
            by_native = {native_drops[key]: key for key in taking if key in native_drops}
            for link in now.get("issuelinks") or []:
                inward = link.get("inwardIssue") or {}
                if not inward or (link.get("type") or {}).get("name") != "Blocks":
                    continue
                other = str(inward.get("key") or "").upper()
                if by_native:
                    native = native_prerequisite(issue, link)["id"]
                    if native in by_native:
                        other = by_native[native]
                    elif other in native_drops:
                        continue
                if other in taking:
                    remove_link(target.native_id, str(link["id"]))
                    removed_needs.append(other)
                    confirmed = True
                    wrote(
                        request.get("root"),
                        key,
                        was.get("parent"),
                        was.get("run"),
                        edge=(other, False),
                    )
                    receipted.add(other)
            for other in sorted(taking - receipted):
                wrote(
                    request.get("root"), key, was.get("parent"), was.get("run"), edge=(other, False)
                )
            needs_removed.update(taking)

        locks = contextlib.ExitStack()
        ticket = ""
        path = ""
        parent_id = parent_target.native_id if parent_target else ""
        move = {
            "childId": target.native_id,
            "parent": parent,
            "parentId": parent_id,
            "phase": "prepared",
            "previous": was.get("parent"),
            "previousTicket": (issue.get("properties") or {}).get(PARENT_CURRENT),
        }
        parent_receipt = moved_child_receipt(issue) if moving else {}
        parent_uncertain = False

        def move_blocked(removed: Iterable[str] = ()) -> bool:
            assert parent_target is not None
            return reaches(
                request.get("root"),
                project,
                target.read()["key"],
                parent_target.read()["key"],
                removed,
            )

        try:
            if moving:
                ticket = os.urandom(16).hex()
                path = parent_lease_prefix(request.get("root"), target.native_id) + ticket + ".lock"
                # Publish only after taking the lease and recording the destination.
                # Other requests may recover it as soon as this writer exits.
                os.makedirs(os.path.dirname(path), exist_ok=True)
                fp = locks.enter_context(open(path, "x+b"))
                fcntl.flock(fp, fcntl.LOCK_EX)
                fp.write(json.dumps(move).encode())
                fp.flush()
                os.fsync(fp.fileno())
                call(
                    "PUT",
                    of(
                        parent_id,
                        "properties",
                        PARENT_CANDIDATE + target.native_id + "." + ticket,
                    ),
                    dict(parent_receipt, pending=True),
                )
                edit_property.extend(
                    [
                        {
                            "key": PARENT_APPLIED + ticket,
                            "value": {
                                "parent": parent,
                                "parentId": parent_id,
                                "childId": target.native_id,
                            },
                        },
                        {"key": PARENT_CURRENT, "value": ticket},
                    ]
                )

            def parent_phase(phase: str) -> None:
                nonlocal parent_uncertain
                if ticket:
                    if phase == "submitted":
                        # Publish the uncertainty before sending the native mutation.
                        # A rejected or lost reservation write has sent no move.
                        try:
                            call(
                                "PUT",
                                of(
                                    parent_id,
                                    "properties",
                                    PARENT_CANDIDATE + target.native_id + "." + ticket,
                                ),
                                dict(parent_receipt, pending=True, submitted=True),
                            )
                        except JiraError:
                            parent_uncertain = False
                            raise
                    move["phase"] = phase
                    fp.seek(0)
                    fp.write(json.dumps(move).encode())
                    fp.truncate()
                    fp.flush()
                    os.fsync(fp.fileno())

            def acknowledge_parent() -> None:
                parent_phase("accepted")
                call(
                    "PUT",
                    of(
                        parent_id,
                        "properties",
                        PARENT_CANDIDATE + target.native_id + "." + ticket,
                    ),
                    parent_receipt,
                )
                parent_phase("acknowledged")

            if moving and move_blocked(drop):
                return {
                    "status": "failed",
                    "reason": "cycle",
                    "exitCode": 1,
                    "summary": "%s under %s would close a concurrent dependency cycle."
                    % (key, parent),
                }

            # A site can require a parent even when it accepts a parent clear.
            # Confirm the detach before asking it to make any other edits.
            if "parent" in fields and fields["parent"] is None:
                try:
                    call(
                        "PUT",
                        of(target.native_id),
                        {"fields": {"parent": None}, "properties": edit_property},
                    )
                except JiraError as e:
                    if e.status != 400:
                        raise
                    return {
                        "status": "failed",
                        "reason": "unsupported",
                        "exitCode": 1,
                        "summary": "Jira would not take %s from under %s: %s"
                        % (key, was["parent"], e.text),
                    }
                confirmed = True
                detached = target.read()
                kept = record(detached).get("parent")
                if kept:
                    reopen_choice_roots(
                        request.get("root"), project, detached, discovery, repair_only=True
                    )
                    return {
                        "status": "failed",
                        "reason": "unsupported",
                        "exitCode": 1,
                        "summary": "Jira kept %s under %s." % (key, kept),
                    }
                retire_previous_parents(detached, was.get("parent"), move["previousTicket"])
                del fields["parent"]

            if (
                way is not None
                and moving
                and drop
                and "parent" in required_fields
                and move_blocked()
            ):
                # Only an edge on a path to the required parent must go before
                # the transition. Unrelated removals wait for its acknowledgement.
                conflicts = {
                    need
                    for need in drop & set(was["needs"])
                    if reaches(request.get("root"), project, need, parent)
                }
                remove_requested_needs(conflicts)
                if move_blocked():
                    raise JiraError(
                        0, "Saved dependency removals; the requested parent still closes a cycle."
                    )
            if way is not None:
                transition: dict[str, Any] = {
                    "transition": {"id": way},
                    "properties": edit_property[:1],
                }
                on_screen = {k: v for k, v in fields.items() if k in transition_fields}
                if moving and "parent" not in required_fields and move_blocked():
                    # An optional unsafe parent waits until the successful
                    # transition and its requested dependency removals.
                    on_screen.pop("parent", None)
                if on_screen:
                    transition["fields"] = on_screen
                if "parent" in on_screen:
                    transition["properties"] = edit_property
                    parent_uncertain = True
                    parent_phase("submitted")
                try:
                    call(
                        "POST",
                        of(target.native_id, "transitions"),
                        transition,
                    )
                except JiraError as e:
                    if "parent" in on_screen and 400 <= e.status < 500:
                        parent_uncertain = False
                        parent_phase("prepared")
                    if not confirmed and assignee_refused(e, on_screen):
                        return failed(e, [("assignee-not-found", e.status)])
                    if e.status != 400 or confirmed:
                        raise
                    return {
                        "status": "failed",
                        "reason": "bad-status",
                        "exitCode": 1,
                        "summary": "Jira refused %s the way to %s: %s" % (key, wanted, e.text),
                    }
                confirmed = True
                parent_uncertain = False
                if "parent" in on_screen and moving:
                    acknowledge_parent()
                fields = {k: v for k, v in fields.items() if k not in on_screen}
            if moving and drop:
                remove_requested_needs()
                if move_blocked():
                    if confirmed:
                        raise JiraError(
                            0,
                            "Saved the dependency edit. Moving %s under %s would close a cycle."
                            % (key, parent),
                        )
                    return {
                        "status": "failed",
                        "reason": "cycle",
                        "exitCode": 1,
                        "summary": "Moving %s under %s would close a cycle." % (key, parent),
                    }
            if fields:
                parent_uncertain = "parent" in fields
                if parent_uncertain:
                    parent_phase("submitted")
                try:
                    call(
                        "PUT",
                        of(target.native_id),
                        {
                            "fields": fields,
                            "properties": edit_property if parent_uncertain else edit_property[:1],
                        },
                    )
                except JiraError as e:
                    if "parent" in fields and 400 <= e.status < 500:
                        parent_uncertain = False
                        parent_phase("prepared")
                    if confirmed:
                        raise
                    if assignee_refused(e, fields):
                        return failed(e, [("assignee-not-found", e.status)])
                    raise
                confirmed = True
                if parent_uncertain:
                    acknowledge_parent()
                parent_uncertain = False
        finally:
            try:
                if ticket and move["phase"] == "prepared":
                    finish_parent_move(key, ticket, move, path)
                elif ticket:
                    current = target.read()
                    applied = (current.get("properties") or {}).get(PARENT_APPLIED + ticket)
                    if applied:
                        confirmed = True
                    if applied or not parent_uncertain:
                        finish_parent_move(key, ticket, move, path, current)
            finally:
                locks.close()
        changed_issue = None
        if not moving:
            remove_requested_needs()
        # A definite native refusal above must not retire the accepted
        # basis. Advance the receipt only after the requested writes succeed.
        parents = ObservedParents(request.get("root"))
        parent_edit = "parent" in request or request.get("dropParent")
        if parent_edit:
            written_lately(request.get("root"), observations=parents)
        changed_issue = target.read()
        if (
            parent_target is not None
            and (
                not ticket or (changed_issue.get("properties") or {}).get(PARENT_CURRENT) == ticket
            )
            and not matches_move_parent(changed_issue, move)
        ):
            raise JiraError(
                409,
                "Jira did not confirm the requested parent %s (ID %s) on %s."
                % (parent, parent_target.native_id, changed_issue["key"]),
            )
        if parent_edit:
            parents.retain(changed_issue["key"], changed_issue, first=True)
        reopen_choice_roots(
            request.get("root"), project, changed_issue, discovery, repair_only=True
        )
        item = (
            public_record(target.read())
            if (((changed_issue.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun"))
            else public_record(changed_issue)
        )
        if wanted and item["status"] != wanted:
            return {
                "status": "failed",
                "reason": "bad-status",
                "exitCode": 1,
                "summary": "%s stayed %s, not %s." % (key, item["status"], wanted),
            }
    except (JiraError, OSError, ValueError) as error:
        failure = (
            error
            if isinstance(error, JiraError)
            else JiraError(0, "Could not maintain the parent reservation: %s" % error)
        )
        if confirmed:
            if removed_needs:
                failure = JiraError(
                    failure.status,
                    failure.text
                    + ". Removed dependencies of %s: %s." % (key, ", ".join(removed_needs)),
                )
            try:
                reopen_choice_roots(
                    request.get("root"), project, target.read(), discovery, repair_only=True
                )
            except JiraError as repair:
                failure = JiraError(
                    failure.status, failure.text + ". Choice repair: " + failed(repair)["summary"]
                )
            return failed_write(failure, key, project, target=target)
        return failed(failure, [("item-not-found", 404)])
    if "parent" in request or request.get("dropParent"):
        wrote(
            request.get("root"),
            item["id"],
            item.get("parent"),
            item.get("run"),
            item.get("within"),
            parent_confirmed=True,
            issue_id=issue.get("id"),
        )
    return {
        "status": "completed",
        "summary": "Updated %s." % item["id"],
        "item": item,
        "exitCode": 0,
    }


@journey("journey.answer-through-the-tracker")
def jira_record_values(request: Request) -> Response:
    """operation.record-values: the values given, kept whole in one issue
    property named after every write the issue holds, so that a write is
    there whole or not at all and is read after them: a write cut short
    reads as it was, writers of the same labels at once leave one write
    whole, and a writer of other labels keeps what it recorded. Values more
    than one property holds are kept in as few as hold them, a text longer
    than one holds cut in pieces, each named after the one before and all
    one write (keep_values), read whole or not at all."""
    if config() is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    key = request["id"]
    try:
        issue = fetch_here(key, project)
        if issue is None:
            return {
                "status": "failed",
                "reason": "item-not-found",
                "exitCode": 1,
                "summary": "%s names no issue here." % key,
            }
        target = IssueTarget.from_issue(issue, project)
        properties = dict(issue.get("properties") or {})
        own = properties.get(PROPERTY) or {}
        values = list(request["values"])
        previous = {v["label"]: v["text"] for v in written(properties)}
        updated = dict(previous)
        for value in values:
            if value["text"]:
                updated[value["label"]] = value["text"]
            else:
                updated.pop(value["label"], None)
        changed = list(updated.items()) != list(previous.items())
        if changed and not (own.get("step") or own.get("values")):
            # Its own property says it holds values, so that a search's
            # issue is read again whole (full), and its values come with it.
            call("PUT", target.path("properties", PROPERTY), dict(own, values=True))
        if changed:
            keep_values(target, values, properties)
    except JiraError as e:
        return failed(e, [("item-not-found", 404)])
    try:
        issue = target.read()
        repaired = reopen_choice_roots(request.get("root"), project, issue, repair_only=not changed)
        if not repaired:
            raise JiraError(409, "The claim still awaits repair of its choice work.")
        if own.get("choicesInRun"):
            issue = target.read()
    except JiraError as e:
        answer = failed_write(e, issue["key"], project, target=target)
        answer["summary"] = "Recorded values on %s, but could not finish verifying the run: %s" % (
            issue["key"],
            e.text,
        )
        return answer
    count = len(request["values"])
    return {
        "status": "completed",
        "summary": "Recorded %d value%s on %s." % (count, "" if count == 1 else "s", issue["key"]),
        "item": public_record(issue),
        "exitCode": 0,
    }


@journey("journey.answer-through-the-tracker")
def jira_record_choice(request: Request) -> Response:
    """Append a pending choice, reopen its work, then publish that same property."""
    if config() is None:
        return dict(NOT_CONFIGURED)
    checkout = request.get("root")
    project, refused = opened(checkout)
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    key = request["id"]
    started: str | None = None

    def refuse(reason: str, summary: str) -> Response:
        return {"status": "failed", "reason": reason, "summary": summary, "exitCode": 1}

    try:
        issue = fetch_here(key, project)
        if issue is None:
            return refuse("item-not-found", "%s names no issue here." % key)
        target = IssueTarget.from_issue(issue, project)
        key = target.key
        item = record(issue)
        evidence: dict[str, dict[str, Any]] = {}
        scope = key
        scope_owner = issue
        if item.get("run"):
            owner = verified_run(issue)
            if owner is None:
                return refuse("choice-waiting", "Could not verify the run of %s." % key)
            scope = owner["key"]
            scope_owner = owner

        def checked_records(*, migrate: bool = True) -> dict[str, Record]:
            evidence.clear()
            records = execution_items(
                checkout, project, scope, owner=scope_owner, evidence=evidence, migrate=migrate
            )
            if (
                evidence.get(key, {}).get("id") != target.native_id
                or evidence.get(scope, {}).get("id") != scope_owner["id"]
            ):
                raise RunChanged(key)
            return records

        every = checked_records()
        item = every[key]
        accepted_bases: set[str] = set()
        view = choice_in_records(item, every, accepted=accepted_bases)
        if view is None:
            return refuse("no-choice", "%s has no choice." % key)
        if not request.get("reopen"):
            recovered = False
            for source in choice_inputs(key, view, every).intersection(evidence):
                if absent_proposal(evidence[source], every[source]):
                    recovered |= recover_need_proposals(
                        checkout, source, evidence[source], before_submission=True
                    )
            if recovered:
                every = checked_records()
                item = every[key]
                accepted_bases = set()
                view = choice_in_records(item, every, accepted=accepted_bases)
                if view is None:
                    return refuse("no-choice", "%s has no choice." % key)
        if any(key in p["holds"] for p in pours_held(every).values()):
            return refuse("choice-waiting", "%s is still held by its pour." % key)
        records = list(item.get("choiceRecords") or [])
        reopening, outcome = bool(request.get("reopen")), request.get("outcome")
        if (reopening and outcome is not None) or (
            not reopening and outcome not in view["options"]
        ):
            return refuse("bad-choice", "Give a declared outcome or a reopening for %s." % key)
        pending = next(
            (
                r
                for r in reversed(records)
                if r.get("pending")
                and (
                    r.get("reopen")
                    if reopening
                    else (r.get("verifiedBasis") or r.get("basis")) in accepted_bases
                    and r.get("outcome") == outcome
                )
            ),
            None,
        )
        compared = (
            choice_in_records(
                dict(
                    item,
                    choiceRecords=[r for r in records if not pending or r["key"] != pending["key"]],
                ),
                every,
            )
            if pending and reopening
            else view
        )
        if choice_write_waits(key, view, every, evidence, checkout, reopening):
            return refuse(
                "choice-waiting",
                "%s waits for an unresolved Jira write on its choice inputs or work." % key,
            )
        if (
            request["basis"] != view["basis"]
            and not (pending and reopening and request["basis"] == pending["basis"])
            and (not compared or request["basis"] != compared["basis"])
        ):
            return refuse(
                "changed-since-read",
                "The prerequisites of %s changed; read and check its fresh basis." % key,
            )
        if not reopening:
            if not view["prerequisitesMet"] or (view.get("pending") and pending is None):
                return refuse(
                    "choice-waiting",
                    "The choice of %s waits for its prerequisites or an incomplete choice write."
                    % key,
                )
            if view["status"] == "conflicted":
                return refuse(
                    "choice-conflicted", "%s has conflicting outcomes; reopen its choice." % key
                )
            if view["status"] == "filled":
                if view.get("outcome") != outcome:
                    return refuse(
                        "choice-filled",
                        "%s already chose %s; reopen its choice first."
                        % (key, view.get("outcome")),
                    )
                return {
                    "status": "completed",
                    "summary": "%s already chose %s." % (key, outcome),
                    "item": item,
                    "exitCode": 0,
                }
        if pending and not reopening:
            stored = (evidence[key].get("properties") or {}).get(
                CHOICE_WRITE + pending["key"]
            ) or {}
            if pending.get("requiresReopen") or stored.get("basis") != (
                pending.get("verifiedBasis") or pending["basis"]
            ):
                return refuse(
                    "choice-waiting",
                    "%s has an earlier pending choice; reopen it explicitly." % key,
                )
        entry = pending or {
            "key": choice_record_key(records),
            "basis": view["basis"],
            "pending": True,
        }
        entry = dict(entry, nativeLinks=True, workBasis=True)
        if reopening:
            entry["reopen"] = True
        else:
            entry["outcome"] = outcome
        started = entry["key"]
        original = compared if pending and reopening else view
        if original is None:
            return refuse("changed-since-read", "The earlier choice of %s could not be read." % key)
        stored_entry = (evidence[key].get("properties") or {}).get(CHOICE_WRITE + started) or {}
        staged = (
            stored_entry
            if stored_entry.get("pending") is False and stored_entry.get("confirmPublication")
            else None
        )
        if staged is None:
            wrote(checkout, key, item.get("parent"), item.get("run"), item.get("within"))
            if pending is None:
                call("PUT", target.path("properties", CHOICE_WRITE + entry["key"]), entry)
            reset = {
                key,
                scope,
                *choice_reopened(key, every, preparation=reopening),
            }
            at = str(item.get("within") or "")
            while at and at in every:
                reset.add(at)
                at = str(every[at].get("within") or "")
            for ident in sorted(reset):
                if reopening and not pending_reopen(target.read(), started):
                    return refuse(
                        "changed-since-read", "Reopen %s has finished or was superseded." % started
                    )
                if reopening or every[ident]["status"] != "open":
                    reopen_choice_item(
                        checkout,
                        key,
                        started,
                        ident,
                        action="reopen" if reopening else "selection",
                        owner_id=target.native_id,
                        target_id=evidence[ident]["id"],
                    )
            if reopening and not pending_reopen(target.read(), started):
                return refuse(
                    "changed-since-read", "Reopen %s has finished or was superseded." % started
                )
            changed = target.read()
            if changed["key"] != key:
                raise RunChanged(key)
            if not reopen_choice_roots(
                checkout,
                project,
                changed,
                changed_ids=reset,
                repair_only=True,
                migrating=key,
            ):
                return refuse(
                    "choice-waiting", "Reopen %s awaits repair of its dependent work." % started
                )
            current_records = checked_records()
            now = current_records.get(key)
            without = (
                choice_in_records(
                    dict(
                        now,
                        choiceRecords=[
                            r for r in now.get("choiceRecords") or [] if r["key"] != entry["key"]
                        ],
                    ),
                    current_records,
                )
                if now
                else None
            )
            if not now or not without or (not reopening and without["basis"] != original["basis"]):
                return refuse(
                    "changed-since-read",
                    "Choice write %s on %s stays pending: "
                    "its prerequisites changed or could not be read." % (entry["key"], key),
                )
            if choice_write_waits(key, without, current_records, evidence, checkout, reopening):
                return refuse(
                    "choice-waiting",
                    "Choice write %s stays pending until Jira settles the earlier write." % started,
                )
            entry["pending"] = False
            if not reopening:
                entry["confirmPublication"] = True
            call("PUT", target.path("properties", CHOICE_WRITE + entry["key"]), entry)
        else:
            entry = staged
        basis = original["basis"]

        def publish_staged() -> Response:
            current_records = checked_records()
            confirmed = current_records.get(key)
            if confirmed is None:
                return refuse(
                    "item-not-found",
                    "Recorded choice write %s on %s, which could not be read back."
                    % (entry["key"], key),
                )
            item = confirmed
            settled = choice_in_records(item, current_records)
            if settled and choice_write_waits(
                key, settled, current_records, evidence, checkout, reopening
            ):
                return refuse(
                    "choice-waiting",
                    "Choice write %s waits for Jira to settle an earlier write." % started,
                )
            if not reopening:
                props = evidence[key].get("properties") or {}
                if (
                    not settled
                    or settled["basis"] != basis
                    or props.get(CHOICE_WRITE + started) != entry
                ):
                    return refuse(
                        "changed-since-read",
                        "The checked inputs or staged choice of %s changed." % key,
                    )
                if not settled["prerequisitesMet"]:
                    return refuse(
                        "choice-waiting", "The choice of %s waits for its prerequisites." % key
                    )
                sources = {
                    source: evidence[source]["id"]
                    for source in sorted(choice_inputs(key, settled, current_records))
                }
                # Every stage reached here finished its physical resets. Certify
                # same-basis stages independently so equivalent votes converge and
                # different votes remain visible as a conflict.
                stages = [
                    r
                    for name, r in props.items()
                    if name.startswith(CHOICE_WRITE)
                    and isinstance(r, dict)
                    and r.get("confirmPublication")
                    and r.get("pending") is False
                    and r.get("basis") == basis
                    and r.get("outcome") in settled["options"]
                ]
                accepted = admitted_writes(props)
                for vote in stages:
                    write = vote["key"]
                    if not publication_pending(vote, props, accepted):
                        continue
                    receipt = {
                        "basis": vote["basis"],
                        "outcome": vote["outcome"],
                        "requiresAdmission": True,
                    }
                    if not props.get(CHOICE_CONFIRMATION + write):
                        call(
                            "PUT",
                            target.path("properties", CHOICE_CONFIRMATION + write),
                            receipt,
                        )
                    if not admit_choice(checkout, project, scope_owner, target, vote, sources):
                        return refuse(
                            "choice-waiting",
                            "Choice write %s awaits confirmation of its current inputs." % write,
                        )
                current_records = checked_records()
                if key not in current_records:
                    return refuse(
                        "item-not-found",
                        "Confirmed choice write %s on %s, which could not be read back."
                        % (started, key),
                    )
                item = current_records[key]
                settled = choice_in_records(item, current_records)
                if settled and settled.get("evidencePending") and settled["basis"] == basis:
                    # A proposal can be submitted *after* durable admission. Its evidence
                    # hold suspends execution, but the worker's choice was recorded.
                    decision = choice_in_records(item, current_records, check_evidence=False)
                    if decision and decision.get("outcome") == outcome:
                        return {
                            "status": "completed",
                            "summary": "%s chose %s. Execution awaits confirmation of its evidence."
                            % (key, outcome),
                            "item": item,
                            "exitCode": 0,
                        }
                if not settled or settled.get("outcome") != outcome or settled["basis"] != basis:
                    reason = "changed-since-read"
                    if settled and settled["status"] == "conflicted":
                        reason = "choice-conflicted"
                    elif settled and (settled.get("evidencePending") or settled.get("pending")):
                        reason = "choice-waiting"
                    return refuse(
                        reason,
                        "Choice write %s on %s is not authorized by its current evidence."
                        % (started, key),
                    )
            return {
                "status": "completed",
                "summary": "Reopened the choice of %s." % key
                if reopening
                else "%s chose %s." % (key, outcome),
                "item": item,
                "exitCode": 0,
            }

        # A competing publisher can advance the same stage between the two
        # inventory reads. Resume admission without repeating the physical resets.
        observed_stages: set[frozenset[tuple[str, bool, bool]]] = set()
        while True:
            try:
                return publish_staged()
            except RunChanged:
                if reopening:
                    raise
                current = target.read()
                props = current.get("properties") or {}
                if current["key"] != key or props.get(CHOICE_WRITE + started) != entry:
                    raise
                admitted = admitted_writes(props)
                progress = frozenset(
                    (
                        vote["key"],
                        bool(props.get(CHOICE_CONFIRMATION + vote["key"])),
                        (basis, vote.get("outcome")) in admitted.get(vote["key"], set()),
                    )
                    for name, vote in props.items()
                    if name.startswith(CHOICE_WRITE)
                    and isinstance(vote, dict)
                    and vote.get("basis") == basis
                    and vote.get("confirmPublication")
                )
                if progress in observed_stages:
                    raise
                observed_stages.add(progress)
    except RunChanged as error:
        if started is None:
            return refuse("changed-since-read", error.text)
        # A stable decision may already authenticate this exact write. If the
        # basis still matches but publication is unfinished, it remains pending.
        if not request.get("reopen"):
            with contextlib.suppress(JiraError, OSError):
                latest = checked_records(migrate=False)
                current_item = latest.get(key)
                decision = choice_in_records(current_item, latest) if current_item else None
                if current_item and decision and decision["basis"] == request["basis"]:
                    if decision["status"] == "conflicted":
                        return refuse(
                            "choice-conflicted",
                            "%s has conflicting outcomes; reopen its choice." % key,
                        )
                    props = evidence[key].get("properties") or {}
                    if (
                        decision["status"] == "filled"
                        and decision.get("outcome") == outcome
                        and (request["basis"], outcome)
                        in admitted_writes(props).get(started, set())
                    ):
                        return {
                            "status": "completed",
                            "item": current_item,
                            "exitCode": 0,
                            "summary": "%s chose %s." % (key, outcome),
                        }
                    return refuse(
                        "choice-waiting",
                        "Choice write %s awaits verification on its original basis." % started,
                    )
        return refuse(
            "changed-since-read",
            "Choice write %s on %s could not be confirmed. %s" % (started, key, error.text),
        )
    except (JiraError, OSError) as error:
        e = error if isinstance(error, JiraError) else JiraError(0, str(error))
        answer = failed(e, [("item-not-found", 404)])
        if started is not None:
            answer["summary"] = (
                "Choice write %s on %s could not finish; read its pending state before retrying. %s"
                % (started, key, answer["summary"])
            )
        return answer


@journey("journey.answer-through-the-tracker")
def jira_ready(request: Request) -> Response:
    if config() is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    try:
        # Dependencies can cross projects. Keep the evidence graph intact;
        # ready offers only items from this checkout's project.
        raw: dict[str, dict[str, Any]] = {}
        incomplete: set[str] = set()
        every = execution_items(request.get("root"), project, evidence=raw, incomplete=incomplete)
        items = [i for key, i in every.items() if raw[key]["fields"]["project"]["key"] == project]
        items.sort(key=lambda i: (i["createdAt"] or "", i["id"]))
    except JiraError as e:
        return failed(e)
    # Nothing of a pour not known to be whole is work yet (pours_held): its
    # guard, the root and the calling steps that name it, and every item of
    # its run, a step among them perhaps made before its needs were linked.
    pours = pours_held(every)
    held = {k for p in pours.values() for k in p["holds"]}
    calls = members_by_owner(every)
    ready = [
        i
        for i in items
        if i["status"] == "open"
        and i["kind"] != "guard"
        and i["id"] not in held
        and (i.get("run") or i["id"]) not in incomplete
        and (not i.get("run") or i["run"] in every)
        and closing_choice_blocker(i, every, calls=calls, check_edges=True, ready=True) is None
    ]
    unread = sorted(g for g, p in pours.items() if p["unread"])
    return {
        "status": "completed",
        "summary": "%d ready." % len(ready)
        + (
            " Left out: what the pour held on %s made, whose guard could not be read."
            % ", ".join(unread)
            if unread
            else ""
        ),
        "items": ready,
        "nativeIds": [raw[i["id"]]["id"] for i in ready],
        "exitCode": 0,
    }


TRACKER = {
    "info": {
        "name": "jira",
        "version": VERSION,
        "interface": 4,
        "origin": "loaded",
        "nativeNeeds": True,
        "nests": True,
        "choices": True,
        "replacesDeletedMembers": True,
        "recoverableAllocations": True,
        "checkTarget": os.environ.get("JIRA_CHECK_PROJECT"),
        "extras": [],
    },
    "operations": {
        "operation.open-tracker": jira_open,
        "operation.describe-tracker": jira_describe,
        "operation.create-item": jira_create,
        "operation.add-need": jira_need,
        "operation.pour-steps": jira_pour,
        "operation.close-item": jira_close,
        "operation.show-item": jira_show,
        "operation.list-items": jira_list,
        "operation.update-item": jira_update,
        "operation.ready-items": jira_ready,
        "operation.record-values": jira_record_values,
        "operation.record-choice": jira_record_choice,
    },
    "extras": {},
    "marksAllocationDispatch": True,
    "store": store,
}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Recover a Jira adapter parent receipt in this checkout."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    recover = commands.add_parser("recover-parent")
    recover.add_argument(
        "export", nargs="?", help="Historical Jira issue JSON with its ID, self URL, key and parent"
    )
    recover.add_argument(
        "--original-id", help="Original numeric Jira issue ID confirmed from an audit record"
    )
    recover.add_argument("--site", help="Jira site on that historical record")
    recover.add_argument(
        "--confirmed-by", help="Identity of the operator confirming the original ID"
    )
    recover.add_argument("--audit-ref", help="Reference to the historical audit record")
    recover.add_argument(
        "--receipt",
        nargs=2,
        metavar=("CHILD_KEY", "PARENT_KEY"),
        help="Child and parent keys on the one-key receipt",
    )
    arguments = parser.parse_args()
    confirmation = (
        arguments.original_id,
        arguments.site,
        arguments.receipt,
        arguments.confirmed_by,
        arguments.audit_ref,
    )
    try:
        if arguments.export and not any(confirmation):
            with open(arguments.export, encoding="utf-8") as archive:
                recover_legacy_parent(os.getcwd(), json.load(archive))
        elif not arguments.export and all(confirmation):
            bind_historical_parent(
                os.getcwd(),
                arguments.site,
                arguments.original_id,
                *arguments.receipt,
                confirmed_by=arguments.confirmed_by,
                audit_ref=arguments.audit_ref,
            )
        else:
            parser.error(
                "Supply an export, or supply --original-id, --site, --receipt, "
                "--confirmed-by and --audit-ref together."
            )
    except JiraError as error:
        parser.exit(1, error.text + "\n")
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + "\n")
