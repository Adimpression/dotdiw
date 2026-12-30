# trackers

The adapters that are not inside dotdiw. `jira.py` is a worked example, an
adapter for a tracker hosted elsewhere, tested against a stub of its API. An
adapter of your own is written the same way, and this file says how to write it
and how to ship it.
`write-tracker-adapter.formula.toml` beside it holds the same steps, so
`dotdiw create "Write a tracker adapter for <name>"` surfaces them and
`dotdiw formula pour mol-write-tracker-adapter` tracks them.

## What an adapter is

One Python file, `<name>.py`, exposing one table, `TRACKER`. The name uses
lowercase letters, digits and hyphens and starts with a letter.
Before the module runs, two names are set on it: `dotdiw_workspace`, a
callable of one root that returns the directory under `~/.dotdiw/` keyed to
that checkout, where a store belongs; and `dotdiw_version`. The module
imports nothing from dotdiw, and dotdiw reads nothing from it but the table.

## How dotdiw holds a tracker

**Registered, three ways.** New adapters declare interface 5. Dotdiw also
accepts interface 4 and translates its discussion operations and fields.

- In the home: `~/.dotdiw/trackers/<name>.py`, looked in first.
- From a package: `share/dotdiw/trackers/<name>.py` beside the `bin/` dotdiw
  runs from, where a `dotdiw-tracker-<name>` package installs it.
- By path, with `dotdiw tracker check ./<name>.py`: loaded for that check
  alone, and registered nowhere afterwards.

dotdiw loads the file when a request names it, and `dotdiw tracker list` loads
every one it finds.

**Chosen, by the first of four.** `--tracker <name>` on the command;
`DOTDIW_TRACKER`; the checkout's `dotdiw.tracker` in `.git/config`, which
`init --tracker` and `tracker use` write; the one adapter holding a store in
the checkout's workspace.

**Answering, in records.** One dict in and one out, for every operation: no
file, no words the worker typed and no terminal reach an adapter, and dotdiw
prints every answer from its record. Extras, by name, cover what the interface
does not.

**Where the work lives, three ways.**

- In a store under the checkout's workspace, the directory `dotdiw_workspace`
  returns: keyed to one checkout, shared by its worktrees, and nobody else's.
  No two people write the same item.
- In a hosted tracker, shared by everyone who reaches it, as `jira.py`'s is.
  `actor` says whose name the work goes under. dotdiw sends each change as it
  is asked and holds no claim on an item: nothing in the interface refuses an
  item someone else holds, and the tracker settles writes that cross.
- Split: a hosted tracker with `nativeNeeds` false, whose adapter keeps the
  needs in its store under the workspace. The items are everyone's, and each
  checkout's needs are its own.

The table does not say which of the three an adapter is.

## The steps

**1. Start from the file dotdiw writes.** `dotdiw tracker new <name>` writes
`<name>.py` in the current directory, or in the one given with `--at`. It holds
the eleven required operations and optional `record_choice` and `record_pick` stubs, each
raising until you fill it, each docstring saying what
it takes and answers, and the table at the end. Keep that shape: one function
per operation, the table at the end, nothing printed anywhere. `jira.py` is a
whole adapter to read beside it.

The starter also declares each operation's source journey with a literal
`@journey("journey.answer-through-the-tracker")` annotation. Keep those tags
when filling the functions. The included decorator only attaches metadata;
it returns the same callable. POA can check those declarations from source,
while `tracker check` checks the adapter's behavior. A tag on a starter that
still raises `NotImplementedError` does not establish an implementation.

**2. Fill the table.**

    TRACKER = {
        "info": {"name": "<name>", "version": "0.1.0", "interface": 5,
                 "nativeNeeds": True, "checkTarget": "scratch", "extras": []},
        "operations": {
            "operation.open-tracker": open_tracker,
            "operation.describe-tracker": describe_tracker,
            "operation.create-item": create_item,
            "operation.add-need": add_need,
            "operation.pour-steps": pour_steps,
            "operation.close-item": close_item,
            "operation.show-item": show_item,
            "operation.list-items": list_items,
            "operation.update-item": update_item,
            "operation.ready-items": ready_items,
            "operation.record-values": record_values,
        },
        "extras": {},
    }

`info` needs `name` and `version`; `origin` is set to `loaded` and `source` to
the file's path when the module is loaded. `interface` is the number of the
tracker interface the module was written for, 4 for this dotdiw; without it
dotdiw reads 1, and a module written for 1, 2 or 3 is refused in one line that
names it.
`nativeNeeds` says whether the tracker holds needs itself or the adapter keeps
them in a store of its own.
`checkTarget` is where `dotdiw tracker check` may create and close items:
`scratch` when the adapter can open a store in a throwaway workspace,
otherwise the one project or board the check may fill; without one the check
refuses to run. `extras` names what the adapter offers beyond the interface;
a simple adapter offers nothing.

`operations` holds the eleven required operations by their ids, and may also
hold `operation.record-choice` and `operation.record-pick`. Each operation is
a callable of exactly one parameter named `request`.
An adapter with messages holds `operation.write-item-message` and
`operation.read-item-messages`, and says `messages: true`. In `info` it also
says what it keeps: `prefixes: true` when it keeps a message's prefix as a
field of its own, out of every list but a read by that prefix; `expunges:
true`, with `operation.expunge-item-message`, when it can make a message's text
gone for good and keep its mark; `namedRuns: true` when it keeps a pour's
name and gives back the run made under it; `messageBytes`, how many UTF-8
bytes of a message's text it takes whole; and `historyKeepsDiscussion: true`
where the tracker's own history keeps every unprefixed message, so its adapter
refuses to expunge one and expunges prefixed messages only. dotdiw refuses a prefixed message,
an expunging, a named pour or a longer text for a tracker that does not say
so, before its adapter is asked.
`extras` holds callables of one `request` by name for what the interface does
not cover. dotdiw calls these by name: `forward`, with every command it does
not own and does not refuse, and, for a close, a `mark` and the ids it is
`marked` to answer for: the close runs under a session of its own that the
tracker keeps, and the answer names, as `markedIds`, those ids that closed
under it; `read`, given the `arguments`, answering the `command` path, the
`words` and the `options` by their long names as the tracker itself will read
them, `command` null for a word the tracker knows no command by, or
`unreadable` where it cannot say -- without it, `forward` is given every
command as typed, and its closes and waits are not dotdiw's to check. dotdiw
reads each id a command names before it runs; a tracker that reads the id
again as it runs, as bd does, decides what a deletion between the two
writes, and bd writes the one item whose id begins with the deleted one's;
`metrics-off`, the first time a run reaches the adapter, before
anything else is asked of it; and `upgrade`, for an adapter whose store an
earlier version of it kept another way. Every command but init, learn and
`--version` asks `upgrade` with no `apply`, and it answers `pending`, one line
for each thing left to bring up to date; init asks with `apply` true, and it
answers `done`, one line for each thing it brought up to date, or fails, which
stops init; asked again, it takes up where it stopped and leaves what it already
brought up to date as it is. Without `forward`, `dotdiw --help` prints the
conventions and any command dotdiw does not own is refused by name. `store`, a
key you may add to the table, is a callable of one `root` returning the path of
the adapter's store under that checkout's workspace; a checkout adopted before a
choice was written is answered by the one adapter holding a store there. An
adapter may keep nothing under the workspace: a checkout that chose it counts as
adopted.

The optional `restore-status` extra serves close recovery in
`ForwardToTheTracker`. It takes the observed record as `item` and the
nonclosed `status` to restore, with the workspace scope. The controller only
supplies the item whose closure constraints require restoration, including an
ordinary task aggregating open work; the extra rejects guards and closed target
statuses. Beads restores through its exact-ID batch without needing the
failed close receipt to become readable first. An adapter without the extra
uses `update-item` for recovery. The structured Beads API uses the pinned
companion for status changes and for compound edits that require a checked
transaction. Status changes fail before writing if the checked writer is
unavailable. A write returns its acknowledged fields and supplies an ETag only
when it can verify the acknowledged revision.

Beads 1.3.4 refuses evidence changes that require withdrawing an existing
choice. If an earlier version already saved the value, upgrade to Beads
1.4.0-rc.4 with the matching Dotdiw companion, run `bd migrate schema` for
the Beads store, and retry the identical claim. Dotdiw uses the saved value to repair the affected choice and reopen its
completed work.

List, show, children and ready read consistent native revision tokens for choice
members and actual prerequisites, combined with the existing metadata receipts.
They derive that relevance from metadata and avoid detailed hydration of unrelated
ordinary history. Run and call membership are indexed once for this lookup.
A list rechecks filters after each newer revision read, then applies its limit.
Later candidates fill vacancies left by moved or closed items. Show also checks
the parent on each hydrated child record.

The optional `read-for-recovery` extra reads closure facts when the native
revision receipt cannot be read. It exists to repair a failed close and cannot
prove success or authorize work. Recovery uses the snapshot actually observed,
including a new root found after a concurrent reparent, and never guesses a
record from its ID alone.

Registration refuses a table that lacks a required operation, offers one outside the
interface, whose callables take anything but `request`, whose info lacks a name or a
version, or whose interface is one this dotdiw does not support.

**3. Answer in records.** Each operation takes one dict and returns one. The
door holds both to the types in `operation-idl.json` and raises on a field
outside them, so the fields are those and nothing more; `tracker` on the
response is the door's to stamp. It holds values too, down through records and
lists: a field holding a value of the wrong type, a value outside its enum, or a
completed answer without the record its operation returns is refused the same
way as a missing field. The module imports nothing from dotdiw, so
it cannot share the record classes dotdiw is typed by; `jira.py` annotates
its functions with plain `dict[str, Any]` records and is type-checked that
way, and an adapter of your own may do the same. Every response has `status`,
completed, blocked or failed, and a `summary`. A blocked or failed one may carry a
`reason` from the list the IDL gives that operation. `exitCode` may be left out,
and is then read from the status; one that contradicts it is refused. An item is a
record:
`id`, `title`, `status` of open, in_progress, blocked or closed, `kind` of root
for the root a pour made and task for every other item, whatever the tracker
calls it, with task when unsaid, `priority` with 0 the highest and 2 when
unsaid, `parent`, `assignee` once someone is assigned, as the tracker shows
them, `reason` once closed, `needs`, `description` exactly as given,
`verifyUsing`, the means to prove a run that a poured root or a moved item
carries, `step`, the id of the formula step a poured item was made for, its
`claim`, `{"statement": ..., "slots": [...]}`, the `values` recorded for it,
each `{"label": ..., "text": ...}`, and its `run`, the id of the root it was
poured under, `createdAt` and `updatedAt`. An edge is
`{"id": ..., "needs": ...}`.

