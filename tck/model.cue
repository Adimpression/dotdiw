package tck

import "list"

// The model gate has no evidence input. All states, schedules, transitions,
// and laws below are evaluated by the CUE binary.
#WorkState:  "open" | "in_progress" | "closed"
#WorkIntent: "start" | "assign" | "close" | "reopen"

#WorkTransition: {
	before:           #WorkState
	action:           #WorkIntent
	prerequisiteDone: bool
	ownerAllows:      bool
	childrenDone:     bool
	admitted:         action == "reopen" ||
		(prerequisiteDone && ownerAllows && (action != "close" || childrenDone))
	after: #WorkState
	if !admitted || action == "assign" {after: before}
	if admitted && action == "start" {after: "in_progress"}
	if admitted && action == "close" {after: "closed"}
	if admitted && action == "reopen" {after: "open"}
}

// A basis identifies the relevant revisions, not merely the current values.
// A no-op has delta zero. A relevant edit and its reversal both advance it.
#RevisionStep: {
	before: int & >=0
	change: "unchanged" | "unrelated" | "relevant"
	after:  int & >=0
	if change == "relevant" {after: before + 1}
	if change != "relevant" {after: before}
}
#BasisAdmission: {
	issued:    int & >=0
	current:   int & >=0
	available: bool
	accepts:   available && issued == current
}

#RevisionLaw: {
	changes: [string, string]
	evidence: bool
	let a = changes[0]
	let b = changes[1]
	let known = evidence
	first: #RevisionStep & {before: 0, change: a}
	let previous = first.after
	second: #RevisionStep & {before: previous, change: b}
	let actual = second.after
	basis: #BasisAdmission & {issued: 0, current: actual, available: known}
	holds: true & (basis.accepts == (evidence && changes[0] != "relevant" && changes[1] != "relevant"))
}

#GuardedValue: {
	open:        bool
	requireOpen: bool
	before:      string
	proposal:    string
	accepted:    open || !requireOpen
	after:       string
	if accepted {after: proposal}
	if !accepted {after: before}
}

#ChoiceAdmission: {
	prerequisitesMet: bool
	currentBasis:     bool
	matchingBranch:   bool
	eligible:         prerequisitesMet && currentBasis && matchingBranch
}
#PickAdmission: {
	evidence:        "current" | "stale" | "unverified"
	report:          "pass" | "filter-out" | "undetermined"
	permitsWork:     evidence == "current" && report == "pass"
	settlesExcluded: evidence == "current" && report == "filter-out"
}
#Submission: {
	existing:   bool
	sameThread: bool
	sameBody:   bool
	// The prefix is part of what was submitted, and an expunged message's
	// submission stays taken.
	samePrefix: *true | bool
	expunged:   *false | bool
	accepts:    !existing || (sameThread && sameBody && samePrefix && !expunged)
	count:      int
	if existing || accepts {count: 1}
}
// One run under one name: the same name with the same pour answers the run
// made under it and pours nothing; with another pour it is refused.
#NamedRun: {
	existing: bool
	samePour: bool
	accepts:  !existing || samePour
	pours:    int
	if !existing {pours: 1}
	if existing {pours: 0}
}
#MigrationOwnership: {
	authenticated:   bool
	settled:         bool
	recoverable:     bool
	canReplayFields: authenticated && !settled
	canAllocate:     !authenticated && recoverable && !settled
}

