package tracker

import "list"

// Permission is the join of the two possible decisions. Each unmet
// obligation narrows it to refusal. The meet cannot discard that constraint.
#Permission: "admit" | "refuse"

#Restriction: {
	clear:     bool
	decisions: #Permission
	if !clear {decisions: "refuse"}
}

#WorkPolicy: {
	needsClear:   bool
	membersClear: bool
	gatesClear:   bool
	let n = needsClear
	let m = membersClear
	let g = gatesClear
	_needs: #Restriction & {clear: n}
	_members: #Restriction & {clear: m}
	_gates: #Restriction & {clear: g}
	decision: #Permission & _needs.decisions & _members.decisions & _gates.decisions
	// Complete evidence establishes liveness; a safety rule alone may
	// always refuse. Leave no default admission based on partial evidence.
	if needsClear && membersClear && gatesClear {decision: "admit"}
}

#Status: "open" | "in_progress" | "blocked" | "closed"
#Snapshot: [string]: #Status | "unverified"

// A branch is excluded only by a verified alternative. When undecided its
// work is still an obligation for the enclosing stage or aggregate.
#Applicability: {
	graph: #DependencyOrder
	facts: [string]: string
	let known = facts
	active: [string]: bool
	active: {
		for id, task in graph.tasks {
			if task.branch == null {"\(id)": true}
			if task.branch != null {
				let vote = known[task.branch.decision]
				"\(id)": vote == "" || vote == task.branch.outcome
			}
		}
	}
}

// A closed ordinary handoff satisfies its consumers. A closed aggregate also
// needs its required members to have finished, recursively.
#CompletedWork: {
	graph: #DependencyOrder
	state: #Snapshot
	active: [string]: bool
	let applicable = active
	complete: [string]: bool
	let completed = complete
	complete: {
		for id, item in graph.tasks {
			"\(id)": state[id] == "closed" &&
				len([for member in item.members if applicable[member] && !completed[member] {member}]) == 0
		}
	}
}

#GateRequirements: {
	facts: [string]: string
	gates: [...#Gate]
	branch: null | #Gate
	let known = facts
	pending: [
		for gate in gates if known[gate.decision] != gate.outcome {gate.decision},
		if branch != null if known[branch.decision] != branch.outcome {branch.decision},
	]
}

#Prerequisites: {
	graph: #DependencyOrder
	state: #Snapshot
	facts: [string]: string
	target: string
	let item = graph.tasks[target]
	let subject = target
	let outcome = facts
	let completed = work.complete
	let g = graph
	let s = state
	applicability: #Applicability & {graph: g, facts: outcome}
	let applicable = applicability.active
	work: #CompletedWork & {graph: g, state: s, active: applicable}
	requirements: #WorkRequirements & {graph: g, facts: outcome, target: subject}
	direct: [for need in requirements.needs if !completed[need] {need},
		for member in item.stage if applicable[member] && !completed[member] {member}]
	members: [for member in item.members if applicable[member] && !completed[member] {member}]
	gates: requirements.gates
	policy: #WorkPolicy & {
		needsClear:   len(direct) == 0
		membersClear: true
		gatesClear:   len(gates) == 0
	}
	eligible: state[target] == "open" && policy.decision == "admit"
}

// The fixture chooses which items the query is about. The contract computes
// eligibility from tracker-independent prerequisites and the observed state.
#Readiness: {
	graph: #DependencyOrder
	state: #Snapshot
	facts: [string]: string
	observed: [...string]
	watch: *null | [...string]
	let g = graph
	let s = state
	let f = facts
	targets: [...string]
	if watch == null {targets: [for id, _ in graph.tasks {id}]}
	if watch != null {targets: watch}
	checks: [for id in targets {
		#Prerequisites & {graph: g, state: s, facts: f, target: id, eligible: list.Contains(observed, id)}
	}]
}
