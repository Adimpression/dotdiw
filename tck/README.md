# Tracker TCK

The TCK proves three things, each in CUE:

1. **The whole POA surface is exercised.** The surface is computed from the
   product's IDL (`operation-idl.json`), not copied into the TCK. Every
   operation must be called by some generated case (`missing` is empty), and
   every request sent and reply received is held to the IDL type of the
   operation called (`typed.cue`).
2. **CUE covers and validates every path.** The path families are derived from
   the IDL, the product model it names and the event-structure contract it
   names. Each path is an obligation with an id. Before anything runs,
   `plannedPaths` must account for all of them: each is witnessed by a
   generated case or acknowledged with a reason. An acknowledgment that a case
   witnesses after all, or that names no path, fails the plan.
3. **A tracker covers those paths, mechanically.** After a run,
   `observedPaths` recomputes the witnesses from what the tracker answered
   and from the door's witness log, not from what the cases claim. A step
   counts only if its call completed, a refusal only if the call was refused,
   and an event-structure class only if the witness log records it.

## How paths are derived

The derivation follows the order theory of posets.

- **Journeys.** The model numbers each journey's steps with `sequence`. Equal
  numbers tie, so a journey is a weak order: a chain of antichains. Its paths
  are its linear extensions, `∏ k!` of them for tie groups of size `k`
  (`#WeakOrderPaths` in `order.cue`).
- **Lifecycles.** A lifecycle's transitions give a reachability preorder. It
  is a partial order exactly when it has no cycle; the provider lifecycle has
  one. The paths are the maximal walks that use no transition twice (`#Walk`),
  together with every transition and every forbidden transition the model
  declares.
- **Traces.** A golden trace's events are a weak order of steps (an event that
  names several steps ties them). An anti trace is a path the product must not
  take.
- **The event structure.** The contract is a prime event structure: event
  classes, a causality order between them and a conflict relation. Each class,
  causal relation, conflict and declared story (valid or not) is an obligation.
  `cesc.cue` classifies a witness log and decides its story: valid,
  incomplete, conflicted or invalid. The contract's own fixtures must come out
  as the contract says before any tracker is run.
- **Reasons.** Each operation's response type lists, as an enum, the
  reasons its reply may give. Every (operation, reason) pair is an
  obligation, witnessed by a reply that gave that reason.
  `refusals.cue` provokes the reasons that one setup provokes for every
  operation that declares them (an id that names no item; a checkout nothing
  has adopted), generating each request from the IDL's request type.
- **Calls.** The IDL's call graph is closed transitively in CUE and must be a
  strict partial order. A call edge is not observable at the door, so the edge
  kind is acknowledged; the closure still decides which operations may make a
  transition or take a step on behalf of the one called.

A run realizes a path when its projection onto the path's letters equals the
path: other steps may come between, but the path's own steps appear in its
order (`#Projection`).

A tracker may lack a capability the product makes optional: choices, picks,
messages, or a scratch target for `check-tracker`. The runner reads what the
tracker declares, and a path that needs a missing capability is out of
profile: counted apart, never witnessed, and it never certifies. Its case
still runs the path's other steps. The probe also describes the migration
peer: a peer that says it cannot recover allocations (Beads without its
checked writer) is expected to refuse a retried move. Reasons follow the profile both ways: a
tracker with choices can never give `choice-unsupported`, and one without
answers the operations that need choices only as `unsupported`.

`journeys.cue` turns each path into a case: the calls that take its steps in
order, with whatever each step needs set up first. The tags on each call
(`steps`, `transition`, `cesc`, `rejects`) are themselves checked against the
IDL before anything runs (`tagsDeclared`). A call may claim only a step that it,
or an operation it calls, traces, and only a transition bound to such an
operation.

