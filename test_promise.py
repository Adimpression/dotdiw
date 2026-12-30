#!/usr/bin/env python3
"""Does dotdiw keep to its operation algebra?

operation-idl.json names the operations, what each calls, and which tracker
and git commands each crosses the product boundary with. POA checks that file
against the governed source model and checks journey declarations on the
binding callables. These tests also hold the actual standalone program to
the file from its source, with a separate Buf-based gRPC conformance harness.

    python3 -I test_promise.py

The sort of every top-level definition in `dotdiw` -- infrastructure, the
door, the tracker door, an adapter, the shipped formula management provider,
the command-line interface, one operation's helpers, or an operation -- is
written here. It is the proof that no behaviour is shared outside the
operation algebra, and the test that fails when a function is added without
saying which of the eight it is.

The door is held too: its table is a fresh generation from the IDL, a body is
reached only through it, `main()` calls only it and infrastructure, nothing
behind it writes to the terminal, and it raises naming the operation and the
key when a request or a response steps outside its type.

So is the tracker door, the sixth sort: its table is the IDL's tracker
interface regenerated, an adapter is held to that shape before it can answer,
the adapter that answers is the request's, the workspace's or the default, an
unknown one is a failed response, and a key outside either type raises -- for
a shipped adapter; a loaded one's mistake is a failed response in one line.

And the adapters, the seventh: local, one sqlite file that runs nothing, and
beads, the one sort that names the binary, runs it and rewrites its name.
The bodies reach a tracker only through the tracker door; every bd command
the beads adapter runs is declared on the operation of the interface it
answers, or on the body its extra serves; and the terminal is touched by
the pass-through's runner alone.

And the shipped formula management provider, the eighth: directory, a
directory of formula files outside any checkout, answering list and show. It
calls no operation, and the bodies reach it through its table alone, as they
reach a provider module loaded from a file.
"""

import ast
import copy
import importlib.machinery
import importlib.util
import inspect
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from typing import Any
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "dotdiw")
IDL = os.path.join(HERE, "operation-idl.json")
BINDINGS = os.path.join(HERE, "promise_bindings.py")
CONTRACT = os.path.join(HERE, "contracts", "named-work-found-its-procedure.cesc.yaml")
ARTIFACTS = os.path.join(HERE, "poa", "generate-project.py")
WATERMARKS = os.path.join(HERE, "events", "source-watermarks.yaml")
POA = os.path.expanduser(os.environ.get("DOTDIW_POA", "~/poa"))

# This is the project's permitted binding surface, independently of the generator.
APPLICATION_ATTACHMENTS = frozenset(
    {
        "interfaceBindings",
        "implementationBindings",
        "eventStructureContracts",
        "observabilityBindings",
        "reportBindings",
        "storySummaryBindings",
        "projections",
        "updates",
    }
)

# Shared by any body and deciding nothing about the product: how to run git,
# resolving the checkout's workspace under the home and the adapter it chose,
# tokenising, the FTS storage, file parsing, and the witness log's append and
# read. And the one rule a close is held to wherever it runs -- what stands
# open before an item, and a tracker set right after a close -- which the
# pass-through and an adapter whose tracker knows no run hold alike; and how
# an item shown is held to the id it was asked by, one held whole or a word a
# person gave, which the bodies, the pass-through and an adapter share.
INFRASTRUCTURE = {
    "discussion_fields",
    "held_choice",
    "held_choices",
    "choice_told",
    "applicable_needs",
    "implicit_child",
    "native_children_by_parent",
    "choice_in_records",
    "choice_relationship_history",
    "choice_attachment_evidence",
    "PickRecords",  # Associates supplied records with their pick evaluation.
    "PickSnapshot",  # Computes a view from supplied records, with no tracker effects.
    "pick_choice_evidence",
    "filter_pick_blocker",
    "has_pick_data",
    "staged_pick_owner",
    "authored_pick",
    "validate_pick_plan",
    "valid_pick_provenance",
    "valid_pick_report",
    "pick_report_action",
    "migrated_choice_bases",
    "choice_blocker",
    "closing_choice_blocker",
    "membership_blocker",
    "required_evidence_inputs",
    "obligation_scopes",
    "members_by_owner",
    "choice_ancestors",
    "extra_choice_sources",
    "beads_inactive_child_parents",
    "choice_inactive",
    "choice_reopened",
    "choice_sources",
    "choice_waits",
    "choice_record_key",
    "withdrawn_choice",
    "journey",
    "verify_unread",
    "read_claim",
    "step_told",
    "held_claim",
    "keep_verify_using",
    "read_verify_using",
    "repository_of",
    "checkout_remotes",
    "failed_as",
    "shared_step_id",
    "tracker_step",
    "merged_values",
    "filled",
    "steps_in_order",
    "step_named",
    "step_key",
    "what_stands_open",
    "stands_under",
    "pours_held",
    "closes_held",
    "known_whole",
    "shown_by_its_id",
    "shown_for_a_word",
    "held_to_the_run",
    "git",
    "configured_actor",
    "repo_root",
    "workspace",
    "checkout_config",
    "config_stamp",
    "forget_workspace",
    "tracker_name",
    "adopted",
    "checkout_adopted",
    "toks",
    "load_formula",
    "no_fts5",
    "Index",
    "Scope",
    "Gate",
    "a_request",
    "hold_index",
    "held_index",
    "held_formula",
    "witness_on",
    "request_started",
    "witness",
    "release_held",
    "witnessed",
    "formula_files",
    "package_dirs",
    "module_loader",
    "provider_dirs",
    "load_provider",
    "read_registry",
    "read_providers",
    "write_registry",
    "registry_lock",
    "suffix_owner",
    "shell_word",
    "held_for_writing",
    "save_submission",
    "MigrationHolds",
    "made_by_a_stopped_move",
    "migration_holds_in",
    "allocation_dispatch",
    "adoption_lock",
    "held_at",
    "digest_of",
    "item_etag",
    "run_etag",
}

# The formula management provider that ships inside dotdiw: a directory on the
# file system, answering list and show. Like an adapter, it is reached through
# its table by the bodies, never by name.
PROVIDERS = {
    "directory_store",
    "directory_describe",
    "directory_formula",
    "directory_list",
    "directory_show",
}

# The door: the one way an operation is invoked, holding the request and the
# response to their types and appending the witness from the response.
DOOR = {"DoorError", "DoorSpec", "invoke", "witness_from"}

# The tracker door: the one way an operation of the tracker interface is
# invoked, and the one way an adapter's extra or an adapter's own callable is,
# each beginning a request where none runs (a_request). The registry holds
# adapters to the interface's shape, the loader brings one in from the home by
# name, resolve_tracker says which one answers a request, and invoke_tracker
# holds both sides to their types.
TRACKER = {
    "TrackerDoorSpec",
    "TrackerTable",
    "settle_adapter",
    "record_kinds",
    "hold_value",
    "register_tracker",
    "tracker_dirs",
    "tracker_file",
    "load_tracker",
    "tracker_with_store",
    "resolve_tracker",
    "tracker_found",
    "tracker_unknown",
    "is_loaded",
    "adapter_failed",
    "invoke_tracker",
    "asked_of_the_tracker",
    "hold_tracker_response",
    "settle_exit_code",
    "invoke_extra",
    "asked_of_an_extra",
    "invoke_adapter",
    "stamp_etags",
    "legacy_discussion_adapter",
    "checked_pr_choice",
    "pr_release_profile",
}

# The adapters that ship inside dotdiw: name -> its definitions. The beads
# adapter is the one sort that names the binary; its runners are below. The
# local adapter runs nothing: sqlite is the standard library, not a product.
ADAPTERS = {
    "beads": {
        "beads_record_choice",
        "beads_choice_revision_ids",
        "BeadsChoiceRevisions",
        "beads_choice_members",
        "beads_choice_attachment_targets",
        "beads_revise",
        "beads_reopen_choice_roots",
        "beads_find",
        "beads_command",
        "beads_options",
        "beads_forward_hierarchy",
        "beads_forward_hierarchy_write",
        "beads_forward_parent_update",
        "beads_checked_hierarchy",
        "beads_close_options",
        "beads_close_commands",
        "beads_close_payload",
        "beads_native_molecule",
        "beads_formula_complete",
        "beads_check_migration_statuses",
        "beads_close_continuation",
        "beads_native_blockers",
        "beads_keep",
        "beads_take",
        "beads_read",
        "beads_session",
        "beads_environment",
        "beads_holds",
        "beads_shown",
        "beads_marked",
        "beads_metadata",
        "beads_own",
        "beads_left_as_given",
        "beads_means",
        "beads_moved",
        "beads_upgrade",
        "beads_store",
        "beads_env",
        "beads_quiet",
        "beads_batch",
        "beads_left_out",
        "beads_partial",
        "beads_terminal",
        "beads_run",
        "beads_json",
        "beads_rows",
        "beads_record",
        "beads_native_parents",
        "beads_record_here",
        "beads_write_receipt",
        "beads_write_matches",
        "beads_native_revision",
        "beads_write_edges",
        "beads_write_guard",
        "beads_update_revision_supported",
        "beads_choice_repair_preflight",
        "beads_repair_edit",
        "beads_unconfirmed_write",
        "beads_inventory_rows",
        "beads_revision_records",
        "beads_pick_evidence_revisions",
        "beads_pick_evidence_revision",
        "beads_released_guard",
        "beads_role_identity",
        "beads_scope_identity",
        "beads_adopt_identity",
        "beads_checked_endpoints",
        "beads_row_identity",
        "beads_close_proof",
        "beads_bind_close_inputs",
        "beads_scope_matches",
        "beads_scope_states",
        "beads_scope_holds",
        "beads_inventory_membership",
        "beads_related_rows",
        "beads_close_scope_hold",
        "beads_verify_close_membership",
        "beads_related_proof",
        "beads_scoped_member",
        "beads_public_member",
        "beads_controlled_membership",
        "beads_pick_graph",
        "beads_pick_settlement_plan",
        "beads_pick_exchange",
        "beads_pick_activate",
        "beads_pick_companion",
        "beads_pick_capable",
        "beads_checked_close",
        "beads_checked_close_command",
        "beads_pick_invoke",
        "beads_pick_probe",
        "beads_pick_conversation",
        "beads_work_frame",
        "beads_managed_pours",
        "beads_closed_already",
        "beads_pick_work",
        "beads_pick_completion_target",
        "beads_managed_work",
        "beads_close_observation",
        "beads_close_managed",
        "beads_close_related",
        "beads_unverified_close",
        "beads_managed_commands",
        "beads_mark_managed",
        "beads_value_changes",
        "beads_pick_choice_plan",
        "beads_record_pick",
        "beads_held_time",
        "beads_failed",
        "beads_actor",
        "beads_typed",
        "beads_label_kept",
        "beads_open",
        "beads_describe",
        "beads_comment_writer",
        "beads_comment",
        "beads_comment_id",
        "beads_held_record",
        "beads_held_messages",
        "beads_write_held",
        "beads_reconcile_comment",
        "beads_read_item_comments",
        "beads_write_item_comment",
        "beads_expunge_item_message",
        "beads_create",
        "beads_create_item",
        "beads_need",
        "beads_link",
        "beads_pour",
        "beads_named_pour",
        "beads_pour_guarded",
        "beads_poured_roles",
        "beads_pour_attempt_summary",
        "beads_migration_holds",
        "beads_migrating",
        "beads_close",
        "beads_show",
        "beads_list",
        "beads_listing",
        "beads_to_status",
        "beads_waiting",
        "beads_update",
        "beads_edit",
        "beads_ready",
        "beads_ready_under",
        "beads_ready_scope",
        "beads_ready_in_scope",
        "beads_record_values",
        "beads_values",
        "beads_value_key",
        "beads_value_held",
        "beads_forward",
        "beads_restore",
        "beads_publish_migration",
        "beads_recovery_read",
        "beads_metrics_off",
    },
    "local": {
        "local_revise",
        "local_hold_choices",
        "local_hold_relationships",
        "local_choice_records",
        "local_reopen_choice_roots",
        "local_record_choice",
        "local_record_pick",
        "local_hold_picks",
        "local_store",
        "local_columns",
        "local_upgrade",
        "local_connect",
        "local_original_work",
        "local_write",
        "local_refused",
        "local_now",
        "local_new_id",
        "local_fetch",
        "local_record",
        "local_records",
        "local_calls",
        "local_hold_calls",
        "local_under",
        "local_blockers",
        "local_publish",
        "local_publish_migration",
        "local_recover_publication",
        "local_publication",
        "local_publication_receipt",
        "local_inventory_holds",
        "local_inventory_evidence",
        "local_waiting",
        "local_closing",
        "local_open",
        "local_describe",
        "local_create",
        "local_need",
        "local_pour",
        "local_close",
        "local_show",
        "local_list",
        "local_update",
        "local_ready",
        "local_record_values",
        "local_open_needs",
        "local_inherited_needs",
        "local_comment",
        "local_message_fields",
        "local_hold_message_fields",
        "local_write_item_comment",
        "local_read_item_comments",
        "local_expunge_item_message",
    },
}

# What each adapter's extras serve: the body that reaches the extra, and so
# the operation its tracker commands are declared on.
EXTRAS = {
    "checked-close": "operation.forward-to-the-tracker",
    "bind-close-inputs": "operation.forward-to-the-tracker",
    "verify-close-membership": "operation.forward-to-the-tracker",
    "close-continuation": "operation.forward-to-the-tracker",
    "check-migration-statuses": "operation.migrate-workspace",
    "publish-migrated-run": "operation.migrate-workspace",
    "settle-migrated-item": "operation.migrate-workspace",
    "recover-local-publication": "operation.forward-to-the-tracker",
    "forward": "operation.forward-to-the-tracker",
    "read": "operation.forward-to-the-tracker",
    "restore-status": "operation.forward-to-the-tracker",
    "read-for-recovery": "operation.forward-to-the-tracker",
    "ready-under": "operation.forward-to-the-tracker",
    "close-related": "operation.forward-to-the-tracker",
    "metrics-off": "operation.turn-metrics-off",
    "upgrade": "operation.undo-earlier-adoption",
}

# The interfaces. The command line: parse the affordance, build the request,
# call the operation. gRPC, which the command line starts with serve: the
# projection's descriptor built from the door's types, a message turned into
# the request, the operation called, the answer turned into the message.
# Infrastructure and operations, nothing else, may be called here.
INTERFACE = {
    "show_choice",
    "show_pick",
    "own_flags",
    "extract_tracker",
    "main",
    "present",
    "show_teach",
    "show_index",
    "show_list",
    "show_show",
    "show_match",
    "show_notice",
    "show_check",
    "show_nudge",
    "show_write",
    "show_metrics",
    "show_undo",
    "show_declare",
    "show_report",
    "show_actor",
    "show_adopt",
    "show_name",
    "show_pour",
    "show_forward",
    "show_trackers",
    "show_use",
    "show_check_tracker",
    "show_migrate",
    "show_new_tracker",
    "show_providers",
    "show_claim",
    "show_discussion",
    "serve",
    "grpc_field",
    "grpc_kind",
    "grpc_descriptor",
    "grpc_request",
    "grpc_message",
    "grpc_answer",
}

# Module-level definitions that are part of exactly one operation's body.
HELPERS = {
    "WriteFormula": {
        "Titles",
        "slug",
        "past_titles",
        "steps_from",
        "PickCaptureUnsupported",
        "CaptureSourceUnavailable",
    },
    "CheckTracker": {"conformance_scenario", "candidate_registered"},
    "ReadNewMessages": {"message_read_ids", "MessageReadError"},
    "ShowProviderFormula": {"formula_body"},
    "NameTheWork": {"parent_a_guard"},
    "PourProcedure": {
        "pour_procedure_from",
        "formula_identity",
        "planned_calls",
        "planned_steps",
        "poured_within",
        "claimed_steps",
        "calls_declare_picks",
        "ordered_pick_dependencies",
    },
    "ForwardToTheTracker": {
        "answered",
        "refusal",
        "command_words",
        "read_in_records",
        "held_at_the_command_line",
        "ready_in_records",
        "close_continuation",
        "stopped_here",
        "closes_that_follow",
        "through_the_pass_through",
        "tracker_command_at_sight",
        "what_the_command_asks",
        "edge_pairs",
        "what_the_close_closed",
        "forwarded",
        "named_in",
        "ready_the_tracker_may_give",
    },
}

# What runs a tracker or git command, and the dependency it crosses into.
# The tracker's runners belong to its adapter, and nothing else calls them.
RUNNERS = {
    "git": "product.git",
    "beads_quiet": "product.beads",
    "beads_terminal": "product.beads",
    "beads_run": "product.beads",
    "beads_pick_exchange": "product.beads",
    "beads_pick_activate": "product.beads",
    "beads_pick_work": "product.beads",
    "beads_pick_probe": "product.beads",
    "beads_pick_invoke": "product.beads",
}


def load_idl():
    with open(IDL, encoding="utf-8") as fh:
        return json.load(fh)


NAME = {o["operationId"]: o["name"] for o in load_idl()["operations"]}


def record_class(type_id):
    """The class dotdiw defines for a record type: type.tracker-item -> TrackerItem."""
    return "".join(word.capitalize() for word in type_id.split(".", 1)[1].split("-"))


def function_for(operation_id):
    """The body's name is the IDL's name for the operation."""
    return NAME[operation_id]


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


GENERATOR = load_module("complete_idl_for_sorts", ARTIFACTS)


def inner_ids(idl):
    """The tracker interface's operations: an adapter answers, no body."""
    return {o["operationId"] for o in GENERATOR.inner_operations(idl)}


def pending_ids(idl):
    """Operations whose binding is not-yet-implemented: no body yet."""
    return {
        b["operationId"]
        for b in idl["implementationBindings"]
        if b["implementationMode"] == "not-yet-implemented"
    }


def bodies_of(idl):
    """Body name -> operation, for every operation a body in dotdiw answers."""
    skip = inner_ids(idl) | pending_ids(idl)
    return {o["name"]: o for o in idl["operations"] if o["operationId"] not in skip}


class Source:
    """What each top-level definition in dotdiw calls, read from its AST."""

    def __init__(self, path=SCRIPT):
        with open(path, encoding="utf-8") as fh:
            self.tree = ast.parse(fh.read(), path)
        self.defs = {
            node.name: node
            for node in self.tree.body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
        }

    def names_called(self, name):
        """Top-level names called anywhere in a definition, nested defs included."""
        out = set()
        for node in ast.walk(self.defs[name]):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in self.defs:
                    out.add(node.func.id)
        return out

    def operations_invoked(self, name, door="invoke"):
        """Operation ids a definition invokes through a door, by literal id:
        the door's with invoke, the tracker door's with invoke_tracker, and
        an adapter's extras by name with invoke_extra. A definition that
        hands the door a name it composes -- the conformance scenario, one
        operation of the interface at a time -- reaches every operation id
        written in it."""
        out = set()
        for node in ast.walk(self.defs[name]):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == door
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                out.add(node.args[0].value)
        return out

    def composes_a_door_call(self, name, door):
        """Whether a definition hands the door a name it builds, not a literal."""
        return any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == door
            and node.args
            and not isinstance(node.args[0], ast.Constant)
            for node in ast.walk(self.defs[name])
        )

    def operation_ids_written(self, name):
        """Every operation id written as a string in a definition."""
        return {
            n.value
            for n in ast.walk(self.defs[name])
            if isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and re.fullmatch(r"operation\.[a-z0-9-]+", n.value)
        }

    def commands(self, name):
        """(runner, words) for every literal git([...]) or beads_quiet([...]) call.

        The words are the leading string constants of the list; a variable
        ends them, so git(["config", "--unset", HOOKS_KEY]) is config --unset.
        """
        out = []
        # argv = ["update", request["id"], "--json"] and then argv += ...:
        # the literal is the first assignment to the name.
        assigned = {}
        for node in ast.walk(self.defs[name]):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id not in assigned
            ):
                assigned[node.targets[0].id] = node.value
        for node in ast.walk(self.defs[name]):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in RUNNERS
                and node.args
            ):
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Name) and arg.id in assigned:
                arg = assigned[arg.id]
            while isinstance(arg, ast.BinOp):  # ["diff", "--name-only", "--"] + rels
                arg = arg.left
            if isinstance(arg, ast.Name):  # whatever was given: the pass-through
                out.append((node.func.id, ["*"]))
                continue
            if not isinstance(arg, ast.List):
                out.append((node.func.id, ["*"]))
                continue
            words = []
            for elt in arg.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    words.append(elt.value)
                else:
                    break
            if words:
                out.append((node.func.id, words))
        return out


