# Tracker TCK

There are two gates. CUE evaluates both. The first uses no tracker, Python or
Git. The second submits the generated calls to the typed POA door and validates
the returned evidence in CUE. Any incomplete or rejected case fails the full
invocation with exit code 1.

## Run the CUE model and check histories

Run these commands from the repository root with CUE 0.11 or later on the path.

```sh
cue export ./tck -e modelGate
cue export ./tck -e cases
cue vet ./tck tck/examples/history.yaml -d '#TrackerHistory' -c
cue vet ./tck /path/to/tracker-history.yaml -d '#TrackerHistory' -c
```

`modelGate` evaluates the behavioral laws over the model's finite domains and
checks that generated paths cover the surface. `cases` makes each generated
request and its acceptance conditions visible. Neither reads an adapter.

A standalone history records an initial snapshot and a sequence of POA
requests, replies and observed saved snapshots. See [history.yaml](examples/history.yaml).
CUE checks each event against the previous saved state. An invalid closure,
a missing required field, or an unreported change to another task fails the
history. The history schema accepts the core item, dependency, readiness and
claim transitions it models. An operation outside that schema fails validation.
The generated POA suite separately exercises the wider product surface.

## Certify an adapter

```sh
python3 tck/run.py --tracker local --jobs 4
python3 tck/run.py --tracker beads --jobs 4
python3 tck/run.py --tracker jira --jira-fixture --jobs 4
python3 tck/run.py --tracker acme --adapter ./acme.py --prefix ACME-TCK --peer local
```

Install the selected tracker's dependencies first. Beads needs the pinned
checked writer for status changes and pours. Local uses Beads as its migration
peer by default. Other trackers use Local. Keep the selected adapter's normal
credentials in the environment for a hosted test. Reserve isolated projects
matching the supplied prefix and the five-digit case number before starting a
hosted run. The bundled Jira fixture supplies those projects in a loopback
service. It exercises the adapter's real transport and is separate from the
actual site.

`--plan` displays the case inventory and uncovered operation IDs. A targeted
run such as `--select 'claim-write*'` produces diagnostic results without a
certificate. `--evidence /tmp/tck.json` saves the executed requests, replies
and the result. Each case starts in its own scratch checkout and tracker
namespace. Tracker state changes come from POA calls.

Recheck captured replies as data, without the runner or tracker.

```sh
cue export ./tck /tmp/tck.json -e coverage
cue export ./tck /tmp/tck.json -e verified
```

## Maintaining the contract

- `surface.cue` defines the operation surface. The runner supplies the installed
  IDL as data for comparison. CUE rejects changes to the request, response or
  operation contract fingerprint before executing tracker cases.
- `order.cue` emits every linear extension of each declared precedence relation.
  A dependency constrains scheduling only where one operation genuinely needs
  another's output. Refused attempts remain part of the event set.
- `model.cue` contains the reusable work, choice, evidence, claim, discussion and
  migration laws and the independent model checks.
- `history.cue` constrains saved state between consecutive observations.
- The scenario files compose those rules with requests and assertions.
  `schema.cue` binds each expected observation to the real POA result and
  requires every planned call to appear once in its expected order.

Certification covers the named IDL and the CUE rules and path families present
in this revision. Each family exhausts its declared parameters and orderings.
A new behavior needs a CUE rule and generated path, even when POA fields stay
the same. Separate native scheduling and network failures need a POA-visible
way to arrange or observe them before the TCK can certify them.
