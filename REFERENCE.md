# dotdiw reference

This page lists everything dotdiw does, exactly: every command and option,
every key of a formula file, and the rules that runs, choices, picks, messages,
trackers and the gRPC server follow. The [README](README.md) explains what each
feature is for and walks through using it. This page describes dotdiw 6.2.5.

- [Commands](#commands)
- [Formula files](#formula-files)
- [Discovery](#discovery)
- [Runs](#runs)
- [Choices](#choices)
- [Picks](#picks)
- [Messages](#messages)
- [Trackers](#trackers)
- [Formula providers](#formula-providers)
- [gRPC server](#grpc-server)
- [Files](#files)
- [Environment variables](#environment-variables)
- [Exit codes](#exit-codes)
- [The promise, written down](#the-promise-written-down)
- [Working on dotdiw](#working-on-dotdiw)

## Commands

### Rules for every command

- **Which tracker.** A command runs against one tracker, taken from the first
  of these that is set: `--tracker <name>` (or `--tracker=<name>`, anywhere on
  the line), `DOTDIW_TRACKER`, then the checkout's `dotdiw.tracker` setting.
  `--tracker` with no name exits 2.
- **Adoption.** `create`, `formula pour` and the tracker's commands need a
  checkout adopted with [`dotdiw init`](#dotdiw-init). Until then they exit 1,
  and say so in one line.
- **Leftovers from an earlier version.** While a checkout still holds what an
  earlier version left, every command except `init`, `learn`, `--version`,
  `serve` and the `--help` of dotdiw's own commands refuses in one line until
  `dotdiw init` puts it right.
- **Help.** `--help` (or `-h`) after `init`, `create`, `check`, `claim`,
  `choice`, `pick`, `message`, `messages`, `messages read`,
  `messages expunge`, `comment`,
  `comments`, `formula pour`, `mol pour`, `tracker`, `tracker migrate` or
  `serve` prints that command's usage and purpose. After any other command it
  goes to the tracker. Under the local tracker, `dotdiw --help` prints what bare
  `dotdiw` prints.
- **Flags.** dotdiw's own commands accept `--flag value` and `--flag=value`.
  An unknown flag, a flag with no value, or one word too many is refused with
  exit 2 and the usage line. Quote words that belong together.
- **`--json`** prints the answer as data, on the commands that take it.

| Command | What it does |
|---|---|
| [`dotdiw`, `dotdiw learn`](#dotdiw-learn) | Print the project's conventions |
| [`dotdiw --version`](#dotdiw---version) | Print dotdiw's version and the tracker's |
| [`dotdiw init`](#dotdiw-init) | Adopt the checkout, or put right what an earlier version left |
| [`dotdiw create`](#dotdiw-create) | Create an item and list the formulas that may apply |
| [`dotdiw formula`](#dotdiw-formula) | Write, list, show and pour formulas; manage providers |
| [`dotdiw check`](#dotdiw-check) | Check every formula and the conventions |
| [`dotdiw claim`](#dotdiw-claim) | Record what a step found, and read the run back |
| [`dotdiw choice`](#dotdiw-choice) | Read or record a run's choice |
| [`dotdiw pick`](#dotdiw-pick) | Read or report an inline pick |
| [`dotdiw message`, `messages`](#dotdiw-message-and-messages) | Post, read and expunge task messages |
| [`dotdiw tracker`](#dotdiw-tracker) | List, choose, check, write and migrate trackers |
| [`dotdiw serve`](#dotdiw-serve) | Serve the operations over gRPC |
| [Tracker commands](#tracker-commands) | `list`, `ready`, `show`, `close`, `update`, `dep`, and the tracker's own |

### `dotdiw learn`

`dotdiw` with no arguments, or `dotdiw learn`, prints the conventions: how work
starts, and how formulas are written, shared and found. It needs no adoption.

### `dotdiw --version`

Also `-V` and `version`, given alone. The first line is `dotdiw <version>`. A
second line, `tracker <name> <version>`, names the checkout's tracker when the
tracker reports a version.

### `dotdiw init`

```
dotdiw init [--tracker <name>] [-p <prefix> | --prefix <prefix>]
```

- Writes two settings into the checkout's `.git/config`: `dotdiw.workspace`, a
  random key, and `dotdiw.tracker`, the tracker this checkout uses (`local`
  unless `--tracker` names another).
- The tracker's state lives under `~/.dotdiw/<key>/`. Nothing of the tracker's
  goes into the repository: no files, no hooks, no remote, no commit.
- Writes dotdiw's convention into `CLAUDE.md` and `AGENTS.md` and prints the
  command that commits them. Those two files are yours to commit.
- `--prefix` sets the prefix of item IDs when the store is created. The local
  tracker defaults to the checkout directory's name, lowercased, with every run
  of other characters turned into a hyphen. Under beads the prefix goes to
  `bd init`; under Jira it is the project key.
- The key survives moving the checkout, and worktrees share it. A fresh clone
  has none, so each clone runs `dotdiw init` once; `create` says so until it
  has.
- Refuses outside a git repository.
- One adoption of a checkout runs at a time. Two `init`s at once leave one
  workspace, and a `tracker use` made while `init` runs is not undone.

In a checkout an earlier version adopted, `init` also brings it up to date:

- unsets bd's hooks path;
- makes a tracker under the home, with the same prefix, for one kept in the tree;
- writes `dotdiw.tracker` for a checkout adopted before there was a choice;
- has the tracker bring an older store up to date.

Earlier tasks kept in the tree are not carried over. dotdiw says so once, and
names the one command that removes the unused `.beads/` directory. It never runs
that command and never edits the old copy. If any step cannot be done, `init`
stops in one line and adopts nothing.

### `dotdiw create`

```
dotdiw create <title> [-p <0-4>] [--parent <id>] [-d <description>] [--json] [-q]
```

| Option | Meaning |
|---|---|
| `-p`, `--priority` | Priority 0 to 4, written `2` or `P2`. The default is 2. |
| `--parent` | Create the item as a child of `<id>`. |
| `-d`, `--description` | The item's description. |
| `--json` | Print the created item as data. Lists no formulas. |
| `-q`, `--quiet`, `--silent` | List no formulas. |

After creating the item, `create` lists the formulas that match its title (see
[Discovery](#discovery)) and the command that pours the first. Set
`DOTDIW_NO_HINTS` to any value to turn the list off. It also says, as `check`
would, when the project has carried out a procedure by hand that no formula
declares, with the `formula new --from` line that writes it down, and names the
first three formula problems.

### `dotdiw formula`

```
dotdiw formula new <title> [--at <directory>] [--from <id>]
dotdiw formula list [--json]
dotdiw formula show <formula>
dotdiw formula pour <formula> [--name <name>] [--json]
dotdiw mol pour <formula> [--name <name>] [--json]
dotdiw formula provider register <name> <module> [--at <location>]
dotdiw formula provider list
dotdiw formula provider remove <name>
```

| Subcommand | What it does |
|---|---|
| `new` | Writes `<title as a slug>.formula.toml` in `--at`, or in the current directory, and refuses to overwrite a file. It seeds `examples` with titles this work has been given here and leaves the description and steps for you. `--from <id>` takes the steps from an item's ordered children instead; it refuses an item from a choice run or a pick run. |
| `list` | Every formula the checkout and the registered providers hold, and where each comes from. |
| `show` | One formula. An ID that names no formula goes to the tracker. |
| `pour` | Instantiates a formula as a run (see [Runs](#runs)). `--name` makes it the one run under that name (see [Named runs](#named-runs)). `mol pour` is the older spelling. |
| `provider` | See [Formula providers](#formula-providers). |

A formula is named by its ID first, then by a path exactly as given, then by a
file's name up to its first dot, and last by the final part of a path, up to
its first dot, as an ID or a file's name. An ID that carries a provider's
suffix names that provider's formula or nothing. If two formulas match at the
same stage, the command is refused and names both.

### `dotdiw check`

`dotdiw check` takes no options. It exits 0 when it finds nothing and 1 when
it names a problem. It names:

- a formula that HEAD does not hold, because it is new, only staged, or under
  an ignored directory, so nobody else can see it;
- a formula that does not parse;
- a formula in `~/.beads/formulas`, which the tracker finds and nobody else
  does;
- a description of fewer than 12 words;
- a formula that still contains `TODO`;
- fewer than 3 examples;
- an example that does not retrieve its own formula;
- a `verify-using` value it cannot read, and a file of this repository that one
  names but git does not track;
- a claim it cannot read, and a `verify-using` placeholder that names no
  claimed slot;
- a calling step that declares a claim, and a `formula` that is not text;
- a malformed pick, and picks in a file not named `*.formula-picks.*`;
- a choice it cannot read;
- a local formula whose ID ends in a registered or removed provider's suffix;
- a procedure carried out by hand that no formula declares.

For a provider's formulas, `check` tests only that each example retrieves its
formula; the rest is the provider's to keep.

### `dotdiw claim`

```
dotdiw claim <id> [<label>: <value> ...] [--json]
```

Records values on a step that declares a claim, then prints the run (see
[Claims](#claims)). Each argument is one `label: value` line. With no
arguments, the lines come from standard input when it is not a terminal.

- A line that is not `label: value`, with the label in lowercase kebab-case,
  refuses the whole input: nothing is recorded, and the exit is 2.
- Values given for an item that declares no claim, the run's root included,
  are refused with exit 1, and nothing is recorded.
- With no values, any item of the run reads the run back.

```bash
dotdiw claim <id> 'name: v2.4.0' 'commit: 9f3c2ab'
```

### `dotdiw choice`

```
dotdiw choice <id> [<outcome> | --outcome <name> | --reopen] [--basis <basis>] [--json]
```

`<id>` is a run's root or a calling step. With no outcome, the command reads
the choice. With an outcome and `--basis`, it records the outcome.
`--reopen --basis <basis>` reopens the choice. See [Choices](#choices).

### `dotdiw pick`

```
dotdiw pick <id> [--json]
dotdiw pick <id> <result> --basis <basis> [--evidence <ref> --evidence-version <version> --observed-at <time>] [--json]
```

`<id>` is a pick's task or a run's root. A result is `pass`, `filter-out` or
`undetermined`. Evidence is given only with a result, and its three options
together. See [Picks](#picks).

### `dotdiw message` and `messages`

```
dotdiw message <id> <body | -> [--prefix <prefix>] [--submission-id <id>] [--json]
dotdiw message <id> --body <text> [--prefix <prefix>] [--submission-id <id>] [--json]
dotdiw messages [<id>] [--tree] [--from <sender>] [--cursor <cursor>] [--limit <n>] [--json]
dotdiw messages <id> --all [--prefix <prefix>] [--cursor <cursor>] [--limit <n>] [--json]
dotdiw messages <id> --message <message-id> [--json]
dotdiw messages read [<id>] [--tree] [--from <sender>] [--cursor <cursor>] [--limit <n>] [--json]
dotdiw messages expunge <id> --message <message-id> [--json]
```

| Option | Meaning |
|---|---|
| `-` as the body | Read the body from standard input, byte for byte, line endings included. |
| `--body` | The body, given as a flag instead of a word. |
| `--prefix` | Posting, files the message under a prefix of its own, as `diary:` or `log:`. Reading with `--all`, shows only the messages under that prefix. See [Prefixed messages](#prefixed-messages). |
| `--submission-id` | Makes a retry safe: a post repeated with the same ID is recorded once. A random ID is used when none is given. |
| `--tree` | The task and its descendants. |
| `--from` (or `--author`) | Only messages whose sender's display name or native account ID is exactly this. |
| `--all` | The task's whole history, read or not. |
| `--message` | One message, by its ID. |
| `--cursor`, `--limit` | Page through the answer. `--limit` is a number. |

`--all` and `--message` need one task and take neither `--from` nor `--tree`.
`--message` takes neither `--cursor` nor `--limit`. On a read, `--prefix`
needs `--all`: a prefixed message is never unread. `messages expunge` takes
the task and the message's ID; see [Expunging](#expunging). `dotdiw comment` is an
older spelling of `message`, and `dotdiw comments <id> [--comment <id>]` of
reading a task's whole history; both remain for existing scripts. See
[Messages](#messages).

### `dotdiw tracker`

```
dotdiw tracker list
dotdiw tracker use <name>
dotdiw tracker check <name | path/to/<name>.py>
dotdiw tracker new <name> [--at <directory>]
dotdiw tracker migrate <from> <to> [--deleted <id>]... [--source-gone <id>]... [--from-store <store>] [--to-store <store>]
```

| Subcommand | What it does |
|---|---|
| `list` | The registered trackers, their versions, where each comes from, and which this checkout uses. |
| `use` | Switches this checkout to another tracker. The work in the old one stays there. |
| `check` | Runs the scenario that defines an adapter against a tracker, or against an adapter file before it is installed (a path, or a name ending in `.py`), and says what fails. |
| `new` | Writes `<name>.py`, the file a tracker of your own starts from, in `--at` or the current directory. |
| `migrate` | Moves the checkout's items from one tracker to another. See [Moving work](#moving-work). |

### `dotdiw serve`

```
dotdiw serve [--address <host:port>]
```

Serves the operations over gRPC on `127.0.0.1:50051`, or on `--address`. Port
0 takes any free port, and the line `serve` prints on standard error names it.
It needs `grpcio` and `protobuf`, and exits 1 without them. See
[gRPC server](#grpc-server).

### Tracker commands

Every command dotdiw does not parse itself goes to the checkout's tracker.

The local tracker answers these, and refuses anything else by name with exit 1:

| Command | What it does |
|---|---|
| `list [--all] [--parent <id>] [--ready] [--json]` | Open items. `--all` includes closed ones, `--parent` keeps an item's children, `--ready` keeps ready ones. |
| `ready [--parent <id>] [--json]` | Items whose needs are closed and that no choice or pick holds. |
| `show <id> [--json]` | One item. `--json` gives `id`, `title`, `status`, `priority`, `parent`, `children`, `needs`, `assignee`, `reason`, `kind`, `etag`, `createdAt`, `updatedAt` and `allocationIdentity`. |
| `close <id>... [-r <reason> \| --reason <reason>] [--json]` | Closes items. One reason applies to every item named. Refused while a need or a child is open. |
| `update <id> [--title <title>] [-s <status>] [-p <0-4>] [--parent <id>] [-a <assignee>] [--json]` | Changes an item. The status is `open`, `in_progress` or `blocked`; to close an item, use `close`. |
| `dep add <id> <need> [--json]` | Makes `<id>` wait on `<need>`. |
| `dep remove <id> <need> [--json]` | Takes that wait off. |

Under beads, every other `bd` command passes through unchanged, interactive
prompts included, and `dotdiw --help` lists them. See [beads](#beads) for the
commands it refuses.

## Formula files

This section is the whole formula language: every key dotdiw reads, what each
may hold, what it is checked against, and what happens to anything else.

### Names and places

- A formula is a file named `<name>.formula.toml` or `<name>.formula.json`. A
  formula with picks is named `<name>.formula-picks.toml` or
  `<name>.formula-picks.json`, which older runners skip.
- TOML and JSON hold the same keys, with the same meaning. A JSON formula is
  one object; see [The same formula in JSON](#the-same-formula-in-json).
- A file that does not parse is left out: nothing can find, show or pour it,
  and `dotdiw check` names it.
- dotdiw finds formulas anywhere in the checkout. It skips directories whose
  names start with a dot and does not follow symbolic links. Nothing is
  registered or copied.
- Keep a formula next to what it is about, and commit it. A formula git does
  not hold at HEAD is found in your checkout alone, and `dotdiw check` says so.
- Formulas kept outside the checkout come through a
  [provider](#formula-providers).

### A whole formula

```toml
formula = "mol-cut-release"
description = "Cut a release of the billing service: tag the commit the tests passed on, publish the build from that tag, and record what shipped."
examples = [
  "Cut the billing release",
  "Release billing to production",
  "Ship a new version of billing",
]
verify-using = [
  "run:make smoke-test",
  "https://status.example.invalid/billing/{{ tag.name }}",
]

[[steps]]
id = "tests"
title = "Run the full test suite on the release commit"

[[steps]]
id = "tag"
title = "Tag the release commit"
needs = ["tests"]

[steps.claim]
statement = "Tagged {{ name }} at commit {{ commit }}."
"name:" = {}
"commit:" = {}

[[steps]]
id = "publish"
title = "Publish the build"
description = "From the tag, never from a branch."
needs = ["tag"]
```

Poured, this is a run of three items under a root titled `mol-cut-release`.
`publish` is ready once `tag` closes. Once
`dotdiw claim <tag item> 'name: v2.4.0' 'commit: 9f3c2ab'` records the tag, the
second `verify-using` value reads
`https://status.example.invalid/billing/v2.4.0`.

### Top-level keys

| Key | Holds | Meaning |
|---|---|---|
| `formula` | text | The formula's ID, and the title of a run's root. Without it, the ID is the file name up to its first dot. |
| `description` | text | What the procedure is, and when to use it. Matched against titles, and given to a run's root. `check` wants at least 12 words. |
| `examples` | list of text | Titles people actually type. Matched against titles. `check` wants at least 3, each retrieving its own formula. A single string counts as a list of one. |
| `keywords` | list of text | Read as `examples` when `examples` is absent or empty. |
| `verify-using` | text, or list of text | The means to prove that a run did what the formula claims. See [`verify-using`](#verify-using). |
| `choice` | table | One decision within the run. See [Choice declaration](#choice-declaration). |
| `steps` | list of tables | The steps. See [Step keys](#step-keys). |

- dotdiw requires none of these keys; `check` wants the description and the
  examples. A formula with no steps can be found and shown, but not poured.
- dotdiw reads no other key, and ignores the rest. `formula new` writes
  `version = 1` and `type = "workflow"`, which dotdiw ignores, and an ID of the
  form `mol-<slug>`.
- A description or an example that is not text is read as its text.
- An ID that ends in a hyphen and the name of a registered or removed
  [provider](#formula-providers) is that provider's: the local formula is
  reached only by its path, and `check` says to rename it.
- `check` names a file that still holds the text `TODO` anywhere. `formula new`
  leaves it in the description and the placeholder steps.

### Step keys

Each entry of `steps` is one of three kinds:

| Entry | Written with | In a run |
|---|---|---|
| A step | `id` | One item. |
| A calling step | `id` and `formula` | One item, with the called formula's steps poured within it. See [Calls](#calls). |
| A pick | `pick` alone | A condition checked during the run. See [Pick entries](#pick-entries). |

An entry that is not a table, or that has no `id` and is not a pick, is
ignored.

| Key | Holds | Meaning |
|---|---|---|
| `id` | text | Required, and unique within the formula. A number is read as its text. |
| `title` | text | The item's title. The default is the ID. |
| `description` | text | The item's description. A value that is not text is ignored. |
| `needs` | list of step IDs | The steps of this formula that must close before this one is ready. |
| `formula` | text | The formula to call, named as `formula pour` names one. See [Calls](#calls). |
| `claim` | table | What whoever does the step can assert once it is done. See [Claim declarations](#claim-declarations). |
| `when-choice` | text | Enables the step only for this outcome of the choice. Its `needs` still apply. See [Choice declaration](#choice-declaration). |
| `pick` | text | Makes the entry a pick. See [Pick entries](#pick-entries). |

- A step reads no other key: `priority`, `assignee`, `type` and the like are
  ignored.
- The order steps are written in is not an order of work. Only `needs` and
  [picks](#picks) make one step wait for another. A pour makes each step after
  what it needs, and otherwise in the order written.
- `needs` names steps of the same formula. A step that needs a calling step
  waits on everything its call pours.
- Under beads, every title is at most 500 bytes, or the pour is refused.

### What a pour refuses

`check` does not test steps against each other. `formula pour` does, and writes
nothing when one fails:

| The formula | The pour says |
|---|---|
| has no steps | `No steps to pour.` |
| has two steps with one ID | `Two steps of <formula> share the id <id>, so nothing was poured.` |
| has a step that needs an ID no step has | `<step> needs <id>, which is not a step.` |
| has steps that wait on each other | `A cycle among the steps: <ids>.` |
| has a pick or a choice it cannot read | the file, and what is wrong with it |
| calls a formula that cannot be poured, or calls that go round | the calling step, and what is wrong (see [Calls](#calls)) |

A tracker that cannot pour a call, a pick or a choice refuses a formula that
has one, before writing anything.

### Placeholders

`{{ … }}`, with or without spaces inside the braces, is read in two places and
nowhere else. A title or a description shows it as written.

- In a claim's `statement`, `{{ <slot> }}` names one of the step's own slots,
  and shows the value claimed for it.
- In a `verify-using` value, `{{ <step>.<slot> }}` names a slot of a claimed
  step: the text before the last dot is the step's ID, and the text after it
  is the slot. It is filled once the run records the value; see
  [Claims](#claims).

A placeholder that names no declared slot is a `check` problem. In a statement
it makes the claim unreadable. In `verify-using` it stays as written, and the
value is named open.

### `verify-using`

One means to a line, in one of these forms:

| Form | Example | Means |
|---|---|---|
| `run:<command>` | `run:make smoke-test` | A command to run. |
| `git+https://…#<path>`, `git+ssh://…#<path>` | `git+https://git.example.invalid/acme/shop.git#RELEASING.md` | A file in a repository. |
| A link | `https://status.example.invalid/billing` | A page to open. |
| `require:pr-release-profile <tag>` | `require:pr-release-profile {{ version.tag }}` | dotdiw's own check of a pull request's release tag and version files, used by this project's pull request formula. |

- `run:` is followed by a command, `require:pr-release-profile` by a tag, and
  `git+https://` or `git+ssh://` by `#` and a file's path. Anything else that
  begins with a scheme and `://` is a link.
- A value that is not text, spans lines, or is in none of the forms is
  dropped: it is neither shown nor kept, and `check` names it.
- A `git+` value naming a file of this checkout's own repository must name one
  git tracks, unless a placeholder is in its path; `check` names one that does
  not.

dotdiw runs none of these; the one it checks is `require:pr-release-profile`,
before it accepts a choice. It shows them when the formula is poured, and the
tracker keeps them on the run's root. Before the root closes, whoever ran the
formula proves the run with them.

### Claim declarations

```toml
[steps.claim]
statement = "Tagged {{ name }} at commit {{ commit }}."
"name:" = {}
"commit:" = {}
```

- `statement` is required, and is text that is not blank.
- Every other key is a slot: a label in lowercase kebab-case
  (`[a-z0-9]+(-[a-z0-9]+)*`) followed by a colon, holding an empty table.
- Every `{{ placeholder }}` in the statement names one of the step's slots.
- In JSON the same claim is
  `"claim": {"statement": "Tagged {{ name }} at commit {{ commit }}.", "name:": {}, "commit:": {}}`.
- A claim that cannot be read is dropped, and `check` names it: the step is
  poured without one.
- A step that calls a formula declares no claim, and a pour refuses one that
  does, read or not. A step after it claims what the call found.

### Pick entries

```toml
[[steps]]
pick = "The request concerns a renewal payment"

[[steps]]
id = "prepare-reply"
title = "Prepare the renewal reply"
```

- `pick` is the entry's only key, and its text is not blank.
- In a run, a pick is an item titled with its text. Its ID within the formula
  is `@pick:<n>`, where `n` is its place among the entries of `steps`, counting
  from 1; colons are added while a step already has that ID.
- A formula with a pick is named `*.formula-picks.toml` or
  `*.formula-picks.json`, so older runners skip it. `check` names one that is
  not.
- Where a pick stands matters: it waits for the steps before it, back to the
  previous pick, and the steps after it wait for it. See [Picks](#picks).
- A malformed pick makes the whole formula unreadable: `formula show` and
  `formula pour` refuse it and name the file, and `check` names it.

### Choice declaration

```toml
[choice]
options = ["send", "revise", "hold"]
needs = ["prepare-reply"]
chooser = "human"

[[steps]]
id = "send-reply"
title = "Send the reply"
needs = ["prepare-reply"]
when-choice = "send"
```

| Key | Rule |
|---|---|
| `options` | A non-empty list of distinct outcome names, each text that is not blank and has no space at either end. |
| `needs` | The preparation steps: IDs of steps of this formula, each listed once. None of them, nor anything they need, may have `when-choice`. |
| `chooser` | `human`, `ai` or `map`: who supplies the outcome. |

- The table holds exactly these three keys.
- A formula declares at most one choice. A called formula's choice belongs to
  its calling step.
- `when-choice` names a declared outcome, and a formula with a `when-choice`
  step declares a choice.
- A `verify-using` placeholder reads no step that depends on the outcome.
  Otherwise closing that step would withdraw the choice it rests on, and the
  run could not finish.
- A choice that cannot be read makes the whole formula unreadable:
  `formula show` and `formula pour` refuse it and name the file, and `check`
  names it.
- How a choice is made and recorded is under [Choices](#choices).

### The same formula in JSON

```json
{
  "formula": "mol-cut-release",
  "description": "Cut a release of the billing service: tag the commit the tests passed on, publish the build from that tag, and record what shipped.",
  "examples": [
    "Cut the billing release",
    "Release billing to production",
    "Ship a new version of billing"
  ],
  "verify-using": [
    "run:make smoke-test",
    "https://status.example.invalid/billing/{{ tag.name }}"
  ],
  "steps": [
    {"id": "tests", "title": "Run the full test suite on the release commit"},
    {
      "id": "tag",
      "title": "Tag the release commit",
      "needs": ["tests"],
      "claim": {
        "statement": "Tagged {{ name }} at commit {{ commit }}.",
        "name:": {},
        "commit:": {}
      }
    },
    {
      "id": "publish",
      "title": "Publish the build",
      "description": "From the tag, never from a branch.",
      "needs": ["tag"]
    }
  ]
}
```

`formula show` prints a provider's formula in this form.

## Discovery

How `create` decides which formulas to show:

- **What is matched.** Each formula's description, its examples, the words of
  its file name, and the words of its directory's path, so a formula under
  `services/billing/` matches "billing".
- **How it is ranked.** SQLite's FTS5, which Python already ships: bm25
  ranking and the porter stemmer, so "failing" reaches "fail". Nothing is
  installed, and nothing is hand-rolled.
- **The project's own prose is indexed too, and never returned.** It lets the
  ranker tell which words are everyday ones in this project. Against four
  documents, "version" looked distinctive enough to pull up a release formula
  for a Go toolchain bump; against twenty-two, it did not.
- **When a formula shows.** When it accounts for at least 0.15 of what is
  distinctive about the title. This is a ratio, not a score, because bm25's
  scale depends on how much text a project has: an absolute floor tuned on a
  documented project would silence every match in a project with one formula
  and a two-line README.
- **Providers.** Each provider's list is read once per run, and its formulas
  are matched like the checkout's.

## Runs

### Pouring

- `dotdiw formula pour` makes one root item for the run and one item per step.
  Each step's `needs` become dependencies.
- The pour prints the root, every call, every claimed step with the command
  that records it, the formula's `verify-using`, and the choice command when
  the formula has one.
- An item is ready when its needs are closed and no choice or pick holds it.
- A root stays open while any step poured in its run is open, wherever that
  step stands now, and closes with the last of them.
- `close` is refused while an item's need is open.
- `update --parent` and `dep add` refuse to make a root wait on a step that
  waits on it.
- The local tracker writes a whole pour in one transaction. Beads and Jira
  write one item at a time, so they hold the pour on a guard: an item of its
  own, `Pour of <formula>`, made first, outside the root's children, and
  closed last, once the root is marked whole. Until then nothing of the pour is
  ready, neither the root nor any calling step can complete, and no move
  carries it. A pour cut short names the guard and the way out. Housekeeping
  that deletes a closed guard frees its run.

### Named runs

- `--name <name>` makes one run under that name. Poured again under the name
  with the same formula and values, it gives back that run and pours nothing:
  the text says the name holds the run, and `--json` carries `reused: true`.
- The same name with another formula or other values is refused as a name
  conflict, and nothing is poured. Nothing is taken in silence, also when two
  workers pour under one name at the same moment: one run is made.
- A name is 1 to 128 letters, digits, `.`, `_`, `~` or `-`; any other is
  refused.
- Every tracker keeps names: the local tracker in its store, Beads in bd's
  key-value store, under the lock its pours take, and Jira on the issue that
  guards a pour, where the earliest pour under a name holds it and a later one
  waits up to two minutes for it to finish. A tracker that cannot keep one
  refuses a named pour before anything is poured.

### Claims

- `dotdiw claim` records the values on that step: under beads, on the step's
  own issue, in one write.
- It prints the run, built from the steps its pour made and no other, wherever
  each stands now. Each claim is filled from its own values, and
  `verify-using` is filled from them: `{{ tag.name }}` reads the `tag` step's
  `name`, split at the last dot.
- A value fills `verify-using` only when it is simple: letters, digits and
  `. _ : / @ + -`. A placeholder with no value stays as written and is named
  open.
- If two members of the same call supply different values for one slot, the
  slot stays open, even after one of them closes. When an instruction takes
  several values from one step, a single member must supply them together.
  Each member's claim still shows its own value.
- `--json` prints the run as data, with every step's eligibility and the
  choices on nested calls as well as the root.
- Under beads, bd reads an ID it no longer holds as the one issue whose ID
  begins with it. A step deleted while the write runs may have its values
  written to that issue instead, and the command then fails naming it.

### Calls

A step with `formula = "<id>"` calls another formula instead of repeating its
steps. The ID is resolved as `formula pour` resolves one, and may be a
provider's.

```toml
[[steps]]
id = "clear-image-rights"
title = "Clear the selected image for paid social"
formula = "clear-image-for-paid-social"

[[steps]]
id = "prepare-publication"
title = "Prepare the campaign for publication"
needs = ["clear-image-rights"]
```

The pour pours the steps of `clear-image-for-paid-social` within
`clear-image-rights`, in the same run, under one root, and
`prepare-publication` waits on all of it.

- The called formula's steps are poured within the calling step, in the same
  run, under one root.
- They wait on what the calling step needs. Where it needs nothing, they wait
  on what the step it stands within needs, to any depth.
- The calling step needs every one of them, and no update takes that need off.
  It closes itself once they and its own needs are done, whichever comes last,
  which can close what it stands within in turn, up to the root.
- A step that needs the calling step waits on all of it.
- Each call is an instance of its own, named by the calling step's item, which
  every item poured within it carries as `within`. Two steps that call one
  formula pour it twice, and each call keeps its own claims and
  `verify-using`, which `dotdiw claim` reads back call by call.
- Every call, and every call those formulas make, is resolved before anything
  is written, and what was resolved is what is poured. Nothing is poured, and
  the step and reference are named, for: a reference that names no formula or
  more than one; calls that go round; a called formula whose steps share an
  ID, need a step that is not among them, or wait on each other; a calling
  step that declares a claim; and a tracker that does not say it pours calls.
  The local tracker, beads and Jira all do.
- A step ID is only an ID: a slash in one means what it always meant.

### Witness log

`~/.dotdiw/<key>/witness.jsonl` is off until `DOTDIW_WITNESS=1` is set or the
file exists. While it is on, every create, pour and close that goes through
dotdiw appends one JSON line: the work ID, the formula that surfaced or the
silence, and the run and its steps. It is local and append-only, never sent,
and never in the repository. A step closed outside dotdiw never reaches it.
The contract in `contracts/` decides whether those lines may be read as the
promise kept, and says what it cannot vouch for.

## Choices

A run's [choice](#choice-declaration) is a decision recorded apart from completing its
steps.

**Reading and recording.** After the preparation closes,
`dotdiw choice <root> --json` gives `prerequisitesMet`, the resolved
`verifyUsing`, a `basis` token, and each step's `eligible` flag. Check the
resolved instructions for that basis, then record the outcome:

```bash
dotdiw choice <root> send --basis <basis>
```

**What dotdiw does not do.** It records an outcome. It does not run
verification, make an AI judgment, interpret a result map, or authenticate a
person; `chooser` only says who supplies the outcome. The one exception is this
project's pull request formula: before accepting an outcome, dotdiw checks the
target tag and the release profile named by `require:pr-release-profile`.

**Which steps count.**

- An outcome never completes the step it enables.
- Only the selected branch counts toward completing the run. Unselected steps
  stay open while the selected path finishes it.
- A missing, pending, stale or conflicting choice enables no branch.
- An explicit dependency must close even if a choice in another run leaves its
  step unselected. Only a run's implicit branch obligations may be excluded,
  and dependencies inside excluded branches do not become obligations of a
  consumer of the completed call.

**The basis.**

- A basis ties an outcome to the actual prerequisite records, not merely to
  their current values. It also binds every step value used to resolve the
  verification instructions, even outside `choice.needs`.
- Revisions count writes, not timestamps, and start before the first
  selection. Reopening and re-closing a step, or changing a value and changing
  it back, never restores an old basis.
- Choice reads include the ordinary prerequisite closure, tasks outside the run
  included. A run without a choice needs no external records to render its
  claims and verification instructions.

**Changes and reopening.**

- Reopening a preparation step, or changing its recorded values, withdraws the
  choice and reopens its conditional work and its consumers, runs that depend
  on an external prerequisite included. Every item reopened this way is
  checked for consumers in turn, across runs, until nothing more changes.
  Adding a dependency and closing a verification source follow the same rule.
- Refused updates and repeated existing dependencies keep the accepted choice.
  Removing a dependency that is already absent advances no revision. An
  incomplete multipart value write changes neither the checked values nor their
  revision.
- A retried repair goes on through work an earlier attempt already reopened. A
  close that reopens its own target reports that, never the item as completed.
  A failed Jira close repair publishes no closure IDs from its earlier
  snapshot, and makes no witness event for an item that may have reopened.
- `dotdiw choice <root> --reopen --basis <basis>` also reopens the declared
  preparation. Complete it again, read a fresh basis, check again, and choose
  again. Independent calls keep their choices.
- Recording the same outcome on an unchanged basis changes nothing. A
  different outcome needs a reopen first.

**Refusals.**

- Adding a dependency, and pouring, refuse a wait that would make a
  verification source depend on the choice, through enclosing calls included.
- Native close options that claim or suggest the next item are refused while an
  open item is held by a choice, because the tracker cannot choose by these
  rules. Close without them, then use dotdiw's choice-aware `ready`. Forwarded
  reopens and updates invalidate and reopen the same work as dotdiw's own
  writes.
- `formula new --from` and `tracker migrate` refuse choice runs rather than
  drop their rules.
- The witness log's CESC story proves discovery and the closes of runs without
  a choice. It establishes neither a choice's correctness, nor verification
  results, nor revision history; read the run's records for those.

**Trackers.** Local and Jira pour choice runs. Beads pours them with the
embedded 1.4.0-rc.4 store and its matching companion; without that checked
writer it reports `choices=false` and refuses before writing anything. An
existing beads choice can still be read, selected and reopened. `tracker check`
checks the capability an adapter reports. Formulas that combine choices and
picks also need pick support.

### Finishing a beads choice run on bd 1.3.4

On bd 1.3.4 a run's selected work can finish while its root stays open,
because an unselected native child is still open. A maintainer can finish a
flat run, or a called formula whose selected work is complete. This is
maintenance on the native store. Hold exclusive write access across every
checkout, native `bd` client, service and sync job that shares the store, from
inspection until restoration. If another writer can still act, leave the run
open; a dotdiw checkout lock alone cannot exclude a native writer.

1. Point `bd` at dotdiw's store: `BEADS_DIR=~/.dotdiw/<key>/.beads`, with the
   key from `git config --local --get dotdiw.workspace`. Read
   `dotdiw choice "$root" --json` and save each affected choice's outcome,
   basis, claims and resolved instructions. Identify the alternatives whose
   `whenChoice` differs from their owner's outcome, and the work within them.
   An open or ineligible step alone does not show which branch it belongs to.
2. Inspect `bd show "$alt" --json` and, for a called formula,
   `bd show "$caller" --json`. Match the complete IDs and the alternative's
   immutable `run`, `within` and branch. Record the exact edges and their types
   before removing anything:

   | Native edge | Remove for now | Restore |
   |---|---|---|
   | The excluded item's `parent-child` edge to the pour's root | `bd dep remove "$alt" "$root"` | `bd dep add "$alt" "$root" --type=parent-child` |
   | The enclosing call's generated `blocks` dependency on an excluded item poured directly within it | `bd dep remove "$caller" "$alt"` | `bd dep add "$caller" "$alt" --type=blocks` |

   Remove an edge only when both ends and the type match. Keep a link to
   another parent, explicit prerequisites, other sign-offs, guards, pins and
   waits, and leave a disputed edge in place. A flat formula needs only the
   first row.
3. `dotdiw close` the completed calls, then the completed downstream work and
   the root. Leave work open where a real blocker remains. On success, refusal
   or interruption, restore every removed edge from your list before letting
   another writer in, and verify the links by key and type. Read the run again
   and compare its selections, bases and claims. The excluded items stay open
   and keep their formula membership.

## Picks

A [pick](#pick-entries) is a condition checked during a run. The person or agent
running the formula evaluates it; dotdiw records the result.

**Order.**

- A pick waits for the applicable steps before it in its call.
- The steps after it keep their own needs, and also wait for an accepted
  `pass` and a closed pick task.
- Work between two picks can still run in parallel.

**Reporting.** Read `dotdiw pick <task> --json`, then report a result against
its basis:

| Result | Effect |
|---|---|
| `pass` | With the pick task closed, releases the steps after the pick. |
| `undetermined` | Holds the steps after it, and stops another automatic offer on the same evidence. Report again when there is a resolution. |
| `filter-out` | Once settled, ends the run as `not-applicable`. Earlier work stays recorded, and skipped tasks stay unperformed. The root names the pick responsible. |

- For external evidence, give `--evidence`, `--evidence-version` and
  `--observed-at` together. The time carries a UTC offset.
- A rule about age at intake uses the recorded intake time, even after a
  restart. Check time-sensitive requirements again at dispatch when the work
  requires it.
- On the local tracker, a terminal report settles in the same transaction as
  the task's close.
- After an uncertain acknowledgement, replay the same result and basis.
- A pick task closed without a report needs one: read the pick again and
  submit a result against its current basis. The close's status and reason are
  not a report.
- Changed evidence makes earlier reports stale for the work still ahead. They
  and the completed work stay in the run's history.
- `dotdiw pick <root> --json` gives every pick in the run and its reports.
- `formula new --from` and `tracker migrate` refuse pick runs until they can
  keep both their order and their result history.

**Trackers.**

- Local supports picks.
- Beads needs an embedded 1.4.0-rc.4 workspace and the matching
  `dotdiw-beads-picks` companion.
- Jira, in projects with Epic and Task issue types, pours picks, reads their
  evidence and records `undetermined`. Jira search can omit the history of a
  sign-off that has already detached, so dotdiw holds `pass` and `filter-out`
  for fresh manual approval through the team's existing process, keeps earlier
  reports as unverified history, and withholds the dependent work. If Jira applies a transition and loses its
  reply, dotdiw reports the native status it can verify.
- Use a workspace whose runners and managed workers support picks. Keep older
  clients, and native dispatchers that rely on task status, out of it, and
  upgrade them before giving them pick runs.
- A workspace that cannot run picks refuses before writing anything.

## Messages

**What you see.**

- `dotdiw messages` shows unread messages across the workspace: the visible
  work in the tracker, closed tasks included. With an ID, one task; with
  `--tree`, the task and its native descendants.
- `--all` shows a task's whole history, and `--message` one message.

**Read state.**

- `dotdiw messages read` shows a page and marks it read in the same command.
  dotdiw adds a `read` comment to each affected task's discussion, anchored to
  the last message it showed there.
- Read state is per reader. Skipped messages and later arrivals stay unread,
  and `read` comments never appear in the unread view.
- An author sees their own messages as unread too.

**Who is reading.** The reader, and the author of a post, is the tracker's
actor:

| Tracker | Actor |
|---|---|
| local | git's `user.name`, else `$USER`, else `local` |
| beads | `$BEADS_ACTOR` or `$BD_ACTOR`, then git's `user.name`, then `$USER` |
| Jira | The account the credentials belong to |

Several agents on one machine can each have their own name on the local
tracker by setting git's `user.name` per process:

```bash
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=reviewer dotdiw messages read
```

**Posting.**

- Give each automated post a unique `--submission-id`, and reuse it on a retry:
  the post is recorded once. Jira holds a submission ID per task, across
  machines; the local tracker and Beads hold one per store.
- The same `--submission-id` with a different text or a different prefix is
  refused, also when two workers post under it at the same moment. Nothing is
  accepted in silence.
- A message the tracker cannot take whole is refused, never shortened. The
  local tracker takes up to 1 MiB of text, Beads 65,535 bytes, and Jira 1 KiB,
  because its comment limit counts the markup a text is sent in.
- `--json` on a post gives `message` and `submissionId`; on a read, `messages`
  and `reader`. A message has `messageId`, `itemId`, `author` (`name`, and
  `verified: false`), `body` and `createdAt`, and `prefix` where it has one.
  Both answers also carry `status`, `summary` and `exitCode`.

**Trackers.** On beads, posting and marking messages read need the pinned
embedded CLI and its companion. Messages stay on the tracker they were posted
on when tasks are migrated.

### Prefixed messages

- `--prefix <prefix>` files a message under a prefix of its own: a word of
  letters, digits, `.`, `_`, `~` or `-` and a colon, as `diary:` or `log:`, at
  most 64 characters. dotdiw never reads a prefix from the text, and a message
  may have none.
- A prefix is kept and given back exactly as written: `Diary:` is not
  `diary:`.
- A prefixed message is announced to nobody. It is not among the unread
  messages, it sends no notice, and no list shows it, the task's history
  included, unless its prefix is asked for:
  `dotdiw messages <id> --all --prefix diary:` gives every message under it, in
  the order recorded, each exactly as written. `--message` finds one by its
  ID, whatever its prefix.
- The text is taken as given. A YAML document under a prefix is neither parsed
  nor reformatted.
- Posting one, reading it or expunging it changes nothing on its task.

### Expunging

- `dotdiw messages expunge <id> --message <message-id>` removes a message's text
  for good, from every look-up and every history the tracker keeps.
- A mark stays in its place. It holds the prefix as written, the submission
  ID, the time of the message, the time of the expunging and who did it, and
  nothing of the text: in `--json`, `expungedAt` and `expungedBy` in place of
  `body` and `author`. A look-up shows the mark.
- The submission ID stays taken: a new post under it is refused. Expunging
  the message again gives back the same mark.
- The local tracker and Jira expunge any message. Beads expunges a prefixed
  message, which it keeps in its clone-local metadata, out of the Dolt
  history. An unprefixed message is a comment in that history, which dotdiw
  never rewrites, so Beads refuses to expunge one, and nothing changes. A
  tracker that does not say it can expunge refuses too.

## Trackers

### Choosing a tracker

- A new adoption uses `local`. `dotdiw init --tracker <name>` chooses another
  at adoption, and `dotdiw tracker use <name>` afterwards, leaving the work in
  the old one where it is. `tracker migrate` moves it.
- One command can go elsewhere with `--tracker <name>` or `DOTDIW_TRACKER`.
- dotdiw names a tracker only where you chose or asked for one: in the
  `tracker` commands, on the line that says a checkout is adopted, on the
  tracker line of `--version`, in a line about what is wrong with a tracker you
  named or chose, and once, in the notice that a checkout adopted before there
  was a choice was kept on the tracker its work is in.

| | local | beads, pinned 1.4.0-rc.4 | Jira |
|---|---|---|---|
| Pours and calls | ✓ | ✓ | ✓ |
| Choices | ✓ | ✓ | ✓ |
| Picks | ✓ | ✓ | ✓ in projects with Epic and Task issue types; `pass` and `filter-out` can need fresh manual approval |
| Messages | ✓ | ✓ | ✓ |
| Prefixed messages, expunging, named runs | ✓ | ✓; an unprefixed message cannot be expunged | ✓ |

### local

- One SQLite file, `~/.dotdiw/<key>/dotdiw.sqlite`, with nothing to install
  and nothing running. It keeps no usage metrics.
- It answers the [tracker commands](#tracker-commands) listed above and refuses
  anything else by name.

### beads

`beads` is the tracker every version before 0.6.0 ran on. Formula pours,
scoped creation, checked writes, choices, picks and message writes need the
pinned Beads 1.4.0-rc.4 CLI and the matching `dotdiw-beads-picks` companion,
found through `DOTDIW_BEADS_PICK_BRIDGE`. The
[Beads setup](trackers/README.md#beads-setup) covers installation and
recovering a legacy inventory.

- **Pass-through.** Every command dotdiw does not own runs in `bd` unchanged,
  interactive prompts included. Refused by name: the commands whose closes or
  waits dotdiw cannot check against a run's steps before they run, such as a
  batch, raw SQL, an import, a duplicate and a delete.
- **Checked commands.** A command dotdiw checks is read as bd reads it. A close
  counts as dotdiw's only where bd kept dotdiw's mark on it.
- **IDs.** bd reads each ID again as it runs, so an item deleted between
  dotdiw's check and bd's write may have the write land on the item whose ID
  begins with its ID, such as its only step. dotdiw names that item where it
  can, and writes held to the checked item wait for a later release.
- **Store.** A `BEADS_DIR` of your own is overridden for the bd that dotdiw
  runs. bd records its role beside the key as `maintainer`, the answer it
  would otherwise ask for. `CLAUDE_SESSION_ID`, when set, goes to bd as the
  session it records.
- **Prefixed messages** need the companion that says
  `dotdiw-beads-comments-v4`. They are kept in bd's `local_metadata`, which
  Beads never commits, so `bd dolt push` and `pull` do not carry them: they
  stay on the clone that took them, and expunging one leaves nothing of its
  text in any look-up or Dolt history. Its bytes can stay in Dolt's storage
  files until Dolt next collects garbage. Unprefixed messages are bd
  comments, committed as bd commits every comment.
- **Metrics.** The first run that reaches bd turns bd's anonymous usage
  metrics off, `metrics.disabled: true` in `~/.config/bd/config.yaml`, for the
  whole machine, and says so. It is the one thing dotdiw changes outside
  `~/.dotdiw`.

### Jira

`trackers/jira.py` is an adapter for Jira Cloud. Install it by naming both
packages, because Homebrew loads a dependency from a tap only when that formula
is trusted, and naming a formula in `brew install` trusts it:

```bash
brew install adimpression/tap/dotdiw adimpression/tap/dotdiw-tracker-jira
dotdiw init --tracker jira --prefix PROJ   # this checkout's work goes to project PROJ
```

- **Credentials** come from `JIRA_SITE` (`https://<you>.atlassian.net`),
  `JIRA_EMAIL` and `JIRA_API_TOKEN`, or from `~/.dotdiw/trackers/jira.json`
  holding the same three names, and never from a repository. No response
  carries a credential. `init` names the account they belong to, once, before
  any work is written as that person, and `tracker use jira` names it each time.
- **Projects.** `JIRA_PROJECT` is the project a checkout adopted without a
  prefix goes to. `JIRA_CHECK_PROJECT` is the one project `dotdiw tracker check
  jira` may fill. An issue is made under a parent, or in a run, of its own
  project only, and an issue's open children and needs in another project hold
  its close.
- **Search lag.** Jira's search misses a write for a while after it, so
  whatever was written through this dotdiw home in the last ten minutes is read
  by key wherever a close looks for open children or steps, a cycle check looks
  at what an issue waits on, and `list`, `ready` or `show` lists an issue. A
  step closed right after its pour still leaves its root open, and a need added
  a moment ago still keeps its issue out of `ready`. A child the search still
  shows as open that Jira will not show by its key holds its parent's close.
- **Messages from two machines.** A submission ID, a prefixed message and its
  mark are issue properties set by Jira's compare-and-set, so two workers on
  two machines posting under one ID are given one message, or refused. A
  prefixed message is never a comment, and expunging an unprefixed one
  deletes the comment.
- The adapter is tested against a stub of the API in `test_jira.py`, not
  against a live site.

### Assignees

`dotdiw update <id> -a <who>` sets an item's assignee. Under beads, `me` means
bd's actor, and under Jira, the account the credentials belong to. The local
tracker stores `me` as written. Any other value goes to the tracker as its own
ID for a person, and a tracker that checks refuses one it does not know;
dotdiw never searches for a person by name. `show` says who an item is assigned
to.

### Moving work

`dotdiw tracker migrate <from> <to>` moves the checkout's items, and never
writes to the source.

**What moves.** Parents, and each run's root, before what stands under them or
was poured in them. Then needs, close reasons, descriptions, each run's
`verify-using`, and each step's claim, values and run. IDs are kept where the
target accepts them, and mapped in a file under the workspace where it does
not.

**What does not.**

- Assignees, because an ID in one tracker means nothing in another. The move
  says how many items had one.
- Messages, which stay on the tracker they were posted on.
- Choice runs and pick runs, which the move refuses rather than flatten.
- A need or parent the source shows none of, such as a Jira issue in another
  project, and the root of such a run. The move says which.

**Running it.**

- If the target refuses a write, the move fails and names it, and the next run
  finishes what the first one left. Every command a refusal gives names
  everything the run was told, its stores included.
- One move of a workspace runs at a time. It reads the source whole under the
  source's lock, so it never reads a pour half made, and writes the target
  under the target's lock from its first write there to its last, as a pour
  does, so a step it made is never closed before it waits on what it needs.
- Until a stopped move runs again in the same checkout and finishes, nothing
  it made is closed through dotdiw or listed as ready (`ready` under beads
  included), and no move from that tracker runs: not from this checkout, nor,
  under a tracker loaded from a file, from any checkout under the same home on
  the same store.
- Nothing but the move closes what it has not finished. A root left with
  nothing open by its last step's close stays open while the move holds it,
  and the move's own closes leave open what it has yet to close, so a root
  keeps its own close reason. What the move does not close is finished, and
  held by nothing, once its needs and status are written. So a close the target
  refuses (Jira will not close an issue whose need is open, nor local one whose
  child is) holds only what is to be closed, and closing what it waits on lets
  the next run through.

**When the source or target changes underneath it.**

- While a move stands stopped, the source may change. The next run brings each
  item it made and has not finished in line with the source: first it takes
  off a need it wrote, and a parent the source no longer shows, so nothing
  written later makes a cycle; then it writes the title, priority, parent, a
  claim's values in the source's order, each need the copy lacks, and the
  status back to open. A copy closed already stays closed with its close
  reason; a close cut short is finished with the source's reason. The run says
  what it kept as made, the close reasons it kept, and what the target holds
  that the source does not, which it keeps.
- Where the target refuses a write as a cycle that a need it keeps would
  close, the run names that need. `dotdiw dep remove <id> <need>` takes it off.
- The move takes each item as the source shows it by ID, and reads by ID what
  the source's listing lacks. While the source shows what it does not list, as
  Jira does for a while after a write, the run writes nothing.
- An item the move made that the target then says it holds none of (Jira says
  so of an issue its caller cannot see) stays made: the next run writes
  nothing more until it can be read, or until `--deleted <id>` says you deleted
  it, which makes it again. What waited on it or stood under it is written
  again to the new one, and the run says what else the move made that must be
  deleted and named the same way.
- `--source-gone <id>` says the source no longer holds an item, because it was
  deleted or, in Jira, archived. Its copy stays as made, and a need on it or a
  place under it is written to that copy, or left out, and said, where the
  move made none. An item gone from the source whose copy was deleted in the
  target too, told both ways, is forgotten.
- A run whose target names another store than the one the move wrote to (after
  `JIRA_SITE` changed, say) writes nothing there, and neither does one whose
  source names another store than the one it read from. A record written by an
  earlier dotdiw names no store: the run writes nothing until `--from-store` or
  `--to-store` names it, as the run's answer gives it.
- If a Jira migration loses the create reply, or fails while saving a claim,
  run the same migration again. It verifies the original allocation receipt
  and finishes that issue. Meanwhile, other checkouts sharing the dotdiw home
  keep it out of `ready`, closes and onward migration.
- The run that finishes the move says what every run since the last finished
  one left out, kept or forgot, as the copies then stand.

### A tracker of your own

- A tracker not built into dotdiw is one Python file, `<name>.py`, exposing a
  table, `TRACKER`, that holds the eleven required operations as callables. It
  may also answer the optional choice, pick and message operations.
- `dotdiw tracker new <name>` writes the file to start from.
- dotdiw finds it in `~/.dotdiw/trackers/`, or in `share/dotdiw/trackers/`
  beside the `bin/` it runs from, where a package named
  `dotdiw-tracker-<name>` installs it.
- `dotdiw tracker check <name>`, or `dotdiw tracker check ./<name>.py` before it
  is installed, runs the scenario that defines an adapter, in a scratch
  workspace or against the project or board the module declares for it, and
  says what fails. A file written for another interface is refused in one line
  that names it.
- [`trackers/README.md`](trackers/README.md) explains how to write one, and the
  `mol-write-tracker-adapter` formula is the procedure.

## Formula providers

A formula management provider keeps formulas in its own store, on a file
system or behind an API, and serves every checkout once registered. Nothing
changes until you register one.

```bash
dotdiw formula provider register acme directory --at ~/shared/formulas
dotdiw formula provider list
dotdiw formula provider remove acme
```

**Names and IDs.**

- A provider's name is letters and digits. Every formula it serves carries that
  name as a suffix after a hyphen: `mol-cut-release` in that directory is
  `mol-cut-release-acme` everywhere dotdiw shows or takes an ID, in
  `formula list`, `formula show`, what `create` surfaces, and `formula pour`.
- An ID with a provider's suffix answers to that provider alone. A local
  formula whose ID carries one is reached only by its path, and `dotdiw check`
  says to rename it.
- A provider's own IDs are letters, digits, dots, hyphens and underscores.
- After `remove`, an ID with that suffix is refused, never handed to the
  tracker, which may still hold a copy.

**Registering refuses**, in one line: a name already taken in any case; a name
that is not letters and digits; a module that is not installed; a module that
does not answer list and show; a store that is not there; and, while the
checkout holds a formula whose ID ends in a hyphen and that name, the name
itself, naming the file. A directory is recorded by its absolute path, so it
names one store from wherever you run dotdiw.

**At run time.** Each provider's list is read once per run. A formula itself
is fetched, as data, only when it is shown or poured, and nothing is written
for it. A provider that fails, or answers outside the expected shape, is left
out of the run whole with one line naming it, and the checkout's own formulas
surface as before. `formula provider list` names a registration that cannot
answer, and why.

**Where things live.** Registrations are kept in
`~/.dotdiw/formula-providers.json`, written one change at a time; the formulas
stay in the provider's store. `directory`, a directory of formula files outside
any checkout, ships inside dotdiw. Any other provider is one Python file,
`<module>.py`, in `~/.dotdiw/formula-providers/` or in
`share/dotdiw/formula-providers/` beside the `bin/` dotdiw runs from, where a
package named `dotdiw-formula-provider-<module>` installs it.
[`formula-providers/README.md`](formula-providers/README.md) says how to write
one.

## gRPC server

`dotdiw serve` lets anything that is not a terminal, such as a service, an
agent platform or another tool, call the same operations.

**The service.**

- `workflow.discovery.dotdiw.v0.DotdiwOperations`, POA's projection of
  `operation-idl.json`: one method for every operation with a body that is not
  internal-only. The tracker interface is not served.
- Generate a client from the proto that `poa generate grpc` writes.
- Up to 16 requests are answered at once, each a request of its own.
- The message methods also answer under their earlier names, `AddComment`,
  `GetComment` and `ListComments`.
- Status codes: `ABORTED` when an ETag has changed, `INVALID_ARGUMENT` for an
  ETag that is not dotdiw's or a missing required field, and `INTERNAL` for a
  failure inside an operation. Every other answer, failed or not, is the
  response, with its status inside.
- Without a terminal, `list`, `ready` and `show` answer records under every
  adapter, beads included. A command the tracker runs itself answers with its
  output.

**Concurrent writes and ETags.**

- Every item a read answers carries an ETag, a digest of the item as the
  tracker holds it, the same through `show`, `list` and `ready`. A run read back
  carries one over its root and every item poured in it, plus the external
  records used for a choice run's choice and eligibility. Independent siblings
  of a foreign calling step are outside that read: the calling step's own child
  needs and guard determine its contribution.
- A write gives back, in `etags`, the ETags it rests on, and takes effect only
  if each still matches. Otherwise nothing is written and the call fails with
  `ABORTED`, as AIP-154 has it; the client reads again and decides again.
- The compare and the write are one step, under the lock of the store the write
  goes to. For the local tracker and beads, that is the workspace's lock. A
  tracker loaded from a file may keep its store where other checkouts reach it,
  as every checkout adopted on one Jira project does, so its lock is shared by
  every checkout under the same dotdiw home.
- Each request finds the checkout's tracker afresh and keeps it for its whole
  length, even if the checkout switches meanwhile. A running `dotdiw serve`
  follows a `tracker use` from its next request. Nothing is held between two
  calls, so a client that fails between them leaves nothing behind.
- A write given no ETags is unconditional, as on the command line. A create
  under a parent, a pour and a close still take the lock, and so, under beads,
  do `q` and `reopen` passed through, so that a close cannot find nothing open
  under an item while work is being made or reopened under it.
- `ready` reads under the store's lock, so it lists nothing a pour or a move is
  part way through, and waits for one as a close does. So does bd's own `ready`
  under beads. `init` brings an earlier store up to date under the lock too,
  since that rewrites items and their ETags.
- A move opens its target under the same lock, so a move to Jira and an `init`
  naming another project at once leave the checkout on one project.
- Measured: sixteen clients racing on one item made 480 writes and lost none
  with ETags. Without them, 452 were lost.

**What it does not cover.**

- A write made past dotdiw, through bd itself, Jira's own screens, or a bd
  command passed through without ETags, can land between the compare and the
  write. So can one made through dotdiw under another home or on another
  machine: two homes writing one hosted project share no lock, and Jira offers
  no write held to a version.
- `serve` has no TLS and no authentication, and listens on the loopback
  address unless told otherwise.
- proto3 cannot tell 0, false or empty text from a field not given, so a
  priority of 0 reads as not given. The exception is a field that a record
  within the request requires, which is read as given: an empty text removes a
  claim's value.

## Files

| Path | What it holds |
|---|---|
| `.git/config`: `dotdiw.workspace` | The checkout's key. Worktrees share it. |
| `.git/config`: `dotdiw.tracker` | The checkout's tracker. |
| `CLAUDE.md`, `AGENTS.md` | dotdiw's convention, written by `init`, yours to commit. |
| `~/.dotdiw/<key>/` | The workspace: the tracker's store, and the migration ID map. |
| `~/.dotdiw/<key>/dotdiw.sqlite` | The local tracker's store. |
| `~/.dotdiw/<key>/.beads/` | The beads store, given to bd as `BEADS_DIR`. |
| `~/.dotdiw/<key>/witness.jsonl` | The [witness log](#witness-log), when it is on. |
| `~/.dotdiw/formula-providers.json` | Provider registrations. |
| `~/.dotdiw/formula-providers/<module>.py` | Provider modules you install by hand. |
| `~/.dotdiw/trackers/<name>.py` | Tracker adapters you install by hand. |
| `~/.dotdiw/trackers/jira.json` | Jira credentials, when not in the environment. |
| `share/dotdiw/trackers/`, `share/dotdiw/formula-providers/` beside dotdiw's `bin/` | Adapters and providers that packages install. |
| `~/.config/bd/config.yaml` | `metrics.disabled: true`, set once per machine under beads. |

## Environment variables

| Variable | Effect |
|---|---|
| `DOTDIW_TRACKER` | The tracker for this command, over the checkout's choice. |
| `DOTDIW_NO_HINTS` | Any value: `create` lists no formulas. |
| `DOTDIW_WITNESS` | `1` turns the witness log on. |
| `DOTDIW_BEADS_PICK_BRIDGE` | The path of the `dotdiw-beads-picks` companion. |
| `BEADS_ACTOR`, `BD_ACTOR` | The actor under beads. |
| `CLAUDE_SESSION_ID` | Under beads, the session bd records. |
| `USER` | The actor when nothing else names one. |
| `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>`, `GIT_CONFIG_VALUE_<n>` | git's own; set `user.name` per process to give an agent its own name on the local tracker. |
| `GIT_DIR`, `GIT_COMMON_DIR` | When set, dotdiw asks git for the checkout's settings on every read. |
| `JIRA_SITE`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | Jira credentials. |
| `JIRA_PROJECT` | The Jira project for a checkout adopted without a prefix. |
| `JIRA_CHECK_PROJECT` | The one Jira project `tracker check jira` may fill. |
| `BEADS_DIR` | Overridden for the bd that dotdiw runs. |
| `DOTDIW_POA`, `DOTDIW_CUE`, `DOTDIW_TEST_ON_DISK` | For dotdiw's own tests; see [Working on dotdiw](#working-on-dotdiw). |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done. |
| 1 | Refused or failed: the checkout is not adopted, a need is open, `check` named a problem, the tracker refused, or an unknown command. |
| 2 | Not used as written: an unknown flag, a missing value or argument, one word too many, or a malformed claim line. |

## The promise, written down

dotdiw describes itself in the discipline it asks of a project, as files that
validate against the schemas they declare. Each owns only what is its own.

| File | What it holds |
|---|---|
| `product.yaml` | The promise: what may be relied on, by whom, under what conditions and boundaries, with the evidence that it was kept and the ways it could look kept while broken. |
| `praxis.yaml` | The lived capability that keeps it: what whoever works here must notice, judge and do, what proves it, what would betray it, and the lawful lifecycles of a piece of work and of a formula. |
| `carrier.yaml`, `reliant-enactments/` | Who may stand in the product's position, and one real occasion of reliance. |
| `poa/product-model.yaml`, `operation-idl.json` | The governed source, and the operation algebra derived from it. |
| `promise_bindings.py` | Every operation bound to its one body in `dotdiw`, and each tracker operation to the adapter that answers it. |
| `contracts/`, `events/` | The witness contract, and the traces it is proved against. |

**The operation algebra.** Each operation in `operation-idl.json` is traced to
its source duty, journey or step, and its changes are bound to lawful lifecycle
transitions. Eleven required operations, plus optional choice, pick and message
operations, form the tracker interface an adapter answers. Native
`operationContracts` and `operationContractTypes` declare the fields, types,
calls, classification and dependencies, and `poa derive` supplies those
semantics without a completion patch.

**Generation.** `poa/generate-project.py` attaches the separately governed CLI,
implementation and witness manifests, projection descriptions and change
records, and refuses to change the native operation definitions, types, call
graph or any section outside those attachments. It writes both doors, the
adapter starter and the Python record types into `dotdiw`, and explicit
callable declarations into `promise_bindings.py`.

**The shape of `dotdiw`.** One function per operation, sharing nothing but
infrastructure. Every operation is invoked through one door generated from the
IDL, which holds each request and response to its types. The tracker sits
behind a second door of the same making, where an adapter answers in records
and nothing but an adapter runs a tracker. `main()` only routes.
`test_promise.py` holds the file to that from its source alone, regenerating
and comparing both doors and the types. `test_tracker.py` runs the scenario
that defines an adapter against every adapter present.

**The wire contract.** The gRPC projection is what `dotdiw serve` serves.
`test_promise.py` holds the served descriptor to the proto POA generates, field
for field, and to `poa/grpc-fields-released.json`, which records each field the
last release served, by number. `poa/grpc-field-number-registry.json` supplies
those released numbers to POA, and removed numbers stay reserved. The released
`ForwardToTheTrackerResponse.answers` field stays repeated JSON strings through
POA's explicit `--json-list-map` selection, while its canonical IDL stays a list
of maps; the generated metadata describes the encoding, and the server and
clients perform it.

**Journeys.** Literal `@journey("journey.start-named-work")` annotations connect
the operation bodies, adapters, formula-provider entry points, operation
helpers and presenters to their source journeys. The marker records metadata on
the original callable and keeps its signature. Generated bindings and adapter
starters take their annotations from the native IDL. POA checks the governed
bindings and Jira's entry points through `poa/journey-bindings.json`, and
`JourneyAnnotations` checks the bodies in the extensionless `dotdiw` script,
which POA's Python source locator cannot resolve. The tags declare lineage;
behavioural tests and CESC evidence establish other facts.

**The witness contract.** `contracts/` and `events/` define which observed
events may count as "work was named and its procedure surfaced". They are
proved against dotdiw's own 0.2.1 release, a run recorded with the witness log
on, and six anti-golden traces the contract must reject. Three of those are a
run's close the log cannot vouch for: one claiming every step closed with none
in the log, one before every step closed, and one from an older log that does
not say.

`check-promise-artifacts.formula.toml` is how all of these are re-derived and
checked.

## Working on dotdiw

The tree is typed, formatted and linted, with the configuration in
`pyproject.toml`. `uv` runs the tools from the locked dev group, so nothing is
installed by hand:

```bash
uv run ruff format --check . && uv run ruff check .
uv run mypy
```

`dotdiw` is annotated throughout and checked strictly, and the tests are
checked with the types the tool declares. Every request, response and shared
record of the IDL is a class in `dotdiw`, generated between markers by
`poa/generate-project.py`, so a body that answers with a field or reason the
IDL does not name fails the type check before it fails the door.

**Suites.** `python3 -I suites.py <suite>` runs the tests in three suites,
grouped by what they need beyond Python and git:

| Suite | Needs |
|---|---|
| `fast` | CUE v0.11 or newer, for the tracker contracts. Put it on `PATH` or set `DOTDIW_CUE` to its executable. |
| `bd` | The beads tracker's own binary. |
| `poa` | POA. Set `DOTDIW_POA` to its absolute path; otherwise the tests use `~/poa`. |
| `all` | All three. |

`bd` and `all` keep every temporary directory on a RAM disk made for the run
and removed after it (hdiutil's on macOS, `/dev/shm` on Linux), because bd
opens its store on every command and a store in memory opens in about half the
time: the whole `bd` suite ran in 24 minutes instead of 36.
`DOTDIW_TEST_ON_DISK=1` keeps them on disk, as does a machine with no RAM disk.

For verification, select the project's dev environment, which includes PyYAML,
and add the optional gRPC test packages explicitly. `uv` picks its Python
without shell activation, and `--locked` keeps the dependency lock unchanged.
The gRPC packages are test dependencies, not dependencies of the CLI:

```bash
uv run --locked --with grpcio --with protobuf python -I suites.py fast
uv run --locked --with grpcio --with protobuf python -I suites.py poa
```

**Tracker contracts.** The Python fixtures run the adapters and capture native
state and returned receipts, and CUE applies the shared rules for dependency
edits, readiness, authorization, closure and run inventory. The contracts check
holds inherited through parent, caller and run relationships, and whether an
evidence edit invalidates an issued basis, including when a later edit restores
the original relationship. The evidence matrix exports CUE's propagation rules
and computes the least fixed point over required work and enclosing context.
The work graph is ordered by dependency reachability, separately from the order
over possible observations; CUE meets independent requirements with `&` and
joins alternatives with `|`. The admission refinement test checks both
inclusions between the old and new decisions over the eight combinations of
dependency, member and gate evidence. A reopen is evaluated against a new
snapshot, and a completed ordinary handoff keeps its earlier completion.

**POA and the wire contract.** Use a POA build whose `learn` packet documents
native operation contracts, journey participation, journey-annotation
conformance, field-number registries and `--json-list-map`. The gRPC contract
test generates through POA with the released registry and explicit JSON field
selection, compiles with Buf, and compares the served messages and methods with
the generated descriptor. It needs Buf and protobuf, and the live server tests
also need grpcio. A skipped check is not evidence that the released wire
contract was verified. Check the journey annotations with the selected build:

```bash
"${DOTDIW_POA:-$HOME/poa}" conform journeys --idl operation-idl.json \
  --source poa/product-model.yaml --root . \
  --implementation-bindings poa/journey-bindings.json --json
uv run --locked --with grpcio --with protobuf python -I test_promise.py JourneyAnnotations NativeJourneyAnnotations
```

`check-promise-artifacts.formula.toml` is the whole sequence, re-derivation and
conformance included.