What each operation must answer. The check tests most of this, and not all of
it:

- `open-tracker`, given `prefix`: the first open makes the store and answers
  `created` true with its `path`; a second changes nothing, `created` false.
- `describe-tracker`: `info` with name, version and origin, and `path` once
  the store is open. An adapter that can say who it acts as adds `actor`:
  `name`, never an email address; `id` where the tracker has one; and
  `verified`, true only where the tracker checked credentials. `init` says a
  verified name once, and `tracker use` each time it chooses the tracker.
  An adapter whose store other checkouts may reach adds `storeId`, naming where
  it keeps this checkout's items, alike for two checkouts only when they reach
  the same items -- a hosted tracker's site and project -- so that what a move
  into one store left unfinished holds nothing in another of the same name.
  By an id it then reads and writes only the items of that store, as
  `jira.py` reaches only its project's issues: an item of another store is
  `item-not-found`, since nothing this checkout holds of a move holds it, and
  a `parent` or `run` of another store is `parent-not-found`. What holds a
  close is read wherever the tracker keeps it: an open child or need in
  another store holds it, and a need there closed is closed for `ready`.
  A value handed in that goes into a query -- `list-items`' `parent` -- is
  one value there, quoted, whatever it holds. Where your tracker's search
  may be without a write for a while after it, do not leave to it what
  holds a close, what a listing or `ready` gives, the children `show-item`
  gives, or what a cycle check follows: `jira.py` keeps by key what it
  wrote in the last ten minutes, under the dotdiw home, and reads those by
  key. An item the search has open under the one closing that no lookup
  reads holds the close: a lookup that finds nothing does not say the item
  was closed.
- `create-item`, given `title`, `priority`, `parent`, `description`, and from
  migrate an `id`, `verifyUsing`, `step`, `claim`, `values` and `run`, and,
  from an adapter that says it pours calls, `within` and `calls`, all
  kept and returned exactly as given: honour the id, or give your own, and the id
  in the record is what counts. The record comes back with status open and kind
  task, since only a pour makes a root; a child carries its parent; an unknown
  parent is `parent-not-found`. The description and `verifyUsing` are kept as
  `pour-steps` keeps a root's, and come back exactly as given. A create the
  tracker made and could not finish or read back fails, its summary naming the
  id it made and `madeId` giving it, so that a move holds the item made and
  finishes it rather than make a second; one it then cannot find stays made
  until it is found, or the move is told it was deleted.
- `add-need`, given `id` and `needs`: the `edge` comes back; an unknown item
  is `item-not-found`; a cycle is `cycle`; a need already there answers
  completed, since a move that was interrupted asks for it again.
- `show-item`: the `item` with its `needs`, and its `children` as records, and
  its `description` and `verifyUsing` exactly as `pour-steps` or `create-item`
  was given them, and each item's and child's `step`, `claim`, `values` and
  `run` exactly as given. Unknown is `item-not-found`. The id is read as the
  tracker reads it, a short one as the full one, and the `item`'s own `id`
  says which it read. Where dotdiw asks for an id the tracker itself gave --
  one it listed, or an item's `run`, parent or need -- and the item that
  comes back carries another id, dotdiw takes the one asked for as not
  found: bd, asked for a root it holds no more, shows the one step left of
  it.
- `record-values`, given `id` and `values`, each `{"label": ..., "text": ...}`:
  each label given gets its value, replacing an earlier one where it stood; a
  label given with empty text is removed; every other label stays, in the order
  it was first recorded. Two writers of different labels at once both keep
  what they wrote, so never write back a set of values you read: keep each
  label apart, or each write. Each write is applied whole or not at all: a write cut short
  reads as it was, and writers of the same labels at once leave one write
  whole, never old values beside new ones. Where the tracker sets one field at
  a time, keep each write whole in a field of its own and read the writes in
  order, as the Jira adapter keeps each in an issue property named for when it
  was written; where a write takes more than one field, as values longer than
  one Jira property holds do, mark its fields as one write, and read it only
  once every field is there. The record comes back as it now stands. Unknown is
  `item-not-found`. Write the values to the item of that very id. Where the
  only write that sets them reads an id the tracker holds nothing of as
  another item's, as bd's update does, read the item first and hold its id
  whole, write by that id, and where the tracker answers that it wrote
  another item, fail with `item-not-found` naming that item, as the beads
  adapter does. A tracker that cannot write the values at all answers every
  `record-values` as `unsupported` and writes nothing.
  Never guard such a write by first changing a field of the item, its
  assignee or any other: a write cut short leaves that change behind, and
  the field is part of the item's record. The values `create-item` is
  given, for a move, are the new item's own from the start, and every
  adapter keeps them.
- `list-items`, given `scope` of all or open, open when unsaid, `parent` for
  one parent's children, `run` for the items poured in the run under that
  root, whatever parent each stands under now, and `limit`, applied after the
  others: `items`. A run is how `dotdiw claim` reads a run back, since a step
  can be moved and the run it was poured in cannot. Every item is listed,
  those the tracker leaves out of its own lists unless asked included, since
  dotdiw holds a run to its rules from this list: a step it does not see
  stands open where no check sees it. For the same reason a listing is
  answered whole or fails: an answer of the tracker's that is no list of
  items, each with its id, is a failure, never a list of none. A module
  whose tracker's listing can leave an item out holds it to another account
  of each run that no edit of an item's own changes, as the beads adapter
  holds bd's list to bd's query of every item, reading each as an item of a
  run three ways at once: by dotdiw's run label, by the run its own
  metadata names, which only dotdiw writes, and by the ids under each
  root's, which bd keeps wherever an item is moved; and dotdiw refuses,
  through the pass-through, a command that takes that label off an item.
- `ready-items`: the open items with no open need, as `items`; an answer
  that is no list of them fails.
- `close-item`, given `closeReason`: refused as blocked with `blockedBy`
  naming the open needs, the open children, or the open items poured in its
  run, whatever parent they stand under now, so that a run closes after every
  step of it -- with the id read as the tracker reads it, a short one as the
  full one, and the full one named; an item shown whose id runs on past the
  one given, as bd shows a deleted root's step for the root's id, full or
  short, is no item of that id, and is `item-not-found`. Close the item in
  the write that holds the tracker's own rule, so that no item closes while
  what it waits on is open: never ask the rule in one write and close in
  another, since a need opened between the two goes unseen. Where the only
  close that holds the rule reads an id the tracker holds nothing of as
  another item's, as bd's does, read back what it closed: the beads adapter
  closes with bd's own close, under a session bd keeps on what it closes,
  so that an item bd closed in the place of one deleted as the close ran is
  named in `closedIds`, and as closed in its place, and the close fails.
  A Jira retry checks completion, then confirms the issue's project, closed
  status and missing reason by native ID before adding the comment. Migration
  can request `restoreCopyReason` on an already closed ordinary copy. It
  may restore the source reason while a child is open. The close still
  reports the blocker. Migration settles the verified closed copy when the
  two reasons match, including when both are absent. If the source later
  closes with a different reason, migration keeps and reports the reason
  already saved on the verified copy. A changed dependency seen on the
  final read before a normal close comment requires a fresh completion check.

  Jira returns its site-scoped numeric issue ID as `nativeId` on CreateItem
  (including a failure after allocation) and ShowItem. Migration saves it
  alongside the mapped key. Before resuming writes it verifies the identity
  of each copy it will use, including a previously copied parent. A reused
  key or a historical mapping without a verifiable allocation ID stops the
  retry before it changes the destination. If two allocations shared a display
  key, recovery resolves their current keys by native ID before clearing the
  hold. This also applies to `--source-gone`. A child uses the native ID
  recorded for its source parent.
  A migration uses each newly allocated native ID immediately for its children,
  memberships and dependency endpoints. An unfinished copy stays held under its
  current key, including after its former key is reused. Deletion recovery reads
  the copies it will replace, reparent or relink and their required references.
  Jira stores a migration allocation token on the issue in the create request.
  The journal saves the original submission and records when it is dispatched.
  A retry can send a request still marked prepared. After dispatch, an
  incomplete response keeps the allocation on hold until its receipt is visible.
  Retry verifies that receipt on the same native issue and brings the copy up
  to date with the source.
  If the connection fails before the create can be sent, rerun migration.
  If Jira allocated the copy and a claim write failed, rerun migration to
  finish that same issue, including after a rename. If both source and copy were deleted, supply both deletion confirmations. Dotdiw verifies the absence of the allocated native issue before clearing the hold. Ready, close, and onward migration check the token
  or native ID while initialization is outstanding. If the source has gone,
  `--source-gone SOURCE_ID` settles a verified allocation with the values
  it currently holds. An unverifiable submitted allocation stays on hold.
  ReadyItems can supply `nativeIds` in the same order as its items. Jira supplies them so a hold check can match each ready row to the issue that qualified. Without this list, a native-identity hold check can verify rows whose public ID is also their native ID. CreateItem verifies each owner before reporting success, and each claim property write checks the target project. A failed Jira create or pour identifies its allocations by their current keys when
  verifiable, and otherwise by native ID. A created member's run must record
  that allocation in its current role. For nested work, the member and its
  native dependency must identify the same caller. A disagreement returns
  a partial receipt with the allocation's identity.
  Completed names `closedIds`, and the record keeps its reason. A close the tracker did not make is a
  failure, not a completion. Closing the last step of a poured root may
  close the root too, and the root of the run the step was poured in,
  wherever the step stands, each named in `closedIds` after the step; or
  leave them to closes of their own. Either passes: through dotdiw, a close
  that leaves a root with nothing open is followed by the root's, under
  every adapter. Given `keepOpen`, a close leaves open each id it names,
  though it would close it with the item: dotdiw names there what a move
  into the tracker made and has not finished, which nothing but the move
  closes, and a module that closes a root with its last step must leave
  those open, as `tracker check` asks of it. A module whose tracker knows no run holds the rule after
  the close too, of the items as they stand then and on every path -- the
  item closed already or not, the tracker's close answered with an error or
  not, since what a close did is read from the tracker and not from how its
  command exited. What stands closed while what it waits on stands open is
  opened again: a root, whoever closed it -- the tracker may close one of
  its own accord when its last child closes -- and the item named, whose
  close is then `blocked`. It is written to by its whole id: a tracker that
  reads an id it holds nothing of as another item's, as bd reads a deleted
  root's as its only step's, is not handed that id to write, so that one
  deleted meanwhile opens no other item. Where the items cannot be read back
  whole -- a list that leaves out one listed before that the tracker still
  holds is not every item -- or one will not open again, the close fails,
  saying why, and naming in `closedIds` what it is known to have closed.
  Whether the tracker still holds an item is asked by its whole id, and an
  answer carrying another id is no item held: one another deleted as the
  close ran is no gap in the list. Where that one is the item named, nothing
  of it is read back: the rule is held of the rest all the same, and the
  close fails saying so, with no `item`. dotdiw itself refuses, at the
  command line and under any adapter, a parent or a need that would make an
  item wait on what waits on it, so a module need not, and holds the
  workspace's lock from that check through the write and on until the
  witness log has it, so that two dotdiw commands at once on one machine
  cannot each pass it, and the log has their closes in the order they were
  made; a module whose writes can hold the check, as the local adapter's
  transaction does, checks again inside the write and refuses as `cycle`,
  since writers on other machines, or outside dotdiw, are not held by that
  lock. An item another close had closed already is named closed already,
  not among the `closedIds` of this one; a close the module cannot tell from
  another's is not named this one's.