def body_of(source, operation):
    """The operation's function and the helpers that belong to its body."""
    return {operation} | HELPERS.get(operation, set())


def commands_of(source, operation):
    """Every literal git or tracker command a body runs, directly or through
    the infrastructure it calls: `workspace()` runs `git config --local
    --get` on the body's behalf, and the body declares it; so does the
    tracker door, which reads the workspace's adapter the same way."""
    return commands_within(source, body_of(source, operation))


def commands_within(source, parts):
    """The literal commands run by a set of definitions and the infrastructure
    and door functions they reach; an adapter's parts reach each other too."""
    parts = set(parts)
    adapters = set().union(*ADAPTERS.values())
    reach = (INFRASTRUCTURE | TRACKER | adapters) - set(RUNNERS)
    todo = list(parts)
    while todo:  # to any depth: the door begins a request, then answers within it
        for called in source.names_called(todo.pop()) & reach:
            if called not in parts:
                parts.add(called)
                todo.append(called)
    out = []
    for part in parts:
        out.extend(source.commands(part))
    return out


def adapter_parts(module, source, name):
    """Operation id -> the adapter functions that answer it, the function in
    the table and what it calls among the adapter's own definitions; and
    the same for each extra, keyed by the operation the extra serves."""
    table = module.TRACKERS[name]
    out = {}
    for op, fn in table["operations"].items():
        out[op] = {fn.__name__}
    for extra, fn in (table.get("extras") or {}).items():
        out.setdefault(EXTRAS[extra], set()).add(fn.__name__)
    return out


def every_adapter_parts(module, source):
    """The same, over every shipped adapter, merged."""
    out: dict[str, Any] = {}
    for name in ADAPTERS:
        for op, fns in adapter_parts(module, source, name).items():
            out.setdefault(op, set()).update(fns)
    return out


def same_command(declared, literal):
    """Whether a declared `verb flags` names the literal command in the source.

    One may carry a flag the other does not -- `-z` is in the code and not in
    the declaration, `--force` is in the declaration and after a variable in
    the code -- so the verb must agree and one flag set must contain the other.
    """
    if declared == ["*"]:
        return True
    if declared[0] != literal[0]:
        return False
    a, b = set(declared[1:]), set(literal[1:])
    return a <= b or b <= a


class TheSort(unittest.TestCase):
    """Every definition in dotdiw is one of eight things, and says which."""

    idl: dict[str, Any]
    source: Source
    operations: dict[str, Any]

    @classmethod
    def setUpClass(cls):
        cls.idl = load_idl()
        cls.source = Source()
        cls.operations = bodies_of(cls.idl)

    def test_every_definition_is_sorted(self):
        helpers = set().union(*HELPERS.values())
        adapters = set().union(*ADAPTERS.values())
        records = {record_class(t["typeId"]) for t in self.idl["types"] if t["kind"] == "record"}
        expected = (
            INFRASTRUCTURE
            | INTERFACE
            | DOOR
            | TRACKER
            | PROVIDERS
            | adapters
            | helpers
            | records
            | set(self.operations)
        )
        self.assertEqual(
            set(self.source.defs),
            expected,
            "a top-level definition is not infrastructure, interface, "
            "the door, the tracker door, an adapter, the shipped formula "
            "management provider, an operation, one operation's helper, "
            "or a record type of the IDL",
        )

    def test_every_operation_is_one_function_taking_one_request(self):
        module = load_module("dotdiw_under_test", SCRIPT)
        for name in self.operations:
            fn: Any = getattr(module, name, None)
            self.assertTrue(callable(fn), "%s has no function" % name)
            self.assertEqual(list(inspect.signature(fn).parameters), ["request"], name)

    def test_bindings_resolve_to_those_functions(self):
        bindings = load_module("promise_bindings_under_test", BINDINGS)
        by_op: dict[str, list[Any]] = {}
        for b in self.idl["implementationBindings"]:
            by_op.setdefault(b["operationId"], []).append(b)
        self.assertEqual(set(by_op), {o["operationId"] for o in self.idl["operations"]})
        inner = inner_ids(self.idl)
        for op in self.idl["operations"]:
            b = by_op[op["operationId"]][0]
            if b["implementationMode"] == "not-yet-implemented":
                # A name and a plan, no body: nothing in dotdiw answers it yet.
                self.assertNotIn(op["name"], self.operations)
                self.assertIn("Phase", b["notes"])
                continue
            if op["operationId"] in inner:
                # One binding per shipped adapter, each the callable in that
                # adapter's table, reached only through the tracker door.
                module = load_module("dotdiw_for_bindings", SCRIPT)
                self.assertEqual(
                    {b["bindingId"] for b in by_op[op["operationId"]]},
                    {
                        "impl.%s-%s" % (name, op["operationId"].split(".", 1)[1])
                        for name in ADAPTERS
                    },
                )
                for b in by_op[op["operationId"]]:
                    unit_module, attr = b["implementationUnit"].split("::")
                    self.assertEqual(unit_module, "promise_bindings")
                    adapter = b["bindingId"].split(".", 1)[1].split("-", 1)[0]
                    self.assertEqual(attr, adapter.capitalize() + op["name"])
                    fn: Any = getattr(bindings, attr, None)
                    self.assertTrue(callable(fn), b["implementationUnit"])
                    self.assertEqual(list(inspect.signature(fn).parameters), ["request"])
                    self.assertEqual(fn.adapter, adapter)
                    answers = module.TRACKERS[adapter]["operations"][op["operationId"]]
                    self.assertIn(answers.__name__, ADAPTERS[adapter])
                    self.assertIn(
                        answers.__name__,
                        b["notes"].replace(
                            "dotdiw::TRACKERS[%s][operations][%s]" % (adapter, op["operationId"]),
                            answers.__name__,
                        ),
                    )
                    self.assertEqual(
                        b["implementationMode"],
                        "external-product-call-only" if adapter == "beads" else "inline-body",
                    )
                # And the interface's own name goes through the tracker door.
                fn = getattr(bindings, op["name"])
                self.assertEqual(list(inspect.signature(fn).parameters), ["request"])
                self.assertIsNone(fn.body)
                continue
            module, attr = b["implementationUnit"].split("::")
            self.assertEqual(module, "promise_bindings")
            self.assertEqual(b["implementationMode"], "inline-body")
            self.assertIs(b["privateHelpersUsed"], False)
            fn = getattr(bindings, attr, None)
            self.assertTrue(callable(fn), b["implementationUnit"])
            self.assertEqual(list(inspect.signature(fn).parameters), ["request"])
            self.assertEqual(
                fn.body,
                function_for(op["operationId"]),
                "%s is bound to the wrong body" % op["operationId"],
            )
            self.assertEqual(
                b["calledOperationIds"], [c["operationId"] for c in op.get("calls") or []]
            )
        self.assertEqual(set(bindings.BINDINGS), {o["name"] for o in self.idl["operations"]})
        # The table is not a copy of the bodies: calling through it runs them.
        out = bindings.CommitFormula({"root": HERE, "path": "x.formula.toml"})
        self.assertEqual(out["status"], "blocked")

    def test_infrastructure_calls_no_operation(self):
        """Nor does the door, which reaches a body only through its table; nor
        does an adapter, which reaches nothing above the tracker door."""
        adapters = set().union(*ADAPTERS.values())
        for name in INFRASTRUCTURE | DOOR | TRACKER | PROVIDERS | adapters:
            called = self.source.names_called(name)
            self.assertFalse(called & set(self.operations), "%s calls %s" % (name, called))
            self.assertFalse(called & set().union(*HELPERS.values()), name)
            self.assertFalse(called & INTERFACE, name)
        for name in adapters:
            called = self.source.names_called(name)
            self.assertFalse(called & (DOOR | TRACKER), "%s calls %s" % (name, called))

    def test_the_bodies_reach_the_shipped_provider_through_its_table(self):
        """No body, helper, interface or infrastructure function calls the
        directory provider by name; PROVIDER_MODULES holds it, and the bodies
        call what load_provider answers."""
        helpers = set().union(*HELPERS.values())
        for name in set(self.operations) | helpers | INTERFACE | INFRASTRUCTURE:
            called = self.source.names_called(name) & PROVIDERS
            self.assertFalse(called, "%s calls %s" % (name, called))

    def test_only_the_adapter_names_the_binary(self):
        """The plumbing of the tracker underneath -- finding it, running it,
        handing it its directory -- is referenced inside the beads adapter
        and nowhere else; the bodies reach a tracker only through the
        tracker door."""
        plumbing = {
            "beads_find",
            "beads_quiet",
            "beads_terminal",
            "beads_run",
            "beads_pick_exchange",
            "beads_pick_activate",
            "beads_pick_work",
            "beads_pick_conversation",
            "beads_pick_companion",
            "beads_env",
            "beads_store",
            "BD_CONFIG",
            "INIT_FLAGS",
            "REINIT_FLAGS",
            "BEADS_STORE",
        }
        outside = set(self.source.defs) - ADAPTERS["beads"]
        for name in sorted(outside):
            used = {
                n.id
                for n in ast.walk(self.source.defs[name])
                if isinstance(n, ast.Name) and n.id in plumbing
            }
            self.assertEqual(used, set(), "%s reaches the tracker's plumbing: %s" % (name, used))
            literal = [
                n.value
                for n in ast.walk(self.source.defs[name])
                if isinstance(n, ast.Constant)
                and isinstance(n.value, str)
                and n.value in ("BEADS_DIR", "bd")
            ]
            self.assertEqual(literal, [], "%s names the binary: %s" % (name, literal))
        doors = {"invoke_tracker", "invoke_extra"}
        for name in self.operations:
            reached = set()
            for part in body_of(self.source, name):
                reached |= self.source.names_called(part)
            self.assertFalse(
                reached & ADAPTERS["beads"], "%s reaches the adapter around the door" % name
            )
        for name in INTERFACE | INFRASTRUCTURE | DOOR:
            self.assertFalse(self.source.names_called(name) & ADAPTERS["beads"], name)
        # And both adapters are in the registry at import, named, shipped,
        # each saying where its store is; the beads adapter with its three
        # extras, the local one with its upgrade alone and no runner at all.
        module = load_module("dotdiw_adapter_registry", SCRIPT)
        self.assertEqual(set(module.TRACKERS), set(ADAPTERS))
        for name in ADAPTERS:
            info = module.TRACKERS[name]["info"]
            self.assertEqual((info["name"], info["origin"]), (name, "shipped"))
            self.assertTrue(callable(module.TRACKERS[name]["store"]))
        self.assertEqual(
            sorted(module.TRACKERS["beads"]["extras"]),
            sorted(set(EXTRAS) - {"recover-local-publication", "settle-migrated-item"}),
        )
        self.assertEqual(
            sorted(module.TRACKERS["local"]["extras"]),
            ["publish-migrated-run", "recover-local-publication", "upgrade"],
        )
        self.assertEqual(module.DEFAULT_TRACKER, "local")
        for name in ADAPTERS["local"]:
            self.assertFalse(self.source.names_called(name) & set(RUNNERS), name)
            self.assertFalse(self.source.names_called(name) & ADAPTERS["beads"], name)
        self.assertEqual(set(doors) <= TRACKER, True)

    def test_each_helper_belongs_to_one_body(self):
        for owner, helpers in HELPERS.items():
            for helper in helpers:
                users = {
                    name
                    for name in self.source.defs
                    if helper in self.source.names_called(name) and name != helper
                }
                parts = users & helpers
                users -= helpers  # a body's parts may call each other
                # A part the body reaches only through its other parts is its
                # own all the same; no other definition may use it.
                self.assertEqual(
                    users or ({owner} if parts else set()),
                    {owner},
                    "%s is used by %s" % (helper, users),
                )

    def test_the_interface_decides_nothing(self):
        """The command line calls infrastructure, itself, and the doors."""
        for name in INTERFACE:
            called = self.source.names_called(name)
            allowed = INFRASTRUCTURE | INTERFACE | {"invoke", "invoke_tracker"}
            self.assertTrue(called <= allowed, "%s calls %s" % (name, called - allowed))


class TheCalls(unittest.TestCase):
    """What each body calls is what the IDL says it calls, both ways."""

    idl: dict[str, Any]
    source: Source
    operations: dict[str, Any]
    dependencies: Any

    @classmethod
    def setUpClass(cls):
        cls.idl = load_idl()
        cls.source = Source()
        cls.operations = bodies_of(cls.idl)
        cls.dependencies = {d["dependencyId"]: d for d in cls.idl["externalProductDependencies"]}

    def body_calls(self, name):
        """What a body reaches: names it calls, and operations it invokes."""
        called = set()
        for part in body_of(self.source, name):
            called |= self.source.names_called(part)
            called |= {NAME[op] for op in self.source.operations_invoked(part)}
        return called

    def tracker_calls(self, name):
        """The operations of the tracker interface a body invokes through the
        tracker door, by literal id, and the extras it reaches by name."""
        ops, extras, composed = set(), set(), False
        parts = body_of(self.source, name)
        for part in parts:
            ops |= self.source.operations_invoked(part, "invoke_tracker")
            extras |= self.source.operations_invoked(part, "invoke_extra")
            composed = composed or self.source.composes_a_door_call(part, "invoke_tracker")
        if composed:
            # The conformance scenario names each operation it runs as a
            # string and hands the door the name: those are what it reaches.
            for part in parts:
                ops |= self.source.operation_ids_written(part)
        return ops, extras

    def test_declared_calls_match_the_body(self):
        for name, op in self.operations.items():
            in_body = self.body_calls(name) & set(self.operations)
            declared = {function_for(c["operationId"]) for c in op.get("calls") or []}
            declared &= set(self.operations)
            self.assertEqual(
                in_body,
                declared,
                "%s: body calls %s, IDL declares %s" % (name, sorted(in_body), sorted(declared)),
            )

    def test_the_tracker_is_reached_through_its_door_as_declared(self):
        """A body that declares an operation of the tracker interface invokes
        exactly that, through the tracker door by literal id, and nothing
        else of the interface; an extra is reached by the one body it
        serves. The orchestration of the inner journey declares them all and
        reaches them by the id its request carries."""
        inner = inner_ids(self.idl)
        extras_seen: dict[str, Any] = {}
        for name, op in self.operations.items():
            ops, extras = self.tracker_calls(name)
            declared = {c["operationId"] for c in op.get("calls") or []} & inner
            if name == "AnswerThroughTheTracker":
                self.assertEqual(declared, inner)
                self.assertIn("invoke_tracker", self.source.names_called(name))
                continue
            self.assertEqual(
                ops,
                declared,
                "%s: body reaches %s through the tracker door, "
                "IDL declares %s" % (name, sorted(ops), sorted(declared)),
            )
            for extra in extras:
                extras_seen.setdefault(extra, set()).add(op["operationId"])
        expected_extras = {extra: {op} for extra, op in EXTRAS.items()}
        expected_extras["publish-migrated-run"].add("operation.check-tracker")
        self.assertEqual(extras_seen, expected_extras)

    def test_nothing_is_shared_outside_the_algebra(self):
        """A non-infrastructure name reached from two bodies is an operation."""
        users: dict[str, Any] = {}
        for name in self.operations:
            for called in self.body_calls(name) - INFRASTRUCTURE - DOOR - TRACKER:
                users.setdefault(called, set()).add(name)
        for called, bodies in users.items():
            if len(bodies) > 1:
                self.assertIn(
                    called,
                    self.operations,
                    "%s is shared by %s and is not an operation" % (called, sorted(bodies)),
                )

    def declared_words(self, name, op):
        """product id -> the declared commands, as word lists, checked against
        the dependencies the IDL names."""
        declared = [(c["dependencyId"], c["operationRef"]) for c in op.get("externalCalls") or []]
        words: dict[str, Any] = {}
        for dep, ref in declared:
            self.assertIn(dep, self.dependencies, "%s: unknown %s" % (name, dep))
            product, command = ref.split("::")
            self.assertEqual(product, self.dependencies[dep]["productId"], ref)
            words.setdefault(product, []).append(command.split())
        return words

    def crossings(self):
        """(name, operation, the literal commands run on its behalf): every
        body with what it and the infrastructure run, and every operation of
        the tracker interface with what the beads adapter runs to answer it,
        the extras counted on the body each serves."""
        module = load_module("dotdiw_for_crossings", SCRIPT)
        by_id = {o["operationId"]: o for o in self.idl["operations"]}
        parts = every_adapter_parts(module, self.source)
        for name, op in self.operations.items():
            literals = commands_of(self.source, name)
            literals += commands_within(self.source, parts.get(op["operationId"], set()))
            yield name, op, literals
        for op_id, fns in parts.items():
            if op_id in self.operations_by_id:
                continue
            yield "the adapters for %s" % op_id, by_id[op_id], commands_within(self.source, fns)

    @property
    def operations_by_id(self):
        return {o["operationId"]: o for o in self.operations.values()}

    def test_external_calls_are_declared_where_they_happen(self):
        """Every literal git or tracker command is declared on the operation it
        runs for: a body's own and its infrastructure's on the body, the
        beads adapter's on the operation of the interface it answers, and an
        extra's on the body it serves."""
        for name, op, literals in self.crossings():
            words = self.declared_words(name, op)
            for runner, literal in literals:
                product = RUNNERS[runner]
                self.assertTrue(
                    any(same_command(d, literal) for d in words.get(product, [])),
                    "%s runs %s %s and does not declare it" % (name, product, " ".join(literal)),
                )
        # No body runs the tracker itself: its crossings are git's, and the
        # tracker's are the adapter's, declared on the interface's operations.
        for name in self.operations:
            products = {RUNNERS[r] for r, _ in commands_of(self.source, name)}
            self.assertNotIn("product.beads", products, "%s runs the tracker itself" % name)

    def test_every_declared_external_call_has_evidence_in_the_body(self):
        for name, op, literals in self.crossings():
            for c in op.get("externalCalls") or []:
                product, command = c["operationRef"].split("::")
                declared = command.split()
                evidenced = any(
                    RUNNERS[r] == product and same_command(declared, lit) for r, lit in literals
                )
                self.assertTrue(
                    evidenced,
                    "%s declares %s and nothing runs it on its behalf" % (name, c["operationRef"]),
                )

    def test_only_the_adapter_runs_the_tracker_with_the_terminal(self):
        """The name-hiding happens inside the beads adapter, and the pass-
        through's runner is called from the adapter alone."""
        for name in self.source.defs:
            called = self.source.names_called(name)
            if called & {
                "beads_terminal",
                "beads_run",
                "beads_quiet",
                "beads_find",
                "beads_pick_exchange",
                "beads_pick_activate",
                "beads_pick_work",
                "beads_pick_probe",
                "beads_pick_invoke",
            }:
                self.assertIn(name, ADAPTERS["beads"], "%s runs the tracker" % name)

    def test_the_commit_is_refused(self):
        module = load_module("dotdiw_under_test_2", SCRIPT)
        out = module.CommitFormula({"root": HERE, "path": "x.formula.toml"})
        self.assertEqual(out["status"], "blocked")
        self.assertIn("git add x.formula.toml", out["command"])
        spaced = module.CommitFormula({"root": HERE, "path": "a b/x.formula.toml"})
        self.assertEqual(shlex.split(spaced["command"])[:3], ["git", "add", "a b/x.formula.toml"])
        unnamed = module.CommitFormula({"root": HERE})
        self.assertIn("git add <the formula file> &&", unnamed["command"])
        self.assertEqual(self.source.commands("CommitFormula"), [])


