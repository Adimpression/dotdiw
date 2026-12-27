"""Do the tests that hold the tracker door bite?

Each mutation below breaks one rule the tracker abstraction promises -- in
a copy of the working tree, never here -- and the test named for it must fail
on the broken copy. A mutation that survives is a rule nothing holds. Each
test is run first on the copy unbroken, and one that fails there catches
nothing: its mutations are counted as missed, never as caught. A mutation
of the witness contract is checked where the contract's checks run, by poa
replaying the one trace it should break, never by the test suite. The table
printed is the record; it goes in ../results/mutation-tracker.txt.

    python3 -I measure/mutate_tracker.py [-k substring]

Run from `measurements/`. bd must be on PATH for the beads mutations; the
others need no binary. The byte-identity mutation takes a minute. The copy of
the tree, and every store a test makes in it, is kept on a RAM disk made for
the run, as the suites that run bd keep theirs (suites.py), and on the disk
where none can be had or DOTDIW_TEST_ON_DISK is set.
"""

import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

# (name, file, the text as it stands, the text that breaks the rule, the test that must fail)
MUTATIONS = [
    (
        "Beads migration allocates work before detecting unrestorable progress",
        "dotdiw",
        "                            if unrestorable_need:\n",
        "                            if False:\n",
        (
            "test_dotdiw.py",
            "TheTrackerCommands.test_a_workspace_moves_from_beads_to_local_and_back",
        ),
    ),
    (
        "Jira certifies a filter from a reservation without admission",
        "trackers/jira.py",
        "    filter_admitted = bool(filtered and admitted_filter(owner))\n",
        "    filter_admitted = bool(filtered)\n",
        (
            "test_jira.py",
            "JiraPickPropertyArbitration.test_a_nested_filter_closes_its_containing_run_after_interruption",
        ),
    ),
    (
        "Jira's filter reservation invalidates its own preparation evidence",
        "trackers/jira.py",
        "        known = JiraPickRead(evidence_snapshot, issues)\n",
        "        known = JiraPickRead(snapshot, issues)\n",
        (
            "test_jira.py",
            "JiraPickPropertyArbitration.test_a_nested_filter_closes_its_containing_run_after_interruption",
        ),
    ),
    (
        "Jira withdraws an admitted filter when retained work later changes",
        "trackers/jira.py",
        '            if filter_admitted and key == filtered and records[key]["status"] == "closed":\n',
        "            if False:\n",
        (
            "test_jira.py",
            "JiraPickPropertyArbitration.test_a_nested_filter_closes_its_containing_run_after_interruption",
        ),
    ),
    (
        "Jira presents a pick run's earlier root projection to the choice reader",
        "trackers/jira.py",
        '                    context["runRoot"] = evaluated.graph.every[final["key"]]\n',
        "",
        ("test_jira.py", "JiraPickProtocolFixture.test_workflow_matrix_choice_reauthorization"),
    ),
    (
        "Beads loses the requested session at the checked close",
        "dotdiw",
        '                    session = beads_session(theirs or os.environ.get("CLAUDE_SESSION_ID"))\n',
        '                    session = beads_session(os.environ.get("CLAUDE_SESSION_ID"))\n',
        (
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_the_last_step_closes_the_root_of_its_run",
        ),
    ),
    (
        "Beads follows a close that raced with another writer",
        "dotdiw",
        '            if key not in before and key not in shut and now.get(key, {}).get("status") == "closed"\n',
        '            if key not in shut and now.get(key, {}).get("status") == "closed"\n',
        (
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_another_writer_made_first_is_not_this_ones",
        ),
    ),
    (
        "Jira reports a choice as the first blocker of an unfinished pick run",
        "trackers/jira.py",
        "                        if prerequisite is not None and not staged_pick_hold(prerequisite):\n"
        '                            if record(prerequisite).get("choice"):\n',
        "                        if prerequisite is not None:\n"
        '                            if record(prerequisite).get("choice"):\n',
        (
            "test_jira.py",
            "JiraPickPropertyArbitration.test_public_choice_cannot_release_a_staged_pick_run",
        ),
    ),
    (
        "Beads records a claim before checking whether it can repair the choice",
        "dotdiw",
        "    if repair and (\n"
        "        problem := beads_choice_repair_preflight(root, every, {ident}, changing=bool(edits))\n"
        "    ):\n"
        '        return failed_as(RecordValuesResponse, "unsupported", "No values were changed. " + problem)\n',
        "",
        (
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_value_refusal_can_recover_an_already_saved_value",
        ),
    ),
    (
        "Jira ignores a required allocation's migration hold",
        "trackers/jira.py",
        "        if issue is not None and (migration := migration_blocker(issue, evidence=True)):\n"
        "            return migration\n",
        "",
        (
            "test_jira.py",
            "ACallMoves.test_a_done_unfinished_approval_holds_other_checkouts_and_other_migrations",
        ),
    ),
    (
        "a migration replays a natively released allocation",
        "dotdiw",
        '                if observed_release.get("released") is True:',
        "                if False:",
        (
            "test_jira.py",
            "ACallMoves.test_restart_respects_native_release_on_both_sides_of_the_journal_write",
        ),
    ),
    (
        "a replacement publication reinstates the source's settled claims",
        "dotdiw",
        "                    if source not in settled and source not in repairs:",
        "                    if source not in repairs:",
        ("test_jira.py", "ACallMoves.test_republication_preserves_a_settled_siblings_claim"),
    ),
    (
        "beads drops the obligation when a poured prerequisite disappears",
        "dotdiw",
        "                    holds.setdefault(key, needed)\n",
        "                    pass\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_a_deleted_prerequisite_still_holds_ready_start_and_close",
        ],
    ),
    (
        "beads can certify a formula with no recorded inventory",
        "dotdiw",
        'elif "pouredMembers" not in role and row.get("issue_type") in BEADS_ROOT_TYPES:',
        "elif False:",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_legacy_inventory_never_certifies_a_deleted_member",
        ],
    ),
    (
        "beads ignores verified retirement of an ordinary poured prerequisite",
        "dotdiw",
        "                if needed in retired:\n                    continue\n",
        "                if False:\n                    continue\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_managed_close_accepts_housekeeping_of_a_finished_run",
        ],
    ),
    (
        "beads assumes a missing ordinary owner proves its prerequisites were retired",
        "dotdiw",
        '                set(row.get("retiredNeeds") or ())\n',
        "                set(needs)\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_managed_close_accepts_housekeeping_of_a_finished_run",
        ],
    ),
    (
        "beads forgets the actor requested for the parent-child edge",
        "dotdiw",
        '            nativeActor=given.get("actor"),\n',
        "            nativeActor=None,\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_help_and_surplus_arguments_leave_native_edges_untouched",
        ],
    ),
    (
        "beads loses the close receipt when successor readiness fails",
        "dotdiw",
        '        and response.get("closedRefs")\n        and response.get("output")\n',
        '        and False\n        and response.get("output")\n',
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_close_cli_emits_the_receipt_once_when_successor_read_fails",
        ],
    ),
    (
        "beads certifies a run with a missing recorded member",
        "dotdiw",
        "        if inventory_problem:\n            holds.setdefault(key, missing_inventory.get(key, inventory_problem))\n",
        "        if False:\n            holds.setdefault(key, missing_inventory.get(key, inventory_problem))\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_deleted_unfinished_member_holds_formula_completion",
        ],
    ),
    (
        "beads changes a parent edge after the endpoint was replaced",
        "dotdiw",
        '        not beads_native_revision(request["endpoints"][key])\n        or not beads_write_matches(request["endpoints"][key], rows.get(key))',
        "        key not in rows",
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_edge_removal_preserves_a_replacement_attachment",
        ],
    ),
    (
        "jira omits an ordinary flat member's native identity",
        "trackers/jira.py",
        '                    memberId=native_steps[s["id"]],\n',
        "",
        ["test_jira.py", "JiraFormulaChoices.test_renamed_ordinary_members_keep_their_native_role"],
    ),
    (
        "beads starts a migrated copy before closing its sign-off child",
        "dotdiw",
        "                        *approval_children.get(ident, ()),\n",
        "",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_migration_restores_closed_prerequisites_before_started_work",
        ],
    ),
    (
        "beads parent-child dependency edits leave an earlier choice basis valid",
        "dotdiw",
        '                    "revisions": {key: os.urandom(16).hex() for key in targets},\n',
        '                    "revisions": {},\n',
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_dependency_parent_edges_retire_issued_choice_bases_without_a_vote",
        ],
    ),
    (
        "beads continuation certifies a closed formula root without its members",
        "dotdiw",
        "        finished = beads_formula_complete(root, aggregate)\n",
        "        finished = True\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_poured_continuation_checks_open_members_after_native_root_close",
        ],
    ),
    (
        "beads standalone continuation drops read-only suggestions",
        "dotdiw",
        '            if suggestion\n            else native.rstrip("\\n") or json.dumps(closed)\n',
        '            if False\n            else native.rstrip("\\n") or json.dumps(closed)\n',
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_standalone_continue_preserves_the_unblocked_suggestions",
        ],
    ),
    (
        "beads removes a prerequisite after its identity changed",
        "dotdiw",
        '                    expected_need = (request.get("writeNeeds") or {}).get(needed)\n',
        "                    expected_need = beads_row_identity(rows.get(needed) or {})\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_checked_start_preserves_a_replacement_prerequisite",
        ],
    ),
    (
        "beads does not advance choice evidence at a native relationship change",
        "dotdiw",
        "                    if targets_to_revise := beads_choice_attachment_targets(every, implicated):",
        "                    if False:",
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_approval_attachment_round_trip_retires_an_unused_basis",
        ],
    ),
    (
        "beads quick capture allocates before checking choice repair",
        "dotdiw",
        "        if native_update or native_edge or native_capture:\n",
        "        if native_update or native_edge:\n",
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_cli_noop_and_quick_capture_use_choice_repair_preflight",
        ],
    ),
    (
        "beads forwards a choice revision for an unchanged title",
        "dotdiw",
        "            if native_update and not changing:\n",
        "            if False:\n",
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_cli_noop_and_quick_capture_use_choice_repair_preflight",
        ],
    ),
    (
        "a move ignores an open prerequisite when restoring started work",
        "dotdiw",
        "                            unrestorable_need = inherited or closing_choice_blocker(\n",
        "                            unrestorable_need = inherited or (lambda *args, **kwargs: None)(\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_migration_refuses_blocked_started_work_before_allocation",
        ],
    ),
    (
        "beads intersects two different scoped ready observations",
        "dotdiw",
        "        qualified = confirmed\n",
        "        qualified = {key: row for key, row in confirmed.items() if key in qualified}\n        break\n",
        [
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_scoped_ready_retries_when_native_qualification_changes",
        ],
    ),
    (
        "beads trusts a closed native molecule without checking its members",
        "dotdiw",
        "    if verified and native_molecule:\n",
        "    if verified and native_molecule and not finished:\n",
        [
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_native_molecule_continuation_preserves_its_shape",
        ],
    ),
    (
        "beads discovers successors outside the verified native molecule",
        "dotdiw",
        '        native_parent = scoped.get("parent")\n',
        "        native_parent = None\n",
        [
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_native_molecule_continuation_preserves_its_shape",
        ],
    ),
    (
        "beads refuses safe read-only suggestions after close",
        "dotdiw",
        "            if pours or auto_claim:\n",
        "            if pours or auto_claim or suggest:\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_checked_close_suggests_only_newly_unblocked_work",
        ],
    ),
    (
        "jira opens a scoped call's inactive branches before classifying its links",
        "trackers/jira.py",
        '            [] if item.get("calls") and (required_only or item["id"] == run) else item["needs"]\n',
        '            [] if required_only and item.get("calls") else item["needs"]\n',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_direct_call_skips_its_restricted_inactive_alternative",
        ],
    ),
    (
        "jira omits native call member identities for an ordinary pour",
        "trackers/jira.py",
        "            held.update(memberId=targets[named(step)].native_id, published=True)\n",
        "            if stage_picks:\n                held.update(memberId=targets[named(step)].native_id, published=True)\n",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_direct_call_skips_its_restricted_inactive_alternative",
        ],
    ),
    (
        "jira omits the native identity of a top-level caller",
        "trackers/jira.py",
        "            held.update(memberId=targets[named(step)].native_id, published=True)\n",
        '            if stage_picks or step.get("within"):\n'
        "                held.update(memberId=targets[named(step)].native_id, published=True)\n",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_renamed_top_level_caller_still_resolves_its_complete_run",
        ],
    ),
    (
        "a move starts the copy before restoring its prerequisite closure",
        "dotdiw",
        '                    if want == "in_progress" and item["id"] in waiting_on_closes:\n',
        "                    if False:\n",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_migration_restores_closed_prerequisites_before_started_work",
        ],
    ),
    (
        "Jira releases a copy before restoring the migration closure it relies on",
        "dotdiw",
        "                if native_settlement and ident not in repairs and ident in waiting_on_closes\n",
        "                if False\n",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_close_the_target_refuses_is_one_whose_blockers_can_be_closed",
        ),
    ),
    (
        "beads ignores choice prerequisites when attaching an ordinary approval",
        "dotdiw",
        "    affected = set(scopes.values())",
        '    affected = {key for field, key in scopes.items() if field != "parent"}',
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_native_approval_attachment_cannot_restore_the_old_choice",
        ],
    ),
    (
        "beads skips the checked revision of a proposed parent",
        "dotdiw",
        '                    expected = request.get("writeParent")',
        "                    expected = rows.get(target_parent)",
        [
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_checked_compound_start_keeps_the_proposed_parent_incarnation",
        ],
    ),
    (
        "beads migration allocates despite an unsupported source status",
        "dotdiw",
        '                    if status_check["status"] != "completed":',
        "                    if False:",
        [
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_migration_preflights_status_before_allocating_any_copy",
        ],
    ),
    (
        "beads parent-filtered ready lists only direct children through the list spelling",
        "dotdiw",
        '            descendants="ready-under" in extras,',
        '            descendants=verb == "ready" and "ready-under" in extras,',
        [
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_native_readiness_options_keep_their_scope_and_boolean",
        ],
    ),
    (
        "beads exempts explicit suggestions when automatic continuation is disabled",
        "dotdiw",
        '            options.get("suggest-next") is True\n            or options.get("claim-next") is True',
        '            (options.get("suggest-next") is True and options.get("no-auto") is not True)\n'
        '            or options.get("claim-next") is True',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_close_takes_no_next_item_while_a_pour_is_held",
        ],
    ),
    (
        "a scoped ready response bypasses the typed tracker door",
        "dotdiw",
        '        if extra == "ready-under":\n            hold_tracker_response("operation.ready-items", name, response)',
        '        if False:\n            hold_tracker_response("operation.ready-items", name, response)',
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_scoped_ready_uses_the_typed_ready_response"],
    ),
    (
        "beads close discards an unreadable sign-off with a recorded parent",
        "dotdiw",
        '                        unconfirmedParent=omitted[key].get("parent"),',
        "                        unconfirmedParent=None,",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_unreadable_native_signoff_holds_forced_close",
        ),
    ),
    (
        "beads choice repair writes after the target identity changes",
        "dotdiw",
        '    code, out, _ = beads_quiet(["update", ident, "--json", *flags, stamp, *guard], root)',
        '    code, out, _ = beads_quiet(["update", ident, "--json", *flags, stamp], root)',
        (
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_choice_repair_never_reopens_a_replacement_root",
        ),
    ),
    (
        "beads sends an unguarded status-only update",
        "dotdiw",
        "    if status_change and not checked_writer:",
        "    if False:",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_status_changes_require_the_checked_writer",
        ),
    ),
    (
        "beads forwards continuation for multiple close targets",
        "dotdiw",
        "            and len(closing_words) != 1\n",
        "            and len(closing_words) == 0\n",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_continue_validates_target_count_and_returns_native_json",
        ),
    ),
    (
        "beads runs relationship edits before checking compound-write support",
        "dotdiw",
        '        if flags or "-s" in batch_fields:',
        "        if False:",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_compound_edits_probe_revision_guard_before_removing_needs",
        ),
    ),
    (
        "beads certifies a deleted allocation from its create receipt",
        "dotdiw",
        "    item, revision_error = beads_record_here(receipt, root, confirm_write=True)",
        "    item, revision_error = beads_record_here(receipt, root)",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_create_receipt_preserves_allocation_when_exact_issue_disappears",
        ),
    ),
    (
        "beads forwards continuation as a bare native close array",
        "dotdiw",
        '                    out["output"] = rendered',
        "                    pass",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_continue_validates_target_count_and_returns_native_json",
        ),
    ),
    (
        "beads treats an explicit false all switch as true",
        "dotdiw",
        '                scope="all" if listing_all else "open",',
        '                scope="all" if "--all" in flags else "open",',
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_list_switch_values_agree_across_forwarding_modes",
        ),
    ),
    (
        "beads mixes an old ready snapshot with new ancestry",
        "dotdiw",
        '            answer = invoke_extra("ready-under", dict(common, parent=parent))',
        '            answer = invoke_tracker("operation.ready-items", dict(common))\n'
        '            listed = invoke_tracker("operation.list-items", dict(common, scope="all"))\n'
        '            parents = {parent} | {row["id"] for row in listed["items"] if row.get("parent") == parent}\n'
        '            answer["items"] = [row for row in answer["items"] if row.get("parent") in parents]',
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_filtered_ready_never_combines_old_eligibility_with_new_ancestry",
        ),
    ),
    (
        "beads omits incoming attachments found only by the native query",
        "dotdiw",
        "            if row is not None:\n                rows.append(row)\n                listed.add(key)",
        "            if row is not None and member:\n                rows.append(row)\n                listed.add(key)",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_omitted_native_attachment_changes_the_run_etag_and_migrates",
        ),
    ),
    (
        "beads adopts later relationships as its batch acknowledgement",
        "dotdiw",
        "        if not after or not beads_write_matches(written, after.get(ident)):\n"
        "            return beads_unconfirmed_write(UpdateItemResponse, ident, written)",
        "        if not after or ident not in after:\n"
        "            return beads_unconfirmed_write(UpdateItemResponse, ident, written)\n"
        "        written = after[ident]",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_relationship_batch_preserves_a_later_native_edit",
        ),
    ),
    (
        "beads certifies a write after its issue disappears from inventory",
        "dotdiw",
        '    if confirm_write or (item["id"] in relevant and "revision" not in row):',
        '    if item["id"] in relevant and "revision" not in row:',
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_final_write_receipt_preserves_acknowledged_fields",
        ),
    ),
    (
        "beads structured readiness treats a native boolean as an ordinary list",
        "dotdiw",
        '        (native_readiness.get("options") or {}).get("ready") is True',
        '        flags.get("--ready") in (True, "true")',
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_native_readiness_options_keep_their_scope_and_boolean",
        ),
    ),
    (
        "beads parent readiness stops before the grandchildren",
        "dotdiw",
        "    reached.remove(parent)\n    return reached",
        "    return set(children.get(parent, ()))",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_native_readiness_options_keep_their_scope_and_boolean",
        ),
    ),
    (
        "beads claim fails after committing when its native list omitted an unrelated item",
        "dotdiw",
        "    return beads_write_receipt(answer, written, root, repair=repair, repair_only=not flags)",
        '    listing = beads_listing({"root": root, "scope": "all"})\n'
        '    if listing["status"] != "completed":\n'
        '        return failed_as(RecordValuesResponse, "adapter-failed", listing["summary"])\n'
        "    return beads_write_receipt(answer, written, root, repair=repair, repair_only=not flags)",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_missing_inventory_member_withholds_the_root_item_etag",
        ),
    ),
    (
        "beads refuses closing when automatic continuation is disabled",
        "dotdiw",
        '            or (options.get("continue") is True and not show_only)',
        '            or options.get("continue") is True',
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_continue_without_auto_closes_without_claiming",
        ),
    ),
    (
        "beads leaves omitted native prerequisites out of its inventory",
        "dotdiw",
        "    pending = list(rows)\n    tried = set(listed)\n",
        "    pending = []\n    tried = set(listed)\n",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_omitted_parent_never_releases_dependent_work",
        ),
    ),
    (
        "beads treats an unreadable native parent as absent",
        "dotdiw",
        '        if (parent := required.get("parent")) and parent not in snapshot.every:',
        '        if (parent := required.get("parent")) and False:',
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_omitted_parent_never_releases_dependent_work",
        ),
    ),
    (
        "beads checks the former parent of a CLI update target",
        "dotdiw",
        "        proposed = {**records, **{ident: dict(records[ident], parent=parent) for ident in targets}}",
        "        proposed = records",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_cli_update_checks_proposed_parent_for_the_entire_batch",
        ),
    ),
    (
        "beads native next claim bypasses inherited membership",
        "dotdiw",
        "        if takes_the_next and (\n"
        '            options.get("claim-next") or (options.get("continue") and not show_only)\n'
        "        ):",
        "        if False:",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_filtered_ready_and_automatic_claim_keep_the_inherited_hold",
        ),
    ),
    (
        "beads a write receipt can certify another issue",
        "dotdiw",
        '    if not current or written.get("id") != current.get("id"):\n        return False\n    identity = beads_row_identity(written)',
        "    if current:\n        return True\n    if not current:\n        return False\n    identity = beads_row_identity(written)",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_write_receipt_does_not_certify_a_replacement",
        ),
    ),
    (
        "beads builds a separate admission graph per CLI target",
        "dotdiw",
        "        if snapshot is not None and (disputed := membership_blocker(ident, snapshot.every)):",
        "        if snapshot is not None and (disputed := membership_blocker(ident, proposed)):",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_cli_batch_builds_at_most_one_membership_snapshot",
        ),
    ),
    (
        "beads ordinary admission ignores inherited disputed prerequisites",
        "dotdiw",
        "        todo.extend(snapshot.inputs(required))\n",
        "        todo.extend(applicable_needs(required))\n",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_child_inherits_a_disputed_closed_prerequisite",
        ),
    ),
    (
        "migration discards a source membership hold with no run address",
        "dotdiw",
        '                if item.get("unverifiedMembership") or member.get("unverifiedMembership"):',
        "                if False:",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_migration_refuses_a_source_hold_without_a_run_address",
        ),
    ),
    (
        "beads a disputed call holds decisions requiring only its verified sibling",
        "dotdiw",
        "        for ancestor in (item, *self.native_ancestors(item)):\n"
        "            if held := staged_pick_owner(ancestor, self.every):",
        "        for ancestor in (item, *self.native_ancestors(item)):\n"
        '            if ancestor.get("unverifiedMembership"):\n'
        '                return str(ancestor["id"])\n'
        "            if held := staged_pick_owner(ancestor, self.every):",
        (
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_disputed_call_holds_the_whole_run_and_releases_the_intact_sibling",
        ),
    ),
    (
        "beads exact item tokens trust an incomplete inventory",
        "dotdiw",
        "    if verify_membership and (missing := beads_left_out(rows, root, reconcile=True)):",
        "    if False:",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_missing_inventory_member_withholds_the_root_item_etag",
        ),
    ),
    (
        "beads write receipts skip the public membership projection",
        "dotdiw",
        "        item, unavailable = beads_record_here(witness, root, confirm_write=True)\n",
        "        item, unavailable = beads_record(witness), None\n",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_write_receipts_project_disputed_membership_and_current_etags",
        ),
    ),
    (
        "beads close recovery stamps an item whose native revision is unavailable",
        "dotdiw",
        "        if unavailable or beads_native_revision(raw) is None:\n",
        "        if unavailable:\n",
        (
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_failed_managed_choice_repair_reconciles_the_requested_item",
        ),
    ),
    (
        "beads drops disputed prerequisites from the checked graph",
        "dotdiw",
        "        every[key] = beads_public_member(every[key], scopes, holds)\n",
        "        pass\n",
        (
            "test_dotdiw.py",
            "BeadsInlinePickReview.test_disputed_closed_requirement_holds_pick_and_consumer",
        ),
    ),
    (
        "beads closes an ordinary consumer of a disputed prerequisite",
        "dotdiw",
        "        for key in ids:\n            if member := membership_blocker(key, every):\n"
        "                return beads_unverified_close(member, key)\n        return None\n",
        "        return None\n",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_disputed_closed_requirement_holds_an_independent_consumer",
        ),
    ),
    (
        "beads exact read omits a disputed membership hold",
        "dotdiw",
        '        "item": beads_public_member(beads_record(rows[0], revisions=relevant), scopes, holds),',
        '        "item": beads_record(rows[0], revisions=relevant),',
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_ordinary_membership_disagreement_holds_admission",
        ),
    ),
    (
        "beads filtered reads omit disputed membership holds",
        "dotdiw",
        "            beads_public_member(item, scope_states, membership_holds, scoped=run is not None)",
        "            beads_public_member(item, scope_states, membership_holds if not parent else {}, scoped=run is not None)",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_ordinary_membership_disagreement_holds_admission",
        ),
    ),
    (
        "migration attributes retired nested evidence to a replacement caller",
        "dotdiw",
        '                if (item.get("within") or member.get("within")) and any(\n',
        "                if False and any(\n",
        (
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_migration_cannot_attribute_an_old_claim_to_a_replacement_caller",
        ),
    ),
    (
        "beads repairs choices without the verified pick evidence",
        "dotdiw",
        '                checked["pickEvidenceRevisions"],\n'
        "                require_revisions=True,\n"
        "            ).every\n",
        '                checked["pickEvidenceRevisions"],\n'
        "                require_revisions=True,\n"
        "            ).every\n"
        "            every = dict(every)\n",
        (
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_public_pour_sets_the_pick_capability_and_keeps_choice_separate",
        ),
    ),
    (
        "beads loses the known blocker on an unactivated report",
        "dotdiw",
        '                    action, detail = "pick-waiting", ""\n',
        '                    action, detail = "adapter-failed", detail\n',
        (
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_interrupted_pass_resumes_from_the_same_report",
        ),
    ),
    (
        "beads asks the checked writer to close an unmanaged staged issue",
        "dotdiw",
        "    binary = beads_pick_companion()\n    if beads_managed_commands(root) or beads_checked_close(root):\n        if not binary:\n            return failed_as(\n                CloseItemResponse,",
        "    binary = beads_pick_companion()\n    if True:\n        if not binary:\n            return failed_as(\n                CloseItemResponse,",
        (
            "test_dotdiw.py",
            "BeadsStagedPickRuns.test_a_native_report_is_recoverable_while_every_managed_path_holds_the_run",
        ),
    ),
    (
        "jira treats a published retired choice as an unpublished stage",
        "trackers/jira.py",
        "admitted_history = admitted_writes(props, include_retired=True)",
        "admitted_history = admitted_writes(props)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_deferred_observation_retires_the_other_homes_old_vote",
        ),
    ),
    (
        "jira starts an ordinary branch without its choice",
        "trackers/jira.py",
        "                    if check_branches and (blocker := choice_blocker(every[key], every)):\n"
        "                        return blocker\n",
        "",
        (
            "test_jira.py",
            "JiraPublicPickSafety.test_ordinary_choice_branch_requires_current_selection_to_start",
        ),
    ),
    (
        "jira returns the aggregate in place of the requested step after a lost reply",
        "trackers/jira.py",
        "    except (UnconfirmedTransition, UnverifiedPickWork) as e:\n",
        "    except UnconfirmedTransition as e:\n"
        "        return e.response(closing=True)\n"
        "    except UnverifiedPickWork as e:\n",
        (
            "test_jira.py",
            "JiraPublicPickSafety.test_lost_aggregate_transition_reply_keeps_the_requested_step",
        ),
    ),
    (
        "jira drops an observed status that differs from the requested close",
        "trackers/jira.py",
        "    blocker = None\n"
        "    try:\n"
        "        blocker = pick_work_blocker(observations.checkout, target.project, current, closing=closing)\n",
        '    if closing and record(current)["status"] != "closed":\n'
        "        return None\n"
        "    blocker = None\n"
        "    try:\n"
        "        blocker = pick_work_blocker(observations.checkout, target.project, current, closing=closing)\n",
        (
            "test_jira.py",
            "JiraPublicPickSafety.test_lost_transition_reply_reports_an_observed_different_status",
        ),
    ),
    (
        "jira accepts a terminal pick from history without verified coverage",
        "trackers/jira.py",
        'if result != "undetermined" and not PICK_COMPLETE_RELATIONSHIP_HISTORY:',
        "if False:",
        (
            "test_jira.py",
            "JiraPublicPickSafety.test_unindexed_relationship_history_holds_both_terminal_reports",
        ),
    ),
    (
        "jira omits the unverified history marker from old terminal receipts",
        "trackers/jira.py",
        "    if not PICK_COMPLETE_RELATIONSHIP_HISTORY and (reports or winning_filter):\n"
        '        root["pickHistoryUnverified"] = True\n',
        "",
        (
            "test_jira.py",
            "JiraPublicPickSafety.test_old_terminal_receipts_stay_unverified_after_restart",
        ),
    ),
    (
        "jira reports a transition error without reading the saved status",
        "trackers/jira.py",
        "if failure.status not in (0, 408) and failure.status < 500:",
        "if True:",
        (
            "test_jira.py",
            "JiraPublicPickSafety.test_transition_reply_loss_reports_the_native_status",
        ),
    ),
    (
        "jira approval omits the decision that excluded required native work",
        "trackers/jira.py",
        "        exclusions=bases,\n",
        "",
        (
            "test_jira.py",
            "JiraPickV5Refusal.test_excluded_native_signoffs_require_a_current_decision",
        ),
    ),
    (
        "the public approval evaluator omits the decision that excluded native work",
        "dotdiw",
        "        exclusions=bases,\n",
        "",
        (
            "test_dotdiw.py",
            "ApprovalReachability.test_only_reachable_decisions_affect_the_approval_with_each_branch_state",
        ),
    ),
    (
        "jira keeps an exclusion but omits its revision after a child becomes unreadable",
        "trackers/jira.py",
        '                        records[parent]["childRevision"] = hashlib.sha256(',
        '                        records[parent]["unusedRevision"] = hashlib.sha256(',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_hidden_inactive_native_child_preserves_the_receiving_choice",
        ),
    ),
    (
        "an inline pick pass releases work before the task closes",
        "dotdiw",
        '            state = "passed" if closed else "pending"',
        '            state = "passed"',
        (
            "test_dotdiw.py",
            "LocalPickRuns.test_a_durable_report_alone_does_not_offer_or_start_later_work",
        ),
    ),
    (
        "a Jira inline pick pour publishes inventory as a property-only issue edit",
        "trackers/jira.py",
        '            call("PUT", root_target.path("properties", PICK_INVENTORY), pick_inventory)',
        '            call("PUT", root_target.path(), {"properties": [{"key": PICK_INVENTORY, "value": pick_inventory}]})',
        ("test_jira.py", "JiraPickReleaseRestart.test_release_in_http_fixture"),
    ),
    (
        "a Jira inline pick activates without its guard receipt",
        "trackers/jira.py",
        "        and (not confirm_receipt or props.get(PICK_ACTIVATION) == expected)",
        "",
        (
            "test_jira.py",
            "JiraPickPropertyArbitration.test_failed_guard_receipt_leaves_the_activated_inventory_held",
        ),
    ),
    (
        "a confirmed replacement hides a different generation reusing its former key",
        "trackers/jira.py",
        "    return roles, obsolete - current.keys()",
        "    return roles, (obsolete - current.keys()) | replaced.keys()",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_replacement_generations_with_colliding_keys_each_invalidate_the_run_etag",
        ),
    ),
    (
        "a live replacement is looked up by its former key",
        "trackers/jira.py",
        '    """A retired spelling can still name a live obligation under its native identity."""\n    issue = read_issue(native)',
        '    """A retired spelling can still name a live obligation under its native identity."""\n    issue = read_issue(former)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_renamed_live_replacement_lists_with_its_restored_predecessor",
        ),
    ),
    (
        "a later task appears as a published call",
        "dotdiw",
        '        if kid.get("calls") and kid["id"] in evidence_sources:',
        '        if kid.get("calls"):',
        (
            "test_dotdiw.py",
            "FormulaChoices.test_disagreeing_step_values_leave_only_their_scoped_slot_open",
        ),
    ),
    (
        "a choice request retargets the display key after identity was verified",
        "dotdiw",
        '            address = shown.get("nativeId") or shown["item"]["id"]',
        '            address = shown["item"]["id"]',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_choice_basis_and_dispatch_identify_the_native_owner",
        ),
    ),
    (
        "a full run listing looks for a restored member at its former key",
        "trackers/jira.py",
        '        native = role.get("memberId")\n        if marker.get("memberId", native) != native:',
        '        native = marker.get("memberId")\n        if marker.get("memberId", native) != native:',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_restored_member_keeps_its_native_identity_after_a_rename",
        ),
    ),
    (
        "a poured nested member remembers only its caller's display key",
        "trackers/jira.py",
        '                own["callerId"] = caller.native_id\n',
        "",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_poured_member_keeps_its_native_caller_through_key_reuse",
        ),
    ),
    (
        "migration settles a replacement without confirming its predecessor was retired",
        "trackers/jira.py",
        '                for former in request.get("replacesDeletedIds") or []:\n                    marker = owner["properties"].get(REPLACED_MEMBER + former) or {}',
        '                for former in ():\n                    marker = owner["properties"].get(REPLACED_MEMBER + former) or {}',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_replacement_retires_the_renamed_members_preceding_role",
        ),
    ),
    (
        "migration accepts a different allocation with the required approval key",
        "dotdiw",
        'if n in ids and copy_address(n) not in graph["needs"]',
        'if n in ids and ids[n] not in graph["needs"].values()',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_reused_approval_key_cannot_settle_ship",
        ),
    ),
    (
        "migration keeps the wrong parent under a reused key",
        "dotdiw",
        'if graph["parent"] != copy_address(item["parent"]):',
        'if copy.get("parent") != above:',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_reused_parent_key_does_not_preserve_an_unrelated_parent",
        ),
    ),
    (
        "migration settles a copy without confirming its native graph",
        "dotdiw",
        "                    if native_ids.get(ident):\n                        graph = relationship_graph",
        "                    if False:\n                        graph = relationship_graph",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_copy_stays_held_if_its_acknowledged_edge_is_gone_before_settlement",
        ),
    ),
    (
        "a member retry authenticates its participants by display key",
        "trackers/jira.py",
        "address = saved.get(participant) if resumed_issue is not None else supplied",
        "address = supplied",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_replaying_member_create_authenticates_the_original_owner",
        ),
    ),
    (
        "a fresh member read ignores its recorded caller identity",
        "trackers/jira.py",
        '        if caller_id:\n            item["within"] = caller_id',
        '        if False:\n            item["within"] = caller_id',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_fresh_show_names_the_member_caller_on_its_native_link",
        ),
    ),
    (
        "migration forgets the native identity of its deleted member",
        "dotdiw",
        "previous_ids[ids[ident]] = native_ids[ident]",
        "pass",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_replacement_retires_the_renamed_members_preceding_role",
        ),
    ),
    (
        "a recovered member ignores its original recorded role",
        "trackers/jira.py",
        "if previous_id == allocated:",
        "if False:",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_resuming_a_renamed_member_cannot_certify_an_obsolete_role",
        ),
    ),
    (
        "a recovered key displaces another source without resolving its allocation",
        "dotdiw",
        "for other in sources_by_key.get(key, set()):",
        "for other in ():",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_recovered_parent_identity_with_earlier_source_id",
        ),
    ),
    (
        "a historical collision can make distinct allocations share a key at restart",
        "dotdiw",
        "for display, sources in duplicates:",
        "for display, sources in []:",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_restart_repairs_ambiguous_parent_keys_from_the_previous_journal",
        ),
    ),
    (
        "a migrated copy is settled when its displaced identity cannot be read",
        "dotdiw",
        "if failure := bind_copy(source_id, copy_key, allocated):",
        "if False:",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_source_gone_keeps_the_hold_until_the_other_allocation_can_be_identified",
        ),
    ),
    (
        "a created member reports the obsolete run in its receipt",
        "trackers/jira.py",
        '                item=shown_record(request.get("root"), allocation["project"], current),',
        '                item=dict(public_record(current), run=request["run"]),',
        ("test_jira.py", "AStoppedMoveHoldsWhatItMade.test_created_membership_after_owner_rename"),
    ),
    (
        "a created member is certified without its recorded role on the owner",
        "trackers/jira.py",
        'not isinstance(role, dict)\n                    or role.get("memberId") != allocation["id"]\n                    or not verified_run(current, owner["key"], role, owner)',
        "False",
        ("test_jira.py", "AStoppedMoveHoldsWhatItMade.test_created_membership_after_member_rename"),
    ),
    (
        "a created member accepts the former key of its native caller",
        "trackers/jira.py",
        'if metadata.get("within") != caller["key"] or not blocking_link_ids(',
        "if not blocking_link_ids(",
        ("test_jira.py", "AStoppedMoveHoldsWhatItMade.test_created_membership_after_caller_rename"),
    ),
    (
        "a crossed publication reports a changed basis before its stages settle",
        "trackers/jira.py",
        "if progress in observed_stages:",
        "if True:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_peer_publishing_during_both_confirmation_reads_settles_opposing_votes",
        ),
    ),
    (
        "a native hold treats a reused display key as the ready candidate",
        "dotdiw",
        '                    if not stopped.can_check(shown, beads=adapter is BEADS) or (\n                        native is not None\n                        and current != native\n                        or native is None\n                        and current is not None\n                        and current not in (item["id"], item.get("allocationIdentity"))\n                    ):\n',
        "                    if not stopped.can_check(shown, beads=adapter is BEADS) or (\n                        native is not None and current != native\n                    ):\n",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_ready_cannot_infer_an_unbound_rows_identity_from_identical_fields",
        ),
    ),
    (
        "deletion recovery forgets a pending issue that Jira can show again",
        "dotdiw",
        'if ident in absent_allocations and there["status"] == "completed":',
        "if False:",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_deletion_retry_preserves_a_renamed_allocation_that_becomes_readable",
        ),
    ),
    # Both the admission callback and the scoped write address check the project.
    (
        "Jira continues a multipart claim after the step leaves the project",
        "trackers/jira.py",
        "        if authorize is not None:\n            authorize()\n"
        "        name = write_name(properties)\n"
        '        body: dict[str, Any] = {"values": part, "workBasis": True}\n'
        "        if group is not None:\n"
        "            body.update(group=group, part=n, of=len(writes))\n"
        "        properties[name] = body\n"
        '        call("PUT", target.path("properties", name), body)',
        "        name = write_name(properties)\n"
        '        body: dict[str, Any] = {"values": part, "workBasis": True}\n'
        "        if group is not None:\n"
        "            body.update(group=group, part=n, of=len(writes))\n"
        "        properties[name] = body\n"
        '        call("PUT", of(target.native_id, "properties", name), body)',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_scoped_claim_writes_stop_after_the_issue_moves_projects",
        ),
    ),
    (
        "a created member succeeds after its owner leaves the project",
        "trackers/jira.py",
        'owner = IssueTarget.from_issue(run_root, allocation["project"]).read()',
        'owner = fetch(run_root["id"]) or run_root',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_create_confirms_its_run_owner_after_the_member_is_initialized",
        ),
    ),
    (
        "a filtered ready answer retains identities of withheld work",
        "dotdiw",
        'answer["nativeIds"] = kept_native_ids',
        'answer["nativeIds"] = native_ids',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_ready_keeps_the_identity_of_the_row_that_was_eligible",
        ),
    ),
    (
        "a partial create returns a key now held by another issue",
        "trackers/jira.py",
        'madeId=IssueTarget.from_issue(allocation, allocation["project"]).receipt_id()',
        "madeId=key",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_failed_create_receipt_resolves_to_the_issue_jira_allocated",
        ),
    ),
    (
        "a guarded pour releases its guard after a member key has changed",
        "trackers/jira.py",
        "            before_transition=confirm,\n",
        "            before_transition=None,\n",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_guard_release_keeps_the_allocated_steps_identity_through_its_transition",
        ),
    ),
    (
        "pending migration recovery looks up a vacant key",
        "dotdiw",
        "address = native_ids.get(source)",
        "address = None",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_allocated_retry_recovers_after_its_display_key_becomes_vacant",
        ),
    ),
    (
        "an explicitly deleted allocation still demands a receipt",
        "dotdiw",
        "gone_allocations -= absent_allocations",
        "gone_allocations -= set()",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_allocated_retry_honors_both_confirmed_deletions",
        ),
    ),
    (
        "a migration omits the dependency on a copy explicitly removed at both ends from its report",
        "dotdiw",
        "recovered_allocations = gone_allocations & ids.keys()",
        "recovered_allocations = ids.keys()",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_archived_need_whose_copy_was_deleted_is_left_out_once_both_are_said",
        ),
    ),
    (
        "a claim reuses the issue key after checking a migration hold",
        "dotdiw",
        'address = shown.get("nativeId") or str(item["id"])',
        'address = str(item["id"])',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_claim_after_a_hold_check_writes_to_the_verified_native_item",
        ),
    ),
    (
        "a confirmed native allocation skips authentication of its source",
        "dotdiw",
        'query["allocationNativeId"] = addr',
        'query = {"id": addr}',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_source_gone_with_a_known_id_authenticates_the_original_receipt",
        ),
    ),
    (
        "a poured dependency trusts an incomplete endpoint projection",
        "trackers/jira.py",
        'and (endpoint := native_prerequisite(waiting_issue, link))["id"]',
        'and (endpoint := link["inwardIssue"]).get("id")',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_pours_confirm_key_only_links_from_the_native_detail",
        ),
    ),
    (
        "partial pour reuses the unverified allocation key",
        "trackers/jira.py",
        'return str(self.read()["key"])',
        "return self.key",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_partial_pours_name_the_original_step_after_key_reuse",
        ),
    ),
    (
        "jira creates a claimed child without confirming the native parent project",
        "trackers/jira.py",
        "target = IssueTarget(key, allocated, project, parent_id)",
        "target = IssueTarget(key, allocated, project)",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_create_checks_parent_project_before_writing_claim",
        ),
    ),
    (
        "missing source refuses its verified allocation",
        "dotdiw",
        "unresolved = set(pending_allocations) - in_listing - gone_allocations",
        "unresolved = set(pending_allocations) - in_listing",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_source_gone_settles_only_verified_allocation",
        ),
    ),
    (
        "a known allocation drops its token before claims are initialized",
        "dotdiw",
        '                        not made.get("nativeId")\n                        and not payload.get("resumeAllocation")',
        '                        made.get("nativeId") or not payload.get("resumeAllocation")',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_retry_initializes_known_allocation_after_claim_refusal",
        ),
    ),
    (
        "a failed connection submits the allocation marker",
        "trackers/jira.py",
        "            super().connect()\n            dispatch()\n\n    class ConnectedHTTPS",
        "            dispatch()\n            super().connect()\n\n    class ConnectedHTTPS",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_retry_after_connection_refusal_before_sending_create",
        ),
    ),
    (
        "ready misses an opaque allocation ID",
        "dotdiw",
        'return any(kind != "key" for kind, _ in self)',
        'return any(kind == "token" or value.isdecimal() for kind, value in self)',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_ready_recognizes_opaque_native_ids",
        ),
    ),
    (
        "onward migration copies an allocation awaiting initialization",
        "dotdiw",
        "            if half:\n                source, _, again = half[min(half)]",
        "            if False:\n                source, _, again = half[min(half)]",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_onward_migration_waits_for_initialization_before_copying_values",
        ),
    ),
    (
        "migration settles recovered fields without comparing the copy",
        "dotdiw",
        'copies[item["id"]] = made["item"]',
        "pass",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_recovered_allocation_is_updated_to_current_source",
        ),
    ),
    (
        "a prepared allocation waits for a request never submitted",
        "dotdiw",
        'if recovering and (submission is None or submission["phase"] != "prepared"):',
        "if recovering:",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_interrupted_before_create_dispatch_can_retry_without_a_receipt",
        ),
    ),
    (
        "the stopped move ignores its pending allocation tokens",
        "dotdiw",
        'if isinstance(record.get("pendingAllocations"), dict):',
        "if False:",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_unacknowledged_issue_is_held_from_ready_and_close",
        ),
    ),
    (
        "a close with an inconclusive migration identity can run",
        "dotdiw",
        "            if not stopped.can_check(shown, beads=adapter is BEADS):\n",
        "            if False:\n",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_unconfirmed_identity_does_not_release_a_stopped_copy",
        ),
    ),
    (
        "a guarded pour attaches its member using a reassigned root key",
        "trackers/jira.py",
        'more: dict[str, Any] = {"parent": {"id": root_target.native_id}}',
        'more: dict[str, Any] = {"parent": {"key": root_target.key}}',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_flat_and_guarded_pours_bind_each_child_to_the_allocated_root",
        ),
    ),
    (
        "link preflight walks the waiters former key",
        "trackers/jira.py",
        "if reaches(checkout, project, prerequisite.native_id, waiter.native_id):",
        "if reaches(checkout, project, needs, ident):",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_dependency_checks_the_renamed_waiter_for_a_reverse_link",
        ),
    ),
    (
        "a missing native endpoint is treated as a different issue",
        "trackers/jira.py",
        'if native_prerequisite(issue, link, expected_site=expected_site)["id"] != native_id:',
        'if endpoint.get("id") != native_id:',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_link_retry_resolves_key_only_endpoint_before_posting",
        ),
    ),
    (
        "jira writes a new claim through its allocated key",
        "trackers/jira.py",
        'keep_values(target, values, dict(issue.get("properties") or {}))',
        'keep_values(IssueTarget(key, made["key"], project), values, {})',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_created_claim_and_result_follow_the_allocated_native_issue",
        ),
    ),
    (
        "jira publishes an added role at a reused owner key",
        "trackers/jira.py",
        'of(run_root["id"], "properties", name)',
        'of(run_root["key"], "properties", name)',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_member_and_run_marker_follow_the_verified_owner",
        ),
    ),
    (
        "jira marks a replacement issue as the new run owner",
        "trackers/jira.py",
        'of(owner["id"], "properties", PROPERTY)',
        'of(run_root["key"], "properties", PROPERTY)',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_member_and_run_marker_follow_the_verified_owner",
        ),
    ),
    (
        "migration retains new allocations only on disk",
        "dotdiw",
        "payload[field] = copy_address(source_ref)",
        "payload[field] = ids[source_ref]",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_first_migration_uses_its_new_parents_native_id",
        ),
    ),
    (
        "jira sends a dependency to the current holder of the checked prerequisite key",
        "trackers/jira.py",
        '"inwardIssue": {"id": prerequisite.native_id}',
        '"inwardIssue": {"key": needs}',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_resumed_dependency_uses_both_verified_native_ids",
        ),
    ),
    (
        "jira sends a dependency from the current holder of the checked waiter key",
        "trackers/jira.py",
        '"outwardIssue": {"id": waiter.native_id}',
        '"outwardIssue": {"key": ident}',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_resumed_dependency_uses_both_verified_native_ids",
        ),
    ),
    (
        "migration holds the allocation key after reassignment",
        "dotdiw",
        '("native", allocated)\n            if isinstance(allocated := bindings.get(source), str) and allocated\n            else ("key", str(key))',
        '("key", str(key))',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_stopped_close_hold_follows_the_allocated_issue",
        ),
    ),
    (
        "jira posts a repeat close reason under an obsolete child query",
        "trackers/jira.py",
        'checked["key"] != current["key"]\n        or any(',
        "any(",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_repeat_close_checks_the_renamed_targets_children_before_commenting",
        ),
    ),
    (
        "migration preflight reads every settled copy during a deletion",
        "dotdiw",
        "if replacing:\n                # A lost prerequisite",
        "if replacing:\n                referenced.update(ids)\n                # Restoring",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_deleted_copy_recovery_ignores_an_independent_private_copy",
        ),
    ),
    (
        "jira repeats an uncertain migration create before its receipt is visible",
        "trackers/jira.py",
        "                resumed_issue = submitted_allocation(",
        '                call("POST", "/rest/api/3/issue", {"fields": {"project": {"key": project}, "summary": request["title"], "issuetype": {"name": "Task"}}})\n                resumed_issue = submitted_allocation(',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_lost_create_reply_recovers_the_original_allocation_after_search_catches_up",
        ),
    ),
    (
        "jira changes sites between allocation and confirmation",
        "trackers/jira.py",
        "return cfg\n\n\ndef configured_site",
        "return configured_site()\n\n\ndef configured_site",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_create_keeps_its_allocating_site_through_claim_and_confirmation",
        ),
    ),
    (
        "migration creates a child under the current occupant of the mapped parent key",
        "trackers/jira.py",
        'fields["parent"] = {"id": parent_id} if parent_id else {"key": request["parent"]}',
        'fields["parent"] = {"key": request["parent"]}',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_resumed_migration_addresses_a_previously_mapped_parent_by_native_id",
        ),
    ),
    (
        "jira accepts a replacement choice for an unverified native signoff in a downstream run",
        "trackers/jira.py",
        "                        unverified_parents.add(parent)",
        "                        pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_readable_signoff_cannot_use_the_replacement_runs_choice",
        ),
    ),
    (
        "migration accepts the current occupant of a reused display key",
        "dotdiw",
        'if original == shown.get("nativeId"):',
        "if True:",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_resumed_migration_cannot_write_to_the_new_holder_of_a_mapped_key",
        ),
    ),
    (
        "migration drops the allocated issue ID from its durable receipt",
        "dotdiw",
        "native_ids[source] = native",
        "pass",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_changed_source_reason_with_an_open_child_preserves_the_copys_reason",
        ),
    ),
    (
        "jira borrows the displayed owner's choice for a readable signoff",
        "trackers/jira.py",
        "exact_roles[ident] = choices.excluded_member(fresh, now)",
        'exact_roles[ident] = choice_inactive(now, choices.owner(now["run"])[1])',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_readable_signoff_cannot_use_the_replacement_runs_choice",
        ),
    ),
    (
        "jira forgets the verified inactive role of an unavailable native child",
        "trackers/jira.py",
        "excluded_children[parent, key] = bases",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_hidden_inactive_native_child_preserves_the_receiving_choice",
        ),
    ),
    (
        "jira comments even after its last read finds changed close evidence",
        "trackers/jira.py",
        "if close_inputs_changed(checked, issue):",
        "if False:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_repeat_close_checks_a_new_dependency_before_recording_the_reason",
        ),
    ),
    (
        "migration insists a saved target reason equals a later source reason",
        "dotdiw",
        'and before_close["reason"] == observed.get("reason")',
        "and False",
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_changed_source_reason_with_an_open_child_preserves_the_copys_reason",
        ),
    ),
    (
        "jira prefers a prior acknowledged receipt when a child moves to the same destination twice",
        "trackers/jira.py",
        "outstanding = [m for m in moves if m.awaits_observation(observations)]",
        "outstanding = [m for m in ([old for old in moves if old.acknowledged] or moves) if m.awaits_observation(observations)]",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_prior_move_to_the_same_destination_cannot_release_a_submitted_move",
        ),
    ),
    (
        "jira lets an older observed parent release a submitted destination",
        "trackers/jira.py",
        "return (self.submitted or self.acknowledged) and (",
        "return self.acknowledged and (",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_submitted_move_holds_its_destination_for_an_existing_reader",
        ),
    ),
    (
        "jira reads the choice of a replacement under the move receipt's historical run key",
        "trackers/jira.py",
        "owner = reported_holder(member_parent(self.run_id))\n            return owner if owner and owner.issue_id == self.run_id else None",
        "return reported_holder(member_parent(self.run or self.run_id))",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_hidden_signoff_cannot_use_the_replacement_runs_choice",
        ),
    ),
    (
        "jira adds the reason using the target read before completion was checked",
        "trackers/jira.py",
        "checked = issue\n                issue = target.read(observations)",
        "checked = issue\n                issue = checked",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_repeat_close_rechecks_the_issue_before_posting_its_reason",
        ),
    ),
    (
        "migration refuses two absent reasons on the same confirmed closed copy",
        "dotdiw",
        '(observed.get("reason") or None) == (item.get("reason") or None)',
        'bool(item.get("reason")) and observed.get("reason") == item.get("reason")',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_migration_settles_the_confirmed_reasonless_copy_after_a_lost_close",
        ),
    ),
    (
        "jira releases an unreadable acknowledged move against an older checkout observation",
        "trackers/jira.py",
        "if fresh is None and (outstanding or k in exact_children):",
        "if fresh is None and k in exact_children:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_acknowledged_move_outweighs_an_older_checkout_parent",
        ),
    ),
    (
        "jira ignores the unreadable native signoff after its standalone key is reused",
        "trackers/jira.py",
        "if read_child and fresh is None and expected:",
        "if read_child and fresh is None and expected and not any(m.native_id and not m.run for m in moves):",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_reused_signoff_key_cannot_borrow_an_unselected_steps_role",
        ),
    ),
    (
        "jira reopens a claim repair target without rechecking its project after workflow discovery",
        "trackers/jira.py",
        "latest = target.read()",
        "latest = issue",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_claim_repair_checks_the_delivery_project_after_workflow_lookup",
        ),
    ),
    (
        "jira records the normal reason before checking an already closed step",
        "trackers/jira.py",
        'if waiting and (\n                not restore_reason or (waiting.get("item") or {}).get("evidencePending")\n            ):',
        "if False:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_blocked_repeat_close_keeps_the_reason_for_verified_completion",
        ),
    ),
    (
        "ordinary close accepts the migration-only reason flag outside a copy restoration",
        "dotdiw",
        "request = dict(request, restoreCopyReason=False)",
        "request = dict(request, restoreCopyReason=True)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_normal_close_cannot_restore_a_migration_reason_on_an_unrelated_task",
        ),
    ),
    (
        "migration refuses a verified reason already present when the retry began",
        "dotdiw",
        'and ordinary_copy\n                        and observed.get("kind")',
        'and ordinary_copy and not before_close.get("reason")\n                        and observed.get("kind")',
        (
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_migration_resumes_after_the_closed_copys_reason_reply_is_lost",
        ),
    ),
    (
        "choices: provider export drops its choice",
        "dotdiw",
        '        if body.get("choice"):\n            shown["choice"] = body["choice"]\n',
        "",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_directory_provider_preserves_the_choice_and_its_step_conditions",
        ],
    ),
    (
        "choices: provider export drops a condition",
        "dotdiw",
        '            if s.get("whenChoice") is not None:\n                step["when-choice"] = s["whenChoice"]\n',
        "",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_directory_provider_preserves_the_choice_and_its_step_conditions",
        ],
    ),
    (
        "choices: conditional pour loses its scope",
        "contracts/named-work-found-its-procedure.cesc.yaml",
        "  poured:\n    eventClassId: event.procedure-poured\n    label:\n      anyOf:\n        - procedure_poured\n    count:\n      perCase: zeroOrOne\n    predicates:\n      - field: conditional\n        op: notEquals\n        value: true\n      - field: formulaId\n        op: exists\n      - field: moleculeId\n        op: exists\n    consumes:\n      - objectId: object.formula\n        state: surfaced\n        keyField: formulaId\n    produces:\n      - objectId: object.molecule\n        state: poured\n        keyField: moleculeId\n",
        "  poured:\n    eventClassId: event.procedure-poured\n    label:\n      anyOf:\n        - procedure_poured\n    count:\n      perCase: zeroOrOne\n    predicates:\n      - field: formulaId\n        op: exists\n      - field: moleculeId\n        op: exists\n    consumes:\n      - objectId: object.formula\n        state: surfaced\n        keyField: formulaId\n    produces:\n      - objectId: object.molecule\n        state: poured\n        keyField: moleculeId\n",
        [
            "test_promise.py",
            "TheWitnessLogUnderLocal.test_conditional_closures_are_factual_but_not_certified_by_the_unconditional_story",
        ],
    ),
    (
        "choices: a conditional close is reported as early",
        "contracts/named-work-found-its-procedure.cesc.yaml",
        "  closed_early:\n    eventClassId: event.molecule-closed-early\n    label:\n      anyOf:\n        - molecule_closed\n    count:\n      perCase: zeroOrOne\n    predicates:\n      - field: conditional\n        op: notEquals\n        value: true\n      - field: everyStepClosed\n        op: notEquals\n        value: true",
        "  closed_early:\n    eventClassId: event.molecule-closed-early\n    label:\n      anyOf:\n        - molecule_closed\n    count:\n      perCase: zeroOrOne\n    predicates:\n      - field: everyStepClosed\n        op: notEquals\n        value: true",
        [
            "test_promise.py",
            "TheWitnessLogUnderLocal.test_conditional_closures_are_factual_but_not_certified_by_the_unconditional_story",
        ],
    ),
    (
        "choices: an unfinished Jira pour certifies its partial inventory",
        "trackers/jira.py",
        "        if whole_run and root_issue is not None and unfinished_flat_inventory(root_issue):\n",
        "        if False:\n",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_partial_choice_pour_exposes_no_eligible_preparation",
        ],
    ),
    (
        "choices: nested Beads ownership becomes encoded text",
        "dotdiw",
        '        publication[owner_id]["choiceNeeds"] = [by_step[name] for name in definition["needs"]]',
        '        publication[owner_id]["choiceNeeds"] = json.dumps([by_step[name] for name in definition["needs"]])',
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_two_calls_keep_their_own_choices_and_revising_one_reopens_only_its_consumers",
        ],
    ),
    (
        "choices: the witness attests a conditional completion",
        "contracts/named-work-found-its-procedure.cesc.yaml",
        "  completed:\n    eventClassId: event.molecule-closed\n    label:\n      anyOf:\n        - molecule_closed\n    count:\n      perCase: zeroOrOne\n    predicates:\n      - field: conditional\n        op: notEquals\n        value: true\n      - field: everyStepClosed\n        op: equals\n        value: true\n    consumes:\n      - objectId: object.molecule\n        state: poured\n        keyField: moleculeId\n    produces:\n      - objectId: object.work\n        state: done\n        keyField: workId\n",
        "  completed:\n    eventClassId: event.molecule-closed\n    label:\n      anyOf:\n        - molecule_closed\n    count:\n      perCase: zeroOrOne\n    predicates:\n      - field: everyStepClosed\n        op: equals\n        value: true\n    consumes:\n      - objectId: object.molecule\n        state: poured\n        keyField: moleculeId\n    produces:\n      - objectId: object.work\n        state: done\n        keyField: workId\n",
        [
            "test_promise.py",
            "TheWitnessLogUnderLocal.test_conditional_closures_are_factual_but_not_certified_by_the_unconditional_story",
        ],
    ),
    (
        "choices: deleted closed Jira history blocks a new run",
        "trackers/jira.py",
        '                if run and not (role and (role.get("whenChoice") or role.get("within"))):',
        "                if True:",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_deleted_history_of_a_closed_run_does_not_block_unrelated_work",
        ],
    ),
    (
        "choices: returning to old values revives a selection",
        "dotdiw",
        '        return {"key": choice_record_key(records), "basis": view["basis"], "reopen": True}',
        "        return None",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_reopened_preparation_never_revives_an_old_selection_even_with_the_same_timestamp",
        ],
    ),
    (
        "choices: a verification input lies outside the basis",
        "dotdiw",
        "    wanted = {step for _, step, _ in placeholders}\n",
        "    wanted: set[str] = set()\n",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_every_resolved_verification_input_is_part_of_the_choice_basis",
        ],
    ),
    (
        "choices: Jira ignores a verification input outside prerequisites",
        "trackers/jira.py",
        "    wanted = {step for _, step, _ in placeholders}\n",
        "    wanted: set[str] = set()\n",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_every_resolved_verification_input_is_part_of_the_choice_basis",
        ],
    ),
    (
        "choices: a local formula drops a step condition",
        "dotdiw",
        '                step["whenChoice"] = s["when-choice"]',
        "                pass",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_choice_waits_for_its_prerequisites_and_enables_only_the_selected_step",
        ],
    ),
    (
        "choices: invalid declarations reach the tracker",
        "dotdiw",
        '    if found.get("choiceUnread"):',
        "    if False:",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_invalid_choice_declarations_are_refused_before_the_tracker_writes",
        ],
    ),
    (
        "choices: a directory provider drops its choice",
        "dotdiw",
        '**({"choice": f["choice"]} if f.get("choice") else {}),',
        "",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_directory_provider_preserves_the_choice_and_its_step_conditions",
        ],
    ),
    (
        "choices: plain provider text drops the condition",
        "dotdiw",
        '            told["whenChoice"] = line[len("When choice:") :].strip()',
        "            pass",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_provider_descriptions_and_structured_fields_preserve_the_same_choice",
        ],
    ),
    (
        "choices: an older tracker receives a raw choice pour",
        "dotdiw",
        '        and not adapter["info"].get("choices")\n        and (',
        "        and False\n        and (",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_an_older_adapter_keeps_ordinary_pours_and_refuses_choices_before_writing",
        ],
    ),
    (
        "choices: open preparation reads as ready to choose",
        "dotdiw",
        "    met = complete and all(",
        "    met = True or complete and all(",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_choice_waits_for_its_prerequisites_and_enables_only_the_selected_step",
        ],
    ),
    (
        "choices: a selection ignores its stale basis",
        "dotdiw",
        '            if request["basis"] != view["basis"]:',
        "            if False:",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_revised_draft_reopens_the_choice_in_the_same_run_and_rejects_the_old_basis",
        ],
    ),
    (
        "choices: a nonmatching outcome enables work",
        "dotdiw",
        ' or view.get("outcome") != at["whenChoice"]',
        "",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_choice_waits_for_its_prerequisites_and_enables_only_the_selected_step",
        ],
    ),
    (
        "choices: the outer choice does not gate its call descendants",
        "dotdiw",
        '            return str(within)\n        at = every.get(str(within or "")) or {}',
        "            return str(within)\n        at = {}",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_an_outer_choice_gates_every_step_of_a_called_formula",
        ],
    ),
    (
        "choices: an unselected branch counts toward completion",
        "dotdiw",
        '            if view and view["status"] == "filled" and view.get("outcome") != at["whenChoice"]:\n                if pick_bases is not None:\n                    pick_bases[owner["id"]] = pick_choice_evidence(owner, view)\n                return True',
        '            if view and view["status"] == "filled" and view.get("outcome") != at["whenChoice"]:\n                return False',
        [
            "test_dotdiw.py",
            "FormulaChoices.test_an_outcome_does_not_complete_its_step_and_unchosen_steps_are_not_completed",
        ],
    ),
    (
        "choices: a reopening keeps preparation complete",
        "dotdiw",
        "            reset = {ident, *choice_reopened(ident, every, preparation=reopening)}\n",
        "            reset = {ident, *choice_reopened(ident, every, preparation=False)}\n",
        ["test_dotdiw.py", "FormulaChoices.test_explicit_reopening_requires_a_new_check_basis"],
    ),
    (
        "choices: a revision keeps completed consumers",
        "dotdiw",
        "    return sorted(changed - {owner})",
        "    return []",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_two_calls_keep_their_own_choices_and_revising_one_reopens_only_its_consumers",
        ],
    ),
    (
        "choices: a choice can be silently replaced",
        "dotdiw",
        '                    if view.get("outcome") != outcome:',
        "                    if False:",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_filled_choice_is_idempotent_and_cannot_be_silently_replaced",
        ],
    ),
    (
        "choices: capture drops conditional rules",
        "dotdiw",
        '    if source.get("choice") or any(\n        r.get("choice") or r.get("whenChoice") is not None for r in members\n    ):',
        "    if False:",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_formula_capture_refuses_to_drop_a_runs_choice_rules",
        ],
    ),
    (
        "choices: migration drops choice state",
        "dotdiw",
        '            if any(\n                i.get("choice") or i.get("choiceRecords") or i.get("whenChoice") is not None',
        '            if False and any(\n                i.get("choice") or i.get("choiceRecords") or i.get("whenChoice") is not None',
        [
            "test_dotdiw.py",
            "FormulaChoices.test_migration_refuses_choice_runs_before_opening_the_target",
        ],
    ),
    (
        "choices: Jira publishes an unfinished write",
        "trackers/jira.py",
        '            "key": choice_record_key(records),\n            "basis": view["basis"],\n            "pending": True,',
        '            "key": choice_record_key(records),\n            "basis": view["basis"],\n            "pending": False,',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_an_interrupted_choice_enables_nothing_and_retry_finishes_its_existing_record",
        ],
    ),
    (
        "choices: Jira loses its recorded run inventory",
        "trackers/jira.py",
        '        for key in own.get("choiceItems") or []:',
        "        for key in []:",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_step_omitted_by_search_is_still_required_and_can_be_returned_ready",
        ],
    ),
    (
        "choices: conflicting Jira outcomes choose one",
        "trackers/jira.py",
        '    if len(outcomes) > 1 or any(not vote.get("pending") for vote in barriers):',
        '    if any(not vote.get("pending") for vote in barriers):',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_concurrent_incompatible_stages_settle_as_conflicted",
        ],
    ),
    (
        "choices: Jira reopens only the choice",
        "trackers/jira.py",
        "preparation=reopening",
        "preparation=False",
        ["test_jira.py", "JiraFormulaChoices.test_explicit_reopening_requires_a_new_check_basis"],
    ),
    (
        "choices: Beads reopens only the choice",
        "dotdiw",
        '    reset = {ident, *choice_reopened(ident, every, preparation=reopening)}\n    at = str(item.get("run") or ident)\n',
        '    reset = {ident, *choice_reopened(ident, every, preparation=False)}\n    at = str(item.get("run") or ident)\n',
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_explicit_reopening_requires_a_new_check_basis",
        ],
    ),
    (
        "journey tags: helper method loses its tag",
        "dotdiw",
        '    @journey("journey.write-a-procedure-down")\n    def echoes(',
        "    def echoes(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: operation loses its tag",
        "dotdiw",
        '@journey("journey.start-named-work")\ndef NameTheWork(',
        "def NameTheWork(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: operation names another known journey",
        "dotdiw",
        '@journey("journey.start-named-work")\ndef NameTheWork(',
        '@journey("journey.adopt-a-repository")\ndef NameTheWork(',
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: local entry point loses its tag",
        "dotdiw",
        '@journey("journey.answer-through-the-tracker")\ndef local_create(',
        "def local_create(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: beads entry point loses its tag",
        "dotdiw",
        '@journey("journey.answer-through-the-tracker")\ndef beads_pour(',
        "def beads_pour(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: provider entry point loses its tag",
        "dotdiw",
        '@journey("journey.answer-through-a-formula-provider")\ndef directory_show(',
        "def directory_show(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: helper loses its tag",
        "dotdiw",
        '@journey("journey.write-a-procedure-down")\ndef slug(',
        "def slug(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: presenter loses its tag",
        "dotdiw",
        '@journey("journey.start-named-work")\ndef show_name(',
        "def show_name(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_actual_bodies_helpers_presenters_and_adapters_have_exact_journeys",
        ],
    ),
    (
        "journey tags: Jira entry point loses its tag",
        "trackers/jira.py",
        '@journey("journey.answer-through-the-tracker")\ndef jira_create(',
        "def jira_create(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_jira_tags_and_native_bindings_cover_its_actual_exported_operations",
        ],
    ),
    (
        "journey tags: binding loses its tag",
        "promise_bindings.py",
        '@journey("journey.start-named-work")\ndef NameTheWork(',
        "def NameTheWork(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_every_binding_keeps_its_journeys_and_dispatches_to_its_exact_operation",
        ],
    ),
    (
        "journey tags: binding calls the wrong operation in the same journey",
        "promise_bindings.py",
        'def NameTheWork(request: Any) -> Any:\n    return load_dotdiw().invoke("operation.name-the-work", request)',
        'def NameTheWork(request: Any) -> Any:\n    return load_dotdiw().invoke("operation.match-formulas", request)',
        [
            "test_promise.py",
            "JourneyAnnotations.test_every_binding_keeps_its_journeys_and_dispatches_to_its_exact_operation",
        ],
    ),
    (
        "journey tags: adapter starter loses its tag",
        "dotdiw",
        '@journey("journey.answer-through-the-tracker")\ndef open_tracker(',
        "def open_tracker(",
        [
            "test_promise.py",
            "JourneyAnnotations.test_tracker_starters_keep_journeys_and_still_refuse_unimplemented_operations",
        ],
    ),
    (
        "journey tags: regeneration drops literal declarations",
        "poa/generate-project.py",
        'return "".join(\'@journey("%s")\\n\' % ident for ident in operation["tracesTo"]["journeyIds"])',
        'return ""',
        ["test_promise.py", "JourneyAnnotations.test_binding_declarations_are_a_fresh_generation"],
    ),
    (
        "local closes a blocked item",
        "dotdiw",
        "            blocked = local_blockers(conn, ident)\n            if blocked:\n",
        "            blocked = local_blockers(conn, ident)\n            if False:\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local pours steps without their edges",
        "dotdiw",
        '                for n in s.get("needs") or []:\n                    conn.execute(\n                        "INSERT OR IGNORE INTO edges (id, needs) VALUES (?, ?)", (ident, ids[n])\n                    )\n',
        '                for n in []:\n                    conn.execute(\n                        "INSERT OR IGNORE INTO edges (id, needs) VALUES (?, ?)", (ident, ids[n])\n                    )\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "the tracker door lets a response step outside its type",
        "dotdiw",
        "    for key in response:\n"
        '        if key not in spec["response"]:\n'
        "            raise DoorError('%s: \"%s\" is not a field of its response' % (operation, key))\n"
        '    for key in spec["responseRequired"]:\n'
        "        if response.get(key) is None:\n"
        "            raise DoorError('%s: \"%s\" is required in its response and missing' % (operation, key))\n"
        '    if response["status"] not in STATUSES:\n'
        "        raise DoorError(\n"
        "            '%s: status \"%s\" is not one of %s'\n"
        '            % (operation, response["status"], ", ".join(STATUSES))\n'
        "        )\n"
        '    kinds = record_kinds(spec["responseType"])\n'
        "    for key, value in response.items():\n"
        "        hold_value(operation, key, value, kinds[key])\n"
        "    stamp_etags(kinds, response)\n",
        '    kinds = record_kinds(spec["responseType"])\n'
        "    for key, value in response.items():\n"
        "        hold_value(operation, key, value, kinds[key])\n"
        "    stamp_etags(kinds, response)\n",
        [
            "test_promise.py",
            "TheTrackerDoor.test_the_tracker_door_raises_naming_the_operation_and_the_key",
        ],
    ),
    (
        "a workspace with one store and no choice falls to the default",
        "dotdiw",
        "    return found[0] if len(found) == 1 else None\n",
        "    return None\n",
        [
            "test_promise.py",
            "TheTrackerDoor.test_a_workspace_with_one_store_and_no_choice_is_answered_by_that_adapter",
        ],
    ),
    (
        "the upgrade writes no choice",
        "dotdiw",
        '                git(["config", "--local", TRACKER_KEY, pinned], root)\n                forget_workspace(root)\n                if tracker_name(root) == pinned:\n',
        "                forget_workspace(root)\n                if True:\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_choice_that_could_not_be_pinned_is_not_said_to_be",
        ],
    ),
    (
        "the stream rewrite is dropped",
        "dotdiw",
        "        out, err = _BD_WORD.sub(PROG, p.stdout), _BD_WORD.sub(PROG, p.stderr)\n",
        "        out, err = p.stdout, p.stderr\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_the_extras"],
    ),
    (
        "a body runs the binary itself",
        "dotdiw",
        '    root = request["root"]\n    etags = list(request.get("etags") or [])\n',
        '    root = request["root"]\n    beads_quiet(["list"], root)\n    etags = list(request.get("etags") or [])\n',
        ["test_promise.py", "TheSort.test_only_the_adapter_names_the_binary"],
    ),
    (
        "the tracker door's table is edited by hand",
        "dotdiw",
        '    "operation.add-need": {\n        "request": (\n            "correlationId", "id", "needs",',
        '    "operation.add-need": {\n        "request": (\n            "correlationId", "id", "needed",',
        ["test_promise.py", "TheDoor.test_the_table_is_a_fresh_generation_from_the_idl"],
    ),
    (
        "the move leaves the needs behind",
        "dotdiw",
        'for need in needs:\n                    out = written(\n                        "operation.add-need"',
        'for need in []:\n                    out = written(\n                        "operation.add-need"',
        ["test_tracker.py", "MovingBetweenAdapters.test_every_pair_and_back"],
    ),
    (
        "the witness forgets which adapter answered",
        "dotdiw",
        '                title=request.get("title"),\n                startedAt=request_started(),\n                tracker=response.get("tracker"),\n            )\n',
        '                title=request.get("title"),\n                startedAt=request_started(),\n            )\n',
        [
            "test_promise.py",
            "TheWitnessLogUnderLocal.test_a_real_run_is_a_story_the_contract_calls_valid",
        ],
    ),
    (
        "an adapter answers the interface from outside its sort",
        "dotdiw",
        "def local_ready(request: ReadyItemsRequest) -> ReadyItemsResponse:\n",
        "def ready_elsewhere(request: ReadyItemsRequest) -> ReadyItemsResponse:\n    return local_ready(request)\n\n\ndef local_ready(request: ReadyItemsRequest) -> ReadyItemsResponse:\n",
        ["test_promise.py", "TheSort.test_every_definition_is_sorted"],
    ),
    (
        "help under a store is refused",
        "dotdiw",
        '    if verb in ("--help", "-h", "help"):\n',
        "    if verb in ():\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_help_is_the_conventions_text"],
    ),
    (
        "a loaded adapter's failure is a traceback",
        "dotdiw",
        '    return adapter["info"].get("origin") == "loaded"\n',
        "    return False\n",
        [
            "test_promise.py",
            "TheTrackerDoor.test_a_loaded_adapter_that_fails_is_refused_in_one_line",
        ],
    ),
    (
        "a run does not finish what an earlier one left",
        "dotdiw",
        '    unsettled = [i for i in order if i["id"] in ids and i["id"] not in settled]\n',
        '    unsettled = [i for i in order[-moved:] if i["id"] in ids and i["id"] not in settled]\n',
        [
            "test_tracker.py",
            "AnInterruptedMove.test_a_refused_item_leaves_the_earlier_ones_to_be_finished",
        ],
    ),
    (
        "a refused need passes for a completed move",
        "dotdiw",
        '                        return refused(\n                            "the need of %s on %s" % (item["id"], need),\n                            out,\n                            (ids[need], ids[item["id"]]),\n                        )\n',
        "                        pass\n",
        [
            "test_tracker.py",
            "AnInterruptedMove.test_a_refused_need_is_reported_and_written_by_the_next_run",
        ],
    ),
    (
        "metrics stay on for an adapter the checkout did not choose",
        "dotdiw",
        '        settle_adapter(name, adapter, request.get("root"))\n        try:\n',
        "        try:\n",
        ["test_dotdiw.py", "Metrics.test_off_before_the_tracker_runs_whichever_adapter_is_chosen"],
    ),
    (
        "Jira is searched through the endpoint being removed",
        "trackers/jira.py",
        'page = call("GET", "/rest/api/3/search/jql", query=query)',
        'page = call("GET", "/rest/api/3/search", query=query)',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_search_uses_the_endpoint_jira_keeps_and_its_tokens",
        ],
    ),
    (
        "a check reads before it holds the lock",
        "dotdiw",
        '        conn.execute("BEGIN IMMEDIATE")\n        yield\n',
        "        yield\n",
        ["test_dotdiw.py", "TheLocalAdapter.test_two_needs_cannot_close_a_cycle_between_them"],
    ),
    (
        "Jira reports a close it did not make",
        "trackers/jira.py",
        "    if transition is None:\n        return False\n    if checked is not None:",
        "    if transition is None:\n        return True\n    if checked is not None:",
        ["test_jira.py", "TheHostedAdapter.test_a_close_with_no_way_to_done_is_refused"],
    ),
    (
        "a switch that fails still changes the choice",
        "dotdiw",
        '        opened = invoke_tracker(\n            "operation.open-tracker",\n            {"root": root, "tracker": name, "prefix": prefix},\n        )\n',
        '        git(["config", "--local", TRACKER_KEY, name], root)\n        opened = invoke_tracker(\n            "operation.open-tracker",\n            {"root": root, "tracker": name, "prefix": prefix},\n        )\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_a_switch_that_fails_keeps_the_choice"],
    ),
    (
        "a need on a step declared later is refused",
        "dotdiw",
        "            for s in ordered:\n                ident = local_new_id(conn)\n",
        "            for s in steps:\n                ident = local_new_id(conn)\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_formula_dependency_order_and_cycle_refusal"],
    ),
    (
        "the description stops short of the item",
        "dotdiw",
        '                "title": request["title"],\n                "description": request.get("description"),\n',
        '                "title": request["title"],\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_a_description_is_saved_on_the_item"],
    ),
    (
        "create --json prints prose",
        "dotdiw",
        '        if request.get("json"):\n            print(json.dumps(item, indent=2, ensure_ascii=False))\n            return\n',
        "",
        ["test_dotdiw.py", "TheLocalCommandLine.test_json_is_json"],
    ),
    (
        "grandchildren are not drawn",
        "dotdiw",
        '            draw(child, kids, seen, lead + ("    " if last else "\\u2502   "))\n',
        '            seen.add(child["id"])\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_a_chain_is_listed_to_its_end"],
    ),
    (
        "a value outside its type passes the door",
        "dotdiw",
        "    for key, value in response.items():\n"
        "        hold_value(operation, key, value, kinds[key])\n"
        "    stamp_etags(kinds, response)\n",
        "    stamp_etags(kinds, response)\n",
        [
            "test_promise.py",
            "TheTrackerDoor.test_a_value_outside_its_type_is_one_line_from_a_loaded_adapter",
        ],
    ),
    (
        "Jira turns priority zero into two",
        "trackers/jira.py",
        '    priority = 2 if request.get("priority") is None else int(request["priority"])\n',
        '    priority = int(request.get("priority") or 2)\n',
        ["test_jira.py", "TheHostedAdapter.test_priority_zero_is_kept"],
    ),
    (
        "a Jira assignee goes by name",
        "trackers/jira.py",
        'fields["assignee"] = {"accountId": who}',
        'fields["assignee"] = {"name": who}',
        ["test_jira.py", "TheHostedAdapter.test_an_assignee_is_an_account_id"],
    ),
    (
        "a package's directory is not searched",
        "dotdiw",
        "    for prefix in prefixes:\n        shared = os.path.join(prefix, shared_under)\n",
        "    for prefix in []:\n        shared = os.path.join(prefix, shared_under)\n",
        ["test_dotdiw.py", "ThePlacesAModuleIsFound.test_a_module_beside_bin_is_found_and_answers"],
    ),
    (
        "a package comes before the home directory",
        "dotdiw",
        "        if shared not in dirs:\n            dirs.append(shared)\n",
        "        if shared not in dirs:\n            dirs.insert(0, shared)\n",
        ["test_dotdiw.py", "ThePlacesAModuleIsFound.test_the_home_directory_comes_first"],
    ),
    (
        "a keg does not look above Cellar",
        "dotdiw",
        "    if cellar in real:\n",
        "    if False:\n",
        ["test_dotdiw.py", "ThePlacesAModuleIsFound.test_a_keg_reads_the_directory_above_cellar"],
    ),
    (
        "a tool outside a bin directory reads beside itself",
        "dotdiw",
        '    if os.path.basename(os.path.dirname(here)) == "bin":\n',
        "    if True:\n",
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_a_tool_outside_a_bin_directory_reads_only_the_home_directory",
        ],
    ),
    (
        "a package's bytecode lands where packages share a directory",
        "dotdiw",
        ", os.path.realpath(path))\n",
        ", path)\n",
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_a_package_leaves_nothing_in_the_directory_packages_share",
        ],
    ),
    (
        "a module's store that raises is a traceback",
        "dotdiw",
        "        except MODULE_MISTAKES:  # a module's mistake must not stop another adapter answering\n            if not is_loaded(adapter):\n                raise\n",
        "        except MODULE_MISTAKES:\n            raise\n",
        ["test_dotdiw.py", "ThePlacesAModuleIsFound.test_a_store_that_raises_is_no_traceback"],
    ),
    (
        "another interface is accepted",
        "dotdiw",
        "    if declared != TRACKER_INTERFACE or isinstance(declared, bool):\n",
        "    if False:\n",
        ["test_promise.py", "TheTrackerDoor.test_a_module_says_which_interface_it_was_written_for"],
    ),
    (
        "a module that does not say its interface reads as 0",
        "dotdiw",
        "        declared = 1  # written",
        "        declared = 0  # written",
        ["test_promise.py", "TheTrackerDoor.test_a_module_says_which_interface_it_was_written_for"],
    ),
    (
        "the interface's digest is not held",
        "poa/generate-project.py",
        '    if digest == held["digest"]:\n',
        "    if True:\n",
        ["test_promise.py", "TheDoor.test_the_interface_number_moves_by_decision"],
    ),
    (
        "native contract semantics may be changed by application attachments",
        "poa/generate-project.py",
        "    if json.dumps({k: v for k, v in idl.items() if k not in ATTACHMENTS}, sort_keys=True) != native:\n",
        "    if False:\n",
        ["test_promise.py", "TheDoor.test_application_attachments_cannot_change_native_sections"],
    ),
    (
        "native contract legacy annotations are accepted",
        "poa/generate-project.py",
        '    if "operationTypes" in model or any(\n        "operation" in entry for key in ("journeys", "steps") for entry in model.get(key) or []\n    ):\n',
        "    if False:\n",
        ["test_promise.py", "TheDoor.test_legacy_operation_annotations_are_refused"],
    ),
    (
        "native contract types become an application attachment",
        "poa/generate-project.py",
        'ATTACHMENTS = frozenset((*ID_FIELDS, "implementationBindings"))\n',
        'ATTACHMENTS = frozenset((*ID_FIELDS, "implementationBindings", "types"))\n',
        ["test_promise.py", "TheDoor.test_application_attachments_cannot_change_native_sections"],
    ),
    (
        "a check by path leaves bytecode beside the file",
        "dotdiw",
        "    sys.dont_write_bytecode = True\n    try:\n        yield\n",
        "    try:\n        yield\n",
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_what_a_checked_file_imports_leaves_no_bytecode_beside_it",
        ],
    ),
    (
        "a check by path reads the bytecode beside the file",
        "dotdiw",
        "        if given:  # bytecode is matched by size and second, which a same-sized edit can keep\n            exec(loader.source_to_code(loader.get_data(loader.path), loader.path), vars(module))\n        else:\n            loader.exec_module(module)\n",
        "        loader.exec_module(module)\n",
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_a_check_by_path_reads_the_file_and_not_its_bytecode",
        ],
    ),
    (
        "a check by path leaves the file registered",
        "dotdiw",
        "        (TRACKERS, name),\n",
        "",
        [
            "test_dotdiw.py",
            "ACheckByPathLeavesTheProcessAsItWas.test_the_adapter_that_was_answering_answers_again",
        ],
    ),
    (
        "a check by path leaves the file's module",
        "dotdiw",
        '        (sys.modules, "dotdiw_tracker_" + name),\n',
        "",
        [
            "test_dotdiw.py",
            "ACheckByPathLeavesTheProcessAsItWas.test_the_adapter_that_was_answering_answers_again",
        ],
    ),
    (
        "a check by path forgets a failure already recorded",
        "dotdiw",
        "        (LOAD_FAILED, name),\n",
        "",
        [
            "test_dotdiw.py",
            "ACheckByPathLeavesTheProcessAsItWas.test_a_failure_already_recorded_is_still_said",
        ],
    ),
    (
        "a file that did not load counts against the installed one",
        "dotdiw",
        "        (LOAD_TRIED.add if tried else LOAD_TRIED.discard)(name)\n",
        "",
        [
            "test_dotdiw.py",
            "ACheckByPathLeavesTheProcessAsItWas.test_a_file_that_did_not_load_counts_against_nothing",
        ],
    ),
    (
        "a check by path leaves writing bytecode off",
        "dotdiw",
        "        sys.dont_write_bytecode = writes\n",
        "",
        [
            "test_dotdiw.py",
            "ACheckByPathLeavesTheProcessAsItWas.test_the_adapter_that_was_answering_answers_again",
        ],
    ),
    (
        "the check command printed splits at a space",
        "dotdiw",
        '% (PROG, shlex.quote(written if os.path.isabs(written) else "./" + written))\n',
        '% (PROG, written if os.path.isabs(written) else "./" + written)\n',
        ["test_dotdiw.py", "TheCommandsPrinted.test_the_check_after_tracker_new_runs_as_printed"],
    ),
    (
        "the git add printed splits at a space",
        "dotdiw",
        'git add %s && git commit" % shlex.quote(rel))\n',
        'git add %s && git commit" % rel)\n',
        ["test_dotdiw.py", "TheCommandsPrinted.test_the_git_add_after_formula_new_runs_as_printed"],
    ),
    (
        "the commit's command splits at a space",
        "dotdiw",
        '        shlex.quote(path) if request.get("path") else path,\n',
        "        path,\n",
        ["test_promise.py", "TheCalls.test_the_commit_is_refused"],
    ),
    (
        "the plan formula leaves a later phase's items ready",
        "track-items-plan-file.formula.toml",
        " Then `dep add` each item of a later phase to the phase before its own, because under some trackers a child does not take on its parent's needs",
        "",
        ["test_dotdiw.py", "ThePlanFormula.test_the_formula_writes_the_edge_and_verifies_it"],
    ),
    (
        "the plan formula takes the text out of the plan",
        "track-items-plan-file.formula.toml",
        "replace each checkbox with the item's issue id and keep the item's full text where it is, because not every tracker's `dotdiw show` prints a description.",
        "replace the checkbox sections with the item's issue id.",
        ["test_dotdiw.py", "ThePlanFormula.test_the_plan_file_keeps_each_items_text"],
    ),
    (
        "a local phase closes over its open items",
        "dotdiw",
        "    return needs + [c for c in under if c not in needs]\n",
        "    return needs\n",
        ["test_dotdiw.py", "ThePlanFormula.test_the_layout_keeps_the_order_under_local"],
    ),
    (
        "a check by path reads the installed file instead",
        "dotdiw",
        "    path = given or tracker_file(name)\n",
        "    path = tracker_file(name) or given\n",
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_a_path_is_what_is_checked_when_the_name_is_also_installed",
        ],
    ),
    (
        "tracker new writes over a file",
        "dotdiw",
        '        with open(path, "x", encoding="utf-8") as fh:\n            fh.write(TRACKER_SKELETON',
        '        with open(path, "w", encoding="utf-8") as fh:\n            fh.write(TRACKER_SKELETON',
        [
            "test_dotdiw.py",
            "TheFileATrackerStartsFrom.test_what_it_refuses_is_one_line_and_writes_nothing",
        ],
    ),
    (
        "the starting file is edited by hand",
        "dotdiw",
        '    raise NotImplementedError("create_item")\n',
        "    pass\n",
        ["test_promise.py", "TheDoor.test_the_table_is_a_fresh_generation_from_the_idl"],
    ),
    (
        "a checkout on beads is told to install dotdiw again",
        "dotdiw",
        '"beads is not installed. See trackers/README.md for the supported setup."',
        '"dotdiw is not fully installed. Run: brew install adimpression/tap/dotdiw"',
        [
            "test_dotdiw.py",
            "WithoutTheBeadsBinary.test_choosing_beads_with_no_binary_writes_nothing",
        ],
    ),
    (
        "choosing beads with no binary goes on writing",
        "dotdiw",
        '    if made["status"] != "completed":\n        # Nothing was adopted, so there is nothing to declare work starts in.\n',
        '    if made["exitCode"] == 2:\n        # Nothing was adopted, so there is nothing to declare work starts in.\n',
        [
            "test_dotdiw.py",
            "WithoutTheBeadsBinary.test_choosing_beads_with_no_binary_writes_nothing",
        ],
    ),
    (
        "an operation that could not be tried says KeyError",
        "dotdiw",
        '            raise AssertionError("cannot be tried until operation.%s passes" % earlier)\n',
        "            raise KeyError(key)\n",
        [
            "test_dotdiw.py",
            "TheScenarioOnAnAdapterThatFails.test_a_later_operation_says_an_earlier_one_did_not_pass",
        ],
    ),
    (
        "the check runs on the checkout a hook is in",
        "dotdiw",
        'for k in git(["rev-parse", "--local-env-vars"]).split()',
        "for k in []",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_check_leaves_the_checkout_alone_when_git_dir_is_set",
        ],
    ),
    (
        "sys.exit on load ends the command",
        "dotdiw",
        "    except MODULE_MISTAKES as e:  # the module's mistake: one line, never a traceback\n",
        "    except Exception as e:  # the module's mistake: one line, never a traceback\n",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_module_that_exits_on_load_is_refused"],
    ),
    (
        "sys.exit in an operation ends the command",
        "dotdiw",
        "            hold_tracker_response(operation, name, response)\n            return response\n        except MODULE_MISTAKES as e:\n",
        "            hold_tracker_response(operation, name, response)\n            return response\n        except Exception as e:\n",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_an_operation_that_exits_fails_the_check"],
    ),
    (
        "sys.exit in an extra ends the command",
        "dotdiw",
        '        settle_exit_code("%s: the %s extra" % (name, extra), response)\n    except MODULE_MISTAKES as e:\n',
        '        settle_exit_code("%s: the %s extra" % (name, extra), response)\n    except Exception as e:\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_metrics_extra_that_exits_does_not_stop_the_work",
        ],
    ),
    (
        "init goes on after a tracker that did not open",
        "dotdiw",
        '    if made["status"] != "completed":\n        # Nothing was adopted, so there is nothing to declare work starts in.\n',
        '    if made["exitCode"] == 2 or made.get("reason") == "not-installed":\n        # Nothing was adopted, so there is nothing to declare work starts in.\n',
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_init_stops_at_a_name_nothing_answers_to"],
    ),
    (
        "init says nothing when a store does not open",
        "dotdiw",
        '    elif response["status"] != "completed":\n        sys.stderr.write("%s: %s\\n" % (PROG, response["summary"]))\n    elif not response["created"]:\n',
        '    elif response["status"] != "completed":\n        pass\n    elif not response["created"]:\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_init_says_why_the_store_did_not_open_and_stops",
        ],
    ),
    (
        "a stock line replaces what the tracker said",
        "dotdiw",
        '                "summary": opened["summary"],\n                "workspace": ws,\n',
        '                "summary": "The tracker\'s init failed.",\n                "workspace": ws,\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_init_says_why_the_store_did_not_open_and_stops",
        ],
    ),
    (
        "an exit code left out stays out",
        "dotdiw",
        '        response["exitCode"] = 1 if failing else 0\n',
        "        pass\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_an_exit_code_left_out_is_read_from_the_status",
        ],
    ),
    (
        "an exit code against the status is believed",
        "dotdiw",
        "    elif failing == (code & 0xFF == 0):  # 256 is read as success by whatever ran this\n",
        "    elif False:\n",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_an_exit_code_against_the_status_is_refused"],
    ),
    (
        "an extra's exit code is not held",
        "dotdiw",
        '        settle_exit_code("%s: the %s extra" % (name, extra), response)\n',
        "",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_forward_extra_is_held_to_the_same_rule"],
    ),
    (
        "a module with nothing under the workspace is not adopted",
        "dotdiw",
        "    return adopted(ws) or (bool(name) and (name not in TRACKERS or is_loaded(TRACKERS[name])))\n",
        "    return adopted(ws)\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_module_that_keeps_nothing_under_the_workspace_is_adopted",
        ],
    ),
    (
        "a shipped tracker whose store is gone counts as adopted",
        "dotdiw",
        "    return adopted(ws) or (bool(name) and (name not in TRACKERS or is_loaded(TRACKERS[name])))\n",
        "    return adopted(ws) or bool(name)\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_shipped_tracker_with_no_store_is_still_not_adopted",
        ],
    ),
    (
        "a choice that was not written is reported as written",
        "dotdiw",
        '            if tracker_name(root) != name:\n                return {\n                    "status": "failed",\n                    "summary": NOT_WRITTEN % TRACKER_KEY,\n',
        '            if False:\n                return {\n                    "status": "failed",\n                    "summary": NOT_WRITTEN % TRACKER_KEY,\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_use_says_when_the_choice_could_not_be_written",
        ],
    ),
    (
        "a store that answers no path gives a traceback",
        "dotdiw",
        "        except MODULE_MISTAKES:  # a module's mistake must not stop another adapter answering\n",
        "        except OSError:\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_store_that_answers_no_path_is_no_traceback",
        ],
    ),
    (
        "a module says where it came from",
        "dotdiw",
        '        info["origin"], info["source"] = "loaded", path  # what the loader knows, not the module\n',
        '        info.setdefault("origin", "loaded")\n        info.setdefault("source", path)\n',
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_module_cannot_say_it_shipped"],
    ),
    (
        "a failed create says nothing",
        "dotdiw",
        '    elif response["status"] != "completed":\n        sys.stderr.write("%s: %s\\n" % (PROG, response["summary"]))\n    elif response.get("workRef"):\n',
        '    elif response.get("workRef"):\n',
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_failed_create_says_why"],
    ),
    (
        "a dataclass in a module fails to load",
        "dotdiw",
        "    sys.modules[loader.name] = module  # a dataclass looks its module up by name\n",
        "",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_module_may_use_the_whole_standard_library"],
    ),
    (
        "the check with nowhere to run gives a traceback",
        "dotdiw",
        '        except OSError as e:\n            return {\n                "status": "failed",\n                "summary": "The check has nowhere to run: %s" % e,\n',
        '        except ZeroDivisionError as e:\n            return {\n                "status": "failed",\n                "summary": "The check has nowhere to run: %s" % e,\n',
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_the_check_with_nowhere_to_work_is_one_line"],
    ),
    (
        "python -O passes a check",
        "dotdiw",
        "        if not condition:\n            raise AssertionError(detail)  # not an assert: python -O must not pass a check\n",
        "        assert condition, detail\n",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_the_check_is_not_fooled_under_optimisation"],
    ),
    (
        "a file that gives no adapter runs again",
        "dotdiw",
        "    if given is None and name in LOAD_TRIED:\n        return False\n",
        "",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_file_that_is_no_adapter_runs_once_in_a_command",
        ],
    ),
    (
        "glob characters in the home hide a module",
        "dotdiw",
        'glob.glob(os.path.join(glob.escape(d), "*.py"))',
        'glob.glob(os.path.join(d, "*.py"))',
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_glob_characters_in_the_home_hide_nothing"],
    ),
    (
        "an interface that is not a number reads as the same one",
        "dotdiw",
        "was written for tracker interface %r;",
        "was written for tracker interface %s;",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_number_that_is_not_a_number_says_so"],
    ),
    (
        "the scenario takes a need refused when it is already there",
        "dotdiw",
        'ask("add-need", id=held["c"], needs=held["b"])["status"] == "completed",',
        "True,",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "the scenario does not read scope",
        "dotdiw",
        '                {i["id"] for i in scoped.get("items") or []}\n                == {held["a"], held["c"], held["d"], held["e"]},\n',
        "                True,\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "the scenario does not read limit",
        "dotdiw",
        '        expect(len(ask("list-items", scope="all", limit=1).get("items") or []) == 1, "limit limits")\n',
        "",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "the scenario takes any status",
        "dotdiw",
        'ask("update-item", id=held["c"], status="no-such-status").get("reason") == "bad-status",',
        "True,",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "the scenario takes a poured root of any kind",
        "dotdiw",
        '        expect(shown["item"].get("kind") == "root", "the root is of kind root")\n',
        '        expect(True, "the root is of kind root")\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "the scenario takes a created item of kind root",
        "dotdiw",
        '(b["item"].get("kind", "task"), b["item"].get("priority")) == ("task", 2),',
        "True,",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "--at with nothing after it writes here",
        "dotdiw",
        '            if name and at != "":\n',
        "            if name:\n",
        ["test_dotdiw.py", "TheFileATrackerStartsFrom.test_at_with_nothing_after_it_is_refused"],
    ),
    (
        "steps from a tracker that is gone become placeholders",
        "dotdiw",
        '        if listed["status"] != "completed":\n            reason = "not-installed"',
        '        if False:\n            reason = "not-installed"',
        [
            "test_dotdiw.py",
            "WithoutTheBeadsBinary.test_steps_from_work_on_a_tracker_that_is_gone_says_so",
        ],
    ),
    (
        "a second open re-points a Jira checkout",
        "trackers/jira.py",
        '        (project_of(root) if not created else None)  # a second open changes nothing\n        or (request.get("prefix") or "").upper()\n',
        '        (request.get("prefix") or "").upper()\n        or (project_of(root) if not created else None)\n',
        ["test_jira.py", "TheHostedAdapter.test_a_second_open_changes_nothing"],
    ),
    (
        "the guide's table drifts from the starting file",
        "trackers/README.md",
        '"operation.describe-tracker": describe_tracker,',
        '"operation.describe-tracker": describe,',
        ["test_promise.py", "TheTrackerDoor.test_the_guide_fills_the_table_of_the_starting_file"],
    ),
    (
        "an old tree moves a checkout off its module",
        "dotdiw",
        "    if in_tree and not checkout_adopted(root) and not apply:\n",
        "    if in_tree and not adopted(ws) and not apply:\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_an_old_tree_does_not_move_a_checkout_off_its_module",
        ],
    ),
    (
        "the conventions are not checked under a module that keeps nothing",
        "dotdiw",
        '    if checkout_adopted(root):\n        if git(["ls-files", "-z", "--", ".beads"], root):\n',
        '    if adopted(workspace(root)):\n        if git(["ls-files", "-z", "--", ".beads"], root):\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_conventions_are_checked_under_a_module_that_keeps_nothing",
        ],
    ),
    (
        "the check of beads runs in the worker's directory",
        "dotdiw",
        "            os.chdir(scratch)\n            results = conformance_scenario(\n"
        "                lambda operation, **req: invoke_tracker(\n"
        '                    "operation." + operation, dict(req, root=scratch, tracker=name)\n',
        "            os.chdir(here)\n            results = conformance_scenario(\n"
        "                lambda operation, **req: invoke_tracker(\n"
        '                    "operation." + operation, dict(req, root=here, tracker=name)\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_check_of_a_tracker_runs_alone_in_its_process",
        ],
    ),
    (
        "a name only asked for adopts a checkout",
        "dotdiw",
        "    name = tracker_name(root)\n    return adopted(ws) or",
        '    name = tracker_name(root) or "acme"\n    return adopted(ws) or',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_name_only_asked_for_does_not_adopt_a_checkout",
        ],
    ),
    (
        "create drops what the adapter said",
        "dotdiw",
        '        "summary": "Named %s." % (work or "the work") if code == 0 else made["summary"],\n',
        '        "summary": "Named %s." % (work or "the work") if code == 0 else "The tracker refused the create.",\n',
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_failed_create_says_what_the_adapter_said"],
    ),
    (
        "a forward extra's failure says nothing",
        "dotdiw",
        '        if response["status"] != "completed":\n            sys.stderr.write("%s: %s\\n" % (PROG, response["summary"]))\n        else:\n            sys.stdout.write(response.get("output") or "")\n',
        '        if response["status"] != "completed":\n            pass\n        else:\n            sys.stdout.write(response.get("output") or "")\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_forward_extra_that_prints_nothing_is_shown",
        ],
    ),
    (
        "a forward extra's output is not shown",
        "dotdiw",
        '        else:\n            sys.stdout.write(response.get("output") or "")\n        return\n'
        '    if response["status"] == "completed" and response.get("output"):',
        "        else:\n            pass\n        return\n"
        '    if response["status"] == "completed" and response.get("output"):',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_forward_extra_that_prints_nothing_is_shown",
        ],
    ),
    (
        "a failure of use is said twice",
        "dotdiw",
        '    if request.get("quiet"):\n        return  # whoever asked quietly says what it has to say\n',
        "",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_failure_of_use_is_said_once"],
    ),
    (
        "a tracker that cannot answer gives placeholder steps",
        "dotdiw",
        '    if shown["status"] != "completed":\n        raise CaptureSourceUnavailable(shown["summary"])',
        '    if shown["status"] != "completed":\n        return None',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_steps_from_work_are_refused_when_the_tracker_cannot_answer",
        ],
    ),
    (
        "an exit code of 256 passes as a failure",
        "dotdiw",
        "    elif failing == (code & 0xFF == 0):  # 256 is read as success by whatever ran this\n",
        "    elif failing == (code == 0):\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_an_exit_code_git_would_read_as_zero_is_refused",
        ],
    ),
    (
        "a second init changes the prefix under local",
        "dotdiw",
        "\"INSERT OR IGNORE INTO meta (key, value) VALUES ('prefix', ?)\", (prefix,)",
        "\"INSERT OR REPLACE INTO meta (key, value) VALUES ('prefix', ?)\", (prefix,)",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_second_init_keeps_the_prefix_under_local"],
    ),
    (
        "a pin that was not written is said to be",
        "dotdiw",
        "                if tracker_name(root) == pinned:\n                    done.append(\n",
        "                if True:\n                    done.append(\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_choice_that_could_not_be_pinned_is_not_said_to_be",
        ],
    ),
    (
        "formula new takes a flag with nothing after it",
        "dotdiw",
        '        if at == "" or frm == "":\n            title = ""  # says how it is used, as no title does\n',
        "",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_formula_new_with_a_flag_and_nothing_after_it_is_refused",
        ],
    ),
    (
        "a priority that is no number gives a traceback",
        "dotdiw",
        '                    if field == "priority" and not value.isdigit():\n',
        "                    if False:\n",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_priority_that_is_no_number_is_one_line"],
    ),
    (
        "the scenario reads a parent only with scope all",
        "dotdiw",
        'closed not in {i["id"] for i in ask("list-items", parent=held["a"]).get("items") or []}\n            and not ask("list-items", parent=held["a"]).get("items"),\n',
        "True,\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "a broken close reads as a broken list",
        "dotdiw",
        '        closed = held["closed"]\n',
        '        closed = held.get("closed")\n',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_failed_close_does_not_read_as_a_failed_list",
        ],
    ),
    (
        "any refusal under a parent is called a missing parent",
        "trackers/jira.py",
        ' and e.status in (400, 404) and fetch(request["parent"]) is None:\n',
        " and e.status in (400, 404):\n",
        ["test_jira.py", "TheHostedAdapter.test_a_pour_jira_refuses_partway_is_one_line"],
    ),
    (
        "formula pour stops answering",
        "dotdiw",
        'if len(argv) > 2 and argv[1] == "pour" and argv[0] in ("formula", "mol"):',
        'if len(argv) > 2 and argv[1] == "pour" and argv[0] in ("mol",):',
        ["test_dotdiw.py", "TheWordFormulaPour.test_it_pours_the_formula"],
    ),
    (
        "mol pour stops working once there is formula pour",
        "dotdiw",
        'if len(argv) > 2 and argv[1] == "pour" and argv[0] in ("formula", "mol"):',
        'if len(argv) > 2 and argv[1] == "pour" and argv[0] in ("formula",):',
        ["test_dotdiw.py", "TheWordFormulaPour.test_both_spellings_print_the_same"],
    ),
    (
        "formula pour drops --json",
        "dotdiw",
        '                    "json": bool(fields.get("json")),\n',
        '                    "json": False,\n',
        ["test_dotdiw.py", "TheWordFormulaPour.test_json_after_the_formula_prints_the_record"],
    ),
    (
        "formula pour with no formula is not told how it is used",
        "dotdiw",
        'if argv[:2] == ["formula", "pour"] and (len(argv) < 3 or argv[2].startswith("-")):',
        "if False:",
        ["test_dotdiw.py", "TheWordFormulaPour.test_with_no_formula_it_says_how_it_is_used"],
    ),
    (
        "create teaches mol pour where it should say formula pour",
        "dotdiw",
        '        "  Run it: %s formula pour %s"\n',
        '        "  Run it: %s mol pour %s"\n',
        ["test_dotdiw.py", "TheWordFormulaPour.test_what_dotdiw_prints_teaches_it"],
    ),
    (
        "formula list teaches mol pour where it should say formula pour",
        "dotdiw",
        'print("\\nRun one: %s formula pour <id>" % PROG)',
        'print("\\nRun one: %s mol pour <id>" % PROG)',
        ["test_dotdiw.py", "TheWordFormulaPour.test_what_dotdiw_prints_teaches_it"],
    ),
    (
        "learn teaches mol pour where it should say formula pour",
        "dotdiw",
        "   Run a formula:  %(p)s formula pour <formula-id>\n",
        "   Run a formula:  %(p)s mol pour <formula-id>\n",
        ["test_dotdiw.py", "TheWordFormulaPour.test_what_dotdiw_prints_teaches_it"],
    ),
    (
        "the declaration says formula pour and rewrites every adopted checkout",
        "dotdiw",
        "    %(p)s mol pour <id>    instantiate one as tracked, ordered steps\n",
        "    %(p)s formula pour <id>    instantiate one as tracked, ordered steps\n",
        ["test_dotdiw.py", "TheWordFormulaPour.test_the_declaration_stays_as_0_7_0_wrote_it"],
    ),
    (
        "mol pour prints a notice beside formula pour",
        "dotdiw",
        '    if len(argv) > 2 and argv[1] == "pour" and argv[0] in ("formula", "mol"):\n',
        '    if len(argv) > 2 and argv[1] == "pour" and argv[0] in ("formula", "mol"):\n'
        '        if argv[0] == "mol":\n'
        '            sys.stderr.write("mol pour is now formula pour\\n")\n',
        ["test_dotdiw.py", "TheWordFormulaPour.test_both_spellings_print_the_same"],
    ),
    (
        "learn claims you never type anything else",
        "dotdiw",
        "adds the fourth and puts the tracker behind one command, so you never type the\n"
        "tracker's own name.\n",
        "adds the fourth and puts all of them under one name, so you never type\nanything else.\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_learn_claims_only_the_trackers_own_name"],
    ),
    (
        "init does not say who a checked tracker acts as",
        "dotdiw",
        'if actor.get("verified"):',
        "if False:",
        ["test_dotdiw.py", "WhoATrackerActsAs.test_a_checked_name_is_said_once_at_init"],
    ),
    (
        "init names someone nobody checked",
        "dotdiw",
        'if actor.get("verified"):',
        "if actor:",
        ["test_dotdiw.py", "WhoATrackerActsAs.test_a_name_nobody_checked_is_not_said"],
    ),
    (
        "tracker use does not say who it acts as",
        "dotdiw",
        '    show_actor(response)\n    if response.get("previous"):\n',
        '    if response.get("previous"):\n',
        [
            "test_dotdiw.py",
            "WhoATrackerActsAs.test_a_checked_name_is_said_each_time_a_tracker_is_chosen",
        ],
    ),
    (
        "tracker use loses who the adoption asked",
        "dotdiw",
        '    actor = made.get("actor")\n',
        "    actor = None\n",
        [
            "test_dotdiw.py",
            "WhoATrackerActsAs.test_a_checked_name_is_said_each_time_a_tracker_is_chosen",
        ],
    ),
    (
        "tracker use asks nobody of a store already open",
        "dotdiw",
        '    if not made.get("created"):\n',
        "    if False:\n",
        ["test_jira.py", "TheHostedAdapter.test_tracker_use_names_the_account_and_never_its_email"],
    ),
    (
        "beads calls the name bd records checked",
        "dotdiw",
        'return {"name": name, "verified": False} if name else None',
        'return {"name": name, "verified": True} if name else None',
        ["test_dotdiw.py", "TheBeadsAdapter.test_it_says_who_bd_records_and_that_nobody_checked"],
    ),
    (
        "beads keeps the word me",
        "dotdiw",
        '            value = actor["name"] if actor else value\n',
        "            value = value\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_an_assignee_of_me_is_the_name_bd_records"],
    ),
    (
        "beads keeps the word me when it is typed with an equals sign",
        "dotdiw",
        '        out[at] = flag + "=" + value if at == i else value\n',
        "        out[at] = a if at == i else value\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_an_assignee_of_me_under_beads_is_the_name_bd_records",
        ],
    ),
    (
        "beads keeps the word me in an update as typed",
        "dotdiw",
        '    if args[:1] == ["update"]:\n',
        "    if False:\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_an_assignee_of_me_under_beads_is_the_name_bd_records",
        ],
    ),
    (
        "the record leaves the assignee out under local",
        "dotdiw",
        '        "assignee": row["assignee"],\n',
        "",
        ["test_dotdiw.py", "TheLocalAdapter.test_an_assignee_reads_back"],
    ),
    (
        "the record leaves the assignee out under beads",
        "dotdiw",
        '        "assignee": row.get("assignee"),\n',
        "",
        ["test_dotdiw.py", "TheBeadsAdapter.test_an_assignee_reads_back"],
    ),
    (
        "show hides who an item is assigned to",
        "dotdiw",
        'print("Assignee: %s" % item["assignee"])',
        "pass",
        ["test_dotdiw.py", "TheLocalCommandLine.test_show_says_who_an_item_is_assigned_to"],
    ),
    (
        "a move says nothing of the assignees it left",
        "dotdiw",
        '    left = response.get("assigneesLeft")\n',
        "    left = None\n",
        ["test_dotdiw.py", "WhoATrackerActsAs.test_a_move_says_how_many_assignees_it_left"],
    ),
    (
        "a move counts every item as having an assignee",
        "dotdiw",
        '"assigneesLeft": sum(1 for i in items if i.get("assignee")),',
        '"assigneesLeft": len(items),',
        ["test_dotdiw.py", "WhoATrackerActsAs.test_a_move_with_no_assignee_says_nothing_of_them"],
    ),
    (
        "jira sends the word me as an account id",
        "trackers/jira.py",
        'who = myself().get("accountId") if request["assignee"] == "me" else request["assignee"]',
        'who = request["assignee"]',
        ["test_jira.py", "TheHostedAdapter.test_an_assignee_of_me_is_the_account_behind_the_token"],
    ),
    (
        "jira shows the email address as the name",
        "trackers/jira.py",
        '"name": mine.get("displayName") or ident',
        '"name": mine.get("emailAddress") or ident',
        ["test_jira.py", "TheHostedAdapter.test_init_names_the_account_once_and_never_its_email"],
    ),
    (
        "jira does not ask for the assignee",
        "trackers/jira.py",
        'created,updated,comment,assignee,"',
        'created,updated,comment,"',
        ["test_jira.py", "TheHostedAdapter.test_an_assignee_of_me_is_the_account_behind_the_token"],
    ),
    (
        "a site that will not say who loses the tracker line of --version",
        "trackers/jira.py",
        '    except JiraError:\n        return None\n    ident = mine.get("accountId")\n',
        '    except ValueError:\n        return None\n    ident = mine.get("accountId")\n',
        ["test_jira.py", "TheHostedAdapter.test_a_site_that_will_not_say_who_leaves_the_line_out"],
    ),
    (
        "local answers a root as molecule",
        "dotdiw",
        '        "kind": "root" if row["kind"] in ("root", "molecule") else "task",\n',
        '        "kind": "molecule" if row["kind"] in ("root", "molecule") else "task",\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "an old store's molecule root reads as a task",
        "dotdiw",
        '        "kind": "root" if row["kind"] in ("root", "molecule") else "task",\n',
        '        "kind": "root" if row["kind"] == "root" else "task",\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_store_made_before_1_0_reads_its_molecule_roots_as_root",
        ],
    ),
    (
        "an old store's molecule root stays open after its last step",
        "dotdiw",
        '        if parent and parent["kind"] in ("root", "molecule"):\n',
        '        if parent and parent["kind"] == "root":\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_store_made_before_1_0_reads_its_molecule_roots_as_root",
        ],
    ),
    (
        "a root local pours stays open after its last step",
        "dotdiw",
        '        if parent and parent["kind"] in ("root", "molecule"):\n',
        '        if parent and parent["kind"] == "molecule":\n',
        ["test_dotdiw.py", "TheLocalAdapter.test_a_poured_root_closes_with_its_last_step"],
    ),
    (
        "beads answers its own type for a root",
        "dotdiw",
        '        else "root"\n        if row.get("issue_type") == "molecule"\n        else "task"\n',
        '        else row.get("issue_type") or "task"\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads makes its root an epic",
        "dotdiw",
        '        kind="molecule",\n        required=[guard] if guard else [],',
        '        kind="epic",\n        required=[guard] if guard else [],',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira answers a root as an epic",
        "trackers/jira.py",
        'else "root" if "root" in labels else "task"',
        'else "epic" if "root" in labels else "task"',
        ["test_jira.py", "TheHostedAdapter.test_it_passes_the_check_from_where_a_package_puts_it"],
    ),
    (
        "jira does not label its root",
        "trackers/jira.py",
        '        "labels": ["root"] if root else [],\n',
        '        "labels": [],\n',
        ["test_jira.py", "TheHostedAdapter.test_it_passes_the_check_from_where_a_package_puts_it"],
    ),
    (
        "a kind is passed to create-item",
        "dotdiw",
        '                "parent": request.get("parent"),\n            },\n        )\n    code = made.get("exitCode", 0 if made["status"] == "completed" else 1)\n',
        '                "parent": request.get("parent"),\n                "kind": "task",\n            },\n        )\n    code = made.get("exitCode", 0 if made["status"] == "completed" else 1)\n',
        ["test_promise.py", "TheTrackerDoor.test_create_item_takes_no_kind"],
    ),
    (
        "a move asks for the kind it read",
        "dotdiw",
        '                    "title": item["title"],\n                    "priority": item.get("priority"),\n',
        '                    "title": item["title"],\n                    "kind": item.get("kind"),\n                    "priority": item.get("priority"),\n',
        ["test_tracker.py", "MovingBetweenAdapters.test_every_pair_and_back"],
    ),
    (
        "a file written for interface 1 loads",
        "dotdiw",
        "    if declared != TRACKER_INTERFACE or isinstance(declared, bool):\n",
        "    if declared not in (1, TRACKER_INTERFACE) or isinstance(declared, bool):\n",
        ["test_promise.py", "TheTrackerDoor.test_a_module_says_which_interface_it_was_written_for"],
    ),
    (
        "a module that does not say its interface loads",
        "dotdiw",
        "        declared = 1  # written",
        "        declared = TRACKER_INTERFACE  # written",
        ["test_promise.py", "TheTrackerDoor.test_a_module_says_which_interface_it_was_written_for"],
    ),
    (
        "the notice skips a parent built by hand",
        "dotdiw",
        '        if p.get("kind") == "root":\n            continue\n        if len(ks) < HANDMADE_STEPS:\n',
        '        if p.get("kind") in ("root", "task"):\n            continue\n        if len(ks) < HANDMADE_STEPS:\n',
        [
            "test_dotdiw.py",
            "TheLocalCommandLine.test_the_notice_names_a_parent_built_by_hand_and_never_a_root",
        ],
    ),
    (
        "the notice names a poured root",
        "dotdiw",
        '        if p.get("kind") == "root":\n            continue\n        if len(ks) < HANDMADE_STEPS:\n',
        "        if False:\n            continue\n        if len(ks) < HANDMADE_STEPS:\n",
        [
            "test_dotdiw.py",
            "TheLocalCommandLine.test_the_notice_names_a_parent_built_by_hand_and_never_a_root",
        ],
    ),
    (
        "a poured root's title seeds a new formula's examples",
        "dotdiw",
        '        if r.get("kind") == "root":\n            continue\n        t = " ".join(str(r.get("title") or "").split())\n',
        '        t = " ".join(str(r.get("title") or "").split())\n',
        [
            "test_dotdiw.py",
            "TheLocalCommandLine.test_formula_new_seeds_named_work_and_never_a_root",
        ],
    ),
    (
        "the scenario takes a step of any kind",
        "dotdiw",
        '            all(k.get("kind", "task") == "task" for k in shown.get("children") or []),\n',
        "            True,\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "verify-using is matched",
        "dotdiw",
        '        rows = [(f["words"], f["where"], f["desc"], " ".join(f["examples"])) for f in forms]\n',
        '        rows = [(f["words"], f["where"], f["desc"] + " " + " ".join(f.get("verifyUsing") or []), " ".join(f["examples"])) for f in forms]\n',
        ["test_dotdiw.py", "TheMeansToProveARun.test_the_means_are_never_run_or_matched"],
    ),
    (
        "a command in verify-using is run",
        "dotdiw",
        '        print("Verify using:")\n        for value in means:\n            print("  %s" % value)\n',
        '        print("Verify using:")\n        for value in means:\n            print("  %s" % value)\n            if value.startswith("run:"):\n                os.system(value[4:])\n',
        ["test_dotdiw.py", "TheMeansToProveARun.test_the_means_are_never_run_or_matched"],
    ),
    (
        "the means are not shown after a pour",
        "dotdiw",
        '    means = response.get("verifyUsing") or []\n',
        "    means = []\n",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_a_pour_shows_the_means_and_the_root_keeps_them",
        ],
    ),
    (
        "the formula's description is not handed to pour-steps",
        "dotdiw",
        '                description=formula.get("desc") or None,\n',
        "                description=None,\n",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_a_pour_shows_the_means_and_the_root_keeps_them",
        ],
    ),
    (
        "the means are not handed to pour-steps",
        "dotdiw",
        '                verifyUsing=list(formula.get("verifyUsing") or []),',
        "                verifyUsing=[],",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_a_pour_shows_the_means_and_the_root_keeps_them",
        ],
    ),
    (
        "local keeps no means on its root",
        "dotdiw",
        '                    request["title"],\n                    request.get("description"),\n                    json.dumps(means) if means else None,\n',
        '                    request["title"],\n                    request.get("description"),\n                    None,\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local reads no means back",
        "dotdiw",
        '        item["verifyUsing"] = [str(m) for m in json.loads(kept)]\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads keeps no means on a root it makes",
        "dotdiw",
        '        means=request.get("verifyUsing") or [],\n    )\n    if said or not root_id:',
        "        means=[],\n    )\n    if said or not root_id:",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads reads no means back",
        "dotdiw",
        '    means = own.get("verifyUsing")\n',
        "    means = None\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira keeps no means on its root",
        "trackers/jira.py",
        '            "verifyUsing": list(request.get("verifyUsing") or []),\n        },\n        root=True,\n',
        "        },\n        root=True,\n",
        ["test_jira.py", "TheHostedAdapter.test_it_passes_the_check_from_where_a_package_puts_it"],
    ),
    (
        "jira reads no means back",
        "trackers/jira.py",
        '    description, means = read_verify_using(\n        plain(f["description"]) if f.get("description") else None\n    )\n',
        '    description, means = (plain(f["description"]) if f.get("description") else None), []\n',
        ["test_jira.py", "TheHostedAdapter.test_it_passes_the_check_from_where_a_package_puts_it"],
    ),
    (
        "check misses a file git does not track",
        "dotdiw",
        '            if path not in tracked and not any(p.startswith(path + "/") for p in tracked):\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_check_holds_a_file_of_this_repository_to_being_tracked",
        ],
    ),
    (
        "check holds another repository's file to this one",
        "dotdiw",
        '            if repository_of(url[len("git+") :]) not in remotes:\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_check_holds_a_file_of_this_repository_to_being_tracked",
        ],
    ),
    (
        "a remote in scp form names another repository",
        "dotdiw",
        '    if not m:\n        m = re.match(r"(?:[^@/]*@)?([^:/]+):(.*)", url)\n',
        '    if False:\n        m = re.match(r"(?:[^@/]*@)?([^:/]+):(.*)", url)\n',
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_check_holds_a_file_of_this_repository_to_being_tracked",
        ],
    ),
    (
        "a value longer than a line is read",
        "dotdiw",
        '    if "\\n" in value or "\\r" in value:\n',
        "    if False:\n",
        ["test_dotdiw.py", "TheMeansToProveARun.test_check_names_a_value_it_cannot_read"],
    ),
    (
        "a value in none of the forms is read",
        "dotdiw",
        '    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", value):\n        return None\n',
        "    if True:\n        return None\n",
        ["test_dotdiw.py", "TheMeansToProveARun.test_check_names_a_value_it_cannot_read"],
    ),
    (
        "run: with no command is read",
        "dotdiw",
        "        return None if value[4:].strip() else 'verify-using value \"run:\" names no command'\n",
        "        return None\n",
        ["test_dotdiw.py", "TheMeansToProveARun.test_check_names_a_value_it_cannot_read"],
    ),
    (
        "a repository named with no file is read",
        "dotdiw",
        '        if value.partition("#")[2].strip("/ "):\n            return None\n',
        "        if True:\n            return None\n",
        ["test_dotdiw.py", "TheMeansToProveARun.test_check_names_a_value_it_cannot_read"],
    ),
    (
        "a value that is not text is read",
        "dotdiw",
        '    if not isinstance(value, str) or not value.strip():\n        return "verify-using holds a value that is not text"\n',
        '    if False:\n        return "verify-using holds a value that is not text"\n',
        ["test_dotdiw.py", "TheMeansToProveARun.test_check_names_a_value_it_cannot_read"],
    ),
    (
        "tracker check leaves Beads without an actor in a fresh scratch store",
        "dotdiw",
        '            git(["config", "--local", "user.name", "Dotdiw tracker check"], scratch)\n',
        "",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_check_of_beads_leaves_the_checkout_as_it_was",
        ],
    ),
    (
        "tracker check does not hold the round trip",
        "dotdiw",
        '            (shown["item"].get("description"), shown["item"].get("verifyUsing")) == (said, means),\n',
        "            True,\n",
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_the_scenario_holds_what_the_other_commands_rely_on",
        ],
    ),
    (
        "formula list leaves the means out of its JSON",
        "dotdiw",
        '                        **({"verifyUsing": f["verifyUsing"]} if f.get("verifyUsing") else {}),\n',
        "",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_formula_list_carries_them_in_json_and_keeps_its_line",
        ],
    ),
    (
        "the starting file's helper reads no means back",
        "dotdiw",
        "    return description + NEWLINE * 2 + VERIFY_HEADING\n",
        "    return description\n",
        ["test_promise.py", "TheTrackerDoor.test_every_copy_of_the_helper_reads_back_what_it_kept"],
    ),
    (
        "a move drops the description",
        "dotdiw",
        '                "description": whole.get("description"),\n',
        '                "description": None,\n',
        ["test_tracker.py", "MovingBetweenAdapters.test_every_pair_and_back"],
    ),
    (
        "a move drops the means",
        "dotdiw",
        '                "verifyUsing": list(whole.get("verifyUsing") or []) or None,\n',
        '                "verifyUsing": None,\n',
        ["test_tracker.py", "MovingBetweenAdapters.test_every_pair_and_back"],
    ),
    (
        "a move reads an item from the listing alone",
        "dotdiw",
        '                wholes[item["id"]] = shown["item"]\n',
        '                wholes[item["id"]] = item\n',
        [
            "test_tracker.py",
            "AMoveShowsEachItemItMakes.test_the_description_and_the_means_move_as_shown",
        ],
    ),
    (
        "local keeps no means on an item it creates",
        "dotdiw",
        '                    parent,\n                    request.get("description"),\n                    json.dumps(means) if means else None,\n',
        '                    parent,\n                    request.get("description"),\n                    None,\n',
        ["test_dotdiw.py", "TheLocalAdapter.test_the_means_are_kept_in_a_column_of_their_own"],
    ),
    (
        "beads keeps no means on an item it creates",
        "dotdiw",
        '        metadata = beads_means({"metadata": given}, means)\n',
        '        metadata = beads_means({"metadata": given}, [])\n',
        ["test_dotdiw.py", "TheBeadsMetadata.test_the_means_are_kept_in_the_issues_metadata"],
    ),
    (
        "jira writes an issue's description raw",
        "trackers/jira.py",
        '    description = keep_verify_using(\n        request.get("description"), list(request.get("verifyUsing") or [])\n    )\n',
        '    description = request.get("description")\n',
        ["test_jira.py", "TheHostedAdapter.test_it_passes_the_check_from_where_a_package_puts_it"],
    ),
    (
        "the helper reads a description's own section as the means",
        "dotdiw",
        '    if not description or read_verify_using(description) == (description, []):\n        return description\n    return description + "\\n\\n" + VERIFY_HEADING\n',
        "    return description\n",
        ["test_promise.py", "TheTrackerDoor.test_every_copy_of_the_helper_reads_back_what_it_kept"],
    ),
    (
        "the helper takes the first section for the means",
        "dotdiw",
        '    at = text.rfind("\\n\\n" + VERIFY_HEADING)\n',
        '    at = text.find("\\n\\n" + VERIFY_HEADING)\n',
        ["test_promise.py", "TheTrackerDoor.test_every_copy_of_the_helper_reads_back_what_it_kept"],
    ),
    (
        "jira's helper reads a description's own section as the means",
        "trackers/jira.py",
        '    if not description or read_verify_using(description) == (description, []):\n        return description\n    return description + "\\n\\n" + VERIFY_HEADING\n',
        "    return description\n",
        ["test_promise.py", "TheTrackerDoor.test_every_copy_of_the_helper_reads_back_what_it_kept"],
    ),
    (
        "the benchmark compares no ids",
        "measurements/measure/rank_between.py",
        'ids = [f.get("formulaRef") for f in answer.get("surfaced") or []]',
        'ids = [f.get("formula") for f in answer.get("surfaced") or []]',
        ["test_promise.py", "TheRankingBenchmark.test_the_benchmark_compares_formula_ids"],
    ),
    (
        "the benchmark takes a ranking of nothing",
        "measurements/measure/rank_between.py",
        "        if not all(isinstance(i, str) and i for i in ids):\n",
        "        if False:\n",
        ["test_promise.py", "TheRankingBenchmark.test_the_benchmark_compares_formula_ids"],
    ),
    (
        "beads reads a value as an option",
        "dotdiw",
        "        i = at + 1\n",
        "        i += 1\n",
        ["test_dotdiw.py", "TheArgumentsBeadsIsGiven.test_a_value_is_never_read_as_an_option"],
    ),
    (
        "a root's type in capitals passes",
        "dotdiw",
        '        and str(given.get("type", "")).strip().lower() in BEADS_ROOT_TYPES\n',
        '        and str(given.get("type", "")).strip() in BEADS_ROOT_TYPES\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_only_a_pour_makes_a_root"],
    ),
    (
        "an update asks bd for a root",
        "dotdiw",
        '        reading.get("command") in (["update"], ["q"])\n',
        "        False\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_only_a_pour_makes_a_root"],
    ),
    (
        "the pass-through rewrites a typed description",
        "dotdiw",
        '            value = actor["name"] if actor else value\n        out[at] = flag + "=" + value if at == i else value\n',
        '            value = actor["name"] if actor else value\n        elif flag in ("-d", "--description"):\n            value = keep_verify_using(value, []) or ""\n        out[at] = flag + "=" + value if at == i else value\n',
        ["test_dotdiw.py", "TheArgumentsBeadsIsGiven.test_a_typed_description_reads_back_as_typed"],
    ),
    (
        "local storage reads a directory whose name starts with a dot",
        "dotdiw",
        '        dirs[:] = sorted(d for d in dirs if not d.startswith("."))\n',
        "        dirs[:] = sorted(dirs)\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_local_storage_leaves_out_dot_directories_and_symbolic_links",
        ],
    ),
    (
        "local storage follows a symbolic link",
        "dotdiw",
        "            if not name.endswith(FORMULA_SUFFIXES) or os.path.islink(path):\n",
        "            if not name.endswith(FORMULA_SUFFIXES):\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_local_storage_leaves_out_dot_directories_and_symbolic_links",
        ],
    ),
    (
        "local storage leaves out a formula git does not track",
        "dotdiw",
        "    rels = [os.path.relpath(p, root) for p in formula_files(root)]\n",
        '    rels = [os.path.relpath(p, root) for p in formula_files(root) if git(["ls-files", "--", p], root)]\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_an_uncommitted_formula_is_found_and_named_as_unshared",
        ],
    ),
    (
        "a provider's formula is listed without its suffix",
        "dotdiw",
        '                    "formulaRef": "%s-%s" % (ident, name),\n',
        '                    "formulaRef": ident,\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_provider_formula_carries_its_suffix_and_says_where_it_comes_from",
        ],
    ),
    (
        "a list of local formulas says in this repo",
        "dotdiw",
        '        print("%d formula%s:" % (len(forms), "" if len(forms) == 1 else "s"))\n',
        '        print("%d formula%s in this repo:" % (len(forms), "" if len(forms) == 1 else "s"))\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_a_list_of_local_formulas_has_the_one_header"],
    ),
    (
        "a module without show loads as a provider",
        "dotdiw",
        '        callable(operations.get(k)) for k in ("describe", "list", "show")\n',
        '        callable(operations.get(k)) for k in ("describe", "list")\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_registration_refuses_in_one_line_and_registers_nothing",
        ],
    ),
    (
        "a provider that declares list alone is registered",
        "dotdiw",
        '    if "list" not in answers or "show" not in answers:\n',
        "    if False:\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_registration_refuses_in_one_line_and_registers_nothing",
        ],
    ),
    (
        "a provider name of other characters is registered",
        "dotdiw",
        "    if not re.fullmatch(PROVIDER_NAME, name):\n",
        "    if False:\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_registration_refuses_in_one_line_and_registers_nothing",
        ],
    ),
    (
        "a taken provider name is registered over",
        "dotdiw",
        "        return next((n for n in names if n.lower() == name.lower()), None)\n",
        "        return next((n for n in names if n == name + name), None)\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_registration_refuses_in_one_line_and_registers_nothing",
        ],
    ),
    (
        "a provider is registered over a clashing local formula",
        "dotdiw",
        '                if not f.get("provider") and f["id"].endswith("-" + name)\n',
        "                if False\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_registration_waits_for_a_clashing_local_formula_to_migrate",
        ],
    ),
    (
        "check is silent on a local formula that reads like a provider's",
        "dotdiw",
        '            if f["id"].endswith("-" + name):\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_check_names_a_local_formula_that_reads_like_a_provider_formula",
        ],
    ),
    (
        "a failing provider is left out without a word",
        "dotdiw",
        '            left_out.append(listed["summary"])\n            continue\n',
        "            continue\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_a_failing_provider_is_left_out_in_one_line"],
    ),
    (
        "a removed provider stays registered",
        "dotdiw",
        '        entry = registry["providers"].pop(name, None)\n',
        '        entry = registry["providers"].get(name)\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_the_providers_list_and_remove"],
    ),
    (
        "a provider's formula is listed as data without its provider",
        "dotdiw",
        '                        **({"provider": f["provider"]} if f.get("provider") else {}),\n',
        "",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_provider_formula_carries_its_suffix_and_says_where_it_comes_from",
        ],
    ),
    (
        "learn leaves out registering a provider",
        "dotdiw",
        "  %(p)s formula provider register <name> <module> [--at <location>]\n",
        "",
        ["test_dotdiw.py", "TheFormulaProviders.test_learn_names_the_provider_commands"],
    ),
    (
        "the conventions say an uncommitted formula is not found",
        "dotdiw",
        "hold: it is\nfound on your file system alone, nobody else's `create` reaches it, and `check`\n",
        "hold: it does\nnot appear in `formula list`, nothing matches it against a title, and `check`\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_the_conventions_say_where_an_uncommitted_formula_is_found",
        ],
    ),
    (
        "each question in a run asks the providers again",
        "dotdiw",
        '        if name not in LISTED:\n            LISTED[name] = invoke("operation.list-provider-formulas", {"name": name})\n        listed = LISTED[name]\n',
        '        listed = invoke("operation.list-provider-formulas", {"name": name})\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_a_rebuilt_index_asks_no_provider_again"],
    ),
    (
        "a provider's id that is a path or a command is taken",
        "dotdiw",
        "            if not isinstance(ident, str) or not re.fullmatch(PROVIDER_FORMULA_ID, ident):\n",
        "            if not isinstance(ident, str):\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_provider_id_outside_its_shape_leaves_the_provider_out",
        ],
    ),
    (
        "the command printed to pour runs what the id holds",
        "dotdiw",
        '        % (PROG, shlex.quote(response.get("pourRef") or top[0]["formulaRef"])),\n',
        '        % (PROG, response.get("pourRef") or top[0]["formulaRef"]),\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_the_command_printed_to_pour_quotes_the_id"],
    ),
    (
        "the notice prints a title the shell reads",
        "dotdiw",
        '            % (PROG, shell_word(p["title"]), shlex.quote(p["workRef"])),\n',
        '            % (PROG, \'"%s"\' % p["title"], p["workRef"]),\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_the_notice_quotes_the_title_it_prints"],
    ),
    (
        "the nudge prints text the shell reads",
        "dotdiw",
        '        command = "%s formula new %s" % (PROG, shell_word(short))\n',
        "        command = '%s formula new \"%s\"' % (PROG, short)\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_the_nudge_quotes_the_text_it_prints"],
    ),
    (
        "a file name resolves before an exact id",
        "dotdiw",
        '    tiers: list[Callable[[dict[str, Any]], bool]] = [\n        lambda f: f["id"] == ident and (not owner or f.get("provider") == owner)\n    ]\n',
        "    tiers: list[Callable[[dict[str, Any]], bool]] = []\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_an_exact_id_comes_before_a_file_name"],
    ),
    (
        "two formulas under one id resolve to the first",
        "dotdiw",
        "    if len(matches) > 1:\n",
        "    if False:\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_two_formulas_under_one_id_are_refused"],
    ),
    (
        "a refused show is handed to the tracker",
        "dotdiw",
        '            if shown["status"] != "blocked" or shown.get("reason") != "formula-not-found":\n',
        '            if shown["status"] != "blocked":\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_two_formulas_under_one_id_are_refused"],
    ),
    (
        "a removed provider's suffix is handed to the tracker",
        "dotdiw",
        '            for n in sorted(set(registry["providers"]) | set(registry["removed"]))\n',
        '            for n in sorted(set(registry["providers"]))\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_removed_providers_formula_is_never_handed_to_the_tracker",
        ],
    ),
    (
        "a suffix its provider does not serve is handed to the tracker",
        "dotdiw",
        '            if len(ident) > len(n) + 1 and ident.endswith("-" + n)\n',
        "            if False\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_removed_providers_formula_is_never_handed_to_the_tracker",
        ],
    ),
    (
        "a refused id reaches the tracker at pour",
        "dotdiw",
        '    if not found and r.get("reason") in (\n        "ambiguous",\n',
        '    if False and r.get("reason") in (\n        "ambiguous",\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_removed_providers_formula_is_never_handed_to_the_tracker",
        ],
    ),
    (
        "a removal forgets the name it removed",
        "dotdiw",
        '        registry["removed"] = sorted(set(registry["removed"]) | {name})\n',
        '        registry["removed"] = sorted(registry["removed"])\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_removed_providers_formula_is_never_handed_to_the_tracker",
        ],
    ),
    (
        "a registration keeps its name among the removed",
        "dotdiw",
        '        registry["removed"] = [n for n in registry["removed"] if n != name]\n',
        '        registry["removed"] = list(registry["removed"])\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_removed_providers_formula_is_never_handed_to_the_tracker",
        ],
    ),
    (
        "a registration keeps the run's provider lists",
        "dotdiw",
        "        write_registry(registry)\n    LISTED.clear()\n    return {\n",
        "        write_registry(registry)\n    return {\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_one_run_forgets_its_index_when_the_registry_changes",
        ],
    ),
    (
        "a malformed entry is read with the rest",
        "dotdiw",
        "            if not isinstance(examples, list) or not all(isinstance(e, str) for e in examples):\n",
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_malformed_list_leaves_the_provider_out_and_create_succeeds",
        ],
    ),
    (
        "the sharing check reads the index git keeps",
        "dotdiw",
        '        set(git(["ls-tree", "-z", "--name-only", "HEAD", "--", *local], root).split("\\0"))\n',
        '        set(git(["ls-files", "-z", "--", *local], root).split("\\0"))\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_check_names_a_formula_head_does_not_hold"],
    ),
    (
        "a registration writes without the registry's lock",
        "dotdiw",
        "    with registry_lock():\n        registry = read_registry()\n        taken = taken_in(",
        "    with contextlib.nullcontext():\n        registry = read_registry()\n        taken = taken_in(",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_register_and_remove_hold_the_registry_lock_through_publication",
        ],
    ),
    (
        "a removal writes without the registry's lock",
        "dotdiw",
        "    with registry_lock():\n        registry = read_registry()\n        entry = ",
        "    with contextlib.nullcontext():\n        registry = read_registry()\n        entry = ",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_register_and_remove_hold_the_registry_lock_through_publication",
        ],
    ),
    (
        "a registration writes over a registry it did not read",
        "dotdiw",
        "    with registry_lock():\n        registry = read_registry()\n        taken = taken_in(",
        '    with registry_lock():\n        registry = {"providers": {}, "removed": []}\n        taken = taken_in(',
        ["test_dotdiw.py", "TheFormulaProviders.test_two_registrations_at_once_keep_both"],
    ),
    (
        "a directory store is recorded as it was typed",
        "dotdiw",
        '        if isinstance(said, dict) and isinstance(said.get("location"), str) and said["location"]:\n',
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_directory_store_is_resolved_at_registration",
        ],
    ),
    (
        "a directory store that is gone answers no formulas",
        "dotdiw",
        "    if not location or not os.path.isdir(location):\n",
        "    if not location:\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_directory_store_is_resolved_at_registration",
        ],
    ),
    (
        "every lookup reads the provider's whole catalog",
        "dotdiw",
        '            ref = held["formulaRef"]\n',
        '            ref = held["formulaRef"]\n            invoke("operation.show-provider-formula", {"root": root, "name": name, "ident": ref[: -len(name) - 1]})\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_each_provider_is_asked_once_in_a_run"],
    ),
    (
        "the providers' list hides a registration that cannot answer",
        "dotdiw",
        '        if said.get("provider"):\n            providers.append(said["provider"])\n        else:\n',
        '        if said.get("provider"):\n            providers.append(said["provider"])\n        elif False:\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_a_registration_that_cannot_answer_is_listed"],
    ),
    (
        "local storage opens a FIFO as a formula",
        "dotdiw",
        "            if os.path.isfile(path):  # a FIFO or a device is never opened\n",
        "            if True:\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_local_storage_reads_regular_files_alone"],
    ),
    (
        "a provider's suffix falls back to a file name",
        "dotdiw",
        "    if not owner:\n        tiers += [\n",
        "    if True:\n        tiers += [\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_providers_suffix_never_falls_back_to_a_file_name",
        ],
    ),
    (
        "a path is matched by its file's name first",
        "dotdiw",
        '            lambda f: not f.get("provider") and f["rel"] == rel,\n',
        "            lambda f: False,\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_an_exact_path_comes_before_a_file_name"],
    ),
    (
        "check reads only the formulas that parse",
        "dotdiw",
        '    local = sorted({g["rel"] for g in forms if not g.get("provider")} | set(unparsed))\n',
        '    local = sorted({g["rel"] for g in forms if not g.get("provider")})\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_check_names_a_formula_that_does_not_parse"],
    ),
    (
        "check is silent on a formula that does not parse",
        "dotdiw",
        "        if rel in unparsed:\n",
        "        if False:\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_check_names_a_formula_that_does_not_parse"],
    ),
    (
        "the index keeps no file it could not parse",
        "dotdiw",
        "            unparsed.append(rel)\n",
        "            pass\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_check_names_a_formula_that_does_not_parse"],
    ),
    (
        "a run's index forgets the files it could not parse",
        "dotdiw",
        '            "unparsed": list(scope.unparsed.get(root, [])),\n',
        '            "unparsed": [],\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_check_names_a_formula_that_does_not_parse"],
    ),
    (
        "a local formula takes a provider's reserved id",
        "dotdiw",
        '        lambda f: f["id"] == ident and (not owner or f.get("provider") == owner)\n',
        '        lambda f: f["id"] == ident\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_local_formula_never_takes_a_providers_suffix",
        ],
    ),
    (
        "check is silent on a local formula with a removed provider's suffix",
        "dotdiw",
        '    reserved = sorted(set(registry["providers"]) | set(registry["removed"]))\n',
        '    reserved = sorted(set(registry["providers"]))\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_local_formula_never_takes_a_providers_suffix",
        ],
    ),
    (
        "the pour hint names an id another formula answers to",
        "dotdiw",
        '            pour_ref = first["rel"]\n',
        '            pour_ref = first["id"]\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_the_pour_hint_pours_the_formula_it_shows"],
    ),
    (
        "the pour hint misses an id two formulas share",
        "dotdiw",
        '            or sum(1 for f in forms if f["id"] == first["id"]) > 1\n',
        "            or False\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_the_pour_hint_pours_the_formula_it_shows"],
    ),
    (
        "the pour hint is printed from the id alone",
        "dotdiw",
        '        % (PROG, shlex.quote(response.get("pourRef") or top[0]["formulaRef"])),\n',
        '        % (PROG, shlex.quote(top[0]["formulaRef"])),\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_the_pour_hint_pours_the_formula_it_shows"],
    ),
    (
        "a path hint is read as an option",
        "dotdiw",
        '            if pour_ref.startswith("-"):\n                pour_ref = "./" + pour_ref\n',
        '            if False:\n                pour_ref = "./" + pour_ref\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_the_pour_hint_is_never_read_as_an_option"],
    ),
    (
        "an id hint is read as an option",
        "dotdiw",
        '            or first["id"].startswith("-")\n',
        "            or False\n",
        ["test_dotdiw.py", "TheFormulaProviders.test_the_pour_hint_is_never_read_as_an_option"],
    ),
    (
        "a command other than init puts an earlier adoption right",
        "dotdiw",
        '        left = invoke("operation.undo-earlier-adoption", {"root": root, "tracker": tracker})\n',
        '        left = invoke("operation.undo-earlier-adoption", {"root": root, "tracker": tracker, "apply": True})\n',
        ["test_dotdiw.py", "Repair.test_only_init_puts_an_earlier_adoption_right"],
    ),
    (
        "a command runs while an earlier adoption is left",
        "dotdiw",
        '        if left["exitCode"] != 0:\n            return int(left["exitCode"])\n',
        '        if False:\n            return int(left["exitCode"])\n',
        ["test_dotdiw.py", "Repair.test_only_init_puts_an_earlier_adoption_right"],
    ),
    (
        "init leaves an earlier adoption as it was",
        "dotdiw",
        '    undone = invoke(\n        "operation.undo-earlier-adoption", {"root": root, "tracker": tracker, "apply": True}\n    )\n',
        '    undone = invoke(\n        "operation.undo-earlier-adoption", {"root": root, "tracker": tracker}\n    )\n',
        ["test_dotdiw.py", "Repair.test_repair_hands_the_hooks_back"],
    ),
    (
        "init adopts an in-tree tracker before it is put right",
        "dotdiw",
        '    undone = invoke(\n        "operation.undo-earlier-adoption", {"root": root, "tracker": tracker, "apply": True}\n    )\n    if undone["status"] != "completed":\n        return {"status": "failed", "summary": undone["summary"], "exitCode": 1}\n    made = invoke(\n        "operation.adopt-repository",\n        {"root": root, "prefix": request.get("prefix"), "tracker": tracker},\n    )\n',
        '    made = invoke(\n        "operation.adopt-repository",\n        {"root": root, "prefix": request.get("prefix"), "tracker": tracker},\n    )\n    undone = invoke(\n        "operation.undo-earlier-adoption", {"root": root, "tracker": tracker, "apply": True}\n    )\n    if undone["status"] != "completed":\n        return {"status": "failed", "summary": undone["summary"], "exitCode": 1}\n',
        ["test_dotdiw.py", "Repair.test_init_upgrades_an_in_tree_adoption"],
    ),
    (
        "a tree tracker not adopted stops nothing",
        "dotdiw",
        '            stopped = (\n                "the tracker kept in the tree could not be adopted under the home: %s"\n',
        '            stopped = None and (\n                "the tracker kept in the tree could not be adopted under the home: %s"\n',
        ["test_dotdiw.py", "Repair.test_init_stops_where_the_tree_tracker_cannot_be_adopted"],
    ),
    (
        "init adopts on after what was left stopped it",
        "dotdiw",
        '    if undone["status"] != "completed":\n',
        "    if False:\n",
        ["test_dotdiw.py", "Repair.test_init_stops_where_the_tree_tracker_cannot_be_adopted"],
    ),
    (
        "init says nothing when it stops",
        "dotdiw",
        '    if response["status"] in ("blocked", "failed"):\n        sys.stderr.write("%s: %s\\n" % (PROG, response["summary"]))\n        return\n    done, made = response["undone"], response.get("adopted")\n',
        '    if response["status"] == "blocked":\n        sys.stderr.write("%s: %s\\n" % (PROG, response["summary"]))\n        return\n    done, made = response["undone"], response.get("adopted")\n',
        ["test_dotdiw.py", "Repair.test_init_stops_where_the_tree_tracker_cannot_be_adopted"],
    ),
    (
        "the local upgrade changes a store unasked",
        "dotdiw",
        '        if not request.get("apply"):\n            return dict(nothing, summary="The store is %s." % "; ".join(left), pending=left)\n',
        '        if False:\n            return dict(nothing, summary="The store is %s." % "; ".join(left), pending=left)\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_store_made_before_3_0_is_brought_up_to_date_when_init_asks",
        ],
    ),
    (
        "the local upgrade leaves a section in its description",
        "dotdiw",
        '                if description != row["description"] or means:\n',
        "                if False:\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_store_made_before_3_0_is_brought_up_to_date_when_init_asks",
        ],
    ),
    (
        "the beads upgrade moves nothing",
        "dotdiw",
        "        if not text or (description == text and not means):\n            continue\n",
        "        if True:\n            continue\n",
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_a_workspace_poured_into_before_3_0_is_brought_up_to_date_when_init_asks",
        ],
    ),
    (
        "a store bd opens starts with its means unmoved",
        "dotdiw",
        "    beads_moved(store)\n    return {\n",
        "    return {\n",
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_a_workspace_poured_into_before_3_0_is_brought_up_to_date_when_init_asks",
        ],
    ),
    (
        "undo-earlier-adoption never asks the adapter keeping the store",
        "dotdiw",
        "    if checkout_adopted(root) and stopped is None:\n        # Brought up to date under the lock a write of an item holds from\n",
        "    if False:\n        # Brought up to date under the lock a write of an item holds from\n",
        [
            "test_dotdiw.py",
            "TheLocalCommandLine.test_init_brings_a_store_an_earlier_version_kept_up_to_date",
        ],
    ),
    (
        "the beads upgrade moves an issue it marked again",
        "dotdiw",
        '        if own is not None and own.get("meansMoved"):\n',
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_an_upgrade_cut_short_is_taken_up_where_it_stopped",
        ],
    ),
    (
        "the beads upgrade marks no issue it moved",
        "dotdiw",
        '            "--metadata=" + beads_means(row, means, moved=True),\n',
        '            "--metadata=" + beads_means(row, means),\n',
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_an_upgrade_cut_short_is_taken_up_where_it_stopped",
        ],
    ),
    (
        "an upgrade that fails stops nothing",
        "dotdiw",
        '        elif apply and kept.get("reason") != "unsupported":\n',
        "        elif False:\n",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_init_stops_where_the_beads_store_cannot_be_brought_up_to_date",
        ],
    ),
    (
        "a beads record reads a dotdiw value of the issue's own as its own",
        "dotdiw",
        '    own = beads_own(row) or {}\n    guard = own.get("guard") if isinstance(own.get("guard"), str) else None\n',
        '    own = beads_metadata(row).get(BEADS_KEY) or {}\n    guard = own.get("guard") if isinstance(own.get("guard"), str) else None\n',
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_a_dotdiw_value_of_the_issues_own_is_left_as_it_is",
        ],
    ),
    (
        "the beads upgrade reads a dotdiw value of the issue's own as a mark",
        "dotdiw",
        '        if own is not None and own.get("meansMoved"):\n',
        '        if (beads_metadata(row).get(BEADS_KEY) or {}).get("meansMoved"):\n',
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_a_dotdiw_value_of_the_issues_own_is_left_as_it_is",
        ],
    ),
    (
        "the beads upgrade moves the means beside a value of the issue's own",
        "dotdiw",
        '        if own is None:\n            kept.append(str(row.get("id")))\n            continue\n',
        "",
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_a_dotdiw_value_of_the_issues_own_is_left_as_it_is",
        ],
    ),
    (
        "the beads upgrade says nothing of an issue it left as given",
        "dotdiw",
        "        + ([beads_left_as_given(kept)] if kept else []),\n",
        "        + [],\n",
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_a_dotdiw_value_of_the_issues_own_is_left_as_it_is",
        ],
    ),
    (
        "the beads adapter takes a dotdiw null of the issue's own for its own",
        "dotdiw",
        "    if BEADS_KEY not in held:\n",
        "    if held.get(BEADS_KEY) is None:\n",
        [
            "test_dotdiw.py",
            "TheBeadsMetadata.test_a_dotdiw_value_of_the_issues_own_is_left_as_it_is",
        ],
    ),
    (
        "the notice reads the first 300 items alone",
        "dotdiw",
        '        "operation.list-items", {"root": root, "tracker": request.get("tracker"), "scope": "all"}\n',
        '        "operation.list-items", {"root": root, "tracker": request.get("tracker"), "scope": "all", "limit": 300}\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_the_notice_the_past_titles_and_from_read_every_item",
        ],
    ),
    (
        "the past titles stop at 300 items",
        "dotdiw",
        '        "operation.list-items", {"root": root, "tracker": tracker, "scope": "all"}\n    )\n    if listed["status"] != "completed":\n        return []\n',
        '        "operation.list-items", {"root": root, "tracker": tracker, "scope": "all", "limit": 300}\n    )\n    if listed["status"] != "completed":\n        return []\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_the_notice_the_past_titles_and_from_read_every_item",
        ],
    ),
    (
        "formula new --from reads the first 300 items alone",
        "dotdiw",
        '    listed = invoke_tracker(\n        "operation.list-items", dict(where, scope="all", **({"run": scope} if scope else {}))\n    )\n    if listed["status"] != "completed":\n        raise CaptureSourceUnavailable(listed["summary"])\n    rows = list(\n        {\n            r["id"]: r for r in [*(listed.get("items") or []), *(shown.get("children") or [])]\n        }.values()\n    )\n',
        '    listed = invoke_tracker(\n        "operation.list-items", dict(where, scope="all", limit=300, **({"run": scope} if scope else {}))\n    )\n    if listed["status"] != "completed":\n        raise CaptureSourceUnavailable(listed["summary"])\n    rows = listed.get("items") or []\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_the_notice_the_past_titles_and_from_read_every_item",
        ],
    ),
    (
        "a pour under beads answers its step ids sorted",
        "dotdiw",
        "    member_ids = [ids[step_named(step)] for step in steps]",
        "    member_ids = sorted(ids.values())",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_under_beads_a_pour_answers_its_steps_in_the_formulas_order",
        ],
    ),
    (
        "a pour under beads that fails after its root names nothing it made",
        "dotdiw",
        '                    " under %s" % root_ref if root_ref else "",',
        '                    "",',
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_under_beads_a_pour_that_fails_after_its_root_names_it",
        ],
    ),
    (
        "beads create reads a title as a flag",
        "dotdiw",
        '        "create",\n        "--title=" + title,\n        "--type=task",\n',
        '        "create",\n        title,\n        "--type=task",\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_title_that_reads_like_a_flag_is_kept_as_given"],
    ),
    (
        "beads create reads a description as a flag",
        "dotdiw",
        '        argv += ["--parent=" + parent]\n    if description:\n        argv += ["--description=" + description]\n',
        '        argv += ["--parent=" + parent]\n    if description:\n        argv += [description]\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_title_that_reads_like_a_flag_is_kept_as_given"],
    ),
    (
        "beads pour reads the root's title as a flag",
        "dotdiw",
        '    root_id, said = allocate(\n        request["title"],',
        '    root_id, said = allocate(\n        request["title"].lstrip("-"),',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_title_that_reads_like_a_flag_is_kept_as_given"],
    ),
    (
        "beads pour reads a step's title as a flag",
        "dotdiw",
        '        key, said = allocate(\n            step["title"],',
        '        key, said = allocate(\n            step["title"].lstrip("-"),',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_title_that_reads_like_a_flag_is_kept_as_given"],
    ),
    (
        "beads pour reads the root's description as a flag",
        "dotdiw",
        '        description=request.get("description") or "",\n        means=request.get("verifyUsing") or [],',
        '        description=(request.get("description") or "").lstrip("-"),\n        means=request.get("verifyUsing") or [],',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_title_that_reads_like_a_flag_is_kept_as_given"],
    ),
    (
        "local pours steps that share an id",
        "dotdiw",
        '    pick_steps = {step_named(step) for step in steps if "pick" in step}\n    if pick_steps or any("pickAfter" in step or "pickOrdinal" in step for step in steps):\n        try:\n            validate_pick_plan(steps)\n        except ValueError as error:\n            return failed_as(PourStepsResponse, "bad-pick", "%s Nothing was poured." % error)\n    if not steps:\n        return {\n            "status": "failed",\n            "reason": "no-steps",\n            "exitCode": 1,\n            "summary": "No steps to pour.",\n        }\n    shared = shared_step_id(steps)\n',
        '    pick_steps = {step_named(step) for step in steps if "pick" in step}\n    if pick_steps or any("pickAfter" in step or "pickOrdinal" in step for step in steps):\n        try:\n            validate_pick_plan(steps)\n        except ValueError as error:\n            return failed_as(PourStepsResponse, "bad-pick", "%s Nothing was poured." % error)\n    if not steps:\n        return {\n            "status": "failed",\n            "reason": "no-steps",\n            "exitCode": 1,\n            "summary": "No steps to pour.",\n        }\n    shared = None\n',
        ["test_dotdiw.py", "TheLocalAdapter.test_steps_that_share_an_id_pour_nothing"],
    ),
    (
        "beads pours steps that share an id",
        "dotdiw",
        '    picks = any({"pick", "pickAfter", "pickOrdinal"} & step.keys() for step in steps)\n    if not steps:\n        return {\n            "status": "failed",\n            "reason": "no-steps",\n            "exitCode": 1,\n            "summary": "No steps to pour.",\n        }\n    shared = shared_step_id(steps)\n',
        '    picks = any({"pick", "pickAfter", "pickOrdinal"} & step.keys() for step in steps)\n    if not steps:\n        return {\n            "status": "failed",\n            "reason": "no-steps",\n            "exitCode": 1,\n            "summary": "No steps to pour.",\n        }\n    shared = None\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_steps_that_share_an_id_pour_nothing"],
    ),
    (
        "a cut-short beads pour leaves out the steps it made",
        "dotdiw",
        '            "stepIds": list(made.values()),\n            "stepIdsByKey": made,\n',
        '            "stepIds": [],\n            "stepIdsByKey": {},\n',
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_under_beads_a_pour_that_fails_after_its_root_names_it",
        ],
    ),
    (
        "formula pour --json drops a pour cut short",
        "dotdiw",
        '    if request.get("json") and (allocations or called):\n',
        '    if request.get("json") and (allocations or called) and response["status"] == "completed":\n',
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_under_beads_a_pour_that_fails_after_its_root_names_it",
        ],
    ),
    (
        "formula pour --json says nothing of a pour cut short",
        "dotdiw",
        '        print(json.dumps(answer, indent=2, ensure_ascii=False))\n        if response["status"] != "completed":\n',
        "        print(json.dumps(answer, indent=2, ensure_ascii=False))\n        if False:\n",
        [
            "test_dotdiw.py",
            "TheMeansToProveARun.test_under_beads_a_pour_that_fails_after_its_root_names_it",
        ],
    ),
    (
        "jira pours steps that share an id",
        "trackers/jira.py",
        "        if named in seen or scoped in authored:\n",
        "        if False:\n",
        ["test_jira.py", "TheTable.test_steps_that_share_an_id_pour_nothing"],
    ),
    (
        "a cut-short jira pour names no root",
        "trackers/jira.py",
        "            return cut_short(step)\n",
        "            return step\n",
        ["test_jira.py", "TheHostedAdapter.test_a_pour_jira_refuses_partway_is_one_line"],
    ),
    (
        "a Jira issue made and not read back keeps no key",
        "trackers/jira.py",
        '        return refusal, key\n    key = issue["key"]',
        '        return refusal, None\n    key = issue["key"]',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_pour_names_what_jira_made_and_could_not_read_back",
        ],
    ),
    (
        "a Jira pour whose root was not read back names no root",
        "trackers/jira.py",
        "        if root_id is None:\n            return made\n",
        "        if True:\n            return made\n",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_pour_names_what_jira_made_and_could_not_read_back",
        ],
    ),
    (
        "a cut-short Jira pour leaves out a step it made",
        "trackers/jira.py",
        '        if key is not None:\n            ids[s["id"]] = (step.get("item") or {}).get("id") or key\n            native_steps[s["id"]] = step_receipt["id"]\n        if step["status"] != "completed":\n            return cut_short(step)\n',
        '        if key is not None and step["status"] == "completed":\n            ids[s["id"]] = (step.get("item") or {}).get("id") or key\n            native_steps[s["id"]] = step_receipt["id"]\n        if step["status"] != "completed":\n            return cut_short(step)\n',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_pour_names_what_jira_made_and_could_not_read_back",
        ],
    ),
    (
        "a Jira create made and not read back hides its key",
        "trackers/jira.py",
        '        refusal["summary"] = "Jira made %s and could not read it back: %s" % (\n            key,\n            refusal["summary"],\n        )',
        '        refusal["summary"] = "The allocated issue could not be read back."',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_create_names_what_jira_made_and_could_not_read_back",
        ],
    ),
    (
        "a pour hands the tracker a file",
        "dotdiw",
        '                verifyUsing=list(formula.get("verifyUsing") or []),',
        '                verifyUsing=list(formula.get("verifyUsing") or []),\n                path=os.path.join(root, r["path"]) if found else None,',
        [
            "test_dotdiw.py",
            "WhatAModuleGetsWrong.test_a_pour_hands_the_tracker_the_formula_and_no_file",
        ],
    ),
    (
        "a pour hands the tracker steps that share an id",
        "dotdiw",
        "    shared = shared_step_id(top)\n",
        "    shared = None\n",
        [
            "test_promise.py",
            "TheTrackerDoor.test_a_formula_whose_steps_share_an_id_never_reaches_the_tracker",
        ],
    ),
    (
        "a pour reads its formula's file again",
        "dotdiw",
        "        if body\n        else {}\n    )\n",
        '        if body and not r.get("path")\n        else (load_formula(root, r["path"]) if found else None) or {}\n    )\n',
        ["test_promise.py", "TheTrackerDoor.test_a_pour_pours_the_formula_its_lookup_selected"],
    ),
    (
        "every operation shares the last one's reading of the formulas",
        "dotdiw",
        "    finally:\n        SCOPE.reset(begun)\n        GATE.leave()\n",
        "    finally:\n        GATE.leave()\n",
        ["test_promise.py", "TheTrackerDoor.test_every_pour_reads_the_formula_afresh"],
    ),
    (
        "create takes a flag of bd's own",
        "dotdiw",
        '        elif a.startswith("-") and a != "-":\n            return fields, words, "%s is not one of its flags" % a\n',
        '        elif a.startswith("-") and a != "-":\n            words.append(a)\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "a flag with no value after it takes nothing",
        "dotdiw",
        '                if i + 1 >= len(args) or args[i + 1].startswith("-") and args[i + 1] != "-":\n                    return fields, words, "%s needs a value" % a\n',
        '                if i + 1 >= len(args) or args[i + 1].startswith("-") and args[i + 1] != "-":\n                    break\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "create takes a second title",
        "dotdiw",
        "        elif len(words) >= positionals:\n",
        "        elif False:\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "create -q surfaces what rides along with the create",
        "dotdiw",
        '                quiet=quiet or json_out or bool(os.environ.get("DOTDIW_NO_HINTS")),\n',
        '                quiet=json_out or bool(os.environ.get("DOTDIW_NO_HINTS")),\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "a flag of create's takes the next flag for its value",
        "dotdiw",
        '                if i + 1 >= len(args) or args[i + 1].startswith("-") and args[i + 1] != "-":\n',
        "                if i + 1 >= len(args):\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "--tracker takes the next flag for its name",
        "dotdiw",
        '            if not given or given.startswith("-"):\n',
        "            if not given:\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "--tracker last runs on under a name of its own",
        "dotdiw",
        '            given = argv[i + 1] if i + 1 < len(argv) else ""\n',
        '            given = argv[i + 1] if i + 1 < len(argv) else "local"\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "--tracker= with no name falls to the default",
        "dotdiw",
        "            missing = missing or not name\n",
        "            missing = missing\n",
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "a --tracker given no name runs on",
        "dotdiw",
        '    if missing:\n        sys.stderr.write("%s: --tracker needs a value, as --tracker <name>.\\n" % PROG)\n',
        '    if False:\n        sys.stderr.write("%s: --tracker needs a value, as --tracker <name>.\\n" % PROG)\n',
        ["test_dotdiw.py", "TheLocalCommandLine.test_create_pour_and_init_read_their_own_flags"],
    ),
    (
        "a module written for the interface before this one loads",
        "dotdiw",
        "    if declared != TRACKER_INTERFACE or isinstance(declared, bool):\n",
        "    if declared not in (TRACKER_INTERFACE - 1, TRACKER_INTERFACE) or isinstance(declared, bool):\n",
        ["test_promise.py", "TheTrackerDoor.test_a_module_says_which_interface_it_was_written_for"],
    ),
    (
        "a completed create carries no record",
        "dotdiw",
        '    if response["status"] == "completed":\n        for key in TRACKER_ANSWERS.get(operation, ()):\n',
        "    if False:\n        for key in TRACKER_ANSWERS.get(operation, ()):\n",
        [
            "test_promise.py",
            "TheTrackerDoor.test_a_create_or_a_pour_without_its_record_is_the_adapters_mistake",
        ],
    ),
    (
        "a provider's formula outside its shape is taken",
        "dotdiw",
        '        if not isinstance(ident, str) or not ident or not isinstance(title, str) or not title:\n            raise ValueError("a step has no id or no title")\n',
        '        if False:\n            raise ValueError("a step has no id or no title")\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_provider_formula_outside_its_shape_is_refused",
        ],
    ),
    (
        "a provider module written for another interface loads",
        "dotdiw",
        '    if not isinstance(info, dict) or info.get("interface") != PROVIDER_INTERFACE:\n',
        "    if not isinstance(info, dict):\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_provider_written_for_another_interface_is_refused",
        ],
    ),
    (
        "a pour drops the formula its lookup answered",
        "dotdiw",
        '    body = r.get("formula") if found else None\n    formula = (\n',
        "    body = None\n    formula = (\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_provider_formula_is_data_and_nothing_is_written_for_it",
        ],
    ),
    (
        "formula show leaves a provider's means out",
        "dotdiw",
        '            "verify-using": body["verifyUsing"],\n',
        "",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_a_provider_formula_is_data_and_nothing_is_written_for_it",
        ],
    ),
    (
        "the lookup's answer has no room for a provider's formula",
        "dotdiw",
        '        "body": "FindAHeldProcedure",\n        "visibility": "external-facing",\n        "request": (\n            "ask", "correlationId", "formulaRef", "ident", "json", "root",\n            "sourceRefs",\n        ),\n        "requestRequired": (\n            "ask", "root",\n        ),\n        "response": (\n            "exitCode", "formula", "formulaCount", "formulaRef", "formulas",\n',
        '        "body": "FindAHeldProcedure",\n        "visibility": "external-facing",\n        "request": (\n            "ask", "correlationId", "formulaRef", "ident", "json", "root",\n            "sourceRefs",\n        ),\n        "requestRequired": (\n            "ask", "root",\n        ),\n        "response": (\n            "exitCode", "formulaCount", "formulaRef", "formulas",\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_the_lookup_answers_a_providers_formula_as_resolve_does",
        ],
    ),
    (
        "a provider's description is defaulted",
        "dotdiw",
        '    description = body.get("description")\n',
        '    description = body.get("description") or ""\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_nothing_a_provider_gives_is_replaced_by_a_default",
        ],
    ),
    (
        "a provider's verifyUsing is defaulted",
        "dotdiw",
        "    if means is None:\n"
        "        # A provider with title and description fields alone keeps the means\n",
        "    if not means:\n"
        "        # A provider with title and description fields alone keeps the means\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_nothing_a_provider_gives_is_replaced_by_a_default",
        ],
    ),
    (
        "a provider's steps are defaulted",
        "dotdiw",
        '    steps = body.get("steps")\n',
        '    steps = body.get("steps") or []\n',
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_nothing_a_provider_gives_is_replaced_by_a_default",
        ],
    ),
    (
        "a provider step's needs are defaulted",
        "dotdiw",
        "        needs = [] if needs is None else needs\n",
        "        needs = needs or []\n",
        [
            "test_dotdiw.py",
            "TheFormulaProviders.test_nothing_a_provider_gives_is_replaced_by_a_default",
        ],
    ),
    (
        "the lookup answers a local formula as its file reads now",
        "dotdiw",
        '    body: FormulaBody = {\n        "description": found["desc"],\n        "verifyUsing": list(found["verifyUsing"]),\n        "steps": list(found["steps"]),\n    }',
        '    body: FormulaBody = {\n        "description": (load_formula(root, found["rel"]) or found)["desc"],\n        "verifyUsing": list((load_formula(root, found["rel"]) or found)["verifyUsing"]),\n        "steps": list((load_formula(root, found["rel"]) or found)["steps"]),\n    }',
        ["test_promise.py", "TheTrackerDoor.test_a_pour_pours_the_formula_its_lookup_selected"],
    ),
    (
        "formula show prints a file in the tree as data",
        "dotdiw",
        '    body = r.get("formula")\n    if body and not r.get("path"):\n',
        '    body = r.get("formula")\n    if body:\n',
        ["test_dotdiw.py", "TheFormulaProviders.test_an_exact_path_comes_before_a_file_name"],
    ),
    (
        "a step's claim is kept off its step",
        "dotdiw",
        '                if claim is not None:\n                    step["claim"] = claim\n',
        "                if claim is not None:\n                    pass\n",
        ["test_promise.py", "AStepsClaim.test_a_claim_is_read_onto_its_step_in_the_formula_record"],
    ),
    (
        "a claim that is not a table is read",
        "dotdiw",
        '    if not isinstance(said, dict):\n        return None, "the claim of step %s is not a table" % step\n',
        '    if False:\n        return None, "the claim of step %s is not a table" % step\n',
        ["test_promise.py", "AStepsClaim.test_a_claim_that_cannot_be_read_is_left_off_and_named"],
    ),
    (
        "a claim is read with no statement",
        "dotdiw",
        '    if not isinstance(statement, str) or not statement.strip():\n        return None, "the claim of step %s has no statement" % step\n',
        '    if False:\n        return None, "the claim of step %s has no statement" % step\n',
        ["test_promise.py", "AStepsClaim.test_a_claim_that_cannot_be_read_is_left_off_and_named"],
    ),
    (
        "a key with no colon is read as a slot",
        "dotdiw",
        '        label = str(key)[:-1] if str(key).endswith(":") else None\n',
        '        label = str(key).rstrip(":")\n',
        ["test_promise.py", "AStepsClaim.test_a_claim_that_cannot_be_read_is_left_off_and_named"],
    ),
    (
        "a slot's label is not held to kebab-case",
        "dotdiw",
        "        if label is None or not CLAIM_LABEL.match(label):\n",
        "        if label is None:\n",
        ["test_promise.py", "AStepsClaim.test_a_claim_that_cannot_be_read_is_left_off_and_named"],
    ),
    (
        "a slot may hold a value",
        "dotdiw",
        "        if value != {}:\n",
        "        if False:\n",
        ["test_promise.py", "AStepsClaim.test_a_claim_that_cannot_be_read_is_left_off_and_named"],
    ),
    (
        "a placeholder may name no slot",
        "dotdiw",
        "        if name not in slots:\n            return None, (\n",
        "        if False:\n            return None, (\n",
        ["test_promise.py", "AStepsClaim.test_a_claim_that_cannot_be_read_is_left_off_and_named"],
    ),
    (
        "check does not name a claim it cannot read",
        "dotdiw",
        '        for what in f.get("claimUnread") or []:\n            probs.append(("formula", f["rel"], what))\n',
        '        for what in []:\n            probs.append(("formula", f["rel"], what))\n',
        ["test_promise.py", "AStepsClaim.test_a_claim_that_cannot_be_read_is_left_off_and_named"],
    ),
    (
        "a provider's claim is left off its step",
        "dotdiw",
        '            step["claim"] = held_claim(ident, claim)\n',
        "            pass\n",
        ["test_promise.py", "AStepsClaim.test_a_providers_answer_carries_a_steps_claim"],
    ),
    (
        "a provider's claim is taken whatever keys it holds",
        "dotdiw",
        '    if not isinstance(said, dict) or set(said) - {"statement", "slots"}:\n',
        "    if not isinstance(said, dict):\n",
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_claim_outside_its_shape_refuses_the_formula",
        ],
    ),
    (
        "a provider's claim may have no statement",
        "dotdiw",
        '    if not isinstance(statement, str) or not statement.strip():\n        raise ValueError("the claim of step %s has no statement" % step)\n',
        '    if False:\n        raise ValueError("the claim of step %s has no statement" % step)\n',
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_claim_outside_its_shape_refuses_the_formula",
        ],
    ),
    (
        "a provider's slots are not held to kebab-case",
        "dotdiw",
        "    if not isinstance(slots, list) or not all(\n        isinstance(s, str) and CLAIM_LABEL.match(s) for s in slots\n    ):\n",
        "    if not isinstance(slots, list) or not all(\n        isinstance(s, str) for s in slots\n    ):\n",
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_claim_outside_its_shape_refuses_the_formula",
        ],
    ),
    (
        "a provider's claim may name a slot twice",
        "dotdiw",
        "    if len(set(slots)) != len(slots):\n",
        "    if False:\n",
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_claim_outside_its_shape_refuses_the_formula",
        ],
    ),
    (
        "a provider's placeholder may name no slot",
        "dotdiw",
        "        if name not in slots:\n            raise ValueError(\n",
        "        if False:\n            raise ValueError(\n",
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_claim_outside_its_shape_refuses_the_formula",
        ],
    ),
    (
        "a pour hands the tracker no claim",
        "dotdiw",
        '        out["claim"] = step["claim"]\n',
        "        pass\n",
        ["test_promise.py", "TheTrackerDoor.test_a_pour_hands_the_tracker_each_steps_claim"],
    ),
    (
        "local pours a step without its claim",
        "dotdiw",
        '                        json.dumps(s["claim"]) if s.get("claim") else None,\n',
        "                        None,\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local pours a step without its id",
        "dotdiw",
        '                        root_id,\n                        s["id"],\n',
        "                        root_id,\n                        None,\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local reads no step back",
        "dotdiw",
        '        item["step"] = row["step"]\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local reads no claim back",
        "dotdiw",
        '        item["claim"] = json.loads(row["claim"])\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local reads no values back",
        "dotdiw",
        '        item["values"] = json.loads(row["claim_values"])\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local creates an item without the values a move carries",
        "dotdiw",
        "                    json.dumps(values) if values else None,\n",
        "                    None,\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local records no values",
        "dotdiw",
        '                (json.dumps(values) if values else None, local_now(), request["id"]),\n',
        '                (None, local_now(), request["id"]),\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "a label given empty is kept",
        "dotdiw",
        "            if at is not None:\n                out.pop(at)\n",
        "            pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "a label given again is added twice",
        "dotdiw",
        '            out[at] = {"label": v["label"], "text": v["text"]}\n',
        '            out.append({"label": v["label"], "text": v["text"]})\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "labels not given are dropped",
        "dotdiw",
        '    out: list[ClaimValue] = [{"label": v["label"], "text": v["text"]} for v in held]\n',
        "    out: list[ClaimValue] = []\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "a store 3.0.0 made gets no place for claims",
        "dotdiw",
        '                for column in ("step", "claim", "claim_values", "run"):\n',
        "                for column in ():\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_store_made_by_3_0_takes_step_claims_when_init_asks",
        ],
    ),
    (
        "beads pours a step without its claim",
        "dotdiw",
        '            for field in ("whenChoice", "choice", "claim", "calls")',
        '            for field in ("whenChoice", "choice", "calls")',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads reads no claim back",
        "dotdiw",
        '        item["claim"] = own["claim"]\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads reads no values back",
        "dotdiw",
        '        item["values"] = [{"label": label, "text": text} for _, label, text in kept]\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads creates an item without what a move carries",
        "dotdiw",
        "    moved: dict[str, Any] = {\n"
        '        k: request[k] for k in ("step", "claim", "run", "within", "calls") if request.get(k)\n'
        "    }\n",
        "    moved: dict[str, Any] = {}\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira pours a step without its claim",
        "trackers/jira.py",
        '                "claim": s.get("claim"),\n',
        '                "claim": None,\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira reads no values back",
        "trackers/jira.py",
        '        out["values"] = values\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira lists children without their claims",
        "trackers/jira.py",
        "children[current] = public_record(issue)",
        'children[current] = {k: v for k, v in public_record(issue).items() if k != "claim"}',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_step_poured_shows_its_claim_among_its_roots_children_as_a_search_reads_it",
        ],
    ),
    (
        "jira keeps no values",
        "trackers/jira.py",
        '        call("PUT", target.path("properties", name), body)\n\n\nFIELDS',
        "        pass\n\n\nFIELDS",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "a label not in kebab-case is recorded",
        "dotdiw",
        '    bad = [v["label"] for v in values if not CLAIM_LABEL.match(v["label"])]\n',
        "    bad: list[str] = []\n",
        ["test_promise.py", "AStepsRun.test_nothing_is_recorded_where_it_should_not_be"],
    ),
    (
        "a step with no claim takes values",
        "dotdiw",
        '        if not item.get("claim"):\n            return {\n                "status": "failed",\n                "reason": "no-claim",',
        '        if False:\n            return {\n                "status": "failed",\n                "reason": "no-claim",',
        ["test_promise.py", "AStepsRun.test_nothing_is_recorded_where_it_should_not_be"],
    ),
    (
        "a closed step takes values",
        "dotdiw",
        '        if item["status"] == "closed":\n            return {\n                "status": "failed",\n                "reason": "step-closed",\n',
        '        if False:\n            return {\n                "status": "failed",\n                "reason": "step-closed",\n',
        ["test_promise.py", "AStepsRun.test_nothing_is_recorded_where_it_should_not_be"],
    ),
    (
        "a step reads its own run as if it were the root",
        "dotdiw",
        '    if member and member.get("run"):\n        its_run = str(member["run"])\n',
        '    if False:\n        its_run = str(member["run"])\n',
        ["test_promise.py", "AStepsRun.test_values_are_recorded_and_the_run_read_back"],
    ),
    (
        "Jira migration allocates an unheld run root",
        "trackers/jira.py",
        '        if request.get("publicationPending"):\n',
        "        if False:\n",
        ["test_jira.py", "ACallMoves.test_pending_migration_is_held_on_a_fresh_jira_checkout"],
    ),
    (
        "migration accepts a published member without a source allocation identity",
        "dotdiw",
        "                if member and (\n"
        '                    identity != member.get("allocationIdentity")\n'
        "                    or not identity\n"
        '                    and item["id"] in published_runs.get(owner or "", ())\n'
        "                ):\n",
        "                if False:\n",
        [
            "test_jira.py",
            "ACallMoves.test_migration_rejects_replaced_local_source_or_destination_allocation",
        ],
    ),
    (
        "a missing Local publication member still certifies a run",
        "dotdiw",
        "                original, missing = local_publication(conn, run, omitted)\n",
        "                original, missing = local_publication(conn, run, omitted)\n                missing = None\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_deleted_or_reused_step_allocation_cannot_certify_a_run",
        ],
    ),
    (
        "a flat Jira run can close without a publication receipt",
        "trackers/jira.py",
        "        return original is None or len(original) != expected\n",
        "        return False\n",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_flat_publication_failure_holds_work_and_lost_reply_reconciles_native_keys",
        ],
    ),
    (
        "a value that is not simple fills the means",
        "dotdiw",
        "                if len(values) == 1 and CLAIM_SIMPLE.match(value := values.pop()):\n",
        "                if len(values) == 1 and (value := values.pop()):\n",
        [
            "test_promise.py",
            "AStepsRun.test_a_value_that_is_not_simple_fills_the_claim_and_not_the_means",
        ],
    ),
    (
        "a placeholder left open is not named",
        "dotdiw",
        "            if m.group(0) not in left:\n                left.append(m.group(0))\n",
        "            pass\n",
        ["test_promise.py", "AStepsRun.test_values_are_recorded_and_the_run_read_back"],
    ),
    (
        "the journey answers no run",
        "dotdiw",
        '    out: RecordWhatAStepFoundResponse = {\n        "status": read["status"],\n        "summary": read["summary"],\n        "exitCode": read.get("exitCode") or 0,\n    }\n    if read.get("run"):\n        out["run"] = read["run"]\n    if read.get("reason"):\n        out["reason"] = read["reason"]\n    return out',
        '    out: RecordWhatAStepFoundResponse = {\n        "status": read["status"],\n        "summary": read["summary"],\n        "exitCode": read.get("exitCode") or 0,\n    }\n    pass\n    if read.get("reason"):\n        out["reason"] = read["reason"]\n    return out',
        ["test_promise.py", "AStepsRun.test_values_are_recorded_and_the_run_read_back"],
    ),
    (
        "claim reads nothing from standard input",
        "dotdiw",
        "        if not lines and not sys.stdin.isatty():\n",
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_lines_on_standard_input_are_recorded_the_same_way",
        ],
    ),
    (
        "claim records a line that is not label: value",
        "dotdiw",
        "            if colon and CLAIM_LABEL.match(label.strip()):\n",
        "            if colon:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_a_line_that_is_not_label_value_refuses_the_whole_input",
        ],
    ),
    (
        "a pour names no claimed step",
        "dotdiw",
        '        if claim and made.get(s["id"]):\n',
        "        if False:\n",
        ["test_promise.py", "TheTrackerDoor.test_a_pour_names_each_claimed_step_it_made"],
    ),
    (
        "the pour prints no claim",
        "dotdiw",
        '    for c in response.get("claims") or [] if not request.get("json") else []:\n',
        "    for c in []:\n",
        ["test_dotdiw.py", "TheClaimCommand.test_the_pour_says_how_to_record_each_claim"],
    ),
    (
        "dotdiw's own commands answer no --help",
        "dotdiw",
        '    if helped and ("--help" in argv[1:] or "-h" in argv[1:]):\n',
        "    if False:\n",
        ["test_dotdiw.py", "TheHelpOfDotdiwsOwnCommands.test_each_own_command_answers_help"],
    ),
    (
        "a Jira issue whose claim was not kept hides its key",
        "trackers/jira.py",
        '            out["summary"] = "Jira made %s and could not keep its claim: %s" % (key, out["summary"])\n            return out, key\n',
        '            out["summary"] = "Jira made %s and could not keep its claim: %s" % (key, out["summary"])\n            return out, None\n',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_pour_whose_claim_jira_cannot_keep_names_what_it_made",
        ],
    ),
    (
        "a provider's description keeps its means",
        "dotdiw",
        '        kept, means = read_verify_using(description.rstrip("\\n"))\n',
        "        kept, means = description, []\n",
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_descriptions_are_read_into_the_same_model",
        ],
    ),
    (
        "a step's description names no id",
        "dotdiw",
        '            told["id"] = line[len("Step ID:") :].strip()\n',
        "            pass\n",
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_descriptions_are_read_into_the_same_model",
        ],
    ),
    (
        "a step's description names no needs",
        "dotdiw",
        '            told["needs"] = [n.strip() for n in line[len("Needs:") :].split(",") if n.strip()]\n',
        "            pass\n",
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_descriptions_are_read_into_the_same_model",
        ],
    ),
    (
        "a step's description holds no claim",
        "dotdiw",
        '            told["claim"] = {\n',
        '            told["unread"] = {\n',
        [
            "test_promise.py",
            "AStepsClaim.test_a_providers_descriptions_are_read_into_the_same_model",
        ],
    ),
    (
        "formula show answers a provider's claim in the record's form",
        "dotdiw",
        '                claim.update({"%s:" % label: {} for label in s["claim"]["slots"]})\n',
        '                claim["slots"] = s["claim"]["slots"]\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_formula_show_answers_a_providers_claim_in_the_form_a_file_takes",
        ],
    ),
    (
        "a means' placeholder splits at its first dot",
        "dotdiw",
        '                step, dot, label = name.rpartition(".")\n',
        '                step, dot, label = name.partition(".")\n',
        ["test_promise.py", "AStepsRun.test_a_step_id_with_a_dot_names_its_step_in_the_means"],
    ),
    (
        "check names no means placeholder",
        "dotdiw",
        "            if label not in claimed.get(step_id, []):\n",
        "            if False:\n",
        [
            "test_promise.py",
            "AStepsClaim.test_check_names_a_means_placeholder_that_names_no_claimed_slot",
        ],
    ),
    (
        "a run's steps are its root's children",
        "dotdiw",
        '    listed = invoke_tracker("operation.list-items", dict(where, scope="all", run=run_address))\n',
        '    listed = dict(shown, items=shown.get("children"))\n',
        ["test_promise.py", "AStepsRun.test_a_step_moved_in_from_another_run_is_left_out"],
    ),
    (
        "a move leaves the run behind",
        "dotdiw",
        '                "run": ids.get(whole["run"]) if whole.get("run") else None,\n',
        '                "run": None,\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_a_move_carries_the_claims_their_values_and_their_run",
        ],
    ),
    (
        "a move leaves the values behind",
        "dotdiw",
        '                "values": list(whole.get("values") or []) or None,\n',
        '                "values": None,\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_a_move_carries_the_claims_their_values_and_their_run",
        ],
    ),
    (
        "a move leaves the claim behind",
        "dotdiw",
        '                "claim": whole.get("claim"),\n',
        '                "claim": None,\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_a_move_carries_the_claims_their_values_and_their_run",
        ],
    ),
    (
        "local pours a step without its run",
        "dotdiw",
        '                        json.dumps(s["claim"]) if s.get("claim") else None,\n'
        "                        root_id,\n",
        '                        json.dumps(s["claim"]) if s.get("claim") else None,\n'
        "                        None,\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "local reads no run back",
        "dotdiw",
        '        item["run"] = row["run"]\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads pours a step without its run",
        "dotdiw",
        '            "pouredKey": name,\n            "run": root_id,',
        '            "pouredKey": name,',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads reads no run back",
        "dotdiw",
        '        item["run"] = own["run"]\n',
        "        pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads puts every value under one key",
        "dotdiw",
        '    return BEADS_VALUE + label.replace("-", "_")\n',
        '    return BEADS_VALUE + "all"\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_claims_values_are_kept_under_keys_of_their_own"],
    ),
    (
        "jira pours a step without its run",
        "trackers/jira.py",
        '                "run": root_id,\n            },\n            run_origin=receipt,\n',
        '                "run": None,\n            },\n            run_origin=None,\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira reads no run back",
        "trackers/jira.py",
        '    for name in ("run", "within", "calls", "guard"):\n',
        '    for name in ("within", "calls", "guard"):\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira keeps every write under one property",
        "trackers/jira.py",
        '    return "%s%020d.v2-%s" % (WRITE, moment, os.urandom(4).hex())\n',
        '    return WRITE + "0"\n',
        ["test_jira.py", "TheHostedAdapter.test_a_writer_of_other_labels_keeps_what_it_recorded"],
    ),
    (
        "jira shows a step without its values",
        "trackers/jira.py",
        "children[current] = public_record(issue)",
        "children[current] = public_record(dict(issue, properties={}))",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_ready_gives_the_etag_show_and_list_give_for_an_issue_with_values",
        ],
    ),
    (
        "a step is read in the run of the parent it stands under",
        "dotdiw",
        '    if member and member.get("run"):\n        its_run = str(member["run"])\n',
        '    if member and member.get("parent"):\n        its_run = str(member["parent"])\n',
        [
            "test_promise.py",
            "AStepsRun.test_a_step_moved_away_is_read_in_the_run_it_was_poured_in",
        ],
    ),
    (
        "a step moved under another run's root is read in that run",
        "dotdiw",
        '    if member and member.get("run"):\n        its_run = str(member["run"])\n',
        '    if member and member.get("parent"):\n        its_run = str(member["parent"])\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_a_run_reads_only_the_steps_it_poured",
        ],
    ),
    (
        "a run is read from its root's children on the command line",
        "dotdiw",
        '    listed = invoke_tracker("operation.list-items", dict(where, scope="all", run=run_address))\n',
        '    listed = dict(shown, items=shown.get("children"))\n',
        ["test_dotdiw.py", "TheClaimCommand.test_a_run_reads_only_the_steps_it_poured"],
    ),
    (
        "local lists every item in a run",
        "dotdiw",
        '    if request.get("run") is not None:\n'
        '        where.append("run = ?")\n'
        '        args.append(request["run"])\n',
        "",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads lists every item in a run",
        "dotdiw",
        '    run, limit = request.get("run"), request.get("limit") or 0',
        '    run, limit = None, request.get("limit") or 0',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira lists every item in a run",
        "trackers/jira.py",
        '    run = request.get("run")\n    under = request.get("parent")',
        '    run = None\n    under = request.get("parent")',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira lists a step without its values",
        "trackers/jira.py",
        'pick_sources = full_project_rows(request.get("root"), project, sources)',
        'pick_sources = {i["key"]: i for i in sources}',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_with_values_and_no_step_lists_as_it_shows",
        ],
    ),
    (
        "migrate writes a step before the root of its run",
        "dotdiw",
        '                    or waits(item, "run")\n                    or waits(item, "within")\n',
        '                    or waits(item, "within")\n',
        ["test_dotdiw.py", "TheClaimCommand.test_a_move_writes_each_runs_root_before_its_steps"],
    ),
    (
        "migrate writes runs that wait on each other",
        "dotdiw",
        "                if not cut:\n                    stuck = sorted(",
        "                if not cut:\n                    cut = left\n                if False:\n                    stuck = sorted(",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_runs_that_wait_on_each_other_stop_the_move_unwritten",
        ],
    ),
    (
        "a root closes while a step of its run is open, under local",
        "dotdiw",
        '    return "(parent = ? OR run = ? OR ? IS NULL)"\n',
        '    return "(parent = ? OR NULL = ? OR ? IS NULL)"\n',
        ["test_dotdiw.py", "TheClaimCommand.test_a_run_closes_after_every_step_poured_in_it"],
    ),
    (
        "a root closes while a step of its run is open, under beads",
        "dotdiw",
        "        if poured:\n",
        '        poured = [i for i in poured if before.get(i, {}).get("run") != ident]\n        if poured:\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_named_by_its_short_id_is_held_as_by_its_full_one",
        ],
    ),
    (
        "a root closes while a step of its run is open, under jira",
        "trackers/jira.py",
        '                out.append(c["id"])\n    return out\n\n\nclass IssueTarget',
        '                out.append(c["id"])\n'
        '    return [child for child in out if every.get(child, {}).get("run") != key]\n\n\nclass IssueTarget',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_was_written_elsewhere_holds_a_close_by_what_a_search_finds",
        ],
    ),
    (
        "a molecule may close before any step of it",
        "contracts/named-work-found-its-procedure.cesc.yaml",
        "  - relationId: relation.a-step-closed-before-completed\n"
        "    before: step_closed\n"
        "    after: completed\n"
        "    quantifier: exists\n"
        "    meaning: enables\n"
        "    requiredEvidence:\n"
        "      anyOf:\n"
        "        - sameCaseKey\n",
        "",
        ["poa", "antitrace.run-closed-before-its-steps"],
    ),
    (
        "jira reads the writes newest first",
        "trackers/jira.py",
        "    names = complete_writes(properties)\n",
        "    names = list(reversed(complete_writes(properties)))\n",
        ["test_jira.py", "TheHostedAdapter.test_a_write_is_read_after_every_write_the_step_held"],
    ),
    (
        "jira names a write for now, behind a later one",
        "trackers/jira.py",
        "    moment = max([time.time_ns() // 1000] + [m + 1 for m in moments])\n",
        "    moment = time.time_ns() // 1000\n",
        ["test_jira.py", "TheHostedAdapter.test_a_write_is_read_after_every_write_the_step_held"],
    ),
    (
        "jira keeps a label written empty",
        "trackers/jira.py",
        '                held.pop(str(v.get("label")), None)\n',
        "                pass\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "migrate leaves a parent it set late unset",
        "dotdiw",
        '            out = update_copy(ident, {"parent": ids[parent]})\n',
        '            out = {"status": "completed"}\n',
        ["test_dotdiw.py", "TheClaimCommand.test_a_root_under_its_own_step_keeps_that_parent"],
    ),
    (
        "migrate forgets which items wait for their parent",
        "dotdiw",
        '                if early:\n                    unparented.append(item["id"])\n',
        "",
        ["test_dotdiw.py", "TheClaimCommand.test_a_root_under_its_own_step_keeps_that_parent"],
    ),
    (
        "check looks in git for a file a claim names",
        "dotdiw",
        "            if CLAIM_PLACEHOLDER.search(path):\n"
        "                continue  # a claimed slot names it, so it is known once the run records it\n",
        "",
        ["test_dotdiw.py", "TheMeansToProveARun.test_check_leaves_a_file_a_claim_names_to_the_run"],
    ),
    (
        "the tracker door lets a request value outside its type",
        "dotdiw",
        '    kinds = record_kinds(spec["requestType"])\n'
        "    for key, value in request.items():\n"
        "        hold_value(operation, key, value, kinds[key], words=False)\n"
        "    name, adapter = resolve_tracker(request)\n",
        "    name, adapter = resolve_tracker(request)\n",
        [
            "test_promise.py",
            "TheTrackerDoor.test_a_request_value_outside_its_type_raises_before_an_adapter_answers",
        ],
    ),
    (
        "the tracker door holds an enum's word in a request to its words",
        "dotdiw",
        "        hold_value(operation, key, value, kinds[key], words=False)\n",
        "        hold_value(operation, key, value, kinds[key])\n",
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "the pass-through closes a root while a step of its run is open",
        "dotdiw",
        "                standing = what_stands_open(ident, every[ident], before, earlier, held, every)",
        "                standing = []",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_the_command_line_holds_a_root_while_a_step_of_its_run_is_open",
        ],
    ),
    (
        "a root may come to wait on what waits on it",
        "dotdiw",
        "        if waiter == item or (waits is not None and waiter in waits):\n",
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_edge_by_any_name_makes_a_root_wait_on_itself",
        ],
    ),
    (
        "what an item waits on leaves out its run",
        "dotdiw",
        "            for above in stands_under(i):\n",
        '            for above in (i.get("parent"),):\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_edge_by_any_name_makes_a_root_wait_on_itself",
        ],
    ),
    (
        "a need is never held at the command line",
        "dotdiw",
        '        return "checked", None, edge_pairs(words[0], needs.pop(), options.get("type")), []\n',
        '        return "as-it-is", None, [], []\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_edge_by_any_name_makes_a_root_wait_on_itself",
        ],
    ),
    (
        "local leaves the root of a moved step's run open",
        "dotdiw",
        '        for column in ("run", "within_item"):\n',
        '        for column in ("within_item",):\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_the_last_step_closes_the_root_of_its_run_wherever_it_stands",
        ],
    ),
    (
        "jira leaves the root of a moved step's run open",
        "trackers/jira.py",
        '((item.get("parent"), True), (item.get("run"), False))',
        '((item.get("parent"), True),)',
        [
            "test_jira.py",
            "TheHostedAdapter.test_the_last_step_closes_the_root_of_its_run_wherever_it_stands",
        ],
    ),
    (
        "local lists every item in an empty run",
        "dotdiw",
        '    if request.get("run") is not None:\n        where.append("run = ?")\n',
        '    if request.get("run"):\n        where.append("run = ?")\n',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "beads lists every item in an empty run",
        "dotdiw",
        '    run, limit = request.get("run"), request.get("limit") or 0',
        '    run, limit = request.get("run") or None, request.get("limit") or 0',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "jira lists every item in an empty run",
        "trackers/jira.py",
        '    run = request.get("run")\n    under = request.get("parent")',
        '    run = request.get("run") or None\n    under = request.get("parent")',
        ["test_tracker.py", "EveryAdapterPresent.test_the_scenario_passes_on_every_adapter"],
    ),
    (
        "the log vouches for every close of a molecule",
        "dotdiw",
        '                        everyStepClosed=set(poured[ident].get("stepIds") or []) <= shut,\n',
        "                        everyStepClosed=True,\n",
        [
            "test_promise.py",
            "TheWitnessLogUnderLocal.test_a_root_closed_before_the_log_saw_every_step_is_no_valid_story",
        ],
    ),
    (
        "a molecule closed early completes its story",
        "contracts/named-work-found-its-procedure.cesc.yaml",
        "  - relationId: relation.every-step-closed-before-the-molecule\n"
        "    before: completed\n"
        "    after: closed_early\n"
        "    quantifier: exists\n"
        "    meaning: enables\n"
        "    requiredEvidence:\n"
        "      anyOf:\n"
        "        - sameCaseKey\n",
        "",
        ["poa", "antitrace.run-closed-with-a-step-unclosed"],
    ),
    (
        "the pass-through reports closed what its words name",
        "dotdiw",
        '            closed, notes = what_the_close_closed(\n                common, closing, every, out.get("markedIds"), out.get("exitCode", 1) != 0, holds\n            )\n',
        "            closed, notes = list(closing), []\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_another_writer_made_first_is_not_this_ones",
        ],
    ),
    (
        "done closes a root unheld",
        "dotdiw",
        '    path = [word] if word in top["subcommands"] else beads_command([word], root)\n',
        '    path = [word] if word in top["subcommands"] else None\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "an option before the verb hides it",
        "dotdiw",
        '    while i < len(args) and args[i].startswith("-") and args[i] not in ("-", "--"):\n',
        "    while False:\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "a short id is held as no item",
        "dotdiw",
        '            read[word] = str((shown.get("item") or {}).get("id") or word)\n',
        "            read[word] = word\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "an update to closed is no close",
        "dotdiw",
        '        return "checked", words if status == "closed" else None, edges, words\n',
        '        return "checked", None, edges, words\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "a forced close passes an open child",
        "dotdiw",
        "                standing = what_stands_open(ident, every[ident], before, earlier, held, every)\n",
        "                standing = what_stands_open(ident, every[ident], before, earlier, held, every)\n"
        '                standing = [i for i in standing if before.get(i, {}).get("parent") != ident]\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "a forced close passes an open need",
        "dotdiw",
        "                standing = what_stands_open(ident, every[ident], before, earlier, held, every)\n",
        "                standing = what_stands_open(ident, every[ident], before, earlier, held, every)\n"
        '                standing = [i for i in standing if i not in (every[ident].get("needs") or [])]\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "a close runs where the tracker cannot be read",
        "dotdiw",
        '            elif listed.get("reason") not in TRACKER_CANNOT_ANSWER:\n                failed = dict(listed)\n                failed["summary"] = (\n                    "Nothing ran: the work\'s membership could not be verified',
        '            elif False:\n                failed = dict(listed)\n                failed["summary"] = (\n                    "Nothing ran: the work\'s membership could not be verified',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_does_not_run_where_the_tracker_cannot_be_read",
        ],
    ),
    (
        "a close by another command stands",
        "dotdiw",
        "        waiting = what_stands_open(ident, now[ident], standing, set(), held, {**now, **standing})\n        if waiting:",
        "        waiting = what_stands_open(ident, now[ident], standing, set(), held, {**now, **standing})\n        if False:",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_what_a_close_closed_over_an_open_step_is_opened_again",
        ],
    ),
    (
        "the pass-through leaves the root of a run open",
        "dotdiw",
        "    follows = closes_that_follow(common, follow_members, {**before, **now}, standing, keep, held)\n",
        "    follows: list[Response] = []\n",
        [
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_pass_through_preserves_the_leaf_close_and_never_writes_an_unchecked_root",
        ],
    ),
    (
        "a module's root is left open",
        "dotdiw",
        "                answers += closes_that_follow(common, closed, records, None, holds)\n",
        "",
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_through_dotdiw_a_modules_root_closes_with_its_last_step",
        ],
    ),
    (
        "a parent no pour made closes with its last child",
        "dotdiw",
        '            if must_be_root and record.get("kind") != "root":\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_through_dotdiw_a_modules_root_closes_with_its_last_step",
        ],
    ),
    (
        "local waits by needs alone",
        "dotdiw",
        "        for nxt in needs + choice_waits(record, every, sources) + under + gates:\n",
        "        for nxt in needs + choice_waits(record, every, sources) + gates:\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_root_and_its_step_cannot_come_to_wait_on_each_other",
        ],
    ),
    (
        "local takes a parent that waits on the item",
        "dotdiw",
        "            if parent and (\n                parent == ident or parent in local_waiting(conn, ident, drop) or inherited_cycle\n            ):\n",
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_root_and_its_step_cannot_come_to_wait_on_each_other",
        ],
    ),
    (
        "local checks a need before its write",
        "dotdiw",
        '    ident, needs = request["id"], request["needs"]\n'
        "    try:\n"
        "        with local_write(conn):\n"
        "            for one in (ident, needs):\n"
        "                if not local_fetch(conn, one):\n"
        "                    return {\n"
        '                        "status": "failed",\n'
        '                        "reason": "item-not-found",\n'
        '                        "exitCode": 1,\n'
        '                        "summary": "%s names no item here." % one,\n'
        "                    }\n"
        "            if ident == needs or ident in local_waiting(conn, needs):\n",
        '    ident, needs = request["id"], request["needs"]\n'
        "    try:\n"
        "        early = local_waiting(conn, needs)\n"
        "        with local_write(conn):\n"
        "            for one in (ident, needs):\n"
        "                if not local_fetch(conn, one):\n"
        "                    return {\n"
        '                        "status": "failed",\n'
        '                        "reason": "item-not-found",\n'
        '                        "exitCode": 1,\n'
        '                        "summary": "%s names no item here." % one,\n'
        "                    }\n"
        "            if ident == needs or ident in early:\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_parent_and_a_need_cannot_close_a_cycle_between_them",
        ],
    ),
    (
        "local checks a parent before its write",
        "dotdiw",
        '    try:\n        with local_write(conn):\n            before = local_fetch(conn, ident)\n            if before is None:\n                return {\n                    "status": "failed",\n                    "reason": "item-not-found",\n                    "exitCode": 1,\n                    "summary": "%s names no item here." % ident,\n                }\n            drop = [str(n) for n in request.get("dropNeeds") or []]\n            if "pick" in before.keys():\n                if request.get("status") not in (None, "closed"):\n                    owner = (\n                        local_fetch(conn, before["run"])\n                        if before["pick"] and before["run"]\n                        else None\n                    )\n                    if before["filtered_by"] or (owner and owner["filtered_by"] == ident):\n                        return failed_as(\n                            UpdateItemResponse, "unsupported", "The pick has ended this run."\n                        )\n                held_gates = json.loads(before["pick_gates"] or "[]")\n                if set(held_gates) & set(drop):\n                    return failed_as(\n                        UpdateItemResponse, "unsupported", "A pick gate cannot be removed."\n                    )\n            if request.get("status") == "in_progress" or request.get("assignee"):\n                holds = local_inventory_holds(conn, [ident, *([parent] if parent else [])])\n                if blocked := holds.get(ident) or (holds.get(parent) if parent else None):\n                    return failed_as(\n                        UpdateItemResponse, "unsupported", "%s is held by %s." % (ident, blocked)\n                    )\n            entering_progress = (\n                request.get("status") == "in_progress" and before["status"] != "in_progress"\n            )\n            if entering_progress:\n                pending = set(local_open_needs(conn, ident, explicit_only=True)).difference(drop)\n                if pending:\n                    return failed_as(\n                        UpdateItemResponse,\n                        "unsupported",\n                        "%s is blocked by %s." % (ident, ", ".join(sorted(pending))),\n                    )\n            starting = {"choice", "pick"}.intersection(before.keys()) and (\n                entering_progress\n                or bool(request.get("assignee") and request["assignee"] != before["assignee"])\n            )\n            if starting:\n                every = local_choice_records(conn)\n                if gate := PickSnapshot(every).blocker(every[ident]):\n                    return failed_as(\n                        UpdateItemResponse,\n                        "unsupported",\n                        "%s is held by %s." % (ident, gate),\n                    )\n            for need in drop:\n                held = local_fetch(conn, need)\n                if held is not None and "within_item" in held.keys():\n                    if held["within_item"] == ident:\n                        return {\n                            "status": "failed",\n                            "exitCode": 1,\n                            "summary": CALL_NEED_HELD % (ident, need),\n                        }\n            if parent and not local_fetch(conn, parent):\n                return {\n                    "status": "failed",\n                    "reason": "item-not-found",\n                    "exitCode": 1,\n                    "summary": "%s names no item here." % parent,\n                }\n            inherited_cycle = False\n            if parent and parent != before["parent"] and "pick" in before.keys():\n                picks = PickSnapshot(local_choice_records(conn))\n                inherited_cycle = any(\n                    ident == gate or ident in local_waiting(conn, gate)\n                    for gate in picks.gates(picks.every[parent])\n                )\n            # Checked as the item will wait once the needs given to take off\n            # are off, so that a parent that waited on it only through one of\n            # them is no cycle; and nothing written where it is refused.\n            if parent and (\n                parent == ident or parent in local_waiting(conn, ident, drop) or inherited_cycle\n            ):\n',
        '    try:\n        early = local_waiting(conn, ident, [str(n) for n in request.get("dropNeeds") or []])\n        with local_write(conn):\n            before = local_fetch(conn, ident)\n            if before is None:\n                return {\n                    "status": "failed",\n                    "reason": "item-not-found",\n                    "exitCode": 1,\n                    "summary": "%s names no item here." % ident,\n                }\n            drop = [str(n) for n in request.get("dropNeeds") or []]\n            if "pick" in before.keys():\n                if request.get("status") not in (None, "closed"):\n                    owner = (\n                        local_fetch(conn, before["run"])\n                        if before["pick"] and before["run"]\n                        else None\n                    )\n                    if before["filtered_by"] or (owner and owner["filtered_by"] == ident):\n                        return failed_as(\n                            UpdateItemResponse, "unsupported", "The pick has ended this run."\n                        )\n                held_gates = json.loads(before["pick_gates"] or "[]")\n                if set(held_gates) & set(drop):\n                    return failed_as(\n                        UpdateItemResponse, "unsupported", "A pick gate cannot be removed."\n                    )\n            if request.get("status") == "in_progress" or request.get("assignee"):\n                holds = local_inventory_holds(conn, [ident, *([parent] if parent else [])])\n                if blocked := holds.get(ident) or (holds.get(parent) if parent else None):\n                    return failed_as(\n                        UpdateItemResponse, "unsupported", "%s is held by %s." % (ident, blocked)\n                    )\n            entering_progress = (\n                request.get("status") == "in_progress" and before["status"] != "in_progress"\n            )\n            if entering_progress:\n                pending = set(local_open_needs(conn, ident, explicit_only=True)).difference(drop)\n                if pending:\n                    return failed_as(\n                        UpdateItemResponse,\n                        "unsupported",\n                        "%s is blocked by %s." % (ident, ", ".join(sorted(pending))),\n                    )\n            starting = {"choice", "pick"}.intersection(before.keys()) and (\n                entering_progress\n                or bool(request.get("assignee") and request["assignee"] != before["assignee"])\n            )\n            if starting:\n                every = local_choice_records(conn)\n                if gate := PickSnapshot(every).blocker(every[ident]):\n                    return failed_as(\n                        UpdateItemResponse,\n                        "unsupported",\n                        "%s is held by %s." % (ident, gate),\n                    )\n            for need in drop:\n                held = local_fetch(conn, need)\n                if held is not None and "within_item" in held.keys():\n                    if held["within_item"] == ident:\n                        return {\n                            "status": "failed",\n                            "exitCode": 1,\n                            "summary": CALL_NEED_HELD % (ident, need),\n                        }\n            if parent and not local_fetch(conn, parent):\n                return {\n                    "status": "failed",\n                    "reason": "item-not-found",\n                    "exitCode": 1,\n                    "summary": "%s names no item here." % parent,\n                }\n            inherited_cycle = False\n            if parent and parent != before["parent"] and "pick" in before.keys():\n                picks = PickSnapshot(local_choice_records(conn))\n                inherited_cycle = any(\n                    ident == gate or ident in local_waiting(conn, gate)\n                    for gate in picks.gates(picks.every[parent])\n                )\n            # Checked as the item will wait once the needs given to take off\n            # are off, so that a parent that waited on it only through one of\n            # them is no cycle; and nothing written where it is refused.\n            if parent and (parent == ident or parent in early or inherited_cycle):\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_parent_and_a_need_cannot_close_a_cycle_between_them",
        ],
    ),
    (
        "a close that says nothing completes its story",
        "contracts/named-work-found-its-procedure.cesc.yaml",
        "      - field: everyStepClosed\n        op: equals\n        value: true\n",
        "      - field: everyStepClosed\n        op: notEquals\n        value: false\n",
        ["poa", "antitrace.run-closed-by-an-older-witness"],
    ),
    (
        "a close that says nothing is not closed early",
        "contracts/named-work-found-its-procedure.cesc.yaml",
        "      - field: everyStepClosed\n        op: notEquals\n        value: true\n",
        "      - field: everyStepClosed\n        op: equals\n        value: false\n",
        ["poa", "antitrace.run-closed-by-an-older-witness"],
    ),
    (
        "an item opened again is kept without its parent and its run",
        "dotdiw",
        "            standing[ident] = dict(now[ident], status=status)\n",
        '            standing[ident] = {"id": ident, "status": status}\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_what_a_close_closed_over_an_open_step_is_opened_again",
        ],
    ),
    (
        "a wait the tracker cannot show is taken for none",
        "dotdiw",
        '            if shown["status"] != "completed" and shown.get("reason") != "item-not-found":\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_wait_that_cannot_be_read_stops_the_need",
        ],
    ),
    (
        "a root the tracker cannot show is passed over",
        "dotdiw",
        '                if shown["status"] != "completed":\n'
        '                    if shown.get("reason") != "item-not-found":\n',
        '                if shown["status"] != "completed":\n                    if False:\n',
        [
            "test_dotdiw.py",
            "ThePlacesAModuleIsFound.test_through_dotdiw_a_modules_root_closes_with_its_last_step",
        ],
    ),
    (
        "a command dotdiw cannot check is asked of the tracker",
        "dotdiw",
        '    if name in TRACKER_REFUSED:\n        return "refused:%s" % word\n',
        "",
        [
            "test_dotdiw.py",
            "WithoutTheBeadsBinary.test_a_command_dotdiw_cannot_check_is_refused_with_or_without_the_binary",
        ],
    ),
    (
        "a subcommand that closes runs",
        "dotdiw",
        "    if name in TRACKER_SUBCOMMANDS_AS_IT_IS and sub in TRACKER_SUBCOMMANDS_AS_IT_IS[name]:\n",
        "    if name in TRACKER_SUBCOMMANDS_AS_IT_IS:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs",
        ],
    ),
    (
        "an option that closes runs",
        "dotdiw",
        "    closing = [o for o in TRACKER_CLOSING_OPTIONS.get(name, ()) if options.get(o)]\n",
        "    closing: list[str] = []\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs",
        ],
    ),
    (
        "an update of what dotdiw keeps runs",
        "dotdiw",
        '        if kept:\n            return "refused:%s --%s" % (said, kept[0]), None, [], []\n',
        "",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs",
        ],
    ),
    (
        "an update to a status of the tracker's own runs",
        "dotdiw",
        '        if isinstance(status, str) and status not in TRACKER_OPEN_STATUSES + ("closed",):\n',
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs",
        ],
    ),
    (
        "a file of needs runs",
        "dotdiw",
        '        if "file" in options:\n            return "refused:%s --file" % said, None, [], []\n',
        "",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs",
        ],
    ),
    (
        "a command the tracker knows runs unasked",
        "dotdiw",
        '    return "refused:%s" % said, None, [], []\n',
        '    return "as-it-is", None, [], []\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs",
        ],
    ),
    (
        "a word the tracker does not know is refused",
        "dotdiw",
        '        return "as-it-is", None, [], []  # a word the tracker knows by no command\n',
        '        return "refused:it", None, [], []\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_command_dotdiw_cannot_check_is_refused_before_it_runs",
        ],
    ),
    (
        "a root the tracker closed during the close goes unlogged",
        "dotdiw",
        "        shut += [i for i in marked if i not in named and i in now and i in before]\n",
        "        shut += []\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_native_aggregate_close_emits_both_witnesses",
        ],
    ),
    (
        "a close not read back passes without a word",
        "dotdiw",
        "        return [], notes + [unread(ident, why) for ident in named]\n",
        "        return [], notes\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_closed_over_a_moved_step_opens_again_without_a_receipt",
        ],
    ),
    (
        "a close the tracker cannot list after passes without a word",
        "dotdiw",
        '        return [], [unread(ident, listed["summary"]) for ident in named]\n',
        "        return [], []\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_what_a_close_closed_over_an_open_step_is_opened_again",
        ],
    ),
    (
        "the log takes another writer's close",
        "dotdiw",
        "        shut = [i for i in named if i in marked and i in now and i in before]\n",
        '        shut = [i for i in named if (now.get(i) or {}).get("status") == "closed"]\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_another_writer_made_first_is_not_this_ones",
        ],
    ),
    (
        "a need of any type but blocks is let through",
        "dotdiw",
        "    if kind in TRACKER_EDGES_WITHOUT_A_WAIT:\n        return []\n",
        '    if kind not in (None, "blocks"):\n        return []\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_edge_by_any_name_makes_a_root_wait_on_itself",
        ],
    ),
    (
        "an attached value is read as a switch",
        "dotdiw",
        '            beads_keep(options, long, arity, a[k + 2 :] if a[k + 1] == "=" else a[k + 1 :])\n',
        "            options[long] = True\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "the first value of an option stands",
        "dotdiw",
        "        options[long] = value\n",
        "        options.setdefault(long, value)\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "a switch given false is taken for true",
        "dotdiw",
        "            options[long] = BEADS_SWITCH[value] if eq else True\n",
        "            options[long] = True\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "a close naming no id runs",
        "dotdiw",
        "        if not words:\n"
        '            return "refused:%s with no id" % said, None, [], []\n'
        '        return "checked", words, [], []\n',
        '        return "checked", words, [], []\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "another store's close runs",
        "dotdiw",
        '    if elsewhere:\n        return "refused:%s --%s" % (said, elsewhere[0]), None, [], []\n',
        "",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "an option the tracker does not take is passed over",
        "dotdiw",
        "        if entry is None:\n"
        '            return "--%s is no option of the command." % name\n',
        "        if entry is None:\n            return j + 1\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "the checkout is not held while a close or a wait is checked and written",
        "dotdiw",
        "                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)\n",
        "                pass\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_two_commands_at_once_cannot_each_pass_the_check",
        ],
    ),
    (
        "options before the verb hide a root's type",
        "dotdiw",
        '    if args and (\n        request.get("mark")\n        or args[0].startswith("-")\n'
        '        or args[0] in ("update", "q", "label", "dep", "link", "reopen")\n    ):\n',
        '    if args and args[0] in ("update", "q", "label", "dep", "link"):\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_only_a_pour_makes_a_root"],
    ),
    (
        "any close is taken for this one's",
        "dotdiw",
        '        if row.get("status") == "closed" and row.get("closed_by_session") == session\n',
        '        if row.get("status") == "closed"\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_another_writer_made_first_is_not_this_ones",
        ],
    ),
    (
        "a close another made first is taken for this one",
        "dotdiw",
        '        if row.get("status") == "closed" and row.get("closed_by_session") == session\n',
        '        if row.get("status") == "closed"\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_another_writer_made_first_is_not_this_ones",
        ],
    ),
    (
        "the tracker's own close, opened again, fails the command",
        "dotdiw",
        "        own = ident in named or why is not None\n",
        "        own = True\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_the_tracker_closes_over_a_moved_step_is_opened_again",
        ],
    ),
    (
        "a need named twice is checked as one",
        "dotdiw",
        "        if len(words) > 2 or len(needs) > 1:\n"
        '            return "refused:%s naming more than one need" % said, None, [], []\n',
        "",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_every_way_of_closing_a_root_is_held"],
    ),
    (
        "a close's own session hides dotdiw's mark",
        "dotdiw",
        '    if args and (\n        request.get("mark")\n        or args[0].startswith("-")\n'
        '        or args[0] in ("update", "q", "label", "dep", "link", "reopen")\n    ):\n',
        '    if args and (args[0].startswith("-") or args[0] in ("update", "q", "label", "dep", "link")):\n',
        [
            "test_dotdiw.py",
            "BeadsUnmanagedWorkflowInvariants.test_pass_through_preserves_the_leaf_close_and_never_writes_an_unchecked_root",
        ],
    ),
    (
        "a close checks a run by the id as given, not as bd reads it",
        "dotdiw",
        '    ident = str(found[0].get("id"))\n    if beads_migrating(found[0], beads_migration_holds(root)):\n        return {\n            "status": "blocked",\n            "reason": "blocked",\n            "exitCode": 1,\n            "summary": "%s is held by unfinished migration. Resume the migration first." % ident,\n            "closedIds": [],\n            "blockedBy": [ident],\n        }\n',
        '    ident = request["id"]\n    if beads_migrating(found[0], beads_migration_holds(root)):\n        return {\n            "status": "blocked",\n            "reason": "blocked",\n            "exitCode": 1,\n            "summary": "%s is held by unfinished migration. Resume the migration first." % ident,\n            "closedIds": [],\n            "blockedBy": [ident],\n        }\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_named_by_its_short_id_is_held_as_by_its_full_one",
        ],
    ),
    (
        "a close not read back is taken for this one's",
        "dotdiw",
        "        marked = None if rows is None else beads_marked(rows, session)\n",
        "        marked = [ident] if rows is None else beads_marked(rows, session)\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_close_not_read_back_is_not_named_this_ones"],
    ),
    (
        "what a typed close closed against the rule is not held as its own close",
        "dotdiw",
        "        waiting = what_stands_open(ident, now[ident], standing, set(), held, {**now, **standing})\n        if waiting:",
        "        waiting = what_stands_open(ident, now[ident], standing, set(), held, {**now, **standing})\n        if False:",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_step_opened_again_as_its_root_closes_blocks_that_close",
        ],
    ),
    (
        "a root another closed that will not open again passes the close",
        "dotdiw",
        "    if errored or left_open or gone or marked is None or unopened:\n",
        "    if errored or left_open or gone or marked is None:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_bd_closed_over_a_step_open_elsewhere_that_will_not_open_fails_the_close",
        ],
    ),
    (
        "a close not read back opens what it named again",
        "dotdiw",
        '        return [], [unread(ident, listed["summary"]) for ident in named]\n',
        "        for ident in named:\n"
        '            beads_to_status(ident, "open", common.get("root"))\n'
        '        return [], [unread(ident, listed["summary"]) for ident in named]\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_another_writer_made_first_is_not_this_ones",
        ],
    ),
    (
        "the checkout is let go before the log has the close",
        "dotdiw",
        "            if held and until_logged and scope is not None and scope.depth:\n",
        "            if False:\n",
        [
            "test_promise.py",
            "TheWitnessLogUnderLocal.test_two_closes_at_once_are_logged_in_the_order_they_closed",
        ],
    ),
    (
        "the run read before a close stands for the run after it",
        "dotdiw",
        '        now = {i["id"]: i for i in listed.get("items") or []}\n',
        '        now = {\n            i["id"]: i if i["id"] == ident or i.get("kind") == "root" else every.get(i["id"], i)\n            for i in listed.get("items") or []\n        }\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_bd_closes_is_held_to_its_run_as_it_stands_after_the_close",
        ],
    ),
    (
        "a root closed over a step of its run stands where no receipt is read",
        "dotdiw",
        "    for up in touched:\n",
        "    for up in []:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_closed_over_a_moved_step_opens_again_without_a_receipt",
        ],
    ),
    (
        "a receipt that names nothing is taken for one that was read",
        "dotdiw",
        "    if any(beads_holds(i, root) is not False for i in dict.fromkeys(ids) if i not in rows):\n        return None\n",
        "    if False:\n        return None\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_closed_over_a_moved_step_opens_again_without_a_receipt",
        ],
    ),
    (
        "a close run again of what is closed reads nothing back",
        "dotdiw",
        "            if ident not in closing:\n                closing.append(ident)\n",
        "            if ident not in closing and ident in before:\n                closing.append(ident)\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_closed_over_a_moved_step_opens_again_without_a_receipt",
        ],
    ),
    (
        "a quick capture that cannot be read runs",
        "dotdiw",
        '        if reading["status"] != "completed" and reading.get("reason") not in TRACKER_CANNOT_ANSWER:\n',
        "        if False:\n",
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_only_a_pour_makes_a_root"],
    ),
    (
        "every request shares one scope",
        "dotdiw",
        'SCOPE: contextvars.ContextVar[Scope | None] = contextvars.ContextVar("scope", default=None)\n',
        'SCOPE: contextvars.ContextVar[Scope | None] = contextvars.ContextVar("scope", default=Scope())\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_request_lets_go_of_no_lock_another_request_holds",
        ],
    ),
    (
        "bd is told its store and session through the process",
        "dotdiw",
        "    env = dict(os.environ)\n",
        "    env = os.environ\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_bd_is_given_its_store_and_session_by_each_run_never_by_the_process",
        ],
    ),
    (
        "a pinned root escapes the check before its close",
        "dotdiw",
        "            # the open ones may leave out some that do, a pinned one in bd's.\n"
        '            listed = invoke_tracker("operation.list-items", dict(common, scope="all"))\n',
        "            # the open ones may leave out some that do, a pinned one in bd's.\n"
        '            listed = invoke_tracker("operation.list-items", dict(common, scope="open"))\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_is_held_to_every_item_and_logs_only_its_own",
        ],
    ),
    (
        "an item closed before the command is taken for its close",
        "dotdiw",
        "        shut = [i for i in named if i in marked and i in now and i in before]\n",
        "        shut = [i for i in named if i in marked and i in now]\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_is_held_to_every_item_and_logs_only_its_own",
        ],
    ),
    (
        "a step named twice is logged twice",
        "dotdiw",
        "            if ident not in closing:\n                closing.append(ident)\n",
        "            closing.append(ident)\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_is_held_to_every_item_and_logs_only_its_own",
        ],
    ),
    (
        "a step bd lists only when asked stands unseen",
        "dotdiw",
        'BEADS_EVERY_ROW = ("--include-ephemeral", "--include-infra", "--include-gates")\n',
        "BEADS_EVERY_ROW: tuple[str, ...] = ()\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_step_bd_lists_only_when_asked_still_holds_its_root",
        ],
    ),
    (
        "bd's other name for the root's type passes",
        "dotdiw",
        'BEADS_ROOT_TYPES = ("molecule", "mol")\n',
        'BEADS_ROOT_TYPES = ("molecule",)\n',
        ["test_dotdiw.py", "TheClaimCommand.test_under_beads_only_a_pour_makes_a_root"],
    ),
    (
        "a short id names no children",
        "dotdiw",
        '        ["list", "--all", "--json", "-n", "0", *BEADS_EVERY_ROW, "--parent", ident],\n',
        '        ["list", "--all", "--json", "-n", "0", *BEADS_EVERY_ROW, "--parent", request["id"]],\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_short_id_is_read_as_bd_reads_it_for_children_too",
        ],
    ),
    (
        "a check of a tracker runs beside other requests",
        "dotdiw",
        "    with GATE.by_itself(), registered:\n",
        "    with registered:\n",
        ["test_dotdiw.py", "TheLocalAdapter.test_a_check_of_a_tracker_runs_alone_in_its_process"],
    ),
    (
        "a pass-through that reads no command is refused every command",
        "dotdiw",
        '        if "read" in extras:\n            return through_the_pass_through(\n'
        '                common, argv, etags, terminal, scoped_ready="ready-under" in extras\n'
        "            )\n",
        "        if True:\n            return through_the_pass_through(\n"
        '                common, argv, etags, terminal, scoped_ready="ready-under" in extras\n'
        "            )\n",
        ["test_dotdiw.py", "WhatAModuleGetsWrong.test_a_forward_extra_is_held_to_the_same_rule"],
    ),
    (
        "a root standing closed over open steps is left closed by a typed close",
        "dotdiw",
        "        if waiting:\n            opened(up, ",
        "        if False:\n            opened(up, ",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_close_run_again_sets_right_what_the_first_left"],
    ),
    (
        "a root another closed over open steps as a close ran stands closed",
        "dotdiw",
        "    touched += [i for i in before if i not in touched]\n",
        "    touched += []\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_another_closes_over_open_steps_as_a_close_runs_is_opened_again",
        ],
    ),
    (
        "a typed close opened again is answered as made",
        "dotdiw",
        "    elif held:\n        # The item named, opened again: what it waits on blocks its close.\n",
        "    elif False:\n        # The item named, opened again: what it waits on blocks its close.\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_step_opened_again_as_its_root_closes_blocks_that_close",
        ],
    ),
    (
        "what a close closed against the rule is opened as open, whatever it was",
        "dotdiw",
        '            opened(ident, before[ident]["status"], waiting, how)\n',
        '            opened(ident, "open", waiting, how)\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_step_opened_again_as_its_root_closes_blocks_that_close",
        ],
    ),
    (
        "beads reports unresolved aggregate membership as open work",
        "dotdiw",
        '        disputed = {w for w in waiting if (now.get(w) or {}).get("unverifiedMembership")}\n',
        "        disputed = set()\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_item_named_gone_after_its_close_still_holds_the_run",
        ],
    ),
    (
        "an answer of bd's that is no list is read as a listing of nothing",
        "dotdiw",
        '    if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get("id") for r in rows):\n',
        '    if not isinstance(rows, list):\n        return []\n    if not all(isinstance(r, dict) and r.get("id") for r in rows):\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_listing_that_is_no_list_of_rows_is_no_listing"],
    ),
    (
        "a row of bd's that is no object is read as an issue",
        "dotdiw",
        '    if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get("id") for r in rows):\n',
        '    if not isinstance(rows, list) or not all(not isinstance(r, dict) or r.get("id") for r in rows):\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_listing_that_is_no_list_of_rows_is_no_listing"],
    ),
    (
        "a row of bd's without an id is read as an issue",
        "dotdiw",
        '    if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get("id") for r in rows):\n',
        "    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_listing_that_is_no_list_of_rows_is_no_listing"],
    ),
    (
        "an answer of bd's that is no JSON is read as a listing of nothing",
        "dotdiw",
        "    except ValueError:\n        return None\n    if not isinstance(rows, list)",
        "    except ValueError:\n        return []\n    if not isinstance(rows, list)",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_listing_that_is_no_list_of_rows_is_no_listing"],
    ),
    (
        "a typed close uses an inventory that still omits the target after reconciliation",
        "dotdiw",
        "    if ident not in every:\n        return failed_as(\n            CloseItemResponse,",
        "    if False:\n        return failed_as(\n            CloseItemResponse,",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_resolves_a_listing_omission_or_refuses_it",
        ],
    ),
    (
        "a typed close holds the run to a listing that leaves out what the tracker holds",
        "dotdiw",
        "            if beads_holds(absent, root) is not False:\n",
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_listing_after_the_close_that_leaves_out_what_the_tracker_holds_is_no_listing",
        ],
    ),
    (
        "an item deleted as a typed close ran fails that close",
        "dotdiw",
        "            if beads_holds(absent, root) is not False:\n",
        "            if True:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_item_another_deletes_as_the_close_runs_is_no_gap_in_the_listing",
        ],
    ),
    (
        "the item named, gone after its close, is taken for read back",
        "dotdiw",
        "    if errored or left_open or gone or marked is None or unopened:\n",
        "    if errored or left_open or marked is None or unopened:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_item_named_gone_after_its_close_is_not_read_back",
        ],
    ),
    (
        "the pass-through runs a close on a listing that leaves out the item named",
        "dotdiw",
        "            if ident not in every:\n                out.append(",
        "            if False:\n                out.append(",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_listing_that_leaves_out_what_a_close_names_is_no_listing",
        ],
    ),
    (
        "the pass-through holds the run to a listing that leaves out what the tracker holds",
        "dotdiw",
        '        if shown.get("reason") != "item-not-found":\n            why = "the tracker\'s list of every item leaves out %s, which it listed before." % absent\n',
        '        if False:\n            why = "the tracker\'s list of every item leaves out %s, which it listed before." % absent\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_listing_after_a_close_that_leaves_out_an_open_step_is_no_listing",
        ],
    ),
    (
        "an item deleted as a close ran fails the command",
        "dotdiw",
        '        if shown.get("reason") != "item-not-found":\n            why = "the tracker\'s list of every item leaves out %s, which it listed before." % absent\n',
        '        if True:\n            why = "the tracker\'s list of every item leaves out %s, which it listed before." % absent\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_an_item_another_deletes_as_a_close_runs_is_no_gap_in_the_listing",
        ],
    ),
    (
        "an error of bd's close that names no refusal is answered without a read",
        "dotdiw",
        '            if refused.get("reason"):\n                return refused\n',
        "            if True:\n                return refused\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_bd_fails_after_making_still_holds_the_run",
        ],
    ),
    (
        "a close bd failed after making is answered as made",
        "dotdiw",
        "    if errored or left_open or gone or marked is None or unopened:\n",
        "    if left_open or gone or marked is None or unopened:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_bd_fails_after_making_still_holds_the_run",
        ],
    ),
    (
        "a close that left the item open is answered as made",
        "dotdiw",
        "    if errored or left_open or gone or marked is None or unopened:\n",
        "    if errored or gone or marked is None or unopened:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_bd_answers_and_does_not_make_is_no_close",
        ],
    ),
    (
        "a typed close not read back is answered as made",
        "dotdiw",
        "    if errored or left_open or gone or marked is None or unopened:\n",
        "    if errored or left_open or gone or unopened:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_not_read_back_is_not_named_this_ones",
        ],
    ),
    (
        "the item of a close bd failed is given as it stood before",
        "dotdiw",
        '    if answer["status"] != "blocked" and item is not None and not recovery_read:\n'
        '        answer["item"] = item\n',
        '    if answer["status"] != "blocked" and item is not None and not recovery_read:\n'
        '        answer["item"] = every[ident] if errored else item\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_bd_fails_after_making_still_holds_the_run",
        ],
    ),
    (
        "children that cannot be listed are shown as none",
        "dotdiw",
        "    children = beads_rows(listing)\n    if children is None:\n",
        "    children = beads_rows(listing) or []\n    if children is None:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_what_is_no_listing_is_no_empty_one_for_children_or_the_ready",
        ],
    ),
    (
        "a ready set that cannot be read is given as empty",
        "dotdiw",
        "        rows = beads_rows(out)\n        if rows is None:\n            return {}, failed_as(ReadyItemsResponse,",
        "        rows = beads_rows(out) or []\n        if rows is None:\n            return {}, failed_as(ReadyItemsResponse,",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_what_is_no_listing_is_no_empty_one_for_children_or_the_ready",
        ],
    ),
    (
        "a listing that cannot be read is given as empty",
        "dotdiw",
        "    rows = beads_rows(out)\n    if rows is None:\n        return failed_as(ListItemsResponse,",
        "    rows = beads_rows(out) or []\n    if rows is None:\n        return failed_as(ListItemsResponse,",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_listing_that_is_no_list_of_rows_is_no_listing"],
    ),
    (
        "an upgrade that reads no listing marks the workspace",
        "dotdiw",
        "    rows = beads_rows(out)\n    if rows is None:\n        return failed_as(dict,",
        "    rows = beads_rows(out) or []\n    if rows is None:\n        return failed_as(dict,",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_upgrade_that_reads_no_listing_moves_nothing_and_leaves_the_workspace_unmarked",
        ],
    ),
    (
        "an upgrade reads a plain listing",
        "dotdiw",
        '    code, out, err = beads_quiet(["list", "--all", "--json", "-n", "0", *BEADS_EVERY_ROW], root)\n    if code != 0:\n        return beads_failed(dict, out, err, [])\n',
        '    code, out, err = beads_quiet(["list", "--all", "--json", "-n", "0"], root)\n    if code != 0:\n        return beads_failed(dict, out, err, [])\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_upgrade_reads_the_issues_a_plain_listing_leaves_out",
        ],
    ),
    (
        "children are listed under a parent that could not be shown",
        "dotdiw",
        '            if unshown.get("reason") != "item-not-found":\n                return failed_as(ListItemsResponse, "adapter-failed", unshown["summary"])\n',
        '            if False:\n                return failed_as(ListItemsResponse, "adapter-failed", unshown["summary"])\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_children_are_not_listed_under_a_parent_that_could_not_be_shown",
        ],
    ),
    (
        "a search page that holds no list of issues is read as an empty one",
        "trackers/jira.py",
        "        if not isinstance(issues, list):\n",
        "        issues = issues or []\n        if not isinstance(issues, list):\n",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_search_that_answers_no_list_of_issues_is_no_empty_one",
        ],
    ),
    (
        "a bound name runs its body outside a request",
        "promise_bindings.py",
        'def MatchFormulas(request: Any) -> Any:\n    return load_dotdiw().invoke("operation.match-formulas", request)\n',
        "def MatchFormulas(request: Any) -> Any:\n    return load_dotdiw().MatchFormulas(request)\n",
        ["test_promise.py", "TheDoor.test_a_bound_name_is_a_request_of_its_own"],
    ),
    (
        "a root deleted as a typed close ran, shown as its step, is taken for held",
        "dotdiw",
        "        return ident in shown\n",
        "        return True\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_another_deletes_as_the_close_runs_is_no_gap_in_the_listing",
        ],
    ),
    (
        "an item bd finds no more is not said to be gone",
        "dotdiw",
        '    return False if gone.get("reason") == "item-not-found" else None\n',
        "    return None\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_item_another_deletes_as_the_close_runs_is_no_gap_in_the_listing",
        ],
    ),
    (
        "an item bd will not show is taken for gone",
        "dotdiw",
        '    return False if gone.get("reason") == "item-not-found" else None\n',
        "    return False\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_not_read_back_is_not_named_this_ones",
        ],
    ),
    (
        "an item bd holds and shows no row for is taken for gone",
        "dotdiw",
        "    if any(beads_holds(i, root) is not False for i in dict.fromkeys(ids) if i not in rows):\n",
        "    if any(beads_holds(i, root) is None for i in dict.fromkeys(ids) if i not in rows):\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_show_that_leaves_out_an_item_bd_holds_is_no_reading_of_it",
        ],
    ),
    (
        "marks the pass-through could not read are taken for none",
        "dotdiw",
        '        answer["markedIds"] = None if shown is None else beads_marked(shown, session)\n',
        '        answer["markedIds"] = [] if shown is None else beads_marked(shown, session)\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_closed_over_a_moved_step_opens_again_without_a_receipt",
        ],
    ),
    (
        "the item named, gone before it is read back, is taken for closed already",
        "dotdiw",
        "        gone = ident not in now or (rows is not None and ident not in rows)\n",
        "        gone = ident not in now\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_item_named_gone_before_its_session_is_read_is_not_read_back",
        ],
    ),
    (
        "the item named, gone after its close, stays an item as they stand",
        "dotdiw",
        "            now = {i: o for i, o in now.items() if i != ident}\n",
        "            now = dict(now)\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_named_gone_after_its_close_is_not_opened_again_in_its_steps_place",
        ],
    ),
    (
        "the item named, gone after its close, is answered as it stood before",
        "dotdiw",
        '    if answer["status"] != "blocked" and item is not None and not recovery_read:\n'
        '        answer["item"] = item\n',
        '    if gone:\n        answer["item"] = every[ident]\n'
        '    elif answer["status"] != "blocked" and item is not None and not recovery_read:\n'
        '        answer["item"] = item\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_item_named_gone_after_its_close_is_not_read_back",
        ],
    ),
    (
        "the item named, gone after its close, is not said to be held no more",
        "dotdiw",
        '        said.append("%s The tracker holds it no more." % unread)\n',
        "        said.append(unread)\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_item_named_gone_after_its_close_is_not_read_back",
        ],
    ),
    (
        "a close of an item the tracker holds no more answers with an item",
        "dotdiw",
        '    if answer["status"] != "blocked" and item is not None and not recovery_read:\n',
        '    if answer["status"] != "blocked" and not recovery_read:\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_item_named_gone_after_its_close_is_not_read_back",
        ],
    ),
    (
        "an item shown under another id is taken for the one asked for",
        "dotdiw",
        '    if shown["status"] != "completed" or other == ident:\n',
        "    if True:\n",
        [
            "test_dotdiw.py",
            "AnIdTheTrackerGaveIsReadWhole.test_a_step_whose_root_is_gone_reads_no_run",
        ],
    ),
    (
        "an item shown under another id is a failure of the tracker",
        "dotdiw",
        '        "reason": "item-not-found",\n        "exitCode": 1,\n        "summary": "The tracker holds no item %s: asked for it, it shows %s." % (ident, other),\n',
        '        "reason": "adapter-failed",\n        "exitCode": 1,\n        "summary": "The tracker holds no item %s: asked for it, it shows %s." % (ident, other),\n',
        [
            "test_dotdiw.py",
            "AnIdTheTrackerGaveIsReadWhole.test_a_close_closes_no_other_item_in_a_gone_roots_place",
        ],
    ),
    (
        "a step's run is read from the item shown in its gone root's place",
        "dotdiw",
        "            shown = shown_by_its_id(its_run, shown)\n",
        "            pass\n",
        [
            "test_dotdiw.py",
            "AnIdTheTrackerGaveIsReadWhole.test_a_step_whose_root_is_gone_reads_no_run",
        ],
    ),
    (
        "what an item waits on is read from the item shown in a gone one's place",
        "dotdiw",
        '            shown = shown_by_its_id(at, invoke_tracker("operation.show-item", dict(common, id=at)))\n',
        '            shown = invoke_tracker("operation.show-item", dict(common, id=at))\n',
        [
            "test_dotdiw.py",
            "AnIdTheTrackerGaveIsReadWhole.test_a_need_is_not_refused_for_what_another_item_waits_on",
        ],
    ),
    (
        "a close closes the item shown in a gone root's place",
        "dotdiw",
        '                shown = shown_by_its_id(\n                    up, invoke_tracker("operation.show-item", dict(common, id=up))\n                )\n',
        '                shown = invoke_tracker("operation.show-item", dict(common, id=up))\n',
        [
            "test_dotdiw.py",
            "AnIdTheTrackerGaveIsReadWhole.test_a_close_closes_no_other_item_in_a_gone_roots_place",
        ],
    ),
    (
        "a move copies the item shown in a listed one's place",
        "dotdiw",
        '                shown = shown_by_its_id(\n                    item["id"],\n                    invoke_tracker("operation.show-item", source_read),\n                )\n',
        '                shown = invoke_tracker("operation.show-item", source_read)\n',
        [
            "test_dotdiw.py",
            "AnIdTheTrackerGaveIsReadWhole.test_a_move_copies_no_other_item_under_a_listed_id",
        ],
    ),
    (
        "a root deleted as a close ran, shown as its step, is a gap in the listing",
        "dotdiw",
        '        shown = shown_by_its_id(\n            absent, invoke_tracker("operation.show-item", dict(common, id=absent))\n        )\n',
        '        shown = invoke_tracker("operation.show-item", dict(common, id=absent))\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_another_deletes_as_a_close_runs_is_no_gap_in_the_listing",
        ],
    ),
    (
        "a step named, gone after its close, is passed over",
        "dotdiw",
        '    notes += [\n        unread(ident, "the tracker holds it no more.")\n        for ident in named\n        if ident in before and ident not in now\n    ]\n',
        "    notes += []\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_step_named_gone_after_its_close_is_not_read_back",
        ],
    ),
    (
        "a step closed before the command and gone after it is a close left unread",
        "dotdiw",
        "        if ident in before and ident not in now\n",
        "        if ident not in now\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_step_closed_before_and_gone_after_is_no_close_unread",
        ],
    ),
    (
        "every step named that stood open is a close left unread",
        "dotdiw",
        "        if ident in before and ident not in now\n",
        "        if ident in before\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_root_another_deletes_as_a_close_runs_is_no_gap_in_the_listing",
        ],
    ),
    (
        "a reopen under beads reads a deleted root's id as its step's",
        "dotdiw",
        '    return beads_batch([["update", ident, "status=" + status]], root)\n',
        '    return beads_quiet(["update", ident, "--json", "-s", status], root)\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_deleted_before_it_is_opened_again_opens_no_other_item",
        ],
    ),
    (
        "bd's word on stderr is read as its first line",
        "dotdiw",
        '    if not said and (err or "").lstrip().startswith("{"):\n',
        "    if False:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_root_deleted_before_it_is_opened_again_opens_no_other_item",
        ],
    ),
    (
        "a listing under beads that leaves out a step of a run is every item",
        "dotdiw",
        "        left_out = beads_left_out(rows, root, reconcile=reconcile)\n",
        "        left_out = None\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_step_left_out_of_every_listing_keeps_its_root_open",
        ],
    ),
    (
        "a pour under beads gives its steps no run label",
        "dotdiw",
        '                    "labels": [BEADS_RUN_LABEL] if parent else [],',
        '                    "labels": [],',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_command_takes_the_run_label_off_a_step",
        ],
    ),
    (
        "the tracker door begins no request of its own",
        "dotdiw",
        "    with a_request():\n        return asked_of_the_tracker(operation, request)\n",
        "    return asked_of_the_tracker(operation, request)\n",
        [
            "test_dotdiw.py",
            "ABoundWriteWaitsWhileACheckRuns.test_a_bound_write_asked_during_a_check_lands_in_its_own_checkout",
        ],
    ),
    (
        "the pass-through takes a close that closed nothing for a close",
        "dotdiw",
        "    if not errored:\n        notes += [\n",
        "    if False:\n        notes += [\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_close_the_tracker_answers_without_closing_fails",
        ],
    ),
    (
        "a batch line under beads carries a second write in an id",
        "dotdiw",
        "            if re.fullmatch(r'[^\\s\"\\\\#][^\\s\"\\\\]*', word):\n",
        "            if word:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_id_that_would_be_two_writes_in_a_batch_writes_nothing",
        ],
    ),
    (
        "an update bd wrote to another item in its place completes",
        "dotdiw",
        "        if wrote and ident not in wrote:\n            return failed_as(\n                UpdateItemResponse,\n",
        "        if False:\n            return failed_as(\n                UpdateItemResponse,\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_update_of_an_item_held_no_more_names_the_one_written",
        ],
    ),
    (
        "an update of an id bd reads as another's writes that other",
        "dotdiw",
        '    if whole["status"] != "completed":\n        return failed_as(UpdateItemResponse, "item-not-found", whole["summary"])\n',
        '    if False:\n        return failed_as(UpdateItemResponse, "item-not-found", whole["summary"])\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_update_of_an_item_held_no_more_names_the_one_written",
        ],
    ),
    (
        "a priority outside 0 to 4 is kept",
        "dotdiw",
        "    if priority is not None and not 0 <= priority <= 4:\n",
        "    if False:\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_priority_outside_0_to_4_is_refused"],
    ),
    (
        "a close reads a deleted root's id as its step's",
        "dotdiw",
        '    if whole["status"] != "completed":\n        return failed_as(CloseItemResponse, "item-not-found", whole["summary"])\n',
        '    if False:\n        return failed_as(CloseItemResponse, "item-not-found", whole["summary"])\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_close_of_a_root_held_no_more_closes_no_other"],
    ),
    (
        "a deleted root's short id is read as its step's",
        "dotdiw",
        '        or not (other.startswith(word) or "-" + word in other)\n',
        "        or not other.startswith(word)\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_close_of_a_root_held_no_more_closes_no_other"],
    ),
    (
        "a word bd reads as another item's names that item",
        "dotdiw",
        '        or not (other.startswith(word) or "-" + word in other)\n',
        "        or True\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_an_update_of_a_root_held_no_more_writes_no_other",
        ],
    ),
    (
        "the ids an update writes are not read before it runs",
        "dotdiw",
        '        return "checked", words if status == "closed" else None, edges, words\n',
        '        return "checked", words if status == "closed" else None, edges, []\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_an_update_of_a_root_held_no_more_writes_no_other",
        ],
    ),
    (
        "a claim writes by the word given, not the id it names",
        "dotdiw",
        'address = shown.get("nativeId") or str(item["id"])',
        'address = request["id"]',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_claim_is_recorded_on_the_step_named",
        ],
    ),
    (
        "a claim reads a deleted root's short id as its step's",
        "dotdiw",
        '        shown = shown_for_a_word(\n            request["id"], invoke_tracker(',
        '        shown = (lambda word, shown: shown)(\n            request["id"], invoke_tracker(',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_a_claim_is_recorded_on_the_step_named",
        ],
    ),
    (
        "a step of a run is found by its label alone",
        "dotdiw",
        '            BEADS_RUN_LABEL in (row.get("labels") or [])\n            or any(field in role for field in ("run", "runIdentity", "within", "withinIdentity"))\n            or ident in runs\n            or any(ident.startswith(n + ".") for n in runs)\n',
        '            BEADS_RUN_LABEL in (row.get("labels") or [])\n            or ident in runs\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_step_of_a_run_without_its_label_is_still_found_by_its_id",
        ],
    ),
    (
        "a command takes the run label off a step",
        "dotdiw",
        "    unlabelled = beads_label_kept(reading, root)\n",
        "    unlabelled = None\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_command_takes_the_run_label_off_a_step",
        ],
    ),
    (
        "labels given together are read as one",
        "dotdiw",
        "                out += [x.strip() for x in next(csv.reader([value]), [])]\n",
        "                out += [value]\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_command_takes_the_run_label_off_a_step",
        ],
    ),
    (
        "a label remove of the run label runs",
        "dotdiw",
        ' or args[0] in ("update", "q", "label", "dep", "link", "reopen")\n',
        ' or args[0] in ("update", "q", "dep", "link")\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_under_beads_no_command_takes_the_run_label_off_a_step",
        ],
    ),
    (
        "a run made in a move waits on a write after the create",
        "dotdiw",
        '    if moved.get("run"):\n        argv += ["--labels=" + BEADS_RUN_LABEL]\n',
        '    if moved.get("run"):\n        code, out, err = beads_quiet(["update", str(moved["run"]), "--json"], root)\n        if code != 0:\n            return beads_failed(CreateItemResponse, out, err, [])\n        argv += ["--labels=" + BEADS_RUN_LABEL]\n',
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_a_closed_run_moves_into_beads_whole_though_bd_refuses_its_updates",
        ],
    ),
    (
        "a need under beads is given by bd's own reading of an id",
        "dotdiw",
        '    code, out, err = beads_batch([["dep", "add", request["id"], request["needs"]]], root)\n',
        '    code, out, err = beads_quiet(["dep", "add", request["id"], request["needs"]], root)\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_need_of_an_item_held_no_more_is_given_to_no_other",
        ],
    ),
    (
        "a step of a run is found by its label or its id alone",
        "dotdiw",
        '            or any(field in role for field in ("run", "runIdentity", "within", "withinIdentity"))\n            or ident in runs\n',
        "            or ident in runs\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_step_made_under_another_item_without_its_label_is_found_by_its_run",
        ],
    ),
    (
        "a close is named this one's whoever made it",
        "dotdiw",
        '        if row.get("status") == "closed" and row.get("closed_by_session") == session\n',
        '        if row.get("status") == "closed"\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_another_made_first_is_named_closed_already",
        ],
    ),
    (
        "an item bd closed in the place of the one named goes unnamed",
        "dotdiw",
        "                    + [i for i in instead if i in now and i in before]\n",
        "                    + []\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_close_of_a_step_deleted_as_it_closes_names_the_sibling_bd_closed",
        ],
    ),
    (
        "bd's close is forced past its rule",
        "dotdiw",
        '        argv = ["close", ident, "--json"]',
        '        argv = ["close", ident, "--json", "--force"]',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_close_bds_rule_refuses_writes_nothing"],
    ),
    (
        "a molecule bd closed with its last step goes unnamed",
        "dotdiw",
        '                        and o.get("kind") == "root"\n                        and i in now\n                        and now[i].get("status") == "closed"\n',
        "                        and False\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_molecule_bd_closes_with_its_last_step_is_named_after_it",
        ],
    ),
    (
        "the item is given as bd printed it, though it stands open",
        "dotdiw",
        '    if answer["status"] != "blocked" and item is not None and not recovery_read:\n'
        '        answer["item"] = item\n',
        '    if answer["status"] != "blocked" and item is not None and not recovery_read:\n'
        '        answer["item"] = beads_record(printed[0]) if left_open and printed else item\n',
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_close_bd_answers_and_does_not_make_is_no_close"],
    ),
    (
        "beads writes a claim's values to the item bd shows",
        "dotdiw",
        '    whole = shown_by_its_id(ident, {"status": "completed", "item": found[0]})\n',
        '    whole = {"status": "completed"}\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_claims_values_go_to_no_other_item_than_the_one_named",
        ],
    ),
    (
        "beads takes values bd wrote to another item as recorded",
        "dotdiw",
        "        if wrote and ident not in wrote:\n            return failed_as(\n                RecordValuesResponse,\n",
        "        if False:\n            return failed_as(\n                RecordValuesResponse,\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_claims_values_go_to_no_other_item_than_the_one_named",
        ],
    ),
    (
        "beads numbers a label new to an item from the start",
        "dotdiw",
        "    last = max((n for n, _, _ in held), default=-1)\n",
        "    last = -1\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_claims_values_are_kept_under_keys_of_their_own"],
    ),
    (
        "beads keeps a label given empty and again in its place",
        "dotdiw",
        "    first = {label: n for n, label, _ in held if label not in emptied}\n",
        "    first = {label: n for n, label, _ in held}\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_claims_values_are_kept_under_keys_of_their_own"],
    ),
    (
        "beads moves a label given again to the end",
        "dotdiw",
        '        if v["label"] not in first:\n',
        "        if True:\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_claims_values_are_kept_under_keys_of_their_own"],
    ),
    (
        "beads keeps a label given empty",
        "dotdiw",
        '            flags.append("--unset-metadata=" + key)\n',
        "            pass\n",
        ["test_dotdiw.py", "TheBeadsAdapter.test_a_claims_values_are_kept_under_keys_of_their_own"],
    ),
    (
        "a claim the tracker declines is reported as its failure",
        "dotdiw",
        '            if recorded.get("reason") in ("item-not-found", "unsupported", "step-closed")\n',
        '            if recorded.get("reason") in ("item-not-found", "step-closed")\n',
        ["test_promise.py", "AStepsRun.test_a_tracker_that_records_no_values_says_so"],
    ),
    (
        "a write on a stale read writes anyway",
        "dotdiw",
        "        if now != etag:\n",
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_a_write_on_a_stale_read_writes_nothing",
        ],
    ),
    (
        "an item gone is taken as unchanged",
        "dotdiw",
        '            if shown.get("reason") == "item-not-found":\n                changed.append(etag)\n',
        '            if shown.get("reason") == "item-not-found":\n                pass\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_an_item_gone_has_changed",
        ],
    ),
    (
        "an ETag not in dotdiw's form is compared",
        "dotdiw",
        "        if form is None:\n",
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_an_etag_that_is_none_of_dotdiws_is_refused_before_anything",
        ],
    ),
    (
        "the tracker door stamps no ETag",
        "dotdiw",
        "    stamp_etags(kinds, response)\n    settle_exit_code(operation, response)\n",
        "    settle_exit_code(operation, response)\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_every_read_of_an_unchanged_item_gives_one_etag",
        ],
    ),
    (
        "an item's ETag leaves a field out",
        "dotdiw",
        '    own = {k: v for k, v in record.items() if k != "etag"}\n',
        '    own = {k: v for k, v in record.items() if k not in ("etag", "assignee")}\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_any_change_to_an_item_changes_its_etag",
        ],
    ),
    (
        "a run's ETag leaves its items out",
        "dotdiw",
        "    held = [item_etag(root, run_context=True)] + sorted(\n        item_etag(i, run_context=True) for i in items\n    )\n",
        "    held = [item_etag(root)]\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_a_run_has_one_etag_over_every_item_poured_in_it",
        ],
    ),
    (
        "a claim takes no lock",
        "dotdiw",
        '    where = {"root": request.get("root"), "tracker": request.get("tracker")}\n    with held_for_writing(request.get("root"), request.get("tracker")) as held:',
        '    where = {"root": request.get("root"), "tracker": request.get("tracker")}\n    with contextlib.nullcontext(True) as held:',
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_a_claim_waits_on_the_workspace_lock",
        ],
    ),
    (
        "a claim's values compare nothing",
        "dotdiw",
        '        if request.get("etags"):\n            compared = invoke(\n                "operation.compare-what-was-read", dict(where, etags=request["etags"])\n',
        '        if False:\n            compared = invoke(\n                "operation.compare-what-was-read", dict(where, etags=request["etags"])\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_values_on_a_stale_run_are_not_recorded",
        ],
    ),
    (
        "a create compares nothing",
        "dotdiw",
        '        if etags:\n            compared = invoke(\n                "operation.compare-what-was-read",\n                {"root": root, "tracker": request.get("tracker"), "etags": etags},\n',
        '        if False:\n            compared = invoke(\n                "operation.compare-what-was-read",\n                {"root": root, "tracker": request.get("tracker"), "etags": etags},\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_a_create_under_a_parent_holds_to_the_parents_etag",
        ],
    ),
    (
        "a write answered in records compares nothing",
        "dotdiw",
        "                return refusal(operation, [compared])\n        if captured is not None:\n",
        "                pass\n        if captured is not None:\n",
        [
            "test_dotdiw.py",
            "TheLocalAdapterHeldToWhatWasRead.test_a_write_on_a_stale_read_writes_nothing",
        ],
    ),
    (
        "a write checked under the pass-through compares nothing",
        "dotdiw",
        '                return refusal(operation, [compared])\n        admitting = named == "assign"',
        '                pass\n        admitting = named == "assign"',
        [
            "test_dotdiw.py",
            "TheBeadsAdapterHeldToWhatWasRead.test_a_write_on_a_stale_read_writes_nothing",
        ],
    ),
    (
        "a command run as it is compares nothing",
        "dotdiw",
        "                    return refusal(None, [compared])\n            if reopened or dropped:\n",
        "                    pass\n            if reopened or dropped:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapterHeldToWhatWasRead.test_a_command_passed_through_as_it_is_holds_to_its_etags",
        ],
    ),
    (
        "beads lists an item without its description",
        "dotdiw",
        '    argv = ["list", "--json", "-n", "0"]\n',
        '    argv = ["list", "--json", "--brief", "-n", "0"]\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapterHeldToWhatWasRead.test_a_listing_holds_every_field_of_each_item",
        ],
    ),
    (
        "beads answers a write's time to the microsecond",
        "dotdiw",
        '        "createdAt": beads_held_time(row.get("created_at")),\n',
        '        "createdAt": row.get("created_at"),\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapterHeldToWhatWasRead.test_a_record_a_write_answers_is_the_record_bd_holds",
        ],
    ),
    (
        "without a terminal, show runs as the tracker prints it",
        "dotdiw",
        '    return len(plain) == 1 if verb == "show" else not plain\n',
        "    return False\n",
        [
            "test_dotdiw.py",
            "ServedOverGrpcUnderBeads.test_a_write_on_a_stale_read_is_aborted_and_writes_nothing",
        ],
    ),
    (
        "gRPC answers a stale write as a response",
        "dotdiw",
        '        if response.get("reason") == "changed-since-read":\n            context.abort(grpc.StatusCode.ABORTED, response["summary"])\n',
        "",
        [
            "test_dotdiw.py",
            "ServedOverGrpc.test_a_write_on_a_stale_read_is_aborted_and_writes_nothing",
        ],
    ),
    (
        "gRPC lets a client say a terminal is there",
        "dotdiw",
        '        request.pop("terminal", None)\n',
        "",
        [
            "test_dotdiw.py",
            "ServedOverGrpcUnderBeads.test_a_client_never_has_a_terminal",
        ],
    ),
    (
        "gRPC projects an internal-only operation",
        "dotdiw",
        '    for spec in DOOR.values():\n        if spec["visibility"] == "internal-only":\n            continue\n',
        "    for spec in DOOR.values():\n        if False:\n            continue\n",
        [
            "test_promise.py",
            "TheGrpcProjection.test_the_operations_served_are_those_with_a_body_not_internal_only",
        ],
    ),
    (
        "a loaded tracker's lock is its checkout's",
        "dotdiw",
        "    if adapter is not None and is_loaded(adapter):\n",
        "    if False:\n",
        [
            "test_jira.py",
            "TwoCheckoutsOnOneProject.test_a_write_from_another_checkout_waits_then_finds_it_changed",
        ],
    ),
    (
        "two moves of one workspace run at once",
        "dotdiw",
        "    with held_at(os.path.join(ws, MIGRATION_LOCK)) as held:\n",
        "    with contextlib.nullcontext(True) as held:\n",
        [
            "test_jira.py",
            "OneMoveOfAWorkspaceAtATime.test_a_second_move_waits_and_makes_nothing_the_first_made",
        ],
    ),
    (
        "gRPC reads a value's empty text as none given",
        "dotdiw",
        "    for name in sorted(kind.__required_keys__ - out.keys()) if within else []:\n",
        "    for name in []:\n",
        [
            "test_dotdiw.py",
            "ServedOverGrpc.test_an_empty_text_in_a_value_is_given",
        ],
    ),
    (
        "a process keeps the checkout's choice for every request",
        "dotdiw",
        "    if stamp is not None and known is not None and known[0] == stamp:\n        return known[1]\n",
        "    if known is not None:\n        return known[1]\n",
        [
            "test_jira.py",
            "OneTrackerForARequest.test_a_choice_made_on_the_command_line_holds_for_the_next_request",
        ],
    ),
    (
        "a request finds the checkout's tracker again at each step",
        "dotdiw",
        "    held = scope.trackers if scope is not None else {}\n    if root not in held:\n",
        "    held = scope.trackers if scope is not None else {}\n    if True:\n",
        [
            "test_jira.py",
            "AWriteKeepsTheTrackerItResolved.test_a_tracker_found_by_its_store_holds_for_the_write",
        ],
    ),
    (
        "a choice written leaves the tracker the request found",
        "dotdiw",
        "        scope.workspaces.pop(root, None)\n        scope.trackers.pop(root, None)\n",
        "        scope.workspaces.pop(root, None)\n",
        [
            "test_jira.py",
            "OneAdoptionOfACheckoutAtATime.test_an_adoption_naming_no_tracker_keeps_the_one_chosen_meanwhile",
        ],
    ),
    (
        "an adoption keeps the key it read before it held the checkout",
        "dotdiw",
        '        forget_workspace(root)\n        prefix = request.get("prefix")\n',
        '        prefix = request.get("prefix")\n',
        [
            "test_dotdiw.py",
            "OneAdoptionOfACheckoutAtATime.test_a_second_adoption_finds_the_key_written_since_it_looked",
        ],
    ),
    (
        "two adoptions of a checkout run at once",
        "dotdiw",
        "    with held_at(lock, until_logged=False) as held:\n",
        "    with contextlib.nullcontext(True) as held:\n",
        [
            "test_dotdiw.py",
            "OneAdoptionOfACheckoutAtATime.test_a_second_adoption_waits_for_the_first_to_write_its_key",
        ],
    ),
    (
        "init writes an earlier version's choice unheld",
        "dotdiw",
        "        with held_at(adoption_lock(root), until_logged=False) as held:\n",
        "        with contextlib.nullcontext(True) as held:\n",
        [
            "test_dotdiw.py",
            "AnUpgradeKeepsAChoiceMadeMeanwhile.test_a_switch_while_init_holds_the_checkout_waits",
        ],
    ),
    (
        "init writes a choice without reading it again once it holds the checkout",
        "dotdiw",
        "            if held and tracker_name(root) is None:\n",
        "            if held:\n",
        [
            "test_dotdiw.py",
            "AnUpgradeKeepsAChoiceMadeMeanwhile.test_a_switch_before_init_holds_the_checkout_stands",
        ],
    ),
    (
        "an adoption told of its git directory through GIT_DIR locks another",
        "dotdiw",
        '    common = git(["rev-parse", "--git-common-dir"], root).strip()\n',
        '    common = os.path.dirname(checkout_config(root) or "")\n',
        [
            "test_dotdiw.py",
            "OneAdoptionOfACheckoutAtATime.test_an_adoption_told_the_git_directory_waits_all_the_same",
        ],
    ),
    (
        "a move opens its target unheld by an adoption",
        "dotdiw",
        "        with held_at(adoption_lock(root), until_logged=False) as adopting:\n",
        "        with contextlib.nullcontext(True) as adopting:\n",
        [
            "test_jira.py",
            "OneFirstOpenOfACheckoutsTracker.test_an_adoption_while_a_move_opens_jira_keeps_the_moves_project",
        ],
    ),
    (
        "a create under a parent given no ETags is made unheld",
        "dotdiw",
        '        if etags or request.get("parent")\n',
        "        if etags\n",
        [
            "test_jira.py",
            "WorkMadeUnderAnIssueWhileItCloses.test_a_child_named_while_its_parent_closes_waits",
        ],
    ),
    (
        "a pour makes its steps unheld",
        "dotdiw",
        '    with (\n        contextlib.nullcontext(True)\n        if checkpoint\n        else held_for_writing(root, request.get("tracker"))\n    ) as held:\n',
        "    with contextlib.nullcontext(True) as held:\n",
        [
            "test_jira.py",
            "WorkMadeUnderAnIssueWhileItCloses.test_a_step_closed_while_its_pour_runs_waits",
        ],
    ),
    (
        "init brings a store up to date unheld",
        "dotdiw",
        '            held_for_writing(root, request.get("tracker"), until_logged=False)\n',
        "            contextlib.nullcontext(True)\n",
        [
            "test_dotdiw.py",
            "AnUpgradeWaitsForAWriteHeldToWhatItRead.test_init_waits_for_a_write_between_its_compare_and_its_write",
        ],
    ),
    (
        "a quick capture passed through runs unheld",
        "dotdiw",
        'TRACKER_HELD_AS_IT_IS = ("q", "reopen")\n',
        'TRACKER_HELD_AS_IT_IS = ("reopen",)\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapterHeldToWhatWasRead.test_a_quick_capture_under_an_issue_waits_for_its_close",
        ],
    ),
    (
        "a reopen passed through runs unheld",
        "dotdiw",
        'TRACKER_HELD_AS_IT_IS = ("q", "reopen")\n',
        'TRACKER_HELD_AS_IT_IS = ("q",)\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapterHeldToWhatWasRead.test_a_reopen_under_an_issue_waits_for_its_close",
        ],
    ),
    (
        "a command read whole is held by its first word",
        "dotdiw",
        '            asks, closing_words, edges, writes = what_the_command_asks(reading)\n            named = str((reading.get("command") or [""])[0])\n',
        "            asks, closing_words, edges, writes = what_the_command_asks(reading)\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapterHeldToWhatWasRead.test_a_reopen_under_an_issue_waits_for_its_close",
        ],
    ),
    (
        "a move writes to its target unheld",
        "dotdiw",
        "        with held_for_writing(root, dst) as writing:\n",
        "        with contextlib.nullcontext(True) as writing:\n",
        [
            "test_jira.py",
            "AMoveWritesUnderTheTargetsLock.test_a_resumed_move_cannot_write_between_a_compare_and_its_write",
        ],
    ),
    (
        "a move lets go of its target between its writes",
        "dotdiw",
        "        with held_for_writing(root, dst) as writing:",
        "        with contextlib.nullcontext(True) as writing:",
        [
            "test_jira.py",
            "AMoveWritesUnderTheTargetsLock.test_a_step_closed_before_the_move_makes_it_need_its_build_waits",
        ],
    ),
    (
        "a stopped move's step closes",
        "dotdiw",
        "    stopped = stopped_here(common) if closing_words or admitting else MigrationHolds()\n",
        "    stopped = MigrationHolds()\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_step_it_made_stays_unclosed_until_a_run_finishes_it",
        ],
    ),
    (
        "a stopped move's step closes through the pass-through",
        "dotdiw",
        "    stopped = stopped_here(common) if closing_words or admitting else MigrationHolds()\n",
        "    stopped = stopped_here(common) if every is None and closing_words else MigrationHolds()\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_an_issue_a_stopped_move_made_closes_once_it_is_finished",
        ],
    ),
    (
        "a close with no pass-through is not held to a stopped move",
        "dotdiw",
        '            common, plain if operation == "operation.close-item" else None, edges, None, (), holds\n',
        "            common, None, edges, None, (), holds\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_step_it_made_stays_unclosed_until_a_run_finishes_it",
        ],
    ),
    (
        "ready gives a stopped move's steps",
        "dotdiw",
        '        if answer["status"] == "completed" and (stopped or parent):\n',
        '        if answer["status"] == "completed" and parent:\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_naming_no_pair_holds_what_its_stopped_run_made_before_any_run",
        ],
    ),
    (
        "a loaded tracker holds only this checkout's stopped moves",
        "dotdiw",
        '        os.path.join(os.path.expanduser(DOTDIW_HOME), "*")\n',
        "        ws\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_another_checkout_on_the_project_cannot_close_it_either",
        ],
    ),
    (
        "a shipped tracker holds no stopped move",
        "dotdiw",
        "        else ws\n    )\n",
        "        else os.devnull\n    )\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_under_local_the_checkouts_own_record_holds_it",
        ],
    ),
    (
        "a stopped move holds what it settled",
        "dotdiw",
        "            for source, key in ids.items()\n            if source not in settled",
        "            for source, key in ids.items()",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_step_it_made_stays_unclosed_until_a_run_finishes_it",
        ],
    ),
    (
        "a close blocked by a move is said in bd's words",
        "dotdiw",
        '            if answer.get("reason") == "blocked" and answer.get("blockedBy"):\n',
        '            if answer.get("reason") == "blocked":\n',
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_an_issue_a_stopped_move_made_closes_once_it_is_finished",
        ],
    ),
    (
        "jira names no issue it made and could not read back",
        "trackers/jira.py",
        '        out = dict(\n            out, madeId=IssueTarget.from_issue(allocation, allocation["project"]).receipt_id()\n        )\n',
        "        out = dict(out)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_and_could_not_read_back_is_finished_not_made_again",
        ],
    ),
    (
        "a move forgets an item the target made and could not read back",
        "dotdiw",
        '                    if made.get("madeId"):\n',
        "                    if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_and_could_not_read_back_is_finished_not_made_again",
        ],
    ),
    (
        "a move takes an item made half for whole",
        "dotdiw",
        '                        unread.append(item["id"])\n',
        "                        pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "a move reads no item it made unread from its source",
        "dotdiw",
        '                wholes[item["id"]] = shown["item"]\n'
        '                item = listed_ids[key] = shown["item"]\n',
        "                if key not in ids or key in settled:\n"
        '                    wholes[item["id"]] = shown["item"]\n'
        '                    item = listed_ids[key] = shown["item"]\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_unfinished_item_is_taken_as_jira_shows_it_while_its_search_lags",
        ],
    ),
    (
        "a move finishes an item that holds not what its make gave",
        "dotdiw",
        "                if lacks:\n",
        "                if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "a move holds an item gone from the target",
        "dotdiw",
        '                if there.get("reason") == "item-not-found":\n                    if ids[ident] not in deleted:\n',
        "                if False:\n                    if ids[ident] not in deleted:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "a move keeps the id of an item gone from the target",
        "dotdiw",
        "                    forget(ident)\n                    for held in (settled, unread, unparented, relink):",
        "                    pass\n                    for held in (settled, unread, unparented, relink):",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "a move reads an item it finished back on every run",
        "dotdiw",
        '                    if item["id"] in unread:\n                        unread.remove(item["id"])\n',
        '                    if item["id"] in unread:\n                        pass\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_and_could_not_read_back_is_finished_not_made_again",
        ],
    ),
    (
        "a move reads back no step",
        "dotdiw",
        'MADE_ONLY_BY_A_MAKE = ("description", "verifyUsing", "step", "claim", "run")\n',
        'MADE_ONLY_BY_A_MAKE = ("description", "verifyUsing", "claim", "run")\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "a move from a store with unfinished imports runs",
        "dotdiw",
        "            if half:\n",
        "            if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_from_jira_waits_for_the_move_into_it_to_finish",
        ],
    ),
    (
        "a move into another store holds items here",
        "dotdiw",
        '        if here and isinstance(record.get("store"), str) and record["store"] != here:\n',
        "        if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_on_another_site_is_no_part_of_this_ones_move",
        ],
    ),
    (
        "a move records no store",
        "dotdiw",
        '        record["fromStore"], record["store"] = source_store, here\n',
        '        record["fromStore"], record["store"] = source_store, None\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_on_another_site_is_no_part_of_this_ones_move",
        ],
    ),
    (
        "a stopped move asks the tracker no store",
        "dotdiw",
        '    here = kept() if any(isinstance(r.get("store"), str) for r, _, _ in unsettled) else None\n',
        "    here = None\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_on_another_site_is_no_part_of_this_ones_move",
        ],
    ),
    (
        "jira names no store",
        "trackers/jira.py",
        '        "storeId": "%s/projects/%s" % (cfg[0], project) if cfg is not None and project else None,\n',
        '        "storeId": None,\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_on_another_site_is_no_part_of_this_ones_move",
        ],
    ),
    (
        "a move records no checkout",
        "dotdiw",
        '        record["checkout"] = root\n',
        "        pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_and_could_not_read_back_is_finished_not_made_again",
        ],
    ),
    (
        "a stopped move says not where to run it again",
        "dotdiw",
        '            again = " in %s" % checkout\n',
        '            again = ""\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_step_it_made_stays_unclosed_until_a_run_finishes_it",
        ],
    ),
    (
        "ready reads unheld",
        "dotdiw",
        '        else held_for_writing(common.get("root"), common.get("tracker"), until_logged=False)\n    ) as held:\n',
        "        else contextlib.nullcontext(True)\n    ) as held:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_ready_reads_the_issues_and_the_record_at_one_moment",
        ],
    ),
    (
        "a pass-through's ready lists a stopped move's issues",
        "dotdiw",
        "            stopped = stopped_here(common) if ready else {}\n",
        "            stopped = {}\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_an_issue_a_stopped_move_made_closes_once_it_is_finished",
        ],
    ),
    (
        "a pass-through's ready is refused whole while a move stands",
        "dotdiw",
        '            if stopped and named == "ready" and read_in_records(argv):\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_an_issue_a_stopped_move_made_closes_once_it_is_finished",
        ],
    ),
    (
        "a pass-through's ready with options runs while a move stands",
        "dotdiw",
        "            if stopped:\n                source, target, again = stopped[sorted(stopped)[0]]\n                said = READY_UNFINISHED % (\n",
        "            if False:\n                source, target, again = stopped[sorted(stopped)[0]]\n                said = READY_UNFINISHED % (\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_an_issue_a_stopped_move_made_closes_once_it_is_finished",
        ],
    ),
    (
        "a move into another store reuses what it made there",
        "dotdiw",
        '        elsewhere = held_to("to", here)\n',
        "        elsewhere = None\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_run_of_the_move_on_another_site_writes_nothing_there",
        ],
    ),
    (
        "a move finished in another store says to finish it",
        "dotdiw",
        "                    % (src, dst, some_of(unfinished), recorded, dst, where, dst, recorded)\n                    if unfinished\n",
        "                    % (src, dst, some_of(unfinished), recorded, dst, where, dst, recorded)\n                    if True\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_finished_on_one_site_writes_nothing_on_another",
        ],
    ),
    (
        "a move holds a record naming no store to the store named now",
        "dotdiw",
        "            recorded = record.get(key) or told\n",
        "            recorded = record.get(key) or told or now\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_that_names_no_store_is_held_to_one_only_once_told",
        ],
    ),
    (
        "a move takes an item not found for deleted",
        "dotdiw",
        "                    if ids[ident] not in deleted:\n                        return not_found(ident)\n                    lost.add(ident)\n",
        "                    lost.add(ident)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_cannot_find_is_held_until_it_reads_or_its_deletion_is_said",
        ],
    ),
    (
        "a move told of a deletion makes again what it reads",
        "dotdiw",
        '                if there.get("reason") == "item-not-found":\n                    if ids[ident] not in deleted:\n',
        '                if there.get("reason") == "item-not-found" or ids[ident] in deleted:\n                    if ids[ident] not in deleted:\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_cannot_find_is_held_until_it_reads_or_its_deletion_is_said",
        ],
    ),
    (
        "a move hears no deletion",
        "dotdiw",
        '        deleted = set(request.get("deletedIds") or [])  # deleted in the target, the run is told\n',
        "        deleted: set[str] = set()\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "the journey drops the deletions",
        "dotdiw",
        '            "deletedIds": request.get("deletedIds"),\n',
        '            "deletedIds": None,\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "the command line drops --deleted",
        "dotdiw",
        "                if told is not None:\n                    told.append(value)\n",
        "                if told is not None:\n                    pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_without_its_step_is_made_again_once_deleted",
        ],
    ),
    (
        "jira asks no project of an issue",
        "trackers/jira.py",
        '    "description,project,statuscategorychangedate"\n',
        '    "description,statuscategorychangedate"\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira shows an issue of another project",
        "trackers/jira.py",
        "        else:\n            issue = fetch_here(key, project)\n        if issue is None:",
        "        else:\n            issue = fetch(key)\n        if issue is None:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira closes an issue of another project",
        "trackers/jira.py",
        "issue = fetch_here(key, project, observations)\n        if issue is None:",
        "issue = fetch(key, observations)\n        if issue is None:",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_refused_foreign_close_publishes_no_identity",
        ],
    ),
    (
        "jira records values on an issue of another project",
        "trackers/jira.py",
        'def jira_record_values(request: Request) -> Response:\n    """operation.record-values: the values given, kept whole in one issue\n    property named after every write the issue holds, so that a write is\n    there whole or not at all and is read after them: a write cut short\n    reads as it was, writers of the same labels at once leave one write\n    whole, and a writer of other labels keeps what it recorded. Values more\n    than one property holds are kept in as few as hold them, a text longer\n    than one holds cut in pieces, each named after the one before and all\n    one write (keep_values), read whole or not at all."""\n    if config() is None:\n        return dict(NOT_CONFIGURED)\n    project, refused = opened(request.get("root"))\n    if refused or not project:\n        return refused or dict(NO_WORKSPACE)\n    key = request["id"]\n    try:\n        issue = fetch_here(key, project)',
        'def jira_record_values(request: Request) -> Response:\n    """operation.record-values: the values given, kept whole in one issue\n    property named after every write the issue holds, so that a write is\n    there whole or not at all and is read after them: a write cut short\n    reads as it was, writers of the same labels at once leave one write\n    whole, and a writer of other labels keeps what it recorded. Values more\n    than one property holds are kept in as few as hold them, a text longer\n    than one holds cut in pieces, each named after the one before and all\n    one write (keep_values), read whole or not at all."""\n    if config() is None:\n        return dict(NOT_CONFIGURED)\n    project, refused = opened(request.get("root"))\n    if refused or not project:\n        return refused or dict(NO_WORKSPACE)\n    key = request["id"]\n    try:\n        issue = fetch(key)',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira updates an issue of another project",
        "trackers/jira.py",
        '        issue = fetch_here(key, project)\n        if issue is None:\n            return {\n                "status": "failed",\n                "reason": "item-not-found",\n                "exitCode": 1,\n                "summary": "%s names no issue here." % key,\n            }\n        target = IssueTarget.from_issue(issue, project)\n        key = target.key\n',
        '        issue = fetch(key)\n        if issue is None:\n            return {\n                "status": "failed",\n                "reason": "item-not-found",\n                "exitCode": 1,\n                "summary": "%s names no issue here." % key,\n            }\n        project = issue["fields"]["project"]["key"]\n        target = IssueTarget.from_issue(issue, project)\n        key = target.key\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira sets a parent of another project",
        "trackers/jira.py",
        '            above = fetch_here(request["parent"], project)\n',
        '            above = fetch(request["parent"])\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira links an issue of another project",
        "trackers/jira.py",
        "            issue = fetch_here(one, project)\n",
        "            issue = fetch(one)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira closes the root another project's issue stands under",
        "trackers/jira.py",
        "        above = fetch_here(lookup, project)\n        if above is None or (must_be_root and",
        "        above = fetch(lookup) if must_be_root else fetch_here(lookup, project)\n        if above is None or (must_be_root and",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira closes the root another project's issue was poured in",
        "trackers/jira.py",
        '            if above and above["fields"]["project"]["key"] != project:\n',
        "            if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "a move from another store reuses what it read",
        "dotdiw",
        '            if elsewhere := held_to("from", source_store):\n',
        '            if False and (elsewhere := held_to("from", source_store)):\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_stopped_move_from_one_site_finishes_from_it_alone",
        ],
    ),
    (
        "a move finished from another store says to finish it",
        "dotdiw",
        "                    % (src, dst, recorded, some_of(unfinished), src, where, src, recorded)\n                    if unfinished\n",
        "                    % (src, dst, recorded, some_of(unfinished), src, where, src, recorded)\n                    if True\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_from_one_site_is_no_move_from_another",
        ],
    ),
    (
        "a move records no store read from",
        "dotdiw",
        '        record["fromStore"], record["store"] = source_store, here\n',
        '        record["fromStore"], record["store"] = None, here\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_from_one_site_is_no_move_from_another",
        ],
    ),
    (
        "a move takes a store it is told over the record's",
        "dotdiw",
        "            recorded = record.get(key) or told\n",
        "            recorded = told or record.get(key)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_run_of_the_move_on_another_site_writes_nothing_there",
        ],
    ),
    (
        "a move keeps no store it is told",
        "dotdiw",
        '        told = bool(ids) and (record.get("fromStore"), record.get("store")) != (source_store, here)\n',
        "        told = False\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_told_its_store_keeps_it_though_nothing_is_written",
        ],
    ),
    (
        "a move hears the store told of the other side",
        "dotdiw",
        '                ("fromStore", src, request.get("fromStore"))\n',
        '                ("fromStore", src, request.get("toStore"))\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_told_its_store_keeps_it_though_nothing_is_written",
        ],
    ),
    (
        "a move names a store where the target names none",
        "dotdiw",
        "            where = now or STORE_UNNAMED\n",
        "            where = now\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_target_that_names_no_store_now_is_held_to_none",
        ],
    ),
    (
        "a move asks the store of the other side",
        "dotdiw",
        '                    ("read from", "--from-store") if side == "from" else ("wrote to", "--to-store")\n',
        '                    ("read from", "--from-store") if side == "to" else ("wrote to", "--to-store")\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_that_names_no_store_is_held_to_one_only_once_told",
        ],
    ),
    (
        "the journey drops the store written to",
        "dotdiw",
        '            "toStore": request.get("toStore"),\n',
        '            "toStore": None,\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_that_names_no_store_is_held_to_one_only_once_told",
        ],
    ),
    (
        "the journey drops the store read from",
        "dotdiw",
        '            "fromStore": request.get("fromStore"),\n',
        '            "fromStore": None,\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_told_its_store_keeps_it_though_nothing_is_written",
        ],
    ),
    (
        "the command line drops --to-store",
        "dotdiw",
        "                elif field:\n                    stores[field] = value\n",
        "                elif field:\n                    pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_that_names_no_store_is_held_to_one_only_once_told",
        ],
    ),
    (
        "the command line drops --from-store=",
        "dotdiw",
        '                option, eq, value = words[i].partition("=")\n',
        '                option, eq, value = words[i], "", ""\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_that_names_no_store_read_from_is_held_to_one_only_once_told",
        ],
    ),
    (
        "jira makes an issue under a parent of another project",
        "trackers/jira.py",
        "                above = fetch_here(address, project) if address else None",
        "                above = fetch(address) if address else None",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira makes an issue in a run of another project",
        "trackers/jira.py",
        '            for field, participant in (("parent", "parent"), ("run", "run"), ("within", "caller")):',
        '            for field, participant in (("parent", "parent"), ("within", "caller")):',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira checks no parent a create names",
        "trackers/jira.py",
        '    if config() is not None and (\n        request.get("parent")',
        '    if False and (\n        request.get("parent")',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira counts only its project's children",
        "trackers/jira.py",
        '    found = {i["key"]: record(i) for i in search("parent = %s ORDER BY created ASC" % text(key))}\n',
        '    found = {\n        i["key"]: record(i)\n        for i in search(\n            "project = %s AND parent = %s ORDER BY created ASC" % (text(project), text(key))\n        )\n    }\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_checkout_on_another_project_reaches_no_issue_of_this_one",
        ],
    ),
    (
        "jira's ready takes another project's need for open",
        "trackers/jira.py",
        "            dependency_issue = listed_issue(key, None, visible_only=True)",
        "            dependency_issue = listed_issue(key, project, visible_only=True)",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_waiting_on_a_closed_issue_of_another_project_is_ready",
        ],
    ),
    (
        "jira's ready takes another project's need for closed",
        "trackers/jira.py",
        "        records = choice_evidence_records(issues, inactive_edges, inventory.verified_runs)",
        '        records = choice_evidence_records(issues, inactive_edges, inventory.verified_runs)\n        for key, issue in issues.items():\n            if issue["fields"]["project"]["key"] != project:\n                records[key]["status"] = "closed"',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_waiting_on_a_closed_issue_of_another_project_is_ready",
        ],
    ),
    (
        "a move settles nothing before its closes",
        "dotdiw",
        '            done = [\n                i["id"]\n                for i in unsettled\n                if i["id"] not in starting_after_closes\n'
        '                and (i.get("status") != "closed" or i["id"] in relink)\n            ]\n',
        "            done: list[str] = []\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_close_the_target_refuses_holds_only_what_is_closed",
        ],
    ),
    (
        "a move settles nothing as it closes",
        "dotdiw",
        '                        if failure := settle([item["id"]]):\n                            return failure\n                        open_there.discard(copy_address(item["id"]))\n                        save()',
        "                        pass",
        [
            "test_tracker.py",
            "AnInterruptedMove.test_a_finished_move_writes_nothing_again",
        ],
    ),
    (
        "a move holds what it is told the source deleted",
        "dotdiw",
        "                for absent_source in missing:\n                    mark_settled(absent_source)\n",
        "                pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "a move says nothing of what it left as made",
        "dotdiw",
        '            if said.get("leftAsMade"):\n',
        "            if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "a move reads back only what it could not read",
        "dotdiw",
        "                if i in missing or i in byid and (i not in settled or ids[i] in deleted)\n",
        "                if i in unread and i in byid\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_deleted_in_jira_is_made_again_once_said",
        ],
    ),
    (
        "a move keeps what it is told was deleted",
        "dotdiw",
        "                    lost.add(ident)\n                    continue\n",
        "                    continue\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_deleted_in_jira_is_made_again_once_said",
        ],
    ),
    (
        "a move reads not whole what it makes again",
        "dotdiw",
        '                source_read: Request = {"root": root, "tracker": src, "id": item["id"]}\n',
        "                if ids.get(key) in deleted and key in settled:\n"
        "                    continue\n"
        '                source_read: Request = {"root": root, "tracker": src, "id": item["id"]}\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_finished_issue_said_deleted_is_made_again",
        ],
    ),
    (
        "a move makes again a parent what it made stands under",
        "dotdiw",
        "                for ident in under:\n                    if ident not in unparented:\n                        unparented.append(ident)\n",
        "                for ident in under:\n                    pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_issues_in_the_run_of_a_deleted_one_are_made_again_with_it",
        ],
    ),
    (
        "a move makes again the root of a run it made",
        "dotdiw",
        "                if in_run:\n",
        "                if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_issues_in_the_run_of_a_deleted_one_are_made_again_with_it",
        ],
    ),
    (
        "a move says nothing of what it leaves out",
        "dotdiw",
        '            if said.get("leftOut"):\n',
        "            if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_says_what_it_leaves_out_of_another_project",
        ],
    ),
    (
        "a move says nothing of a parent it leaves out",
        "dotdiw",
        '                                ("parent", "stands under"),\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_says_what_it_leaves_out_of_another_project",
        ],
    ),
    (
        "jira puts a parent into a query as it is given",
        "trackers/jira.py",
        '        "project = %s AND parent = %s ORDER BY created ASC" % (text(project), text(parent))',
        '        "project = %s AND parent = %s ORDER BY created ASC" % (text(project), parent)',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_parent_and_run_filter_reads_only_that_parents_visible_members",
        ],
    ),
    (
        "jira lets a quote end a value in a query",
        "trackers/jira.py",
        '    return \'"%s"\' % value.replace("\\\\", "\\\\\\\\").replace(\'"\', \'\\\\"\')\n',
        '    return \'"%s"\' % value.replace("\\\\", "\\\\\\\\")\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_listing_under_a_parent_reaches_no_other_project",
        ],
    ),
    (
        "jira lets a backslash end a value in a query",
        "trackers/jira.py",
        '    return \'"%s"\' % value.replace("\\\\", "\\\\\\\\").replace(\'"\', \'\\\\"\')\n',
        "    return '\"%s\"' % value.replace('\"', '\\\\\"')\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_listing_under_a_parent_reaches_no_other_project",
        ],
    ),
    (
        "a move takes its listing's word for what is gone",
        "dotdiw",
        "            for ident in missing + aside + unlisted:\n",
        "            for ident in []:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_lists_late_stays_held_until_it_lists_it",
        ],
    ),
    (
        "a move leaves as made what the source may yet show",
        "dotdiw",
        "                elif ident in missing:\n",
        "                elif False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "a move hears of no deletion in the source",
        "dotdiw",
        '        source_gone = set(request.get("sourceGoneIds") or [])  # deleted there, as told\n',
        "        source_gone: set[str] = set()\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "the journey drops the deletions in the source",
        "dotdiw",
        '            "sourceGoneIds": request.get("sourceGoneIds"),\n',
        '            "sourceGoneIds": None,\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "the command line drops --source-gone=",
        "dotdiw",
        '                told = {"--deleted": deleted, "--source-gone": gone}.get(option)\n',
        '                told = {"--deleted": deleted, "--source-gone": deleted}.get(option)\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "the command line takes --source-gone for --deleted",
        "dotdiw",
        '                told = {"--deleted": deleted, "--source-gone": gone}.get(option)\n',
        '                told = {"--deleted": deleted, "--source-gone": deleted}.get(option)\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "a move records nothing gone",
        "dotdiw",
        "            gone.extend(missing)\n",
        "            pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_item_the_source_holds_no_more_stays_held_until_said",
        ],
    ),
    (
        "a move asks no need its listing lacks",
        "dotdiw",
        '                    {n for i in to_write for n in i.get("needs") or []}\n',
        "                    set()\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_jira_lists_late_stops_the_move_before_it_writes",
        ],
    ),
    (
        "a move asks no parent its listing lacks",
        "dotdiw",
        '                    | {i["parent"] for i in to_write if i.get("parent")}\n',
        "                    | set()\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_parent_jira_lists_late_stops_the_move_before_it_writes",
        ],
    ),
    (
        "a move takes an item as its listing has it",
        "dotdiw",
        '                item = listed_ids[key] = shown["item"]\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_takes_an_issue_as_jira_shows_it_not_as_its_search_has_it",
        ],
    ),
    (
        "a move reads back no finished item it is told was deleted",
        "dotdiw",
        "                if i in missing or i in byid and (i not in settled or ids[i] in deleted)\n",
        "                if i in missing or i in byid and i not in settled\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_finished_issue_said_deleted_is_made_again",
        ],
    ),
    (
        "a move leaves settled what waited on what it makes again",
        "dotdiw",
        "                        settled.remove(ident)\n                        relink.append(ident)\n",
        "                        pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_finished_issue_said_deleted_is_made_again",
        ],
    ),
    (
        "a move reads back nothing that stands on what it makes again",
        "dotdiw",
        "                for ident in sorted(set(waiting) | set(under)):\n",
        "                for ident in []:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_the_command_given_names_all_the_run_was_told",
        ],
    ),
    (
        "the command a refusal gives leaves out what the run was told",
        "dotdiw",
        '                + [given("--deleted", t) for t in sorted(deleted | set(more))]\n',
        '                + [given("--deleted", t) for t in sorted(set(more))]\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_the_command_given_names_all_the_run_was_told",
        ],
    ),
    (
        "a store splits in the command a refusal gives",
        "dotdiw",
        '                return "%s%s%s" % (flag, joined, shlex.quote(value))\n',
        '                return "%s%s%s" % (flag, joined, value)\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_store_said_with_a_space_is_quoted_in_the_command_given",
        ],
    ),
    (
        "an id splits in the command a refusal gives",
        "dotdiw",
        '                + [given("--source-gone", t) for t in sorted(source_gone | set(more_gone))]\n',
        '                + ["--source-gone %s" % t for t in sorted(source_gone | set(more_gone))]\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_id_with_a_space_is_one_word_in_the_command_given",
        ],
    ),
    (
        "a move says nothing of a deletion it made nothing again of",
        "dotdiw",
        '            unheard = sorted(deleted - set(said.get("deletedHeard") or []))\n            if unheard:\n',
        '            unheard = sorted(deleted - set(said.get("deletedHeard") or []))\n            if False:\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_run_says_what_it_was_told_and_had_nothing_to_do_of",
        ],
    ),
    (
        "a move says nothing of a source deletion it left nothing of",
        "dotdiw",
        '            unheard = sorted(source_gone - set(said.get("goneHeard") or []))\n            if unheard:\n',
        '            unheard = sorted(source_gone - set(said.get("goneHeard") or []))\n            if False:\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_run_says_what_it_was_told_and_had_nothing_to_do_of",
        ],
    ),
    (
        "jira keeps no issue it makes",
        "trackers/jira.py",
        '    wrote(\n        request.get("root"),\n        key,\n        current_parent,\n        request.get("run"),\n        request.get("within"),\n        parent_confirmed=True,\n        issue_id=made.get("id"),\n    )\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_made_a_moment_ago_holds_its_parents_close_though_no_search_finds_it",
        ],
    ),
    (
        "jira keeps an issue without what it stands under",
        "trackers/jira.py",
        '    entry = {"site": cfg[0], "key": key, "above": sorted({a for a in above if a}), "at": now}\n',
        '    entry = {"site": cfg[0], "key": key, "above": [], "at": now}\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_made_a_moment_ago_holds_its_parents_close_though_no_search_finds_it",
        ],
    ),
    (
        "jira reads by key nothing it wrote of late",
        "trackers/jira.py",
        "        pending_children = list(reversed(again))\n",
        "        pending_children = []\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_made_a_moment_ago_holds_its_parents_close_though_no_search_finds_it",
        ],
    ),
    (
        "jira answers a root's close by a step a search has open",
        "trackers/jira.py",
        "            found[ident] = current\n",
        "            pass\n",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_exact_closed_member_overrides_an_open_search_row",
        ],
    ),
    (
        "jira keeps no issue it closes",
        "trackers/jira.py",
        '        discovery = choice_discovery(project, issue, checkout)\n        wrote(checkout, key, item.get("parent"), item.get("run"), item.get("within"))\n',
        "        discovery = choice_discovery(project, issue, checkout)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_closed_or_opened_a_moment_ago_is_read_as_it_stands",
        ],
    ),
    (
        "jira keeps no issue it opens again",
        "trackers/jira.py",
        '    if "parent" in request or request.get("dropParent"):\n        wrote(\n',
        '    if request.get("status") != "open" and ("parent" in request or request.get("dropParent")):\n'
        "        wrote(\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_closed_or_opened_a_moment_ago_is_read_as_it_stands",
        ],
    ),
    (
        "jira keeps an issue it moves without what it now stands under",
        "trackers/jira.py",
        "        if not name.startswith(PARENT_CANDIDATE) or not isinstance(receipt, dict):\n",
        "        if True:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_moved_under_another_a_moment_ago_holds_that_ones_close",
        ],
    ),
    (
        "jira's listing lacks what it wrote a moment ago",
        "trackers/jira.py",
        "            if key in have or (under and under not in above):\n                continue\n",
        "            if True:\n                continue\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_made_a_moment_ago_is_listed_and_moved_though_no_search_finds_it",
        ],
    ),
    (
        "jira lists another project's issue it wrote",
        "trackers/jira.py",
        "fresh = listed_issue(key, project, visible_only=visible_only, observations=observations)",
        "fresh = listed_issue(key, None, visible_only=visible_only, observations=observations)",
        [
            "test_jira.py",
            "TheHostedAdapter.test_an_issue_written_lately_and_moved_to_another_project_is_none_of_this_listing",
        ],
    ),
    (
        "jira forgets nothing it wrote",
        "trackers/jira.py",
        'if parent_journal_entry(e) or e["at"] > now - RECENT_SECONDS',
        "if True",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_was_written_longer_ago_than_a_search_lags_is_kept_no_more",
        ],
    ),
    (
        "jira reads what it wrote longer ago than a search lags",
        "trackers/jira.py",
        '        if e["at"] <= cutoff:\n',
        "        if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_was_written_longer_ago_than_a_search_lags_is_kept_no_more",
        ],
    ),
    (
        "jira reads another site's writes as this one's",
        "trackers/jira.py",
        '        if e.get("site") != cfg[0]:\n',
        "        if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_was_written_longer_ago_than_a_search_lags_is_kept_no_more",
        ],
    ),
    (
        "jira reads a line that is no write",
        "trackers/jira.py",
        '        if isinstance(entry, dict) and isinstance(entry.get("at"), (int, float)):\n',
        "        if True:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_was_written_longer_ago_than_a_search_lags_is_kept_no_more",
        ],
    ),
    (
        "a move asks the source of what the run says is gone from it",
        "dotdiw",
        "                if ident in source_gone:\n                    continue  # gone from the source, as the run is told, whatever it shows\n",
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_shows_and_lists_no_more_is_gone_once_the_run_is_told",
        ],
    ),
    (
        "local's close closes in its wake what a move holds",
        "dotdiw",
        '            if (\n                item["id"] in keep\n                or "allocation-identity:" + str(item["allocation_id"]) in keep\n                or item["id"] in closed\n            ):\n',
        '            if item["id"] in closed:\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_held_root_stays_open_when_an_item_of_its_run_left_as_made_is_closed",
        ],
    ),
    (
        "local's close reads nothing to keep open",
        "dotdiw",
        '                list(request.get("keepOpen") or []),\n',
        "                [],\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_held_root_stays_open_when_an_item_of_its_run_left_as_made_is_closed",
        ],
    ),
    (
        "the closes that follow close what a move holds",
        "dotdiw",
        "            if up in done or up in keep:\n",
        "            if up in done:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_held_root_stays_open_when_an_item_of_its_run_left_as_made_is_closed",
        ],
    ),
    (
        "a close is told of nothing to keep open",
        "dotdiw",
        "                            keepOpen=keep_open or None,\n",
        "                            keepOpen=None,\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_held_root_stays_open_when_an_item_of_its_run_left_as_made_is_closed",
        ],
    ),
    (
        "the guard says nothing of what a move holds",
        "dotdiw",
        "        holds.extend(stopped.keep_open())\n",
        "        pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_held_root_stays_open_when_an_item_of_its_run_left_as_made_is_closed",
        ],
    ),
    (
        "jira lets a member close while its owner has a migration hold",
        "trackers/jira.py",
        "        if held := migration_blocker(at, evidence=True):\n            return held\n",
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_root_held_to_wait_on_an_issue_made_again_stays_open_in_the_wake_of_its_run",
        ],
    ),
    (
        "a root the tracker closed of its own accord, held by a move, stays closed",
        "dotdiw",
        "        if ident in kept and ident not in named and ident not in tried:\n",
        "        if False:\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_a_root_a_stopped_move_holds_stays_open_when_its_last_step_closes",
        ],
    ),
    (
        "the pass-through's close hands on nothing to keep open",
        "dotdiw",
        '                common, closing, every, out.get("markedIds"), out.get("exitCode", 1) != 0, holds\n',
        '                common, closing, every, out.get("markedIds"), out.get("exitCode", 1) != 0\n',
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_a_root_a_stopped_move_holds_stays_open_when_its_last_step_closes",
        ],
    ),
    (
        "the pass-through's guard says nothing of what a move holds",
        "dotdiw",
        "            writes,\n            holds,\n            admitting=admitting,\n",
        "            writes,\n            admitting=admitting,\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_a_root_a_stopped_move_holds_stays_open_when_its_last_step_closes",
        ],
    ),
    (
        "beads' close reads nothing to keep open",
        "dotdiw",
        '        list(request.get("keepOpen") or []),\n        closes_held(pours_held(now, lambda g: beads_show',
        "        [],\n        closes_held(pours_held(now, lambda g: beads_show",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_close_fallback_preserves_a_root_marked_keep_open",
        ],
    ),
    (
        "jira holds a close to what stands under the key as it was typed",
        "trackers/jira.py",
        '        key = issue["key"]  # as Jira gives it, which reads a key in any case\n        target = IssueTarget.from_issue(issue, project)\n        item = record(issue)\n',
        "        target = IssueTarget.from_issue(issue, project)\n        item = record(issue)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_key_in_another_case_is_the_issue_it_names",
        ],
    ),
    (
        "jira links issues under the keys as they were typed",
        "trackers/jira.py",
        '"summary": "%s needs %s." % (ident, needs),\n        "edge": {"id": ident, "needs": needs}',
        '"summary": "%s needs %s." % (ident, needs),\n        "edge": {"id": request["id"], "needs": request["needs"]}',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_key_in_another_case_is_the_issue_it_names",
        ],
    ),
    (
        "jira makes an issue under its parent's key as it was typed",
        "trackers/jira.py",
        '        fields["parent"] = {"id": parent_id} if parent_id else {"key": request["parent"]}\n',
        '        fields["parent"] = {"key": request["parent"]}\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_key_in_another_case_is_the_issue_it_names",
        ],
    ),
    (
        "jira refuses a parent whose key is supplied in another case",
        "trackers/jira.py",
        'above = fetch_here(request["parent"], project)\n            if above is None:',
        'above = fetch_here(request["parent"], project)\n            if above is None or above["key"] != request["parent"]:',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_key_in_another_case_is_the_issue_it_names",
        ],
    ),
    (
        "jira lists under a parent's key as it was typed",
        "trackers/jira.py",
        '        parent = parent_issue.get("key", parent)\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_key_in_another_case_is_the_issue_it_names",
        ],
    ),
    (
        "jira leaves a close cut short without its reason",
        "trackers/jira.py",
        '            if request.get("closeReason") and not item.get("reason"):\n',
        "            if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_close_cut_short_keeps_its_reason_on_the_next_run",
        ],
    ),
    (
        "jira writes a second reason on an issue closed with one",
        "trackers/jira.py",
        'if item["status"] == "closed" and not item.get("reason"):',
        'if item["status"] == "closed":',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_repeat_close_preserves_a_concurrent_reopen_or_existing_reason",
        ],
    ),
    (
        "jira puts a key into a path as it is given",
        "trackers/jira.py",
        '    parts = "".join("/" + urllib.parse.quote(part, safe="") for part in (key,) + more)\n',
        '    parts = "".join("/" + part for part in (key,) + more)\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_listing_under_a_parent_reaches_no_other_project",
        ],
    ),
    (
        "jira lists as a search has it what it wrote a moment ago",
        "trackers/jira.py",
        '        if issue["key"] in lately_written:\n',
        "        if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_moved_under_another_a_moment_ago_is_listed_as_it_stands",
        ],
    ),
    (
        "a move asks no root of a run its listing lacks",
        "dotdiw",
        '                    | {i["run"] for i in to_write if i.get("run")}\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_the_root_of_a_run_jira_lists_late_stops_the_move_before_it_writes",
        ],
    ),
    (
        "a move says nothing of a run it leaves out",
        "dotdiw",
        '                                ("run", "is in the run of"),\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_says_what_it_leaves_out_of_another_project",
        ],
    ),
    (
        "the command a refusal gives leaves out the stores the run was told",
        "dotdiw",
        '                "--from-store": request.get("fromStore"),\n                "--to-store": request.get("toStore"),\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_each_command_given_names_the_stores_the_run_was_told",
        ],
    ),
    (
        "a move writes its status over what waited on what it makes again",
        "dotdiw",
        '                if item["id"] in relink:\n                    continue\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_closed_in_jira_stays_closed_when_its_need_is_made_again",
        ],
    ),
    (
        "a move keeps as to be linked again what it has linked again",
        "dotdiw",
        '                and (i.get("status") != "closed" or i["id"] in relink)\n',
        '                and i.get("status") != "closed"\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_closed_in_jira_stays_closed_when_its_need_is_made_again",
        ],
    ),
    (
        "a move takes off no need the source no longer shows",
        "dotdiw",
        '                if drop:\n                    out = written(\n                        "operation.update-item",\n                        {"id": copy_address(ident), "dropNeeds": drop},',
        '                if False:\n                    out = written(\n                        "operation.update-item",\n                        {"id": copy_address(ident), "dropNeeds": drop},',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_turned_round_in_jira_while_stopped_is_written_as_jira_shows_it",
        ],
    ),
    (
        "a move takes off no need written before a stop it did not record",
        "dotdiw",
        "                if fresh:\n                    linked.extend(fresh)\n                    save()\n",
        "                if False:\n                    linked.extend(fresh)\n                    save()\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_taken_off_in_jira_while_the_move_stands_stopped_is_taken_off_the_copy",
        ],
    ),
    (
        "local takes off no need it is told to",
        "dotdiw",
        '            removed = sum(\n                conn.execute("DELETE FROM edges WHERE id = ? AND needs = ?", (ident, need)).rowcount\n                for need in drop\n            )\n',
        '            removed = sum(\n                conn.execute("DELETE FROM edges WHERE id = ? AND needs = ?", (ident, need)).rowcount\n                for need in []\n            )\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_turned_round_in_jira_while_stopped_is_written_as_jira_shows_it",
        ],
    ),
    (
        "jira takes off no need it is told to",
        "trackers/jira.py",
        '                remove_link(target.native_id, str(link["id"]))',
        "                pass",
        [
            "test_jira.py",
            "TheHostedAdapter.test_it_is_listed_from_the_home_and_passes_the_check",
        ],
    ),
    (
        "beads takes off no need it is told to",
        "dotdiw",
        "        for n in removed:\n            graph.extend",
        "        for n in []:\n            graph.extend",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_fallback_batch_removes_only_the_requested_prerequisite",
        ],
    ),
    (
        "a move writes no parent the source set while it stood stopped",
        "dotdiw",
        '                    if graph["parent"] != copy_address(item["parent"]):',
        "                    if False:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_parent_written_in_the_source_between_runs_reaches_the_copy",
        ],
    ),
    (
        "a move writes no title the source set while it stood stopped",
        "dotdiw",
        '                if item.get("title") and item["title"] != copy.get("title"):\n',
        "                if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_title_a_priority_and_values_written_between_runs_reach_the_copy",
        ],
    ),
    (
        "a move writes no priority the source set while it stood stopped",
        "dotdiw",
        '                if item.get("priority") is not None and item["priority"] != copy.get("priority"):\n',
        "                if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_title_a_priority_and_values_written_between_runs_reach_the_copy",
        ],
    ),
    (
        "a move writes no values the source recorded while it stood stopped",
        "dotdiw",
        'for values in writes:\n                    out = written(\n                        "operation.record-values"',
        'for values in []:\n                    out = written(\n                        "operation.record-values"',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_title_a_priority_and_values_written_between_runs_reach_the_copy",
        ],
    ),
    (
        "a move writes no status set back to open",
        "dotdiw",
        '                if want != "closed" and want != standing:\n',
        '                if want in ("in_progress", "blocked") and want != standing:\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_status_set_back_to_open_between_runs_reaches_the_copy",
        ],
    ),
    (
        "a move's close leaves open nothing it has yet to close",
        "dotdiw",
        '"keepOpen": sorted(open_there - {copy_address(item["id"])}),',
        '"keepOpen": [],',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_closed_run_root_keeps_its_own_close_reason_either_way",
        ],
    ),
    (
        "a stuck move names a close held by another of its own",
        "dotdiw",
        "                                back.get(b) not in held_up and not held_there(b)",
        "                                False",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_close_the_target_refuses_is_named_where_what_holds_it_is_not_held",
        ],
    ),
    (
        "what a run said is kept for no later run",
        "dotdiw",
        '            record["said"] = said\n',
        "            pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_left_out_is_said_by_the_run_that_finishes_after_a_stop_at_a_close",
        ],
    ),
    (
        "a move forgets nothing gone from both",
        "dotdiw",
        "                for ident in dropped:\n                    forget(ident)\n",
        "                for ident in dropped:\n                    pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_archived_need_whose_copy_was_deleted_is_left_out_once_both_are_said",
        ],
    ),
    (
        "a move shows no waiter its listing lacks",
        "dotdiw",
        '                    items.append(cast(TrackerItem, dict(shown["item"])))\n',
        "                    pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_archived_waiter_of_an_item_made_again_waits_on_the_new_copy",
        ],
    ),
    (
        "a create refused for a gone copy says nothing of it",
        "dotdiw",
        '                        gone_there = none_there(item.get("parent"), wholes[item["id"]].get("run"))\n',
        "                        gone_there = None\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_parent_whose_copy_is_gone_from_jira_is_named_when_a_child_is_made_under_it",
        ],
    ),
    (
        "a move leaves as made a copy that is gone",
        "dotdiw",
        "                if i in missing or i in byid and (i not in settled or ids[i] in deleted)\n",
        "                if i in byid and (i not in settled or ids[i] in deleted)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_copy_gone_from_local_of_an_issue_gone_from_jira_is_not_said_left_as_made",
        ],
    ),
    (
        "a move writes under another pair's record",
        "dotdiw",
        '        if (record.get("from"), record.get("to")) not in ((src, dst), (None, None)):\n',
        "        if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_move_whose_record_another_move_keeps_under_its_name_writes_nothing",
        ],
    ),
    (
        "the command line runs a move on an option it does not know",
        "dotdiw",
        '                    if words[i].startswith("-") and words[i] != "-":\n',
        "                    if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_migrate_given_help_or_an_option_it_does_not_take_writes_nothing",
        ],
    ),
    (
        "bd's list --ready lists what a move holds",
        "dotdiw",
        '            named == "list" and ((reading or {}).get("options") or {}).get("ready") is True\n',
        "            False\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_what_a_stopped_move_holds_is_neither_listed_ready_nor_claimed",
        ],
    ),
    (
        "bd's close suggests the next issue while a move stands",
        "dotdiw",
        "        if takes_the_next:\n            stopped = stopped_here(common)\n",
        "        if False:\n            stopped = stopped_here(common)\n",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_what_a_stopped_move_holds_is_neither_listed_ready_nor_claimed",
        ],
    ),
    (
        "jira reads a site spelled two ways as two",
        "trackers/jira.py",
        "    scheme, netloc = parts.scheme.lower(), parts.netloc.lower()\n",
        "    scheme, netloc = parts.scheme.lower(), parts.netloc\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_the_site_spelled_with_its_scheme_in_upper_case_holds_what_the_move_made",
        ],
    ),
    (
        "jira reads an editor's description as one run of text",
        "trackers/jira.py",
        '        said += ("" if n == 0 else "\\n" if listed_here else "\\n\\n") + text\n',
        "        said += text\n",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_description_written_in_jiras_editor_reads_as_it_was_written",
        ],
    ),
    (
        "jira shows the reason of an earlier close",
        "trackers/jira.py",
        "        if since is not None and made is not None and made < since:\n            continue\n",
        "",
        [
            "test_jira.py",
            "TheHostedAdapter.test_the_reason_an_issue_shows_is_that_of_its_latest_close",
        ],
    ),
    (
        "jira rewrites its journal in place",
        "trackers/jira.py",
        '                with open(temporary, "w", encoding="utf-8") as fh:\n                    fh.write("".join(json.dumps(e) + "\\n" for e in kept))\n',
        '                with open(path, "w", encoding="utf-8") as fh:\n                    fh.write("".join(json.dumps(e) + "\\n" for e in kept))\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_write_of_the_journal_that_fails_keeps_what_it_held",
        ],
    ),
    (
        "jira rewrites jira.json on every open",
        "trackers/jira.py",
        "    if created or project_of(root) != project:\n",
        "    if True:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_run_of_the_move_writes_jira_json_beside_it_and_only_where_it_changes",
        ],
    ),
    (
        "jira asks after a project key unquoted",
        "trackers/jira.py",
        '        call("GET", "/rest/api/3/project/%s" % urllib.parse.quote(project, safe=""))\n',
        '        call("GET", "/rest/api/3/project/%s" % project)\n',
        [
            "test_jira.py",
            "TheHostedAdapter.test_the_project_checked_is_the_key_kept_however_it_is_spelled",
        ],
    ),
    (
        "jira keeps every value of a make in each property",
        "trackers/jira.py",
        '                keep_values(target, values, dict(issue.get("properties") or {}))',
        '                call("PUT", of(allocated, "properties", write_name({})), {"values": values})',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_values_too_long_for_one_property_are_kept_one_property_each",
        ],
    ),
    (
        "jira's cycle check follows needs alone",
        "trackers/jira.py",
        "        todo.extend([(n, None) for n in needs] + [(c, key) for c in sorted(children | poured)])",
        "        todo.extend([(n, None) for n in needs])",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_jira_refuses_a_need_that_would_wait_on_itself_through_a_parent_or_a_run",
        ],
    ),
    (
        "jira closes nothing in the wake of a close of a closed step",
        "trackers/jira.py",
        "            after = in_the_wake(checkout, project, issue, keep, done_at)\n",
        "            after = {}\n",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_step_closed_again_after_a_close_cut_short_closes_its_root",
        ],
    ),
    (
        "a move given no checkout runs on none",
        "dotdiw",
        '    root = request.get("root")\n    if not root:\n        return {\n            "status": "failed",\n            "summary": "Nothing was moved: no checkout was given to move.",\n',
        '    root = request.get("root")\n    if False:\n        return {\n            "status": "failed",\n            "summary": "Nothing was moved: no checkout was given to move.",\n',
        [
            "test_jira.py",
            "TheHostedAdapterServed.test_a_move_given_no_root_is_answered_and_no_internal_error",
        ],
    ),
    (
        "the command to run once the source lists it drops what the run was told",
        "dotdiw",
        "                    summary = MOVE_UNLISTED % (src, ident, command(), command((), [ident]))\n",
        '                    summary = MOVE_UNLISTED % (src, ident, "%s tracker migrate %s %s" % (PROG, src, dst), command((), [ident]))\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_the_command_to_run_once_it_lists_it_names_what_the_run_was_told",
        ],
    ),
    (
        "a move takes away values only its copy holds",
        "dotdiw",
        '                if there_in_turn[k:] or ours_only:\n                    writes.append(\n                        [{"label": lb, "text": ""} for lb, _ in there_in_turn[k:]]\n                        + [{"label": lb, "text": ""} for lb in ours_only]',
        '                if there_in_turn[k:] or [lb for lb in values_there if lb not in values_now]:\n                    writes.append(\n                        [{"label": lb, "text": ""} for lb, _ in there_in_turn[k:]]\n                        + [{"label": lb, "text": ""} for lb in [lb for lb in values_there if lb not in values_now]]',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_values_recorded_on_a_step_the_move_holds_ask_for_no_deletion_of_it",
        ],
    ),
    (
        "a move takes values for what only a make writes",
        "dotdiw",
        'MADE_ONLY_BY_A_MAKE = ("description", "verifyUsing", "step", "claim", "run")\n',
        'MADE_ONLY_BY_A_MAKE = ("description", "verifyUsing", "step", "claim", "run", "values")\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_values_recorded_on_a_step_the_move_holds_ask_for_no_deletion_of_it",
        ],
    ),
    (
        "bd's own ready decides and runs unheld",
        "dotdiw",
        "            if etags or ready or named in TRACKER_HELD_AS_IT_IS or dropped\n",
        "            if etags or named in TRACKER_HELD_AS_IT_IS or dropped\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_bds_own_ready_and_a_move_into_beads_run_one_after_the_other",
        ],
    ),
    (
        "ready takes the lock its caller holds",
        "dotdiw",
        "        if locked\n        else held_for_writing(",
        "        if False\n        else held_for_writing(",
        [
            "test_dotdiw.py",
            "TheTrackerCommands.test_under_beads_an_issue_a_stopped_move_made_closes_once_it_is_finished",
        ],
    ),
    (
        "a move reads its source unheld",
        "dotdiw",
        "        with held_for_writing(root, src, until_logged=False) as reading:\n",
        "        with contextlib.nullcontext(True) as reading:\n",
        [
            "test_jira.py",
            "AMoveReadsNoPourHalfMade.test_a_move_while_a_pour_links_its_steps_waits",
        ],
    ),
    (
        "a move holds its source through its writes",
        "dotdiw",
        "        with held_for_writing(root, src, until_logged=False) as reading:\n",
        "        with held_for_writing(root, src) as reading:\n",
        ["test_tracker.py", "MovingBetweenAdapters.test_every_pair_and_back"],
    ),
    (
        "a served request is timed from the server's start",
        "dotdiw",
        '            scope.started = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")\n',
        "            pass\n",
        [
            "test_dotdiw.py",
            "AServedRequestStartsWhenAsked.test_each_request_is_timed_from_its_own_start",
        ],
    ),
    (
        "a server leaves gRPC's fork handlers on",
        "dotdiw",
        '    os.environ.setdefault("GRPC_ENABLE_FORK_SUPPORT", "false")\n',
        "    pass\n",
        [
            "test_dotdiw.py",
            "AServerForksQuietly.test_requests_that_fork_at_once_leave_stderr_quiet",
        ],
    ),
    (
        "local checks a parent as though no need were taken off",
        "dotdiw",
        "parent in local_waiting(conn, ident, drop) or inherited_cycle",
        "parent in local_waiting(conn, ident) or inherited_cycle",
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_a_need_taken_off_as_the_item_is_put_under_what_it_needed_is_no_cycle",
        ],
    ),
    (
        "local takes needs off an update it refuses",
        "dotdiw",
        '            drop = [str(n) for n in request.get("dropNeeds") or []]\n',
        '            drop = [str(n) for n in request.get("dropNeeds") or []]\n            for need in drop:\n                conn.execute("DELETE FROM edges WHERE id = ? AND needs = ?", (ident, need))\n',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_an_update_refused_keeps_the_needs_it_was_to_take_off",
        ],
    ),
    (
        "beads keeps the prerequisite while moving under it",
        "dotdiw",
        '                work_plan["dropNeeds"] = dropped\n',
        '                work_plan["dropNeeds"] = []\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_need_taken_off_as_the_item_is_put_under_what_it_needed_is_no_cycle",
        ],
    ),
    (
        "Beads removes a prerequisite before the checked update commits",
        "dotdiw",
        "        witness = native_receipt if native_receipt is not None else {}\n"
        "        answer = beads_managed_work(\n",
        "        witness = native_receipt if native_receipt is not None else {}\n"
        "        for need in removed:\n"
        '            beads_quiet(["dep", "remove", ident, need], root)\n'
        "        answer = beads_managed_work(\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_update_refused_keeps_the_needs_it_was_to_take_off",
        ],
    ),
    (
        "local takes no parent off",
        "dotdiw",
        '            if request.get("dropParent") and before["parent"] is not None:\n                sets.append("parent = NULL")',
        '            if False:\n                sets.append("parent = NULL")',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_an_item_taken_from_under_its_parent_stands_under_none",
        ],
    ),
    (
        "local writes an empty parent",
        "dotdiw",
        '    parent = request.get("parent") or None  # one given empty is none given',
        '    parent = request.get("parent")',
        [
            "test_dotdiw.py",
            "TheLocalAdapter.test_an_item_taken_from_under_its_parent_stands_under_none",
        ],
    ),
    (
        "the command line gives an empty parent as one",
        "dotdiw",
        '        if fields.get("parent") == "":\n            del fields["parent"]',
        '        if False:\n            del fields["parent"]',
        [
            "test_dotdiw.py",
            "TheLocalCommandLine.test_update_given_an_empty_parent_takes_the_item_from_under_its_parent",
        ],
    ),
    (
        "beads takes no parent off",
        "dotdiw",
        '        flags += ["--parent", ""]  # bd\'s update takes an empty parent as none',
        "        pass",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_an_item_taken_from_under_its_parent_stands_under_none",
        ],
    ),
    (
        "a move takes no parent off",
        "dotdiw",
        '                if not copy.get("parent") or (above and (above in ids or above in byid)):',
        "                if True:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_and_its_parent_that_change_places_while_stopped_change_places_in_local",
        ],
    ),
    (
        "a move takes off a need it never wrote",
        "dotdiw",
        "                drop = sorted((has & ours) - wanted)",
        "                drop = sorted((has & {copy_address(i) for i in ids}) - wanted)",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_written_in_jira_between_held_copies_is_kept_and_said",
        ],
    ),
    (
        "a move says nothing of a need the target wrote",
        "dotdiw",
        "                        for n in sorted(has - wanted - ours)",
        "                        for n in []",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_written_in_jira_between_held_copies_is_kept_and_said",
        ],
    ),
    (
        "a move writes no need the copy lost",
        "dotdiw",
        '                    if n in ids and copy_address(n) not in graph["needs"]',
        '                    if n in ids and [ident, n] not in linked and copy_address(n) not in graph["needs"]',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_taken_off_a_held_copy_in_jira_is_written_again",
        ],
    ),
    (
        "a move says a copy keeps what it no longer does",
        "dotdiw",
        "            held[what] = list(values)\n            if not held[what]:\n                del held[what]",
        "            held[what] = sorted(set(held.get(what) or []) | set(values))\n            if not held[what]:\n                del held[what]",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_a_run_said_was_kept_as_made_is_said_no_more_once_the_copy_matches",
        ],
    ),
    (
        "a move reads an unread copy against the source now",
        "dotdiw",
        '                    payload = dict(submission["fields"]) if submission else payload\n',
        '                    payload = dict(submission["fields"]) if submission and not recovering else payload\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_unread_copy_holding_what_it_was_given_is_finished_though_the_source_changed",
        ],
    ),
    (
        "a move writes values out of the source's order",
        "dotdiw",
        "                if there_in_turn[k:] or ours_only:",
        "                if ours_only:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_label_recorded_again_while_stopped_reaches_the_copy_in_the_sources_order",
        ],
    ),
    (
        "a move names no gone parent copy in its update",
        "dotdiw",
        "                elif copy_key not in deleted and ident in settled:\n                    return not_found(ident)\n",
        '                elif copy_key not in deleted and ident in settled:\n                    return refused("the read of %s" % copy_key, shown)\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_parent_whose_copy_is_gone_from_jira_is_named_when_a_held_copy_is_put_under_it",
        ],
    ),
    (
        "a stuck move names a close held up behind one of its own",
        "dotdiw",
        "                            if at not in held_up and on & held_up:",
        "                            if False:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_stuck_close_named_is_none_whose_blocker_waits_on_one_through_its_run",
        ],
    ),
    (
        "a move takes a relink item for an unfinished one",
        "dotdiw",
        "                if i not in settled and i not in in_listing and i not in dropped and i not in relink",
        "                if i not in settled and i not in in_listing and i not in dropped",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_archived_waiter_held_to_wait_on_an_item_made_again_is_relinked_after_a_stop",
        ],
    ),
    (
        "a move shows no archived item it made when told of a deletion",
        "dotdiw",
        "                and (a in relink or (a in settled and (deleted or a in unparented)))",
        "                and (a in relink or (a in settled and a in unparented))",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_archived_child_of_an_item_made_again_stands_under_the_new_copy",
        ],
    ),
    (
        "a record naming no pair stays unpaired",
        "dotdiw",
        '        record["from"], record["to"] = src, dst',
        "        pass",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_that_names_no_pair_holds_what_its_stopped_run_made",
        ],
    ),
    (
        "a move keeps not where it runs",
        "dotdiw",
        '        if record.get("checkout") != root:\n            record["checkout"] = root\n            if ids:\n                save()\n',
        '        if record.get("checkout") != root:\n            record["checkout"] = root\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_run_from_where_the_checkout_was_moved_keeps_that_place_though_it_stops_early",
        ],
    ),
    (
        "a record that is no object is read as one",
        "dotdiw",
        '        if not isinstance(record, dict):\n            return {"status": "failed", "exitCode": 1, "summary": MOVE_NO_RECORD % path}',
        '        if not isinstance(record, (dict, list, str, int, float)):\n            return {"status": "failed", "exitCode": 1, "summary": MOVE_NO_RECORD % path}',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_that_holds_no_object_is_refused_and_left_as_it_is",
        ],
    ),
    (
        "a move takes an empty told id",
        "dotdiw",
        "        if any(\n            not str(w)",
        "        if any(\n            False",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_id_the_run_is_told_is_one_a_command_it_gives_can_take",
        ],
    ),
    (
        "a dashed told id reads as an option",
        "dotdiw",
        '                joined = "=" if value.startswith("-") else " "',
        '                joined = " "',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_id_the_run_is_told_is_one_a_command_it_gives_can_take",
        ],
    ),
    (
        "jira takes needs off before it reaches the status",
        "trackers/jira.py",
        '        status = (issue.get("fields") or {}).get("status") or {}\n        way = None\n',
        '        for link in (issue.get("fields") or {}).get("issuelinks") or []:\n            other = str((link.get("inwardIssue") or {}).get("key") or "").upper()\n            if (link.get("type") or {}).get("name") == "Blocks" and other in drop:\n                call("DELETE", "/rest/api/3/issueLink/%s" % link["id"])\n        status = (issue.get("fields") or {}).get("status") or {}\n        way = None\n',
        [
            "test_jira.py",
            "TheHostedAdapter.test_an_update_refused_for_its_status_keeps_the_needs_it_was_to_take_off",
        ],
    ),
    (
        "jira checks no parent for a cycle",
        "trackers/jira.py",
        '            if (\n                above["key"] == key\n                or reaches(',
        '            if False and (\n                above["key"] == key\n                or reaches(',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_parent_that_waits_on_the_issue_is_refused_unless_the_need_it_waits_through_comes_off",
        ],
    ),
    (
        "jira's cycle check reaches no child of another project",
        "trackers/jira.py",
        '        children = {i["key"] for i in search("parent = %s" % text(key))} | {',
        "        children = set() | {",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_jira_refuses_a_need_that_would_wait_on_itself_through_another_projects_child",
        ],
    ),
    (
        "jira keeps the default port",
        "trackers/jira.py",
        "    if default and netloc.endswith(default):",
        "    if False:",
        [
            "test_jira.py",
            "TheTable.test_a_site_spelled_with_the_port_its_scheme_takes_is_the_same_site",
        ],
    ),
    (
        "jira takes no issue from under its parent",
        "trackers/jira.py",
        '        elif request.get("dropParent") and was.get("parent"):',
        "        elif False:",
        [
            "test_jira.py",
            "TheHostedAdapter.test_an_issue_taken_from_under_its_parent_stands_under_none",
        ],
    ),
    (
        "jira reads a link card, a mention or an emoji as nothing",
        "trackers/jira.py",
        '            elif kind in ("inlineCard", "blockCard", "embedCard"):\n                out.append(str(attrs(leaf).get("url") or ""))\n            elif kind in ("mention", "emoji", "status", "placeholder"):',
        '            elif False:\n                out.append(str(attrs(leaf).get("url") or ""))\n            elif False:',
        [
            "test_jira.py",
            "TheHostedAdapter.test_what_jiras_editor_keeps_as_a_node_of_its_own_reads_as_its_text",
        ],
    ),
    (
        "jira reads an action item as paragraphs",
        "trackers/jira.py",
        '            if entry.get("type") in ("taskItem", "decisionItem"):\n                said.append(inline(entry))  # what an action item holds is inline',
        "            if False:\n                said.append(inline(entry))",
        [
            "test_jira.py",
            "TheHostedAdapter.test_what_jiras_editor_keeps_as_a_node_of_its_own_reads_as_its_text",
        ],
    ),
    (
        "jira reads a nested list as more of the list",
        "trackers/jira.py",
        '            lines.append("  " * depth + mark + "\\n".join(said))',
        '            lines.append(mark + "\\n".join(said))',
        [
            "test_jira.py",
            "TheHostedAdapter.test_what_jiras_editor_keeps_as_a_node_of_its_own_reads_as_its_text",
        ],
    ),
    (
        "jira lists an issue with values as a search has it",
        "trackers/jira.py",
        '        or own.get("values")\n        or own.get("choicesInRun")',
        '        or own.get("choicesInRun")',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_with_values_and_no_step_lists_as_it_shows",
        ],
    ),
    (
        "jira records values all in one property",
        "trackers/jira.py",
        '        if writes and len(json.dumps({"values": writes[-1] + [piece]})) <= room:',
        "        if writes:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_values_too_long_for_one_property_recorded_while_stopped_reach_the_copy",
        ],
    ),
    (
        "jira closes a root opened again in the wake of a close of a closed step",
        "trackers/jira.py",
        '            if (\n                since is not None\n                and changed is not None\n                and changed > since\n                and stood_open_since(root["id"], since) is not True\n            ):',
        "            if False:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_close_of_a_closed_step_leaves_a_root_opened_again_since_open",
        ],
    ),
    (
        "a move says nothing of a close reason a copy keeps",
        "dotdiw",
        '                            if (closed_as.get("reason") or None) != (item.get("reason") or None)',
        "                            if False",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_close_reason_changed_in_local_while_stopped_is_said_kept_as_the_copy_has_it",
        ],
    ),
    (
        "a move opens a copy closed with another reason",
        "dotdiw",
        '                if want != "closed":\n                    aspect(copy_id, "reason", [])  # open, as the source shows it\n',
        '                if want != "closed":\n                    aspect(copy_id, "reason", [])  # open, as the source shows it\n                elif standing == "closed" and (copies.get(item["id"]) or {}).get("reason") != item.get(\n                    "reason"\n                ):\n                    written("operation.update-item", {"id": copy_id, "status": "open"})\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_copy_closed_without_its_reason_is_finished_where_it_stands",
        ],
    ),
    (
        "a move keeps a parent the source moved to one it leaves out",
        "dotdiw",
        '                if not copy.get("parent") or (above and (above in ids or above in byid)):',
        '                if not copy.get("parent") or above:',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_held_copy_whose_parent_is_moved_to_one_left_out_stands_under_none",
        ],
    ),
    (
        "a move relinks only what it wrote",
        "dotdiw",
        '                    | {\n                        i\n                        for i in ids\n                        if i not in lost and lost & set((byid.get(i) or {}).get("needs") or [])\n                    }\n',
        "",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_found_written_on_a_copy_waits_on_the_new_copy_of_what_it_needs",
        ],
    ),
    (
        "a move keeps what it said of a copy made again",
        "dotdiw",
        "            of_copies.pop(ids[ident], None)\n",
        "            pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_was_said_of_a_copy_made_again_goes_with_it",
        ],
    ),
    (
        "a move saves what it said only while it says something",
        "dotdiw",
        '            if of_copies:\n                said["copies"] = of_copies\n            else:\n                said.pop("copies", None)\n            record["said"] = said',
        '            if of_copies:\n                said["copies"] = of_copies\n                record["said"] = said\n            else:\n                said.pop("copies", None)',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_a_run_that_stops_takes_back_is_said_no_more",
        ],
    ),
    (
        "a move reads a record of any shape",
        "dotdiw",
        "        misshapen = record_misshapen(record)\n",
        "        misshapen = None\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_whose_field_is_not_as_a_move_keeps_it_moves_nothing",
        ],
    ),
    (
        "a move keeps not where it runs before it reads the source",
        "dotdiw",
        '        if record.get("checkout") != root:\n            record["checkout"] = root\n            if ids:\n                save()\n',
        '        if record.get("checkout") != root:\n            record["checkout"] = root\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_run_from_a_moved_checkout_keeps_its_place_though_it_stops_reading_the_source",
        ],
    ),
    (
        "a move names nothing it keeps in a cycle refused",
        "dotdiw",
        "                    if kept:\n                        summary += MOVE_KEPT_IN_THE_WAY",
        "                    if False:\n                        summary += MOVE_KEPT_IN_THE_WAY",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_cycle_refused_names_what_the_move_keeps_that_closes_it",
        ],
    ),
    (
        "dotdiw takes no need off",
        "dotdiw",
        '    elif verb == "dep" and plain[:1] == ["remove"] and len(plain) == 3:',
        "    elif False:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_cycle_refused_names_what_the_move_keeps_that_closes_it",
        ],
    ),
    (
        "a move keeps a value it wrote that the source took off",
        "dotdiw",
        "                    if lb not in values_now and lb in (labels_of.get(ident) or [])",
        "                    if False",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_value_the_move_wrote_and_the_source_took_off_is_taken_off_the_copy",
        ],
    ),
    (
        "a move forgets a copy told deleted that stands",
        "dotdiw",
        '                    if there["status"] == "completed" and there.get("item"):\n                        still_there.append(ident)',
        "                    if False:\n                        still_there.append(ident)",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_copy_told_deleted_that_stands_is_left_as_made_and_kept",
        ],
    ),
    (
        "a move shows what was to stand under an item made again only when told",
        "dotdiw",
        "                and (a in relink or (a in settled and (deleted or a in unparented)))",
        "                and (a in relink or (a in settled and deleted))",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_what_stood_under_an_item_made_again_stands_under_it_after_a_stop",
        ],
    ),
    (
        "jira leaves a person written on a parent it could not take off",
        "trackers/jira.py",
        '            if "parent" in fields and fields["parent"] is None:\n',
        '            if "parent" in fields and fields["parent"] is None:\n                if "assignee" in fields:\n                    call("PUT", of(key), {"fields": {"assignee": fields["assignee"]}})\n',
        [
            "test_jira.py",
            "TheHostedAdapter.test_an_update_refused_writes_none_of_what_it_was_given",
        ],
    ),
    (
        "jira writes the rest over a parent it kept",
        "trackers/jira.py",
        "                if kept:\n                    reopen_choice_roots(\n",
        "                if False:\n                    reopen_choice_roots(\n",
        [
            "test_jira.py",
            "TheHostedAdapter.test_an_update_refused_writes_none_of_what_it_was_given",
        ],
    ),
    (
        "jira's cycle check reaches no child of another project's issue",
        "trackers/jira.py",
        '        children = {i["key"] for i in search("parent = %s" % text(key))} | {',
        "        children = set() | {",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_need_that_would_wait_on_itself_through_another_projects_subtask_is_refused",
        ],
    ),
    (
        "jira reads a write cut short between its properties",
        "trackers/jira.py",
        '        group = write.get("group")\n        if isinstance(group, str):\n            parts = write.get("of")\n            if not isinstance(parts, int) or there.get(group, 0) < parts:\n                continue  # a part is missing: none of it\n            gathered.setdefault(group, []).extend(values)\n            if write.get("part") != parts - 1:\n                continue  # read where its last part is\n            values = gathered.pop(group)\n',
        '        group = write.get("group")\n',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_write_of_values_more_than_one_property_holds_is_read_whole_or_not_at_all",
        ],
    ),
    (
        "jira cuts no value too long for a property",
        "trackers/jira.py",
        "        if len(json.dumps(v)) <= room:",
        "        if True:",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_write_of_values_more_than_one_property_holds_is_read_whole_or_not_at_all",
        ],
    ),
    (
        "jira lists another project's issue read whole",
        "trackers/jira.py",
        'return listed_issue(issue["key"], project, visible_only=visible_only, observations=observations)',
        'return listed_issue(issue["key"], None, visible_only=visible_only, observations=observations) or issue',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_listed_issue_moved_to_another_project_is_none_of_this_checkouts",
        ],
    ),
    (
        "jira takes a root moved on while open for one opened again",
        "trackers/jira.py",
        '            and stood_open_since(root["id"], since) is not True\n',
        "",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_close_of_a_closed_step_closes_a_root_moved_on_while_it_stood_open",
        ],
    ),
    (
        "jira journals no need it writes",
        "trackers/jira.py",
        '        checkout = request.get("root")\n        if not fresh:\n            recover_need_proposals(checkout, waiter.native_id, waiting_issue)',
        '        checkout = request.get("root")\n        wrote = lambda *args, **kwargs: None\n        if not fresh:\n            recover_need_proposals(checkout, waiter.native_id, waiting_issue)',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_need_written_a_moment_ago_is_listed_though_no_search_has_it",
        ],
    ),
    (
        "jira reads an action item as an item of a bulleted list",
        "trackers/jira.py",
        '                mark = "[x] " if attrs(entry).get("state") == "DONE" else "[ ] "',
        '                mark = "- [x] " if attrs(entry).get("state") == "DONE" else "- [ ] "',
        [
            "test_jira.py",
            "TheHostedAdapter.test_what_jiras_editor_keeps_as_a_node_of_its_own_reads_as_its_text",
        ],
    ),
    (
        "jira reads a write in parts where each part stands",
        "trackers/jira.py",
        '            if write.get("part") != parts - 1:\n                continue  # read where its last part is\n            values = gathered.pop(group)\n',
        "            values = gathered.pop(group)\n",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_write_of_values_more_than_one_property_holds_is_read_whole_or_not_at_all",
        ],
    ),
    (
        "a move takes a need it found written for one it did not write",
        "dotdiw",
        '                fresh = [\n                    [item["id"], n]\n                    for n in item.get("needs") or []\n                    if n in ids and [item["id"], n] not in linked\n                ]',
        '                fresh = [[item["id"], n] for n in needs if [item["id"], n] not in linked]',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_found_written_on_a_copy_is_taken_off_when_the_source_takes_it_off",
        ],
    ),
    (
        "jira ready reads an issue with values as its search has it",
        "trackers/jira.py",
        "raw = full_project_rows(checkout, project, rows, exact_open=for_ready)",
        'raw = {i["key"]: i for i in rows}',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_ready_gives_the_etag_show_and_list_give_for_an_issue_with_values",
        ],
    ),
    (
        "jira writes a title before the workflow accepts the transition",
        "trackers/jira.py",
        "            if way is not None:\n                transition:",
        '            if way is not None:\n                if "summary" in fields:\n                    call("PUT", of(key), {"fields": {"summary":fields["summary"]}})\n                transition:',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_refused_transition_preserves_edits_unneeded_for_admission",
        ],
    ),
    (
        "jira removes unrelated prerequisites before a refused transition",
        "trackers/jira.py",
        "            if way is not None:\n                transition:",
        '            for link in now.get("issuelinks") or []:\n                other = str((link.get("inwardIssue") or {}).get("key") or "").upper()\n                if (link.get("type") or {}).get("name") == "Blocks" and other in drop:\n                    call("DELETE", "/rest/api/3/issueLink/%s" % link["id"])\n            if way is not None:\n                transition:',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_refused_transition_preserves_edits_unneeded_for_admission",
        ],
    ),
    (
        "jira closes a root done when its step closed and opened since",
        "trackers/jira.py",
        '    if then and then[-1] == "done":',
        "    if False:",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_root_done_when_its_step_closed_and_opened_since_is_left_as_it_stands",
        ],
    ),
    (
        "local takes any priority",
        "dotdiw",
        "    if priority is not None and not 0 <= int(priority) <= 4:",
        "    if False:",
        ["test_dotdiw.py", "TheLocalAdapter.test_a_priority_outside_0_to_4_is_refused"],
    ),
    (
        "jira takes any priority",
        "trackers/jira.py",
        '    if request.get("priority") is not None and not 0 <= int(request["priority"]) <= 4:',
        "    if False:",
        ["test_jira.py", "TheHostedAdapter.test_a_priority_outside_0_to_4_is_refused"],
    ),
    (
        "the guard holds nothing of a record naming no pair",
        "dotdiw",
        '            record.get("to") is None\n            and record.get("from") is None\n            and named.endswith("-to-" + name)',
        "            False",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_naming_no_pair_holds_what_its_stopped_run_made_before_any_run",
        ],
    ),
    (
        "the guard trusts the shape of a record's settled",
        "dotdiw",
        "        settled = {s for s in listed if isinstance(s, str)} if isinstance(listed, list) else set()",
        "        settled = set(listed or [])",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_record_with_a_field_not_as_a_move_keeps_it_is_no_traceback_on_close_or_ready",
        ],
    ),
    (
        "a stuck move reads nothing of what holds a close in the target",
        "dotdiw",
        "                                back.get(b) not in held_up and not held_there(b)",
        "                                back.get(b) not in held_up",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_stuck_close_named_is_one_whose_blocker_waits_on_no_close_the_move_holds",
        ],
    ),
    (
        "a move names nothing that closes a cycle as the target holds it",
        "dotdiw",
        "                    way = way_there(*cycle) if cycle is not None else None",
        "                    way = None",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_cycle_closed_by_a_need_a_copy_left_as_made_keeps_is_named",
        ],
    ),
    (
        "a move says what an earlier run said of a copy it does not read back",
        "dotdiw",
        "            for copy_id in [c for c in of_copies if c not in looked_at]:",
        "            for copy_id in []:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_need_taken_off_as_a_cycle_refused_asks_is_said_kept_no_more",
        ],
    ),
    (
        "jira reads the whole project for every need",
        "trackers/jira.py",
        '        if now["kind"] == "root" or own.get("runRoot"):',
        "        if True:",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_need_and_a_pour_read_no_more_of_a_large_project_than_they_reach",
        ],
    ),
    (
        "jira checks a pour's own needs for a cycle",
        "trackers/jira.py",
        '            edge = linked_to(\n                {"root": root, "id": native_steps[s["id"]], "needs": native_steps[n]}, fresh=True\n            )\n',
        '            edge = linked_to(\n                {"root": root, "id": native_steps[s["id"]], "needs": native_steps[n]}, fresh=False\n            )\n',
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_need_and_a_pour_read_no_more_of_a_large_project_than_they_reach",
        ],
    ),
    (
        "jira reads again what was written lately in another project",
        "trackers/jira.py",
        '            if not key.upper().startswith(project.upper() + "-"):\n                continue  # another project',
        "            if False:\n                continue  # another project",
        [
            "test_jira.py",
            "TheHostedAdapter.test_a_listing_reads_again_none_of_what_was_written_lately_in_another_project",
        ],
    ),
    (
        "jira marks no run's root",
        "trackers/jira.py",
        '        if not own.get("runRoot"):\n            try:',
        "        if False:\n            try:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_jira_refuses_a_need_that_would_wait_on_itself_through_a_parent_or_a_run",
        ],
    ),
    (
        "beads recovers sparse nested allocations by position",
        "dotdiw",
        '    keyed = poured.get("stepIdsByKey")\n',
        "    keyed = None\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_partial_nested_pour_preserves_each_surviving_step_key",
        ],
    ),
    (
        "beads resumes claim values without checking the original allocation",
        "dotdiw",
        '            if operation in (\n                "create",\n                "migration-link",\n                "edit",\n                "start",\n                "close",\n                "values",\n            ) and any(\n                beads_row_identity(rows.get(key, {})) != identity\n                for key, identity in endpoints.items()\n            ):\n',
        '            if operation in (\n                "create",\n                "migration-link",\n                "edit",\n                "start",\n                "close",\n            ) and any(\n                beads_row_identity(rows.get(key, {})) != identity\n                for key, identity in endpoints.items()\n            ):\n',
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_resumed_migration_never_edits_the_replacement_allocation",
        ],
    ),
    (
        "a missing formula consumes the procedure correlation ID",
        "dotdiw",
        "        stamp = POUR_SUBMISSION.set(submission)\n",
        '        if checkpoint and not found:\n            save_submission(checkpoint, {"ident": ident, "resolution": r, "calls": calls, "plan": plan})\n        stamp = POUR_SUBMISSION.set(submission)\n',
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_a_missing_formula_does_not_reserve_its_correlation_id",
        ],
    ),
    (
        "an invalid dependency consumes the procedure correlation ID",
        "dotdiw",
        "        stamp = POUR_SUBMISSION.set(submission)\n",
        "        if submission and not needs_picks:\n            save_submission(*submission)\n        stamp = POUR_SUBMISSION.set(submission)\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_a_missing_formula_does_not_reserve_its_correlation_id",
        ],
    ),
    (
        "legacy beads migration writes its mapped target without an original receipt",
        "dotdiw",
        "                                or ident in copies_to_write\n                                or ident in reparenting\n",
        "",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_legacy_migration_map_cannot_authorize_writes_on_its_replacement",
        ],
    ),
    (
        "beads partial pour loses the rejected guard when its next read fails",
        "dotdiw",
        '        rejected.update(answer.get("invalidAllocations", []))\n',
        "",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_pour_retry_reports_surviving_allocations_without_unsafe_guard_instructions",
        ],
    ),
    (
        "beads throws away pending pour receipts when the writer disappears",
        "dotdiw",
        "    binary = beads_pick_companion() if installed else None\n",
        '    binary = beads_pick_companion() if installed else None\n    if binary is None:\n        return failed_as(PourStepsResponse, "adapter-failed", "Nothing was poured.")\n',
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_readonly_retry_preserves_the_partial_pour_receipt",
        ],
    ),
    (
        "beads opens a restored pour journal in its former home",
        "dotdiw",
        '                    with open(os.path.join(store, filename), encoding="utf-8") as recorded:\n',
        '                    with open(attempt if attempt and os.path.isabs(attempt) else os.path.join(store, filename), encoding="utf-8") as recorded:\n',
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_correlated_procedure_replays_from_a_restored_home",
        ],
    ),
    (
        "beads drops a partial pour when its executable is unavailable",
        "dotdiw",
        "    installed = bool(beads_find())\n",
        "    installed = bool(beads_find())\n    if not installed:\n        return failed_as(PourStepsResponse, *BEADS_NOT_INSTALLED)\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_readonly_retry_preserves_the_partial_pour_receipt",
        ],
    ),
    (
        "jira start reports the choice before checking its upstream pick",
        "trackers/jira.py",
        '            check_branches\n            and item.get("whenChoice")\n            and (\n                upstream := unsupported_pick_need(\n',
        '            False\n            and item.get("whenChoice")\n            and (\n                upstream := unsupported_pick_need(\n',
        [
            "test_jira.py",
            "JiraPickV5Refusal.test_release_choice_and_its_branch_inherit_an_assessments_pick_hold",
        ],
    ),
    (
        "formula pour suppresses the verified partial receipt when its root is missing",
        "dotdiw",
        '    if request.get("json") and (allocations or called):\n',
        '    if request.get("json") and root:\n',
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_pour_retry_reports_surviving_allocations_without_unsafe_guard_instructions",
        ],
    ),
    (
        "beads migration links a replacement allocation",
        "dotdiw",
        '            if operation in (\n                "create",\n                "migration-link",\n                "edit",\n                "start",\n                "close",\n                "values",\n            ) and any(\n                beads_row_identity(rows.get(key, {})) != identity\n                for key, identity in endpoints.items()\n            ):\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_migration_links_only_the_original_allocated_prerequisite",
        ],
    ),
    (
        "beads migration retries without its recovery writer",
        "dotdiw",
        '        if (\n            pending_allocations\n            or record.get("allocationRecovery")\n'
        '            or dst == "beads"\n            and allocation_identities\n'
        "        ) and not recoverable_allocations:\n",
        "        if False:\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_migration_recovers_a_top_level_allocation_without_a_made_id",
        ],
    ),
    (
        "later attachments fill the original template slots",
        "dotdiw",
        '        if kid.get("step") and kid["id"] in evidence_sources:',
        '        if kid.get("step"):',
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_later_steps_cannot_fill_published_template_slots",
        ],
    ),
    (
        "beads uses live step labels as published evidence bindings",
        "dotdiw",
        "                            roles[member].get(field) != original.get(field)\n"
        '                            for field in ("step", "within", "calls")',
        "                            False for field in ()",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_published_step_roles_keep_verification_bound",
        ],
    ),
    (
        "beads repeats a correlated procedure without its original allocation token",
        "dotdiw",
        '                    **(\n                        {"correlationId": request["correlationId"]}\n                        if request.get("correlationId")\n                        else {}\n                    ),\n',
        "",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_correlated_procedure_recovers_after_the_first_member_reply_is_lost",
        ],
    ),
    (
        "beads resolves originally allocated migration copies by their old keys",
        "dotdiw",
        '                if dst == "beads" and token:\n                    return written(\n                        "operation.show-item",\n                        {"id": allocation_sources.get(source, source), "allocationToken": token},\n                    )\n',
        "",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_migration_recovers_a_renamed_copy_before_accepting_deletion",
        ],
    ),
    (
        "beads treats unreadable pour references as verified",
        "dotdiw",
        "                rejected.update(previous_rejections)\n",
        "                rejected.update(previous_rejections)\n                verified.update(expected)\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_pour_retry_reports_surviving_allocations_without_unsafe_guard_instructions",
        ],
    ),
    (
        "beads reserves a procedure before its tracker accepts the plan",
        "dotdiw",
        "        stamp = POUR_SUBMISSION.set(submission)\n",
        "        if submission:\n            save_submission(*submission)\n        stamp = POUR_SUBMISSION.set(submission)\n",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_a_predispatch_refusal_does_not_freeze_a_correlated_procedure",
        ],
    ),
    (
        "beads certifies a resumed create under an unexpected parent",
        "dotdiw",
        "            or beads_native_parents(actual) != ({parent} if parent else set())\n",
        "",
        [
            "test_dotdiw.py",
            "BeadsNativePickSettlement.test_recovered_creation_requires_the_expected_empty_parent_set",
        ],
    ),
    (
        "beads omits the allocated id when its revision read fails",
        "dotdiw",
        '    if revision_error:\n        return attach_native_receipt(\n            {\n                "status": "failed",\n                "reason": "adapter-failed",\n                "exitCode": 1,\n                "summary": "Created %s, but its revision context could not be read: %s"\n                % (item["id"], revision_error["summary"]),\n                "item": item,\n                "madeId": item["id"],\n            }\n        )\n',
        '    if revision_error:\n        return {\n            "status": "failed",\n            "reason": "adapter-failed",\n            "exitCode": 1,\n            "summary": "Created %s, but its revision context could not be read: %s"\n            % (item["id"], revision_error["summary"]),\n            "item": item,\n        }\n',
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_migration_resumes_the_item_created_before_its_revision_read_failed",
        ],
    ),
    (
        "jira omits native children from the completion evidence",
        "trackers/jira.py",
        '                records[parent]["nativeChildren"] = children\n',
        '                records[parent]["nativeChildren"] = []\n',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_an_upstream_native_signoff_blocks_downstream_choice_and_delivery",
        ],
    ),
    (
        "jira discards the exact parent of a moved native child",
        "trackers/jira.py",
        "                edges.setdefault(parent, set()).add(key)\n                if parent in visited:",
        "                if parent not in possible:\n                    continue\n                edges.setdefault(parent, set()).add(key)\n                if parent in visited:",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_moved_signoff_still_holds_the_run_under_its_exact_parent",
        ],
    ),
    (
        "jira forgets native parentage across run boundaries",
        "trackers/jira.py",
        "    if parent_confirmed:\n",
        "    if parent_confirmed and not run:\n",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_hidden_cross_run_child_holds_first_and_repeat_parent_close",
        ],
    ),
    (
        "jira treats native parentage as an explicit dependency",
        "trackers/jira.py",
        'or (key in (parent.get("nativeChildren") or ()) and key not in (parent.get("needs") or ()))',
        "or False",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_native_parentage_skips_an_inactive_branch_but_an_explicit_need_holds",
        ],
    ),
    (
        "jira omits member signoffs from ordinary run etags",
        "trackers/jira.py",
        '                    item["nativeChildren"] = native[item["id"]]',
        "                    pass",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_an_ordinary_run_etag_protects_claims_from_a_new_native_signoff",
        ],
    ),
    (
        "jira loses the recorded branch of an unreadable native child",
        "trackers/jira.py",
        "        return choice_inactive(role, records, bases=bases)\n\n\ndef parent_receipts(",
        "        return False\n\n\ndef parent_receipts(",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_hidden_native_child_keeps_its_recorded_inactive_role",
        ],
    ),
    (
        "jira cancels an acknowledged move when its separate edit fails",
        "trackers/jira.py",
        "if parent_uncertain and 400 <= error.status < 500:",
        "if 400 <= error.status < 500:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_rejected_assignee_edit_keeps_the_acknowledged_transition_move",
        ),
    ),
    (
        "jira trusts the original parent of an indexed formula member",
        "trackers/jira.py",
        "for original, key, parent in current_parents(\n                original_parents, observations, unread, original_parents\n            ):",
        "for original, key, parent in ():",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_formula_member_moved_from_its_original_parent_retires_direct_consumers_basis",
        ),
    ),
    (
        "jira omits recorded members absent from parent search",
        "trackers/jira.py",
        "dict(inventory.native_parents) if inventory and not visited else {}",
        "{}",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_recorded_member_missing_from_search_can_hold_a_downstream_choice",
        ),
    ),
    (
        "jira hides a run member from its native parent's public views during search lag",
        "trackers/jira.py",
        "    candidates.update(inventory.native_parents)",
        "    pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_parent_views_find_a_recorded_member_during_search_lag",
        ),
    ),
    (
        "learn advertises unchecked choice pours on Beads",
        "dotdiw",
        "Without the checked writer, new choice pours are refused before creating work.",
        "Without the checked writer, new choice pours are accepted.",
        (
            "test_dotdiw.py",
            "FormulaChoices.test_learn_identifies_the_adapters_for_new_and_historical_choice_runs",
        ),
    ),
    (
        "jira treats a missing bulk parent row as proof of no move",
        "trackers/jira.py",
        "if key in found else member_parent(key)",
        "if key in found else None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_omitted_bulk_row_cannot_hide_a_move_between_calls",
        ),
    ),
    (
        "jira skips the exact parent of a restored predecessor",
        "trackers/jira.py",
        "if key in found else member_parent(key)",
        "if key in found else None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_restored_signoff_missing_from_bulk_holds_choice_and_close",
        ),
    ),
    (
        "jira ignores a predecessor whose parent cannot be confirmed",
        "trackers/jira.py",
        "unknown_scopes[original] = scope",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_unreadable_predecessor_with_an_unknown_parent_holds_authorization",
        ),
    ),
    (
        "jira drops enclosing calls when no choice has been recorded",
        "trackers/jira.py",
        "return {k: issues[k] for k in local}, local",
        "return {}, {}",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_unvoted_choice_does_not_hide_the_call_chain_when_a_leaf_reopens",
        ),
    ),
    (
        "jira lists a renamed child using its former key",
        "trackers/jira.py",
        "children[current] = public_record(issue)",
        "children[current] = dict(public_record(issue), id=next((old for old in observations.issue_ids if observations.current_key(old) == current and old != current), current))",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_parent_views_return_a_renamed_child_once_when_search_retains_its_old_key",
        ),
    ),
    (
        "jira skips the requested run in a combined parent and run listing",
        "trackers/jira.py",
        "if run_issue:\n        inventory.discover_parents(run_issue)",
        "if run_issue:\n        pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_cross_run_parent_listing_uses_the_requested_runs_recorded_members",
        ),
    ),
    (
        "jira trusts a replacement receipt after an ambiguous 404",
        "trackers/jira.py",
        "if key not in inventory.predecessors and (",
        "if key in inventory.predecessors:\n                    continue\n                if (",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_replacement_receipt_and_a_404_cannot_prove_a_restored_signoff_is_deleted",
        ),
    ),
    (
        "jira ignores current members with an unknown parent",
        "trackers/jira.py",
        "held.add(scope)",
        "if key in inventory.predecessors:\n                    held.add(scope)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_current_members_forbidden_parent_holds_authorization",
        ),
    ),
    (
        "jira discards the current key of a renamed native signoff",
        "trackers/jira.py",
        "lookups[requested] = native_child(\n                        requested, observations, visible_only=requested.isdecimal()\n                    )",
        "lookups[requested] = (requested, None, fetch(requested))",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_renamed_native_signoff_under_required_work_still_blocks_delivery",
        ),
    ),
    (
        "jira loses the observed parent when access to a renamed signoff disappears",
        "trackers/jira.py",
        "observations.retain(requested, issue, first=True)",
        'observations.retain(requested, dict(issue, fields=dict(issue["fields"], parent=None)) if current != requested else issue, first=True)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_losing_access_at_the_new_key_preserves_the_observed_required_parent",
        ),
    ),
    (
        "jira certifies full membership after an ambiguous predecessor lookup",
        "trackers/jira.py",
        "if (require_complete or key not in predecessors) and key not in gone:",
        "if key not in predecessors and key not in gone:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_unverified_replacement_cannot_supply_or_confirm_a_run_etag",
        ),
    ),
    (
        "jira drops observed signoffs with expired search hints",
        "trackers/jira.py",
        'if parent_journal_entry(e) or e["at"] > now - RECENT_SECONDS',
        'if e["at"] > now - RECENT_SECONDS',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_retry_keeps_the_one_parent_observation_after_both_keys_become_forbidden",
        ),
    ),
    (
        "jira accepts sourceGoneIds on an ordinary full listing",
        "trackers/jira.py",
        'gone = frozenset(request.get("sourceGoneIds") or []) if migration else frozenset()',
        'gone = frozenset(request.get("sourceGoneIds") or []) if whole_run else frozenset()',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_only_a_migration_inventory_can_omit_a_member_named_in_source_gone_ids",
        ),
    ),
    (
        "jira treats explicit nonmembership as an unknown run",
        "trackers/jira.py",
        'observations.member_runs.setdefault(e["issueId"], e["run"])',
        '\n            if e["run"]:\n                observations.member_runs.setdefault(e["issueId"], e["run"])',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_filtered_parent_skips_a_child_journaled_without_a_run",
        ),
    ),
    (
        "jira omits the native parent from an exact issue read",
        "trackers/jira.py",
        "self.publish_identities([reading])",
        "self.publish_identities(list(reading.direct_holders))",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_exact_issue_read_records_the_parent_needed_by_a_later_close",
        ),
    ),
    (
        "jira omits the relationship from a scoped ordinary member read",
        "trackers/jira.py",
        "issue = listed_issue(\n                    native or key,\n                    None if native else project,\n                    visible_only=True,\n                    observations=observations,\n                )\n            if issue is None:",
        "issue = listed_issue(\n                    native or key,\n                    None if native else project,\n                    visible_only=True,\n                )\n            if issue is None:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_scoped_member_discovery_keeps_the_exact_native_parent_observation",
        ),
    ),
    (
        "jira discards historical identities needed by an unresolved signoff",
        "trackers/jira.py",
        "snapshot.extend_unresolved_parents(\n                                {h.key: {h.issue_id} for h in observation.direct_holders}\n                            )",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_superseded_issue_identities_still_help_already_disputed_signoffs",
        ),
    ),
    (
        "jira loses a historical parent with no established numeric ID",
        "trackers/jira.py",
        "candidates.add((hold.parent, None))",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_recovery_preserves_a_historical_parent_key_without_any_numeric_candidate",
        ),
    ),
    (
        "jira disregards the source revision of a delayed key-only read",
        "trackers/jira.py",
        "if updated and updated < latest:",
        "if updated and updated < latest and not (reading.parent and not reading.parent_id):",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_older_key_only_read_cannot_restore_a_confirmed_previous_parent",
        ),
    ),
    (
        "jira publishes identity before checking the returned project",
        "trackers/jira.py",
        "    if (\n        project is not None\n        and issue",
        '    if observations is not None and issue and project and issue["fields"]["project"]["key"] != project:\n        observations.observe_full(key, issue)\n    if (\n        project is not None\n        and issue',
        ("test_jira.py", "JiraFormulaChoices.test_refused_foreign_close_publishes_no_identity"),
    ),
    (
        "jira writes claim parts to the former key",
        "trackers/jira.py",
        "keep_values(target, values, properties, authorize=authorize)",
        "keep_values(IssueTarget(target.key, key, project), values, properties, authorize=authorize)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_claim_values_survive_a_step_key_reassignment_during_the_write",
        ),
    ),
    (
        "jira reads claim results from a key that can change owners",
        "trackers/jira.py",
        "acknowledged = True\n        issue = target.read()\n        if changed and not saved(issue):",
        "acknowledged = True\n        issue = held(key)\n        if changed and not saved(issue):",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_claim_values_survive_a_step_key_reassignment_during_the_write",
        ),
    ),
    (
        "jira stages a pending selection on the old key",
        "trackers/jira.py",
        'if pending is None:\n                call("PUT", target.path("properties", CHOICE_WRITE + entry["key"]), entry)',
        'if pending is None:\n                call("PUT", of(key, "properties", CHOICE_WRITE + entry["key"]), entry)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_vote_cannot_write_on_a_new_holder_of_the_checked_owner_key",
        ),
    ),
    (
        "jira confirms a vote on a replacement run",
        "trackers/jira.py",
        'target.path("properties", CHOICE_CONFIRMATION + write)',
        'of(key, "properties", CHOICE_CONFIRMATION + write)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_vote_cannot_write_on_a_new_holder_of_the_checked_owner_key",
        ),
    ),
    (
        "jira admits a vote on a replacement run",
        "trackers/jira.py",
        'target.path("properties", authorization)',
        'of(owner, "properties", authorization)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_vote_cannot_write_on_a_new_holder_of_the_checked_owner_key",
        ),
    ),
    (
        "jira forgets a kept native root when retrying close",
        "trackers/jira.py",
        'issue = moved.issue\n        raise RunChanged(issue["key"])',
        'issue = moved.issue\n                keep.clear()\n        raise RunChanged(issue["key"])',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_keep_open_remains_bound_to_the_original_root_on_close_retry",
        ),
    ),
    (
        "jira reopens the replacement holding a delivery key",
        "trackers/jira.py",
        'call("POST", of(target.native_id, "transitions"), {"transition": {"id": way}})',
        'call("POST", of(target.key, "transitions"), {"transition": {"id": way}})',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_revising_a_claim_reopens_the_verified_delivery_after_key_reuse",
        ),
    ),
    (
        "jira skips the last child check on a standalone close",
        "trackers/jira.py",
        "item = record(checked)\n        if blockers(",
        'item = record(checked)\n        if (item.get("run") or item.get("ownsRun") or item["kind"] == "root") and blockers(',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_standalone_close_rechecks_its_child_after_workflow_lookup",
        ),
    ),
    (
        "jira edits a reassigned field key",
        "trackers/jira.py",
        'of(target.native_id),\n                        {\n                            "fields": edit,',
        'of(key),\n                        {\n                            "fields": edit,',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_update_writes_and_confirms_the_initial_native_issue_after_key_reuse",
        ),
    ),
    (
        "jira checks a foreign choice only inside the checkout project",
        "trackers/jira.py",
        "owner_id=owner_id,\n            migrate=migrate and not foreign_owner,",
        "owner_id=None,\n            migrate=migrate and not foreign_owner,",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_ready_and_close_use_the_foreign_choice_owner_for_local_preparation",
        ),
    ),
    (
        "jira publishes a moved child by its reusable key alone",
        "trackers/jira.py",
        'receipt = {"child": issue["key"], "childId": issue["id"]}',
        'receipt = {"child": issue["key"]}',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_move_receipt_follows_the_native_child_after_key_reuse",
        ),
    ),
    (
        "jira sends the reusable parent key on a verified move",
        "trackers/jira.py",
        'fields["parent"] = {"id": parent_target.native_id}',
        'fields["parent"] = {"key": parent}',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_parent_move_keeps_the_selected_native_destination_after_key_reuse",
        ),
    ),
    (
        "jira repairs the local work of a foreign choice without reading its owner",
        "trackers/jira.py",
        "owner_id=foreign_owners.get(root),",
        "owner_id=None,",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_foreign_choice_owner_repairs_local_delivery_after_a_claim_edit",
        ),
    ),
    (
        "jira certifies a closed standalone task without confirming its children",
        "trackers/jira.py",
        'if not owner and current["status"] == "closed" and not pick_scope:\n            inactive =',
        'if not owner and current["status"] == "closed" and not pick_scope and current.get("run"):\n            inactive =',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_repeat_standalone_close_still_requires_its_reopened_child",
        ),
    ),
    (
        "jira rereads the same native owner for every ordinary listed member",
        "trackers/jira.py",
        "public_record(whole, owners=owners)",
        "public_record(whole)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_ordinary_project_listing_shares_the_native_owner_lookup",
        ),
    ),
    (
        "jira applies keepOpen to the stored run spelling before resolving the owner",
        "trackers/jira.py",
        "for up, must_be_root in reached:\n        lookup",
        "for up, must_be_root in reached:\n        if parent and up == parent.key and parent.issue_id in keep:\n            continue\n        lookup",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_keep_open_identifies_the_root_requested_after_key_reuse",
        ),
    ),
    (
        "jira restricts readiness evidence to owners in the checkout project",
        "trackers/jira.py",
        "owners[origin.issue_id] = listed_issue(origin.issue_id, None, visible_only=True)",
        'owners[origin.issue_id] = listed_issue(origin.issue_id, issue["fields"]["project"]["key"], visible_only=True)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_ready_and_close_verify_the_same_renamed_or_foreign_owner",
        ),
    ),
    (
        "jira returns the stored owner after closing a renamed member",
        "trackers/jira.py",
        "item = public_record(observed)\n        closed =",
        "item = record(observed)\n        closed =",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_update_and_both_close_responses_have_the_same_etag_as_show",
        ),
    ),
    (
        "jira accepts an uncorroborated renamed parent during full run inventory",
        "trackers/jira.py",
        "if owner is not None:\n        return owner if matches(owner) else None",
        "if owner is not None:\n        return owner if origin and origin.issue_id == owner.get('id') else (owner if matches(owner) else None)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_unverified_renamed_membership_withholds_the_run_etag_and_closure",
        ),
    ),
    (
        "jira skips fresh run membership before the native close",
        "trackers/jira.py",
        "if checked is not None:\n        item = record(checked)",
        "if False:\n        item = record(checked)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_automatic_close_rechecks_its_moved_member_before_the_done_transition",
        ),
    ),
    (
        "jira trusts a historical addition on a younger replacement owner",
        "trackers/jira.py",
        "return historical_run_parent(candidate, issue, added_receipt=True)",
        "return True",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_historical_backfill_on_a_younger_owner_cannot_certify_a_signoff",
        ),
    ),
    (
        "jira searches for changed choice work under the former run key",
        "trackers/jira.py",
        "runs.add(scope_of(current))",
        'runs.add(str(own.get("run") or key))',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_new_claim_reopens_the_selected_work_of_a_renamed_run",
        ),
    ),
    (
        "jira cannot find sibling signoffs through a reparented member's native owner",
        "trackers/jira.py",
        "wrapper = verified_run(issue)",
        "wrapper = None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_reparented_last_step_finds_its_owner_when_the_old_key_is_gone",
        ),
    ),
    (
        "jira evaluates a nested vote under its former containing run",
        "trackers/jira.py",
        'scope = owner["key"]\n            scope_owner = owner',
        'scope = item["run"]\n            scope_owner = owner',
        ("test_jira.py", "JiraFormulaChoices.test_a_nested_vote_uses_its_renamed_enclosing_run"),
    ),
    (
        "jira offers historical members without authenticating their owner",
        "trackers/jira.py",
        "elif for_ready:\n                missing.setdefault(project_member",
        "elif for_ready and origin:\n                missing.setdefault(project_member",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_ready_withholds_a_legacy_member_without_a_verified_owner",
        ),
    ),
    (
        "jira returns the former run in a saved claim's ETag",
        "trackers/jira.py",
        '"item": public_record(issue),\n        "exitCode": 0,\n    }\n\n\n@journey("journey.answer-through-the-tracker")\ndef jira_record_choice',
        '"item": record(issue),\n        "exitCode": 0,\n    }\n\n\n@journey("journey.answer-through-the-tracker")\ndef jira_record_choice',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_value_write_etag_matches_the_renamed_run_in_show",
        ),
    ),
    (
        "jira merges distinct native parent and containing owner by former key",
        "trackers/jira.py",
        "if not must_be_root:\n            above = verified_run",
        'if up == item.get("run"):\n            above = verified_run',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_automatic_close_visits_distinct_native_parent_and_original_owner",
        ),
    ),
    (
        "jira requires a renamed foreign owner to be local",
        "trackers/jira.py",
        "if not origin:\n                candidate_project",
        "if True:\n                candidate_project",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_local_step_can_close_after_its_foreign_owner_is_renamed",
        ),
    ),
    (
        "jira trusts an incomplete legacy parent changelog",
        "trackers/jira.py",
        "return isinstance(total, int) and total == start",
        "return True",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_unreceipted_legacy_members_require_the_complete_native_key_history",
        ),
    ),
    (
        "jira publishes a historical signoff as an addition to a replacement run",
        "trackers/jira.py",
        "return historical_run_parent(candidate, issue)\n            if ADDED_ROLE",
        "return True\n            if ADDED_ROLE",
        ("test_jira.py", "JiraFormulaChoices.test_a_replacement_run_cannot_take_a_legacy_signoff"),
    ),
    (
        "jira loses a reparented member when collecting a renamed root",
        "trackers/jira.py",
        '            records[key]["run"] = owner\n',
        '            if records[key].get("run") not in (owner, None):\n                del records[key]\n',
        ("test_jira.py", "JiraFormulaChoices.test_renamed_root_waits_for_a_reparented_member"),
    ),
    (
        "jira follows a reused run key after losing the native owner",
        "trackers/jira.py",
        "        return candidate if candidate and matches(candidate) else None\n    if owners is None:",
        "        return candidate if candidate and matches(candidate) else read_issue(stored)\n    if owners is None:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_close_verifies_the_original_owner_of_a_reparented_step",
        ),
    ),
    (
        "jira closes a choice step against its former root key",
        "trackers/jira.py",
        'item = dict(item, run=owner["key"])',
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_ready_steps_close_against_the_current_choice_owner",
        ),
    ),
    (
        "jira projects a searched member under its old owner in a mixed project",
        "trackers/jira.py",
        "                    i\n                    for key, i in all_records.items()",
        '                    dict(i, run=record(raw[key])["run"]) if i.get("run") else i\n                    for key, i in all_records.items()',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_project_listing_etag_uses_the_same_owner_as_show",
        ),
    ),
    (
        "jira leaves a renamed run member pointing to the former owner",
        "trackers/jira.py",
        'if owner := verified_run(issue, owners=owners):\n                item["run"] = owner["key"]',
        "if False:\n                pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_reading_a_step_certifies_its_own_run_after_rename_and_key_reuse",
        ),
    ),
    (
        "a run certifies a different root in its inventory",
        "dotdiw",
        '    if (\n        (owner_id and not listed_root)\n        or listed_root\n        and (\n            not allocation\n            and listed_root["id"] != top["id"]\n            or any(\n                top.get(field) and listed_root.get(field) != top[field]\n                for field in ("allocationIdentity", "choiceOwnerIdentity", "pickIdentity")\n            )\n        )\n    ):\n',
        "    if False:\n",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_scoped_inventory_cannot_substitute_another_root",
        ),
    ),
    (
        "jira rereads an unrelated owner for a partial parent projection",
        "trackers/jira.py",
        "if owner is not None:\n        return owner if matches(owner) else None",
        "if owner is not None:\n        read_issue(stored)\n        return owner if matches(owner) else None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_unrelated_parent_projection_does_not_need_a_full_owner_lookup",
        ),
    ),
    (
        "a run ETag can omit the member requested through the tracker door",
        "dotdiw",
        '        member\n        and member.get("run")\n        and not any(\n',
        '        False\n        and member\n        and member.get("run")\n        and not any(\n',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_step_read_refuses_an_inventory_that_omits_its_requested_member",
        ),
    ),
    (
        "jira closes a former caller after its native Blocks link was removed",
        "trackers/jira.py",
        'if edge := linked_callers.get(issue["id"]):',
        "if edge := None:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_removed_native_link_cancels_automatic_caller_close",
        ),
    ),
    (
        "jira treats loss of the checked native parent ID as confirmation",
        "trackers/jira.py",
        'and before_parent != reported_holder(current["fields"].get("parent"))',
        'and reported_holder(current["fields"].get("parent")) and before_parent != reported_holder(current["fields"].get("parent"))',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_losing_parent_id_before_transition_stops_close_on_a_redirected_run",
        ),
    ),
    (
        "jira projects verified renamed steps into foreign choice context",
        "trackers/jira.py",
        'records[key]["run"] = owner',
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_renamed_choice_listing_includes_guard_and_all_verified_members",
        ),
    ),
    (
        "jira loses a renamed run member under a matching parent filter",
        "trackers/jira.py",
        "if run is None or verified_run(issue, run, None, run_issue):",
        'if run is None or (issue["properties"].get(PROPERTY) or {}).get("run") == run:',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_filter_by_renamed_parent_and_run_keeps_the_verified_members",
        ),
    ),
    (
        "jira invalidates closure on unrelated app properties",
        "trackers/jira.py",
        "or close_properties(current) != close_properties(checked)",
        'or current.get("properties") != checked.get("properties")',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_third_party_timestamp_does_not_prevent_an_ordinary_close",
        ),
    ),
    (
        "jira treats a search match belonging to another native owner as a run addition",
        "trackers/jira.py",
        'origin = reported_holder(current_role.get("runOrigin"))\n                if origin and origin.issue_id != top.get("id"):',
        'origin = reported_holder(current_role.get("runOrigin"))\n                if False:',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_known_legacy_member_with_another_run_id_holds_its_consumer",
        ),
    ),
    (
        "jira accepts a historical run key that resolves to a different issue",
        "trackers/jira.py",
        "if former and reported_holder(former) == reported_holder(candidate):",
        "if former:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_legacy_guard_refuses_a_reassigned_owner_key",
        ),
    ),
    (
        "jira loses the historical guard on a verified run rename",
        "trackers/jira.py",
        "if guard or (parent_id and reported_holder(candidate) == parent_id):",
        "if parent_id and reported_holder(candidate) == parent_id:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_historical_members_can_be_read_after_their_owner_is_renamed",
        ),
    ),
    (
        "jira trusts an unattested run on a detached step retry",
        "trackers/jira.py",
        "above = verified_run(issue)",
        "above = fetch_here(up, project)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_close_verifies_the_original_owner_of_a_reparented_step",
        ),
    ),
    (
        "jira automatically closes the former caller as well as the native caller",
        "trackers/jira.py",
        "    shut = []\n    for issue in roots.values():",
        '    if item.get("within") and (former := fetch_here(item["within"], project)):\n        roots[former["id"]] = former\n    shut = []\n    for issue in roots.values():',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_nested_retry_closes_only_the_caller_identified_by_the_dependency",
        ),
    ),
    (
        "jira ignores dependency changes after workflow lookup",
        "trackers/jira.py",
        'for k in ("issuelinks", "labels", "status")',
        'for k in ("labels", "status")',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_new_prerequisite_during_workflow_lookup_prevents_the_done_transition",
        ),
    ),
    (
        "jira forgets identities returned before the Done transition",
        "trackers/jira.py",
        '    current = target.read(observations)\n    if current["key"]',
        '    current = target.read()\n    if current["key"]',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_the_read_before_done_keeps_an_explicit_parent_identity",
        ),
    ),
    (
        "jira rejects a redirected run even with corroborating membership",
        "trackers/jira.py",
        "if key != stored:\n            if parent.get",
        "if key != stored:\n            return False\n            if parent.get",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_attested_redirect_of_run_key_allows_its_last_step_to_close",
        ),
    ),
    (
        "jira accepts blocker checks under a former issue key",
        "trackers/jira.py",
        'if current["key"] != target.key or (\n        checked is not None and close_inputs_changed(checked, current)\n    ):',
        'if current["key"] == target.key and checked is not None and close_inputs_changed(checked, current):',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_close_rechecks_blockers_after_its_target_is_renamed",
        ),
    ),
    (
        "jira submits a close without refreshing project membership",
        "trackers/jira.py",
        '    current = target.read(observations)\n    if current["key"] != target.key or (',
        '    current = checked or {"key": target.key}\n    if current["key"] != target.key or (',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_jira_rechecks_the_project_after_reading_available_transitions",
        ),
    ),
    (
        "jira follows the child's obsolete run spelling to a replacement parent",
        "trackers/jira.py",
        "above = verified_run(issue)",
        "above = read_issue(up)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_former_parent_key_in_the_step_run_cannot_close_a_replacement_root",
        ),
    ),
    (
        "jira follows a recycled parent key during automatic close",
        "trackers/jira.py",
        "lookup = parent.issue_id if parent and parent.key == up else up",
        "lookup = up",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_automatic_close_uses_the_parent_id_returned_on_the_child",
        ),
    ),
    (
        "jira keeps a listed parent spelling without verifying its identity",
        "trackers/jira.py",
        "return fetch(key, observations, project=project, verify_parent=True)",
        "return fetch(key, observations, project=project)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_project_listing_verifies_a_readable_key_only_parent",
        ),
    ),
    (
        "jira requires the former key to confirm a successful native close",
        "trackers/jira.py",
        "        issue = fetch_here(self.native_id, self.project, observations)",
        "        fetch_here(self.key, self.project)\n        issue = fetch_here(self.native_id, self.project, observations)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_forbidden_former_key_does_not_interrupt_a_native_close",
        ),
    ),
    (
        "jira closes the current occupant of a reused key",
        "trackers/jira.py",
        'call("POST", of(target.native_id, "transitions"), body, expected_site=expected_site)',
        'call("POST", of(target.key, "transitions"), body, expected_site=expected_site)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_close_transitions_and_confirms_the_immutable_issue_after_key_reuse",
        ),
    ),
    (
        "jira accepts a replacement as confirmation of a native close",
        "trackers/jira.py",
        'issue.get("id") == key if key.isdecimal()',
        "True if key.isdecimal()",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_replacement_issue_cannot_confirm_a_close_by_native_id",
        ),
    ),
    (
        "jira loses the possible parents of an authenticated legacy child",
        "trackers/jira.py",
        "candidates.update((hold.parent, ident) for ident in hold.possible_ids)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_recovering_a_child_keeps_every_unverified_parent_of_its_receipt",
        ),
    ),
    (
        "jira forgets exact identities when rehydrating a poured project row",
        "trackers/jira.py",
        'return listed_issue(issue["key"], project, visible_only=visible_only, observations=observations)',
        'return listed_issue(issue["key"], project, visible_only=visible_only)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_project_listing_keeps_identities_from_poured_redirected_and_parent_rows",
        ),
    ),
    (
        "jira discards identity evidence before following a redirected project row",
        "trackers/jira.py",
        "if observations is not None and issue is not None:",
        "if observations is not None and issue is not None and issue['key'] == key:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_project_listing_keeps_identities_from_poured_redirected_and_parent_rows",
        ),
    ),
    (
        "jira certifies a close without retaining the identity in its final read",
        "trackers/jira.py",
        "observed = target.read(observations)\n        if waiting :=",
        "observed = target.read()\n        if waiting :=",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_only_the_final_close_read_sees_the_new_parent",
        ),
    ),
    (
        "jira publishes identities from a superseded project listing revision",
        "trackers/jira.py",
        "if updated and updated < latest:",
        "if False:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_delayed_project_listing_cannot_reinstate_a_superseded_parent_holder",
        ),
    ),
    (
        "jira discards parent IDs from recent project listing reads",
        "trackers/jira.py",
        'issue["key"], project, visible_only=visible_only, observations=observations\n                )',
        'issue["key"], project, visible_only=visible_only\n                )',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_project_listing_retains_the_parent_id_from_its_recent_item_lookup",
        ),
    ),
    (
        "jira closes a leaf without retaining its reported parent ID",
        "trackers/jira.py",
        "issue = fetch_here(key, project, observations)\n        if issue is None:",
        "issue = fetch_here(key, project)\n        if issue is None:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_closing_a_leaf_retains_the_parent_id_from_its_exact_issue",
        ),
    ),
    (
        "jira omits possible parent IDs from a historical signoff",
        "trackers/jira.py",
        "self.legacy[names] = hold._replace(possible_ids=candidates)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_historical_signoff_retains_possible_parents_until_its_child_is_authenticated",
        ),
    ),
    (
        "jira loses an old journals verified former holder during an overlapping lookup",
        "trackers/jira.py",
        "legacy.setdefault(key, set()).update(missing)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_upgrade_keeps_a_former_holder_during_an_overlapping_signoff_read",
        ),
    ),
    (
        "jira ignores the parent identity accompanying an exact issue lookup",
        "trackers/jira.py",
        "observations.append(parent)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_parent_lookup_retains_the_numeric_parent_returned_on_the_issue",
        ),
    ),
    (
        "jira forgets a verified former spelling during a listing",
        "trackers/jira.py",
        "direct.append(KeyHolder(former, issue_id, None))",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_listed_rename_connects_a_signoff_to_its_parents_former_key",
        ),
    ),
    (
        "jira replays a previous journals verified former keys as unknown",
        "trackers/jira.py",
        "former_holders.setdefault(key, set()).add(ident)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_first_close_uses_verified_former_keys_from_a_previous_journal",
        ),
    ),
    (
        "jira discards identities in an unmatched bulk response",
        "trackers/jira.py",
        "observations.observe_identity(None, row, None)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_unmatched_bulk_rows_retain_identities_without_guessing_the_requested_key",
        ),
    ),
    (
        "jira discards a redirected parent as a candidate for its former key",
        "trackers/jira.py",
        "observations.append(KeyHolder(requested, ident, None))",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_redirected_parent_lookup_holds_the_renamed_parent_on_a_fresh_checkout",
        ),
    ),
    (
        "jira drops the observed occupant before following the original child",
        "trackers/jira.py",
        "                    if again is not None:\n                        self.observe_identity(\n                            requested_child, again, self.holder_generation(requested_child)\n                        )",
        "                    pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_displaced_child_key_preserves_its_current_occupant_for_a_signoff",
        ),
    ),
    (
        "jira loses a childs new key when its identity survives the recheck",
        "trackers/jira.py",
        "if child_key != current:",
        "if False:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_renamed_child_recheck_keeps_its_returned_key_for_another_signoff",
        ),
    ),
    (
        "jira ignores sibling holder evidence from unordered child reads",
        "trackers/jira.py",
        "holder._replace(start=None) for holder in observation.direct_holders",
        "holder._replace(start=None) for holder in ()",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_unordered_child_observations_publish_the_explicit_parent_to_sibling_signoffs",
        ),
    ),
    (
        "jira omits numeric parent identities in earlier conflict receipts",
        "trackers/jira.py",
        "legacy.setdefault(key, set()).add(ident)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_replaying_an_older_child_conflict_transfers_its_candidate_before_detachment",
        ),
    ),
    (
        "jira drops the original holder if the child recheck is unreadable",
        "trackers/jira.py",
        "alternatives.update((parent, ident) for ident in self.possible_holders(parent))",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_unreadable_recheck_keeps_the_holder_from_before_the_lookup",
        ),
    ),
    (
        "jira discards the numeric parent on a disputed child recheck",
        "trackers/jira.py",
        "self.pending.append(\n                                KeyHolder(above, above_id, self.holder_generation(above))\n                            )",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_disputed_childs_direct_parent_id_still_holds_its_sibling",
        ),
    ),
    (
        "jira ranks overlapping parent observations by arrival order",
        "trackers/jira.py",
        "possible = {\n            other for other in self.possible_holders(key) if start is None or holders[other] > start\n        }",
        "possible = set()",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_overlapping_parent_lookups_keep_both_holders_for_a_later_dispute",
        ),
    ),
    (
        "jira forgets intervening holders after a failed lookup",
        "trackers/jira.py",
        "parent if inferred_parent or not parent_id else None",
        "parent if inferred_parent else None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_failed_lookup_retains_an_intervening_holder_seen_by_another_reader",
        ),
    ),
    (
        "jira treats historic arrival order as verified holder order",
        "trackers/jira.py",
        'peers = row.get("concurrentHolders", self.key_holders)',
        'peers = row.get("concurrentHolders", {})',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_the_first_close_joins_a_previous_journals_sibling_and_unresolved_signoff",
        ),
    ),
    (
        "jira restores older signoff candidates only after a journal write",
        "trackers/jira.py",
        "self.extend_unresolved_parents(former_holders)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_the_first_close_joins_a_previous_journals_sibling_and_unresolved_signoff",
        ),
    ),
    (
        "jira ignores the parent ID reported directly on a sibling",
        "trackers/jira.py",
        "direct.append(KeyHolder(parent, parent_id, self.holder_generation(parent)))",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_siblings_exact_parent_id_holds_an_unreadable_signoff_after_rename",
        ),
    ),
    (
        "jira discards the holder lookup when its child is disputed",
        "trackers/jira.py",
        "holders = [observation]",
        "holders = []",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_parent_lookup_survives_the_dispute_on_the_child_that_requested_it",
        ),
    ),
    (
        "jira lets a rejected child revision publish a parent key holder",
        "trackers/jira.py",
        "                            holders = []\n                        else:\n",
        "                            holders = list(observation.direct_holders)\n                        else:\n",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_rejected_older_child_cannot_publish_a_new_holder_of_its_parent_key",
        ),
    ),
    (
        "jira dates a confirmed attachment from the first child response",
        "trackers/jira.py",
        'updated = again["fields"].get("updated")',
        'updated = issue["fields"].get("updated")',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_delayed_detach_cannot_overrule_the_child_read_confirming_reattachment",
        ),
    ),
    (
        "jira trusts a legacy attachment time of unknown origin",
        "trackers/jira.py",
        'dated = not row["observedParent"] or row.get("parentTimeVerified")',
        "dated = True",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_delayed_detach_cannot_overrule_the_child_read_confirming_reattachment",
        ),
    ),
    (
        "jira forgets the known holder of a disputed secondary key",
        "trackers/jira.py",
        "alternatives.update(\n                                (above, ident) for ident in self.possible_holders(above)\n                            )\n                            alternatives.add((above, self.issue_ids.get(above)))",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_disputed_key_only_parent_keeps_its_previously_observed_holder",
        ),
    ),
    (
        "jira accepts matching parent lookups despite an intervening holder",
        "trackers/jira.py",
        "reading = snapshot.check_holders(observed)",
        "reading = observed",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_verified_intervening_holder_survives_the_keys_return_to_its_first_holder",
        ),
    ),
    (
        "jira timestamps a conflict from the first child read",
        "trackers/jira.py",
        "if reading.parent and not reading.parent_id:\n            reading = reading._replace(updated=None)",
        "if False:\n            reading = reading._replace(updated=None)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_disputed_child_recheck_cannot_be_dated_from_its_first_read",
        ),
    ),
    (
        "jira trusts a previous writers timestamp on a disputed parent",
        "trackers/jira.py",
        "ident not in self.conflicts",
        "True",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_delayed_detach_cannot_overrule_the_child_read_confirming_reattachment",
        ),
    ),
    (
        "jira reuses the parent ID from before the child recheck",
        "trackers/jira.py",
        "last_id = self.read_holder(parent)",
        "last_id = candidate",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_parent_key_reuse_during_the_child_recheck_holds_both_native_ids",
        ),
    ),
    (
        "jira discards direct parent IDs with inferred ones",
        "trackers/jira.py",
        "and r.inferred_parent and r.parent in changed",
        "and r.parent in changed",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_failed_batch_anchor_preserves_the_id_on_an_exact_child_record",
        ),
    ),
    (
        "jira binds the parent key without rereading the child",
        "trackers/jira.py",
        "parent_projection(requested_child)",
        "issue",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_key_transfer_during_parent_verification_keeps_the_real_parent_held",
        ),
    ),
    (
        "jira forgets a possible parents verified identity",
        "trackers/jira.py",
        "direct = [KeyHolder(current, issue_id, self.holder_generation(current))]",
        "direct = []",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_later_verified_parent_keeps_an_unresolved_child_through_rename",
        ),
    ),
    (
        "jira trusts a regained spelling across a receipt gap",
        "trackers/jira.py",
        "if hold and archived_parent is not None and not live_covers:",
        "if hold and archived_parent is not None and not live_covers and issue['key'] != old:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_archive_before_a_key_was_lost_and_regained_cannot_bind_the_receipt",
        ),
    ),
    (
        "jira defers the displaced child until the next close",
        "trackers/jira.py",
        "pending_children.append(disputed)",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_first_close_resolves_the_disputed_child_when_its_key_is_reused",
        ),
    ),
    (
        "jira looks up the shared parent for each child",
        "trackers/jira.py",
        "if key not in self.batch_parent_ids:",
        "if True:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_listing_many_children_verifies_each_parent_a_bounded_number_of_times",
        ),
    ),
    (
        "jira keeps a shared parent ID after the listing detects reassignment",
        "trackers/jira.py",
        "if first_id is not None and (last_id := self.read_holder(key)) != first_id:",
        "if False:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_shared_parent_lookup_must_still_match_when_the_listing_finishes",
        ),
    ),
    (
        "jira binds a key-only parent to its cached occupant",
        "trackers/jira.py",
        "self.lookup_parent_id(parent) if checked_parent is None",
        "self.issue_ids.get(parent) if checked_parent is None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_key_only_parent_is_bound_to_its_current_occupant",
        ),
    ),
    (
        "jira promotes an unresolved parent to a confirmed identity on compaction",
        "trackers/jira.py",
        '"parentId": self.parent_ids.get(ident),',
        '"parentId": self.parent_ids.get(ident) or self.issue_ids.get(parent or ""),',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_unverifiable_parent_key_keeps_an_unresolved_hold",
        ),
    ),
    (
        "jira accepts a live key that already differed at the receipt",
        "trackers/jira.py",
        "updated.timestamp() <= binding.observed_at",
        "False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_live_key_change_before_the_receipt_refutes_an_older_export",
        ),
    ),
    (
        "jira omits the disputed child when its old key is occupied",
        "trackers/jira.py",
        "lookups.append((original, ident))",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_first_listing_resolves_both_occupants_of_a_disputed_child_key",
        ),
    ),
    (
        "jira drops disputed native parent identities",
        "trackers/jira.py",
        "refs.update((key, ident))",
        "refs.add(key)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_disputed_parent_keeps_its_signoff_after_rename_and_key_reuse",
        ),
    ),
    (
        "jira skips the numeric read for a disputed child",
        "trackers/jira.py",
        "ident = observations.disputed_id(current)",
        "ident = None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_disputed_child_is_recovered_by_its_own_numeric_id",
        ),
    ),
    (
        "jira accepts a different issue in a numeric child lookup",
        "trackers/jira.py",
        '(by_id and issue.get("id") != requested)',
        "False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_disputed_child_is_recovered_by_its_own_numeric_id",
        ),
    ),
    (
        "jira treats a capped expanded history as complete",
        "trackers/jira.py",
        "or len(histories) == 100",
        "or False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_partial_export_cannot_prove_an_omitted_key_transfer",
        ),
    ),
    (
        "jira authenticates a receipt at a cut changelog timestamp",
        "trackers/jira.py",
        "max(times) <= observed_at",
        "max(times) < observed_at",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_partial_export_cannot_prove_an_omitted_key_transfer",
        ),
    ),
    (
        "jira discards a conflicting exact parent before the listing retry",
        "trackers/jira.py",
        "self.conflicts.setdefault(reading.issue_id, set()).update(\n                    (known[1:3], target[1:3]), reading.alternatives\n                )",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_parent_conflict_survives_an_unreadable_listing_retry",
        ),
    ),
    (
        "jira dates an undated parent projection from an overlapping show",
        "trackers/jira.py",
        "if reading.updated and (not overlapping or version is not None):",
        "if reading.updated:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_overlapping_show_cannot_date_a_newer_parent_projection",
        ),
    ),
    (
        "jira ignores an exported key change after the receipt",
        "trackers/jira.py",
        "history_through = check_historical_key(changelog, old, binding.observed_at)",
        "history_through = None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_recovery_export_must_have_held_the_key_on_the_receipt_date",
        ),
    ),
    (
        "jira drops a confirming read at the same revision",
        "trackers/jira.py",
        "\n        self.generations[reading.issue_id] = known[4] + 1",
        "\n        if self.state(reading.issue_id)[:4] != known[:4]:\n            self.generations[reading.issue_id] = known[4] + 1",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_confirming_the_same_parent_fences_a_delayed_move",
        ),
    ),
    (
        "jira dates a legacy observation from the latest compaction",
        "trackers/jira.py",
        '"receiptAt": hold.observed_at,',
        '"receiptAt": now,',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_recovery_rejects_an_issue_created_after_the_original_receipt",
        ),
    ),
    (
        "jira ignores an impossible creation date in an export",
        "trackers/jira.py",
        'created_values = (archived_created, issue["fields"].get("created"))',
        'created_values = (None, issue["fields"].get("created"))',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_recovery_rejects_an_issue_created_after_the_original_receipt",
        ),
    ),
    (
        "jira skips the live read on a recovered binding",
        "trackers/jira.py",
        "elif previous and hold is None:\n        binding = previous",
        "elif previous and hold is None:\n        return",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_recovering_an_existing_binding_refreshes_the_original_by_id",
        ),
    ),
    (
        "jira assigns a current occupant to an unknown historical parent",
        "trackers/jira.py",
        '"parentId": hold.parent_id,',
        '"parentId": hold.parent_id or self.issue_ids.get(hold.parent),',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_recovery_preserves_an_unknown_historical_parent_identity",
        ),
    ),
    (
        "jira discards who confirmed a historical parent binding",
        "trackers/jira.py",
        '"parentRecoveries": [recovered[k]._asdict() for k in sorted(recovered)],',
        '"parentRecoveries": [],',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_operator_can_bind_a_one_key_receipt_to_its_original_numeric_id",
        ),
    ),
    (
        "jira treats a compaction date as proof of the original receipt time",
        "trackers/jira.py",
        'row.get("receiptAt"),',
        'row.get("receiptAt", row["at"]),',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_older_compaction_requires_audited_recovery_and_preserves_its_time_bound",
        ),
    ),
    (
        "jira carries a previous timestamp onto a moved unversioned relationship",
        "trackers/jira.py",
        "else:\n            self.revisions.pop(reading.issue_id, None)",
        "else:\n            pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_delayed_show_cannot_overrule_an_unversioned_parent_projection",
        ),
    ),
    (
        "jira reloads a parent listings journal after its parent read",
        "trackers/jira.py",
        "        parent_issue = fetch(parent) or {}",
        "        parent_issue = fetch(parent) or {}\n        observations = ObservedParents(checkout)\n        written_lately(checkout, observations=observations)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_listing_takes_its_comparison_state_before_reading_the_parent",
        ),
    ),
    (
        "jira holds a different native issue that acquired a parents old key",
        "trackers/jira.py",
        "return ident if self.issue_ids.get(key, ident) != ident else key",
        "return key",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_reused_parent_key_does_not_inherit_an_unreadable_child",
        ),
    ),
    (
        "jira recovers operator-confirmed work by its reused key",
        "trackers/jira.py",
        'issue = read_issue(ident)\n    if not issue or issue.get("id") != ident:',
        'issue = read_issue(old if archived_parent is None else ident)\n    if not issue or issue.get("id") != ident:',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_operator_can_bind_a_one_key_receipt_to_its_original_numeric_id",
        ),
    ),
    (
        "jira retains an authenticated one-key legacy hold indefinitely",
        "trackers/jira.py",
        "del self.legacy[(old,)]",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_one_name_legacy_receipt_recovers_the_original_child",
        ),
    ),
    (
        "jira recovers a historical hold with the wrong live identity",
        "trackers/jira.py",
        'if not issue or issue.get("id") != ident:',
        "if not issue:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_one_name_legacy_receipt_recovers_the_original_child",
        ),
    ),
    (
        "jira forgets the first signoff verified during close",
        "trackers/jira.py",
        "observations.retain(requested, issue, first=True)",
        "observations.retain(requested, issue)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_close_keeps_the_child_it_first_confirmed_without_a_journal",
        ),
    ),
    (
        "jira forgets the first signoff verified during a run read",
        "trackers/jira.py",
        "lookups[requested] = native_child(\n                        requested, observations, visible_only=requested.isdecimal()\n                    )",
        "lookups[requested] = (lambda issue: (requested, projected_parent(issue)[1], issue) if issue else (requested, None, None))(fetch(requested))",
        ("test_jira.py", "JiraFormulaChoices.test_run_read_keeps_the_signoff_it_first_verified"),
    ),
    (
        "jira compares the recorded parent by spelling alone",
        "trackers/jira.py",
        "        if ident in self.current_by_id:\n            return self.current_by_id[ident]\n",
        "        if ident in self.current_by_id:\n            return key\n",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_renamed_parent_stays_held_by_its_unreadable_child",
        ),
    ),
    (
        "jira applies an older overlapping parent observation unconditionally",
        "trackers/jira.py",
        "snapshot.apply(reading)",
        "snapshot.restore(reading.key, reading.parent, (reading.former,) if reading.former else (), reading.issue_id)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_delayed_show_cannot_replace_a_newer_jira_parent_revision",
        ),
    ),
    (
        "jira trusts a single occupant of a key-only signoff",
        "trackers/jira.py",
        "if len(set(ids)) == len(ids):",
        "if not ids:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_one_readable_occupant_cannot_settle_a_key_only_signoff",
        ),
    ),
    (
        "jira omits a potential member when the identity read fails",
        "trackers/jira.py",
        "issue = found[key] if key in found else member_parent(key)",
        "try:\n                issue = found[key] if key in found else member_parent(key)\n            except JiraError as error:\n                if error.status == 503:\n                    continue\n                raise",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_search_alone_cannot_exempt_a_failed_exact_membership_read",
        ),
    ),
    (
        "jira replaces the parent journal separately for each observation",
        "trackers/jira.py",
        'with observations.batch(share_parent_reads=True):\n        if not supplied and parent_issue.get("id"):',
        'with contextlib.nullcontext():\n        if not supplied and parent_issue.get("id"):',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_cold_parent_listing_commits_five_hundred_observations_together",
        ),
    ),
    (
        "jira forgets a same-key parent move",
        "trackers/jira.py",
        "before = self.state(issue_id)",
        "before = self.state(issue_id)\n        if before[0] == current and before[1] != parent and not former:\n            return",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_parent_listing_keeps_the_exact_move_of_a_known_current_key",
        ),
    ),
    (
        "jira only remembers parent changes after a rename",
        "trackers/jira.py",
        "if not isinstance(issue_id, str) or not issue_id:",
        "if not former and current not in self.issue_ids:\n            return\n        if not isinstance(issue_id, str) or not issue_id:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_parent_listing_keeps_an_exact_move_before_the_first_rename",
        ),
    ),
    (
        "jira discards the last full parent read",
        "trackers/jira.py",
        "            current, confirmed_parent, issue = native_child(key, observations, visible_only=True)",
        "            issue = listed_issue(key, project, visible_only=True)\n            current, confirmed_parent = projected_parent(issue) if issue else (key, None)\n            if confirmed_parent != parent:\n                continue",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_parent_listing_retains_a_move_seen_only_in_its_full_issue_read",
        ),
    ),
    (
        "jira reattaches a verified detached child from search",
        "trackers/jira.py",
        "if key in observations.parents:\n                        possible",
        "if observed_parent is not None:\n                        possible",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_verified_detachment_survives_unreadable_keys_and_stale_parent_search",
        ),
    ),
    (
        "jira forgets a rename of a previously retained current key",
        "trackers/jira.py",
        "        if not (\n            first\n",
        "        if issue_id in self.current_by_id and self.current_by_id[issue_id] != current and list(self.issue_ids.values()).count(issue_id) > 1:\n            return\n        if not (\n            first\n",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_oldest_key_uses_the_last_renames_verified_parent",
        ),
    ),
    (
        "jira filters standalone children only under their old keys",
        "trackers/jira.py",
        "and observations.member_runs[issue_id] != run",
        "and not any(old != key and i == issue_id for old, i in observations.issue_ids.items())\n            and observations.member_runs[issue_id] != run",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_run_filter_applies_nonmembership_to_a_renamed_standalone_child",
        ),
    ),
    (
        "jira omits the first exact parent in a fresh home",
        "trackers/jira.py",
        "            first\n            or former",
        "            False\n            or former",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_fresh_reader_keeps_the_first_parent_and_observes_the_next",
        ),
    ),
    (
        "jira shows the item without saving its observed parent",
        "trackers/jira.py",
        "        before = self.state(issue_id)",
        '        if requested == current and current in self.parents and issue["fields"].get("updated"):\n            return\n        before = self.state(issue_id)',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_showing_the_signoff_itself_retains_its_new_required_parent",
        ),
    ),
    (
        "jira transfers a signoffs parent to the occupant of its old key",
        "trackers/jira.py",
        "                self.aliases.pop(key, None)\n                self.issue_ids[key] = issue_id",
        "                if other and other != issue_id and self.current_by_id[other] != key:\n                    self.parents.pop(self.current_by_id[other], None)\n                self.aliases.pop(key, None)\n                self.issue_ids[key] = issue_id",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_reused_key_keeps_the_two_native_issues_and_parents_separate",
        ),
    ),
    (
        "jira drops a child renamed during final hydration",
        "trackers/jira.py",
        "if confirmed_parent != parent:\n",
        "if current != key or confirmed_parent != parent:\n",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_rename_in_the_final_child_get_is_confirmed_and_listed_once",
        ),
    ),
    (
        "jira skips an unresolved receipt before the first filtered listing",
        "trackers/jira.py",
        "current_parents(candidates, observations)",
        "current_parents(candidates - {key for key, owner in child_runs.items() if owner != run} - {key for key in candidates if any(row['key'] == key and observations.member_runs.get(row.get('id')) != run for row in rows)}, observations)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_first_filtered_listing_resolves_a_nonmember_receipt_before_hydration",
        ),
    ),
    (
        "jira transfers nonmembership to a new occupant of an old key",
        "trackers/jira.py",
        "issue_id = observations.issue_ids.get(key)\n            if outside_run",
        "issue_id = next((row.get('id') for row in rows if row['key'] == key), None) or observations.issue_ids.get(key)\n            if outside_run",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_reused_nonmember_key_does_not_hide_its_new_occupants_membership",
        ),
    ),
    (
        "jira certifies historical aliases while reading only their current key",
        "trackers/jira.py",
        "if current in self.issue_ids and key not in self.issue_ids",
        "if False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_showing_a_current_key_cannot_certify_a_legacy_alias_it_did_not_read",
        ),
    ),
    (
        "jira reports a renamed native blocker under its former key",
        "trackers/jira.py",
        "found[ident] = now",
        "found[ident] = dict(now, id=k)",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_parent_close_uses_the_current_key_and_status_of_a_renamed_child",
        ),
    ),
    (
        "jira discards a known journal run while filtering children",
        "trackers/jira.py",
        'observations.member_runs.setdefault(e["issueId"], e["run"])',
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_filtered_parent_uses_the_journals_run_when_search_omits_it",
        ),
    ),
    (
        "jira hydrates known foreign children of a filtered parent",
        "trackers/jira.py",
        "and observations.member_runs[issue_id] != run",
        "and False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_filtered_parent_does_not_hydrate_a_known_foreign_child",
        ),
    ),
    (
        "jira ignores the run owner when verifying a released guard",
        "trackers/jira.py",
        'if root_meta.get("whole") and key == root_meta.get("guard"):',
        "if False:",
        ("test_jira.py", "APourUnderJiraCutShort.test_a_whole_pours_guard_deleted_holds_nothing"),
    ),
    (
        "jira skips the recorded role of an unreadable inactive member",
        "trackers/jira.py",
        "if isinstance(recorded_role, dict):",
        "if False:",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_missing_inactive_foreign_step_does_not_break_a_consumers_public_read",
        ),
    ),
    (
        "jira blames the orphan itself when repeating a close",
        "trackers/jira.py",
        "owner in (None, ident)",
        "owner is None",
        ("test_jira.py", "JiraFormulaChoices.test_an_ordinary_orphan_stays_open"),
    ),
    (
        "jira rejects a bulk result for a renamed issue",
        "trackers/jira.py",
        "if key in found and found[key] != row:",
        "if key not in batch or (key in found and found[key] != row):",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_bulk_lookup_returning_a_current_key_does_not_block_an_unrelated_close",
        ),
    ),
    (
        "jira loads the full issue for a parent-only fallback",
        "trackers/jira.py",
        'issue: dict[str, Any] = call("GET", of(key), query={"fields": "parent"})',
        'issue: dict[str, Any] = call("GET", of(key), query={"fields": FIELDS, "properties": "*all"})',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_bulk_refusal_only_requests_parent_on_a_discovery_sibling",
        ),
    ),
    (
        "beads advertises choice pours without validating its writer",
        "dotdiw",
        '"choices": checked and TRACKERS["beads"]["info"].get("choices", False),',
        '"choices": TRACKERS["beads"]["info"].get("choices", False),',
        (
            "test_dotdiw.py",
            "TheBeadsAdapter.test_choice_pours_without_checked_writer_refuse_before_allocation",
        ),
    ),
    (
        "jira skips sibling discovery on a directly closed step",
        "trackers/jira.py",
        'or (top_record.get("step") and not top_record.get("calls"))',
        "or False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_direct_close_finds_a_signoff_still_indexed_on_an_ordinary_sibling",
        ),
    ),
    (
        "jira trusts the old parent index for an unconditional direct step",
        "trackers/jira.py",
        "inventory.discover_parents(tops[owner])",
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_unconditional_direct_step_checks_other_parents_in_its_run",
        ),
    ),
    (
        "jira ignores a key-only move receipt when authenticating the inactive child's run",
        "trackers/jira.py",
        "row = bulk_parents([self.key], observations).get(self.key)",
        "row = None",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_old_receipt_finds_the_role_of_a_later_step_in_an_excluded_call",
        ),
    ),
    (
        "jira omits alternative parent keys for a directly required step",
        "trackers/jira.py",
        "        self.native_scopes.add(scope)",
        "        return",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_direct_upstream_step_discovers_a_signoff_indexed_on_its_alternative",
        ),
    ),
    (
        "jira skips move receipts on discovery-only siblings",
        "trackers/jira.py",
        "for child in destination_child_hints(parent):",
        "for child in ():",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_downstream_discovers_a_receipt_held_only_by_the_excluded_branch",
        ),
    ),
    (
        "jira assumes every native parent belongs to the consumer graph",
        "trackers/jira.py",
        'if parent in records and records[parent].get("run") == run:',
        'if records[parent].get("run") == run:',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_signoff_that_stays_on_an_excluded_upstream_step_leaves_the_consumer_ready",
        ),
    ),
    (
        "jira requires a child read after a definitive move refusal",
        "trackers/jira.py",
        'if move.get("phase") == "prepared":\n        # No native move',
        'if move.get("phase") == "prepared" and held(child):\n        # No native move',
        (
            "test_jira.py",
            "JiraFormulaChoices.test_definitive_parent_refusal_releases_a_child_that_cannot_be_read_back",
        ),
    ),
    (
        "jira counts a hidden excluded child against the standalone destination",
        "trackers/jira.py",
        "return choice_inactive(role, records, bases=bases)",
        "return False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_unreadable_excluded_step_uses_its_own_run_under_a_standalone_parent",
        ),
    ),
    (
        "beads reports an excluded child in place of its native spawner",
        "dotdiw",
        '"blockedBy": native_holds,',
        '"blockedBy": [i for i, o in before.items() if o.get("parent") == ident],',
        (
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_a_native_wait_names_the_spawner_in_the_record_and_at_the_terminal",
        ),
    ),
    (
        "beads uses the pre-batch dependency after its prerequisite has closed",
        "dotdiw",
        "return beads_native_blockers(ident, records, root) or []",
        'return beads_native_blockers(ident, records, root) or [n for n in records[ident].get("needs", []) if n in completed]',
        (
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_an_ordered_batch_recognizes_a_prerequisite_it_just_closed",
        ),
    ),
    (
        "beads forces a target pinned after the forwarded blockers read",
        "dotdiw",
        "                if shared_reason is not None:",
        '                command = command[:-2] + ["--force"] + command[-2:]\n                if shared_reason is not None:',
        (
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_a_pin_added_after_forwarded_close_admission_is_preserved",
        ),
    ),
    (
        "beads omits a waits-for spawner from the refusal",
        "dotdiw",
        "            for n in blockers\n            if not (",
        "            for n in ()\n            if not (",
        (
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_a_native_wait_names_the_spawner_in_the_record_and_at_the_terminal",
        ),
    ),
    (
        "beads abandons independent batch targets after a refusal",
        "dotdiw",
        "failed = failed or code\n                else:",
        "failed = failed or code\n                    break\n                else:",
        (
            "test_dotdiw.py",
            "TheClaimCommand.test_the_cli_fallback_continues_after_a_native_close_refusal",
        ),
    ),
    (
        "beads extends an implicit force to every target after the first",
        "dotdiw",
        "                target = command[-1]\n                holds = close_blockers",
        '                target = command[-1]\n                if target != batch[0][-1]:\n                    command = command[:-2] + ["--force"] + command[-2:]\n                holds = close_blockers',
        (
            "test_dotdiw.py",
            "TheClaimCommand.test_the_cli_fallback_never_forces_a_later_batch_target",
        ),
    ),
    (
        "jira drops excluded upstream parents from signoff discovery",
        "trackers/jira.py",
        "                inventory.native_parents.keys()\n",
        "                set()\n",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_downstream_checks_a_signoff_indexed_under_an_excluded_upstream_step",
        ),
    ),
    (
        "jira forgets a submitted move when its acknowledgement is unavailable",
        "trackers/jira.py",
        'bool(receipt.get("submitted"))',
        "False",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_unpublished_parent_acknowledgement_holds_the_destination",
        ),
    ),
    (
        "jira allows delayed confirmation of a retired parent ticket",
        "trackers/jira.py",
        'call("PUT", of(old_parent, "properties", PARENT_CANCELLED + ticket), True)',
        "pass",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_late_parent_receipt_cannot_restore_a_superseded_move",
        ),
    ),
    (
        "jira ignores the owning choice of a standalone native child",
        "trackers/jira.py",
        '        return owner_issue.get("id") == owner.issue_id and choice_inactive(\n'
        "            dict(child, run=owner.key), records\n"
        "        )\n",
        "        return False\n",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_foreign_excluded_child_does_not_hold_a_standalone_parent",
        ),
    ),
    (
        "jira ready uses close admission for an independent prerequisite",
        "trackers/jira.py",
        "item, every, calls=calls, check_edges=True, ready=True, attachment=attachment",
        "item, every, calls=calls, check_edges=True, attachment=attachment",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_consumer_does_not_remove_an_independent_parent_from_ready",
        ),
    ),
    (
        "jira misses a child indexed under the other branch",
        "trackers/jira.py",
        "discover = frontier | siblings if not visited else frontier",
        "discover = frontier",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_a_native_move_across_choice_branches_uses_the_exact_parent",
        ),
    ),
    (
        "jira postpones the acknowledged destination until readback",
        "trackers/jira.py",
        "                if parent_uncertain:\n                    acknowledge_parent()",
        "                if False:\n                    acknowledge_parent()",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_an_acknowledged_parent_move_holds_while_its_readback_is_unavailable",
        ),
    ),
    (
        "jira shows only indexed native children on a plain task",
        "trackers/jira.py",
        "candidates = set(child_runs)",
        "candidates = set()",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_standalone_parent_reads_and_close_follow_the_destination_receipt",
        ),
    ),
    (
        "jira skips destination receipts during standalone closure",
        "trackers/jira.py",
        "    for receipt in parent_receipts(parent_issue):",
        "    for receipt in ():",
        (
            "test_jira.py",
            "JiraFormulaChoices.test_standalone_parent_reads_and_close_follow_the_destination_receipt",
        ),
    ),
    (
        "beads accepts a completed member without rechecking its work",
        "dotdiw",
        "    if ident in before or run_work or native_exception:",
        "    if ident in before:",
        (
            "test_dotdiw.py",
            "TheBeadsAdapter.test_the_close_fallback_rechecks_signoffs_on_an_already_closed_step",
        ),
    ),
    (
        "beads disables native checks after reading an empty blocker list",
        "dotdiw",
        "            native_holds = beads_native_blockers(ident, every, root)",
        '            native_holds = beads_native_blockers(ident, every, root)\n            if native_holds == []:\n                argv.append("--force")',
        (
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_a_native_wait_added_after_admission_still_blocks_the_close",
        ),
    ),
    (
        "local removes a ready independent parent after its first choice",
        "dotdiw",
        "closing_choice_blocker(i, every, calls=calls, check_edges=True, ready=True)",
        "closing_choice_blocker(i, every, calls=calls, check_edges=True)",
        (
            "test_dotdiw.py",
            "FormulaChoices.test_an_independent_native_parent_stays_ready_after_the_first_choice_pour",
        ),
    ),
    (
        "jira ignores native children recorded at a move destination",
        "trackers/jira.py",
        "            for move in parent_receipts(destination):",
        "            for move in ():",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_signoff_moved_in_from_outside_a_run_holds_its_new_parent",
        ],
    ),
    (
        "local stops at a closed intermediate step",
        "dotdiw",
        '"JOIN descendants AS ancestor ON " + relation + ") "',
        "\"JOIN descendants AS ancestor ON ancestor.id != '' AND (\" + relation + \") WHERE items.status != 'closed') \"",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_a_closed_required_step_keeps_its_open_native_signoff",
        ],
    ),
    (
        "beads drops all supplementary native child edges",
        "dotdiw",
        "        children = native_children_by_parent(context.values())",
        "        children = {}",
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_a_closed_required_step_keeps_its_open_native_signoff",
        ],
    ),
    (
        "beads skips native children during scoped run reads",
        "dotdiw",
        "        children = native_children_by_parent(context.values())",
        "        children = {} if run else native_children_by_parent(context.values())",
        [
            "test_dotdiw.py",
            "BeadsFormulaChoices.test_an_ordinary_claim_compares_native_children_in_the_run_etag",
        ],
    ),
    (
        "local omits supplementary native child ids from the run tag",
        "dotdiw",
        "            children = native_children_by_parent(dict(row) for row in edges)",
        "            children = {}",
        [
            "test_dotdiw.py",
            "FormulaChoices.test_an_ordinary_claim_compares_native_children_in_the_run_etag",
        ],
    ),
    (
        "jira requires inactive native children under ordinary parents",
        "trackers/jira.py",
        '        if c["id"] in out or excluded(c):',
        '        if c["id"] in out or (every.get(key, {}).get("choice") and excluded(c)):',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_foreign_inactive_child_does_not_hold_an_ordinary_run",
        ],
    ),
    (
        "jira ready skips the completed members of an ordinary root",
        "trackers/jira.py",
        'item.get("kind") == "root"\n        or item.get("choice")\n        or item.get("ownsRun")',
        'item.get("choice")\n        or item.get("ownsRun")',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_closed_required_step_keeps_its_open_native_signoff",
        ],
    ),
    (
        "jira signs only the eligible parents of a choice run",
        "trackers/jira.py",
        "            for parent in siblings.intersection(observed_children):",
        "            for parent in ():",
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_choice_run_etag_covers_children_of_its_inactive_steps",
        ],
    ),
    (
        "jira forgets the confirmed parent of a recent native create",
        "trackers/jira.py",
        '        entry["nativeParent"] = parent\n',
        '        entry["nativeParent"] = None\n',
        [
            "test_jira.py",
            "JiraFormulaChoices.test_a_recent_native_child_holds_close_when_both_reads_hide_it",
        ],
    ),
    (
        "jira takes an open child no lookup reads for closed",
        "trackers/jira.py",
        "        if read_child and fresh is None and expected:\n",
        "        if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_a_search_has_open_and_no_lookup_reads_holds_its_parents_close",
        ],
    ),
    (
        "jira closes a root in the wake past an open step no lookup reads",
        "trackers/jira.py",
        '                if root["status"] == "closed" or blockers(\n                    checkout,\n                    project,\n                    root["id"],\n                    root,\n                    issue,\n                    True,\n                    choice_run=bool(\n                        ((issue.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")\n                    ),\n                ):\n',
        '                if root["status"] == "closed" or any(fetch(blocked) is not None for blocked in blockers(\n                    checkout,\n                    project,\n                    root["id"],\n                    root,\n                    issue,\n                    True,\n                    choice_run=bool(\n                        ((issue.get("properties") or {}).get(PROPERTY) or {}).get("choicesInRun")\n                    ),\n                )):\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_step_a_search_has_open_and_no_lookup_reads_keeps_its_root_open",
        ],
    ),
    (
        "jira's ready reads a search as it has what was written a moment ago",
        "trackers/jira.py",
        "        rows = as_they_stand(checkout, project, found, visible_only=True)",
        "        rows = found",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_ready_reads_what_was_written_a_moment_ago_as_show_does",
        ],
    ),
    (
        "jira's ready gives last what it read by key",
        "trackers/jira.py",
        '        items.sort(key=lambda i: (i["createdAt"] or "", i["id"]))\n    except JiraError as e:',
        "        pass\n    except JiraError as e:",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_ready_reads_what_was_written_a_moment_ago_as_show_does",
        ],
    ),
    (
        "jira's show gives the children as a search has them",
        "trackers/jira.py",
        "for key, hints in recent.items()\n        if parent in hints",
        "for key, hints in {}.items()\n        if parent in hints",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_show_gives_the_children_a_listing_under_the_issue_gives_though_a_search_lags",
        ],
    ),
    (
        "jira's show gives last the children it read by key",
        "trackers/jira.py",
        '        children.sort(key=lambda c: (c["createdAt"] or "", c["id"]))\n',
        '        children.sort(key=lambda c: (c["createdAt"] or "", c["id"]), reverse=True)\n',
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_show_gives_the_children_a_listing_under_the_issue_gives_though_a_search_lags",
        ],
    ),
    (
        "jira's cycle check follows a child taken from under it a moment ago",
        "trackers/jira.py",
        '        if (\n            unsure\n            and now is not None\n            and via\n            not in (\n                now.get("parent"),\n                now.get("run"),\n                now.get("within"),\n            )\n        ):\n',
        "        if False:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_taken_from_under_an_issue_a_moment_ago_closes_no_cycle_through_it",
        ],
    ),
    (
        "jira's cycle check reaches a child written of late unread",
        "trackers/jira.py",
        "        if key == target and not unsure:\n",
        "        if key == target:\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_taken_from_under_an_issue_a_moment_ago_closes_no_cycle_through_it",
        ],
    ),
    (
        "jira accepts stale search membership without an exact parent check",
        "trackers/jira.py",
        "        unsure = via is not None",
        "        unsure = False",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_a_child_taken_from_under_an_issue_a_moment_ago_closes_no_cycle_through_it",
        ],
    ),
    (
        "a calling step that declares a claim is poured",
        "dotdiw",
        '        if s.get("claim"):\n            return [], (\n                "call-with-claim",\n',
        '        if False:\n            return [], (\n                "call-with-claim",\n',
        [
            "test_dotdiw.py",
            "AStepThatCallsAFormula.test_a_calling_step_that_declares_a_claim_pours_nothing",
        ],
    ),
    (
        "a call that names no formula is poured",
        "dotdiw",
        '        if r["status"] != "completed" or not r.get("formula"):\n',
        "        if False:\n",
        ["test_dotdiw.py", "AStepThatCallsAFormula.test_a_reference_to_no_formula_pours_nothing"],
    ),
    (
        "calls that go round are poured",
        "dotdiw",
        "        if reached in seen:\n",
        "        if False:\n",
        ["test_dotdiw.py", "AStepThatCallsAFormula.test_a_formula_that_calls_itself_pours_nothing"],
    ),
    (
        "a called formula's needs are not read before the pour",
        "dotdiw",
        '            steps_in_order(list(body["steps"]))\n',
        "            pass\n",
        [
            "test_dotdiw.py",
            "AStepThatCallsAFormula.test_a_called_formula_whose_needs_name_no_step_pours_nothing",
        ],
    ),
    (
        "a pour that calls a formula is asked of a tracker that does not pour calls",
        "dotdiw",
        '        if not info.get("nests"):\n',
        "        if False:\n",
        [
            "test_dotdiw.py",
            "APourThatCallsInProcess.test_a_tracker_that_does_not_pour_calls_is_asked_nothing",
        ],
    ),
    (
        "a call's steps wait on nothing its calling step needs",
        "dotdiw",
        "            if within is not None and not needs:\n                needs = list(gate)\n",
        "            pass\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_a_calling_steps_needs_hold_back_its_call_at_any_depth",
        ],
    ),
    (
        "a call within a call waits on nothing that holds back the call it stands within",
        "dotdiw",
        "                    key,\n                    needs,\n                )\n",
        "                    key,\n                    [],\n                )\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_a_calling_steps_needs_hold_back_its_call_at_any_depth",
        ],
    ),
    (
        "a call's values fill the run's own means",
        "dotdiw",
        '            found.setdefault(within, {}).setdefault(kid["step"], {})[kid["id"]] = own\n',
        '            found.setdefault(within, {}).setdefault(kid["step"], {})[kid["id"]] = own\n            found.setdefault(None, {}).setdefault(kid["step"], {})[kid["id"]] = own\n',
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_two_calls_of_one_formula_keep_their_claims_and_means_apart",
        ],
    ),
    (
        "two calls of one formula fill each other's means",
        "dotdiw",
        "        by_step = found.get(within, {})\n",
        "        by_step = {k: v for f in found.values() for k, v in f.items()}\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_two_calls_of_one_formula_keep_their_claims_and_means_apart",
        ],
    ),
    (
        "a claimed step a call poured names no call",
        "dotdiw",
        '            if within is not None:\n                c["within"] = within\n',
        "            pass\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_two_calls_of_one_formula_keep_their_claims_and_means_apart",
        ],
    ),
    (
        "the local tracker keeps no calling step on a step poured within it",
        "dotdiw",
        '                            ids[str(s["within"])] if s.get("within") else None,\n',
        "                            None,\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_three_levels_are_one_run_and_close_up_to_the_root",
        ],
    ),
    (
        "under the local tracker a calling step does not need what is poured within it",
        "dotdiw",
        '                        (ids[str(s["within"])], ident),\n',
        "                        (ident, ident),\n",
        ["test_dotdiw.py", "TheTrackerCommands.test_list_use_and_check_under_local"],
    ),
    (
        "the Beads close fallback drops an outstanding caller",
        "dotdiw",
        '        for up, must_be_root in zip(stands_under(item), (True, False, False), strict=True):\n            if up:\n                reached[str(up)] = reached.get(str(up), True) and must_be_root\n        for i, o in (standing or {}).items():\n            if o.get("calls") and ident in (o.get("needs") or []):\n                reached[i] = False\n',
        "        for up, must_be_root in zip(stands_under(item)[:2], (True, False), strict=True):\n            if up:\n                reached[str(up)] = reached.get(str(up), True) and must_be_root\n        for i, o in (standing or {}).items():\n            if False:\n                reached[i] = False\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderBeads.test_fallback_close_reports_the_pending_nested_caller",
        ],
    ),
    (
        "dotdiw closes a pour's guard",
        "dotdiw",
        '            if a_guard(ident) and (\n                every[ident].get("status") == "closed" or not known_whole(ident, every)\n            ):\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "under beads a pour's guard is a need",
        "dotdiw",
        '        "needs": [n for n in needs if n and n != guard],\n',
        '        "needs": [n for n in needs if n],\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "under beads a pour's guard is given no run",
        "dotdiw",
        '        linked_guard = {**roles[guard], "run": root_id}',
        "        linked_guard = roles[guard]",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "under beads a whole pour leaves its guard open",
        "dotdiw",
        '            "release": guard if not pick_steps else None,\n',
        '            "release": None,\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "a move gives a step poured within a call the calling step's old id",
        "dotdiw",
        "                        payload[field] = copy_address(source_ref)\n",
        '                        payload[field] = source_ref if field == "within" else copy_address(source_ref)\n',
        ["test_jira.py", "ACallMoves.test_a_job_that_calls_a_formula_moves_whole"],
    ),
    (
        "a pour that did not finish is moved",
        "dotdiw",
        "            for g, pour in sorted(pours.items()):\n",
        "            for g, pour in []:\n",
        ["test_jira.py", "ACallMoves.test_a_pour_that_did_not_finish_moves_nothing"],
    ),
    (
        "a call moves into a tracker that does not keep calls",
        "dotdiw",
        '        if called and not target_info.get("nests"):\n',
        "        if False:\n",
        ["test_jira.py", "ACallMoves.test_a_call_moves_into_no_tracker_that_does_not_keep_calls"],
    ),
    (
        "jira closes a pour's guard",
        "trackers/jira.py",
        '        if item["kind"] == "guard" and item["status"] == "closed":\n            return {\n',
        "        if False:\n            return {\n",
        ["test_jira.py", "APourUnderJiraCutShort.test_a_whole_pour_closes_its_guard"],
    ),
    (
        "jira closes a root or calling step its guard holds",
        "trackers/jira.py",
        "        if holds and g not in out:\n            out.append(g)\n",
        "        if False:\n            out.append(g)\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_root_marked_whole_holds_its_run_while_its_guard_stands_open",
        ],
    ),
    (
        "under jira a calling step does not need what is poured within it",
        "trackers/jira.py",
        '            if s.get("within"):\n                edges.append((targets[str(s["within"])].native_id, targets[named(s)].native_id))\n',
        "            pass\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_flat_and_guarded_pours_bind_each_child_to_the_allocated_root",
        ],
    ),
    (
        "a calling step's need of its call is taken off under a pass-through",
        "dotdiw",
        '        if (records.get(need) or {}).get("within") == waiter:\n',
        "        if False:\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderBeads.test_a_calling_steps_need_of_its_call_is_not_taken_off",
        ],
    ),
    (
        "the local tracker takes off a calling step's need of its call",
        "dotdiw",
        '                    if held["within_item"] == ident:\n',
        "                    if False:\n",
        ["test_dotdiw.py", "TheTrackerCommands.test_list_use_and_check_under_local"],
    ),
    (
        "jira takes off a calling step's need of its call",
        "trackers/jira.py",
        '            if held_need is not None and record(held_need).get("within") == key:\n',
        "            if False:\n",
        ["test_jira.py", "TheHostedAdapter.test_it_is_listed_from_the_home_and_passes_the_check"],
    ),
    (
        "a pour's guard is written by a reopen or an update",
        "dotdiw",
        "        if ident is not None and a_guard(ident):\n",
        "        if False:\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "a calling step whose need closes last stays open under beads",
        "dotdiw",
        '            if o.get("calls") and ident in (o.get("needs") or []):\n',
        "            if False:\n",
        [
            "test_dotdiw.py",
            "NestedPoursUnderBeads.test_fallback_close_reports_a_caller_when_its_last_prerequisite_finishes",
        ],
    ),
    (
        "a calling step whose need closes last stays open under the local tracker",
        "dotdiw",
        '                "WHERE e.needs = ? AND i.calls IS NOT NULL ORDER BY i.created_at, i.id",\n',
        '                "WHERE e.needs = ? AND 0 ORDER BY i.created_at, i.id",\n',
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_a_calling_step_whose_need_closes_last_closes",
        ],
    ),
    (
        "a calling step whose need closes last stays open under jira",
        "trackers/jira.py",
        '            if needing is not None and record(needing).get("calls"):\n',
        "            if False:\n",
        ["test_jira.py", "NestedPoursUnderJira.test_a_calling_step_whose_need_closes_last_closes"],
    ),
    (
        "jira gives the items of a guarded pour ready",
        "trackers/jira.py",
        '    held = {k for p in pours.values() for k in p["holds"]}\n',
        "    held: set[str] = set()\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_root_marked_whole_holds_its_run_while_its_guard_stands_open",
        ],
    ),
    (
        "under jira a calling step is made without its guard",
        "trackers/jira.py",
        '                own["guard"] = guard\n',
        "                pass\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_whole_pour_closes_its_guard",
        ],
    ),
    (
        "a move keeps what stands within a calling step it lost",
        "dotdiw",
        '                        or (byid.get(i) or {}).get("within") in lost\n',
        "                        or False\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_issues_within_a_deleted_calling_step_are_made_again_with_it",
        ],
    ),
    (
        "jira's create forgets the item it made when it cannot read it back",
        "trackers/jira.py",
        '        out = dict(\n            out, madeId=IssueTarget.from_issue(allocation, allocation["project"]).receipt_id()\n        )\n',
        "        out = dict(out)\n",
        [
            "test_jira.py",
            "AStoppedMoveHoldsWhatItMade.test_an_issue_jira_made_and_could_not_read_back_is_finished_not_made_again",
        ],
    ),
    (
        "a calling step whose claim cannot be read is poured",
        "dotdiw",
        '                        step["claim"] = {"statement": "", "slots": []}\n',
        "                        pass\n",
        [
            "test_dotdiw.py",
            "AStepThatCallsAFormula.test_a_calling_step_whose_claim_cannot_be_read_pours_nothing",
        ],
    ),
    (
        "beads names a guard twice in what holds a close",
        "dotdiw",
        '            and before[guard].get("kind") == "guard"\n            and guard not in poured\n',
        '            and before[guard].get("kind") == "guard"\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_guard_deleted_outside_dotdiw_still_holds_its_pour",
        ],
    ),
    (
        "a field added to a record is numbered before those a release served",
        "dotdiw",
        "    etag: str | None\n    within: str | None\n    calls: str | None\n    guard: str | None\n",
        "    within: str | None\n    calls: str | None\n    guard: str | None\n    etag: str | None\n",
        ["test_promise.py", "TheGrpcProjection.test_every_field_released_keeps_its_number"],
    ),
    (
        "jira gives ready a pour whose guard no read shows closed",
        "trackers/jira.py",
        '            if issue is not None and record(issue)["status"] == "closed":\n',
        '            if issue is None or record(issue)["status"] == "closed":\n',
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_guard_no_read_confirms_closed_holds_ready_and_a_move",
        ],
    ),
    (
        "a move carries a pour whose guard no read shows closed",
        "dotdiw",
        '            elif shown.get("reason") != "item-not-found":\n                unread = str(',
        '            elif shown.get("reason") == "item-not-found":\n                continue\n            else:\n                unread = str(',
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_guard_no_read_confirms_closed_holds_ready_and_a_move",
        ],
    ),
    (
        "calls that go round are told by the id each formula declares",
        "dotdiw",
        '        return "file:%s" % resolved["path"]\n',
        '        return "provider:%s" % resolved.get("formulaRef")\n',
        [
            "test_dotdiw.py",
            "AStepThatCallsAFormula.test_two_formulas_of_one_id_call_each_other_by_path",
        ],
    ),
    (
        "bd that would not start raises",
        "dotdiw",
        '    try:\n        p = subprocess.run([bd] + list(args), capture_output=True, text=True, env=env)\n    except OSError as e:\n        return 126, "", "%s: %s" % (BEADS_UNSTARTED, e.strerror or e)\n',
        "    p = subprocess.run([bd] + list(args), capture_output=True, text=True, env=env)\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_value_too_long_to_hand_bd_is_the_adapters_failure",
        ],
    ),
    (
        "bd that would not start is no adapter's failure",
        "dotdiw",
        "    if reason is None and BEADS_UNSTARTED in text:\n",
        "    if False:\n",
        [
            "test_dotdiw.py",
            "TheBeadsAdapter.test_a_value_too_long_to_hand_bd_is_the_adapters_failure",
        ],
    ),
    (
        "jira gives ready a pour whose guard no longer reads as one",
        "trackers/jira.py",
        '        if listed is not None:\n            if listed["status"] == "closed":\n                continue\n',
        '        if listed is not None:\n            if listed["status"] == "closed" or listed["kind"] != "guard":\n                continue\n',
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_guard_no_read_confirms_closed_holds_ready_and_a_move",
        ],
    ),
    (
        "a move carries a pour whose guard no longer reads as one",
        "dotdiw",
        '        if listed is not None:\n            if listed.get("status") == "closed":\n                continue\n',
        '        if listed is not None:\n            if listed.get("status") == "closed" or listed.get("kind") != "guard":\n                continue\n',
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_guard_no_read_confirms_closed_holds_ready_and_a_move",
        ],
    ),
    (
        "a provider's step's call is dropped",
        "dotdiw",
        '            step["formula"] = called.strip()\n',
        "            pass\n",
        ["test_promise.py", "AStepsCall.test_a_providers_answer_carries_a_steps_call"],
    ),
    (
        "a step's Formula: line is not read",
        "dotdiw",
        '            told["formula"] = line[len("Formula:") :].strip()\n',
        "            pass\n",
        ["test_promise.py", "AStepsCall.test_a_providers_answer_carries_a_steps_call"],
    ),
    (
        "check names no calling step that declares a claim",
        "dotdiw",
        '                elif "claim" in s:\n',
        "                elif False:\n",
        [
            "test_dotdiw.py",
            "AStepThatCallsAFormula.test_check_names_what_a_pour_would_refuse_of_a_call",
        ],
    ),
    (
        "a formula that is not text is read as one",
        "dotdiw",
        '                step["formula"] = called.strip() if isinstance(called, str) else ""\n',
        '                step["formula"] = called.strip() if isinstance(called, str) else str(called)\n',
        ["test_dotdiw.py", "AStepThatCallsAFormula.test_a_formula_that_is_not_text_pours_nothing"],
    ),
    (
        "a provider's formula is shown without its calls",
        "dotdiw",
        '                step["formula"] = s["formula"]\n',
        "                pass\n",
        [
            "test_promise.py",
            "AStepsCall.test_the_directory_provider_answers_a_steps_call_and_show_prints_it",
        ],
    ),
    (
        "a pour's JSON lists no calls",
        "dotdiw",
        '        if called:\n            answer["calls"] = [\n',
        '        if False:\n            answer["calls"] = [\n',
        [
            "test_dotdiw.py",
            "NestedPoursUnderLocal.test_three_levels_are_one_run_and_close_up_to_the_root",
        ],
    ),
    (
        "a pour does not mark its root whole",
        "dotdiw",
        '    publication = {root_id: {**roles[root_id], "whole": not pick_steps}}',
        '    publication = {root_id: {**roles[root_id], "whole": False}}',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "the mark of a root whole drops its means",
        "dotdiw",
        '    publication = {root_id: {**roles[root_id], "whole": not pick_steps}}',
        '    publication = {root_id: {**roles[root_id], "whole": not pick_steps, "verifyUsing": []}}',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "beads reads no root whole",
        "dotdiw",
        '    if own.get("whole") is True:\n        item["whole"] = True\n',
        "",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pour_closes_its_guard_and_shows_it_nowhere",
        ],
    ),
    (
        "jira marks no root whole",
        "trackers/jira.py",
        '        root_own["whole"] = True',
        '        root_own["whole"] = False',
        ["test_jira.py", "APourUnderJiraCutShort.test_a_whole_pour_closes_its_guard"],
    ),
    (
        "jira reads no root whole",
        "trackers/jira.py",
        '    if own.get("whole") is True:\n        out["whole"] = True\n',
        "",
        ["test_jira.py", "APourUnderJiraCutShort.test_a_whole_pour_closes_its_guard"],
    ),
    (
        "a root that reads whole holds its pour",
        "dotdiw",
        '        live = [r for r in roots if r in every and every[r].get("whole") is not True]\n        if not live and not (standing and roots):\n            continue\n        unread: str | None = None\n',
        "        live = [r for r in roots if r in every]\n        if not live and not (standing and roots):\n            continue\n        unread: str | None = None\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_whole_pours_guard_deleted_by_housekeeping_holds_nothing",
        ],
    ),
    (
        "a root the tracker no longer lists holds its pour",
        "dotdiw",
        '            if root_names_guard and root_role.get("whole") is not True and not released:\n',
        '            if (root_names_guard or owner not in roles) and root_role.get("whole") is not True and not released:\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_step_of_a_finished_run_reopened_after_housekeeping_closes",
        ],
    ),
    (
        "jira: a root that reads whole holds its pour",
        "trackers/jira.py",
        '        live = [r for r in roots if r in every and every[r].get("whole") is not True]\n',
        "        live = [r for r in roots if r in every]\n",
        ["test_jira.py", "APourUnderJiraCutShort.test_a_whole_pours_guard_deleted_holds_nothing"],
    ),
    (
        "jira holds a root or calling step on the guard of a whole pour",
        "trackers/jira.py",
        '            run_root.get("whole") is not True\n            if run_root is not None\n',
        "            True\n            if run_root is not None\n",
        ["test_jira.py", "APourUnderJiraCutShort.test_a_whole_pours_guard_deleted_holds_nothing"],
    ),
    (
        "a root or calling step closes while its pour is not known to be whole",
        "dotdiw",
        "    by_pour = (held or {}).get(ident)\n",
        "    by_pour = None\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_guard_deleted_outside_dotdiw_still_holds_its_pour",
        ],
    ),
    (
        "a checked Beads close ignores an unfinished pour's guard hold",
        "dotdiw",
        "                if guarded:\n                    return guarded\n",
        "                if False:\n                    return guarded\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_deleted_guard_keeps_an_interrupted_step_and_root_open",
        ],
    ),
    (
        "beads' close-item holds no pour not known to be whole",
        "dotdiw",
        "        if poured:\n",
        "        poured = [blocker for blocker in poured if blocker != pour]\n        if poured:\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_guard_deleted_outside_dotdiw_still_holds_its_pour",
        ],
    ),
    (
        "beads gives ready what a pour not known to be whole holds",
        "dotdiw",
        '        and item["status"] == "open"\n        and key not in held',
        '        and item["status"] == "open"',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_edges_to_the_guard_taken_off_outside_dotdiw_give_nothing_ready",
        ],
    ),
    (
        "the tracker's own ready runs for a pour not known to be whole",
        "dotdiw",
        "                given = ready_the_tracker_may_give(common, argv)\n",
        "                given = None\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_no_ready_gives_what_a_pour_cut_short_made",
        ],
    ),
    (
        "bd's ready of one molecule runs for a pour it holds",
        "dotdiw",
        "    else:\n        texts(answer)\n    return out\n",
        "    else:\n        pass\n    return out\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_no_ready_gives_what_a_pour_cut_short_made",
        ],
    ),
    (
        "a close claims the next ready item while a pour is not known to be whole",
        "dotdiw",
        '            if pours:\n                return refusal(\n                    operation,\n                    [\n                        {\n                            "status": "failed",\n                            "reason": "unsupported-command",\n                            "exitCode": 1,\n                            "summary": CLOSE_NEXT_POUR_HELD\n',
        '            if False:\n                return refusal(\n                    operation,\n                    [\n                        {\n                            "status": "failed",\n                            "reason": "unsupported-command",\n                            "exitCode": 1,\n                            "summary": CLOSE_NEXT_POUR_HELD\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_close_takes_no_next_item_while_a_pour_is_held",
        ],
    ),
    (
        "dotdiw closes a guard while its pour is not known to be whole",
        "dotdiw",
        '                every[ident].get("status") == "closed" or not known_whole(ident, every)\n            ):\n                out.append(',
        '                every[ident].get("status") == "closed" or False\n            ):\n                out.append(',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_guard_that_no_longer_reads_as_one_is_closed_by_no_one_but_its_pour",
        ],
    ),
    (
        "dotdiw closes no guard of a pour known to be whole",
        "dotdiw",
        '                every[ident].get("status") == "closed" or not known_whole(ident, every)\n            ):\n                out.append(',
        '                every[ident].get("status") == "closed" or True\n            ):\n                out.append(',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_the_cli_fallback_can_release_the_original_guard_of_a_whole_pour",
        ],
    ),
    (
        "a guard that no longer reads as one is written",
        "dotdiw",
        '        return (records.get(ident) or {}).get("kind") == "guard" or ident in pours\n',
        '        return (records.get(ident) or {}).get("kind") == "guard"\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_guard_that_no_longer_reads_as_one_is_closed_by_no_one_but_its_pour",
        ],
    ),
    (
        "a need taken off is read with no listing",
        "dotdiw",
        "                refused, _ = held_at_the_command_line(\n                    common, None, [], listed_now, reopened, [], dropped\n                )\n",
        "                refused, _ = held_at_the_command_line(\n                    common, None, [], None, reopened, [], dropped\n                )\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_guard_that_no_longer_reads_as_one_is_closed_by_no_one_but_its_pour",
        ],
    ),
    (
        "an edge is written to or from a guard",
        "dotdiw",
        "        guarded = [i for i in (waiter, item) if a_guard(i)]\n",
        "        guarded: list[str] = []\n",
        ["test_dotdiw.py", "APourUnderBeadsCutShort.test_nothing_is_put_under_or_tied_to_a_guard"],
    ),
    (
        "bd's quick create makes an item under a guard",
        "dotdiw",
        '            elif path == ["q"] and isinstance((reading.get("options") or {}).get("parent"), str):\n',
        "            elif False:\n",
        ["test_dotdiw.py", "APourUnderBeadsCutShort.test_nothing_is_put_under_or_tied_to_a_guard"],
    ),
    (
        "create makes an item under a guard",
        "dotdiw",
        '        guarded = parent_a_guard(root, request.get("tracker"), request.get("parent"))\n',
        "        guarded = None\n",
        ["test_dotdiw.py", "APourUnderBeadsCutShort.test_nothing_is_put_under_or_tied_to_a_guard"],
    ),
    (
        "jira closes a guard that no longer reads as one",
        "trackers/jira.py",
        "            else bool(namers) and guarded_still(item, namers)\n",
        "            else False\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_guard_that_no_longer_reads_as_one_is_closed_by_no_one_but_its_pour",
        ],
    ),
    (
        "jira closes a guard while its pour is not known to be whole",
        "trackers/jira.py",
        "            not whole_by_its_run(item)\n",
        "            False\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_pour_stopped_after_any_write_leaves_nothing_able_to_complete",
        ],
    ),
    (
        "jira holds a calling step on no guard of its run",
        "trackers/jira.py",
        '        guards += [\n            r["key"]\n            for r in rows\n',
        '        guards += [\n            r["key"]\n            for r in []\n',
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_calling_step_waits_on_its_runs_guard_whatever_names_it",
        ],
    ),
    (
        "a pour cut at its guard's close is not told the way out",
        "dotdiw",
        '        elif rooted["status"] == "completed" and (rooted.get("item") or {}).get("whole") is True:\n',
        "        elif False:\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_guard_whose_root_reads_whole_closes_whatever_a_search_still_shows",
        ],
    ),
    (
        "a guard made alone is said to hold",
        "dotdiw",
        "        if not root_id and not ids:\n            summary = summary.rstrip() + (\n",
        "        if False:\n            summary = summary.rstrip() + (\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_pour_stopped_after_any_write_leaves_nothing_able_to_complete",
        ],
    ),
    (
        "jira closes a guard given no run yet",
        "trackers/jira.py",
        "    if not isinstance(run, str) or not run:\n        return False\n    fetched = fetch(run)\n",
        "    if not isinstance(run, str) or not run:\n        return True\n    fetched = fetch(run)\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_guard_whose_root_no_search_finds_yet_is_not_closed",
        ],
    ),
    (
        "dotdiw closes a guard no root of which is known",
        "dotdiw",
        '    return bool(roots) and all((every.get(r) or {}).get("whole") is True for r in roots)\n',
        '    return all((every.get(r) or {}).get("whole") is True for r in roots)\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_pour_stopped_after_any_write_leaves_nothing_able_to_complete",
        ],
    ),
    (
        "a parent the tracker cannot read takes an item",
        "dotdiw",
        '            if shown.get("reason") in ("item-not-found",) + TRACKER_CANNOT_ANSWER:\n                return None  # the create names it no item, and says so\n',
        "            if True:\n                return None  # the create names it no item, and says so\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_parent_that_cannot_be_read_takes_no_item",
        ],
    ),
    (
        "a guard the listing shows is read again before a create is refused",
        "dotdiw",
        "    if not (parent in every and guarded(parent, every[parent])):\n",
        "    if True:\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_parent_that_cannot_be_read_takes_no_item",
        ],
    ),
    (
        "bd's own ready is refused while bd still holds every pour",
        "dotdiw",
        "        hit = [i for i in held if i in names or _BD_WORD.sub(PROG, i) in names]\n",
        "        hit = held\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_pour_cut_short_that_bd_still_holds_leaves_its_ready_alone",
        ],
    ),
    (
        "jira takes a root a search lists and no lookup reads for gone",
        "trackers/jira.py",
        "        owner = verified_run(parent_issue)\n        if owner is None:\n            return [stored]\n",
        "        owner = verified_run(parent_issue)\n        if owner is None:\n            return []\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_root_a_search_lists_and_no_lookup_reads_holds_its_pour",
        ],
    ),
    (
        "jira closes a guard whose root no lookup reads",
        "trackers/jira.py",
        '            fetched is None\n            or record(fetched).get("whole") is not True\n',
        '            fetched is not None\n            and record(fetched).get("whole") is not True\n',
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_root_a_search_lists_and_no_lookup_reads_holds_its_pour",
        ],
    ),
    (
        "an open guard of a whole pour holds nothing",
        "dotdiw",
        '        live = [r for r in roots if r in every and every[r].get("whole") is not True]\n        if not live and not (standing and roots):\n            continue\n        unread: str | None = None\n',
        '        live = [r for r in roots if r in every and every[r].get("whole") is not True]\n        if not live:\n            continue\n        unread: str | None = None\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_the_cli_fallback_can_release_the_original_guard_of_a_whole_pour",
        ],
    ),
    (
        "jira: an open guard of a whole pour holds nothing",
        "trackers/jira.py",
        "        if not live and not (standing and roots):\n",
        "        if not live:\n",
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_root_marked_whole_holds_its_run_while_its_guard_stands_open",
        ],
    ),
    (
        "jira holds no root or calling step on an open guard of a whole pour",
        "trackers/jira.py",
        '            holds = as_read["status"] != "closed" and (as_read["kind"] == "guard" or live)\n',
        '            holds = as_read["status"] != "closed" and live\n',
        [
            "test_jira.py",
            "APourUnderJiraCutShort.test_a_root_marked_whole_holds_its_run_while_its_guard_stands_open",
        ],
    ),
    (
        "a close a held pour refuses gives no way out",
        "dotdiw",
        '                    guard = held.get(ident) or ""\n                    if guard in standing:\n',
        '                    guard = ""\n                    if guard in standing:\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_guard_deleted_outside_dotdiw_still_holds_its_pour",
        ],
    ),
    (
        "a ready option that only narrows bd's is refused while a pour is held",
        "dotdiw",
        '        "limit",\n        "max-rows",\n        "metadata-field",\n        "mol",\n',
        '        "max-rows",\n        "metadata-field",\n        "mol",\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_pour_cut_short_that_bd_still_holds_leaves_its_ready_alone",
        ],
    ),
    (
        "the quiet run asks bd's default ready, not the command given",
        "dotdiw",
        '    ran = quietly(argv if asked_as_json else ["--json", *argv])\n',
        '    ran = quietly(["--json", "ready"])\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_bds_ready_runs_only_where_the_very_command_gives_nothing_held",
        ],
    ),
    (
        "a ready with an option dotdiw does not know to only read is run while a pour is held",
        "dotdiw",
        "    if unknown:\n        return refused(READY_POUR_OPTION",
        "    if False:\n        return refused(READY_POUR_OPTION",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_bds_ready_runs_only_where_the_very_command_gives_nothing_held",
        ],
    ),
    (
        "a ready whose quiet answer cannot be read runs while a pour is held",
        "dotdiw",
        "    if answer is None:\n        return refused(unread)\n    given = gives(named_in(answer))\n",
        "    if answer is None:\n        return None\n    given = gives(named_in(answer))\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_bds_ready_runs_only_where_the_very_command_gives_nothing_held",
        ],
    ),
    (
        "a ready item that only mentions a held item holds bd's ready back",
        "dotdiw",
        "    if isinstance(answer, list):\n        ids(answer)\n",
        "    if False:\n        ids(answer)\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_pour_cut_short_that_bd_still_holds_leaves_its_ready_alone",
        ],
    ),
    (
        "bd's ready asked as JSON is answered from a second run",
        "dotdiw",
        "    if given is not None or asked_as_json:\n        return given or dict(ran, printed=False)\n",
        "    if given is not None:\n        return given\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_what_bds_ready_gives_is_the_very_answer_that_was_checked",
        ],
    ),
    (
        "what bd's ready printed as text is given unread",
        "dotdiw",
        '    given = gives(words | {w.rstrip(".") for w in words})\n',
        "    given = None\n",
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_what_bds_ready_gives_is_the_very_answer_that_was_checked",
        ],
    ),
    (
        "bd's human respond and dismiss run as they are",
        "dotdiw",
        '    "human": ("", "list", "stats"),\n',
        '    "human": ("", "list", "stats", "respond", "dismiss"),\n',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_no_command_run_as_it_is_closes_what_a_close_would_not",
        ],
    ),
    (
        "a listing that is no ready is held as one while a pour is held",
        "dotdiw",
        'named == "list" and ((reading or {}).get("options") or {}).get("ready") is True',
        'named == "list" and "ready" in ((reading or {}).get("options") or {})',
        [
            "test_dotdiw.py",
            "APourUnderBeadsCutShort.test_a_pour_cut_short_that_bd_still_holds_leaves_its_ready_alone",
        ],
    ),
    (
        "a reopen or a need taken off that cannot be read runs",
        "dotdiw",
        '        elif named != "q" and reading.get("reason") not in TRACKER_CANNOT_ANSWER:\n',
        "        elif False:\n",
        [
            "test_dotdiw.py",
            "TheClaimCommand.test_a_native_write_is_not_forwarded_after_its_admission_read_fails",
        ],
    ),
]


POA = os.path.expanduser(os.environ.get("DOTDIW_POA", "~/poa"))
CONTRACT = os.path.join("contracts", "named-work-found-its-procedure.cesc.yaml")


def run_check(copy, suite, test):
    """One test of a suite run on the copy; or, where the suite is poa, the
    copy's witness contract replaying one of its traces, passing where poa
    says the trace replays as the contract expects."""
    if suite == "poa":
        p = subprocess.run(
            [POA, "replay", "trace", "--contract", os.path.join(copy, CONTRACT), "--trace", test],
            capture_output=True,
            text=True,
        )
        p.returncode = 0 if p.returncode == 0 and "status: pass" in p.stdout else 1
        return p
    return subprocess.run(
        [sys.executable, "-I", suite, test], cwd=copy, capture_output=True, text=True
    )


def without_bytecode(copy):
    """The copy's cached bytecode gone. A cache holds the mtime of its source
    to the second, and its size: a mutation as long as the text it replaces,
    written in the second the run before compiled the file, would run as that
    cache has it, unbroken, and be counted a miss."""
    for here, dirs, _ in os.walk(copy):
        dirs[:] = [d for d in dirs if d != ".git"]
        if "__pycache__" in dirs:
            shutil.rmtree(os.path.join(here, "__pycache__"), ignore_errors=True)
            dirs.remove("__pycache__")


def copy_of_repo():
    """The working tree as it stands -- the tracked files, and the untracked
    ones git does not ignore, such as a trace not yet committed -- in a
    temporary directory, with the release tag's history kept for the byte
    test."""
    out = tempfile.mkdtemp(prefix="dotdiw-mutate-")
    subprocess.run(["git", "-c", "advice.detachedHead=false", "clone", "-q", ROOT, out], check=True)
    files = subprocess.run(
        ["git", "-C", ROOT, "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    for rel in files:
        if not rel:
            continue
        src, dst = os.path.join(ROOT, rel), os.path.join(out, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy(src, dst)
    return out


def the_suites():
    """suites.py, read from the tree: the RAM disk its runs keep their temp
    directories on is the one this run keeps its copy on."""
    spec = importlib.util.spec_from_file_location(
        "suites_for_breaks", os.path.join(ROOT, "suites.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv):
    # A run stopped by SIGTERM takes its RAM disk away too, as one stopped by ^C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with the_suites().on_a_ram_disk() as place:
        sys.stderr.write(
            "temp directories %s\n"
            % ("on a RAM disk, %s" % place.path if place.ram else "on the disk: %s" % place.why)
        )
        return run(argv)


def run(argv):
    only = argv[argv.index("-k") + 1] if "-k" in argv else ""
    copy = copy_of_repo()
    bites, misses = [], []
    unbroken = {}  # each test's exit on the copy as it stands, run once
    try:
        for name, rel, old, new, (suite, test) in MUTATIONS:
            if only and only not in name:
                continue
            # A test that fails before anything is broken catches nothing:
            # its failure is the copy's, not the mutation's.
            if (suite, test) not in unbroken:
                unbroken[(suite, test)] = run_check(copy, suite, test)
            if unbroken[(suite, test)].returncode != 0:
                misses.append(name)
                tail = (unbroken[(suite, test)].stdout + unbroken[(suite, test)].stderr)[-300:]
                print("BASE   %-58s %s %s fails unbroken: %s" % (name, suite, test, tail))
                continue
            path = os.path.join(copy, rel)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            if text.count(old) != 1:
                print("?      %-58s the text to mutate is not there once" % name)
                misses.append(name)
                continue
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace(old, new))
            without_bytecode(copy)
            started = time.perf_counter()
            p = run_check(copy, suite, test)
            took = time.perf_counter() - started
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            without_bytecode(copy)
            if p.returncode != 0:
                bites.append(name)
                print("bites  %-58s %s %s (%.0f s)" % (name, suite, test.split(".")[-1], took))
            else:
                misses.append(name)
                print("MISS   %-58s %s %s passed on the broken copy" % (name, suite, test))
    finally:
        shutil.rmtree(copy, ignore_errors=True)
    print("%d of %d mutations caught" % (len(bites), len(bites) + len(misses)))
    return 1 if misses else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