- `update-item`, given `title`, `status`, `priority`, `parent` or
  `assignee`: the record comes back; a status of closed is refused as
  `close-through-update`, since closing is close-item's, and a status the
  tracker cannot reach is `bad-status`; a `parent` that waits on the item
  may be `cycle`, as `close-item` says. An `assignee` of `me` is whoever the
  adapter acts as. Any other is the tracker's own id for a person, and one it
  does not know is `assignee-not-found`. Never search for a person by name: a
  wrong match assigns the wrong person. A `priority` is 0 to 4, 0 the
  highest; one outside is refused. Write every field to the item of that
  very id in one write, all of them or none, and a `parent` in the write
  that takes away the one the item has, so that two writers at once leave
  it under one: a parent taken away by a second write can be one another
  writer gave. An id the tracker holds no more is `item-not-found`. Where
  the only such write reads an id the tracker holds nothing of as another
  item's, as bd's update does, name the item it wrote: the beads adapter
  writes with bd's own update, whose answer names the item written, and
  fails naming that item where it is another, one deleted as the update
  ran. Given `dropNeeds`, an update takes the need on each id it names off
  the item, before it checks a `parent` given, so that a parent that waited
  on the item only through such a need is no cycle; and only once the
  status asked for is reached, so that an update refused for its status
  takes nothing off. Given `dropParent`, it takes the item from under its
  parent, to stand under none; a `parent` given with it is refused, and a
  `parent` given empty is none given. A tracker that will not take an item
  from under its parent answers `unsupported`. For a multi-request update, validate what the tracker can check up front.
  Keep fields in one native write when possible. Report each accepted effect
  if a later request fails. A move uses both on what it
  made and has not finished, where the source no longer shows the need or
  the parent; it stops, saying to take a need off by hand, where the item
  still has it after, and keeps a parent the tracker keeps, saying so.
- `pour-steps`, given `formulaRef`, `title`, `steps`, each `id`, `title`,
  `needs` naming step ids anywhere in the list, and a `claim` when the step
  declares one, which the item made for it keeps with the step's id and with
  the root's id as its `run`, and the formula's
  `description` and `verifyUsing`: a root of kind root with the steps as its
  children, each of kind task, and the needs as edges between the new ids;
  `rootId` and `stepIds` in the given order. An empty list is `no-steps`, a
  need naming no step `step-not-found`, a cycle among the steps `cycle`, two
  steps with one id `duplicate-step`, and each of those writes nothing. The root keeps the description and
  `verifyUsing`, the means to prove the run, one line each; `show-item`
  returns both exactly as given, and how the adapter keeps them is its own. A
  tracker with a title and a description and nothing more keeps `verifyUsing`
  as the last section of the description: the starting file's
  `keep_verify_using` writes that section, and `read_verify_using` reads back
  exactly what it wrote, since a description that would read as holding the
  means gets an empty section after it. Pass every description you write
  through it, the means or none. A pour that fails after making its root --
  the means not kept, a step refused, or an item made and not read back -- is
  a failure that names the root and the steps it made, in `rootId`, `stepIds`
  and its summary.
- Pouring calls, which an adapter offers by saying `"nests": True` in its
  info; dotdiw pours no step that calls a formula, and moves no item poured
  within one, into an adapter that does not. Where a formula's step calls
  another, `pour-steps` is given the whole job at once, every step with a
  `key` -- its name in the pour -- its `needs` named by key, and, for a step
  of a call, `within`, the key of the calling step it stands within; a
  calling step carries `calls`, the formula it calls, and that formula's
  `description` and `verifyUsing`. The steps come in an order where each
  follows what it needs and the step it stands within: make them in that
  order, so that those a pour cut short made are the first given, and answer
  one id per step in that order. Each item keeps its `step`, `claim` and
  `run` as before, and `within` as the id made for its calling step, and the
  calling step needs it. `show-item` and `list-items` return `within` and
  `calls` exactly as given. A calling step waits on every item within it,
  wherever it stands: `close-item` refuses it, naming them, while one is
  open, and `ready-items` gives it only once none is; `update-item` refuses
  to take that need off, so that what is ready and what closes agree. The
  close of the last item within it, or of the last of its needs, whichever
  is last, may close it, and so on up to the root, or leave that to dotdiw.
  `step` is an id and nothing more: a step id with a slash in it is no
  call.
- A pour of calls is whole or leaves nothing able to complete. Write it in
  one transaction where the tracker has them, as the local adapter does.
  Otherwise hold it on a guard, as beads and Jira do, one write at a time:
  1. make the guard: an item whose kind reads back `guard`, blocked, under no
     parent -- outside the root's children -- with no run yet;
  2. make the root already naming it as its `guard`, and, where the tracker
     itself refuses a close on an open edge, as bd does, waiting on it -- an
     edge of the adapter's own, which `show-item` answers as no need;
  3. give the guard the root's `run`, now that the root has an id;
  4. make each step in the order given, each with its run and its `within`,
     and each calling step naming the guard as its `guard` too, in the write
     that makes it; and its needs and its calling step's need of it in that
     write where the tracker takes them there -- bd's create takes its
     metadata and both ends of its edges -- or each in a write of its own
     right after it -- Jira's create takes the issue's property, and at most
     one link, so `jira.py` writes every link after the create, as add-need
     does;
  5. mark the root `whole` -- its own record, every word of it kept, with
     `whole` added -- once every item and need is made;
  6. close the guard -- one write, a reason included only where it is part
     of that write.
  Stopped after any of these, no root or calling step it made can close:
  each names an open guard, and `close-item` refuses one while its guard
  stands open, as dotdiw's close does. A pour is not known to be whole while
  a root of it the tracker lists does not read `whole` and its guard is not
  read as closed -- listed closed, or shown closed by its key where no
  listing has it; a guard no read finds, or one that cannot be read, holds.
  So a guard deleted, or stripped of its kind, outside dotdiw still holds an
  unfinished pour. A guard that stands open and reads as one holds its run
  whatever its root reads, as bd's own edges to it do; once it has closed,
  is gone, or no longer reads as one, a root that reads `whole` holds
  nothing -- housekeeping may delete the guard once it closed. Nothing
  of a pour not known to be whole is given ready: its guard, every item
  naming the guard, every item of its roots' runs and the roots themselves,
  whatever each reads as. bd's own ready keeps only the edges and parents
  the pour wrote, which a write outside dotdiw can undo, so the beads
  adapter's `ready-items` reads every item and leaves the pour out itself,
  as `jira.py` does. dotdiw, for its part, gives of bd's own ready while a
  pour is held only the very answer it checked -- the command run quietly,
  and its answer given where it names nothing the pour holds -- and runs no
  close that takes the next ready item; and `close-item` holds the root,
  every calling step and every namer of the guard on it. A guard is no work
  and no one's to write:
  `ready-items` never gives it, `update-item` refuses one that reads as a
  guard whoever asks, no close that follows another reaches it, and
  `close-item` closes it only where its pour is known to be whole -- the
  root of the guard's run, read by its key and not as a search may still
  show it, reads `whole`: step 6 again, the way out of a pour cut short at
  its guard's close. A guard no root of which is known holds nothing, and
  is not closed. A pour that fails part of the way answers `guardId` with
  `rootId` and `stepIds`.

Three rules are the adapter's, since the door decides none of them: a close
is refused while an open need or an open child exists; a poured root closes
once its steps have; an id asked for is honoured, or the record says which
id was given.

A mistake in the adapter is said in one line and never as a traceback: an
operation or extra that raises or exits, or an answer outside its type, is
refused naming the adapter, the operation and the error; a module that raises or
exits on load, or whose table is out of shape, is listed by `dotdiw tracker list`
as not loaded and refused in one line with the reason when the name is used. A
file with no `TRACKER` table is not an adapter, and is not listed.

**4. Keep credentials out.** Read them from the environment or from a file
under `~/.dotdiw/trackers/`, never from a repository; put none in a response
and print nothing. `jira.py` reads `JIRA_SITE`, `JIRA_EMAIL` and
`JIRA_API_TOKEN`, or `~/.dotdiw/trackers/jira.json` holding the same three.

