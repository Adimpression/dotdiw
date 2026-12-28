package tck

import (
	"list"
	"path"
)

// An event-structure contract read as a prime event structure: its classes
// are the events, causality is the enabling order, conflicts are global. A
// witness log is classified per case key the way the contract's outcomes say:
// a cardinality or object-passage violation makes a story invalid, a
// conflict conflicted, an event with no enabling predecessor incomplete;
// otherwise it is valid. A prefix of a valid story is valid: configurations
// are closed downwards. Watermarks, clocks and timeouts are not modelled,
// since a case's log is complete when the case ends.
#Outcome: "valid" | "incomplete" | "conflicted" | "invalid"

#Holds: {
	event: {...}
	predicate: {field: string, op: "exists" | "equals" | "notEquals", ...}
	ok: bool
	let present = event[predicate.field] != _|_
	if predicate.op == "exists" {
		if present {ok: event[predicate.field] != null}
		if !present {ok: false}
	}
	if predicate.op == "equals" {
		if present {ok: event[predicate.field] == predicate.value}
		if !present {ok: false}
	}
	if predicate.op == "notEquals" {
		if present {ok: event[predicate.field] != predicate.value}
		if !present {ok: true}
	}
}

// The classes an observed event belongs to: its label is one of the class's
// labels and every predicate of the class holds of it.
#Classify: {
	contract: {...}
	event: {label: string, ...}
	let e = event
	classes: [for name, ec in contract.eventClasses if list.Contains(ec.label.anyOf, e.label)
		let preds = [if ec.predicates != _|_ for p in ec.predicates {p}]
		let failing = [for p in preds if !(#Holds & {event: e, predicate: p}).ok {p}]
		if len(failing) == 0 {name}]
}

#Story: {
	contract: {...}
	log: [...{...}]
	let c = contract
	let classified = [for i, e in log {
		at:    i
		event: e
		classes: (#Classify & {contract: c, event: e}).classes
		key: [if e.workId != _|_ if e.workId != null {e.workId}, ""][0]
	}]
	let keys = (#Distinct & {items: [for x in classified if len(x.classes) > 0 {x.key}]}).out
	stories: {for k in keys {
		"\(k)": #StoryOf & {contract: c, entries: [for x in classified if x.key == k if len(x.classes) > 0 {x}]}
	}}
	// Events of no class are outside the story the contract tells.
	unclassified: [for x in classified if len(x.classes) == 0 {x.event.label}]
	classes: [for x in classified for k in x.classes {k}]
	let found = [for _, s in stories {s.outcome}]
	outcome: #Outcome & [
		if list.Contains(found, "invalid") {"invalid"},
		if list.Contains(found, "conflicted") {"conflicted"},
		if list.Contains(found, "incomplete") {"incomplete"},
		"valid",
	][0]
}

#StoryOf: {
	contract: {...}
	entries: [...]
	let c = contract
	let es = entries
	let present = [for x in es for k in x.classes {k}]
	cardinality: [for name, ec in c.eventClasses
		let n = len([for k in present if k == name {k}])
		let per = ec.count.perCase
		if (per == "exactlyOne" && n != 1) || (per == "zeroOrOne" && n > 1) || (per == "oneOrMore" && n < 1) {name}]
	conflicts: [for x in c.conflicts if list.Contains(present, x.left) if list.Contains(present, x.right) {x.conflictId}]
	// Every event of a relation's later class, with what enabled it: an
	// earlier event of the earlier class and, where the relation needs the
	// object handed over, one that produced the very object it consumes.
	checks: [for r in c.causality for x in es if list.Contains(x.classes, r.after) {
		let earlier = [for y in es if y.at < x.at if list.Contains(y.classes, r.before) {y}]
		let handOver = list.Contains(r.requiredEvidence.anyOf, "objectProducedThenConsumed")
		let consumed = [if c.eventClasses[r.after].consumes != _|_ for o in c.eventClasses[r.after].consumes {o}]
		let produced = [if c.eventClasses[r.before].produces != _|_ for o in c.eventClasses[r.before].produces {o}]
		let keys = [for o in consumed for q in produced if q.objectId == o.objectId {consumes: o.keyField, produces: q.keyField}]
		let matched = [for y in earlier
			let same = [for k in keys if y.event[k.produces] != _|_ if x.event[k.consumes] != _|_
				if y.event[k.produces] == x.event[k.consumes] {k}]
			if len(same) == len(keys) {y}]
		relation: r.relationId
		at:       x.at
		if len(earlier) == 0 {result: "missing"}
		if len(earlier) > 0 && handOver && len(matched) == 0 {result: "passage"}
		if len(earlier) > 0 && (!handOver || len(matched) > 0) {result: "enabled"}
	}]
	missing: [for x in checks if x.result == "missing" {x.relation}]
	passage: [for x in checks if x.result == "passage" {x.relation}]
	enabled: [for x in checks if x.result == "enabled" {x.relation}]
	outcome: #Outcome & [
		if len(cardinality)+len(passage) > 0 {"invalid"},
		if len(conflicts) > 0 {"conflicted"},
		if len(missing) > 0 {"incomplete"},
		"valid",
	][0]
	violated: list.Concat([missing, passage, conflicts])
}

// The contract's own fixtures, classified here: CUE's reading of the
// contract has to reach every outcome the contract expects, and name every
// relation or conflict it says the trace violates.
cescFixtures: {
	for c in cescInputs for t in c.traceExpectations if t.fixtureUri != _|_ {
		let story = #Story & {contract: c, log: witnessLogs[path.Base(t.fixtureUri)]}
		let own = list.Concat([[for r in c.causality {r.relationId}], [for x in c.conflicts {x.conflictId}]])
		let named = list.Concat([for _, s in story.stories {s.violated}])
		"\(t.traceId)": {
			contract: c.contractId
			expected: t.expectedStatus
			outcome:  story.outcome & t.expectedStatus
			if t.violatedRefs != _|_ {
				violates: [for ref in t.violatedRefs if list.Contains(own, ref) {true & list.Contains(named, ref)}]
			}
		}
	}
}
