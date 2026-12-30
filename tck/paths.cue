package tck

import (
	"list"
	"strings"
)

// The paths the product declares, each family read as an order:
//
//   - a journey's steps, ranked by `sequence`, are a weak order; its paths
//     are the linear extensions, as many as the product of the factorials of
//     its tied ranks;
//   - a lifecycle's transitions generate a reachability preorder, a partial
//     order exactly when no walk returns to a state; its paths are the
//     maximal walks from the initial states, and each transition alone;
//   - a golden trace is a weak order of steps, an event's steps tied;
//   - the call graph's transitive closure is a strict partial order;
//   - an event-structure contract is causality plus conflict over classes.
//
// Every path is an obligation. A case realizes a journey, lifecycle or trace
// path when its run, projected onto the path's letters, is the path. Each
// obligation must be witnessed by a case or acknowledged with its reason.

_opById: {for op in idl.operations {"\(op.operationId)": op}}
_callEdges: {for op in idl.operations {
	let caller = op.operationId
	"\(caller)": {for e in idl.operationCallGraph if e.fromOperationId == caller {"\(e.toOperationId)": true}}
}}

// The call graph's transitive closure, by squaring: each round doubles the
// length of the paths it covers. The closure is reached when a round adds
// nothing, which is checked, so the number of rounds is not a guess.
#Square: {
	r: [string]: [string]: true
	let g = r
	out: {for a, next in g {"\(a)": {
		for b, _ in next {"\(b)": true}
		for b, _ in next for c, _ in g[b] {"\(c)": true}
	}}}
}
let reach1 = (#Square & {r: _callEdges}).out
let reach2 = (#Square & {r: reach1}).out
let reach3 = (#Square & {r: reach2}).out
callReach: reach2
callOrder: {
	let size2 = list.Sum([for _, reached in reach2 {len(reached)}])
	let size3 = list.Sum([for _, reached in reach3 {len(reached)}])
	closed: true & (size2 == size3)
	// Irreflexive closure: the call graph is a DAG and its reachability a
	// strict partial order.
	acyclic: [for a, reached in callReach {true & (reached[a] == _|_)}]
	edges: len(idl.operationCallGraph)
	pairs: size2
}

// Steps no operation can take through the door, each with why. An entry is
// stale, and fails, once an operation of the step's own traces it.
unrealizable: {
	"step.create-provider-formula": "Only operation.answer-through-a-formula-provider traces this step, and its action admits register, list and remove: the IDL has no operation that creates a provider formula."
}
unrealizableChecked: [for s, _ in unrealizable {
	true & (len([for op in idl.operations if len(op.tracesTo.stepIds) == 1 if op.tracesTo.stepIds[0] == s {op}]) == 0)
}]

journeyPaths: {
	for j in model.journeys if len(j.stepIds) > 0 {
		let ranks = list.Sort((#Distinct & {items: [for id in j.stepIds {_stepById[id].sequence}]}).out, list.Ascending)
		let ranked = [for q in ranks {[for id in j.stepIds if _stepById[id].sequence == q {id}]}]
		"\(j.journeyId)": {
			order: ranked
			paths: (#WeakOrderPaths & {groups: ranked}).paths
		}
	}
}

lifecycles: {
	for c in model.realWorldModel.objectLifecycleContracts {
		let arcs = [for t in c.transitions {id: t.transitionId, from: t.fromState, to: t.toState}]
		let byId = {for a in arcs {"\(a.id)": a}}
		let targets = [for a in arcs {a.to}]
		let origins = (#Distinct & {items: [for a in arcs if !list.Contains(targets, a.from) {a.from}]}).out
		// Where every state is entered by some transition (a cycle), a walk
		// starts at the first state the lifecycle lists.
		let first = c.states[0]
		let listedFirst = [if (first & string) != _|_ {first}, if first.stateId != _|_ {first.stateId}][0]
		let starts = [if len(origins) > 0 for o in origins {o}, if len(origins) == 0 {listedFirst}]
		let chains = list.Concat([for s in starts {(#Walk & {edges: arcs, at: s, used: []}).paths}])
		let returning = [for w in chains if len(w) > 0
			let visited = list.Concat([[byId[w[0]].from], [for id in w {byId[id].to}]])
			if len((#Distinct & {items: visited}).out) != len(visited) {w}]
		"\(c.lifecycleContractId)": {
			transitions: [for a in arcs {a.id}]
			initial: starts
			walks:   chains
			if len(returning) == 0 {order: "partial"}
			if len(returning) > 0 {order: "preorder"}
			forbidden: [if c.forbiddenTransitions != _|_ for f in c.forbiddenTransitions {
				"\(c.lifecycleContractId):\(f.fromState)->\(f.toState)"
			}]
			bound: {for b in c.poaBindings for t in b.transitionIds {"\(t)": "\(b.operationId)": true}}
		}
	}
}
_transitionLifecycle: {for lid, l in lifecycles for t in l.transitions {"\(t)": lid}}
_forbidden: [for _, l in lifecycles for f in l.forbidden {f}]

tracePaths: {
	for t in model.traces.golden {
		let tied = [for e in t.events {e.relatedStepIds}]
		"\(t.traceId)": {
			order: tied
			paths: (#WeakOrderPaths & {groups: tied, repeats: true}).paths
			ordered: [for i, e in t.events if i > 0 {true & (t.events[i-1].sequence < e.sequence)}]
		}
	}
}
_antiTraces: [for t in model.traces.antiGolden {t.traceId}]
_classes: {for c in cescInputs for name, _ in c.eventClasses {"\(name)": "\(c.contractId)": true}}
_storyExpectations: {for c in cescInputs for t in c.traceExpectations {
	"\(c.contractId)/\(t.traceId)": {
		expected: t.expectedStatus
		violates: [if t.violatedRefs != _|_ for v in t.violatedRefs {v}]
	}
}}

obligations: {
	for jid, j in journeyPaths for i, p in j.paths {
		"journey:\(strings.TrimPrefix(jid, "journey."))/\(i)": {
			kind: "journey", journey: jid, path: p
			steps: [for s in p if unrealizable[s] == _|_ {s}]
		}
	}
	for j in model.journeys if len(j.stepIds) == 0 {
		"journey:\(strings.TrimPrefix(j.journeyId, "journey."))": {kind: "journey-operation", journey: j.journeyId}
	}
	for s, _ in unrealizable {"step:\(s)": {kind: "unrealizable"}}
	for lid, l in lifecycles {
		for t in l.transitions {"transition:\(t)": {kind: "transition", ref: t}}
		for i, w in l.walks {"walk:\(lid)/\(i)": {kind: "walk", walk: w, alphabet: l.transitions}}
		for f in l.forbidden {"forbidden:\(f)": {kind: "forbidden", ref: f}}
	}
	for tid, t in tracePaths {
		"trace:\(tid)": {
			kind: "golden", paths: t.paths
			alphabet: (#Distinct & {items: list.FlattenN(t.order, 1)}).out
		}
	}
	for t in _antiTraces {"trace:\(t)": {kind: "anti", ref: t}}
	for c in cescInputs {
		for name, _ in c.eventClasses {"cesc:\(c.contractId)/class/\(name)": {kind: "class", ref: "\(c.contractId)/\(name)"}}
		for r in c.causality {"cesc:\(c.contractId)/\(r.relationId)": {kind: "relation", ref: "\(c.contractId)/\(r.relationId)"}}
		for x in c.conflicts {
			"cesc:\(c.contractId)/\(x.conflictId)": {
				kind: "conflict", ref: "\(c.contractId)/\(x.conflictId)"
				sides: ["\(c.contractId)/\(x.left)", "\(c.contractId)/\(x.right)"]
			}
		}
		for t in c.traceExpectations {"cesc:\(c.contractId)/\(t.traceId)": {kind: "story", ref: "\(c.contractId)/\(t.traceId)"}}
	}
	for e in idl.operationCallGraph {"call:\(e.fromOperationId)->\(e.toOperationId)": {kind: "call"}}
	// Every reason an operation's reply declares it may give (the enum of
	// its response type's reason field) is a path: some call must give it.
	for op in idl.operations
	let short = strings.TrimPrefix(op.operationId, "operation.")
	for f in _types[op.responseType].fields if f.name == "reason" if f.valueType.kind == "enum-inline"
	for v in f.valueType.values {"reason:\(short)/\(v)": {kind: "reason", ref: "\(short)/\(v)"}}
}

// ===================================================== what the cases claim

// What each tag may claim, checked against the IDL and its model before
// anything runs: a step is taken by an operation that traces it, a
// transition by one bound to it or calling one bound to it (or by any call,
// if no operation is bound to it), and every name is declared.
tagsDeclared: {
	for name, c in cases for e in c.events {
		let op = "operation." + e.call
		let reached = [op, for o, _ in callReach[op] {o}]
		if len(e.steps) > 0 {
			"\(name)/\(e.name)/steps": [for s in e.steps {
				true & list.Contains(list.Concat([for o in reached {_opById[o].tracesTo.stepIds}]), s)
			}]
		}
		if len(e.transition) > 0 {
			"\(name)/\(e.name)/transition": [for t in e.transition {
				let lid = _transitionLifecycle[t]
				let bound = lifecycles[lid].bound[t]
				true & (bound == _|_ || len([for o in reached if bound[o] != _|_ {o}]) > 0)
			}]
		}
		if len(e.rejects) > 0 {
			"\(name)/\(e.name)/rejects": [for x in e.rejects {true & (list.Contains(_forbidden, x) || list.Contains(_antiTraces, x))}]
			// A refusal is the evidence, so nothing else may be expected.
			"\(name)/\(e.name)/refused": [for s in e.status {true & (s == "blocked" || s == "failed")}]
		}
		if e.cesc != _|_ {"\(name)/\(e.name)/cesc": [for k in e.cesc {true & (_classes[k] != _|_)}]}
	}
	for name, c in cases if c.story != _|_ {
		"\(name)/story": [
			for x in c.story.reproduces {true & (len([for id, _ in _storyExpectations if strings.HasSuffix(id, "/"+x) {id}]) > 0)},
			for x in c.story.rejects {true & (list.Contains(_forbidden, x) || list.Contains(_antiTraces, x))},
			if len(c.story.rejects) > 0 {true & (c.story.outcome != "valid")},
		]
	}
}

// One run of a case, planned or observed, reduced to what paths are made of.
// Observed, a step counts only where the door completed it, a refusal only
// where it refused, and classes only from a story the contracts classified as
// the case declared.
#RunOf: {
	name: string
	case: #Case
	observed: bool
	observation: {...}
	let evs = case.events
	let obs = observation
	let live = observed
	// Guards are fields, not lets: CUE v0.11 can evaluate a comprehension
	// guarded by a let inside a definition as empty.
	storyChecked: case.story != _|_
	storyDeclared: [if storyChecked {case.story}, {outcome: "valid", reproduces: [], rejects: []}][0]
	let reached = [for e in evs {
		let expected = e.status
		let planned = [
			if len([for s in expected if s != "completed" {s}]) == 0 {"completed"},
			if len([for s in expected if s != "blocked" && s != "failed" {s}]) == 0 {"refused"},
			"unknown",
		][0]
		let seen = [
			if live {[
				if obs.replies[e.name].status == "completed" {"completed"},
				if obs.replies[e.name].status == "blocked" || obs.replies[e.name].status == "failed" {"refused"},
				"other",
			][0]},
			planned,
		][0]
		let logged = [if live if obs.witness != _|_ if obs.witness[e.name] != _|_ for w in obs.witness[e.name] {w}]
		let loggedClasses = [for w in logged for c in cescInputs for k in (#Classify & {contract: c, event: w}).classes {"\(c.contractId)/\(k)"}]
		event: e.name
		call:  e.call
		state: seen
		steps: [if seen == "completed" for s in e.steps {s}]
		// The reason the reply gave, as operation/reason. Planned, the one
		// reason a refusal expects.
		reasons: [
			if live if (obs.replies[e.name].reason & string) != _|_ {"\(e.call)/\(obs.replies[e.name].reason)"},
			if !live if seen == "refused" if len(e.reasons) == 1 {"\(e.call)/\(e.reasons[0])"},
		]
		transitions: [if seen == "completed" for t in e.transition {t}]
		rejected: [if seen == "refused" for x in e.rejects {x}]
		log: logged
		if live {classes: loggedClasses}
		if !live {classes: [if seen == "completed" if e.cesc != _|_ for k in e.cesc for cid, _ in _classes[k] {"\(cid)/\(k)"}]}
		// The classes the case says the log records for this event, and the
		// classes it records.
		if live if e.cesc != _|_ {
			claimed: strings.Join(list.SortStrings((#Distinct & {items: e.cesc}).out), " ")
			recorded: strings.Join(list.SortStrings((#Distinct & {items: [for k in loggedClasses {strings.Split(k, "/")[1]}]}).out), " ")
		}
	}]
	let wholeLog = list.Concat([for x in reached {x.log}])
	let stories = [for c in cescInputs {contract: c.contractId, story: #Story & {contract: c, log: wholeLog}}]
	let found = [for s in stories {s.story.outcome}]
	let worst = [
		if list.Contains(found, "invalid") {"invalid"},
		if list.Contains(found, "conflicted") {"conflicted"},
		if list.Contains(found, "incomplete") {"incomplete"},
		"valid",
	][0]
	storyVerdict: [if live {worst}, storyDeclared.outcome][0]
	// A story counts only where it was declared and came out as declared.
	storyTold: storyChecked && storyVerdict == storyDeclared.outcome
	events: reached
	result: storyVerdict
	steps: list.Concat([for x in reached {x.steps}])
	transitions: list.Concat([for x in reached {x.transitions}])
	reasons: list.Concat([for x in reached {x.reasons}])
	completedCalls: [for x in reached if x.state == "completed" {x.call}]
	classes: [if storyTold for x in reached for k in x.classes {k}]
	rejected: list.Concat([
		[for x in reached for r in x.rejected {r}],
		[if storyTold if storyVerdict != "valid" for r in storyDeclared.rejects {r}],
	])
	reproduced: [if storyTold for x in storyDeclared.reproduces for id, s in _storyExpectations if strings.HasSuffix(id, "/"+x) if s.expected == storyVerdict {id}]
	if live {
		enabled: [if storyTold for s in stories for _, st in s.story.stories for r in st.enabled {"\(s.contract)/\(r)"}]
		violated: [if storyTold for s in stories for _, st in s.story.stories for v in st.violated {"\(s.contract)/\(v)"}]
	}
	if !live {
		// Planned, a relation is enabled where a case expected to stay valid
		// shows its earlier class before its later one; a violation is
		// planned where a reproduced story names it.
		enabled: [if storyVerdict == "valid" for c in cescInputs for r in c.causality
			let earlier = [for i, k in classes if k == "\(c.contractId)/\(r.before)" {i}]
			let later = [for i, k in classes if k == "\(c.contractId)/\(r.after)" {i}]
			if len(earlier) > 0 if len(later) > 0 if list.Min(earlier) < list.Max(later) {"\(c.contractId)/\(r.relationId)"}]
		violated: [for id in reproduced for v in _storyExpectations[id].violates {strings.Split(id, "/")[0] + "/" + v}]
	}
}

// Each story declared is the one the witness log tells, and each event's
// classes are exactly the ones the case claimed for it.
storiesVerified: {
	for r in observedRuns {
		if cases[r.name].story != _|_ {"\(r.name)": cases[r.name].story.outcome & r.result}
		for x in r.events if x.claimed != _|_ {"\(r.name)/\(x.event)": x.claimed & x.recorded}
	}
}

// Which obligations a set of runs witnesses, and by which cases.
#Witnesses: {
	runs: _
	let rs = runs
	// Filters are list.Contains over each run's own fields: a lookup into a
	// map built by a comprehension, guarded by `!= _|_`, can be decided
	// before the map is complete (CUE v0.11), and drop a witness.
	by: {
		for id, o in obligations {
			// Only a run that took a path's first letter can realize it, so
			// only those runs are projected.
			if o.kind == "journey" if len(o.steps) > 0 {
				let target = strings.Join(o.steps, "\n")
				let realized = [for r in rs if list.Contains(r.steps, o.steps[0]) if (#Projection & {run: r.steps, alphabet: o.steps}).text == target {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "golden" {
				let targets = [for p in o.paths {strings.Join(p, "\n")}]
				let firsts = (#Distinct & {items: [for p in o.paths {p[0]}]}).out
				let realized = [for r in rs if len([for f in firsts if list.Contains(r.steps, f) {f}]) > 0 if list.Contains(targets, (#Projection & {run: r.steps, alphabet: o.alphabet}).text) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "walk" if len(o.walk) > 0 {
				let target = strings.Join(o.walk, "\n")
				let realized = [for r in rs if list.Contains(r.transitions, o.walk[0]) if (#Projection & {run: r.transitions, alphabet: o.alphabet}).text == target {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "journey-operation" {
				let realized = [for r in rs if len([for c in r.completedCalls if list.Contains(_opById["operation."+c].tracesTo.journeyIds, o.journey) {c}]) > 0 {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "transition" {
				let realized = [for r in rs if list.Contains(r.transitions, o.ref) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "forbidden" || o.kind == "anti" {
				let realized = [for r in rs if list.Contains(r.rejected, o.ref) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "reason" {
				let realized = [for r in rs if list.Contains(r.reasons, o.ref) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "class" {
				let realized = [for r in rs if list.Contains(r.classes, o.ref) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "story" {
				let realized = [for r in rs if list.Contains(r.reproduced, o.ref) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "relation" {
				let realized = [for r in rs if list.Contains(r.enabled, o.ref) || list.Contains(r.violated, o.ref) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
			if o.kind == "conflict" {
				let realized = [for r in rs if list.Contains(r.violated, o.ref) if list.Contains(r.classes, o.sides[0]) if list.Contains(r.classes, o.sides[1]) {r.name}]
				if len(realized) > 0 {"\(id)": realized}
			}
		}
	}
}

_obligationsByKind: {
	let kinds = {for _, o in obligations {"\(o.kind)": true}}
	for k, _ in kinds {"\(k)": [for id, o in obligations if o.kind == k {id}]}
}

// An acknowledgment says why a path has no witness. It is checked both ways:
// every obligation is witnessed or acknowledged, and an acknowledged one that
// a planned case witnesses after all is stale.
acknowledged: [string]: {reason: string}
acknowledgedKinds: [string]: {reason: string}

#Accounting: {
	witnesses: {...}
	// Membership is list.Contains over key lists, for the reason #Witnesses
	// gives.
	let seen = [for id, _ in witnesses {id}]
	let profiled = [for id, _ in profileAcknowledged {id}]
	let acks = [for id, _ in acknowledged {id}]
	let kinds = [for k, _ in acknowledgedKinds {k}]
	let duties = obligations
	let dutyIds = [for id, _ in duties {id}]
	let unseen = [for oid, o in duties if !list.Contains(seen, oid) {id: oid, kind: o.kind}]
	let open = [for u in unseen if !list.Contains(acks, u.id) if !list.Contains(kinds, u.kind) if !list.Contains(profiled, u.id) {u.id}]
	unaccounted: open
	stale: [for id in acks if list.Contains(seen, id) {id}]
	unknown: [for id in acks if !list.Contains(dutyIds, id) {id}]
	summary: {
		obligations:  len(dutyIds)
		witnessed:    len(seen)
		acknowledged: len([for u in unseen if list.Contains(acks, u.id) || list.Contains(kinds, u.kind) {u.id}])
		outOfProfile: len([for u in unseen if !list.Contains(acks, u.id) if !list.Contains(kinds, u.kind) if list.Contains(profiled, u.id) {u.id}])
		unaccounted:  open
		byKind: {for k, ids in _obligationsByKind {"\(k)": {
			total: len(ids)
			witnessed: len([for id in ids if list.Contains(seen, id) {id}])
		}}}
	}
}

plannedRuns: [for n, c in cases {(#RunOf & {name: n, case: c, observed: false, observation: {}})}]
plannedPaths: {
	let w = (#Witnesses & {runs: plannedRuns}).by
	witnesses: w
	accounting: #Accounting & {witnesses: w}
	stale: [] & accounting.stale
	unknown: [] & accounting.unknown
	summary: accounting.summary
}

observedRuns: [for n in selection if observations[n] != _|_ {
	(#RunOf & {name: n, case: cases[n], observed: true, observation: observations[n]})
}]
observedPaths: {
	let w = (#Witnesses & {runs: observedRuns}).by
	witnesses: w
	accounting: #Accounting & {witnesses: w}
	summary: accounting.summary
}

// Paths a tracker cannot reach because it declares it lacks what they need.
// They are certified as out of its profile, not as witnessed.
_needs: {
	messages: ["step.add-message", "step.get-message", "step.list-messages", "step.write-item-message", "step.read-item-messages", "step.read-new-messages", "step.mark-messages-read", "step.expunge-message", "step.expunge-item-message"]
	choices: ["step.record-choice"]
	picks: ["step.record-pick"]
	checks: ["step.check-tracker"]
}
profileAcknowledged: {
	for capability, steps in _needs if !profile[capability] for id, o in obligations
		if o.kind == "journey" || o.kind == "golden"
		let letters = [if o.kind == "journey" for s in o.steps {s}, if o.kind == "golden" for s in o.alphabet {s}]
		if len([for s in letters if list.Contains(steps, s) {s}]) > 0 {
		"\(id)": reason: "The tracker declares no \(capability)."
	}
}

// Everything the paths rest on, checked once the profile is known and before
// any case runs: the IDL against its model, the shapes of its types, the call
// order, the tags each case claims, the contract's own fixtures, and the
// acknowledgments.
pathGate: {
	source:      idlSource
	ids:         idsUnique
	shapes:      idlShape
	typed:       typedShapes
	given:       inputs
	calls:       callOrder
	unreachable: unrealizableChecked
	tags:        tagsDeclared
	fixtures:    cescFixtures
	stale:       plannedPaths.stale
	unknown:     plannedPaths.unknown
}