**5. Prove it.** `dotdiw tracker check ./<name>.py` runs the scenario above on
the file where it sits, one result per operation, without installing it and with
nothing written beside it. The scenario fills the check target: under `scratch`,
a workspace made for the run and removed afterwards, never live work. Fix each
failing operation until thirteen of thirteen pass. Once the file is installed,
`dotdiw tracker list` shows its path and `dotdiw tracker check <name>` runs the
same scenario. A tracker over a network is checked against a stub of its API, as
`../test_jira.py` does for Jira, or against the one project or board it declares
for the check.

**6. Choose it.** `dotdiw init --tracker <name>` on a fresh checkout, `dotdiw
tracker use <name>` on an adopted one, and `dotdiw tracker migrate <from>
<name>` to move the work there, each item's description and means with it; then
a day of create, pour, ready and close through it.

### Optional choices (interface 4)

Set `info.choices` to true in both the registration table and describe result,
and implement `operation.record-choice` before accepting choice pours. Without
that capability dotdiw rejects them before invoking `pour-steps`; ordinary
formulas remain compatible. The starter leaves the capability off. Its optional
stub can remain unimplemented until enabled. Add it with
`operations["operation.record-choice"] = record_choice`.

The shipped Beads adapter reports `choices=true` when it verifies the pinned
embedded store and matching checked writer. This applies to choices in the root
and in called formulas. Without the writer, it refuses a new choice pour before
allocation. Existing choice owners remain readable and retain their recovery
path. Its `picks` capability covers formulas that combine picks and choices.
Third-party adapters need both `picks=true` and `choices=true` to pour a
combined formula. The choice write requires the same choice capability.

A choice pour keeps the root's `choice` and each calling step's own choice;
each `whenChoice` stays on its actual step. Bind `choiceNeeds` to the exact
tracker IDs of that instance's declared prerequisites. Show and list return
these records and `choiceRecords`. The read path computes eligibility beside
the stored item, preserving the item's ETag. `record-choice` takes `id`, the
observed `basis`, and either `outcome` or `reopen`. Reject an unknown outcome,
incomplete preparation, stale basis or an attempted replacement. A repeated
selection is idempotent. Explicit reopening resets preparation and conditional
work in the same run; changing a prerequisite invalidates old selections.

Keep an opaque `revision` with relevant writes, independent of timestamps,
from before the first outcome. Include each verification source's revision
as well as its value in the basis. A value round trip or a quick reopen and
close must not restore an old token. Read external prerequisite records by
ID too, holding each ID whole; another item returned for it is missing. Read
and write must use the same dependency closure, including a foreign calling
step's own child needs and guard. Its independent siblings are excluded from
the consumer's run ETag. Carry choice
prerequisites and scoped verification sources into live dependency-cycle checks.
Pour preflight checks the entire flattened graph, including dependencies across
call scopes and waits inherited from enclosing conditional calls. Reopening an aggregate does
not reset its independent children; only actual consumers are redone. The
conformance scenario checks a revision before any outcome has been recorded.

Close, ready and aggregate completion must respect choices at every enclosing
call. Only selected branches count toward completion; inactive items remain
open. Ordinary needs still hold. Reopen affected downstream work when a basis
changes, including changes to external prerequisites consumed by other runs.
Propagate each actual reopening or choice withdrawal to its own consumers,
until no further state changes. Dependency additions and verification-source
closes participate too. Native edge retries that change nothing advance no
revision, including alternative dependency spellings. An interrupted repair
replays its intended frontier once per attempt, including items already opened
by the first attempt, so downstream runs cannot be skipped. Explicit needs must
close even when another choice leaves their step unselected; only implicit
aggregate obligations may exclude inactive branches. A close reports only items
it still knows to be closed after invalidation, and reports its own reopened
target as blocked rather than completed. Jira error responses never publish
closure IDs from a snapshot taken before repair. Those IDs drive witness events;
an acknowledged transition is insufficient to certify final closure. A failed
post-write read exposes no stale current item, and its message still names the
accepted effect, including a close whose comment failed or a removed parent.

Jira's existing recent-write journal records confirmed dependency additions
and removals. Search and receipts are hints. If they disagree at an endpoint
actually reached during invalidation, an exact native read settles its links.
This excludes a removed edge still in search while preserving one another
client restored. Other endpoints and unrelated runs are not hydrated just to
reconcile the journal. Retrying removal records observed absence even when no
native link remains to delete.

Beads checks the native relationship type, removes the requested blocking
edges and applies a combined parent change in one batch. If the parent is
refused or another writer has replaced a blocking edge with a different
relationship, the batch rolls back. An unrelated dependency stays intact.
Direct and forwarded dependency additions take the same workspace lock.
Each Jira dependency request publishes its proposed edge on the waiting issue
before the last cycle check and the native write. Other dotdiw clients can see
it across workspaces. Before a native POST starts, a failed read releases the
proposal. Settlement is recorded separately from deletion of the proposal.
A late PUT cannot override that settlement, and a failed cleanup can be retried.
The originating home recovers stopped cleanup even after its intent was deleted.
Known completed requests remove the intent, projection, settlement and lease.
An unknown reservation PUT retains its cancellation barrier until Jira shows
that publication; a stopped process alone cannot establish its outcome.
The originating home can retire a stopped attempt only when its durable
record proves no POST began. Once submitted, a timeout leaves the reservation
in place, since the request can still finish on Jira. Such an uncertain request
can require manual reconciliation after its server outcome has been established.

An incomplete Jira value group contributes neither values nor
revision entries; both readers use the same set of complete writes.
A refused update must preserve its revision; adding an existing dependency
must not advance one. Already-absent dependency removals change neither timestamp nor revision.
All three adapters preserve the revision when the supplied fields and dependencies
already have their requested values. Jira commits field edits with their revision.
A static verification instruction needs no lookup of step values. Instructions with
placeholders share one source record for all slots on the same step.

Beads holds its workspace graph lock while checking and writing a new dependency
or parent and while reading and removing blocking dependencies. A second removal
reads the edge under that lock. A committed removal triggers choice repair even
if its revision write or the subsequent read-back fails. Acknowledged field
edits also repair choices after a failed read-back. Retrying an unchanged relevant
edit finishes stale repair while preserving a valid current choice. A mixed edit batches supported fields and structural changes.
Jira advertises a proposed child on its destination before the final cycle check.
Every in-flight move has its own reservation. Jira commits the acknowledgement
with the parent field. The next move of that child from the originating dotdiw
home can settle an abandoned attempt, including a move to a different parent.
A completed move retires the former parent's reservation. Every parent value
sent to a transition takes the same reservation, including an explicitly supplied
current parent. A durable phase records when a parent request is submitted.
A timed-out request keeps its reservation until Jira exposes that exact write's
acknowledgement. A detach or a move elsewhere cannot retire the unknown write.
A separate cancellation property prevents a late reservation PUT from restoring
a proposal abandoned before submission.
Jira also acknowledges a duplicate link with HTTP 201. A link's native ID
identifies its addition in the revision. Every visible incoming blocking link
contributes its ID before any proposal metadata is published. The ID is recorded
durably before the add completes. An acknowledged add with an empty read-back
fails and retires the pre-request basis; it cannot claim a recorded addition. Concurrent duplicate
requests contribute the same ID. Removing a genuinely added link through
another Jira client cannot restore the earlier basis. A retry of an existing
native link checks the committed graph, so a pending reverse proposal does
not refuse that valid link.
An earlier selection remains accepted only when its existing basis already
identifies the current native links. Equal endpoint fields cannot prove that
an unrecorded native link was the one the worker saw. Upgrade never writes a
receipt certifying a replacement basis. Pending and conflicting legacy choices
keep their blocking behavior through a read projection. A fresh outcome cannot
bypass either state, even after a prerequisite edit. On observing a stale
legacy decision, the adapter records a withdrawal even when all work is open.
It reopens completed or in-progress work for that decision. A blocked branch
is already unfinished. A workflow or permission refusal skips the affected
issue and lets the reader see its actual status. Recording a withdrawal needs
write permission. A read-only account can still inspect the run.
A selected step reopened with a still-valid choice reopens its aggregate too.

A legacy attempt on an older basis stops holding the run once a later decision
on revised evidence has been published. Reading a repaired child reapplies the
parent's current choice records, including an unsuperseded pending decision.
Repair reaching a dependent run checks that run's own withdrawal before moving
its work. The withdrawal keeps the affected item IDs until propagation succeeds,
so a retry can reach a dependent even after the original run has reopened.
If Jira denies a downstream withdrawal, the read still succeeds. A later read
of the source retries that withdrawal before marking propagation complete.

During selection, explicit reopening and migration, each native reopen registers a ticket on the target and
acknowledges it in the transition itself. A worker selecting a fresh outcome
waits for an outstanding transition. After a lost response, the recorded
acknowledgement allows selection to resume. An unconfirmed submitted
transition can still reach Jira after a gateway 503, so its ticket continues to hold the choice until Jira acknowledges that write.
Once Jira acknowledges a reopen, selection can proceed even if the user lacks
permission to delete the settled repair ticket. A failed ticket registration never submits a transition. Its originating home
releases the local lock and recognizes a late registration by its origin ID.

