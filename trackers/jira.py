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
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, Literal, NamedTuple, TypeVar

ALLOCATION = "dotdiw.migration-allocation"
ORPHAN_MIGRATION: contextvars.ContextVar[tuple[str, str, dict[str, str]] | None] = (
    contextvars.ContextVar("orphan_migration", default=None)
)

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
PUBLISHED_STEPS = "dotdiw.published-steps"
# A pour's name, claimed by its guard from the create that makes it: of the
# guards that claim one name, the one with the lowest key holds it.
RUN_NAME = "dotdiw.run-name"
# What names a run, as the local tracker reads it: the same name with any of
# these other is another pour.
RUN_NAMED_BY = ("formulaRef", "title", "description", "verifyUsing", "steps", "choice")
# How long a pour waits for the run another pour under its name is making.
NAME_WAIT_SECONDS = 120
# How many keys just below a new guard are read by their keys: what a search
# may not show yet, made a moment before.
NAME_WINDOW = 100
CHOICE_ADMITTED = "dotdiw.choice-admitted."
CHOICE_CANCELLED = "dotdiw.choice-cancelled."
REPAIR_PROPAGATED = "dotdiw.repair-propagated."
REPAIR_TICKET = "dotdiw.legacy-repair."
RETIRED_VOTE = "dotdiw.retired-choice."
WORK_BASIS = "dotdiw.choice-work-basis."
CHOICE_MIGRATION = "dotdiw.choice-native-links."
PICK_INVENTORY = "dotdiw.pick-inventory"
PICK_MEMBER = "dotdiw.pick-member"
PICK_TERMINAL_REPORT = "dotdiw.pick-terminal."
PICK_OBSERVATION = "dotdiw.pick-observation."
PICK_EVIDENCE_CONFIRMED = "dotdiw.pick-confirmed."
PICK_ACTIVATION = "dotdiw.pick-activation"
PICK_FILTER = "dotdiw.pick-filter"
PICK_FILTER_ADMITTED = "dotdiw.pick-filter-admitted."
# Jira exposes current children and history for known issue IDs. Its search
# index cannot attest that this set includes every formerly attached issue.
PICK_COMPLETE_RELATIONSHIP_HISTORY = False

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


class UnverifiedPickWork(JiraError):
    def __init__(self, issue: dict[str, Any], blocker: str, *, saved: bool = False) -> None:
        self.issue = issue
        self.blocker = blocker
        self.saved = saved
        status = issue["fields"]["status"]["name"]
        summary = f"Jira reports {issue['key']} as {status}. Evidence for {blocker} is unverified."
        if saved:
            summary = f"Jira saved the transition. {summary} Restore the prior status in Jira."
        super().__init__(
            409, summary + " Resolve the blocker through your team's existing process."
        )

    def response(self, *, closing: bool) -> Response:
        item = dict(public_record(self.issue), evidencePending=True)
        answer: Response = {
            "status": "blocked" if closing else "failed",
            "reason": "blocked" if closing else "adapter-failed" if self.saved else "unsupported",
            "item": item,
            "summary": self.text,
            "exitCode": 1,
        }
        if closing:
            answer.update(blockedBy=[self.blocker], closedIds=[])
            if reason := item.get("reason"):
                answer["summary"] += f" Jira saved the close reason {reason!r}."
        return answer


class UnconfirmedVoteRetirement(JiraError):
    def __init__(self, issue: dict[str, Any], blocker: str, writes: set[str]) -> None:
        self.issue = issue
        props = issue.get("properties") or {}
        admitted = admitted_writes(props)
        outcomes = ", ".join(sorted({props[CHOICE_WRITE + key]["outcome"] for key in writes}))
        state = "admitted" if writes & admitted.keys() else "staged"
        exposure = (
            "The admitted vote can authorize work once the hold clears."
            if state == "admitted"
            else "Another client can still publish the staged vote once the hold clears."
        )
        super().__init__(
            409,
            f"Jira {state} {outcomes} on {issue['key']}. "
            f"Pick evidence for {blocker} is unverified. "
            f"Jira did not confirm retirement. {exposure} "
            "Have a Jira editor reopen the choice before clearing the hold.",
        )

    def response(self) -> Response:
        return {
            "status": "failed",
            "reason": "adapter-failed",
            "summary": self.text,
            "item": dict(record(self.issue), evidencePending=True),
            "exitCode": 1,
        }


class ClaimStepClosed(JiraError):
    def __init__(self, issue: dict[str, Any]) -> None:
        self.issue = issue
        super().__init__(409, f"Jira reports {issue['key']} as closed.")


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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Return redirects to the caller rather than forwarding its request."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


JIRA_TASK_PATH = re.compile(r"/rest/api/3/task/[A-Za-z0-9_-]{1,128}\Z")


class PropertyTask(NamedTuple):
    """The native task receipt and the single issue property submitted to it."""

    site: str
    path: str
    native_id: str | None = None
    property_name: str | None = None


def task_location(site: str, location: str) -> str:
    """Accept only a task endpoint on the Jira site which accepted the write."""
    try:
        origin = urllib.parse.urlsplit(site)
        target = urllib.parse.urlsplit(urllib.parse.urljoin(site + "/", location))
    except ValueError as e:
        raise JiraError(0, "Jira returned an invalid property task location") from e
    if (
        target.scheme != origin.scheme
        or target.netloc != origin.netloc
        or target.query
        or target.fragment
        or not JIRA_TASK_PATH.fullmatch(target.path)
    ):
        raise JiraError(0, "Jira did not return a property task on the configured site")
    return target.path


def call(
    method: str,
    path: str,
    body: Any = None,
    query: dict[str, Any] | None = None,
    *,
    task: Literal["submit"] | PropertyTask | None = None,
    no_redirect: bool = False,
    expected_site: str | None = None,
) -> Any:
    """One request to the site, Basic auth from the config; the JSON answer."""
    cfg = config()
    if cfg is None:
        raise JiraError(0, "JIRA_SITE, JIRA_EMAIL and JIRA_API_TOKEN are not set")
    site, email, token = cfg
    if expected_site is not None and site != expected_site:
        raise JiraError(0, "The request belongs to a different Jira site")
    if isinstance(task, PropertyTask) and (task.site != site or task.path != path):
        raise JiraError(0, "The property task belongs to a different Jira site or path")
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
        open_request: Callable[..., Any] = (
            urllib.request.build_opener(NoRedirect()).open
            if task or no_redirect
            else urllib.request.urlopen
        )
        with (
            open_allocation(req, before_send) if before_send else open_request(req, timeout=30)
        ) as resp:
            if task == "submit":
                raise JiraError(0, "Jira accepted a property write without returning its task")
            text = resp.read().decode("utf-8")
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as e:
        with e:
            if task == "submit" and e.code == 303:
                return PropertyTask(site, task_location(site, e.headers.get("Location", "")))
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


def property_target(native_id: str) -> int:
    """The native decimal identity required by the bulk property API."""
    if not re.fullmatch(r"[1-9][0-9]{0,18}", native_id) or int(native_id) > 2**63 - 1:
        raise ValueError("A Jira property comparison needs an exact numeric issue ID")
    return int(native_id)


def submit_property_comparison(
    native_id: str,
    name: str,
    expected: Mapping[str, Any] | None,
    value: Mapping[str, Any] | None = None,
    *,
    expression: str | None = None,
    expected_site: str | None = None,
) -> PropertyTask:
    """Submit one candidate property change addressed to one native issue.

    The receipt identifies a task. It does not confirm a match, compare and
    commit isolation, or the outcome of an unrelated issue's revision.
    """
    ident = property_target(native_id)
    if not name or len(name) > 255:
        raise ValueError("A Jira property comparison needs a valid property name")
    if (value is None) == (expression is None):
        raise ValueError("Supply one value or Jira expression for the property comparison")
    if expression is not None:
        if not expression.strip():
            raise ValueError("The Jira expression cannot be empty")
        written: Record = {"expression": expression}
    else:
        if not value or len(json.dumps(value).encode()) > 32_768:
            raise ValueError("A Jira property comparison needs a valid property value")
        written = {"value": value}
    filters: dict[str, Any] = {"entityIds": [ident], "hasProperty": expected is not None}
    if expected is not None:
        filters["currentValue"] = expected
    path = "/rest/api/3/issue/properties/" + urllib.parse.quote(name, safe="")
    receipt: PropertyTask = call(
        "PUT", path, {"filter": filters, **written}, task="submit", expected_site=expected_site
    )
    return receipt._replace(native_id=native_id, property_name=name)


def read_property_task(receipt: PropertyTask) -> Record:
    """Read the exact task and preserve the site's outcome evidence for arbitration."""
    path = receipt.path
    if not JIRA_TASK_PATH.fullmatch(path):
        raise ValueError("A Jira property comparison needs its validated task path")
    found = call("GET", path, task=receipt)
    if (
        not isinstance(found, dict)
        or not isinstance(found.get("id"), (int, str))
        or isinstance(found["id"], bool)
        or str(found.get("id")) != path.rsplit("/", 1)[1]
        or not isinstance(found.get("status"), str)
    ):
        raise JiraError(0, "Jira did not return the requested property task status")
    return found


def property_update_count(native_id: str, result: Any) -> int:
    """Interpret a result for a task already bound to one issue in its request."""
    error = JiraError(409, "Jira did not confirm the exact pick report recipient")
    if not isinstance(result, dict):
        raise error
    total = result.get("updatedTotal")
    if "updatedTotal" in result and (type(total) is not int or total not in (0, 1)):
        raise error
    if "updatedIssues" not in result:
        if type(total) is not int:
            raise error
        return total
    recipients = result["updatedIssues"]
    if not isinstance(recipients, list) or (
        recipients
        and (
            len(recipients) != 1
            or type(recipients[0]) not in (int, str)
            or str(recipients[0]) != native_id
        )
    ):
        raise error
    if total is not None and total != len(recipients):
        raise error
    return len(recipients)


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


DISCUSSION_PROPERTY = "dotdiw.discussion"
CLOSE_COMMENT_PROPERTY = "dotdiw.close-reason"
# A post's claim on its task, named for its submission there: taken by one
# comparison Jira settles, so that two workers on two machines cannot both
# take it. It holds a prefixed message whole, the digest of a comment's text
# while that comment stands, and an expunged message's mark.
MESSAGE_CLAIM = "dotdiw.message."
# The next place a prefixed message takes on its task, taken the same way.
MESSAGE_PLACES = "dotdiw.message-places"
# The activity time the latest expunging left on its task, and the time of
# work it stands for, as a comment's receipt has it.
DISCUSSION_EXPUNGED = "dotdiw.discussion-expunged"
# How many UTF-8 bytes of a text Jira takes whole. A comment's limit counts
# its markup, and a text of short lines takes the most: at this size even a
# line break between every character stays under it.
MESSAGE_BYTES = 1024
# How long a claim no comment followed is left to its poster.
CLAIM_STALE_SECONDS = 60


def comment_property(comment: Mapping[str, Any], key: str) -> Any:
    return next(
        (
            prop.get("value")
            for prop in comment.get("properties") or ()
            if isinstance(prop, dict) and prop.get("key") == key
        ),
        None,
    )


def discussion_markup(body: str) -> dict[str, Any]:
    doc = adf(body)
    if "\n" in body:
        inline = []
        for index, line in enumerate(body.split("\n")):
            if index:
                inline.append({"type": "hardBreak"})
            if line:
                inline.append({"type": "text", "text": line})
        doc["content"][0]["content"] = inline
    # Issue field reads may omit comment properties. A quote is only a hint
    # to verify the receipt and also keeps discussion out of legacy reasons.
    doc["content"] = [{"type": "blockquote", "content": doc["content"]}]
    return doc


def discussion_quote(comment: Mapping[str, Any]) -> bool:
    body = comment.get("body")
    content = body.get("content") if isinstance(body, dict) else None
    return bool(content and isinstance(content[0], dict) and content[0].get("type") == "blockquote")


def close_reason_comment(reason: str) -> dict[str, Any]:
    return {
        "body": adf("closed: " + reason),
        "properties": [{"key": CLOSE_COMMENT_PROPERTY, "value": True}],
    }


def lifecycle_comment(comment: Mapping[str, Any]) -> bool:
    if comment_property(comment, DISCUSSION_PROPERTY) is not None or discussion_quote(comment):
        return False
    return comment_property(comment, CLOSE_COMMENT_PROPERTY) is True


def discussion_work_signature(issue: Mapping[str, Any]) -> list[Any] | None:
    history = issue.get("changelog")
    if not isinstance(history, dict) or history.get("startAt") != 0:
        return None
    total, recent = history.get("total"), history.get("histories")
    if type(total) is not int or not isinstance(recent, list) or not 0 <= len(recent) <= total:
        return None
    head = recent[0] if recent else {}
    if total and (not isinstance(head, dict) or not isinstance(head.get("id"), str)):
        return None
    fields = {
        name: (issue.get("fields") or {}).get(name)
        for name in FIELDS.split(",")
        if name not in {"comment", "updated"}
    }
    # Search and exact reads need not return links or labels in the same order.
    for name in ("labels", "issuelinks"):
        values = fields[name]
        if isinstance(values, list):
            fields[name] = sorted(values, key=lambda value: json.dumps(value, sort_keys=True))
    digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    return [total, head.get("id"), head.get("created"), digest]


def discussion_work_updated(issue: Mapping[str, Any]) -> str | None:
    """A native discussion may advance activity time without revising work.

    Only undo that advance when the exact comment's receipt, native history
    head and current work fields all agree. Otherwise retain Jira's timestamp.
    """
    fields = issue.get("fields") or {}
    raw = fields.get("updated")
    updated = moment(raw)
    if not updated:
        return raw
    candidates = [
        comment
        for comment in (fields.get("comment") or {}).get("comments") or []
        if isinstance(comment, dict)
        and moment(comment.get("created")) == updated
        and isinstance(comment.get("id"), str)
    ]
    if not candidates and issue.get("id"):
        # An expunged comment is gone: the receipt its expunging left
        # stands for it, at the activity time Jira gave the task after it.
        receipt = (issue.get("properties") or {}).get(DISCUSSION_EXPUNGED)
        if isinstance(receipt, dict) and receipt.get("updated") == raw:
            signature = discussion_work_signature(issue)
            previous = receipt.get("workUpdated")
            stamped = moment(previous)
            if (
                signature is not None
                and receipt.get("workSignature") == signature
                and stamped
                and stamped <= updated
            ):
                return str(previous)
        return raw
    if len(candidates) != 1 or not issue.get("id"):
        return raw
    candidate = candidates[0]
    signature = discussion_work_signature(issue)
    if signature is None:
        return raw
    property_value = comment_property(candidate, DISCUSSION_PROPERTY)
    if property_value is None:
        if not discussion_quote(candidate):
            return raw
        context = globals().get("dotdiw_request_context")
        state = context() if context else None
        receipts = state.setdefault("discussionReceipts", {}) if state is not None else {}
        key = issue["id"], candidate["id"], raw
        if key not in receipts:
            try:
                exact = call(
                    "GET",
                    of(issue["id"], "comment", candidate["id"]),
                    query={"expand": "properties"},
                )
            except JiraError:
                return raw
            if not isinstance(exact, dict) or (
                exact.get("id") != candidate["id"] or moment(exact.get("created")) != updated
            ):
                return raw
            receipts[key] = comment_property(exact, DISCUSSION_PROPERTY)
        property_value = receipts[key]
    if isinstance(property_value, dict) and property_value.get("workSignature") == signature:
        previous = property_value.get("workUpdated")
        stamped, head = moment(previous), moment(signature[2])
        if stamped and stamped <= updated and (head is None or head <= stamped):
            return previous
    return raw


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


def keep_values(
    target: "IssueTarget",
    values: list[Any],
    properties: dict[str, Any],
    *,
    authorize: Callable[[], None] | None = None,
) -> None:
    """The values written on the issue, after every write it holds
    (properties): in one property where they fit, or in as few as hold
    them, one group, so that the write is read whole or not at all."""
    writes = in_writes(values)
    group = os.urandom(8).hex() if len(writes) > 1 else None
    for n, part in enumerate(writes):
        if authorize is not None:
            authorize()
        name = write_name(properties)
        body: dict[str, Any] = {"values": part, "workBasis": True}
        if group is not None:
            body.update(group=group, part=n, of=len(writes))
        properties[name] = body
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
    picks = getattr(every, "picks", None)
    if picks and owner["id"] in picks.evaluating_choices:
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

    attachment_items: set[str] = set()
    if not historical:
        enclosing: dict[str, Any] = {}
        if choice_blocker(owner, every, bases=enclosing, evaluating=evaluating, cache=cache):
            complete = False
        if enclosing:
            snapshot["enclosingChoices"] = enclosing
        if picks is None and owner.get("choiceOwnerIdentity"):
            waiting, extra, attachment_items = choice_attachment_evidence(
                owner,
                every,
                items.keys() | visited_members,
                obligations.keys() | enclosing.keys(),
                evaluating=evaluating,
                cache=cache,
            )
            if waiting:
                complete = False
            if extra:
                snapshot["ancestorChoices"] = extra

    pick_items: set[str] = set()
    if picks and not historical:
        waiting, proof, pick_items = picks.choice_evidence(owner)
        snapshot.update({name: value for name, value in proof.items() if name != "inputChoices"})
        # Decisions already covered by the declared work or enclosing scope
        # do not need a second signature.
        if additional := {
            key: value
            for key, value in (proof.get("inputChoices") or {}).items()
            if key not in obligations and key not in enclosing
        }:
            snapshot["ancestorChoices"] = {**additional, **proof.get("ancestorChoices", {})}
        if waiting:
            complete = False
    if not historical and (
        relationships := choice_relationship_history(
            owner,
            every,
            items.keys() | visited_members,
            context=pick_items | attachment_items,
            evaluating=evaluating,
            cache=cache,
        )
    ):
        snapshot["choiceRelationships"] = relationships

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
        "prerequisiteItems": sorted(
            (found.keys() | visited_members | pick_items | attachment_items) - {owner["id"]}
        ),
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

    has_picks = any("pick" in step for step in steps)
    if not has_picks and not any(definition for _, definition, _ in definitions):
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
        dependencies.update(item.get("pickAfter") or [])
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
        if has_picks:
            raise ValueError("a pick, call, or choice cannot wait on its own downstream work")
        raise ValueError("choice preparation or verification depends on its own outcome")


def choice_authorization(
    owner: Mapping[str, Any], view: RunChoice | None
) -> tuple[str, str | None, str] | None:
    if view is None:
        return None
    reopened = max(
        (r["key"] for r in owner.get("choiceRecords") or [] if r.get("reopen")),
        default="",
    )
    return view["basis"], view.get("outcome"), reopened


def choice_blocker(
    item: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    closing: bool = False,
    *,
    bases: dict[str, Any] | None = None,
    evaluating: frozenset[str] = frozenset(),
    cache: dict[tuple[str, bool, bool], RunChoice] | None = None,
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
            view = choice_in_records(owner, every, evaluating=evaluating, cache=cache)
            if bases is not None:
                bases[owner_id] = choice_authorization(owner, view)
            if not view or view["status"] != "filled" or view.get("outcome") != at["whenChoice"]:
                return owner_id
        within = at.get("within")
        if within and within not in every:
            return str(within)
        at = every.get(str(within or "")) or {}
    return None


def choice_relationship_history(
    owner: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    inputs: Iterable[str],
    *,
    context: Iterable[str] = (),
    evaluating: frozenset[str],
    cache: dict[tuple[str, bool, bool], RunChoice],
) -> dict[str, Any]:
    """Keep the revision of an authorizing relationship even after its last link is gone."""
    history: dict[str, Any] = {}
    seen: set[tuple[str, bool]] = set()
    members: dict[str, list[str]] | None = None
    todo = [(key, False) for key in set(context) | {owner["id"]}]
    todo.extend((key, True) for key in inputs if key != owner["id"])
    while todo:
        key, required = todo.pop()
        if (key, required) in seen or not (row := every.get(key)):
            continue
        seen.add((key, required))
        revisions = (row.get("parentRevision"), row.get("dependencyRevision"))
        if any(revisions):
            history.setdefault(key, revisions)
        todo.extend((row[field], False) for field in ("parent", "within", "run") if row.get(field))
        todo.extend(
            (name, True)
            for name in row.get("needs") or ()
            if not implicit_child(row, name, every.get(name) or {})
        )
        if row.get("whenChoice") is not None and (
            authority_id := row.get("within") or row.get("run")
        ):
            authority = every.get(authority_id) or {}
            todo.extend((name, True) for name in authority.get("choiceNeeds") or ())
        if required:
            todo.extend((name, True) for name in row.get("choiceNeeds") or ())
            children = [
                name
                for name in row.get("nativeChildren") or ()
                if name not in every
                or not choice_inactive(
                    every[name], every, check_evidence=False, evaluating=evaluating, cache=cache
                )
            ]
            if children:
                history[key] = (*revisions, sorted(children))
                todo.extend((name, True) for name in children)
            if child_revision := row.get("childRevision"):
                history[key] = (*revisions, sorted(children), child_revision)
            if any(obligation_scopes(row)):
                if members is None:
                    members = members_by_owner(every)
                todo.extend(
                    (name, True)
                    for name in members.get(key, ())
                    if not choice_inactive(
                        every[name], every, check_evidence=False, evaluating=evaluating, cache=cache
                    )
                )
    return history


def choice_attachment_evidence(
    owner: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    inputs: set[str],
    signed: set[str],
    *,
    evaluating: frozenset[str],
    cache: dict[tuple[str, bool, bool], RunChoice],
) -> tuple[bool, dict[str, Any], set[str]]:
    """Verify the choices governing native attachments in an adapter's scoped graph."""

    used: set[str] = set()
    bases: dict[str, Any] = {}
    waiting = False
    for row in required_evidence_inputs(
        (every[key] for key in sorted(inputs) if key in every and key != owner["id"]),
        every,
        attachment_owner=owner,
        evaluating=evaluating,
        cache=cache,
        exclusions=bases,
    ):
        key = row["id"]
        if key == owner["id"] or key in used:
            continue
        used.add(key)
        if (
            row.get("whenChoice") is not None
            and (row.get("within") or row.get("run")) != owner["id"]
        ):
            waiting |= bool(
                choice_blocker(row, every, bases=bases, evaluating=evaluating, cache=cache)
            )
    return waiting, {key: value for key, value in bases.items() if key not in signed}, used


def choice_inactive(
    item: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    *,
    check_evidence: bool = True,
    historical: bool = False,
    evaluating: frozenset[str] = frozenset(),
    cache: dict[tuple[str, bool, bool], RunChoice] | None = None,
    bases: dict[str, tuple[str, str | None, str] | None] | None = None,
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
                if bases is not None:
                    bases[owner["id"]] = choice_authorization(owner, view)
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


def admitted_writes(
    props: Mapping[str, Any], *, include_retired: bool = False
) -> dict[str, set[tuple[str, str]]]:
    """Index authorizations, including historical admissions when projecting votes."""
    accepted: dict[str, set[tuple[str, str]]] = {}
    for name, receipt in props.items():
        if not name.startswith(CHOICE_ADMITTED) or not isinstance(receipt, dict):
            continue
        suffix = name[len(CHOICE_ADMITTED) :]
        write, _, attempt = suffix.partition(".")
        if attempt and props.get(CHOICE_CANCELLED + attempt):
            continue
        if not include_retired and props.get(RETIRED_VOTE + write) == {
            "basis": receipt.get("basis")
        }:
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
        or (vote and props.get(RETIRED_VOTE + write) == {"basis": vote.get("basis")})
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
            current = raw.get(owner)
            if current and current["id"] == target.native_id:
                if refuse_held_pick_choice(checkout, current):
                    return False
                if (current.get("properties") or {}).get(RETIRED_VOTE + write) == {
                    "basis": vote["basis"]
                }:
                    return False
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


def record(
    issue: dict[str, Any],
    *,
    previous: bool = False,
    original_work: bool = False,
    hold_picks: bool = True,
    completion_links: frozenset[str] = frozenset(),
) -> Record:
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
    typed_reason = None
    since = moment(f.get("statuscategorychangedate"))
    for comment in (f.get("comment") or {}).get("comments") or []:
        marked = lifecycle_comment(comment)
        if not marked and (
            comment_property(comment, DISCUSSION_PROPERTY) is not None or discussion_quote(comment)
        ):
            continue
        text = plain(comment.get("body"))
        made = moment(comment.get("created"))
        if since is not None and made is not None and made < since:
            continue
        if text.startswith("closed: "):
            reason = text[len("closed: ") :] or None
            if marked:
                typed_reason = reason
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
        "reason": (typed_reason or reason) if status == "closed" else None,
        "needs": sorted(needs),
        "createdAt": f.get("created"),
        "updatedAt": discussion_work_updated(issue),
    }
    if isinstance(issue.get("id"), str):
        out["allocationIdentity"] = issue["id"]
    if pending_migration(issue):
        out["migrationPending"] = True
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
    inline_picks = own.get("inlinePicks") is True
    pick_root = PICK_INVENTORY in props or (inline_picks and not own.get("run"))
    if pick_root and (cfg := config()) and "id" in issue:
        scope = json.dumps([cfg[0], (f.get("project") or {}).get("key"), issue["id"]])
        out["pickIdentity"] = hashlib.sha256(scope.encode("utf-8")).hexdigest()
    if hold_picks and (pick_root or inline_picks or PICK_MEMBER in props):
        out["evidencePending"] = True
    if PICK_MEMBER in props or (inline_picks and own.get("run")):
        out["pickGates"] = []  # The scoped run read resolves the native gate IDs.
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
    additions.difference_update(completion_links)
    if not previous and (removed or additions or unrecorded):
        link_revision = [sorted(additions), removed, unrecorded]
        out["dependencyRevision"] = hashlib.sha256(json.dumps(link_revision).encode()).hexdigest()
    parent = f.get("parent") or {}
    parent_ticket = props.get(PARENT_CURRENT)
    if not previous and (
        isinstance(parent_ticket, str)
        or (parent.get("id") and not parent.get("key"))
        or parent.get("key") not in (None, own.get("run"), own.get("within"))
    ):
        relation = [parent.get("id") or parent.get("key"), parent_ticket]
        out["parentRevision"] = hashlib.sha256(json.dumps(relation).encode()).hexdigest()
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
        admitted_history = admitted_writes(props, include_retired=True)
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
            if publication_pending(entry, props, admitted_history):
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


def search(
    jql: str, *, role_keys: tuple[str, ...] = (), fields: str = FIELDS
) -> list[dict[str, Any]]:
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
            "fields": fields,
        }
        if fields == FIELDS:
            query["properties"] = ",".join(
                dict.fromkeys(
                    (
                        PROPERTY,
                        "dotdiw.revision",
                        LINK_HISTORY,
                        ALLOCATION,
                        DISCUSSION_EXPUNGED,
                        *role_keys,
                    )
                )
            )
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


def full_issue_query() -> dict[str, str]:
    query = {"fields": FIELDS, "properties": "*all"}
    if TRACKER["info"].get("picks"):
        query["expand"] = "changelog"
    return query


def normalize_issue_order(issue: dict[str, Any]) -> dict[str, Any]:
    fields = issue.get("fields") or {}
    if isinstance(fields.get("labels"), list):
        fields["labels"] = sorted(set(fields["labels"]))
    if fields.get("issuelinks"):
        fields["issuelinks"] = sorted(
            fields["issuelinks"],
            key=lambda link: (str(link.get("id", "")), json.dumps(link, sort_keys=True)),
        )
    return issue