// The expected operation coverage is part of the pure gate. The live gate
// separately demands execution of every event in every generated path.
modelDomains: {
	workspace: ["adopt-a-repository", "adopt-repository", "declare-conventions",
		"report-what-is-yours-to-commit", "undo-earlier-adoption", "turn-metrics-off",
		"learn-the-conventions", "teach-the-conventions", "open-tracker", "describe-tracker"]
	work: ["start-named-work", "name-the-work", "run-a-tracker-command", "forward-to-the-tracker",
		"answer-through-the-tracker", "create-item", "add-need", "close-item", "show-item",
		"list-items", "update-item", "ready-items"]
	evidence: ["compare-what-was-read", "record-values", "record-claim", "read-run",
		"record-what-a-step-found", "record-choice", "record-the-choice", "record-pick", "record-the-pick"]
	formulas: ["write-a-procedure-down", "find-a-held-procedure", "match-formulas",
		"pour-procedure", "notice-handmade-procedures", "nudge-towards-a-formula", "write-formula",
		"describe-and-check", "commit-formula", "index-the-project", "list-formulas",
		"show-formula", "resolve-formula", "pour-steps"]
	providers: ["answer-through-a-formula-provider", "register-provider", "describe-provider",
		"list-provider-formulas", "show-provider-formula", "remove-provider"]
	trackers: ["choose-a-tracker", "ship-a-tracker", "list-trackers", "use-tracker", "check-tracker",
		"write-tracker", "move-a-workspace", "migrate-workspace"]
	discussion: ["add-message", "get-message", "list-messages", "write-item-message", "read-item-messages",
		"read-new-messages", "mark-messages-read", "expunge-message", "expunge-item-message"]
}
modelGate: {
	// This binds the actual generation to the pure model too. An operation
	// without any generated case is a failing proof even with no tracker.
	generatedSurface: [] & missing
	uniqueEventNames: [
		for scenario in cases {
			let names = list.UniqueItems & [for event in scenario.events {event.name}]
			true & (len(names) == len(scenario.events))
		},
	]

	surfaceDefined: {
		let modeled = list.UniqueItems & list.Concat([for _, ops in modelDomains {ops}])
		known: [for op in modeled {true & (surface[op] != _|_)}]
		covered: [for op, _ in surface {true & list.Contains(modeled, op)}]
	}
	work: [
		for before in ["open", "in_progress", "closed"]
		for action in ["start", "assign", "close", "reopen"]
		for done in [false, true] for owner in [false, true] for children in [false, true] {
			let initial = before
			let intent = action
			let w = #WorkTransition & {
				before:           initial
				action:           intent
				prerequisiteDone: done
				ownerAllows:      owner
				childrenDone:     children
			}
			let permitted = {
				reopen: true
				start:  done && owner
				assign: done && owner
				close:  done && owner && children
			}
			let destination = {reopen: "open", start: "in_progress", assign: initial, close: "closed"}
			{
				admission: permitted[intent] & w.admitted
				if permitted[intent] {state: destination[intent] & w.after}
				if !permitted[intent] {state: initial & w.after}
			}
		},
	]
	revision: [
		for first in ["unchanged", "unrelated", "relevant"]
		for second in ["unchanged", "unrelated", "relevant"]
		for available in [true, false] {
			{changes: [first, second], evidence: available} & #RevisionLaw
		},
	]
	claims: [
		for opened in [true, false] for guarded in [true, false] {
			let write = #GuardedValue & {
				open: opened, requireOpen: guarded, before: "prior", proposal: "next"
			}
			true & ((write.after == "next") == (opened || !guarded))
		},
	]
	decisions: [
		for met in [false, true] for current in [false, true] for matching in [false, true] {
			let c = #ChoiceAdmission & {prerequisitesMet: met, currentBasis: current, matchingBranch: matching}
			c.eligible & !list.Contains([met, current, matching], false)
		},
		for state in ["current", "stale", "unverified"] for outcome in ["pass", "filter-out", "undetermined"] {
			let p = #PickAdmission & {evidence: state, report: outcome}
			{
				work: p.permitsWork & ([state, outcome] == ["current", "pass"])
				excluded: p.settlesExcluded & ([state, outcome] == ["current", "filter-out"])
			}
		},
	]
	discussion: [
		for replay in [false, true] for sameThread in [false, true] for sameBody in [false, true] {
			let threadMatches = sameThread
			let bodyMatches = sameBody
			let s = #Submission & {existing: replay, sameThread: threadMatches, sameBody: bodyMatches}
			{
				postCount: 1 & s.count
				if !replay {admitted: true & s.accepts}
				if replay {admitted: s.accepts & ([sameThread, sameBody] == [true, true])}
			}
		},
	]
	prefixes: [
		for samePrefix in [false, true] for expunged in [false, true] {
			let p = samePrefix
			let e = expunged
			let s = #Submission & {existing: true, sameThread: true, sameBody: true, samePrefix: p, expunged: e}
			{admitted: s.accepts & ([samePrefix, expunged] == [true, false])}
		},
	]
	namedRuns: [
		for existing in [false, true] for samePour in [false, true] {
			let x = existing
			let same = samePour
			let n = #NamedRun & {existing: x, samePour: same}
			{
				admitted: n.accepts & (!existing || samePour)
				onlyFirstPours: n.pours & [if existing {0}, 1][0]
			}
		},
	]
	migration: [
		for original in [false, true] for released in [false, true] for recoverable in [false, true] {
			let recover = recoverable
			let m = #MigrationOwnership & {authenticated: original, settled: released, recoverable: recover}
			{
				replay: m.canReplayFields & ([original, released] == [true, false])
				allocate: m.canAllocate & ([original, released, recover] == [false, false, true])
			}
		},
	]
	order: {
		let orders = (#Order & {names: ["read", "change", "write"], after: {read: [], change: [], write: ["read"]}}).schedules
		everyPosition: true & (len(orders) == 3 && list.Contains(orders, ["read", "change", "write"]) &&
			list.Contains(orders, ["change", "read", "write"]) && list.Contains(orders, ["read", "write", "change"]))
	}
}