A proposed dependency leaves the evidence revision intact. The adapter marks
the submission phase before sending the native link request. If the edge is
absent while that request remains unresolved, its input and affected choice
report `evidencePending`. A saved outcome stays in history. Readiness,
completion and selection wait, including a repeated selection and the
read-back after publishing a new one. A new outcome stays pending until its writer
registers the write on its inputs and confirms the outcome on the choice owner.
The selecting account needs permission to write issue properties on those inputs,
including prerequisites in another run.
A choice writer registers on the affected inputs before it checks pending
dependency proposals. If the dependency writer cannot read the owner of an active registration, it waits. A later confirmed choice on a different basis supersedes a stopped admission on an older revision. A dependency writer publishes its proposed edge before
checking those registrations. If they overlap, the refused operation can be
retried. A successful choice has a durable authorization on its owner. A
staged choice that returned choice-waiting still requires a worker retry after
the proposal settles. The proposal stores the edge in a fixed-size record.
Jira records settlement on the input before collecting its registration. If
settlement was interrupted, a reader with access to both issues can finish it
from the durable admission. A dependency writer can then proceed with access
to the input alone. Retries of a completed selection preserve work already closed.
When two workers publish on the same basis, both callers receive the shared
outcome if they agree. If they disagree, both receive `choice-conflicted`.
A choice retry can clean
up a stopped preflight, including an intent whose acknowledgement was lost.
An independent confirmed edit to a prerequisite still invalidates the basis. After Jira
closes the last step and its aggregates, the adapter checks their required
choices and each item's last observed status before returning closure witnesses.
Ready, run eligibility and close check required calls and explicitly required
roots and conditional steps, including the choices authorizing their prerequisites.
A Jira run listing can supply those external evidence records in choiceContext.
Its unfiltered whole-run listing returns the root in `runRoot`, including on
runs without choices. Jira confirms the collected versions of the members and
their choice evidence, and reads the root again. If a version changes, dotdiw
retries the listing once. A missing root or a second change fails the read.
A Jira pour records each original role and its native issue ID on the root.
The root also stores a publication receipt containing the member count and a
digest of those IDs. A complete listing verifies that receipt and resolves the
members by native ID while Jira search catches up. An unfinished publication
holds completion. A listing of a guarded pour also verifies that the guard
belongs to that run. Migration maps verified publication roles to the
destination issue IDs before settling the copies.

A tracker that can publish migrated runs lists `publish-migrated-run` in
DescribeTracker's extras. `checkOnly: true` checks writer availability
without allocating work. CreateItem gives the root `publicationPending: true`.
The publication request names that root and each original member by its
verified native address and, where required, its allocation token. Each
member names its authored step and caller. A confirmed deletion can provide
`replaces` with its predecessor's address and token. A successful publication
releases the hold. An identical retry preserves the receipt.

Older Local receipts identify members by creation timestamps. Use the original
formula or a saved pour record to confirm which issue held each authored role.
Pass a JSON object keyed by member ID to
`dotdiw --tracker local recover-publication RUN --confirm-original ROLES_JSON`.
Each value has the fields `step`, `within` (caller ID) and `calls` (formula ID).
Use JSON `null` where a field did not apply. Restore any missing original
member or changed role before recovery.

For an earlier Beads adoption, rerun `adopt-inventory` with the original
receipt. The adapter checks each authored role at creation and publication.
An older receipt stays held until those checks pass.
A migrated root retains its native task type and owns the calls added to it.
A step that also owns a run uses its own issue key for those calls. An open required call holds that step in ReadRun, ReadyItems and CloseItem even while search omits the call. When an
issue requires a particular calling step, independent sibling calls stay
outside that lookup. Before treating a plain upstream step as unrelated to a required call, Jira reads the issue by key. A matching role digest or stale search result cannot establish its current role.
A legacy root that knows a member's key still requires the exact issue to name the same run. Before certifying closure, guarded roots and task-owned runs check their ordinary active members by recorded membership. Local checks a task's own open audits in Ready even in a workspace containing only ordinary formulas. Native Beads reports task ownership from its members’ run IDs so ReadRun can make the same check. A closed review step still requires the approval it depended on. The basis includes the identity and revision of each active required member. Adding and finishing an inspection between reads invalidates an outstanding token, including before the first vote. The worker can select again using the revised basis.
A disagreement between the root and a member about its role holds dependent
work until their records agree. An empty optional `calls` value is omitted.

During `tracker migrate` recovery, `--deleted` identifies the missing target
keys. A target advertising `replacesDeletedMembers` accepts those keys in
`CreateItem.replacesDeletedIds`. Jira publishes the new member and retires the
deleted keys in one update to the root, which makes the replacement visible
across checkouts. A strict replacement requires recorded membership on that
root. Migration sets `replaceRecordedOnly` because a stopped creation may
have received a key before publishing its membership. A replacement can
reconcile an earlier checkout's matching local receipt for that key. The
replacement never suppresses current issue or search evidence or an original
role on the root. An unconfirmed marker from an older writer cannot retire
a call when its issue becomes unreadable. Repeating `tracker migrate` with
`--deleted OLD` lets Jira confirm a prior-format replacement against the old
membership, the live mapped replacement, and the operator's deletion report.
For a replacement chain, confirm every previously unconfirmed deleted key with `--deleted`. Jira verifies the path through the live mapped issue and stops there. A restored predecessor that belongs to the run appears in its complete inventory again. If Jira returns 403 or 404 for a previously replaced member, a full run listing fails and names the run and that issue. This can happen after a genuine deletion. ReadRun then has no ETag to issue, and CompareWhatWasRead cannot confirm a prior token. A parent-filtered listing still shows visible children. Replacing a caller also maps the enclosing call recorded on a child's receipt.
A recent edit in the original checkout cannot put the retired key back into the run.

Migration compares the native IDs of the destination parent and Blocks prerequisites when deciding which edges to add, keep or remove. It reads the resulting relationships again before settling the copy. A resumed Jira allocation uses the parent, owner and caller identified on its original receipt. Both CreateItem and formula pour record the nested member's caller by native ID. ShowItem resolves its current key from the Blocks link after a rename.

Migration records the source allocation beside each destination mapping. When
Jira reassigns a source key, migration follows the original allocation and
updates saved relationship addresses before reusing any copy. A historical
mapping without source allocation evidence cannot authorize reuse.

When the operator confirms deletion of a member, migration supplies its saved native ID with the last reported key. Jira matches the earlier membership role by that ID and records which allocation replaced it. A full listing resolves each generation by native ID and returns each live member once under its current key. The run ETag covers them all, including when one acquires another member's former key.

Restoration can leave multiple members with the same step ID in one call. Each retains its own claim. If their recorded values for a verification slot disagree, the placeholder stays open. Equal recorded values can fill the slot. Closing a member leaves its value in this comparison.

An exact source issue read can reveal run ownership that Jira search omitted, even after the move settled the target copy. Newly discovered work moves with its claims while the settled copy keeps its target edits.
Migration reads each visible run owner's complete inventory before writing
to the destination. A published inventory names the root and the native
allocation identities of the root and its published members. Migration checks
these against the item records it copies. A recorded member omitted by project
search is copied with its claim. An unfinished inventory stops the move before
any copy.
A resumed move can omit an unavailable ordinary member whose target copy it
already recorded and whose removal the operator confirmed with `--source-gone`.
The exception applies to a full migration inventory. Ordinary run reads still
require every original member. Where an original allocation already transferred
to the destination, replacement publication preserves its destination claims.

Jira records unfinished allocations and relationship repairs on the native issue.
The hold applies when that issue authorizes other work through a prerequisite,
a required child, a caller, or a run owner. The migration journal records
release intent before Jira transfers ownership. Retrying a confirmed release
preserves later destination edits, including a closure. Adapter registration
names have no effect on capability selection.

### Orphaned Jira migration holds

Resume the original migration with its journal whenever that record is available.
Moving a journal aside leaves Jira's hold in place. Restore the journal to recover
a formula member or run.

For a standalone Jira copy whose journal cannot be recovered, a release manager
can use the team's recovery process to confirm the original allocation and agree
on its intended destination state. Save that audit evidence as a JSON object with
`site`, `nativeId`, `allocationToken`, `sourceId`, `status`, `parent`, `needs`,
and `values`. Use the configured Jira site URL, the numeric issue ID as a string,
and the token and source from the original `dotdiw.migration-allocation` receipt.
Use `null` for an absent parent, an array of native ID strings for prerequisites,
and an array of `{"label": "...", "text": "..."}` objects for claim values in
the agreed order. Obtain the receipt from a trusted record of the allocation.

From the configured checkout, run
`python3 /path/to/installed/jira.py recover-migration-hold /path/to/evidence.json`.
The adapter verifies the issue, project, allocation receipt, and destination
state. A closed or in-progress copy must satisfy the checks for that state.
A failed check leaves the copy held.

A completed pour can migrate after its released guard has been removed.
Migration resolves a listed guard by key. A guard repurposed as a task moves with its own members and their claims. The actual guard state takes precedence over the search row. An open guard still holds the move. Local storage derives task ownership from
recorded run membership, including for roots copied as ordinary tasks.

A complete run listing repeats its membership query, including steps added after the pour. If search or the reading home’s journal explicitly names a run member, its exact issue must be readable. A complete read also requires the guard named by the root. Its failure names the guard. An unavailable issue mentioned solely by an old parent hint is omitted for both 403 and 404. Reordering Jira labels or dependency links leaves the version unchanged. ReadRun resolves claims and verification
instructions with the root from that listing. Showing a current or historical
Jira item and listing its children by parent both return the visible children.
The parent listing uses the parent query and recent writes in that scope, then confirms each child’s visibility and current parent by key. It includes withdrawals already observed by this home. A recorded run identity takes precedence over older journal entries that only named the native parent. Ready checks the current ownership of apparently independent tasks in batches, including when both a new member and the ownership change are missing from search. For dependent work it checks the branch’s own dependencies alongside the evidence for its choice. Close confirms the evidence before transitioning delivery. For a run owner or a run member, Jira checks children named by parent search or the workspace’s recent writes against their exact issue records before a Done transition and on a repeat close. A closed delivery step still waits on a new sign-off. A recent confirmed create also holds closure when search omits the child and an exact read returns 403 or 404, even if the child belongs to another run. A sign-off moved between two required steps holds its exact parent. A fresh checkout also reads the destination's recorded child IDs, so a move from outside the run is visible during search lag. An inactive alternative placed under delivery holds delivery only if there is also an explicit dependency. When the issue is hidden, the run’s recorded role can still establish that exclusion. An unavailable child still named by search holds the close even when search says Done. In scoped evidence, `nativeChildren` carries additional native child IDs. A full run ETag covers native child IDs on every poured member, including inactive alternatives. A claim using a token from before a sign-off was attached fails its comparison. The existing selection still applies when its own evidence is unchanged. The item ETag stays comparable across show, list and ready. An open sign-off holds the delivery, its aggregate, and a downstream choice that requires that aggregate, even when Jira already marks delivery Done. A child moved elsewhere releases its former parent unless it independently remains required there. The batched ready check recognizes legacy runRoot owners. A dependency on one call excludes the retired predecessors of independent sibling calls. A member’s exact state takes precedence over stale search results in either direction. RecordChoice confirms the evidence before it records a pending vote or acknowledges a retry. A downstream check also searches the excluded upstream branches for a moved sign-off and uses the exact parent. An unreadable sign-off holds its destination while a submitted move awaits confirmation. A later move retires the earlier destination ticket even if its acknowledgement arrives late. A standalone parent can start work while a native child is open, including when another run requires that parent. Closing the parent checks the child's own branch.