def read_issue(key: str) -> dict[str, Any] | None:
    """Read Jira's full response, which may give the current key for a former key."""
    try:
        issue: dict[str, Any] = call("GET", of(key), query=full_issue_query())
        return normalize_issue_order(issue) if isinstance(issue.get("key"), str) else None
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
        return [str(n) for n in (s.get("needs") or []) + (s.get("pickAfter") or [])] + (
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
    picks = False
    if cfg is not None and project and TRACKER["info"].get("picks"):
        with contextlib.suppress(JiraError):
            picks = jira_project_has_pick_types(project)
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
            "messages": True,
            "prefixes": True,
            "expunges": True,
            "namedRuns": True,
            "messageBytes": MESSAGE_BYTES,
            "nativeRelationshipIds": True,
            "nests": True,
            "choices": True,
            "picks": picks,
            "checkTarget": os.environ.get("JIRA_CHECK_PROJECT"),
            "extras": ["publish-migrated-run", "settle-migrated-item"],
            "publishesRunInventory": True,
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


def migration_writes() -> tuple[str, str | None, dict[str, str]] | None:
    lookup = globals().get("dotdiw_migration_jira")
    return ORPHAN_MIGRATION.get() or (lookup() if lookup else None)


def pending_migration(issue: Mapping[str, Any]) -> bool:
    receipt = (issue.get("properties") or {}).get(ALLOCATION)
    return isinstance(receipt, dict) and (
        receipt.get("migrationPending") is True or bool(receipt.get("migrationSettling"))
    )


def migration_authorized(
    issue: Mapping[str, Any], *, evidence: bool = False, operation: str | None = None
) -> bool:
    authority = migration_writes()
    if authority is None:
        return False
    active, target, allocations = authority
    if operation is not None and active != operation:
        return False
    identity = str(issue["id"])
    if identity != target and (
        not evidence
        or target not in allocations
        or active not in ("operation.close-item", "operation.update-item", "settle-migrated-item")
    ):
        return False
    token = allocations.get(identity)
    return bool(token and token == allocation_token(issue))


def migration_blocker(issue: Mapping[str, Any], *, evidence: bool = False) -> str | None:
    if pending_migration(issue) and not migration_authorized(issue, evidence=evidence):
        return str(issue["key"])
    return None


def migration_recovery(issue: Mapping[str, Any]) -> str:
    return (
        "%s is held by unfinished migration. Resume the original migration. "
        "If its journal is unavailable, see Orphaned Jira migration holds in the tracker guide."
        % issue["key"]
    )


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
        if request.get("publicationPending"):
            body.setdefault("properties", []).append(
                {"key": PUBLISHED_STEPS, "value": {"pending": True, "migration": True}}
            )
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
            if (authority := migration_writes()) and authority[0] == "operation.create-item":
                allocation["migrationPending"] = True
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
            out = dict(
                out,
                item=shown_record(request.get("root"), allocation["project"], current),
                summary="Created %s." % current["key"],
            )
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


def native_prerequisite(
    issue: Mapping[str, Any], link: dict[str, Any], *, expected_site: str | None = None
) -> dict[str, Any]:
    """Identify both native ends when the issue projection omits the other ID."""
    endpoint: dict[str, Any] = link["inwardIssue"]
    if endpoint.get("id"):
        return endpoint
    detail = call(
        "GET",
        "/rest/api/3/issueLink/" + urllib.parse.quote(str(link["id"]), safe=""),
        no_redirect=expected_site is not None,
        expected_site=expected_site,
    )
    if (
        not isinstance(detail, dict)
        or str(detail.get("id")) != str(link["id"])
        or (detail.get("type") or {}).get("name") != "Blocks"
        or (detail.get("outwardIssue") or {}).get("id") != issue["id"]
        or not reported_holder(detail.get("inwardIssue"))
    ):
        raise JiraError(409, "Jira could not identify both endpoints of link %s." % link["id"])
    endpoint = detail["inwardIssue"]
    link["inwardIssue"] = endpoint
    return endpoint


def blocking_link_ids(
    issue: Mapping[str, Any],
    needs: str | None,
    native_id: str | None,
    *,
    expected_site: str | None = None,
) -> list[str]:
    """Identify the prerequisite on Jira's native link, including a renamed endpoint."""
    found = []
    for link in issue["fields"].get("issuelinks") or []:
        endpoint = link.get("inwardIssue") or {}
        if not endpoint or (link.get("type") or {}).get("name") != "Blocks":
            continue
        if native_id:
            if native_prerequisite(issue, link, expected_site=expected_site)["id"] != native_id:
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


def pick_structural_needs(issue: Mapping[str, Any], *, include_stage: bool = True) -> Iterator[str]:
    """Read the immutable pick edges, including gates inherited by native children."""
    pending = [issue]
    seen: set[str] = set()
    while pending:
        current = pending.pop()
        if current["id"] in seen:
            continue
        seen.add(current["id"])
        props = current.get("properties") or {}
        member = props.get(PICK_MEMBER) or {}
        yield from member.get("gates") or []
        if include_stage and current is issue:
            yield from member.get("after") or []
        own = props.get(PROPERTY) or {}
        parent = (current.get("fields") or {}).get("parent") or {}
        for address in {
            own.get("callerId") or own.get("within"),
            parent.get("id") or parent.get("key"),
        } - {None, ""}:
            above = fetch(str(address))
            if above and PICK_INVENTORY not in (above.get("properties") or {}):
                pending.append(above)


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
        needs += pick_structural_needs(fetched)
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
                            "inwardIssue": {"id": prerequisite.native_id},
                            "outwardIssue": {"id": waiter.native_id},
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


def jira_project_has_pick_types(project: str) -> bool:
    found = call("GET", "/rest/api/3/project/" + urllib.parse.quote(project, safe=""))
    issue_types = found.get("issueTypes") if isinstance(found, dict) else None
    if not isinstance(issue_types, list):
        return False
    types = {
        name
        for typ in issue_types
        if isinstance(typ, dict)
        and isinstance(name := typ.get("name"), str)
        and not typ.get("subtask")
    }
    return {"Epic", "Task"}.issubset(types)


@journey("journey.answer-through-the-tracker")
def jira_pour(request: Request) -> Response:
    if TRACKER["info"].get("picks") and any(
        {"pick", "pickAfter", "pickOrdinal"} & step.keys() for step in request.get("steps") or []
    ):
        if config() is None:
            return dict(NOT_CONFIGURED)
        project, refused = opened(request.get("root"))
        if refused or not project:
            return refused or dict(NO_WORKSPACE)
        try:
            supported = jira_project_has_pick_types(project)
        except JiraError as error:
            return failed(error)
        if not supported:
            return pick_refusal(
                "pick-unsupported", "%s needs Epic and Task issue types for picks." % project
            )
        return pour_steps(request, stage_picks=True, activate_picks=True)
    return pour_steps(request, stage_picks=False)


def pour_steps(request: Request, *, stage_picks: bool, activate_picks: bool = False) -> Response:
    steps = list(request.get("steps") or [])
    has_pick_fields = any({"pick", "pickAfter", "pickOrdinal"} & s.keys() for s in steps)
    if has_pick_fields and not stage_picks:
        return {
            "status": "failed",
            "reason": "pick-unsupported",
            "exitCode": 1,
            "summary": "Jira cannot settle inline picks.",
        }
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
    if stage_picks:
        ref = request.get("formulaRef") or request["title"]
        if len(request["title"]) > 255 or len("Pour of " + ref) > 255:
            return bad_pick_pour("The run or pour guard title exceeds Jira's 255-character limit.")
        stages: dict[str | None, set[str]] = {}
        previous: dict[str | None, str] = {}
        for s in steps:
            step_key, within = str(s.get("key") or s["id"]), s.get("within")
            if len(s["title"]) > 255:
                return bad_pick_pour("Step %s exceeds Jira's 255-character title limit." % step_key)
            stage = stages.setdefault(within, set())
            if within in previous and previous[within] not in (s.get("needs") or []):
                return bad_pick_pour("Step %s omits its preceding pick." % step_key)
            if "pick" not in s:
                if "pickAfter" in s or "pickOrdinal" in s:
                    return bad_pick_pour("Only a pick can declare a stage or position.")
                stage.add(step_key)
                continue
            condition = s["pick"]
            if (
                not isinstance(condition, str)
                or not condition.strip()
                or condition != s["title"]
                or any(s.get(k) is not None for k in ("claim", "calls", "whenChoice", "choice"))
                or not isinstance(s.get("pickAfter"), list)
                or not all(isinstance(n, str) for n in s["pickAfter"])
                or set(s["pickAfter"]) != stage
                or ("pickOrdinal" in s and type(s["pickOrdinal"]) is not int)
            ):
                return bad_pick_pour(
                    "Pick %s has an invalid condition or incomplete stage." % step_key
                )
            stage.clear()
            previous[within] = step_key
        if not previous:
            return bad_pick_pour("The staged formula needs a pick.")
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
            "reason": "bad-pick" if stage_picks else "bad-choice",
            "exitCode": 1,
            "summary": "%s Nothing was poured." % e,
        }
    root = request.get("root")
    if stage_picks:
        indexed = {(step.get("key") or step["id"]): step for step in steps}
        scopes: dict[str | None, list[str]] = {}
        for key, step in indexed.items():
            scopes.setdefault(step.get("within"), []).append(key)
        for start, step in indexed.items():
            if not step.get("pick"):
                continue
            pending = [(start, True)]
            seen_inputs: set[tuple[str, bool]] = set()
            while pending:
                key, required = pending.pop()
                if (key, required) in seen_inputs or key not in indexed:
                    continue
                seen_inputs.add((key, required))
                evidence = indexed[key]
                for need in evidence.get("needs") or []:
                    # Calling steps need their children to close. A pick
                    # inside that call inherits only its explicit prerequisites.
                    if required or indexed.get(need, {}).get("within") != key:
                        pending.append((need, True))
                pending.extend((n, True) for n in evidence.get("pickAfter") or [])
                pending.extend((n, True) for n in evidence.get("pickGates") or [])
                if caller := evidence.get("within"):
                    pending.append((caller, False))
                if required and evidence.get("calls"):
                    pending.extend((n, True) for n in scopes.get(key, []))
            if len({key for key, _ in seen_inputs}) + 1 > PICK_EXPRESSION_ISSUES:
                return pick_refusal(
                    "pick-unsupported",
                    "Pick %s exceeds Jira's confirmation limit of %s evidence issues. "
                    "Nothing was poured." % (start, PICK_EXPRESSION_ISSUES),
                )
        return pour_guarded(
            request, steps, ordered, stage_picks=True, activate_picks=activate_picks
        )
    if (
        request.get("name") is not None
        or request.get("choice")
        or any(s.get("within") or s.get("calls") or s.get("whenChoice") is not None for s in steps)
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
                "description": s.get("description"),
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
                dict(
                    stored_member_role({"step": s["id"]}),
                    memberId=native_steps[s["id"]],
                    published=True,
                ),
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
        root_id = publish_jira_steps(root_target, native_steps.values())["key"]
        root_id, ids = verified_pour_keys(
            {
                name: IssueTarget(ids[name], native, project)
                for name, native in native_steps.items()
            },
            root_target,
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


def bad_pick_pour(summary: str) -> Response:
    return {"status": "failed", "reason": "bad-pick", "summary": summary, "exitCode": 1}


def made_at_once(
    checkout: str | None,
    fields: dict[str, Any],
    own: dict[str, Any],
    *,
    properties: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One issue made by one write: its fields and the adapter's property
    together in the create, so that what holds it -- the guard it names --
    holds it from the moment Jira has made it; its key. Jira takes no more
    than one link in a create, so a need is written after it, by itself. The create
    receipt identifies the issue by key and native ID."""
    body = {
        "fields": fields,
        "properties": [
            {"key": name, "value": value}
            for name, value in {PROPERTY: own, **(properties or {})}.items()
        ],
    }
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


def run_digest(request: Request) -> str:
    """What a pour under a name is held to: its formula and its values."""
    named = {key: request.get(key) for key in RUN_NAMED_BY}
    text_of = json.dumps(named, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text_of.encode("utf-8")).hexdigest()[:16]


def key_number(key: str) -> int:
    tail = key.rsplit("-", 1)[-1]
    return int(tail) if tail.isdecimal() else 0


def named_holders(
    project: str, name: str, mine: str | None = None
) -> tuple[list[tuple[int, str, dict[str, Any]]], list[tuple[int, str, dict[str, Any]]]]:
    """The guards that claimed the name, still claiming it, and the whole
    roots made under it, each by its key's number: what a search finds and,
    below a guard just made, what exact reads of the keys just before it
    find, since a search may not show yet what was made a moment ago."""
    rows: dict[str, dict[str, Any]] = {}
    for row in search(
        "project = %s AND labels in (blocked, root)" % text(project), role_keys=(RUN_NAME,)
    ):
        rows[row["key"]] = row
    if mine is not None:
        top = key_number(mine)
        below = ["%s-%d" % (project, n) for n in range(top - 1, max(top - NAME_WINDOW, 1) - 1, -1)]

        def exact(keys: list[str]) -> dict[str, dict[str, Any]]:
            try:
                found = call(
                    "POST",
                    "/rest/api/3/issue/bulkfetch",
                    {
                        "issueIdsOrKeys": keys,
                        "fields": ["parent"],
                        "properties": [RUN_NAME, PROPERTY],
                    },
                )
            except JiraError as error:
                if error.status not in (400, 403, 404, 405):
                    raise
                return {}
            issues = found.get("issues") if isinstance(found, dict) else None
            if not isinstance(issues, list):
                raise JiraError(200, "Jira did not return the issues asked for.")
            return {row["key"]: row for row in issues if isinstance(row.get("key"), str)}

        if below:
            seen = exact(below)
            # An issue made a moment before this guard may not be readable
            # yet: the keys right below it, not all there, are read again.
            nearest = below[:5]
            if any(key not in seen for key in nearest):
                time.sleep(0.5)
                seen.update(exact(nearest))
            for key, row in seen.items():
                rows.setdefault(key, row)
    guards, roots = [], []
    for key, row in rows.items():
        if not key.startswith(project + "-"):
            continue
        props = row.get("properties") or {}
        claim = props.get(RUN_NAME)
        if isinstance(claim, dict) and claim.get("name") == name and not claim.get("lostTo"):
            guards.append((key_number(key), key, claim))
        own = props.get(PROPERTY)
        if not isinstance(own, dict):
            continue
        held = own.get("runName")
        if isinstance(held, dict) and held.get("name") == name and own.get("whole") is True:
            roots.append((key_number(key), key, held))
    return sorted(guards), sorted(roots)


def named_run_answer(
    project: str, name: str, asked: str, mine: str | None = None
) -> Response | None:
    """What a pour under a name answers where another holds the name: the run
    made under it, or name-conflict, before anything is poured. None where
    nothing holds it, or where the guard this pour just made holds it."""
    until = time.monotonic() + NAME_WAIT_SECONDS
    while True:
        guards, roots = named_holders(project, name, mine)
        if roots:
            _, holder, held = roots[0]
            root_key: str | None = holder
        elif guards and guards[0][1] != mine:
            _, holder, held = guards[0]
            root_key = None
        else:
            return None
        if held.get("digest") != asked:
            return {
                "status": "failed",
                "reason": "name-conflict",
                "exitCode": 1,
                "summary": (
                    "The name %s holds %s, poured" % (name, holder)
                    if root_key
                    else "The name %s is held by the pour on %s, poured" % (name, holder)
                )
                + " from another formula or other values. Nothing was poured.",
            }
        if root_key is not None and isinstance(held.get("stepIds"), list):
            return {
                "status": "completed",
                "summary": "The name %s holds this run, %s. Nothing was poured." % (name, root_key),
                "rootId": root_key,
                "stepIds": list(held["stepIds"]),
                "reused": True,
                "exitCode": 0,
            }
        # The same pour, made by another worker: its run, once whole.
        if time.monotonic() >= until:
            raise JiraError(
                0, "The pour on %s holds the name %s and has not finished." % (holder, name)
            )
        time.sleep(0.5)


def pour_guarded(
    request: Request,
    steps: list[Any],
    ordered: list[Any],
    *,
    stage_picks: bool = False,
    activate_picks: bool = False,
) -> Response:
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
    run_name = request.get("name")
    asked = run_digest(request)
    if run_name is not None:
        try:
            if held := named_run_answer(project, run_name, asked):
                return held
        except JiraError as e:
            return dict(failed(e), reason="adapter-failed")
    ref = request.get("formulaRef") or request["title"]
    has_choices = bool(request.get("choice") or any(s.get("choice") for s in steps))
    guard: str | None = None
    root_id: str | None = None
    ids: dict[str, str] = {}
    targets: dict[str, IssueTarget] = {}
    pick_steps = {str(s.get("key") or s["id"]) for s in steps if "pick" in s}
    pick_members: dict[str, dict[str, Any]] = {}
    pick_links: list[tuple[str, str]] = []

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
        receipt = made_at_once(
            checkout,
            task("Pour of %s" % ref, ["blocked"]),
            {"kind": "guard"},
            properties={RUN_NAME: {"name": run_name, "digest": asked}} if run_name else None,
        )
        guard = str(receipt["key"])
        guard_target = IssueTarget.from_issue(receipt, project)
        if run_name is not None:
            # Of the guards that claim the name, the lowest key holds it:
            # another worker's, made a moment before, and this one gives way.
            held = named_run_answer(project, run_name, asked, mine=guard)
            if held is not None:
                call(
                    "PUT",
                    guard_target.path("properties", RUN_NAME),
                    {"name": run_name, "digest": asked, "lostTo": True},
                )
                with contextlib.suppress(JiraError):
                    close_one(guard_target, None, ObservedParents(checkout))
                return held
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
            **({"inlinePicks": True} if stage_picks else {}),
        }
        pending_inventory = {"version": 1, "guard": guard_target.native_id, "picks": []}
        root_receipt = made_at_once(
            checkout,
            fields,
            root_own,
            properties={
                PUBLISHED_STEPS: {"pending": True},
                **({PICK_INVENTORY: pending_inventory} if stage_picks else {}),
            },
        )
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
            described = keep_verify_using(s.get("description"), list(s.get("verifyUsing") or []))
            if described:
                more["description"] = adf(described)
            if s.get("within"):
                caller = targets[str(s["within"])]
                own["within"] = caller.read()["key"]
                own["callerId"] = caller.native_id
            pick_member: dict[str, Any] | None = None
            if stage_picks:
                own["inlinePicks"] = True
                pick_member = {
                    "run": root_target.native_id,
                    "gates": [
                        targets[n].native_id for n in s.get("needs") or [] if n in pick_steps
                    ],
                }
                if "pick" in s:
                    pick_member.update(
                        condition=s["pick"], after=[targets[n].native_id for n in s["pickAfter"]]
                    )
            created = made_at_once(
                checkout,
                task(s["title"], [], **more),
                own,
                properties={PICK_MEMBER: pick_member} if pick_member is not None else None,
            )
            targets[named(s)] = IssueTarget.from_issue(created, project)
            made = str(created["key"])
            ids[named(s)] = made
            if pick_member is not None:
                pick_members[made] = pick_member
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
            if stage_picks:
                pick_links.extend(edges)
        # Before publishing completion confirm the identity and project of every allocation.
        root_id = root_target.read()["key"]

        exact: dict[str, dict[str, Any]] = {}

        def confirm_members() -> None:
            top, guard_issue = root_target.read(), guard_target.read()
            if top["key"] != root_id or guard_issue["key"] != guard:
                raise JiraError(409, "The pour root or guard was renamed during completion.")
            if stage_picks:
                exact.update({top["key"]: top, guard_issue["key"]: guard_issue})
            for name, target in targets.items():
                current = target.read()
                if ids[name] != current["key"]:
                    raise JiraError(409, "Step %s was renamed during the pour." % ids[name])
                if stage_picks:
                    exact[current["key"]] = current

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
        roles: list[dict[str, Any]] = []
        for step in steps:
            role = {k: step[k] for k in ("step", "calls", "whenChoice") if k in step}
            role["step"] = step["id"]
            if step.get("within"):
                role["within"] = ids[step["within"]]
            held = stored_member_role(role)
            held.update(memberId=targets[named(step)].native_id, published=True)
            roles.append({"key": MEMBER_ROLE + ids[named(step)], "value": held})
        if stage_picks:
            assert root_id is not None and guard is not None
            staged_root, staged_guard = root_id, guard
            root_own.update(indexedChoiceRoles=True, choiceItems=[ids[named(s)] for s in steps])
            pick_order = [
                named(s)
                for s in sorted(steps, key=lambda s: s.get("pickOrdinal", 0))
                if "pick" in s
            ]
            pick_inventory = dict(
                pending_inventory,
                picks=[targets[key].native_id for key in pick_order],
            )
            # Jira requires fields or update on an issue edit. Publish properties
            # individually while the guard still holds the staged inventory.
            for role in roles:
                call("PUT", root_target.path("properties", role["key"]), role["value"])
            call("PUT", root_target.path("properties", PROPERTY), root_own)
            call("PUT", root_target.path("properties", PICK_INVENTORY), pick_inventory)
            publish_jira_steps(root_target, (t.native_id for t in targets.values()))

            def verify_pick_pour(*, confirm_guard_receipt: bool = True) -> None:
                confirm_members()
                root_properties = exact[staged_root].get("properties") or {}
                if (
                    root_properties.get(PROPERTY) != root_own
                    or root_properties.get(PICK_INVENTORY) != pick_inventory
                    or any(root_properties.get(role["key"]) != role["value"] for role in roles)
                ):
                    raise IncompleteRun(staged_root, "the staged pick inventory")
                for key, expected in pick_members.items():
                    member_properties = exact[key].get("properties") or {}
                    if (member_properties.get(PROPERTY) or {}).get(
                        "inlinePicks"
                    ) is not True or member_properties.get(PICK_MEMBER) != expected:
                        raise IncompleteRun(staged_root, key)
                by_native = {row["id"]: row for row in exact.values()}
                for waiter, needed in pick_links:
                    if not blocking_link_ids(by_native[waiter], None, needed):
                        raise IncompleteRun(staged_root, by_native[waiter]["key"])
                top = record(exact[staged_root])
                members = [record(exact[key]) for key in [staged_guard, *ids.values()]]
                read_held_pick_inventory(
                    exact[staged_root],
                    exact,
                    top,
                    members,
                    confirm_guard_receipt=confirm_guard_receipt,
                )

            verify_pick_pour()
            if not activate_picks:
                return {
                    "status": "blocked",
                    "exitCode": 1,
                    "rootId": root_id,
                    "guardId": guard,
                    "stepIds": [ids[named(s)] for s in steps],
                    "summary": "Staged %d steps under %s. Work is held on %s."
                    % (len(ids), root_id, guard),
                }
        if not stage_picks and has_choices:
            if roles:
                call("PUT", root_target.path(), {"properties": roles})
            root_own["indexedChoiceRoles"] = True
            root_own["choiceItems"] = [ids[named(s)] for s in steps]
        elif not roles:
            # Distinguish an ordinary run known to contain no calls from a
            # legacy wrapper that never recorded which calls it contained.
            root_own["indexedChoiceRoles"] = True
        if run_name is not None:
            root_own["runName"] = {
                "name": run_name,
                "digest": asked,
                "stepIds": [ids[named(s)] for s in steps],
            }
        root_own["whole"] = True
        # The root marked whole: so a guard Jira no longer holds -- deleted,
        # as old done issues are, once it closed -- holds nothing of the run.
        wrote(checkout, root_id)
        if not stage_picks and not has_choices:
            # Publish original roles and the whole root in the same issue edit.
            publish_jira_steps(
                root_target,
                (t.native_id for t in targets.values()),
                alongside=[*roles, {"key": PROPERTY, "value": root_own}],
            )
        else:
            if not stage_picks:
                publish_jira_steps(root_target, (t.native_id for t in targets.values()))
            call("PUT", root_target.path("properties", PROPERTY), root_own)
        # Closed by the transition alone: a reason is a comment, a write of
        # its own, which could fail once the guard was closed.
        confirm = verify_pick_pour if stage_picks else confirm_members
        if not close_one(
            guard_target,
            None,
            ObservedParents(checkout),
            before_transition=confirm,
        ):
            raise JiraError(0, "the guard %s has no transition to done" % guard)
        if stage_picks:
            # Jira can accept the transition without applying its properties.
            # The run remains held until the observed Done has its own receipt.
            verify_pick_pour(confirm_guard_receipt=False)
            activation = pick_guard_receipt(exact[staged_root], exact[staged_guard])
            if activation is None:
                raise IncompleteRun(staged_root, "its closed pick pour guard")
            call(
                "PUT",
                guard_target.path("properties", PICK_ACTIVATION),
                activation,
            )
        confirm()
        if stage_picks and not pick_guard_released(exact[root_id], exact[guard]):
            raise IncompleteRun(root_id, "its released pick pour guard")
        root_id, ids = verified_pour_keys(targets, root_target)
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
    return (
        fetched is not None
        and record(fetched).get("whole") is True
        and not unfinished_flat_inventory(fetched)
    )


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
        if (
            fetched is None
            or record(fetched).get("whole") is not True
            or unfinished_flat_inventory(fetched)
        ):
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
    if isinstance(every, PickChoiceRecords):
        item = every[owner]
        if every.picks.owner(item).get("filteredBy") or (
            not reopening and every.picks.choice_waiting(item)
        ):
            return True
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


def verified_pour_keys(
    members: Mapping[str, "IssueTarget"],
    owner: "IssueTarget",
) -> tuple[str, dict[str, str]]:
    """Confirm that each returned Jira key identifies exactly its original allocation."""
    observed = {name: target.read()["key"] for name, target in members.items()}
    root = owner.read()["key"]
    if len({root, *observed.values()}) != len(members) + 1:
        raise RunChanged(root)
    for key, target in zip([root, *observed.values()], [owner, *members.values()], strict=True):
        current = read_issue(key)
        if current is None or current["id"] != target.native_id or current["key"] != key:
            raise RunChanged(root)
    return root, observed


def publication_marker(native_ids: Iterable[str]) -> dict[str, Any]:
    ids = sorted(native_ids)
    return {"count": len(ids), "digest": hashlib.sha256(" ".join(ids).encode()).hexdigest()}


def published_jira_steps(top: Mapping[str, Any]) -> set[str] | None:
    props = top.get("properties") or {}
    native = [
        role["memberId"]
        for key, role in props.items()
        if key.startswith(MEMBER_ROLE)
        and isinstance(role, dict)
        and role.get("published") is True
        and isinstance(role.get("memberId"), str)
    ]
    if len(set(native)) == len(native) and props.get(PUBLISHED_STEPS) == publication_marker(native):
        return set(native)
    return None


def publish_jira_steps(
    target: "IssueTarget",
    native_ids: Iterable[str],
    *,
    alongside: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    requested = list(native_ids)
    expected = set(requested)
    if len(expected) != len(requested):
        raise JiraError(409, "The publication needs distinct native member IDs.")
    marker = publication_marker(expected)
    if alongside:
        path = target.path()
        body = {"properties": [*alongside, {"key": PUBLISHED_STEPS, "value": marker}]}
    else:
        path = target.path("properties", PUBLISHED_STEPS)
        body = marker
    lost: JiraError | None = None
    try:
        call("PUT", path, body)
    except JiraError as error:
        lost = error
    confirmed = target.read()
    props = confirmed.get("properties") or {}
    if published_jira_steps(confirmed) != expected or any(
        props.get(write["key"]) != write["value"] for write in alongside
    ):
        if lost:
            raise lost
        raise IncompleteRun(confirmed["key"], "the original step publication")
    return confirmed


def unfinished_flat_inventory(top: Mapping[str, Any]) -> bool:
    props = top.get("properties") or {}
    expected = props.get(FLAT_STEP_COUNT)
    if expected is not None:
        original = published_jira_steps(top)
        return original is None or len(original) != expected
    return PUBLISHED_STEPS in props and published_jira_steps(top) is None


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
                name.startswith((ADDED_ROLE, MEMBER_ROLE))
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
        if name.startswith(MEMBER_ROLE) and not (role or {}).get("retiredPublication"):
            key = name[len(MEMBER_ROLE) :]
            named[key] = role
            original.add(key)
    if own.get("guard"):
        named[own["guard"]] = {}
    known.update(named)
    members: dict[str, dict[str, Any]] = {}
    with observations.batch(share_parent_reads=True):
        published = {key for key, role in named.items() if role and role.get("published") is True}
        for key in sorted(((known | recent.keys()) - replaced) | published):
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
        self.role_addresses: dict[str, str] = {}

    def role_address(self, key: str, role: dict[str, Any]) -> str:
        """Resolve a native-indexed role before using it in the key-based graph."""
        native = role.get("memberId")
        if not isinstance(native, str) or key != "id-" + native:
            return key
        if native not in self.role_addresses:
            issue = member_parent(native)
            if issue is not None and issue.get("id") != native:
                raise IncompleteRun(key, native)
            self.role_addresses[native] = issue["key"] if issue else native
        return self.role_addresses[native]

    def published_roles(self, top: dict[str, Any]) -> dict[str, dict[str, Any]]:
        roles: dict[str, dict[str, Any]] = {}
        for name, role in (top.get("properties") or {}).items():
            if (
                not name.startswith(MEMBER_ROLE)
                or not isinstance(role, dict)
                or role.get("retiredPublication")
            ):
                continue
            current = self.role_address(name[len(MEMBER_ROLE) :], role)
            if current in roles:
                raise RunChanged(top["key"])
            roles[current] = role
        return roles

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
                    if role.get("retiredPublication"):
                        continue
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
                    self.native_parents[self.role_address(key, role)] = (run, role.get("within"))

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
        poured.update(self.published_roles(top))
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
                    member_role(own),
                    run=own.get("run"),
                    ownsRun=bool(record(issue).get("ownsRun")),
                    memberId=issue.get("id"),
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
            name, saved = next(
                (
                    (name, candidate)
                    for name, candidate in props.items()
                    if name.startswith((MEMBER_ROLE, ADDED_ROLE))
                    and isinstance(candidate, dict)
                    and candidate.get("memberId") == native
                ),
                ("", None),
            )
            added = name.startswith(ADDED_ROLE)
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
    required_only: bool = False,
    additional: frozenset[str] = frozenset(),
    authorizers: frozenset[str] = frozenset(),
    hidden: set[str] | None = None,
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
        if (
            required_only
            or not own.get("choicesInRun")
            or "root" not in ((issue.get("fields") or {}).get("labels") or [])
        ):
            continue
        for key in own.get("choiceItems") or []:
            role = (issue.get("properties") or {}).get(MEMBER_ROLE + key)
            native = role.get("memberId") if isinstance(role, dict) else None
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
            if native:
                inventory.native_child_ids[member["key"]] = native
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
        for n in (
            [] if item.get("calls") and (required_only or item["id"] == run) else item["needs"]
        )
        + (item.get("choiceNeeds") or [])
        + ([item["guard"]] if item.get("guard") else [])
    ]
    todo.extend((key, True) for key in additional)
    todo.extend((key, False) for key in authorizers)
    if run and run in raw:
        top_record = record(raw[run])
        # A close can scope this lookup to a single nested step. Its enclosing
        # call must be read before an absent caller can be treated as hidden.
        todo.extend((key, False) for key in choice_ancestors(top_record))
        if (
            required_only
            or top_record.get("calls")
            or (
                not top_record.get("choice")
                and (
                    top_record["kind"] == "root"
                    or top_record.get("ownsRun")
                    or (top_record.get("step") and not top_record.get("calls"))
                )
            )
        ):
            # Resolve scoped calls through their recorded roles before opening
            # native dependencies. Direct steps also need sibling parent discovery.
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
            if dependency_issue is None and hidden is not None:
                hidden.add(key)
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
            if not required and needed.get("choice"):
                # A direct step's owner supplies the alternative parent keys
                # where a sign-off may still be indexed after a native move.
                inventory.discover_parents(top, within)
                if not wanted:
                    continue
            top_own = poured_root_metadata(top)
            if required and within is None and unfinished_flat_inventory(top):
                missing.setdefault(key, []).append({"id": key, "run": top_key})
            roles = inventory.published_roles(top)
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
                    roles.setdefault(added_key, role)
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
            for role_key, role in roles.items():
                if within is not None and role_key not in direct and role.get("within") != within:
                    # A direct call depends on its own members. Check a conflicting
                    # index entry if it puts this member inside the requested call.
                    indexed_role = inventory.index(native_project).get(role_key) or {}
                    if indexed_role.get("within") != within:
                        continue
                disputed, actual = inventory.disputed_role(top, role_key, role)
                if disputed:
                    if required and (
                        key == top_key or within in (role.get("within"), actual.get("within"))
                    ):
                        # A disputed scope cannot prove that this role_key is inactive.
                        missing.setdefault(key, []).append({"id": role_key, "run": top_key})
                    continue
                if role.get("within") != within:
                    continue
                source = role.get("step") in wanted
                # Classify a conditional step after its owner's inputs arrive.
                # An active step may itself own a run created after the pour.
                if not (source or required or role_key in direct):
                    continue
                direct.discard(role_key)
                context = dict(role, id=role_key, run=top_key)
                if role.get("whenChoice") and not source:
                    deferred[role_key] = (key, context)
                else:
                    membership[role_key] = (key, context)
                    todo.append((role_key, True))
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
    by_native_id = {issue["id"]: key for key, issue in issues.items()}
    for key, issue in issues.items():
        parent = issue["fields"].get("parent") or {}
        if not parent.get("key") and (confirmed := by_native_id.get(parent.get("id"))):
            records[key]["parent"] = confirmed
    for key, owner in verified_runs.items():
        if key in records:
            records[key]["run"] = owner
    for key, row in records.items():
        if not (row.get("calls") and row.get("choice") and row.get("dependencyRevision")):
            continue
        # A caller can have ordinary completion prerequisites in addition to
        # its choice inputs. Keep the hold traversal, but don't replace a
        # vote solely because someone linked an independent approval task.
        issue = issues[key]
        completion_links = set()
        for link in issue["fields"].get("issuelinks") or []:
            endpoint = link.get("inwardIssue") or {}
            target = records.get(endpoint.get("key") or "")
            if (
                "id" in link
                and (link.get("type") or {}).get("name") == "Blocks"
                and target
                and endpoint.get("id") == issues[target["id"]]["id"]
                and not ready_evidence(target)
                and not target.get("parent")
                and not target.get("evidencePending")
            ):
                completion_links.add(str(link["id"]))
        if completion_links:
            projected = record(issue, completion_links=frozenset(completion_links))
            if revision := projected.get("dependencyRevision"):
                row["dependencyRevision"] = revision
            else:
                row.pop("dependencyRevision", None)
    for caller, skipped in inactive_edges.items():
        absent = sorted(skipped - records.keys())
        if absent:
            records[caller]["inactiveCallNeeds"] = absent
    return records


def choice_attachment_sources(
    issues: dict[str, dict[str, Any]],
    graph: dict[str, Record],
    missing: dict[str, list[Record]],
    additional: set[str],
    hidden: set[str],
) -> tuple[set[str], set[str], set[str]]:
    """Read attachments and their prerequisites by native ID before signing their history."""
    decisions = [i for i in graph.values() if i.get("choice")]
    if not decisions:
        return set(), set(), set()
    named = choice_sources(graph) if any(extra_choice_sources(i) for i in decisions) else {}
    inputs = {
        n
        for owner in decisions
        for n in [*(owner.get("choiceNeeds") or ()), *named.get(owner["id"], ())]
    }
    todo = [
        *(owner["id"] for owner in decisions),
        *additional,
        *(
            i["id"]
            for i in required_evidence_inputs((graph[key] for key in inputs if key in graph), graph)
        ),
    ]
    native = {issues[key]["id"]: issues[key] for key in todo if key in issues}
    seen: set[str] = set()
    exact: dict[str, dict[str, Any] | None] = {}
    owners: dict[str, dict[str, Any] | None] = {}
    related: set[str] = set()
    required: set[str] = set()
    authorizers: set[str] = set()

    def read(address: str) -> dict[str, Any] | None:
        if address not in exact:
            row = native.get(address) or listed_issue(address, None, visible_only=True)
            exact[address] = row if row and row["key"] not in hidden else None
        return exact[address]

    def reach(key: str, row: dict[str, Any] | None, expected: str) -> str | None:
        if not row or row["key"] != expected:
            missing.setdefault(key, []).append({"id": expected})
            return None
        name = str(row["key"])
        if name in issues and issues[name]["id"] != row["id"]:
            raise RunChanged(name)
        issues[name] = row
        related.add(name)
        todo.append(name)
        return name

    while todo:
        key = todo.pop()
        if key in seen or key not in issues:
            continue
        seen.add(key)
        issue = issues[key]
        own = (issue.get("properties") or {}).get(PROPERTY) or {}
        run_key = (graph.get(key) or {}).get("run") or own.get("run")
        owner = issues.get(run_key) if run_key else None
        if owner:
            owner = verified_run(issue, owner=owner)
        if run_key and owner is None:
            try:
                owner = verified_run(issue, owners=owners)
            except JiraError as error:
                if error.status not in (403, 404):
                    raise
            reach(key, owner, owner["key"] if owner else str(run_key))
        if owner:
            todo.append(owner["key"])
        caller = None
        if within := own.get("within"):
            caller_id = stored_caller_id(issue, owner)
            caller = issues.get(within)
            if not caller or (caller_id and caller["id"] != caller_id):
                caller = read(str(caller_id or within))
                if caller and caller_id:
                    visible = read(caller["key"])
                    caller = visible if visible and visible["id"] == caller_id else None
            if (
                caller
                and owner
                and (not caller_id or caller["id"] == caller_id)
                and verified_run(caller, owner=owner)
                and (caller_id or blocking_link_ids(caller, None, issue["id"]))
            ):
                reach(key, caller, caller["key"])
            else:
                missing.setdefault(key, []).append({"id": within})
                caller = None
        if own.get("whenChoice") is not None and (authority := caller or owner):
            if authority["key"] not in graph:
                authorizers.add(authority["key"])
        parent = issue["fields"].get("parent") or {}
        native_parent = parent.get("id")
        if (address := str(native_parent or parent.get("key") or "")) and not any(
            row and row["id" if native_parent else "key"] == address for row in (owner, caller)
        ):
            above = read(address)
            reach(
                key,
                above if not native_parent or (above and above["id"] == address) else None,
                str(parent.get("key") or (above or {}).get("key") or address),
            )
        for label, prerequisite in pick_prerequisite_rows(
            issue, owner, bool(own.get("calls")), read
        ):
            if needed := reach(key, prerequisite, label):
                required.add(needed)
    return related, required, authorizers


OBSERVATION = "dotdiw.choice-observation."
PICK_CHILD_OBSERVATION = "dotdiw.pick-child-observation."
PICK_KNOWN_CHILD = "dotdiw.pick-known-child."


def observed_bases(
    props: Mapping[str, Any], prefix: str = OBSERVATION
) -> list[tuple[int, str, str]]:
    events = []
    for name in props:
        if name.startswith(prefix):
            parts = name[len(prefix) :].split(".")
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
    issue: dict[str, Any],
    basis: str | None = None,
    *,
    preserve_vote: bool = False,
    pick_children: bool = False,
) -> None:
    """Append observed changes to required evidence. Concurrent readers of
    the same change produce the same event. Different branches remain visible."""
    props = issue.setdefault("properties", {})
    site = (config() or ("",))[0]
    owner = hashlib.sha256(
        json.dumps([site, issue["id"] if pick_children else issue["key"]]).encode()
    ).hexdigest()
    family = "pick-child" if pick_children else "choice"
    prefix = PICK_CHILD_OBSERVATION if pick_children else OBSERVATION
    directory = os.path.expanduser("~/.dotdiw/trackers/jira-%s-observations/%s" % (family, owner))
    try:
        local = os.listdir(directory) if os.path.isdir(directory) else []
        names = {name for name in local if name.startswith(prefix)}
        events = observed_bases(dict.fromkeys(props.keys() | names), prefix)
        if basis is not None:
            raw = basis.removeprefix("v2:")
            depth = max((e[0] for e in events), default=0)
            heads = sorted(e for e in events if e[0] == depth)
            if pick_children and not events and raw == hashlib.sha256(b"[]").hexdigest():
                return  # The unobserved empty set needs no tracker write.
            if len(heads) != 1 or heads[0][1] != raw:
                token = hashlib.sha256(json.dumps([heads, raw]).encode()).hexdigest()
                # Older writers stopped observing after the first vote. A vote
                # that still signs today's work can start the new history at
                # its existing revision. This applies only at the transition.
                baseline = preserve_vote and all("-" not in e[2] for e in events)
                kind = "base" if baseline else "v2"
                names.add("%s%d.%s.%s-%s" % (prefix, depth + 1, raw, kind, token))
        for name in sorted(names):
            path = os.path.join(directory, name)
            if name not in props or name in local:
                try:
                    address = issue["id"] if pick_children else issue["key"]
                    call("PUT", of(address, "properties", name), {"observed": True})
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


def remember_retired_votes(
    issue: dict[str, Any], newly_stale: set[str] | None = None, *, retain_locally: bool = True
) -> bool:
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
                    call("PUT", of(issue["id"], "properties", prop), receipt)
                except JiraError as error:
                    if retain_locally:
                        os.makedirs(directory, exist_ok=True)
                        with open(path, "ab") as marker:
                            os.fsync(marker.fileno())
                        if error.status in (400, 403, 404):
                            props[prop] = receipt
                    if error.status not in (400, 403, 404):
                        raise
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


def refuse_held_pick_choice(
    checkout: str | None, issue: dict[str, Any], confirming: set[str] | None = None
) -> str | None:
    """Retire stages not yet confirmed to their caller when a pick holds selection."""
    enabled = bool(TRACKER["info"].get("picks"))
    blocker = None
    if enabled:
        item = record(issue)
        if not (
            staged_pick_hold(issue)
            or item["needs"]
            or item.get("choiceNeeds")
            or item.get("parent") not in (None, item.get("run"), item.get("within"))
            or extra_choice_sources(item)
        ):
            return None
        if pick_source_owner(issue):
            read = active_pick_read(checkout, issue["fields"]["project"]["key"], issue)
            if read is None:
                blocker = staged_pick_hold(issue)
            else:
                waiting, _, used = read.graph.choice_evidence(read.graph.every[issue["key"]])
                if waiting:
                    blocker = next(
                        (
                            key
                            for key in sorted(used)
                            if (source := read.graph.every.get(key))
                            and source.get("pick")
                            and read.graph.view(source)["state"] != "passed"
                        ),
                        issue["key"],
                    )
    if not enabled or not pick_source_owner(issue):
        blocker = unsupported_pick_need(
            issue,
            checkout=checkout,
            choosing=True,
            check_branches=not enabled,
            verify_picks=enabled,
        )
    if blocker is None:
        return None
    props = issue.get("properties") or {}
    admitted = admitted_writes(props)
    rejected = {
        vote["key"]
        for name, vote in props.items()
        if name.startswith(CHOICE_WRITE)
        and isinstance(vote, dict)
        and vote.get("key") == name[len(CHOICE_WRITE) :]
        and isinstance(vote.get("basis"), str)
        and isinstance(vote.get("outcome"), str)
        and (
            vote.get("pending")
            or publication_pending(vote, props, admitted)
            or vote["key"] in (confirming or ())
        )
    }
    if rejected:
        expected = {key: {"basis": props[CHOICE_WRITE + key]["basis"]} for key in rejected}
        try:
            remember_retired_votes(issue, rejected, retain_locally=False)
        except JiraError as error:
            latest = None
            with contextlib.suppress(JiraError):
                latest = read_issue(issue["id"])
            if not latest or latest["id"] != issue["id"]:
                raise UnconfirmedVoteRetirement(issue, blocker, rejected) from error
            issue.update(latest)
        current = issue.get("properties") or {}
        remaining = {
            key
            for key, receipt in expected.items()
            if current.get(RETIRED_VOTE + key) != receipt
            and isinstance(current.get(CHOICE_WRITE + key), dict)
            and isinstance(current[CHOICE_WRITE + key].get("outcome"), str)
        }
        if remaining:
            raise UnconfirmedVoteRetirement(issue, blocker, remaining)
    return UnverifiedPickWork(issue, blocker).text


def confirm_run_members(
    run: str, issues: Iterable[dict[str, Any]], native_child_ids: Mapping[str, str]
) -> None:
    """Recheck the collected versions before using them together to evaluate the run."""
    for issue in issues:
        key = issue["key"]
        current = listed_issue(native_child_ids.get(key, key), None, visible_only=True)
        if current is None or any(
            current.get(field) != issue.get(field)
            for field in ("id", "key", "fields", "properties", "changelog")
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
        self.owners: dict[str, tuple[dict[str, Any], dict[str, Record], dict[str, Record]]] = {}
        self.verified: dict[str, dict[str, Any] | None] = {}
        self.published_members: dict[str, set[str]] = {}

    def owner(self, key: str) -> tuple[dict[str, Any], dict[str, Record], dict[str, Record]]:
        if key in CHECKING_CHILD_OWNERS.get():
            return {}, {}, {}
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
                self.owners[key] = evidence.get(key, {}), rows, missing
            except IncompleteRun:
                self.owners[key] = {}, {}, {}
            finally:
                CHECKING_CHILD_OWNERS.reset(token)
        return self.owners[key]

    def excluded_member(self, issue: dict[str, Any], child: Record) -> bool:
        owner = reported_holder(verified_run(issue, owners=self.verified))
        if not owner:
            return False
        owner_issue, records, _ = self.owner(owner.key)
        return owner_issue.get("id") == owner.issue_id and choice_inactive(
            dict(child, run=owner.key), records
        )

    def excluded_receipt(
        self,
        move: ChildMoveReceipt | None,
        child: str,
        run: str | None,
        observations: ObservedParents,
        *,
        bases: dict[str, tuple[str, str | None, str] | None] | None = None,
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
        owner, records, missing = self.owner(run)
        if move and owner.get("id") != owner_id:
            return False
        role = missing.get(child) or records.get(child)
        if role is None and move and move.native_id and move.role is not None:
            # The graph may skip an unselected member before reading its issue.
            # Its published role still applies to the exact child in this receipt.
            if run not in self.published_members:
                self.published_members[run] = published_jira_steps(owner) or set()
            properties = owner.get("properties") or {}
            published = properties.get(MEMBER_ROLE + "id-" + move.native_id) or properties.get(
                MEMBER_ROLE + child
            )
            if (
                isinstance(published, dict)
                and published.get("published") is True
                and published.get("memberId") == move.native_id
                and move.native_id in self.published_members[run]
            ):
                role = dict(published, id=child, run=run)
        if not role or role.get("run") != run:
            return False
        if move and move.role is not None and member_role(role) != move.role:
            return False
        return choice_inactive(role, records, bases=bases)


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
    return exact_parent_fields(issue)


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


def exact_parent_fields(issue: dict[str, Any]) -> dict[str, Any]:
    """Jira omits fields on a successful parent-only read of an unparented issue."""
    if isinstance(issue, dict) and "fields" not in issue and reported_holder(issue):
        return dict(issue, fields={})
    return issue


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
            row = exact_parent_fields(row)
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
    excluded_children: dict[tuple[str, str], dict[str, Any]] | None = None,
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
                            bases: dict[str, Any] = {}
                            if receipts and all(
                                choices.excluded_receipt(
                                    move, key, move.run, observations, bases=bases
                                )
                                for move in receipts
                            ):
                                excluded_children[parent, key] = bases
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


def required_native_children(
    checkout: str | None, parents: Mapping[str, Mapping[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Resolve the native sign-offs required to certify an ordinary parent."""
    issues = {parent["key"]: dict(parent) for parent in parents.values()}
    unverified: set[str] = set()
    excluded: dict[tuple[str, str], dict[str, Any]] = {}
    children = native_completion_children(
        checkout,
        set(issues),
        issues,
        descendants=False,
        unverified_parents=unverified,
        excluded_children=excluded,
    )
    if unverified:
        raise IncompleteRun(sorted(unverified)[0], "its native children")
    choices = NativeChildChoices(checkout)
    required: dict[str, list[dict[str, Any]]] = {native: [] for native in parents}
    for native, parent in parents.items():
        key = parent["key"]
        for child in children.get(key, ()):
            if (key, child) in excluded:
                continue
            if child not in issues:
                raise IncompleteRun(key, child)
            issue = issues[child]
            item = record(issue)
            if not choice_ancestors(item) or not choices.excluded_member(issue, item):
                required[native].append(issue)
    return required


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

    if owner is not None and PICK_INVENTORY in (owner.get("properties") or {}):
        picked = pick_run_read(checkout, project, owner["id"])
        if picked is not None:
            if evidence is not None:
                evidence.update(picked.issues)
            return PickChoiceRecords(picked.graph)
    owner_id = owner["id"] if owner else None
    foreign_owner = bool(owner and owner["fields"]["project"]["key"] != project)

    raw = evidence if evidence is not None else {}

    def collect() -> dict[str, Record]:
        records = choice_items(
            checkout,
            project,
            run,
            owner_id=owner_id,
            migrate=migrate and not foreign_owner,
            observe=True,
            evidence=raw,
            incomplete=incomplete,
            unavailable=unavailable,
            confirm=True,
        )
        if not TRACKER["info"].get("picks"):
            return records
        candidates = [
            key
            for key, item in records.items()
            if (
                (key == run or item.get("run") == run)
                if run is not None
                else item["status"] == "open" and item["kind"] != "guard"
            )
        ]
        return pick_context(checkout, records, raw, candidates)

    try:
        return collect()
    except RunChanged:
        raw.clear()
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
    required_only: bool = False,
) -> dict[str, Record]:
    def snapshot() -> tuple[dict[str, dict[str, Any]], dict[str, Record]]:
        missing: dict[str, list[dict[str, Any]]] = {}
        inactive_edges: dict[str, set[str]] = {}
        inventory = RunMembership(checkout, run if require_members and confirm else None)
        additional: set[str] = set()
        authorizers: set[str] = set()
        while True:
            hidden: set[str] = set()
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
                    required_only=required_only,
                    additional=frozenset(additional),
                    authorizers=frozenset(authorizers),
                    hidden=hidden,
                )
            graph = choice_evidence_records(issues, inactive_edges, inventory.verified_runs)
            attachments, attached_needs, attached_authorizers = choice_attachment_sources(
                issues, graph, missing, additional, hidden
            )
            if attachments:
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
            parents = attached_needs | {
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
            excluded_children: dict[tuple[str, str], dict[str, Any]] = {}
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
            more.update(
                key
                for key in attached_needs - additional
                if any(obligation_scopes(graph[key]))
                or graph[key].get("run")
                or graph[key].get("within")
            )
            if not more and not (attached_authorizers - authorizers):
                break
            additional.update(more)
            authorizers.update(attached_authorizers)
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
            inputs = attachments | {
                item["id"] for item in required_evidence_inputs(candidates, graph)
            }
            confirm_run_members(
                project, (issues[key] for key in sorted(inputs)), inventory.native_child_ids
            )
            inventory.confirm(issues)
        if confirm:
            confirmed_unverified: set[str] = set()
            confirmed_unknown: dict[str, str] = {}
            confirmed_exclusions: dict[tuple[str, str], dict[str, Any]] = {}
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
        inactive_missing: dict[str, dict[str, Any]] = {}
        for key, roles in missing.items():
            if key not in records:
                continue
            required = []
            for role in roles:
                bases: dict[str, Any] = {}
                if choice_inactive(role, records, bases=bases):
                    if role["id"] not in records:
                        inactive_missing[role["id"]] = bases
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
                    proofs = {
                        k: excluded_children.get((parent, k), inactive_missing.get(k))
                        for k in children
                        if k in inactive_missing or (parent, k) in excluded_children
                    }
                    if proofs:
                        # Hidden children certify absence through their owners,
                        # including reopenings that leave the same branch chosen.
                        records[parent]["childRevision"] = hashlib.sha256(
                            json.dumps(proofs, sort_keys=True, separators=(",", ":")).encode()
                        ).hexdigest()
                    records[parent]["nativeChildren"] = [k for k in children if k not in proofs]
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
        if TRACKER["info"].get("picks"):
            every = pick_context(
                checkout,
                every,
                evidence,
                [key for key, owner in every.items() if owner.get("choice")],
            )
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
    attachment_owner: Mapping[str, Any] | None = None,
    evaluating: frozenset[str] = frozenset(),
    exclusions: dict[str, tuple[str, str | None, str] | None] | None = None,
) -> Iterator[Mapping[str, Any]]:
    """Follow the inputs of required work and of the choices authorizing it."""
    if cache is None:
        cache = {}
    todo = [(item, True) for item in items]
    if attachment_owner is not None:
        todo.append((attachment_owner, False))
    seen: set[tuple[str, bool]] = set()
    sources: dict[str, list[str]] | None = None
    calls: dict[str, list[str]] | None = None

    def inactive(item: Mapping[str, Any]) -> bool:
        # Signing an exclusion requires the decision that authorizes it.
        return choice_inactive(
            item,
            every,
            check_evidence=exclusions is not None,
            evaluating=evaluating,
            cache=cache,
            bases=exclusions,
        )

    while todo:
        current, required = todo.pop()
        key = str(current["id"])
        if attachment_owner is not None and key == attachment_owner["id"]:
            required = False
        if (key, required) in seen:
            continue
        seen.add((key, required))
        yield current
        checked_work = required or attachment_owner is None
        inputs = list(current.get("choiceNeeds") or []) if checked_work else []
        inputs.extend(current.get("pickGates") or [])
        if (
            checked_work
            and current.get("choice")
            and any("{{" in line for line in current.get("verifyUsing") or [])
        ):
            if sources is None:
                sources = choice_sources(every)
            inputs.extend(sources.get(key, ()))
        if not required and attachment_owner is not None:
            # An attachment inherits explicit prerequisites at every level.
            # The ancestor's other children remain outside the required work.
            inputs.extend(
                n
                for n in applicable_needs(current)
                if not implicit_child(current, n, every.get(n) or {})
            )
        if required:
            inputs.extend(
                n for n in (current.get("pickAfter") or []) if not inactive(every.get(n) or {})
            )
            for n in applicable_needs(current):
                child = every.get(n)
                if child and implicit_child(current, n, child) and inactive(child):
                    continue
                inputs.append(n)
            if current.get("kind") == "root" or current.get("ownsRun"):
                if calls is None:
                    calls = members_by_owner(every)
                inputs.extend(n for n in calls.get(key, ()) if not inactive(every[n]))
        todo.extend((every[n], True) for n in inputs if n in every)
        ancestors = (
            choice_ancestors(current)
            if attachment_owner is None
            else (current.get(field) for field in ("run", "within", "parent"))
        )
        todo.extend((every[n], False) for n in ancestors if isinstance(n, str) and n in every)


def closing_choice_blocker(
    item: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    *,
    calls: Mapping[str, list[str]] | None = None,
    check_edges: bool = False,
    as_prerequisite: bool = False,
    ready: bool = False,
    picks: Any = None,
    working: bool = False,
    attachment: Callable[[Mapping[str, Any]], str | None] | None = None,
) -> str | None:
    """Check a close against the choices of the work it requires, even if Jira reports Done."""
    if picks is None:
        picks = getattr(every, "picks", None)
    if picks is not None:
        evaluating = (
            working
            and item.get("pick")
            and item["status"] == "in_progress"
            and picks.view(item)["reportable"]
        )
        if not evaluating and (gate := picks.blocker(item, closing=not ready)):
            return str(gate)
    if picks is not None:
        ancestor = item
        parents: set[str] = set()
        while (parent := ancestor.get("parent")) and parent not in (
            ancestor.get("run"),
            ancestor.get("within"),
        ):
            if parent in parents or parent not in every:
                break
            parents.add(parent)
            ancestor = every[parent]
            if wait := choice_blocker(ancestor, every):
                return wait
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
        if attachment is not None and (held := attachment(current)):
            return held
        run = every.get(current.get("run") or "") or {}
        if run.get("pickIdentity") and (picks is None or not picks.verified(run)):
            return str(run["id"])
        if current.get("unverifiedMembership") or (
            current.get("evidencePending")
            and (
                "pickGates" in current
                or current.get("calls")
                or current.get("kind") == "root"
                or current.get("ownsRun")
            )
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
            needed = every.get(n)
            if needed is None:
                return str(n)
            if implicit_child(current, n, needed) and choice_inactive(needed, every):
                continue
            # A completed ordinary intermediary satisfies its consumer. Walk
            # through it for choice evidence, even when an earlier task reopened.
            if (
                check_edges
                and needed.get("status") != "closed"
                and (
                    (key == item["id"] and not as_prerequisite)
                    or n in (current.get("nativeChildren") or [])
                    or current.get("calls")
                    or current.get("kind") == "root"
                    or current.get("ownsRun")
                )
            ):
                return str(n)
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
    *,
    exact: bool = False,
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
    exact_children: set[str] = set()
    if ident and (exact or PICK_INVENTORY in (parent_issue.get("properties") or {})):
        exact_children.update(exact_pick_children([ident])[ident])
    receipts: dict[str, list[ChildMoveReceipt]] = {}
    for receipt in parent_receipts(parent_issue):
        if receipt.address not in inactive:
            receipts.setdefault(receipt.address, []).append(receipt)
    observed_here = [
        k for k in observations.parents if observations.parent_key(k) == key and k not in inactive
    ]
    legacy = [names for names, parent in observations.unresolved() if parent == key]
    again = list(
        dict.fromkeys(
            [
                *again,
                *receipts,
                *observed_here,
                *(n for names in legacy for n in names),
                *sorted(exact_children),
            ]
        )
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
            if k in exact_children and fresh is not None and key != observed_parent:
                raise RunChanged(key)
            if fresh is None and (outstanding or k in exact_children):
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
            migration_hold = fresh is not None and migration_blocker(fresh, evidence=True)
            if migration_hold and not excluded(now):
                if first:
                    return [ident]
                out.append(ident)
            pick_hold = (
                fresh is not None
                and not TRACKER["info"].get("picks")
                and now["status"] == "closed"
                and staged_pick_hold(fresh)
            )
            if (
                fresh is not None
                and (now["status"] != "closed" or pick_hold or migration_hold)
                and choice_ancestors(now)
            ):
                exact_roles[ident] = choices.excluded_member(fresh, now)
            if pick_hold and not excluded(now):
                if first:
                    return [ident]
                out.append(ident)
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
        if c["id"] in out or excluded(c):
            continue
        if c["status"] != "closed":
            out.append(c["id"])
        elif c.get("migrationPending"):
            allocation = read_issue(str(c.get("allocationIdentity") or c["id"]))
            if allocation is None or migration_blocker(allocation, evidence=True):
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
    publication_owner = owner or parent_issue
    unfinished = unfinished_flat_inventory(publication_owner)
    props = publication_owner.get("properties") or {}
    if unfinished and (
        props.get(FLAT_STEP_COUNT) is not None or (props.get(PROPERTY) or {}).get("whole")
    ):
        return [publication_owner["key"]]
    supports_picks = bool(TRACKER["info"].get("picks"))
    if not supports_picks and (
        pending := unsupported_pick_need(parent_issue, checkout=root, closing=True)
    ):
        return [pending]
    attachment_holds: AttachmentHolds = {}
    if inherited := inherited_pick_hold(root, parent_issue, attachment_holds=attachment_holds):
        return [inherited]
    if supports_picks:
        pending, picked_owner = issue_pick_scope(parent_issue, owner=owner)
        if pending:
            picked = active_pick_read(root, project, parent_issue, owner=picked_owner)
            if picked is None:
                return [pending]
            current = picked.graph.every[key]
            blocked = closing_choice_blocker(
                current,
                picked.graph.every,
                check_edges=True,
                picks=picked.graph,
                attachment=check_attachments(root, picked.issues, attachment_holds),
            )
            if blocked:
                return [blocked]
            return open_children(
                root, project, key, picked.graph.every, (), set(), first, parent_issue
            )
        if (item.get("whenChoice") or item.get("choice")) and (
            pending := unsupported_pick_need(
                parent_issue,
                checkout=root,
                closing=True,
                choosing=bool(item.get("choice")),
                check_branches=False,
                verify_picks=True,
            )
        ):
            return [pending]
    scope = str(item.get("run") or key) if choice_run else key
    unavailable: dict[str, dict[str, Any]] = {}
    evidence: dict[str, dict[str, Any]] = {}
    every = (
        execution_items(
            root,
            project,
            scope,
            migrate=choice_run,
            evidence=evidence,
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
        if blocked := closing_choice_blocker(
            item,
            every,
            check_edges=True,
            attachment=check_attachments(root, evidence, attachment_holds),
        ):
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
    if unfinished and not out:
        out.append(publication_owner["key"])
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


def pick_change_history(issue: Mapping[str, Any], *, own_pick: bool) -> tuple[int, str] | None:
    """Identify changes even when Jira restored a value and reused its update time."""
    if "changelog" not in issue and not TRACKER["info"].get("picks"):
        return None
    unavailable = JiraError(
        409, "Could not confirm the pick evidence history on %s." % issue["key"]
    )
    history = issue.get("changelog")
    if not isinstance(history, dict) or history.get("startAt") != 0:
        raise unavailable
    total, latest = history.get("total"), history.get("histories")
    if (
        type(total) is not int
        or not isinstance(latest, list)
        or not 0 <= len(latest) <= total
        or (total and not latest)
    ):
        raise unavailable
    if not own_pick:
        return total, ""

    def last_edit(events: Iterable[Any]) -> str | None:
        for event in events:
            if not isinstance(event, dict):
                raise unavailable
            ident, changes = event.get("id"), event.get("items")
            if (
                not isinstance(ident, str)
                or not ident.isdecimal()
                or not changes
                or not isinstance(changes, list)
            ):
                raise unavailable
            fields = [
                change.get("fieldId") or change.get("field")
                for change in changes
                if isinstance(change, dict)
            ]
            if len(fields) != len(changes) or not all(isinstance(field, str) for field in fields):
                raise unavailable
            names = {str(field).casefold() for field in fields}
            # Jira may set or clear the resolution as part of a transition.
            if "status" not in names or not names <= {"status", "resolution"}:
                return ident
        return None

    # The embedded page starts with the newest change. A long sequence of
    # status transitions may require older pages to locate the last field edit.
    if edit := last_edit(latest):
        return total, edit
    end = total - len(latest)
    while end:
        start = max(0, end - 100)
        page = call(
            "GET", of(issue["id"], "changelog"), query={"startAt": start, "maxResults": end - start}
        )
        if not isinstance(page, dict) or page.get("startAt") != start or page.get("total") != total:
            raise unavailable
        events = page.get("values")
        if not isinstance(events, list) or len(events) != end - start:
            raise unavailable
        if edit := last_edit(reversed(events)):
            return total, edit
        end = start
    return total, ""


def pick_link_revision(issue: Mapping[str, Any]) -> str | None:
    """Find the newest native link edit, including when the expand window contains no links."""
    history = issue.get("changelog") or {}
    events = history.get("histories") or []
    remaining = (history.get("total") or 0) - len(events)
    while True:
        for event in events:
            if not isinstance(event, dict) or not isinstance(event.get("items"), list):
                raise IncompleteRun(str(issue["key"]), "its dependency history")
            if any(
                isinstance(change, dict) and str(change.get("field")).casefold() == "link"
                for change in event["items"]
            ):
                if not isinstance(event.get("id"), str):
                    raise IncompleteRun(str(issue["key"]), "its dependency history")
                return str(event["id"])
        if remaining <= 0:
            return None
        start = max(0, remaining - 100)
        page = call(
            "GET",
            of(str(issue["id"]), "changelog"),
            query={"startAt": start, "maxResults": remaining - start},
        )
        if (
            not isinstance(page, dict)
            or page.get("startAt") != start
            or page.get("total") != history.get("total")
            or not isinstance(values := page.get("values"), list)
            or len(values) != remaining - start
        ):
            raise IncompleteRun(str(issue["key"]), "its dependency history")
        remaining, events = start, values[::-1]


class PickIssueRevision(NamedTuple):
    """The Jira issue revision captured when reading a pick's inputs."""

    native_id: str
    project: str
    parent_id: int | None
    updated: datetime.datetime
    status: str
    status_category: str
    summary: str
    description: str
    blocking_links: tuple[str, ...]
    link_revision: str | None
    revision: str | None
    claim_writes: tuple[str, ...]
    pick_properties: Record
    content_digest: str
    history: tuple[int, str] | None
    work_updated: datetime.datetime

    @classmethod
    def from_issue(cls, issue: Mapping[str, Any]) -> "PickIssueRevision":
        """Capture an exact issue response that requested properties."""
        fields = issue.get("fields") or {}
        project = (fields.get("project") or {}).get("key")
        updated = moment(fields.get("updated"))
        props = issue.get("properties", {})
        status_field = fields.get("status") or {}
        status = status_field.get("name")
        category = (status_field.get("statusCategory") or {}).get("key")
        links = fields.get("issuelinks")
        if (
            not project
            or updated is None
            or not isinstance(status, str)
            or not isinstance(category, str)
            or not isinstance(links, list)
            or not isinstance(props, dict)
        ):
            raise JiraError(
                409, "Could not confirm the pick evidence revision on %s." % issue["key"]
            )
        parent_id = None
        if (parent := fields.get("parent")) is not None:
            ident = str(parent.get("id")) if isinstance(parent, dict) else ""
            if not re.fullmatch(r"[1-9][0-9]{0,15}", ident) or int(ident) >= 2**53:
                raise JiraError(
                    409, "Could not confirm the pick evidence parent on %s." % issue["key"]
                )
            parent_id = int(ident)
        blocking_links = []
        for link in links:
            if not isinstance(link, dict) or not isinstance(link.get("type"), dict):
                raise JiraError(409, "Could not confirm a pick evidence link on %s." % issue["key"])
            if (link.get("type") or {}).get("name") != "Blocks":
                continue
            ident = str(link.get("id"))
            directions = [side for side in ("inward", "outward") if link.get(side + "Issue")]
            if (
                not re.fullmatch(r"[1-9][0-9]{0,15}", ident)
                or int(ident) >= 2**53
                or len(directions) != 1
            ):
                raise JiraError(409, "Could not confirm a pick evidence link on %s." % issue["key"])
            blocking_links.append(directions[0] + ":" + ident)
        revision = None
        if "dotdiw.revision" in props:
            marker = props["dotdiw.revision"]
            if not isinstance(marker, dict) or not isinstance(marker.get("value"), str):
                raise JiraError(409, "Could not confirm the Dotdiw revision on %s." % issue["key"])
            revision = marker["value"]
        writes = tuple(sorted(key for key in props if key.startswith(WRITE)))
        pick_properties: Record = {}
        for name in (PICK_INVENTORY, PICK_MEMBER):
            if name in props:
                if not isinstance(props[name], dict):
                    raise JiraError(
                        409, "Could not confirm the pick properties on %s." % issue["key"]
                    )
                pick_properties[name] = sorted(props[name].items())
        # The exact REST check must distinguish changed evidence even when
        # Jira preserves the timestamp or an existing property key.
        content = {
            "summary": fields.get("summary"),
            "description": plain(fields.get("description")),
            "metadata": props.get(PROPERTY),
            "claimWrites": {name: props[name] for name in complete_writes(props)},
        }
        if decisions := {
            name: props[name]
            for name in props
            if name.startswith(
                (CHOICE_WRITE, CHOICE_CONFIRMATION, CHOICE_ADMITTED, CHOICE_CANCELLED)
            )
        }:
            content["choices"] = decisions
        if children := sorted(name for name in props if name.startswith(PICK_CHILD_OBSERVATION)):
            content["childObservations"] = children
        encoded = json.dumps(content, sort_keys=True, separators=(",", ":"))
        return cls(
            str(issue["id"]),
            project,
            parent_id,
            updated,
            status,
            category,
            fields.get("summary") or "",
            plain(fields.get("description")),
            tuple(sorted(blocking_links)),
            pick_link_revision(issue),
            revision,
            writes,
            pick_properties,
            hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
            pick_change_history(
                issue,
                own_pick=isinstance(member := props.get(PICK_MEMBER), dict)
                and "condition" in member,
            ),
            moment(discussion_work_updated(issue)) or updated,
        )

    def expression_fields(self) -> Record:
        """Represent the same revision in the queued check and its durable receipt."""
        ident = property_target(self.native_id)
        if ident >= 2**53:
            raise ValueError("A Jira expression cannot address this evidence issue ID exactly")
        return {
            "id": ident,
            "project": self.project,
            "parentId": self.parent_id,
            "updated": self.updated.astimezone(datetime.UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "status": self.status,
            "statusCategory": self.status_category,
            "summary": self.summary,
            "description": self.description,
            "blockingLinks": self.blocking_links,
            "linkRevision": self.link_revision,
            "revision": self.revision,
            "claimWrites": self.claim_writes,
            "pickProperties": self.pick_properties,
        }


def pick_revision_digest(
    evidence: Mapping[str, PickIssueRevision], *, closed_pick: str | None = None
) -> str:
    """Identify the compared tracker evidence without copying it into a receipt."""
    rows = []
    for ident, revision in sorted(evidence.items()):
        row = dict(revision.expression_fields(), content=revision.content_digest)
        row["updated"] = (
            revision.work_updated.astimezone(datetime.UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        if revision.history is not None:
            count, last_edit = revision.history
            row["history"] = last_edit if ident == closed_pick else count
        if ident == closed_pick:
            # A report can be replayed after Jira has closed its task and
            # lost the reply. Preserve the task's other evidence in that check.
            for field in ("updated", "status", "statusCategory"):
                del row[field]
        rows.append(row)
    encoded = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def expression_json(encoded: str) -> str:
    """Pass JSON through Jira's string literal without changing its escapes."""
    return "JSON.parse('" + encoded.replace("'", r"\u0027") + "')"


# A property job compares the write receipt and as many child collections as
# Jira allows. Exact reads on both sides include every recorded collection.
PICK_EXPRESSION_ISSUES = 5
PICK_EXPRESSION_LENGTH = 10_000
# Leave one operation for executing the queued receipt.
PICK_EXPRESSION_OPERATIONS = 9


def check_pick_expression(expression: str) -> None:
    if len(expression.encode("utf-16-le")) // 2 > PICK_EXPRESSION_LENGTH:
        raise JiraError(409, "Jira's pick evidence exceeds the confirmation expression limit.")


def pick_property_clocks(ids: Iterable[str], site: str) -> dict[str, str | None]:
    """Capture the native property revision for each participant of one property job."""
    expected = set(ids)
    reply = call(
        "POST",
        "/rest/api/3/expression/evaluate",
        {
            "context": {
                "custom": {
                    "inputs": [
                        {"type": "issue", "id": property_target(ident)}
                        for ident in sorted(expected)
                    ]
                }
            },
            "expression": "inputs.map(i => [i.id, i.properties.updated()?.toISOString()])",
        },
        expected_site=site,
    )
    actual: dict[str, str | None] = {}
    values = reply.get("value") if isinstance(reply, dict) else None
    if isinstance(values, list):
        for row in values:
            if (
                not isinstance(row, list)
                or len(row) != 2
                or type(row[0]) is not int
                or str(row[0]) not in expected
                or str(row[0]) in actual
                or (row[1] is not None and not isinstance(row[1], str))
            ):
                raise JiraError(409, "Jira returned unverified pick property revisions.")
            actual[str(row[0])] = row[1]
    if actual.keys() != expected:
        raise JiraError(409, "Jira omitted pick property revisions.")
    return actual


def pick_revision_check(
    evidence: Sequence[PickIssueRevision],
    owner: str,
    children: Mapping[str, list[str]],
    terminal_property: str | None = None,
    *,
    property_clocks: Mapping[str, str | None] | None = None,
    property_reads: int = 1,
    pick: str | None = None,
) -> str:
    """Check the same native inputs inside the property job that publishes the result."""
    if (
        not evidence
        or len(evidence) > PICK_EXPRESSION_ISSUES
        or len({source.native_id for source in evidence}) != len(evidence)
        or not children.keys() <= {source.native_id for source in evidence}
    ):
        raise JiraError(409, "Jira cannot confirm this many distinct pick evidence issues.")
    capacity = (
        PICK_EXPRESSION_OPERATIONS
        - sum(source.native_id != owner for source in evidence)
        - property_reads
    )
    # Preserve both settlement targets in the queued comparison. Additional
    # collections always remain bound to the receipt's exact evidence reads.
    primary = [native for native in (owner, pick) if native is not None and native in children]
    if len(primary) > capacity:
        raise JiraError(409, "Jira cannot verify the run and pick children in this report.")
    secondary = sorted(children.keys() - set(primary))
    job_children = {native: children[native] for native in (primary + secondary)[:capacity]}
    remaining = capacity - len(job_children)
    # REST supplies link history on both sides of the write. Jira expressions
    # can omit the same issue's native link events.
    guarded = [
        (index, field) for field in ("parent", "revision") for index in range(len(evidence))
    ][:remaining]
    inputs = []
    for index, source in enumerate(evidence):
        fields = source.expression_fields()
        for field in ("parent", "revision"):
            fields[field + "Checked"] = (index, field) in guarded
        if property_clocks is not None:
            for name in ("blockingLinks", "claimWrites", "pickProperties", "revision"):
                fields.pop(name)
            fields["propertiesAt"] = property_clocks[source.native_id]
        inputs.append(fields)
    clock = (
        "s?.properties.updated()?.toISOString()"
        if property_clocks is not None
        else "s?.properties['dotdiw.revision']?.value"
    )
    compare = "expected.propertiesAt" if property_clocks is not None else "expected.revision"
    sources = [
        "issue" if source.native_id == owner else f"new Issue({property_target(source.native_id)})"
        for source in evidence
    ]
    reads = "".join(f"let s{i} = {expression}; " for i, expression in enumerate(sources))
    comparisons = []
    for i in range(len(sources)):
        parent = f"s{i}?.parent?.id" if (i, "parent") in guarded else "null"
        revision = clock.replace("s?", f"s{i}?") if (i, "revision") in guarded else "null"
        comparisons.append(f"verify(s{i}, inputs[{i}], {parent}, {revision})")
    checks = " && ".join(comparisons)
    terminal = (
        f" && issue.properties[{json.dumps(terminal_property)}] == null"
        if terminal_property
        else ""
    )
    # The property endpoint requires constant complexity even when the filter
    # names a single issue. Check only the known child collections, without
    # threading Jira issue reads through a dynamically filtered array.
    checked_children = [
        f"JSON.stringify(s{index}.childIssues.map(c => '' + c.id).sort()) "
        f"== JSON.stringify(childSets[{json.dumps(source.native_id)}])"
        for index, source in enumerate(evidence)
        if source.native_id in job_children
    ]
    children_agree = " && ".join(checked_children) or "true"
    return (
        f"let childSets = {expression_json(json.dumps(job_children))}; "
        f"let inputs = {expression_json(json.dumps(inputs, separators=(',', ':')))}; "
        f"{reads}"
        f"let childrenAgree = {children_agree}; "
        "let verify = (source, expected, parent, revision) => "
        "source != null && source.id == expected.id "
        "&& source.key.slice(0, expected.project.length + 1) == expected.project + '-' "
        "&& (!expected.parentChecked || parent == expected.parentId) "
        f"&& (!expected.revisionChecked || revision == {compare}) "
        "&& source.updated.toISOString() == expected.updated "
        "&& source.status.name == expected.status "
        "&& source.status.category.key == expected.statusCategory "
        "&& source.summary == expected.summary "
        "&& (source.description?.plainText ?? '') == expected.description; "
        f"let evidenceMatches = childrenAgree && {checks}{terminal}; "
    )


def pick_report_expression(
    evidence: Sequence[PickIssueRevision],
    value: Record,
    *,
    terminal_property: str | None = None,
    verify_inventory: bool = False,
) -> str:
    """Compare the report owner's native inventory when reserving the result."""
    encoded = json.dumps(value, separators=(",", ":"))
    if len(encoded.encode()) > 32_768:
        raise ValueError("A Jira pick report exceeds the issue property limit")
    owner = str(value.get("run") or "")
    checks = pick_revision_check(
        evidence,
        owner,
        {},
        terminal_property,
        property_reads=int(verify_inventory) + int(terminal_property is not None),
    )
    inventory = json.dumps(PICK_INVENTORY)
    if verify_inventory:
        checks += (
            f"let actual = issue.properties[{inventory}]; "
            "let ordered = [['guard', actual?.guard], ['picks', actual?.picks], "
            "['version', actual?.version]]; "
            "let rolesAgree = JSON.stringify(ordered) == "
            f"JSON.stringify(inputs[0].pickProperties[{inventory}]); "
        )
    permitted = "evidenceMatches && rolesAgree" if verify_inventory else "evidenceMatches"
    return (
        "[0].map(ignored => { "
        f"{checks}if ({permitted}) {{ return {expression_json(encoded)}; }} "
        "else { throw 'Dotdiw pick evidence changed'; } })[0]"
    )


class PickReportSlot(NamedTuple):
    """Reserve one result on a verified run, then confirm its full evidence."""

    site: str
    owner: IssueTarget
    pick: IssueTarget
    caller: IssueTarget | None
    basis: str

    def property_name(self, observation: Mapping[str, str] | None = None) -> str:
        property_target(self.owner.native_id)
        property_target(self.pick.native_id)
        if self.caller is not None:
            property_target(self.caller.native_id)
        if not self.basis:
            raise ValueError("A Jira pick report needs the checked basis")
        if observation is None:
            # Opposing terminal answers for the same basis contend for one property.
            prefix, identity = PICK_TERMINAL_REPORT, self.basis
        else:
            # An identical unavailable-evidence report can recover the same property.
            prefix = PICK_OBSERVATION
            identity = json.dumps(
                [self.basis, dict(observation)], sort_keys=True, separators=(",", ":")
            )
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        return prefix + self.pick.native_id + "." + digest

    def identities(self) -> Record:
        return {
            "site": self.site,
            "project": self.owner.project,
            "run": self.owner.native_id,
            "pick": self.pick.native_id,
            "within": self.caller.native_id if self.caller else None,
            "basis": self.basis,
        }

    def verify_targets(self) -> list[dict[str, Any]]:
        cfg = config()
        if cfg is None or cfg[0] != self.site:
            raise JiraError(0, "The pick report is bound to a different Jira site")
        targets = [self.owner, self.pick]
        if self.caller is not None:
            targets.append(self.caller)
        if any(target.project != self.owner.project for target in targets) or len(
            {target.native_id for target in targets}
        ) != len(targets):
            raise JiraError(409, "Could not confirm the distinct participants of the pick report")
        confirmed: list[dict[str, Any]] = []
        for target in targets:
            try:
                issue = call(
                    "GET",
                    of(target.native_id),
                    query=full_issue_query(),
                    no_redirect=True,
                    expected_site=self.site,
                )
            except JiraError as error:
                if error.status != 404:
                    raise
                issue = None
            if (
                not isinstance(issue, dict)
                or issue.get("id") != target.native_id
                or ((issue.get("fields") or {}).get("project") or {}).get("key") != target.project
            ):
                raise JiraError(
                    404, "%s (Jira ID %s) could not be confirmed." % (target.key, target.native_id)
                )
            confirmed.append(normalize_issue_order(issue))
        owner, pick, *calls = confirmed
        _, picks = native_pick_inventory(owner)
        if pick["id"] not in picks:
            raise IncompleteRun(owner["key"], pick["key"])
        verify_pick_roles(owner, pick, calls[0] if calls else None, self.site)
        return confirmed

    def submit(
        self,
        result: Literal["pass", "filter-out", "undetermined"],
        provenance: Mapping[str, str],
        evidence: Sequence[PickIssueRevision] = (),
        *,
        skipped_after: frozenset[str] = frozenset(),
        checked_children: Mapping[str, list[str]] | None = None,
    ) -> "PickReportSubmission":
        """Reserve the result on the run owner without publishing it as a report."""
        if result not in ("pass", "filter-out", "undetermined"):
            raise ValueError("Expected pass, filter-out, or undetermined")
        if not valid_pick_provenance(provenance):
            raise ValueError(
                "A pick report needs its evidence reference, version and observation time"
            )
        observation = dict(provenance) if result == "undetermined" else None
        name = self.property_name(observation)
        participants = self.verify_targets()
        owner, pick, *_ = participants
        declared = pick["properties"][PICK_MEMBER]
        expected = {source.native_id: source for source in evidence}
        if len(expected) != len(evidence):
            raise ValueError("A Jira pick report needs one revision per evidence issue")
        for field in ("after", "gates"):
            ids = declared.get(field, [])
            if not isinstance(ids, list) or any(
                not isinstance(ident, str)
                or (ident not in expected and (field != "after" or ident not in skipped_after))
                for ident in ids
            ):
                raise IncompleteRun(owner["key"], "the pick's prerequisite revisions")
        for issue in participants:
            checked = PickIssueRevision.from_issue(issue)
            if expected.setdefault(checked.native_id, checked) != checked:
                raise JiraError(409, "The pick evidence changed on %s." % issue["key"])
        value = {
            **self.identities(),
            "submission": os.urandom(16).hex(),
            "result": result,
            "checkedIssues": sorted(expected),
            "checkedRevision": pick_revision_digest(expected),
            "completionRevision": pick_revision_digest(expected, closed_pick=self.pick.native_id),
            **provenance,
        }
        if checked_children:
            if not checked_children.keys() <= expected.keys():
                raise IncompleteRun(owner["key"], "its native child evidence")
            value["checkedChildren"] = dict(checked_children)
        if len(expected) > PICK_EXPRESSION_ISSUES:
            raise JiraError(409, "Jira cannot confirm this many distinct pick evidence issues.")
        task = submit_property_comparison(
            self.owner.native_id,
            name,
            None,
            expression=self.admit(value, expected, observation),
            expected_site=self.site,
        )
        return PickReportSubmission(self, task, value, observation)

    def publication_expression(
        self,
        candidate: Record,
        checked: Mapping[str, PickIssueRevision],
        clocks: Mapping[str, str | None],
        observation: Mapping[str, str] | None = None,
        *,
        filtered: bool = False,
    ) -> str:
        name = self.property_name(observation)
        checks = pick_revision_check(
            list(checked.values()),
            self.owner.native_id,
            candidate.get("checkedChildren") or {},
            property_clocks=clocks,
            pick=self.pick.native_id,
        )
        head = f"[0].map(ignored => {{ {checks}"
        scope = f"if (issue.id == {property_target(self.owner.native_id)} "
        if filtered:
            receipt = pick_filter_receipt(name, candidate)
            expected = json.dumps(receipt["submission"])
            proof = json.dumps(PICK_EVIDENCE_CONFIRMED + name)
            expression = (
                f"{head}let proof = issue.properties[{proof}]; {scope}"
                "&& proof != null && proof.result == 'filter-out' "
                f"&& proof.submission == {expected}"
            )
        else:
            receipt = pick_evidence_receipt(candidate)
            expression = (
                f"{head}let pending = issue.properties[{json.dumps(name)}]; {scope}"
                "&& pending != null "
                f"&& pending.submission == {json.dumps(receipt['submission'])} "
                f"&& pending.result == {json.dumps(receipt['result'])} "
                f"&& pending.checkedRevision == {json.dumps(receipt['checkedRevision'])} "
                f"&& pending.completionRevision == {json.dumps(receipt['completionRevision'])}"
            )
        expression += (
            " && evidenceMatches) { "
            f"return {expression_json(json.dumps(receipt))}; "
            "} else { throw 'Dotdiw pick evidence changed'; } })[0]"
        )
        check_pick_expression(expression)
        return expression

    def admit(
        self,
        candidate: Record,
        checked: Mapping[str, PickIssueRevision],
        observation: Mapping[str, str] | None,
    ) -> str:
        """Encode every required phase before it can reserve an outcome."""
        expression = pick_report_expression(
            [checked[self.owner.native_id]],
            candidate,
            terminal_property=self.property_name() if observation is not None else None,
            verify_inventory=True,
        )
        check_pick_expression(expression)
        clocks = dict.fromkeys(checked, "0000-00-00T00:00:00.000Z")
        self.publication_expression(candidate, checked, clocks, observation)
        if candidate["result"] == "filter-out":
            self.publication_expression(candidate, checked, clocks, filtered=True)
        return expression

    def confirm_evidence(
        self, observation: Mapping[str, str] | None = None
    ) -> "PickReportSubmission | None":
        """Publish a reserved result only after confirming its entire recorded snapshot."""
        candidate = self.read(observation)
        if candidate is None:
            raise JiraError(409, "No stored pick result to confirm.")
        if candidate.get("evidenceConfirmed") is True:
            return None
        name = self.property_name(observation)
        checked: dict[str, PickIssueRevision] = {}
        clocks = pick_property_clocks(candidate["checkedIssues"], self.site)
        self.verify_revision(candidate, self.verify_targets(), revisions=checked)
        expression = self.publication_expression(candidate, checked, clocks, observation)
        value = dict(candidate, evidenceConfirmed=True)
        task = submit_property_comparison(
            self.owner.native_id,
            PICK_EVIDENCE_CONFIRMED + name,
            None,
            expression=expression,
            expected_site=self.site,
        )
        return PickReportSubmission(self, task, value, observation)

    def read(
        self, observation: Mapping[str, str] | None = None, *, require_current: bool = False
    ) -> Record | None:
        """Recover the exact report, optionally rechecking the evidence before settlement."""
        name = self.property_name(observation)
        self.verify_targets()
        try:
            found = call(
                "GET",
                of(self.owner.native_id, "properties", name),
                no_redirect=True,
                expected_site=self.site,
            )
        except JiraError as error:
            if error.status != 404:
                raise
            # Jira can use 404 for a hidden issue. Verify the participants
            # again before returning an absent property.
            self.verify_targets()
            return None
        value = (
            self.decode(name, found.get("value"))
            if isinstance(found, dict) and found.get("key") == name
            else self.decode(name, None)
        )
        participants = self.verify_targets()
        props = participants[0].get("properties") or {}
        if props.get(name) != value:
            raise JiraError(409, "The Jira pick reservation changed while it was read.")
        proof = props.get(PICK_EVIDENCE_CONFIRMED + name)
        if proof is not None:
            if proof != pick_evidence_receipt(value):
                raise JiraError(409, "Jira returned a different pick evidence confirmation.")
            value = dict(value, evidenceConfirmed=True)
        if require_current:
            self.verify_revision(value, participants)
        return value

    def finish_task(
        self,
        checkout: str,
        result: Literal["pass", "filter-out"],
        *,
        authorize: Callable[[], Any] | None = None,
    ) -> Record:
        """Resume a confirmed terminal report's exact task close."""
        accepted = self.read()
        if (
            accepted is None
            or accepted.get("evidenceConfirmed") is not True
            or accepted["result"] != result
        ):
            raise JiraError(409, "The Jira pick has no confirmed matching terminal report.")
        observations = ObservedParents(checkout)

        def checked_pick() -> dict[str, Any]:
            participants = self.verify_targets()
            if result == "filter-out":
                if not admitted_filter(participants[0], self.basis):
                    raise JiraError(409, "The Jira run's filter disposition has not been admitted.")
                _, issue, _ = self.checked_filter(checkout, require_closed_pick=False)
            else:
                verified = self.verify_revision(accepted, participants, allow_closed_pick=True)
                issue = verified[1]
            children = open_children(
                checkout, self.pick.project, issue["key"], {}, (), set(), True, issue
            )
            if children:
                raise JiraError(409, "%s still requires %s." % (issue["key"], children[0]))
            current = self.pick.read(observations)
            if close_inputs_changed(issue, current) or (
                PickIssueRevision.from_issue(current) != PickIssueRevision.from_issue(issue)
            ):
                raise CloseInputsChanged(current)
            return current

        issue = checked_pick()
        target = IssueTarget.from_issue(issue, self.pick.project)
        if record(issue)["status"] != "closed":

            def before_close() -> None:
                if authorize is not None:
                    authorize()
                current = checked_pick()
                if close_inputs_changed(issue, current):
                    raise CloseInputsChanged(current)

            def after_close(_: dict[str, Any]) -> None:
                checked_pick()

            if not close_one(
                target,
                None,
                observations,
                before_transition=before_close,
                after_transition=after_close,
                expected_site=self.site,
            ):
                raise JiraError(409, "%s could not be confirmed closed." % target.key)
        item = public_record(checked_pick())
        if item["status"] != "closed":
            raise JiraError(409, "%s could not be confirmed closed." % target.key)
        return item

    def reserve_filter(self, checkout: str) -> PropertyTask | None:
        """Reserve one containing-run disposition, bound to the confirmed report."""
        owner, _, _ = self.checked_filter(
            checkout, require_closed_pick=False, replace_withdrawn=True
        )
        props = owner.get("properties") or {}
        previous = props.get(PICK_FILTER)
        if previous and previous.get("report") == self.property_name():
            return None
        stored = props.get(self.property_name()) or {}
        checked: dict[str, PickIssueRevision] = {}
        clocks = pick_property_clocks(stored["checkedIssues"], self.site)
        self.verify_revision(
            dict(stored, evidenceConfirmed=True), self.verify_targets(), revisions=checked
        )
        if previous and admitted_filter(self.owner.read()):
            raise JiraError(409, "The previous Jira filter disposition was already admitted.")
        expression = self.publication_expression(stored, checked, clocks, filtered=True)
        return submit_property_comparison(
            self.owner.native_id,
            PICK_FILTER,
            previous,
            expression=expression,
            expected_site=self.site,
        )

    def finish_filtered_run(self, checkout: str) -> Record:
        """Close the containing run after its exact filter disposition is durable."""

        def pending_root() -> dict[str, Any]:
            owner, _, _ = self.checked_filter(checkout, require_closed_pick=True)
            if not admitted_filter(owner, self.basis):
                raise JiraError(409, "The Jira run's filter disposition has not been admitted.")
            return owner

        issue = pending_root()
        target = IssueTarget.from_issue(issue, self.owner.project)
        if record(issue)["status"] != "closed":

            def before_close() -> None:
                current = pending_root()
                if close_inputs_changed(issue, current):
                    raise CloseInputsChanged(current)

            if not close_one(
                target,
                None,
                ObservedParents(checkout),
                before_transition=before_close,
                after_transition=lambda applied: check_filtered_run_requirements(
                    checkout, self.owner.project, applied, native_pick_inventory(applied)[0]
                ),
                expected_site=self.site,
            ):
                raise JiraError(409, "%s could not be confirmed closed." % target.key)
        item = public_record(pending_root())
        if item["status"] != "closed":
            raise JiraError(409, "%s could not be confirmed closed." % target.key)
        item["filteredBy"] = self.pick.receipt_id()
        return item

    def checked_filter(
        self, checkout: str, *, require_closed_pick: bool, replace_withdrawn: bool = False
    ) -> tuple[dict[str, Any], dict[str, Any], Record]:
        """Require an activated pour, an accepted filter, and other completion requirements."""
        accepted = self.read()
        if (
            accepted is None
            or accepted.get("evidenceConfirmed") is not True
            or accepted["result"] != "filter-out"
        ):
            raise JiraError(409, "The Jira pick has no confirmed filter-out report.")
        participants = self.verify_targets()
        owner, pick, *_ = participants
        props = owner.get("properties") or {}
        reservation = pick_filter_receipt(self.property_name(), accepted)
        saved = props.get(PICK_FILTER)
        if PICK_FILTER in props and saved != reservation:
            current = (
                pick_run_read(checkout, self.owner.project, self.owner.native_id)
                if replace_withdrawn and record(owner)["status"] != "closed"
                else None
            )
            raw = current.graph.every.get(owner["key"]) if current is not None else None
            if not raw or raw.get("filteredBy") or admitted_filter(owner):
                raise JiraError(409, "%s already has another filter disposition." % owner["key"])
        if require_closed_pick and record(pick)["status"] != "closed":
            raise JiraError(409, "%s has an unfinished filter-out task." % pick["key"])
        if not saved or saved != reservation:
            owner, pick, *_ = self.verify_revision(accepted, participants, allow_closed_pick=True)
        # Once recorded, the disposition ends the run. A later unrelated
        # prerequisite can hold its native close without withdrawing it.
        root = owner["key"]
        guard, _ = native_pick_inventory(owner)
        held = fetch_here(guard, self.owner.project)
        if not held or not pick_guard_released(owner, held):
            raise IncompleteRun(root, "its released pick pour guard")
        check_filtered_run_requirements(checkout, self.owner.project, owner, guard)
        final = self.verify_targets()
        if (
            close_inputs_changed(owner, final[0])
            or close_inputs_changed(pick, final[1])
            or PickIssueRevision.from_issue(final[1]) != PickIssueRevision.from_issue(pick)
        ):
            raise CloseInputsChanged(final[0])
        return final[0], final[1], reservation

    def verify_revision(
        self,
        report: Record,
        participants: list[dict[str, Any]],
        *,
        allow_closed_pick: bool = False,
        revisions: dict[str, PickIssueRevision] | None = None,
    ) -> list[dict[str, Any]]:
        def read_input(ident: str) -> PickIssueRevision:
            issue = call(
                "GET",
                of(ident),
                query=full_issue_query(),
                no_redirect=True,
                expected_site=self.site,
            )
            if not isinstance(issue, dict) or issue.get("id") != ident:
                raise JiraError(409, "Could not confirm the pick evidence issue %s." % ident)
            return PickIssueRevision.from_issue(issue)

        checked = {issue["id"]: PickIssueRevision.from_issue(issue) for issue in participants}
        additional = [ident for ident in report["checkedIssues"] if ident not in checked]
        checked.update((ident, read_input(ident)) for ident in additional)
        if (children := report.get("checkedChildren")) and exact_pick_children(
            children, site=self.site
        ) != children:
            raise JiraError(409, "The stored pick report's native children have changed.")
        closed = allow_closed_pick and checked[self.pick.native_id].status_category == "done"
        expected = report["completionRevision"] if closed else report["checkedRevision"]
        if (
            pick_revision_digest(checked, closed_pick=self.pick.native_id if closed else None)
            != expected
        ):
            raise JiraError(409, "The stored pick report's evidence has changed.")

        # Jira reads the issues separately. Recheck the inputs in reverse
        # order to detect changes during the first scan.
        if any(read_input(ident) != checked[ident] for ident in reversed(additional)):
            raise JiraError(409, "The stored pick report's evidence has changed.")
        confirmed = self.verify_targets()
        if any(PickIssueRevision.from_issue(issue) != checked[issue["id"]] for issue in confirmed):
            raise JiraError(409, "The stored pick report's evidence has changed.")
        if allow_closed_pick:
            name = self.property_name()
            properties = confirmed[0].get("properties") or {}
            if properties.get(name) != {
                key: value for key, value in report.items() if key != "evidenceConfirmed"
            } or properties.get(PICK_EVIDENCE_CONFIRMED + name) != pick_evidence_receipt(report):
                raise JiraError(409, "The Jira pick confirmation changed before the task closed.")
        if revisions is not None:
            revisions.update(checked)
        return confirmed

    def decode(self, name: str, value: Any) -> Record:
        """Validate a report taken from an exact property or a verified run snapshot."""
        identity = self.identities()
        if (
            not isinstance(value, dict)
            or not identity.keys() <= value.keys()
            or any(value[field] != actual for field, actual in identity.items())
            or value.get("result") not in ("pass", "filter-out", "undetermined")
        ):
            raise JiraError(409, "Could not confirm the identity of the stored pick report")
        submission = value.get("submission")
        if not isinstance(submission, str) or not re.fullmatch(r"[0-9a-f]{32}", submission):
            raise JiraError(409, "Could not confirm the submission of the stored pick report")
        provenance = {
            key: v
            for key, v in value.items()
            if key
            not in (
                *identity,
                "submission",
                "result",
                "checkedIssues",
                "checkedChildren",
                "checkedRevision",
                "completionRevision",
            )
        }
        if not valid_pick_provenance(provenance):
            raise JiraError(409, "Could not confirm the provenance of the stored pick report")
        if name != self.property_name(provenance if value["result"] == "undetermined" else None):
            raise JiraError(409, "Could not confirm the identity of the stored pick report")
        checked = value.get("checkedIssues")
        children = value.get("checkedChildren", {})
        required = {
            ident for ident in (identity["run"], identity["pick"], identity["within"]) if ident
        }
        if (
            not isinstance(checked, list)
            or any(
                not isinstance(ident, str)
                or not re.fullmatch(r"[1-9][0-9]{0,15}", ident)
                or int(ident) >= 2**53
                for ident in checked
            )
            or checked != sorted(set(checked))
            or not required.issubset(checked)
            or not isinstance(children, dict)
            or not children.keys() <= set(checked)
            or any(
                not isinstance(ids, list)
                or any(
                    not isinstance(child, str)
                    or not child.isdecimal()
                    or not 0 < int(child) < 2**53
                    for child in ids
                )
                or ids != sorted(set(ids))
                for ids in children.values()
            )
            or any(
                not isinstance(digest := value.get(field), str)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                for field in ("checkedRevision", "completionRevision")
            )
        ):
            raise JiraError(409, "Could not confirm the evidence of the stored pick report")
        return value


def pick_evidence_receipt(candidate: Record) -> Record:
    return {
        key: candidate[key]
        for key in (
            "submission",
            "result",
            "checkedRevision",
            "completionRevision",
            "checkedChildren",
        )
        if key in candidate
    }


def pick_filter_receipt(name: str, report: Record) -> Record:
    return {
        "report": name,
        "pick": report["pick"],
        "submission": report["submission"],
        "checkedRevision": report["checkedRevision"],
    }


def admitted_filter(issue: Mapping[str, Any], basis: str | None = None) -> bool:
    props = issue.get("properties") or {}
    receipt = props.get(PICK_FILTER)
    if (
        not isinstance(receipt, dict)
        or not isinstance(submission := receipt.get("submission"), str)
        or not isinstance(report := receipt.get("report"), str)
    ):
        return False
    candidate = props.get(report)
    if basis is not None and (not isinstance(candidate, dict) or candidate.get("basis") != basis):
        return False
    return props.get(PICK_FILTER_ADMITTED + submission) == receipt


class PickReportSubmission(NamedTuple):
    """A native task and the exact report it was asked to publish."""

    slot: PickReportSlot
    task: PropertyTask
    value: Record
    observation: Mapping[str, str] | None

    def confirm(self) -> Record | None:
        """Confirm this exact report on its owner and reread its evidence."""
        if self.task.site != self.slot.site:
            raise JiraError(409, "The pick report task belongs to a different Jira site")
        native = self.slot.owner.native_id
        name = self.slot.property_name(self.observation)
        expected_evidence = self.value.get("evidenceConfirmed") is True
        if expected_evidence:
            name = PICK_EVIDENCE_CONFIRMED + name
        if self.task.native_id != native or self.task.property_name != name:
            raise JiraError(409, "Jira did not confirm the exact pick report recipient")
        reply = read_property_task(self.task)
        if reply["status"] != "COMPLETE":
            return None
        if not property_update_count(native, reply.get("result")):
            return None
        report = self.slot.read(self.observation, require_current=True)
        if report is not None and not expected_evidence:
            report.pop("evidenceConfirmed", None)
        if report != self.value:
            raise JiraError(409, "Jira did not return the exact submitted pick report")
        return report


def valid_pick_provenance(provenance: Mapping[str, Any]) -> bool:
    if not provenance:
        return True
    if set(provenance) != {"evidence", "evidenceVersion", "observedAt"} or not all(
        isinstance(value, str) and value.strip() for value in provenance.values()
    ):
        return False
    try:
        return datetime.datetime.fromisoformat(provenance["observedAt"]).utcoffset() is not None
    except ValueError:
        return False


def staged_pick_hold(
    issue: Mapping[str, Any], owner: Mapping[str, Any] | None = None
) -> str | None:
    """A staged inventory cannot authorize work until the adapter can settle picks."""
    if owner:
        props = owner.get("properties") or {}
        if PICK_INVENTORY in props or (props.get(PROPERTY) or {}).get("inlinePicks") is True:
            return str(owner["key"])
    props = issue.get("properties") or {}
    if PICK_INVENTORY in props:
        return str(issue["key"])
    own = props.get(PROPERTY) or {}
    if PICK_MEMBER in props or own.get("inlinePicks") is True:
        return str(own.get("run") or issue["key"])
    return None


def native_pick_inventory(owner: Mapping[str, Any]) -> tuple[str, list[str]]:
    inventory = (owner.get("properties") or {}).get(PICK_INVENTORY)
    if (
        not isinstance(inventory, dict)
        or inventory.get("version") != 1
        or not isinstance(guard := inventory.get("guard"), str)
        or not guard.isdecimal()
        or guard == owner["id"]
        or not isinstance(picks := inventory.get("picks"), list)
        or not picks
        or not all(isinstance(ident, str) and ident.isdecimal() for ident in picks)
        or len(set(picks)) != len(picks)
        or guard in picks
        or owner["id"] in picks
    ):
        raise IncompleteRun(owner["key"], "its pick inventory")
    return guard, picks


def verify_pick_roles(
    owner: Mapping[str, Any],
    pick: Mapping[str, Any],
    caller: Mapping[str, Any] | None,
    site: str,
) -> None:
    """Confirm the immutable owner and caller independently of current Jira keys."""
    pick_props = pick.get("properties") or {}
    declared = pick_props.get(PICK_MEMBER)
    own = pick_props.get(PROPERTY) or {}
    origin = reported_holder(own.get("runOrigin"))
    if (
        not isinstance(declared, dict)
        or declared.get("run") != owner["id"]
        or not isinstance(condition := declared.get("condition"), str)
        or not condition.strip()
        or not origin
        or origin.issue_id != owner["id"]
        or own.get("run") not in (owner["key"], origin.key)
        or not own.get("step")
        or own.get("kind") == "guard"
        or own.get("calls")
    ):
        raise IncompleteRun(owner["key"], pick["key"])
    if caller is None:
        if own.get("within") or own.get("callerId"):
            raise IncompleteRun(owner["key"], pick["key"])
        return
    caller_props = caller.get("properties") or {}
    caller_own = caller_props.get(PROPERTY) or {}
    caller_member = caller_props.get(PICK_MEMBER)
    caller_origin = reported_holder(caller_own.get("runOrigin"))
    if (
        not own.get("within")
        or own.get("callerId") != caller["id"]
        or not caller_own.get("calls")
        or not caller_origin
        or caller_origin.issue_id != owner["id"]
        or caller_own.get("run") not in (owner["key"], caller_origin.key)
        or not isinstance(caller_member, dict)
        or caller_member.get("run") != owner["id"]
        or not blocking_link_ids(caller, None, pick["id"], expected_site=site)
    ):
        raise IncompleteRun(owner["key"], pick["key"])


def pick_guard_receipt(owner: Mapping[str, Any], guard: Mapping[str, Any]) -> Record | None:
    when = moment((guard.get("fields") or {}).get("statuscategorychangedate"))
    if when is None:
        return None
    return {"run": owner["id"], "guard": guard["id"], "closedAt": when.isoformat()}


def pick_guard_released(
    owner: Mapping[str, Any], guard: Mapping[str, Any], *, confirm_receipt: bool = True
) -> bool:
    """Only a confirmed release of this exact pour can authorize settlement."""
    ours = poured_root_metadata(owner)
    props = guard.get("properties") or {}
    stored = props.get(PROPERTY) or {}
    origin = reported_holder(stored.get("runOrigin"))
    status = (guard.get("fields") or {}).get("status") or {}
    expected = pick_guard_receipt(owner, guard)
    return bool(
        ours.get("whole")
        and origin
        and origin.issue_id == owner["id"]
        and stored.get("kind") == "guard"
        and guard.get("key") == ours.get("guard")
        and expected is not None
        and (not confirm_receipt or props.get(PICK_ACTIVATION) == expected)
        and (status.get("statusCategory") or {}).get("key") == "done"
    )


def check_filtered_run_requirements(
    checkout: str, project: str, owner: dict[str, Any], guard: str
) -> None:
    """Skip only the authored members of this pour. Keep independent prerequisites."""
    run = owner["key"]
    members = discovered_members(checkout, project, owner, require_complete=True)
    props = owner.get("properties") or {}
    roles: dict[str, str] = {}
    for key, role in props.items():
        if key.startswith(MEMBER_ROLE):
            ident = role.get("memberId") if isinstance(role, dict) else None
            if not isinstance(ident, str) or not ident.isdecimal():
                raise IncompleteRun(run, key[len(MEMBER_ROLE) :])
            roles[key[len(MEMBER_ROLE) :]] = ident
    original = set(roles.values())
    declared = poured_root_metadata(owner).get("choiceItems")
    if (
        not isinstance(declared, list)
        or not all(isinstance(key, str) for key in declared)
        or set(declared) != roles.keys()
        or not roles
        or len(declared) != len(roles)
        or len(original) != len(roles)
        or not original.issubset({issue["id"] for issue in members.values()})
    ):
        raise IncompleteRun(run, "its original pick run members")
    sources = {run: owner, **members}
    children = native_completion_children(checkout, {run}, sources, descendants=False)
    exact = exact_pick_children([owner["id"]])[owner["id"]]
    for ident in exact:
        if ident in original or ident == guard:
            continue
        child = read_issue(ident)
        if not child or child["id"] != ident:
            raise IncompleteRun(run, ident)
        parent = child["fields"].get("parent") or {}
        if (parent.get("id") or parent.get("key")) != (owner["id"] if parent.get("id") else run):
            raise RunChanged(run)
        if child["key"] in sources and sources[child["key"]]["id"] != ident:
            raise RunChanged(run)
        sources[child["key"]] = child
        children.setdefault(run, []).append(child["key"])
    required: dict[str, dict[str, Any]] = {}
    choices = NativeChildChoices(checkout)
    for key in members.keys() | set(children.get(run, ())):
        issue = sources.get(key)
        if issue is None:
            raise IncompleteRun(run, key)
        if issue["id"] in original or issue["id"] == guard:
            continue
        item = record(issue)
        if not choice_ancestors(item) or not choices.excluded_member(issue, item):
            required[issue["id"]] = issue
    cfg = config()
    site = cfg[0] if cfg else None

    def collect_needs(waiting: dict[str, Any]) -> None:
        for link in waiting["fields"].get("issuelinks") or []:
            if (link.get("type") or {}).get("name") != "Blocks" or not link.get("inwardIssue"):
                continue
            needed = native_prerequisite(waiting, link, expected_site=site)
            evidence = read_issue(needed["id"])
            if evidence is None or evidence.get("id") != needed["id"]:
                raise IncompleteRun(run, needed.get("key") or needed["id"])
            required[evidence["id"]] = evidence

    collect_needs(owner)
    checked: set[str] = set()
    while required:
        ident, issue = required.popitem()
        if ident in checked:
            continue
        checked.add(ident)
        item = record(issue)
        key = item["id"]
        if item["status"] != "closed":
            raise JiraError(409, "%s still requires %s." % (run, key))
        if verified_run(issue, owner=owner):
            waits = open_children(checkout, project, key, {}, (), set(), True, issue, exact=True)
        else:
            waits = blockers(checkout, project, key, item, issue, first=True)
        if waits:
            raise JiraError(409, "%s still requires %s." % (run, waits[0]))
        collect_needs(issue)
        for child_id in exact_pick_children([ident], site=site)[ident]:
            child = read_issue(child_id)
            if child is None or child["id"] != child_id:
                raise IncompleteRun(run, child_id)
            parent = child["fields"].get("parent") or {}
            if (parent.get("id") or parent.get("key")) != (ident if parent.get("id") else key):
                raise RunChanged(run)
            row = record(child)
            if not choice_ancestors(row) or not choices.excluded_member(child, row):
                required[child_id] = child


def read_held_pick_inventory(
    issue: dict[str, Any],
    sources: Mapping[str, dict[str, Any]],
    root: Record,
    items: list[Record],
    *,
    confirm_guard_receipt: bool = True,
) -> None:
    """Project the pick inventory and confirmed outcomes without authorizing work."""
    props = issue.get("properties") or {}
    if PICK_INVENTORY not in props:
        if (props.get(PROPERTY) or {}).get("inlinePicks") is True:
            raise IncompleteRun(root["id"], "its pick inventory")
        return
    native_guard, picks = native_pick_inventory(issue)
    pick_ids = set(picks)
    cfg = config()
    if cfg is None or not root.get("pickIdentity"):
        raise IncompleteRun(root["id"], "its pick inventory")
    project = issue["fields"]["project"]["key"]
    owner = IssueTarget.from_issue(issue, project)
    members: dict[str, tuple[IssueTarget, Record]] = {}
    for item in items:
        source = sources.get(item["id"])
        if source is None or (source.get("fields", {}).get("project") or {}).get("key") != project:
            continue
        target = IssueTarget.from_issue(source, project)
        if target.native_id in members or item.get("run") != root["id"]:
            raise IncompleteRun(root["id"], item["id"])
        members[target.native_id] = (target, item)

    guard = members.get(native_guard)
    if (
        not guard
        or guard[1]["kind"] != "guard"
        or guard[1]["id"] != root.get("guard")
        or (
            guard[1]["status"] == "closed"
            and not pick_guard_released(
                issue, sources[guard[1]["id"]], confirm_receipt=confirm_guard_receipt
            )
        )
    ):
        raise IncompleteRun(root["id"], str(root.get("guard") or "its pick pour guard"))

    def member(ident: str) -> tuple[IssueTarget, Record]:
        if ident not in members:
            raise IncompleteRun(root["id"], ident)
        return members[ident]

    def dependencies(data: Mapping[str, Any], key: str) -> list[str]:
        ids = data.get(key, [])
        if not isinstance(ids, list) or any(not isinstance(ident, str) for ident in ids):
            raise IncompleteRun(root["id"], key)
        return [member(ident)[1]["id"] for ident in ids]

    callers: dict[str, IssueTarget | None] = {}
    for native, (target, item) in members.items():
        props_of_member = sources[item["id"]].get("properties") or {}
        if item["kind"] == "guard" and native not in pick_ids:
            continue
        data = props_of_member.get(PICK_MEMBER)
        if not isinstance(data, dict) or data.get("run") != owner.native_id:
            raise IncompleteRun(root["id"], target.key)
        if native in pick_ids:
            condition = data.get("condition")
            if not isinstance(condition, str) or not condition.strip() or item["kind"] != "task":
                raise IncompleteRun(root["id"], target.key)
            item["pick"] = condition
            item["pickAfter"] = dependencies(data, "after")
            metadata = props_of_member.get(PROPERTY) or {}
            caller = None
            caller_issue = None
            if item.get("within"):
                caller, calling_item = member(str(metadata.get("callerId") or ""))
                caller_issue = sources[calling_item["id"]]
                item["within"] = caller.key
            verify_pick_roles(issue, sources[item["id"]], caller_issue, cfg[0])
            callers[native] = caller
        elif "condition" in data:
            raise IncompleteRun(root["id"], target.key)
        item["pickGates"] = dependencies(data, "gates")

    reports: list[Record] = []
    observations: list[Record] = []
    disposition = props.get(PICK_FILTER)
    filtered = None
    winning_filter: Record | None = None
    for name, value in sorted(props.items()):
        prefix = next(
            (p for p in (PICK_TERMINAL_REPORT, PICK_OBSERVATION) if name.startswith(p)), None
        )
        if prefix is None:
            continue
        native, _, _ = name[len(prefix) :].partition(".")
        target, item = member(native)
        if (
            native not in callers
            or not isinstance(value, dict)
            or not isinstance(basis := value.get("basis"), str)
            or not basis
        ):
            raise IncompleteRun(root["id"], target.key)
        receipt = PickReportSlot(cfg[0], owner, target, callers[native], basis).decode(name, value)
        proof = props.get(PICK_EVIDENCE_CONFIRMED + name)
        if proof is None:
            continue
        if proof != pick_evidence_receipt(receipt):
            raise IncompleteRun(root["id"], target.key)
        fields = ("basis", "result", "evidence", "evidenceVersion", "observedAt")
        entry = {"item": item["id"], **{k: receipt[k] for k in fields if k in receipt}}
        if receipt["result"] == "filter-out" and disposition == pick_filter_receipt(name, receipt):
            filtered = item["id"]
            winning_filter = entry
        elif receipt["result"] == "undetermined":
            observations.append(entry)
        else:
            reports.append(entry)

    root["pickInventory"] = [member(native)[1]["id"] for native in picks]
    # Observations describe evidence at its supplied time. Terminal reports
    # follow them so an observation can never supersede a settled answer.
    observations.sort(
        key=lambda obs: (
            datetime.datetime.fromisoformat(obs["observedAt"])
            if "observedAt" in obs
            else datetime.datetime.min.replace(tzinfo=datetime.UTC)
        )
    )
    root["pickReports"] = observations + reports + ([winning_filter] if winning_filter else [])
    if not PICK_COMPLETE_RELATIONSHIP_HISTORY and (reports or winning_filter):
        root["pickHistoryUnverified"] = True
    if disposition is not None:
        if not filtered or not pick_guard_released(issue, sources[guard[1]["id"]]):
            raise IncompleteRun(root["id"], "the filter-out receipt")
        if PICK_COMPLETE_RELATIONSHIP_HISTORY:
            root["filteredBy"] = filtered
    # Managed work stays held until the public admission paths can enforce picks.
    root["evidencePending"] = True


class JiraPickRead(NamedTuple):
    graph: Any
    issues: dict[str, dict[str, Any]]
    unfinishable: frozenset[str] = frozenset()


class PickChoiceRecords(dict[str, Record]):
    """Choice admission records backed by the exact active pick graph."""

    def __init__(self, picks: Any):
        super().__init__(picks.every)
        self.picks = picks


def pick_run_read(
    checkout: str | None,
    project: str,
    native: str,
    *,
    include_peers: bool = True,
) -> JiraPickRead | None:
    if not checkout or not TRACKER["info"].get("picks"):
        return None
    captured: list[JiraPickRead] = []
    listed = list_in_project(
        {"root": checkout, "run": native, "scope": "all"},
        project,
        picks=captured,
        migrate=False,
        include_pick_peers=include_peers,
    )
    return captured[0] if listed["status"] == "completed" and captured else None


def pick_source_owner(issue: Mapping[str, Any]) -> str | None:
    props = issue.get("properties") or {}
    if PICK_INVENTORY in props:
        return str(issue["id"])
    member = props.get(PICK_MEMBER)
    if isinstance(member, dict):
        origin = reported_holder((props.get(PROPERTY) or {}).get("runOrigin"))
        if origin and member.get("run") == origin.issue_id:
            return origin.issue_id
    return None


def pick_revisions_for(
    records: Mapping[str, Record], issues: Mapping[str, dict[str, Any]]
) -> dict[str, str]:
    revisions = {}
    for key in records.keys() & issues.keys():
        issue = issues[key]
        try:
            revision = PickIssueRevision.from_issue(issue)
        except JiraError:
            continue  # An absent revision withholds a pick that needs it.
        member = (issue.get("properties") or {}).get(PICK_MEMBER)
        own_pick = isinstance(member, dict) and "condition" in member
        revision_digest = pick_revision_digest(
            {revision.native_id: revision},
            closed_pick=revision.native_id if own_pick else None,
        )
        history = issue.get("pickChildHistory")
        native_children = issue.get("pickCheckedChildren")
        if history or native_children is not None:
            revision_digest = hashlib.sha256(
                json.dumps([revision_digest, history, native_children]).encode()
            ).hexdigest()
        revisions[key] = revision_digest
    return revisions


def pick_child_history(issues: dict[str, dict[str, Any]], inputs: set[str]) -> None:
    """Read child-side history by native ID, including moves across projects."""
    parents = {issues[key]["id"]: key for key in inputs}
    known = {issue["id"] for issue in issues.values()}
    for key in inputs:
        source = issues[key]
        known.update(source.get("pickCheckedChildren") or [])
        known.update(receipt.native_id for receipt in parent_receipts(source) if receipt.native_id)
        known.update(
            name[len(PICK_KNOWN_CHILD) :]
            for name in (source.get("properties") or {})
            if name.startswith(PICK_KNOWN_CHILD) and name[len(PICK_KNOWN_CHILD) :].isdecimal()
        )
    # Discovery can find moves into or out of another project. Retained
    # evidence is independently fetched by ID even when discovery omits it.
    created = [moment(issues[key]["fields"].get("created")) for key in inputs]
    dates = [date for date in created if date is not None]
    discovery = 'created >= "1970-01-01"'
    if dates and len(dates) == len(created):
        # A relationship with these parents cannot predate their creation.
        # Allow a two-day margin for Jira's JQL date and account time zone.
        since = (min(dates) - datetime.timedelta(days=2)).date().isoformat()
        discovery = f'updated >= "{since}"'
    candidates = known | {i["id"] for i in search(discovery, fields="id")}
    histories: dict[str, set[tuple[str, str]]] = {}
    moves: dict[str, set[str]] = {}
    dependencies: dict[str, set[str]] = {}

    def collect(child: str, events: list[Any]) -> None:
        for event in events:
            if (
                not isinstance(event, dict)
                or not isinstance(event_id := event.get("id"), str)
                or not isinstance(changes := event.get("items"), list)
            ):
                raise JiraError(409, "Jira returned an incomplete pick history event.")
            for change in changes:
                if not isinstance(change, dict):
                    raise JiraError(409, "Jira returned an incomplete pick history change.")
                field = str(change.get("field") or "").casefold()
                if field in ("link", "issuelinks"):
                    dependencies.setdefault(child, set()).add(event_id)
                if field not in ("issueparentassociation", "parent", "epic link"):
                    continue
                moves.setdefault(child, set()).add(event_id)
                for side in ("from", "to"):
                    parent = parents.get(str(change.get(side)))
                    if parent is None and not change.get(side):
                        previous = change.get(side + "String")
                        if isinstance(previous, str) and previous in inputs:
                            parent = previous
                    if parent is not None:
                        histories.setdefault(parent, set()).add((child, event_id))

    ordered = sorted(candidates)
    for at in range(0, len(ordered), 1000):
        ids = ordered[at : at + 1000]
        body: Record = {"issueIdsOrKeys": ids}
        tokens: set[str] = set()
        returned: set[str] = set()
        while True:
            page = call("POST", "/rest/api/3/changelog/bulkfetch", body)
            groups = page.get("issueChangeLogs") if isinstance(page, dict) else None
            if not isinstance(groups, list):
                raise JiraError(409, "Could not verify Jira's pick child history.")
            for group in groups:
                if (
                    not isinstance(group, dict)
                    or (child := str(group.get("issueId"))) not in ids
                    or not isinstance(events := group.get("changeHistories"), list)
                ):
                    raise JiraError(409, "Could not verify the issue in Jira's pick history.")
                returned.add(child)
                collect(child, events)
            token = page.get("nextPageToken")
            if not token:
                break
            if not isinstance(token, str) or token in tokens:
                raise JiraError(409, "Jira repeated a pick child history page.")
            tokens.add(token)
            body["nextPageToken"] = token
        # A bulk response may omit an issue entirely. Read its own history
        # before drawing any conclusion about previous attachments.
        for child in sorted(set(ids) - returned):
            start = 0
            while True:
                try:
                    page = call(
                        "GET",
                        of(child, "changelog"),
                        query={"startAt": start, "maxResults": 100},
                    )
                except JiraError as failure:
                    if start == 0 and child not in known and failure.status in (403, 404):
                        break  # Search alone established no relation to this evidence.
                    raise JiraError(
                        failure.status,
                        f"Could not verify the Jira changelog of {child}: {failure.text}",
                    ) from failure
                if (
                    not isinstance(page, dict)
                    or page.get("startAt") != start
                    or not isinstance(total := page.get("total"), int)
                    or not isinstance(events := page.get("values"), list)
                ):
                    raise JiraError(
                        409, "Could not confirm the pick history of Jira issue %s." % child
                    )
                collect(child, events)
                start += len(events)
                if page.get("isLast") is True and start == total:
                    break
                if not events or start >= total or page.get("isLast") is not False:
                    raise JiraError(
                        409, "Jira returned incomplete pick history for issue %s." % child
                    )
    site = (config() or ("",))[0]
    for key in inputs:
        issue = issues[key]
        events = histories.get(key, set())
        issue["pickChildHistory"] = sorted(events)
        linked = set(issue.get("pickCheckedChildren") or [])
        linked.update(child for child, _ in events)
        props = issue.get("properties") or {}
        for child in sorted(linked):
            name = PICK_KNOWN_CHILD + child
            if name in props:
                continue
            try:
                call("PUT", of(issue["id"], "properties", name), True, expected_site=site)
            except JiraError as failure:
                if failure.status not in (403, 404):
                    raise
            else:
                issue.setdefault("properties", {})[name] = True
    for issue in issues.values():
        for field, events in (
            ("pickParentRevision", moves.get(issue["id"])),
            ("pickDependencyRevision", dependencies.get(issue["id"])),
        ):
            if events:
                issue[field] = hashlib.sha256(json.dumps(sorted(events)).encode()).hexdigest()


def exact_pick_children(ids: Iterable[str], *, site: str | None = None) -> dict[str, list[str]]:
    """Read each parent's native child collection directly from Jira."""
    ordered = sorted(set(ids))
    children: dict[str, list[str]] = {}
    for at in range(0, len(ordered), 8):
        batch = ordered[at : at + 8]
        reply = call(
            "POST",
            "/rest/api/3/expression/evaluate",
            {
                "context": {
                    "custom": {
                        "parents": [
                            {"type": "issue", "id": property_target(ident)} for ident in batch
                        ]
                    }
                },
                "expression": "parents.map(i => [i.id, i.childIssues.map(c => c.id)])",
            },
            expected_site=site,
        )
        values = reply.get("value") if isinstance(reply, dict) else None
        if not isinstance(values, list):
            raise JiraError(409, "Jira could not confirm the pick's native children.")
        for pair in values:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or type(pair[0]) is not int
                or (native := str(pair[0])) not in batch
                or native in children
                or not isinstance(pair[1], list)
                or any(type(child) is not int or not 0 < child < 2**53 for child in pair[1])
                or len(pair[1]) != len(set(pair[1]))
            ):
                raise JiraError(409, "Jira returned an incomplete pick child inventory.")
            children[native] = sorted(map(str, pair[1]))
        if not set(batch) <= children.keys():
            raise JiraError(409, "Jira omitted a parent from the pick child inventory.")
    return children


def confirm_pick_children(
    records: dict[str, Record], issues: dict[str, dict[str, Any]], inputs: set[str]
) -> None:
    """Supplement discovery with exact native children of every pick input."""
    native = {issue["id"]: issue for issue in issues.values()}
    frontier = set(inputs)
    checked: dict[str, list[str]] = {}
    while frontier:
        parents = {issues[key]["id"]: key for key in frontier}
        following: set[str] = set()
        for ident, children in exact_pick_children(parents).items():
            key = parents[ident]
            checked[ident] = children
            issues[key]["pickCheckedChildren"] = children
            required = set(records[key].get("nativeChildren") or [])
            for child in children:
                raw = native.get(child) or read_issue(child)
                if raw is None or raw["id"] != child:
                    raise IncompleteRun(key, child)
                parent = raw["fields"].get("parent") or {}
                observed, expected = (
                    (str(parent["id"]), ident) if parent.get("id") else (parent.get("key"), key)
                )
                if observed != expected:
                    raise RunChanged(key)
                name = raw["key"]
                own = (raw.get("properties") or {}).get(PROPERTY) or {}
                origin = reported_holder(own.get("runOrigin"))
                if (origin and origin.issue_id == ident) or own.get("callerId") == ident:
                    continue  # Poured membership already supplies these obligations.
                if name not in records:
                    records[name] = record(raw)
                if name in issues and issues[name]["id"] != child:
                    raise RunChanged(key)
                issues[name] = native[child] = raw
                required.add(name)
                if child not in checked:
                    following.add(name)
            if required:
                records[key]["nativeChildren"] = sorted(required)
        frontier = {key for key in following if issues[key]["id"] not in checked}
    if exact_pick_children(checked) != checked:
        raise RunChanged(next(iter(inputs)))


def pick_context(
    checkout: str | None,
    records: dict[str, Record],
    raw: dict[str, dict[str, Any]],
    candidates: list[str],
) -> dict[str, Record]:
    """Verify only the pick runs reached by these items and their required work."""
    evaluator = globals().get("dotdiw_pick_snapshot")
    if not checkout or not evaluator or not TRACKER["info"].get("picks"):
        return records
    if not any(staged_pick_hold(issue) for issue in raw.values()):
        return records
    records = dict(records)
    owners_read = {
        raw[key]["id"]
        for key, item in records.items()
        if item.get("pickInventory") and key in raw and not item.get("evidencePending")
    }
    topo = {issue["id"]: issue for issue in raw.values()}
    todo = list(candidates)
    checked: set[str] = set()
    while todo:
        seed = todo.pop()
        if seed in checked or seed not in records:
            continue
        checked.add(seed)
        for item in required_evidence_inputs([records[seed]], records):
            key = item["id"]
            issue = raw.get(key)
            if issue is None:
                continue
            native = pick_source_owner(issue)
            if native is None or native in owners_read:
                continue
            owners_read.add(native)
            try:
                owner = topo.get(native) or read_issue(native)
                if owner is None or owner["id"] != native:
                    continue
                project = owner["fields"]["project"]["key"]
                read = pick_run_read(checkout, project, native, include_peers=False)
            except JiraError:
                continue
            if read is None:
                continue
            projected = {
                name: row
                for name, row in read.graph.every.items()
                if read.graph.owner(row).get("id") == owner["key"]
                or name == record(owner).get("guard")
            }
            if (top := projected.get(owner["key"])) is None:
                continue
            inputs = {
                name
                for pick in top.get("pickInventory") or ()
                for name in read.graph.view(projected[pick]).get("context") or ()
                if name in read.issues
            }
            verified = projected.keys() | inputs
            # Data from before the peer read cannot authenticate a newer
            # peer revision under the same key, or another Jira allocation.
            if any(
                name not in read.issues
                or (
                    name in raw
                    and (
                        raw[name]["id"] != read.issues[name]["id"]
                        or close_inputs_changed(raw[name], read.issues[name])
                        or (
                            "changelog" in raw[name]
                            and raw[name]["changelog"] != read.issues[name].get("changelog")
                        )
                        or any(
                            raw[name]["fields"].get(field) != read.issues[name]["fields"].get(field)
                            for field in ("updated", "summary", "description")
                        )
                    )
                )
                for name in verified
            ):
                continue
            for name, row in read.graph.every.items():
                if name not in read.issues:
                    continue
                if name in projected or name not in records:
                    records[name] = row
                elif name in inputs:
                    # A project read lacks the history the verified pick used
                    # for an existing ancestor or prerequisite.
                    records[name] = {
                        **records[name],
                        **{
                            field: row[field]
                            for field in ("parentRevision", "dependencyRevision", "nativeChildren")
                            if field in row
                        },
                    }
                else:
                    continue
                raw[name] = read.issues[name]
                topo[raw[name]["id"]] = raw[name]
            # Follow the exact dependencies introduced by this peer. Visit
            # each scope at most once even when several tasks share it.
            checked.discard(seed)
            todo.append(seed)
    snapshot = evaluator(records, pick_revisions_for(records, raw), require_revisions=True)
    return PickChoiceRecords(snapshot)


def issue_pick_scope(
    issue: Mapping[str, Any],
    *,
    owner: dict[str, Any] | None = None,
    parent_read: Callable[[str], dict[str, Any] | None] = read_issue,
) -> tuple[str | None, dict[str, Any] | None]:
    """Find a poured pick scope through membership or native attachment."""
    if pending := staged_pick_hold(issue, owner):
        return pending, owner
    supported = bool(TRACKER["info"].get("picks"))
    at = issue
    seen = {str(issue["id"])}
    while relationship := (at.get("fields") or {}).get("parent"):
        address = relationship.get("id") or relationship.get("key")
        if not address:
            break
        try:
            parent = parent_read(address)
        except JiraError as error:
            if error.status not in (403, 404):
                raise
            parent = None
        if not parent or (relationship.get("id") and parent.get("id") != address):
            # Poured members carry their pick hold on the issue itself.
            # An unreadable parent provides no pick scope for unmarked work.
            return None, None
        if parent["id"] in seen:
            return str(parent["key"]), None
        seen.add(parent["id"])
        props = parent.get("properties") or {}
        if PICK_INVENTORY in props:
            # A native child of the run root can be independent work.
            break
        if pending := staged_pick_hold(parent):
            return pending, verified_run(parent) if supported else None
        at = parent
    return None, None


def active_pick_read(
    checkout: str | None,
    project: str,
    issue: Mapping[str, Any],
    *,
    owner: dict[str, Any] | None = None,
) -> JiraPickRead | None:
    """Reload the activated run that owns the exact native issue."""
    if not checkout or not TRACKER["info"].get("picks"):
        return None
    if owner is None:
        owner = verified_run(issue) if record(dict(issue)).get("run") else dict(issue)
    if not owner or PICK_INVENTORY not in (owner.get("properties") or {}):
        return None
    read = pick_run_read(checkout, project, owner["id"])
    if read is None:
        return None
    current = read.issues.get(issue["key"])
    if current is None or issue["key"] not in read.graph.every:
        return None
    if current["id"] != issue["id"] or close_inputs_changed(issue, current):
        raise CloseInputsChanged(
            current if current and current["id"] == issue["id"] else dict(issue)
        )
    return read


def explicit_work_needs(
    item: Mapping[str, Any],
    every: Mapping[str, Mapping[str, Any]],
    *,
    issue: Mapping[str, Any],
    owner: Mapping[str, Any] | None,
) -> Iterator[str]:
    """Keep declared prerequisites separate from a call's generated work."""
    skipped = {item.get("guard"), *(item.get("inactiveCallNeeds") or ())}
    generated = recorded_call_children(issue, owner) if item.get("calls") and owner else set()
    if generated:
        for link in issue["fields"].get("issuelinks") or []:
            endpoint = link.get("inwardIssue")
            if not endpoint or (link.get("type") or {}).get("name") != "Blocks":
                continue
            try:
                native = native_prerequisite(issue, dict(link))["id"]
            except JiraError as error:
                if error.status not in (403, 404):
                    raise
                continue
            if native in generated:
                skipped.add(endpoint.get("key"))
    for need in item.get("needs") or ():
        if need not in skipped and not implicit_child(item, need, every.get(need) or {}):
            yield need


def prerequisite_hold(
    needs: Iterable[str],
    every: Mapping[str, Mapping[str, Any]],
    attachment: Callable[[Mapping[str, Any]], str | None],
    *,
    picks: Any = None,
    require_closed: bool = False,
    handoff_run: str | None = None,
) -> str | None:
    for need in needs:
        if (prerequisite := every.get(need)) is None:
            return str(need)
        if held := closing_choice_blocker(
            prerequisite,
            every,
            check_edges=True,
            as_prerequisite=True,
            picks=picks,
            attachment=attachment,
        ):
            return held
        if require_closed and prerequisite["status"] != "closed":
            if not (
                handoff_run
                and prerequisite.get("run") == handoff_run
                and prerequisite.get("kind") == "task"
                and not any(
                    prerequisite.get(field)
                    for field in ("calls", "ownsRun", "choice", "pick", "pickGates")
                )
                and not choice_ancestors(prerequisite)
            ):
                return str(need)
    return None


AttachmentHolds = dict[tuple[str, bool, bool, frozenset[str], frozenset[str]], str | None]


def retain_work_evidence(
    evidence: dict[str, dict[str, Any]] | None,
    needs: Iterable[str],
    graph: Mapping[str, Record],
    issues: Mapping[str, dict[str, Any]],
) -> None:
    if evidence is not None:
        for row in required_evidence_inputs((graph[key] for key in needs if key in graph), graph):
            key = row["id"]
            if key in issues:
                evidence[key] = issues[key]


def attached_work_hold(
    checkout: str | None,
    issue: Mapping[str, Any],
    known: JiraPickRead | None,
    owners: dict[str, dict[str, Any] | None],
    attachment_holds: AttachmentHolds,
    exempt: frozenset[str],
    checked_attachments: frozenset[str],
    evidence: dict[str, dict[str, Any]] | None,
    *,
    through_caller: bool,
    check_branches: bool,
) -> str | None:
    """Check the branch and explicit prerequisites inherited from parents and callers."""
    key = issue["key"]
    picks = None
    independent = PICK_INVENTORY in (issue.get("properties") or {})
    if not independent and (held := staged_pick_hold(issue)):
        holder = ((issue.get("properties") or {}).get(PICK_MEMBER) or {}).get("run")
        picked: JiraPickRead | None
        if known and key in known.issues and known.issues[key]["id"] == issue["id"]:
            picked = known
        elif holder and TRACKER["info"].get("picks"):
            owner = verified_run(issue, owners=owners)
            if owner is None or owner["id"] != holder:
                return held
            picked = pick_run_read(
                checkout, owner["fields"]["project"]["key"], holder, include_peers=False
            )
        else:
            return held
        if picked is None or key not in picked.graph.every:
            return held
        picks = picked.graph
        raw = picked.issues
        graph = picks.every
        ancestor = graph[key]
        top = picks.owner(ancestor)
        if not top or top.get("evidencePending") or not picks.verified(top):
            return held
        if filtered := top.get("filteredBy"):
            return str(filtered)
        needs = [*picks.gates(ancestor), *picks.explicit_needs(ancestor)]
    else:
        ancestor = record(dict(issue))
        if not (ancestor.get("needs") or choice_ancestors(ancestor)):
            return None
        raw = {}
        try:
            graph = execution_items(
                checkout,
                issue["fields"]["project"]["key"],
                key,
                owner=None if independent else dict(issue),
                evidence=raw,
            )
        except (IncompleteRun, RunChanged):
            return str(key)
        if key not in graph or raw[key]["id"] != issue["id"]:
            return str(key)
        ancestor = graph[key]
        owner = verified_run(raw[key], owners=owners) if ancestor.get("calls") else None
        needs = list(explicit_work_needs(ancestor, graph, issue=raw[key], owner=owner))
    needs = [need for need in needs if need not in exempt]
    retain_work_evidence(evidence, needs, graph, raw)
    if ancestor.get("whenChoice") is not None:
        retain_work_evidence(evidence, [ancestor["id"]], graph, raw)
    if check_branches and (held := choice_blocker(ancestor, graph)):
        return held
    return prerequisite_hold(
        needs,
        graph,
        check_attachments(
            checkout,
            raw,
            attachment_holds,
            checked=checked_attachments | {issue["id"]},
            known=known,
            evidence=evidence,
        ),
        picks=picks,
        require_closed=True,
        handoff_run=ancestor.get("run") if through_caller else None,
    )


def inherited_pick_hold(
    checkout: str | None,
    issue: Mapping[str, Any],
    *,
    parent_read: Callable[[str], dict[str, Any] | None] = read_issue,
    known: JiraPickRead | None = None,
    owners: dict[str, dict[str, Any] | None] | None = None,
    attachment_holds: AttachmentHolds | None = None,
    check_branches: bool = True,
    checked_attachments: frozenset[str] = frozenset(),
    evidence: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    """Follow verified callers, owners, and native attachments for inherited holds."""

    def available_parent(address: str) -> dict[str, Any] | None:
        try:
            return parent_read(address)
        except JiraError as error:
            if error.status not in (403, 404, 429):
                raise
            return None

    ancestry: dict[str, str] = {}
    attachments: dict[str, tuple[Mapping[str, Any], bool]] = {}
    if owners is None:
        owners = {}
    if attachment_holds is None:
        attachment_holds = {}
    todo: list[tuple[Mapping[str, Any], bool | None]] = [(issue, None)]
    while todo:
        at, through_caller = todo.pop()
        native = str(at["id"])
        if through_caller is not None and native not in checked_attachments:
            if not through_caller or native not in attachments:
                attachments[native] = (at, through_caller)
        if native in ancestry:
            continue
        ancestry[native] = str(at["key"])
        if held := migration_blocker(at, evidence=True):
            return held
        props = at.get("properties") or {}
        own = props.get(PROPERTY) or {}
        if props.get(PUBLISHED_STEPS) == {"pending": True, "migration": True}:
            return str(at["key"])
        stored = own.get("run")
        owner = verified_run(at, owners=owners) if stored else None
        if stored and not owner:
            return str(stored)
        if owner:
            todo.append((owner, None))
        caller = None
        if within := own.get("within"):
            caller = verified_caller(at, str(within), owner, available_parent)
            if caller is None:
                return str(within)
            # External sign-offs must finish before work within the call.
            # Ordinary handoffs in the containing run still settle at the caller.
            todo.append((caller, True))
        if relationship := (at.get("fields") or {}).get("parent"):
            native = relationship.get("id")
            address = native or relationship.get("key")
            if any(
                relative and relative["id" if native else "key"] == address
                for relative in (owner, caller)
            ):
                continue
            if not address:
                return str(at["key"])
            parent = available_parent(address)
            if parent is None or (native and parent["id"] != native):
                return str(relationship.get("key") or address)
            todo.append((parent, False))
    keys = set(ancestry.values())
    for native, (at, through_caller) in attachments.items():
        if evidence is not None:
            evidence[at["key"]] = dict(at)
        # The work being checked can satisfy an enclosing call or run. That
        # prerequisite still applies to work outside its verified membership.
        exempt = frozenset(
            key
            for link in at["fields"].get("issuelinks") or ()
            if (link.get("type") or {}).get("name") == "Blocks"
            and (endpoint := link.get("inwardIssue"))
            and (key := endpoint.get("key"))
            and (str(endpoint["id"]) in ancestry if endpoint.get("id") else key in keys)
        )
        cache_key = (native, through_caller, check_branches, exempt, checked_attachments)
        if cache_key not in attachment_holds:
            attachment_holds[cache_key] = attached_work_hold(
                checkout,
                at,
                known,
                owners,
                attachment_holds,
                exempt,
                checked_attachments,
                evidence,
                through_caller=through_caller,
                check_branches=check_branches,
            )
        if held := attachment_holds[cache_key]:
            return held
    return None


def check_attachments(
    checkout: str | None,
    issues: Mapping[str, dict[str, Any]],
    holds: AttachmentHolds | None = None,
    *,
    checked: frozenset[str] = frozenset(),
    known: JiraPickRead | None = None,
    evidence: dict[str, dict[str, Any]] | None = None,
) -> Callable[[Mapping[str, Any]], str | None]:
    """Carry attachment holds through required work using one set of exact reads."""
    held = holds if holds is not None else {}
    parents: dict[str, dict[str, Any] | None] = {issue["id"]: issue for issue in issues.values()}
    owners = dict(parents)
    parents.update(issues)

    def lookup(address: str) -> dict[str, Any] | None:
        if address not in parents:
            parents[address] = read_issue(address)
        return parents[address]

    def check(item: Mapping[str, Any]) -> str | None:
        issue = issues.get(item["id"])
        if issue is not None and (migration := migration_blocker(issue, evidence=True)):
            return migration
        if item.get("parent") or item.get("run") or item.get("within"):
            if issue is None:
                return str(item["id"])
            return inherited_pick_hold(
                checkout,
                issue,
                parent_read=lookup,
                owners=owners,
                attachment_holds=held,
                checked_attachments=checked,
                known=known,
                evidence=evidence,
            )
        return None

    return check


def pick_prerequisite_rows(
    issue: Mapping[str, Any],
    owner: dict[str, Any] | None,
    inherited_call: bool,
    exact: Callable[[str], dict[str, Any] | None],
) -> Iterator[tuple[str, dict[str, Any] | None]]:
    """Follow the native prerequisite IDs, excluding a caller's generated child edges."""
    children = recorded_call_children(issue, owner) if inherited_call and owner else set()
    for link in issue["fields"].get("issuelinks") or []:
        inward = link.get("inwardIssue")
        if (link.get("type") or {}).get("name") != "Blocks" or not inward:
            continue
        try:
            endpoint = native_prerequisite(issue, dict(link))
            native = str(endpoint["id"])
            if native in children:
                continue
            needed = exact(native)
        except JiraError as error:
            if error.status not in (403, 404):
                raise
            yield str(inward.get("key") or issue["key"]), None
            continue
        if needed is None or str(needed["id"]) != native:
            yield str(endpoint.get("key") or native), None
            continue
        metadata = (needed.get("properties") or {}).get(PROPERTY) or {}
        if (
            inherited_call
            and metadata.get("within")
            and (
                metadata.get("callerId") == issue["id"]
                or (
                    not metadata.get("callerId")
                    and metadata["within"] == issue["key"]
                    and owner
                    and verified_run(needed, owner=owner)
                )
            )
        ):
            continue
        yield str(endpoint.get("key") or needed["key"]), needed


def unsupported_pick_need(
    issue: Mapping[str, Any],
    *,
    checkout: str | None = None,
    lookup: Callable[[str], dict[str, Any] | None] = read_issue,
    owners: dict[str, dict[str, Any] | None] | None = None,
    native_children: dict[str, list[dict[str, Any]]] | None = None,
    native_child: bool = False,
    choosing: bool = False,
    closing: bool = False,
    check_branches: bool = True,
    verify_picks: bool = False,
    choice_scopes: dict[str, tuple[dict[str, Record], dict[str, dict[str, Any]]]] | None = None,
) -> str | None:
    """Recognize pick holds in the exact owner, attachment and prerequisite graph."""
    todo = [(issue, native_child, False, choosing)]
    fetched: dict[str, dict[str, Any] | None] = {str(issue["id"]): dict(issue)}
    seen: set[tuple[str, bool, bool, bool]] = set()
    if choice_scopes is None:
        choice_scopes = {}
    if owners is None:
        owners = {}
    if native_children is None:
        native_children = {}
    pending_parents: dict[str, Mapping[str, Any]] = {}
    picks: dict[str, JiraPickRead | None] = {}
    branch_hold: str | None = None

    def exact(address: str) -> dict[str, Any] | None:
        if address not in fetched:
            try:
                fetched[address] = lookup(address)
            except JiraError as error:
                if error.status not in (403, 404):
                    raise
                fetched[address] = None
        return fetched[address]

    def confirmed_choice(
        current: Mapping[str, Any], scope: Mapping[str, Any]
    ) -> tuple[RunChoice | None, dict[str, Record], dict[str, dict[str, Any]]]:
        if scope["id"] not in choice_scopes:
            raw: dict[str, dict[str, Any]] = {}
            graph = choice_items(
                checkout,
                scope["fields"]["project"]["key"],
                scope["key"],
                owner_id=scope["id"],
                evidence=raw,
                migrate=False,
                observe=False,
                confirm=True,
                required_only=True,
            )
            choice_scopes[scope["id"]] = (graph, raw)
        graph, raw = choice_scopes[scope["id"]]
        key = current["key"]
        verified = raw.get(key)
        original = raw.get(issue["key"])
        if (
            not verified
            or verified["id"] != current["id"]
            or key not in graph
            or close_inputs_changed(current, verified)
            or (
                original
                and (original["id"] != issue["id"] or close_inputs_changed(issue, original))
            )
        ):
            raise RunChanged(key)
        for issue_row in raw.values():
            fetched[str(issue_row["id"])] = issue_row
            fetched[issue_row["key"]] = issue_row
        return choice_in_records(graph[key], graph), graph, raw

    while todo or pending_parents:
        if not todo:
            checked = required_native_children(checkout, pending_parents)
            pending_parents.clear()
            native_children.update(checked)
            todo.extend(
                (child, False, True, False) for children in checked.values() for child in children
            )
            continue
        current, attached, required, deciding = todo.pop()
        visit = (current["id"], attached, required, deciding)
        if visit in seen:
            continue
        seen.add(visit)
        if blocked := migration_blocker(current, evidence=True):
            return blocked
        props = current.get("properties") or {}
        own = props.get(PROPERTY) or {}
        # An independently attached child skips only this root's own picks.
        if not (attached and PICK_INVENTORY in props):
            if pending := staged_pick_hold(current):
                native = pick_source_owner(current) if verify_picks else None
                if native is None:
                    return pending
                if native not in picks:
                    root = exact(native)
                    picks[native] = (
                        pick_run_read(
                            checkout, root["fields"]["project"]["key"], native, include_peers=False
                        )
                        if root and root["id"] == native
                        else None
                    )
                read = picks[native]
                key = current["key"]
                if not read or read.issues.get(key, {}).get("id") != current["id"]:
                    return pending
                item = read.graph.every[key]
                blocker = read.graph.blocker(
                    item, closing=required or closing, verification_owner=key if deciding else None
                )
                if blocker:
                    return pending if item.get("pick") else str(blocker)
        owner = None
        if stored := own.get("run"):
            try:
                owner = verified_run(current, owners=owners)
            except JiraError as error:
                if error.status not in (403, 404):
                    raise
                owner = None
            if owner is None:
                return str(stored)
            todo.append((owner, False, False, False))
        caller = None
        if within := own.get("within"):
            caller = verified_caller(current, str(within), owner, exact)
            if caller is None:
                return str(within)
            todo.append((caller, False, False, False))
        if own.get("whenChoice") is not None:
            authorizer = caller or owner
            if authorizer is None:
                return str(current["key"])
            if check_branches:
                view, _, _ = confirmed_choice(authorizer, owner or authorizer)
                if (
                    not view
                    or view["status"] != "filled"
                    or view.get("outcome") != own["whenChoice"]
                ):
                    # Continue through the choice's inputs to find the upstream hold.
                    branch_hold = str(authorizer["key"])
            todo.append((authorizer, False, False, True))
        if (deciding or required or (closing and current["id"] == issue["id"])) and own.get(
            "choice"
        ):
            decision = record(dict(current))
            if decision["choice"]["needs"] or extra_choice_sources(decision):
                key = current["key"]
                view, graph, raw = confirmed_choice(current, owner or current)
                if view is None:
                    return str(key)
                inputs = (
                    set(graph[key].get("choiceNeeds") or [])
                    | set(choice_sources(graph).get(key, ()))
                    if verify_picks
                    else choice_inputs(key, view, graph)
                )
                todo.extend((raw[name], False, True, False) for name in inputs if name in raw)
        if parent := current["fields"].get("parent"):
            native = parent.get("id")
            address = str(native or parent.get("key") or "")
            if owner is None or address != str(owner["id"] if native else owner["key"]):
                above = exact(address) if address else None
                if above is None or (native and str(above["id"]) != address):
                    return str(parent.get("key") or address or current["key"])
                todo.append((above, True, False, False))
        if required:
            needed = record(dict(current))
        else:
            needed = None
        if needed and any(obligation_scopes(needed)):
            # Use the completion graph's verified members and branch exclusions.
            # A Done aggregate can still depend on a member whose evidence is held.
            sources: dict[str, dict[str, Any]] = {}
            key = current["key"]
            graph = choice_items(
                checkout,
                current["fields"]["project"]["key"],
                key,
                owner_id=current["id"],
                migrate=False,
                observe=False,
                evidence=sources,
                confirm=True,
                required_only=True,
            )
            if key not in graph or close_inputs_changed(current, sources[key]):
                raise RunChanged(key)
            for member in required_evidence_inputs([graph[key]], graph):
                if member.get("unverifiedMembership"):
                    return str(member["id"])
                if member["id"] != key:
                    todo.append((sources[member["id"]], False, False, False))
        elif needed:
            native = str(current["id"])
            if native not in native_children:
                pending_parents[native] = current
            else:
                todo.extend((child, False, True, False) for child in native_children[native])
        inherited_call = own.get("calls") and (
            verify_picks or required or current["id"] != issue["id"] or native_child or deciding
        )
        for label, needed in pick_prerequisite_rows(current, owner, bool(inherited_call), exact):
            if needed is None:
                return label
            todo.append((needed, False, True, False))
    return branch_hold


def pick_work_blocker(
    checkout: str | None,
    project: str,
    issue: dict[str, Any],
    *,
    closing: bool = False,
    starting: bool = False,
    check_branches: bool = True,
    parent_read: Callable[[str], dict[str, Any] | None] = read_issue,
    owners: dict[str, dict[str, Any] | None] | None = None,
    attachment_holds: AttachmentHolds | None = None,
    proposed: dict[str, Any] | None = None,
    evidence: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    """Require the same pick evidence at a managed write as at Ready."""
    work = proposed if proposed is not None else issue
    if held := migration_blocker(issue):
        return held
    if not TRACKER["info"].get("picks"):
        return unsupported_pick_need(
            work, checkout=checkout, closing=closing, check_branches=check_branches
        ) or inherited_pick_hold(
            checkout, work, parent_read=parent_read, check_branches=check_branches
        )
    if attachment_holds is None:
        attachment_holds = {}
    if inherited := inherited_pick_hold(
        checkout,
        work,
        parent_read=parent_read,
        owners=owners,
        attachment_holds=attachment_holds,
        check_branches=check_branches,
        evidence=evidence,
    ):
        return inherited
    item = record(work)
    key = issue["key"]
    owner = verified_run(issue, owners=owners) if item.get("run") else None
    # Native attachments were checked above. Only authored members need
    # their own row in a pick inventory to authorize this write.
    pending = staged_pick_hold(work, owner)

    def apply_proposal(
        records: dict[str, Record], raw: dict[str, dict[str, Any]]
    ) -> dict[str, Record]:
        if proposed is None:
            return records
        result = dict(records)
        result[key] = dict(records[key], parent=item["parent"], needs=item["needs"])
        raw[key] = work
        if isinstance(records, PickChoiceRecords):
            snapshot = globals()["dotdiw_pick_snapshot"](
                result, records.picks.revisions, require_revisions=True
            )
            return PickChoiceRecords(snapshot)
        return result

    if not pending:
        if (
            check_branches
            and item.get("whenChoice")
            and (
                upstream := unsupported_pick_need(
                    work,
                    checkout=checkout,
                    lookup=parent_read,
                    owners=owners,
                    choosing=bool(item.get("choice")),
                    closing=closing,
                    check_branches=False,
                    verify_picks=True,
                )
            )
        ):
            return upstream
        if item["needs"] or (owner and check_branches):
            raw: dict[str, dict[str, Any]] = {}
            every = execution_items(
                checkout,
                project,
                owner["key"] if owner else issue["key"],
                owner=owner,
                evidence=raw,
            )
            verified_picks = isinstance(every, PickChoiceRecords)
            if verified_picks or check_branches:
                current = raw.get(key)
                if (
                    current is None
                    or current["id"] != issue["id"]
                    or key not in every
                    or current["fields"].get("issuelinks") != issue["fields"].get("issuelinks")
                ):
                    raise RunChanged(key)
                if verified_picks:
                    if close_inputs_changed(issue, current):
                        raise RunChanged(key)
                every = apply_proposal(every, raw)
                needs = list(explicit_work_needs(every[key], every, issue=raw[key], owner=owner))
                retain_work_evidence(evidence, needs, every, raw)
                attachment = check_attachments(checkout, raw, attachment_holds, evidence=evidence)
                if verified_picks:
                    if blocker := closing_choice_blocker(
                        every[key],
                        every,
                        check_edges=True,
                        ready=not closing,
                        attachment=attachment,
                    ):
                        return blocker
                else:
                    if check_branches and (blocker := choice_blocker(every[key], every)):
                        return blocker
                    if blocker := prerequisite_hold(
                        needs, every, attachment, require_closed=starting
                    ):
                        return blocker
        return None
    read = active_pick_read(checkout, project, issue, owner=owner)
    if read is None:
        return pending
    raw = dict(read.issues)
    every = apply_proposal(PickChoiceRecords(read.graph), raw)
    return closing_choice_blocker(
        every[key],
        every,
        check_edges=True,
        ready=not closing,
        working=not closing,
        attachment=check_attachments(checkout, raw, attachment_holds),
    )


def settle_pick_job(task: PropertyTask) -> bool:
    """Wait briefly for one submitted job. A later invocation can recover its receipt."""
    until = time.monotonic() + 6
    while True:
        result = read_property_task(task)
        if result["status"] == "COMPLETE":
            return bool(property_update_count(task.native_id or "", result.get("result")))
        if result["status"] in ("CANCELLED", "DEAD", "FAILED"):
            return False
        if time.monotonic() >= until:
            raise JiraError(409, "Jira is still settling the pick report. Retry the same report.")
        time.sleep(0.15)


def pick_authority_sources(
    snapshot: Any, pick: Record, view: Record, issues: Mapping[str, dict[str, Any]]
) -> set[str]:
    owner = snapshot.owner(pick)
    sources = {pick["id"], owner["id"], *(view.get("context") or [])}
    if caller := pick.get("within"):
        sources.add(caller)
    for key in sorted(sources):
        record = snapshot.every.get(key)
        if record:
            sources.update(
                row["id"]
                for row in snapshot.native_ancestors(record, include_independent_roots=True)
            )
    if not sources <= issues.keys():
        raise IncompleteRun(owner["id"], "its pick evidence")
    return sources


def reviewable_pick(
    snapshot: Any, pick: Record, issues: Mapping[str, dict[str, Any]], owner: dict[str, Any]
) -> bool:
    """Only offer a report whose submission and publication fit Jira's limits."""
    view = snapshot.view(pick)
    if not view["reportable"]:
        return True  # Preserve settled and already held observations.
    try:
        sources = pick_authority_sources(snapshot, pick, view, issues)
        if len(sources) > PICK_EXPRESSION_ISSUES:
            return False
        evidence = {
            issues[key]["id"]: PickIssueRevision.from_issue(issues[key]) for key in sorted(sources)
        }
        cfg = config()
        if cfg is None:
            return False
        target = IssueTarget.from_issue(owner, owner["fields"]["project"]["key"])
        caller = issues.get(pick.get("within") or "")
        slot = PickReportSlot(
            cfg[0],
            target,
            IssueTarget.from_issue(issues[pick["id"]], target.project),
            IssueTarget.from_issue(caller, target.project) if caller else None,
            view["basis"],
        )
        children = {
            issue["id"]: issue["pickCheckedChildren"]
            for issue in issues.values()
            if issue["id"] in evidence and "pickCheckedChildren" in issue
        }
        for result in ("filter-out", "undetermined"):
            # Fixed-length stand-ins cover every field in the queued proof.
            receipt = {
                **slot.identities(),
                "submission": "0" * 32,
                "result": result,
                "checkedIssues": sorted(evidence),
                "checkedChildren": children,
                "checkedRevision": "0" * 64,
                "completionRevision": "0" * 64,
            }
            observation: dict[str, str] | None = {} if result == "undetermined" else None
            slot.admit(receipt, evidence, observation)
        return True
    except (JiraError, ValueError):
        return False


@journey("journey.answer-through-the-tracker")
def jira_record_pick(request: Request) -> Response:
    cfg = config()
    if cfg is None:
        return dict(NOT_CONFIGURED)
    checkout = request.get("root")
    project, refused = opened(checkout)
    if refused or not checkout or not project:
        return refused or dict(NO_WORKSPACE)
    action_for = globals().get("dotdiw_pick_report_action")
    if action_for is None or not TRACKER["info"].get("picks"):
        return pick_refusal("unsupported", "This Jira adapter cannot settle inline picks.")
    ident, basis, result = request["id"], request["basis"], request["result"]
    provenance = {
        key: request[key]
        for key in ("evidence", "evidenceVersion", "observedAt")
        if request.get(key) is not None
    }
    if result not in ("pass", "filter-out", "undetermined") or not valid_pick_provenance(
        provenance
    ):
        return pick_refusal("bad-pick", "Give a valid pick result, basis and evidence.")
    current_pick: Callable[[], tuple[JiraPickRead, Record, Record, str]] | None = None
    slot: PickReportSlot | None = None
    observation = provenance if result == "undetermined" else None
    try:
        issue = fetch_here(ident, project)
        if issue is None:
            return pick_refusal("item-not-found", "%s names no issue here." % ident)
        declared = (issue.get("properties") or {}).get(PICK_MEMBER)
        if not isinstance(declared, dict) or "condition" not in declared:
            return pick_refusal("no-pick", "%s names no pick here." % ident)
        owner = verified_run(issue)
        if owner is None or owner["fields"]["project"]["key"] != project:
            return pick_refusal("pick-waiting", "The Jira pick's run could not be verified.")
        properties = owner.get("properties") or {}
        reservation = properties.get(PICK_FILTER)
        resuming_filter = (
            result == "filter-out"
            and isinstance(reservation, dict)
            and reservation.get("pick") == issue["id"]
            and isinstance(report_name := reservation.get("report"), str)
            and isinstance(report := properties.get(report_name), dict)
            and report.get("basis") == basis
        )
        if not resuming_filter and (inherited := inherited_pick_hold(checkout, issue)):
            return pick_refusal("pick-waiting", "%s awaits %s." % (ident, inherited))
        if result != "undetermined" and not PICK_COMPLETE_RELATIONSHIP_HISTORY:
            answer = pick_refusal(
                "pick-waiting",
                "Jira cannot verify the complete relationship history needed for "
                f"{result} on {issue['key']}. Jira reports the pick as "
                f"{issue['fields']['status']['name']} and run {owner['key']} as "
                f"{owner['fields']['status']['name']}. Obtain fresh manual approval "
                "through your team's existing process.",
            )
            answer["item"] = dict(public_record(issue), evidencePending=True)
            return answer
        native = issue["id"]

        def reread() -> tuple[JiraPickRead, Record, Record, str]:
            held: list[JiraPickRead] = []
            listed = list_in_project(
                {"root": checkout, "run": owner["id"], "scope": "all"}, project, picks=held
            )
            if listed["status"] != "completed" or not held:
                detail = listed["summary"] if not held else "The pick inventory changed."
                if result == "filter-out":
                    detail += (
                        " Restore access to the required sign-off and its Jira changelog, "
                        "then read a fresh basis and retry."
                    )
                raise JiraError(409, detail)
            read = held[0]
            current = next((key for key, raw in read.issues.items() if raw["id"] == native), None)
            item = read.graph.every.get(current or "") or {}
            if current in read.unfinishable:
                raise JiraError(409, "Jira's pick evidence exceeds the confirmation limits.")
            if not item.get("pick"):
                raise IncompleteRun(owner["key"], native)
            view = read.graph.view(item)
            report = {"item": item["id"], "basis": basis, "result": result, **provenance}
            return read, item, view, action_for(view, report)

        current_pick = reread
        initial, pick, view, action = reread()
        if action not in ("record", "resume", "unchanged"):
            return pick_refusal(
                action, "The pick's current evidence does not authorize that report."
            )
        if action == "unchanged":
            return {
                "status": "completed",
                "item": pick,
                "exitCode": 0,
                "summary": "Read the recorded %s of %s." % (result, pick["id"]),
            }
        site = cfg[0]
        target = IssueTarget.from_issue(initial.issues[pick["id"]], project)
        scoped_owner = initial.issues[initial.graph.owner(pick)["id"]]
        caller = initial.issues.get(pick.get("within") or "")
        slot = PickReportSlot(
            site,
            IssueTarget.from_issue(scoped_owner, project),
            target,
            IssueTarget.from_issue(caller, project) if caller else None,
            basis,
        )
        if result == "filter-out":
            guard, _ = native_pick_inventory(scoped_owner)
            check_filtered_run_requirements(checkout, project, scoped_owner, guard)

        def authorize() -> None:
            latest, current, current_view, still = reread()
            current_owner = latest.issues[scoped_owner["key"]]
            if still not in ("record", "resume", "unchanged") or (
                current_view["state"] != "filtered"
                and not (result == "filter-out" and admitted_filter(current_owner, basis))
                and latest.graph.evidence_bases[current["id"]] != basis
            ):
                raise RunChanged(scoped_owner["key"])

        accepted = slot.read(observation)
        if accepted is None:
            sources = pick_authority_sources(initial.graph, pick, view, initial.issues)
            reservation = slot.submit(
                result,
                provenance,
                [PickIssueRevision.from_issue(initial.issues[key]) for key in sorted(sources)],
                checked_children={
                    initial.issues[key]["id"]: initial.issues[key]["pickCheckedChildren"]
                    for key in sorted(sources)
                    if "pickCheckedChildren" in initial.issues[key]
                },
                skipped_after=frozenset(
                    initial.issues[key]["id"]
                    for key in pick.get("pickAfter") or []
                    if key in initial.issues
                    and choice_inactive(initial.graph.every[key], initial.graph.every)
                ),
            )
            if settle_pick_job(reservation.task):
                reservation.confirm()
            accepted = slot.read(observation)
        if accepted is None:
            raise JiraError(409, "Jira could not confirm the pick reservation.")
        if accepted["result"] != result:
            return pick_refusal("pick-filled", "That basis already has a terminal report.")
        if accepted.get("evidenceConfirmed") is not True:
            authorize()
            if proof := slot.confirm_evidence(observation):
                if settle_pick_job(proof.task):
                    proof.confirm()
            accepted = slot.read(observation)
            if accepted is None or accepted.get("evidenceConfirmed") is not True:
                raise JiraError(409, "Jira could not confirm the pick's evidence receipt.")
        if result != "filter-out" or not admitted_filter(scoped_owner, basis):
            slot.verify_revision(
                accepted, slot.verify_targets(), allow_closed_pick=result != "undetermined"
            )
        if result == "undetermined":
            authorize()
            current = target.read()
            if record(current)["status"] == "closed":
                transition = way_to(target.native_id, "new")
                authorize()
                if not transition or close_inputs_changed(current, target.read()):
                    raise JiraError(409, "Could not confirm reopening %s." % current["key"])
                call(
                    "POST",
                    of(target.native_id, "transitions"),
                    {"transition": {"id": transition}},
                    expected_site=site,
                )
            _, final, final_view, _ = reread()
            if final_view["basis"] != basis or final_view["state"] != "undetermined":
                raise RunChanged(scoped_owner["key"])
        else:
            if result == "filter-out":
                authorize()
                if job := slot.reserve_filter(checkout):
                    settle_pick_job(job)
                authorize()
                current = slot.owner.read()
                disposition = (current.get("properties") or {}).get(PICK_FILTER)
                if disposition != pick_filter_receipt(slot.property_name(), accepted):
                    raise JiraError(409, "The Jira run's filter disposition has not settled.")
                if not admitted_filter(current, basis):
                    slot.verify_revision(accepted, slot.verify_targets(), allow_closed_pick=True)
                    call(
                        "PUT",
                        of(
                            slot.owner.native_id,
                            "properties",
                            PICK_FILTER_ADMITTED + disposition["submission"],
                        ),
                        disposition,
                        expected_site=site,
                    )
                    if not admitted_filter(slot.owner.read(), basis):
                        raise RunChanged(scoped_owner["key"])
            slot.finish_task(checkout, result, authorize=authorize)
            if result == "filter-out":
                slot.finish_filtered_run(checkout)
            else:
                in_the_wake(checkout, project, target.read(), set())
            _, final, final_view, _ = reread()
            if final_view["basis"] != basis or final_view["state"] != (
                "filtered" if result == "filter-out" else "passed"
            ):
                raise RunChanged(scoped_owner["key"])
        return {
            "status": "completed",
            "item": final,
            "exitCode": 0,
            "summary": "Recorded %s on %s." % (result, final["id"]),
        }
    except RunChanged as error:
        if current_pick is not None:
            with contextlib.suppress(JiraError):
                _, item, _, action = current_pick()
                if action == "unchanged":
                    return {
                        "status": "completed",
                        "item": item,
                        "exitCode": 0,
                        "summary": "Read the recorded %s of %s." % (result, item["id"]),
                    }
        return pick_write_failure(slot, observation, error, "changed-since-read")
    except JiraError as error:
        return pick_write_failure(slot, observation, error)


def pick_write_failure(
    slot: PickReportSlot | None,
    observation: Mapping[str, str] | None,
    error: JiraError,
    reason: str | None = None,
) -> Response:
    """Report the durable write and the actual status after a partial settlement."""
    answer = pick_refusal(reason, error.text) if reason else failed(error)
    if slot is None:
        return answer
    try:
        receipt = slot.read(observation)
        if receipt is None:
            return answer
        pick, root = slot.pick.read(), slot.owner.read()
    except JiraError:
        return answer
    state = "confirmed" if receipt.get("evidenceConfirmed") else "reserved"
    pick_status = pick["fields"]["status"]["name"]
    run_status = root["fields"]["status"]["name"]
    answer["item"] = dict(public_record(pick), evidencePending=True)
    answer["summary"] = (
        f"Jira {state} {receipt['result']} for {pick['key']}. "
        f"The pick is {pick_status} and run {root['key']} is {run_status}. "
        f"{answer['summary']} Resolve the blocker, then read a fresh basis and retry. "
        "If Jira applied an unintended transition, restore the prior status in Jira first."
    )
    return answer


def pick_refusal(reason: str, summary: str) -> Response:
    return {
        "status": "blocked" if reason == "pick-waiting" else "failed",
        "reason": reason,
        "summary": summary,
        "exitCode": 1,
    }


def evaluate_pick_inventory(
    owner: dict[str, Any],
    sources: Mapping[str, dict[str, Any]],
    context: dict[str, Any],
    members: list[Record],
    *,
    checkout: str | None = None,
    include_peers: bool = True,
) -> JiraPickRead | None:
    """Evaluate one activated inventory with the shared pick rules and exact native evidence."""
    evaluator = globals().get("dotdiw_pick_snapshot")
    root = context["runRoot"]
    guard = sources.get(root.get("guard") or "")
    if (
        not evaluator
        or not root.get("pickInventory")
        or not guard
        or not pick_guard_released(owner, guard)
    ):
        return None
    issues = {**sources, root["id"]: owner}
    records = {item["id"]: item for item in [root, *members, *context.get("choiceContext", [])]}
    if not TRACKER["info"].get("picks"):
        # Preserve receipts as history without certifying a current disposition.
        return None
    for item in [root, *members]:
        raw = issues.get(item["id"])
        if raw is None or raw.get("key") != item["id"]:
            raise IncompleteRun(root["id"], item["id"])
        if (
            not (item is root and root.get("pickHistoryUnverified"))
            and not item.get("unverifiedMembership")
            and not record(raw, hold_picks=False).get("evidencePending")
        ):
            item.pop("evidencePending", None)
    native = {issue["id"]: issue for issue in issues.values()}
    ancestry = list(issues.values())
    checked: set[str] = set()
    attached: set[str] = set()
    while ancestry:
        current = ancestry.pop()
        if current["id"] in checked:
            continue
        checked.add(current["id"])
        relationship = current["fields"].get("parent") or {}
        address = relationship.get("id") or relationship.get("key")
        if not address:
            continue
        if existing := native.get(address) or issues.get(address):
            row = records[current["key"]]
            if existing["key"] not in (row.get("run"), row.get("within")):
                attached.add(existing["key"])
            continue
        parent = read_issue(address)
        row = records[current["key"]]
        if (
            not parent
            or (relationship.get("id") and parent["id"] != address)
            or (parent["key"] in issues and issues[parent["key"]]["id"] != parent["id"])
        ):
            row["evidencePending"] = True
            continue
        row["parent"] = parent["key"]
        attached.add(parent["key"])
        pending = [parent]
        while pending:
            prerequisite = pending.pop()
            key, ident = prerequisite["key"], prerequisite["id"]
            if ident in native:
                continue
            if key in issues and issues[key]["id"] != ident:
                raise RunChanged(key)
            records[key] = record(prerequisite)
            issues[key] = native[ident] = prerequisite
            ancestry.append(prerequisite)
            for link in prerequisite["fields"].get("issuelinks") or []:
                if (link.get("type") or {}).get("name") != "Blocks" or not link.get("inwardIssue"):
                    continue
                endpoint = native_prerequisite(prerequisite, link)
                if endpoint["id"] in native:
                    continue
                needed = read_issue(endpoint["id"])
                if not needed or needed["id"] != endpoint["id"]:
                    records[key]["evidencePending"] = True
                else:
                    pending.append(needed)
    if include_peers:
        records = pick_context(
            checkout, records, issues, [root["id"], *(i["id"] for i in members), *sorted(attached)]
        )
        # A peer's verified history can replace the root's row.
        root = records[root["id"]]
    snapshot = (
        records.picks
        if isinstance(records, PickChoiceRecords)
        else evaluator(records, pick_revisions_for(records, issues), require_revisions=True)
    )
    if not snapshot.verified(root):
        raise IncompleteRun(root["id"], "its pick evidence")
    # An audited parent can return to its old child set without any change
    # to the parent's Jira fields. Keep a durable history of the verified
    # sets used by these picks, including observations before the first vote.
    inputs = set(root["pickInventory"]) | {
        key
        for item in root["pickInventory"]
        for key in snapshot.view(records[item]).get("context") or []
    }
    inputs &= records.keys() & issues.keys()
    confirm_pick_children(records, issues, inputs)
    owner["pickCheckedChildren"] = exact_pick_children([owner["id"]])[owner["id"]]
    pick_child_history(issues, inputs)
    for key in records.keys() & issues.keys():
        for source, target in (
            ("pickParentRevision", "parentRevision"),
            ("pickDependencyRevision", "dependencyRevision"),
        ):
            if revision := issues[key].get(source):
                records[key][target] = revision
    for key in sorted(inputs):
        evidence = records[key]
        if evidence.get("unverifiedMembership") or evidence.get("evidencePending"):
            continue
        children = evidence.get("nativeChildren") or []
        if any(child not in issues for child in children):
            continue
        identities = sorted(issues[child]["id"] for child in children)
        stamp = hashlib.sha256(json.dumps(identities).encode()).hexdigest()
        remember_observation(issues[key], stamp, pick_children=True)
    snapshot = evaluator(records, pick_revisions_for(records, issues), require_revisions=True)
    filtered = root.get("filteredBy")
    filter_admitted = bool(filtered and admitted_filter(owner))
    if include_peers:
        native = {issue["id"]: issue for issue in issues.values()}
        native.update(issues)
        evidence_snapshot = snapshot
        if filtered:
            # The reservation holds execution. Its own preparation still has
            # to be verified before the filtering pick can finish.
            evidence_root = {key: value for key, value in root.items() if key != "filteredBy"}
            evidence_snapshot = evaluator(
                {**records, root["id"]: evidence_root}, snapshot.revisions, require_revisions=True
            )
        known = JiraPickRead(evidence_snapshot, issues)
        owners: dict[str, dict[str, Any] | None] = {owner["id"]: owner}
        scoped = ({member["id"] for member in members} | inputs) - {root["id"]}
        for key in sorted(scoped):
            if filter_admitted and key == filtered and records[key]["status"] == "closed":
                # Preserve the admitted result. Retained work still governs the root's close.
                continue
            if inherited_pick_hold(
                checkout,
                issues[key],
                parent_read=lambda address: native.get(address) or read_issue(address),
                known=known,
                owners=owners,
            ):
                records[key]["evidencePending"] = True
        snapshot = evaluator(records, snapshot.revisions, require_revisions=True)
    if filtered and not filter_admitted and root["status"] == "closed":
        records[filtered]["evidencePending"] = True
        snapshot = evaluator(records, snapshot.revisions, require_revisions=True)
    elif filtered and not filter_admitted:
        reserved = snapshot.view(records[filtered])
        if snapshot.evidence_bases[filtered] != reserved["basis"]:
            # A pending disposition cannot hide evidence changed while Jira
            # was executing its job. A new authorized report may replace it.
            root.pop("filteredBy", None)
            snapshot = evaluator(records, snapshot.revisions, require_revisions=True)
    too_large = [
        key
        for key in root["pickInventory"]
        if not reviewable_pick(snapshot, records[key], issues, owner)
    ]
    if too_large:
        for key in too_large:
            records[key]["evidencePending"] = True
        snapshot = evaluator(records, snapshot.revisions, require_revisions=True)
    context["pickEvidenceRevisions"] = snapshot.revisions
    local = {root["id"], *(i["id"] for i in members)}
    context["choiceContext"] = [item for key, item in records.items() if key not in local]
    attachment = (
        check_attachments(checkout, issues, known=JiraPickRead(snapshot, issues))
        if include_peers
        else None
    )
    context["eligibleIds"] = [
        item["id"]
        for item in records.values()
        if item["status"] == "open"
        and item["kind"] != "guard"
        and item["id"] != root["id"]
        and not item.get("evidencePending")
        and snapshot.owner(item).get("id") == root["id"]
        and closing_choice_blocker(
            item, records, check_edges=True, ready=True, picks=snapshot, attachment=attachment
        )
        is None
    ]
    return JiraPickRead(snapshot, issues, frozenset(too_large))


class CloseInputsChanged(RunChanged):
    def __init__(self, issue: dict[str, Any]) -> None:
        super().__init__(issue["key"])
        self.issue = issue


def close_properties(issue: Mapping[str, Any]) -> dict[str, Any]:
    """Properties consumed by the run, choice, dependency and sign-off checks."""
    exact = (
        PROPERTY,
        FLAT_STEP_COUNT,
        PUBLISHED_STEPS,
        LINK_HISTORY,
        PARENT_CURRENT,
        "dotdiw.revision",
        PICK_INVENTORY,
        PICK_MEMBER,
        PICK_ACTIVATION,
        PICK_FILTER,
    )
    families = (
        PICK_FILTER_ADMITTED,
        PICK_TERMINAL_REPORT,
        PICK_OBSERVATION,
        PICK_EVIDENCE_CONFIRMED,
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


def saved_pick_transition(issue: Mapping[str, Any], failure: JiraError) -> JiraError:
    """Report the acknowledged transition without making a second unguarded write."""
    return JiraError(
        409,
        f"Jira saved the transition. {issue['key']} is {issue['fields']['status']['name']}. "
        f"{failure.text} Restore the prior status in Jira, resolve the blocker, and retry.",
    )


class UnconfirmedTransition(JiraError):
    """Jira returned an error and an exact read found the affected issue."""

    def __init__(
        self, issue: dict[str, Any], failure: JiraError, blocker: str | None = None
    ) -> None:
        self.issue = issue
        self.blocker = blocker
        status = issue["fields"]["status"]["name"]
        detail = (
            f" Resolve the hold on {blocker} through your team's existing process."
            if blocker
            else ""
        )
        super().__init__(
            failure.status,
            f"Jira reports {issue['key']} as {status} after the transition reply failed. "
            f"Verify the saved status in Jira before retrying.{detail} "
            f"{failed(failure)['summary']}",
        )

    def response(self, *, closing: bool = False) -> Response:
        answer = failed(self)
        answer["summary"] = self.text
        answer["item"] = dict(record(self.issue), evidencePending=True)
        if closing:
            answer["closedIds"] = []
            if self.blocker:
                answer["blockedBy"] = [self.blocker]
        return answer


def reconcile_transition_failure(
    target: IssueTarget,
    failure: JiraError,
    observations: ObservedParents,
    *,
    closing: bool = False,
) -> UnconfirmedTransition | None:
    if failure.status not in (0, 408) and failure.status < 500:
        return None
    try:
        current = target.read(observations)
    except JiraError:
        return None
    blocker = None
    try:
        blocker = pick_work_blocker(observations.checkout, target.project, current, closing=closing)
    except JiraError:
        pass  # The failure still needs to preserve the verified native status.
    return UnconfirmedTransition(current, failure, blocker)


def close_one(
    target: IssueTarget,
    reason: str | None,
    observations: ObservedParents,
    checked: dict[str, Any] | None = None,
    before_transition: Callable[[], None] | None = None,
    *,
    expected_site: str | None = None,
    after_transition: Callable[[dict[str, Any]], None] | None = None,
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
    if waiting := migration_blocker(current):
        raise UnverifiedPickWork(current, waiting)
    if before_transition is not None:
        before_transition()
    if not TRACKER["info"].get("picks"):
        if waiting := unsupported_pick_need(current, checkout=observations.checkout, closing=True):
            raise UnverifiedPickWork(current, waiting)
    if TRACKER["info"].get("picks") and checked is not None and after_transition is None:

        def recheck(applied: dict[str, Any]) -> None:
            if held := inherited_pick_hold(observations.checkout, applied):
                raise UnverifiedPickWork(applied, held, saved=True)
            item = record(applied)
            if not (item["needs"] or staged_pick_hold(applied) or issue_pick_scope(applied)[0]):
                return
            if waiting := blockers(
                observations.checkout, target.project, item["id"], item, applied, first=True
            ):
                raise UnverifiedPickWork(applied, waiting[0], saved=True)

        after_transition = recheck
    body: Record = {"transition": {"id": transition}}
    try:
        call("POST", of(target.native_id, "transitions"), body, expected_site=expected_site)
    except JiraError as failure:
        observed = reconcile_transition_failure(target, failure, observations, closing=True)
        if observed is not None:
            raise observed from failure
        raise
    try:
        applied = target.read(observations)
        if record(applied)["status"] != "closed":
            return False
        if not TRACKER["info"].get("picks"):
            if waiting := unsupported_pick_need(
                applied, checkout=observations.checkout, closing=True
            ):
                raise UnverifiedPickWork(applied, waiting, saved=True)
        if after_transition:
            try:
                after_transition(applied)
            except UnverifiedPickWork:
                raise
            except JiraError as conflict:
                raise saved_pick_transition(applied, conflict) from conflict
        if reason:
            call("POST", of(target.native_id, "comment"), close_reason_comment(reason))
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
                or "allocation-identity:" + issue["id"] in keep
                or pending_migration(issue)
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
            target = IssueTarget.from_issue(issue, project)
            try:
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
            except RunChanged:
                issue = target.read()
                continue
            wrote(checkout, root["id"], root.get("parent"), root.get("run"), root.get("within"))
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
    *,
    closed_now: bool = False,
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
        pick_scope = None
        if TRACKER["info"].get("picks"):
            if current["status"] == "closed" and (held := inherited_pick_hold(checkout, observed)):
                answer = UnverifiedPickWork(
                    observed, held, saved=closed_now or ident != key
                ).response(closing=True)
                if ident != key:
                    answer["item"] = requested
                return answer
            pick_scope, _ = issue_pick_scope(observed)
        elif pending := unsupported_pick_need(observed, checkout=checkout, closing=True):
            answer = UnverifiedPickWork(
                observed, pending, saved=closed_now or ident in (aggregates or {})
            ).response(closing=True)
            if ident != key:
                answer["item"] = requested
            return answer
        if current["status"] == "closed" and pick_scope:
            owner = next(
                iter(blockers(checkout, project, ident, current, observed, first=True)),
                None,
            )
        elif current["status"] == "closed" and (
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
                owner = closing_choice_blocker(
                    current,
                    records,
                    check_edges=True,
                    attachment=check_attachments(checkout, evidence),
                )
        if not owner and current["status"] == "closed" and not pick_scope:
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
            if requested.isdecimal() or requested.startswith(
                ("allocation:", "allocation-identity:")
            ):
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
        if pending := migration_blocker(issue):
            return {
                "status": "blocked",
                "reason": "blocked",
                "summary": migration_recovery(issue),
                "blockedBy": [pending],
                "closedIds": [],
                "item": public_record(issue),
                "exitCode": 1,
            }
        if not TRACKER["info"].get("picks"):
            if pending := unsupported_pick_need(issue, checkout=checkout, closing=True):
                return UnverifiedPickWork(issue, pending).response(closing=True)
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
            if waiting and (
                not restore_reason or (waiting.get("item") or {}).get("evidencePending")
            ):
                return waiting
            if request.get("closeReason") and not item.get("reason"):
                checked = issue
                issue = target.read(observations)
                item = record(issue)
                if item["status"] == "closed" and not item.get("reason"):
                    if close_inputs_changed(checked, issue):
                        raise CloseInputsChanged(issue)
                    if held := inherited_pick_hold(checkout, issue):
                        return UnverifiedPickWork(issue, held).response(closing=True)
                    body = close_reason_comment(request["closeReason"])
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

        if not close_one(
            target,
            request.get("closeReason"),
            observations,
            issue,
        ):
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
        if waiting := close_awaiting_evidence(
            checkout, project, observed, observations, after, closed_now=True
        ):
            return waiting
        item = public_record(observed)
        closed = [item["id"], *after]
    except (UnconfirmedTransition, UnverifiedPickWork) as e:
        answer = e.response(closing=True)
        if e.issue["id"] != target.native_id:
            try:
                requested = target.read(observations)
                answer["item"] = public_record(requested)
                answer["summary"] += " Jira also reports %s as %s." % (
                    requested["key"],
                    requested["fields"]["status"]["name"],
                )
            except JiraError:
                answer["item"] = dict(item, evidencePending=True)
                answer["summary"] += " Jira confirmed %s as %s before the aggregate transition." % (
                    item["id"],
                    item["status"],
                )
        return answer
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


def recorded_call_children(issue: Mapping[str, Any], owner: Mapping[str, Any]) -> set[str]:
    """Recognize synthetic links by native membership even when their issue is hidden."""
    roles = {
        name.removeprefix(MEMBER_ROLE).removeprefix(ADDED_ROLE): role
        for name, role in (owner.get("properties") or {}).items()
        if name.startswith((MEMBER_ROLE, ADDED_ROLE))
        and isinstance(role, dict)
        and isinstance(role.get("memberId"), str)
    }
    aliases = {
        issue["key"],
        *(key for key, role in roles.items() if role["memberId"] == issue["id"]),
    }
    return {role["memberId"] for role in roles.values() if role.get("within") in aliases}


def stored_caller_id(issue: Mapping[str, Any], owner: Mapping[str, Any] | None) -> str | None:
    props = issue.get("properties") or {}
    own = props.get(PROPERTY) or {}
    native = own.get("callerId") or (props.get(ALLOCATION) or {}).get("caller")
    if not native and owner and (within := own.get("within")):
        role = (owner.get("properties") or {}).get(ADDED_ROLE + within)
        if isinstance(role, dict):
            native = role.get("memberId")
    return native if isinstance(native, str) else None


def verified_caller(
    member: Mapping[str, Any],
    within: str,
    owner: dict[str, Any] | None,
    read: Callable[[str], dict[str, Any] | None],
) -> dict[str, Any] | None:
    if owner is None:
        return None
    native = stored_caller_id(member, owner)
    caller = read(native or within)
    if (
        caller
        and (not native or caller["id"] == native)
        and verified_run(caller, owner=owner)
        and ((caller.get("properties") or {}).get(PROPERTY) or {}).get("calls")
        and (native or blocking_link_ids(caller, None, member["id"]))
    ):
        return caller
    return None


def public_record(
    issue: dict[str, Any], *, owners: dict[str, dict[str, Any] | None] | None = None
) -> Record:
    """Project a visible choice with the observations and withdrawals held by this home."""
    if ((issue.get("properties") or {}).get(PROPERTY) or {}).get("choice"):
        remember_observation(issue)
        remember_retired_votes(issue)
    item = record(issue)
    owner = None
    if item.get("run"):
        # An item's own fields remain readable when its owner is hidden.
        # The full run inventory separately requires verified membership.
        with contextlib.suppress(JiraError):
            if owner := verified_run(issue, owners=owners):
                item["run"] = owner["key"]
    if item.get("within"):
        caller_id = stored_caller_id(issue, owner)
        if caller_id:
            item["within"] = caller_id
            # The member still identifies its caller when the caller or link is hidden.
            with contextlib.suppress(JiraError):
                caller = fetch(caller_id)
                if caller and blocking_link_ids(caller, issue["key"], issue["id"]):
                    item["within"] = caller["key"]
    return item


def mark_pick_hold(
    item: Record,
    issue: dict[str, Any],
    checkout: str | None,
    *,
    strict: bool,
    owners: dict[str, dict[str, Any] | None] | None = None,
    lookup: Callable[[str], dict[str, Any] | None] = read_issue,
    native_children: dict[str, list[dict[str, Any]]] | None = None,
    choice_scopes: dict[str, tuple[dict[str, Record], dict[str, dict[str, Any]]]] | None = None,
    attachment_holds: AttachmentHolds | None = None,
    evidence: dict[str, dict[str, Any]] | None = None,
) -> None:
    if item.get("evidencePending"):
        return
    try:
        if TRACKER["info"].get("picks"):
            run = (
                verified_run(issue, owners=owners)
                if item.get("run") and not item.get("needs")
                else None
            )
            if item.get("run") and not item.get("needs") and run is None:
                item["evidencePending"] = True
                return
            if not (
                item.get("needs")
                or item.get("within")
                or item.get("parent") not in (None, item.get("run"))
                or (run and run["fields"].get("parent"))
            ):
                return
            blocker = pick_work_blocker(
                checkout,
                issue["fields"]["project"]["key"],
                issue,
                parent_read=lookup,
                owners=owners,
                attachment_holds=attachment_holds,
                evidence=evidence,
            )
        else:
            blocker = unsupported_pick_need(
                issue,
                checkout=checkout,
                owners=owners,
                lookup=lookup,
                native_children=native_children,
                choosing=bool(item.get("choice")),
                choice_scopes=choice_scopes,
            )
        if not blocker:
            return
    except JiraError as error:
        if strict and error.status not in (403, 404):
            raise
    item["evidencePending"] = True


def mark_listed_pick_holds(
    items: Iterable[Record],
    sources: Mapping[str, dict[str, Any]],
    checkout: str | None,
    *,
    strict: bool,
    owner: dict[str, Any] | None = None,
    owners: dict[str, dict[str, Any] | None] | None = None,
    confirmed: dict[str, Record] | None = None,
    parent: dict[str, Any] | None = None,
    evidence: dict[str, dict[str, Any]] | None = None,
) -> None:
    if owners is None:
        owners = {}
    if owner is not None:
        owners[owner["id"]] = owner
    native_children: dict[str, list[dict[str, Any]]] = {}
    attachment_holds: AttachmentHolds = {}
    known: dict[str, dict[str, Any] | None] = {}
    scopes = verified_choice_scopes(confirmed, dict(sources)) if confirmed is not None else {}
    if confirmed is not None:
        known.update(sources)
        known.update((issue["id"], issue) for issue in sources.values())
    if parent:
        known.update({parent["key"]: parent, parent["id"]: parent})

    def lookup(address: str) -> dict[str, Any] | None:
        if address not in known:
            known[address] = read_issue(address)
        return known[address]

    for item in items:
        mark_pick_hold(
            item,
            sources[item["id"]],
            checkout,
            strict=strict,
            owners=owners,
            lookup=lookup,
            native_children=native_children,
            choice_scopes=scopes,
            attachment_holds=attachment_holds,
            evidence=evidence,
        )


def shown_record(
    checkout: str | None,
    project: str,
    issue: dict[str, Any],
    *,
    owners: dict[str, dict[str, Any] | None] | None = None,
    ready_verified: bool = False,
) -> Record:
    """Build the public item from the issue, independently of a run's evaluation rows."""
    key = issue["key"]
    item = public_record(issue, owners=owners)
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
            item = choice_items(checkout, project, str(item.get("run") or key)).get(key) or item
        except JiraError as error:
            if error.status != 403 and not isinstance(error, IncompleteRun):
                raise
            item["evidencePending"] = True
    if not ready_verified:
        mark_pick_hold(item, issue, checkout, strict=True, owners=owners)
    return item


def select_listed_rows(items: Iterable[Record], request: Request) -> list[Record]:
    ordered = sorted(
        (i for i in items if request.get("scope") == "all" or i["status"] != "closed"),
        key=lambda i: (i["status"] == "closed", i["createdAt"] or "", i["id"]),
    )
    return ordered[: int(limit)] if (limit := request.get("limit")) else ordered


def visible_children(
    checkout: str | None,
    project: str,
    parent: str,
    parent_issue: dict[str, Any] | None,
    run_issue: dict[str, Any] | None = None,
    *,
    listing: Request | None = None,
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
        sources: dict[str, dict[str, Any]] = {}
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
                sources[current] = issue
                if run:
                    children[current]["run"] = run
    rows = (
        list(children.values())
        if listing is None
        else select_listed_rows(children.values(), listing)
    )
    mark_listed_pick_holds(
        rows,
        sources,
        checkout,
        strict=False,
        owner=run_issue,
        parent=parent_issue,
    )
    return rows


def jira_comment_failure(error: JiraError) -> Response:
    reason = {401: "permission-denied", 403: "permission-denied", 404: "item-not-found"}.get(
        error.status, "adapter-failed"
    )
    return {"status": "failed", "reason": reason, "exitCode": 1, "summary": str(error)}


def jira_comment_record(comment: Mapping[str, Any], issue: Mapping[str, Any]) -> Record:
    ident, created = comment.get("id"), moment(comment.get("created"))
    if not isinstance(ident, str) or not ident or created is None or "body" not in comment:
        raise JiraError(0, "Jira did not identify a complete comment.")
    author = comment.get("author") or {}
    account = author.get("accountId")
    attributed = {
        "name": author.get("displayName") or account or "Unknown Jira author",
        "verified": bool(account),
    }
    if account:
        attributed["id"] = account
    shown: Record = {
        "messageId": ident,
        "itemId": issue["key"],
        "body": plain(comment["body"]),
        "author": attributed,
        "createdAt": created.astimezone(datetime.UTC).isoformat().replace("+00:00", "Z"),
    }
    receipt = comment_property(comment, DISCUSSION_PROPERTY)
    if isinstance(receipt, dict) and isinstance(receipt.get("submissionId"), str):
        shown["submissionId"] = receipt["submissionId"]
    return shown


def jira_comment_pages(native: str) -> list[Record]:
    results: dict[str, Record] = {}
    expected = None
    while True:
        start = len(results)
        page = call(
            "GET",
            of(native, "comment"),
            query={
                "startAt": start,
                "maxResults": 100,
                "orderBy": "created",
                "expand": "properties",
            },
        )
        if not isinstance(page, dict):
            raise JiraError(0, "Jira did not return a comment page.")
        total, rows = page.get("total"), page.get("comments")
        if (
            not isinstance(total, int)
            or total < start
            or page.get("startAt") != start
            or not isinstance(rows, list)
            or start + len(rows) > total
            or expected is not None
            and total != expected
            or not rows
            and start != total
        ):
            raise JiraError(0, "Jira's comment listing changed or was incomplete.")
        expected = total
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("id"), str)
                or row["id"] in results
            ):
                raise JiraError(0, "Jira's comment listing did not identify each comment once.")
            results[row["id"]] = row
        if len(results) == total:
            return list(results.values())


def message_claim_name(native: str, submission: str) -> str:
    """The claim a submission takes on its task: one name for each task and
    submission, whatever text or prefix it is posted with."""
    named = hashlib.sha256(json.dumps([native, submission]).encode()).hexdigest()
    return MESSAGE_CLAIM + named[:40]


def claim_of_message_id(ident: str) -> str | None:
    """The claim a prefixed message's id names; None for a comment's id."""
    return MESSAGE_CLAIM + ident[1:] if re.fullmatch(r"m[0-9a-f]{40}", ident) else None


def message_digest(body: str, prefix: str | None) -> str:
    """What a submission is held to: its text alone, as a comment's receipt
    has always had it, or its prefix with its text."""
    if prefix is None:
        return hashlib.sha256(body.encode()).hexdigest()
    return hashlib.sha256(json.dumps([prefix, body], ensure_ascii=False).encode()).hexdigest()


def now_z() -> str:
    """This moment, in UTC, to the microsecond."""
    now = datetime.datetime.now(datetime.UTC)
    return now.isoformat(timespec="microseconds").replace("+00:00", "Z")


def issue_property(native: str, name: str) -> Any:
    """A property as Jira holds it now, read by its name; None where it holds none."""
    try:
        found = call("GET", of(native, "properties", name))
    except JiraError as error:
        if error.status == 404:
            return None
        raise
    if not isinstance(found, dict) or found.get("key") != name:
        raise JiraError(0, "Jira did not return the property asked for.")
    return found.get("value")


def compare_and_set(native: str, name: str, expected: Any, value: Mapping[str, Any]) -> Any:
    """Set a task's property only where it still holds what was read -- none,
    for a claim -- by one comparison Jira settles; what it holds after,
    whoever set it."""
    task = submit_property_comparison(native, name, expected, value)
    until = time.monotonic() + 10
    while read_property_task(task)["status"] not in ("COMPLETE", "CANCELLED", "DEAD", "FAILED"):
        if time.monotonic() >= until:
            raise JiraError(0, "Jira has not settled the comparison. Retry the same request.")
        time.sleep(0.15)
    return issue_property(native, name)


def take_message_place(native: str) -> int:
    """The next place on the task for a prefixed message, taken by one
    comparison, so that no two take one place and a later post takes a
    later place."""
    mine = os.urandom(8).hex()
    for _ in range(40):
        held = issue_property(native, MESSAGE_PLACES)
        place = held.get("next") if isinstance(held, dict) else 0 if held is None else None
        if type(place) is not int or place < 0:
            raise JiraError(0, "The task's message places are not as dotdiw writes them.")
        wanted = {"next": place + 1, "by": mine}
        if compare_and_set(native, MESSAGE_PLACES, held, wanted) == wanted:
            return place
    raise JiraError(0, "Other posts kept taking the task's next place. Retry the same post.")


def jira_claimed_record(name: str, value: Any, issue: Mapping[str, Any]) -> Record:
    """A prefixed message as its claim holds it, or an expunged message's
    mark: its prefix, submission and time, when and by whom it was expunged,
    and nothing of its text."""
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("submissionId"), str)
        or not isinstance(value.get("createdAt"), str)
    ):
        raise JiraError(0, "A message's claim is not as dotdiw writes it.")
    prefix = value.get("prefix")
    ident = "m" + name[len(MESSAGE_CLAIM) :] if prefix is not None else value.get("messageId")
    if not isinstance(ident, str) or not ident:
        raise JiraError(0, "A message's mark does not name its message.")
    shown: Record = {
        "messageId": ident,
        "itemId": issue["key"],
        "createdAt": value["createdAt"],
        "submissionId": value["submissionId"],
    }
    if prefix is not None:
        shown["prefix"] = prefix
    if value.get("expungedAt"):
        who = value.get("expungedBy") or {}
        shown["expungedAt"] = value["expungedAt"]
        shown["expungedBy"] = {
            "name": who.get("name") or who.get("id") or "Unknown Jira account",
            "verified": bool(who.get("id")),
            **({"id": who["id"]} if who.get("id") else {}),
        }
        return shown
    author = value.get("author") or {}
    if prefix is None or not isinstance(value.get("body"), str) or not author.get("id"):
        raise JiraError(0, "A prefixed message's claim is not as dotdiw writes it.")
    shown["body"] = value["body"]
    shown["author"] = {
        "name": author.get("name") or author["id"],
        "id": author["id"],
        "verified": True,
    }
    return shown


def jira_claims(issue: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for name, value in (issue.get("properties") or {}).items():
        if name.startswith(MESSAGE_CLAIM) and isinstance(value, dict):
            yield name, value


def jira_comment_marks(issue: Mapping[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """The marks expunged comments left, by the comment's id."""
    return {
        value["messageId"]: (name, value)
        for name, value in jira_claims(issue)
        if value.get("prefix") is None
        and value.get("expungedAt")
        and isinstance(value.get("messageId"), str)
    }


def jira_prefixed_messages(issue: Mapping[str, Any], prefix: str) -> list[Record]:
    """The task's messages under exactly this prefix, marks among them, in
    the places they took."""
    held = sorted(
        (
            (0, place) if type(place := value.get("place")) is int else (1, 0),
            str(value.get("createdAt")),
            name,
            value,
        )
        for name, value in jira_claims(issue)
        if value.get("prefix") == prefix
    )
    return [jira_claimed_record(name, value, issue) for _, _, name, value in held]


def message_order(shown: Record) -> tuple[datetime.datetime, int, str]:
    ident = str(shown["messageId"])
    return (
        datetime.datetime.fromisoformat(shown["createdAt"]),
        int(ident) if ident.isdecimal() else 0,
        ident,
    )


@journey("journey.answer-through-the-tracker")
def jira_read_item_comments(request: Request) -> Response:
    cfg = config()
    if cfg is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    try:
        issue = fetch_here(request["id"], project)
        if issue is None:
            raise JiraError(404, "No visible task has that address.")
        native = issue["id"]
        ident, prefix = request.get("messageId"), request.get("prefix")
        rows: list[dict[str, Any]] = []
        if ident and claim_of_message_id(ident):
            pass  # a prefixed message is in no comment
        elif ident:
            try:
                one = call("GET", of(native, "comment", ident), query={"expand": "properties"})
            except JiraError as error:
                if error.status != 404:
                    raise
            else:
                if not isinstance(one, dict) or one.get("id") != ident:
                    raise JiraError(0, "Jira returned a different comment.")
                rows = [one]
        elif prefix is None:
            rows = jira_comment_pages(native)
        current = fetch_here(native, project)
        if current is None or current["id"] != native:
            raise JiraError(404, "The task could not be verified after the comment read.")
        marks = jira_comment_marks(current)
        messages = [
            jira_comment_record(row, current)
            for row in rows
            if not lifecycle_comment(row) and row["id"] not in marks
        ]
        if ident and (name := claim_of_message_id(ident)):
            value = (current.get("properties") or {}).get(name)
            if isinstance(value, dict) and value.get("prefix") is not None:
                messages = [jira_claimed_record(name, value, current)]
        elif ident:
            if ident in marks:
                messages = [jira_claimed_record(*marks[ident], current)]
        elif prefix is not None:
            messages = jira_prefixed_messages(current, prefix)
        elif marks:
            # A mark stands in the place of the comment it was.
            messages = sorted(
                messages + [jira_claimed_record(n, v, current) for n, v in marks.values()],
                key=message_order,
            )
        return {
            "status": "completed",
            "summary": "Read the Jira discussion.",
            "exitCode": 0,
            "allocationIdentity": native,
            "threadId": hashlib.sha256(json.dumps([cfg[0], native]).encode()).hexdigest(),
            "messages": messages,
        }
    except JiraError as error:
        return jira_comment_failure(error)


def jira_comment_reservation(path: str, key: str, issue: str, body: str) -> tuple[bool, str | None]:
    """Reserve before dispatch; only the process that inserts may send a POST."""
    with contextlib.closing(sqlite3.connect(path)) as journal, journal:
        journal.execute("""
            CREATE TABLE IF NOT EXISTS comment_submissions (
                submission TEXT PRIMARY KEY, issue TEXT NOT NULL,
                body_digest TEXT NOT NULL, comment TEXT
            )
        """)
        inserted = (
            journal.execute(
                "INSERT OR IGNORE INTO comment_submissions VALUES (?, ?, ?, NULL)",
                (key, issue, body),
            ).rowcount
            == 1
        )
        held = journal.execute(
            "SELECT issue, body_digest, comment FROM comment_submissions WHERE submission = ?",
            (key,),
        ).fetchone()
        if held[:2] != (issue, body):
            raise JiraError(409, "That submission belongs to a different comment.")
        return inserted, held[2]


def jira_find_submission(native: str, submission: str, account: str, digest: str) -> Record | None:
    matches = [
        row
        for row in jira_comment_pages(native)
        if isinstance(prop := comment_property(row, DISCUSSION_PROPERTY), dict)
        and prop.get("submissionId") == submission
        and (row.get("author") or {}).get("accountId") == account
    ]
    if (
        len(matches) > 1
        or matches
        and comment_property(matches[0], DISCUSSION_PROPERTY).get("digest") != digest
    ):
        raise JiraError(409, "That submission does not identify one comment with this body.")
    return matches[0] if matches else None


def jira_claim_matches(held: Any, digest: str, prefix: str | None) -> None:
    """Refuse a post whose submission's claim holds another text or prefix,
    or the mark of an expunged message, whose submission stays taken."""
    if held is None:
        return
    if not isinstance(held, dict):
        raise JiraError(0, "A message's claim is not as dotdiw writes it.")
    if held.get("expungedAt"):
        raise JiraError(409, "That submission belongs to an expunged message, and stays taken.")
    if held.get("digest") != digest or held.get("prefix") != prefix:
        raise JiraError(409, "That submission belongs to a different message.")


def jira_comment_claim(
    issue: Mapping[str, Any], name: str, submission: str, digest: str, account: str
) -> Record | None:
    """Take the submission's claim on the task before its comment is posted,
    so that of two posts under one submission, on any two machines, one
    posts. None where this post took it and posts the comment; the comment
    another post under the submission made, where that post took it. A claim
    no comment followed for a while is taken over, by one comparison too."""
    native = issue["id"]
    mine = {"submissionId": submission, "digest": digest, "account": account}
    mine["claimant"] = os.urandom(8).hex()
    held = (issue.get("properties") or {}).get(name)
    until = time.monotonic() + 15
    while True:
        if held is None:
            held = compare_and_set(native, name, None, dict(mine, createdAt=now_z()))
            if held is None:
                raise JiraError(0, "Jira did not keep the comment's claim.")
        jira_claim_matches(held, digest, None)
        if held.get("claimant") == mine["claimant"]:
            return None
        poster = held.get("account") if isinstance(held.get("account"), str) else account
        found = jira_find_submission(native, submission, poster, digest)
        if found is not None:
            return found
        try:
            taken = datetime.datetime.fromisoformat(str(held.get("createdAt")))
        except ValueError:
            taken = None
        now = datetime.datetime.now(datetime.UTC)
        if taken is None or (now - taken).total_seconds() > CLAIM_STALE_SECONDS:
            held = compare_and_set(native, name, held, dict(mine, createdAt=now_z()))
            continue
        if time.monotonic() >= until:
            raise JiraError(
                0, "Another post holds this submission and has not finished. Retry the same post."
            )
        time.sleep(0.25)
        held = issue_property(native, name)


def jira_write_read_marker(
    issue: Record, project: str, account: str, request: Request, digest: str
) -> Response:
    native = issue["id"]
    anchor = request["afterMessageId"]
    submission = request["submissionId"]
    if request.get("readBy") != account:
        return {
            "status": "failed",
            "exitCode": 1,
            "reason": "changed-since-read",
            "summary": "The tracker reader changed.",
        }
    try:
        original = call("GET", of(native, "comment", anchor))
    except JiraError as error:
        if error.status != 404:
            raise
        original = None
    if not isinstance(original, dict) or original.get("id") != anchor:
        return {
            "status": "failed",
            "exitCode": 1,
            "reason": "changed-since-read",
            "summary": "The read marker's message is no longer on the task.",
        }
    saved = jira_find_submission(native, submission, account, digest)
    if saved is None:
        current = fetch_here(native, project)
        if current is None or current["id"] != native:
            raise JiraError(404, "The task could not be verified before posting.")
        prop = {"submissionId": submission, "digest": digest}
        if signature := discussion_work_signature(current):
            prop.update(workSignature=signature, workUpdated=discussion_work_updated(current))
        try:
            saved = call(
                "POST",
                of(native, "comment"),
                {
                    "body": discussion_markup(request["body"]),
                    "properties": [{"key": DISCUSSION_PROPERTY, "value": prop}],
                },
            )
        except JiraError as error:
            if error.status in (400, 401, 403, 404, 413, 422):
                raise
            try:
                saved = jira_find_submission(native, submission, account, digest)
            except JiraError:
                saved = None
    if (
        not isinstance(saved, dict)
        or not saved.get("id")
        or (saved.get("author") or {}).get("accountId") != account
        or plain(saved.get("body")) != request["body"]
    ):
        return {
            "status": "failed",
            "exitCode": 1,
            "reason": "outcome-unknown",
            "summary": "Jira could not confirm the read comment. Refresh messages before retrying.",
            "submissionId": submission,
        }
    return {
        "status": "completed",
        "exitCode": 0,
        "summary": "Recorded the read comment.",
        "message": jira_comment_record(saved, issue),
        "submissionId": submission,
    }


@journey("journey.answer-through-the-tracker")
def jira_write_item_comment(request: Request) -> Response:
    cfg = config()
    if cfg is None:
        return dict(NOT_CONFIGURED)
    root = request.get("root")
    project, refused = opened(root)
    workspace_file = store(root)
    if refused or not project or workspace_file is None:
        return refused or dict(NO_WORKSPACE)
    submission, body = request["submissionId"], request["body"]
    prefix = request.get("prefix")
    digest = message_digest(body, prefix)
    recovering = False
    try:
        issue = fetch_here(request["id"], project)
        if issue is None:
            raise JiraError(404, "No visible task has that address.")
        native = issue["id"]
        me = myself()
        account = me.get("accountId")
        if not isinstance(account, str) or not account:
            raise JiraError(401, "Jira did not identify the posting account.")
        if request.get("afterMessageId"):
            return jira_write_read_marker(issue, project, account, request, digest)
        claim = message_claim_name(native, submission)
        jira_claim_matches((issue.get("properties") or {}).get(claim), digest, prefix)
        path = os.path.join(os.path.dirname(workspace_file), "jira-comment-submissions.sqlite")
        key = hashlib.sha256(json.dumps([cfg[0], account, submission]).encode()).hexdigest()
        new, known = jira_comment_reservation(path, key, native, digest)
        recovering = not new
        poster = account
        if prefix is not None:
            # Kept whole in its claim, no comment: nobody is told of it, and
            # no read but one by its prefix finds it.
            try:
                held = (issue.get("properties") or {}).get(claim)
                if held is None:
                    place = take_message_place(native)
                    recovering = True
                    held = compare_and_set(
                        native,
                        claim,
                        None,
                        {
                            "submissionId": submission,
                            "prefix": prefix,
                            "digest": digest,
                            "body": body,
                            "author": {"name": me.get("displayName") or account, "id": account},
                            "createdAt": now_z(),
                            "place": place,
                        },
                    )
                if held is None:
                    raise JiraError(0, "Jira did not keep the prefixed message.")
                jira_claim_matches(held, digest, prefix)
            except JiraError as error:
                if new and not recovering and error.status != 409:
                    with contextlib.closing(sqlite3.connect(path)) as journal, journal:
                        journal.execute(
                            "DELETE FROM comment_submissions WHERE submission = ?", (key,)
                        )
                raise
            return {
                "status": "completed",
                "exitCode": 0,
                "summary": "Kept the prefixed message on %s." % issue["key"],
                "submissionId": submission,
                "message": jira_claimed_record(claim, held, issue),
            }
        # A saved native ID is authoritative even if Jira search or an edit
        # changes the current body. An uncertain acknowledgement uses the
        # property that was submitted in the very same native POST.
        if known:
            saved = call("GET", of(native, "comment", known), query={"expand": "properties"})
            if not isinstance(saved, dict) or saved.get("id") != known:
                raise JiraError(0, "Jira could not confirm the recorded comment ID.")
        else:
            try:
                saved = jira_find_submission(native, submission, account, digest)
                current: dict[str, Any] | None = issue
                if saved is None:
                    current = fetch_here(native, project) or {}
                    if current.get("id") != native:
                        raise JiraError(404, "The task could not be verified before posting.")
                    saved = jira_comment_claim(current, claim, submission, digest, account)
                    if saved is not None:
                        # Another post under this submission made it, on
                        # this machine or another, for the same text.
                        poster = (saved.get("author") or {}).get("accountId") or account
                if saved is None and current is not None:
                    property_value = {"submissionId": submission, "digest": digest}
                    if signature := discussion_work_signature(current):
                        property_value.update(
                            workSignature=signature, workUpdated=discussion_work_updated(current)
                        )
                    recovering = True
                    try:
                        saved = call(
                            "POST",
                            of(native, "comment"),
                            {
                                "body": discussion_markup(body),
                                "properties": [
                                    {
                                        "key": DISCUSSION_PROPERTY,
                                        "value": property_value,
                                    }
                                ],
                            },
                        )
                    except JiraError as error:
                        if error.status in (400, 401, 403, 404, 413, 422):
                            # Refused, so nothing was posted: the claim is
                            # given back for a post that can be taken.
                            with contextlib.suppress(JiraError):
                                call("DELETE", of(native, "properties", claim))
                        raise
            except JiraError as error:
                if not new:
                    raise
                if not recovering or error.status in (400, 401, 403, 404, 413, 422):
                    with contextlib.closing(sqlite3.connect(path)) as journal, journal:
                        journal.execute(
                            "DELETE FROM comment_submissions WHERE submission = ?", (key,)
                        )
                    recovering = False
                    raise
                saved = jira_find_submission(native, submission, account, digest)
        if not isinstance(saved, dict) or not saved.get("id"):
            raise JiraError(0, "Jira has not confirmed the submitted comment.")
        recovering = True
        if (saved.get("author") or {}).get("accountId") != poster:
            raise JiraError(0, "The acknowledged comment did not identify the posting account.")
        with contextlib.closing(sqlite3.connect(path)) as journal, journal:
            journal.execute(
                "UPDATE comment_submissions SET comment = ? WHERE submission = ?",
                (saved["id"], key),
            )
        current = fetch_here(native, project)
        if current is None or current["id"] != native:
            return {
                "status": "failed",
                "exitCode": 1,
                "reason": "changed-since-read",
                "summary": "Jira saved the comment. The task's current address is unverified.",
                "submissionId": submission,
                "message": jira_comment_record(saved, {"key": native}),
            }
        if plain(saved.get("body")) != body:
            return {
                "status": "failed",
                "exitCode": 1,
                "reason": "changed-since-read",
                "summary": "The submitted comment exists, but its body has since changed.",
                "submissionId": submission,
                "message": jira_comment_record(saved, current),
            }
        return {
            "status": "completed",
            "exitCode": 0,
            "summary": "Confirmed the comment.",
            "submissionId": submission,
            "message": jira_comment_record(saved, current),
        }
    except (JiraError, sqlite3.Error) as error:
        if isinstance(error, JiraError) and error.status == 409:
            reason = "submission-conflict"
        elif recovering:
            reason = "outcome-unknown"
        else:
            reason = (
                jira_comment_failure(error)["reason"]
                if isinstance(error, JiraError)
                else "adapter-failed"
            )
        return {
            "status": "failed",
            "exitCode": 1,
            "reason": reason,
            "summary": str(error),
            "submissionId": submission,
        }


@journey("journey.answer-through-the-tracker")
def jira_expunge_item_message(request: Request) -> Response:
    """expunge-item-message: a message's text gone for good, its mark in its
    claim. A prefixed message's claim is made its mark; a comment's claim is
    made its mark first and the comment deleted after, so that a stop
    between leaves the mark, which every read shows in the comment's place,
    and expunging again deletes it. Nothing on the task changes: a deletion's
    activity time is undone as a comment's is."""
    cfg = config()
    if cfg is None:
        return dict(NOT_CONFIGURED)
    project, refused = opened(request.get("root"))
    if refused or not project:
        return refused or dict(NO_WORKSPACE)
    ident = request["messageId"]
    written = False

    def missing() -> Response:
        return {
            "status": "failed",
            "reason": "message-not-found",
            "exitCode": 1,
            "summary": "The task holds no message %s." % ident,
        }

    try:
        issue = fetch_here(request["id"], project)
        if issue is None:
            raise JiraError(404, "No visible task has that address.")
        native = issue["id"]
        props = issue.get("properties") or {}
        me = acting_as()
        if me is None:
            raise JiraError(401, "Jira did not identify the expunging account.")
        by = {"name": me["name"], "id": me["id"]}
        if name := claim_of_message_id(ident):
            held = props.get(name)
            if not isinstance(held, dict) or held.get("prefix") is None:
                return missing()
            if not held.get("expungedAt"):
                mark = {
                    k: held[k]
                    for k in ("submissionId", "prefix", "createdAt", "place")
                    if k in held
                }
                mark.update(expungedAt=now_z(), expungedBy=by)
                written = True
                held = compare_and_set(native, name, held, mark)
                if not isinstance(held, dict) or not held.get("expungedAt"):
                    raise JiraError(0, "Jira did not keep the message's mark.")
            shown = jira_claimed_record(name, held, issue)
        else:
            try:
                comment = call("GET", of(native, "comment", ident), query={"expand": "properties"})
            except JiraError as error:
                if error.status != 404:
                    raise
                comment = None
            if comment is not None and (
                not isinstance(comment, dict) or comment.get("id") != ident
            ):
                raise JiraError(0, "Jira returned a different comment.")
            marks = jira_comment_marks(issue)
            if ident in marks:
                name, held = marks[ident]
            elif comment is None or lifecycle_comment(comment):
                return missing()
            else:
                receipt = comment_property(comment, DISCUSSION_PROPERTY)
                submission = receipt.get("submissionId") if isinstance(receipt, dict) else None
                if not isinstance(submission, str) or not submission:
                    return {
                        "status": "failed",
                        "reason": "permission-denied",
                        "exitCode": 1,
                        "summary": "Comment %s was not posted through dotdiw, under a "
                        "submission, so dotdiw keeps no mark for it." % ident,
                    }
                name = message_claim_name(native, submission)
                mark = {
                    "submissionId": submission,
                    "messageId": ident,
                    "createdAt": jira_comment_record(comment, issue)["createdAt"],
                    "expungedAt": now_z(),
                    "expungedBy": by,
                }
                written = True
                held = compare_and_set(native, name, props.get(name), mark)
                if not (
                    isinstance(held, dict)
                    and held.get("expungedAt")
                    and held.get("messageId") == ident
                ):
                    raise JiraError(0, "Jira did not keep the message's mark.")
            if comment is not None:
                written = True
                before = fetch_here(native, project) or issue
                signature = discussion_work_signature(before)
                work = discussion_work_updated(before)
                try:
                    call("DELETE", of(native, "comment", ident))
                except JiraError as error:
                    if error.status != 404:
                        raise
                after = fetch_here(native, project)
                if (
                    after is not None
                    and signature is not None
                    and discussion_work_signature(after) == signature
                    and work
                ):
                    call(
                        "PUT",
                        of(native, "properties", DISCUSSION_EXPUNGED),
                        {
                            "updated": (after.get("fields") or {}).get("updated"),
                            "workUpdated": work,
                            "workSignature": signature,
                        },
                    )
            shown = jira_claimed_record(name, held, issue)
        return {
            "status": "completed",
            "exitCode": 0,
            "summary": "Expunged message %s on %s; its mark stays." % (ident, issue["key"]),
            "message": shown,
        }
    except JiraError as error:
        reason = (
            "outcome-unknown"
            if written and error.status not in (401, 403)
            else jira_comment_failure(error)["reason"]
        )
        return {"status": "failed", "reason": reason, "exitCode": 1, "summary": str(error)}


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
            retired = set(request.get("sourceGoneIds") or ())
            outside: set[str] = set()

            def outside_project(address: str, native: str | None) -> bool:
                if address.rpartition("-")[0].casefold() == project.casefold():
                    return False
                related = read_issue(native or address)
                if not related or (native and related["id"] != native):
                    return False
                if related["fields"]["project"]["key"] == project:
                    return False
                outside.add(address)
                return True

            parent_id = parent.get("id")
            if not parent_id and observations.parents.get(key) == parent.get("key"):
                parent_id = observations.parent_ids.get(identity)
            if parent_key := parent.get("key"):
                omitted = parent_key in retired or outside_project(parent_key, parent_id)
                if (identity in observations.conflicts or not parent_id) and not omitted:
                    raise JiraError(409, "Could not verify the native parent of %s." % key)
                endpoints["nativeParentId"] = parent_id or None
            edges = []
            for link in issue["fields"].get("issuelinks") or []:
                endpoint = link.get("inwardIssue")
                if not endpoint or (link.get("type") or {}).get("name") != "Blocks":
                    continue
                address = endpoint["key"]
                try:
                    native = native_prerequisite(issue, dict(link))["id"]
                except JiraError:
                    if address not in retired and not outside_project(address, endpoint.get("id")):
                        raise
                    native = ""
                if native and address not in retired:
                    outside_project(address, native)
                edges.append((address, native))
            edges.sort()
            endpoints["nativeNeedIds"] = [native for _, native in edges]
        owners: dict[str, dict[str, Any] | None] = {}
        item = shown_record(request.get("root"), project, issue, owners=owners)
        if item.get("run"):
            with contextlib.suppress(JiraError):
                owner = verified_run(issue, run=item["run"], owners=owners)
                if owner is not None:
                    endpoints["nativeRunId"] = owner["id"]
        if request.get("readRelationshipIds"):
            if run := item.get("run"):
                outside_project(run, endpoints.get("nativeRunId"))
            if outside:
                endpoints["outsideRelationshipIds"] = sorted(outside)
            if item.get("needs") != [display for display, _ in edges] or item.get(
                "parent"
            ) != parent.get("key"):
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


def list_in_project(
    request: Request,
    project: str,
    *,
    retry: bool = True,
    picks: list[JiraPickRead] | None = None,
    migrate: bool = True,
    include_pick_peers: bool = True,
) -> Response:
    context: dict[str, Any] = {}
    pick_sources: dict[str, dict[str, Any]] = {}
    final: dict[str, Any] | None = None
    verified_choices: dict[str, Record] | None = None
    owners: dict[str, dict[str, Any] | None] = {}
    public_pick_members: dict[str, Record] = {}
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
        if whole_run and root_issue is not None and unfinished_flat_inventory(root_issue):
            raise JiraError(409, "Run %s could not verify its original step publication." % run)
        if run == "":
            items = []
        elif under:
            items = visible_children(
                request.get("root"), project, under, None, root_issue, listing=request
            )
        elif root_issue is not None and (
            poured_root_metadata(root_issue).get("choicesInRun")
            or (
                whole_run
                and poured_root_metadata(root_issue).get("whole")
                and PICK_INVENTORY in (root_issue.get("properties") or {})
            )
        ):
            evidence: dict[str, dict[str, Any]] = {}
            records = choice_items(
                request.get("root"),
                project,
                run,
                owner_id=root_issue["id"] if request.get("run") == root_issue["id"] else None,
                evidence=evidence,
                confirm=whole_run,
                require_members=True,
                migrate=migrate,
            )
            listed_root = records.get(root_issue["key"])
            if listed_root is None:
                raise JiraError(404, "Run %s could not be read with its members." % run)
            if whole_run:
                # This is the root used for these members, including evidence
                # that the lookup itself recorded or migrated.
                observed_root = evidence[root_issue["key"]]
                verified_choices = records
            # An explicit run listing promises every recorded member, including
            # archived alternatives. Execution only requires the selected work.
            available = {issue["id"] for issue in evidence.values()}
            properties = (observed_root or root_issue).get("properties") or {}
            unread = next(
                (
                    key
                    for key in sorted(poured_members(observed_root or root_issue))
                    if key not in records
                    and (properties.get(MEMBER_ROLE + key) or {}).get("memberId") not in available
                ),
                None,
            )
            if unread:
                raise IncompleteRun(root_issue["key"], unread)
            items = [i for i in records.values() if i.get("run") == run]
            pick_sources = evidence
            if whole_run:
                context["runRoot"] = listed_root
                context["choiceContext"] = [
                    i for k, i in records.items() if k != run and i.get("run") != run
                ]
        elif run is not None and root_issue is not None:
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
            pick_sources = members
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
                pick_sources = raw
                items = [
                    i
                    for key, i in all_records.items()
                    if raw[key]["fields"]["project"]["key"] == project
                ]
            else:
                pick_sources = full_project_rows(request.get("root"), project, sources)
                items = [public_record(whole, owners=owners) for whole in pick_sources.values()]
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
            published = published_jira_steps(final) or set()
            projected = {
                pick_sources[item["id"]]["id"]: item["id"]
                for item in items
                if pick_sources[item["id"]]["id"] in published and item["kind"] != "guard"
            }
            if published - projected.keys() and not request.get("sourceGoneIds"):
                raise IncompleteRun(final["key"], ", ".join(sorted(published - projected.keys())))
            context["publishedStepIds"] = sorted(projected.values())
            if picks is None and PICK_INVENTORY in (final.get("properties") or {}):
                public_pick_members = {item["id"]: dict(item) for item in items}
            read_held_pick_inventory(final, pick_sources, context["runRoot"], items)
        if not under:
            items = select_listed_rows(items, request)
        external_evidence: dict[str, dict[str, Any]] | None = {} if final is not None else None
        evidence_sources = pick_sources if final is None else {**pick_sources, final["key"]: final}
        # An internal inventory read supplies the evidence for the caller's
        # attachment walk. Projecting public holds here would start that walk
        # again and reopen the inventory it is already evaluating.
        if picks is None and pick_sources:
            rows = items if final is None else [context["runRoot"], *items]
            mark_listed_pick_holds(
                rows,
                evidence_sources,
                request.get("root"),
                strict=whole_run,
                owner=final or root_issue,
                owners=owners,
                confirmed=verified_choices,
                evidence=external_evidence,
            )
        elif picks is None and final is not None:
            mark_pick_hold(
                context["runRoot"],
                final,
                request.get("root"),
                strict=True,
                evidence=external_evidence,
            )
        if final is not None:
            inherited_holds = set()
            if (
                picks is None
                and include_pick_peers
                and "choiceContext" in context
                and PICK_INVENTORY not in (final.get("properties") or {})
            ):
                known_parents = {issue["id"]: issue for issue in pick_sources.values()}
                known_parents.update(pick_sources)

                def known_parent(address: str) -> dict[str, Any] | None:
                    return known_parents.get(address) or read_issue(address)

                for item in items:
                    native_item = pick_sources[item["id"]]
                    if (
                        not TRACKER["info"].get("picks") and item.get("evidencePending")
                    ) or inherited_pick_hold(
                        request.get("root"),
                        native_item,
                        parent_read=known_parent,
                        evidence=external_evidence,
                    ):
                        inherited_holds.add(item["id"])
            evaluated = evaluate_pick_inventory(
                final,
                pick_sources,
                context,
                items,
                checkout=request.get("root"),
                include_peers=include_pick_peers,
            )
            if evaluated is not None:
                if picks is not None:
                    picks.append(evaluated)
                else:
                    context["runRoot"] = evaluated.graph.every[final["key"]]
                    if public_pick_members:
                        # Keep the public rows comparable with ShowItem. Scoped
                        # pick evidence can resolve gates without changing them.
                        context["choiceContext"].extend(
                            evaluated.graph.every[i["id"]] for i in items
                        )
                        items = [public_pick_members[i["id"]] for i in items]
            elif include_pick_peers and pick_sources and context.get("choiceContext"):
                top = context["runRoot"]
                local = {top["id"], *(i["id"] for i in items)}
                source = [top, *items, *context["choiceContext"]]
                records = pick_context(
                    request.get("root"), {i["id"]: i for i in source}, pick_sources, list(local)
                )
                if isinstance(records, PickChoiceRecords):
                    context["choiceContext"] = [i for key, i in records.items() if key not in local]
                    context["pickEvidenceRevisions"] = records.picks.revisions
            if inherited_holds:
                graph = {
                    i["id"]: i for i in [context["runRoot"], *items, *context["choiceContext"]]
                }
                calls = members_by_owner(graph)
                attachment = check_attachments(
                    request.get("root"), {final["key"]: final, **pick_sources}
                )
                context["eligibleIds"] = [
                    i["id"]
                    for i in items
                    if i["id"] not in inherited_holds
                    and i["status"] == "open"
                    and i["kind"] != "guard"
                    and not i.get("evidencePending")
                    and closing_choice_blocker(
                        i, graph, calls=calls, check_edges=True, ready=True, attachment=attachment
                    )
                    is None
                ]
        if final is not None and external_evidence:
            # An unchanged eligible outcome can rely on different evidence.
            # Keep the revisions read by admission in the complete run token.
            local = {final["key"], *(i["id"] for i in items)}
            external_revisions = {
                key: hashlib.sha256(
                    json.dumps(
                        [issue["id"], record(issue), (issue.get("changelog") or {}).get("total")],
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
                for key, issue in external_evidence.items()
                if key not in local
            }
            if external_revisions:
                context["pickEvidenceRevisions"] = {
                    **external_revisions,
                    **context.get("pickEvidenceRevisions", {}),
                }
    except RunChanged as e:
        if retry:
            return list_in_project(
                request,
                project,
                retry=False,
                picks=picks,
                migrate=migrate,
                include_pick_peers=include_pick_peers,
            )
        return failed(e)
    except JiraError as e:
        return failed(e)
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
        checkout = request.get("root")
        removing_needs = bool(request.get("dropNeeds")) and not any(
            request.get(field) is not None
            for field in ("title", "status", "assignee", "priority", "parent", "dropParent")
        )
        repairing_parent = bool(request["parent"] or request.get("dropParent")) and not any(
            request.get(field) is not None for field in ("title", "status", "assignee", "priority")
        )
        starting = bool(request.get("status") == "in_progress" or request.get("assignee"))
        if starting and (held := migration_blocker(issue)):
            return UnverifiedPickWork(issue, held).response(closing=False)
        finishing = request.get("status") == "closed"
        if not (starting or removing_needs or repairing_parent) and (
            pending := pick_work_blocker(
                checkout, project, issue, closing=finishing, check_branches=starting or finishing
            )
        ):
            if not TRACKER["info"].get("picks"):
                return UnverifiedPickWork(issue, pending).response(closing=False)
            return {
                "status": "failed",
                "reason": "unsupported",
                "exitCode": 1,
                "summary": "%s awaits pick settlement in %s." % (key, pending),
            }
        pick_scoped = staged_pick_hold(issue) is not None
        if pick_scoped and any(
            request.get(field) for field in ("parent", "dropParent", "reconfirmDeletedIds")
        ):
            raise JiraError(409, "%s's pick run needs its current authored relationships." % key)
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
                "item": shown_record(checkout, project, target.read()),
                "exitCode": 0,
            }
        drop = {str(n).upper() for n in request.get("dropNeeds") or []}
        pick_gates = ((issue.get("properties") or {}).get(PICK_MEMBER) or {}).get("gates") or []
        if record(issue)["kind"] == "guard":
            return {"status": "failed", "exitCode": 1, "summary": GUARD_HELD % key}
        if request.get("parent") or request.get("dropParent"):
            recover_parent_moves(request.get("root"), key, target.native_id)
        native_drops = {}
        for need in sorted(drop):
            held_need = fetch(need)
            if held_need is not None and held_need["id"] in pick_gates:
                raise JiraError(409, "A pick gate cannot be removed.")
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
            if (
                above["key"] == key
                or reaches(request.get("root"), project, key, above["key"], drop)
                or any(
                    reaches(checkout, project, gate, target.native_id)
                    for gate in pick_structural_needs(above, include_stage=False)
                )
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

        def requested_removal(
            current: Mapping[str, Any], link: dict[str, Any], taking: set[str]
        ) -> str | None:
            inward = link.get("inwardIssue") or {}
            if not inward or (link.get("type") or {}).get("name") != "Blocks":
                return None
            other = str(inward.get("key") or "").upper()
            by_native = {native_drops[k]: k for k in taking if k in native_drops}
            if by_native:
                native = native_prerequisite(current, dict(link))["id"]
                if native in by_native:
                    return by_native[native]
                if other in native_drops:
                    return None
            return other if other in taking else None

        def pick_work_hold(
            carried: Mapping[str, Any] | None = None,
            prospective_drops: set[str] | None = None,
        ) -> tuple[dict[str, Any], str | None]:
            """Evaluate proposed relationships, or only those carried by the next write."""
            current = target.read()
            proposed = None
            parents: dict[str, Any] = {}
            if starting:
                fields = dict(current["fields"])
                if parent_target and (carried is None or carried.get("parent")):
                    destination = parent_target.read()
                    fields["parent"] = {k: destination[k] for k in ("key", "id")}
                    parents[destination["id"]] = destination
                elif (carried is None and request.get("dropParent")) or (
                    carried is not None and "parent" in carried and carried["parent"] is None
                ):
                    fields["parent"] = None
                taking = drop if carried is None else prospective_drops
                if taking:
                    fields["issuelinks"] = [
                        link
                        for link in fields.get("issuelinks") or []
                        if requested_removal(current, link, taking) is None
                    ]
                if fields != current["fields"]:
                    proposed = dict(current, fields=fields)
            return current, pick_work_blocker(
                checkout,
                project,
                current,
                closing=finishing,
                starting=starting,
                check_branches=starting or finishing,
                proposed=proposed,
                parent_read=lambda address: parents.get(address) or read_issue(address),
            )

        def confirm_pick_work(carried: Mapping[str, Any] | None = None) -> None:
            if (pick_scoped or starting or finishing) and not (removing_needs or repairing_parent):
                current, holding = pick_work_hold(carried)
                if holding:
                    if not confirmed and TRACKER["info"].get("picks"):
                        prerequisite = read_issue(holding)
                        if prerequisite is not None and not staged_pick_hold(prerequisite):
                            if record(prerequisite).get("choice"):
                                raise JiraError(409, "%s is blocked by choice %s." % (key, holding))
                            raise JiraError(409, "%s is blocked by %s." % (key, holding))
                        raise JiraError(409, "%s awaits pick settlement in %s." % (key, holding))
                    raise UnverifiedPickWork(current, holding)

        confirm_pick_work()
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
            for link in now.get("issuelinks") or []:
                if other := requested_removal(issue, link, taking):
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

        def remove_needs_for_admission(carried: Mapping[str, Any]) -> None:
            taking = drop - needs_removed
            if not taking or not pick_work_hold(carried)[1]:
                return
            if pick_work_hold(carried, taking)[1]:
                confirm_pick_work(carried)
                return
            # A failed transition should leave removals unrelated to admission for retry.
            for need in sorted(taking):
                if not pick_work_hold(carried, taking - {need})[1]:
                    taking.remove(need)
            remove_requested_needs(taking)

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
                call("PUT", of(parent_id, "properties", PICK_KNOWN_CHILD + target.native_id), True)
                parent_phase("acknowledged")

            def save_fields(edit: dict[str, Any]) -> None:
                nonlocal confirmed, parent_uncertain
                parent_uncertain = "parent" in edit
                if parent_uncertain:
                    parent_phase("submitted")
                try:
                    call(
                        "PUT",
                        of(target.native_id),
                        {
                            "fields": edit,
                            "properties": edit_property if parent_uncertain else edit_property[:1],
                        },
                    )
                except JiraError as error:
                    if parent_uncertain and 400 <= error.status < 500:
                        parent_uncertain = False
                        parent_phase("prepared")
                    raise
                confirmed = True
                if parent_uncertain:
                    acknowledge_parent()
                parent_uncertain = False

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
                if starting and (moving or drop) and pick_work_hold(on_screen)[1]:
                    # The proposed graph admitted work earlier. Jira can only
                    # authorize this transition against saved edits and fields on its screen.
                    confirm_pick_work()
                    if moving and "parent" not in on_screen and pick_work_hold(on_screen, drop)[1]:
                        if move_blocked():
                            remove_requested_needs(
                                {need for need in drop if reaches(checkout, project, need, parent)}
                            )
                        if move_blocked():
                            raise JiraError(
                                409, "The requested parent still closes a dependency cycle."
                            )
                        save_fields({"parent": fields["parent"]})
                        if not matches_move_parent(target.read(), move):
                            raise JiraError(
                                409, "Jira did not confirm the parent required to start %s." % key
                            )
                        del fields["parent"]
                    remove_needs_for_admission(on_screen)
                if on_screen:
                    transition["fields"] = on_screen
                confirm_pick_work(on_screen)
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
                    if wanted and (
                        observed := reconcile_transition_failure(
                            target, e, ObservedParents(checkout), closing=finishing
                        )
                    ):
                        raise observed from e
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
                if starting and "assignee" in fields and drop and pick_work_hold(fields)[1]:
                    confirm_pick_work()
                    remove_needs_for_admission(fields)
                try:
                    confirm_pick_work(fields)
                    save_fields(fields)
                except JiraError as e:
                    if confirmed:
                        raise
                    if assignee_refused(e, fields):
                        return failed(e, [("assignee-not-found", e.status)])
                    raise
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
        if starting or ((changed_issue.get("properties") or {}).get(PROPERTY) or {}).get(
            "choicesInRun"
        ):
            changed_issue = target.read()
        if starting and (
            holding := pick_work_blocker(checkout, project, changed_issue, starting=True)
        ):
            if confirmed and way is not None:
                raise UnverifiedPickWork(changed_issue, holding, saved=True)
            raise UnverifiedPickWork(changed_issue, holding)
        item = shown_record(checkout, project, changed_issue, ready_verified=starting)
        if wanted and item["status"] != wanted:
            return {
                "status": "failed",
                "reason": "bad-status",
                "exitCode": 1,
                "summary": "%s stayed %s, not %s." % (key, item["status"], wanted),
            }
    except UnconfirmedTransition as error:
        return error.response()
    except UnverifiedPickWork as error:
        answer = error.response(closing=False)
        if confirmed and not error.saved:
            answer["summary"] = "Jira saved the preceding edits. " + answer["summary"]
            answer["reason"] = "adapter-failed"
        return answer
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
    except JiraError as e:
        return failed(e, [("item-not-found", 404)])
    checkout = request.get("root")
    restoring = not request.get("requireOpen") and migration_authorized(
        issue, operation="operation.record-values"
    )

    def authorize(current: dict[str, Any] | None = None) -> None:
        observed = target.read() if current is None else current
        if restoring:
            if not migration_authorized(observed, operation="operation.record-values"):
                raise JiraError(
                    409, "The migration allocation changed before claim reconciliation."
                )
            return
        if request.get("requireOpen") and record(observed)["status"] == "closed":
            raise ClaimStepClosed(observed)
        if blocking := pick_work_blocker(checkout, project, observed):
            raise UnverifiedPickWork(observed, blocking)

    properties = dict(issue.get("properties") or {})
    prior_writes = set(properties)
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
    acknowledged = False
    reconciled = False

    def saved(observed: Mapping[str, Any]) -> bool:
        attempted = properties.keys() - prior_writes
        current = observed.get("properties") or {}
        return (
            bool(attempted)
            and attempted.issubset(complete_writes(current))
            and all(current[name] == properties[name] for name in attempted)
        )

    try:
        authorize(issue)
        if changed and not (own.get("step") or own.get("values")):
            # Its own property says it holds values, so that a search's
            # issue is read again whole (full), and its values come with it.
            authorize()
            call("PUT", target.path("properties", PROPERTY), dict(own, values=True))
        if changed:
            try:
                keep_values(target, values, properties, authorize=authorize)
            except (ClaimStepClosed, UnverifiedPickWork):
                raise
            except JiraError as error:
                if 0 < error.status < 500 or properties.keys() == prior_writes:
                    raise
                try:
                    issue = target.read()
                except JiraError as read_error:
                    return failed(
                        JiraError(
                            read_error.status,
                            f"Could not confirm the claim on {target.key} after the write failed. "
                            f"{read_error.text}",
                        )
                    )
                if not saved(issue):
                    return {
                        "status": "failed",
                        "reason": "adapter-failed",
                        "summary": (
                            f"Jira showed no published claim from this write on {issue['key']} "
                            "after the failed reply."
                        ),
                        "item": public_record(issue),
                        "exitCode": 1,
                    }
                reconciled = True
        acknowledged = True
        issue = target.read()
        if changed and not saved(issue):
            return {
                "status": "failed",
                "reason": "adapter-failed",
                "summary": f"Jira could not confirm the published claim on {issue['key']}.",
                "item": public_record(issue),
                "exitCode": 1,
            }
        authorize(issue)
        repaired = restoring or reopen_choice_roots(
            checkout, project, issue, repair_only=not changed
        )
        if not repaired:
            raise JiraError(409, "The claim still awaits repair of its choice work.")
        issue = target.read()
        authorize(issue)
    except UnverifiedPickWork as e:
        answer = e.response(closing=False)
        if saved(e.issue):
            answer["reason"] = "adapter-failed"
            answer["summary"] = f"Jira saved the claim on {e.issue['key']}. {e.text}"
        return answer
    except ClaimStepClosed as e:
        summary = f"{e.text} The claim was not published."
        if saved(e.issue):
            summary = (
                f"Jira saved the claim on {e.issue['key']}. "
                f"Open-step admission could not be confirmed. {e.text}"
            )
        return {
            "status": "failed",
            "reason": "step-closed",
            "summary": summary,
            "item": public_record(e.issue),
            "exitCode": 1,
        }
    except JiraError as e:
        if not acknowledged:
            return failed(e, [("item-not-found", 404)])
        answer = failed_write(e, issue["key"], project, target=target)
        answer["summary"] = "Recorded values on %s, but could not finish verifying the run: %s" % (
            issue["key"],
            e.text,
        )
        return answer
    count = len(request["values"])
    return {
        "status": "completed",
        "summary": f"Jira confirmed the saved claim on {issue['key']} after the failed reply."
        if reconciled
        else "Recorded %d value%s on %s." % (count, "" if count == 1 else "s", issue["key"]),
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
    confirming: set[str] = set()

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
        if (pending := staged_pick_hold(issue, scope_owner)) and active_pick_read(
            checkout, project, issue, owner=scope_owner
        ) is None:
            return refuse("choice-waiting", "%s awaits pick settlement in %s." % (key, pending))
        if not request.get("reopen") and (held := refuse_held_pick_choice(checkout, issue)):
            return refuse("choice-waiting", held)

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
            if not reopening and (held := refuse_held_pick_choice(checkout, evidence[key])):
                return refuse("choice-waiting", held)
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
            if not reopening and (held := refuse_held_pick_choice(checkout, evidence[key])):
                return refuse("choice-waiting", held)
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
                    and props.get(RETIRED_VOTE + r["key"]) != {"basis": basis}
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
                    confirming.add(write)
                current_records = checked_records()
                if key not in current_records:
                    return refuse(
                        "item-not-found",
                        "Confirmed choice write %s on %s, which could not be read back."
                        % (started, key),
                    )
                item = current_records[key]
                if held := refuse_held_pick_choice(checkout, evidence[key], confirming):
                    return dict(
                        refuse(
                            "choice-waiting",
                            f"Jira saved the staged choice on {key}. {held} Read a fresh basis."
                            if confirming
                            else held,
                        ),
                        item=record(evidence[key]),
                    )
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
            try:
                if held := refuse_held_pick_choice(checkout, target.read(), confirming):
                    return refuse("choice-waiting", held)
            except UnconfirmedVoteRetirement as retirement:
                return retirement.response()
            except (JiraError, OSError):
                pass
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
    except UnconfirmedVoteRetirement as retirement:
        return retirement.response()
    except (JiraError, OSError) as error:
        e = error if isinstance(error, JiraError) else JiraError(0, str(error))
        answer = failed(e, [("item-not-found", 404)])
        if started is not None:
            answer["summary"] = (
                "Choice write %s on %s could not finish; read its pending state before retrying. %s"
                % (started, key, answer["summary"])
            )
        return answer


def verified_choice_scopes(
    records: dict[str, Record], raw: dict[str, dict[str, Any]]
) -> dict[str, tuple[dict[str, Record], dict[str, dict[str, Any]]]]:
    """Reuse the evidence of choices already confirmed in this snapshot."""
    return {
        scope["id"]: (records, raw)
        for key, item in records.items()
        if item.get("choice") and (scope := raw.get(item.get("run") or key))
    }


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
    parents: dict[str, dict[str, Any] | None] = {str(issue["id"]): issue for issue in raw.values()}
    parents.update(raw)
    owners: dict[str, dict[str, Any] | None] = {}
    native_children: dict[str, list[dict[str, Any]]] = {}
    # The queue snapshot has already confirmed these choice owners and their
    # inputs together. An external scope absent from it is loaded at most once.
    choice_scopes = verified_choice_scopes(every, raw)
    attachment_holds: AttachmentHolds = {}
    attachment = check_attachments(request.get("root"), raw, attachment_holds)

    def known_parent(address: str) -> dict[str, Any] | None:
        if address not in parents:
            parents[address] = read_issue(address)
        return parents.get(address)

    def verified_pick_scope(item: Record) -> bool:
        try:
            source = raw[item["id"]]
            if migration_blocker(source):
                return False
            owner_issue = raw.get(item.get("run") or item["id"])
            if owner_issue is not None and unfinished_flat_inventory(owner_issue):
                return False
            if not TRACKER["info"].get("picks"):
                return not (
                    unsupported_pick_need(
                        source,
                        checkout=request.get("root"),
                        lookup=known_parent,
                        owners=owners,
                        native_children=native_children,
                        choice_scopes=choice_scopes,
                    )
                    or inherited_pick_hold(
                        request.get("root"), source, parent_read=known_parent, owners=owners
                    )
                )
            known = JiraPickRead(every.picks, raw) if isinstance(every, PickChoiceRecords) else None
            if inherited_pick_hold(
                request.get("root"),
                source,
                parent_read=known_parent,
                known=known,
                owners=owners,
                attachment_holds=attachment_holds,
            ):
                return False
            if known and (owner := known.graph.owner(item)):
                return item["id"] != owner["id"] and bool(known.graph.verified(owner))
            if issue_pick_scope(source, parent_read=known_parent)[0]:
                return False
            return True
        except JiraError:
            return False

    def verified_ready(item: Record) -> bool:
        if not verified_pick_scope(item):
            return False
        try:
            return (
                closing_choice_blocker(
                    item, every, calls=calls, check_edges=True, ready=True, attachment=attachment
                )
                is None
            )
        except JiraError:
            return False

    ready = [
        i
        for i in items
        if i["status"] == "open"
        and i["kind"] != "guard"
        and i["id"] not in held
        and (i.get("run") or i["id"]) not in incomplete
        and (not i.get("run") or i["run"] in every)
        and verified_ready(i)
    ]
    native_ids = {i["id"]: raw[i["id"]]["id"] for i in ready}
    try:
        visible = [
            shown_record(
                request.get("root"), project, raw[i["id"]], owners=owners, ready_verified=True
            )
            for i in ready
        ]
    except JiraError as error:
        return failed(error)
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
        "items": visible,
        "nativeIds": [native_ids[i["id"]] for i in ready],
        "exitCode": 0,
    }


@journey("journey.move-a-workspace")
def settle_migrated_item(request: Request) -> Response:
    project, refusal = opened(request.get("root"))
    if refusal or project is None:
        return refusal or dict(NO_WORKSPACE)
    target = IssueTarget(request["id"], request["id"], project)
    observations = ObservedParents(request.get("root"))

    def identified() -> dict[str, Any]:
        issue = target.read(observations)
        if not migration_authorized(issue, operation="settle-migrated-item"):
            raise JiraError(409, "The native migration receipt changed.")
        return issue

    def check() -> dict[str, Any]:
        issue = identified()
        parent = issue["fields"].get("parent") or {}
        parent_id = parent.get("id")
        if parent.get("key") and not parent_id:
            observations.retain(issue["key"], issue, first=True)
            parent_id = observations.parent_ids.get(issue["id"])
            if not parent_id:
                raise JiraError(409, "The migrated parent could not be verified.")
        needs = {
            native_prerequisite(issue, dict(link))["id"]
            for link in issue["fields"].get("issuelinks") or []
            if (link.get("type") or {}).get("name") == "Blocks" and link.get("inwardIssue")
        }
        if (record(issue)["status"], parent_id, needs) != (
            request["expectedStatus"],
            request.get("expectedParent"),
            set(request["expectedNeeds"]),
        ):
            raise JiraError(409, "The migrated status or relationships changed. Retry this copy.")
        properties = issue["properties"]
        if (
            "claimValues" in request
            and [
                value
                for value in written(properties)
                if request.get("verifyExecution") or value["label"] in request["claimLabels"]
            ]
            != request["claimValues"]
        ):
            raise JiraError(409, "The migrated claim changed before settlement. Retry this copy.")
        if request.get("repair") or request.get("verifyExecution"):
            item = record(issue)
            if item["status"] == "closed":
                held = blockers(request.get("root"), project, issue["key"], item, issue, first=True)
            elif item["status"] == "in_progress":
                waiting = pick_work_blocker(request.get("root"), project, issue, starting=True)
                held = [waiting] if waiting else []
            else:
                held = []
            if held:
                raise JiraError(
                    409,
                    "%s is %s while %s blocks it. Reconcile its native status before retrying."
                    % (issue["key"], item["status"], held[0]),
                )
        return dict(properties[ALLOCATION])

    def store_receipt(receipt: dict[str, Any], **state: Any) -> None:
        wanted = dict(receipt, **state)
        try:
            call("PUT", target.path("properties", ALLOCATION), wanted)
        except JiraError:
            if identified()["properties"][ALLOCATION] != wanted:
                raise
        if identified()["properties"][ALLOCATION] != wanted:
            raise JiraError(409, "Jira did not confirm the migration receipt.")

    try:
        issue = identified()
        receipt = issue["properties"][ALLOCATION]
        repair = request.get("repair")
        generation = request.get("generation")
        if request.get("holdRepair"):
            if not repair:
                raise JiraError(409, "The relationship repair has no journal identity.")
            if pending_migration(issue):
                if receipt.get("migrationRepair") != repair:
                    raise JiraError(409, "A different unfinished operation owns this allocation.")
            else:
                store_receipt(
                    receipt, migrationPending=True, migrationRepair=repair, migrationSettling=None
                )
            return {
                "status": "completed",
                "summary": "Held the allocation for relationship repair.",
            }
        if not generation:
            raise JiraError(409, "The migration release has no journal identity.")
        last_release = receipt.get("migrationRelease")
        released = last_release == generation
        owns_repair = bool(
            repair and repair == receipt.get("migrationRepair") and pending_migration(issue)
        )
        if last_release and not released and not owns_repair:
            raise JiraError(409, "This allocation has already transferred to a different release.")
        if request.get("inspectRelease"):
            return {
                "status": "completed",
                "summary": "Checked the native migration release receipt.",
                "released": released,
            }
        if released:
            return {"status": "completed", "summary": "Confirmed the original migration release."}
        if repair and repair != receipt.get("migrationRepair"):
            raise JiraError(409, "The native relationship repair changed.")
        receipt = check()
        if receipt.get("migrationSettling") != generation:
            store_receipt(receipt, migrationPending=False, migrationSettling=generation)
        try:
            staged = check()
            if staged.get("migrationSettling") != generation:
                raise JiraError(409, "Jira no longer holds this migration release.")
        except JiraError:
            # Preparation never authorizes execution. Restore the simpler hold
            # where possible. A lost rollback still leaves the staged hold in Jira.
            current = identified()["properties"][ALLOCATION]
            if current.get("migrationSettling") == generation:
                store_receipt(current, migrationPending=True, migrationSettling=None)
            raise
        # This is the ownership transfer. Reconcile its receipt alone. Native
        # edits after this write belong to the destination even if the reply is lost.
        store_receipt(
            staged,
            migrationPending=False,
            migrationSettling=None,
            migrationRelease=generation,
        )
    except JiraError as error:
        return failed(error, [("item-not-found", 404)])
    return {"status": "completed", "summary": "Verified the migrated status and relationships."}


@journey("journey.move-a-workspace")
def publish_migrated_run(request: Request) -> Response:
    if request.get("checkOnly"):
        return {"status": "completed", "summary": "Jira can preserve published roles."}
    project, refusal = opened(request.get("root"))
    if refusal or project is None:
        return refusal or dict(NO_WORKSPACE)
    owner = IssueTarget(request["id"], request["id"], project)
    try:
        top = owner.read()
        members = request["members"]
        expected = {member["id"] for member in members}
        omitted = request.get("omittedMembers") or []
        if (
            len(expected) != len(members)
            or not (expected or omitted)
            or owner.native_id in expected
        ):
            raise JiraError(409, "The migration needs distinct native member IDs.")
        props = top.get("properties") or {}
        existing = published_jira_steps(top)
        former = {
            role["memberId"]: name
            for name, role in props.items()
            if name.startswith(MEMBER_ROLE)
            and isinstance(role, dict)
            and role.get("published") is True
            and isinstance(role.get("memberId"), str)
        }
        if existing is None and props.get(PUBLISHED_STEPS) != {"pending": True, "migration": True}:
            raise IncompleteRun(top["key"], "the original migration publication")
        replaced: set[str] = set()
        retirements: list[dict[str, Any]] = []
        omitted_ids: set[str] = set()
        for receipt in omitted:
            native = receipt["id"]
            issue = IssueTarget(native, native, project).read()
            if (
                native in expected | omitted_ids | {owner.native_id}
                or issue["id"] != native
                or not receipt.get("token")
                or allocation_token(issue) != receipt["token"]
                or not verified_run(issue, owner=top)
            ):
                raise IncompleteRun(top["key"], native)
            omitted_ids.add(native)
            if name := former.get(native):
                retirements.append({"key": name, "value": dict(props[name], published=False)})
        drafts = set(former) - expected - omitted_ids if existing is None else set()
        acknowledged_losses: set[str] = set()
        roles = []
        seen = {top["key"]}
        for member in members:
            ident = member["id"]
            issue = IssueTarget(ident, ident, project).read()
            if issue["key"] in seen or issue["id"] != ident or member.get("token") != ident:
                raise RunChanged(top["key"])
            seen.add(issue["key"])
            if "claimValues" in member:
                actual = [
                    value
                    for value in written(issue.get("properties") or {})
                    if value["label"] in member["claimLabels"]
                ]
                if actual != member["claimValues"]:
                    raise JiraError(
                        409, "The migrated claim of %s changed before publication." % issue["key"]
                    )
            role = (issue.get("properties") or {}).get(PROPERTY) or {}
            caller = stored_caller_id(issue, top)
            if (
                not verified_run(issue, owner=top)
                or role.get("step") != member["step"]
                or role.get("calls") != member["calls"]
                or caller != member["within"]
            ):
                raise IncompleteRun(top["key"], issue["key"])
            if caller:
                calling_issue = IssueTarget(caller, caller, project).read()
                if not blocking_link_ids(calling_issue, None, issue["id"]):
                    raise IncompleteRun(top["key"], calling_issue["key"])
            losses = {
                evidence["id"]
                for evidence in [member.get("replaces"), *member.get("replacesAlternatives", [])]
                if evidence and evidence.get("id")
            }
            acknowledged_losses.update(losses)
            if ident in former:
                key = former[ident]
            elif existing is not None:
                matching = losses & former.keys() - expected - replaced
                if len(matching) != 1:
                    raise IncompleteRun(top["key"], issue["key"])
                old = matching.pop()
                prior = [
                    (REPLACED_MEMBER + address, props[REPLACED_MEMBER + address])
                    for address in recorded_predecessors(top)
                    if retired_role_identity(top, address) == old
                ]
                if not prior or read_issue(old) is not None:
                    raise IncompleteRun(top["key"], old)
                retirements.append({"key": former[old], "value": {"retiredPublication": True}})
                retirements.extend(
                    {
                        "key": name,
                        "value": dict(receipt, memberId=old, publicationReplacement=True),
                    }
                    for name, receipt in prior
                )
                key = MEMBER_ROLE + "id-" + ident
                replaced.add(old)
            else:
                key = MEMBER_ROLE + "id-" + ident
            record = dict(stored_member_role(role), memberId=ident, published=True)
            roles.append({"key": key, "value": record})
        if len({role["key"] for role in roles}) != len(expected):
            raise RunChanged(top["key"])
        if existing is not None and existing - replaced - omitted_ids != expected - {
            role["value"]["memberId"] for role in roles if role["value"]["memberId"] not in former
        }:
            raise IncompleteRun(top["key"], "its existing published allocations")
        if existing is None:
            # Each value is bounded independently. The initial pending marker
            # holds the root and its members until the digest is verified.
            if drafts - acknowledged_losses:
                raise IncompleteRun(top["key"], min(drafts - acknowledged_losses))
            discarded = {
                key: native
                for key in recorded_predecessors(top)
                if (native := retired_role_identity(top, key)) in acknowledged_losses
            }
            for native in sorted(drafts | set(discarded.values())):
                if read_issue(native) is not None:
                    raise IncompleteRun(top["key"], native)
                if native in drafts:
                    retirements.append(
                        {"key": former[native], "value": {"retiredPublication": True}}
                    )
            for role in roles:
                if props.get(role["key"]) != role["value"]:
                    call("PUT", owner.path("properties", role["key"]), role["value"])
            publish_jira_steps(owner, expected, alongside=retirements)
        else:
            changes = [role for role in roles if props.get(role["key"]) != role["value"]]
            if changes or retirements:
                publish_jira_steps(owner, expected, alongside=[*changes, *retirements])
    except JiraError as error:
        return failed(error)
    return {"status": "completed", "summary": "Verified the migrated run publication."}


TRACKER: dict[str, Any] = {
    "info": {
        "name": "jira",
        "version": VERSION,
        "interface": 5,
        "origin": "loaded",
        "nativeNeeds": True,
        "messages": True,
        "prefixes": True,
        "expunges": True,
        "namedRuns": True,
        "messageBytes": MESSAGE_BYTES,
        "nativeRelationshipIds": True,
        "nests": True,
        "choices": True,
        "picks": True,
        "replacesDeletedMembers": True,
        "recoverableAllocations": True,
        "checkTarget": os.environ.get("JIRA_CHECK_PROJECT"),
        "extras": ["publish-migrated-run", "settle-migrated-item"],
        "publishesRunInventory": True,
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
        "operation.write-item-message": jira_write_item_comment,
        "operation.read-item-messages": jira_read_item_comments,
        "operation.expunge-item-message": jira_expunge_item_message,
        "operation.record-choice": jira_record_choice,
        "operation.record-pick": jira_record_pick,
    },
    "extras": {
        "publish-migrated-run": publish_migrated_run,
        "settle-migrated-item": settle_migrated_item,
    },
    "marksAllocationDispatch": True,
    "store": store,
}


def recover_migration_hold(root: str, evidence: Mapping[str, Any]) -> Response:
    """Release an abandoned ordinary copy against its confirmed native state."""
    cfg = config()
    project, refusal = opened(root)
    if cfg is None or refusal or project is None:
        return refusal or dict(NO_WORKSPACE)
    try:
        native = evidence.get("nativeId")
        token = evidence.get("allocationToken")
        parent = evidence.get("parent")
        needs = evidence.get("needs")
        values = evidence.get("values")
        if (
            evidence.get("site") != cfg[0]
            or not isinstance(native, str)
            or not native.isdecimal()
            or not isinstance(token, str)
            or not re.fullmatch(r"[0-9a-f]{32}", token)
            or not isinstance(evidence.get("sourceId"), str)
            or not evidence.get("sourceId")
            or evidence.get("status") not in ("open", "in_progress", "closed", "blocked")
            or "parent" not in evidence
            or (parent is not None and (not isinstance(parent, str) or not parent.isdecimal()))
            or not isinstance(needs, list)
            or not all(isinstance(need, str) and need.isdecimal() for need in needs)
            or len(set(needs)) != len(needs)
            or not isinstance(values, list)
            or not all(
                isinstance(value, dict)
                and set(value) == {"label", "text"}
                and all(isinstance(part, str) for part in value.values())
                for value in values
            )
        ):
            raise JiraError(
                409,
                "Confirm the site, native ID, source receipt, status, parent, needs and values.",
            )
        issue = IssueTarget(native, native, project).read()
        allocation = (issue.get("properties") or {}).get(ALLOCATION) or {}
        item = record(issue)
        if (
            issue["id"] != native
            or allocation.get("token") != token
            or allocation.get("source") != evidence["sourceId"]
            or not pending_migration(issue)
        ):
            raise JiraError(
                409, "The original unfinished allocation receipt could not be confirmed."
            )
        if item["kind"] != "task" or any(
            item.get(field) for field in ("run", "within", "calls", "ownsRun", "choice", "pick")
        ):
            raise JiraError(
                409, "Restore the migration journal to recover this formula allocation."
            )
        scope = ORPHAN_MIGRATION.set(("settle-migrated-item", native, {native: token}))
        try:
            return settle_migrated_item(
                {
                    "root": root,
                    "id": native,
                    "generation": os.urandom(16).hex(),
                    "repair": allocation.get("migrationRepair"),
                    "expectedStatus": evidence["status"],
                    "expectedParent": parent,
                    "expectedNeeds": needs,
                    "claimValues": values,
                    "verifyExecution": True,
                }
            )
        finally:
            ORPHAN_MIGRATION.reset(scope)
    except JiraError as error:
        return failed(error, [("item-not-found", 404)])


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
    orphan = commands.add_parser("recover-migration-hold")
    orphan.add_argument("evidence", help="Operator-verified JSON for the abandoned allocation")
    arguments = parser.parse_args()
    if arguments.command == "recover-migration-hold":
        try:
            with open(arguments.evidence, encoding="utf-8") as evidence_file:
                evidence = json.load(evidence_file)
            if not isinstance(evidence, dict):
                raise ValueError("The recovery evidence must be a JSON object.")
            restored = recover_migration_hold(os.getcwd(), evidence)
            parser.exit(0 if restored["status"] == "completed" else 1, restored["summary"] + "\n")
        except (OSError, ValueError) as error:
            parser.exit(1, str(error) + "\n")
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
