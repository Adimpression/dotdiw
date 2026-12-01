# Tracker adapter design

**Enforce each invariant where the state changes.** Dotdiw defines what it means to record a claim, reparent an item, or close a run. The adapter implements those operations using the guarantees of its tracker. The [adapter guide](README.md) describes the interface and how to build an adapter.

For each write, ask three questions.

1. What must be true when the write takes effect?
2. Which native operation can enforce that condition along with the write?
3. If the result is partial or uncertain, what can dotdiw report truthfully, and what can a retry safely do?

## Identity and concurrent writes

Resolve a worker's short ID before writing. The write must stay tied to the exact item that was checked, even if another writer deletes it before the tracker acts. A read before the write establishes what was true at the time of the read. A read after the write can detect a wrong-item change once it has happened. A transaction or a conditional write can enforce identity and any required state together.

Use a condition whose enforcement preserves the rest of the item's state. A Beads implementation used a temporary assignee as a write guard. An interruption left the temporary assignee in the tracker, and a claim could overwrite a concurrent reassignment. Ownership is part of the work record and needs the same guarantees as the fields being changed.

## Decisions from tracker records

A run can close only after all its steps close. A step still belongs to its original run after it moves to another parent. To make that decision, the adapter needs a complete account of run membership, including steps a tracker may omit through filtering or pagination. The close must preserve the rule when concurrent writers can change the relevant state. A local lock coordinates callers that take it. Writers elsewhere are governed by the tracker's own guarantees.

## Partial writes and retries

A tracker can create an item and then fail to return it. Keep the ID and any other confirmed effects, and report what remains uncertain. A retry should use that information to finish the operation without creating a duplicate. Where the tracker cannot uphold a guarantee, make the limitation explicit in the adapter contract.

Exercise these guarantees with failure cases as well as ordinary conformance. Delete the target between lookup and write, leave an existing step out of a listing, lose the response after a create, and overlap two writers. Check the resulting tracker state as well as the response.