class TheDoor(unittest.TestCase):
    """The one way in: generated from the IDL, the only route to a body, the
    only thing main() reaches an operation through; it raises naming the
    operation and the key, and nothing behind it writes to the terminal."""

    idl: dict[str, Any]
    source: Source
    operations: dict[str, Any]

    @classmethod
    def setUpClass(cls):
        cls.idl = load_idl()
        cls.source = Source()
        cls.operations = bodies_of(cls.idl)

    def test_jira_read_and_close_rules_belong_to_their_operations(self):
        with open(os.path.join(HERE, "operation-idl.json"), encoding="utf-8") as f:
            postconditions = {
                op["operationId"]: " ".join(op["postconditions"])
                for op in json.load(f)["operations"]
            }
        for operation, requirement in (
            ("show-item", "with its visible children"),
            ("list-items", "A Jira parent listing"),
            ("close-item", "readable enclosing call before a native close"),
            ("ready-items", "before offering its branch as ready"),
        ):
            with self.subTest(operation=operation):
                owners = [op for op, rules in postconditions.items() if requirement in rules]
                self.assertEqual(owners, ["operation." + operation])
        self.assertNotIn(
            "children that cannot be read, an answer", postconditions["operation.show-item"]
        )

    def test_the_interface_number_moves_by_decision(self):
        """A change to what a module has to answer stops poa/generate-project.py until
        someone has decided whether to raise the number. A change to the words
        does not, and neither does a change outside the interface."""
        complete = load_module("complete_idl_under_test", ARTIFACTS)
        manifest = complete.load(complete.IMPLEMENTATION)
        self.assertEqual(
            complete.interface_digest(self.idl),
            manifest["trackerInterface"]["digest"],
            "the interface's types changed; run uv run python poa/generate-project.py and decide",
        )
        self.assertIsNone(complete.interface_changed(self.idl, manifest))

        def changed(type_id, change):
            idl = copy.deepcopy(self.idl)
            change(next(t for t in idl["types"] if t["typeId"] == type_id))
            return idl

        words = changed(
            "type.create-item-request", lambda t: t["fields"][0].update(summary="Other words.")
        )
        self.assertIsNone(complete.interface_changed(words, manifest))
        elsewhere = changed(
            "type.write-formula-request",
            lambda t: t["fields"].append(
                {
                    "name": "more",
                    "valueType": {"kind": "scalar", "scalar": "string"},
                    "required": False,
                }
            ),
        )
        self.assertIsNone(complete.interface_changed(elsewhere, manifest))
        for type_id in ("type.create-item-request", "type.tracker-item"):
            with self.subTest(type=type_id):
                added = changed(
                    type_id,
                    lambda t: t["fields"].append(
                        {
                            "name": "more",
                            "valueType": {"kind": "scalar", "scalar": "string"},
                            "required": False,
                        }
                    ),
                )
                said = complete.interface_changed(added, manifest)
                self.assertIn(complete.interface_digest(added), said)
                self.assertIn("interface %d" % manifest["trackerInterface"]["number"], said)

    def test_the_table_is_a_fresh_generation_from_the_idl(self):
        """The region between the markers is what the artifact generator writes today."""
        complete = load_module("complete_idl_under_test", ARTIFACTS)
        with open(SCRIPT, encoding="utf-8") as fh:
            text = fh.read()
        self.assertEqual(text.count(complete.DOOR_OPEN), 1)
        self.assertEqual(text.count(complete.DOOR_CLOSE), 1)
        start = text.index(complete.DOOR_OPEN)
        end = text.index(complete.DOOR_CLOSE) + len(complete.DOOR_CLOSE)
        self.assertEqual(
            text[start:end],
            complete.door_source(self.idl),
            "the door's table is not what operation-idl.json generates; "
            "run uv run python poa/generate-project.py",
        )
        self.assertEqual(text.count(complete.SKELETON_OPEN), 1)
        self.assertEqual(text.count(complete.SKELETON_CLOSE), 1)
        start = text.index(complete.SKELETON_OPEN)
        end = text.index(complete.SKELETON_CLOSE) + len(complete.SKELETON_CLOSE)
        self.assertEqual(
            text[start:end],
            complete.skeleton_source(self.idl),
            "the file a tracker starts from is not what operation-idl.json generates; "
            "run uv run python poa/generate-project.py",
        )
        self.assertEqual(text.count(complete.TRACKER_OPEN), 1)
        self.assertEqual(text.count(complete.TRACKER_CLOSE), 1)
        start = text.index(complete.TRACKER_OPEN)
        end = text.index(complete.TRACKER_CLOSE) + len(complete.TRACKER_CLOSE)
        self.assertEqual(
            text[start:end],
            complete.tracker_door_source(self.idl),
            "the tracker door's table is not what operation-idl.json generates; "
            "run uv run python poa/generate-project.py",
        )
        self.assertEqual(text.count(complete.TYPES_OPEN), 1)
        self.assertEqual(text.count(complete.TYPES_CLOSE), 1)
        start = text.index(complete.TYPES_OPEN)
        end = text.index(complete.TYPES_CLOSE) + len(complete.TYPES_CLOSE)
        self.assertEqual(
            text[start:end],
            complete.types_source(self.idl),
            "the types are not what operation-idl.json generates; run uv run python poa/generate-project.py",
        )
        # And the tables the program runs are the ones in the file.
        module = load_module("dotdiw_door_table", SCRIPT)
        self.assertEqual({spec["body"] for spec in module.DOOR.values()}, set(self.operations))
        self.assertEqual(set(module.TRACKER_DOOR), inner_ids(self.idl))
        # And every record type of the IDL is a class the program defines, with
        # the IDL's fields and no other.
        for t in self.idl["types"]:
            if t["kind"] != "record":
                continue
            cls = getattr(module, record_class(t["typeId"]))
            self.assertEqual(set(cls.__annotations__), {f["name"] for f in t["fields"]})
            self.assertEqual(
                cls.__required_keys__, {f["name"] for f in t["fields"] if f["required"]}
            )

    def test_legacy_operation_annotations_are_refused(self):
        generator = load_module("project_artifacts_legacy_test", ARTIFACTS)
        cli = generator.load(generator.CLI_BINDINGS)
        manifest = generator.load(generator.IMPLEMENTATION)
        contract = generator.load(generator.CONTRACT_BINDINGS)
        models: tuple[dict[str, Any], ...] = (
            {"operationTypes": []},
            {"steps": [{"operation": {}}]},
        )
        for model in models:
            with self.subTest(model=model):
                with self.assertRaisesRegex(ValueError, "legacy operation annotations"):
                    generator.bind_artifacts(
                        copy.deepcopy(self.idl), model, cli, manifest, contract
                    )

    def test_application_attachments_cannot_change_native_sections(self):
        generator = load_module("project_artifacts_guard_test", ARTIFACTS)
        self.assertEqual(generator.ATTACHMENTS, APPLICATION_ATTACHMENTS)
        cli = generator.load(generator.CLI_BINDINGS)
        manifest = generator.load(generator.IMPLEMENTATION)
        contract = generator.load(generator.CONTRACT_BINDINGS)
        model: dict[str, Any] = {"updates": [], "operationProjections": []}
        before = copy.deepcopy(self.idl)
        attached = generator.bind_artifacts(copy.deepcopy(self.idl), model, cli, manifest, contract)
        for key in before:
            if key not in APPLICATION_ATTACHMENTS:
                self.assertEqual(attached[key], before[key], key)

        merge = generator.merge_list

        def corrupt(idl, key, values):
            merge(idl, key, values)
            idl["operations"][0]["kind"] = "not-a-native-operation-kind"

        with mock.patch.object(generator, "merge_list", side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, "changed native"):
                generator.bind_artifacts(copy.deepcopy(self.idl), model, cli, manifest, contract)

    def test_a_body_is_reached_only_through_the_door(self):
        """No definition names a body. The door reaches one by the name in its
        table, a string; promise_bindings.py asks the door for the operation
        whose body the table names so (test_a_bound_name_asks_the_door)."""
        bodies = set(self.operations)
        named = [
            (node.lineno, node.id)
            for node in ast.walk(self.source.tree)
            if isinstance(node, ast.Name) and node.id in bodies
        ]
        self.assertEqual(named, [], "a body is named outside the door's table: %s" % named)
        table = [
            node
            for node in self.source.tree.body
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "DOOR"
        ]
        self.assertEqual(len(table), 1, "one table")
        in_table = sorted(
            str(n.value)
            for n in ast.walk(table[0])
            if isinstance(n, ast.Constant) and n.value in bodies
        )
        self.assertEqual(in_table, sorted(bodies), "each body once, in the table")
        elsewhere = [
            (n.lineno, n.value)
            for node in self.source.tree.body
            if node is not table[0]
            for n in ast.walk(node)
            if isinstance(n, ast.Constant) and n.value in bodies
        ]
        self.assertEqual(elsewhere, [], "a body's name is written outside the table")

    def test_a_bound_name_asks_the_door(self):
        """promise_bindings.py reaches a body the way main() does: through the
        door, by the operation's id, with the request as it was given; it
        calls no body itself."""
        bindings = load_module("promise_bindings_for_the_door", BINDINGS)
        module = bindings.load_dotdiw()
        asked = []

        def door(operation, request):
            asked.append((operation, request))
            return {"status": "completed", "summary": operation}

        def body(request):
            raise AssertionError("a body was called from outside the door")

        bodies: dict[str, Any] = {spec["body"]: body for spec in module.DOOR.values()}
        with mock.patch.object(module, "invoke", door), mock.patch.multiple(module, **bodies):
            for operation, spec in module.DOOR.items():
                request = {"root": HERE}
                out = getattr(bindings, spec["body"])(request)
                self.assertEqual([o for o, _ in asked[-1:]], [operation], spec["body"])
                self.assertIs(asked[-1][1], request)
                self.assertEqual(out, {"status": "completed", "summary": operation})
        self.assertEqual(len(asked), len(module.DOOR))

    def test_a_bound_name_is_a_request_of_its_own(self):
        """Each bound name begins a request as a command does, so the ones
        that read the project's index answer; none is left asking for an
        index no request built."""
        bindings = load_module("promise_bindings_for_a_request", BINDINGS)
        root = tempfile.mkdtemp(prefix="dotdiw-bound-")
        self.addCleanup(shutil.rmtree, root, True)
        home = tempfile.mkdtemp(prefix="dotdiw-home-")
        self.addCleanup(shutil.rmtree, home, True)
        saved = os.environ.get("HOME")
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", saved or "")
        for args in (
            ["init", "-q", "."],
            ["config", "user.email", "t@example.invalid"],
            ["config", "user.name", "Test"],
        ):
            subprocess.run(["git"] + args, cwd=root, capture_output=True, check=True)
        with open(
            os.path.join(root, "release-through-tap.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(FORMULA)
        subprocess.run(["git", "add", "-A"], cwd=root, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-qm", "a formula"], cwd=root, capture_output=True)
        ref = "mol-release-through-tap"
        built = bindings.IndexTheProject({"root": root})
        self.assertEqual((built["status"], built["summary"]), ("completed", "1 formula."))
        listed = bindings.ListFormulas({"root": root})
        self.assertEqual(listed["status"], "completed", listed)
        self.assertEqual([f["formulaRef"] for f in listed["formulas"]], [ref])
        matched = bindings.MatchFormulas({"root": root, "title": "Release v0.2.1 through the tap"})
        self.assertEqual(matched["status"], "completed", matched)
        self.assertEqual([f["formulaRef"] for f in matched["surfaced"]], [ref])
        checked = bindings.DescribeAndCheck({"root": root})
        self.assertEqual(checked["status"], "completed", checked)
        found = bindings.ResolveFormula({"root": root, "ident": ref})
        self.assertEqual((found["status"], found["formulaRef"]), ("completed", ref))

    def test_main_calls_only_infrastructure_and_the_door(self):
        """Routing is hand-written, reaches an operation only by its id through
        a door, and every id it reaches is one the IDL binds to the command
        line -- the tracker's description under --version included. Its own
        argument parsing is one interface call it makes; starting the other
        interface, serve, is the other."""
        called = self.source.names_called("main")
        self.assertIn("invoke", called)
        beyond = (
            called
            - INFRASTRUCTURE
            - {
                "invoke",
                "invoke_tracker",
                "own_flags",
                "extract_tracker",
                "serve",
            }
        )
        self.assertEqual(beyond, set(), "main() calls %s" % sorted(beyond))
        doors = [
            node
            for node in ast.walk(self.source.defs["main"])
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("invoke", "invoke_tracker")
        ]
        self.assertTrue(doors, "main() invokes nothing")
        for node in doors:
            self.assertTrue(
                node.args and isinstance(node.args[0], ast.Constant),
                "line %d: main() invokes an operation it does not name" % node.lineno,
            )
        cli = {
            b["operationId"] for b in self.idl["interfaceBindings"] if b["interfaceKind"] == "cli"
        }
        reached = self.source.operations_invoked("main") | self.source.operations_invoked(
            "main", "invoke_tracker"
        )
        unbound = reached - cli
        self.assertEqual(unbound, set(), "main() invokes %s, bound to no command" % sorted(unbound))
        self.assertIn("operation.describe-tracker", reached)
        # What the interface shows is keyed by operation id, and each is one.
        module = load_module("dotdiw_interface", SCRIPT)
        self.assertEqual(set(module.SHOW) - set(NAME), set())

    def test_no_body_writes_to_the_terminal(self):
        """A body returns; what is shown is the presenter's. The one stream no
        response carries, the tracker's own, is the beads adapter's terminal
        runner's, and nothing else in the adapter touches the terminal
        either; nor does the door, which shows a response only through the
        presenter."""
        helpers = set().union(*HELPERS.values())
        adapters = set().union(*ADAPTERS.values()) - {"beads_terminal"}
        streams = {("sys", "stdout"), ("sys", "stderr"), ("sys", "stdin"), ("os", "write")}
        found = []
        for name in sorted(set(self.operations) | helpers | DOOR | TRACKER | adapters):
            for node in ast.walk(self.source.defs[name]):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in ("print", "input")
                ):
                    found.append("%s line %d: %s" % (name, node.lineno, node.func.id))
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and (node.value.id, node.attr) in streams
                ):
                    found.append(
                        "%s line %d: %s.%s" % (name, node.lineno, node.value.id, node.attr)
                    )
        self.assertEqual(found, [], "\n".join(["a body writes to the terminal:"] + found))

    def test_the_door_raises_naming_the_operation_and_the_key(self):
        """A key outside either type is the project's mistake, not a worker's
        situation, so it raises rather than becoming a summary."""
        module = load_module("dotdiw_door", SCRIPT)
        self.assertTrue(issubclass(module.DoorError, TypeError))
        with self.assertRaises(module.DoorError) as held:
            module.invoke("operation.not-one", {})
        self.assertIn("operation.not-one", str(held.exception))
        op = "operation.name-the-work"
        with self.assertRaises(module.DoorError) as held:
            module.invoke(op, {"title": "x", "bogus": 1})
        self.assertIn(op, str(held.exception))
        self.assertIn('"bogus"', str(held.exception))
        with self.assertRaises(module.DoorError) as held:
            module.invoke(op, {"root": HERE})
        self.assertIn(op, str(held.exception))
        self.assertIn('"title"', str(held.exception))
        # The response is held the same way on the way out: a body that steps
        # outside its type is caught before anything is shown or logged.
        op = "operation.teach-the-conventions"
        original = module.TeachTheConventions
        self.addCleanup(setattr, module, "TeachTheConventions", original)
        for response, key in (
            ({"status": "completed", "summary": "s", "text": "t", "extra": 1}, '"extra"'),
            ({"status": "completed"}, '"summary"'),
            ({"status": "done", "summary": "s"}, '"done"'),
        ):
            module.TeachTheConventions = lambda request, out=response: out
            with self.assertRaises(module.DoorError) as held:
                module.invoke(op, {})
            self.assertIn(op, str(held.exception))
            self.assertIn(key, str(held.exception))
        # And a response inside its type comes back as it was.
        module.TeachTheConventions = original
        self.assertEqual(module.invoke(op, {})["status"], "completed")


def fake_adapter(module, name="fake", answers=None):
    """An adapter in the registry's shape whose every operation completes."""

    item = {"id": "x", "title": "X", "status": "open"}
    records: dict[str, dict[str, Any]] = {
        "operation.describe-tracker": {"info": {"name": name, "version": "0", "origin": "shipped"}},
        "operation.create-item": {"item": item},
        "operation.add-need": {"edge": {"id": "x", "needs": "y"}},
        "operation.pour-steps": {"rootId": "x", "stepIds": []},
        "operation.show-item": {"item": item},
        "operation.list-items": {"items": []},
        "operation.update-item": {"item": item},
        "operation.ready-items": {"items": []},
        "operation.record-values": {"item": item},
    }

    def callable_for(operation):
        def operation_(request):
            out = {"status": "completed", "summary": operation, "exitCode": 0}
            out.update(records.get(operation, {}))
            out.update((answers or {}).get(operation, {}))
            return out

        return operation_

    return {
        "info": {"name": name, "version": "0", "interface": 4, "origin": "shipped"},
        "operations": {op: callable_for(op) for op in module.TRACKER_DOOR},
    }


POUR_BEFORE = (
    'formula = "mol-before"\ndescription = "As it read. Use when testing."\n'
    'verify-using = ["run:make one"]\n[[steps]]\nid = "one"\ntitle = "One"\n'
)
POUR_AFTER = (
    'formula = "mol-after"\ndescription = "Written over. Use when testing."\n'
    'verify-using = ["run:make two"]\n[[steps]]\nid = "two"\ntitle = "Two"\n'
)
POUR_TWICE = (
    'formula = "mol-twice"\ndescription = "Twice. Use when testing."\n'
    '[[steps]]\nid = "one"\ntitle = "One"\n[[steps]]\nid = "one"\ntitle = "Again"\n'
)


CLAIMED = (
    'formula = "mol-staffing"\ndescription = "Confirm a shift is staffed. Use when testing."\n'
    '[[steps]]\nid = "staffing"\ntitle = "Check the roster"\n'
    '[steps.claim]\nstatement = "Roster {{ roster-id }} covers {{capacity}} people."\n'
    '"roster-id:" = {}\n"capacity:" = {}\n"shift-date:" = {}\n'
    '[[steps]]\nid = "dispatch"\ntitle = "Dispatch it"\nneeds = ["staffing"]\n'
)
CLAIMED_JSON = json.dumps(
    {
        "formula": "mol-staffing",
        "description": "Confirm a shift is staffed. Use when testing.",
        "steps": [
            {
                "id": "staffing",
                "title": "Check the roster",
                "claim": {
                    "statement": "Roster {{ roster-id }} covers {{capacity}} people.",
                    "roster-id:": {},
                    "capacity:": {},
                    "shift-date:": {},
                },
            },
            {"id": "dispatch", "title": "Dispatch it", "needs": ["staffing"]},
        ],
    }
)
CLAIM_READ = {
    "statement": "Roster {{ roster-id }} covers {{capacity}} people.",
    "slots": ["roster-id", "capacity", "shift-date"],
}


class AStepsClaim(unittest.TestCase):
    """A step's claim: read with its formula, in TOML and in JSON, and carried
    on its step in the formula record, its slots in the formula's order and a
    slot its statement does not name kept too; one that cannot be read is left
    off the step and named by check."""

    def setUp(self):
        self.module = load_module("dotdiw_step_claims", SCRIPT)
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        saved = os.environ.get("HOME")
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", saved or "")

    def steps(self, name, text):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as fh:
            fh.write(text)
        found = self.module.invoke(
            "operation.resolve-formula", {"root": self.root, "ident": "mol-staffing"}
        )
        self.assertEqual(found["status"], "completed", found)
        return {s["id"]: s for s in found["formula"]["steps"]}

    def test_a_claim_is_read_onto_its_step_in_the_formula_record(self):
        steps = self.steps("staffing.formula.toml", CLAIMED)
        self.assertEqual(steps["staffing"]["claim"], CLAIM_READ)
        self.assertNotIn("claim", steps["dispatch"])

    def test_a_json_formula_declares_a_claim_the_same_way(self):
        steps = self.steps("staffing.formula.json", CLAIMED_JSON)
        self.assertEqual(steps["staffing"]["claim"], CLAIM_READ)

    def test_a_claim_that_cannot_be_read_is_left_off_and_named(self):
        head = CLAIMED.split("[steps.claim]")[0]
        tail = '[[steps]]\nid = "dispatch"\ntitle = "Dispatch it"\nneeds = ["staffing"]\n'
        for claim, said in (
            ('claim = "Roster 42"\n', "the claim of step staffing is not a table"),
            ('[steps.claim]\n"roster-id:" = {}\n', "the claim of step staffing has no statement"),
            ("[steps.claim]\nstatement = 3\n", "the claim of step staffing has no statement"),
            (
                '[steps.claim]\nstatement = "Roster {{ roster-id }}."\n"roster-id" = {}\n',
                'holds "roster-id", which is neither its statement nor a slot',
            ),
            (
                '[steps.claim]\nstatement = "Roster {{ roster-id }}."\n'
                '"Roster_ID:" = {}\n"roster-id:" = {}\n',
                'holds "Roster_ID:", which is neither its statement nor a slot',
            ),
            (
                '[steps.claim]\nstatement = "Roster {{ roster-id }}."\n"roster-id:" = "42"\n',
                'gives its slot "roster-id:" a value',
            ),
            (
                '[steps.claim]\nstatement = "Roster {{ roster }}."\n"roster-id:" = {}\n',
                'has the placeholder "{{ roster }}", which names none of its slots',
            ),
        ):
            with self.subTest(claim=claim):
                steps = self.steps("staffing.formula.toml", head + claim + tail)
                self.assertNotIn("claim", steps["staffing"])
                checked = self.module.invoke(
                    "operation.describe-and-check", {"root": self.root, "mode": "check"}
                )
                named = [
                    p["what"]
                    for p in checked.get("problems") or []
                    if p["where"] == "staffing.formula.toml"
                ]
                self.assertTrue(any(said in w for w in named), (said, named))

    def body(self, claim):
        return {
            "formula": {
                "description": "Confirm a shift.",
                "steps": [{"id": "staffing", "title": "Check the roster", "claim": claim}],
            }
        }

    def test_a_providers_descriptions_are_read_into_the_same_model(self):
        held = self.module.formula_body(
            {
                "formula": {
                    "description": "Ship it.\n\nVerify using:\n- run:make {{ count.n }}\n",
                    "steps": [
                        {
                            "title": "Count",
                            "description": "Step ID: count\n\nClaim:\nCounted {{ n }}.\nn:\n",
                        },
                        {"title": "File it", "description": "Step ID: file\nNeeds: count\n"},
                    ],
                }
            }
        )
        self.assertEqual(held["description"], "Ship it.")
        self.assertEqual(held["verifyUsing"], ["run:make {{ count.n }}"])
        self.assertEqual(
            held["steps"],
            [
                {
                    "id": "count",
                    "title": "Count",
                    "needs": [],
                    "claim": {"statement": "Counted {{ n }}.", "slots": ["n"]},
                },
                {"id": "file", "title": "File it", "needs": ["count"]},
            ],
        )

    def test_check_names_a_means_placeholder_that_names_no_claimed_slot(self):
        text = CLAIMED.replace(
            '[[steps]]\nid = "staffing"',
            'verify-using = ["run:check {{ staffing.roster-id }} {{ dispatch.x }} {{ gone }}"]\n'
            '[[steps]]\nid = "staffing"',
        )
        self.steps("staffing.formula.toml", text)
        checked = self.module.invoke(
            "operation.describe-and-check", {"root": self.root, "mode": "check"}
        )
        named = [p["what"] for p in checked.get("problems") or []]
        for inner in ("dispatch.x", "gone"):
            self.assertTrue(
                any('"{{ %s }}", which names no slot' % inner in w for w in named), (inner, named)
            )
        self.assertFalse(any('staffing.roster-id }}", which' in w for w in named), named)

    def test_a_providers_answer_carries_a_steps_claim(self):
        held = self.module.formula_body(self.body(CLAIM_READ))
        self.assertEqual(held["steps"][0]["claim"], CLAIM_READ)
        self.assertNotIn("claim", self.module.formula_body(self.body(None))["steps"][0])

    def test_a_providers_claim_outside_its_shape_refuses_the_formula(self):
        for claim, said in (
            ("Roster 42", "is not a statement and its slots"),
            (dict(CLAIM_READ, extra=1), "is not a statement and its slots"),
            ({"slots": ["roster-id"]}, "has no statement"),
            ({"statement": "Roster {{ roster-id }}.", "slots": "roster-id"}, "are not labels"),
            ({"statement": "Roster {{ roster-id }}.", "slots": ["Roster_ID"]}, "are not labels"),
            (
                {"statement": "Roster {{ roster-id }}.", "slots": ["roster-id", "roster-id"]},
                "names a slot twice",
            ),
            (
                {"statement": "Roster {{ roster }}.", "slots": ["roster-id"]},
                "names none of its slots",
            ),
        ):
            with self.subTest(claim=claim):
                with self.assertRaises(ValueError) as caught:
                    self.module.formula_body(self.body(claim))
                self.assertIn(said, str(caught.exception))

    def test_the_directory_provider_answers_a_steps_claim(self):
        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, True)
        with open(os.path.join(store, "staffing.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(CLAIMED)
        done = self.module.invoke(
            "operation.register-provider",
            {"root": self.root, "name": "acme", "module": "directory", "location": store},
        )
        self.assertEqual(done["status"], "completed", done)
        found = self.module.invoke(
            "operation.resolve-formula", {"root": self.root, "ident": "mol-staffing-acme"}
        )
        self.assertEqual(found["status"], "completed", found)
        steps = {s["id"]: s for s in found["formula"]["steps"]}
        self.assertEqual(steps["staffing"]["claim"], CLAIM_READ)


class AStepsCall(unittest.TestCase):
    """A step's call of a formula: read with its formula from a file, held to
    text, and carried on its step in the formula record; a provider's answer
    carries it the same way, on the step or on a Formula: line of its
    description, and formula show prints it."""

    def setUp(self):
        self.module = load_module("dotdiw_step_calls", SCRIPT)
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        saved = os.environ.get("HOME")
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", saved or "")

    CALLING = (
        'formula = "mol-campaign"\ndescription = "Publish a campaign. Use when testing."\n'
        '[[steps]]\nid = "rights"\ntitle = "Clear the image"\nformula = "clear-image"\n'
        '[[steps]]\nid = "publish"\ntitle = "Publish it"\nneeds = ["rights"]\n'
    )

    def test_a_steps_call_is_read_onto_its_step_in_the_formula_record(self):
        with open(os.path.join(self.root, "campaign.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(self.CALLING)
        found = self.module.invoke(
            "operation.resolve-formula", {"root": self.root, "ident": "mol-campaign"}
        )
        self.assertEqual(found["status"], "completed", found)
        steps = {s["id"]: s for s in found["formula"]["steps"]}
        self.assertEqual(steps["rights"]["formula"], "clear-image")
        self.assertNotIn("formula", steps["publish"])

    def body(self, step):
        return {"formula": {"description": "Publish a campaign.", "steps": [step]}}

    def test_a_providers_answer_carries_a_steps_call(self):
        held = self.module.formula_body(
            self.body({"id": "rights", "title": "Clear it", "formula": " clear-image "})
        )
        self.assertEqual(held["steps"][0]["formula"], "clear-image")
        told = self.module.formula_body(
            self.body(
                {"title": "Clear it", "description": "Step ID: rights\nFormula: clear-image\n"}
            )
        )
        self.assertEqual(
            (told["steps"][0]["id"], told["steps"][0]["formula"]), ("rights", "clear-image")
        )
        plain = self.module.formula_body(self.body({"id": "rights", "title": "Clear it"}))
        self.assertNotIn("formula", plain["steps"][0])

    def test_a_providers_call_that_is_not_text_refuses_the_formula(self):
        for called in (7, "", "  ", ["clear-image"]):
            with self.subTest(called=called):
                with self.assertRaises(ValueError) as caught:
                    self.module.formula_body(
                        self.body({"id": "rights", "title": "Clear it", "formula": called})
                    )
                self.assertIn(
                    "the formula rights calls is not text naming one", str(caught.exception)
                )

    def test_the_directory_provider_answers_a_steps_call_and_show_prints_it(self):
        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, True)
        with open(os.path.join(store, "campaign.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(self.CALLING)
        done = self.module.invoke(
            "operation.register-provider",
            {"root": self.root, "name": "acme", "module": "directory", "location": store},
        )
        self.assertEqual(done["status"], "completed", done)
        found = self.module.invoke(
            "operation.resolve-formula", {"root": self.root, "ident": "mol-campaign-acme"}
        )
        self.assertEqual(found["status"], "completed", found)
        steps = {s["id"]: s for s in found["formula"]["steps"]}
        self.assertEqual(steps["rights"]["formula"], "clear-image")
        shown = self.module.invoke(
            "operation.show-formula", {"root": self.root, "ident": "mol-campaign-acme"}
        )
        self.assertEqual(shown["status"], "completed", shown)
        printed = {s["id"]: s for s in json.loads(shown["text"])["steps"]}
        self.assertEqual(printed["rights"]["formula"], "clear-image")
        self.assertNotIn("formula", printed["publish"])


class AStepsRun(unittest.TestCase):
    """A run's claims through the door, against an adapter in memory: values
    recorded on an open claimed step and refused anywhere else, and the run
    read back from a step or its root, from the steps poured in it wherever
    each stands, each claim filled from its own values and the root's means
    filled by step id from simple ones."""

    def setUp(self):
        m = self.module = load_module("dotdiw_step_runs", SCRIPT)
        self.addCleanup(m.TRACKERS.clear)
        m.TRACKERS.clear()
        claim = {
            "statement": "Roster {{ roster-id }} covers {{ capacity }}.",
            "slots": ["roster-id", "capacity"],
        }
        self.items: dict[str, dict[str, Any]] = {
            "r": {
                "id": "r",
                "title": "mol-staffing",
                "status": "open",
                "kind": "root",
                "verifyUsing": [
                    "run:check {{ staffing.roster-id }} {{ staffing.capacity }} {{ gone.x }}"
                ],
            },
            "r.1": {
                "id": "r.1",
                "title": "Staffing",
                "status": "open",
                "parent": "r",
                "step": "staffing",
                "claim": claim,
                "run": "r",
            },
            "r.2": {
                "id": "r.2",
                "title": "Dispatch",
                "status": "open",
                "parent": "r",
                "step": "dispatch",
                "run": "r",
            },
        }
        self.published: list[str] | None = ["r.1", "r.2"]
        adapter = fake_adapter(m, "mem")

        def show(request):
            item = self.items.get(request["id"])
            if item is None:
                return {
                    "status": "failed",
                    "reason": "item-not-found",
                    "exitCode": 1,
                    "summary": "no",
                }
            kids = [i for i in self.items.values() if i.get("parent") == item["id"]]
            return {
                "status": "completed",
                "summary": "x",
                "item": item,
                "children": kids,
                "exitCode": 0,
            }

        def listing(request):
            kept = [i for i in self.items.values() if i.get("run") == request.get("run")]
            response = {"status": "completed", "summary": "x", "items": kept, "exitCode": 0}
            if self.published is not None and request.get("run") == "r":
                response["publishedStepIds"] = self.published
            return response

        def record(request):
            item = self.items[request["id"]]
            item["values"] = m.merged_values(list(item.get("values") or []), request["values"])
            return {"status": "completed", "summary": "recorded", "item": item, "exitCode": 0}

        adapter["operations"]["operation.show-item"] = show
        adapter["operations"]["operation.list-items"] = listing
        adapter["operations"]["operation.record-values"] = record
        m.register_tracker("mem", adapter)
        self.adapter = adapter
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def ask(self, ident, *lines):
        values = [
            {"label": a.strip(), "text": b.strip()} for a, b in (x.split(":", 1) for x in lines)
        ]
        return self.module.invoke(
            "operation.record-what-a-step-found",
            {"root": self.root, "tracker": "mem", "id": ident, "values": values},
        )

    def test_followup_a_dependency_returned_under_another_id_cannot_satisfy_a_choice(self):
        self.items["r"].update(
            choice={"options": ["send"], "needs": ["staffing"], "chooser": "human"},
            choiceNeeds=["r.1"],
        )
        self.items["r.1"].update(status="closed", needs=["deleted"])
        real = self.adapter["operations"]["operation.show-item"]

        def show(request):
            if request["id"] == "deleted":
                return {
                    "status": "completed",
                    "exitCode": 0,
                    "summary": "child instead",
                    "item": {
                        "id": "deleted.1",
                        "title": "Child",
                        "kind": "task",
                        "status": "closed",
                    },
                }
            return real(request)

        self.adapter["operations"]["operation.show-item"] = show
        self.module.register_tracker("mem", self.adapter)
        result = self.module.invoke(
            "operation.read-run", {"root": self.root, "tracker": "mem", "id": "r"}
        )
        self.assertEqual(result["status"], "completed", result)
        self.assertFalse(result["run"]["choice"]["prerequisitesMet"])

    def test_followup_an_ordinary_run_does_not_read_unneeded_external_dependencies(self):
        self.items["r.1"].update(
            needs=["unavailable"],
            values=[{"label": "roster-id", "text": "42"}, {"label": "capacity", "text": "80"}],
        )
        real = self.adapter["operations"]["operation.show-item"]
        read = []

        def show(request):
            read.append(request["id"])
            if request["id"] == "unavailable":
                return {
                    "status": "failed",
                    "reason": "adapter-failed",
                    "exitCode": 1,
                    "summary": "External service unavailable",
                }
            return real(request)

        self.adapter["operations"]["operation.show-item"] = show
        self.module.register_tracker("mem", self.adapter)
        result = self.module.invoke(
            "operation.read-run", {"root": self.root, "tracker": "mem", "id": "r"}
        )
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["run"]["steps"][0]["claim"], "Roster 42 covers 80.")
        self.assertEqual(result["run"]["verifyUsing"], ["run:check 42 80 {{ gone.x }}"])
        self.assertNotIn("unavailable", read)

    def test_a_tracker_that_records_no_values_says_so(self):
        """A tracker that cannot hold a write of values to the item named
        declines every record-values as unsupported: the claim says so, in
        the tracker's words, and nothing is recorded."""
        said = "This tracker records no claim's values."
        self.adapter["operations"]["operation.record-values"] = lambda request: {
            "status": "failed",
            "reason": "unsupported",
            "exitCode": 1,
            "summary": said,
        }
        self.module.register_tracker("mem", self.adapter)
        out = self.ask("r.1", "roster-id: 42")
        self.assertEqual((out["status"], out.get("reason")), ("failed", "unsupported"), out)
        self.assertEqual(out["summary"], said)
        self.assertNotIn("values", self.items["r.1"])

    def test_values_are_recorded_and_the_run_read_back(self):
        out = self.ask("r.1", "roster-id: 42", "capacity: 80")
        self.assertEqual(out["status"], "completed", out)
        run = out["run"]
        self.assertEqual((run["root"], run["formula"]), ("r", "mol-staffing"))
        self.assertEqual([s["step"] for s in run["steps"]], ["staffing"])
        self.assertEqual(run["steps"][0]["claim"], "Roster 42 covers 80.")
        self.assertEqual(run["steps"][0]["open"], [])
        self.assertEqual(run["verifyUsing"], ["run:check 42 80 {{ gone.x }}"])
        self.assertEqual(run["open"], ["{{ gone.x }}"])

    def test_a_value_that_is_not_simple_fills_the_claim_and_not_the_means(self):
        run = self.ask("r.1", "roster-id: 4 2")["run"]
        self.assertEqual(run["steps"][0]["claim"], "Roster 4 2 covers {{ capacity }}.")
        self.assertEqual(run["steps"][0]["open"], ["{{ capacity }}"])
        self.assertEqual(
            run["open"], ["{{ staffing.roster-id }}", "{{ staffing.capacity }}", "{{ gone.x }}"]
        )

    def test_matching_published_values_resolve_without_combining_partial_records(self):
        self.items["r.2"]["step"] = "staffing"
        first = [{"label": "roster-id", "text": "42"}]
        second = [{"label": "capacity", "text": "80"}]
        self.items["r.1"]["values"] = first
        self.items["r.2"]["values"] = second
        self.assertEqual(
            self.ask("r")["run"]["open"],
            ["{{ staffing.roster-id }}", "{{ staffing.capacity }}", "{{ gone.x }}"],
        )
        self.items["r.1"]["values"] = first + second
        self.items["r.2"]["values"] = first + second
        self.assertEqual(self.ask("r")["run"]["verifyUsing"], ["run:check 42 80 {{ gone.x }}"])
        self.items["r.2"]["values"] = second + [{"label": "roster-id", "text": "4 2"}]
        self.assertEqual(
            self.ask("r")["run"]["verifyUsing"],
            ["run:check {{ staffing.roster-id }} 80 {{ gone.x }}"],
        )

    def test_an_inventory_without_publication_leaves_values_and_calls_unverified(self):
        self.published = None
        self.items["r.2"]["calls"] = "unverified"
        run = self.ask("r.1", "roster-id: 42")["run"]
        self.assertIn("{{ staffing.roster-id }}", run["open"])
        self.assertFalse(run.get("calls"), run)

    def test_the_root_reads_the_same_run_and_no_lines_record_nothing(self):
        self.ask("r.1", "roster-id: 42")
        from_root = self.ask("r")["run"]
        self.assertEqual(from_root, self.ask("r.1")["run"])
        self.assertEqual(self.items["r.1"]["values"], [{"label": "roster-id", "text": "42"}])

    def test_a_step_id_with_a_dot_names_its_step_in_the_means(self):
        self.items["r.1"]["step"] = "overnight.staffing"
        self.items["r"]["verifyUsing"] = [
            "run:check {{ overnight.staffing.roster-id }} {{ overnight.staffing.capacity }}"
        ]
        run = self.ask("r.1", "roster-id: 42")["run"]
        self.assertEqual(run["verifyUsing"], ["run:check 42 {{ overnight.staffing.capacity }}"])
        self.assertEqual(run["open"], ["{{ overnight.staffing.capacity }}"])

    def test_a_step_moved_away_is_read_in_the_run_it_was_poured_in(self):
        self.ask("r.1", "roster-id: 42", "capacity: 80")
        self.items["r.1"]["parent"] = "elsewhere"
        for named in ("r", "r.1"):
            run = self.ask(named)["run"]
            self.assertEqual((run["root"], [s["item"] for s in run["steps"]]), ("r", ["r.1"]))
            self.assertEqual(run["verifyUsing"], ["run:check 42 80 {{ gone.x }}"])

    def test_a_step_moved_in_from_another_run_is_left_out(self):
        self.items["r.4"] = dict(
            self.items["r.1"],
            id="r.4",
            run="elsewhere",
            values=[{"label": "roster-id", "text": "7"}],
        )
        run = self.ask("r")["run"]
        self.assertEqual([s["item"] for s in run["steps"]], ["r.1"])
        self.assertIn("{{ staffing.roster-id }}", run["open"])

    def test_nothing_is_recorded_where_it_should_not_be(self):
        self.items["r.3"] = dict(self.items["r.1"], id="r.3", status="closed")
        for ident, line, reason in (
            ("r.1", "Roster: 1", "bad-label"),
            ("r.2", "x: 1", "no-claim"),
            ("r.3", "roster-id: 1", "step-closed"),
            ("nope", "x: 1", "item-not-found"),
        ):
            with self.subTest(reason=reason):
                out = self.ask(ident, line)
                self.assertEqual((out["status"], out.get("reason")), ("failed", reason), out)
                self.assertNotIn("values", self.items.get(ident, {}))


class TheTrackerDoor(unittest.TestCase):
    """The one way into the tracker interface: an adapter is held to the
    shape before it answers, the request names it or the workspace or the
    default does, an unknown one is a failed response, and a key outside
    either type raises naming the operation and the key."""

    def setUp(self):
        self.module = load_module("dotdiw_tracker_door", SCRIPT)
        self.root = tempfile.mkdtemp()  # no git here: no workspace choice
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(self.module.TRACKERS.clear)
        # The shipped adapter is in the registry at import; these tests are
        # about the door, so they start from an empty one.
        self.assertEqual(set(self.module.TRACKERS), set(ADAPTERS))
        self.module.TRACKERS.clear()

    def kept_pours(self):
        """An adapter that keeps every pour it is handed, registered as kept,
        under a home of its own so that no provider of this machine answers."""
        m = self.module
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        saved = os.environ.get("HOME")
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", saved or "")
        handed = []
        adapter = fake_adapter(m, "kept")

        def pour(request):
            handed.append(request)
            return {
                "status": "completed",
                "summary": "Poured.",
                "rootId": "r",
                "stepIds": ["s"],
                "exitCode": 0,
            }

        adapter["operations"]["operation.pour-steps"] = pour
        m.register_tracker("kept", adapter)
        return handed

    def formula_file(self, text):
        path = os.path.join(self.root, "x.formula.toml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def poured(self, ident):
        return self.module.invoke(
            "operation.pour-procedure", {"root": self.root, "ident": ident, "tracker": "kept"}
        )

    def test_a_pour_pours_the_formula_its_lookup_selected(self):
        """The file is written over right after the pour's lookup read it, in
        one operation: the pour pours mol-before, as its lookup read it."""
        m = self.module
        handed = self.kept_pours()
        path = self.formula_file(POUR_BEFORE)
        real = m.IndexTheProject

        def read_then_written_over(request):
            held = real(request)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(POUR_AFTER)
            return held

        m.IndexTheProject = read_then_written_over
        try:
            out = self.poured("mol-before")
        finally:
            m.IndexTheProject = real
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(out["formulaRef"], "mol-before")
        self.assertEqual(
            (handed[0]["formulaRef"], handed[0]["title"]), ("mol-before", "mol-before")
        )
        self.assertEqual(
            ([s["id"] for s in handed[0]["steps"]], handed[0]["verifyUsing"]),
            (["one"], ["run:make one"]),
        )

    def test_every_pour_reads_the_formula_afresh(self):
        """Pours in one process, each an operation of its own: the second pours
        the formula as its file reads by then, and one after the file is gone
        pours nothing of it."""
        handed = self.kept_pours()
        path = self.formula_file(POUR_BEFORE.replace("mol-before", "mol-x"))
        self.assertEqual(self.poured("mol-x")["formulaRef"], "mol-x")
        self.formula_file(POUR_AFTER.replace("mol-after", "mol-x"))
        self.assertEqual(self.poured("mol-x")["formulaRef"], "mol-x")
        os.unlink(path)
        gone = self.poured("mol-x")
        self.assertIsNone(gone["formulaRef"], gone)
        self.assertEqual(
            [([s["id"] for s in h["steps"]], h["verifyUsing"]) for h in handed],
            [(["one"], ["run:make one"]), (["two"], ["run:make two"]), ([], [])],
        )

    def test_a_pour_hands_the_tracker_each_steps_claim(self):
        handed = self.kept_pours()
        self.formula_file(CLAIMED)
        out = self.poured("mol-staffing")
        self.assertEqual(out["status"], "completed", out)
        steps = {s["id"]: s for s in handed[0]["steps"]}
        self.assertEqual(steps["staffing"]["claim"], CLAIM_READ)
        self.assertNotIn("claim", steps["dispatch"])

    def test_a_pour_names_each_claimed_step_it_made(self):
        self.kept_pours()
        self.formula_file(CLAIMED)
        out = self.poured("mol-staffing")
        self.assertEqual(
            out["claims"],
            [
                {
                    "item": "s",
                    "step": "staffing",
                    "status": "open",
                    "statement": CLAIM_READ["statement"],
                    "slots": CLAIM_READ["slots"],
                    "values": [],
                    "claim": CLAIM_READ["statement"],
                    "open": ["{{ roster-id }}", "{{capacity}}"],
                }
            ],
        )

    def test_a_formula_whose_steps_share_an_id_never_reaches_the_tracker(self):
        handed = self.kept_pours()
        self.formula_file(POUR_TWICE)
        out = self.poured("mol-twice")
        self.assertEqual((out["status"], out["reason"]), ("failed", "duplicate-step"), out)
        self.assertIn("Two steps of mol-twice share the id one", out["summary"])
        self.assertEqual(handed, [])

    def test_the_registry_holds_an_adapter_to_the_shape(self):
        m = self.module
        whole = fake_adapter(m)
        short = {"info": whole["info"], "operations": dict(whole["operations"])}
        gone = sorted(short["operations"])[0]
        del short["operations"][gone]
        with self.assertRaises(m.DoorError) as held:
            m.register_tracker("short", short)
        self.assertIn(gone, str(held.exception))
        extra = {"info": whole["info"], "operations": dict(whole["operations"])}
        extra["operations"]["operation.not-one"] = whole["operations"][gone]
        with self.assertRaises(m.DoorError) as held:
            m.register_tracker("extra", extra)
        self.assertIn("operation.not-one", str(held.exception))
        wrong = {"info": whole["info"], "operations": dict(whole["operations"])}
        wrong["operations"][gone] = lambda request, more: None
        with self.assertRaises(m.DoorError) as held:
            m.register_tracker("wrong", wrong)
        self.assertIn(gone, str(held.exception))
        nameless = {
            "info": {"version": "0", "interface": 4, "origin": "shipped"},
            "operations": whole["operations"],
        }
        with self.assertRaises(m.DoorError) as held:
            m.register_tracker("nameless", nameless)
        self.assertIn('"name"', str(held.exception))
        bad_extra = {
            "info": whole["info"],
            "operations": whole["operations"],
            "extras": {"forward": lambda: None},
        }
        with self.assertRaises(m.DoorError) as held:
            m.register_tracker("bad-extra", bad_extra)
        self.assertIn("forward", str(held.exception))
        self.assertEqual(set(m.TRACKERS), set())
        m.register_tracker("fake", whole)
        self.assertEqual(set(m.TRACKERS), {"fake"})

    def test_an_extra_is_reached_like_an_operation(self):
        """The chosen adapter answers its extras by name through the same
        resolution; one without the extra answers unsupported, an unknown
        adapter the same failed response as the door's."""
        m = self.module
        out = m.invoke_extra("forward", {"root": self.root})
        self.assertEqual((out["status"], out["reason"]), ("failed", "tracker-unknown"))
        plain = fake_adapter(m, "plain")
        m.register_tracker("plain", plain)
        out = m.invoke_extra("forward", {"root": self.root, "tracker": "plain"})
        self.assertEqual((out["status"], out["reason"]), ("failed", "unsupported"))
        self.assertIn("plain", out["summary"])
        rich = fake_adapter(m, "rich")
        rich["extras"] = {
            "forward": lambda request: {
                "status": "completed",
                "exitCode": 0,
                "summary": "ran",
                "output": request["arguments"],
            }
        }
        m.register_tracker("rich", rich)
        out = m.invoke_extra("forward", {"root": self.root, "tracker": "rich", "arguments": ["x"]})
        self.assertEqual((out["status"], out["output"]), ("completed", ["x"]))
        rich["extras"]["forward"] = lambda request: {"status": "done"}
        with self.assertRaises(m.DoorError) as held:
            m.invoke_extra("forward", {"root": self.root, "tracker": "rich"})
        self.assertIn("forward", str(held.exception))

    def test_create_item_takes_no_kind(self):
        """Only a pour makes a root, so a create carries no kind: the door
        refuses one, and naming the work asks for none."""
        m = self.module
        self.assertNotIn("kind", m.TRACKER_DOOR["operation.create-item"]["request"])
        table = fake_adapter(m)
        answer = table["operations"]["operation.create-item"]
        asked: list[dict[str, Any]] = []

        def create_item(request):
            asked.append(dict(request))
            return answer(request)

        table["operations"]["operation.create-item"] = create_item
        m.register_tracker("fake", table)
        with self.assertRaisesRegex(m.DoorError, '"kind" is not a field of its request'):
            m.invoke_tracker(
                "operation.create-item",
                {"root": self.root, "tracker": "fake", "title": "x", "kind": "task"},
            )
        out = m.NameTheWork(
            {"root": self.root, "tracker": "fake", "title": "Work", "arguments": []}
        )
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual([r["title"] for r in asked], ["Work"])
        self.assertNotIn("kind", asked[0])

    def test_an_unknown_adapter_is_a_failed_response(self):
        m = self.module
        out = m.invoke_tracker("operation.create-item", {"root": self.root, "title": "x"})
        self.assertEqual((out["status"], out["reason"]), ("failed", "tracker-unknown"))
        self.assertIn(m.DEFAULT_TRACKER, out["summary"])
        m.register_tracker("fake", fake_adapter(m))
        out = m.invoke_tracker(
            "operation.create-item", {"root": self.root, "title": "x", "tracker": "nowhere"}
        )
        self.assertEqual(out["reason"], "tracker-unknown")
        self.assertIn("nowhere", out["summary"])
        self.assertIn("fake", out["summary"])

    def test_the_request_names_the_adapter_that_answers(self):
        m = self.module
        m.register_tracker(
            "one",
            fake_adapter(
                m,
                "one",
                {
                    "operation.ready-items": {
                        "items": [{"id": "one-1", "title": "One", "status": "open"}]
                    }
                },
            ),
        )
        m.register_tracker(
            "two",
            fake_adapter(
                m,
                "two",
                {
                    "operation.ready-items": {
                        "items": [{"id": "two-1", "title": "Two", "status": "open"}]
                    }
                },
            ),
        )
        for name in ("one", "two"):
            out = m.invoke_tracker("operation.ready-items", {"root": self.root, "tracker": name})
            self.assertEqual(out["items"][0]["id"], name + "-1")
        # The workspace's choice answers when the request names none.
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(
            ["git", "-C", self.root, "config", "--local", m.TRACKER_KEY, "two"], check=True
        )
        out = m.invoke_tracker("operation.ready-items", {"root": self.root})
        self.assertEqual(out["items"][0]["id"], "two-1")

    def test_a_workspace_with_one_store_and_no_choice_is_answered_by_that_adapter(self):
        """A workspace adopted before there was a choice: the one adapter
        holding a store under it answers; two stores or none, the default."""
        m = self.module
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(
            ["git", "-C", self.root, "config", "--local", m.WORKSPACE_KEY, "k" * 16], check=True
        )
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", os.path.expanduser("~"))
        ws = os.path.join(home, ".dotdiw", "k" * 16)
        os.makedirs(ws)
        for name in ("one", "two"):
            table = fake_adapter(
                m,
                name,
                {
                    "operation.ready-items": {
                        "items": [{"id": name + "-1", "title": name, "status": "open"}]
                    }
                },
            )
            table["store"] = (
                lambda n: (
                    lambda root: (
                        os.path.join(m.workspace(root), n + ".store") if m.workspace(root) else None
                    )
                )
            )(name)
            m.register_tracker(name, table)
        with self.assertRaises(m.DoorError):
            m.register_tracker("bad", dict(fake_adapter(m, "bad"), store=lambda: None))
        self.assertIsNone(m.tracker_with_store(self.root))
        out = m.invoke_tracker("operation.ready-items", {"root": self.root})
        self.assertEqual(
            (out["status"], out["reason"]),
            ("failed", "tracker-unknown"),
            "no store: the default, which this registry lacks",
        )
        open(os.path.join(ws, "two.store"), "w").close()
        self.assertEqual(m.tracker_with_store(self.root), "two")
        out = m.invoke_tracker("operation.ready-items", {"root": self.root})
        self.assertEqual(out["items"][0]["id"], "two-1")
        open(os.path.join(ws, "one.store"), "w").close()
        self.assertIsNone(m.tracker_with_store(self.root), "two stores: no guess")
        subprocess.run(
            ["git", "-C", self.root, "config", "--local", m.TRACKER_KEY, "one"], check=True
        )
        m.forget_workspace(self.root)
        out = m.invoke_tracker("operation.ready-items", {"root": self.root})
        self.assertEqual(out["items"][0]["id"], "one-1", "the recorded choice wins")

    def test_the_tracker_door_raises_naming_the_operation_and_the_key(self):
        m = self.module
        with self.assertRaises(m.DoorError) as held:
            m.invoke_tracker("operation.not-one", {})
        self.assertIn("operation.not-one", str(held.exception))
        op = "operation.create-item"
        with self.assertRaises(m.DoorError) as held:
            m.invoke_tracker(op, {"root": self.root, "title": "x", "bogus": 1})
        self.assertIn('"bogus"', str(held.exception))
        with self.assertRaises(m.DoorError) as held:
            m.invoke_tracker(op, {"root": self.root})
        self.assertIn('"title"', str(held.exception))
        # The adapter's answer is held the same way on the way out.
        for answer, key in (({"extra": 1}, '"extra"'), ({"status": "done"}, '"done"')):
            m.TRACKERS.clear()
            m.register_tracker("fake", fake_adapter(m, answers={op: answer}))
            with self.assertRaises(m.DoorError) as held:
                m.invoke_tracker(op, {"root": self.root, "title": "x", "tracker": "fake"})
            self.assertIn(op, str(held.exception))
            self.assertIn(key, str(held.exception))

    VALUES_OUTSIDE_THEIR_TYPE: tuple[Any, ...] = (
        ("operation.show-item", {"id": "x"}, {"item": "a string"}, '"item" is not a record'),
        ("operation.list-items", {}, {"items": "oops"}, '"items" is not a list'),
        (
            "operation.list-items",
            {},
            {"items": [{"id": "a", "title": "A"}]},
            '"items[0].status" is required',
        ),
        (
            "operation.list-items",
            {},
            {"items": [{"id": "a", "title": "A", "status": "nonsense"}]},
            '"items[0].status" is not one of open, in_progress, blocked, closed',
        ),
        (
            "operation.list-items",
            {},
            {"items": [{"id": 1, "title": "A", "status": "open"}]},
            '"items[0].id" is not a string',
        ),
        (
            "operation.show-item",
            {"id": "x"},
            {"item": {"id": "a", "title": "A", "status": "open", "bogus": 1}},
            '"item.bogus" is not a field of its record',
        ),
        (
            "operation.show-item",
            {"id": "x"},
            {"item": {"id": "a", "title": "A", "status": "open", "priority": True}},
            '"item.priority" is not an integer',
        ),
        (
            "operation.show-item",
            {"id": "x"},
            {"item": {"id": "a", "title": "A", "status": "open", "needs": ["b", 2]}},
            '"item.needs[1]" is not a string',
        ),
        (
            "operation.add-need",
            {"id": "x", "needs": "y"},
            {"edge": {"id": "a"}},
            '"edge.needs" is required',
        ),
        (
            "operation.close-item",
            {"id": "x"},
            {"status": "failed", "reason": "not-a-reason"},
            '"reason" is not one of',
        ),
        ("operation.update-item", {"id": "x"}, {"exitCode": "0"}, '"exitCode" is not an integer'),
        ("operation.show-item", {"id": "x"}, {"item": None}, 'a completed answer carries "item"'),
        ("operation.add-need", {"id": "x", "needs": "y"}, {"edge": None}, 'carries "edge"'),
        ("operation.list-items", {}, {"items": None}, 'a completed answer carries "items"'),
        ("operation.create-item", {"title": "T"}, {"item": None}, 'carries "item"'),
    )

    REQUESTS_OUTSIDE_THEIR_TYPE: tuple[Any, ...] = (
        ("operation.list-items", {"run": 0}, '"run" is not a string'),
        ("operation.list-items", {"limit": "3"}, '"limit" is not an integer'),
        ("operation.list-items", {"scope": 1}, '"scope" is not text'),
        (
            "operation.record-values",
            {"id": "x", "values": [{"label": "n"}]},
            '"values[0].text" is required',
        ),
    )

    def test_a_request_value_outside_its_type_raises_before_an_adapter_answers(self):
        """A filter of the wrong type is never dropped and answered unfiltered:
        the door refuses the request, naming the operation and the field."""
        m = self.module
        asked: list[Any] = []
        adapter = fake_adapter(m, "fake")

        def told(answer):
            def operation_(request):
                asked.append(request)
                return answer(request)

            return operation_

        for operation in m.TRACKER_DOOR:
            adapter["operations"][operation] = told(adapter["operations"][operation])
        m.register_tracker("fake", adapter)
        for operation, request, words in self.REQUESTS_OUTSIDE_THEIR_TYPE:
            with self.subTest(request=request):
                with self.assertRaises(m.DoorError) as held:
                    m.invoke_tracker(operation, dict(request, root=self.root, tracker="fake"))
                self.assertIn(operation, str(held.exception))
                self.assertIn(words, str(held.exception))
        self.assertEqual(asked, [])

    def test_a_value_outside_its_type_raises_from_a_shipped_adapter(self):
        m = self.module
        for operation, request, answer, words in self.VALUES_OUTSIDE_THEIR_TYPE:
            with self.subTest(answer=answer):
                m.TRACKERS.clear()
                m.register_tracker("fake", fake_adapter(m, answers={operation: answer}))
                with self.assertRaises(m.DoorError) as held:
                    m.invoke_tracker(operation, dict(request, root=self.root, tracker="fake"))
                self.assertIn(words, str(held.exception))
                self.assertIn(operation, str(held.exception))

    def test_a_value_outside_its_type_is_one_line_from_a_loaded_adapter(self):
        m = self.module
        for operation, request, answer, words in self.VALUES_OUTSIDE_THEIR_TYPE:
            with self.subTest(answer=answer):
                m.TRACKERS.clear()
                table = fake_adapter(m, answers={operation: answer})
                table["info"]["origin"] = "loaded"
                m.register_tracker("fake", table)
                out = m.invoke_tracker(operation, dict(request, root=self.root, tracker="fake"))
                self.assertEqual((out["status"], out["reason"]), ("failed", "adapter-failed"))
                self.assertIn(words, out["summary"])

    def test_a_record_holding_every_field_of_its_type_passes(self):
        m = self.module
        full = {
            "id": "a",
            "title": "A",
            "kind": "task",
            "status": "in_progress",
            "priority": 0,
            "parent": None,
            "reason": None,
            "needs": ["b"],
            "createdAt": "2026-11-04",
            "updatedAt": None,
        }
        m.register_tracker("fake", fake_adapter(m, answers={"operation.show-item": {"item": full}}))
        out = m.invoke_tracker(
            "operation.show-item", {"root": self.root, "tracker": "fake", "id": "a"}
        )
        self.assertEqual(out["item"], full)

    def test_a_create_or_a_pour_without_its_record_is_the_adapters_mistake(self):
        """Nothing an adapter does is printed by it, so every completed create
        and pour carries its record, and one that does not raises at the door."""
        m = self.module
        m.register_tracker(
            "fake",
            fake_adapter(
                m,
                answers={
                    "operation.create-item": {"item": None},
                    "operation.pour-steps": {"rootId": None, "stepIds": []},
                },
            ),
        )
        with self.assertRaises(m.DoorError):
            m.invoke_tracker(
                "operation.create-item", {"root": self.root, "tracker": "fake", "title": "T"}
            )
        with self.assertRaises(m.DoorError):
            m.invoke_tracker(
                "operation.pour-steps",
                {
                    "root": self.root,
                    "tracker": "fake",
                    "formulaRef": "m",
                    "title": "m",
                    "steps": [],
                },
            )

    def test_the_orchestration_reaches_the_interface_by_id(self):
        m = self.module
        out = m.AnswerThroughTheTracker({"operation": "operation.not-one"})
        self.assertEqual((out["status"], out["reason"]), ("failed", "operation-not-of-the-tracker"))
        m.register_tracker(
            "fake",
            fake_adapter(
                m,
                answers={
                    "operation.ready-items": {
                        "items": [{"id": "fake-1", "title": "Fake", "status": "open"}]
                    }
                },
            ),
        )
        out = m.AnswerThroughTheTracker(
            {
                "operation": "operation.ready-items",
                "tracker": "fake",
                "root": self.root,
                "request": {},
            }
        )
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["response"]["items"][0]["id"], "fake-1")
        out = m.AnswerThroughTheTracker(
            {"operation": "operation.ready-items", "tracker": "nowhere", "root": self.root}
        )
        self.assertEqual(out["reason"], "tracker-unknown")

    def test_an_adapter_loads_from_the_home_by_name(self):
        m = self.module
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", os.path.expanduser("~"))
        trackers = os.path.join(home, ".dotdiw", "trackers")
        os.makedirs(trackers)
        with open(os.path.join(trackers, "mine.py"), "w", encoding="utf-8") as fh:
            fh.write("OPERATIONS = %r\n" % sorted(m.TRACKER_DOOR))
            fh.write(
                "def _answer(operation):\n"
                "    def operation_(request):\n"
                "        out = {'status': 'completed', 'summary': operation, 'exitCode': 0}\n"
                "        return dict(out, items=[])\n"
                "    return operation_\n"
                "TRACKER = {'info': {'name': 'mine', 'version': '1', 'interface': 4},\n"
                "           'operations': {op: _answer(op) for op in OPERATIONS}}\n"
            )
        self.assertFalse(m.load_tracker("../mine"))
        self.assertFalse(m.load_tracker("absent"))
        out = m.invoke_tracker("operation.ready-items", {"root": self.root, "tracker": "mine"})
        self.assertEqual(out["status"], "completed")
        info = m.TRACKERS["mine"]["info"]
        self.assertEqual(info["origin"], "loaded")
        self.assertTrue(info["source"].endswith("mine.py"))

    def test_a_module_says_which_interface_it_was_written_for(self):
        """Absent means 1, the number every module written before 1.0.0 was
        written for. Accept interface 4 through its compatibility adapter.
        Refuse unsupported interfaces at module load."""
        m = self.module
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", os.path.expanduser("~"))
        trackers = os.path.join(home, ".dotdiw", "trackers")
        os.makedirs(trackers)

        def module(name, declared):
            with open(os.path.join(trackers, name + ".py"), "w", encoding="utf-8") as fh:
                fh.write("OPERATIONS = %r\n" % sorted(m.TRACKER_DOOR))
                fh.write(
                    "def _answer(operation):\n"
                    "    def operation_(request):\n"
                    "        return {'status': 'completed', 'summary': operation, 'exitCode': 0}\n"
                    "    return operation_\n"
                    "TRACKER = {'info': {'name': %r, 'version': '1'%s},\n"
                    "           'operations': {op: _answer(op) for op in OPERATIONS}}\n"
                    % (name, ", 'interface': %r" % (declared,) if declared != "absent" else "")
                )

        module("unsaid", "absent")
        module("earlier", 1)
        module("previous", 4)
        module("older", 3)
        module("said", m.TRACKER_INTERFACE)
        module("later", m.TRACKER_INTERFACE + 1)
        module("flag", True)
        self.assertTrue(m.load_tracker("said"))
        self.assertTrue(m.load_tracker("previous"))
        for name, declared in (
            ("unsaid", 1),
            ("earlier", 1),
            ("older", 3),
            ("later", m.TRACKER_INTERFACE + 1),
        ):
            self.assertFalse(m.load_tracker(name), name)
            self.assertIn(
                "written for tracker interface %d; this dotdiw supports interface %d"
                % (declared, m.TRACKER_INTERFACE),
                m.LOAD_FAILED[name],
            )
        self.assertFalse(m.load_tracker("flag"))
        out = m.invoke_tracker("operation.ready-items", {"root": self.root, "tracker": "later"})
        self.assertEqual((out["status"], out["reason"]), ("failed", "adapter-failed"))
        self.assertTrue(out["summary"].startswith("later did not load from "), out["summary"])
        by_name = {t["name"]: t for t in m.ListTrackers({"root": self.root})["trackers"]}
        self.assertEqual(by_name["later"]["version"], "did not load")

    def test_the_guide_fills_the_table_of_the_starting_file(self):
        """Pasted into the file `tracker new` writes, the guide's table names
        what is there."""
        m = self.module
        with open(os.path.join(HERE, "trackers", "README.md"), encoding="utf-8") as fh:
            guide = fh.read()
        pairs = re.findall(r'"(operation\.[a-z-]+)": ([a-z_]+),', guide)
        self.assertEqual(len(pairs), 11)
        for operation, function in pairs:
            self.assertIn('"%s": %s,' % (operation, function), m.TRACKER_SKELETON)
            self.assertIn("def %s(request: Record)" % function, m.TRACKER_SKELETON)
        self.assertNotIn('"store": store', guide)

    def test_a_shipped_table_speaks_the_interface(self):
        m = self.module
        for table in (m.BEADS, m.LOCAL):
            self.assertEqual(table["info"]["interface"], m.TRACKER_INTERFACE)
        table = dict(m.LOCAL)
        table["info"] = dict(table["info"], interface=m.TRACKER_INTERFACE + 1)
        with self.assertRaisesRegex(m.DoorError, "written for tracker interface"):
            m.register_tracker("elsewhere", table)
        self.assertNotIn("elsewhere", m.TRACKERS)

    def test_every_copy_of_the_helper_reads_back_what_it_kept(self):
        """dotdiw's own helper, jira.py's and the starting file's keep the means
        as a description's last section and give back exactly what they were
        given: a description that looks like a section stays a description,
        and the means appended after one are the means."""
        m = self.module
        space: dict[str, Any] = {}
        exec(compile(m.TRACKER_SKELETON.replace("<NAME>", "acme"), "acme.py", "exec"), space)
        jira = load_module("jira_for_the_helper", os.path.join(HERE, "trackers", "jira.py"))
        descriptions = [
            None,
            "",
            "Ship it.",
            "Ship it.\n",
            "Verify using:",
            "Verify using:\n- x",
            "Verify using:\n- x\n\nVerify using:\n- y",
            "Ship it.\n\nVerify using:",
            "Ship it.\n\nVerify using:\n- x",
            "Ship it.\n\nVerify using:\nnot a means",
            "Ship it.\n\nVerify using:\n- x\n- ",
            "\n\nVerify using:\n- x",
        ]
        means = [[], ["run:make check"], ["run:make check", "https://example.invalid/runs/1"]]
        for name, keep, read in (
            ("dotdiw", m.keep_verify_using, m.read_verify_using),
            ("jira.py", jira.keep_verify_using, jira.read_verify_using),
            ("the starting file", space["keep_verify_using"], space["read_verify_using"]),
        ):
            for description in descriptions:
                for kept in means:
                    with self.subTest(helper=name, description=description, means=kept):
                        back, read_means = read(keep(description, kept))
                        self.assertEqual(read_means, kept)
                        self.assertEqual(back or None, description or None)

    def test_the_starting_file_is_in_the_registry_shape(self):
        m = self.module
        space: dict[str, Any] = {}
        exec(compile(m.TRACKER_SKELETON.replace("<NAME>", "acme"), "acme.py", "exec"), space)
        table = space["TRACKER"]
        self.assertEqual(table["info"]["interface"], m.TRACKER_INTERFACE)
        self.assertEqual(table["info"]["name"], "acme")
        self.assertEqual(set(table["operations"]), set(m.TRACKER_DOOR))
        table["info"].setdefault("origin", "loaded")
        m.register_tracker("acme", table)
        self.assertIn("acme", m.TRACKERS)

    def test_a_loaded_adapter_that_fails_is_refused_in_one_line(self):
        """An adapter under the home that raises inside an operation or an
        extra, or answers outside the interface, is its author's mistake and
        the worker's situation: a failed response naming it, never a
        traceback. A module that does not load is refused the same way and
        listed as such; a file that is no adapter is simply not one; and a
        shipped adapter's mistake still raises, held above."""
        m = self.module
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        os.environ["HOME"] = home
        self.addCleanup(os.environ.__setitem__, "HOME", os.path.expanduser("~"))
        trackers = os.path.join(home, ".dotdiw", "trackers")
        os.makedirs(trackers)
        with open(os.path.join(trackers, "boom.py"), "w", encoding="utf-8") as fh:
            fh.write("OPERATIONS = %r\n" % sorted(m.TRACKER_DOOR))
            fh.write(
                "def _answer(operation):\n"
                "    def operation_(request):\n"
                "        if operation == 'operation.create-item':\n"
                "            raise RuntimeError('the adapter has a bug')\n"
                "        if operation == 'operation.show-item':\n"
                "            return {'status': 'completed', 'summary': 'x', 'exitCode': 0, 'bogus': 1}\n"
                "        return {'status': 'completed', 'summary': operation, 'exitCode': 0}\n"
                "    return operation_\n"
                "def forward(request):\n"
                "    raise ValueError('no')\n"
                "TRACKER = {'info': {'name': 'boom', 'version': '1', 'interface': 4},\n"
                "           'operations': {op: _answer(op) for op in OPERATIONS},\n"
                "           'extras': {'forward': forward}}\n"
            )
        with open(os.path.join(trackers, "broken.py"), "w", encoding="utf-8") as fh:
            fh.write("def broken(:\n")
        with open(os.path.join(trackers, "helpers.py"), "w", encoding="utf-8") as fh:
            fh.write("VALUE = 1\n")
        out = m.invoke_tracker(
            "operation.create-item", {"root": self.root, "tracker": "boom", "title": "x"}
        )
        self.assertEqual(
            (out["status"], out["reason"], out["tracker"]), ("failed", "adapter-failed", "boom")
        )
        self.assertEqual(
            out["summary"], "boom failed inside create-item: RuntimeError: the adapter has a bug"
        )
        out = m.invoke_tracker(
            "operation.show-item", {"root": self.root, "tracker": "boom", "id": "x"}
        )
        self.assertEqual(out["reason"], "adapter-failed")
        self.assertIn('"bogus"', out["summary"])
        out = m.invoke_extra("forward", {"root": self.root, "tracker": "boom", "arguments": []})
        self.assertEqual((out["status"], out["reason"]), ("failed", "adapter-failed"))
        self.assertEqual(out["summary"], "boom failed inside forward: ValueError: no")
        out = m.invoke_tracker("operation.ready-items", {"root": self.root, "tracker": "broken"})
        self.assertEqual((out["status"], out["reason"]), ("failed", "adapter-failed"))
        self.assertTrue(out["summary"].startswith("broken did not load from "), out["summary"])
        self.assertIn("SyntaxError", out["summary"])
        out = m.invoke_tracker("operation.ready-items", {"root": self.root, "tracker": "helpers"})
        self.assertEqual(out["reason"], "tracker-unknown")
        by_name = {t["name"]: t for t in m.ListTrackers({"root": self.root})["trackers"]}
        self.assertEqual(by_name["broken"]["version"], "did not load")
        self.assertTrue(by_name["broken"]["source"].endswith("broken.py"))
        self.assertIn("boom", by_name)
        self.assertNotIn("helpers", by_name)


def have_bd():
    return shutil.which("bd") is not None


def uses(*binaries):
    """Mark a test class or a test with the binaries it runs beyond Python and
    git -- "bd", "poa" -- which say the suite it is in (suites.py)."""

    def mark(obj):
        obj.uses = frozenset(binaries)
        return obj

    return mark


class JourneyAnnotations(unittest.TestCase):
    def test_ten_recovery_contracts_and_error_allow_observed_ordinary_tasks(self):
        with open(os.path.join(HERE, "poa", "product-model.yaml"), encoding="utf-8") as fh:
            model = fh.read()
        self.assertFalse(
            "observed non-guard aggregate record" in model, "Recovery also accepts ordinary tasks."
        )
        module = load_module("ten_recovery_contract", SCRIPT)
        result = module.beads_restore({"item": {"id": "x", "kind": "guard"}, "status": "open"})
        self.assertIn("non-guard item", result["summary"])
        self.assertNotIn("aggregate", result["summary"])

    def test_nine_recovery_uses_the_new_root_observed_after_a_reparent(self):
        module = self.module
        before = {"task": {"id": "task", "kind": "task", "status": "open", "needs": []}}
        after = [
            {"id": "task", "kind": "task", "status": "closed", "needs": [], "parent": "new-root"},
            {"id": "new-root", "kind": "root", "status": "closed", "needs": [], "whole": True},
            {"id": "open-step", "kind": "task", "status": "open", "needs": [], "run": "new-root"},
        ]
        recovered = []

        def restore(name, request):
            self.assertEqual(name, "restore-status")
            recovered.append(request["item"])
            return {"status": "completed", "summary": "Restored", "exitCode": 0}

        with (
            mock.patch.object(
                module, "invoke_tracker", return_value={"status": "completed", "items": after}
            ),
            mock.patch.object(
                module,
                "resolve_tracker",
                return_value=("beads", {"extras": {"restore-status": object()}}),
            ),
            mock.patch.object(module, "invoke_extra", side_effect=restore),
            mock.patch.object(module, "closes_that_follow", return_value=[]),
        ):
            module.what_the_close_closed({"root": "/checkout"}, ["task"], before, ["task"], False)
        self.assertEqual([r["id"] for r in recovered], ["new-root"])
        self.assertEqual(recovered[0]["kind"], "root")

    """Source declarations and runtime metadata agree with the governed journeys.

    The standalone dotdiw filename has no .py suffix, which POA's source locator
    does not support. Inspect its actual bodies here, alongside the bindings
    POA checks natively, so a correctly tagged binding cannot hide an untagged
    body or adapter. Shared infrastructure does not enact a journey of its own.
    """

    idl: dict[str, Any]
    module: Any
    source: Source
    operations: dict[str, Any]

    @classmethod
    def setUpClass(cls):
        cls.idl = load_idl()
        cls.module = load_module("dotdiw_journey_annotations", SCRIPT)
        cls.source = Source()
        cls.operations = {o["operationId"]: o for o in cls.idl["operations"]}

    def assert_journeys(self, node, expected):
        annotations = []
        for decorator in node.decorator_list:
            name = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(name, ast.Name) and name.id == "journey":
                annotations.append(decorator)
        actual = []
        for annotation in annotations:
            self.assertIsInstance(annotation, ast.Call, node.name)
            assert isinstance(annotation, ast.Call)
            self.assertEqual(len(annotation.args), 1, node.name)
            self.assertFalse(annotation.keywords, node.name)
            self.assertIsInstance(annotation.args[0], ast.Constant, node.name)
            actual.append(ast.literal_eval(annotation.args[0]))
        self.assertEqual(len(actual), len(set(actual)), node.name)
        self.assertEqual(set(actual), set(expected), node.name)

    def test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys(self):
        expected = {
            name: set(op["tracesTo"]["journeyIds"]) for name, op in bodies_of(self.idl).items()
        }
        for adapter in self.module.TRACKERS.values():
            for ident, function in adapter["operations"].items():
                expected[function.__name__] = set(self.operations[ident]["tracesTo"]["journeyIds"])
            for extra, function in adapter["extras"].items():
                expected[function.__name__] = set(
                    self.operations[EXTRAS[extra]]["tracesTo"]["journeyIds"]
                )
        for name in ("directory_describe", "directory_list", "directory_show"):
            expected[name] = {"journey.answer-through-a-formula-provider"}
        for ident, function in self.module.SHOW.items():
            expected.setdefault(function.__name__, set()).update(
                self.operations[ident]["tracesTo"]["journeyIds"]
            )
        for owner, helpers in HELPERS.items():
            for name in helpers:
                if isinstance(self.source.defs[name], ast.FunctionDef):
                    expected[name] = set(bodies_of(self.idl)[owner]["tracesTo"]["journeyIds"])
                else:
                    cls = self.source.defs[name]
                    for method in cls.body:
                        if isinstance(method, ast.FunctionDef):
                            journeys = set(bodies_of(self.idl)[owner]["tracesTo"]["journeyIds"])
                            self.assert_journeys(method, journeys)
                            function = getattr(getattr(self.module, name), method.name)
                            self.assertEqual(set(function.__journey_ids__), journeys)
        for name, node in self.source.defs.items():
            if isinstance(node, ast.FunctionDef):
                with self.subTest(name=name):
                    self.assert_journeys(node, expected.get(name, set()))
                    function = getattr(self.module, name)
                    self.assertEqual(
                        set(getattr(function, "__journey_ids__", ())), expected.get(name, set())
                    )

    def test_every_binding_keeps_its_journeys_and_dispatches_to_its_exact_operation(self):
        bindings = load_module("promise_bindings_journey_annotations", BINDINGS)
        nodes = Source(BINDINGS).defs
        inner = inner_ids(self.idl)
        for ident, op in self.operations.items():
            names: list[tuple[str, str | None]] = [(op["name"], None)]
            if ident in inner:
                names += [(adapter.capitalize() + op["name"], adapter) for adapter in ADAPTERS]
            for name, adapter in names:
                with self.subTest(name=name):
                    self.assert_journeys(nodes[name], op["tracesTo"]["journeyIds"])
                    function = getattr(bindings, name)
                    self.assertEqual(
                        set(function.__journey_ids__), set(op["tracesTo"]["journeyIds"])
                    )
                    request = {"a request": object()}
                    door = mock.Mock()
                    with mock.patch.object(bindings, "load_dotdiw", return_value=door):
                        answer = function(request)
                    if adapter is not None:
                        door.invoke_adapter.assert_called_once_with(adapter, ident, request)
                        self.assertIs(answer, door.invoke_adapter.return_value)
                    elif ident in inner:
                        door.invoke_tracker.assert_called_once_with(ident, request)
                        self.assertIs(answer, door.invoke_tracker.return_value)
                    else:
                        door.invoke.assert_called_once_with(ident, request)
                        self.assertIs(answer, door.invoke.return_value)

    def test_binding_declarations_are_a_fresh_generation(self):
        with open(BINDINGS, encoding="utf-8") as fh:
            text = fh.read()
        start = text.index(GENERATOR.BINDINGS_OPEN)
        stop = text.index(GENERATOR.BINDINGS_CLOSE, start) + len(GENERATOR.BINDINGS_CLOSE)
        self.assertEqual(text[start:stop], GENERATOR.bindings_source(self.idl))

    def test_the_root_verification_checks_the_actual_standalone_tags(self):
        with open(os.path.join(HERE, "check-promise-artifacts.formula.toml"), "rb") as fh:
            formula = tomllib.load(fh)
        commands = [
            shlex.split(value[4:]) for value in formula["verify-using"] if value.startswith("run:")
        ]
        self.assertTrue(
            any(
                "test_promise.py" in command and "JourneyAnnotations" in command
                for command in commands
            ),
            "The root must check the standalone bodies as well as the bound declarations.",
        )

    def test_root_freshness_verification_rejects_stale_bindings_without_repairing_them(self):
        with open(os.path.join(HERE, "check-promise-artifacts.formula.toml"), "rb") as fh:
            formula = tomllib.load(fh)
        command = shlex.split(formula["verify-using"][0].removeprefix("run:"))
        if command[0] in ("python", "python3"):
            command[0] = sys.executable
        with tempfile.TemporaryDirectory(prefix="dotdiw-root-freshness-") as root:
            for name in (
                "dotdiw",
                "promise_bindings.py",
                "operation-idl.json",
                "test_promise.py",
                "implementation-bindings.json",
                "interface-bindings.cli.json",
            ):
                shutil.copyfile(os.path.join(HERE, name), os.path.join(root, name))
            for name in ("poa", "contracts"):
                shutil.copytree(
                    os.path.join(HERE, name),
                    os.path.join(root, name),
                    ignore=shutil.ignore_patterns("__pycache__"),
                )
            environment = dict(
                os.environ,
                UV_PYTHON=sys.executable,
                UV_NO_SYNC="1",
                UV_CACHE_DIR=os.path.join(root, "uv-cache"),
                UV_OFFLINE="1",
            )
            clean = subprocess.run(
                command, cwd=root, env=environment, capture_output=True, text=True, timeout=30
            )
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            path = os.path.join(root, "promise_bindings.py")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            original = '@journey("journey.start-named-work")\ndef NameTheWork('
            self.assertEqual(text.count(original), 1)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace(original, "def NameTheWork("))
            artifacts = ("operation-idl.json", "dotdiw", "promise_bindings.py")
            before = {}
            for name in artifacts:
                with open(os.path.join(root, name), "rb") as fh:
                    before[name] = fh.read()
            stale = subprocess.run(
                command, cwd=root, env=environment, capture_output=True, text=True, timeout=30
            )
            for name in artifacts:
                with open(os.path.join(root, name), "rb") as fh:
                    self.assertEqual(fh.read(), before[name], "Root verification rewrote " + name)
            self.assertNotEqual(stale.returncode, 0, stale.stdout + stale.stderr)
            self.assertIn("test_binding_declarations_are_a_fresh_generation", stale.stderr)

    def test_native_rejections_cannot_come_from_other_bindings_or_other_journeys(self):
        checker = NativeJourneyAnnotations(
            "test_missing_wrong_and_unknown_tags_fail_native_conformance"
        )
        cases = (
            ("promise_bindings::Other", "operation.name-the-work", "journey.start-named-work"),
            ("promise_bindings::NameTheWork", "operation.other", "journey.start-named-work"),
            (
                "promise_bindings::NameTheWork",
                "operation.name-the-work",
                "journey.not-the-missing-journey",
            ),
        )
        for unit, operation, missing in cases:
            issues = [
                {
                    "implementationUnit": unit,
                    "operationId": operation,
                    "code": code,
                    "message": message,
                }
                for code, message in (
                    ("missing-journey", "Implementation has no valid journey annotation."),
                    ("missing-annotation", "IDL journey is not annotated: " + missing),
                    (
                        "unexpected-annotation",
                        "Annotated journey is not traced by the operation: journey.record-what-a-step-found",
                    ),
                    (
                        "unknown-journey",
                        "Journey ID does not exist in the source: journey.not-in-the-model",
                    ),
                )
            ]
            with (
                self.subTest(unit=unit, missing=missing),
                mock.patch.object(checker, "check_journeys", return_value=(2, {"issues": issues})),
                self.assertRaises(AssertionError),
            ):
                checker.test_missing_wrong_and_unknown_tags_fail_native_conformance()
        # Correctly scoped diagnostics with the actual missing/extra IDs pass.
        rejections: list[list[tuple[str, str | None]]] = [
            [("missing-journey", None), ("missing-annotation", "journey.start-named-work")],
            [
                ("missing-annotation", "journey.start-named-work"),
                ("unexpected-annotation", "journey.adopt-a-repository"),
            ],
            [
                ("missing-annotation", "journey.start-named-work"),
                ("unexpected-annotation", "journey.record-what-a-step-found"),
            ],
            [
                ("missing-annotation", "journey.start-named-work"),
                ("unexpected-annotation", "journey.not-in-the-model"),
                ("unknown-journey", "journey.not-in-the-model"),
            ],
        ]
        reports = [
            (
                2,
                {
                    "issues": [
                        {
                            "implementationUnit": "promise_bindings::NameTheWork",
                            "operationId": "operation.name-the-work",
                            "code": code,
                            "message": "Diagnostic" + (": " + journey_id if journey_id else ""),
                        }
                        for code, journey_id in rejection
                    ]
                },
            )
            for rejection in rejections
        ]
        with mock.patch.object(checker, "check_journeys", side_effect=reports):
            checker.test_missing_wrong_and_unknown_tags_fail_native_conformance()

    def test_jira_tags_and_native_bindings_cover_its_actual_exported_operations(self):
        path = os.path.join(HERE, "trackers", "jira.py")
        jira = load_module("jira_journey_annotations", path)
        nodes = Source(path).defs
        with open(os.path.join(HERE, "poa", "journey-bindings.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)["implementationBindings"]
        manifest = [b for b in manifest if b["implementationUnit"].startswith("trackers/jira.py::")]
        self.assertEqual(len(manifest), len(jira.TRACKER["operations"]))
        self.assertEqual(
            {b["operationId"]: b["implementationUnit"] for b in manifest},
            {
                ident: "trackers/jira.py::" + fn.__name__
                for ident, fn in jira.TRACKER["operations"].items()
            },
        )
        for ident, fn in jira.TRACKER["operations"].items():
            self.assert_journeys(
                nodes[fn.__name__], self.operations[ident]["tracesTo"]["journeyIds"]
            )
            self.assertEqual(
                set(fn.__journey_ids__), set(self.operations[ident]["tracesTo"]["journeyIds"])
            )

    def test_status_recovery_is_owned_by_forwarding_and_rejects_guard_snapshots(self):
        self.assertEqual(EXTRAS["restore-status"], "operation.forward-to-the-tracker")
        restore = self.module.TRACKERS["beads"]["extras"]["restore-status"]
        with mock.patch.object(self.module, "beads_batch") as batch:
            for item, status in (
                ({"id": "g", "kind": "guard", "status": "blocked"}, "open"),
                ({"id": "t", "kind": "task", "status": "open"}, "closed"),
            ):
                refused = restore({"item": item, "status": status})
                self.assertEqual(refused["status"], "failed", refused)
            batch.assert_not_called()

    def test_tracker_starters_keep_journeys_and_still_refuse_unimplemented_operations(self):
        namespace: dict[str, Any] = {}
        source = self.module.TRACKER_SKELETON.replace("<NAME>", "example")
        exec(compile(source, "example.py", "exec"), namespace)
        nodes = {
            node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)
        }
        for ident, fn in namespace["TRACKER"]["operations"].items():
            self.assert_journeys(
                nodes[fn.__name__], self.operations[ident]["tracesTo"]["journeyIds"]
            )
            self.assertEqual(
                set(fn.__journey_ids__), set(self.operations[ident]["tracesTo"]["journeyIds"])
            )
            with self.assertRaises(NotImplementedError):
                fn({})

    def test_markers_preserve_callable_identity_signature_and_result(self):
        bindings = load_module("promise_bindings_journey_marker", BINDINGS)
        jira = load_module("jira_journey_marker", os.path.join(HERE, "trackers", "jira.py"))
        for module in (self.module, bindings, jira):

            def function(value: int, *, extra: int = 1) -> int:
                return value + extra

            before = inspect.signature(function)
            marked = module.journey("journey.start-named-work")(function)
            marked = module.journey("journey.write-a-procedure-down")(marked)
            self.assertIs(marked, function)
            self.assertEqual(inspect.signature(marked), before)
            self.assertEqual(marked(2, extra=3), 5)
            self.assertEqual(
                marked.__journey_ids__,
                ("journey.start-named-work", "journey.write-a-procedure-down"),
            )


@uses("poa")
@unittest.skipUnless(os.path.exists(POA), "Set DOTDIW_POA to a journey-annotation POA binary")
class NativeJourneyAnnotations(unittest.TestCase):
    def check_journeys(self, root):
        result = subprocess.run(
            [
                POA,
                "conform",
                "journeys",
                "--idl",
                IDL,
                "--source",
                os.path.join(HERE, "poa", "product-model.yaml"),
                "--root",
                root,
                "--implementation-bindings",
                os.path.join(HERE, "poa", "journey-bindings.json"),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertIn(result.returncode, (0, 2), result.stdout + result.stderr)
        return result.returncode, json.loads(result.stdout)

    def test_native_poa_checks_every_governed_binding_and_the_jira_adapter(self):
        code, report = self.check_journeys(HERE)
        self.assertEqual(code, 0, report.get("issues", [])[:4])
        self.assertEqual(report["status"], "pass", report)
        with open(os.path.join(HERE, "poa", "journey-bindings.json"), encoding="utf-8") as fh:
            additional = json.load(fh)["implementationBindings"]
        self.assertEqual(
            {c["implementationUnit"] for c in report["checked"]},
            {b["implementationUnit"] for b in load_idl()["implementationBindings"] + additional},
        )

    def test_missing_wrong_and_unknown_tags_fail_native_conformance(self):
        original = '@journey("journey.start-named-work")\ndef NameTheWork('
        cases: tuple[tuple[str, set[tuple[str, str | None]]], ...] = (
            (
                "def NameTheWork(",
                {("missing-journey", None), ("missing-annotation", "journey.start-named-work")},
            ),
            (
                '@journey("journey.adopt-a-repository")\ndef NameTheWork(',
                {
                    ("unexpected-annotation", "journey.adopt-a-repository"),
                    ("missing-annotation", "journey.start-named-work"),
                },
            ),
            (
                '@journey("journey.record-what-a-step-found")\ndef NameTheWork(',
                {
                    ("unexpected-annotation", "journey.record-what-a-step-found"),
                    ("missing-annotation", "journey.start-named-work"),
                },
            ),
            (
                '@journey("journey.not-in-the-model")\ndef NameTheWork(',
                {
                    ("unknown-journey", "journey.not-in-the-model"),
                    ("unexpected-annotation", "journey.not-in-the-model"),
                    ("missing-annotation", "journey.start-named-work"),
                },
            ),
        )
        for replacement, expected in cases:
            with self.subTest(replacement=replacement), tempfile.TemporaryDirectory() as root:
                os.mkdir(os.path.join(root, "trackers"))
                shutil.copyfile(
                    os.path.join(HERE, "trackers", "jira.py"),
                    os.path.join(root, "trackers", "jira.py"),
                )
                with open(BINDINGS, encoding="utf-8") as fh:
                    text = fh.read()
                self.assertEqual(text.count(original), 1)
                with open(os.path.join(root, "promise_bindings.py"), "w", encoding="utf-8") as fh:
                    fh.write(text.replace(original, replacement))
                code, report = self.check_journeys(root)
                self.assertEqual(code, 2, report)
                issues = [
                    issue
                    for issue in report["issues"]
                    if issue.get("implementationUnit") == "promise_bindings::NameTheWork"
                    and issue.get("operationId") == "operation.name-the-work"
                ]
                actual = {
                    (issue["code"], journey_id)
                    for issue in issues
                    for journey_id in (
                        re.findall(r"journey\.[a-z0-9]+(?:-[a-z0-9]+)*", issue["message"]) or [None]
                    )
                }
                self.assertTrue(expected <= actual, {"expected": expected, "issues": issues})


@uses("poa")
@unittest.skipUnless(os.path.exists(POA), "Set DOTDIW_POA to a native-contract POA binary")
class NativeOperationContracts(unittest.TestCase):
    def test_native_derivation_supplies_every_semantic_section(self):
        """Native semantics stay intact; manifests account for every application attachment."""
        with tempfile.TemporaryDirectory(prefix="dotdiw-native-poa-") as directory:
            path = os.path.join(directory, "native-idl.json")
            result = subprocess.run(
                [
                    POA,
                    "derive",
                    "--product-model",
                    "poa/product-model.yaml",
                    "--out",
                    path,
                    "--write",
                    "--json",
                ],
                cwd=HERE,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with open(path, encoding="utf-8") as fh:
                native = json.load(fh)
        attached = load_idl()
        self.assertEqual(
            set(native) - APPLICATION_ATTACHMENTS, set(attached) - APPLICATION_ATTACHMENTS
        )
        for key in native:
            if key not in APPLICATION_ATTACHMENTS:
                self.assertEqual(attached[key], native[key], key)
        expected = GENERATOR.bind_artifacts(
            copy.deepcopy(native),
            GENERATOR.load_model(),
            GENERATOR.load(GENERATOR.CLI_BINDINGS),
            GENERATOR.load(GENERATOR.IMPLEMENTATION),
            GENERATOR.load(GENERATOR.CONTRACT_BINDINGS),
        )
        self.assertEqual(
            attached,
            expected,
            "operation-idl.json must match native derivation plus the project manifests; "
            "regenerate it in the generate step.",
        )


FORMULA = """formula = "mol-release-through-tap"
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


@uses("bd")
@unittest.skipUnless(have_bd(), "bd is not installed")
class TheName(unittest.TestCase):
    """bd's name is in nothing dotdiw says (invariant.one-name-for-all-four).

    It may appear in the source only as the name of one of bd's own things:
    the executables, bd's config file, its formula directory, its state
    directory and the files it writes for agents. The install line for a checkout
    that chose it and the learn guide's compatibility notes may name it. Every other
    string literal that carries the word is a sentence a worker would read, and
    fails here with the line it is on. Docstrings are the maintainers' and are
    not read.
    """

    WORD = re.compile(r"(?i)(?<![a-z0-9_])(bd|beads)(?![a-z0-9_])")
    NAMES = {
        "bd",
        "beads",
        "beads is not installed. See trackers/README.md for the supported setup.",
        "dotdiw-beads-picks",
        "dotdiw-beads-comments-v1",
        "dotdiw-beads-comments-v2",
        "dotdiw-beads-comments-v3",
        "dotdiw-beads-comments-v4",
        "beads-1.4.0-rc.4-picks-v32",
        r"^bd version 1\.4\.0-rc\.4(?:\s|$)",
    }
    PATHS = ("~/.config/bd/config.yaml", "~/.beads/formulas", ".cursor/rules/beads.mdc", ".beads")

    def test_bd_is_named_only_as_a_thing_of_its_own(self):
        with open(SCRIPT, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), SCRIPT)
        learn = next(
            statement
            for statement in tree.body
            if isinstance(statement, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "LEARN"
                for target in statement.targets
            )
        )
        guide_literals = set(ast.walk(learn.value))
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                first = node.body[0] if node.body else None
                if (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                ):
                    docstrings.add(id(first.value))
        said = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if id(node) in docstrings or node.value in self.NAMES:
                continue
            text = node.value
            if node in guide_literals:
                for phrase in (
                    "An existing Beads choice",
                    "On bd 1.3.4,",
                    "embedded Beads 1.4.0-rc.4",
                ):
                    text = text.replace(phrase, "", 1)
            for path in self.PATHS:
                text = text.replace(path, " ")
            if self.WORD.search(text):
                said.append("line %d: %r" % (node.lineno, node.value))
        self.assertEqual(said, [], "\n".join(["dotdiw names bd where a worker reads it:"] + said))


@uses("bd", "poa")
class TheWitnessLog(unittest.TestCase):
    """The events the contract watches come from a real run, and only when
    asked; under beads here, and under local below, where no tracker binary
    is on PATH at all."""

    TRACKER: str = "beads"
    PATH: str | None = None

    def require_pour_writer(self):
        if self.TRACKER == "beads":
            binary = shutil.which("bd")
            companion = shutil.which(
                os.environ.get("DOTDIW_BEADS_PICK_BRIDGE") or "dotdiw-beads-picks"
            )
            if not binary or not companion:
                self.skipTest("Beads witness pours require the pinned checked writer")
            version = subprocess.run([binary, "--version"], capture_output=True, text=True)
            if version.returncode or not version.stdout.startswith("bd version 1.4.0-rc.4"):
                self.skipTest("Beads witness pours require Beads 1.4.0-rc.4")

    def setUp(self):
        if self.TRACKER == "beads" and not shutil.which("bd"):
            self.skipTest("bd is not installed")
        self.root = tempfile.mkdtemp(prefix="dotdiw-witness-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = tempfile.mkdtemp(prefix="dotdiw-home-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.env = dict(os.environ, HOME=self.home)
        self.env.pop("DOTDIW_WITNESS", None)
        for args in (
            ["init", "-q", "."],
            ["config", "user.email", "t@example.invalid"],
            ["config", "user.name", "Test"],
            ["config", "beads.role", "maintainer"],
        ):
            subprocess.run(["git"] + args, cwd=self.root, capture_output=True)
        with open(
            os.path.join(self.root, "release-through-tap.formula.toml"), "w", encoding="utf-8"
        ) as fh:
            fh.write(FORMULA)
        with open(os.path.join(self.root, "README.md"), "w", encoding="utf-8") as fh:
            fh.write("# A project\n")
        subprocess.run(["git", "add", "-A"], cwd=self.root, capture_output=True)
        subprocess.run(
            ["git", "commit", "-qm", "the project as it stands"], cwd=self.root, capture_output=True
        )

    def env_for(self, witness=False):
        env = dict(self.env, DOTDIW_WITNESS="1") if witness else self.env
        env = dict(env, DOTDIW_TRACKER=self.TRACKER)
        if self.PATH:
            env["PATH"] = self.PATH
        return env

    def dotdiw(self, *args, witness=False):
        p = subprocess.run(
            [sys.executable, "-I", SCRIPT] + list(args),
            cwd=self.root,
            env=self.env_for(witness),
            capture_output=True,
            text=True,
        )
        return p.returncode, p.stdout + p.stderr

    def steps_in_order(self, poured):
        """The steps of a pour in an order their needs allow. The tracker's
        own JSON under beads, the interface's records under local: the needs
        are read from whichever came."""
        code, listing = self.dotdiw("list", "--all", "--json", witness=True)
        self.assertEqual(code, 0, listing)
        needs = {
            r["id"]: r.get("needs")
            if "needs" in r
            else [
                d["depends_on_id"]
                for d in (r.get("dependencies") or [])
                if d.get("type") == "blocks"
            ]
            for r in json.loads(listing)
            if r["id"] in poured["stepIds"]
        }
        order, left = [], list(poured["stepIds"])
        while left:
            ready = [s for s in left if all(d in order for d in needs[s])]
            self.assertTrue(ready, "the poured steps have a cycle")
            order.extend(ready)
            left = [s for s in left if s not in ready]
        return order

    def stories(self):
        """POA's reading of the log against the contract: the report, whose
        matches carry each story's status."""
        p = subprocess.run(
            [
                POA,
                "match",
                "cesc",
                "--contract",
                CONTRACT,
                "--events",
                self.log_path(),
                "--watermarks",
                WATERMARKS,
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def log_path(self):
        key = subprocess.run(
            ["git", "config", "--local", "--get", "dotdiw.workspace"],
            cwd=self.root,
            capture_output=True,
            text=True,
        ).stdout.strip()
        return os.path.join(self.home, ".dotdiw", key, "witness.jsonl") if key else None

    def log(self):
        path = self.log_path()
        if not path or not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_off_by_default(self):
        code, out = self.dotdiw("init", "--prefix", "w")
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("create", "Release v0.3.0 through the tap")
        self.assertEqual(code, 0, out)
        self.assertIn("release-through-tap", out)
        self.assertIsNone(self.log(), "nothing asked for the log")

    def test_formula_pour_is_witnessed_as_a_pour(self):
        self.require_pour_writer()
        code, out = self.dotdiw("init", "--prefix", "w", witness=True)
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("create", "Release v0.3.0 through the tap", witness=True)
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("formula", "pour", "mol-release-through-tap", witness=True)
        self.assertEqual(code, 0, out)
        poured = [e for e in self.log() if e["label"] == "procedure_poured"]
        self.assertEqual(len(poured), 1)
        self.assertEqual(poured[0]["formulaId"], "mol-release-through-tap")
        self.assertEqual(poured[0]["workId"], self.log()[0]["workId"])

    def test_a_real_run_is_a_story_the_contract_calls_valid(self):
        self.require_pour_writer()
        code, out = self.dotdiw("init", "--prefix", "w", witness=True)
        self.assertEqual(code, 0, out)
        self.assertFalse(
            os.path.exists(os.path.join(self.root, ".beads")),
            "nothing of the tracker's is in the tree; the log lives under the home",
        )

        code, out = self.dotdiw("create", "Release v0.3.0 through the tap", witness=True)
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("mol", "pour", "mol-release-through-tap", witness=True)
        self.assertEqual(code, 0, out)
        poured = [e for e in self.log() if e["label"] == "procedure_poured"]
        self.assertEqual(len(poured), 1)
        self.assertEqual(poured[0]["formulaId"], "mol-release-through-tap")
        self.assertEqual(poured[0]["workId"], self.log()[0]["workId"])
        self.assertEqual(len(poured[0]["stepIds"]), 3)

        # Close the steps in the order their needs allow, then the root --
        # through dotdiw, which is the only place that sees it happen.
        for step in self.steps_in_order(poured[0]):
            code, out = self.dotdiw("close", step, witness=True)
            self.assertEqual(code, 0, out)
        code, out = self.dotdiw("close", poured[0]["moleculeId"], witness=True)
        self.assertEqual(code, 0, out)

        labels = [e["label"] for e in self.log()]
        self.assertEqual(
            labels,
            ["work_named", "formula_surfaced", "procedure_poured"]
            + ["step_closed"] * 3
            + ["molecule_closed"],
        )
        # Every event that an adapter answered says which one.
        for event in self.log():
            if event["label"] != "formula_surfaced":
                self.assertEqual(event.get("tracker"), self.TRACKER, event)
        p = subprocess.run(
            ["git", "status", "--porcelain"], cwd=self.root, capture_output=True, text=True
        )
        self.assertEqual(
            sorted(line[3:] for line in p.stdout.splitlines() if line.strip()),
            ["AGENTS.md", "CLAUDE.md"],
            "only the declaration is in the tree",
        )

        # Every field the observability bindings require is on every event.
        idl = load_idl()
        for binding in idl["observabilityBindings"]:
            for event in self.log():
                if event["label"] in binding["observedLabels"]:
                    for field in binding["requiredFields"]:
                        self.assertIn(field, event, "%s lacks %s" % (event["label"], field))
                    self.assertEqual(event["source"], binding["source"])

        if not os.path.exists(POA):
            self.skipTest(
                "POA is not on this machine; the log was checked against the bindings only"
            )
        report = self.stories()
        self.assertEqual([m["storyStatus"] for m in report["matches"]], ["valid"], report)

    def test_a_root_closed_before_the_log_saw_every_step_is_no_valid_story(self):
        """A step closed where the log cannot see it leaves the root's close
        one the log cannot vouch for: recorded as such, and the story is
        incomplete, not valid."""
        self.require_pour_writer()
        code, out = self.dotdiw("init", "--prefix", "w", witness=True)
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("create", "Release v0.3.0 through the tap", witness=True)
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("mol", "pour", "mol-release-through-tap", witness=True)
        self.assertEqual(code, 0, out)
        poured = [e for e in self.log() if e["label"] == "procedure_poured"][0]
        order = self.steps_in_order(poured)
        # The first step closes while the log is away, as a close in the
        # tracker itself would; the rest, and the root, through dotdiw.
        path = self.log_path()
        os.rename(path, path + ".away")
        code, out = self.dotdiw("close", order[0])
        os.rename(path + ".away", path)
        self.assertEqual(code, 0, out)
        for step in order[1:] + [poured["moleculeId"]]:
            code, out = self.dotdiw("close", step, witness=True)
            self.assertEqual(code, 0, out)
        closes = [e for e in self.log() if e["label"] == "molecule_closed"]
        self.assertEqual([e.get("everyStepClosed") for e in closes], [False])
        if not os.path.exists(POA):
            self.skipTest("POA is not on this machine")
        report = self.stories()
        self.assertEqual([m["storyStatus"] for m in report["matches"]], ["incomplete"], report)

    def test_a_pour_of_what_never_surfaced_is_not_a_valid_story(self):
        self.require_pour_writer()
        with open(os.path.join(self.root, "other.formula.toml"), "w", encoding="utf-8") as fh:
            fh.write(
                FORMULA.replace("mol-release-through-tap", "mol-other-thing")
                .replace(
                    "Release a tagged version of the tool through the Homebrew tap",
                    "Rotate the signing keys of the build service",
                )
                .replace(
                    '"Release v0.2.1 through the tap", "Ship the next version through brew", "Cut a release and update the tap"',
                    '"Rotate the signing keys", "Renew the build service keys", "Key rotation for the build"',
                )
            )
        subprocess.run(["git", "add", "-A"], cwd=self.root, capture_output=True)
        subprocess.run(
            ["git", "commit", "-qm", "another formula"], cwd=self.root, capture_output=True
        )
        code, out = self.dotdiw("init", "--prefix", "w", witness=True)
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("create", "Release v0.3.0 through the tap", witness=True)
        self.assertEqual(code, 0, out)
        code, out = self.dotdiw("mol", "pour", "mol-other-thing", witness=True)
        self.assertEqual(code, 0, out)
        poured = [e for e in self.log() if e["label"] == "procedure_poured"][0]
        # Attributed to the most recent named work, since nothing surfaced it.
        self.assertEqual(poured["workId"], self.log()[0]["workId"])
        if not os.path.exists(POA):
            self.skipTest("POA is not on this machine")
        p = subprocess.run(
            [
                POA,
                "match",
                "cesc",
                "--contract",
                CONTRACT,
                "--events",
                self.log_path(),
                "--watermarks",
                WATERMARKS,
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        report = json.loads(p.stdout)
        self.assertNotEqual([m["storyStatus"] for m in report["matches"]], ["valid"], report)


@uses("poa")
class TheWitnessLogUnderLocal(TheWitnessLog):
    """The same story, valid under the local adapter with no tracker binary
    on PATH: the contract does not care which adapter answered."""

    TRACKER = "local"
    PATH = "/usr/bin:/bin"

    def test_conditional_closures_are_factual_but_not_certified_by_the_unconditional_story(self):
        code, out = self.dotdiw("init", "--prefix", "w", witness=True)
        self.assertEqual(code, 0, out)
        for inactive_branch in (False, True):
            with self.subTest(inactive_branch=inactive_branch):
                with open(self.log_path(), "w", encoding="utf-8"):
                    pass
                text = FORMULA.replace(
                    "[[steps]]",
                    '[choice]\noptions = ["finish", "hold"]\nneeds = []\nchooser = "human"\n\n[[steps]]',
                    1,
                )
                if inactive_branch:
                    text += '\n[[steps]]\nid = "hold"\ntitle = "Hold the release"\nwhen-choice = "hold"\n'
                with open(
                    os.path.join(self.root, "release-through-tap.formula.toml"),
                    "w",
                    encoding="utf-8",
                ) as fh:
                    fh.write(text)
                for args in (
                    ("create", "Release v0.3.0 through the tap"),
                    ("formula", "pour", "mol-release-through-tap"),
                ):
                    code, out = self.dotdiw(*args, witness=True)
                    self.assertEqual(code, 0, out)
                poured = next(e for e in self.log() if e["label"] == "procedure_poured")
                root = poured["moleculeId"]
                code, out = self.dotdiw("choice", root, "--json", witness=True)
                self.assertEqual(code, 0, out)
                basis = json.loads(out)["choice"]["basis"]
                code, out = self.dotdiw("choice", root, "finish", "--basis", basis, witness=True)
                self.assertEqual(code, 0, out)
                order = self.steps_in_order(poured)
                inactive = poured["stepIds"][-1] if inactive_branch else None
                for step in order:
                    if step == inactive:
                        continue
                    code, out = self.dotdiw("close", step, witness=True)
                    self.assertEqual(code, 0, out)
                events = self.log()
                closed = next(e for e in events if e["label"] == "molecule_closed")
                self.assertEqual(closed["everyStepClosed"], not inactive_branch)
                self.assertTrue(closed["conditional"])
                self.assertTrue(poured["conditional"])
                # Either event can carry the scope marker, as across binary versions.
                for missing in (None, "procedure_poured", "molecule_closed"):
                    with self.subTest(missing_marker=missing):
                        with open(self.log_path(), "w", encoding="utf-8") as fh:
                            for event in events:
                                event = dict(event)
                                if event["label"] == missing:
                                    event.pop("conditional", None)
                                fh.write(json.dumps(event) + "\n")
                        report = self.stories()
                        self.assertTrue(report["matches"], report)
                        for match in report["matches"]:
                            classes = {
                                e["eventClass"] for e in match["matchedConfiguration"]["events"]
                            }
                            self.assertFalse(
                                match["storyStatus"] == "valid" and "completed" in classes, report
                            )
                            if missing is None:
                                self.assertFalse({"completed", "closed_early"} & classes, report)

    def test_two_closes_at_once_are_logged_in_the_order_they_closed(self):
        """One close pauses after the tracker closed its step, before the log
        has it; the close of the run's last step, run meanwhile, waits for
        it, since the checkout's lock is held until the log has what was
        written: the log has the steps before the root, and the story is
        valid. Here alone, as the local adapter answers at once, so that a
        close not held would finish in the time given; the lock is the
        door's, under every adapter."""
        for args in (
            ("init", "--prefix", "w"),
            ("create", "Release v0.3.0 through the tap"),
            ("mol", "pour", "mol-release-through-tap"),
        ):
            code, out = self.dotdiw(*args, witness=True)
            self.assertEqual(code, 0, out)
        poured = [e for e in self.log() if e["label"] == "procedure_poured"][0]
        *before, first, last = self.steps_in_order(poured)
        for step in before:
            code, out = self.dotdiw("close", step, witness=True)
            self.assertEqual(code, 0, out)
        tool = load_module("dotdiw_closes_at_once", SCRIPT)
        paused, go = threading.Event(), threading.Event()
        real = tool.witness

        def witness(ws, source, label, **fields):
            if label == "step_closed" and fields.get("stepId") == first:
                paused.set()
                go.wait(60)
            real(ws, source, label, **fields)

        tool.witness = witness
        answers = []
        with mock.patch.dict(os.environ, {"HOME": self.home, "DOTDIW_WITNESS": "1"}):
            closing = threading.Thread(
                target=lambda: answers.append(
                    tool.invoke(
                        "operation.forward-to-the-tracker",
                        {"root": self.root, "tracker": self.TRACKER, "arguments": ["close", first]},
                    )
                )
            )
            closing.start()
            try:
                self.assertTrue(paused.wait(60), "the first close reached its log")
                lock = os.path.join(tool.workspace(self.root), tool.TRACKER_LOCK)
                with open(lock, "a", encoding="utf-8") as observer:
                    with self.assertRaises(BlockingIOError):
                        tool.fcntl.flock(observer, tool.fcntl.LOCK_EX | tool.fcntl.LOCK_NB)
                second = subprocess.Popen(
                    [sys.executable, "-I", SCRIPT, "close", last],
                    cwd=self.root,
                    env=self.env_for(witness=True),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                # Long enough for the second close to check, close and log,
                # were it not held.
                for _ in range(30):
                    if second.poll() is not None:
                        break
                    time.sleep(0.1)
                waited = second.poll() is None
            finally:
                go.set()
                closing.join(60)
        out, err = second.communicate(timeout=120)
        self.assertTrue(waited, "the second close waits while the first is not logged")
        self.assertEqual(second.returncode, 0, out + err)
        self.assertEqual([a.get("exitCode") for a in answers], [0], answers)
        closes = [
            (e["label"], e.get("stepId") or e["moleculeId"], e.get("everyStepClosed"))
            for e in self.log()
            if e["label"] in ("step_closed", "molecule_closed")
        ]
        self.assertEqual(
            closes[-3:],
            [
                ("step_closed", first, None),
                ("step_closed", last, None),
                ("molecule_closed", poured["moleculeId"], True),
            ],
        )
        if not os.path.exists(POA):
            self.skipTest("POA is not on this machine; the order of the log was checked")
        report = self.stories()
        self.assertEqual([m["storyStatus"] for m in report["matches"]], ["valid"], report)


class TheProject(unittest.TestCase):
    """What pyproject.toml says of the tool agrees with the tool."""

    def test_the_version_line_is_the_project_version(self):
        """One version, in the tool; pyproject.toml repeats it and may not drift."""
        with open(os.path.join(HERE, "pyproject.toml"), "rb") as fh:
            project = tomllib.load(fh)["project"]
        module = load_module("dotdiw_version", SCRIPT)
        self.assertEqual(project["version"], module.VERSION)
        self.assertEqual(project["requires-python"], ">=3.11")

    def test_every_file_the_suites_and_the_contract_read_is_in_the_change(self):
        """The suite runner, and each trace the witness contract replays, are
        known to git -- tracked, or added to go in -- so that a commit of the
        tree runs and replays as the tree does. One git knows nothing of is
        left out of every commit, and the replay of a clone fails on it."""
        if subprocess.run(["git", "-C", HERE, "rev-parse"], capture_output=True).returncode:
            self.skipTest("not a git checkout")
        with open(CONTRACT, encoding="utf-8") as fh:
            fixtures = re.findall(r"(?m)^\s*fixtureUri:\s*(\S+)\s*$", fh.read())
        self.assertTrue(fixtures, "the contract names its traces")
        wanted = ["suites.py"] + [
            os.path.relpath(os.path.normpath(os.path.join(os.path.dirname(CONTRACT), f)), HERE)
            for f in fixtures
        ]
        for rel in wanted:
            with self.subTest(file=rel):
                self.assertTrue(os.path.exists(os.path.join(HERE, rel)), "%s is missing" % rel)
                known = subprocess.run(
                    ["git", "-C", HERE, "ls-files", "--error-unmatch", "--", rel],
                    capture_output=True,
                )
                self.assertEqual(known.returncode, 0, "%s is not in the change: git add it" % rel)


class TheRankingBenchmark(unittest.TestCase):
    """measure/rank_between.py compares what each version surfaces by the
    formulaRef of each formula, in order, and refuses a ranking that names
    none: lists of nothing compare equal to anything."""

    def test_the_benchmark_compares_formula_ids(self):
        bench = load_module(
            "rank_between_under_test",
            os.path.join(HERE, "measurements", "measure", "rank_between.py"),
        )
        tree = load_module("dotdiw_for_the_benchmark", SCRIPT)
        surfaced, _, count = bench.rankings(tree, HERE, ["Write a tracker adapter"])
        self.assertEqual(surfaced["Write a tracker adapter"][0], "mol-write-tracker-adapter")
        self.assertGreater(count, 0)

        class Nameless:
            @staticmethod
            def invoke(operation, request):
                if operation == "operation.match-formulas":
                    return {"surfaced": [{"formula": "mol-anything"}]}
                return {"problems": [], "formulaCount": 1}

        with self.assertRaises(SystemExit):
            bench.rankings(Nameless, HERE, ["Anything"])


def have_protobuf():
    try:
        importlib.import_module("google.protobuf.descriptor_pb2")
    except ImportError:
        return False
    return True


class TheGrpcProjection(unittest.TestCase):
    """dotdiw serve serves POA's projection of the IDL: every operation with
    a body that is not internal-only, and no other, by the descriptor POA
    generates, field for field."""

    idl: dict[str, Any]
    module: Any

    @classmethod
    def setUpClass(cls):
        cls.idl = load_idl()
        cls.module = load_module("dotdiw_grpc_under_test", SCRIPT)

    def served(self):
        return {
            spec["body"]
            for spec in self.module.DOOR.values()
            if spec["visibility"] != "internal-only"
        }

    def test_the_operations_served_are_those_with_a_body_not_internal_only(self):
        ops = {op["operationId"]: op for op in self.idl["operations"]}
        for op_id, spec in self.module.DOOR.items():
            self.assertEqual(spec["visibility"], ops[op_id]["visibility"], op_id)
        expected = {
            op["name"]
            for op in self.idl["operations"]
            if op["visibility"] != "internal-only" and op["operationId"] in self.module.DOOR
        }
        self.assertEqual(self.served(), expected)
        self.assertNotIn("AnswerThroughTheTracker", self.served())
        inner = inner_ids(self.idl)
        self.assertFalse(
            {o["name"] for o in self.idl["operations"] if o["operationId"] in inner} & self.served()
        )
        if have_protobuf():
            pb = importlib.import_module("google.protobuf.descriptor_pb2")
            methods = self.module.grpc_descriptor(pb).service[0].method
            self.assertEqual({m.name for m in methods}, self.served())

    @unittest.skipUnless(have_protobuf(), "protobuf is not installed")
    def test_every_field_released_keeps_its_number(self):
        """A client built against a release reads each field by its number:
        each message served at the release recorded in
        poa/grpc-fields-released.json keeps every field it held at the
        number it had, and a field added comes after the last, so that it
        shifts none. The record is made again at each release."""
        with open(os.path.join(HERE, "poa", "grpc-fields-released.json"), encoding="utf-8") as fh:
            released = json.load(fh)
        pb = importlib.import_module("google.protobuf.descriptor_pb2")
        now = {
            m.name: [f.name for f in sorted(m.field, key=lambda f: f.number)]
            for m in self.module.grpc_descriptor(pb).message_type
        }
        renamed_messages = {
            "AddCommentRequest": "AddMessageRequest",
            "AddCommentResponse": "AddMessageResponse",
            "GetCommentRequest": "GetMessageRequest",
            "GetCommentResponse": "GetMessageResponse",
            "ListCommentsRequest": "ListMessagesRequest",
            "ListCommentsResponse": "ListMessagesResponse",
            "TaskComment": "TaskMessage",
        }
        renamed_fields = {
            "comment": "message",
            "comments": "messages",
            "commentId": "messageId",
            "taskCommentRef": "taskMessageRef",
        }
        for message, fields in sorted(released["messages"].items()):
            with self.subTest(message=message):
                active = renamed_messages.get(message, message)
                self.assertIn(active, now, "a released message is served no more")
                self.assertEqual(
                    now[active][: len(fields)],
                    [renamed_fields.get(field, field) for field in fields],
                )

    @uses("poa")
    @unittest.skipUnless(os.path.exists(POA), "Set DOTDIW_POA to a native-contract POA binary")
    @unittest.skipUnless(shutil.which("buf"), "Buf is not installed")
    @unittest.skipUnless(have_protobuf(), "protobuf is not installed")
    def test_the_descriptor_served_is_the_one_poa_generates(self):
        """POA generates the proto from the IDL and Buf compiles it; the
        descriptor dotdiw builds from the door's types holds each message it
        serves field for field -- name, number, label, type, and the name
        the IDL gives it -- and each method its types."""
        pb = importlib.import_module("google.protobuf.descriptor_pb2")
        out = tempfile.mkdtemp(prefix="dotdiw-grpc-")
        self.addCleanup(shutil.rmtree, out, True)
        for argv in (
            [
                POA,
                "generate",
                "grpc",
                "--idl",
                IDL,
                "--out",
                out,
                "--language",
                "python",
                "--field-number-registry",
                os.path.join(HERE, "poa", "grpc-field-number-registry.json"),
                "--json-list-map",
                "type.forward-to-the-tracker-response:answers",
                "--write",
            ],
            ["buf", "dep", "update"],
            ["buf", "build", "-o", "image.binpb"],
        ):
            p = subprocess.run(argv, cwd=out, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        image = pb.FileDescriptorSet()
        with open(os.path.join(out, "image.binpb"), "rb") as fh:
            image.ParseFromString(fh.read())
        poa = next(f for f in image.file if f.name == self.module.GRPC_FILE)
        ours = self.module.grpc_descriptor(pb)
        self.assertEqual((ours.package, ours.service[0].name), (poa.package, poa.service[0].name))

        def shape(message):
            return [
                (f.name, f.number, f.label, f.type, f.type_name, f.json_name) for f in message.field
            ]

        theirs = {m.name: m for m in poa.message_type}
        for message in ours.message_type:
            with self.subTest(message=message.name):
                self.assertEqual(shape(message), shape(theirs[message.name]))
        methods = {m.name: (m.input_type, m.output_type) for m in poa.service[0].method}
        for m in ours.service[0].method:
            self.assertEqual((m.input_type, m.output_type), methods[m.name], m.name)

        pool = importlib.import_module("google.protobuf.descriptor_pool").DescriptorPool()
        pool.Add(ours)
        factory = importlib.import_module("google.protobuf.message_factory")
        message = factory.GetMessageClass(
            pool.FindMessageTypeByName(ours.package + ".PourProcedureResponse")
        )()
        receipt = {"stepRefsByKey": {'["call","verify"]': "receipt-1"}}
        kind = self.module.PourProcedureResponse
        self.module.grpc_message(receipt, kind, message)
        self.assertEqual(self.module.grpc_request(message, kind), receipt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