Some laws hold only between workers: a submission or a pour's name that two
workers use at the same moment is taken once. A call with `worker: "second"`
is made by a second worker, and calls that share a `race` label are made at
the same moment, each by a worker process of its own, released together once
all are ready. Where the tracker names a store on this machine
(`sharedStore`), the second worker is another process sharing it; where the
tracker is a site, it stands for another machine, with a home of its own. A
case's `races` say how many of the raced calls the tracker may take, the
reasons it must refuse every other with, and the paths that must agree across
the calls it took (`#CheckRace`).

## Run it

Run these from the repository root with CUE 0.11 on the path.

```sh
python3 tck/run.py --tracker local --plan
python3 tck/run.py --tracker local --jobs 6 --evidence /tmp/tck.json
python3 tck/run.py --tracker beads --jobs 6
python3 tck/run.py --tracker jira --jira-fixture --jobs 6
python3 tck/run.py --tracker acme --adapter ./acme.py --prefix ACME-TCK --peer local
```

`--plan` prints the generated cases, the operations no case calls and the
planned path accounting. It exits 1 if an operation is uncalled or a path is
unaccounted for. A run prints the certificate: the passed and certified
verdicts, the observed path accounting, and the SHA-256 of every input file
(the IDL, the model, the contract and its fixtures), so a certificate names
exactly what it certifies. `--select 'journey-*'` runs a diagnostic subset,
which never certifies.

Install the selected tracker's dependencies first. Beads needs the pinned
checked writer for status changes and pours. Local uses Beads as its migration
peer by default; other trackers use Local. Keep the adapter's normal
credentials in the environment for a hosted test, and reserve isolated
projects matching the prefix and the five-digit case number. The bundled Jira
fixture supplies those projects in a loopback service.

The CUE alone, without a tracker:

```sh
IN="operation-idl.json poa/product-model.yaml contracts/named-work-found-its-procedure.cesc.yaml events/*.jsonl"
cue export ./tck $IN --with-context -l input: -l 'path.Base(filename)' --list > /tmp/plan.json
cue export ./tck $IN --with-context -l input: -l 'path.Base(filename)' --list -e plannedPaths.summary
cue export ./tck $IN tck/examples/history.yaml --with-context -l input: -l 'path.Base(filename)' --list -e histories
```

Every input is data placed under `input` by file name. A saved tracker
history (a document with `initial` and `events`) given as an input is held
to the laws of `history.cue`. Exporting the whole package checks every gate; the runner does exactly that, and a run passed
when the export succeeds. A saved evidence file (`--evidence`) is a report:
add it to the inputs to recheck a run's `verified`, `certification` and
`observedPaths` without the tracker.

Export the whole package or a single field, never a list or struct of
fields: CUE 0.11 evaluates such a value again, and references inside it can
be left incomplete, failing checks that hold. Each `-e` is a separate
evaluation of the whole package.

One evaluation with a full run's evidence takes about 25 seconds and roughly
10 GB of memory, so the typed checks run as their own, smaller evaluation.

## Files

- `idl.cue` reads the inputs, checks the IDL against its model (`idlSource`),
  computes the surface and checks that no id is reused (`idsUnique`).
  `idlDeviations` names where the product's replies differ from a declared
  type, with the shape checked instead; every entry is reported, and the TCK
  never edits the IDL.
- `typed.cue` holds requests and replies to the IDL's types.
- `order.cue` has the order-theoretic tools: weak-order linear extensions,
  walks, projection.
- `paths.cue` derives the obligations, decides what a run witnesses and
  accounts for every obligation. `acknowledged.cue` says why each path without
  a witness has none.
- `journeys.cue` generates a case for every path, and `refusals.cue` the
  refusal cases.
- `cesc.cue` classifies witness logs against the event-structure contract.
- `schema.cue` binds each expected observation to the real POA reply.
  `model.cue` holds the work, choice, evidence, claim, discussion and
  migration laws, and `history.cue` constrains saved state between
  observations. The other `.cue` files are the hand-written scenarios.

`run-tracker-tck-against.formula.toml` holds the steps of a run, so that
`dotdiw create` surfaces them for work that runs the TCK.

A new behaviour needs a path in the IDL or its model, and a case that takes
it; when no case can, an acknowledgment that says why.