Jira reconciles a sign-off's exact parent across active and inactive branches before checking closure or comparing a run ETag. Show and parent listings use the same destination receipts on standalone tasks. A successful parent edit or transition publishes its acknowledgement before read-back. A refusal of the parent-changing request releases its proposed destination even if the child is now unreadable. A later failure editing another field retains the acknowledged move. A standalone parent can resolve an older child-only receipt through an original or later-added role on the child’s run. A downstream dependency on a single step (including an unconditional step in an ordinary formula) or its whole run uses the other branches’ indexed children and move receipts to find a moved sign-off. A direct close of an ordinary step checks the same sibling scope. Jira checks current parent fields even for formula members still indexed under their original run or call. The exact parent determines whether that sign-off is required.

Jira looks up recorded members' current parents in batches. For an omitted or renamed key, it requests `fields=parent` on the original key. This includes previously replaced issues that could have been restored as sign-offs. A 403 or 404 can hide a live issue. If the current parent of a member or predecessor remains unknown, approval and closure wait for evidence that resolves it. This can also hold work after a genuine deletion. A historical replacement receipt alone cannot establish its current state. A renamed sign-off is checked under its current key. The reading home retains the last exact parent of a renamed sign-off across retries and later commands. It still holds the parent when both keys become unreadable and ordinary search hints expire. Showing an item, listing its parent, reading a run or checking closure saves the first exact parent in the reading checkout. A confirmed rename of the parent preserves the relationship. Parent listings capture the checkout journal before requesting their parent from Jira. Each exact read records a new observation, including one that confirms the same parent. A parent-only projection has an unknown update time. When overlapping reads disagree and their timestamps cannot order the move, the checkout keeps both possible parents across retries. Work requiring either waits until a subsequent exact read of that child settles its parent. When Jira supplies only a parent key, the adapter verifies its current native ID by exact lookup. An unavailable identity remains an unresolved relationship across journal rewrites. The adapter rereads the child by identity. To infer the parent ID from a key, the adapter must see the same native parent ID before and after that child read. The child read that establishes the relationship supplies its timestamp. A child projection without an update time leaves the confirmation undated. An older attached receipt whose timestamp source is unknown also remains undated. If the child recheck names a different parent by key alone, the previously observed holder and the holder returned by the new lookup remain candidates. Before publishing an inferred parent ID, the checkout also checks for other holders it observed during verification, even when the key has returned to its initial holder. An exact parent ID on one child is also a possible holder for an unresolved sibling using that key, in either read order. An exact lookup of the parent key records its holder even if the child has since detached. If a child recheck cannot confirm a key-only parent, the holders known at the start and those found during the lookup remain possible parents. A native parent ID returned directly during a disputed child recheck also identifies a possible parent for other sign-offs. When reads overlap, the checkout retains each holder whose observation it cannot order. A subsequent lookup can settle the key's current holder. A parent lookup that returns a renamed issue keeps its numeric ID as a possible parent under the former key. Confirming the attachment still requires evidence from the child. If a child's key now resolves to another issue, the checkout retains that issue's identity before looking up the original child by ID. Exact lookups and bulk rows also retain any explicit parent key and numeric ID as a possible holder for sign-offs that name that key. A bulk row identifies the issue and parent it reports even when the requested key remains unreadable. Only an individually resolved key can establish which request a renamed row answers. A verified former key on a listed issue or in an older journal connects unresolved sign-offs to that issue’s native ID. Key-only aliases still require independent verification. When closing a leaf or refreshing a recently written issue in a project listing, the checkout also retains the parent identity present in the exact issue response. A historical sign-off holds each possible parent by native ID through renames. These candidates do not authenticate the historical child or its original parent. Recovery still requires the historical evidence for that receipt. Authenticating the child transfers the unresolved historical parent key and the receipt’s possible parent IDs to that child while its current parent remains unverified. A later confirmed attachment or detachment settles the hold. Exact issue reads while refreshing project listings retain both the issue and parent identities, including when a redirect excludes the row from the result. Close retains those identities from its confirmation reads as well. A full response with an older revision for the same native issue cannot publish a superseded holder after a newer observation. When an older journal records a verified former spelling, a read that begins with it keeps that possible holder through a concurrent key reassignment. When two observations of a child disagree and their revisions cannot be ordered, a directly reported native parent ID remains available to unresolved siblings. Older journals can hold this identity only in another child's conflict. Reading them recovers those candidates before fresh observations can clear the conflict. An unresolved child's hold continues until its own relationship is verified. The first read of an older journal joins unresolved child keys with their recorded holders before deciding whether work can close. Older journals recorded arrival order alone. When they name multiple holders for a disputed key, each remains a candidate until a fresh observation establishes the current holder. Rejecting an older child revision preserves the newer holder evidence. Every candidate stays held until a fresh child read settles the relationship. The resulting conflict has no timestamp, including when an older journal dated it from the first read. A fresh exact child observation settles the relationship. A parent listing can share those lookups across children. If the final lookup fails or shows reassignment, directly observed parent IDs on the children remain valid and inferred IDs for that key stay disputed. An unresolved relationship retains any later verified ID of its possible parent through renames. When another issue occupies a disputed child’s key, listing and closure check both the occupant and the recorded child by native ID in the same request. Both possible parents follow their recorded native IDs through renames and key reuse. If the disputed child is unavailable by key, the adapter reads its recorded native ID and verifies the returned ID before settling its current parent. Agreement from an older in-flight read cannot date a newer parent-only observation. A reused parent key holds children only when its currently verified native ID matches their recorded parent ID. A receipt inherited from a key-only journal continues to hold its parent until the historical identity is verified. Jira's native issue ID identifies the child across renames, so an unrelated issue that acquires a former key has its own parent and membership. If the key changes during a parent listing, the adapter confirms the child under the new key and checks its project and parent. After successive renames, all former keys refer to the last verified key and parent. A confirmed move or detachment releases the former parent even if Jira search still lists the child there. An open renamed child is reported under its current key, and a confirmed closed child satisfies that parent check. Parent views return each visible child once under its current key. Filtering by parent and run uses the requested run's membership even when the parent belongs to another run, and consults the checkout journal when search omits a child's owning run. The first filtered listing resolves receipt keys and uses confirmed membership, including an empty run, before loading a child's full issue. Parent listings save their exact observations in one journal update. A failed identity lookup on a potentially matching issue fails the filtered listing, even if search still describes an unrelated former occupant. Only a full source migration inventory with `migrationInventory=true` can use `sourceGoneIds` to omit an unavailable member.

An exact read in a project or run listing saves the relationship between the child and its parent. A delayed response can supply a missing ID for a sign-off already waiting on that key. Its older revision cannot move a child back to its former parent. The checkout verifies the returned project before saving a scoped observation.

Exact listing reads that contain only a parent key verify its native identity and retain the relationship across renames.

If an already-closed issue changes key before its reason comment, Jira checks its children under the new key before writing the comment.

Close addresses the Jira transition, revision and reason comment by the native ID it checked. Immediately before submitting the transition, the adapter reads that ID to check the current project and key. The check and the transition are separate Jira requests. A move out of the project seen by the check stops the close. A rename, changed dependency evidence or loss of the checked native parent ID during workflow lookup triggers a fresh blocker check before Done. Updates to unrelated Jira app properties leave the close eligible. The checkout retains native parent identities from this read. Automatic closure uses the parent ID when Jira includes it on the child. When the child has no native parent ID or its parent identifies a different issue, the stored run's candidate owner must attest the child's membership before automatic closure. A former run key can redirect to the verified native parent when its inventory names the child. For nested work, each attempt to close a caller through a native Blocks link checks that the caller still has that link. A reused key in the stored within field cannot authorize a second closure. If Jira reassigns the issue key, the confirmation follows the original ID and reports its current key. Automatic closure of a calling step or root verifies its native ID as well.

Jira records the run owner’s native ID on newly poured steps and guards and on items created in a run. Reading by step resolves the owner and verifies that the run lists that step before returning an ETag. A renamed choice run lists its own guard and steps under the current run key. Adding a matching native parent filter keeps the same matching steps. For older issues, the adapter uses the available owner, membership and native parent evidence to resolve a former key. A read that cannot verify membership fails without a run ETag.


An older checkout can retain a sign-off under a single key with no native issue ID. The current occupant of that key may be a different issue. To recover that receipt, obtain a trusted historical Jira issue export from when the sign-off belonged to the recorded parent. It must include the child's `id`, `self`, `key` and `fields.parent.key`. Include `fields.parent.id` when the receipt records it. The receipt keeps its original observation time across journal rewrites. The adapter checks the issue’s creation date in both the export and the live response when supplied. At least one must supply it. An issue created after the receipt cannot be its historical child. When the export includes a Jira changelog, recovery checks which key the issue held at the receipt time. Recovery accounts for the most-recent window of an expanded changelog and the oldest-first pages of the issue changelog endpoint. A partial page must establish the key at the receipt time, including any changes sharing that timestamp. A new archive binding needs evidence of the issue’s key at the receipt instant, even if the archived and current spellings agree. A live issue unchanged since the receipt, a snapshot at that instant, or a verified history covering it can establish the binding. An archive preceding a loss and later return of the key cannot establish ownership during the gap. An operator with an audit record can confirm the original ID if the archive leaves that date uncertain. If the live issue under that numeric ID already held a different key at its last update on or before the receipt date, recovery refuses the binding. A contradictory key change or a page that cannot establish that key leaves the receipt available for recovery with better evidence. Run the installed adapter from the affected checkout with the saved export.

```sh
python3 ~/.dotdiw/trackers/jira.py recover-parent /path/to/historical-issue.json
```

An operator who has confirmed the original numeric ID from a historical audit record can supply it directly. Give the site, the child and parent keys on the receipt, your operator identity and a durable reference to the audit record. The checkout saves the original confirmation with the binding. Use this form if an earlier adapter already replaced the original receipt time with a journal rewrite time.

```sh
python3 ~/.dotdiw/trackers/jira.py recover-parent --site https://team.atlassian.net --original-id 10019 --receipt DEMO-8 DEMO-2 \
  --confirmed-by operator-17 --audit-ref AUD-473
```

Both forms match the historical site, child key and parent to the receipt and read the original issue by numeric ID. Every successful retry reads the bound numeric ID again and saves its current parent. A later retry preserves the identity and audit reference of the original confirmer. An unknown historical parent ID stays unknown until historical evidence supplies it. A still-open child under the recorded parent continues to block it. Use the adapter file from the installed package if it lives elsewhere. If the historical identity or the live issue cannot be verified, the receipt continues to hold its parent.

Beads enforces native close checks on each target. Dotdiw only forwards force when the worker supplies it. Beads 1.3.4 can refuse a parent while an unselected child remains open, even after the selected work is complete. In a mixed batch, a refusal leaves a failing exit status while independent later targets can still close with their own reasons. Each target sees prerequisites already closed earlier in that batch. A live waits-for names the spawner in the CLI and in the operation’s blockedBy list.

Local and Beads use the same scope. An open sign-off on a completed step keeps its run open. Adding that sign-off changes the run ETag, and the sign-off keeps its own membership. On Jira, an unselected child keeps its branch condition even when moved beneath an ordinary run.
A nested step needs a readable caller before Jira can close it, even when the
step has no explicit prerequisites.
Missing choice evidence on a historical item suspends its authorization.
Jira records the identities of calls and verification sources on the poured root.
A missing required call holds its consumers. An older run whose missing member has
no recoverable role also holds its consumers. A known inactive sibling can be archived.
A completed upstream decision must still match its own inputs to satisfy an explicit
dependency. Jira follows native dependency links across projects for this check.
Local, Beads and Jira follow choice holds through completed handoffs. A required
wrapper must have completed its active ordinary steps and calls, and their dependencies must still
authorize the work. Open alternatives excluded by a filled choice do not hold its
caller. A consumer's run ETag includes the external evidence it relies on.
For a consumer read, Jira resolves the foreign choices before loading their
selected branches. It can use the step roles on older issues to skip an
inaccessible alternative. A returned issue key must match the requested
dependency for the issue to satisfy it in ReadRun, ready or close. An external call keeps its native dependency IDs. Its
`inactiveCallNeeds` list identifies children omitted from this read because the
call selected another branch. An explicit dependency elsewhere still applies.
A missing or forbidden required member holds its run, including siblings of
the enclosing call. Independent items remain available in the project queue.
A wrapper from an older Jira writer can lack a complete inventory of calls.
Its surviving issues cannot prove that every required call still exists.
Such a wrapper reports `unverifiedMembership` and cannot satisfy a consumer.
A direct dependency on an intact sibling call uses that call's own membership.
Jira keeps each verified conditional role on an older root that already names
the member. A subsequent reader can use it even when search hides the issue.
If the role was never recorded and the issue is already hidden, its role
remains unknown and work that depends on it waits. A known inactive
alternative may be archived. Its selected sibling can still close. An
explicit inventory of the run reports the missing issue. A missing root holds its
surviving steps before any closing transition. The choice basis also
includes the identities and revisions of prerequisites reached through calls in
ordinary wrappers. Comparing decisions written on different machines uses the
recorded authorizations. When the old basis leaves two upstream authorizations
indistinguishable, the worker needs a fresh decision. An earlier signed
wrapper decision can cover its verified calls and their poured children. An
independent prerequisite added behind one of those calls requires a new choice.
Migration checks a chain against its original votes, then binds each decision
to its verified work, starting with the upstream decision. A first field edit
through dotdiw after upgrade cannot bind an older vote to that edit. For an
older vote that omitted a field, a direct Jira edit before the first upgraded
observation can be indistinguishable from the field the worker saw, when Jira
supplies the same revision evidence. An observed change to
a native summary or blocking link retires the vote even if the original
value returns. A project can record this observation on a foreign prerequisite.
A reader that lacks Jira write permission keeps the withdrawal in its dotdiw
home and publishes it when permission allows. Until publication, an independent
home has only the evidence visible in Jira.
A scoped Jira read records the evidence for an outstanding choice token.
A later observation of changed work retires that token, including while a
worker is publishing a vote, after reopening, and while replacing a stale
vote. This also applies to a token issued before the observation history
began. When a read-only home publishes a delayed observation, the next read
checks the stored vote against all published observations, including a shorter independent
history. Ready and a refused ordinary close also record the evidence they evaluated. A selection
from an older writer can keep its verified basis when observation resumes on unchanged work.
Earlier Jira writers signed only the observations at the greatest depth.
When two different observations share a depth, a vote signed with the old
digest needs a fresh selection on upgrade. The stored token cannot establish
whether an independent shorter history reached the worker before approval.
This includes votes submitted after both clients synchronized. A linear
history keeps its existing migration rules, and a vote already signed over
the complete history remains valid on unchanged work.
A hidden prerequisite or missing enclosing call holds the
choice. People who can read the root can still show it and its visible children.
Restoring access to unchanged work restores eligibility. An editor can finish
a migration whose receipt a read-only user could not publish.

The worker's submitted token stays in `ChoiceRecord.basis`. A migration
can add `verifiedBasis` for work it authenticated. A withdrawn vote
carries `retired: true`. An unresolved historical publication or conflict
carries `requiresReopen: true` until a worker explicitly reopens the choice.

Beads saves its initial native inventory before fetching exact issue records.
A retry uses that inventory and the complete saved revision map. A changed
issue cannot authenticate a historical vote against its new contents.
Acknowledgement followed by an unavailable issue read retains the lease for
retry. A successful read can identify the native link or establish its
absence. An identified link contributes the same ID before and after its
receipt is saved, including a duplicate link already checked by a worker.
Recovery retains the Jira site and issue when upgrading a lease, so a second
interruption can be retried from the originating home.
A field edit publishes one revision with the edit. Its later repair preserves a
valid selection made against those already-visible fields.
Post-write cycle reports use committed relationships. Pending proposals participate
only in admission. Each discovered child is checked against its exact parent.
Parent recovery files include the normalized Jira site and the child key.
If a native writer
introduces a cycle, dotdiw reports the existing link ID, preserves the link and
repairs stale choices. The same applies on retry. A caller can use an explicit
dependency removal to resolve the conflict.
Each Jira link removal records the native link ID before deleting it. That receipt
retires a choice basis only once the link is gone.

Jira submits an assignee with the other editable fields. A workflow transition
receives the explicitly requested fields its screen accepts, including supplied
values that already match the issue. Remaining fields go in the following
edit. A required parent travels in the transition even when the request also
removes dependencies. Jira saves any removal needed to make that parent safe
or to admit the start or assignment, then checks the graph again. A later
failure identifies those saved removals. An unsafe optional parent waits for
its conflicting dependencies to be removed. Removals unrelated to admission
wait for transition acknowledgement. Both paths report an unknown assignee
as `assignee-not-found`. If Jira
keeps a required parent after accepting a revision, stale choices reopen.
If a later write fails, the response identifies the
issue and reports its current state when Jira can read it.

An existing decision from the original format keeps its outcome when its
recorded inputs still match. A new read supplies the current versioned
basis for the next write. On first access to an older Beads workspace,
dotdiw captures native issue revisions under the store in
`.beads/dotdiw-legacy-choice-revisions.json`. The first upgrade of choices
that depend on calls records their verified work in
`.beads/dotdiw-choice-work-bases.json`. Keep both files with the store. A run omitted from one Beads listing can
be migrated when it becomes visible. Local reports a busy store if the first
upgrade read times out on a writer. Retry after the writer finishes.
A changed native revision retires the earlier decision, even if the fields
return to their previous values. Jira identifies legacy claim groups in the
issue properties. Local uses the revision recorded on subsequent writes.
Keep different runs and independent calls separate. Never infer that
verification was performed from a stored outcome.

Local commits the state change atomically. Beads and Jira append a unique
pending choice record before resetting work, publish that same record only
afterward, and read it back. Pending writes enable no branch; a retry resumes
the existing record. Concurrent incompatible published outcomes for one basis
are conflicted, enabling nothing until an explicit reopening. Jira reads the
run's recorded member IDs directly to hold these rules across search lag.
Publish members as each create succeeds. A scoped read also discovers members by immutable run metadata and the recent-write journal. This covers interrupted pours and later additions, including members that have moved under a different parent. A consumer checks later calls on its prerequisite run before choosing or closing. For both ordinary and choice runs, CreateItem obtains a Jira issue key and writes its scope on the root before attaching the issue to the run. If that publication fails, the response names the created issue in `madeId`. A consumer that can see the root entry before the issue metadata arrives holds the decision. A complete listing names the run and issue when the two records disagree or a recorded caller is inaccessible. A reader that verifies an older member also records its scope. If the reader cannot write to the root, its dotdiw home keeps that evidence for later reads. Execution can exclude an unavailable child of a confirmed inactive call, while a complete run listing still requires that child. Scoped lists retain the shared parent-key
normalization, open-first order and limit. Ordinary list and ready records
include the same revision as show, including after the recent-write cache expires.
Jira uses search metadata to discover consumers and hydrates only reached
choice runs. An ordinary edit does not fetch an unreadable ordinary dependent
just to find out whether it has a choice. If a confirmed edit is followed by a
failure invalidating required choice work, the failure names the saved issue
and includes its confirmed record.
The shared conformance scenario checks choices and picks separately. Each
check verifies that an adapter without the capability refuses the operation.

### Optional picks (interface 4)

Advertise `picks=true` only when the adapter implements
`operation.record-pick` and every managed work operation enforces the
current accepted report and the exact pick task's completion. Persist the
report on the run root before closing the pick task, or commit both in one
write. An accepted report with an open pick task still holds later work.
Retry the same terminal result against the same basis without replacing the
original evidence reference or adding a second report.
Keep a filter report pending until the exact pick task and the containing
root are confirmed closed. Leave skipped work open and retain native
blockers on required work during settlement.
The `picks` capability includes formulas that combine picks and a choice.
The `choices` capability governs formulas with choices alone.

### Beads setup

Build the Beads CLI from the `v1.4.0-rc.4` source release and put that
`bd` first on `PATH`. Initialize the workspace in embedded mode and build
the companion against a clean checkout of the same release.

```sh
(cd /path/to/beads-1.4.0-rc.4 && CGO_ENABLED=1 go build -tags=gms_pure_go -o /absolute/pinned/bin/bd ./cmd/bd)
trackers/beads-picks/build.sh /path/to/beads-1.4.0-rc.4 /absolute/pinned/bin/dotdiw-beads-picks
export PATH=/absolute/pinned/bin:$PATH
export DOTDIW_BEADS_PICK_BRIDGE=/absolute/pinned/bin/dotdiw-beads-picks
python -m unittest test_promise
```

Beads verifies the pinned 1.4.0-rc.4 CLI, embedded store and matching companion
before advertising picks or starting a public pour. Build the companion with
`trackers/beads-picks/build.sh` against the clean Beads source for that version.
Put the executable on `PATH` as `dotdiw-beads-picks` or set
`DOTDIW_BEADS_PICK_BRIDGE` to its absolute path. Activation checks the complete
inventory and releases the pour guard in one native transaction. Flat and
guarded pours bind each parent, prerequisite and caller to the issue allocated
for that role. The companion is required before allocation. A legacy run with
an incomplete required inventory stays held until its membership can be
verified. Embedded storage records revisions for each issue's parent and dependency changes,
including writes from a native process with event journaling disabled.
Activated workspaces keep structured terminal routing even if the companion
is removed.

The companion keeps prefixed messages, and the marks expunging leaves of them,
in bd's `local_metadata`, which Beads keeps dolt_ignored: no Dolt commit,
push or pull carries them, and they stay on the clone that took them. One
submission reserves one native ID, for a comment or a prefixed message alike,
so a submission can never name both. A companion that answers
`comment-probe` with less than `dotdiw-beads-comments-v4` posts comments only,
and dotdiw then refuses prefixes and expunging.

For a reopened member, prune completed run roots and released guards by ID.
Keep the member's recorded prerequisites, including nested steps of a caller.
An unavailable prerequisite keeps the reopened work held.

#### Recover a legacy Beads inventory

Use the original pour receipt and formula to supply **every original native
member ID** and the original in-run prerequisites of each member. Use an empty
array for a step with none. An inventory reconstructed from the current listing
can miss a deleted step. The command checks the supplied inventory against
native items and edges in one transaction and keeps existing work and claims.

```sh
dotdiw-beads-picks adopt-inventory /absolute/workspace/.beads tracker-actor <<'JSON'
{"root":"work-abc","members":{"work-abc.1":[],"work-abc.2":["work-abc.1"]}}
JSON
```

This recovery command supports legacy runs without picks. For a nested call,
include the caller and its original nested steps in `members`. The command
verifies the in-run dependencies and caller links against the original guard release in Dolt
history. Flat legacy recovery also requires the workspace's original
`witness.jsonl` entry for the completed pour. Supply `publicationCommit` from
the Dolt commit that created its final witnessed member. Without that
witness, the run stays held. List later authored attachments in `later`.
The verifier checks whether they belonged to the run at publication, even
when the issue was created independently.
Once verified, the original member and prerequisite inventory is fixed. Only
those original members can fill the formula's verification slots or appear as
formula calls. Changes to an original member's step ID or caller withhold run
verification.
Restore any missing original member or prerequisite before retrying recovery.

Reuse the same `correlationId` on `PourProcedure` or `PourSteps` retries to
recover the original root, guard and steps. A published receipt can be replayed
in a read-only workspace. A partial receipt puts addresses awaiting identity
verification in `lastKnownAllocations`. Its ordinary root, guard, steps and
calls identify verified allocations. A failed CLI pour prints its attempt ID. If the attempt
is damaged, run `dotdiw-beads-picks retire-pour /absolute/workspace/.beads <attempt>`
before pouring again. Retirement recovers the native allocation IDs and
archives the partial receipt. For a published run, it also records the
original root and any missing or replaced allocation, including the guard. Native issues remain
available for inspection.

Resuming a Beads migration that still needs to write to a mapped copy
requires the original allocation receipt. A mapped key alone cannot verify
which issue received the original migration. A confirmed rename updates the
mapping. Deletion recovery checks the committed removal of the original
allocation in Dolt history, following native renames and metadata edits.
Deletions committed in a batch use the same check. A reverted deletion keeps
the mapping held while the original copy survives.
If the issue's identity can no longer be traced, migration leaves
the mapping in place and refuses to create a replacement.

### Jira picks

The Jira adapter can pour and read picks and record undetermined observations
in projects with Epic and Task issue types. The Jira REST API supplies current
children and changelogs for known issue IDs. Search can omit a detached sign-off
before it has been discovered. The shipped adapter holds pass and filter-out
before any write because it cannot attest to that history. Prior terminal
receipts remain visible as unverified history and cannot authorize work.
Teams use their existing release exception process for fresh manual approval.
When Jira applies a transition and its reply is lost, an exact read can confirm
the native status and identify a known blocker. The response withholds a
closure witness until evidence has been verified.

Before pouring an inline pick run, Beads enables its embedded store's native
event journal and disables automatic pruning. The companion versions each
issue's own parent and child relationships from that history. A close uses the
native coordination fence while leaving the accepted evidence revision intact.

Work inherits holds through its native parent, verified caller, and the
attachments of its run root. This includes cancelled branches and explicit
pick requirements. Reports retain attachment revisions even if a run returns
to its previous parent. A Jira child with an unreadable declared parent stays
held until the parent can be verified.

In Jira, an external approval linked directly to the owning run root is a
condition for closing that root. To prevent a poured member from being assigned
or started until the approval clears, make the member or its enclosing caller
depend on the approval. The run ETag covers the root's settlement evidence as
well as the members' eligibility.

The comparison must cover the revisions of the evidence used to authorize
the decision. A conditional write confined to the root can arbitrate
competing reports while still accepting one against a changed prerequisite.
Adapters with picks use structured tracker operations for managed commands,
including ready and close. Native execution options such as `--claim-next`
are refused on that path.

## Shipping it

A tracker ships as a package.

- **The name.** The package is named `dotdiw-tracker-<name>`, and so is its
  repository if it has its own. dotdiw never reads that name. It is there so
  people can find the tracker.
- **The file.** One file, `<name>.py`, that imports only the standard library,
  because it runs in dotdiw's own interpreter. A tracker written in another
  language ships a small module that calls its binary with JSON.
- **The place.** A package installs the file under `share/dotdiw/trackers/`.
  A copy in your home directory overrides it while you try a change, and
  copying the file to `~/.dotdiw/trackers/` works with no package at all.
- **The proof.** Compatible means `dotdiw tracker check` passes thirteen of thirteen.
  There is no central list of trackers to join. Run the check by path in your
  CI.
- **The interface.** `info.interface` in the table holds the number of the
  interface the file was written for. When dotdiw raises that number, it refuses
  a file written for the old one, in one line that names it, and the author ships
  a new version. From 1.0.0, dotdiw spoke interface 2: an item's kind is root
  or task, `create-item` takes no kind, and a root keeps its description and
  `verifyUsing`. From 3.0.0, it speaks interface 3: the requests carry data
  alone, with no `path`, `arguments` or `terminal`, and the answers carry no
  `printed`; every create and pour answers its record. From 4.0.0, it speaks
  interface 4: an item poured for a step keeps the step's id, its claim and
  its run, `record-values` sets a claim's values or declines them all as
  `unsupported`, `show-item`, `list-items` and
  `create-item` carry step, claim, values and run, `list-items` lists a run,
  and the check proves all four. A file written for 1, 2 or 3 is refused.
- **Trust.** An installed tracker's code runs with your rights whenever dotdiw
  loads it, and `dotdiw tracker list` loads every file it finds. A repository
  cannot make dotdiw run its code: dotdiw loads a file from one only when you
  pass its path to `dotdiw tracker check`, and the choice of tracker lives in
  `.git/config`, which is not committed.

A Homebrew formula, in a tap of your own:

    class DotdiwTrackerAcme < Formula
      desc "Acme tracker for dotdiw"
      homepage "https://example.invalid/dotdiw-tracker-acme"
      url "https://example.invalid/dotdiw-tracker-acme/archive/refs/tags/v0.1.0.tar.gz"
      sha256 "<the sha256 of that tarball>"
      license "Apache-2.0"

      depends_on "adimpression/tap/dotdiw"

      def install
        (share/"dotdiw/trackers").install "acme.py"
      end

      test do
        assert_match "acme passed", shell_output("dotdiw tracker check acme")
      end
    end

The package depends on dotdiw and never the other way, since Homebrew refuses a
cycle. A tracker over a network cannot reach its service under `brew test`, so
its test block runs `dotdiw tracker list`, looks for its name and for no
`did not load`, and its check runs in CI against a stub.

Tell people to install it by naming both packages:

    brew install adimpression/tap/dotdiw <your-tap>/dotdiw-tracker-acme

Homebrew loads a dependency from a tap only if that formula is trusted, and naming
a formula in `brew install` trusts it. On a machine that never installed dotdiw by
name, your package alone is refused.

Jira is a registered trademark of Atlassian Pty Ltd.
